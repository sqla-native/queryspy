"""The line about repeats that a rule left out for how they look."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from queryspy import record
from queryspy._detect import Finding
from queryspy._excuses import Excuse, Excused, say_what_was_excused

from .conftest import User
from .test_plugin import BOILERPLATE, make_shop

APPLICATION = """
import time

import queryspy
from sqlalchemy import delete


def names(session, ids):
    return session.scalars(select(User.id).where(User.id.in_(ids))).all()


def in_chunks(session, ids=range(1, 7)):
    for start in range(0, len(ids), 2):
        names(session, ids[start : start + 2])


def in_pages(session, size=2):
    last = 0
    while found := session.scalars(
        select(User.id).where(User.id > last).order_by(User.id).limit(size)
    ).all():
        last = found[-1]


def by_ranges(session):
    for start in (1, 3, 5):
        session.scalars(select(User.id).where(User.id >= start, User.id < start + 2)).all()


def until_ready(session):
    for attempt in range(3):
        if session.scalar(select(User.id).where(User.id == -1)):
            break


def as_a_worker(session):
    rounds = 0
    while rounds < 3:
        rounds += 1
        session.scalars(select(User.id).where(User.id == rounds)).all()
        time.sleep(0.001)


def purge(session):
    for each in (1, 2, 3):
        session.execute(delete(User).where(User.id == -1))


def ignored(session):
    with queryspy.ignore():
        in_chunks(session)


def loop(session):
    for number in (1, 2, 3):
        session.scalar(select(User.id).where(User.id == number))
"""

NAMES = "in_chunks, in_pages, by_ranges, until_ready, as_a_worker, purge, ignored, loop"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + APPLICATION)
    pytester.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\n")
    return pytester


def _said(project: pytest.Pytester, *calls: str, options: tuple[str, ...] = ()) -> list[str]:
    """What the end of a run says about excused repeats, with a test for each call."""
    tests = [f"def test_{number}(session): {call}(session)" for number, call in enumerate(calls)]
    project.makepyfile(test_it="\n".join([f"import pytest\nfrom shop import {NAMES}", *tests]))
    result = project.runpytest_subprocess("-p", "no:asyncio", *options)
    result.assert_outcomes(passed=len(calls))
    lines = result.outlines
    starts = [number for number, line in enumerate(lines) if "deliberate" in line]
    if not starts:
        return []
    said = lines[starts[0] :]
    return [said[0], *(line for line in said[1:] if line.startswith("  "))]


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["alone", "with workers"])
def test_a_run_says_how_many_and_why(project: pytest.Pytester, workers: tuple[str, ...]) -> None:
    calls = ("in_chunks", "in_chunks", "in_pages", "by_ranges", "until_ready", "as_a_worker")
    assert _said(project, *calls, options=workers) == [
        "queryspy: 5 repeats look deliberate and were not reported: chunks of a list (1), "
        "pages of a result (1), ranges of a key (1), rounds of a worker (1), "
        "waiting for an answer (1)",
        "  run with -v to see where",
    ]


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["alone", "with workers"])
def test_a_verbose_run_says_where(project: pytest.Pytester, workers: tuple[str, ...]) -> None:
    """In the loop, and not in the function below it that sends the query."""
    said = _said(project, "in_pages", "in_chunks", options=("-v", *workers))
    source = (project.path / "shop.py").read_text(encoding="utf-8").splitlines()
    chunks = source.index("        names(session, ids[start : start + 2])") + 1
    assert said[0] == "queryspy: 2 repeats look deliberate and were not reported:"
    assert said[1].startswith(f"  - chunks of a list at shop.py:{chunks} ")
    assert said[1].endswith(" in in_chunks(), 3 times")
    assert said[2].startswith("  - pages of a result at shop.py:")
    assert len(said) == 3


def test_one_of_them(project: pytest.Pytester) -> None:
    assert _said(project, "in_chunks")[0] == (
        "queryspy: 1 repeat looks deliberate and was not reported: chunks of a list (1)"
    )


@pytest.mark.parametrize(
    ("call", "options"),
    [
        ("purge", ("-o", "queryspy_fail_on=n_plus_one,write_loop")),
        ("ignored", ()),
        ("in_chunks", ("-o", "queryspy_fail_on=write_loop")),
        ("in_chunks", ("-o", "queryspy_fail_on=none", "-o", "queryspy_budget=9")),
        ("in_chunks", ("-o", "queryspy_ignore=repeated_statement *")),
    ],
    ids=[
        "a rule that is certain",
        "ignored in the source",
        "a kind that fails nothing",
        "only a budget",
        "ignored everywhere",
    ],
)
def test_nothing_is_said(project: pytest.Pytester, call: str, options: tuple[str, ...]) -> None:
    assert _said(project, call, options=options) == []


def test_it_is_no_finding(project: pytest.Pytester) -> None:
    options = ("--queryspy-report=r.json", "--queryspy-baseline=b.json")
    said = _said(project, "in_chunks", options=(*options, "--queryspy-baseline-update"))
    assert len(said) == 2
    assert json.loads((project.path / "r.json").read_text(encoding="utf-8"))["findings"] == []
    assert json.loads((project.path / "b.json").read_text(encoding="utf-8"))["entries"] == []


def test_a_real_loop_is_still_only_reported(project: pytest.Pytester) -> None:
    project.makepyfile(test_it="from shop import loop\ndef test_a(session): loop(session)")
    result = project.runpytest_subprocess("-p", "no:asyncio")
    result.assert_outcomes(failed=1)
    result.stdout.no_fnmatch_line("*deliberate*")


def test_what_a_fixture_does(project: pytest.Pytester) -> None:
    project.makepyfile(
        test_it="import pytest\nfrom shop import in_chunks\n"
        "@pytest.fixture\ndef ready(session): in_chunks(session)\n"
        "def test_a(ready): pass"
    )
    result = project.runpytest_subprocess("-p", "no:asyncio", "-o", "queryspy_fixtures=true")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*1 repeat looks deliberate*chunks of a list (1)"])


def test_without_a_place_it_is_named_by_what_it_is(project: pytest.Pytester) -> None:
    said = _said(project, "in_pages", options=("-v", "-o", "queryspy_capture_stacks=false"))
    assert said[1].startswith("  - pages of a result at SELECT")


def _excused(count: int) -> Excused:
    finding = Finding("lazy_load", "User.team", count, "SELECT 1", frame=None)
    return Excused(finding, Excuse.PAGES)


def test_a_place_counts_once_with_the_most_it_repeated() -> None:
    excused = [_excused(2), _excused(5), _excused(3)]
    assert say_what_was_excused(excused, root="/", with_places=True) == [
        "queryspy: 1 repeat looks deliberate and was not reported:",
        "  - pages of a result at User.team, 5 times",
    ]


def test_what_a_window_reports_does_not_change(session: Session) -> None:
    with record() as spy:
        for start in range(0, 100, 50):
            session.scalars(select(User.id).where(User.id.in_(range(start, start + 50)))).all()
        for number in (1, 2):
            session.execute(text("SELECT id FROM user WHERE id = :id"), {"id": number}).all()
    excused: list[Excused] = []
    assert spy.findings_and(excused, threshold=2) == spy.findings()
    assert [each.excuse for each in excused] == [Excuse.CHUNKS]
    assert len(spy.findings()) == 1
