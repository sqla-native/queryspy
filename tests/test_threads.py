"""Queries sent from a thread that no context was copied into."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from queryspy import ignore, record
from queryspy._windows import adopting_threads, ignores, windows

from .test_plugin import make_shop


def _in_a_thread(work: Callable[[], Any]) -> Any:
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(work).result()


def test_a_window_does_not_reach_into_threads_by_itself() -> None:
    """In a server, nobody can say whose request a thread works for."""
    with record() as window:
        assert windows() == (window,)
        assert _in_a_thread(windows) == ()


def test_a_window_that_adopts_them() -> None:
    with record() as window:
        with adopting_threads(window):
            assert _in_a_thread(windows) == (window,)
            assert _in_a_thread(lambda: _in_a_thread(windows)) == (window,)
        assert _in_a_thread(windows) == ()


def test_a_thread_that_was_there_first_is_nobody_s() -> None:
    with ThreadPoolExecutor(1) as pool:
        pool.submit(int).result()
        with record() as window, adopting_threads(window):
            assert pool.submit(windows).result() == ()
            assert _in_a_thread(windows) == (window,)


def _ask_through(pool: ThreadPoolExecutor) -> tuple[Any, ...]:
    """What a thread of ``pool`` sees when an event loop gives it a function, as anyio
    does: both have the answer under the name ``future``."""

    def work(future: asyncio.Future[None]) -> tuple[Any, ...]:
        assert not future.done()
        return windows()

    async def main() -> tuple[Any, ...]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(pool, work, loop.create_future())

    return asyncio.run(main())


def test_a_thread_that_was_there_first_may_work_for_the_window() -> None:
    """anyio keeps the threads of one test for the endpoints of the next."""
    with ThreadPoolExecutor(1) as pool, ThreadPoolExecutor(1) as older_loops:
        pool.submit(int).result()
        older_loops.submit(int).result()
        with record() as window, adopting_threads(window):
            assert _in_a_thread(lambda: _ask_through(pool)) == (window,)
            assert older_loops.submit(_ask_through, pool).result() == ()


def test_a_thread_left_over_is_not_taken_in_by_the_next_window() -> None:
    with ThreadPoolExecutor(1) as pool:
        with record() as first, adopting_threads(first):
            assert pool.submit(windows).result() == (first,)
        with record() as second, adopting_threads(second):
            assert pool.submit(windows).result() == ()


def test_a_context_that_is_older_than_the_window_is_nobody_s() -> None:
    """Such as that of a task that polls for as long as the session lasts."""
    older = contextvars.copy_context()
    with record() as window:
        with adopting_threads(window):
            assert older.run(windows) == ()
        with adopting_threads(window, and_this_one=True):
            assert older.run(windows) == (window,)
            assert windows() == (window,)


def test_the_innermost_adopts() -> None:
    with (
        record() as outer,
        adopting_threads(outer),
        record() as inner,
        adopting_threads(inner),
    ):
        assert _in_a_thread(windows) == (inner,)


def test_a_thread_with_a_window_of_its_own_keeps_to_it() -> None:
    def work() -> bool:
        with record() as own:
            return windows() == (own,)

    with record() as window, adopting_threads(window):
        assert _in_a_thread(work)


def test_ignoring_reaches_the_threads_of_the_window() -> None:
    with record() as window, adopting_threads(window):
        assert not _in_a_thread(ignores)
        with ignore():
            assert _in_a_thread(ignores)
            with ignore():
                assert _in_a_thread(ignores)
            assert _in_a_thread(ignores)
        assert not _in_a_thread(ignores)


def test_blocks_of_two_tasks_that_overlap() -> None:
    """The one that opened first closes first, and only that one is over."""

    async def block(kind: str, opened: asyncio.Event, close: asyncio.Event) -> None:
        with ignore(kind):
            opened.set()
            await close.wait()

    async def main() -> list[list[str]]:
        seen = []
        tasks, closes = [], []
        for kind in ("lazy_load", "repeated_statement"):
            opened, close = asyncio.Event(), asyncio.Event()
            tasks.append(asyncio.create_task(block(kind, opened, close)))
            closes.append(close)
            await opened.wait()
            seen.append(_ignored_in_a_thread())
        for task, close in zip(tasks, closes, strict=True):
            close.set()
            await task
            seen.append(_ignored_in_a_thread())
        return seen

    with record() as window, adopting_threads(window):
        assert asyncio.run(main()) == [
            ["lazy_load"],
            ["lazy_load", "repeated_statement"],
            ["repeated_statement"],
            [],
        ]


def _ignored_in_a_thread() -> list[str]:
    return [kind for block in _in_a_thread(ignores) for kind in block.kinds]


def test_a_block_that_was_open_before_the_window_takes_in_threads() -> None:
    """It was never handed to them, so there is nothing to take back."""
    with record() as window:
        block = ignore("lazy_load")
        block.__enter__()
        with adopting_threads(window):
            block.__exit__(None, None, None)
            with ignore("column_load"):
                assert _ignored_in_a_thread() == ["column_load"]


def test_ignoring_in_a_thread_stays_there() -> None:
    entered, leave = threading.Event(), threading.Event()

    def ignoring() -> bool:
        with ignore():
            entered.set()
            leave.wait(5)
            return ignores()

    with record() as window, adopting_threads(window), ThreadPoolExecutor(2) as pool:
        first = pool.submit(ignoring)
        assert entered.wait(5)
        assert not pool.submit(ignores).result()
        assert not ignores()
        leave.set()
        assert first.result()


def test_without_any_window_nothing_is_ignored_for_threads() -> None:
    with ignore():
        assert ignores()
        assert not _in_a_thread(ignores)


# ------------------------------------------------------------------------ in the plugin


THREADED = """
from concurrent.futures import ThreadPoolExecutor

import pytest
from shop import *
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

POOL = ThreadPoolExecutor(1)


@pytest.fixture
def bind():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return engine


def names(bind):
    def name(number):
        with Session(bind) as own:
            return own.scalar(select(User.name).where(User.id == number))

    # One, because they share a connection, which takes no two at once.
    with ThreadPoolExecutor(1) as pool:
        return list(pool.map(name, range(4)))


def test_loop(bind):
    names(bind)


@pytest.mark.queryspy(max_queries=3, allow_n_plus_one=True)
def test_budget(bind):
    names(bind)
"""


def test_a_test_owns_the_threads_it_starts(pytester: pytest.Pytester) -> None:
    make_shop(pytester)
    pytester.makepyfile(THREADED)
    result = pytester.runpytest_subprocess("-p", "no:asyncio", "--queryspy-strict")
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(["*4 identical queries*", "*expected at most 3 queries, got 4*"])
