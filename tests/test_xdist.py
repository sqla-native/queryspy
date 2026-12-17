"""The pytest plugin under pytest-xdist.

Each worker sees only its share of the tests, and the controller sees none. A
report or a baseline written per process is therefore wrong in every process:
before 0.7 the controller finished last and overwrote the baseline with zero
entries, and every worker called the entries it did not happen to run stale.

The first half runs real xdist sessions, with the controller in this process
and the workers as subprocesses, and compares them with the same run without
xdist. The second half pins the hand-off itself, because the worker side runs in
a subprocess that coverage does not follow.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from queryspy._detect import Finding
from queryspy._frames import AppFrame
from queryspy.pytest_plugin import (
    _FINDINGS,
    _LOST_WORKERS,
    _WORKER_OUTPUT_KEY,
    _decode,
    _encode,
    pytest_sessionfinish,
    pytest_testnodedown,
)

from .test_plugin import BOILERPLATE

pytest.importorskip("xdist")

# Four tests with findings and four without, so that with two workers each
# worker is all but certain to miss some of the findings.
SUITE = """
from conftest import eager, n_plus_one, one_by_one

def test_lazy(session):
    n_plus_one(session)

def test_repeat(session):
    one_by_one(session)

def test_lazy_again(session):
    n_plus_one(session)

def test_repeat_again(session):
    one_by_one(session)

def test_clean_1(session):
    eager(session)

def test_clean_2(session):
    eager(session)

def test_clean_3(session):
    eager(session)

def test_clean_4(session):
    eager(session)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(BOILERPLATE)
    pytester.makepyfile(test_suite=SUITE)
    return pytester


def run(project: pytest.Pytester, *args: str) -> pytest.RunResult:
    # Same reason as test_plugin.run: the inner run must not load
    # pytest-asyncio under the outer session's warnings-as-errors.
    return project.runpytest("-p", "no:asyncio", "-p", "no:cacheprovider", *args)


def xdist(project: pytest.Pytester, *args: str) -> pytest.RunResult:
    if "MUTANT_UNDER_TEST" in os.environ:
        # Under mutmut the worker subprocesses inherit its trampolines, which
        # report to the parent mutmut process they cannot reach. The hand-off
        # itself is still mutated, through the unit tests at the end.
        pytest.skip("real xdist sessions do not run under mutmut")
    # loadscope would keep a module on one worker; load spreads single tests.
    return run(project, "-n", "2", "--dist", "load", *args)


def findings_in(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text())["findings"]  # type: ignore[no-any-return]


def test_baseline_update_matches_the_serial_run(project: pytest.Pytester) -> None:
    run(project, "--queryspy-baseline=serial.json", "--queryspy-baseline-update")
    result = xdist(project, "--queryspy-baseline=parallel.json", "--queryspy-baseline-update")

    result.assert_outcomes(passed=8)
    serial = (project.path / "serial.json").read_text()
    assert json.loads(serial)["entries"], "the serial run must record something to compare"
    assert (project.path / "parallel.json").read_text() == serial
    result.stdout.fnmatch_lines(["*queryspy: wrote 2 baseline entries to parallel.json"])
    assert "wrote 0 baseline entries" not in result.stdout.str()


def test_baseline_is_written_once(project: pytest.Pytester) -> None:
    result = xdist(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    assert result.stdout.str().count("baseline entries to b.json") == 1


def test_report_holds_every_workers_findings(project: pytest.Pytester) -> None:
    run(project, "--queryspy-report=serial.json")
    xdist(project, "--queryspy-report=parallel.json").assert_outcomes(passed=8)

    serial = findings_in(project.path / "serial.json")
    parallel = findings_in(project.path / "parallel.json")
    assert len(serial) == 4
    key = lambda f: (f["origin"], f["kind"])  # noqa: E731
    assert sorted(parallel, key=key) == sorted(serial, key=key)
    # Workers send absolute paths; the controller writes them relative to its root.
    assert {f["location"]["file"] for f in parallel} == {"conftest.py"}


def test_report_order_is_stable_across_workers(project: pytest.Pytester) -> None:
    xdist(project, "--queryspy-report=r.json")
    origins = [f["origin"] for f in findings_in(project.path / "r.json")]
    assert origins == sorted(origins)


def test_sarif_report_under_xdist(project: pytest.Pytester) -> None:
    xdist(project, "--queryspy-report=r.sarif")
    document = json.loads((project.path / "r.sarif").read_text())
    assert len(document["runs"][0]["results"]) == 4


def test_a_full_baseline_reports_nothing_stale(project: pytest.Pytester) -> None:
    run(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result = xdist(project, "--queryspy-baseline=b.json", "--queryspy-strict")

    result.assert_outcomes(passed=8)
    assert "no longer" not in result.stdout.str()


def test_a_really_stale_entry_is_still_reported(project: pytest.Pytester) -> None:
    run(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    path = project.path / "b.json"
    document = json.loads(path.read_text())
    gone = {"kind": "lazy_load", "label": "User.gone", "file": None, "function": None}
    document["entries"].append(gone)
    path.write_text(json.dumps(document))

    result = xdist(project, "--queryspy-baseline=b.json", "--queryspy-strict")

    result.assert_outcomes(passed=8)
    result.stdout.fnmatch_lines(["*queryspy: 1 baseline entry no longer occurs:"])
    result.stdout.fnmatch_lines(["  - lazy_load User.gone"])
    assert result.stdout.str().count("no longer") == 1


def test_baseline_still_gates_new_findings_on_workers(project: pytest.Pytester) -> None:
    # A baseline that knows only the lazy load: the repeated statements are new.
    run(project, "-k", "test_lazy", "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result = xdist(project, "--queryspy-baseline=b.json", "--queryspy-strict")
    result.assert_outcomes(passed=6, failed=2)
    result.stdout.fnmatch_lines(["*3 identical queries*"])


def test_the_controller_prunes_once_from_every_worker(project: pytest.Pytester) -> None:
    run(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    path = project.path / "b.json"
    document = json.loads(path.read_text())
    real = list(document["entries"])
    document["entries"].append(
        {"kind": "lazy_load", "label": "Gone.items", "file": "x.py", "function": "f"}
    )
    path.write_text(json.dumps(document))

    result = xdist(
        project, "--queryspy-baseline=b.json", "--queryspy-strict", "--queryspy-baseline-prune"
    )
    result.assert_outcomes(passed=8)
    assert json.loads(path.read_text())["entries"] == real


def test_strict_fails_on_workers(project: pytest.Pytester) -> None:
    xdist(project, "--queryspy-strict").assert_outcomes(passed=4, failed=4)


def test_a_crashed_worker_leaves_the_baseline_alone(project: pytest.Pytester) -> None:
    run(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    before = (project.path / "b.json").read_text()
    project.makepyfile(test_crash="import os\n\ndef test_crash():\n    os._exit(1)\n")

    result = xdist(project, "--queryspy-baseline=b.json", "--queryspy-baseline-update")

    result.stdout.fnmatch_lines(["*queryspy: worker gw* stopped without reporting*"])
    result.stdout.fnmatch_lines(
        ["*queryspy: baseline left unchanged because the run is incomplete"]
    )
    assert (project.path / "b.json").read_text() == before
    assert "no longer" not in result.stdout.str()


def test_a_crashed_worker_still_gets_a_report(project: pytest.Pytester) -> None:
    project.makepyfile(test_crash="import os\n\ndef test_crash():\n    os._exit(1)\n")
    result = xdist(project, "--queryspy-report=r.json")
    result.stdout.re_match_lines(
        [
            r".*queryspy: worker gw\d stopped without reporting; "
            r"findings from their tests are missing$"
        ]
    )
    assert "baseline left unchanged" not in result.stdout.str()
    assert (project.path / "r.json").exists()


def test_without_xdist_loaded(project: pytest.Pytester) -> None:
    # The node-down hook is optional: with xdist disabled it must not be an
    # unknown-hook error.
    result = run(project, "-p", "no:xdist", "--queryspy-report=r.json")
    result.assert_outcomes(passed=8)
    assert len(findings_in(project.path / "r.json")) == 4


def test_n_0_is_an_ordinary_run(project: pytest.Pytester) -> None:
    result = run(project, "-n", "0", "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result.stdout.fnmatch_lines(["*queryspy: wrote 2 baseline entries to b.json"])


# -- the hand-off, piece by piece ---------------------------------------------

FRAME = AppFrame(filename="/repo/app.py", lineno=12, function="list_users")


def finding(origin: str | None, *, frame: AppFrame | None = FRAME, count: int = 3) -> Finding:
    return Finding(
        kind="lazy_load",
        label="User.addresses",
        count=count,
        sql="SELECT 1",
        frame=frame,
        entity="Address",
        uselist=True,
        origin=origin,
    )


@pytest.mark.parametrize(
    "original",
    [
        finding("t.py::a"),
        finding(None, frame=None),
        Finding("repeated_statement", "SELECT x", 2, "SELECT x", None),
    ],
)
def test_encode_round_trips(original: Finding) -> None:
    assert _decode(_encode(original)) == original


def test_encoding_is_plain_data() -> None:
    # execnet carries only builtin types; a dataclass would fail to serialize.
    encoded = _encode(finding("t.py::a"))
    assert json.loads(json.dumps(encoded)) == encoded


class FakeConfig:
    def __init__(self, **attributes: Any) -> None:
        self.stash = pytest.Stash()
        for name, value in attributes.items():
            setattr(self, name, value)


def test_a_worker_hands_its_findings_over_instead_of_writing(tmp_path: Path) -> None:
    config = FakeConfig(workerinput={"workerid": "gw0"}, workeroutput={})
    config.stash[_FINDINGS] = [finding("t.py::a"), finding("t.py::b", frame=None)]

    # Nothing the worker would touch is set up; reaching it would raise.
    pytest_sessionfinish(SimpleNamespace(config=config), 0)  # type: ignore[arg-type]

    assert [_decode(item) for item in config.workeroutput[_WORKER_OUTPUT_KEY]] == [
        finding("t.py::a"),
        finding("t.py::b", frame=None),
    ]


def test_a_worker_with_nothing_found_sends_an_empty_list() -> None:
    config = FakeConfig(workerinput={"workerid": "gw0"}, workeroutput={})
    pytest_sessionfinish(SimpleNamespace(config=config), 0)  # type: ignore[arg-type]
    # An empty list, not a missing key: missing means the worker was lost.
    assert config.workeroutput[_WORKER_OUTPUT_KEY] == []


def node(config: FakeConfig, workeroutput: dict[str, Any] | None, workerid: str = "gw0") -> Any:
    attributes: dict[str, Any] = {"config": config, "workerinput": {"workerid": workerid}}
    if workeroutput is not None:
        attributes["workeroutput"] = workeroutput
    return SimpleNamespace(**attributes)


def test_node_down_merges_and_orders_by_test() -> None:
    config = FakeConfig()
    worse = finding("t.py::b", count=9)
    milder = finding("t.py::b", count=2)
    pytest_testnodedown(
        node(config, {_WORKER_OUTPUT_KEY: [_encode(f) for f in (worse, milder)]}), None
    )
    pytest_testnodedown(node(config, {_WORKER_OUTPUT_KEY: [_encode(finding("t.py::a"))]}), None)

    merged = config.stash[_FINDINGS]
    assert [f.origin for f in merged] == ["t.py::a", "t.py::b", "t.py::b"]
    # Within one test the worker's worst-first order is kept, not re-sorted.
    assert [f.count for f in merged[1:]] == [9, 2]
    assert _LOST_WORKERS not in config.stash


def test_node_down_with_an_error_marks_the_worker_lost() -> None:
    config = FakeConfig()
    payload = {_WORKER_OUTPUT_KEY: [_encode(finding("t.py::a"))]}
    pytest_testnodedown(node(config, payload, "gw3"), "Not properly terminated")
    assert config.stash[_LOST_WORKERS] == ["gw3"]
    # A worker that went down with an error is not trusted, even if it sent data.
    assert config.stash.get(_FINDINGS, []) == []


def test_node_down_without_output_marks_the_worker_lost() -> None:
    config = FakeConfig()
    pytest_testnodedown(node(config, None, "gw1"), None)
    pytest_testnodedown(node(config, {"exitstatus": 0}, "gw2"), None)
    assert config.stash[_LOST_WORKERS] == ["gw1", "gw2"]


def test_a_lost_worker_without_an_id_is_still_named() -> None:
    config = FakeConfig()
    lost = SimpleNamespace(config=config)
    pytest_testnodedown(lost, "boom")
    assert config.stash[_LOST_WORKERS] == [str(lost)]


def test_the_controller_names_every_lost_worker() -> None:
    lines: list[str] = []
    reporter = SimpleNamespace(write_line=lines.append)
    config = FakeConfig(
        rootpath=Path("/repo"),
        pluginmanager=SimpleNamespace(
            get_plugin=lambda name: reporter if name == "terminalreporter" else None
        ),
        getoption=lambda name: None,
    )
    config.stash[_LOST_WORKERS] = ["gw1", "gw3"]
    pytest_sessionfinish(SimpleNamespace(config=config), 0)  # type: ignore[arg-type]
    assert lines == [
        "queryspy: workers gw1, gw3 stopped without reporting; "
        "findings from their tests are missing"
    ]
