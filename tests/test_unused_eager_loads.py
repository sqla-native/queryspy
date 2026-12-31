"""Relationships that a query loaded and nothing read."""

from __future__ import annotations

import pickle
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

import pytest
from sqlalchemy import Engine, ForeignKey, create_engine, event, inspect, select
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.ext.asyncio import AsyncAttrs, AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    InstanceState,
    InstrumentedAttribute,
    Load,
    Mapped,
    Mapper,
    Session,
    contains_eager,
    immediateload,
    joinedload,
    lazyload,
    mapped_column,
    relationship,
    selectinload,
    subqueryload,
)
from sqlalchemy.pool import StaticPool

from queryspy import Finding, Recorder, _loads, _reads, ignore, record
from queryspy._recorder import listeners_installed

from .conftest import SUBQUERIES_FOLLOWED


class Base(AsyncAttrs, DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customer"
    __mapper_args__: ClassVar[Any] = {"polymorphic_on": "kind", "polymorphic_identity": "plain"}

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(default="plain")
    orders: Mapped[list[Order]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )
    notes: Mapped[list[Note]] = relationship(lazy="selectin", cascade="all, delete-orphan")
    numbers: AssociationProxy[list[int]] = association_proxy("orders", "id")

    @property
    def busy(self) -> bool:
        return len(self.orders) > 1


class Company(Customer):
    __mapper_args__: ClassVar[Any] = {"polymorphic_identity": "company"}


class Order(Base):
    __tablename__ = "order"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.id"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("order.id"))
    customer: Mapped[Customer] = relationship(back_populates="orders")
    lines: Mapped[list[Line]] = relationship(cascade="all, delete-orphan")
    parts: Mapped[list[Order]] = relationship()


class Line(Base):
    __tablename__ = "line"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("order.id"))


class Note(Base):
    __tablename__ = "note"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.id"))


def fill(session: Session) -> None:
    """Two customers with orders, one of them a company, and one without."""
    first = Order(id=1, lines=[Line(), Line()])
    session.add_all(
        [
            Customer(id=1, orders=[first, Order(id=2)], notes=[Note()]),
            Company(id=2, orders=[Order(id=3, lines=[Line()])]),
            Customer(id=3),
        ]
    )
    session.flush()
    session.add(Order(id=4, customer_id=1, parent_id=1))
    session.commit()


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        fill(session)
    yield engine
    engine.dispose()


def _unused(spy: Recorder) -> list[Finding]:
    return [finding for finding in spy.findings() if finding.kind == "unused_eager_load"]


def _labels(engine: Engine, work: Callable[[Session], object]) -> list[str]:
    with record(kinds="unused_eager_load") as spy, Session(engine) as session:
        work(session)
    return sorted(finding.label for finding in _unused(spy))


def _customers(session: Session, *options: Any, **execution: Any) -> list[Customer]:
    statement = select(Customer).options(*options).execution_options(**execution)
    return list(session.scalars(statement).unique())


LOADERS = [selectinload, joinedload, subqueryload, immediateload]


@pytest.mark.parametrize("loader", LOADERS)
def test_nothing_reads_what_was_loaded(engine: Engine, loader: Any) -> None:
    def work(session: Session) -> None:
        assert [c.id for c in _customers(session, loader(Customer.orders))] == [1, 2, 3]

    assert _labels(engine, work) == ["Customer.orders"]


@pytest.mark.parametrize("loader", LOADERS)
def test_a_single_object_nothing_reads(engine: Engine, loader: Any) -> None:
    def work(session: Session) -> None:
        orders = session.scalars(select(Order).options(loader(Order.customer))).all()
        assert [order.customer_id for order in orders]

    assert _labels(engine, work) == ["Order.customer"]


@pytest.mark.parametrize("loader", LOADERS)
@pytest.mark.parametrize(
    "read",
    [
        lambda c: c.orders,
        lambda c: getattr(c, "orders"),  # noqa: B009
        lambda c: c.busy,
        lambda c: list(c.numbers),
        lambda c: inspect(c).attrs.orders.loaded_value,
        lambda c: inspect(c).attrs["orders"].history,
        pickle.dumps,
        lambda c: setattr(c, "orders", []),
        lambda c: delattr(c, "orders"),
    ],
    ids=["read", "getattr", "property", "proxy", "inspect", "history", "pickle", "set", "delete"],
)
def test_every_way_to_read_one(engine: Engine, loader: Any, read: Callable[[Any], object]) -> None:
    def work(session: Session) -> None:
        # One of the customers is enough: a page may only need it for some.
        read(_customers(session, loader(Customer.orders))[0])

    assert _labels(engine, work) == []


@pytest.mark.parametrize("cascade", [True, False])
def test_a_delete_reads_what_it_cascades_to(engine: Engine, cascade: bool) -> None:
    def work(session: Session) -> None:
        loaded = selectinload(Customer.orders).selectinload(Order.lines)
        customer = _customers(session, loaded)[0]
        if cascade:
            session.delete(customer)
        session.flush()

    assert _labels(engine, work) == ([] if cascade else ["Customer.orders"])


@pytest.mark.parametrize("outer", LOADERS)
@pytest.mark.parametrize("inner", ["selectinload", "joinedload", "subqueryload"])
def test_only_the_topmost_link_of_a_chain_is_named(engine: Engine, outer: Any, inner: str) -> None:
    chain = getattr(outer(Customer.orders), inner)(Order.lines)
    is_seen = SUBQUERIES_FOLLOWED or outer is not subqueryload
    last_link = ["Order.lines"] if is_seen else []
    assert _labels(engine, lambda s: _customers(s, chain)) == ["Customer.orders"]
    assert _labels(engine, lambda s: [c.orders for c in _customers(s, chain)]) == last_link
    assert (
        _labels(engine, lambda s: [o.lines for c in _customers(s, chain) for o in c.orders]) == []
    )


def test_below_a_subquery_that_found_nothing(engine: Engine) -> None:
    chain = subqueryload(Customer.orders).selectinload(Order.lines)

    def no_customer(session: Session) -> None:
        assert session.scalars(select(Customer).where(Customer.id == 9).options(chain)).all() == []

    def no_lines(session: Session) -> None:
        third = select(Customer).where(Customer.id == 3).options(chain)
        assert [customer.orders for customer in session.scalars(third)] == [[]]

    assert _labels(engine, no_customer) == []
    assert _labels(engine, no_lines) == []


def test_two_queries_with_a_subquery_each(engine: Engine) -> None:
    """What each brings belongs to it, also when their rows are fetched in turns."""
    chain = subqueryload(Customer.orders).selectinload(Order.lines)

    def send_one(session: Session) -> Any:
        return session.scalars(select(Customer).options(chain))

    def send_another(session: Session) -> Any:
        return session.scalars(select(Customer).options(chain))

    with (
        record(kinds="unused_eager_load") as spy,
        Session(engine) as first,
        Session(engine) as second,
    ):
        for one, another in zip(send_one(first), send_another(second), strict=True):
            assert len([order.lines for order in one.orders]) == len(another.orders)
    found = [(f.label, f.frame.function) for f in _unused(spy) if f.frame is not None]
    assert found == ([("Order.lines", "send_another")] if SUBQUERIES_FOLLOWED else [])


def test_the_place_is_where_the_query_was_sent(engine: Engine) -> None:
    """Its rows are fetched, and its objects made, wherever they are asked for."""

    def send(session: Session) -> Any:
        return session.scalars(select(Customer).options(selectinload(Customer.orders)))

    def fetch(rows: Any) -> int:
        return len(rows.all())

    with record(kinds="unused_eager_load") as spy, Session(engine) as session:
        assert fetch(send(session)) == 3
    (finding,) = _unused(spy)
    assert finding.frame is not None
    assert finding.frame.function == "send"


def test_what_the_mapping_of_a_lazy_load_asks_for(engine: Engine) -> None:
    """The option is written in the query, and the load happens somewhere else."""

    def work(session: Session) -> None:
        chain = lazyload(Customer.orders).selectinload(Order.lines)
        assert [customer.orders for customer in _customers(session, chain)]

    assert _labels(engine, work) == []


def test_two_relationships_are_judged_apart(engine: Engine) -> None:
    def work(session: Session) -> None:
        options = (selectinload(Order.lines), joinedload(Order.customer))
        for order in session.scalars(select(Order).options(*options)):
            assert order.customer

    assert _labels(engine, work) == ["Order.lines"]


@pytest.mark.parametrize("loader", LOADERS)
def test_a_tree_is_read_down_to_its_leaves(engine: Engine, loader: Any) -> None:
    """The last level is loaded to find out that there is none."""
    chain = loader(Order.parts).selectinload(Order.parts)

    def work(session: Session) -> None:
        root = session.scalars(select(Order).options(chain).where(Order.id == 1)).unique().one()
        assert [part.id for part in root.parts] == [4]

    assert _labels(engine, work) == []


@pytest.mark.parametrize("loader", LOADERS)
def test_nothing_to_load_says_nothing(engine: Engine, loader: Any) -> None:
    """With rows in it the collection might have been read."""

    def work(session: Session) -> None:
        statement = select(Customer).options(loader(Customer.orders)).where(Customer.id == 3)
        assert session.scalars(statement).unique().one().id

    assert _labels(engine, work) == []


@pytest.mark.parametrize(
    "work",
    [
        lambda s: _customers(s),
        lambda s: _customers(s, lazyload(Customer.orders)),
        lambda s: (
            s.scalars(
                select(Customer).join(Customer.orders).options(contains_eager(Customer.orders))
            )
            .unique()
            .all()
        ),
        lambda s: _customers(s, selectinload("*")),
        lambda s: _customers(s, Load(Customer).selectinload("*")),
        lambda s: s.execute(select(Customer.id)).all(),
    ],
    ids=["mapping", "lazyload", "contains_eager", "wildcard", "wildcard_of_one", "columns"],
)
def test_what_the_query_did_not_ask_for(engine: Engine, work: Callable[[Session], object]) -> None:
    assert _labels(engine, work) == []


def test_a_reload_repeats_the_options_of_the_query(engine: Engine) -> None:
    """After a commit every object is loaded again, by whoever touches it first."""

    def work(session: Session, read: bool) -> None:
        customer = _load(session)[0]
        session.commit()
        assert customer.id == 1
        if read:
            assert customer.orders

    assert _labels(engine, lambda s: work(s, False)) == ["Customer.orders"]
    assert _labels(engine, lambda s: work(s, True)) == []


def test_loads_that_no_query_made(engine: Engine) -> None:
    """SQLAlchemy says that an object was refreshed and has no query to name."""

    def work(session: Session) -> None:
        customer = _load(session)[0]
        session.refresh(customer)
        with Session(engine) as other:
            assert other.merge(customer, load=False).id == customer.id

    assert _labels(engine, work) == ["Customer.orders"]


def test_objects_that_were_there_already(engine: Engine) -> None:
    """The query fills in what they lack, and nothing where they lack nothing."""

    def fills_in(session: Session) -> None:
        kept = _customers(session)
        assert _customers(session, selectinload(Customer.orders)) == kept

    def adds_nothing(session: Session) -> None:
        kept = _customers(session, selectinload(Customer.orders))
        assert all(isinstance(customer.orders, list) for customer in kept)
        assert _customers(session, selectinload(Customer.orders)) == kept

    assert _labels(engine, fills_in) == ["Customer.orders"]
    assert _labels(engine, adds_nothing) == []


@pytest.mark.parametrize(
    ("loader", "unused"),
    [
        (joinedload, ["Order.customer"]),
        (selectinload, ["Order.customer"]),
        (subqueryload, ["Order.customer"]),
        (immediateload, []),
    ],
)
def test_related_objects_that_were_there_already(
    engine: Engine, loader: Any, unused: list[str]
) -> None:
    """The relationship is filled with them. ``immediateload()`` finds them in the
    session and sends nothing, so there it costs nothing either."""

    def work(session: Session) -> None:
        customers = _customers(session)
        orders = session.scalars(select(Order).options(loader(Order.customer))).all()
        assert len(orders) > len(customers)

    assert _labels(engine, work) == unused


@pytest.mark.parametrize("loader", LOADERS)
def test_a_collection_of_objects_that_were_there_already(engine: Engine, loader: Any) -> None:
    def work(session: Session) -> None:
        orders = session.scalars(select(Order)).all()
        assert len(_customers(session, loader(Customer.orders))) < len(orders)

    assert _labels(engine, work) == ["Customer.orders"]


def test_an_eager_load_of_a_subclass(engine: Engine) -> None:
    def work(session: Session, read: bool) -> None:
        for company in session.scalars(select(Company).options(selectinload(Company.orders))):
            assert company.orders if read else company.id

    assert _labels(engine, lambda s: work(s, False)) == ["Customer.orders"]
    assert _labels(engine, lambda s: work(s, True)) == []


def test_rows_that_come_in_parts(engine: Engine) -> None:
    def work(session: Session) -> None:
        options = {"yield_per": 1}
        statement = select(Customer).options(selectinload(Customer.orders))
        for customer in session.scalars(statement.execution_options(**options)):
            assert customer.id

    assert _labels(engine, work) == ["Customer.orders"]


def _load(session: Session) -> list[Customer]:
    return list(session.scalars(select(Customer).options(selectinload(Customer.orders))))


def _load_too(session: Session) -> list[Customer]:
    return list(session.scalars(select(Customer).options(selectinload(Customer.orders))))


def test_what_another_place_leaves_unread_says_nothing_about_this_one(engine: Engine) -> None:
    """The orders are read here, so the lines below them are the topmost thing unread."""

    def order_ids(session: Session) -> list[int]:
        chain = selectinload(Customer.orders).selectinload(Order.lines)
        return [order.id for customer in _customers(session, chain) for order in customer.orders]

    def work(session: Session) -> None:
        order_ids(session)
        session.expunge_all()
        _load(session)

    assert _labels(engine, work) == ["Customer.orders", "Order.lines"]


@pytest.mark.parametrize("runs", [(0, 1), (1, 0)])
def test_every_run_of_a_place_is_asked_what_was_above(
    engine: Engine, runs: tuple[int, int]
) -> None:
    """Below unread orders the lines are no news. Loaded on their own they are, whichever
    of the two came first."""
    statements: list[Any] = [
        select(Customer).options(selectinload(Customer.orders).selectinload(Order.lines)),
        select(Order).options(selectinload(Order.lines)),
    ]

    def run(session: Session, statement: Any) -> None:
        session.scalars(statement).all()
        session.expunge_all()

    def work(session: Session) -> None:
        for number in runs:
            run(session, statements[number])

    assert _labels(engine, work) == ["Customer.orders", "Order.lines"]


def test_a_place_is_used_when_any_of_its_runs_was(engine: Engine) -> None:
    def work(session: Session) -> None:
        _load(session)
        session.expunge_all()
        assert _load(session)[0].orders
        session.expunge_all()
        _load_too(session)
        session.expunge_all()
        _load_too(session)

    with record(kinds="unused_eager_load") as spy, Session(engine) as session:
        work(session)
    (finding,) = _unused(spy)
    assert finding.label == "Customer.orders"
    assert finding.count == 2
    assert finding.frame is not None
    assert finding.frame.function == "_load_too"
    assert finding.sql.startswith("SELECT customer.id")


def test_it_is_off_until_named_and_follows_the_other_switches(engine: Engine) -> None:
    with (
        Session(engine) as session,
        Session(engine) as other,
        record() as plain,
        record(kinds="unused_eager_load", session=session) as mine,
        record(kinds="unused_eager_load", session=other) as theirs,
    ):
        _load(session)
        with ignore():
            session.scalars(select(Order).options(selectinload(Order.lines))).all()
    assert _unused(plain) == _unused(theirs) == []
    assert [finding.label for finding in _unused(mine)] == ["Customer.orders"]


def test_a_query_that_no_application_sent(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A library at work on its own, for example."""
    monkeypatch.setattr("queryspy._recorder.capture_app_frame", lambda skip=None: None)
    assert _labels(engine, _load) == []


def test_a_window_for_another_session_alone(engine: Engine) -> None:
    with (
        Session(engine) as session,
        Session(engine) as other,
        record(kinds="unused_eager_load", session=other) as spy,
    ):
        _load(session)
    assert _unused(spy) == []


def test_without_stacks(engine: Engine) -> None:
    with record(kinds="unused_eager_load", capture_stacks=False) as spy, Session(engine) as session:
        _load(session)
    (finding,) = _unused(spy)
    assert finding.frame is None


@pytest.mark.asyncio
async def test_through_an_async_session() -> None:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine) as session:
        await session.run_sync(fill)
    with record(kinds="unused_eager_load") as spy:
        async with AsyncSession(engine) as session:
            statement = select(Customer).options(
                selectinload(Customer.orders).selectinload(Order.lines)
            )
            for customer in await session.scalars(statement):
                assert await customer.awaitable_attrs.orders is not None
    await engine.dispose()
    assert [finding.label for finding in _unused(spy)] == ["Order.lines"]


# ------------------------------------------------------ what it does to SQLAlchemy


def _kinds_of_descriptor(model: type[Any] = Customer) -> dict[str, type]:
    return {
        name: type(inspect(model).all_orm_descriptors[name]) for name in ("id", "orders", "notes")
    }


def test_only_the_relationship_is_switched_and_only_meanwhile(engine: Engine) -> None:
    attrs = InstanceState.__dict__["attrs"]
    before = _kinds_of_descriptor()
    assert set(before.values()) == {InstrumentedAttribute}
    with record(kinds="unused_eager_load"), Session(engine) as session:
        assert _kinds_of_descriptor() == before
        with record(kinds="unused_eager_load"):
            _load(session)
        during = _kinds_of_descriptor()
        assert during["orders"] is not InstrumentedAttribute
        assert during["id"] is during["notes"] is InstrumentedAttribute
        assert InstanceState.__dict__["attrs"] is not attrs
        assert isinstance(Customer.orders, InstrumentedAttribute)
        assert listeners_installed()
    assert _kinds_of_descriptor() == _kinds_of_descriptor(Company) == before
    assert InstanceState.__dict__["attrs"] is attrs
    assert not listeners_installed()


def _a_listener(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    event.listen(Mapper, "load", _loads._on_load, raw=True)
    return lambda: event.remove(Mapper, "load", _loads._on_load)


def _the_property(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    monkeypatch.setattr(InstanceState, "attrs", property(_reads._watched_attrs))
    return monkeypatch.undo


def _a_descriptor(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    monkeypatch.setattr(_reads, "_switched", [Customer.orders])
    return monkeypatch.undo


@pytest.mark.parametrize("leave", [_a_listener, _the_property, _a_descriptor])
def test_any_part_left_behind_counts(
    monkeypatch: pytest.MonkeyPatch, leave: Callable[[pytest.MonkeyPatch], Callable[[], None]]
) -> None:
    """What the tests about cleaning up rely on."""
    assert not _loads.installed()
    put_back = leave(monkeypatch)
    assert _loads.installed()
    put_back()
    assert not _loads.installed()


def test_it_is_all_put_back_after_an_error(engine: Engine) -> None:
    with (
        pytest.raises(ZeroDivisionError),
        record(kinds="unused_eager_load"),
        Session(engine) as session,
    ):
        _load(session)
        raise ZeroDivisionError
    assert set(_kinds_of_descriptor().values()) == {InstrumentedAttribute}
    assert not listeners_installed()


def test_reads_of_what_no_option_loaded(engine: Engine) -> None:
    """The attribute is switched for the class, so every object of it passes by."""

    def work(session: Session) -> None:
        _load(session)
        session.scalars(select(Order).options(selectinload(Order.lines))).all()
        session.expunge_all()
        plain = session.get(Customer, 1)
        assert plain is not None
        assert plain.orders[0].lines
        with_notes = _customers(session, selectinload(Customer.notes))[0]
        assert with_notes.notes
        assert with_notes.orders

    assert _labels(engine, work) == ["Customer.orders", "Order.lines"]


def test_a_switched_attribute_does_everything_it_did(engine: Engine) -> None:
    query = select(Customer).where(Customer.orders.any(Order.id == 1)).order_by(Customer.id)
    key = query._generate_cache_key()
    with record(kinds="unused_eager_load"), Session(engine) as session:
        customer = _load(session)[0]
        again = select(Customer).where(Customer.orders.any(Order.id == 1)).order_by(Customer.id)
        assert again._generate_cache_key() == key
        assert session.scalars(again).all() == [customer]
        order = Order()
        customer.orders.append(order)
        assert order.customer is customer
        customer.orders = [order]
        assert [o.id for o in session.deleted] == []
        session.flush()
        assert order.customer_id == 1
        del customer.orders
        assert customer.orders == []


def test_an_attribute_that_cannot_be_switched_is_taken_as_read(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The application may put a descriptor of its own there."""
    real = Customer.__dict__["orders"]

    class Own(InstrumentedAttribute[Any]):
        __slots__ = ("extra",)
        inherit_cache = True

    monkeypatch.setattr("queryspy._internals._lost", {})
    monkeypatch.setattr("queryspy._reads._WatchedAttribute", Own)
    assert _labels(engine, _load) == []
    monkeypatch.undo()

    def through_a_property(session: Session) -> None:
        session.scalars(select(Customer).options(selectinload(real))).all()

    own = property(lambda self: real.__get__(self, type(self)))
    type.__setattr__(Customer, "orders", own)
    try:
        assert _labels(engine, through_a_property) == []
    finally:
        type.__setattr__(Customer, "orders", real)
    assert _labels(engine, through_a_property) == ["Customer.orders"]


def test_objects_are_not_kept_alive(engine: Engine) -> None:
    import gc
    import weakref

    with record(kinds="unused_eager_load") as spy, Session(engine) as session:
        gone = weakref.ref(_load(session)[0])
        session.expunge_all()
        gc.collect()
        assert gone() is None
    assert [finding.label for finding in _unused(spy)] == ["Customer.orders"]
