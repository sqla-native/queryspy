"""``Recorder.snapshot()``: which statements ran, as lines that a test can keep."""

from __future__ import annotations

import pytest
from sqlalchemy import func, insert, select, text, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, joinedload, selectinload

from queryspy import Recorder, assert_max_queries, record
from queryspy._shapes import snapshot_line

from .conftest import Address, User
from .test_plugin import project, run, write

__all__ = ["project"]


@pytest.mark.parametrize(
    ("sql", "line"),
    [
        (
            "SELECT a.id AS a_id, a.b FROM a WHERE a.id = %(id_1)s",
            "SELECT ... FROM a WHERE a.id = ?",
        ),
        ("SELECT DISTINCT a.id FROM a", "SELECT DISTINCT ... FROM a"),
        ('SELECT "order"."Name" FROM "order"', "SELECT ... FROM order"),
        ("SELECT `a`.`b` FROM `a` WHERE `a`.`b` = %s", "SELECT ... FROM a WHERE a.b = ?"),
        ("SELECT [a].[b] FROM [a] WHERE [a].[b] = 'x'", "SELECT ... FROM a WHERE a.b = ?"),
        ('SELECT 1 FROM "two words"', 'SELECT ... FROM "two words"'),
        ("SELECT a.b FROM a WHERE a.b[1] = 1", "SELECT ... FROM a WHERE a.b[1] = ?"),
        ("SELECT now()", "SELECT now()"),
        ("SELECT a.b FROM a WHERE a.b = -4", "SELECT ... FROM a WHERE a.b = -?"),
        ("SELECT (SELECT max(b.x) FROM b) AS m FROM a", "SELECT ... FROM a"),
        ("SELECT extract(year FROM a.at) FROM a", "SELECT ... FROM a"),
        ("SELECT coalesce((SELECT 1), 2)", "SELECT coalesce((SELECT ?), ?)"),
        (
            "SELECT count(*) AS n FROM (SELECT a.id FROM a WHERE a.x > $1::INTEGER) AS anon_1",
            "SELECT ... FROM (SELECT ... FROM a WHERE a.x > ?) AS anon_1",
        ),
        (
            "SELECT a.id FROM a WHERE EXISTS (SELECT 1 FROM b) AND a.id IN (SELECT b.id FROM b)",
            "SELECT ... FROM a WHERE EXISTS (SELECT ... FROM b) AND a.id IN (SELECT ... FROM b)",
        ),
        (
            "SELECT a.id FROM a UNION SELECT b.id FROM b",
            "SELECT ... FROM a UNION SELECT ... FROM b",
        ),
        ("SELECT 1 UNION SELECT b.id FROM b", "SELECT ? UNION SELECT ... FROM b"),
        ("INSERT INTO a (x, y) VALUES (?, ?), (?, ?)", "INSERT INTO a (x, y) VALUES (?)"),
        ("DELETE FROM a WHERE a.id = ?", "DELETE FROM a WHERE a.id = ?"),
        ("SAVEPOINT sa_savepoint_1", "SAVEPOINT"),
        ("RELEASE SAVEPOINT sa_savepoint_1", "RELEASE SAVEPOINT"),
        ("ROLLBACK TO SAVEPOINT sa_savepoint_12", "ROLLBACK TO SAVEPOINT"),
        (") SELECT a.b FROM a", ") SELECT ... FROM a"),
    ],
)
def test_a_line(sql: str, line: str) -> None:
    assert snapshot_line(sql) == line


def _lines(recorder: Recorder) -> list[str]:
    assert len(recorder.snapshot()) == recorder.query_count
    return recorder.snapshot()


def test_the_lines_of_a_session(session: Session) -> None:
    with record(keep_statements=True) as spy:
        session.scalars(select(User).options(selectinload(User.addresses)).limit(5)).all()
        session.scalars(select(User).options(joinedload(User.addresses))).unique().all()
        session.scalar(select(func.count()).select_from(User).where(User.name != "x"))
        session.execute(text("SELECT id FROM user WHERE id = 7"))
        session.scalars(union(select(User.id), select(Address.id))).all()
        with session.begin_nested():
            session.execute(insert(Address), [{"email": "x", "user_id": 1}] * 3)
    assert _lines(spy) == [
        "SELECT ... FROM user LIMIT ? OFFSET ?",
        "SELECT ... FROM address WHERE address.user_id IN (?)",
        "SELECT ... FROM user LEFT OUTER JOIN address AS address_1 ON user.id = address_1.user_id",
        "SELECT ... FROM user WHERE user.name != ?",
        "SELECT ... FROM user WHERE id = ?",
        "SELECT ... FROM user UNION SELECT ... FROM address",
        "SAVEPOINT",
        "INSERT INTO address (email, user_id) VALUES (?)",
        "RELEASE SAVEPOINT",
    ]


def test_every_run_of_a_loop_has_a_line(session: Session) -> None:
    with assert_max_queries(9) as spy:
        for user in session.scalars(select(User)):
            list(user.addresses)
    each = "SELECT ... FROM address WHERE ? = address.user_id"
    assert _lines(spy) == ["SELECT ... FROM user", each, each, each]


def test_a_window_that_kept_nothing_says_so(session: Session) -> None:
    with record() as spy:
        assert spy.snapshot() == []
        session.scalars(select(User)).all()
    with pytest.raises(ValueError, match="needs record\\(keep_statements=True\\)"):
        spy.snapshot()


@pytest.mark.asyncio
async def test_an_asynchronous_session(async_session: AsyncSession) -> None:
    with record(keep_statements=True) as spy:
        await async_session.scalars(select(User))
    assert _lines(spy) == ["SELECT ... FROM user"]


def test_the_fixture_keeps_them(project: pytest.Pytester) -> None:
    write(
        project,
        """
from shop import User

def test_users(session, queryspy):
    session.query(User).all()
    assert queryspy.snapshot() == ['SELECT ... FROM user']
""",
    )
    run(project).assert_outcomes(passed=1)
