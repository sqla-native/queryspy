"""Queries sent from a thread that no context was copied into."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from typing import Any
from weakref import ref

import anyio.to_thread
import pytest

from queryspy import _tasks, ignore, record
from queryspy._steps import TestSteps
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


def _never() -> None:
    raise AssertionError("it waited although the coroutine does")


_WITHOUT_WAITING = SimpleNamespace(get_ident=threading.get_ident, Event=_never)


class _SlowToGiveBack(ThreadPoolExecutor):
    """Its thread is at work before the coroutine that gave it the work is waiting."""

    def submit(self, *args: Any, **options: Any) -> Any:
        answer = super().submit(*args, **options)
        threading.Event().wait(0.05)
        return answer


class _AnswersFirst(ThreadPoolExecutor):
    """The coroutine never waits: the answer is there when it gets the chance."""

    def submit(self, *args: Any, **options: Any) -> Any:
        answer = super().submit(*args, **options)
        answer.result()
        return answer


Given = Callable[[Callable[[], Any]], Awaitable[Any]]


def _in_a_helper(work: Callable[[], Any], give: Given, pool: type[ThreadPoolExecutor]) -> Any:
    async def helper() -> Any:
        return await give(work)

    async def main() -> Any:
        asyncio.get_running_loop().set_default_executor(pool(1))
        # Another task of the loop, which waits for something else.
        other = asyncio.create_task(asyncio.sleep(60))
        await asyncio.sleep(0)
        found = await helper()
        other.cancel()
        return found

    return asyncio.run(main())


def _who_waits(pool: type[ThreadPoolExecutor]) -> list[tuple[str, int]]:
    def work() -> list[tuple[str, int]]:
        waiting = _tasks.waiting_for_this_thread()
        return [(frame.f_code.co_name, frame.f_lasti) for frame in waiting]

    found: list[tuple[str, int]] = _in_a_helper(work, asyncio.to_thread, pool)
    return found


def test_who_waits_for_this_thread() -> None:
    assert [name for name, _ in _who_waits(ThreadPoolExecutor)] == ["to_thread", "helper", "main"]


def test_a_thread_lets_the_coroutine_get_to_where_it_waits() -> None:
    """The place of one that still runs is another, and would make two places of a loop."""
    assert _who_waits(_SlowToGiveBack) == _who_waits(ThreadPoolExecutor)


def test_a_thread_does_not_wait_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_tasks, "_ROUNDS", 2)
    assert _who_waits(_AnswersFirst) == []


def test_nobody_waits_for_a_thread_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """And it does not look for somebody again and again."""
    monkeypatch.setattr(_tasks, "threading", _WITHOUT_WAITING)
    assert _tasks.waiting_for_this_thread() == []
    assert _in_a_thread(_tasks.waiting_for_this_thread) == []


def test_something_else_called_future() -> None:
    def work(future: str) -> list[Any]:
        return _tasks.waiting_for_this_thread()

    assert work("bright") == []


def test_a_task_that_ends_while_it_is_looked_at() -> None:
    async def main() -> asyncio.Task[None]:
        task = asyncio.create_task(asyncio.sleep(0))
        await task
        return task

    assert list(_tasks.frames_of(asyncio.run(main()))) == []


def test_the_stacks_of_the_others_are_not_that_of_this_thread() -> None:
    other = _in_a_thread(lambda: _tasks.in_other_threads(lambda frame: frame.f_code))
    assert threading.get_ident() in other
    assert threading.get_ident() not in _tasks.in_other_threads(lambda _: None)


def test_an_answer_says_which_loop_it_is_of(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_tasks, "loop_run_by", lambda _: None)
    assert _in_a_helper(_names, anyio.to_thread.run_sync, ThreadPoolExecutor)[-1:] == ["main"]


def test_a_thread_that_works_for_a_loop_from_before() -> None:
    """Another thread began in the window, but it does not run that loop."""

    def work(future: asyncio.Future[None]) -> tuple[Any, ...]:
        return windows()

    async def main() -> tuple[Any, ...]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(pool, work, loop.create_future())

    done = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        pool.submit(int).result()
        with record() as window, adopting_threads(window):
            new = threading.Thread(target=done.wait)
            new.start()
            assert asyncio.run(main()) == ()
            done.set()
            new.join()


@pytest.mark.parametrize("give", [asyncio.to_thread, anyio.to_thread.run_sync])
def test_a_thread_waits_no_longer_than_it_has_to(
    monkeypatch: pytest.MonkeyPatch, give: Given
) -> None:
    def work() -> list[str]:
        _tasks.waiting_for_this_thread()
        monkeypatch.setattr(_tasks, "threading", _WITHOUT_WAITING)
        return [frame.f_code.co_name for frame in _tasks.waiting_for_this_thread()]

    assert _in_a_helper(work, give, ThreadPoolExecutor)[-2:] == ["helper", "main"]


class _Job:
    """A worker of the application, with names like those of the standard library."""

    fn = None
    task = None

    def run(self) -> Any:
        return _tasks.waiting_for_this_thread()


def test_a_worker_of_the_application_is_not_one_of_a_pool() -> None:
    assert _Job().run() == []


def test_the_way_from_a_test_to_a_thread() -> None:
    """Only the functions of the project, and nothing above the test."""

    async def the_test(steps: list[TestSteps]) -> list[str]:
        return await between(steps)

    async def between(steps: list[TestSteps]) -> list[str]:
        return await asyncio.to_thread(ask, steps)

    def ask(steps: list[TestSteps]) -> list[str]:
        return [code.co_name for code, _ in steps[0].position().path]

    async def what_runs_it() -> list[str]:
        return await the_test([TestSteps(the_test.__code__, lambda _: False)])

    way = asyncio.run(what_runs_it())
    assert way[way.index("ask") :] == ["ask", "between", "the_test"]


def _names() -> list[str]:
    return [frame.f_code.co_name for frame in _tasks.waiting_for_this_thread()]


def test_a_loop_that_is_not_written_in_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """Such as uvloop. It has no frame on the stack, but ``asyncio.run()`` has."""
    code = asyncio.BaseEventLoop.run_forever.__code__
    monkeypatch.setattr(asyncio.BaseEventLoop.run_forever, "__code__", code.replace(co_name="in_c"))
    for give in (anyio.to_thread.run_sync, asyncio.to_thread):
        assert _in_a_helper(_names, give, ThreadPoolExecutor)[-2:] == ["helper", "main"]


async def _given_by_main() -> list[str]:
    return await asyncio.to_thread(_names)


def test_a_task_that_is_registered_late(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python registers an eager task after its first step."""
    all_tasks = asyncio.all_tasks
    asked = []

    def late(loop: Any = None) -> Any:
        if threading.current_thread() is threading.main_thread():
            return all_tasks(loop)
        asked.append(loop)
        return all_tasks(loop) if len(asked) > 1 else set()

    monkeypatch.setattr(asyncio, "all_tasks", late)
    assert asyncio.run(_given_by_main()) == ["to_thread", "_given_by_main"]


def test_a_loop_that_is_not_seen_at_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stack of another thread can change while it is read."""
    seen = iter([{1: None}])
    look = _tasks.in_other_threads

    def at_first(what: Any) -> Any:
        return next(seen, None) or look(what) if what is _tasks.loop_run_by else look(what)

    monkeypatch.setattr(_tasks, "in_other_threads", at_first)
    assert asyncio.run(_given_by_main()) == ["to_thread", "_given_by_main"]


def test_a_coroutine_that_is_not_there_is_looked_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """It was cancelled, and its thread goes on with many queries."""
    looks: list[Any] = []
    monkeypatch.setattr(_tasks, "_LOOKS", 3)
    monkeypatch.setattr(_tasks, "_way_to", lambda *_: looks.append(1))

    async def main() -> list[list[str]]:
        return await asyncio.to_thread(lambda: [_names() for _ in range(5)])

    for turn in (1, 2):
        assert asyncio.run(main()) == [[]] * 5
        assert len(looks) == 3 * turn


def test_a_function_that_blocks_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """It holds what it gave away under the same name, and never gets to an ``await``."""
    monkeypatch.setattr(_tasks, "threading", _WITHOUT_WAITING)

    def blocks(func_call: Callable[[], list[str]]) -> list[str]:
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(func_call).result()

    def asks_in_a_context() -> list[str]:
        return blocks(partial(contextvars.copy_context().run, _names))

    async def main() -> list[str]:
        return [*blocks(_names), *asks_in_a_context()]

    monkeypatch.setattr(_tasks, "_LOOKS", 0)
    assert asyncio.run(main()) == []


async def _generates() -> AsyncIterator[list[str]]:
    yield await asyncio.to_thread(_names)


@asynccontextmanager
async def _opens() -> AsyncIterator[list[str]]:
    yield await asyncio.to_thread(_names)


class _Awaitable:
    def __await__(self) -> Any:
        return self.ask().__await__()

    async def ask(self) -> list[str]:
        return await asyncio.to_thread(_names)


class _ByHand:
    def __await__(self) -> Any:
        return (yield from _Awaitable().ask().__await__())


async def _over_a_generator() -> list[str]:
    async for names in _generates():
        found = names
    return found


async def _in_a_context() -> list[str]:
    async with _opens() as names:
        return names


async def _an_object() -> list[str]:
    names: list[str] = await _Awaitable()
    return names


async def _an_object_by_hand() -> list[str]:
    names: list[str] = await _ByHand()
    return names


@pytest.mark.parametrize(
    ("ask", "between"),
    [
        (_over_a_generator, ["_generates"]),
        (_in_a_context, ["_opens", "__aenter__"]),
        (_an_object, ["ask"]),
        (_an_object_by_hand, ["ask", "__await__"]),
    ],
)
def test_what_waits_is_not_always_a_coroutine(
    ask: Callable[[], Coroutine[Any, Any, list[str]]], between: list[str]
) -> None:
    assert asyncio.run(ask()) == ["to_thread", *between, ask.__name__]


class _Thing:
    """Something of the application that a weak reference can point to."""


@pytest.fixture
def no_collection() -> Iterator[None]:
    gc.collect()
    gc.disable()
    yield
    gc.enable()


def _is_kept_alive_by(look: Callable[[], object]) -> bool:
    def ask() -> ref[_Thing]:
        thing = _Thing()
        look()
        return ref(thing)

    return ask()() is not None


@pytest.mark.usefixtures("no_collection")
@pytest.mark.parametrize("give", [asyncio.to_thread, anyio.to_thread.run_sync])
def test_looking_around_keeps_nothing_alive(give: Given) -> None:
    """A session asks again for an object that is gone. A cycle through a frame would keep
    the variables of the application, and so change which queries it sends."""
    steps = TestSteps(_in_a_helper.__code__, lambda _: False)

    async def in_the_loop() -> bool:
        return _is_kept_alive_by(steps.position)

    assert not _in_a_helper(lambda: _is_kept_alive_by(steps.position), give, ThreadPoolExecutor)
    assert not asyncio.run(in_the_loop())


def test_a_thread_that_runs_a_loop_is_given_nothing() -> None:
    """``run_until_complete()`` has something called ``future`` too, and a task of the
    loop may wait for it under that name."""

    async def waits(future: asyncio.Future[Any]) -> None:
        await asyncio.wait([future])

    async def main() -> list[Any]:
        task = asyncio.current_task()
        assert task is not None
        other = asyncio.create_task(waits(task))
        await asyncio.sleep(0)
        found = _tasks.waiting_for_this_thread()
        other.cancel()
        return found

    assert asyncio.run(main()) == []


@pytest.mark.usefixtures("no_collection")
def test_a_thread_from_before_keeps_nothing_alive() -> None:
    def work(future: asyncio.Future[None]) -> bool:
        return _is_kept_alive_by(windows)

    async def main() -> bool:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(pool, work, loop.create_future())

    with ThreadPoolExecutor(1) as pool:
        pool.submit(int).result()
        with record() as window, adopting_threads(window):
            assert not asyncio.run(main())
