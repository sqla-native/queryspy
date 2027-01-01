"""Changes: one statement per row, and the statement that would do."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import bindparam, case, delete, event, func, insert, select, text, update
from sqlalchemy.dialects.sqlite import insert as upsert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .catalogue import found, silent
from .database import blocking_engine
from .market import Address, Area, Buyer, Order, OrderLine, Product, Stall, Voucher
from .models import Genre, Show, Ticket, show_genre

PRODUCTS = Product.__table__


def _names(count: int = 5) -> Iterator[str]:
    return (f"Genre {number}" for number in range(count))


# --------------------------------------------------------------------- one at a time


@found(write_loop="INSERT genre")
def core_insert_per_row(session: Session) -> None:
    for name in _names():
        session.execute(insert(Genre.__table__), {"name": name})


@found(write_loop="INSERT genre")
def text_insert_per_row(session: Session) -> None:
    for name in _names():
        session.execute(text("INSERT INTO genre (name) VALUES (:name)"), {"name": name})


@found(write_loop="INSERT genre")
def driver_insert_per_row(session: Session) -> None:
    connection = session.connection()
    for name in _names():
        connection.exec_driver_sql("INSERT INTO genre (name) VALUES (?)", (name,))


@found(write_loop="INSERT genre")
def upsert_per_row(session: Session) -> None:
    for name in _names():
        session.execute(upsert(Genre).values(name=name).on_conflict_do_nothing())


@found(write_loop="INSERT genre")
def tagged_text_insert_per_row(session: Session) -> None:
    for name in _names():
        session.execute(
            text("/* import */ INSERT INTO genre (name) VALUES (:name)"), {"name": name}
        )


@silent
def text_insert_of_several_rows(session: Session) -> None:
    names = [*_names(6)]
    for first, second in zip(names[::2], names[1::2], strict=True):
        session.execute(
            text("INSERT INTO genre (name) VALUES (:first), (:second)"),
            {"first": first, "second": second},
        )


@silent
def an_amount_for_each_product(session: Session) -> None:
    """One statement for each part of the list, with a value of its own for every row."""
    for start in range(1, 7, 2):
        amounts = {number: number * 10 for number in (start, start + 1)}
        session.execute(
            update(PRODUCTS)
            .where(PRODUCTS.c.id.in_(amounts))
            .values(amount=case(amounts, value=PRODUCTS.c.id))
        )


@found(write_loop="UPDATE product")
def price_raised_row_by_row(session: Session) -> None:
    for number in range(1, 6):
        session.execute(
            update(PRODUCTS).where(PRODUCTS.c.id == number).values(amount=PRODUCTS.c.amount + 1)
        )


@found(write_loop="DELETE order_line")
def lines_deleted_by_order(session: Session) -> None:
    for number in range(1, 5):
        session.execute(delete(OrderLine).where(OrderLine.order_id == number))


@found(write_loop="INSERT show_genre")
def link_table_filled_row_by_row(session: Session) -> None:
    genre = session.scalars(select(Genre).where(Genre.name == "mime")).one()
    for number in range(1, 6):
        session.execute(insert(show_genre).values(show_id=number, genre_id=genre.id))


@found(write_loop="INSERT genre")
def committed_one_by_one(session: Session) -> None:
    for name in _names():
        session.add(Genre(name=name))
        session.commit()


@found(repeated_statement="FROM product WHERE product.id = :", write_loop="UPDATE product")
def read_changed_and_flushed_one_by_one(session: Session) -> None:
    for number in range(1, 6):
        product = session.get(Product, number)
        assert product is not None
        product.amount += 1
        session.flush()


@found(write_loop="UPDATE ticket")
def helper_that_flushes(session: Session) -> None:
    def rename(ticket: Ticket) -> None:
        ticket.holder = "Ana"
        session.flush()

    for ticket in session.scalars(select(Ticket).limit(5)).all():
        rename(ticket)


# ------------------------------------------------------------------ all of them at once


@silent
def core_insert_of_a_list(session: Session) -> None:
    session.connection().execute(insert(Genre.__table__), [{"name": name} for name in _names()])


@silent
def text_insert_of_a_list(session: Session) -> None:
    query = text("INSERT INTO genre (name) VALUES (:name)")
    session.execute(query, [{"name": name} for name in _names()])


@silent
def upsert_of_a_list(session: Session) -> None:
    rows = [{"name": name} for name in ("opera", "mime", "dance", "jazz")]
    session.execute(upsert(Genre).values(rows).on_conflict_do_nothing())


@silent
def price_raised_for_all(session: Session) -> None:
    session.execute(update(Product).values(amount=Product.amount + 1))


@silent
def prices_from_a_list(session: Session) -> None:
    prices = [{"number": number, "new": number * 2} for number in range(1, 6)]
    one = update(PRODUCTS).where(PRODUCTS.c.id == bindparam("number"))
    session.connection().execute(one.values(amount=bindparam("new")), prices)


@silent
def tickets_of_one_show_deleted(session: Session) -> None:
    session.execute(delete(Ticket).where(Ticket.show_id == 1))


@silent
def order_deleted_with_all_it_has(session: Session) -> None:
    everything = selectinload(Order.lines), selectinload(Order.voucher)
    order = session.scalars(select(Order).where(Order.id == 1).options(*everything)).one()
    if order.voucher is not None:
        session.delete(order.voucher)
    session.delete(order)
    session.flush()


@silent
def lists_added_in_parts(session: Session) -> None:
    names = list(_names(30))
    for start in range(0, len(names), 10):
        session.add_all(Genre(name=name) for name in names[start : start + 10])
        session.flush()


@silent
def saved_the_quick_way(session: Session) -> None:
    session.bulk_save_objects([Genre(name=name) for name in _names()])
    session.bulk_insert_mappings(Genre, [{"name": f"More {name}"} for name in _names()])


@silent
def lines_deleted_for_two_orders_at_a_time(session: Session) -> None:
    orders = session.scalars(select(Order.id).order_by(Order.id)).all()
    for start in range(0, len(orders), 2):
        some = orders[start : start + 2]
        session.execute(delete(OrderLine).where(OrderLine.order_id.in_(some)))


@silent
def a_whole_tree_in_one_flush(session: Session) -> None:
    area = Area(name="New")
    area.stalls = [
        Stall(kind="stall", name=f"New {number}", products=[Product(name=f"P{number}", amount=1)])
        for number in range(5)
    ]
    for stall in area.stalls:
        for product in stall.products:
            product.currency, product.photo, product.manual = "EUR", b"", ""
    session.add(area)
    session.flush()


@silent
def genres_replaced_on_one_show(session: Session) -> None:
    show = session.scalars(select(Show).where(Show.id == 1)).one()
    show.genres = list(session.scalars(select(Genre).where(Genre.name.in_(["mime", "opera"]))))
    session.flush()


@silent
def order_of_a_new_buyer(session: Session) -> None:
    """A few kinds of row that depend on each other, one of each."""
    home = Address("5 Main Street")
    session.add(home)
    session.flush()
    buyer = Buyer("New", bills_go_to=home, parcels_go_to=home)
    session.add(buyer)
    session.flush()
    order = Order(stall_id=1, buyer=buyer)
    session.add(order)
    session.flush()
    session.add(Voucher(code="New", order=order))
    session.flush()


@silent
def read_then_changed_all_together(session: Session) -> None:
    for product in session.scalars(select(Product).where(Product.id.in_(range(1, 6)))):
        product.amount += 1
    session.flush()


@silent
def each_row_in_a_savepoint(session: Session) -> int:
    """A row that is refused must not take the others with it. That needs a
    statement each."""
    refused = 0
    for name in ("jazz", "opera", "dance", "mime", "farce"):
        try:
            with session.begin_nested():
                session.add(Genre(name=name))
        except IntegrityError:
            refused += 1
    return refused


@silent
def moved_with_an_update_from_a_query(session: Session) -> None:
    newest = select(func.max(Order.id)).scalar_subquery()
    session.execute(update(Order).where(Order.id == newest).values(state="sent"))


@silent
def two_updates_of_different_things(session: Session) -> None:
    session.execute(update(Product).where(Product.id == 1).values(amount=1))
    session.execute(update(Stall).where(Stall.id == 1).values(name="Soup"))
    session.execute(update(Order).where(Order.id == 1).values(state="paid"))


@found(write_loop="INSERT genre")
def noted_elsewhere_for_every_area(session: Session) -> None:
    """The areas are written by one flush. The notes are not: each has a session."""
    elsewhere = blocking_engine()

    def note(mapper: object, connection: object, area: Area) -> None:
        with Session(elsewhere) as own:
            own.add(Genre(name=f"note about {area.name}"))
            own.flush()

    event.listen(Area, "after_insert", note)
    try:
        area = None
        for number in range(4):
            area = Area(name=f"Part {number}", around=area)
            session.add(area)
        session.flush()
    finally:
        event.remove(Area, "after_insert", note)


@found(write_loop="UPDATE ticket")
def taken_from_a_queue_one_by_one(session: Session) -> int:
    """Asking for the next one is how a queue works. Only the writes could go together."""
    cheap = select(Ticket).where(Ticket.price == 10).order_by(Ticket.id).limit(1)
    done = 0
    while ticket := session.scalars(cheap).first():
        ticket.price, done = 11, done + 1
        if done == 4:
            break
    return done


@found(write_loop="UPDATE product")
def counter_raised_for_each_order(session: Session) -> None:
    """The same statement every time, and one could add the number of orders."""
    for _order in session.scalars(select(Order)).all():
        session.execute(
            update(PRODUCTS).where(PRODUCTS.c.id == 1).values(amount=PRODUCTS.c.amount + 1)
        )


@silent
def purged_up_to_a_moment_that_moves(session: Session) -> None:
    last = 1_000
    while session.execute(delete(Ticket).where(Ticket.id < last)).rowcount:
        last += 1


@silent
def changed_if_nobody_else_did(session: Session) -> bool:
    """Somebody else can be faster, so there are three tries, each for what is there now."""
    for attempt in range(3):
        amount = session.scalar(select(PRODUCTS.c.amount).where(PRODUCTS.c.id == 1))
        seen = amount if attempt else -1
        unchanged = update(PRODUCTS).where(PRODUCTS.c.id == 1, PRODUCTS.c.amount == seen)
        if session.execute(unchanged.values(amount=7)).rowcount:
            return True
    return False
