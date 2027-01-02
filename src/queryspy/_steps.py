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
before steps existed. Steps can therefore only split a group, never make one. A wrong
step may miss a finding. It can add one only by taking a walk through a table apart: every
other range of its keys looks like no walk.

A loop can also be the test's own: a request per case, or a check per row. The
application did one thing each time it was asked, so nothing in it can be fixed.
``is_asked_for_in_a_loop`` tells such a repeat by where the loop is written.
"""

from __future__ import annotations

import inspect
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import cached_property
from itertools import chain
from types import CodeType, FrameType
from typing import TYPE_CHECKING, Any, NamedTuple

from ._concurrent import Askers
from ._frames import _greenlet_frames, call_path, is_library_code
from ._loops import is_in_loop, one_place
from ._tasks import suspended_frames, waiting_for_this_thread

if TYPE_CHECKING:
    from ._recorder import Recorder

__all__ = ["Step", "TestSteps", "code_of", "following"]


class Step(NamedTuple):
    """Where the test was, and the way from it to the statement being run."""

    run: int
    """Which run of the test function this is. A property-based test runs it
    many times in one call, and what each run does once is not repeated."""

    offset: int | None
    """The position of the test function, when it is in sight."""

    path: tuple[tuple[CodeType, int], ...]
    """The position of every function on the way, innermost first."""

    asker: int | None = None
    """Which of the requests, or tasks, that the test has going on at once this is for."""


def _frame_running(code: CodeType, frame: FrameType | None) -> FrameType | None:
    """The frame running ``code`` at or above ``frame``."""
    while frame is not None and frame.f_code is not code:
        frame = frame.f_back
    return frame


def _written_in(code: CodeType) -> Iterator[CodeType]:
    """``code`` and every comprehension, lambda and function written inside it."""
    yield code
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _written_in(constant)


class TestSteps:
    """The position of one test function, created in the thread that runs it."""

    __test__ = False  # not a test class, whatever pytest makes of the name

    def __init__(
        self, code: CodeType, is_test_file: Callable[[str], bool], *, test_loops: bool = False
    ) -> None:
        self._code = code
        self._waits = bool(code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR))
        self._is_test_file = is_test_file
        self._thread = threading.get_ident()
        self._frame: FrameType | None = None
        self._run = 0
        self._askers = None if test_loops else Askers(self.is_test_code)

    @cached_property
    def _own(self) -> frozenset[CodeType]:
        """The test function and what is written inside it. Few tests need it."""
        return frozenset(_written_in(self._code))

    def current(self) -> int | None:
        """The step being run now, or ``None`` when the test is out of sight."""
        if self._frame is None:
            self._frame = self._find()
        return None if self._frame is None else self._frame.f_lasti

    def position(self) -> Step:
        """The step, and the way from it to the statement being run: a function
        the test calls once may itself do two things one after the other."""
        places, test = call_path(self._code)
        # An async test that is in sight runs the statement itself. A plain one may run an
        # event loop, with the tasks of that in between.
        asker = None
        if self._askers is not None and (test is None or not self._waits):
            asker = self._askers.current(in_a_task=test is not None)
        if test is None:
            places = (*places, *self._way_to_this_thread())
            test = self._out_of_sight()
        if test is not self._frame:
            self._frame = test
            self._run += 1
        # Older versions of pytest give everything in an ``assert`` the same position.
        path = tuple(
            dict.fromkeys(
                (code, offset if self.is_test_code(code) else one_place(code, offset))
                for code, offset in places
            )
        )
        return Step(self._run, None if test is None else test.f_lasti, path, asker)

    def _way_to_this_thread(self) -> Iterator[tuple[CodeType, int]]:
        """The places of the coroutines that gave the statement to this thread. Without
        them, every query that goes through one helper is at one place."""
        for frame in waiting_for_this_thread():
            if not is_library_code(frame.f_code):
                yield frame.f_code, frame.f_lasti
            if frame.f_code is self._code:
                return

    def _out_of_sight(self) -> FrameType | None:
        """The frame of a test that is not above the statement being run.

        A plain function is looked up every time, because it may have returned
        and been called again since. A coroutine that waits is slower to find
        among the tasks, so the one that was found is kept.
        """
        if self._waits and self._frame is not None:
            return self._frame
        return self._find()

    def is_asked_for_in_a_loop(self, step: Step | None) -> bool:
        """Whether the test comes back to ``step`` by a loop of its own, and
        nothing in the application does.

        A function that is on the way twice calls itself, which is a loop of the
        application too. When a helper of the suite ran the statement and the
        application had no part in it, the loop may be in a library, such as one
        that builds a batch of objects for the test. The test function on its own
        says less: a framework that serializes a response is called from it too.
        """
        if step is None:
            return False
        application = [place for place in step.path if not self.is_test_code(place[0])]
        functions = {code for code, _ in application}
        if len(functions) < len(application) or any(is_in_loop(*place) for place in application):
            return False
        tests = [place for place in step.path if self.is_test_code(place[0])]
        if tests and not application and tests[0][0] not in self._own:
            return True
        if step.offset is not None:
            tests.append((self._code, step.offset))
        return any(is_in_loop(*place) for place in tests)

    def is_written_by_the_test(self, step: Step | None) -> bool:
        """Whether a write that repeats is the test's own: it comes back to it in a loop,
        or nothing of the application is on the way. A factory that adds ten rows for
        the test, one flush at a time, has the loop in a library."""
        if self.is_asked_for_in_a_loop(step):
            return True
        return (
            step is not None
            and step.path != ()
            and all(self.is_test_code(code) for code, _ in step.path)
        )

    def is_test_code(self, code: CodeType) -> bool:
        return code in self._own or self._is_test_file(code.co_filename)

    def close(self) -> None:
        """Let go of the frame, and of every local variable it keeps alive: one of
        them is often the recorder that holds this object."""
        self._frame = None
        self._askers = None

    def _find(self) -> FrameType | None:
        # Never this function's own frame: a local that refers to it is a cycle,
        # and would keep the test's variables alive until the next collection.
        here = threading.get_ident() == self._thread
        owner = sys._getframe(1) if here else sys._current_frames().get(self._thread)
        for stack in chain((owner,), _greenlet_frames()):
            found = _frame_running(self._code, stack)
            if found is not None:
                return found
        return next((f for f in suspended_frames(owner) if f.f_code is self._code), None)


def code_of(function: Any) -> CodeType | None:
    """The code that a test or a fixture was written as, whatever is wrapped around it."""
    # Hypothesis runs the test from a function of its own, which it does not
    # mark as a wrapper.
    function = getattr(getattr(function, "hypothesis", None), "inner_test", function)
    code = getattr(inspect.unwrap(function), "__code__", None)
    return code if isinstance(code, CodeType) else None


@contextmanager
def following(
    recorder: Recorder,
    code: CodeType | None,
    is_test_file: Callable[[str], bool],
    *,
    test_loops: bool,
) -> Iterator[None]:
    """Count repeats within each step of the function that ``code`` is of.

    Something with no Python function of its own, such as a doctest, is recorded as one
    window.
    """
    if code is None:
        yield
        return
    recorder.steps = TestSteps(code, is_test_file, test_loops=test_loops)
    recorder.test_loops = test_loops
    try:
        yield
    finally:
        recorder.steps.close()
