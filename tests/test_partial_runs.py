"""A baseline and a run that did not see everything."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from queryspy._suite import is_whole_suite

from .test_plugin import BOILERPLATE

NAMES = """

def names(session):
    for number in (1, 2, 3):
        session.get(User, number)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    """Two tests with a finding each, both in the baseline."""
    pytester.makepyfile(shop=BOILERPLATE + NAMES)
    pytester.makeconftest("from shop import *")
    pytester.makeini("[pytest]\n")
    _write(pytester, lazy="n_plus_one(session)", names="names(session)")
    _run(pytester, "--queryspy-baseline-update")
    assert _kinds(pytester) == ["lazy_load", "repeated_statement"]
    return pytester


def _write(project: pytest.Pytester, **tests: str) -> None:
    for name, body in tests.items():
        (project.path / f"test_{name}.py").write_text(
            f"from shop import *\n\ndef test_{name}(session):\n    {body}\n"
        )


def _run(project: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return project.runpytest("-p", "no:asyncio", "--queryspy-baseline=b.json", *arguments)


def _kinds(project: pytest.Pytester) -> list[str]:
    return [e["kind"] for e in json.loads((project.path / "b.json").read_text())["entries"]]


PARTS = {
    "a file": ("test_lazy.py",),
    "a word": ("-k", "lazy"),
    "a file left out": ("--ignore=test_names.py",),
    "files left out by a pattern": ("--ignore-glob=*names*",),
    "a test left out": ("--deselect", "test_names.py::test_names"),
}


@pytest.mark.parametrize("part", PARTS.values(), ids=PARTS)
def test_a_part_of_the_suite_calls_nothing_gone(
    project: pytest.Pytester, part: tuple[str, ...]
) -> None:
    result = _run(project, *part)
    assert result.parseoutcomes()["passed"] == 1
    result.stdout.no_fnmatch_line("*baseline entr*")


@pytest.mark.parametrize("part", PARTS.values(), ids=PARTS)
def test_a_part_of_the_suite_only_adds(project: pytest.Pytester, part: tuple[str, ...]) -> None:
    result = _run(project, "--queryspy-baseline-update", *part)
    result.stdout.fnmatch_lines(
        [
            "*queryspy: wrote 2 baseline entries to b.json",
            "  kept 1 not seen in this run, which left out a part of the suite",
        ]
    )
    assert _kinds(project) == ["lazy_load", "repeated_statement"]


def test_a_part_of_the_suite_prunes_nothing(project: pytest.Pytester) -> None:
    before = (project.path / "b.json").read_text()
    result = _run(project, "--queryspy-baseline-prune", "test_lazy.py")
    result.stdout.fnmatch_lines(
        ["*queryspy: b.json left unchanged by a run that left out a part of the suite"]
    )
    assert (project.path / "b.json").read_text() == before


def test_the_tests_that_failed_last_time_are_a_part(project: pytest.Pytester) -> None:
    """pytest skips the other files without telling its plugins."""
    _write(project, lazy="assert False")
    _run(project).assert_outcomes(passed=1, failed=1)
    _write(project, lazy="pass")
    again = _run(project, "--lf")
    again.assert_outcomes(passed=1)
    again.stdout.no_fnmatch_line("*baseline entr*")


def test_without_the_plugin_that_has_lf(project: pytest.Pytester) -> None:
    result = _run(project, "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    assert result.ret == pytest.ExitCode.OK


def test_a_run_that_fails_only_adds(project: pytest.Pytester) -> None:
    """The test that stopped did not get to its queries."""
    _write(project, names="assert False")
    result = _run(project, "--queryspy-baseline-update")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["  kept 1 not seen in this run, which did not pass"])
    assert _kinds(project) == ["lazy_load", "repeated_statement"]


def test_a_whole_run_that_passes_takes_out_what_is_gone(project: pytest.Pytester) -> None:
    _write(project, names="pass")
    result = _run(project, "--queryspy-baseline-update")
    result.stdout.fnmatch_lines(["*queryspy: wrote 1 baseline entry to b.json"])
    result.stdout.no_fnmatch_line("*kept*")
    assert _kinds(project) == ["lazy_load"]


def test_workers_say_that_they_left_something_out(project: pytest.Pytester) -> None:
    """Under pytest-xdist only they know which tests a word selects."""
    result = _run(project, "-n", "2", "--queryspy-baseline-update", "-k", "lazy")
    result.stdout.fnmatch_lines(["  kept 1 not seen in this run, which left out a part of the*"])
    assert _kinds(project) == ["lazy_load", "repeated_statement"]


@pytest.mark.parametrize(
    ("testpaths", "arguments", "whole"),
    [
        ([], ["."], True),
        ([], ["tests"], True),
        ([], ["tests/test_a.py"], False),
        (["tests"], ["tests"], True),
        (["tests"], ["."], True),
        (["tests"], ["tests/unit"], False),
        (["tests", "more"], ["tests"], False),
        (["tests", "more"], ["tests", "more"], True),
    ],
)
def test_which_paths_are_the_whole_suite(
    tmp_path: Path, testpaths: list[str], arguments: list[str], whole: bool
) -> None:
    (tmp_path / "tests").mkdir()
    config = SimpleNamespace(
        invocation_params=SimpleNamespace(dir=tmp_path, args=tuple(arguments)),
        getoption=lambda name, default: default,
        rootpath=tmp_path,
        args=arguments,
        getini=lambda name: testpaths,
    )
    assert is_whole_suite(config, deselected=False) is whole  # type: ignore[arg-type]


def test_what_the_project_always_leaves_out_is_no_part(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\naddopts = --ignore=test_names.py\n")
    _run(project).stdout.fnmatch_lines(["*queryspy: 1 baseline entry no longer occurs:"])
