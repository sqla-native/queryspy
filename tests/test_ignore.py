"""The ignore() escape hatch."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.orm import Session, joinedload

from queryspy import ignore, no_n_plus_one, record
from queryspy._kinds import KINDS, names_of
from queryspy._middleware import MiddlewareCore
from queryspy._suite import marked_at, of_no_use

from .conftest import Team, User
from .test_plugin import BOILERPLATE, make_shop


def n_plus_one(session: Session) -> None:
    for user in session.scalars(select(User)).all():
        list(user.addresses)


def test_findings_are_suppressed(session: Session) -> None:
    with record() as spy, ignore():
        n_plus_one(session)

    assert spy.findings() == []


def test_queries_are_still_counted(session: Session) -> None:
    """A query that ran, ran. Only detection is suppressed."""
    with record() as spy, ignore():
        n_plus_one(session)

    assert spy.query_count == 4


def test_only_the_block_is_ignored(session: Session) -> None:
    with record() as spy:
        with ignore():
            n_plus_one(session)
        n_plus_one(session)

    findings = spy.findings()
    assert [f.kind for f in findings] == ["lazy_load"]
    # Three, not six: the ignored half cannot contribute to the count either.
    assert findings[0].count == 3


def test_ignored_records_cannot_push_a_group_over_the_threshold(session: Session) -> None:
    with record() as spy:
        with ignore():
            for user_id in (1, 2):
                session.get(User, user_id)
        session.get(User, 3)

    assert spy.findings() == []


def test_nesting(session: Session) -> None:
    with record() as spy:
        with ignore():
            with ignore():
                n_plus_one(session)
            # Still inside the outer block.
            n_plus_one(session)
        n_plus_one(session)

    assert spy.findings()[0].count == 3


def test_it_unblocks_the_gate(session: Session) -> None:
    with no_n_plus_one(), ignore():
        n_plus_one(session)


def test_outside_a_window_is_a_no_op(session: Session) -> None:
    with ignore():
        session.scalars(select(User)).all()

    with record() as spy:
        n_plus_one(session)
    assert spy.findings() != []


def test_records_are_marked(session: Session) -> None:
    with record() as spy, ignore():
        session.scalars(select(User)).all()

    assert all(record_.ignored for record_ in spy.orm_records)


@pytest.mark.asyncio
async def test_it_crosses_the_greenlet_bridge(async_session: object) -> None:
    """Async lazy loads run in a spawned greenlet; the flag has to follow."""
    with record() as spy, ignore():
        users = (await async_session.scalars(select(User))).all()  # type: ignore[attr-defined]
        for user in users:
            await user.awaitable_attrs.addresses

    assert spy.findings() == []
    assert spy.query_count == 4


# ------------------------------------------------------------------------------ by kind


def _lookups(session: Session) -> None:
    for number in (1, 2, 3):
        session.scalars(select(User.name).where(User.id == number)).all()


def test_only_the_kind_that_is_named_is_ignored(session: Session) -> None:
    with record() as spy, ignore("lazy_load"):
        n_plus_one(session)
        _lookups(session)
    # And the lazy loads do not come back as identical queries, which they also are.
    (finding,) = spy.findings()
    assert finding.kind == "repeated_statement"
    assert "WHERE" in finding.label


def test_naming_another_kind_leaves_it_reported(session: Session) -> None:
    with record() as spy, ignore("repeated_statement", "write_loop"):
        n_plus_one(session)
        _lookups(session)
    assert [finding.kind for finding in spy.findings()] == ["lazy_load"]


def test_n_plus_one_names_all_three(session: Session) -> None:
    with record(kinds="write_loop") as spy, ignore("n_plus_one"):
        n_plus_one(session)
        _lookups(session)
        for name in "abc":
            session.execute(insert(Team), {"name": name})
    assert [finding.kind for finding in spy.findings()] == ["write_loop"]


def test_a_write_loop_is_ignored_by_name(session: Session) -> None:
    with record(kinds="write_loop") as spy, ignore("write_loop"):
        for name in "abc":
            session.execute(insert(Team), {"name": name})
    assert spy.write_records
    assert spy.findings() == []


def test_nested_blocks_add_up(session: Session) -> None:
    with record() as spy, ignore("lazy_load"), ignore("repeated_statement"):
        n_plus_one(session)
        _lookups(session)
    assert spy.findings() == []


@pytest.mark.parametrize("kinds", [("lazy_loads",), ("none",), ("",)])
def test_a_name_that_ignores_nothing_is_refused(kinds: tuple[str, ...]) -> None:
    """A typo must not quietly ignore something else."""
    with pytest.raises(ValueError, match=r"unknown value 'lazy_loads'|needs a kind to ignore"):
        ignore(*kinds)


def test_it_still_works_as_a_decorator(session: Session) -> None:
    @ignore("lazy_load")
    def work() -> None:
        n_plus_one(session)

    for _call in range(2):
        with record() as spy:
            work()
        assert spy.findings() == []


@pytest.mark.parametrize(
    ("kinds", "names"),
    [
        ({"lazy_load"}, ["lazy_load"]),
        ({"write_loop", "column_load"}, ["column_load", "write_loop"]),
        (
            {"write_loop", "column_load", "lazy_load", "repeated_statement"},
            ["n_plus_one", "write_loop"],
        ),
        (set(KINDS), ["n_plus_one", *KINDS[3:]]),
    ],
)
def test_kinds_are_named_the_way_they_are_written(kinds: set[str], names: list[str]) -> None:
    assert names_of(frozenset(kinds)) == names


# --------------------------------------------------------------------- whether it is of use


def _judged(session: Session, *kinds: str, looks_for: str = "", loud: bool = True) -> list[bool]:
    with record(kinds=looks_for) as spy:
        with ignore(*kinds):
            if loud:
                n_plus_one(session)
        return list(spy.judged_ignores().values())


def test_an_ignore_that_hides_something_is_of_use(session: Session) -> None:
    assert _judged(session) == [True]
    assert _judged(session, "lazy_load") == [True]


def test_one_that_hides_nothing_is_not(session: Session) -> None:
    assert _judged(session, loud=False) == [False]
    assert _judged(session, "repeated_statement") == [False]


def test_a_write_is_judged_like_a_read(session: Session) -> None:
    for times, of_use in ((3, True), (1, False)):
        with record(kinds="write_loop") as spy, ignore("write_loop"):
            for number in range(times):
                session.execute(insert(Team).values(name=f"new{number}"))
        assert list(spy.judged_ignores().values()) == [of_use]


def test_a_kind_that_is_not_looked_for_is_not_judged(session: Session) -> None:
    assert _judged(session, "lazy_load", "missing_index", loud=False) == []
    assert _judged(session, "missing_index", looks_for="missing_index", loud=False) == [False]


def test_no_ignore_is_no_verdict(session: Session) -> None:
    with record() as spy:
        n_plus_one(session)
    assert spy.judged_ignores() == {}


def test_half_a_loop_is_enough_to_be_of_use(session: Session) -> None:
    """Without the block the group would be over the threshold."""
    with record() as spy:
        with ignore():
            session.get(User, 1)
        session.get(User, 2)
    assert spy.findings() == []
    assert spy.judged_ignores() == {}.fromkeys(spy.entered, True)
    assert list(spy.judged_ignores(threshold=3).values()) == [False]


def test_a_kind_known_at_once_is_of_use_too(session: Session) -> None:
    query = select(User).options(joinedload(User.addresses))
    with record(kinds="cartesian_load,missing_index") as spy, ignore("missing_index"):
        session.scalars(select(User).where(User.name == "x")).all()
        session.scalars(query).unique().all()
    assert list(spy.judged_ignores().values()) == [True]
    assert spy.findings() == []


def test_what_is_judged_at_the_end_of_a_run_is_taken_to_be_of_use(session: Session) -> None:
    with record(kinds="unused_column") as spy, ignore("unused_column"):
        session.scalars(select(User)).all()
    assert list(spy.judged_ignores().values()) == [True]
    with record(kinds="unused_column") as spy, ignore("unused_eager_load", "lazy_load"):
        session.scalars(select(User)).all()
    assert spy.judged_ignores() == {}


# ------------------------------------------------------------------------- under pytest

SAYS = "*queryspy: nothing to hide in this run, so these can go:"

APPLICATION = """

import queryspy


def report(session):
    with queryspy.ignore("lazy_load"):
        n_plus_one(session)


def summary(session, loud=False):
    with queryspy.ignore():
        users = session.scalars(select(User)).all()
        if loud:
            n_plus_one(session)
    return users
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + APPLICATION)
    pytester.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\n")
    return pytester


def _run(project: pytest.Pytester, tests: str, *arguments: str) -> pytest.RunResult:
    project.makepyfile(test_it=f"import pytest\nfrom shop import report, summary\n\n{tests}")
    return project.runpytest_subprocess("-p", "no:asyncio", *arguments)


BOTH = "def test_a(session): report(session)\ndef test_b(session): summary(session)\n"


@pytest.mark.parametrize("arguments", [(), ("-n", "2")], ids=["alone", "with workers"])
def test_a_run_names_the_blocks_that_can_go(
    project: pytest.Pytester, arguments: tuple[str, ...]
) -> None:
    result = _run(project, BOTH, *arguments)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines([SAYS, "  - ignore() at shop.py:* in summary()"])
    result.stdout.no_fnmatch_line("*in report()*")


@pytest.mark.parametrize("arguments", [(), ("-n", "2")], ids=["alone", "with workers"])
def test_one_test_that_needs_it_is_enough(
    project: pytest.Pytester, arguments: tuple[str, ...]
) -> None:
    result = _run(project, BOTH + "def test_c(session): summary(session, True)\n", *arguments)
    assert result.ret == pytest.ExitCode.OK
    result.stdout.no_fnmatch_line(SAYS)


@pytest.mark.parametrize(
    ("tests", "arguments"),
    [(BOTH, ("-k", "test_b")), (BOTH + "def test_c(): assert False\n", ())],
    ids=["a part of the suite", "a test that fails"],
)
def test_only_a_whole_run_can_tell(
    project: pytest.Pytester, tests: str, arguments: tuple[str, ...]
) -> None:
    _run(project, tests, *arguments).stdout.no_fnmatch_line(SAYS)


EXEMPT = """
@pytest.mark.queryspy(allow_n_plus_one=True)
class TestExempt:
    def test_quiet(self, session): pass
    def test_loud(self, session):
        from shop import n_plus_one
        n_plus_one(session)


@pytest.mark.queryspy(allow_n_plus_one=True)
@pytest.mark.parametrize("loud", [True, False])
def test_some(session, loud):
    from shop import n_plus_one
    if loud:
        n_plus_one(session)


@pytest.mark.queryspy(allow_n_plus_one=True)
@pytest.mark.parametrize("number", [1, 2])
def test_none(session, number): pass
"""


@pytest.mark.parametrize("fail_on", ["n_plus_one", "lazy_load"])
def test_an_exemption_that_nothing_needs_can_go_too(project: pytest.Pytester, fail_on: str) -> None:
    project.makeini(f"[pytest]\nqueryspy_fail_on = {fail_on}\n")
    result = _run(project, EXEMPT)
    result.assert_outcomes(passed=6)
    result.stdout.fnmatch_lines([SAYS, "  - allow_n_plus_one=True on test_it.py::test_none"])
    assert result.stdout.str().count("allow_n_plus_one=True on") == 1


PATIENT = """
@pytest.mark.queryspy(threshold=4)
def test_needed(session): n_plus_one(session)


@pytest.mark.queryspy(threshold=4)
@pytest.mark.parametrize("loud", [True, False])
def test_needed_once(session, loud):
    if loud:
        n_plus_one(session)


@pytest.mark.queryspy(threshold=5)
def test_not_needed(session): pass


@pytest.mark.queryspy(threshold=2)
def test_as_usual(session): pass


@pytest.mark.queryspy(threshold=3)
def test_another_kind(session):
    list(session.scalars(select(User).where(User.name == "x")))


@pytest.mark.queryspy(threshold=4)
def test_ignored_too(session):
    with queryspy.ignore("lazy_load"):
        n_plus_one(session)
"""


def _says(result: pytest.RunResult) -> list[str]:
    return [line[4:] for line in result.outlines if line.startswith("  - ")]


@pytest.mark.parametrize("more", [(), ("--queryspy-baseline=b.json", "--queryspy-baseline-update")])
def test_which_thresholds_can_go(project: pytest.Pytester, more: tuple[str, ...]) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\n")
    result = _run(project, "import queryspy\nfrom shop import *\n" + PATIENT, *more)
    result.assert_outcomes(passed=7)
    assert _says(result) == [
        "threshold=3 on test_it.py::test_another_kind",
        "threshold=4 on test_it.py::test_ignored_too",
        "threshold=5 on test_it.py::test_not_needed",
    ]


ONE_AND_MANY = """
@pytest.mark.queryspy(threshold=3)
def test_one_is_enough_for_an_index(session):
    list(session.scalars(select(User).where(User.name == "x")))


@pytest.mark.queryspy(threshold=4)
def test_writes_repeat_too(session):
    save_each(session)
"""
SAVE_EACH = """

def save_each(session):
    for user in session.scalars(select(User)).all():
        user.name += "!"
        session.flush()
"""


def test_a_threshold_is_for_what_repeats(project: pytest.Pytester) -> None:
    """It never hid the lookup without an index, which the baseline does."""
    project.makeini("[pytest]\nqueryspy_fail_on = missing_index, write_loop\n")
    with (project.path / "shop.py").open("a") as shop:
        shop.write(SAVE_EACH)
    tests = "from shop import *\n" + ONE_AND_MANY
    _run(project, tests, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result = _run(project, tests, "--queryspy-baseline=b.json")
    result.assert_outcomes(passed=2)
    assert _says(result) == ["threshold=3 on test_it.py::test_one_is_enough_for_an_index"]


def test_a_threshold_does_not_hide_what_the_baseline_does(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\n")
    tests = (
        "from shop import *\n\n@pytest.mark.queryspy(threshold=3)\n"
        "def test_known(session): n_plus_one(session)\n"
    )
    _run(project, tests, "--queryspy-baseline=b.json", "--queryspy-baseline-update")
    result = _run(project, tests, "--queryspy-baseline=b.json")
    result.assert_outcomes(passed=1)
    assert _says(result) == ["threshold=3 on test_it.py::test_known"]


def test_a_threshold_is_not_judged_where_nothing_fails(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = missing_index\n")
    tests = "@pytest.mark.queryspy(threshold=5)\ndef test_a(session): pass\n"
    _run(project, tests).stdout.no_fnmatch_line(SAYS)


TWO_CALLS = """
import queryspy
from sqlalchemy import update
from shop import User


def look(session, number):
    session.get(User, number)
    session.execute(update(User).where(User.id == number).values(name="x"))


def test_one_after_the_other(session):
    with queryspy.ignore("n_plus_one", "write_loop"):
        look(session, 7)
        look(session, 8)


def test_in_a_loop_of_its_own(session):
    with queryspy.ignore("n_plus_one", "write_loop"):
        for number in (7, 8, 9):
            look(session, number)
"""


def test_a_block_is_judged_the_way_a_test_is(project: pytest.Pytester) -> None:
    """Neither would be reported without its block: two steps, and a loop of the test."""
    project.makeini("[pytest]\nqueryspy_fail_on = n_plus_one, write_loop\n")
    result = _run(project, TWO_CALLS)
    result.assert_outcomes(passed=2)
    names = "ignore('n_plus_one', 'write_loop') at test_it.py:"
    result.stdout.fnmatch_lines(
        [SAYS, f"  - {names}* in test_one_*()", f"  - {names}* in test_in_*()"]
    )


def test_a_module_can_be_exempt(project: pytest.Pytester) -> None:
    tests = "pytestmark = pytest.mark.queryspy(allow_n_plus_one=True)\n\ndef test_a(): pass\n"
    result = _run(project, tests)
    result.stdout.fnmatch_lines([SAYS, "  - allow_n_plus_one=True on test_it.py"])


def test_an_exemption_from_nothing_is_not_judged(project: pytest.Pytester) -> None:
    """Where no N+1 fails a test, the marker is for a run where one does."""
    project.makeini("[pytest]\nqueryspy_fail_on = write_loop\n")
    _run(project, EXEMPT).stdout.no_fnmatch_line(SAYS)


def test_an_ignore_in_a_fixture_is_judged_with_the_fixture(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = n_plus_one\nqueryspy_fixtures = true\n")
    tests = (
        "@pytest.fixture\ndef quiet(session): summary(session)\n\n"
        "@pytest.fixture\ndef loud(session): report(session)\n\n"
        "def test_a(quiet, loud): pass\n"
    )
    result = _run(project, tests)
    result.stdout.fnmatch_lines([SAYS, "  - ignore() at shop.py:* in summary()"])
    result.stdout.no_fnmatch_line("*in report()*")


def test_what_hides_nothing_is_named_once_and_in_order() -> None:
    judged = [("b", False), ("c", True), ("a", False), ("b", False), ("c", False)]
    assert of_no_use(judged) == ["a", "b"]


def test_a_test_that_is_no_function_is_named_as_it_is() -> None:
    """A doctest, which a hook in ``conftest.py`` can mark."""
    item: Any = SimpleNamespace(nodeid="guide.rst::guide.rst", parent=SimpleNamespace(nodeid="x"))
    item.iter_markers_with_node = lambda name: iter([(item, name)])
    assert marked_at(item) == "guide.rst::guide.rst"


@pytest.mark.parametrize(("rules", "counted"), [((), "1"), ("lazy_load User.*", None)])
def test_the_header_counts_what_is_reported(
    session: Session, rules: Any, counted: str | None
) -> None:
    core = MiddlewareCore(ignore=rules)
    with record() as spy:
        for user in session.scalars(select(User)):
            list(user.addresses)
    assert dict(core.counter_headers(spy)).get("x-queryspy-findings") == counted
