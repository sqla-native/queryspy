"""``queryspy_ignore``: what a project leaves out everywhere."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from queryspy import AppFrame, Finding
from queryspy._ignore_list import keep_reported, parse_rules

from .test_middleware_kinds import _through_asgi, _through_wsgi, engine
from .test_plugin import BOILERPLATE, make_shop

__all__ = ["engine"]

STATEMENT = "SELECT user.id AS user_id, user.name FROM user WHERE user.name = :name_1"
SAYS = "*queryspy: nothing to hide in this run, so these can go:"


def _finding(kind: str = "lazy_load", label: str = "User.addresses", **more: Any) -> Finding:
    frame = AppFrame("/repo/app/models.py", 7, "load")
    return Finding(**{"kind": kind, "label": label, "count": 3, "sql": "", "frame": frame, **more})


def _covers(line: str, finding: Finding) -> bool:
    kept, of_use = keep_reported([finding], parse_rules(line), root="/repo")
    assert bool(of_use) is (kept == [])
    return not kept


@pytest.mark.parametrize(
    "line",
    [
        "lazy_load User.addresses",
        "  lazy_load   User.addresses  ",
        "n_plus_one User.addresses",
        "lazy_load,write_loop User.addresses",
        "lazy_load User.*",
        "lazy_load *.addresses",
        "lazy_load U*.add*s",
        "lazy_load *",
        "lazy_load User.addresses at app/models.py",
        "lazy_load User.addresses at app/models.py:load()",
        "lazy_load User.addresses at app/models.py:load",
        "lazy_load User.addresses at app/*",
        "lazy_load * at *models.py:lo*",
    ],
)
def test_a_line_that_covers(line: str) -> None:
    assert _covers(line, _finding())


@pytest.mark.parametrize(
    "line",
    [
        "column_load User.addresses",
        "lazy_load User",
        "lazy_load addresses",
        "lazy_load user.addresses",
        "lazy_load User?addresses",
        "lazy_load User.addresses at models.py",
        "lazy_load User.addresses at app/models.py:loa",
        "lazy_load User.addresses at app/admin/*",
        "lazy_load User.addresses at /repo/app/models.py",
    ],
)
def test_a_line_that_does_not(line: str) -> None:
    assert not _covers(line, _finding())


@pytest.mark.parametrize(
    "label",
    [
        STATEMENT,
        "SELECT user.id, user.name FROM user WHERE user.name = :name_1",
        "SELECT ... FROM user WHERE user.name = :name_1",
        "SELECT ... FROM user WHERE *",
        "SELECT user.id AS*",
        "*FROM user*",
    ],
)
def test_a_statement_can_be_written_in_full_or_as_a_baseline_has_it(label: str) -> None:
    assert _covers(f"repeated_statement {label}", _finding("repeated_statement", STATEMENT))
    assert not _covers(f"repeated_statement {label}", _finding("repeated_statement", "SELECT 1"))


def test_a_label_can_hold_the_word_that_begins_a_place() -> None:
    sql = "SELECT x FROM meeting WHERE a at time"
    assert _covers(f"repeated_statement {sql}", _finding("repeated_statement", sql))
    assert _covers(
        f"repeated_statement {sql} at app/models.py", _finding("repeated_statement", sql)
    )


def test_a_finding_without_a_place() -> None:
    assert _covers("lazy_load User.*", _finding(frame=None))
    assert not _covers("lazy_load User.* at app/*", _finding(frame=None))


def test_the_separator_of_windows_is_the_same_place() -> None:
    kept, _of_use = keep_reported(
        [_finding(frame=AppFrame("app\\models.py", 1, "load"))],
        parse_rules("lazy_load * at app/models.py"),
        root=None,
    )
    assert kept == []


def test_every_rule_that_covers_is_of_use_and_the_rest_is_kept() -> None:
    rules = parse_rules("lazy_load User.*\n\nlazy_load *.addresses\nlazy_load Team.*\n")
    other = _finding(label="Order.lines")
    kept, of_use = keep_reported([_finding(), other], rules, root=None)
    assert kept == [other]
    assert of_use == set(rules[:2])


@pytest.mark.parametrize(
    ("line", "says"),
    [
        ("lazy_load", "needs a kind and a label"),
        ("none User.addresses", "needs a kind and a label"),
        ("lazy_load at app/models.py", None),
        ("User.addresses", "unknown value 'User.addresses'"),
    ],
)
def test_a_line_that_cannot_be_read(line: str, says: str | None) -> None:
    if says is None:
        assert parse_rules(line)[0].label == "at app/models.py"
        return
    with pytest.raises(ValueError, match=says):
        parse_rules(line)


# ------------------------------------------------------------------------- under pytest

APPLICATION = """

def names(session):
    for number in (1, 2, 3):
        session.get(User, number)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + APPLICATION)
    pytester.makepyfile(
        test_it="from shop import n_plus_one, names\n\n"
        "def test_lazy(session): n_plus_one(session)\n"
        "def test_names(session): names(session)\n"
    )
    return pytester


def _run(project: pytest.Pytester, ini: str, *arguments: str) -> pytest.RunResult:
    project.makeini(f"[pytest]\nqueryspy_fail_on = n_plus_one\n{ini}\n")
    return project.runpytest_subprocess("-p", "no:asyncio", *arguments)


@pytest.mark.parametrize("arguments", [(), ("-n", "2")], ids=["alone", "with workers"])
def test_what_is_on_the_list_fails_nothing(
    project: pytest.Pytester, arguments: tuple[str, ...]
) -> None:
    rules = (
        "queryspy_ignore =\n    lazy_load User.addresses\n"
        "    repeated_statement SELECT ... FROM* at shop.py:names()\n"
        "    lazy_load Team.*\n    write_loop *\n"
    )
    result = _run(project, rules, *arguments)
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines([SAYS, "  - queryspy_ignore: lazy_load Team.[*]"])
    # The other two were of use, and a kind that is not looked for is not judged.
    assert result.stdout.str().count("queryspy_ignore: ") == 1


@pytest.mark.parametrize(
    ("ini", "arguments", "named"),
    [
        ("", (), []),
        ("", ("--queryspy-report=r.json",), ["Team.a", "Team.b at x.py", "Team.c at [*]:f()"]),
        ("queryspy_fail_on = lazy_load", (), ["Team.a", "Team.b at x.py", "Team.c at [*]:f()"]),
        ("queryspy_fail_on = lazy_load\nqueryspy_capture_stacks = false", (), ["Team.a"]),
        ("queryspy_fail_on = write_loop", ("-k", "names"), []),
    ],
    ids=["nothing is looked for", "a report", "a gate", "no places", "a part"],
)
def test_a_line_is_only_judged_by_a_run_that_could_need_it(
    project: pytest.Pytester, ini: str, arguments: tuple[str, ...], named: list[str]
) -> None:
    project.makepyfile(test_it="def test_nothing():\n    pass\n\ndef test_names():\n    pass\n")
    project.makeini(
        f"[pytest]\n{ini}\nqueryspy_ignore =\n    lazy_load Team.a\n"
        "    lazy_load Team.b at x.py\n    lazy_load Team.c at *:f()\n"
    )
    result = project.runpytest_subprocess("-p", "no:asyncio", *arguments)
    assert result.stdout.str().count("queryspy_ignore: ") == len(named)
    result.stdout.fnmatch_lines([f"  - queryspy_ignore: lazy_load {line}" for line in named])


def test_the_rest_still_fails(project: pytest.Pytester) -> None:
    result = _run(project, "queryspy_ignore = lazy_load User.addresses")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*3 identical queries*"])


@pytest.mark.parametrize("tolerated", ["ignored", "baselined"])
def test_one_place_does_not_hide_another_in_the_same_test(
    project: pytest.Pytester, tolerated: str
) -> None:
    with (project.path / "shop.py").open("a") as shop:
        shop.write("\n\ndef more_names(session):\n    session.expunge_all()\n")
        shop.write("    for number in (1, 2):\n        session.get(User, number)\n")
    project.makepyfile(
        test_it="from shop import names, more_names\n\ndef test_both(session):\n"
        "    names(session)\n    more_names(session)\n"
    )
    ini, options = "", ("--queryspy-baseline=b.json",)
    if tolerated == "ignored":
        ini, options = "queryspy_ignore = n_plus_one * at shop.py:names()", ()
    else:
        _run(project, "", *options, "--queryspy-baseline-update").assert_outcomes(passed=1)
        known = json.loads((project.path / "b.json").read_text())
        known["entries"] = [e for e in known["entries"] if e["function"] == "names"]
        assert len(known["entries"]) == 1
        (project.path / "b.json").write_text(json.dumps(known))
    result = _run(project, ini, *options)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*triggered from *shop.py:* in more_names()*"])
    result.stdout.no_fnmatch_line("*in names()*")


def test_it_is_in_no_report_and_no_baseline(project: pytest.Pytester) -> None:
    result = _run(
        project,
        "queryspy_ignore = lazy_load *",
        "--queryspy-report=r.json",
        "--queryspy-baseline=b.json",
        "--queryspy-baseline-update",
    )
    result.assert_outcomes(passed=2)
    for name in ("r.json", "b.json"):
        written = (project.path / name).read_text()
        assert "repeated_statement" in written
        assert "lazy_load" not in written


def test_the_example_of_the_guide_works_as_it_is_written(project: pytest.Pytester) -> None:
    guide = (Path(__file__).parents[1] / "docs" / "pytest.md").read_text()
    section = guide.split("## Ignoring something everywhere")[1]
    example = section.split("```toml\n")[1].split("```")[0]
    assert (
        len(parse_rules(tomllib.loads(example)["tool"]["pytest"]["ini_options"]["queryspy_ignore"]))
        == 4
    )
    example = example.replace("AuditLog.*", "User.*")
    project.makepyprojecttoml(example + 'queryspy_fail_on = "lazy_load"\n')
    result = project.runpytest_subprocess("-p", "no:asyncio")
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(
        [SAYS, "  - queryspy_ignore: repeated_statement SELECT ... FROM setting* at app/*"]
    )


def test_a_line_with_a_typo_stops_the_run(project: pytest.Pytester) -> None:
    result = _run(project, "queryspy_ignore = lazy_laod User.addresses")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*queryspy_ignore: unknown value 'lazy_laod'*"])


@pytest.mark.parametrize("listed", [True, False])
def test_what_belongs_to_no_test_can_be_on_the_list(project: pytest.Pytester, listed: bool) -> None:
    """What no test reads, and what a fixture repeats."""
    project.makepyfile(
        test_it="import pytest\nfrom shop import names, User, select, selectinload\n\n"
        "@pytest.fixture\ndef ready(session): names(session)\n\n"
        "def test_a(ready, session):\n    import shop\n    shop.load(session)\n"
    )
    with (project.path / "shop.py").open("a") as shop:
        shop.write(
            "\ndef load(session):\n"
            "    query = select(User).options(selectinload(User.addresses))\n"
            "    session.scalars(query).all()\n"
        )
    ini = "queryspy_fixtures = true\nqueryspy_fail_on = n_plus_one, unused_eager_load\n"
    if listed:
        ini += "queryspy_ignore =\n    unused_eager_load User.*\n    n_plus_one *\n"
    project.makeini(f"[pytest]\n{ini}")
    result = project.runpytest_subprocess("-p", "no:asyncio")
    result.assert_outcomes(passed=1)
    assert result.ret == (pytest.ExitCode.OK if listed else pytest.ExitCode.TESTS_FAILED)
    assert ("nothing read User.addresses" in result.stdout.str()) is not listed
    assert ("3 identical queries" in result.stdout.str()) is not listed
    result.stdout.no_fnmatch_line(SAYS)


# ------------------------------------------------------------------------- in a request


@pytest.mark.parametrize("serve", [_through_asgi, _through_wsgi])
@pytest.mark.parametrize(
    ("ignore", "kinds"),
    [
        ("", ["write_loop", "cartesian_load"]),
        ("write_loop DELETE *", ["cartesian_load"]),
        (["write_loop *", "cartesian_load * at tests/*:_work()"], []),
    ],
)
def test_a_middleware_takes_the_same_lines(
    engine: Any, serve: Any, ignore: str | list[str], kinds: list[str]
) -> None:
    reports: list[Any] = []
    serve(engine, on_report=reports.append, kinds="write_loop,cartesian_load", ignore=ignore)
    assert [finding.kind for finding in reports[0].findings] == kinds
