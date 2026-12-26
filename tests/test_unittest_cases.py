"""A ``unittest.TestCase`` is measured from its test method, like a pytest function."""

from __future__ import annotations

import pytest

LOOPS = """
import contextlib
import unittest
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, literal, select
from sqlalchemy.pool import StaticPool

ENGINE = create_engine(
    "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
)


def loop(times):
    with ENGINE.connect() as connection:
        for number in range(times):
            connection.execute(select(literal(number).label("x")))


def loop_in_a_thread(times):
    with ThreadPoolExecutor(1) as pool:
        pool.submit(loop, times).result()


async def loop_and_wait(times):
    loop(times)


@contextlib.contextmanager
def around(times):
    loop(times)
    yield
    loop(times)


class Busy(unittest.TestCase):
    def setUp(self):
        loop(9)
        loop_in_a_thread(9)
        self.addCleanup(loop, 9)
        self.enterContext(around(9))

    def tearDown(self):
        loop(9)


class BusyAndAsync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        loop(9)

    async def asyncSetUp(self):
        loop(9)
        self.addAsyncCleanup(loop_and_wait, 9)

    async def asyncTearDown(self):
        loop(9)

    def tearDown(self):
        loop(9)


"""


def _run(pytester: pytest.Pytester, *cases: str) -> pytest.RunResult:
    pytester.makepyfile(LOOPS + "\n\n".join(cases))
    return pytester.runpytest_subprocess("-p", "no:asyncio", "--queryspy-strict")


QUIET = """
class {base}Quiet({base}):
    @pytest.mark.queryspy(max_queries=1)
    {maybe}def test_one(self):
        loop(1)
"""

LOUD = """
class {base}Loud({base}):
    {maybe}def test_loop(self):
        {work}(5)

    @pytest.mark.queryspy(max_queries=1, allow_n_plus_one=True)
    {maybe}def test_budget(self):
        {work}(5)
"""

CASES = pytest.mark.parametrize(("base", "maybe"), [("Busy", ""), ("BusyAndAsync", "async ")])


@CASES
def test_set_up_and_clean_up_do_not_count(pytester: pytest.Pytester, base: str, maybe: str) -> None:
    _run(pytester, QUIET.format(base=base, maybe=maybe)).assert_outcomes(passed=1)


@CASES
@pytest.mark.parametrize("work", ["loop", "loop_in_a_thread"])
def test_the_test_method_does(pytester: pytest.Pytester, base: str, maybe: str, work: str) -> None:
    result = _run(pytester, LOUD.format(base=base, maybe=maybe, work=work))
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines_random(
        ["*5 identical queries*", "*expected at most 1 queries, got 5*"]
    )


def test_a_set_up_that_fails_is_still_reported(pytester: pytest.Pytester) -> None:
    result = _run(
        pytester,
        """
class Broken(unittest.TestCase):
    def setUp(self):
        raise RuntimeError("no database")

    def test_it(self):
        loop(1)


class After(unittest.TestCase):
    def test_it(self):
        loop(5)
""",
    )
    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines_random(["*no database*", "*5 identical queries*"])


def test_a_pytest_class_keeps_its_set_up_out_too(pytester: pytest.Pytester) -> None:
    _run(
        pytester,
        "class TestPlain:\n    def setup_method(self):\n        loop(9)\n\n"
        "    def test_it(self):\n        loop(1)\n",
    ).assert_outcomes(passed=1)
