"""SQLAlchemy looks twice for the object a new one takes the place of, which no
change to the application can avoid."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import ForeignKey, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from sqlalchemy.pool import StaticPool

from queryspy import record


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "order"
    id: Mapped[int] = mapped_column(primary_key=True)
    voucher: Mapped[Voucher | None] = relationship(back_populates="order")


class Voucher(Base):
    __tablename__ = "voucher"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("order.id"))
    order: Mapped[Order | None] = relationship(back_populates="voucher")


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(Order(id=number) for number in range(1, 6))
        session.commit()
        yield session
    engine.dispose()


def test_a_new_object_tied_to_its_only_counterpart(session: Session) -> None:
    order = session.scalars(select(Order).limit(1)).one()
    with record() as spy:
        session.add(Voucher(order=order))
        session.flush()
    assert spy.query_count == 3  # The two looks, and the INSERT.
    assert spy.findings() == []


@pytest.mark.parametrize("orders", [2, 3])
def test_two_objects_are_a_loop(session: Session, orders: int) -> None:
    found = session.scalars(select(Order).limit(orders)).all()
    with record() as spy:
        assert [order.voucher for order in found] == [None] * orders
    [finding] = spy.findings()
    assert (finding.kind, finding.label, finding.count) == ("lazy_load", "Order.voucher", orders)


def test_one_object_asked_over_and_over(session: Session) -> None:
    order = session.scalars(select(Order).limit(1)).one()
    with record() as spy:
        for _ in range(3):
            session.expire(order, ["voucher"])
            assert order.voucher is None
    [finding] = spy.findings()
    assert (finding.kind, finding.count) == ("lazy_load", 3)
