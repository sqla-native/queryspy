"""What waits in an event loop, and where."""

from __future__ import annotations

import asyncio
import gc
import inspect
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextvars import Context
from functools import partial
from itertools import chain
from types import AsyncGeneratorType, CoroutineType, FrameType, GeneratorType
from typing import Any, TypeVar
from weakref import WeakSet

from ._frames import _greenlet_frames

__all__ = [
    "answers_in",
    "frames_of",
    "in_other_threads",
    "loop_run_by",
    "stack",
    "suspended_frames",
    "tasks_seen_from",
    "waiting_for_this_thread",
]

_ANSWER = "future"
"""What anyio calls the answer that a coroutine waits for when it has given a function to
a thread. The thread has it under the same name. Starlette and FastAPI run a plain
``def`` endpoint that way."""

_CALL = "func_call"
"""What ``asyncio.to_thread()`` calls the function it has given to a thread."""

_POOL = "concurrent.futures.thread"
"""The module whose threads run that function."""

_ROUNDS = 1_000
"""How often to look again, a millisecond apart, before a thread goes on without."""

_LOOKS = 20
"""The same for a coroutine that is not found, which may have been cancelled."""

_not_found: WeakSet[Any] = WeakSet()
"""What no coroutine waits for, so that every query of a thread does not look for it."""

_FRAME_AND_BELOW: dict[type, tuple[str, str]] = {
    CoroutineType: ("cr_frame", "cr_await"),
    GeneratorType: ("gi_frame", "gi_yieldfrom"),
    AsyncGeneratorType: ("ag_frame", "ag_await"),
}
"""What waits, and where it says in which place and for what."""

_T = TypeVar("_T")


def _upwards(frame: FrameType | None) -> Iterator[FrameType]:
    while frame is not None:
        yield frame
        frame = frame.f_back


def stack() -> Iterator[FrameType]:
    """Every frame above this one, those of the parent greenlets included."""
    for start in chain((sys._getframe(1),), _greenlet_frames()):
        yield from _upwards(start)


def in_other_threads(look: Callable[[FrameType], _T]) -> dict[int, _T]:
    """What ``look`` finds on the stack of every other thread, by the number of the thread.

    The stack of this one is left out. A variable that refers to the frame it is in is a
    cycle: it would keep everything above alive until the next collection, and an object
    that is still there is one that a session does not load again.
    """
    stacks = sys._current_frames()
    stacks.pop(threading.get_ident(), None)
    return {thread: look(frame) for thread, frame in stacks.items()}


def answers_in(frames: Iterable[FrameType]) -> Iterator[asyncio.Future[Any]]:
    """What a thread is working out for a coroutine, or what a coroutine waits for."""
    for frame in frames:
        if _ANSWER in frame.f_code.co_varnames:
            answer = frame.f_locals.get(_ANSWER)
            if isinstance(answer, asyncio.Future):
                yield answer


def loop_run_by(start: FrameType | None) -> asyncio.AbstractEventLoop | None:
    """The event loop a thread is running, read from its stack. One that is not written in
    Python, such as uvloop, has no frame there, but ``asyncio.run()`` has."""
    for frame in _upwards(start):
        if frame.f_code.co_name in ("run_forever", "run"):
            runs = frame.f_locals.get("self")
            loop = getattr(runs, "_loop", None) if isinstance(runs, asyncio.Runner) else runs
            if isinstance(loop, asyncio.AbstractEventLoop):
                return loop
    return None


def tasks_seen_from(stack: FrameType | None) -> set[asyncio.Task[Any]]:
    """The tasks of the event loop running in this thread, or else of the one running
    in the thread ``stack`` belongs to."""
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = loop_run_by(stack)
    return set() if loop is None else asyncio.all_tasks(loop)


def _with_a_frame(waiting: Any) -> Any:
    """What waits. ``async for``, ``async with`` and ``__await__()`` can put an object in
    between that does not say what it is for."""
    if waiting is None or type(waiting) in _FRAME_AND_BELOW:
        return waiting
    return next(
        (each for each in gc.get_referents(waiting) if type(each) in _FRAME_AND_BELOW), None
    )


def frames_of(task: asyncio.Task[Any]) -> Iterator[FrameType]:
    """Where a task waits: the frame of each coroutine, from the outermost inwards."""
    waiting = _with_a_frame(task.get_coro())
    while waiting is not None:
        frame, below = _FRAME_AND_BELOW[type(waiting)]
        place = getattr(waiting, frame)
        if place is not None:
            yield place
        waiting = _with_a_frame(getattr(waiting, below))


def suspended_frames(stack: FrameType | None) -> Iterator[FrameType]:
    """The frames of every coroutine waiting in the event loop seen from ``stack``."""
    for task in tasks_seen_from(stack):
        yield from frames_of(task)


def _given_to_this_thread() -> Any:
    """What this thread has to do for a coroutine, as something that both of them hold.

    Not a generator: ``stack()`` begins at the frame that asks it, and two generators that
    stop halfway would keep each other, with every frame above, until the next collection.
    """
    for frame in stack():
        answer = next(answers_in((frame,)), None)
        if answer is not None:
            return answer
        if frame.f_code.co_name == "run" and frame.f_globals.get("__name__") == _POOL:
            item = frame.f_locals.get("self")
            # Python 3.14 keeps the function together with its arguments.
            given = getattr(item, "fn", None) or getattr(item, "task", (None,))[0]
            # What ``submit()`` and ``run_in_executor()`` are given has no such wrapper.
            if isinstance(given, partial) and isinstance(
                getattr(given.func, "__self__", None), Context
            ):
                return given
    return None


def _holds(frame: FrameType, given: Any) -> bool:
    code = frame.f_code
    return bool(code.co_flags & inspect.CO_COROUTINE) and any(
        name in code.co_varnames and frame.f_locals.get(name) is given for name in (_ANSWER, _CALL)
    )


def _is_about_to_wait(given: Any) -> bool:
    """Whether the coroutine that gave ``given`` away is still running, in its own thread."""
    return any(
        in_other_threads(
            lambda start: any(_holds(frame, given) for frame in _upwards(start))
        ).values()
    )


def _loops_for(given: Any) -> set[asyncio.AbstractEventLoop]:
    """Where the coroutine that gave ``given`` away can be. Only an answer says which."""
    if isinstance(given, asyncio.Future):
        return {given.get_loop()}
    return {loop for loop in in_other_threads(loop_run_by).values() if loop is not None}


def _way_to(given: Any, loops: Iterable[asyncio.AbstractEventLoop]) -> list[FrameType]:
    for task in chain.from_iterable(asyncio.all_tasks(loop) for loop in loops):
        frames = list(frames_of(task))
        if any(_holds(frame, given) for frame in frames):
            return frames[::-1]
    return []


def waiting_for_this_thread() -> list[FrameType]:
    """The coroutines that wait for what this thread does, innermost first.

    ``asyncio.to_thread()`` and anyio, which Starlette and FastAPI use, both wait as soon
    as they have given the function away. A new thread may still be faster. It lets them
    get there, because the place of a coroutine that runs is not the place where it waits,
    and a loop has to come back to one place.
    """
    # A thread that runs a loop was given nothing. ``run_until_complete()`` has a
    # ``future`` as well, which is its task.
    given = None
    if asyncio._get_running_loop() is None:
        given = _given_to_this_thread()
    if given is None:
        return []
    rounds = iter(range(_ROUNDS))
    while next(rounds, None) is not None and _is_about_to_wait(given):
        threading.Event().wait(0.001)
    # An eager task is for a moment neither running nor among the tasks of its loop, and a
    # stack that changes while it is read can seem to have no loop.
    for _ in range(0 if given in _not_found else _LOOKS):
        if found := _way_to(given, _loops_for(given)):
            return found
        threading.Event().wait(0.001)
    _not_found.add(given)
    return []
