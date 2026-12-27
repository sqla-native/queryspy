"""The public API: context managers, and the exceptions they raise.

All the assertions raise subclasses of ``AssertionError`` so pytest renders them
the same way it renders a failed ``assert``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from itertools import pairwise
from typing import TYPE_CHECKING

from ._detect import DEFAULT_THRESHOLD
from ._frames import written_at
from ._growth import grown
from ._kinds import (
    BLOCKING_QUERY,
    CALL_IN_TRANSACTION,
    CARTESIAN_LOAD,
    KINDS,
    MISSING_INDEX,
    N_PLUS_ONE_KINDS,
    UNUSED_COLUMN,
    UNUSED_EAGER_LOAD,
    WRITE_LOOP,
    parse_kinds,
    requested_kinds,
)
from ._recorder import Recorder, _resolve_session, start, stop
from ._report import render_findings, render_growth, render_statements, render_timing
from ._windows import Ignore, pop_ignore, push_ignore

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
    "QueryGrowthError",
    "QuerySpyError",
    "UnusedColumnError",
    "UnusedEagerLoadError",
    "assert_constant_queries",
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


class QueryGrowthError(QuerySpyError):
    """More data made the same code send more queries."""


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


def ignore(*kinds: str) -> AbstractContextManager[None]:
    """Suppress findings for statements issued inside the block.

    The escape hatch for code that is deliberately doing something queryspy
    would otherwise flag - a small admin loop, a migration script, a path where
    the round trips are known and accepted::

        with queryspy.ignore("lazy_load"):
            for account in accounts:
                audit(account.owner)

    ``kinds`` names what to suppress, with the names that ``queryspy_fail_on`` takes.
    Anything else in the block is still reported, so name them: a block that ignores
    everything also hides the next mistake. Without a name it is everything.

    Queries inside the block are **still counted**. A query that ran, ran, and a
    budget that quietly under-reported would be worse than no budget. Only
    detection is suppressed.

    A pytest run of the whole suite says which blocks did not suppress anything. If you
    want to tolerate specific known findings across a codebase, that is what a
    baseline is for; if you want to tolerate a larger number of round trips, that
    is what ``threshold`` is for.

    Nests, and works whether or not a window is open.
    """
    named = parse_kinds(kinds) if kinds else frozenset(KINDS)
    if not named:
        raise ValueError("ignore() needs a kind to ignore; leave the name out for every kind")
    return _ignoring(Ignore(named, written_at()))


@contextmanager
def _ignoring(block: Ignore) -> Iterator[None]:
    previous = push_ignore(block)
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


Measured = Callable[[], AbstractContextManager[Recorder]]


@contextmanager
def assert_constant_queries() -> Iterator[Measured]:
    """Assert that more data does not mean more queries.

    Measure the same work with a little data and then with more::

        with assert_constant_queries() as measured:
            with measured():
                list_users(session)
            add_users(session, 5)
            with measured():
                list_users(session)

    Each measured block is compared with the one before. A statement fails the
    assertion if it ran more often, or twice where it did not run at all. A list of
    keys in an ``IN`` may grow, and so may the rows of an ``INSERT``.

    This needs no threshold and no guess about what a loop is for, so it also finds
    what a single run cannot tell. It costs a test that adds data, and what it
    proves is only about the code between the two.

    What an ``ignore()`` block sends is left out.
    """
    runs: list[Recorder] = []

    @contextmanager
    def measured() -> Iterator[Recorder]:
        with record(keep_statements=True) as recorder:
            yield recorder
        runs.append(recorder)

    yield measured
    if len(runs) < 2:
        raise QuerySpyError("there is nothing to compare: measure the same work twice or more")
    if not any(recorder.statements for recorder in runs):
        raise QuerySpyError("no measured block sent a query, so this proves nothing")
    for before, after in pairwise(runs):
        growths = grown(before.statements, after.statements)
        if growths:
            raise QueryGrowthError(
                f"queries grew with the data: {before.query_count}, then {after.query_count}\n\n"
                + render_growth(growths, after.findings())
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
