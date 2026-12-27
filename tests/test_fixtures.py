"""``queryspy_fixtures``: what runs before a test is looked at on its own."""

from __future__ import annotations

import json
from typing import Any

import pytest

from queryspy import AppFrame, Finding
from queryspy._set_up import once_each

from .test_plugin import BOILERPLATE, make_shop

SAYS = "*queryspy: found in what runs before the tests*"

CONFTEST = """
import pytest
from shop import *
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


def lookups(session):
    for number in range(1, 4):
        session.get(User, number)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE)
    pytester.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\nqueryspy_fixtures = true\n")
    return pytester


def _suite(project: pytest.Pytester, fixtures: str, tests: str) -> None:
    project.makeconftest(CONFTEST + fixtures)
    project.makepyfile(test_it="from shop import n_plus_one, User\n" + tests)


def _run(project: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return project.runpytest("-p", "no:asyncio", *arguments)


CALLS_THE_APPLICATION = """
@pytest.fixture{scope}
def greeted(session):
    n_plus_one(session)
"""


def test_an_n_plus_one_in_a_fixture_fails_the_run_once(project: pytest.Pytester) -> None:
    _suite(
        project,
        CALLS_THE_APPLICATION.format(scope=""),
        "def test_a(greeted): pass\ndef test_b(greeted): pass\n",
    )
    result = _run(project)
    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(
        [SAYS, "N+1 detected: 3 queries for User.addresses (lazy load)", "*shop.py:*n_plus_one()"]
    )
    assert result.stdout.str().count("N+1 detected") == 1


def test_without_the_option_a_fixture_is_not_looked_at(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\n")
    _suite(project, CALLS_THE_APPLICATION.format(scope=""), "def test_a(greeted): pass\n")
    result = _run(project)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line(SAYS)


@pytest.mark.parametrize("fail_on", ["none", "write_loop"])
def test_only_the_kinds_that_fail_a_test_fail_the_run(
    project: pytest.Pytester, fail_on: str
) -> None:
    project.makeini(f"[pytest]\nqueryspy_fail_on = {fail_on}\nqueryspy_fixtures = true\n")
    _suite(project, CALLS_THE_APPLICATION.format(scope=""), "def test_a(greeted): pass\n")
    result = _run(project, "--queryspy-report=report.json")
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line(SAYS)
    (finding,) = json.loads((project.path / "report.json").read_text())["findings"]
    assert finding["origin"] == "conftest.py::greeted"


def test_with_nothing_to_enforce_or_to_write_there_is_no_hook(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = none\nqueryspy_fixtures = true\n")
    project.makepyfile(
        "def test_a(pytestconfig):\n"
        "    assert not pytestconfig.pluginmanager.has_plugin('queryspy-set-ups')\n"
    )
    _run(project).assert_outcomes(passed=1)


SILENT = {
    "a loop of its own": """
@pytest.fixture
def ready(session):
    lookups(session)
    for number in range(1, 4):
        session.get(User, number)
""",
    "the application called twice": """
@pytest.fixture
def ready(session):
    session.scalars(select(User)).all()
    session.scalars(select(User)).all()
""",
    "after the test": """
@pytest.fixture
def ready(session):
    yield
    n_plus_one(session)
""",
    "inside an ignore": """
@pytest.fixture
def ready(session):
    import queryspy
    with queryspy.ignore("lazy_load"):
        n_plus_one(session)
""",
}


@pytest.mark.parametrize("fixture", SILENT.values(), ids=SILENT)
def test_what_a_fixture_may_do(project: pytest.Pytester, fixture: str) -> None:
    _suite(project, fixture, "def test_a(ready): pass\n")
    result = _run(project)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line(SAYS)


ASYNCHRONOUS = """
@pytest_asyncio.fixture
async def ready():
    async with async_session() as session:
        await async_n_plus_one(session)
        {end}
"""

ASYNC_SHOP = """

import contextlib
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


@contextlib.asynccontextmanager
async def async_session():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine) as session:
        session.add_all(User(id=number, name="x") for number in range(1, 4))
        await session.commit()
        yield session
    await engine.dispose()


async def async_n_plus_one(session):
    for number in range(1, 4):
        await session.scalar(select(User.name).where(User.id == number))
"""


@pytest.mark.parametrize("end", ["return", "yield"])
def test_an_asynchronous_fixture(pytester: pytest.Pytester, end: str) -> None:
    """The test after it still has a window of its own, whatever context they share."""
    make_shop(pytester, BOILERPLATE + ASYNC_SHOP)
    pytester.makeini(
        "[pytest]\nqueryspy_fail_on = n_plus_one\nqueryspy_fixtures = true\n"
        "asyncio_default_fixture_loop_scope = function\n"
    )
    pytester.makeconftest("from shop import *\n" + ASYNCHRONOUS.format(end=end))
    pytester.makepyfile(
        "from shop import *\n\n"
        "@pytest.mark.asyncio\nasync def test_quiet(ready): pass\n\n"
        "@pytest.mark.asyncio\nasync def test_loud(ready):\n"
        "    async with async_session() as session:\n        await async_n_plus_one(session)\n"
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*NPlusOneError:*", "*3 identical queries"])
    result.stdout.fnmatch_lines([SAYS, "3 identical queries", "*async_n_plus_one()"])


def test_a_fixture_asked_for_by_another_is_looked_at_alone(project: pytest.Pytester) -> None:
    """Also when a test asks for it while it runs: its queries are not the test's."""
    _suite(
        project,
        CALLS_THE_APPLICATION.format(scope="")
        + "@pytest.fixture\ndef outer(request):\n    request.getfixturevalue('greeted')\n",
        "import pytest\n\ndef test_a(outer): pass\n\n"
        "@pytest.mark.queryspy(max_queries=0)\n"
        "def test_b(request): request.getfixturevalue('greeted')\n",
    )
    result = _run(project, "--queryspy-report=report.json")
    result.assert_outcomes(passed=2)
    findings = json.loads((project.path / "report.json").read_text())["findings"]
    assert [finding["origin"] for finding in findings] == ["conftest.py::greeted"]


def test_the_set_up_that_repeats_most_is_the_one_reported(project: pytest.Pytester) -> None:
    _suite(
        project,
        "from shop import lookup_each\n\n"
        "@pytest.fixture(params=[2, 3, 2])\n"
        "def looked_up(session, request):\n    lookup_each(session, request.param)\n",
        "def test_a(looked_up): pass\n",
    )
    with (project.path / "shop.py").open("a") as shop:
        shop.write(
            "\ndef lookup_each(session, times):\n"
            "    for number in range(1, times + 1):\n        session.get(User, number)\n"
        )
    result = _run(project)
    result.stdout.fnmatch_lines([SAYS, "3 identical queries"])
    assert result.stdout.str().count("identical queries") == 1


def test_a_fixture_that_fails_reports_its_own_error(project: pytest.Pytester) -> None:
    _suite(
        project,
        CALLS_THE_APPLICATION.format(scope="") + "    raise KeyError('mine')\n",
        "def test_a(greeted): pass\n",
    )
    result = _run(project)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*KeyError: 'mine'*"])
    result.stdout.no_fnmatch_line(SAYS)


def test_a_failing_run_keeps_its_exit_code(project: pytest.Pytester) -> None:
    _suite(
        project,
        CALLS_THE_APPLICATION.format(scope="") + "def pytest_sessionfinish(session):\n    pass\n",
        "def test_a(greeted): pass\ndef test_b(): raise KeyboardInterrupt\n",
    )
    result = project.runpytest_subprocess("-p", "no:asyncio")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines([SAYS])


def test_a_baseline_covers_fixtures(project: pytest.Pytester) -> None:
    _suite(project, CALLS_THE_APPLICATION.format(scope=""), "def test_a(greeted): pass\n")
    written = _run(project, "--queryspy-baseline=known.json", "--queryspy-baseline-update")
    assert written.ret == pytest.ExitCode.OK
    written.stdout.fnmatch_lines(["*wrote 1 baseline entry*"])
    result = _run(project, "--queryspy-baseline=known.json")
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line("*no longer occur*")


def test_workers_hand_over_what_their_fixtures_did(project: pytest.Pytester) -> None:
    """Each worker sets up a session fixture of its own, and one report is enough."""
    _suite(
        project,
        CALLS_THE_APPLICATION.format(scope="(scope='session')"),
        "import pytest\n\n@pytest.mark.parametrize('n', range(6))\ndef test_a(greeted, n): pass\n",
    )
    shop = project.path / "shop.py"
    shop.write_text(
        shop.read_text().replace("@pytest.fixture\n", "@pytest.fixture(scope='session')\n")
    )
    result = project.runpytest_subprocess("-p", "no:asyncio", "-n", "2")
    result.assert_outcomes(passed=6)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines([SAYS])
    assert result.stdout.str().count("N+1 detected") == 1


UNITTEST = """
import unittest

from shop import *


class Case(unittest.{base}):
    {begin}
        self.engine = create_engine("sqlite://", poolclass=StaticPool)
        self.session = Session(self.engine)
        Base.metadata.create_all(self.engine)
        self.session.add_all(User(name=str(n), addresses=[Address(email="x")]) for n in range(3))
        self.session.commit()
        n_plus_one(self.session)

    def tearDown(self):
        n_plus_one(self.session)
        self.session.close()
        self.engine.dispose()

    def test_a(self):
        pass
"""


@pytest.mark.parametrize(
    ("base", "begin"),
    [
        ("TestCase", "def setUp(self):"),
        ("IsolatedAsyncioTestCase", "async def asyncSetUp(self):"),
    ],
)
def test_the_set_up_of_a_unittest_case(project: pytest.Pytester, base: str, begin: str) -> None:
    project.makepyfile(test_it=UNITTEST.format(base=base, begin=begin))
    result = _run(project, "--queryspy-report=report.json")
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    findings = json.loads((project.path / "report.json").read_text())["findings"]
    name = begin.split()[-1].partition("(")[0]
    assert {finding["origin"] for finding in findings} == {f"test_it.py::Case.{name}"}
    assert {finding["kind"] for finding in findings} == {"lazy_load"}


def test_each_place_is_said_once_for_each_set_up() -> None:
    def seen(**change: object) -> Finding:
        known: dict[str, Any] = {"kind": "lazy_load", "label": "User.addresses", "sql": ""}
        frame = AppFrame("shop.py", 1, "f")
        return Finding(**{**known, "count": 2, "frame": frame, "origin": "a", **change})

    others = [
        seen(origin="b"),
        seen(kind="column_load"),
        seen(label="User.bio"),
        seen(frame=None),
        seen(frame=AppFrame("shop.py", 1, "g")),
        seen(frame=AppFrame("cart.py", 1, "f")),
    ]
    first, most, same = seen(), seen(count=5), seen(count=5, frame=AppFrame("shop.py", 9, "f"))
    assert once_each([first, *others, most, same]) == [most, *others]
