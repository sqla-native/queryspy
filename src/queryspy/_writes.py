"""Writes sent one row at a time.

An ``INSERT``, ``UPDATE`` or ``DELETE`` per item is the N+1 of writing. What is
left alone is a loop that has a reason: many rows per statement, one savepoint
per row so that a bad one can be skipped, or the same bounded ``DELETE`` run
until nothing is left.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from itertools import count
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary, ref

from sqlalchemy import Connection, TextClause
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import BindParameter

from ._batches import batched_as, differs_in_bounds, writes_many_rows
from ._excuses import Excuse
from ._internals import UNKNOWN, is_flushing, savepoint_name, values_of_many_rows
from ._purpose import (
    goes_in_rounds,
    goes_over_items,
    splits_a_list,
    starts_from_each_item,
    tries_again,
    waits_for_an_answer,
)
from ._sql import COMMENTS, write_after_ctes

if TYPE_CHECKING:
    from ._recorder import QueryRecord

__all__ = [
    "describe",
    "flush_writing",
    "is_loaded_for_its_own_load",
    "is_repeated_in_flush",
    "is_single_write",
    "on_before_flush",
    "on_flush_end",
    "on_session_begin",
    "open_savepoint",
    "sent_by_flush",
    "writes_on_purpose",
]

_WRITE = re.compile(
    COMMENTS + r"(INSERT|UPDATE|DELETE|MERGE|REPLACE)\s+(?:(?:INTO|FROM)\s+)?([^\s(]+)",
    re.IGNORECASE,
)

# ``WITH old AS (DELETE ... RETURNING *) INSERT ...`` moves rows, until none is left.
_MOVES = re.compile(r"\bAS\s*(?:(?:NOT\s+)?MATERIALIZED\s*)?\(\s*DELETE\b", re.IGNORECASE)

_QUOTES = re.compile(r"[`\"\[\]]")

_numbers = count(1)
_connections: WeakKeyDictionary[Connection, int] = WeakKeyDictionary()
"""A number for each. Two connections name their savepoints alike."""

_joined: WeakKeyDictionary[Connection, set[Any]] = WeakKeyDictionary()
"""The savepoints that stand for the transaction of a session, which joined one that was
open already. Tests that roll back at the end are made so, and there every ``commit()``
of the application goes on to another one."""

_flushes = count(1)


@dataclass
class _Flush:
    session: ref[Session]
    outer: _Flush | None
    """The flush that this one runs in: a listener may have a session of its own."""
    number: int = field(default_factory=lambda: next(_flushes))
    sent: dict[str, int] = field(default_factory=dict)
    """How often it sent each statement that writes one row."""
    for_a_load_of: Any = None
    """The object whose load started it, until the flush has loaded that one too."""


_flushing: ContextVar[_Flush | None] = ContextVar("queryspy_flushing", default=None)
"""The flush being run, if one is."""

_loading: ContextVar[Any] = ContextVar("queryspy_loading", default=None)
"""A weak reference to the object that is to be loaded again, until that is sent."""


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
    _flushing.set(
        _Flush(ref(session), _flush_around(session), for_a_load_of=loading_from_now(None))
    )


def loading_from_now(state: Any) -> Any:
    """Note which object is to be loaded again, by a load that is in the records, and say
    which one was."""
    before = _loading.get()
    _loading.set(None if state is None else ref(state))
    return None if before is None else before()


def is_loaded_for_its_own_load(state: Any) -> bool:
    """Whether a flush loads the object whose load started that flush.

    An object that was changed after a commit is loaded to be written, and once more to be
    read. The application read it once, and the load around this one is in the records."""
    flush = _flushing.get()
    if flush is None or flush.for_a_load_of is not state:
        return False
    flush.for_a_load_of = None
    return True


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
    flush.sent[sql] = flush.sent.get(sql, 0) + 1
    return flush.sent[sql] > 1


def sent_by_flush() -> dict[str, int] | None:
    """What the flush being run sends, counted until it ends."""
    flush = _flushing.get()
    return None if flush is None else flush.sent


def on_session_begin(session: Session, transaction: SessionTransaction, conn: Connection) -> None:
    """Note the savepoint that a session opens in place of a transaction."""
    joins = session.join_transaction_mode in ("create_savepoint", "conditional_savepoint")
    if joins and transaction.parent is None and conn.in_nested_transaction():
        _joined.setdefault(conn, set()).add(savepoint_name(conn))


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
    elif name in _joined.get(conn, ()):
        return None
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


def _all_the_same(values: Iterable[Any]) -> bool:
    try:
        first, *rest = values
        return all(value == first for value in rest)
    except Exception:
        # As in ``batched_as``: comparing the application's own types can raise.
        return False


def _without_times(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {name: _without_times(part) for name, part in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_times(part) for part in value]
    return None if isinstance(value, datetime) else value


def _written_again(group: list[QueryRecord]) -> bool:
    """Whether each of these writes has the values of the first, or only another time:
    ``created_at`` is a moment later when a row is written again."""
    return _all_the_same(_without_times(_values(record)) for record in group)


def _in_savepoints_of_their_own(group: list[QueryRecord]) -> bool:
    savepoints = {record.savepoint for record in group}
    return None not in savepoints and len(savepoints) == len(group)


def _until_nothing_is_left(group: list[QueryRecord]) -> bool:
    """The same ``UPDATE`` or ``DELETE`` with the same values: a purge in steps.
    An ``INSERT`` adds a row every time, whatever its values, unless it takes
    the row out of another table."""
    sql = group[0].sql
    adds = describe(sql).startswith("INSERT") or write_after_ctes(sql) == "INSERT"
    if adds and not _MOVES.search(sql):
        return False
    if _all_the_same(map(_values, group)):
        # The same again for every item of a list does not end when nothing is left.
        return not goes_over_items(group)
    # ``created < now()``, with another time in each round.
    runs = [(record.statement, record.parameters) for record in group]
    return differs_in_bounds(runs) and waits_for_an_answer(group)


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
    if tries_again(group, _written_again):
        return Excuse.RETRY
    return batched_as(
        runs,
        is_split=partial(splits_a_list, group),
        is_per_item=partial(starts_from_each_item, group),
        goes_over_items=partial(goes_over_items, group),
    )
