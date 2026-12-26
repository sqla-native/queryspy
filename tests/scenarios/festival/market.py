"""The other half of the festival: stalls, orders, and every way there is to map them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    and_,
    func,
    select,
)
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.orm import (
    Mapped,
    MappedAsDataclass,
    column_property,
    composite,
    foreign,
    mapped_column,
    query_expression,
    relationship,
    remote,
    synonym,
)

from .models import Base

next_to = Table(
    "next_to",
    Base.metadata,
    Column("area_id", ForeignKey("area.id"), primary_key=True),
    Column("other_id", ForeignKey("area.id"), primary_key=True),
)


class Area(Base):
    """Related to its own kind twice: the area around it, and those next to it."""

    __tablename__ = "area"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    around_id: Mapped[int | None] = mapped_column(ForeignKey("area.id"), index=True)
    around: Mapped[Area | None] = relationship(remote_side=id, back_populates="inside")
    inside: Mapped[list[Area]] = relationship(back_populates="around")
    neighbours: Mapped[list[Area]] = relationship(
        secondary=next_to,
        primaryjoin=id == next_to.c.area_id,
        secondaryjoin=id == next_to.c.other_id,
    )
    stalls: Mapped[list[Stall]] = relationship(back_populates="area", order_by="Stall.id")


class Stall(Base):
    """One table for every kind of stall."""

    __tablename__ = "stall"
    __mapper_args__: ClassVar[Any] = {"polymorphic_on": "kind", "polymorphic_identity": "stall"}

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str] = mapped_column(unique=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("area.id"), index=True)
    area: Mapped[Area] = relationship(back_populates="stalls")
    products: Mapped[list[Product]] = relationship(back_populates="stall", order_by="Product.id")
    cheap: Mapped[list[Product]] = relationship(
        primaryjoin="and_(Stall.id == Product.stall_id, Product.amount < 3)", viewonly=True
    )
    product_names: AssociationProxy[list[str]] = association_proxy("products", "name")
    orders: Mapped[list[Order]] = relationship(back_populates="stall")
    remarks: Mapped[list[Remark]] = relationship(
        primaryjoin=lambda: and_(
            Stall.id == foreign(remote(Remark.about_id)), Remark.about == "stall"
        ),
        viewonly=True,
    )


class FoodStall(Stall):
    __mapper_args__: ClassVar[Any] = {"polymorphic_identity": "food"}

    menu: Mapped[str | None]


class CraftStall(Stall):
    __mapper_args__: ClassVar[Any] = {"polymorphic_identity": "craft"}

    material: Mapped[str | None]
    workshops: Mapped[list[Workshop]] = relationship()


class Workshop(Base):
    __tablename__ = "workshop"

    id: Mapped[int] = mapped_column(primary_key=True)
    stall_id: Mapped[int] = mapped_column(ForeignKey("stall.id"), index=True)
    topic: Mapped[str]


@dataclass(frozen=True)
class Money:
    amount: int
    currency: str


class Product(Base):
    __tablename__ = "product"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    title: Mapped[str] = synonym("name")
    amount: Mapped[int]
    currency: Mapped[str] = mapped_column(default="EUR")
    price: Mapped[Money] = composite("amount", "currency")
    photo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True, deferred_group="media")
    manual: Mapped[str] = mapped_column(Text, deferred=True, deferred_group="media")
    stall_id: Mapped[int] = mapped_column(ForeignKey("stall.id"), index=True)
    stall: Mapped[Stall] = relationship(back_populates="products")
    lines: Mapped[list[OrderLine]] = relationship(back_populates="product")
    sold: Mapped[int | None] = query_expression()


class OrderLine(Base):
    """An association with something to say of its own."""

    __tablename__ = "order_line"

    order_id: Mapped[int] = mapped_column(ForeignKey("order.id"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id"), primary_key=True, index=True)
    quantity: Mapped[int] = mapped_column(default=1)
    order: Mapped[Order] = relationship(back_populates="lines")
    product: Mapped[Product] = relationship(back_populates="lines")


class Order(Base):
    __tablename__ = "order"

    id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(default="new", index=True)
    stall_id: Mapped[int] = mapped_column(ForeignKey("stall.id"), index=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("buyer.id"), index=True)
    stall: Mapped[Stall] = relationship(back_populates="orders")
    buyer: Mapped[Buyer] = relationship(back_populates="orders")
    lines: Mapped[list[OrderLine]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    products: AssociationProxy[list[Product]] = association_proxy("lines", "product")
    voucher: Mapped[Voucher | None] = relationship(back_populates="order")


Order.number_of_lines = column_property(  # type: ignore[attr-defined]
    select(func.count())
    .select_from(OrderLine)
    .where(OrderLine.order_id == Order.id)
    .correlate_except(OrderLine)
    .scalar_subquery(),
    deferred=True,
)


class Voucher(MappedAsDataclass, Base):
    """At most one per order, and a dataclass."""

    __tablename__ = "voucher"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    code: Mapped[str] = mapped_column(unique=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("order.id"), unique=True, init=False)
    order: Mapped[Order] = relationship(back_populates="voucher", repr=False, compare=False)


class Address:
    """Mapped from outside, below: the class knows nothing of a database."""

    id: Any
    street: Any

    def __init__(self, street: str) -> None:
        self.street = street


class Buyer:
    id: Any
    name: Any
    orders: Any
    bills_go_to: Any
    parcels_go_to: Any

    def __init__(self, name: str, bills_go_to: Address, parcels_go_to: Address) -> None:
        self.name = name
        self.bills_go_to = bills_go_to
        self.parcels_go_to = parcels_go_to


_address = Table(
    "address",
    Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("street", String, nullable=False),
)
_buyer = Table(
    "buyer",
    Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String, unique=True, nullable=False),
    Column("bill_id", ForeignKey("address.id"), index=True),
    Column("parcel_id", ForeignKey("address.id"), index=True),
)
Base.registry.map_imperatively(Address, _address)
Base.registry.map_imperatively(
    Buyer,
    _buyer,
    properties={
        "orders": relationship(Order, back_populates="buyer"),
        "bills_go_to": relationship(Address, foreign_keys=_buyer.c.bill_id),
        "parcels_go_to": relationship(Address, foreign_keys=_buyer.c.parcel_id),
    },
)


class Remark(Base):
    """About a stall or a product: which one, the row says itself."""

    __tablename__ = "remark"

    id: Mapped[int] = mapped_column(primary_key=True)
    about: Mapped[str]
    about_id: Mapped[int] = mapped_column(index=True)
    text: Mapped[str]


class Gift(Base):
    """The columns every gift has. Each kind has a whole table to itself."""

    __tablename__ = "gift"

    id: Mapped[int] = mapped_column(primary_key=True)
    giver_id: Mapped[int] = mapped_column(ForeignKey("giver.id"), index=True)


class CashGift(Gift):
    __tablename__ = "cash_gift"
    __mapper_args__: ClassVar[Any] = {"concrete": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    amount: Mapped[int]
    giver_id: Mapped[int] = mapped_column(ForeignKey("giver.id"), index=True)
    giver: Mapped[Giver] = relationship()


class Giver(Base):
    __tablename__ = "giver"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]


def market() -> list[Any]:
    """Four of each, like everything else here."""
    ground = Area(name="Ground")
    areas = [Area(name=f"Area {n}", around=ground) for n in range(1, 5)]
    for area in areas:
        area.neighbours = [other for other in areas if other is not area]
    rows: list[Any] = [ground, *areas]
    for n, area in enumerate(areas, 1):
        food = FoodStall(name=f"Food {n}", area=area, menu="soup")
        topics = [Workshop(topic=topic) for topic in ("clay", "wool")]
        craft = CraftStall(name=f"Craft {n}", area=area, material="wood", workshops=topics)
        rows += [food, craft]
        for stall in (food, craft):
            for size in (1, 2):
                stall.products.append(
                    Product(
                        name=f"{stall.name}, size {size}",
                        price=Money(size * 2, "EUR"),
                        photo=b"p",
                        manual="Turn it on.",
                    )
                )
        home = Address(f"{n} Main Street")
        buyer = Buyer(f"Buyer {n}", bills_go_to=home, parcels_go_to=Address(f"{n} Side Street"))
        rows.append(buyer)
        for stall in (food, craft):
            lines = [OrderLine(product=product, quantity=n) for product in stall.products]
            order = Order(stall=stall, buyer=buyer, lines=lines)
            rows += [order, Voucher(code=f"{stall.name} -10%", order=order)]
        rows.append(CashGift(amount=n, giver=Giver(name=f"Giver {n}")))
        rows += [Remark(about=about, about_id=n, text="Nice") for about in ("stall", "product")]
    return rows
