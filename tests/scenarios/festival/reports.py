"""Queries that return no objects: Core, text, reports, and results in pages."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from sqlalchemy import (
    and_,
    bindparam,
    case,
    exists,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
    union_all,
)
from sqlalchemy.orm import Session, aliased

from .catalogue import found, missed, silent
from .market import Order, OrderLine, Product, Stall
from .models import UPCOMING, Show, Ticket, Venue

SHOWS = Show.__table__
TICKETS = Ticket.__table__

# --------------------------------------------------------------------------- core


@found(repeated_statement="FROM ticket WHERE ticket.show_id = :")
def core_in_a_loop(session: Session) -> Any:
    connection = session.connection()
    numbers = connection.execute(select(SHOWS.c.id)).scalars().all()
    mine = select(TICKETS.c.code)
    return [connection.execute(mine.where(TICKETS.c.show_id == n)).all() for n in numbers]


@silent
def core_with_a_join(session: Session) -> Any:
    codes = select(SHOWS.c.title, TICKETS.c.code).join_from(SHOWS, TICKETS)
    return session.connection().execute(codes).all()


@found(repeated_statement="FROM show WHERE show.id = :")
def core_statement_prepared_once(session: Session) -> Any:
    """One statement object, run with other values each time."""
    title = select(SHOWS.c.title).where(SHOWS.c.id == bindparam("number"))
    connection = session.connection()
    return [connection.execute(title, {"number": n}).scalar() for n in range(1, 6)]


@found(repeated_statement="FROM show WHERE")
def exists_for_each(session: Session) -> Any:
    return [
        session.scalar(select(exists().where(Show.title == f"Play {number}.1")))
        for number in range(1, 6)
    ]


@silent
def exists_inside_one_query(session: Session) -> Any:
    sold = exists().where(Ticket.show_id == Show.id, Ticket.price > 5)
    return session.scalars(select(Show.title).where(sold)).all()


@found(repeated_statement="FROM show WHERE show.id = :")
def text_with_columns_in_a_loop(session: Session) -> Any:
    title = text("SELECT title FROM show WHERE show.id = :number").columns(Show.title)
    return [session.execute(title, {"number": number}).scalar() for number in range(1, 6)]


@found(repeated_statement="FROM show WHERE show.id = :")
def objects_from_text_in_a_loop(session: Session) -> Any:
    whole = select(Show).from_statement(text("SELECT * FROM show WHERE show.id = :number"))
    return [session.scalars(whole, {"number": number}).one() for number in range(1, 6)]


@silent
def text_with_a_list(session: Session) -> Any:
    titles = text("SELECT title FROM show WHERE id IN :numbers")
    titles = titles.bindparams(bindparam("numbers", expanding=True))
    return session.execute(titles, {"numbers": [1, 2, 3]}).all()


@found(repeated_statement="SELECT max(ticket.price)")
def aggregate_of_each(session: Session) -> Any:
    highest = select(func.max(Ticket.price))
    numbers = session.scalars(select(Show.id)).all()
    return {n: session.scalar(highest.where(Ticket.show_id == n)) for n in numbers}


@silent
def aggregate_of_all(session: Session) -> Any:
    highest = select(Ticket.show_id, func.max(Ticket.price)).group_by(Ticket.show_id)
    return {show: price for show, price in session.execute(highest)}


@silent
def aggregate_as_a_column(session: Session) -> Any:
    highest = select(func.max(Ticket.price)).where(Ticket.show_id == Show.id).scalar_subquery()
    return session.execute(select(Show.title, highest)).all()


@silent
def several_counts_in_one_query(session: Session) -> Any:
    def of(state: str) -> Any:
        return func.count(case((Order.state == state, 1))).label(state)

    return session.execute(select(of("new"), of("paid"), of("sent"))).one()


@silent
def newest_of_each_by_a_window(session: Session) -> Any:
    place = func.row_number().over(partition_by=Ticket.show_id, order_by=Ticket.id.desc())
    ranked = select(Ticket, place.label("place")).subquery()
    newest = aliased(Ticket, ranked)
    return session.scalars(select(newest).where(ranked.c.place == 1)).all()


@silent
def parts_of_a_union(session: Session) -> Any:
    first = select(literal("show"), Show.title)
    second = select(literal("stall"), Stall.name)
    return session.execute(union_all(first, second)).all()


@silent
def report_from_a_cte(session: Session) -> Any:
    sold = (
        select(OrderLine.product_id, func.sum(OrderLine.quantity).label("sold"))
        .group_by(OrderLine.product_id)
        .cte("sold")
    )
    query = select(Product.name, sold.c.sold).join(sold, sold.c.product_id == Product.id)
    return session.execute(query).all()


@silent
def pairs_of_keys(session: Session) -> Any:
    wanted = tuple_(OrderLine.order_id, OrderLine.product_id).in_([(1, 1), (1, 2), (2, 3)])
    return session.scalars(select(OrderLine).where(wanted)).all()


@silent
def joined_rows_grouped_in_python(session: Session) -> Any:
    codes: dict[str, list[str]] = {}
    for title, code in session.execute(select(Show.title, Ticket.code).join(Show.tickets)):
        codes.setdefault(title, []).append(code)
    return codes


@found(repeated_statement="FROM show JOIN troupe")
def report_line_by_line(session: Session) -> Any:
    line = select(Show.title).join(Show.troupe)
    return [session.execute(line.where(Show.id == number)).one() for number in range(1, 6)]


@missed("the text differs by more than its values", repeated_statement="count")
def one_count_for_each_table(session: Session) -> Any:
    """Six round trips that one query with six columns could make."""
    tables = ("show", "ticket", "venue", "troupe", "genre", "review")
    return [session.scalar(text(f"SELECT count(*) FROM {table}")) for table in tables]


# -------------------------------------------------------------------------- in pages


def _pages(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    return (items[start : start + size] for start in range(0, len(items), size))


@silent
def next_page_link(session: Session) -> Any:
    """One row more than a page, to know whether there is another."""
    return len(session.scalars(UPCOMING.limit(5)).all()) == 5


@silent
def pages_from_the_newest_back(session: Session) -> Any:
    newest = select(Ticket).order_by(Ticket.id.desc()).limit(4)
    page = session.scalars(newest).all()
    seen = len(page)
    while page:
        page = session.scalars(newest.where(Ticket.id < page[-1].id)).all()
        seen += len(page)
    return seen


@silent
def pages_by_two_columns(session: Session) -> Any:
    ordered = select(Ticket).order_by(Ticket.show_id, Ticket.id).limit(6)
    page = session.scalars(ordered).all()
    while page:
        after = tuple_(Ticket.show_id, Ticket.id) > (page[-1].show_id, page[-1].id)
        page = session.scalars(ordered.where(after)).all()
    return page


@silent
def pages_by_two_columns_spelled_out(session: Session) -> Any:
    ordered = select(Ticket).order_by(Ticket.price.desc(), Ticket.id).limit(6)
    page = session.scalars(ordered).all()
    while page:
        price, number = page[-1].price, page[-1].id
        after = or_(Ticket.price < price, and_(Ticket.price == price, Ticket.id > number))
        page = session.scalars(ordered.where(after)).all()
    return page


@found(repeated_statement="FROM ticket")
def first_few_of_each_range(session: Session) -> Any:
    first = select(Ticket).order_by(Ticket.id).limit(2)
    return [
        session.scalars(first.where(Ticket.price >= low, Ticket.price < low + 5)).all()
        for low in (0, 5, 10, 15)
    ]


@silent
def pages_of_an_export(session: Session) -> Any:
    tickets = select(Ticket.code).order_by(Ticket.id)
    return [session.scalars(tickets.limit(8).offset(start)).all() for start in range(0, 32, 8)]


@found(repeated_statement="FROM ticket", lazy_load="Show.tickets")
def page_and_then_each_of_its_rows(session: Session) -> Any:
    page = session.scalars(UPCOMING.limit(4)).all()
    count = select(func.count(Ticket.id))
    counts = [session.scalar(count.where(Ticket.show_id == show.id)) for show in page]
    return counts, [len(show.tickets) for show in page]


@silent
def keys_in_parts(session: Session) -> Any:
    codes = [f"T{number}" for number in range(1, 151)]
    found_: list[Ticket] = []
    for part in _pages(codes, 50):
        found_ += session.scalars(select(Ticket).where(Ticket.code.in_(part)))
    return found_


@silent
def keys_in_parts_written_into_the_text(session: Session) -> Any:
    numbers = [str(number) for number in range(1, 151)]
    found_: list[Any] = []
    for part in _pages(numbers, 50):
        some = text(f"SELECT code FROM ticket WHERE id IN ({', '.join(part)})")
        found_ += session.scalars(some)
    return found_


@found(repeated_statement="SELECT code FROM ticket WHERE id IN (...)")
def list_of_any_length_written_into_the_text(session: Session) -> Any:
    """What each buyer has in the basket. The text is another one for every length."""
    baskets = ("1, 2", "3", "4, 5, 6", "7, 8")
    return [
        session.scalars(text(f"SELECT code FROM ticket WHERE id IN ({basket})")).all()
        for basket in baskets
    ]


@silent
def pairs_of_keys_in_parts(session: Session) -> Any:
    keys = [(number, f"T{number}") for number in range(1, 151)]
    both = tuple_(Ticket.id, Ticket.code)
    return [
        session.scalars(select(Ticket.price).where(both.in_(part))).all()
        for part in _pages(keys, 50)
    ]


@found(repeated_statement="FROM ticket WHERE ticket.show_id IN")
def list_of_two_for_each(session: Session) -> Any:
    """Lists that overlap are no parts of one list."""
    return [
        session.scalars(select(Ticket).where(Ticket.show_id.in_([number, number + 1]))).all()
        for number in range(1, 7)
    ]


@silent
def range_of_keys_in_parts(session: Session) -> Any:
    size = 8
    return [
        session.scalars(
            select(Ticket.code).where(Ticket.id >= start, Ticket.id < start + size)
        ).all()
        for start in range(1, 33, size)
    ]


@found(repeated_statement="FROM ticket WHERE ticket.show_id")
def range_of_something_else_for_each(session: Session) -> Any:
    count = select(func.count(Ticket.id))
    return [
        session.scalar(count.where(Ticket.show_id.between(first, first + 1)))
        for first in (1, 3, 5, 7)
    ]


@silent
def partitions_of_a_result(session: Session) -> Any:
    tickets = session.scalars(select(Ticket).execution_options(yield_per=8))
    return [len(part) for part in tickets.partitions()]


@silent
def first_and_last(session: Session) -> Any:
    ends = (Show.id.asc(), Show.id.desc())
    first = session.scalars(select(Show).order_by(ends[0]).limit(1)).one()
    last = session.scalars(select(Show).order_by(ends[1]).limit(1)).one()
    return first.title, last.title


@found(repeated_statement="FROM ticket")
def neighbour_after_each(session: Session) -> Any:
    after = select(Ticket).order_by(Ticket.id).limit(1)
    numbers = (3, 9, 4, 20, 11)
    return [session.scalars(after.where(Ticket.id > number)).first() for number in numbers]


@found(repeated_statement="FROM show")
def names_after_each(session: Session) -> Any:
    after = select(Show.title).order_by(Show.title).limit(3)
    titles = session.scalars(select(Show.title).order_by(Show.title)).all()
    return [session.scalars(after.where(Show.title > title)).all() for title in titles]


@silent
def pages_written_as_text(session: Session) -> Any:
    page = text("SELECT code FROM ticket ORDER BY id LIMIT 10 OFFSET :start")
    return [session.execute(page, {"start": start}).all() for start in (0, 10, 20)]


@silent
def pages_written_as_text_by_key(session: Session) -> Any:
    page = text("SELECT id FROM ticket WHERE id > :last ORDER BY id LIMIT 5")
    last, seen = 0, 0
    while rows := session.execute(page, {"last": last}).all():
        last, seen = rows[-1].id, seen + len(rows)
    return seen


@found(repeated_statement="FROM ticket WHERE show_id")
def text_for_each_show(session: Session) -> Any:
    first = text("SELECT code FROM ticket WHERE show_id = :show ORDER BY id LIMIT 2")
    return [session.execute(first, {"show": number}).all() for number in range(1, 5)]


# ----------------------------------------------------------------------- from the outside


def _rows_of_a_file() -> Iterable[dict[str, Any]]:
    return [{"title": f"Play {number}.1", "price": number} for number in range(1, 5)]


@found(repeated_statement="WHERE show.title = :")
def import_that_looks_up_each_row(session: Session) -> Any:
    by_title = select(Show.id)
    return [
        (session.scalar(by_title.where(Show.title == row["title"])), row["price"])
        for row in _rows_of_a_file()
    ]


@silent
def import_that_looks_up_all_rows(session: Session) -> Any:
    rows = list(_rows_of_a_file())
    query = select(Show.title, Show.id).where(Show.title.in_([row["title"] for row in rows]))
    numbers = {title: number for title, number in session.execute(query)}
    return [(numbers[row["title"]], row["price"]) for row in rows]


@found(missing_index="ticket.holder")
def report_filtered_by_a_column_without_an_index(session: Session) -> Any:
    query = select(func.count(Ticket.id)).where(Ticket.holder == "Eva 1")
    return session.scalar(query)


@found(missing_index="venue.city")
def joined_and_filtered_without_an_index(session: Session) -> Any:
    query = select(Venue.name, Venue.city).where(Venue.city == "Porto")
    return session.execute(query).all()
