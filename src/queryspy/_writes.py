"""Writes sent one row at a time.

An ``INSERT``, ``UPDATE`` or ``DELETE`` per item is the N+1 of writing. What is
left alone is a loop that has a reason: many rows per statement, one savepoint
per row so that a bad one can be skipped, or the same bounded ``DELETE`` run
until nothing is left.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from itertools import count
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, TextClause
from sqlalchemy.orm import Session
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import BindParameter

from ._batches import is_batched

if TYPE_CHECKING:
    from ._recorder import QueryRecord

__all__ = [
    "describe",
    "is_repeated_in_flush",
    "is_single_write",
    "on_before_flush",
    "on_flush_end",
    "on_savepoint",
    "open_savepoint",
    "writes_on_purpose",
]

_WRITE = re.compile(
    r"\s*(INSERT|UPDATE|DELETE|MERGE|REPLACE)\s+(?:(?:INTO|FROM)\s+)?([^\s(]+)", re.IGNORECASE
)

_QUOTES = re.compile(r"[`\"\[\]]")

_SAVEPOINT_KEY = "_queryspy_savepoint"
_savepoints = count(1)

_flushed: ContextVar[set[str] | None] = ContextVar("queryspy_flushed", default=None)
"""The statements the flush being run has sent, or ``None`` outside of one."""


def is_single_write(statement: Any, many: bool) -> bool:
    """Whether this statement writes, and was given the values of one row."""
    if many or getattr(statement, "_multi_values", None):
        return False
    if isinstance(statement, (str, TextClause)):
        return _WRITE.match(str(statement)) is not None
    return bool(getattr(statement, "is_dml", False))


def describe(sql: str) -> str:
    """``UPDATE orders``, for the headline and the baseline."""
    match = _WRITE.match(sql)
    if match is None:
        # A write that starts with something else, such as a CTE.
        return "write"
    return f"{match.group(1).upper()} {_QUOTES.sub('', match.group(2))}"


def on_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    _flushed.set(set())


def on_flush_end(session: Session, context: Any) -> None:
    """After a flush, and after the rollback of one that failed."""
    _flushed.set(None)


def is_repeated_in_flush(sql: str) -> bool:
    """Whether the flush being run already sent this statement.

    How a flush splits its rows into statements is the ORM's decision. The loop
    to report is one that flushes again and again, so a flush counts once."""
    sent = _flushed.get()
    if sent is None:
        return False
    if sql in sent:
        return True
    sent.add(sql)
    return False


def on_savepoint(conn: Connection, name: str) -> None:
    conn.info[_SAVEPOINT_KEY] = next(_savepoints)


def open_savepoint(conn: Connection) -> int | None:
    """Which savepoint a statement runs in, if it runs in one."""
    if not conn.in_nested_transaction():
        return None
    return conn.info.get(_SAVEPOINT_KEY)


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
    return (record.sql, dict(given) if isinstance(given, Mapping) else given, bound)


def _in_savepoints_of_their_own(group: Sequence[QueryRecord]) -> bool:
    savepoints = {record.savepoint for record in group}
    return None not in savepoints and len(savepoints) == len(group)


def _until_nothing_is_left(group: Sequence[QueryRecord]) -> bool:
    """The same ``UPDATE`` or ``DELETE`` with the same values: a purge in steps.
    An ``INSERT`` adds a row every time, whatever its values."""
    if describe(group[0].sql).startswith("INSERT"):
        return False
    first, *rest = map(_values, group)
    try:
        return all(values == first for values in rest)
    except Exception:
        # As in ``is_batched``: comparing the application's own types can raise.
        return False


def writes_on_purpose(group: Sequence[QueryRecord]) -> bool:
    return (
        _in_savepoints_of_their_own(group)
        or _until_nothing_is_left(group)
        or is_batched((record.statement, record.parameters) for record in group)
    )
