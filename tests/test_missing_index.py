"""Lookups by columns that no index starts with."""

from __future__ import annotations

import enum
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import (
    Column,
    Engine,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    func,
    lambda_stmt,
    literal,
    or_,
    select,
    text,
    union,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
    with_loader_criteria,
)
from sqlalchemy.pool import StaticPool

from queryspy import Finding, Recorder, _indexes, ignore, record

from .test_plugin import make_shop


class Base(DeclarativeBase):
    pass


class State(enum.Enum):
    NEW = "new"
    PAID = "paid"


class Customer(Base):
    __tablename__ = "customer"
    __table_args__ = (UniqueConstraint("code", "region"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(50), default="")
    login: Mapped[str] = mapped_column(String(50), default="", index=True)
    code: Mapped[int] = mapped_column(default=0)
    region: Mapped[int] = mapped_column(default=0)
    active: Mapped[bool] = mapped_column(default=True)
    orders: Mapped[list[Order]] = relationship(back_populates="customer")


class Order(Base):
    __tablename__ = "order"
    __table_args__ = (Index("ix_order_placed", "placed", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.id"))
    number: Mapped[int] = mapped_column(default=0)
    placed: Mapped[int] = mapped_column(default=0)
    state: Mapped[State] = mapped_column(default=State.NEW)
    note: Mapped[str] = mapped_column(String(50), default="")
    customer: Mapped[Customer] = relationship(back_populates="orders")


class Payment(Base):
    __tablename__ = "payment"
    __mapper_args__ = {"polymorphic_on": "method"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(primary_key=True)
    method: Mapped[str] = mapped_column(String(50))
    place: Mapped[str] = mapped_column(String(50), default="")


class Cash(Payment):
    __mapper_args__ = {"polymorphic_identity": "cash"}  # noqa: RUF012


class Tag(Base):
    __tablename__ = "tag"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    color: Mapped[str] = mapped_column(String(50))


class Job(Base):
    __tablename__ = "job"

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(50))
    retry_priority: Mapped[int] = mapped_column()
    kind_of_work: Mapped[str] = mapped_column(String(50))
    owner: Mapped[str] = mapped_column(String(50))
    Type: Mapped[str] = mapped_column(String(50))
    prototype: Mapped[str] = mapped_column(String(50))


class Seat(Base):
    __tablename__ = "seat"

    row: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.exec_driver_sql("CREATE INDEX ix_tag_name ON tag (lower(name))")
    with Session(engine) as session:
        session.add(Customer(email="a", orders=[Order(number=n) for n in range(2)]))
        session.commit()
    yield engine
    engine.dispose()


@pytest.fixture
def bare() -> Iterator[Engine]:
    """A database with no table in it."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    yield engine
    engine.dispose()


def _missing(spy: Recorder) -> list[str]:
    return [finding.label for finding in spy.findings() if finding.kind == "missing_index"]


def _run(engine: Engine, statement: Any) -> list[str]:
    with record(kinds="missing_index") as spy, Session(engine) as session:
        result = session.execute(statement)
        if getattr(result, "returns_rows", True):
            result.unique().all()
    return _missing(spy)


Other = aliased(Order)
orders = Order.__table__
derived = select(Order.number.label("n")).subquery()


@pytest.mark.parametrize(
    ("statement", "label"),
    [
        (select(Customer).where(Customer.email == "a"), "customer.email"),
        (select(Customer).where(literal("a") == Customer.email), "customer.email"),
        (select(Customer).where(Customer.email.in_(["a", "b"])), "customer.email"),
        (select(Customer).where(Customer.email == "a").limit(1), "customer.email"),
        (select(Customer).where(Customer.email == "a").order_by(Customer.id), "customer.email"),
        (select(Customer).where(Customer.region == 1), "customer.region"),
        (select(Order).where(Order.number == 1), "order.number"),
        (
            select(Order).where(Order.number == 1, Order.customer_id == 1),
            "order.number + order.customer_id",
        ),
        (select(Order).where(Order.number == 1, Order.number == 2), "order.number"),
        (select(Customer).where(Customer.email == "a", Customer.active), "customer.email"),
        (select(Customer).where((Customer.email == "a") & (Customer.region > 1)), "customer.email"),
        (select(Other).where(Other.number == 1), "order.number"),
        (select(orders).where(orders.c.number == 1), "order.number"),
        (select(orders.alias("x").alias("y").c.number), None),
        (
            select(Order).join(Order.customer).where(Customer.email == "a"),
            "customer.email",
        ),
        (
            select(Order).where(Order.customer_id == Customer.id, Customer.email == "a"),
            "customer.email",
        ),
        (
            select(Order).options(with_loader_criteria(Order, Order.number == 1)),
            "order.number",
        ),
        (select(Cash).where(Cash.place == "here"), "payment.place"),
        (select(Job).where(Job.status == "new"), None),
        (select(Job).where(Job.status.in_(["new", "old"])), None),
        (select(Job).where(Job.retry_priority == 1), None),
        (select(Job).where(Job.Type == "a"), None),
        (select(Job).where(Job.kind_of_work == "a"), "job.kind_of_work"),
        (select(Job).where(Job.prototype == "a"), "job.prototype"),
        (select(Job).where(Job.status == "new", Job.owner == "me"), "job.owner"),
        (update(Order).where(Order.number == 1).values(note="x"), "order.number"),
        (delete(Order).where(Order.number == 1), "order.number"),
        (
            select(Customer)
            .options(joinedload(Customer.orders))
            .where(Customer.email == "a")
            .limit(1),
            "customer.email",
        ),
    ],
)
def test_a_lookup_without_an_index(engine: Engine, statement: Any, label: str | None) -> None:
    assert _run(engine, statement) == ([] if label is None else [label])


@pytest.mark.parametrize(
    "statement",
    [
        select(Customer),
        select(Customer).where(Customer.id == 1),
        select(Customer).where(Customer.login == "a"),
        select(Customer).where(Customer.code == 1),
        select(Order).where(Order.placed == 1),
        # Another filter has the index.
        select(Customer).where(Customer.email == "a", Customer.login == "a"),
        select(Customer).where(Customer.email == "a", Customer.id > 5),
        select(Customer).where(Customer.email == "a", Customer.id.between(1, 5)),
        select(Order).join(Order.customer).where(Order.number == 1, Customer.id == 1),
        select(Order).where(Order.number == 1, or_(Order.id == 1, Order.id == 2)),
        select(Customer).where(Customer.email == "a", Customer.id.in_(select(Order.customer_id))),
        # Or the rows come in the order of one, and it stops early.
        select(Order).where(Order.number == 1).order_by(Order.placed).limit(5),
        select(Order).where(Order.number == 1).order_by(Order.id.desc()).limit(5),
        # Not a lookup by a value.
        select(Customer).where(Customer.region > 1),
        select(Customer).where(Customer.email.like("a%")),
        select(Customer).where(Customer.email.is_(None)),
        select(Customer).where(Customer.email != "a"),
        select(Customer).where(Customer.email == Customer.login),
        select(Customer).where(or_(Customer.email == "a", Customer.region == 1)),
        select(Customer).where(func.lower(Customer.email) == "a"),
        select(Customer).where(Customer.region.in_(select(Order.number))),
        select(derived).where(derived.c.n == 1),
        # Too few values for an index to help.
        select(Customer).where(Customer.active == True),  # noqa: E712
        select(Order).where(Order.state == State.NEW),
        # SQLAlchemy asks for the class of its own accord.
        select(Cash),
        select(Cash.place),
        select(aliased(Cash)),
        # What it means is not known here.
        text("SELECT * FROM customer WHERE email = 'a'"),
        union(select(Order.id).where(Order.number == 1), select(Order.id)),
        # The database knows an index on an expression the mapping does not.
        select(Tag).where(Tag.color == "red"),
    ],
)
def test_a_statement_to_leave_alone(engine: Engine, statement: Any) -> None:
    assert _run(engine, statement) == []


def _lambda(engine: Engine) -> Any:
    number = 1
    return lambda_stmt(lambda: select(Order).where(Order.number == number))


def test_a_lambda_statement(engine: Engine) -> None:
    assert _run(engine, _lambda(engine)) == ["order.number"]


def _lazily(session: Session) -> None:
    for customer in session.scalars(select(Customer)):
        assert customer.orders


def _with_selectin(session: Session) -> None:
    session.scalars(select(Customer).options(selectinload(Customer.orders))).all()


@pytest.mark.parametrize("load", [_lazily, _with_selectin])
def test_a_relationship_over_a_bare_foreign_key(
    engine: Engine, load: Callable[[Session], None]
) -> None:
    """``ForeignKey`` creates no index, and most databases do not either."""
    with record(kinds="missing_index") as spy, Session(engine) as session:
        load(session)
    assert _missing(spy) == ["order.customer_id"]


def test_a_key_of_several_columns_starts_with_its_first(engine: Engine) -> None:
    assert _run(engine, select(Seat).where(Seat.row == 1)) == []
    assert _run(engine, select(Seat).where(Seat.number == 1)) == ["seat.number"]


def test_an_index_only_the_database_has(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX by_hand ON customer (email, region)")
        connection.exec_driver_sql('CREATE UNIQUE INDEX another ON "order" (number)')
    assert _run(engine, select(Customer).where(Customer.email == "a")) == []
    assert _run(engine, select(Customer).where(Customer.region == 1)) == ["customer.region"]
    assert _run(engine, select(Order).where(Order.number == 1)) == []


def test_a_constraint_only_the_database_has(bare: Engine) -> None:
    with bare.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE tag (id INT, name, color, UNIQUE (color, id))")
    assert _run(bare, select(Tag).where(Tag.color == "red")) == []
    with bare.begin() as connection:
        connection.exec_driver_sql("DROP TABLE tag")
        connection.exec_driver_sql("CREATE TABLE tag (id INT, name, color PRIMARY KEY)")
    _indexes._in_database.clear()
    assert _run(bare, select(Tag).where(Tag.color == "red")) == []


def test_a_view_is_left_alone(bare: Engine) -> None:
    with bare.begin() as connection:
        connection.exec_driver_sql("CREATE VIEW tag AS SELECT 1 AS id, 'a' AS name, 'b' AS color")
    assert _run(bare, select(Tag).where(Tag.color == "red")) == []


def test_a_database_that_will_not_say(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise OperationalError("PRAGMA", {}, Exception("not allowed"))

    monkeypatch.setattr(engine.dialect, "get_table_names", refuse)
    assert _run(engine, select(Customer).where(Customer.email == "a")) == []


def test_an_index_on_an_expression(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """PostgreSQL describes it with no column where the expression stands."""

    def described(*args: object, **kwargs: object) -> list[dict[str, object]]:
        return [{"name": "by_hand", "column_names": [None], "unique": False}]

    monkeypatch.setattr(engine.dialect, "get_indexes", described)
    assert _run(engine, select(Customer).where(Customer.email == "a")) == []


def test_the_database_is_asked_once_and_out_of_sight(engine: Engine) -> None:
    sent: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: sent.append(args[2]))
    with (
        record(kinds="missing_index", keep_statements=True) as spy,
        record() as beside,
        Session(engine) as session,
    ):
        for email in ("a", "b"):
            session.scalars(select(Customer).where(Customer.email == email)).all()
        asked = len(sent)
        session.scalars(select(Customer).where(Customer.region == 1)).all()
    assert asked > 2
    assert len(sent) == asked + 1
    assert spy.query_count == beside.query_count == len(spy.statements) == 3
    assert spy.slowest is not None
    assert "sqlite_master" not in spy.slowest.sql
    assert not any("PRAGMA" in statement.sql for statement in spy.statements)


def test_a_translated_schema(bare: Engine) -> None:
    with bare.begin() as connection:
        connection.exec_driver_sql("ATTACH ':memory:' AS tenant")
    tenant = bare.execution_options(schema_translate_map={None: "tenant"})
    Base.metadata.create_all(tenant)
    assert _run(tenant, select(Customer).where(Customer.email == "a")) == ["customer.email"]
    with bare.begin() as connection:
        connection.exec_driver_sql("CREATE INDEX tenant.by_hand ON customer (email)")
    _indexes._in_database.clear()
    assert _run(tenant, select(Customer).where(Customer.email == "a")) == []


def test_a_schema_that_is_not_translated(bare: Engine) -> None:
    with bare.begin() as connection:
        connection.exec_driver_sql("ATTACH ':memory:' AS shared")
        connection.exec_driver_sql("CREATE TABLE shared.rate (id INT, code INT)")
        connection.exec_driver_sql("CREATE INDEX shared.by_hand ON rate (code)")
        connection.exec_driver_sql("CREATE TABLE rate (id INT, code INT)")
    in_shared = Table(
        "rate", MetaData(), Column("id", Integer), Column("code", Integer), schema="shared"
    )
    in_main = Table("rate", MetaData(), Column("code", Integer))
    for_main = bare.execution_options(schema_translate_map={None: "tenant"})
    for_another = bare.execution_options(schema_translate_map={"other": "tenant"})
    assert _run(for_main, select(in_shared).where(in_shared.c.code == 1)) == []
    assert _run(for_main, select(in_shared).where(in_shared.c.id == 1)) == ["rate.id"]
    assert _run(for_another, select(in_main).where(in_main.c.code == 1)) == ["rate.code"]


def test_a_warning_of_the_driver_stays_a_warning(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = engine.dialect.get_table_names

    def warn(*args: Any, **kwargs: Any) -> list[str]:
        warnings.warn("old driver", DeprecationWarning, stacklevel=1)
        return tables(*args, **kwargs)

    monkeypatch.setattr(engine.dialect, "get_table_names", warn)
    with pytest.warns(DeprecationWarning, match="old driver"):
        found = _run(engine, select(Customer).where(Customer.email == "a"))
    assert found == ["customer.email"]


def test_it_is_off_until_named_and_follows_the_other_switches(engine: Engine) -> None:
    lookup = select(Customer).where(Customer.email == "a")
    with (
        Session(engine) as session,
        record() as plain,
        record(kinds="missing_index", capture_stacks=False) as bare,
        record(kinds="missing_index", session=session) as narrowed,
    ):
        session.scalars(lookup).all()
        with ignore():
            session.scalars(select(Order).where(Order.number == 1)).all()
    assert _missing(plain) == _missing(narrowed) == []
    assert _missing(bare) == ["customer.email"]
    assert bare.event_records[0].frame is None


@pytest.mark.asyncio
async def test_through_an_async_driver() -> None:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    with record(kinds="missing_index") as spy:
        async with AsyncSession(engine) as session:
            await session.scalars(select(Customer).where(Customer.email == "a"))
    await engine.dispose()
    assert _missing(spy) == ["customer.email"]
    assert spy.query_count == 1


@pytest.mark.parametrize(
    ("label", "fix"),
    [
        (
            "order.number",
            "index=True on order.number, and a migration that creates the index",
        ),
        (
            "order.number + order.customer_id",
            "Index('ix_order_number_customer_id', 'number', 'customer_id'), "
            "and a migration that creates it",
        ),
    ],
)
def test_the_fix_can_be_pasted(label: str, fix: str) -> None:
    from queryspy._hints import hint_for

    finding = Finding(kind="missing_index", label=label, count=1, sql="", frame=None)
    assert hint_for(finding) == fix


def test_in_a_suite(pytester: pytest.Pytester) -> None:
    """What a test looks up to check the result is not the application's query."""
    make_shop(pytester)
    pytester.makeini("[pytest]\nqueryspy_fail_on = missing_index\n")
    pytester.makepyfile(
        test_it="""
        from shop import User
        from sqlalchemy import select

        def find(session):
            return session.scalars(select(User).where(User.name == "u0")).one()

        def test_the_application(session):
            find(session)

        def test_a_check(session):
            assert session.scalars(select(User).where(User.name == "u0")).one()
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*MissingIndexError:*",
            "*missing index: no index starts with user.name (1x)",
            "*triggered from *test_it.py:* in find()",
            "*fix: index=True on user.name, and a migration that creates the index",
        ]
    )
