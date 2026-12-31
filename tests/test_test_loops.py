"""A repeat whose loop is in the test is the test's, not the application's."""

from __future__ import annotations

import sys

import pytest

from queryspy import _frames
from queryspy._steps import Step, TestSteps

from .test_plugin import BOILERPLATE, make_shop
from .test_steps import HELPERS, outcomes

SHOP = """

def names(session, first, last):
    \"\"\"One read per name: a loop of the application.\"\"\"
    return [find(session, f"u{n}").name for n in range(first, last)]


def names_below(session, last):
    \"\"\"The same work, written as a function that calls itself.\"\"\"
    if last < 0:
        return []
    return [*names_below(session, last - 1), find(session, f"u{last}").name]


def rename(session, name):
    user = find(session, name)
    user.name = name.upper()
    session.flush()


def two_reads(session, name):
    return find(session, name).name, find(session, name.lower()).name


def each(names):
    for name in names:
        yield name


def serve(session, name, tries=2):
    while True:
        try:
            return find(session, name)
        except KeyError:
            continue


def cached(session, name, known):
    \"\"\"One read for one name. Python jumps back from the ``except`` to the ``if``.\"\"\"
    try:
        found = known[name]
    except KeyError:
        with session.no_autoflush:
            found = find(session, name)
    if not found.name:
        return None
    return found.name


def cached_names(session, names):
    \"\"\"The same read for each of several names, which is a loop of the application.\"\"\"
    found = []
    for name in names:
        try:
            found.append({}[name])
        except KeyError:
            with session.no_autoflush:
                found.append(find(session, name).name)
    return found


async def events():
    yield 1


async def look_up_and_wait(session, names):
    for name in names:
        find(session, name)
        async for _ in events():
            pass
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + HELPERS + SHOP)
    return pytester


def _test(project: pytest.Pytester, body: str, *, where: str = "test_it") -> None:
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    project.makepyfile(**{where: f"from shop import *\n\n\ndef test_it(session):\n{lines}"})


ASKED_FOR_IN_A_LOOP = [
    "for name in ('u0', 'u1'): find(session, name)",
    "[find(session, name) for name in ('u0', 'u1')]",
    "tuple(find(session, name) for name in ('u0', 'u1'))",
    "{name: find(session, name) for name in ('u0', 'u1')}",
    "names_left = ['u0', 'u1']\nwhile names_left: find(session, names_left.pop())",
    "for user in session.scalars(select(User)).all(): assert user.addresses",
    "from sqlalchemy.orm import defer\n"
    "for user in session.scalars(select(User).options(defer(User.name))).all(): assert user.name",
    "for name in ('u0', 'u1'): serve(session, name)",
    "for name in ('u0', 'u1'): two_reads(session, name)",
    "for name in each(('u0', 'u1')): find(session, name)",
    "for name in ('u0', 'u1'): cached(session, name, {})",
    "for name in ('u0', 'u1'):\n    names(session, 0, 2) if name is None else find(session, name)",
]


@pytest.mark.parametrize("body", ASKED_FOR_IN_A_LOOP)
def test_a_loop_of_the_test_is_not_reported(project: pytest.Pytester, body: str) -> None:
    _test(project, body)
    assert outcomes(project) == {"passed": 1}


def test_only_a_repeat_is_looked_into(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Working out where a loop is costs more than recording a query does."""
    looked_into = []
    decide = TestSteps.is_asked_for_in_a_loop

    def spy(self: TestSteps, step: Step | None) -> bool:
        looked_into.append(step)
        return decide(self, step)

    monkeypatch.setattr(TestSteps, "is_asked_for_in_a_loop", spy)
    _test(project, "find(session, 'u0')\nfind(session, 'u1')\nrename(session, 'u0')")
    assert outcomes(project) == {"passed": 1}
    assert looked_into == []
    _test(project, "for name in ('u0', 'u1', 'u2'): find(session, name)")
    assert outcomes(project) == {"passed": 1}
    assert len(set(looked_into)) == 1


@pytest.mark.parametrize("body", ASKED_FOR_IN_A_LOOP)
def test_it_is_when_asked_for(project: pytest.Pytester, body: str) -> None:
    project.makeini("[pytest]\nqueryspy_test_loops = true\n")
    _test(project, body)
    assert outcomes(project) == {"failed": 1}


@pytest.mark.parametrize(
    "body",
    [
        "names(session, 0, 2)",
        "for first in (0, 1): names(session, first, first + 2)",
        "for last in (1, 2): names_below(session, last)",
        "for _ in range(1): n_plus_one(session)",
        "for _ in range(1): cached_names(session, ('u0', 'u1'))",
        "import asyncio\nfor _ in range(2): asyncio.run(look_up_and_wait(session, ('u0', 'u1')))",
        # A loop the bytecode does not show could as well be the application's.
        "list(map(lambda name: find(session, name), ('u0', 'u1')))",
    ],
)
def test_a_loop_of_the_application_is_reported_wherever_it_is_called_from(
    project: pytest.Pytester, body: str
) -> None:
    _test(project, body)
    assert outcomes(project) == {"failed": 1}


def test_writes_follow_the_same_rule(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = write_loop\n")
    _test(project, "for name in ('u0', 'u1'): rename(session, name)")
    assert outcomes(project, "-o", "queryspy_fail_on=write_loop") == {"passed": 1}
    assert outcomes(project, "-o", "queryspy_test_loops=true") == {"failed": 1}


HELPER = """
from shop import *


def look_all_up(session):
    return [find(session, name) for name in ("u0", "u1")]
"""


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/support/lookups.py", "passed"),
        ("test/lookups.py", "passed"),
        ("conftest.py", "passed"),
        ("lookups.py", "failed"),
        ("contests/lookups.py", "failed"),
        ("test_lookups.py", "failed"),
    ],
)
def test_which_files_are_test_code(project: pytest.Pytester, path: str, expected: str) -> None:
    """A support file of the suite is. A file next to the application is not, and
    neither is a test module on its own: small projects keep everything there."""
    target = project.path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(HELPER)
    module, folder = target.stem, target.parent
    project.makeini(f"[pytest]\npythonpath = . {folder}\n")
    project.makepyfile(
        test_it=f"from {module} import look_all_up\n\n\ndef test_it(session):\n"
        "    look_all_up(session)\n"
    )
    assert outcomes(project, "test_it.py") == {expected: 1}


BATCH = """
def create_batch(size, build):
    for n in range(size):
        build(n)
"""


@pytest.mark.parametrize(
    ("test", "expected"),
    [
        ("create_batch(3, lambda n: add_with_lookup(session, n))", "failed"),
        ("make_users(session)", "passed"),
    ],
)
def test_a_library_that_calls_a_helper_of_the_suite_in_a_loop(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, test: str, expected: str
) -> None:
    """A factory looks a row up for every object it builds. With the test function
    alone in sight, the library could as well be a framework at work."""
    library = project.path / "lib"
    library.mkdir()
    (library / "batches.py").write_text(BATCH)
    monkeypatch.setitem(_frames._LIBRARY_VERDICTS, str(library / "batches.py"), True)
    suite = project.path / "tests"
    suite.mkdir()
    (suite / "factories.py").write_text(
        "from batches import create_batch\nfrom shop import find\n\n\n"
        "def make_users(session):\n"
        "    create_batch(3, lambda n: find_for(session))\n\n\n"
        "def find_for(session):\n    return session.scalars(lookup()).one()\n\n\n"
        "def lookup():\n    from sqlalchemy import select\n    from shop import User\n"
        "    return select(User).where(User.name == 'u0')\n"
    )
    project.makeini("[pytest]\npythonpath = . lib tests\n")
    project.makepyfile(
        test_it="from batches import create_batch\nfrom factories import lookup, make_users\n\n\n"
        "def test_it(session):\n"
        "    add_with_lookup = lambda session, n: session.scalars(lookup()).one()\n"
        f"    {test}\n"
    )
    assert outcomes(project) == {expected: 1}


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("create_batch(3, lambda n: add(session, n))", "passed"),
        ("create_batch(3, lambda n: new_user(session, n))", "failed"),
        ("new_users(session)", "failed"),
    ],
)
def test_a_library_that_writes_for_the_test(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, line: str, expected: str
) -> None:
    """A factory flushes every object it builds. Its loop is in no code of the project, so
    it is the application's only when the application is on the way."""
    library = project.path / "lib"
    library.mkdir()
    (library / "batches.py").write_text(BATCH)
    monkeypatch.setitem(_frames._LIBRARY_VERDICTS, str(library / "batches.py"), True)
    (project.path / "signup.py").write_text(
        "from batches import create_batch\nfrom shop import User\n\n\n"
        "def new_user(session, n):\n    session.add(User(name=f'new{n}'))\n    session.flush()\n"
        "\n\ndef new_users(session):\n    create_batch(3, lambda n: new_user(session, n))\n"
    )
    project.makeini("[pytest]\npythonpath = . lib\nqueryspy_fail_on = write_loop\n")
    project.makepyfile(
        test_it="from batches import create_batch\nfrom shop import User\n"
        "from signup import new_user, new_users\n\n\n"
        "def test_it(session):\n"
        "    def add(session, n):\n"
        "        session.add(User(name=f'new{n}'))\n        session.flush()\n"
        f"    {line}\n"
    )
    assert outcomes(project) == {expected: 1}
    assert outcomes(project, "-o", "queryspy_test_loops=true") == {"failed": 1}


def test_an_ignore_around_a_library_that_writes_for_the_test(
    project: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There was nothing to ignore, which the end of the run says."""
    library = project.path / "lib"
    library.mkdir()
    (library / "batches.py").write_text(BATCH)
    monkeypatch.setitem(_frames._LIBRARY_VERDICTS, str(library / "batches.py"), True)
    project.makeini("[pytest]\npythonpath = . lib\nqueryspy_fail_on = write_loop\n")
    project.makepyfile(
        test_it="from batches import create_batch\nfrom queryspy import ignore\n"
        "from shop import User\n\n\n"
        "def test_it(session):\n"
        "    def add(n):\n"
        "        session.add(User(name=f'new{n}'))\n        session.flush()\n"
        "    with ignore('write_loop'):\n        create_batch(3, add)\n"
    )
    result = project.runpytest()
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*nothing to hide in this run*", "*test_it.py:10*"])


def test_an_application_installed_below_a_folder_called_tests(
    project: pytest.Pytester, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Only the folders of the project count, not where the project is."""
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "tests"
    elsewhere.mkdir()
    (elsewhere / "lookups.py").write_text(HELPER)
    project.makeini(f"[pytest]\npythonpath = . {elsewhere}\n")
    project.makepyfile(
        "from lookups import look_all_up\n\n\ndef test_it(session):\n    look_all_up(session)\n"
    )
    assert outcomes(project) == {"failed": 1}


def test_requests_in_a_loop(project: pytest.Pytester) -> None:
    """The application runs in another thread than the test that loops."""
    project.makepyfile("""
        def test_pages(client):
            for path in ("/page", "/sync-page", "/page", "/sync-page"):
                client.get(path)

        def test_loops(client):
            for path in ("/loop", "/sync-loop"):
                client.get(path)
    """)
    assert outcomes(project) == {"passed": 1, "failed": 1}


def test_requests_in_a_loop_of_an_async_test(project: pytest.Pytester) -> None:
    project.makepyfile("""
        import pytest
        from httpx2 import ASGITransport, AsyncClient
        from shop import InATask

        @pytest.mark.asyncio
        @pytest.mark.parametrize("path", ["/page", "/sync-page", "/loop"])
        async def test_pages(app, path):
            transport = ASGITransport(InATask(app))
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                for _ in range(2):
                    await client.get(path)
    """)
    assert outcomes(project) == {"passed": 2, "failed": 1}


PROPERTY = """
    import functools

    from shop import find, names

    def given(test):
        # What Hypothesis does: one call of pytest is many runs of the test.
        def wrapped_test(*args, **kwargs):
            for _ in range(5):
                test(*args, **kwargs)
        functools.update_wrapper(wrapped_test, test)
        del wrapped_test.__wrapped__
        import inspect
        wrapped_test.__signature__ = inspect.signature(test)
        wrapped_test.hypothesis = type("Handle", (), {"inner_test": staticmethod(test)})()
        return wrapped_test
"""


def test_each_run_of_a_property_based_test_counts_on_its_own(project: pytest.Pytester) -> None:
    project.makepyfile(
        PROPERTY
        + """
    @given
    def test_one_read(session):
        find(session, "u0")

    @given
    def test_one_request(client):
        client.get("/page")

    @given
    def test_a_loop(session):
        names(session, 0, 2)
"""
    )
    assert outcomes(project) == {"passed": 2, "failed": 1}


def test_an_explicit_window_still_reports_a_loop_of_the_test(project: pytest.Pytester) -> None:
    """The test drew the window around the loop, so the loop is what it asks about."""
    _test(
        project,
        """
import queryspy
with pytest.raises(queryspy.NPlusOneError), queryspy.no_n_plus_one():
    for name in ('u0', 'u1'): find(session, name)
""".strip(),
    )
    assert project.runpytest().parseoutcomes() == {"passed": 1}


def _looped() -> int:
    for _ in range(1):
        frame = sys._getframe()
        found = frame.f_lasti
    return found


def test_a_step_with_the_test_out_of_sight() -> None:
    """What is left to go by is the way to the statement, which may be missing."""
    steps = TestSteps(_looped.__code__, lambda filename: False)
    offset = _looped()
    assert steps.is_asked_for_in_a_loop(Step(0, offset, ()))
    assert not steps.is_asked_for_in_a_loop(Step(0, None, ()))
    # With nothing known on the way, it may as well be the application that writes.
    assert not steps.is_written_by_the_test(Step(0, None, ()))
    assert not steps.is_written_by_the_test(None)
    assert not steps.is_asked_for_in_a_loop(None)


def test_a_failure_in_each_run_is_told_from_the_loop_around_it(project: pytest.Pytester) -> None:
    """The error the test raises is what the user has to see, whatever was found."""
    _test(project, "names(session, 0, 2)\nraise RuntimeError('first')")
    result = project.runpytest("--queryspy-strict")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*RuntimeError: first"])
