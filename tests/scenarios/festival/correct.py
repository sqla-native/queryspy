"""The same work, done well, and work that only looks repetitive."""

from __future__ import annotations

import asyncio
import pickle
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import bindparam, func, insert, inspect, literal, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Session,
    contains_eager,
    joinedload,
    load_only,
    raiseload,
    selectin_polymorphic,
    selectinload,
    subqueryload,
    undefer,
    with_parent,
    with_polymorphic,
)

from queryspy import ignore

from .catalogue import silent
from .models import (
    UPCOMING,
    Actor,
    Festival,
    Genre,
    Interview,
    Musician,
    Notice,
    Person,
    Review,
    Room,
    Show,
    Ticket,
    Troupe,
    Venue,
)

# ------------------------------------------------------------------ loaded up front


def _codes(session: Session, *options: Any) -> Any:
    shows = session.scalars(UPCOMING.options(*options)).unique()
    return [ticket.code for show in shows for ticket in show.tickets]


@silent
def with_selectinload(session: Session) -> Any:
    return _codes(session, selectinload(Show.tickets))


@silent
def with_joinedload(session: Session) -> Any:
    return _codes(session, joinedload(Show.tickets))


@silent
def with_subqueryload(session: Session) -> Any:
    return _codes(session, subqueryload(Show.tickets))


@silent
def with_an_option_that_forbids_the_rest(session: Session) -> Any:
    return _codes(session, selectinload(Show.tickets), raiseload("*"))


@silent
def with_a_join_of_its_own(session: Session) -> Any:
    query = UPCOMING.join(Show.tickets).options(contains_eager(Show.tickets))
    return [len(show.tickets) for show in session.scalars(query).unique()]


@silent
def loaded_by_the_mapping(session: Session) -> Any:
    festivals = session.scalars(select(Festival)).unique()
    return [(len(festival.days), len(festival.sponsors)) for festival in festivals]


@silent
def loaded_by_the_mapping_and_not_needed(session: Session) -> Any:
    """Nobody wrote an eager load in this query."""
    return [festival.year for festival in session.scalars(select(Festival)).unique()]


@silent
def every_level_of_a_chain(session: Session) -> Any:
    chain = selectinload(Venue.shows).selectinload(Show.tickets).joinedload(Ticket.seat)
    venues = session.scalars(select(Venue).options(chain))
    return [t.seat.number for venue in venues for show in venue.shows for t in show.tickets]


@silent
def one_joined_and_one_selected(session: Session) -> Any:
    options = (joinedload(Show.tickets), selectinload(Show.genres))
    shows = session.scalars(UPCOMING.options(*options)).unique()
    return [(len(show.tickets), len(show.genres)) for show in shows]


@silent
def a_parent_and_a_collection_joined(session: Session) -> Any:
    options = (joinedload(Show.troupe), joinedload(Show.tickets))
    shows = session.scalars(UPCOMING.options(*options)).unique()
    return [(show.troupe.name, len(show.tickets)) for show in shows]


@silent
def read_for_some_rows_only(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(selectinload(Show.tickets))).all()
    return next(len(show.tickets) for show in shows if show.title == "Play 2.1")


@silent
def read_by_str(session: Session) -> Any:
    return [str(show) for show in session.scalars(UPCOMING.options(joinedload(Show.troupe)))]


@silent
def read_through_the_proxy(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(selectinload(Show.tickets)))
    return [list(show.ticket_codes) for show in shows]


@silent
def read_by_pickle(session: Session) -> Any:
    return pickle.dumps(session.scalars(UPCOMING.options(selectinload(Show.tickets))).all())


@silent
def read_through_inspect(session: Session) -> Any:
    shows = session.scalars(UPCOMING.options(selectinload(Show.tickets)))
    return [len(inspect(show).attrs.tickets.loaded_value) for show in shows]


@silent
def read_by_a_cascade(session: Session) -> None:
    options = (selectinload(Show.tickets), selectinload(Show.reviews).selectinload(Review.replies))
    query = UPCOMING.options(*options).where(Show.id == 1)
    session.delete(session.scalars(query).one())
    session.flush()


@silent
def empty_for_every_row(session: Session) -> Any:
    query = select(Review).options(selectinload(Review.replies)).where(Review.text == "Agreed")
    with ignore():  # the search by text has no index, which is not the point here
        return [review.text for review in session.scalars(query)]


@silent
def thread_loaded_to_its_depth(session: Session) -> Any:
    chain = selectinload(Review.replies).selectinload(Review.replies)
    threads = session.scalars(select(Review).where(Review.parent_id.is_(None)).options(chain))
    return [[len(reply.replies) for reply in thread.replies] for thread in threads]


@silent
def subclasses_in_one_query(session: Session) -> Any:
    people = session.scalars(select(with_polymorphic(Person, [Actor, Musician])))
    return [person.agent for person in people if isinstance(person, Actor)]


@silent
def subclasses_in_a_query_each(session: Session) -> Any:
    query = select(Person).options(selectin_polymorphic(Person, [Actor, Musician]))
    return [p.agent for p in session.scalars(query) if isinstance(p, Actor)]


@silent
def deferred_column_asked_for(session: Session) -> Any:
    venues = session.scalars(select(Venue).options(undefer(Venue.directions)))
    return [venue.directions for venue in venues]


@silent
def only_the_columns_that_are_read(session: Session) -> Any:
    return [show.title for show in session.scalars(UPCOMING.options(load_only(Show.title)))]


# ----------------------------------------------------------------- asked for at once


@silent
def list_in_chunks(session: Session) -> Any:
    wanted = list(range(1, 251))
    tickets: list[Ticket] = []
    for start in range(0, len(wanted), 50):
        chunk = wanted[start : start + 50]
        tickets += session.scalars(select(Ticket).where(Ticket.id.in_(chunk)))
    return tickets


@silent
def pages_by_offset(session: Session) -> Any:
    return [session.scalars(UPCOMING.limit(2).offset(page * 2)).all() for page in range(4)]


@silent
def pages_by_key(session: Session) -> Any:
    last, pages = 0, 0
    while page := session.scalars(UPCOMING.where(Show.id > last).limit(2)).all():
        last, pages = page[-1].id, pages + 1
    return pages


@silent
def page_and_total(session: Session) -> Any:
    total = session.scalar(select(func.count()).select_from(Show))
    return total, session.scalars(UPCOMING.limit(3)).all()


@silent
def rows_in_parts(session: Session) -> Any:
    query = UPCOMING.options(selectinload(Show.tickets)).execution_options(yield_per=2)
    return [len(show.tickets) for show in session.scalars(query)]


@silent
def counted_by_the_database(session: Session) -> Any:
    query = select(Show.title, func.count(Ticket.id)).join(Show.tickets).group_by(Show.id)
    return session.execute(query).all()


@silent
def tree_by_a_recursive_query(session: Session) -> Any:
    top = select(Review.id, literal(0).label("depth")).where(Review.parent_id.is_(None))
    tree = top.cte(recursive=True)
    below = select(Review.id, tree.c.depth + 1).join(tree, Review.parent_id == tree.c.id)
    return session.execute(select(tree.union_all(below))).all()


@silent
def found_in_the_session(session: Session) -> Any:
    kept = session.scalars(UPCOMING).all()
    return kept, [session.get(Show, number) for number in range(1, 8)]


@silent
def parents_found_in_the_session(session: Session) -> Any:
    kept = session.scalars(select(Troupe)).all()
    return kept, [show.troupe.name for show in session.scalars(UPCOMING)]


@silent
def different_questions(session: Session) -> Any:
    return [
        session.scalar(select(func.count()).select_from(model))
        for model in (Show, Troupe, Venue, Ticket, Genre, Review)
    ]


@silent
def same_question_from_separate_lines(session: Session) -> Any:
    first = session.get(Show, 1)
    second = session.get(Show, 2)
    third = session.get(Show, 3)
    fourth = session.get(Show, 4)
    return first, second, third, fourth


@silent
def one_parent_and_its_children(session: Session) -> Any:
    show = session.get(Show, 1)
    assert show is not None
    return session.scalars(select(Ticket).where(with_parent(show, Show.tickets))).all()


@silent
def objects_not_saved_yet(session: Session) -> Any:
    return [len(Show(title=f"Draft {number}").tickets) for number in range(6)]


@silent
def one_look_at_a_dynamic_relationship(session: Session) -> Any:
    festival = session.get(Festival, 1)
    assert festival is not None
    return festival.rooms.filter(Room.id > 0).count()


# ------------------------------------------------------------------- written at once


@silent
def added_and_flushed_once(session: Session) -> None:
    session.add_all([Genre(name=name) for name in "abcdef"])
    session.flush()


@silent
def rows_in_one_insert(session: Session) -> None:
    session.execute(insert(Genre), [{"name": name} for name in "abcdef"])


@silent
def rows_in_the_values_of_an_insert(session: Session) -> None:
    session.execute(insert(Genre).values([{"name": name} for name in "abcdef"]))


@silent
def updated_by_primary_key_at_once(session: Session) -> None:
    session.execute(update(Ticket), [{"id": number, "price": number} for number in range(1, 7)])


@silent
def updated_with_a_list_of_values(session: Session) -> None:
    table = Ticket.__table__
    change = update(table).where(table.c.id == bindparam("key")).values(price=bindparam("new"))
    session.connection().execute(change, [{"key": n, "new": n} for n in range(1, 7)])


@silent
def changed_and_flushed_once(session: Session) -> None:
    for ticket in session.scalars(select(Ticket)):
        ticket.price += 1
    session.flush()


@silent
def appended_to_a_write_only_relationship(session: Session) -> None:
    festival = session.get(Festival, 1)
    assert festival is not None
    festival.notices.add_all([Notice() for _ in range(5)])
    session.flush()


# ------------------------------------------------------------------------- once each


@silent
def refreshed_once(session: Session) -> Any:
    show = session.get(Show, 1)
    session.refresh(show)
    return show


@silent
def two_objects_after_a_commit(session: Session) -> Any:
    show, venue = session.get(Show, 1), session.get(Venue, 1)
    session.commit()
    assert show is not None
    assert venue is not None
    return show.title, venue.name


@silent
def searched_by_an_index(session: Session) -> Any:
    return session.scalars(select(Ticket).where(Ticket.code == "T3", Ticket.price == 10)).all()


@silent
def asked_to_be_quiet(session: Session) -> Any:
    with ignore():
        return [len(show.tickets) for show in session.scalars(UPCOMING)]


@silent
def polled_until_it_changes(session: Session) -> Any:
    for _attempt in range(5):
        if session.scalar(text("SELECT price FROM ticket WHERE id = 1")) == 0:
            return True
    return False


@silent
def refreshed_until_it_changes(session: Session) -> Any:
    ticket, attempts = session.scalars(select(Ticket).where(Ticket.id == 1)).one(), 0
    while ticket.price and attempts < 4:
        attempts += 1
        session.refresh(ticket)
    return ticket.price


def _price(session: Session, number: int) -> int | None:
    return session.scalar(select(Ticket.price).where(Ticket.id == number))


@silent
def waited_for_by_a_helper(session: Session) -> Any:
    for _attempt in range(4):
        price = _price(session, 1)
        if price == 0:
            break
    return price


@silent
def worker_that_looks_again(session: Session) -> Any:
    """Each round is work of its own, whatever it asks for."""
    sold = 0
    while sold < 3:
        sold += 1
        session.scalar(select(Ticket.price).where(Ticket.id == sold))
        time.sleep(0.001)
    return sold


# ------------------------------------------------------------------------ in asyncio


@silent
async def async_with_selectinload(session: AsyncSession) -> Any:
    shows = await session.scalars(UPCOMING.options(selectinload(Show.tickets)))
    return [len(show.tickets) for show in shows]


@silent
async def awaited_attribute_that_was_loaded(session: AsyncSession) -> Any:
    shows = await session.scalars(UPCOMING.options(selectinload(Show.tickets)))
    return [len(await show.awaitable_attrs.tickets) for show in shows]


@silent
async def awaited_attribute_of_one_object(session: AsyncSession) -> Any:
    show = await session.get(Show, 1)
    assert show is not None
    return await show.awaitable_attrs.tickets


@silent
async def different_questions_at_once(session: AsyncSession) -> Any:
    async def count(model: Any) -> int | None:
        async with AsyncSession(session.bind) as own:
            return await own.scalar(select(func.count()).select_from(model))

    return await asyncio.gather(*(count(model) for model in (Show, Troupe, Venue, Ticket)))


@silent
async def rows_streamed(session: AsyncSession) -> Any:
    return [show.title async for show in await session.stream_scalars(UPCOMING)]


@silent
async def blocking_work_in_a_thread(session: AsyncSession) -> Any:
    from .database import blocking_engine

    def count() -> int | None:
        with Session(blocking_engine()) as own:
            return own.scalar(select(func.count()).select_from(Show))

    return await asyncio.to_thread(count)


# --------------------------------------------------------- large columns, well used


@silent
def headlines_only(session: Session) -> Any:
    light = select(Interview).options(load_only(Interview.headline))
    return [interview.headline for interview in session.scalars(light)]


@silent
def headlines_of_each_show_only(session: Session) -> Any:
    interviews = selectinload(Show.interviews).defer(Interview.transcript)
    shows = session.scalars(UPCOMING.options(interviews))
    return {show.title: [i.headline for i in show.interviews] for show in shows}


@silent
def transcripts_searched_for_a_word(session: Session) -> Any:
    interviews = session.scalars(select(Interview))
    return [i.headline for i in interviews if "Well" in i.transcript]


@silent
def one_interview_by_its_headline(session: Session) -> Any:
    return session.scalars(select(Interview).limit(1)).one().headline


# ------------------------------------------------------------------------ in threads


@silent
def one_query_in_a_thread(session: Session) -> Any:
    def titles() -> Any:
        with Session(session.get_bind()) as own:
            return own.scalars(select(Show.title)).all()

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(titles).result()


@silent
def ignored_in_a_thread_too(session: Session) -> Any:
    def title(number: int) -> str | None:
        with Session(session.get_bind()) as own:
            return own.scalar(select(Show.title).where(Show.id == number))

    with ignore(), ThreadPoolExecutor(1) as pool:
        return list(pool.map(title, range(1, 5)))
