"""The query is sent in one function and repeated by a loop in another.

A project that keeps its queries in functions of their own has every N+1 that way. The
function with the query is right; the loop is what has to change, so a finding names it,
and a baseline knows one loop from another.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from queryspy import AppFrame, Finding
from queryspy._baseline import BaselineEntry, entry_for, split, stale
from queryspy._report import render_finding
from queryspy._serialize import to_dict, to_sarif
from queryspy._set_up import once_each

from .test_plugin import BOILERPLATE, make_shop

QUERIES = """

def by_id(session, number):
    return session.scalars(select(User).where(User.id == number)).one_or_none()


def names(session):
    for number in (1, 2, 3):
        by_id(session, number)


def report(session):
    return [by_id(session, number) for number in (1, 2, 3, 4)]


def total(session):
    return sum(by_id(session, number).id for number in (1, 2, 3))


def down(session, number):
    if number:
        by_id(session, number)
        down(session, number - 1)


def every_month(session):
    for _month in range(2):
        names(session)


class Admin:
    def export(self, session):
        return {number: by_id(session, number) for number in (1, 2, 3)}
"""

SENT = "  triggered from *shop.py:* in by_id()"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + QUERIES)
    pytester.makeini("[pytest]\n")
    return pytester


def _run(project: pytest.Pytester, *arguments: str, **tests: str) -> pytest.RunResult:
    for name, body in tests.items():
        (project.path / f"test_{name}.py").write_text(
            f"from shop import *\n\ndef test_{name}(session):\n    {body}\n"
        )
    return project.runpytest_subprocess("-p", "no:asyncio", "--queryspy-strict", *arguments)


def _entries(project: pytest.Pytester) -> list[dict[str, Any]]:
    entries = json.loads((project.path / "b.json").read_text())["entries"]
    return [{**entry, "label": ""} for entry in entries]


def _entry(function: str | None) -> dict[str, Any]:
    entry = {"kind": "repeated_statement", "label": "", "file": "shop.py", "function": "by_id"}
    return (
        entry if function is None else {**entry, "loop": {"file": "shop.py", "function": function}}
    )


LOOPS = {
    "names(session)": "names",
    "report(session)": "report",
    "total(session)": "total",
    "Admin().export(session)": "export",
}


@pytest.mark.parametrize(("body", "function"), LOOPS.items(), ids=LOOPS.values())
def test_a_finding_names_the_loop(project: pytest.Pytester, body: str, function: str) -> None:
    result = _run(project, work=body)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([f"*{SENT}", f"*  in the loop at *shop.py:* in {function}()"])


def test_the_line_is_the_one_that_comes_round_again(project: pytest.Pytester) -> None:
    result = _run(project, work="names(session)")
    lines = (project.path / "shop.py").read_text().splitlines()
    line = lines.index("def names(session):") + 3
    result.stdout.fnmatch_lines([f"*  in the loop at *shop.py:{line} in names()"])


def test_a_loop_around_the_query_itself_is_named_once(project: pytest.Pytester) -> None:
    result = _run(project, work="n_plus_one(session)")
    result.stdout.fnmatch_lines(["*  triggered from *shop.py:* in n_plus_one()"])
    result.stdout.no_fnmatch_line("*in the loop at*")
    _run(project, "--queryspy-report=r.json")
    (finding,) = json.loads((project.path / "r.json").read_text())["findings"]
    assert finding["loop"] == finding["location"]


def test_of_two_loops_the_inner_one_is_named(project: pytest.Pytester) -> None:
    result = _run(project, work="every_month(session)")
    result.stdout.fnmatch_lines(["*  in the loop at *shop.py:* in names()"])


def test_a_function_that_calls_itself_has_no_loop_to_name(project: pytest.Pytester) -> None:
    result = _run(project, "--queryspy-baseline=b.json", work="down(session, 3)")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines([f"*{SENT}"])
    result.stdout.no_fnmatch_line("*in the loop at*")


def test_without_stacks_there_is_no_place_at_all(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_capture_stacks = false\n")
    result = _run(project, "--queryspy-report=r.json", work="names(session); report(session)")
    result.stdout.no_fnmatch_line("*in the loop at*")
    (finding,) = json.loads((project.path / "r.json").read_text())["findings"]
    assert "loop" not in finding


def test_each_loop_is_a_finding_of_its_own(project: pytest.Pytester) -> None:
    """Also in one test, where only the larger was reported before."""
    result = _run(project, "--queryspy-report=r.json", work="names(session); report(session)")
    result.assert_outcomes(failed=1)
    findings = json.loads((project.path / "r.json").read_text())["findings"]
    assert [(f["count"], f["loop"]["function"]) for f in findings] == [(4, "report"), (3, "names")]
    assert {f["location"]["function"] for f in findings} == {"by_id"}


# ------------------------------------------------------------------------- a baseline


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["one process", "workers"])
def test_a_new_loop_over_a_known_query_is_new(
    project: pytest.Pytester, workers: tuple[str, ...]
) -> None:
    if workers:
        pytest.importorskip("xdist")
    arguments = ("--queryspy-baseline=b.json", *workers)
    _run(project, "--queryspy-baseline-update", *arguments, old="names(session)")
    assert _entries(project) == [_entry("names")]
    _run(project, *arguments).assert_outcomes(passed=1)

    result = _run(project, *arguments, new="report(session)")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*  in the loop at *shop.py:* in report()"])


def _forget_the_loops(project: pytest.Pytester) -> None:
    """The file as 0.12 wrote it."""
    path = project.path / "b.json"
    document = json.loads(path.read_text())
    for entry in document["entries"]:
        del entry["loop"]
    path.write_text(json.dumps(document))


@pytest.fixture
def older(project: pytest.Pytester) -> pytest.Pytester:
    """Two loops over one query, and a baseline from before loops were known."""
    update = ("--queryspy-baseline=b.json", "--queryspy-baseline-update")
    _run(project, *update, names="names(session)")
    _forget_the_loops(project)
    _run(project, names="names(session)", report="report(session)")
    return project


def test_an_entry_without_a_loop_stands_for_any(older: pytest.Pytester) -> None:
    result = _run(older, "--queryspy-baseline=b.json", "--queryspy-baseline-prune")
    result.assert_outcomes(passed=2)
    result.stdout.no_fnmatch_line("*no longer occur*")
    assert _entries(older) == [_entry(None)]


def test_an_update_writes_the_loops_down(older: pytest.Pytester) -> None:
    result = _run(older, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result.stdout.fnmatch_lines(["*  repeated_statement: 2 added, 1 removed, 2 now"])
    assert _entries(older) == [_entry("names"), _entry("report")]


def test_an_update_from_a_part_keeps_what_stands_for_any(older: pytest.Pytester) -> None:
    """It saw one of the loops. The other is in a test it did not run."""
    update = ("--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result = _run(older, *update, "test_names.py")
    result.stdout.no_fnmatch_line("*kept*")
    assert _entries(older) == [_entry(None)]
    _run(older, "--queryspy-baseline=b.json").assert_outcomes(passed=2)


def test_a_loop_that_is_gone_is_named(project: pytest.Pytester) -> None:
    baseline = "--queryspy-baseline=b.json"
    tests = {"names": "names(session)", "report": "report(session)"}
    _run(project, baseline, "--queryspy-baseline-update", **tests)
    result = _run(project, baseline, "--queryspy-baseline-prune", report="pass")
    result.stdout.fnmatch_lines(
        ["  - repeated_statement * at shop.py:by_id() in a loop at shop.py:report()"]
    )
    assert _entries(project) == [_entry("names")]


def test_the_line_of_a_baseline_entry_can_be_ignored(project: pytest.Pytester) -> None:
    project.makeini(
        "[pytest]\nqueryspy_ignore =\n"
        "    repeated_statement SELECT * at shop.py:by_id() in a loop at shop.py:report()\n"
    )
    result = _run(project, names="names(session)", report="report(session)")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*  in the loop at *shop.py:* in names()"])


@pytest.mark.parametrize("place", ["*", "* in a loop at shop.py", "* in a loop at *:report()"])
def test_a_line_with_a_loop_needs_the_stacks(project: pytest.Pytester, place: str) -> None:
    """Without them no place is known, so nothing can be said about the line."""
    project.makeini(
        "[pytest]\nqueryspy_capture_stacks = false\n"
        f"queryspy_ignore = lazy_load User.x at {place}\n"
    )
    result = _run(project, work="pass")
    assert ("nothing to hide" in result.stdout.str()) is (place == "*")


# --------------------------------------------------------------------------- the parts

SENT_AT = AppFrame("/app/queries.py", 9, "by_id")
FOUND = Finding("lazy_load", "User.addresses", 3, "SELECT 1", SENT_AT)
A = replace(FOUND, loop=AppFrame("/app/a.py", 5, "a"))
B = replace(FOUND, loop=AppFrame("/app/b.py", 5, "a"))
C = replace(FOUND, loop=AppFrame("/app/a.py", 5, "c"))


def _known(*findings: Finding) -> set[BaselineEntry]:
    return {entry_for(finding, root="/app") for finding in findings}


@pytest.mark.parametrize(
    ("baseline", "new"),
    [
        (_known(A), [B, C]),
        (_known(A, B), [C]),
        (_known(FOUND), []),
        (_known(A, FOUND), []),
        (_known(replace(A, label="User.name")), [FOUND, A, B, C]),
    ],
    ids=["one loop", "two loops", "any loop", "one and any", "another label"],
)
def test_what_a_baseline_lets_pass(baseline: set[BaselineEntry], new: list[Finding]) -> None:
    """A finding whose loop is not known passes with any entry of its place."""
    everything = [FOUND, A, B, C]
    found, known = split(everything, baseline, root="/app")
    assert found == new
    assert known == [finding for finding in everything if finding not in new]


def test_what_is_gone_from_a_baseline() -> None:
    assert stale(_known(A, B, C), [B], root="/app") == sorted(_known(A, C), key=str)
    assert stale(_known(A, B), [FOUND], root="/app") == []
    assert stale(_known(FOUND), [A], root="/app") == []
    assert stale(_known(FOUND), [], root="/app") == [*_known(FOUND)]


def test_set_ups_with_two_loops_are_two() -> None:
    more = replace(A, count=5)
    assert once_each([A, B, more, C]) == [more, B, C]


def test_a_loop_on_the_same_line_of_another_file_is_somewhere_else() -> None:
    elsewhere = replace(FOUND, loop=AppFrame("/app/a.py", 9, "a"))
    assert "  in the loop at /app/a.py:9 in a()" in render_finding(elsewhere).splitlines()
    same = replace(FOUND, loop=replace(SENT_AT, function="other"))
    assert "in the loop" not in render_finding(same)


def test_the_reports_say_where_the_loop_is() -> None:
    assert to_dict(A, root="/app")["loop"] == {"file": "a.py", "line": 5, "function": "a"}
    (result,) = json.loads(to_sarif([A], version="1", root="/app"))["runs"][0]["results"]
    assert result["relatedLocations"] == [
        {
            "physicalLocation": {
                "artifactLocation": {"uri": "a.py"},
                "region": {"startLine": 5},
            },
            "message": {"text": "The loop it runs in"},
        }
    ]
    (result,) = json.loads(to_sarif([FOUND], version="1"))["runs"][0]["results"]
    assert "relatedLocations" not in result
