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
from typing import Any

from ._windows import outside_the_test

__all__ = ["has_a_context_of_its_own", "leave_out_the_set_up"]


def _left_out(method: Callable[[], Any]) -> Callable[[], Any]:
    @functools.wraps(method)
    def around() -> Any:
        with outside_the_test():
            return method()

    return around


def _left_out_too(method: Callable[[], Any]) -> Callable[[], Any]:
    @functools.wraps(method)
    async def around() -> None:
        with outside_the_test():
            await method()

    return around


def has_a_context_of_its_own(case: object) -> bool:
    """Whether the test runs in a context that was copied when the case was made,
    before the window of the test opened."""
    return isinstance(case, unittest.IsolatedAsyncioTestCase)


def leave_out_the_set_up(case: object) -> None:
    """For a test case that is about to run. Each test has one of its own, so
    nothing has to be put back."""
    if not isinstance(case, unittest.TestCase):
        return
    for name in ("setUp", "tearDown", "doCleanups"):
        setattr(case, name, _left_out(getattr(case, name)))
    if isinstance(case, unittest.IsolatedAsyncioTestCase):
        for name in ("asyncSetUp", "asyncTearDown"):
            setattr(case, name, _left_out_too(getattr(case, name)))
