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
such as one that polls for the whole session, belongs to nobody.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from weakref import WeakSet

if TYPE_CHECKING:
    from ._recorder import Recorder

__all__ = [
    "adopting_threads",
    "close_window",
    "is_ignoring",
    "nobody",
    "open_window",
    "pop_ignore",
    "push_ignore",
    "windows",
]

_active: ContextVar[tuple[Recorder, ...] | None] = ContextVar("queryspy_active", default=())
"""Recorders collecting in the current context, or ``None`` where nothing is to be
collected, not even for a window that adopts."""

_ignore_depth: ContextVar[int] = ContextVar("queryspy_ignore_depth", default=0)
"""How many nested ``ignore()`` blocks are open in this context.

A depth rather than a flag so nesting composes, and a context variable for the
same reason the active set is one: it has to follow the work, including across
SQLAlchemy's greenlet bridge.
"""


@dataclass(eq=False)
class _Adopter:
    window: tuple[Recorder, ...]
    ignoring: int = 0
    """The same depth, for the threads that cannot see the variable."""
    paused: int = 0
    others: WeakSet[threading.Thread] = field(
        default_factory=lambda: WeakSet(threading.enumerate())
    )
    """The threads that were there first."""


_adopters: list[_Adopter] = []
"""The windows that take in threads. Only a test run inside a test makes it two."""


def _adopter() -> _Adopter | None:
    """The window that the code running here works for without knowing."""
    if not _adopters or _active.get() != ():
        return None
    adopter = _adopters[-1]
    if adopter.paused or threading.current_thread() in adopter.others:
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


def is_ignoring() -> bool:
    adopter = _adopter()
    return _ignore_depth.get() > 0 or (adopter is not None and adopter.ignoring > 0)


def _ignore_for_threads(step: int) -> None:
    for adopter in _adopters:
        if adopter.window[0] in _own():
            adopter.ignoring += step


def push_ignore() -> int:
    previous = _ignore_depth.get()
    _ignore_depth.set(previous + 1)
    _ignore_for_threads(1)
    return previous


def pop_ignore(previous: int) -> None:
    _ignore_depth.set(previous)
    _ignore_for_threads(-1)
