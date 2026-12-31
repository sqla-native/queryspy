"""The pytest plugin.

Two independent mechanisms:

* the ``queryspy`` fixture hands a live recorder to a test that wants to inspect
  queries itself;
* a ``pytest_runtest_call`` wrapper enforces budgets and the N+1 gate.

The wrapper only engages when a policy actually asks for something, so a suite
that uses neither pays nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from functools import cache
from pathlib import Path, PurePath
from typing import Any

import pytest
import sqlalchemy

from . import __version__
from ._baseline import BaselineEntry, moved
from ._baseline import load as load_baseline
from ._baseline import prune as prune_baseline
from ._baseline import save as save_baseline
from ._baseline import split as split_baseline
from ._baseline import stale as stale_entries
from ._detect import DEFAULT_THRESHOLD, Finding
from ._excuses import Excuse, Excused, say_what_was_excused
from ._frames import AppFrame
from ._ignore_list import Rule, keep_reported, parse_rules
from ._internals import lost_parts, note_lost
from ._kinds import KINDS, N_PLUS_ONE_KINDS, SUITE_KINDS, WRITE_LOOP, parse_kinds
from ._loads import uses
from ._recorder import Recorder
from ._report import render_findings, render_statements
from ._serialize import to_json, to_sarif
from ._set_up import SetUps, once_each
from ._steps import code_of, following
from ._suite import Note, is_whole_suite, judge, marked_at, notes_from, of_no_use, says
from ._unittest import has_a_context_of_its_own, leave_out_the_set_up
from ._windows import adopting_threads
from .api import QueryCountError, error_for, record

__all__ = ["queryspy"]

_MARKER = "queryspy"
_FINDINGS: pytest.StashKey[list[Finding]] = pytest.StashKey()
_BASELINE: pytest.StashKey[set[BaselineEntry]] = pytest.StashKey()
_FAIL_ON: pytest.StashKey[frozenset[str]] = pytest.StashKey()
_RULES: pytest.StashKey[tuple[Rule, ...]] = pytest.StashKey()
_LOST_WORKERS: pytest.StashKey[list[str]] = pytest.StashKey()
_NOTES: pytest.StashKey[list[Note]] = pytest.StashKey()
_SET_UPS: pytest.StashKey[SetUps] = pytest.StashKey()
_HIDING: pytest.StashKey[list[tuple[str, bool]]] = pytest.StashKey()
"""Every ``ignore()`` and exemption that a test came by, and whether it hid something."""
_EXCUSED: pytest.StashKey[list[Excused]] = pytest.StashKey()
_DESELECTIONS: pytest.StashKey[int] = pytest.StashKey()
"""How many times a plugin, or pytest itself, said that it leaves tests out."""
_IS_TEST_FILE: pytest.StashKey[Callable[[str], bool]] = pytest.StashKey()
_WORKER_NOTES_KEY = "queryspy_notes"
_WORKER_SET_UPS_KEY = "queryspy_set_ups"
_WORKER_HIDING_KEY = "queryspy_hiding"
_WORKER_EXCUSED_KEY = "queryspy_excused"
_WORKER_DESELECTIONS_KEY = "queryspy_deselections"
_WORKER_PARTS_KEY = "queryspy_lost_parts"
_WORKER_OUTPUT_KEY = "queryspy_findings"
"""Where an xdist worker hands its findings to the controller, in
``config.workeroutput``; xdist ships that dict back when the worker finishes."""
_N_PLUS_ONE = frozenset(N_PLUS_ONE_KINDS)
_REPEATS = _N_PLUS_ONE | {WRITE_LOOP}
"""The kinds that a threshold is for. One of any other is enough."""
_TEST_FOLDERS = frozenset({"test", "tests"})


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("queryspy")
    group.addoption(
        "--queryspy-strict",
        action="store_true",
        default=False,
        help="Fail any test that triggers an N+1 access pattern.",
    )
    parser.addini(
        "queryspy_budget",
        help="Maximum statements any single test may issue. Unset means no budget.",
        default="",
    )
    parser.addini(
        "queryspy_fail_on",
        help=(
            "Which findings fail a test: 'none' (default), 'n_plus_one' (every kind of N+1), "
            "or a comma-separated list of kinds: " + ", ".join(KINDS) + "."
        ),
        default="none",
    )
    parser.addini(
        "queryspy_ignore",
        type="linelist",
        help=(
            "What to leave out of the findings everywhere, one on each line: a kind and a "
            "label, and a place if need be, such as 'lazy_load User.* at app/admin/*'."
        ),
        default=[],
    )
    parser.addini(
        "queryspy_orm_only",
        type="bool",
        help=(
            "Record only statements the ORM runs as SELECTs, as before 0.7: loops of "
            "Core statements and text() reads are not reported. Default false."
        ),
        default=False,
    )
    parser.addini(
        "queryspy_test_loops",
        type="bool",
        help=(
            "Also report a repeat whose loop is in the tests, such as a request per "
            "case. Default false."
        ),
        default=False,
    )
    parser.addini(
        "queryspy_fixtures",
        type="bool",
        help=(
            "Also check what fixtures and setUp() do, and fail the run for what they "
            "repeat. Default false."
        ),
        default=False,
    )
    parser.addini(
        "queryspy_capture_stacks",
        type="bool",
        help="Attribute each query to a line of your code. Default true.",
        default=True,
    )
    group.addoption(
        "--queryspy-report",
        metavar="PATH",
        default=None,
        help="Write findings from the whole session to PATH (.sarif or .json).",
    )
    group.addoption(
        "--queryspy-report-format",
        choices=("auto", "json", "sarif"),
        default="auto",
        help="Report format. 'auto' picks SARIF for a .sarif path, else JSON.",
    )
    group.addoption(
        "--queryspy-baseline",
        metavar="PATH",
        default=None,
        help="Tolerate findings recorded in PATH; fail only on new ones.",
    )
    group.addoption(
        "--queryspy-baseline-update",
        action="store_true",
        default=False,
        help="Rewrite the baseline from this run instead of enforcing it.",
    )
    group.addoption(
        "--queryspy-baseline-prune",
        action="store_true",
        default=False,
        help=(
            "Remove baseline entries that no longer occur, and never add one. "
            "The gate still applies. Needs a run of the whole suite."
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{_MARKER}(max_queries=None, allow_n_plus_one=False, threshold=2, fail_on=None): "
        "per-test query budget and N+1 policy.",
    )
    try:
        config.stash[_FAIL_ON] = parse_kinds(config.getini("queryspy_fail_on"))
    except ValueError as error:
        raise pytest.UsageError(f"queryspy_fail_on: {error}") from None
    try:
        config.stash[_RULES] = parse_rules(config.getini("queryspy_ignore"))
    except ValueError as error:
        raise pytest.UsageError(f"queryspy_ignore: {error}") from None
    config.stash[_IS_TEST_FILE] = _test_files(config)
    path = _baseline_path(config)
    _check_prune(config, path)
    if path is not None:
        config.stash[_BASELINE] = load_baseline(path)
    if config.getini("queryspy_fixtures") and (_session_fail_on(config) or _collects(config)):
        config.stash[_SET_UPS] = _set_ups(config)
        config.pluginmanager.register(config.stash[_SET_UPS], "queryspy-set-ups")


def _set_ups(config: pytest.Config) -> SetUps:
    return SetUps(
        root=str(config.rootpath),
        is_test_file=config.stash[_IS_TEST_FILE],
        test_loops=bool(config.getini("queryspy_test_loops")),
        window={
            "capture_stacks": bool(config.getini("queryspy_capture_stacks")),
            "orm_only": bool(config.getini("queryspy_orm_only")),
            # What a fixture loads is read by the test, after this window.
            "kinds": _session_fail_on(config) - _N_PLUS_ONE - SUITE_KINDS,
        },
        hiding=_hiding(config),
        excused=_excused(config),
    )


def _collects(config: pytest.Config) -> bool:
    """Whether a report or a baseline needs what is found, enforced or not."""
    return config.getoption("--queryspy-report") is not None or _baseline_path(config) is not None


def _check_prune(config: pytest.Config, path: Path | None) -> None:
    if not config.getoption("--queryspy-baseline-prune"):
        return
    if path is None:
        raise pytest.UsageError("--queryspy-baseline-prune needs --queryspy-baseline=PATH")
    if config.getoption("--queryspy-baseline-update"):
        raise pytest.UsageError(
            "--queryspy-baseline-prune only removes entries and --queryspy-baseline-update "
            "also adds them; pass one or the other"
        )


def _baseline_path(config: pytest.Config) -> Path | None:
    raw = config.getoption("--queryspy-baseline")
    return None if raw is None else Path(str(raw))


@dataclass(frozen=True)
class _Policy:
    max_queries: int | None
    fail_on: frozenset[str]
    """The finding kinds that fail the test; empty when none do."""
    threshold: int
    capture_stacks: bool
    orm_only: bool
    watched: frozenset[str]
    """The kinds that are only recorded when they are asked for by name."""
    takes_notes: bool
    """Whether the whole run is judged on what became of what its queries loaded."""
    exempt: bool
    """Whether a marker lets this test have an N+1 that would fail it otherwise."""
    raised_for: frozenset[str]
    """The kinds that a marker lets repeat more often than they may elsewhere."""
    collect: bool
    """Record even when nothing is enforced, because a report or a baseline
    needs the full picture: an entry nobody looked for is not a fixed one."""

    @property
    def active(self) -> bool:
        return (
            self.max_queries is not None
            or bool(self.fail_on)
            or self.collect
            or self.takes_notes
            or self.exempt
        )


def _ini_budget(config: pytest.Config) -> int | None:
    raw = str(config.getini("queryspy_budget")).strip()
    return int(raw) if raw else None


def _session_fail_on(config: pytest.Config) -> frozenset[str]:
    fail_on = config.stash[_FAIL_ON]
    return fail_on | _N_PLUS_ONE if config.getoption("--queryspy-strict") else fail_on


def _marker_fail_on(marker: pytest.Mark, fail_on: frozenset[str]) -> frozenset[str]:
    if marker.kwargs.get("allow_n_plus_one", False):
        return fail_on - _N_PLUS_ONE
    if "fail_on" in marker.kwargs:
        return parse_kinds(marker.kwargs["fail_on"])
    return fail_on


def _resolve_policy(item: pytest.Item) -> _Policy:
    config = item.config
    max_queries = _ini_budget(config)
    updating = bool(config.getoption("--queryspy-baseline-update"))
    fail_on = _session_fail_on(config)
    threshold = DEFAULT_THRESHOLD
    # Watched even in a test exempted from it, or its baseline entries go stale.
    watched = fail_on - _N_PLUS_ONE
    takes_notes = not SUITE_KINDS.isdisjoint(watched)
    # One test cannot tell that nothing reads what it loads, unless it says it can.
    fail_on -= SUITE_KINDS

    exempt = False
    marker = item.get_closest_marker(_MARKER)
    if marker is not None:
        exempt = marker.kwargs.get("allow_n_plus_one", False) and not fail_on.isdisjoint(
            _N_PLUS_ONE
        )
        max_queries = marker.kwargs.get("max_queries", max_queries)
        threshold = marker.kwargs.get("threshold", threshold)
        fail_on = _marker_fail_on(marker, fail_on)
        watched |= fail_on - _N_PLUS_ONE
    raised = threshold > DEFAULT_THRESHOLD
    return _Policy(
        max_queries=max_queries,
        # Rewriting the baseline is a recording run, not an enforcing one.
        fail_on=frozenset() if updating else fail_on,
        threshold=threshold,
        capture_stacks=bool(config.getini("queryspy_capture_stacks")),
        orm_only=bool(config.getini("queryspy_orm_only")),
        watched=watched,
        takes_notes=takes_notes,
        exempt=exempt,
        raised_for=fail_on & _REPEATS if raised else frozenset(),
        collect=_collects(config),
    )


def _enforce(
    recorder: Recorder,
    policy: _Policy,
    found: list[Finding],
    baseline: set[BaselineEntry] | None,
    root: str,
) -> None:
    if policy.max_queries is not None and recorder.query_count > policy.max_queries:
        raise QueryCountError(
            f"expected at most {policy.max_queries} queries, got {recorder.query_count}\n\n"
            + render_statements(recorder.statements)
        )
    if not policy.fail_on:
        return
    findings = [finding for finding in found if finding.kind in policy.fail_on]
    if baseline is not None:
        findings, _known = split_baseline(findings, baseline, root=root)
    if findings:
        raise error_for({finding.kind for finding in findings})("\n\n" + render_findings(findings))


def _test_files(config: pytest.Config) -> Callable[[str], bool]:
    """Tells the files that only support the tests from the application's: a
    ``conftest.py``, and anything below a ``tests`` directory.

    A test module outside of such a directory is not one of them. In a project
    of one file the application is written there too.
    """
    root = config.rootpath

    @cache
    def is_test_file(filename: str) -> bool:
        path = PurePath(filename)
        return path.name == "conftest.py" or (
            path.is_relative_to(root)
            and not _TEST_FOLDERS.isdisjoint(path.relative_to(root).parts[:-1])
        )

    return is_test_file


def _follow(recorder: Recorder, item: pytest.Item) -> AbstractContextManager[None]:
    """Count repeats within each step of ``item``'s test function."""
    config = item.config
    return following(
        recorder,
        code_of(getattr(item, "function", None)),
        config.stash[_IS_TEST_FILE],
        test_loops=bool(config.getini("queryspy_test_loops")),
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, Any, Any]:
    policy = _resolve_policy(item)
    if not policy.active:
        return (yield)

    case = getattr(item, "instance", None)
    set_ups = item.config.stash.get(_SET_UPS, None)
    leave_out_the_set_up(case, *(() if set_ups is None else (set_ups.check,)))
    with (
        record(
            capture_stacks=policy.capture_stacks,
            keep_statements=policy.max_queries is not None,
            orm_only=policy.orm_only,
            kinds=policy.watched,
        ) as recorder,
        adopting_threads(recorder, and_this_one=has_a_context_of_its_own(case)),
        _follow(recorder, item),
    ):
        result = yield

    root = str(item.config.rootpath)
    excused: list[Excused] = []
    found = _not_ignored(item.config, recorder.findings_and(excused, threshold=policy.threshold))
    _excused(item.config).extend(
        each for each in excused if policy.collect or each.finding.kind in policy.fail_on
    )
    if policy.takes_notes:
        _notes(item.config).extend(notes_from(uses(recorder.loads), item.nodeid))
    if policy.collect:
        _collected(item.config).extend(
            replace(finding, origin=item.nodeid)
            for finding in found
            if not (policy.takes_notes and finding.kind in SUITE_KINDS)
        )
    _note_what_was_hidden(item, recorder, policy, found, root)
    _enforce(recorder, policy, found, item.config.stash.get(_BASELINE, None), root)
    return result


def _note_what_was_hidden(
    item: pytest.Item, recorder: Recorder, policy: _Policy, found: list[Finding], root: str
) -> None:
    hiding = _hiding(item.config)
    if policy.exempt:
        needed = any(finding.kind in _N_PLUS_ONE for finding in found)
        hiding.append((f"allow_n_plus_one=True on {marked_at(item)}", needed))
    if policy.raised_for:
        # What an ignore covers as well does not need the threshold.
        usual = _not_ignored(item.config, recorder.findings())
        needed = any(
            finding.kind in policy.raised_for and finding.count < policy.threshold
            for finding in usual
        )
        hiding.append((f"threshold={policy.threshold} on {marked_at(item)}", needed))
    judged = recorder.judged_ignores(threshold=min(policy.threshold, DEFAULT_THRESHOLD))
    hiding.extend((says(block, root), of_use) for block, of_use in judged.items())


def _not_ignored(config: pytest.Config, findings: list[Finding]) -> list[Finding]:
    """Without what the project ignores everywhere, which is then known to be of use."""
    kept, of_use = keep_reported(findings, config.stash[_RULES], root=str(config.rootpath))
    _hiding(config).extend((_as_an_option(rule), True) for rule in of_use)
    return kept


def _as_an_option(rule: Rule) -> str:
    return f"queryspy_ignore: {rule.text}"


def _hiding(config: pytest.Config) -> list[tuple[str, bool]]:
    return config.stash.setdefault(_HIDING, [])


def _excused(config: pytest.Config) -> list[Excused]:
    return config.stash.setdefault(_EXCUSED, [])


def _collected(config: pytest.Config) -> list[Finding]:
    return config.stash.setdefault(_FINDINGS, [])


def _notes(config: pytest.Config) -> list[Note]:
    return config.stash.setdefault(_NOTES, [])


def pytest_deselected(items: list[pytest.Item]) -> None:
    if items:
        stash = items[0].config.stash
        stash[_DESELECTIONS] = stash.get(_DESELECTIONS, 0) + 1


def _report_format(path: str, choice: str) -> str:
    if choice != "auto":
        return choice
    return "sarif" if path.endswith(".sarif") else "json"


def _write_report(session: pytest.Session, findings: list[Finding], root: str) -> None:
    destination = session.config.getoption("--queryspy-report")
    if destination is None:
        return
    fmt = _report_format(destination, str(session.config.getoption("--queryspy-report-format")))
    render = to_sarif if fmt == "sarif" else to_json
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(findings, version=__version__, root=root), encoding="utf-8")


def _handle_baseline(
    session: pytest.Session, findings: list[Finding], root: str, *, whole: bool, judged: bool
) -> None:
    config = session.config
    path = _baseline_path(config)
    if path is None:
        return
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    known = config.stash[_BASELINE]
    gone = stale_entries(known, findings, root=root)
    if config.getoption("--queryspy-baseline-update"):
        keep: set[BaselineEntry] = set()
        if not judged:
            # Only a run that reached everything can tell that something is gone, or by
            # which loops an entry that names none is reached.
            findings, _known = split_baseline(findings, known, root=root)
            keep = known
        count = save_baseline(path, findings, version=__version__, root=root, keep=keep)
        _note(reporter, f"queryspy: wrote {_entries(count)} to {path}")
        if gone and not judged:
            _note(reporter, f"  kept {len(gone)} not seen in this run, which {_why(whole)}")
        for line in moved(known, load_baseline(path)):
            _note(reporter, f"  {line}")
        return
    if not whole:
        if config.getoption("--queryspy-baseline-prune"):
            _note(reporter, f"queryspy: {path} left unchanged by a run that {_why(whole)}")
        return
    if not judged:
        gone = [entry for entry in gone if entry.kind not in SUITE_KINDS]
    _report_gone(config, reporter, path, gone, passed=judged)


def _why(whole: bool) -> str:
    return "did not pass" if whole else "left out a part of the suite"


def _report_gone(
    config: pytest.Config, reporter: Any, path: Path, gone: list[BaselineEntry], *, passed: bool
) -> None:
    if not gone:
        return
    verb = "occurs" if len(gone) == 1 else "occur"
    _note(reporter, f"queryspy: {_entries(len(gone))} no longer {verb}:")
    for entry in gone:
        _note(reporter, f"  - {entry}")
    if not config.getoption("--queryspy-baseline-prune"):
        _note(reporter, "  run with --queryspy-baseline-prune to remove them")
    elif not passed:
        # A test that stopped early never reached the queries after that point.
        _note(reporter, f"  {path} left unchanged because the run did not pass")
    else:
        prune_baseline(path, gone)
        _note(reporter, f"  removed from {path}")


def _entries(count: int) -> str:
    return f"{count} baseline entr{'y' if count == 1 else 'ies'}"


def _note(reporter: Any, message: str) -> None:
    if reporter is not None:  # pragma: no branch - always present in a real run
        reporter.write_line(message)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Write the report and settle the baseline, if either was asked for.

    Runs regardless of test outcomes: both are most useful when the run failed.

    Under pytest-xdist each worker only saw its share of the tests, so a worker
    hands its findings to the controller instead of writing anything; the
    controller, which ran no tests, writes once from the merged set.
    """
    config = session.config
    findings = _collected(config)
    if _is_xdist_worker(config):
        output = config.workeroutput  # type: ignore[attr-defined]
        output[_WORKER_OUTPUT_KEY] = [_encode(finding) for finding in findings]
        output[_WORKER_NOTES_KEY] = [
            {"finding": _encode(note.finding), "used": note.used} for note in _notes(config)
        ]
        output[_WORKER_SET_UPS_KEY] = [_encode(finding) for finding in _from_set_ups(config)]
        output[_WORKER_HIDING_KEY] = [list(note) for note in _hiding(config)]
        output[_WORKER_EXCUSED_KEY] = [
            {"finding": _encode(each.finding), "excuse": each.excuse.name}
            for each in _excused(config)
        ]
        output[_WORKER_DESELECTIONS_KEY] = config.stash.get(_DESELECTIONS, 0)
        output[_WORKER_PARTS_KEY] = [part.name for part in lost_parts()]
        return
    root = str(config.rootpath)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    incomplete = _say_what_is_missing(config, reporter)
    whole = not incomplete and is_whole_suite(
        config, deselections=config.stash.get(_DESELECTIONS, 0)
    )
    judged = whole and exitstatus == pytest.ExitCode.OK
    _say_what_was_excused(config, reporter, root)
    _report_set_ups(session, findings, reporter, root)
    if judged:
        _judge(session, findings, reporter, root)
        _say_what_hides_nothing(config, reporter)
    _write_report(session, findings, root)
    if incomplete:
        if _baseline_path(config) is not None:
            _note(reporter, "queryspy: baseline left unchanged because the run is incomplete")
        return
    _handle_baseline(session, findings, root, whole=whole, judged=judged)


def _say_what_was_excused(config: pytest.Config, reporter: Any, root: str) -> None:
    rules = config.stash.get(_RULES, ())
    excused = [
        each for each in _excused(config) if keep_reported([each.finding], rules, root=root)[0]
    ]
    if excused:
        with_places = config.get_verbosity() > 0
        lines = say_what_was_excused(excused, root=root, with_places=with_places)
        _note(reporter, "\n\n" + "\n".join(lines))


def _say_what_is_missing(config: pytest.Config, reporter: Any) -> bool:
    """Whether some of the findings cannot have been seen, after saying why."""
    workers = config.stash.get(_LOST_WORKERS, [])
    if workers:
        _note(
            reporter,
            f"queryspy: {'worker' if len(workers) == 1 else 'workers'} {', '.join(workers)} "
            "stopped without reporting; findings from their tests are missing",
        )
    parts = lost_parts()
    if parts:
        _note(
            reporter,
            f"\n\nqueryspy does not fully support SQLAlchemy {sqlalchemy.__version__}. "
            "What it can no longer read:",
        )
    for part in parts:
        _note(reporter, f"  - {part.name}: {part.without_it}")
    return bool(workers or parts)


def _from_set_ups(config: pytest.Config) -> list[Finding]:
    set_ups = config.stash.get(_SET_UPS, None)
    return [] if set_ups is None else once_each(set_ups.found)


def _report_set_ups(
    session: pytest.Session, findings: list[Finding], reporter: Any, root: str
) -> None:
    """Report what fixtures repeat, and fail the run for the kinds that fail a test."""
    found = _from_set_ups(session.config)
    if not found:
        return
    found = _not_ignored(session.config, found)
    findings.extend(found)
    fail_on = _session_fail_on(session.config)
    _fail_the_run(
        session,
        [finding for finding in found if finding.kind in fail_on],
        "found in what runs before the tests",
        reporter,
        root,
    )


def _judge(session: pytest.Session, findings: list[Finding], reporter: Any, root: str) -> None:
    """Report what is loaded and no test reads, and fail the run for them."""
    unread = _not_ignored(session.config, judge(_notes(session.config)))
    findings.extend(unread)
    _fail_the_run(session, unread, "no test reads what these queries load", reporter, root)


def _fail_the_run(
    session: pytest.Session, found: list[Finding], headline: str, reporter: Any, root: str
) -> None:
    """For findings that belong to no single test."""
    config = session.config
    if config.getoption("--queryspy-baseline-update"):
        return
    new, _known = split_baseline(found, config.stash.get(_BASELINE, set()), root=root)
    if not new:
        return
    _note(reporter, f"\n\nqueryspy: {headline}\n")
    _note(reporter, render_findings(new))
    if session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def _judged(config: pytest.Config) -> list[Rule]:
    """The lines of ``queryspy_ignore`` that this run could have needed. A run that
    enforces and reports nothing did not look."""
    fail_on = _session_fail_on(config)
    if not fail_on and not _collects(config):
        return []
    looked_for = fail_on | _N_PLUS_ONE
    knows_places = bool(config.getini("queryspy_capture_stacks"))
    return [
        rule
        for rule in config.stash[_RULES]
        if rule.kinds <= looked_for and (knows_places or not rule.has_place)
    ]


def _say_what_hides_nothing(config: pytest.Config, reporter: Any) -> None:
    """Name what can be deleted. It fails nothing: code that no longer needs an
    ``ignore()`` got better, not worse."""
    idle = of_no_use(
        [*_hiding(config), *((_as_an_option(rule), False) for rule in _judged(config))]
    )
    if not idle:
        return
    _note(reporter, "\n\nqueryspy: nothing to hide in this run, so these can go:")
    for what in idle:
        _note(reporter, f"  - {what}")


def _is_xdist_worker(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: object) -> None:
    """Merge one xdist worker's findings into the controller's.

    A worker that crashed sends nothing. It is remembered rather than skipped,
    so the controller does not rewrite a baseline, or call entries stale, from
    a run that is missing part of the suite.
    """
    config = node.config
    output = getattr(node, "workeroutput", None) or {}
    payload = output.get(_WORKER_OUTPUT_KEY) if error is None else None
    if payload is None:
        name = str(getattr(node, "workerinput", {}).get("workerid", node))
        config.stash.setdefault(_LOST_WORKERS, []).append(name)
        return
    merged = _collected(config)
    merged.extend(_decode(item) for item in payload)
    _notes(config).extend(
        Note(_decode(note["finding"]), note["used"]) for note in output.get(_WORKER_NOTES_KEY, ())
    )
    if _SET_UPS in config.stash:
        config.stash[_SET_UPS].found.extend(map(_decode, output.get(_WORKER_SET_UPS_KEY, ())))
    _hiding(config).extend((what, of_use) for what, of_use in output.get(_WORKER_HIDING_KEY, ()))
    _excused(config).extend(
        Excused(_decode(each["finding"]), Excuse[each["excuse"]])
        for each in output.get(_WORKER_EXCUSED_KEY, ())
    )
    note_lost(output.get(_WORKER_PARTS_KEY, ()))
    config.stash[_DESELECTIONS] = max(
        config.stash.get(_DESELECTIONS, 0), output.get(_WORKER_DESELECTIONS_KEY, 0)
    )
    # Workers finish in whatever order they finish; keep the report stable.
    # The sort is stable, so each test's own worst-first order survives.
    merged.sort(key=lambda finding: finding.origin or "")


def _encode(finding: Finding) -> dict[str, Any]:
    """A finding as the plain types execnet can carry between processes."""
    return {
        "kind": finding.kind,
        "label": finding.label,
        "count": finding.count,
        "sql": finding.sql,
        "frame": _encode_place(finding.frame),
        "loop": _encode_place(finding.loop),
        "entity": finding.entity,
        "uselist": finding.uselist,
        "origin": finding.origin,
        "same_values": finding.same_values,
        "key": finding.key,
    }


def _encode_place(frame: AppFrame | None) -> dict[str, Any] | None:
    return None if frame is None else asdict(frame)


def _decode_place(item: dict[str, Any] | None) -> AppFrame | None:
    return None if item is None else AppFrame(**item)


def _decode(item: dict[str, Any]) -> Finding:
    return Finding(
        kind=item["kind"],
        label=item["label"],
        count=item["count"],
        sql=item["sql"],
        frame=_decode_place(item["frame"]),
        loop=_decode_place(item["loop"]),
        entity=item["entity"],
        uselist=item["uselist"],
        origin=item["origin"],
        same_values=item["same_values"],
        key=item["key"],
    )


@pytest.fixture
def queryspy(request: pytest.FixtureRequest) -> Iterator[Recorder]:
    """A live recorder covering the test.

    ::

        def test_list_users(session, queryspy):
            list_users(session)
            assert queryspy.query_count == 2
            assert not queryspy.findings()
    """
    config = request.config
    capture = bool(config.getini("queryspy_capture_stacks"))
    orm_only = bool(config.getini("queryspy_orm_only"))
    kinds = config.stash[_FAIL_ON]
    with (
        record(
            capture_stacks=capture, orm_only=orm_only, kinds=kinds, keep_statements=True
        ) as recorder,
        _follow(recorder, request.node),
    ):
        yield recorder
