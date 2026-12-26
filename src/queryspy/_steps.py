"""Which step of a test a statement belongs to.

A test is a list of things done one after the other: load the page, save, load
the page again. Each runs its queries once, yet over the whole test every one of
them repeats. What separates that from a loop is where the *test function* is:
two calls are two positions in its code, and a loop comes back to one position.

``TestSteps`` finds the frame of the running test function once, then reads its
position at each statement. The position is the bytecode offset and not the line,
so two calls on one line are two steps as well.

The frame has to be looked for in three places, because the statement is often
not issued under it:

* the stack of the thread that runs the test: usually this one, but
  ``TestClient`` runs the app in another while the test waits for the response;
* the parent greenlets: SQLAlchemy runs async statements in a spawned greenlet;
* the tasks of the event loop: middleware may run the app in a task of its own,
  and a framework runs a plain ``def`` endpoint in a worker thread, with an async
  test suspended in another task meanwhile.

Once found, the frame object stays valid wherever its function is running or
suspended, so later statements need no search. When it is not found the step is
``None`` and those statements are grouped together, which is what happened
before steps existed. Steps can therefore only split a group, never make one: a
wrong step may miss a finding, and cannot invent one.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Iterator
from itertools import chain
from types import CodeType, FrameType
from typing import Any

from ._frames import _greenlet_frames, call_path

__all__ = ["TestSteps"]


def _frame_running(code: CodeType, frame: FrameType | None) -> FrameType | None:
    """The frame running ``code`` at or above ``frame``."""
    while frame is not None and frame.f_code is not code:
        frame = frame.f_back
    return frame


def _loop_run_by(frame: FrameType | None) -> asyncio.AbstractEventLoop | None:
    """The event loop a thread is running, read from its stack."""
    while frame is not None:
        loop = frame.f_locals.get("self") if frame.f_code.co_name == "run_forever" else None
        if isinstance(loop, asyncio.AbstractEventLoop):
            return loop
        frame = frame.f_back
    return None


def _suspended_frames(stack: FrameType | None) -> Iterator[FrameType | None]:
    """The frames of every coroutine waiting in an event loop: the one running
    in this thread, or else the one running in the thread ``stack`` belongs to.
    """
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = _loop_run_by(stack)
    for task in () if loop is None else asyncio.all_tasks(loop):
        waiting: Any = task.get_coro()
        while waiting is not None:
            yield getattr(waiting, "cr_frame", None)
            waiting = getattr(waiting, "cr_await", None)


class TestSteps:
    """The position of one test function, created in the thread that runs it."""

    __test__ = False  # not a test class, whatever pytest makes of the name

    def __init__(self, code: CodeType) -> None:
        self._code = code
        self._thread = threading.get_ident()
        self._frame: FrameType | None = None

    def current(self) -> int | None:
        """The step being run now, or ``None`` when the test is out of sight."""
        if self._frame is None:
            self._frame = self._find()
        return None if self._frame is None else self._frame.f_lasti

    def position(self) -> tuple[Any, ...]:
        """The step, and the way from it to the statement being run: a function
        the test calls once may itself do two things one after the other."""
        return (self.current(), *call_path(self._code))

    def close(self) -> None:
        """Let go of the frame, and of every local variable it keeps alive: one of
        them is often the recorder that holds this object."""
        self._frame = None

    def _find(self) -> FrameType | None:
        # Never this function's own frame: a local that refers to it is a cycle,
        # and would keep the test's variables alive until the next collection.
        here = threading.get_ident() == self._thread
        owner = sys._getframe(1) if here else sys._current_frames().get(self._thread)
        for stack in chain((owner,), _greenlet_frames()):
            found = _frame_running(self._code, stack)
            if found is not None:
                return found
        suspended = _suspended_frames(owner)
        return next((f for f in suspended if f is not None and f.f_code is self._code), None)
