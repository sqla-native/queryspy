"""App-frame attribution.

A query count is nearly worthless on its own; "which line of *your* code caused
this" is the whole value. We walk the live stack and return the first frame that
is neither SQLAlchemy's, nor ours, nor the standard library's.

Async needs a second step. SQLAlchemy runs an async lazy load inside a spawned
greenlet whose stack contains no application frames at all - only
``strategies.py``, ``session.py`` and friends. The caller's frames live on the
*parent* greenlet, so when the ordinary walk comes up empty we hop up the
greenlet chain and walk again. Without this, the single most common async N+1
(``await obj.awaitable_attrs.items`` in a loop) reports with no source line.
"""

from __future__ import annotations

import os
import sys
import sysconfig
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import chain
from types import CodeType, FrameType

__all__ = [
    "AppFrame",
    "call_path",
    "calling_frame",
    "capture_app_frame",
    "direct_caller",
    "written_at",
]

# Walking the whole stack on every query is the single largest cost in the hot
# path, so cap it. Real application stacks put the offending line well within
# this many frames of the SQLAlchemy call.
_MAX_DEPTH = 40

# Python 3.11 runs a list, dict or set comprehension in a frame of its own; 3.12
# inlined them into the function that holds them (PEP 709). The function is part
# of a baseline entry's identity, so a finding names the holder on every version.
# A generator expression keeps its own frame everywhere, and so its own name.
_COMPREHENSIONS = frozenset({"<listcomp>", "<dictcomp>", "<setcomp>"})

_INSTALL_PATH_KEYS = frozenset({"stdlib", "platstdlib", "purelib", "platlib"})

_ROOTS: tuple[str, ...] | None = None
_PLUMBING: tuple[str, ...] | None = None
_PLUMBING_VERDICTS: dict[str, bool] = {}
"""Filename to "is plumbing", so each file pays for ``abspath`` once. The walk
runs for every statement executed while a window is open, the ORM's included."""

# The parts of SQLAlchemy a statement passes through between a call to
# ``Connection.execute`` (or ``AsyncConnection.execute``) and the
# ``before_execute`` event. Measured on 2.0 and 2.1; see ``direct_caller``.
_PLUMBING_PATHS = (
    os.path.join("engine", "base.py"),
    os.path.join("engine", "events.py"),
    "event" + os.sep,
    "sql" + os.sep,
    "util" + os.sep,
    os.path.join("ext", "asyncio", "engine.py"),
    os.path.join("ext", "asyncio", "result.py"),
)


@dataclass(frozen=True)
class AppFrame:
    """A single source location in the user's own code."""

    filename: str
    lineno: int
    function: str

    def __str__(self) -> str:
        return f"{self.filename}:{self.lineno} in {self.function}()"


def relative_to(path: str, root: str | None) -> str:
    """A path the way it is in the repository, whatever machine the run was on."""
    if root is None:
        return path
    try:
        return os.path.relpath(path, root)
    except ValueError:  # pragma: no cover - only on Windows across drives
        return path


def _library_roots() -> tuple[str, ...]:
    """Directories whose frames are never the user's code."""
    import sqlalchemy

    import queryspy

    roots = [
        os.path.dirname(os.path.abspath(sqlalchemy.__file__)),
        os.path.dirname(os.path.abspath(queryspy.__file__)),
    ]
    # Intersecting the key sets rather than testing each key keeps this total:
    # an unusual sysconfig scheme drops out silently instead of taking a branch
    # that no test on a normal interpreter could ever cover.
    paths = sysconfig.get_paths()
    roots.extend(os.path.abspath(paths[key]) for key in _INSTALL_PATH_KEYS & paths.keys())
    return tuple(dict.fromkeys(roots))


def _roots() -> tuple[str, ...]:
    global _ROOTS
    if _ROOTS is None:
        _ROOTS = _library_roots()
    return _ROOTS


def _plumbing() -> tuple[str, ...]:
    global _PLUMBING
    if _PLUMBING is None:
        import sqlalchemy

        sqlalchemy_root = os.path.dirname(os.path.abspath(sqlalchemy.__file__))
        _PLUMBING = tuple(os.path.join(sqlalchemy_root, path) for path in _PLUMBING_PATHS)
    return _PLUMBING


def _is_library_frame(filename: str, roots: tuple[str, ...]) -> bool:
    # "<frozen runpy>", "<string>", "<stdin>" and friends are pseudo-files, never
    # a source line anyone can go and open.
    if filename.startswith("<"):
        return True
    absolute = os.path.abspath(filename)
    return any(absolute.startswith(root) for root in roots)


def _function_name(frame: FrameType) -> str:
    """The name of the function running ``frame``, seen through comprehensions."""
    name = frame.f_code.co_name
    holder = frame.f_back
    while name in _COMPREHENSIONS and holder is not None:
        name, holder = holder.f_code.co_name, holder.f_back
    return name


def _walk(
    frame: FrameType | None, skip: Callable[[CodeType], bool] | None = None
) -> AppFrame | None:
    """Return the first non-library frame at or above ``frame`` that ``skip`` does
    not turn down."""
    depth = 0
    while frame is not None and depth < _MAX_DEPTH:
        code = frame.f_code
        if not _is_library_cached(code.co_filename) and not (skip and skip(code)):
            return AppFrame(
                filename=code.co_filename,
                lineno=frame.f_lineno,
                function=_function_name(frame),
            )
        frame = frame.f_back
        depth += 1
    return None


def _greenlet_frames() -> Iterator[FrameType | None]:
    """Frames of the greenlets that spawned this one, nearest first.

    ``greenlet`` is not a dependency of this package: it ships with
    ``sqlalchemy[asyncio]``, and is only ever present in exactly the situation
    this fallback exists for. It is looked up, never imported: code that runs in
    a greenlet has imported it, and a failed import would search the disk again
    for every statement. Parent chains are acyclic and rooted at the main
    greenlet, so the walk always terminates.
    """
    greenlet = sys.modules.get("greenlet")
    if greenlet is None:
        return
    current = getattr(greenlet.getcurrent(), "parent", None)
    while current is not None:
        yield getattr(current, "gr_frame", None)
        current = getattr(current, "parent", None)


def capture_app_frame(skip: Callable[[CodeType], bool] | None = None) -> AppFrame | None:
    """Return the nearest stack frame belonging to the caller's own code, leaving
    out the functions that ``skip`` names.

    The live stack comes first; the greenlet chain is the async fallback.
    Returns ``None`` when no such frame exists anywhere - for example when a
    query is issued directly from library code.
    """
    for frame in chain((sys._getframe(1),), _greenlet_frames()):
        found = _walk(frame, skip)
        if found is not None:
            return found
    return None


def call_path(until: CodeType) -> tuple[tuple[tuple[CodeType, int], ...], FrameType | None]:
    """Where every function of the application on the stack is, innermost first,
    up to and including the one running ``until``, and the frame of that one.

    A loop comes back to one place, so its runs share a path. Two calls written
    one after the other do not. The place is the bytecode offset and not the
    line, so two calls on one line differ. A place that recurs is kept once:
    however deep a recursion goes, it is the same work at every level.
    """
    path: dict[tuple[CodeType, int], None] = {}
    for start in chain((sys._getframe(1),), _greenlet_frames()):
        frame = start
        while frame is not None:
            code = frame.f_code
            if not _is_library_cached(code.co_filename):
                path[code, frame.f_lasti] = None
            if code is until:
                return tuple(path), frame
            frame = frame.f_back
    return tuple(path), None


def application_codes(*, unless_under: str | None = None) -> list[CodeType]:
    """The functions of the application on the stack, innermost first, or none
    when a function called ``unless_under`` is on it."""
    codes: list[CodeType] = []
    for start in chain((sys._getframe(1),), _greenlet_frames()):
        frame: FrameType | None = start
        while frame is not None:
            code = frame.f_code
            if code.co_name == unless_under:
                return []
            if not _is_library_cached(code.co_filename):
                codes.append(code)
            frame = frame.f_back
    return codes


def calling_frame() -> AppFrame | None:
    """The application code behind an outside call, or ``None`` for a call that
    SQLAlchemy made.

    Some drivers speak HTTP, so running a query is itself a request. There
    SQLAlchemy sits between the call and the application, and in async code the
    stack is a greenlet that ends inside SQLAlchemy.
    """
    sqlalchemy_root = _roots()[0]
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename.startswith(sqlalchemy_root):
            return None
        if not _is_library_cached(filename):
            return AppFrame(filename, frame.f_lineno, _function_name(frame))
        frame = frame.f_back
    return None


def written_at() -> AppFrame:
    """The line that calls the function that asks."""
    frame = sys._getframe(2)
    return AppFrame(frame.f_code.co_filename, frame.f_lineno, _function_name(frame))


def _is_plumbing(filename: str, plumbing: tuple[str, ...]) -> bool:
    verdict = _PLUMBING_VERDICTS.get(filename)
    if verdict is None:
        verdict = os.path.abspath(filename).startswith(plumbing)
        _PLUMBING_VERDICTS[filename] = verdict
    return verdict


_LIBRARY_VERDICTS: dict[str, bool] = {}


def _is_library_cached(filename: str) -> bool:
    verdict = _LIBRARY_VERDICTS.get(filename)
    if verdict is None:
        verdict = _is_library_frame(filename, _roots())
        _LIBRARY_VERDICTS[filename] = verdict
    return verdict


def is_library_code(code: CodeType) -> bool:
    """Whether a function comes with an installed package, or with Python."""
    return _is_library_cached(code.co_filename)


def _first_caller(frame: FrameType | None, plumbing: tuple[str, ...]) -> FrameType | None:
    """The first frame past the execution plumbing at or above ``frame``.

    Two steps: climb until the plumbing starts, then past its end. The first
    step skips whatever sits between the event and SQLAlchemy - this listener,
    and any wrapper around it (a decorator, a coverage or mutation-testing
    trampoline) - so that none of it is mistaken for the caller.
    """
    depth = 0
    entered = False
    while frame is not None and depth < _MAX_DEPTH:
        inside = _is_plumbing(frame.f_code.co_filename, plumbing)
        if entered and not inside:
            return frame
        entered = entered or inside
        frame = frame.f_back
        depth += 1
    return None


def direct_caller() -> tuple[bool, AppFrame | None]:
    """Who called ``Connection.execute`` for the statement being executed.

    Returns ``(True, frame)`` when the caller is the application's own code, and
    ``(False, None)`` when it is anything else: the ORM, which reports through
    its own event; a dialect reflecting a table; a migration tool; a library
    wrapping SQLAlchemy. Only the first case is a statement the user wrote, and
    only it may be reported - the rest would be false positives.

    Called from a ``before_execute`` listener. The walk skips the frames between
    ``Connection.execute`` and the event and decides on the first frame past
    them. An async call runs that path in a spawned greenlet whose stack ends at
    the spawn, so the walk carries on from the parent greenlet's frame, where
    ``AsyncConnection.execute`` and then its caller are.
    """
    plumbing = _plumbing()
    caller = _first_caller(sys._getframe(1), plumbing)
    if caller is None:
        # Only an async call ends here: hop to the greenlets that spawned it.
        caller = next(
            (
                found
                for found in map(lambda f: _first_caller(f, plumbing), _greenlet_frames())
                if found is not None
            ),
            None,
        )
    if caller is None or _is_library_cached(caller.f_code.co_filename):
        return False, None
    return True, AppFrame(
        filename=caller.f_code.co_filename,
        lineno=caller.f_lineno,
        function=_function_name(caller),
    )
