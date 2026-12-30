"""What must hold for every baseline, tried on statements that Hypothesis makes up.

A label is normalised when a finding is saved and again when the file is read. If the
second time changes it, a finding that was just recorded is reported as new, and its own
entry as gone. The examples in ``test_statement_shape.py`` each went through once.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import sqlalchemy as sa
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import Session
from sqlalchemy.sql import quoted_name

from queryspy import record
from queryspy._baseline import (
    BaselineEntry,
    entry_for,
    identity_label,
    load,
    save,
    split,
    stale,
)
from queryspy._detect import Finding
from queryspy._frames import AppFrame
from queryspy._ignore_list import parse_rules

# The first example of a run pays for the imports, which a deadline takes for a slow test.
steady = settings(deadline=None)

WORDS = st.sampled_from(["db", "s", "t", "u", "owner_id", "t1", "Order"])
# What only a quoted name can hold, the marks that the shape looks for among them.
ODD_WORDS = st.sampled_from(["db.s", "my s", "from", "x.y.z", "(", "JOIN s.t"])
QUOTES = st.sampled_from(['"{}"', "`{}`", "[{}]"])
NAMES = WORDS | st.builds(str.format, QUOTES, WORDS | ODD_WORDS)
VALUES = st.sampled_from([":owner_id_1", "?", "42", "2.5", "-4", "-?", "'db.s.t.x'", "'it''s'"])


@st.composite
def statements(draw: st.DrawFn) -> tuple[str, str]:
    """A statement without a schema, and the same one with up to three schema parts."""
    parts = draw(st.lists(NAMES, max_size=3))
    table, other, key, column = (draw(NAMES) for _ in range(4))
    value, distinct = draw(VALUES), draw(st.sampled_from(["", "DISTINCT "]))
    tail = draw(
        st.sampled_from(
            [
                "",
                " ORDER BY {t}.{c} DESC",
                " AND {t}.{c} IN (SELECT {o}.{k} FROM {o})",
                " AND EXISTS (SELECT 1 FROM {o} JOIN {t} ON {o}.{k} = {t}.{k})",
            ]
        )
    )
    template = (
        "SELECT {d}{t}.{k} AS k_1, {t}.{c} FROM {t} JOIN {o} ON {o}.{k} = {t}.{k} "
        "WHERE {t}.{c} = {v}" + tail
    )

    def write(schema: str) -> str:
        return template.format(
            t=schema + table, o=schema + other, k=key, c=column, v=value, d=distinct
        )

    return write(""), write("".join(f"{part}." for part in parts))


SQL = statements().map(lambda pair: pair[1])
PLACES = st.builds(
    AppFrame,
    filename=st.sampled_from(["app/a.py", "app/b.py"]),
    lineno=st.integers(1, 99),
    function=st.sampled_from(["read", "write"]),
)


def findings_with(labels: st.SearchStrategy[str]) -> st.SearchStrategy[Finding]:
    return st.builds(
        Finding,
        kind=st.just("repeated_statement"),
        label=labels,
        count=st.integers(2, 9),
        sql=st.just(""),
        frame=st.none() | PLACES,
        loop=st.none() | PLACES,
    )


# Few labels, so that two findings often differ in their place or their loop alone.
SIMILAR = findings_with(st.sampled_from(["SELECT 1 FROM t", "SELECT 1 FROM db.s.u"]))


@steady
@given(statements())
def test_no_part_of_a_schema_is_left_in_a_label(pair: tuple[str, str]) -> None:
    plain, qualified = pair
    assert identity_label("repeated_statement", qualified) == identity_label(
        "repeated_statement", plain
    )


@steady
@given(st.sampled_from(["repeated_statement", "write_loop", "lazy_load"]), SQL)
def test_a_label_normalised_twice_is_the_label_normalised_once(kind: str, sql: str) -> None:
    once = identity_label(kind, sql)
    assert identity_label(kind, once) == once


@steady
@given(st.lists(findings_with(SQL), max_size=5))
def test_what_was_just_saved_is_known_and_none_of_it_is_gone(found: list[Finding]) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "baseline.json"
        save(path, found, version="test")
        baseline = load(path)

    assert baseline == {entry_for(finding) for finding in found}
    assert split(found, baseline) == ([], found)
    assert stale(baseline, found) == []


@steady
@given(st.lists(SIMILAR, max_size=4), st.lists(SIMILAR, max_size=4))
def test_split_and_stale_agree_on_what_matches(
    recorded: list[Finding], found: list[Finding]
) -> None:
    """The loop may be known on one side only. Whatever makes a finding known has to
    keep an entry in the file, and the other way round."""

    def match(entry: BaselineEntry, finding: Finding) -> bool:
        other = entry_for(finding)
        loops = {(e.loop_file, e.loop_function) for e in (entry, other)} - {(None, None)}
        return entry.of_any_loop == other.of_any_loop and len(loops) < 2

    baseline = {entry_for(finding) for finding in recorded}
    new, known = split(found, baseline)

    assert known == [f for f in found if any(match(entry, f) for entry in baseline)]
    assert new == [f for f in found if f not in known]
    assert set(stale(baseline, found)) == {
        entry for entry in baseline if not any(match(entry, f) for f in found)
    }


@pytest.mark.parametrize("quote", [None, False], ids=["one-quoted-name", "two-names"])
def test_a_schema_of_two_parts_survives_the_file(quote: bool | None, tmp_path: Path) -> None:
    """A database and its schema, as SQL Server has them. SQLAlchemy writes the two as one
    quoted name unless it is told not to."""
    table = sa.Table(
        "t", sa.MetaData(), sa.Column("owner", sa.Integer), schema=quoted_name("db.s", quote)
    )
    found = _repeated(sa.select(table).where(table.c.owner == sa.bindparam("o")))

    _survives_the_file(found, tmp_path / "baseline.json")


@pytest.mark.parametrize("name", ["db.s.t", "[db].[s].[t]", "srv.db.s.t"])
def test_a_long_name_in_text_survives_the_file(name: str, tmp_path: Path) -> None:
    found = _repeated(sa.text(f"SELECT {name}.id FROM {name} WHERE {name}.owner = :o"))

    _survives_the_file(found, tmp_path / "baseline.json")


def _repeated(statement: sa.Executable) -> list[Finding]:
    """The findings of a real loop. SQLite has no such schema, and what a loop asks for is
    recorded before the database refuses it."""
    engine = sa.create_engine("sqlite://")
    with Session(engine) as session, record() as recorder:
        for owner in range(3):
            with pytest.raises(sa.exc.OperationalError):
                session.execute(statement, {"o": owner})
            session.rollback()
    engine.dispose()
    return recorder.findings()


def _survives_the_file(found: list[Finding], path: Path) -> None:
    assert [finding.kind for finding in found] == ["repeated_statement"]
    save(path, found, version="test")
    baseline = load(path)
    assert split(found, baseline) == ([], found)
    assert stale(baseline, found) == []


def test_a_label_that_an_older_version_cut_in_half_still_matches() -> None:
    """Such a file holds ``s.t.owner`` where the statement had ``db.s.t.owner``."""
    sql = "SELECT db.s.t.id FROM db.s.t WHERE db.s.t.owner = :o"
    in_the_file = "SELECT ... FROM t WHERE s.t.owner = :o"

    assert identity_label("repeated_statement", in_the_file) == identity_label(
        "repeated_statement", sql
    )


def test_a_printed_entry_can_be_pasted_into_the_ignore_list() -> None:
    finding = Finding(
        kind="repeated_statement",
        label="SELECT db.s.t.id FROM db.s.t WHERE db.s.t.owner = :o",
        count=2,
        sql="",
        frame=AppFrame(filename="app/x.py", lineno=12, function="read"),
    )
    (rule,) = parse_rules([str(entry_for(finding))])

    assert rule.covers(finding, None)
