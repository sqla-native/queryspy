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
