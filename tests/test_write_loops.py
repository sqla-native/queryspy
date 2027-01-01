"""Rows written one statement at a time, and the loops that have a reason to."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from sqlalchemy import (
    DDL,
    Engine,
    bindparam,
    case,
    delete,
    event,
    func,
    insert,
    literal,
    select,
    text,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from queryspy import Recorder, ignore, record
from queryspy._batches import differs_in_bounds, writes_many_rows
from queryspy._writes import is_single_write

from .conftest import Address, Member, Team, User

Work = Callable[[Session], None]


def _found(spy: Recorder) -> list[tuple[str, str, int]]:
    return [(finding.kind, finding.label, finding.count) for finding in spy.findings()]


def _run(session: Session, work: Work) -> list[tuple[str, str, int]]:
    with record(write_loops=True) as spy:
        work(session)
    return _found(spy)


def _update_each(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(update(User).where(User.id == n).values(name="x"))


def _update_each_to_its_own_value(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(update(User).where(User.id == 1).values(name=f"x{n}"))


def _delete_each(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(delete(Address).where(Address.id == n))


def _flush_each(session: Session) -> None:
    for n in range(3):
        session.add(Team(name=f"new{n}"))
        session.flush()


def _commit_each(session: Session) -> None:
    for user in session.scalars(select(User)).all():
        user.name += "!"
        session.commit()


def _insert_the_same_row(session: Session) -> None:
    for _ in range(3):
        session.execute(insert(Team).values(name="same"))


def _upsert_each(session: Session) -> None:
    for n in (1, 2, 3):
        statement = sqlite_insert(Team).values(id=n, name=f"t{n}")
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[Team.id], set_={"name": statement.excluded.name}
            )
        )


def _text_each(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(text("UPDATE user SET name = 'x' WHERE id = :id"), {"id": n})


def _text_with_the_value_in_it(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(text(f"delete from address where id = {n}"))


def _driver_sql_each(session: Session) -> None:
    for n in (1, 2, 3):
        session.connection().exec_driver_sql("REPLACE INTO team VALUES (?, 'x')", (n,))


def _within_one_savepoint(session: Session) -> None:
    with session.begin_nested():
        _update_each(session)


def _after_a_savepoint_each_time(session: Session) -> None:
    with session.begin_nested():
        for n in (1, 2, 3):
            with session.begin_nested():
                session.execute(text("SELECT 1"))
            session.execute(update(User).where(User.id == n).values(name="x"))


def _next_to_a_savepoint(session: Session) -> None:
    for n in (1, 2):
        with session.begin_nested():
            session.execute(update(User).where(User.id == n).values(name="x"))
    session.execute(update(User).where(User.id == 3).values(name="x"))


def _delete_a_few_for_each(session: Session) -> None:
    for few in ((1, 2), (3, 4), (5, 6)):
        session.execute(delete(Address).where(Address.id.in_(few)))


def _text_after_a_cte(session: Session) -> None:
    statement = text("WITH c AS (SELECT 'x' AS name) UPDATE user SET name = 'x' WHERE id = :id")
    for n in (1, 2, 3):
        session.execute(statement, {"id": n})


def _insert_the_same_row_after_a_cte(session: Session) -> None:
    for _ in range(3):
        session.execute(text("WITH c AS (SELECT 'x' AS n) INSERT INTO team (name) SELECT n FROM c"))


def _driver_sql_after_a_cte(session: Session) -> None:
    for n in (1, 2, 3):
        session.connection().exec_driver_sql(
            "WITH c AS (SELECT 1) DELETE FROM address WHERE id = ?", (n,)
        )


def _text_with_a_tag(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(text(f"/* jobs: ** */ DELETE FROM address WHERE id = {n}"))


def _text_with_a_short_list_for_each(session: Session) -> None:
    for ids in ("1", "2, 3", "4, 5, 6"):
        session.execute(text(f"DELETE FROM address WHERE id IN ({ids})"))


def _one_kind_or_the_other_for_each(session: Session) -> None:
    for n in (1, 2, 3):
        name = case((User.bio == "a", "x"), (User.bio == "b", "y"))
        one = update(User).where(User.id == n, User.bio.in_(["a", "b"]))
        session.execute(one.values(name=name))


def _delete_two_pairs_for_each(session: Session) -> None:
    pairs = "(VALUES (:user, :first), (:user, :first + 1))"
    for n in (1, 2, 3):
        session.execute(
            text(f"DELETE FROM address WHERE (user_id, id) IN {pairs}"), {"user": n, "first": n}
        )


def _insert_the_same_row_after_a_comment(session: Session) -> None:
    for _ in range(3):
        session.execute(text("-- name: add_team\nINSERT INTO team (name) VALUES ('same')"))


def _flush_each_with_sql(session: Session) -> None:
    for user in session.scalars(select(User)).all():
        user.bio = func.upper(User.name)
        session.flush()


LOOPS: dict[str, tuple[Work, str]] = {
    "update": (_update_each, "UPDATE user"),
    "update, another value each": (_update_each_to_its_own_value, "UPDATE user"),
    "delete": (_delete_each, "DELETE address"),
    "delete, a few for each": (_delete_a_few_for_each, "DELETE address"),
    "add and flush": (_flush_each, "INSERT team"),
    "change and commit": (_commit_each, "UPDATE user"),
    "insert, equal rows": (_insert_the_same_row, "INSERT team"),
    "upsert": (_upsert_each, "INSERT team"),
    "text": (_text_each, "UPDATE user"),
    "text with the value in it": (_text_with_the_value_in_it, "DELETE address"),
    "text with a tag before it": (_text_with_a_tag, "DELETE address"),
    "text with a list of any length": (_text_with_a_short_list_for_each, "DELETE address"),
    "pairs of keys for each": (_delete_two_pairs_for_each, "DELETE address"),
    "equal rows, after a comment": (_insert_the_same_row_after_a_comment, "INSERT team"),
    "a flush for each, with SQL in it": (_flush_each_with_sql, "UPDATE user"),
    "one of two names": (_one_kind_or_the_other_for_each, "UPDATE user"),
    "driver SQL": (_driver_sql_each, "REPLACE team"),
    "text after a CTE": (_text_after_a_cte, "write"),
    "insert after a CTE, equal rows": (_insert_the_same_row_after_a_cte, "write"),
    "driver SQL after a CTE": (_driver_sql_after_a_cte, "write"),
    "one savepoint around the loop": (_within_one_savepoint, "UPDATE user"),
    "after a savepoint of something else": (_after_a_savepoint_each_time, "UPDATE user"),
    "one write outside the savepoints": (_next_to_a_savepoint, "UPDATE user"),
}


@pytest.mark.parametrize(("work", "label"), LOOPS.values(), ids=LOOPS.keys())
def test_a_write_per_row_is_reported(session: Session, work: Work, label: str) -> None:
    found = [finding for finding in _run(session, work) if finding[0] != "column_load"]
    assert found == [("write_loop", label, 3)]


def _add_all(session: Session) -> None:
    session.add_all(Team(name=f"new{n}") for n in range(20))
    session.commit()


def _one_flush_of_many_statements(session: Session) -> None:
    """Rows with other columns set go out separately, in one flush."""
    for n in range(6):
        session.add(Team(id=100 + n, name="x") if n % 2 else Team(name=literal(f"n{n}")))
    session.flush()


def _executemany(session: Session) -> None:
    for start in (100, 200, 300):
        session.execute(insert(Team), [{"id": start + n, "name": "x"} for n in range(5)])


def _many_rows_per_statement(session: Session) -> None:
    for start in (100, 200, 300):
        rows = [{"id": start + n, "name": "x"} for n in range(5)]
        session.execute(insert(Team).values(rows))


def _many_rows_in_text(session: Session) -> None:
    for n in (100, 200, 300):
        rows = "(:id, 'x'), -- and the next\n (:id + 1, 'y')"
        session.execute(text(f"INSERT INTO team (id, name) -- two\nVALUES {rows}"), {"id": n})


def _many_rows_for_the_driver(session: Session) -> None:
    for n in (100, 200, 300):
        session.connection().exec_driver_sql(
            "INSERT INTO team VALUES (?, 'x'), (?, 'y')", (n, n + 1)
        )


def _a_name_for_each_key(session: Session) -> None:
    for n in (1, 3, 5):
        names = {n: "x", n + 1: "y"}
        session.execute(
            update(User).where(User.id.in_(names)).values(name=case(names, value=User.id)),
            execution_options={"synchronize_session": False},
        )


def _text_in_chunks(session: Session) -> None:
    for start in (0, 50, 100):
        ids = ", ".join(map(str, range(start, start + 50)))
        session.execute(text(f"UPDATE user SET name = 'x' WHERE id IN ({ids})"))


def _driver_executemany(session: Session) -> None:
    for start in (100, 200):
        rows = [(start + n, "x") for n in range(5)]
        session.connection().exec_driver_sql("INSERT INTO team VALUES (?, ?)", rows)


def _update_in_chunks(session: Session) -> None:
    for start in (0, 50, 100):
        ids = range(start, start + 50)
        session.execute(update(User).where(User.id.in_(ids)).values(name="x"))


def _delete_in_short_chunks(session: Session) -> None:
    ids = list(range(1, 7))
    for start in range(0, len(ids), 2):
        session.execute(delete(Address).where(Address.id.in_(ids[start : start + 2])))


def _purge(session: Session) -> None:
    oldest = select(Address.id).order_by(Address.id).limit(2).scalar_subquery()
    for _ in range(3):
        session.execute(delete(Address).where(Address.id.in_(oldest)))


def _purge_with_text(session: Session) -> None:
    statement = text("DELETE FROM address WHERE id IN (SELECT id FROM address LIMIT :size)")
    for _ in range(3):
        session.execute(statement, {"size": 2})


def _purge_after_a_cte(session: Session) -> None:
    oldest = "WITH oldest AS (SELECT id FROM address ORDER BY id LIMIT 2)"
    statement = text(f"{oldest} DELETE FROM address WHERE id IN (SELECT id FROM oldest)")
    for _ in range(3):
        session.execute(statement)


def _skip_the_bad_ones(session: Session) -> None:
    for n in (1, 100, 101):
        try:
            with session.begin_nested():
                session.add(Team(id=n, name="x"))
        except IntegrityError:
            continue


def _schema_changes(session: Session) -> None:
    for n in range(3):
        session.execute(DDL(f"PRAGMA user_version = {n}"))


def _writes_to_different_tables(session: Session) -> None:
    session.execute(update(User).values(name="x"))
    session.execute(update(Address).values(email="x"))


def _ignored(session: Session) -> None:
    with ignore():
        _update_each(session)


def _a_connection_each(session: Session) -> None:
    """Each has a first savepoint, and calls it what the others call theirs."""
    engine = session.get_bind()
    assert isinstance(engine, Engine)
    for n in (1, 2, 3):
        with engine.connect() as connection, connection.begin(), connection.begin_nested():
            connection.execute(update(User).where(User.id == n).values(name="x"))


def _flush_two_at_a_time_with_sql(session: Session) -> None:
    """The ORM sends each row by itself then."""
    session.add_all(User(name="x", bio="") for _ in range(3))
    session.flush()
    users = session.scalars(select(User)).all()
    for pair in zip(users[::2], users[1::2], strict=False):
        for user in pair:
            user.bio = func.upper(User.name)
        session.flush()


DELIBERATE = [
    _flush_two_at_a_time_with_sql,
    _a_connection_each,
    _add_all,
    _one_flush_of_many_statements,
    _executemany,
    _many_rows_per_statement,
    _many_rows_in_text,
    _many_rows_for_the_driver,
    _a_name_for_each_key,
    _text_in_chunks,
    _driver_executemany,
    _update_in_chunks,
    _delete_in_short_chunks,
    _purge,
    _purge_with_text,
    _purge_after_a_cte,
    _skip_the_bad_ones,
    _schema_changes,
    _writes_to_different_tables,
    _ignored,
]


@pytest.mark.parametrize("work", DELIBERATE)
def test_a_loop_with_a_reason_is_not(session: Session, work: Work) -> None:
    assert _run(session, work) == []


def test_one_dict_that_is_filled_again_for_each_row(session: Session) -> None:
    """What counts is what was in it when each statement ran."""
    given, left = {"id": 0}, iter((1, 2, 3))
    with record(kinds="write_loop") as spy:
        while (number := next(left, None)) is not None:
            given["id"] = number
            session.execute(text("UPDATE user SET bio = 'x' WHERE id = :id"), given)
    assert _found(spy) == [("write_loop", "UPDATE user", 3)]


def test_one_list_that_is_filled_again_for_each_row(session: Session) -> None:
    rename = text("UPDATE user SET bio = 'x' WHERE id IN :ids")
    rename = rename.bindparams(bindparam("ids", expanding=True))
    left, ids = [1, 2, 3], [0]
    with record(kinds="write_loop") as spy:
        while left:
            ids.clear()
            ids.append(left.pop())
            session.execute(rename, {"ids": ids})
    assert _found(spy) == [("write_loop", "UPDATE user", 3)]


@pytest.fixture(params=["create_savepoint", "conditional_savepoint", "a savepoint by default"])
def rolled_back(request: pytest.FixtureRequest, engine: Engine) -> Iterator[Session]:
    """A session of a test that undoes everything: its ``commit()`` ends a savepoint."""
    given = request.param if request.param.endswith("_savepoint") else None
    with engine.connect() as connection, connection.begin() as outer:
        if given != "create_savepoint":
            connection.begin_nested()
        options = {} if given is None else {"join_transaction_mode": given}
        with Session(connection, **options) as session:
            yield session
        outer.rollback()


def _commit_each_update(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(update(User).where(User.id == n).values(name="x"))
        session.commit()


@pytest.mark.parametrize("work", [_commit_each, _commit_each_update, _update_each, _flush_each])
def test_a_commit_for_each_in_a_test_that_is_rolled_back(rolled_back: Session, work: Work) -> None:
    writes = [count for kind, _, count in _run(rolled_back, work) if kind == "write_loop"]
    assert writes == [3]


def _a_savepoint_and_a_commit_each(session: Session) -> None:
    for n in (1, 2, 3):
        with session.begin_nested():
            session.execute(update(User).where(User.id == n).values(name="x"))
        session.commit()


@pytest.mark.parametrize("work", [_skip_the_bad_ones, _a_savepoint_and_a_commit_each])
def test_a_savepoint_for_each_in_a_test_that_is_rolled_back(
    rolled_back: Session, work: Work
) -> None:
    assert _run(rolled_back, work) == []


PAIRS = "(VALUES (:a, :b), (:c, :d))"

ROWS = {
    "a table of values": f"INSERT INTO t SELECT * FROM {PAIRS} AS v (a, b)",
    "a CTE of values": f"WITH v (a, b) AS {PAIRS} INSERT INTO t SELECT a, b FROM v",
    "written by a CTE": (
        "WITH n AS (INSERT INTO t VALUES (:a, :b), (:c, :d) RETURNING a) SELECT a FROM n"
    ),
    "with ROW, as MySQL has it": "INSERT INTO t (a, b) VALUES ROW(:a, :b), ROW (:c, :d)",
    "a column named values": "INSERT INTO t (values, b) VALUES (:a, :b), (:c, :d)",
    "a column named values, in quotes": 'INSERT INTO t ("values", b) VALUES (:a, :b), (:c, :d)',
    "a table named values": "INSERT INTO values (a, b) VALUES (:a, :b), (:c, :d)",
    "an upsert": "INSERT INTO t VALUES (:a, :b), (:c, :d) ON DUPLICATE KEY UPDATE b = VALUES(b)",
    "an update from values": f"UPDATE t SET b = v.b FROM {PAIRS} AS v (a, b) WHERE t.a = v.a",
    "a delete with values": f"DELETE FROM t USING {PAIRS} AS v (a, b) WHERE t.a = v.a",
    "a merge with values": (
        f"MERGE INTO t USING {PAIRS} AS v (a, b) ON t.a = v.a "
        "WHEN NOT MATCHED THEN INSERT (a, b) VALUES (v.a, v.b)"
    ),
    "a bracket in a string": "INSERT INTO t VALUES (:a || ')', :b), /* ( */ (:c, :d)",
}

ONE_ROW = {
    "one row": "INSERT INTO t (a, b) VALUES (:a, :b)",
    "one row of two composites": "INSERT INTO t (a, b) VALUES (ROW(:a, :b), ROW(:c, :d))",
    "one row of an upsert": (
        "INSERT INTO t VALUES (:a, 1) ON DUPLICATE KEY UPDATE a = VALUES(a), b = VALUES(b)"
    ),
    "no row at all": "INSERT INTO t (a, values) SELECT :a, 1",
    "a string that looks like rows": "UPDATE t SET b = 'VALUES (1), (2)' WHERE a = :a",
    "a fixed table next to it": "WITH k (v) AS (VALUES (1), (2)) INSERT INTO t (a) VALUES (:a)",
    "a fixed table to look things up": (
        "WITH k (v) AS (VALUES (1), (2)) UPDATE t SET b = 1 WHERE a = :a AND b IN (SELECT v FROM k)"
    ),
    "a filter": "UPDATE t SET b = :b WHERE a = :a AND (b, c) IN (VALUES (:c, 1), (:d, 2))",
    "a check": "INSERT INTO t SELECT :a WHERE (:b, 1) IN (VALUES (1, 2), (3, 4))",
}


def _runs(sql: str, *runs: dict[str, object]) -> list[tuple[object, object]]:
    return [(text(sql), run) for run in runs]


FOUR = [{name: n * 4 + k for k, name in enumerate("abcd")} for n in range(3)]


@pytest.mark.parametrize("sql", ROWS.values(), ids=ROWS)
def test_several_rows_in_the_text_are_written_together(sql: str) -> None:
    assert is_single_write(text(sql), False)
    assert writes_many_rows(_runs(sql, *FOUR))


@pytest.mark.parametrize("sql", ONE_ROW.values(), ids=ONE_ROW)
def test_two_values_in_the_text_can_be_one_row(sql: str) -> None:
    assert not writes_many_rows(_runs(sql, *FOUR))


UNNEST = (
    "INSERT INTO t (a, b) SELECT * FROM UNNEST(CAST(:a AS INTEGER[]), CAST(:b AS VARCHAR(9)[]))"
)


def test_arrays_make_a_row_for_each_of_their_values() -> None:
    assert writes_many_rows(_runs(UNNEST, *({"a": [n, n + 1], "b": ["x", "y"]} for n in range(3))))
    assert not writes_many_rows(_runs(UNNEST, *({"a": [n], "b": ["x"]} for n in range(3))))
    tags = "INSERT INTO t (a, b) SELECT unnest(:a), :b"
    assert not writes_many_rows(_runs(tags, *({"a": [n], "b": ["x", "y"]} for n in range(3))))
    for keys in ("IN (SELECT unnest(:a))", "= ANY /* a */ (SELECT /* b */ unnest(:a))"):
        chosen = f"DELETE FROM t WHERE a {keys}"
        assert not writes_many_rows(_runs(chosen, *({"a": [n, n + 9]} for n in range(3))))
    each = "UPDATE t SET b = 1 WHERE a = :a AND b IN (SELECT unnest(:b))"
    assert not writes_many_rows(_runs(each, *({"a": n, "b": ["x", "y"]} for n in range(3))))


def test_a_value_for_each_key_of_an_update() -> None:
    def run(*keys: int, kinds: tuple[int, ...] = ()) -> tuple[object, object]:
        statement = update(User).where(User.id.in_(keys))
        statement = statement.where(User.name.in_(kinds)) if kinds else statement
        return statement.values(name=case(dict.fromkeys(keys, "x"), value=User.id)), None

    assert writes_many_rows([run(1, 2), run(3, 4), run(5, 6)])
    assert not writes_many_rows([run(1, 2), run(2, 3)])
    assert not writes_many_rows([run(1), run(2)])
    assert not writes_many_rows([run(1, 2, kinds=(1, 2)), run(3, 4, kinds=(1, 2))])
    plain = [
        (update(User).where(User.id.in_(keys)).values(name="x"), None) for keys in ((1, 2), (3, 4))
    ]
    assert not writes_many_rows(plain)
    merged = [
        (update(User).where(User.id.in_(keys)).values(id=keys[0], team_id=keys[1]), None)
        for keys in ((1, 2), (3, 4))
    ]
    assert not writes_many_rows(merged)


def test_values_that_cannot_be_compared_are_not_several_rows() -> None:
    class Undecided:
        def __eq__(self, other: object) -> bool:
            raise ValueError

        __hash__ = None  # type: ignore[assignment]

    sql = "INSERT INTO t SELECT :a, x FROM (VALUES (1), (2)) AS v (x)"
    assert not writes_many_rows(_runs(sql, {"a": Undecided()}, {"a": Undecided()}))
    sql = "DELETE FROM t WHERE a = :a AND b < :b"
    assert differs_in_bounds(_runs(sql, {"a": 1, "b": 1}, {"a": 1, "b": 2}))
    assert not differs_in_bounds(_runs(sql, {"a": 1, "b": 1}, {"a": 2, "b": 2}))
    assert not differs_in_bounds(_runs("DELETE FROM t WHERE a = :a", {"a": 1}, {"a": 1}))
    one_name = "UPDATE t SET b = 0 WHERE b > :a AND a = :a"
    assert not differs_in_bounds(_runs(one_name, {"a": 1}, {"a": 2}))
    assert not differs_in_bounds(_runs(sql, {"a": Undecided(), "b": 1}, {"a": Undecided(), "b": 2}))


def test_a_flush_that_failed_does_not_hide_the_loop_after_it(session: Session) -> None:
    def work(session: Session) -> None:
        session.execute(delete(Address).where(Address.id == 1))
        session.add_all([User(id=1, name="taken", bio="")])
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        for n in range(3):
            session.execute(insert(User).values(id=100 + n, name="x", bio=""))

    found = _run(session, work)
    assert ("write_loop", "INSERT user", 4) in found


def test_a_flush_that_a_listener_refused_hides_nothing(session: Session, engine: Engine) -> None:
    """It never says that it ended, and is over all the same."""

    def refuse(*_: object) -> None:
        raise ValueError("no")

    def work(session: Session) -> None:
        refused = Session(engine)
        event.listen(refused, "before_flush", refuse)
        refused.add(Team(name="refused"))
        with pytest.raises(ValueError, match="no"):
            refused.flush()
        _flush_each(session)
        for n in range(3):
            session.execute(insert(Team).values(name=f"later{n}"))
        refused.close()

    assert _run(session, work) == [("write_loop", "INSERT team", 3)] * 2


def test_a_flush_counts_once_for_every_statement_it_sends(session: Session) -> None:
    def work(session: Session) -> None:
        for n in range(3):
            session.add(Team(name=f"new{n}", members=[Member(handle="m")]))
            session.flush()

    assert _run(session, work) == [
        ("write_loop", "INSERT team", 3),
        ("write_loop", "INSERT member", 3),
    ]


def test_writes_are_recorded_only_when_asked_for(session: Session) -> None:
    with record() as spy:
        _update_each(session)
    assert spy.findings() == []
    assert spy.write_records == []


def test_a_window_narrowed_to_a_session_does_not_claim_writes(session: Session) -> None:
    with record(session=session, write_loops=True) as spy:
        _update_each(session)
    assert spy.findings() == []


def test_the_report_names_the_line_and_the_fix(session: Session) -> None:
    with record(write_loops=True) as spy:
        _update_each(session)
        _delete_each(session)
        _driver_sql_each(session)
        _insert_the_same_row(session)
    text = "\n".join(_render(spy))
    assert "write loop: 3 single-row statements for UPDATE user" in text
    assert "in _update_each()" in text
    assert "update(...).where(...id.in_(ids))" in text
    assert "delete(...).where(...id.in_(ids))" in text
    assert "session.add_all(...)" in text
    assert "write the rows together: session.execute(statement, rows)" in text


def _render(spy: Recorder) -> list[str]:
    from queryspy import render_finding

    return [render_finding(finding) for finding in spy.findings()]


def test_without_stacks_there_is_no_line(session: Session) -> None:
    with record(write_loops=True, capture_stacks=False) as spy:
        _update_each(session)
    (finding,) = spy.findings()
    assert finding.frame is None


def test_a_write_that_starts_with_a_cte_has_a_plain_label(session: Session) -> None:
    def work(session: Session) -> None:
        for n in (1, 2):
            wanted = select(User.id).where(User.id == n).cte("wanted")
            session.execute(
                delete(Address).where(Address.user_id.in_(select(wanted.c.id))).add_cte(wanted)
            )

    assert _run(session, work) == [("write_loop", "write", 2)]


@pytest.mark.asyncio
async def test_an_async_session_is_watched_too(async_session: AsyncSession) -> None:
    with record(write_loops=True) as spy:
        for n in range(3):
            async_session.add(Team(name=f"new{n}"))
            await async_session.flush()
    assert _found(spy) == [("write_loop", "INSERT team", 3)]


def test_a_write_without_an_application_frame_is_not_reported(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("queryspy._recorder.capture_app_frame", lambda: None)
    with Session(engine) as session:
        assert _run(session, _update_each) == []


MOVE = (
    "WITH old AS (DELETE FROM address {which} RETURNING id) "
    "INSERT INTO team (id) SELECT id FROM old"
)
COUNT = (
    "WITH n AS (UPDATE team SET id = id + 1 RETURNING id) INSERT INTO user (id) SELECT id FROM n"
)


@pytest.fixture
def elsewhere(engine: Engine) -> Iterator[Session]:
    """A database that takes what SQLite does not, such as a CTE that writes."""

    def answer(*_: object) -> tuple[str, tuple[()]]:
        return "SELECT 1", ()

    with Session(engine) as session:
        session.connection()
        event.listen(engine, "before_cursor_execute", answer, retval=True)
        yield session
        event.remove(engine, "before_cursor_execute", answer)


@pytest.mark.parametrize("name", ["old AS", "old AS MATERIALIZED", "old as not materialized"])
def test_rows_moved_in_steps(elsewhere: Session, name: str) -> None:
    def work(session: Session) -> None:
        move = MOVE.format(which="WHERE id IN (SELECT id FROM address LIMIT 2)")
        for _ in range(3):
            session.execute(text(move.replace("old AS", name, 1)))

    assert _run(elsewhere, work) == []


def _move_each(session: Session) -> None:
    for n in (1, 2, 3):
        session.execute(text(MOVE.format(which="WHERE id = :id")), {"id": n})


def _move_some_for_each(session: Session) -> None:
    for _user in (1, 2, 3):
        session.execute(text(MOVE.format(which="")))


def _add_a_row_with_the_next_number(session: Session) -> None:
    """Nothing gets used up, so this does not end by itself."""
    for _ in range(3):
        session.execute(text(COUNT))


@pytest.mark.parametrize("work", [_move_each, _move_some_for_each, _add_a_row_with_the_next_number])
def test_rows_moved_for_each_item(elsewhere: Session, work: Work) -> None:
    assert [(kind, count) for kind, _, count in _run(elsewhere, work)] == [("write_loop", 3)]
