"""What a test has going on at the same time.

A test of concurrent requests sends them from one place, all at once::

    await asyncio.gather(*(client.get(f"/orders/{id}") for id in ids))

Every request runs the queries of the endpoint, and nothing in the application repeats
them. Where the test is does not tell the requests apart, because it waits for all of
them in one place. Two other things do:

* **the request.** A server hands each one to the application as a mapping of its own,
  the ``scope`` of ASGI or the ``environ`` of WSGI. Both are standards, and the
  functions between the server and the endpoint name the argument after them. The
  outermost one counts: what an application asks of another, or of itself, is a part
  of the request it is answering;
* **the task**, for a test that calls the application without a request. Only a task
  that the test itself waits for: one that the application started to do its work in
  pieces is where many an N+1 is.

What is not recognised counts together, as if none of this were here. Neither of the
two can report anything new, because telling things apart only makes groups smaller.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from functools import lru_cache
from itertools import chain
from types import CodeType, FrameType
from typing import Any
from weakref import WeakKeyDictionary

from ._frames import _greenlet_frames, is_library_code
from ._tasks import frames_of, loop_run_by

__all__ = ["Askers"]

_REQUESTS = {
    "scope": frozenset({"type", "path", "headers"}),
    "environ": frozenset({"REQUEST_METHOD", "wsgi.input"}),
}
"""What a request is called, and some of what the standard says is in it."""

_WORKER = "worker"
"""What anyio calls the thread that it has given a function to. Starlette and FastAPI
run a plain ``def`` endpoint that way."""


@lru_cache(maxsize=4096)
def _names_in(code: CodeType) -> frozenset[str]:
    """Which of the names looked for here a function has."""
    names = {*code.co_varnames, *code.co_cellvars, *code.co_freevars}
    return frozenset(names & {*_REQUESTS, _WORKER})


def _requests_in(frames: Iterable[FrameType]) -> Iterator[Any]:
    for frame in frames:
        for name in _names_in(frame.f_code) & _REQUESTS.keys():
            value = frame.f_locals.get(name)
            if isinstance(value, dict) and value.keys() >= _REQUESTS[name]:
                yield value


def _stack() -> Iterator[FrameType]:
    """Every frame above this one, those of the parent greenlets included."""
    for start in chain((sys._getframe(1),), _greenlet_frames()):
        frame = start
        while frame is not None:
            yield frame
            frame = frame.f_back


def _is_run_by(thread: threading.Thread, frame: FrameType) -> bool:
    """Whether a coroutine waits for what it has given ``thread`` to do. A thread may be
    busy for the next request before the coroutine of the last one has woken up. That one
    still names the thread, and what it waited for is there."""
    if _WORKER not in _names_in(frame.f_code) or frame.f_locals.get(_WORKER) is not thread:
        return False
    answer = frame.f_locals.get("future")
    return not (isinstance(answer, asyncio.Future) and answer.done())


def _request_that_waits_for(thread: threading.Thread) -> Any:
    """The request whose endpoint this thread runs, by the coroutine that waits for it."""
    loops = {loop_run_by(stack) for stack in sys._current_frames().values()} - {None}
    for loop in loops:
        for task in asyncio.all_tasks(loop):
            frames = list(frames_of(task))
            if any(_is_run_by(thread, frame) for frame in frames):
                return next(_requests_in(frames), None)
    return None


def _request() -> Any:
    """The request being answered here, or ``None``."""
    on_the_way = list(_requests_in(_stack()))
    # The outermost comes last.
    return on_the_way[-1] if on_the_way else _request_that_waits_for(threading.current_thread())


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _waited_for(task: asyncio.Task[Any], frames: list[FrameType]) -> Iterator[Any]:
    """What a task waits for: another one, or all of a ``gather()``, a ``wait()`` or a task
    group. ``asyncio`` has no function for it before Python 3.14, so this reads what each
    of them keeps. An application may have the same names for things of its own."""
    future = getattr(task, "_fut_waiter", None)
    yield future
    kept = [getattr(future, "_children", None)]
    for frame in frames:
        match frame.f_code.co_name:
            case "__aexit__":
                kept.append(getattr(frame.f_locals.get("self"), "_tasks", None))
            case "wait":
                kept.append(frame.f_locals.get("fs"))
            case "wait_for":  # a task of its own on Python 3.11
                yield frame.f_locals.get("fut")
    for several in kept:
        if isinstance(several, (list, set)):
            yield from several


class Askers:
    """Tells apart what a test has asked for at the same time, by a number for each."""

    def __init__(self, is_test_code: Callable[[CodeType], bool]) -> None:
        self._is_test_code = is_test_code
        self._requests: dict[int, Any] = {}
        """By ``id()``, and kept, so that no other one gets the same."""
        self._tasks: WeakKeyDictionary[asyncio.Task[Any], int] = WeakKeyDictionary()
        self._count = 0

    def current(self, *, in_a_task: bool = False) -> int | None:
        """What the statement being run is for, or ``None`` when nothing says, or when it
        was to be asked only ``in_a_task`` and there is none."""
        task = _current_task()
        if in_a_task and task is None:
            return None
        request = _request()
        if request is not None:
            self._requests[id(request)] = request
            return id(request)
        if task is None:
            return None
        if task not in self._tasks and self._is_waited_for_by_the_test(task):
            self._count -= 1  # below zero, where no ``id()`` is
            self._tasks[task] = self._count
        return self._tasks.get(task)

    def _is_waited_for_by_the_test(
        self, task: asyncio.Task[Any], seen: frozenset[asyncio.Task[Any]] = frozenset()
    ) -> bool:
        seen |= {task}
        for other in asyncio.all_tasks() - seen:
            frames = list(frames_of(other))
            if any(waited is task for waited in _waited_for(other, frames)):
                own = [frame.f_code for frame in frames if not is_library_code(frame.f_code)]
                if own:
                    return self._is_test_code(own[-1])
                # A task that a library put in between.
                return self._is_waited_for_by_the_test(other, seen)
        return False
