"""Ways to send far more queries, or far more rows, than the work needs."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Session,
    aliased,
    joinedload,
    load_only,
    selectinload,
    with_parent,
)

from .catalogue import found, missed
from .models import (
    UPCOMING,
    Actor,
    Festival,
    Genre,
    Interview,
    Musician,
    Person,
    Review,
    Room,
    Seat,
    Show,
    Ticket,
    Troupe,
    Venue,
)

# ------------------------------------------------------ a relationship, row by row


@found(lazy_load="Show.tickets")
def programme(session: Session) -> Any:
    return [(show.title, len(show.tickets)) for show in session.scalars(UPCOMING)]


@found(lazy_load="Show.troupe")
def programme_with_a_parent_each(session: Session) -> Any:
    return [show.troupe.name for show in session.scalars(UPCOMING)]


@found(lazy_load="Show.genres")
def programme_with_many_to_many(session: Session) -> Any:
    return [[genre.name for genre in show.genres] for show in session.scalars(UPCOMING)]


@found(lazy_load="Troupe.shows")
def names_from_a_property(session: Session) -> Any:
    return [troupe.titles for troupe in session.scalars(select(Troupe))]


@found(lazy_load="Show.troupe")
def printed_with_str(session: Session) -> Any:
    return [str(show) for show in session.scalars(UPCOMING)]


@found(lazy_load="Show.tickets")
def hybrid_evaluated_in_python(session: Session) -> Any:
    return [show.sold for show in session.scalars(UPCOMING)]


@found(lazy_load="Show.tickets")
def read_through_a_proxy(session: Session) -> Any:
    return [list(show.ticket_codes) for show in session.scalars(UPCOMING)]


@found(lazy_load="Ticket.seat")
def parent_with_a_composite_key(session: Session) -> Any:
    return [ticket.seat.number for ticket in session.scalars(select(Ticket))]


@found(lazy_load="Show.tickets")
def only_where_a_condition_holds(session: Session) -> Any:
    total = 0
    for show in session.scalars(UPCOMING):
        if show.title.endswith("1"):
            total += len(show.tickets)
    return total


@found(lazy_load="Show.tickets")
def eager_for_one_level_and_lazy_for_the_next(session: Session) -> Any:
    troupes = session.scalars(select(Troupe).options(selectinload(Troupe.shows)))
    return [len(show.tickets) for troupe in troupes for show in troupe.shows]


@found(lazy_load="Review.replies")
def thread_walked_down(session: Session) -> Any:
    def size(review: Review) -> int:
        return 1 + sum(size(reply) for reply in review.replies)

    return [size(review) for review in session.scalars(select(Review).filter_by(parent_id=None))]


@found(lazy_load="Person.troupe")
def relationship_of_a_subclass(session: Session) -> Any:
    return [actor.troupe.name for actor in session.scalars(select(Actor))]


@found(lazy_load="Show.venue")
def read_again_after_each_commit(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(joinedload(Show.venue))).all()
    cities = set()
    for show in shows:
        cities.add(show.venue.city)
        session.expire(show, ["venue"])
        cities.add(show.venue.city)
        session.expunge(show.venue)
    return cities


@found(lazy_load="Show.tickets")
def page_of_results(session: Session) -> Any:
    return [len(show.tickets) for show in session.scalars(UPCOMING.limit(4).offset(2))]


def _rendered(show: Show) -> dict[str, Any]:
    return {"title": show.title, "tickets": [ticket.code for ticket in show.tickets]}


@found(lazy_load="Show.tickets")
def serialized_by_a_helper(session: Session) -> Any:
    return list(map(_rendered, session.scalars(UPCOMING)))


# ----------------------------------------------------------- a column, row by row


@found(column_load="Venue")
def deferred_column(session: Session) -> Any:
    return [venue.directions for venue in session.scalars(select(Venue))]


@found(column_load="Show")
def column_left_out_and_read(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(load_only(Show.title)))
    return [show.blurb for show in shows]


@found(column_load="Actor")
def columns_of_a_subclass(session: Session) -> Any:
    people = session.scalars(select(Person)).all()
    return [person.agent for person in people if isinstance(person, Actor)]


@found(column_load="Show")
def every_row_expired_by_a_commit(session: Session) -> Any:
    shows = session.scalars(UPCOMING).all()
    session.commit()
    return [show.title for show in shows]


@found(column_load="Show")
def refreshed_one_by_one(session: Session) -> None:
    for show in session.scalars(UPCOMING).all():
        session.refresh(show)


# ------------------------------------------------------------- a query, row by row


@found(repeated_statement="FROM show WHERE show.id = :")
def get_in_a_loop(session: Session) -> Any:
    return [session.get(Show, number) for number in range(1, 6)]


@found(repeated_statement="FROM seat WHERE")
def get_by_a_composite_key(session: Session) -> Any:
    return [session.get(Seat, (venue, 1)) for venue in range(1, 5)]


class Shows:
    """A repository."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def by_title(self, title: str) -> Show | None:
        return self.session.scalars(select(Show).where(Show.title == title)).one_or_none()


@found(repeated_statement="WHERE show.title = :")
def repository_asked_per_item(session: Session) -> Any:
    shows = Shows(session)
    return [shows.by_title(f"Play {number}.1") for number in range(1, 5)]


@found(repeated_statement="WHERE show.title = :")
def cache_in_front_of_single_lookups(session: Session) -> Any:
    known: dict[str, Show | None] = {}
    for title in ("Play 1.1", "Play 2.1", "Play 1.1", "Play 3.1", "Play 4.1"):
        if title not in known:
            known[title] = Shows(session).by_title(title)
    return known


@found(repeated_statement="SELECT count(*)")
def count_per_row(session: Session) -> Any:
    count = select(func.count()).select_from(Ticket)
    shows = session.scalars(UPCOMING).all()
    return [session.scalar(count.where(Ticket.show_id == show.id)) for show in shows]


@found(repeated_statement="FROM ticket WHERE")
def children_through_with_parent(session: Session) -> Any:
    shows = session.scalars(UPCOMING).all()
    return [
        session.scalars(select(Ticket).where(with_parent(show, Show.tickets))).all()
        for show in shows
    ]


@found(repeated_statement="FROM ticket")
def first_page_of_each(session: Session) -> Any:
    shows = session.scalars(UPCOMING).all()
    newest = select(Ticket).order_by(Ticket.id.desc()).limit(1)
    return [session.scalars(newest.where(Ticket.show_id == show.id)).first() for show in shows]


@found(repeated_statement="FROM show ORDER BY show.id LIMIT")
def one_row_at_a_time_by_offset(session: Session) -> Any:
    return [session.scalars(UPCOMING.limit(1).offset(skip)).one() for skip in range(6)]


@found(repeated_statement="FROM ticket WHERE ticket.show_id IN")
def list_of_one(session: Session) -> Any:
    return [
        session.scalars(select(Ticket).where(Ticket.show_id.in_([show]))).all()
        for show in range(1, 6)
    ]


@found(repeated_statement="FROM ticket WHERE ticket.show_id IN")
def lists_of_varying_length(session: Session) -> Any:
    found_ = []
    for last in range(2, 7):
        found_ += session.scalars(select(Ticket).where(Ticket.show_id.in_(range(1, last)))).all()
    return found_


@found(repeated_statement="AS show_1")
def alias_in_a_loop(session: Session) -> Any:
    other = aliased(Show)
    return [session.scalars(select(other).where(other.id == n)).one() for n in range(1, 5)]


@found(repeated_statement="SELECT title FROM show WHERE id =")
def text_in_a_loop(session: Session) -> Any:
    query = text("SELECT title FROM show WHERE id = :id")
    return [session.execute(query, {"id": number}).scalar() for number in range(1, 5)]


@found(repeated_statement="SELECT title FROM show WHERE id =")
def values_written_into_the_sql(session: Session) -> Any:
    connection = session.connection()
    return [
        connection.exec_driver_sql(f"SELECT title FROM show WHERE id = {number}").scalar()
        for number in range(1, 5)
    ]


@found(repeated_statement="FROM venue")
def the_same_question_every_time(session: Session) -> Any:
    cities = []
    for _show in session.scalars(UPCOMING).all():
        cities.append(session.execute(select(Venue.city).where(Venue.id == 1)).scalar_one())
    return cities


@found(repeated_statement="FROM genre WHERE genre.name = :")
def get_or_create_in_a_loop(session: Session) -> None:
    for name in ("clown", "opera", "mime", "dance"):
        with session.no_autoflush:
            genre = session.scalars(select(Genre).where(Genre.name == name)).one_or_none()
        if genre is None:
            session.add(Genre(name=name))
    session.flush()


@found(repeated_statement="FROM show WHERE show.id = :", write_loop="UPDATE show")
def merged_one_by_one(session: Session) -> Any:
    return [session.merge(Show(id=number, title=f"New {number}")) for number in range(1, 5)]


@found(repeated_statement="FROM room")
def dynamic_relationship(session: Session) -> Any:
    festivals = session.scalars(select(Festival)).unique().all()
    return [festival.rooms.filter(Room.id > 0).all() for festival in festivals]


@found(repeated_statement="FROM notice")
def write_only_relationship(session: Session) -> Any:
    festivals = session.scalars(select(Festival)).unique().all()
    return [session.scalars(festival.notices.select()).all() for festival in festivals]


@found(repeated_statement="FROM ticket")
def legacy_query(session: Session) -> Any:
    shows = session.query(Show).all()
    return [session.query(Ticket).filter(Ticket.show_id == show.id).all() for show in shows]


@found(repeated_statement="WHERE show.id = :")
def lock_per_row(session: Session) -> Any:
    lock = select(Show).with_for_update()
    return [session.scalars(lock.where(Show.id == number)).one() for number in range(1, 5)]


@found(repeated_statement="WHERE show.id = :")
def session_per_item(session: Session) -> Any:
    shows = []
    for number in range(1, 5):
        with Session(session.get_bind()) as own:
            shows.append(own.get(Show, number))
    return shows


@found(repeated_statement="FROM ticket")
def rows_streamed_with_a_query_each(session: Session) -> Any:
    seen = []
    for show in session.scalars(UPCOMING.execution_options(yield_per=3)):
        seen.append(session.scalar(select(func.max(Ticket.price)).filter_by(show_id=show.id)))
    return seen


def _sold(session: Session, show: Show) -> int | None:
    return _amount(session, Ticket.show_id == show.id)


def _amount(session: Session, *conditions: Any) -> int | None:
    return session.scalar(select(func.sum(Ticket.price)).where(*conditions))


@found(repeated_statement="SELECT sum(ticket.price)")
def two_helpers_down(session: Session) -> Any:
    return [_sold(session, show) for show in session.scalars(UPCOMING).all()]


@found(lazy_load="Troupe.shows", repeated_statement="FROM ticket")
def two_mistakes_at_once(session: Session) -> Any:
    codes = []
    for troupe in session.scalars(select(Troupe)).all():
        for show in troupe.shows:
            codes += session.scalars(select(Ticket.code).where(Ticket.show_id == show.id))
    return codes


@found(repeated_statement="WHERE show.id = :")
def twice_by_primary_key(session: Session) -> Any:
    return [session.get(Show, number) for number in (1, 2)]


@found(repeated_statement="WHERE show.title = :")
def twice_by_something_else(session: Session) -> Any:
    return [Shows(session).by_title(title) for title in ("Play 1.1", "Play 2.1")]


@missed(
    "each thread starts from the pool, and nothing links it to the loop",
    repeated_statement="WHERE show.id = :",
)
def handed_to_a_thread_pool(session: Session) -> Any:
    def title(number: int) -> str | None:
        with Session(session.get_bind()) as own:
            return own.scalar(select(Show.title).where(Show.id == number))

    with ThreadPoolExecutor(1) as pool:
        return list(pool.map(title, range(1, 5)))


@missed("the text differs by more than its values", repeated_statement="FROM show")
def another_statement_each_time(session: Session) -> Any:
    columns = (Show.title, Show.blurb, Show.troupe_id, Show.venue_id)
    return [session.scalar(select(column).where(Show.id == 1)) for column in columns]


# ------------------------------------------------------------- a write, row by row


@found(write_loop="UPDATE ticket")
def update_per_row(session: Session) -> None:
    for number in range(1, 6):
        session.execute(update(Ticket).where(Ticket.id == number).values(price=5))


@found(write_loop="DELETE show_genre")
def delete_per_row(session: Session) -> None:
    table = Show.genres.property.secondary
    for number in range(1, 5):
        session.execute(delete(table).where(table.c.show_id == number))


@found(write_loop="INSERT genre")
def flush_per_row(session: Session) -> None:
    for name in "abcd":
        session.add(Genre(name=name))
        session.flush()


@found(write_loop="INSERT genre")
def insert_per_row(session: Session) -> None:
    for name in "abcd":
        session.execute(insert(Genre).values(name=name))


# ----------------------------------------------------------- rows, times each other


@found(cartesian_load="Show.tickets")
def two_collections_joined(session: Session) -> Any:
    both = (joinedload(Show.tickets), joinedload(Show.genres))
    shows = session.scalars(UPCOMING.options(*both)).unique()
    return [(len(show.tickets), len(show.genres)) for show in shows]


@found(cartesian_load="Show.tickets")
def two_collections_joined_below_another(session: Session) -> Any:
    shows = selectinload(Troupe.shows)
    options = (shows.joinedload(Show.tickets), shows.joinedload(Show.genres))
    troupes = session.scalars(select(Troupe).options(*options))
    return [(show.tickets, show.genres) for troupe in troupes for show in troupe.shows]


# ------------------------------------------------------------ loaded and never read


@found(unused_eager_load="Show.tickets")
def loaded_and_forgotten(session: Session) -> Any:
    return [show.title for show in session.scalars(UPCOMING.options(selectinload(Show.tickets)))]


@found(unused_eager_load="Show.venue")
def joined_and_forgotten(session: Session) -> Any:
    options = (joinedload(Show.venue), joinedload(Show.troupe))
    return [show.troupe.name for show in session.scalars(UPCOMING.options(*options))]


@found(unused_eager_load="Show.tickets")
def last_link_of_a_chain(session: Session) -> Any:
    chain = selectinload(Troupe.shows).selectinload(Show.tickets)
    return [troupe.titles for troupe in session.scalars(select(Troupe).options(chain))]


@found(unused_eager_load="Troupe.shows")
def first_link_of_a_chain(session: Session) -> Any:
    chain = selectinload(Troupe.shows).selectinload(Show.tickets)
    return [troupe.name for troupe in session.scalars(select(Troupe).options(chain))]


@found(unused_eager_load="Person.troupe", column_load="Musician")
def eager_for_the_wrong_thing(session: Session) -> Any:
    people = session.scalars(select(Person).options(joinedload(Person.troupe))).all()
    return [person.instrument for person in people if isinstance(person, Musician)]


# --------------------------------------------------------------- read from end to end


@found(missing_index="ticket.holder")
def searched_without_an_index(session: Session) -> Any:
    return session.scalars(select(Ticket).where(Ticket.holder == "Eva 3")).all()


@found(missing_index="ticket.holder + ticket.price")
def searched_by_two_columns_without_an_index(session: Session) -> Any:
    return session.scalars(select(Ticket).filter_by(holder="Eva 3", price=10)).all()


@found(missing_index="venue.city")
def updated_without_an_index(session: Session) -> None:
    session.execute(update(Venue).where(Venue.city == "Porto").values(name="Closed"))


# ------------------------------------------------------------------------ in asyncio


@found(lazy_load="Show.tickets")
async def awaited_one_by_one(session: AsyncSession) -> Any:
    shows = (await session.scalars(UPCOMING)).all()
    return [len(await show.awaitable_attrs.tickets) for show in shows]


@found(repeated_statement="FROM show WHERE show.id = :")
async def async_get_in_a_loop(session: AsyncSession) -> Any:
    return [await session.get(Show, number) for number in range(1, 6)]


@found(repeated_statement="FROM show WHERE show.id = :")
async def session_per_task(session: AsyncSession) -> Any:
    async def one(number: int) -> Show | None:
        async with AsyncSession(session.bind) as own:
            return await own.get(Show, number)

    return await asyncio.gather(*(one(number) for number in range(1, 6)))


@found(lazy_load="Show.tickets")
async def loop_inside_run_sync(session: AsyncSession) -> Any:
    return await session.run_sync(programme)


@found(repeated_statement="FROM ticket")
async def query_per_streamed_row(session: AsyncSession) -> Any:
    totals = []
    async for show in await session.stream_scalars(UPCOMING):
        ticket = select(func.count(Ticket.id)).where(Ticket.show_id == show.id)
        totals.append(await session.scalar(ticket))
    return totals


@found(unused_eager_load="Show.tickets")
async def async_loaded_and_forgotten(session: AsyncSession) -> Any:
    shows = await session.scalars(UPCOMING.options(selectinload(Show.tickets)))
    return [show.title for show in shows]


@found(blocking_query="blocks_the_event_loop")
async def blocks_the_event_loop(session: AsyncSession) -> Any:
    from .database import blocking_engine

    with Session(blocking_engine()) as own:
        return own.scalar(select(func.count()).select_from(Show))


# ------------------------------------------------------- a large column for nothing


@found(unused_column="Interview.transcript")
def headlines(session: Session) -> Any:
    return [interview.headline for interview in session.scalars(select(Interview))]


@found(unused_column="Interview.transcript")
def headlines_of_each_show(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(selectinload(Show.interviews)))
    return {show.title: [i.headline for i in show.interviews] for show in shows}


@found(unused_column="Interview.transcript")
async def headlines_without_blocking(session: AsyncSession) -> Any:
    return [interview.headline for interview in await session.scalars(select(Interview))]


@found(unused_column="Interview.transcript")
def headlines_by_page(session: Session) -> Any:
    page = select(Interview).order_by(Interview.id).limit(4)
    return [
        {"id": interview.id, "headline": interview.headline}
        for offset in (0, 4)
        for interview in session.scalars(page.offset(offset))
    ]
