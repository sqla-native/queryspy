"""The same few mistakes, reached through every kind of mapping, and their cures."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import (
    Session,
    contains_eager,
    joinedload,
    raiseload,
    selectin_polymorphic,
    selectinload,
    subqueryload,
    undefer,
    undefer_group,
    with_expression,
    with_polymorphic,
)

from .catalogue import found, missed, silent
from .market import (
    Area,
    Buyer,
    CashGift,
    CraftStall,
    FoodStall,
    Money,
    Order,
    OrderLine,
    Product,
    Remark,
    Stall,
    Voucher,
)

STALLS = select(Stall).order_by(Stall.id)
ORDERS = select(Order).order_by(Order.id)
PRODUCTS = select(Product).order_by(Product.id)

# --------------------------------------------------------------- association objects


@found(lazy_load="Order.lines")
def quantities_of_each_order(session: Session) -> Any:
    return [sum(line.quantity for line in order.lines) for order in session.scalars(ORDERS)]


@silent
def quantities_with_the_lines(session: Session) -> Any:
    orders = session.scalars(ORDERS.options(selectinload(Order.lines)))
    return [sum(line.quantity for line in order.lines) for order in orders]


@found(lazy_load="OrderLine.product")
def products_behind_the_lines(session: Session) -> Any:
    orders = session.scalars(ORDERS.options(selectinload(Order.lines)))
    return [[line.product.name for line in order.lines] for order in orders]


@found(lazy_load="Order.lines")
def products_through_the_proxy(session: Session) -> Any:
    session.scalars(PRODUCTS).all()
    return [len(order.products) for order in session.scalars(ORDERS)]


@silent
def products_through_the_proxy_loaded(session: Session) -> Any:
    chain = selectinload(Order.lines).joinedload(OrderLine.product)
    orders = session.scalars(ORDERS.options(chain))
    return [[product.name for product in order.products] for order in orders]


@found(repeated_statement="FROM order_line WHERE")
def line_by_its_two_keys(session: Session) -> Any:
    lines = session.execute(select(OrderLine.order_id, OrderLine.product_id)).all()
    return [session.get(OrderLine, tuple(line)) for line in lines]


@silent
def line_that_is_in_the_session(session: Session) -> Any:
    lines = session.scalars(select(OrderLine)).all()
    return [session.get(OrderLine, (line.order_id, line.product_id)) for line in lines]


# ------------------------------------------------------------------- its own kind


@found(lazy_load="Area.neighbours")
def neighbours_of_each_area(session: Session) -> Any:
    return [len(area.neighbours) for area in session.scalars(select(Area))]


@silent
def neighbours_loaded_together(session: Session) -> Any:
    areas = session.scalars(select(Area).options(selectinload(Area.neighbours)))
    return {area.name: [other.name for other in area.neighbours] for area in areas}


@found(lazy_load="Area.inside")
def map_drawn_from_the_outside_in(session: Session) -> Any:
    def drawn(area: Area) -> dict[str, Any]:
        return {area.name: [drawn(inner) for inner in area.inside]}

    outermost = session.scalars(select(Area).where(Area.around_id.is_(None)))
    return [drawn(area) for area in outermost]


@silent
def the_area_around_is_always_the_same(session: Session) -> Any:
    areas = session.scalars(select(Area).where(Area.around_id.is_not(None)))
    return [area.around.name for area in areas if area.around]


@silent
def map_loaded_two_levels_deep(session: Session) -> Any:
    levels = selectinload(Area.inside).selectinload(Area.inside)
    outermost = session.scalars(select(Area).where(Area.around_id.is_(None)).options(levels))
    return [[[i.name for i in inner.inside] for inner in area.inside] for area in outermost]


# --------------------------------------------------------------------- inheritance


@found(lazy_load="Stall.area")
def area_of_each_food_stall(session: Session) -> Any:
    return [stall.area.name for stall in session.scalars(select(FoodStall))]


@found(lazy_load="CraftStall.workshops")
def workshops_only_some_kinds_have(session: Session) -> Any:
    return [
        len(stall.workshops) for stall in session.scalars(STALLS) if isinstance(stall, CraftStall)
    ]


@found(lazy_load="CraftStall.workshops")
def option_for_a_kind_that_was_not_asked_for(session: Session) -> Any:
    """SQLAlchemy passes over it in silence: the query is for ``Stall``."""
    stalls = session.scalars(STALLS.options(selectinload(CraftStall.workshops)))
    return [len(s.workshops) for s in stalls if isinstance(s, CraftStall)]


@missed("what is loaded below a subqueryload() is not followed", unused_eager_load="Order.lines")
def nobody_reads_what_a_subquery_brings(session: Session) -> Any:
    orders = subqueryload(Stall.orders).selectinload(Order.lines)
    return [len(stall.orders) for stall in session.scalars(STALLS.options(orders))]


@silent
def workshops_loaded_for_those_that_have(session: Session) -> Any:
    kinds = selectin_polymorphic(Stall, [CraftStall]), selectinload(CraftStall.workshops)
    stalls = session.scalars(STALLS.options(*kinds))
    return [len(s.workshops) for s in stalls if isinstance(s, CraftStall)]


@found(column_load="FoodStall")
def column_only_some_kinds_have(session: Session) -> Any:
    return [s.menu for s in session.scalars(STALLS) if isinstance(s, FoodStall)]


@silent
def columns_of_every_kind_at_once(session: Session) -> Any:
    every = with_polymorphic(Stall, "*")
    stalls = session.scalars(select(every)).all()
    return [s.menu if isinstance(s, FoodStall) else s.name for s in stalls]


@silent
def columns_of_the_kinds_named(session: Session) -> Any:
    stalls = session.scalars(STALLS.options(selectin_polymorphic(Stall, [FoodStall, CraftStall])))
    return [s.menu if isinstance(s, FoodStall) else s.name for s in stalls]


@found(lazy_load="CashGift.giver")
def giver_of_each_gift(session: Session) -> Any:
    return [gift.giver.name for gift in session.scalars(select(CashGift))]


@silent
def giver_with_the_gift(session: Session) -> Any:
    gifts = session.scalars(select(CashGift).options(joinedload(CashGift.giver)))
    return [gift.giver.name for gift in gifts]


# ----------------------------------------------------- dataclasses, and none at all


@found(lazy_load="Voucher.order")
def order_of_each_voucher(session: Session) -> Any:
    return [voucher.order.state for voucher in session.scalars(select(Voucher))]


@silent
def order_with_the_voucher(session: Session) -> Any:
    vouchers = session.scalars(select(Voucher).options(joinedload(Voucher.order)))
    return [voucher.order.state for voucher in vouchers]


@silent
def vouchers_compared_and_printed(session: Session) -> Any:
    first, *rest = session.scalars(select(Voucher))
    return [repr(voucher) for voucher in rest if voucher != first]


@found(lazy_load="Order.voucher")
def one_to_one_from_the_other_side(session: Session) -> Any:
    return [order.voucher.code for order in session.scalars(ORDERS) if order.voucher]


@found(lazy_load="Buyer.orders")
def orders_of_a_class_mapped_from_outside(session: Session) -> Any:
    return [len(buyer.orders) for buyer in session.scalars(select(Buyer))]


@silent
def orders_of_a_class_mapped_from_outside_loaded(session: Session) -> Any:
    buyers = session.scalars(select(Buyer).options(selectinload(Buyer.orders)))
    return [len(buyer.orders) for buyer in buyers]


@found(lazy_load="Buyer.parcels_go_to")
def one_of_two_keys_to_the_same_table(session: Session) -> Any:
    buyers = session.scalars(select(Buyer).options(joinedload(Buyer.bills_go_to)))
    return [(buyer.bills_go_to.street, buyer.parcels_go_to.street) for buyer in buyers]


@silent
def both_keys_to_the_same_table(session: Session) -> Any:
    both = joinedload(Buyer.bills_go_to), joinedload(Buyer.parcels_go_to)
    buyers = session.scalars(select(Buyer).options(*both))
    return [(buyer.bills_go_to.street, buyer.parcels_go_to.street) for buyer in buyers]


# -------------------------------------------------- relationships with a join of their own


@found(lazy_load="Stall.cheap")
def view_only_relationship(session: Session) -> Any:
    return [len(stall.cheap) for stall in session.scalars(STALLS)]


@silent
def view_only_relationship_loaded(session: Session) -> Any:
    stalls = session.scalars(STALLS.options(selectinload(Stall.cheap)))
    return [len(stall.cheap) for stall in stalls]


@found(lazy_load="Stall.remarks")
def remarks_by_kind_and_number(session: Session) -> Any:
    return [[remark.text for remark in stall.remarks] for stall in session.scalars(STALLS)]


@found(repeated_statement="FROM remark")
def remarks_looked_up_by_hand(session: Session) -> Any:
    def about(row: Any) -> Any:
        mine = select(Remark).where(Remark.about_id == row.id, Remark.about == "product")
        return session.scalars(mine).all()

    return [about(product) for product in session.scalars(PRODUCTS).all()]


@silent
def remarks_looked_up_together(session: Session) -> Any:
    numbers = [product.id for product in session.scalars(PRODUCTS)]
    wanted = Remark.about == "product", Remark.about_id.in_(numbers)
    return {
        remark.about_id: remark.text for remark in session.scalars(select(Remark).where(*wanted))
    }


# ----------------------------------------------------------------- unusual columns


@found(column_load="Product")
def two_columns_of_a_deferred_group(session: Session) -> Any:
    return [(product.photo, product.manual) for product in session.scalars(PRODUCTS)]


@silent
def a_deferred_group_asked_for(session: Session) -> Any:
    products = session.scalars(PRODUCTS.options(undefer_group("media")))
    return [(product.photo, product.manual) for product in products]


@found(unused_column="Product.photo")
def a_deferred_group_asked_for_and_half_read(session: Session) -> Any:
    products = session.scalars(PRODUCTS.options(undefer_group("media")))
    return [product.manual for product in products]


@found(column_load="Order")
def deferred_expression(session: Session) -> Any:
    return [order.number_of_lines for order in session.scalars(ORDERS)]  # type: ignore[attr-defined]


@silent
def deferred_expression_asked_for(session: Session) -> Any:
    count = undefer(Order.number_of_lines)  # type: ignore[attr-defined]
    return [o.number_of_lines for o in session.scalars(ORDERS.options(count))]  # type: ignore[attr-defined]


@silent
def expression_filled_in_by_the_query(session: Session) -> Any:
    sold = func.sum(OrderLine.quantity)
    products = (
        select(Product)
        .join(Product.lines)
        .group_by(Product.id)
        .options(with_expression(Product.sold, sold))
    )
    return [product.sold for product in session.scalars(products)]


@silent
def composite_of_two_columns(session: Session) -> Any:
    return [p.price for p in session.scalars(PRODUCTS) if p.price == Money(2, "EUR")]


@silent
def second_name_of_a_column(session: Session) -> Any:
    return [product.title for product in session.scalars(PRODUCTS)]


@found(lazy_load="Stall.products")
def names_through_a_proxy_of_strings(session: Session) -> Any:
    return [list(stall.product_names) for stall in session.scalars(STALLS)]


# ----------------------------------------------------------------- ways of loading


@silent
def loader_of_the_old_kind(session: Session) -> Any:
    stalls = session.scalars(STALLS.options(subqueryload(Stall.products)))
    return [len(stall.products) for stall in stalls]


@silent
def two_chains_that_meet(session: Session) -> Any:
    orders = session.scalars(
        ORDERS.options(
            joinedload(Order.buyer),
            joinedload(Order.stall).joinedload(Stall.area),
            selectinload(Order.lines).joinedload(OrderLine.product),
        )
    )
    return [
        (order.buyer.name, order.stall.area.name, [line.product.name for line in order.lines])
        for order in orders
    ]


@found(lazy_load="Stall.area")
def chain_that_stops_a_link_early(session: Session) -> Any:
    orders = session.scalars(ORDERS.options(joinedload(Order.stall)))
    return [order.stall.area.name for order in orders]


@silent
def filtered_by_a_join_and_filled_from_it(session: Session) -> Any:
    stalls = (
        select(Stall)
        .join(Stall.products)
        .where(Product.id > 3)
        .options(contains_eager(Stall.products))
    )
    return [len(stall.products) for stall in session.scalars(stalls).unique()]


@found(lazy_load="Stall.products")
def filtered_by_a_join_and_not_filled(session: Session) -> Any:
    stalls = select(Stall).join(Stall.products).where(Product.id > 3).distinct()
    return [len(stall.products) for stall in session.scalars(stalls)]


@silent
def forbidden_and_not_touched(session: Session) -> Any:
    return [stall.name for stall in session.scalars(STALLS.options(raiseload("*")))]


@found(lazy_load="Order.lines")
def expired_by_loading_it_again(session: Session) -> Any:
    orders = session.scalars(ORDERS.options(selectinload(Order.lines))).all()
    total = sum(len(order.lines) for order in orders)
    session.expire_all()
    session.scalars(ORDERS).all()
    return total + sum(len(order.lines) for order in orders)


@silent
def looked_at_without_loading(session: Session) -> Any:
    return [
        stall.name for stall in session.scalars(STALLS) if "products" in inspect(stall).unloaded
    ]


@silent
def every_mapped_class_counted(session: Session) -> Any:
    kinds = (Area, Stall, Product, Order, Voucher, Remark)
    return {kind.__name__: session.scalar(select(func.count()).select_from(kind)) for kind in kinds}
