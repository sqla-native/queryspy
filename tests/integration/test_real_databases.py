"""queryspy against real database servers.

Everything else in this suite runs on SQLite, which is a reasonable default and
a bad place to stop. SQLite is in-process, uses ``?`` parameters, and has its
own driver; Postgres and MySQL differ in parameter style, in the DBAPI, and -
for async - in the driver's greenlet interaction. Detection, attribution and
timing all sit close enough to those layers that "it works on SQLite" is not
evidence that it works anywhere else.

These skip unless the matching environment variable is set, so a clone runs
green with no Docker. To run them::

    docker compose up -d --wait
    ./scripts/test-integration.sh
    docker compose down -v
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import (
    JSON,
    ForeignKey,
    String,
    Text,
    create_engine,
    delete,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncAttrs, AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from queryspy import QueryGrowthError, Recorder, assert_constant_queries, record


class Base(AsyncAttrs, DeclarativeBase):
    """Its own registry, so these tables never collide with the SQLite suite."""


class User(Base):
    __tablename__ = "queryspy_user"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    bio: Mapped[str] = mapped_column(String(200), deferred=True)
    addresses: Mapped[list[Address]] = relationship()
    notes: Mapped[list[Note]] = relationship()


class Address(Base):
    __tablename__ = "queryspy_address"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(50))
    user_id: Mapped[int] = mapped_column(ForeignKey("queryspy_user.id"))


class Note(Base):
    __tablename__ = "queryspy_note"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("queryspy_user.id"))


class Team(Base):
    __tablename__ = "queryspy_team"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))


class Article(Base):
    __tablename__ = "queryspy_article"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(50))
    body: Mapped[str] = mapped_column(Text)
    extra: Mapped[dict[str, Any]] = mapped_column(JSON)


BACKENDS = [
    pytest.param(
        ("postgresql", "QUERYSPY_POSTGRES_URL", "QUERYSPY_POSTGRES_ASYNC_URL"),
        id="postgresql",
    ),
    pytest.param(
        ("mysql", "QUERYSPY_MYSQL_URL", "QUERYSPY_MYSQL_ASYNC_URL"),
        id="mysql",
    ),
]


def _url(variable: str) -> str:
    value = os.environ.get(variable)
    if not value:
        pytest.skip(f"{variable} is not set")
    return value


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest) -> tuple[str, str, str]:
    name, sync_var, async_var = request.param
    return name, _url(sync_var), async_var


@pytest.fixture
def engine(backend: tuple[str, str, str]) -> Iterator[Engine]:
    engine = create_engine(backend[1])
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                User(name=f"u{n}", bio=f"bio{n}", addresses=[Address(email=f"{n}@x.com")])
                for n in range(3)
            ]
        )
        session.commit()
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


# ----------------------------------------------------------------- detection


def test_lazy_load_is_detected(session: Session) -> None:
    with record() as spy:
        for user in session.scalars(select(User)).all():
            list(user.addresses)

    findings = spy.findings()
    assert [(f.kind, f.label, f.count) for f in findings] == [("lazy_load", "User.addresses", 3)]
    assert spy.query_count == 4


def test_selectinload_stays_silent(session: Session) -> None:
    """The false-positive gate, on a real server.

    `is_relationship_load` is True here exactly as it is on SQLite; if the
    discriminator ever regressed to it, this is where a real backend would show
    the same cry-wolf failure.
    """
    with record() as spy:
        for user in session.scalars(select(User).options(selectinload(User.addresses))).all():
            list(user.addresses)

    assert spy.findings() == []
    assert spy.query_count == 2


def test_deferred_column_is_detected(session: Session) -> None:
    with record() as spy:
        for user in session.scalars(select(User)).all():
            assert user.bio

    assert [(f.kind, f.entity) for f in spy.findings()] == [("column_load", "User")]


def test_repeated_statement_is_detected(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.get(User, user_id)

    findings = spy.findings()
    assert [f.kind for f in findings] == ["repeated_statement"]
    assert findings[0].count == 3


def test_raw_text_is_counted_but_not_flagged(session: Session) -> None:
    with record() as spy:
        session.execute(text("SELECT 1"))

    assert spy.query_count == 1
    assert spy.findings() == []


# --------------------------------------------------------------- attribution


def test_attribution_reaches_this_file(session: Session) -> None:
    with record() as spy:
        for user in session.scalars(select(User)).all():
            list(user.addresses)

    frame = spy.findings()[0].frame
    assert frame is not None
    assert frame.filename.endswith("test_real_databases.py")
    assert frame.function == "test_attribution_reaches_this_file"


# -------------------------------------------------------------------- timing


def test_timing_is_measured(session: Session) -> None:
    """Real network round trips, unlike in-process SQLite."""
    with record() as spy:
        for user in session.scalars(select(User)).all():
            list(user.addresses)

    assert spy.db_duration_ms > 0
    assert spy.slowest is not None
    assert spy.slowest.duration_ms > 0


# ------------------------------------------------------------- grouping keys


def test_the_grouping_key_is_dialect_independent(session: Session) -> None:
    """What queryspy stores is the *default* compilation, not the backend's.

    `before_cursor_execute` sees backend-specific SQL - `%(id_1)s` on psycopg,
    `%s` on MySQL, `?` on SQLite - but the record keeps `str(statement)`, which
    always renders named `:param` placeholders. That is what keeps a finding's
    identity, and therefore a baseline entry, stable across backends.
    """
    with record() as spy:
        session.get(User, 1)

    stored = spy.orm_records[0].sql
    assert ":pk_1" in stored or ":param_1" in stored
    # Backend placeholder styles must not leak into the grouping key.
    assert "%(" not in stored
    assert "%s" not in stored
    assert "?" not in stored


# --------------------------------------------------------------------- async


@pytest.mark.asyncio
async def test_async_lazy_load_and_attribution(backend: tuple[str, str, str]) -> None:
    """A different async driver from aiosqlite, with its own greenlet path."""
    _name, sync_url, async_var = backend
    async_url = _url(async_var)

    sync_engine = create_engine(sync_url)
    Base.metadata.drop_all(sync_engine)
    Base.metadata.create_all(sync_engine)
    with Session(sync_engine) as session:
        session.add_all(
            [User(name=f"u{n}", bio="b", addresses=[Address(email="a@x.com")]) for n in range(3)]
        )
        session.commit()

    engine = create_async_engine(async_url)
    try:
        async with AsyncSession(engine) as session:
            with record() as spy:
                users = (await session.scalars(select(User))).all()
                for user in users:
                    await user.awaitable_attrs.addresses

        findings = spy.findings()
        assert [(f.kind, f.label, f.count) for f in findings] == [
            ("lazy_load", "User.addresses", 3)
        ]
        # The greenlet-parent hop has to work on this driver too.
        frame = findings[0].frame
        assert frame is not None
        assert frame.function == "test_async_lazy_load_and_attribution"
    finally:
        await engine.dispose()
        Base.metadata.drop_all(sync_engine)
        sync_engine.dispose()


# ------------------------------------------------- Connection and text() (0.7)


def test_core_loop_on_a_connection_is_detected(engine: Engine) -> None:
    table = User.__table__
    with engine.connect() as conn, record() as spy:
        for user_id in (1, 2, 3):
            conn.execute(select(table).where(table.c.id == user_id)).all()

    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("repeated_statement", 3)
    assert finding.frame is not None
    assert finding.frame.function == "test_core_loop_on_a_connection_is_detected"


def test_literal_text_loop_through_a_session_is_detected(session: Session) -> None:
    with record() as spy:
        for user_id in (1, 2, 3):
            session.execute(text(f"SELECT name FROM queryspy_user WHERE id = {user_id}")).all()
    assert [(f.kind, f.count) for f in spy.findings()] == [("repeated_statement", 3)]


def test_dialect_statements_are_not_the_application(engine: Engine) -> None:
    """Postgres and MySQL check table existence and reflect with Core statements
    of their own; none of them may become a record."""
    from sqlalchemy import inspect

    with record() as spy:
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        inspector = inspect(engine)
        for table in ("queryspy_user", "queryspy_address"):
            inspector.get_columns(table)
            inspector.get_foreign_keys(table)
            inspector.get_indexes(table)
    assert spy.core_records == []
    assert spy.findings() == []


def test_a_fresh_engine_connecting_is_not_the_application(backend: tuple[str, str, str]) -> None:
    """First-connect initialization runs dialect queries; two engines in one
    window must not look like a repeated statement."""
    with record() as spy:
        for _ in range(2):
            engine = create_engine(backend[1])
            with engine.connect():
                pass
            engine.dispose()
    assert spy.core_records == []
    assert spy.findings() == []


@pytest.mark.asyncio
async def test_async_core_loop_is_detected(backend: tuple[str, str, str]) -> None:
    _name, sync_url, async_var = backend
    sync_engine = create_engine(sync_url)
    Base.metadata.drop_all(sync_engine)
    Base.metadata.create_all(sync_engine)
    engine = create_async_engine(_url(async_var))
    table = User.__table__
    try:
        async with engine.connect() as conn:
            with record() as spy:
                for user_id in (1, 2, 3):
                    await conn.execute(select(table).where(table.c.id == user_id))
        [finding] = spy.findings()
        assert (finding.kind, finding.count) == ("repeated_statement", 3)
        assert finding.frame is not None
        assert finding.frame.function == "test_async_core_loop_is_detected"
    finally:
        await engine.dispose()
        Base.metadata.drop_all(sync_engine)
        sync_engine.dispose()


# ------------------------------------------------------ probes and orm_only (0.8)

_PROBES = {
    "postgresql": ["SELECT 1", "SELECT now()", "SELECT 'x'::text", "SELECT pg_backend_pid()"],
    "mysql": ["SELECT 1", "SELECT 1 FROM DUAL", "SELECT NOW()", "SELECT CONNECTION_ID()"],
}


def test_a_repeated_probe_is_not_a_repeat(backend: tuple[str, str, str], engine: Engine) -> None:
    """Each dialect's own pings, clocks and session checks."""
    from sqlalchemy import func

    with engine.connect() as conn, record() as spy:
        for _ in range(3):
            for sql in _PROBES[backend[0]]:
                conn.execute(text(sql)).all()
            conn.execute(select(func.now())).all()
            conn.execute(select(1)).all()
    assert spy.findings() == []


def test_a_function_called_once_per_item_is_a_repeat(engine: Engine) -> None:
    from sqlalchemy import func

    with engine.connect() as conn, record() as spy:
        for value in (-1, -2, -3):
            conn.execute(select(func.abs(value))).all()
    assert [(f.kind, f.count) for f in spy.findings()] == [("repeated_statement", 3)]


def test_orm_only_reports_orm_loops_and_nothing_else(engine: Engine, session: Session) -> None:
    table = User.__table__
    with engine.connect() as conn, record(orm_only=True) as spy:
        for user_id in (1, 2, 3):
            conn.execute(select(table).where(table.c.id == user_id)).all()
            session.execute(text(f"SELECT name FROM queryspy_user WHERE id = {user_id}")).all()
            session.get(User, user_id)
    assert [(f.kind, f.count) for f in spy.findings()] == [("repeated_statement", 3)]
    assert spy.core_records == []


def test_the_server_agrees_that_the_transaction_was_idle(engine: Engine) -> None:
    """``call_in_transaction`` is a claim about the server, so ask the server.

    The outside world answers from another connection: what Postgres and MySQL
    report about the caller at that moment is what the finding says.
    """
    postgres = engine.dialect.name == "postgresql"
    own_id = "SELECT pg_backend_pid()" if postgres else "SELECT connection_id()"
    # One row per connection that has a transaction open and is running nothing.
    idle = (
        "SELECT pid FROM pg_stat_activity WHERE state = 'idle in transaction'"
        if postgres
        else "SELECT trx_mysql_thread_id FROM information_schema.innodb_trx WHERE trx_query IS NULL"
    )
    seen: list[set[int]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        time.sleep(0.2)  # InnoDB refreshes that table at most every 0.1 seconds
        with monitor.connect() as connection:
            seen.append(set(connection.scalars(text(idle))))
        return httpx.Response(200)

    # InnoDB shows a transaction to an account that may see the process list.
    url = engine.url if postgres else engine.url.set(username="root")
    monitor = create_engine(url, isolation_level="AUTOCOMMIT")
    client = httpx.Client(transport=httpx.MockTransport(answer))
    with record(external_calls=True) as recorder, Session(engine) as session:
        caller = session.scalar(text(own_id))
        session.add(User(name="held", bio=""))
        session.flush()
        client.post("https://api.example.com/before-commit")
        session.commit()
        client.post("https://api.example.com/after-commit")
    monitor.dispose()

    assert [caller in ids for ids in seen] == [True, False]
    calls = [f for f in recorder.findings() if f.kind == "call_in_transaction"]
    assert [(f.label, f.count) for f in calls] == [("POST api.example.com", 1)]


@pytest.mark.asyncio
async def test_a_call_in_an_async_transaction(
    backend: tuple[str, str, str], engine: Engine
) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    async with (
        httpx.AsyncClient(transport=transport) as client,
        AsyncSession(async_engine) as session,
    ):
        with record(external_calls=True) as recorder:
            (await session.scalars(select(User))).all()
            await client.get("https://api.example.com/")
            await session.commit()
            await client.get("https://api.example.com/")
    await async_engine.dispose()
    assert [(f.kind, f.count) for f in recorder.findings()] == [("call_in_transaction", 1)]


# ------------------------------------------- pages, writes and joined collections


def _found(recorder: Recorder) -> list[tuple[str, str, int]]:
    return [(f.kind, f.label, f.count) for f in recorder.findings()]


def test_pages_and_refreshes_stay_silent(session: Session) -> None:
    session.add_all(User(name=f"p{n}", bio="") for n in range(40))
    session.commit()
    with record() as recorder:
        last = 0
        while page := session.scalars(
            select(User).where(User.id > last).order_by(User.id).limit(10)
        ).all():
            last = page[-1].id
        for offset in (0, 10, 20, 30):
            session.scalars(select(User.id).order_by(User.id).limit(10).offset(offset)).all()
        for name in ("a", "b", "c"):
            user = User(name=name, bio="")
            session.add(user)
            session.flush()
            session.refresh(user)
        oldest = select(Address.id).order_by(Address.id).limit(1).subquery()
        for _ in range(3):
            session.execute(delete(Address).where(Address.id.in_(select(oldest.c.id))))
    assert _found(recorder) == []


def test_writes_one_row_at_a_time(session: Session) -> None:
    owner = session.scalars(select(User.id)).first()
    with record(write_loops=True) as recorder:
        for _ in range(3):
            session.add(Note(user_id=owner))
            session.flush()
    assert _found(recorder) == [("write_loop", "INSERT queryspy_note", 3)]

    with record(write_loops=True) as recorder:
        for user in session.scalars(select(User)).all():
            session.connection().exec_driver_sql(
                "UPDATE queryspy_user SET name = 'x' WHERE id = %s", (user.id,)
            )
        session.execute(update(User).values(name="y"))
    assert _found(recorder) == [("write_loop", "UPDATE queryspy_user", 3)]


def test_text_is_told_apart_by_what_it_does(session: Session) -> None:
    write = "WITH c AS (SELECT 1 AS n) UPDATE queryspy_user SET name = 'x' WHERE id = :id"
    with record(write_loops=True) as recorder:
        for number in (-4, 5):
            session.execute(text(write), {"id": number})
            session.execute(text(f"SELECT name FROM queryspy_user WHERE id = {number}"))
        for start in (1, 51, 101):
            keys = range(start, start + 50)
            session.scalars(select(Note.id).where(or_(Note.id.in_(keys), Note.user_id.in_(keys))))
    assert sorted(_found(recorder)) == [
        ("repeated_statement", "SELECT name FROM queryspy_user WHERE id = ?", 2),
        ("write_loop", "write", 2),
    ]


def test_a_read_behind_a_comment(backend: tuple[str, str, str], engine: Engine) -> None:
    tags = ["/* it's from a job */ ", "-- name: get_user\n"]
    if backend[0] == "mysql":
        tags.append("# name: get_user\n")
    for tag in tags:
        lookup = text(f"{tag}SELECT name FROM queryspy_user WHERE id = :id")
        with engine.connect() as connection, record() as spy:
            for number in (1, 2, 3):
                connection.execute(lookup, {"id": number}).all()
        assert [finding.count for finding in spy.findings()] == [3]


TYPED_PAGE = text(
    "SELECT id FROM queryspy_user WHERE id > CAST(:last AS decimal(10, 0)) ORDER BY id LIMIT 10"
)
PAGE_BY_ROW = text(
    "SELECT name, id FROM queryspy_user WHERE (name, id) > (:name, :id) ORDER BY name, id LIMIT 10"
)


def test_pages_of_text_stay_silent(session: Session) -> None:
    session.add_all(User(name=f"p{n // 15}", bio="") for n in range(40))
    session.commit()
    with record() as recorder:
        last, position, pages = 0, ("", 0), 0
        while page := session.scalars(TYPED_PAGE, {"last": last}).all():
            last, pages = page[-1], pages + 1
        while rows := session.execute(PAGE_BY_ROW, {"name": position[0], "id": position[1]}).all():
            position, pages = (rows[-1].name, rows[-1].id), pages + 1
    assert pages == 10
    assert _found(recorder) == []
    with record() as recorder:
        for name in ("p0", "p1", "p2"):
            session.execute(PAGE_BY_ROW, {"name": name, "id": 0}).all()
    assert [finding.count for finding in recorder.findings()] == [3]


@pytest.mark.asyncio
async def test_pages_of_text_by_an_async_driver(
    backend: tuple[str, str, str], engine: Engine
) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    async with AsyncSession(async_engine) as session:
        session.add_all(User(name=f"p{n}", bio="") for n in range(40))
        await session.commit()
        with record() as recorder:
            last, pages = 0, 0
            while page := (await session.scalars(TYPED_PAGE, {"last": last})).all():
                last, pages = page[-1], pages + 1
    await async_engine.dispose()
    assert pages == 5
    assert _found(recorder) == []


@pytest.mark.parametrize("backend", BACKENDS[:1], indirect=True)
def test_rows_moved_in_steps_stay_silent(session: Session) -> None:
    """Only PostgreSQL has a CTE that writes."""
    session.execute(delete(Address))
    session.add_all(User(name=f"p{n}", bio="") for n in range(6))
    session.flush()
    move = text(
        "WITH old AS (DELETE FROM queryspy_user WHERE id IN "
        "(SELECT id FROM queryspy_user LIMIT 2) RETURNING *) "
        "INSERT INTO queryspy_team SELECT id, name FROM old"
    )
    with record(write_loops=True) as recorder:
        steps = 0
        while session.connection().execute(move).rowcount:
            steps += 1
    assert steps == 5
    assert _found(recorder) == []


def test_a_savepoint_per_row_stays_silent(session: Session) -> None:
    taken = session.scalars(select(User.id)).first()
    with record(write_loops=True) as recorder:
        for user_id in (taken, 1001, 1002):
            try:
                with session.begin_nested():
                    session.add(User(id=user_id, name="x", bio=""))
            except IntegrityError:
                continue
    assert _found(recorder) == []


def test_two_collections_in_one_query(session: Session) -> None:
    both = joinedload(User.addresses), joinedload(User.notes)
    with record(cartesian_loads=True) as recorder:
        session.scalars(select(User).options(*both)).unique().all()
        session.scalars(select(User).options(both[0], selectinload(User.notes))).unique().all()
    assert _found(recorder) == [("cartesian_load", "User.addresses + User.notes", 1)]


@pytest.mark.asyncio
async def test_async_drivers_report_the_same(backend: tuple[str, str, str], engine: Engine) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    both = joinedload(User.addresses), joinedload(User.notes)
    async with AsyncSession(async_engine) as session:
        with record(write_loops=True, cartesian_loads=True) as recorder:
            (await session.scalars(select(User).options(*both))).unique().all()
            for name in ("a", "b"):
                session.add(User(name=name, bio=""))
                await session.flush()
            await session.rollback()
    await async_engine.dispose()
    assert _found(recorder) == [
        ("write_loop", "INSERT queryspy_user", 2),
        ("cartesian_load", "User.addresses + User.notes", 1),
    ]


class Shipment(Base):
    __tablename__ = "queryspy_shipment"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("queryspy_user.id"))
    carrier: Mapped[str] = mapped_column(String(50))
    tracking: Mapped[str] = mapped_column(String(50))


def _missing(recorder: Recorder) -> list[str]:
    return [f.label for f in recorder.findings() if f.kind == "missing_index"]


def test_a_lookup_without_an_index(engine: Engine) -> None:
    with record(kinds="missing_index") as recorder, Session(engine) as session:
        session.scalars(select(Shipment).where(Shipment.carrier == "a")).all()
        session.scalars(select(Shipment).where(Shipment.id == 1)).all()
    assert _missing(recorder) == ["queryspy_shipment.carrier"]
    assert recorder.query_count == 2


def test_whether_a_foreign_key_has_an_index_is_up_to_the_database(engine: Engine) -> None:
    """MySQL creates one for every foreign key and PostgreSQL for none."""
    with record(kinds="missing_index") as recorder, Session(engine) as session:
        session.scalars(select(Shipment).where(Shipment.user_id == 1)).all()
    created = engine.dialect.name == "mysql"
    assert _missing(recorder) == ([] if created else ["queryspy_shipment.user_id"])


def test_an_index_that_only_a_migration_created(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("CREATE INDEX by_hand ON queryspy_shipment (tracking)"))
    with record(kinds="missing_index") as recorder, Session(engine) as session:
        session.scalars(select(Shipment).where(Shipment.tracking == "a")).all()
    assert _missing(recorder) == []


def test_looking_for_an_index_leaves_the_transaction_usable(engine: Engine) -> None:
    """The question goes out on the connection the application is using."""
    with record(kinds="missing_index") as recorder, Session(engine) as session:
        session.add(User(name="kept", bio=""))
        session.flush()
        session.scalars(select(Shipment).where(Shipment.carrier == "a")).all()
        session.commit()
        assert session.scalar(select(User.id).where(User.name == "kept"))
    assert _missing(recorder)[0] == "queryspy_shipment.carrier"


@pytest.mark.asyncio
async def test_a_lookup_without_an_index_through_an_async_driver(
    engine: Engine, backend: tuple[str, str, str]
) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    with record(kinds="missing_index,blocking_query") as recorder:
        async with AsyncSession(async_engine) as session:
            await session.scalars(select(Shipment).where(Shipment.carrier == "a"))
    await async_engine.dispose()
    assert [f.label for f in recorder.findings()] == ["queryspy_shipment.carrier"]
    assert recorder.query_count == 1


@pytest.mark.asyncio
async def test_a_blocking_query_against_a_server(engine: Engine) -> None:
    async def dashboard() -> None:
        with Session(engine) as session:
            session.scalars(select(User)).all()

    with record(kinds="blocking_query") as recorder:
        await dashboard()
    assert [f.label for f in recorder.findings()] == ["dashboard"]


@pytest.mark.parametrize("loader", [selectinload, joinedload])
@pytest.mark.parametrize("read", [True, False])
def test_an_eager_load_that_is_read_or_not(session: Session, loader: Any, read: bool) -> None:
    with record(kinds="unused_eager_load") as recorder:
        users = session.scalars(select(User).options(loader(User.addresses))).unique().all()
        assert users
        if read:
            assert any(user.addresses for user in users)
    unread = [finding.label for finding in recorder.findings()]
    assert unread == ([] if read else ["User.addresses"])


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [True, False])
async def test_an_eager_load_through_an_async_driver(
    session: Session, backend: tuple[str, str, str], read: bool
) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    with record(kinds="unused_eager_load") as recorder:
        async with AsyncSession(async_engine) as own:
            users = await own.scalars(select(User).options(selectinload(User.addresses)))
            if read:
                assert any(user.addresses for user in users)
            else:
                assert users.all()
    await async_engine.dispose()
    unread = [finding.label for finding in recorder.findings()]
    assert unread == ([] if read else ["User.addresses"])


def _articles() -> list[Article]:
    return [Article(title=f"a{n}", body="long " * 100, extra={"n": n}) for n in range(3)]


@pytest.mark.parametrize("read", [True, False])
def test_large_columns_that_are_read_or_not(session: Session, read: bool) -> None:
    session.add_all(_articles())
    session.commit()
    with record(kinds="unused_column") as recorder:
        for article in session.scalars(select(Article)):
            assert article.title
            assert not read or (article.body and "n" in article.extra)
    unread = {finding.label for finding in recorder.findings()}
    assert unread == (set() if read else {"Article.body", "Article.extra"})


@pytest.mark.asyncio
async def test_large_columns_through_an_async_driver(
    session: Session, backend: tuple[str, str, str]
) -> None:
    session.add_all(_articles())
    session.commit()
    async_engine = create_async_engine(_url(backend[2]))
    with record(kinds="unused_column") as recorder:
        async with AsyncSession(async_engine) as own:
            assert [article.body for article in await own.scalars(select(Article))]
    await async_engine.dispose()
    assert [finding.label for finding in recorder.findings()] == ["Article.extra"]


# --------------------------------------------------------------------- more data, more queries


def _more_users(session: Session, count: int) -> None:
    session.add_all(
        User(name=f"more{number}", bio="", addresses=[Address(email="x")])
        for number in range(count)
    )
    session.commit()
    session.expunge_all()


def _names_by_key(session: Session) -> list[str]:
    keys = session.scalars(select(User.id)).all()
    return list(session.scalars(select(User.name).where(User.id.in_(keys))))


def _in_one_go(session: Session) -> None:
    session.scalars(select(User).options(selectinload(User.addresses))).all()
    _names_by_key(session)
    session.add_all(Address(email="y", user_id=key) for key in session.scalars(select(User.id)))
    session.flush()
    session.rollback()


def test_a_growing_list_of_values_is_the_same_query(session: Session) -> None:
    """Every driver writes a list, and the rows of an ``INSERT``, in a way of its own."""
    with assert_constant_queries() as measured:
        for _ in range(3):
            with measured() as spy:
                _in_one_go(session)
            assert spy.query_count >= 5
            _more_users(session, 3)


def _one_by_one(session: Session) -> None:
    for user in session.scalars(select(User)).all():
        list(user.addresses)


def test_a_growing_number_of_queries_is_reported(session: Session) -> None:
    with (
        pytest.raises(QueryGrowthError, match=r"selectinload\(User\.addresses\)"),
        assert_constant_queries() as measured,
    ):
        for _ in range(2):
            with measured():
                _one_by_one(session)
            _more_users(session, 3)


@pytest.mark.asyncio
async def test_async_drivers_tell_growth_too(backend: tuple[str, str, str], engine: Engine) -> None:
    async_engine = create_async_engine(_url(backend[2]))
    try:
        async with AsyncSession(async_engine) as session:
            with assert_constant_queries() as measured:
                for _ in range(2):
                    with measured():
                        await session.run_sync(_in_one_go)
                    await session.run_sync(_more_users, 3)
            with (
                pytest.raises(QueryGrowthError, match="queries grew with the data"),
                assert_constant_queries() as measured,
            ):
                for _ in range(2):
                    with measured():
                        await session.run_sync(_one_by_one)
                    await session.run_sync(_more_users, 3)
    finally:
        await async_engine.dispose()


def test_pages_written_as_text(engine: Engine) -> None:
    page = text("SELECT id FROM queryspy_user ORDER BY id LIMIT 2 OFFSET :start")
    lookup = text("SELECT name FROM queryspy_user WHERE id = :id")
    with engine.connect() as connection:
        with record() as recorder:
            for start in (0, 2, 4):
                connection.execute(page, {"start": start}).all()
        assert _found(recorder) == []
        with record() as recorder:
            for number in (1, 2, 3):
                connection.execute(lookup, {"id": number}).all()
        assert [kind for kind, _, _ in _found(recorder)] == ["repeated_statement"]


# --------------------------------------------------------------------- the same lines everywhere

LINES = [
    "SELECT ... FROM queryspy_user WHERE queryspy_user.name = ? ORDER BY queryspy_user.id",
    "SELECT ... FROM queryspy_address WHERE queryspy_address.user_id IN (?)",
    "SELECT ... FROM queryspy_user WHERE queryspy_user.id > ? LIMIT ?",
    "UPDATE queryspy_user SET name=? WHERE queryspy_user.id = ?",
    "SAVEPOINT",
    "DELETE FROM queryspy_address WHERE queryspy_address.user_id IN (?)",
    "RELEASE SAVEPOINT",
]


def _a_bit_of_everything(session: Session) -> None:
    query = select(User).where(User.name == "u1").order_by(User.id)
    session.scalars(query.options(selectinload(User.addresses))).all()
    session.scalars(select(User).where(User.id > 0).limit(2)).all()
    options = {"synchronize_session": False}
    session.execute(update(User).where(User.id == 1).values(name="x"), execution_options=options)
    with session.begin_nested():
        rows = delete(Address).where(Address.user_id.in_([1, 2, 3]))
        session.execute(rows, execution_options=options)


@pytest.mark.asyncio
async def test_a_snapshot_is_the_same_on_every_driver(
    backend: tuple[str, str, str], engine: Engine
) -> None:
    with record(keep_statements=True) as spy, Session(engine) as session:
        _a_bit_of_everything(session)
    assert spy.snapshot() == LINES
    async_engine = create_async_engine(_url(backend[2]))
    try:
        async with AsyncSession(async_engine) as asynchronous:
            with record(keep_statements=True) as spy:
                await asynchronous.run_sync(_a_bit_of_everything)
    finally:
        await async_engine.dispose()
    assert spy.snapshot() == LINES
