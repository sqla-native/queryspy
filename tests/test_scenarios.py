"""A whole application, checked the way a user checks theirs.

``tests/scenarios`` is a project of its own: a ticket office with a mistake or a
good habit in each function, and a test for each. It runs once, under the plugin,
with every kind of finding turned on. What queryspy says about each function is
compared with what ``festival.catalogue`` promises, and with nothing left over.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from .scenarios.festival.catalogue import SCENARIOS

PROJECT = Path(__file__).parent / "scenarios"

# One run of the project serves them all, also under ``-n --dist loadgroup``.
pytestmark = pytest.mark.xdist_group("scenarios")

BY_THE_TESTS = {
    "test_silent_loop_in_a_test": {},
    "test_silent_loop_in_a_helper_of_the_suite": {},
    "test_silent_check_after_each_step": {},
    "test_found_loop_of_the_application": {"lazy_load": "Show.tickets"},
    "test_found_loop_of_the_application_in_each_pass": {"lazy_load": "Show.tickets"},
    "test_silent_three_at_once": {},
    "test_found_loop_of_the_application_three_at_once": {"lazy_load": "Show.tickets"},
}


class Session:
    """What a run of the project said about each of its tests."""

    def __init__(self, folder: Path) -> None:
        report, outcomes = folder / "report.json", folder / "outcomes.xml"
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:asyncio"]
        command += ["-c", "pytest.ini", "--rootdir", ".", "--queryspy-report", str(report)]
        done = subprocess.run(
            [*command, f"--junitxml={outcomes}"],
            cwd=PROJECT,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert done.returncode == pytest.ExitCode.TESTS_FAILED, done.stdout + done.stderr
        self.failures: dict[str, str | None] = {}
        for case in ElementTree.parse(outcomes).iter("testcase"):
            failure = case.find("failure")
            assert case.find("error") is None, case.attrib
            self.failures[_name(case.attrib["name"])] = (
                None if failure is None else failure.attrib["message"]
            )
        self.findings: dict[str, list[dict[str, Any]]] = {name: [] for name in self.failures}
        for finding in json.loads(report.read_text())["findings"]:
            self.findings[_name(finding["origin"])].append(finding)


def _name(test: str) -> str:
    return test.rsplit("::", 1)[-1].partition("[")[2].rstrip("]") or test.rsplit("::", 1)[-1]


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Session:
    if "MUTANT_UNDER_TEST" in os.environ:
        pytest.skip("a process of its own does not run under mutmut")
    return Session(tmp_path_factory.mktemp("scenarios"))


def _keeps(project: Session, name: str, expected: dict[str, str]) -> bool:
    """Whether these kinds were reported, about these labels, and nothing else."""
    said = [(finding["kind"], finding["label"]) for finding in project.findings[name]]
    # The report and the verdict of the test have to agree, whatever they say.
    failure = project.failures[name]
    assert (failure is not None) is bool(said), (name, failure)
    assert "queryspy" in (failure or "queryspy"), failure
    promised = [(kind, part) for kind, text in expected.items() for part in text.split(" and ")]

    def fits(finding: tuple[str, str], promise: tuple[str, str]) -> bool:
        return finding[0] == promise[0] and promise[1] in finding[1]

    return all(any(fits(one, promise) for one in said) for promise in promised) and all(
        any(fits(one, promise) for promise in promised) for one in said
    )


PROMISES = {name: case.expected for name, case in SCENARIOS.items() if case.holds}


@pytest.mark.parametrize(("name", "expected"), {**PROMISES, **BY_THE_TESTS}.items())
def test_a_promise(project: Session, name: str, expected: dict[str, str]) -> None:
    assert _keeps(project, name, expected), (project.findings[name], project.failures[name])


@pytest.mark.parametrize("name", [name for name in SCENARIOS if name not in PROMISES])
def test_a_known_gap(project: Session, name: str) -> None:
    """Fails when the gap is closed: move the scenario to the promises."""
    assert not _keeps(project, name, SCENARIOS[name].expected), SCENARIOS[name].gap


REPEATS = {"lazy_load", "column_load", "repeated_statement", "write_loop"}
NO_LOOP_IN_SIGHT = {
    # In a library: map(), sorted(), json, Pydantic, Jinja, or SQLAlchemy and its events.
    "serialized_by_a_helper",
    "sorted_by_what_is_inside",
    "json_encoder_that_knows_the_models",
    "fastapi_response_model",
    "fastapi_parent_in_the_response",
    "fastapi_two_levels_of_models",
    "template_with_a_loop",
    "template_that_includes_another",
    "template_with_a_filter",
    "template_with_a_condition",
    "lookup_in_a_listener_per_object",
    "noted_elsewhere_for_every_area",
    # In the code that started the thread or the task.
    "handed_to_a_thread_pool",
    "thread_for_each",
    "thread_given_the_context",
    "session_per_task",
    "task_group_with_a_query_each",
    "keys_awaited_before_the_next_is_known",
    "executor_of_the_event_loop",
}


def test_a_repeat_names_its_loop(project: Session) -> None:
    """All but the ones whose loop is not on the way from the test to the query."""
    without = {
        name
        for name, findings in project.findings.items()
        for finding in findings
        if finding["kind"] in REPEATS and "loop" not in finding
    }
    assert without == NO_LOOP_IN_SIGHT


def test_every_function_was_run(project: Session) -> None:
    assert project.failures.keys() == {*SCENARIOS, *BY_THE_TESTS}
