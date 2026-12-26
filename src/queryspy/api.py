"""The public API: context managers, and the exceptions they raise.

All the assertions raise subclasses of ``AssertionError`` so pytest renders them
the same way it renders a failed ``assert``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ._detect import DEFAULT_THRESHOLD
from ._kinds import (
    BLOCKING_QUERY,
    CALL_IN_TRANSACTION,
    CARTESIAN_LOAD,
    MISSING_INDEX,
    N_PLUS_ONE_KINDS,
    UNUSED_COLUMN,
    UNUSED_EAGER_LOAD,
    WRITE_LOOP,
    requested_kinds,
)
from ._recorder import Recorder, _resolve_session, start, stop
from ._report import render_findings, render_statements, render_timing
from ._windows import pop_ignore, push_ignore

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session

__all__ = [
    "BlockingQueryError",
    "CallInTransactionError",
    "CartesianLoadError",
    "MissingIndexError",
    "NPlusOneError",
    "QueryCountError",
    "QuerySpyError",
    "UnusedEagerLoadError",
    "assert_max_queries",
    "assert_num_queries",
    "ignore",
    "no_calls_in_transaction",
    "no_n_plus_one",
    "record",
]


class QuerySpyError(AssertionError):
    """Base class for every queryspy assertion failure."""


class QueryCountError(QuerySpyError):
    """A query-count budget was exceeded or missed."""


class NPlusOneError(QuerySpyError):
    """An N+1 access pattern was detected."""


class CartesianLoadError(QuerySpyError):
    """One query joined two collections side by side."""


class CallInTransactionError(QuerySpyError):
    """The outside world was called while a transaction was open."""


class BlockingQueryError(QuerySpyError):
    """A query blocked the event loop of asynchronous code."""


class MissingIndexError(QuerySpyError):
    """A query looked rows up by columns that have no index."""


class UnusedEagerLoadError(QuerySpyError):
    """A query loaded a relationship that nothing read."""


class UnusedColumnError(QuerySpyError):
    """Queries loaded a large column that nothing read."""


_ERRORS = {
    CARTESIAN_LOAD: CartesianLoadError,
    BLOCKING_QUERY: BlockingQueryError,
    MISSING_INDEX: MissingIndexError,
    UNUSED_EAGER_LOAD: UnusedEagerLoadError,
    UNUSED_COLUMN: UnusedColumnError,
    CALL_IN_TRANSACTION: CallInTransactionError,
}


def error_for(kinds: set[str]) -> type[QuerySpyError]:
    """What to raise for findings of these kinds."""
    if kinds & {*N_PLUS_ONE_KINDS, WRITE_LOOP}:
        return NPlusOneError
    if len(kinds) == 1:
        return _ERRORS[next(iter(kinds))]
    return QuerySpyError


@contextmanager
def record(
    *,
    session: Session | AsyncSession | None = None,
    capture_stacks: bool = True,
    keep_statements: bool = False,
    orm_only: bool = False,
    kinds: str | Iterable[str] = (),
    external_calls: bool = False,
    write_loops: bool = False,
    cartesian_loads: bool = False,
) -> Iterator[Recorder]:
    """Record every statement issued inside the block.

    ``session`` narrows ORM-level records to one session; the raw query count
    stays process-wide for the duration of the block. ``capture_stacks=False``
    skips app-frame attribution, which is the main per-query cost.
    ``keep_statements=True`` also keeps every statement that reached the driver,
    with its source line, in ``Recorder.statements``. ``orm_only=True`` keeps
    the scope before 0.7: only statements the ORM runs as ``SELECT`` are
    recorded, so loops of Core statements and ``text()`` reads go unreported.
    The query count still covers everything.

    ``kinds`` names what to report besides an N+1, with the names that
    ``queryspy_fail_on`` takes: ``write_loop``, ``cartesian_load``,
    ``blocking_query``, ``missing_index``, ``unused_eager_load``,
    ``unused_column`` and ``call_in_transaction``. The last three replace parts of other
    libraries for the length of the block: how SQLAlchemy reads an attribute, and how the HTTP
    clients send a request. The others need a window that is not narrowed to a
    session. ``external_calls=True``,
    ``write_loops=True`` and ``cartesian_loads=True`` are the older way to ask for
    three of them.
    """
    recorder = Recorder(
        capture_stacks=capture_stacks,
        session_filter=_resolve_session(session),
        keep_statements=keep_statements,
        orm_only=orm_only,
        kinds=requested_kinds(
            kinds,
            external_calls=external_calls,
            write_loops=write_loops,
            cartesian_loads=cartesian_loads,
        ),
    )
    start(recorder)
    try:
        yield recorder
    finally:
        stop(recorder)


@contextmanager
def ignore() -> Iterator[None]:
    """Suppress findings for statements issued inside the block.

    The escape hatch for code that is deliberately doing something queryspy
    would otherwise flag - a small admin loop, a migration script, a path where
    the round trips are known and accepted::

        with queryspy.ignore():
            for account in accounts:
                audit(account.owner)

    Queries inside the block are **still counted**. A query that ran, ran, and a
    budget that quietly under-reported would be worse than no budget. Only
    detection is suppressed.

    Blunt by design: there is no per-kind or per-relationship filtering. If you
    want to tolerate specific known findings across a codebase, that is what a
    baseline is for; if you want to tolerate a larger number of round trips, that
    is what ``threshold`` is for.

    Nests, and works whether or not a window is open.
    """
    previous = push_ignore()
    try:
        yield
    finally:
        pop_ignore(previous)


@contextmanager
def assert_num_queries(
    expected: int,
    *,
    session: Session | AsyncSession | None = None,
) -> Iterator[Recorder]:
    """Assert the block issues exactly ``expected`` statements.

    Counts every statement that reached the driver, flushes included - the same
    thing Django's ``assertNumQueries`` counts.
    """
    with record(session=session, keep_statements=True) as recorder:
        yield recorder
    if recorder.query_count != expected:
        raise QueryCountError(
            f"expected exactly {expected} quer{_y(expected)}, got {recorder.query_count}"
            + _detail(recorder)
        )


@contextmanager
def assert_max_queries(
    limit: int,
    *,
    session: Session | AsyncSession | None = None,
) -> Iterator[Recorder]:
    """Assert the block issues no more than ``limit`` statements."""
    with record(session=session, keep_statements=True) as recorder:
        yield recorder
    if recorder.query_count > limit:
        raise QueryCountError(
            f"expected at most {limit} quer{_y(limit)}, got {recorder.query_count}"
            + _detail(recorder)
        )


@contextmanager
def no_n_plus_one(
    *,
    threshold: int = DEFAULT_THRESHOLD,
    session: Session | AsyncSession | None = None,
) -> Iterator[Recorder]:
    """Assert the block triggers no N+1 access pattern."""
    with record(session=session) as recorder:
        yield recorder
    findings = recorder.findings(threshold=threshold)
    if findings:
        raise NPlusOneError("\n\n" + render_findings(findings))


@contextmanager
def no_calls_in_transaction(*, session: Session | AsyncSession | None = None) -> Iterator[Recorder]:
    """Assert the block sends no HTTP request while it holds a transaction open."""
    with record(session=session, kinds=CALL_IN_TRANSACTION) as recorder:
        yield recorder
    findings = [f for f in recorder.findings() if f.kind == CALL_IN_TRANSACTION]
    if findings:
        raise CallInTransactionError("\n\n" + render_findings(findings))


def _y(count: int) -> str:
    return "y" if count == 1 else "ies"


def _detail(recorder: Recorder) -> str:
    """Everything useful we already know, appended to a count failure."""
    parts = [render_timing(recorder.db_duration_ms, recorder.slowest)]
    if recorder.statements:
        parts.append(render_statements(recorder.statements))
    findings = recorder.findings()
    if findings:
        parts.append(render_findings(findings))
    return "\n\n" + "\n\n".join(parts)
