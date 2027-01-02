"""Whose query it is.

A window belongs to the context that opened it. A context variable rather than a module
global, because a module global is correct for tests (one window at a time) and *wrong*
for a concurrent server: interleaved requests would each record every other request's
queries.

``asyncio`` copies the context when a task is created, so a window opened before
``asyncio.gather`` still sees the queries its tasks issue, while a window opened inside
one request stays invisible to every other request. Measured: context variables do
propagate across SQLAlchemy's greenlet bridge, so this holds for async lazy loads too,
which run in a spawned greenlet.

A thread starts with an empty context, though, and a ``ThreadPoolExecutor`` does not
copy one. In a server nobody can say whose work such a thread does. In a test run
there is one test at a time, so a thread that began while the test was running does the
work of that test: the plugin lets its window adopt it. A thread that was there before,
such as one that polls for the whole session, belongs to nobody, unless an event loop
of the test has given it something to do.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from weakref import WeakSet

from ._frames import AppFrame
from ._kinds import KINDS
from ._tasks import answers_in, in_other_threads, loop_run_by, stack

if TYPE_CHECKING:
    from ._recorder import Recorder

__all__ = [
    "Ignore",
    "adopting_threads",
    "close_window",
    "ignores",
    "ignoring",
    "nobody",
    "open_window",
    "windows",
]

_active: ContextVar[tuple[Recorder, ...] | None] = ContextVar("queryspy_active", default=())
"""Recorders collecting in the current context, or ``None`` where nothing is to be
collected, not even for a window that adopts."""


@dataclass(frozen=True)
class Ignore:
    """One ``ignore()`` in the source, which may be entered many times."""

    kinds: frozenset[str]
    frame: AppFrame

    @property
    def is_for_everything(self) -> bool:
        return self.kinds == frozenset(KINDS)


_ignores: ContextVar[tuple[Ignore, ...]] = ContextVar("queryspy_ignores", default=())
"""The ``ignore()`` blocks that are open in this context, the outermost first. A
context variable for the same reason the active set is one: it has to follow the work,
including across SQLAlchemy's greenlet bridge."""


@dataclass(eq=False)
class _Adopter:
    window: tuple[Recorder, ...]
    ignores: list[Ignore] = field(default_factory=list)
    """The same blocks, for the threads that cannot see the variable. Those of every task
    are in here, and they close in any order."""
    paused: int = 0
    others: WeakSet[threading.Thread] = field(
        default_factory=lambda: WeakSet(threading.enumerate())
    )
    """The threads that were there first."""

    def has(self, thread: threading.Thread) -> bool:
        return thread not in self.others or self._gave_out_the_work_here()

    def _gave_out_the_work_here(self) -> bool:
        """Whether this thread works for an event loop that began in the window. Since
        4.17, anyio keeps its threads for whichever loop comes next."""
        loops = {answer.get_loop() for answer in answers_in(stack())}
        if not loops:
            return False
        running = in_other_threads(loop_run_by)
        began = (thread for thread in threading.enumerate() if thread not in self.others)
        return any(running.get(thread.ident or 0) in loops for thread in began)


_adopters: list[_Adopter] = []
"""The windows that take in threads. Only a test run inside a test makes it two."""


def _adopter() -> _Adopter | None:
    """The window that the code running here works for without knowing."""
    if not _adopters or _active.get() != ():
        return None
    adopter = _adopters[-1]
    if adopter.paused or not adopter.has(threading.current_thread()):
        return None
    return adopter


def windows() -> tuple[Recorder, ...]:
    """The recorders that a query sent right here belongs to."""
    active = _active.get()
    if active:
        return active
    adopter = _adopter()
    return () if adopter is None else adopter.window


@contextmanager
def adopting_threads(recorder: Recorder, *, and_this_one: bool = False) -> Iterator[None]:
    """Let ``recorder`` have the queries of every thread that starts in here.

    ``and_this_one`` is for a test that runs in a context older than the window.
    Anything else of that kind, such as a task that polls for the whole session,
    belongs to nobody."""
    adopter = _Adopter((recorder,))
    if and_this_one:
        adopter.others.discard(threading.current_thread())
    _adopters.append(adopter)
    try:
        yield
    finally:
        _adopters.remove(adopter)


def _own() -> tuple[Recorder, ...]:
    return _active.get() or ()


def open_window(recorder: Recorder) -> None:
    _active.set((*_own(), recorder))


def close_window(recorder: Recorder) -> None:
    _active.set(tuple(other for other in _own() if other is not recorder))


@contextmanager
def nobody() -> Iterator[None]:
    """For queries of queryspy's own."""
    token = _active.set(None)
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def outside_the_test() -> Iterator[None]:
    """For what runs while the window of a test is open and is not the test."""
    adopters = _adopters[-1:]
    for adopter in adopters:
        adopter.paused += 1
    try:
        with nobody():
            yield
    finally:
        for adopter in adopters:
            adopter.paused -= 1


def ignores() -> tuple[Ignore, ...]:
    """The ``ignore()`` blocks that a query sent right here is in."""
    adopter = _adopter()
    return (*_ignores.get(), *(() if adopter is None else adopter.ignores))


def _own_adopters() -> list[_Adopter]:
    return [adopter for adopter in _adopters if adopter.window[0] in _own()]


@contextmanager
def ignoring(block: Ignore) -> Iterator[None]:
    previous, adopters = _ignores.get(), _own_adopters()
    _ignores.set((*previous, block))
    for adopter in adopters:
        adopter.ignores.append(block)
    for recorder in windows():
        recorder.entered[block] = None
    try:
        yield
    finally:
        _ignores.set(previous)
        for adopter in adopters:
            adopter.ignores.remove(block)
