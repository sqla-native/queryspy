"""Unused eager loads under pytest: one verdict, from the whole run."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from queryspy._suite import is_whole_suite
from queryspy.pytest_plugin import pytest_deselected

from .test_plugin import BOILERPLATE, make_shop

SHOP = """

def load(session):
    return session.scalars(select(User).options(selectinload(User.addresses))).all()


def load_for_one(session):
    return session.scalars(select(User).options(selectinload(User.addresses))).all()
"""

COUNTS = "def test_counts(session):\n    assert len(load(session)) == 3\n"
READS = "def test_reads(session):\n    assert load(session)[0].addresses\n"
BROKEN = "def test_broken(session):\n    assert load(session) == []\n"
SAYS = "*queryspy: no test reads what these queries load*"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + SHOP)
    pytester.makeini("[pytest]\nqueryspy_fail_on = unused_eager_load\n")
    return pytester


def _suite(project: pytest.Pytester, **files: str) -> None:
    for name, body in files.items():
        target = project.path / f"{name.replace('__', '/')}.py"
        target.parent.mkdir(exist_ok=True)
        target.write_text(f"import pytest\nfrom shop import load, load_for_one\n\n\n{body}")


def _run(project: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return project.runpytest("-p", "no:asyncio", *arguments)


def test_what_no_test_reads_fails_the_run(project: pytest.Pytester) -> None:
    _suite(project, test_a=COUNTS, test_b=COUNTS)
    result = _run(project)
    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(
        [
            SAYS,
            "unused eager load: nothing read User.addresses (2x)",
            "  triggered from *shop.py:* in load()",
            "  SELECT *",
            "  fix: drop the option that loads User.addresses from this query, or pass it only "
            "where the rows are read",
        ]
    )


@pytest.mark.parametrize("order", [(COUNTS, READS), (READS, COUNTS)])
def test_one_test_that_reads_it_is_enough(project: pytest.Pytester, order: tuple[str, str]) -> None:
    _suite(project, test_a=order[0], test_b=order[1])
    result = _run(project)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line(SAYS)


def test_each_place_is_judged_on_its_own(project: pytest.Pytester) -> None:
    other = COUNTS.replace("load(", "load_for_one(")
    _suite(project, test_a=READS, test_b=other)
    result = _run(project)
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["  triggered from *shop.py:* in load_for_one()"])
    result.stdout.no_fnmatch_line("*in load()")


def test_without_stacks_a_relationship_is_one_place(project: pytest.Pytester) -> None:
    _suite(project, test_a=COUNTS, test_b=COUNTS.replace("load(", "load_for_one("))
    result = _run(project, "-o", "queryspy_capture_stacks=false")
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.stdout.fnmatch_lines(["unused eager load: nothing read User.addresses (2x)"])
    result.stdout.no_fnmatch_line("*triggered from*")


def _asks_for_everything(tmp_path: Path, started_in: str, argument: str) -> bool:
    config = SimpleNamespace(
        invocation_params=SimpleNamespace(dir=tmp_path / started_in, args=(argument,)),
        getoption=lambda name, default: default,
        rootpath=tmp_path,
        args=[argument],
        getini=lambda name: ["tests"] if name == "testpaths" else [],
    )
    return is_whole_suite(config, deselections=0)  # type: ignore[arg-type]


def test_paths_start_where_pytest_did(tmp_path: Path) -> None:
    """An argument is relative to the folder of the command, and ``testpaths`` to
    that of the configuration. Neither has to be the working directory."""
    assert _asks_for_everything(tmp_path, ".", "tests")
    assert _asks_for_everything(tmp_path, "docs", "../tests")
    assert _asks_for_everything(tmp_path, "tests", ".")
    assert not _asks_for_everything(tmp_path, "docs", "tests")
    assert not _asks_for_everything(tmp_path, "tests", "unit")


@pytest.mark.parametrize(
    ("ini", "arguments", "judged"),
    [
        ("", (), True),
        ("", (".",), True),
        ("", ("tests",), True),
        ("", ("tests/test_a.py",), False),
        ("", ("tests/test_a.py::test_counts",), False),
        ("", ("-k", "counts"), False),
        ("testpaths = tests", (), True),
        ("testpaths = tests", ("tests",), True),
        ("testpaths = tests", (".",), True),
        ("testpaths = tests", ("tests/test_a.py",), False),
        ("testpaths = tests more", ("tests",), False),
        ("testpaths = tests more", ("tests", "more"), True),
    ],
)
def test_only_the_whole_suite_can_tell(
    project: pytest.Pytester, ini: str, arguments: tuple[str, ...], judged: bool
) -> None:
    project.makeini(f"[pytest]\nqueryspy_fail_on = unused_eager_load\npythonpath = .\n{ini}\n")
    _suite(project, tests__test_a=COUNTS, more__test_b="def test_other():\n    pass\n")
    result = _run(project, *arguments)
    assert result.ret == (pytest.ExitCode.TESTS_FAILED if judged else pytest.ExitCode.OK)
    if not judged:
        result.stdout.no_fnmatch_line(SAYS)


def test_a_run_that_failed_cannot_tell(project: pytest.Pytester) -> None:
    """The test that stopped early may have been about to read it."""
    _suite(project, test_a=COUNTS, test_b=BROKEN)
    result = _run(project)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.no_fnmatch_line(SAYS)


@pytest.mark.parametrize(("body", "passes"), [(COUNTS, False), (READS, True)])
def test_a_test_can_answer_for_itself(project: pytest.Pytester, body: str, passes: bool) -> None:
    marked = f'@pytest.mark.queryspy(fail_on="unused_eager_load")\n{body}'
    _suite(project, test_a=marked)
    for ini in ("none", "unused_eager_load"):
        result = _run(project, "-o", f"queryspy_fail_on={ini}", "test_a.py")
        result.assert_outcomes(passed=int(passes), failed=int(not passes))
        if not passes:
            result.stdout.fnmatch_lines(["*UnusedEagerLoadError*"])


def _report(project: pytest.Pytester, *arguments: str) -> list[tuple[str, int, str]]:
    _run(project, "--queryspy-report=out.json", *arguments)
    findings: list[dict[str, Any]] = json.loads((project.path / "out.json").read_text())["findings"]
    return [(f["kind"], f["count"], f["origin"]) for f in findings]


def test_the_report_names_the_first_test(project: pytest.Pytester) -> None:
    _suite(project, test_a=COUNTS, test_b=COUNTS)
    expected = [("unused_eager_load", 2, "test_a.py::test_counts")]
    assert _report(project) == expected
    _suite(project, test_b=READS)
    assert _report(project) == []


def test_the_baseline_tolerates_what_it_lists(project: pytest.Pytester) -> None:
    _suite(project, test_a=COUNTS)
    baseline = "--queryspy-baseline=qs.json"
    assert _run(project, baseline, "--queryspy-baseline-update").ret == pytest.ExitCode.OK
    (entry,) = json.loads((project.path / "qs.json").read_text())["entries"]
    assert (entry["kind"], entry["label"]) == ("unused_eager_load", "User.addresses")

    tolerated = _run(project, baseline)
    assert tolerated.ret == pytest.ExitCode.OK
    tolerated.stdout.no_fnmatch_line("*no longer*")

    _suite(project, test_b=COUNTS.replace("load(", "load_for_one("))
    grown = _run(project, baseline)
    assert grown.ret == pytest.ExitCode.TESTS_FAILED
    grown.stdout.fnmatch_lines(["  triggered from *shop.py:* in load_for_one()"])
    grown.stdout.no_fnmatch_line("*in load()")


def test_a_run_that_cannot_tell_does_not_call_an_entry_stale(project: pytest.Pytester) -> None:
    _suite(project, test_a=COUNTS)
    _run(project, "--queryspy-baseline=qs.json", "--queryspy-baseline-update")
    part = _run(project, "--queryspy-baseline=qs.json", "test_a.py")
    part.stdout.no_fnmatch_line("*no longer*")
    _suite(project, test_a=READS)
    whole = _run(project, "--queryspy-baseline=qs.json")
    whole.stdout.fnmatch_lines(["queryspy: 1 baseline entry no longer occurs:"])


@pytest.mark.parametrize("last", [COUNTS, READS])
def test_workers_put_their_notes_together(project: pytest.Pytester, last: str) -> None:
    pytest.importorskip("xdist")
    _suite(project, test_a=COUNTS, test_b=COUNTS, test_c=last)
    result = _run(project, "-n", "2", "--dist", "each" if last is COUNTS else "loadfile")
    judged = last is COUNTS
    assert result.ret == (pytest.ExitCode.TESTS_FAILED if judged else pytest.ExitCode.OK)
    assert (SAYS.strip("*") in result.stdout.str()) is judged


def test_workers_that_left_a_test_out(project: pytest.Pytester) -> None:
    pytest.importorskip("xdist")
    _suite(project, test_a=COUNTS, test_b="def test_other():\n    pass\n")
    result = _run(project, "-n", "2", "-k", "counts")
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK


def test_nothing_deselected() -> None:
    """A plugin may say so with an empty list."""
    pytest_deselected([])


def test_a_session_of_the_suite_is_seen_through(project: pytest.Pytester) -> None:
    """One test reads it through a stand-in for the session, another calls the
    same function directly and counts. It is one place, and it is read."""
    stand_in = """
class Passing:
    def __init__(self, session):
        self.session = session

    def scalars(self, statement):
        self.result = self.session.scalars(statement)
        return self

    def all(self):
        return list(self.result)


def test_through_a_stand_in(session):
    assert load(Passing(session))[0].addresses
"""
    _suite(project, tests__test_a=COUNTS, tests__test_b=stand_in)
    result = _run(project, "-o", "pythonpath=.")
    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK


def test_what_the_tests_load_themselves_is_theirs(project: pytest.Pytester) -> None:
    own = """
def test_own(session):
    from shop import User, select, selectinload

    assert session.scalars(select(User).options(selectinload(User.addresses))).all()
"""
    _suite(project, tests__test_a=own)
    assert _run(project, "-o", "pythonpath=.").ret == pytest.ExitCode.OK
