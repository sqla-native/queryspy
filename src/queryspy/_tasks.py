"""What waits in an event loop, and where."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterable, Iterator
from itertools import chain
from types import FrameType
from typing import Any

from ._frames import _greenlet_frames

__all__ = [
    "answers_in",
    "frames_of",
    "loop_run_by",
    "stack",
    "suspended_frames",
    "tasks_seen_from",
]

_ANSWER = "future"
"""What anyio calls the answer that a coroutine waits for when it has given a function to
a thread. The thread has it under the same name. Starlette and FastAPI run a plain
``def`` endpoint that way."""


def stack() -> Iterator[FrameType]:
    """Every frame above this one, those of the parent greenlets included."""
    for start in chain((sys._getframe(1),), _greenlet_frames()):
        frame = start
        while frame is not None:
            yield frame
            frame = frame.f_back


def answers_in(frames: Iterable[FrameType]) -> Iterator[asyncio.Future[Any]]:
    """What a thread is working out for a coroutine, or what a coroutine waits for."""
    for frame in frames:
        if _ANSWER in frame.f_code.co_varnames:
            answer = frame.f_locals.get(_ANSWER)
            if isinstance(answer, asyncio.Future):
                yield answer


def loop_run_by(frame: FrameType | None) -> asyncio.AbstractEventLoop | None:
    """The event loop a thread is running, read from its stack."""
    while frame is not None:
        loop = frame.f_locals.get("self") if frame.f_code.co_name == "run_forever" else None
        if isinstance(loop, asyncio.AbstractEventLoop):
            return loop
        frame = frame.f_back
    return None


def tasks_seen_from(stack: FrameType | None) -> set[asyncio.Task[Any]]:
    """The tasks of the event loop running in this thread, or else of the one running
    in the thread ``stack`` belongs to."""
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = loop_run_by(stack)
    return set() if loop is None else asyncio.all_tasks(loop)


def frames_of(task: asyncio.Task[Any]) -> Iterator[FrameType]:
    """Where a task waits: the frame of each coroutine, from the outermost inwards."""
    waiting: Any = task.get_coro()
    while waiting is not None:
        frame = getattr(waiting, "cr_frame", None)
        if frame is not None:
            yield frame
        waiting = getattr(waiting, "cr_await", None)


def suspended_frames(stack: FrameType | None) -> Iterator[FrameType]:
    """The frames of every coroutine waiting in the event loop seen from ``stack``."""
    for task in tasks_seen_from(stack):
        yield from frames_of(task)
