"""Writes sent one row at a time.

An ``INSERT``, ``UPDATE`` or ``DELETE`` per item is the N+1 of writing. What is
left alone is a loop that has a reason: many rows per statement, one savepoint
per row so that a bad one can be skipped, or the same bounded ``DELETE`` run
until nothing is left.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from itertools import count
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary, ref

from sqlalchemy import Connection, TextClause
from sqlalchemy.orm import Session
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import BindParameter

from ._batches import batched_as, writes_many_rows
from ._excuses import Excuse
from ._internals import UNKNOWN, is_flushing, savepoint_name, values_of_many_rows
from ._purpose import goes_in_rounds, goes_over_items, splits_a_list, starts_from_each_item
from ._sql import COMMENTS, write_after_ctes

if TYPE_CHECKING:
    from ._recorder import QueryRecord

__all__ = [
    "describe",
    "flush_writing",
    "is_repeated_in_flush",
    "is_single_write",
    "on_before_flush",
    "on_flush_end",
    "open_savepoint",
    "writes_on_purpose",
]

_WRITE = re.compile(
    COMMENTS + r"(INSERT|UPDATE|DELETE|MERGE|REPLACE)\s+(?:(?:INTO|FROM)\s+)?([^\s(]+)",
    re.IGNORECASE,
)

_QUOTES = re.compile(r"[`\"\[\]]")

_numbers = count(1)
_connections: WeakKeyDictionary[Connection, int] = WeakKeyDictionary()
"""A number for each. Two connections name their savepoints alike."""

_flushes = count(1)


@dataclass(frozen=True)
class _Flush:
    session: ref[Session]
    outer: _Flush | None
    """The flush that this one runs in: a listener may have a session of its own."""
    number: int = field(default_factory=lambda: next(_flushes))
    sent: set[str] = field(default_factory=set)


_flushing: ContextVar[_Flush | None] = ContextVar("queryspy_flushing", default=None)
"""The flush being run, if one is."""


def is_single_write(statement: Any, many: bool) -> bool:
    """Whether this statement writes, and was given the values of one row."""
    if many or values_of_many_rows(statement):
        return False
    if isinstance(statement, (str, TextClause)):
        sql = str(statement)
        return _WRITE.match(sql) is not None or write_after_ctes(sql) is not None
    return bool(getattr(statement, "is_dml", False))


def describe(sql: str) -> str:
    """``UPDATE orders``, for the headline and the baseline."""
    match = _WRITE.match(sql)
    if match is None:
        # A write that starts with something else, such as a CTE.
        return "write"
    return f"{match.group(1).upper()} {_QUOTES.sub('', match.group(2))}"


def _flush_around(session: Session) -> _Flush | None:
    """The innermost flush that still runs, of any other session."""
    flush = _flushing.get()
    while flush is not None:
        other = flush.session()
        # One that a listener refused to begin never says that it ended.
        if other is not None and other is not session and is_flushing(other):
            break
        flush = flush.outer
    return flush


def on_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    _flushing.set(_Flush(ref(session), _flush_around(session)))


def on_flush_end(session: Session, context: Any) -> None:
    """After a flush, and after the rollback of one that failed."""
    _flushing.set(_flush_around(session))


def is_repeated_in_flush(sql: str) -> bool:
    """Whether the flush being run already sent this statement.

    How a flush splits its rows into statements is the ORM's decision. The loop
    to report is one that flushes again and again, so a flush counts once."""
    flush = _flushing.get()
    if flush is None:
        return False
    if sql in flush.sent:
        return True
    flush.sent.add(sql)
    return False


def flush_writing(sql: str) -> int | None:
    """Which flush sends this write, if one does. A query that runs meanwhile is not
    the flush's: a listener of the application asked for it."""
    flush = _flushing.get()
    return flush.number if flush is not None and _WRITE.match(sql) else None


def open_savepoint(conn: Connection) -> tuple[int, Any] | None:
    """Which savepoint a statement runs in, if it runs in one."""
    if not conn.in_nested_transaction():
        return None
    name = savepoint_name(conn)
    if name is UNKNOWN:
        # As if each statement had one of its own, which is no loop.
        name = next(_numbers)
    return _connections.setdefault(conn, next(_numbers)), name


def _values(record: QueryRecord) -> tuple[Any, ...]:
    """Everything that can differ between two runs of one statement."""
    statement, given = record.statement, record.parameters
    if isinstance(statement, str):
        return (statement, given)
    bound = [
        node.effective_value
        for node in visitors.iterate(statement)
        if isinstance(node, BindParameter)
    ]
    return (record.sql, given, bound)


def _in_savepoints_of_their_own(group: list[QueryRecord]) -> bool:
    savepoints = {record.savepoint for record in group}
    return None not in savepoints and len(savepoints) == len(group)


def _until_nothing_is_left(group: list[QueryRecord]) -> bool:
    """The same ``UPDATE`` or ``DELETE`` with the same values: a purge in steps.
    An ``INSERT`` adds a row every time, whatever its values."""
    sql = group[0].sql
    if describe(sql).startswith("INSERT") or write_after_ctes(sql) == "INSERT":
        return False
    first, *rest = map(_values, group)
    try:
        return all(values == first for values in rest)
    except Exception:
        # As in ``batched_as``: comparing the application's own types can raise.
        return False


def writes_on_purpose(group: list[QueryRecord]) -> Excuse | None:
    runs = [(record.statement, record.parameters) for record in group]
    if (
        _in_savepoints_of_their_own(group)
        or _until_nothing_is_left(group)
        or writes_many_rows(runs)
    ):
        return Excuse.CERTAIN
    if goes_in_rounds(group):
        return Excuse.ROUNDS
    return batched_as(
        runs,
        is_split=partial(splits_a_list, group),
        is_per_item=partial(starts_from_each_item, group),
        goes_over_items=partial(goes_over_items, group),
    )
