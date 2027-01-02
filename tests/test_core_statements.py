"""Loops of statements that never pass through the ORM's execute hook.

Before 0.7 the only source of records was ``do_orm_execute``, which fires for
``Session.execute`` and nothing else. Three loops went unreported:

* Core statements sent to a ``Connection`` (sync or async), which never touch a
  ``Session``;
* ``text()`` sent through a ``Session``, which the hook saw but dropped because
  SQLAlchemy does not parse it and ``is_select`` is False;
* any statement with its values formatted into the SQL, because every
  iteration had a different text.

Each test here names the line of the loop, because a finding with no source
line is half a finding.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import Engine, insert, lambda_stmt, literal, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session

from queryspy import ignore, no_n_plus_one, record
from queryspy._hints import hint_for

from .conftest import Address, User

USERS = User.__table__
ADDRESSES = Address.__table__
BOUND_TEXT = text("SELECT name FROM user WHERE id = :i")


def _line_of(marker: str) -> int:
    """The line in this file that carries ``marker`` in a trailing comment."""
    with open(__file__, encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            if line.rstrip().endswith(f"# {marker}"):
                return number
    raise AssertionError(marker)  # pragma: no cover - a typo in a marker


def _summary(spy: object) -> list[tuple[str, int]]:
    return [(f.kind, f.count) for f in spy.findings()]  # type: ignore[attr-defined]


# ---------------------------------------------------------------- Connection


def test_core_select_loop_on_a_connection(engine: Engine) -> None:
    with engine.connect() as conn, record() as spy:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id)).all()  # core-loop

    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    assert finding.frame is not None
    # Compared by name: mutmut runs the suite from a copy of this directory.
    assert os.path.basename(finding.frame.filename) == os.path.basename(__file__)
    assert finding.frame.lineno == _line_of("core-loop")
    assert finding.frame.function == "test_core_select_loop_on_a_connection"
    assert spy.core_records
    assert not spy.orm_records


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            lambda conn, i: conn.scalar(select(USERS.c.name).where(USERS.c.id == i)), id="scalar"
        ),
        pytest.param(
            lambda conn, i: conn.scalars(select(USERS.c.name).where(USERS.c.id == i)).all(),
            id="scalars",
        ),
        pytest.param(
            lambda conn, i: conn.execute(
                lambda_stmt(lambda: select(USERS).where(USERS.c.id == i))
            ).all(),
            id="lambda_stmt",
        ),
        pytest.param(
            lambda conn, i: conn.execute(
                text("SELECT name FROM user WHERE id = :i"), {"i": i}
            ).all(),
            id="text-bound",
        ),
        pytest.param(
            lambda conn, i: conn.execute(text(f"SELECT name FROM user WHERE id = {i}")).all(),
            id="text-literal",
        ),
        pytest.param(
            lambda conn, i: conn.execute(select(User).where(User.id == i)).all(),
            id="orm-entity-on-a-connection",
        ),
    ],
)
def test_every_way_of_reading_on_a_connection(engine: Engine, call: object) -> None:
    with engine.connect() as conn, record() as spy:
        for user_id in (1, 2, 3):
            call(conn, user_id)  # type: ignore[operator]
    assert _summary(spy) == [("repeated_statement", 3)]


def test_session_connection_is_a_connection(session: Session) -> None:
    conn = session.connection()
    with record() as spy:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id)).all()
    assert _summary(spy) == [("repeated_statement", 3)]


@pytest.mark.asyncio
async def test_core_select_loop_on_an_async_connection(async_engine: AsyncEngine) -> None:
    async with async_engine.connect() as conn:
        with record() as spy:
            for user_id in (1, 2, 3):
                await conn.execute(select(USERS).where(USERS.c.id == user_id))  # async-core-loop

    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    # The statement runs in a spawned greenlet with no application frames, so
    # this line is only found through the parent greenlet.
    assert finding.frame is not None
    assert finding.frame.lineno == _line_of("async-core-loop")


@pytest.mark.asyncio
async def test_run_sync_on_an_async_connection(async_engine: AsyncEngine) -> None:
    def lookups(conn: object) -> None:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id))  # type: ignore[attr-defined]  # run-sync

    async with async_engine.connect() as conn:
        with record() as spy:
            await conn.run_sync(lookups)

    [finding] = spy.findings()
    assert finding.frame is not None
    assert finding.frame.lineno == _line_of("run-sync")


# ------------------------------------------------------------ text() + Session


def test_bound_text_loop_through_a_session(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(BOUND_TEXT, {"i": user_id}).all()  # text
    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    assert finding.frame is not None
    assert finding.frame.lineno == _line_of("text")
    # Recorded once, by the ORM hook: the Core hook sees the Session as the caller.
    assert len(spy.orm_records) == 3
    assert spy.core_records == []


def test_literal_text_loop_through_a_session(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(text(f"SELECT name FROM user WHERE id = {user_id}")).all()
    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    assert finding.label == "SELECT name FROM user WHERE id = ?"
    assert finding.sql == "SELECT name FROM user WHERE id = 1"


@pytest.mark.parametrize(
    "sql",
    [
        "select name from user where id = {i}",
        "  SELECT name FROM user WHERE id = {i}",
        "with u as (SELECT * FROM user) select name from u where id = {i}",
        "WITH u AS (SELECT * FROM user) SELECT name FROM u WHERE id = {i}",
        "-- name: get_user\nSELECT name FROM user WHERE id = {i}",
        "/* it's a page */ SELECT name FROM user WHERE id = {i}",
        "/* one */ -- two\n /* three */ SELECT name FROM user WHERE id = {i}",
        "/* page */ WITH u AS (SELECT * FROM user) SELECT name FROM u WHERE id = {i}",
    ],
)
def test_text_reads_are_recognised_however_they_start(session: Session, sql: str) -> None:
    with record() as spy:
        for user_id in (1, 2):
            session.execute(text(sql.format(i=user_id))).all()
    assert _summary(spy) == [("repeated_statement", 2)]


@pytest.mark.asyncio
async def test_text_loop_through_an_async_session(async_session: AsyncSession) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            await async_session.execute(text(f"SELECT name FROM user WHERE id = {user_id}"))
    assert _summary(spy) == [("repeated_statement", 3)]


def test_text_write_through_a_session_is_not_recorded_and_does_not_raise(
    session: Session,
) -> None:
    # A textual write reaches do_orm_execute with no load options; reading
    # lazy_loaded_from there would raise inside the user's own execute.
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(text(f"UPDATE user SET name = 'x' WHERE id = {user_id}"))
    assert spy.orm_records == []
    assert spy.findings() == []
    assert spy.query_count == 3


def test_literal_execute_loop_through_a_session(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(
                select(User).where(User.id == literal(user_id, literal_execute=True))
            ).all()
    assert _summary(spy) == [("repeated_statement", 3)]


def test_core_select_through_a_session_is_reported_once(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(select(USERS).where(USERS.c.id == user_id)).all()
    assert _summary(spy) == [("repeated_statement", 3)]
    assert len(spy.orm_records) == 3
    assert spy.core_records == []


# ----------------------------------------------------- the rest of the API


def test_no_n_plus_one_fails_on_a_core_loop(engine: Engine) -> None:
    with (
        pytest.raises(AssertionError, match="3 identical queries"),
        engine.connect() as conn,
        no_n_plus_one(),
    ):
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id))


def test_ignore_covers_core_statements(engine: Engine) -> None:
    with engine.connect() as conn, record() as spy, ignore():
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id))
    assert spy.findings() == []
    assert len(spy.core_records) == 3
    assert spy.query_count == 3


def test_a_session_scoped_recorder_leaves_connections_out(engine: Engine, session: Session) -> None:
    with record(session=session) as spy, engine.connect() as conn:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id))
    assert spy.core_records == []
    assert spy.findings() == []
    # The count stays process-wide, as documented for a session-scoped window.
    assert spy.query_count == 3


def test_a_session_scoped_recorder_beside_an_open_one(engine: Engine, session: Session) -> None:
    with record(session=session) as scoped, record() as everything, engine.connect() as conn:
        for user_id in (1, 2):
            conn.execute(select(USERS).where(USERS.c.id == user_id))
    assert scoped.core_records == []
    assert len(everything.core_records) == 2


def test_without_stacks_a_core_record_has_no_frame(engine: Engine) -> None:
    with engine.connect() as conn, record(capture_stacks=False) as spy:
        for user_id in (1, 2):
            conn.execute(select(USERS).where(USERS.c.id == user_id))
    [finding] = spy.findings()
    assert finding.frame is None


def test_core_writes_are_not_recorded(engine: Engine) -> None:
    with engine.begin() as conn, record() as spy:
        for n in range(3):
            conn.execute(insert(ADDRESSES).values(email=f"{n}@x", user_id=1))
            conn.execute(update(USERS).where(USERS.c.id == 1).values(name=f"n{n}"))
    assert spy.core_records == []
    assert spy.findings() == []
    assert spy.query_count == 6


# ------------------------------------------------- probes and what is not one


def test_a_function_called_once_per_item_is_still_a_repeat(engine: Engine) -> None:
    """No table, but a parameter: the statement depends on the item, so a loop
    of it is one round trip per item, the way a stored function per row is."""
    from sqlalchemy import func

    with engine.connect() as conn, record() as spy:
        for value in (-1, -2, -3):
            conn.execute(select(func.abs(value))).all()
            conn.execute(text("SELECT abs(:v)"), {"v": value}).all()
    assert _summary(spy) == [("repeated_statement", 3), ("repeated_statement", 3)]


def test_a_constant_read_of_a_table_is_still_a_repeat(engine: Engine) -> None:
    """No parameter, but a table: it reads rows, so it is not a probe."""
    with engine.connect() as conn, record() as spy:
        for _ in range(3):
            conn.execute(text("SELECT (SELECT count(*) FROM user)")).all()
            conn.execute(select(USERS.c.name)).all()
    assert _summary(spy) == [("repeated_statement", 3), ("repeated_statement", 3)]


def test_an_in_list_is_a_parameter(engine: Engine) -> None:
    with engine.connect() as conn, record() as spy:
        for ids in ([1], [2], [3]):
            conn.execute(select(literal(1)).where(literal(1).in_(ids))).all()
    assert _summary(spy) == [("repeated_statement", 3)]


@pytest.mark.parametrize(
    ("sql", "probe"),
    [
        ("SELECT 1", True),
        ("SELECT now() AS now_1", True),
        ("SELECT 1 FROM DUAL", True),
        ("select 1 from dual", True),
        ("SELECT 'a::b'::text", True),
        ("SELECT 'at :x'", False),
        ('SELECT 1 AS "from"', True),
        ("SELECT `from`", True),
        ("SELECT [from]", True),
        ("SELECT f(:x) AS f_1", False),
        ("SELECT 1 FROM t", False),
        ("SELECT 1 FROM DUALITY", False),
        ("SELECT x FROM t WHERE id IN (__[POSTCOMPILE_id_1])", False),
        ("SELECT 1 WHERE 1 IN (__[POSTCOMPILE_x])", False),
        ("SELECT EXTRACT(year FROM now())", False),
    ],
)
def test_what_counts_as_a_probe(sql: str, probe: bool) -> None:
    """A probe has no FROM, Oracle's and MySQL's DUAL aside, and no bound
    parameter. FROM inside quotes does not count, and FROM anywhere else does,
    even inside EXTRACT: when in doubt, it stays reported. A ``:name`` counts
    even inside a string, because ``text()`` binds it there too; a ``::`` cast
    does not."""
    from queryspy._detect import is_probe

    assert is_probe(sql) is probe


# ------------------------------------------------------------------ orm_only


def test_orm_only_leaves_connection_statements_out(engine: Engine) -> None:
    """The scope before 0.7, for a suite that adopts the new detection later."""
    with engine.connect() as conn, record(orm_only=True) as spy:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id)).all()
    assert spy.core_records == []
    assert spy.findings() == []
    assert spy.query_count == 3


def test_orm_only_leaves_text_through_a_session_out(session: Session) -> None:
    with record(orm_only=True) as spy:
        for user_id in (1, 2, 3):
            session.execute(BOUND_TEXT, {"i": user_id}).all()
    assert spy.orm_records == []
    assert spy.findings() == []


def test_orm_only_still_reports_orm_loops(session: Session) -> None:
    with record(orm_only=True) as spy:
        for user_id in (1, 2, 3):
            session.get(User, user_id)
        for user in session.scalars(select(User)).all():
            list(user.addresses)
    assert sorted(_summary(spy)) == [("lazy_load", 3), ("repeated_statement", 3)]


def test_orm_only_beside_a_full_recorder(engine: Engine) -> None:
    """Each window keeps its own scope."""
    with engine.connect() as conn, record() as full, record(orm_only=True) as narrow:
        for user_id in (1, 2, 3):
            conn.execute(select(USERS).where(USERS.c.id == user_id)).all()
    assert _summary(full) == [("repeated_statement", 3)]
    assert narrow.findings() == []


def test_a_loop_of_driver_sql_is_reported(engine: Engine) -> None:
    """``exec_driver_sql()`` skips the event every other statement passes."""
    with engine.connect() as connection, record() as spy:
        for n in (1, 2, 3):
            connection.exec_driver_sql("SELECT name FROM user WHERE id = ?", (n,)).all()
    (finding,) = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    assert finding.frame is not None
    assert finding.frame.function == "test_a_loop_of_driver_sql_is_reported"


def test_driver_sql_behind_a_comment_is_a_read(engine: Engine) -> None:
    with engine.connect() as connection, record() as spy:
        for n in (1, 2, 3):
            connection.exec_driver_sql("/* page */ SELECT name FROM user WHERE id = ?", (n,)).all()
    assert _summary(spy) == [("repeated_statement", 3)]


@pytest.mark.parametrize("tag", ["/* ping from job {n} */", "/* it's {n} */", "-- request {n}\n"])
def test_a_comment_in_front_is_no_part_of_the_question(session: Session, tag: str) -> None:
    """Request numbers and traces change with each query, and may hold any word."""

    def found(sql: str, *values: int) -> list[tuple[str, int, str, str]]:
        with record() as spy:
            for n, value in enumerate(values):
                statement = text(f"{tag.format(n=n)} {sql.format(value=value)}")
                session.execute(statement).all()
        return [(one.kind, one.count, one.label, hint_for(one)) for one in spy.findings()]

    assert found("SELECT 1", 0, 0, 0) == []
    assert found("SELECT id FROM user WHERE id > {value} LIMIT 10", 0, 10, 20) == []
    [(kind, count, label, hint)] = found("SELECT count(*) FROM user WHERE name = 'u{value}'", 1, 2)
    assert (kind, count) == ("repeated_statement", 2)
    assert label == "SELECT count(*) FROM user WHERE name = ?"
    assert "group_by(name)" in hint


@pytest.mark.parametrize(
    "sql",
    [
        "/* SELECT */ UPDATE user SET name = 'x' WHERE id = {i}",
        "-- SELECT\nUPDATE user SET name = 'x' WHERE id = {i}",
        "/* page */ WITH u AS (SELECT 1) UPDATE user SET name = 'x' WHERE id = {i}",
    ],
)
def test_a_write_behind_a_comment_is_not_a_read(session: Session, sql: str) -> None:
    with record() as spy:
        for n in (1, 2, 3):
            session.execute(text(sql.format(i=n)))
    assert spy.findings() == []
    assert spy.query_count == 3


def test_driver_sql_that_writes_is_not_a_read(engine: Engine) -> None:
    with engine.connect() as connection, record() as spy:
        for n in (1, 2, 3):
            connection.exec_driver_sql("UPDATE user SET name = 'x' WHERE id = ?", (n,))
    assert spy.findings() == []
    assert spy.query_count == 3


@pytest.mark.parametrize("narrowed", ["orm_only", "session"])
def test_a_narrowed_window_leaves_driver_sql_out(engine: Engine, narrowed: str) -> None:
    with Session(engine) as other, engine.connect() as connection:
        options = {"orm_only": True} if narrowed == "orm_only" else {"session": other}
        with record(**options) as spy:
            for n in (1, 2, 3):
                connection.exec_driver_sql("SELECT name FROM user WHERE id = ?", (n,)).all()
    assert spy.findings() == []


def test_objects_from_text_in_a_loop(session: Session) -> None:
    whole = select(User).from_statement(text("SELECT * FROM user WHERE id = :i"))
    with record() as spy:
        for user_id in (1, 2, 3):
            session.scalars(whole, {"i": user_id}).all()
    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
