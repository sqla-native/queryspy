"""A repeated statement is known to a baseline by its shape, not its whole text.

Adding a column to a model renames every ``SELECT`` on its table, so a baseline
keyed on the whole text read as all new after a migration, and the only way back
was rewriting it, which hides whether anything really changed. The shape
collapses the outermost select list and drops schemas: a new column or a schema
the engine adds keeps the entry, while a new WHERE, join, ``DISTINCT`` or call
site is still new.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from queryspy._baseline import BaselineEntry, entry_for, load, save, split, stale, statement_shape
from queryspy._detect import Finding
from queryspy._frames import AppFrame

NARROW = "SELECT t.id, t.name FROM t WHERE t.owner_id = :owner_id_1"
WIDER = "SELECT t.id, t.name, t.deleted_at FROM t WHERE t.owner_id = :owner_id_1"
OTHER_WHERE = "SELECT t.id, t.name FROM t WHERE t.budget_id = :budget_id_1"


def finding(label: str, kind: str = "repeated_statement") -> Finding:
    frame = AppFrame(filename="app/x.py", lineno=12, function="read")
    return Finding(kind=kind, label=label, count=2, sql=label, frame=frame)


def test_a_new_column_keeps_the_entry() -> None:
    assert entry_for(finding(NARROW)) == entry_for(finding(WIDER))


def test_the_shape_still_reads_as_sql() -> None:
    assert statement_shape(WIDER) == "SELECT ... FROM t WHERE t.owner_id = :owner_id_1"


def test_a_different_where_is_a_different_entry() -> None:
    assert entry_for(finding(NARROW)) != entry_for(finding(OTHER_WHERE))


def test_a_join_is_part_of_the_shape() -> None:
    joined = "SELECT t.id FROM t JOIN u ON u.id = t.u_id WHERE t.owner_id = :owner_id_1"
    assert statement_shape(joined) != statement_shape(NARROW)


def test_distinct_is_part_of_the_shape() -> None:
    """DISTINCT changes what the statement returns; it is not a column."""
    distinct = "SELECT DISTINCT t.id FROM t WHERE t.owner_id = :owner_id_1"
    assert statement_shape(distinct) == "SELECT DISTINCT ... FROM t WHERE t.owner_id = :owner_id_1"
    assert statement_shape(distinct) != statement_shape(NARROW)


def test_a_subquery_in_the_select_list_is_collapsed_with_it() -> None:
    """The FROM that ends the select list is the outermost one."""
    sql = "SELECT (SELECT max(u.at) FROM u WHERE u.t_id = t.id) AS last, t.id FROM t WHERE t.x = :x"
    assert statement_shape(sql) == "SELECT ... FROM t WHERE t.x = :x"


def test_a_from_inside_quotes_does_not_end_the_select_list() -> None:
    sql = 'SELECT t."from", t.id FROM t WHERE t.x = :x'
    assert statement_shape(sql) == "SELECT ... FROM t WHERE t.x = :x"


def test_lowercase_text_keeps_its_case() -> None:
    assert statement_shape("select a, b from t where c = :c") == "select ... from t where c = :c"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "WITH q AS (SELECT t.id FROM t) SELECT q.id FROM q",
        "SELECT count(*)",
        "(SELECT t.id FROM t)",
    ],
)
def test_a_statement_without_a_leading_select_and_from_is_left_alone(sql: str) -> None:
    assert statement_shape(sql) == sql


@pytest.mark.parametrize(
    ("plain", "qualified"),
    [
        (
            "SELECT t.id FROM t WHERE t.owner_id = :owner_id_1 ORDER BY t.at DESC",
            "SELECT s.t.id FROM s.t WHERE s.t.owner_id = :owner_id_1 ORDER BY s.t.at DESC",
        ),
        (
            "SELECT t.id FROM t JOIN u ON u.id = t.user_id",
            "SELECT s.t.id FROM s.t JOIN s.u ON s.u.id = s.t.user_id",
        ),
        ('SELECT "user".id FROM "user"', 'SELECT s."user".id FROM s."user"'),
        ('SELECT "user".id FROM "user"', 'SELECT "my s"."user".id FROM "my s"."user"'),
        ("SELECT `t`.id FROM `t`", "SELECT `s`.`t`.id FROM `s`.`t`"),
        (
            "select t.id from t where t.x in (select u.x from u)",
            "select s.t.id from s.t where s.t.x in (select s.u.x from s.u)",
        ),
    ],
)
def test_a_schema_is_no_part_of_the_shape(plain: str, qualified: str) -> None:
    """The engine decides the schema: a baseline recorded on SQLite, which has
    none, gates a Postgres run that renders one."""
    assert statement_shape(qualified) == statement_shape(plain)


def test_a_table_and_its_column_are_not_a_schema() -> None:
    sql = "SELECT 1 FROM t WHERE t.owner_id = :owner_id_1"
    assert statement_shape(sql) == "SELECT ... FROM t WHERE t.owner_id = :owner_id_1"


def test_a_dotted_name_inside_quotes_is_one_name() -> None:
    sql = 'SELECT t.id FROM t WHERE t."x.y.z" = :v'
    assert statement_shape(sql) == 'SELECT ... FROM t WHERE t."x.y.z" = :v'


def test_a_schema_qualified_function_is_kept() -> None:
    sql = "SELECT t.id FROM t WHERE t.at < pg_catalog.now()"
    assert "pg_catalog.now()" in statement_shape(sql)


def test_only_statements_are_reshaped() -> None:
    """A lazy load is named by its relationship path, which must not lose a
    segment to the schema rule."""
    lazy = entry_for(finding("Order.items.Item.product", kind="lazy_load"))
    column = entry_for(finding("Account", kind="column_load"))
    assert (lazy.label, column.label) == ("Order.items.Item.product", "Account")


def test_split_stale_and_save_go_by_shape(tmp_path: Path) -> None:
    narrow, wider = finding(NARROW), finding(WIDER)
    baseline = {entry_for(narrow)}

    assert split([wider], baseline) == ([], [wider])
    assert stale(baseline, [wider]) == []
    path = tmp_path / "baseline.json"
    assert save(path, [narrow, wider], version="test") == 1
    (written,) = json.loads(path.read_text())["entries"]
    assert written["label"] == statement_shape(WIDER)


def test_a_baseline_written_in_full_sql_still_matches(tmp_path: Path) -> None:
    """A file written by 0.7, or by hand, is reshaped as it is read."""
    path = tmp_path / "baseline.json"
    entry = {"kind": "repeated_statement", "label": WIDER, "file": "app/x.py", "function": "read"}
    path.write_text(json.dumps({"tool": "queryspy", "entries": [entry]}))

    assert load(path) == {entry_for(finding(NARROW))}


def test_a_baseline_with_sqlalchemy_2_0_aliases_and_a_schema_still_matches(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    label = "SELECT s.t.id AS t_id FROM s.t WHERE s.t.owner_id = :owner_id_1"
    entry = {"kind": "repeated_statement", "label": label, "file": "app/x.py", "function": "read"}
    path.write_text(json.dumps({"tool": "queryspy", "entries": [entry]}))

    assert load(path) == {
        BaselineEntry(
            kind="repeated_statement",
            label="SELECT ... FROM t WHERE t.owner_id = :owner_id_1",
            file="app/x.py",
            function="read",
        )
    }
