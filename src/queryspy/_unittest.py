"""What in a ``unittest.TestCase`` is the test.

pytest runs ``setUp()``, the test method, ``tearDown()`` and the cleanups in one go,
where a fixture would run before and after. They create rows one by one and look things
up again, which says nothing about the application. So they are left out, the way
fixtures are.
"""

from __future__ import annotations

import functools
import unittest
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from ._windows import outside_the_test

__all__ = ["has_a_context_of_its_own", "leave_out_the_set_up"]


Check = Callable[[Any], AbstractContextManager[None]]
"""What to put around a method that is not the test."""


def _left_out(_method: Any) -> AbstractContextManager[None]:
    return outside_the_test()


def _within(check: Check, method: Callable[[], Any]) -> Callable[[], Any]:
    @functools.wraps(method)
    def around() -> Any:
        with check(method):
            return method()

    return around


def _within_too(check: Check, method: Callable[[], Any]) -> Callable[[], Any]:
    @functools.wraps(method)
    async def around() -> None:
        with check(method):
            await method()

    return around


def has_a_context_of_its_own(case: object) -> bool:
    """Whether the test runs in a context that was copied when the case was made,
    before the window of the test opened."""
    return isinstance(case, unittest.IsolatedAsyncioTestCase)


def leave_out_the_set_up(case: object, check: Check = _left_out) -> None:
    """For a test case that is about to run. Each test has one of its own, so
    nothing has to be put back. ``check`` goes around the set-up in place of leaving it
    out, and what cleans up is always left out."""
    if not isinstance(case, unittest.TestCase):
        return
    for name, around in (("setUp", check), ("tearDown", _left_out), ("doCleanups", _left_out)):
        setattr(case, name, _within(around, getattr(case, name)))
    if isinstance(case, unittest.IsolatedAsyncioTestCase):
        for name, around in (("asyncSetUp", check), ("asyncTearDown", _left_out)):
            setattr(case, name, _within_too(around, getattr(case, name)))
