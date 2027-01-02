"""Asynchronous code, and code in threads."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, joinedload, selectinload

from .catalogue import found, silent
from .database import blocking_engine
from .market import Order, OrderLine, Product, Stall
from .models import UPCOMING, Genre, Interview, Show, Ticket, Troupe

# -------------------------------------------------------------------- await and loop


@found(lazy_load="Show.troupe")
async def parent_awaited_for_each(session: AsyncSession) -> Any:
    shows = (await session.scalars(UPCOMING)).all()
    return [(await show.awaitable_attrs.troupe).name for show in shows]


@silent
async def parent_loaded_for_each(session: AsyncSession) -> Any:
    shows = await session.scalars(UPCOMING.options(joinedload(Show.troupe)))
    return [show.troupe.name for show in shows]


@found(repeated_statement="SELECT count(ticket.id)")
async def count_awaited_for_each(session: AsyncSession) -> Any:
    count = select(func.count(Ticket.id))
    shows = (await session.scalars(UPCOMING)).all()
    return [await session.scalar(count.where(Ticket.show_id == show.id)) for show in shows]


@silent
async def count_awaited_once(session: AsyncSession) -> Any:
    count = select(Ticket.show_id, func.count(Ticket.id)).group_by(Ticket.show_id)
    return {show: number for show, number in await session.execute(count)}


@found(column_load="Show")
async def refreshed_for_each(session: AsyncSession) -> None:
    for show in (await session.scalars(UPCOMING)).all():
        await session.refresh(show)


@found(write_loop="UPDATE ticket")
async def update_awaited_for_each(session: AsyncSession) -> None:
    for number in range(1, 6):
        await session.execute(update(Ticket).where(Ticket.id == number).values(price=1))


@found(write_loop="INSERT genre")
async def flush_awaited_for_each(session: AsyncSession) -> None:
    for name in ("jazz", "dance", "farce", "satire"):
        session.add(Genre(name=name))
        await session.flush()


@silent
async def flush_awaited_once(session: AsyncSession) -> None:
    session.add_all(Genre(name=name) for name in ("jazz", "dance", "farce", "satire"))
    await session.flush()


async def _titles(session: AsyncSession) -> AsyncIterator[str]:
    for show in (await session.scalars(UPCOMING)).all():
        found_ = await session.scalar(select(Troupe.name).where(Troupe.id == show.troupe_id))
        yield f"{show.title} by {found_}"


@found(repeated_statement="FROM troupe WHERE")
async def generator_with_a_query_in_it(session: AsyncSession) -> Any:
    return [title async for title in _titles(session)]


@silent
async def stream_with_the_parents(session: AsyncSession) -> Any:
    shows = UPCOMING.options(joinedload(Show.troupe)).execution_options(yield_per=4)
    return [show.troupe.name async for show in await session.stream_scalars(shows)]


@found(unused_column="Interview.transcript")
async def stream_of_whole_rows_for_a_line(session: AsyncSession) -> Any:
    interviews = await session.stream_scalars(select(Interview))
    return [interview.headline async for interview in interviews]


# ------------------------------------------------------------------------ all at once


@asynccontextmanager
async def _own(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(session.bind)() as own:
        yield own


@found(repeated_statement="FROM product WHERE product.id = :")
async def task_group_with_a_query_each(session: AsyncSession) -> Any:
    async def name(number: int) -> str | None:
        async with _own(session) as own:
            return await own.scalar(select(Product.name).where(Product.id == number))

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(name(number)) for number in range(1, 6)]
    return [task.result() for task in tasks]


@silent
async def task_group_with_unrelated_queries(session: AsyncSession) -> Any:
    async def one(query: Any) -> Any:
        async with _own(session) as own:
            return await own.scalar(query)

    queries = [select(func.count(kind.id)) for kind in (Show, Ticket, Order, Product)]  # type: ignore[attr-defined]
    return await asyncio.gather(*map(one, queries))


@found(repeated_statement="FROM stall WHERE stall.id = :")
async def queue_with_a_worker(session: AsyncSession) -> Any:
    queue: asyncio.Queue[int] = asyncio.Queue()
    names: list[str | None] = []

    async def work() -> None:
        while True:
            number = await queue.get()
            names.append(await session.scalar(select(Stall.name).where(Stall.id == number)))
            queue.task_done()

    worker = asyncio.create_task(work())
    for number in range(1, 6):
        queue.put_nowait(number)
    await queue.join()
    worker.cancel()
    return names


class Batches:
    """What a GraphQL server does: wait for a moment, then ask for every key."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.waiting: list[int] = []
        self.asking: asyncio.Future[dict[int, int]] | None = None

    async def products_of(self, stall: int) -> int:
        self.waiting.append(stall)
        if self.asking is None:
            self.asking = asyncio.ensure_future(self._ask())
        return (await self.asking).get(stall, 0)

    async def _ask(self) -> dict[int, int]:
        await asyncio.sleep(0)
        stalls, self.waiting, self.asking = self.waiting, [], None
        query = select(Product.stall_id, func.count(Product.id)).group_by(Product.stall_id)
        rows = await self.session.execute(query.where(Product.stall_id.in_(stalls)))
        return {stall: count for stall, count in rows}


@silent
async def keys_collected_and_asked_for_together(session: AsyncSession) -> Any:
    batches = Batches(session)
    return await asyncio.gather(*(batches.products_of(stall) for stall in range(1, 9)))


@found(repeated_statement="FROM product WHERE product.stall_id IN")
async def keys_awaited_before_the_next_is_known(session: AsyncSession) -> Any:
    batches = Batches(session)
    return [await batches.products_of(stall) for stall in range(1, 9)]


# -------------------------------------------------------------------------- endpoints


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    code: str


class ShowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    title: str
    tickets: list[TicketOut]


async def _ask(model: Any, endpoint: Any, times: int = 1) -> Any:
    app = FastAPI()
    app.get("/", response_model=model)(endpoint)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        return [(await client.get("/")).raise_for_status().json() for _ in range(times)]


@silent
async def async_endpoint_loaded(session: AsyncSession) -> Any:
    async def shows() -> Any:
        return (await session.scalars(UPCOMING.options(selectinload(Show.tickets)))).all()

    return await _ask(list[ShowOut], shows)


@found(repeated_statement="FROM show WHERE show.id = :")
async def async_endpoint_with_a_get_each(session: AsyncSession) -> Any:
    async def titles() -> Any:
        return [(await session.get(Show, number)).title for number in range(1, 6)]  # type: ignore[union-attr]

    return await _ask(None, titles)


@found(unused_eager_load="Show.tickets")
async def async_endpoint_that_loads_too_much(session: AsyncSession) -> Any:
    async def titles() -> Any:
        shows = await session.scalars(UPCOMING.options(selectinload(Show.tickets)))
        return [show.title for show in shows]

    return await _ask(None, titles)


@found(blocking_query="count")
async def async_endpoint_that_blocks(session: AsyncSession) -> Any:
    async def count() -> Any:
        with Session(blocking_engine()) as own:
            return own.scalar(select(func.count(OrderLine.order_id)))

    return await _ask(None, count)


@silent
async def endpoint_that_may_block(session: AsyncSession) -> Any:
    """A plain ``def``, which FastAPI runs in a thread."""

    def count() -> Any:
        with Session(blocking_engine()) as own:
            return own.scalar(select(func.count(OrderLine.order_id)))

    return await _ask(None, count)


@found(blocking_query="helper")
async def blocks_two_functions_down(session: AsyncSession) -> Any:
    def read() -> Any:
        with Session(blocking_engine()) as own:
            return own.scalar(select(func.count(Show.id)))

    async def helper() -> Any:
        return read()

    return await helper()


# --------------------------------------------------------------------------- threads


@found(repeated_statement="FROM ticket WHERE ticket.id = :")
def thread_for_each(session: Session) -> Any:
    codes: list[str | None] = []

    def code(number: int) -> None:
        with Session(session.get_bind()) as own:
            codes.append(own.scalar(select(Ticket.code).where(Ticket.id == number)))

    for number in range(1, 6):
        thread = threading.Thread(target=code, args=(number,))
        thread.start()
        thread.join()
    return codes


@found(lazy_load="Show.tickets")
def loop_inside_one_thread(session: Session) -> Any:
    def work() -> Any:
        with Session(session.get_bind()) as own:
            return [len(show.tickets) for show in own.scalars(UPCOMING)]

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(work).result()


@found(repeated_statement="FROM ticket WHERE ticket.id = :")
def thread_given_the_context(session: Session) -> Any:
    def code(number: int) -> str | None:
        with Session(session.get_bind()) as own:
            return own.scalar(select(Ticket.code).where(Ticket.id == number))

    with ThreadPoolExecutor(1) as pool:
        return [
            pool.submit(contextvars.copy_context().run, code, number).result()
            for number in range(1, 6)
        ]


@silent
def unrelated_work_in_threads(session: Session) -> Any:
    def count(kind: Any) -> int | None:
        with Session(session.get_bind()) as own:
            return own.scalar(select(func.count(kind.id)))

    with ThreadPoolExecutor(1) as pool:
        return list(pool.map(count, (Show, Ticket, Order, Product)))


@silent
def list_split_between_threads(session: Session) -> Any:
    def codes(numbers: range) -> list[str]:
        with Session(session.get_bind()) as own:
            return list(own.scalars(select(Ticket.code).where(Ticket.id.in_(numbers))))

    with ThreadPoolExecutor(1) as pool:
        return list(pool.map(codes, (range(1, 51), range(51, 101), range(101, 131))))


@found(repeated_statement="FROM genre WHERE genre.id = :")
async def executor_of_the_event_loop(session: AsyncSession) -> Any:
    def name(number: int) -> str | None:
        with Session(blocking_engine()) as own:
            return own.scalar(select(Genre.name).where(Genre.id == number))

    loop = asyncio.get_running_loop()
    return [await loop.run_in_executor(None, name, number) for number in (1, 2, 3)]


def _genre_name(number: int) -> str | None:
    with Session(blocking_engine()) as own:
        return own.scalar(select(Genre.name).where(Genre.id == number))


async def _in_a_thread(number: int) -> str | None:
    """The one helper through which everything below asks."""
    return await asyncio.to_thread(_genre_name, number)


@silent
async def two_questions_through_one_helper(session: AsyncSession) -> Any:
    first = await _in_a_thread(1)
    return first, await _in_a_thread(2)


@found(repeated_statement="FROM genre WHERE genre.id = :")
async def a_loop_through_the_same_helper(session: AsyncSession) -> Any:
    return [await _in_a_thread(number) for number in (1, 2)]


@found(repeated_statement="FROM genre WHERE genre.id = :")
def asked_in_the_condition_of_a_loop(session: Session) -> int:
    """Python writes the condition twice, for the first round and for the others."""
    numbers = iter((1, 2))
    number = next(numbers)
    while session.scalar(select(Genre.name).where(Genre.id == number)) and number < 2:
        number = next(numbers)
    return number


@silent
def changed_after_a_commit_and_read(session: Session) -> Any:
    """SQLAlchemy loads the genre twice for it: to write it, and to read it."""
    genre = session.scalars(select(Genre)).first()
    assert genre is not None
    session.commit()
    genre.name = "changed"
    return genre.id


# ------------------------------------------------------------------- rounds and waiting


@silent
def waited_until_it_was_sent(session: Session) -> int:
    """The answer has a name of its own by the time that it decides."""
    asked = 0
    while True:
        result = session.execute(select(Order.state).where(Order.id == 1))
        state = result.scalars().one()
        if state == "sent":
            return asked
        asked += 1
        if asked == 3:
            session.execute(update(Order).where(Order.id == 1).values(state="sent"))


@silent
def worker_that_can_be_stopped(session: Session) -> list[Any]:
    stopping = threading.Event()
    latest = 0
    seen: list[Any] = []
    while not stopping.wait(0.001):
        some = session.scalars(select(Ticket.id).where(Ticket.id > latest)).all()
        seen += some
        latest += 5
        if len(seen) > 100 or not some:
            stopping.set()
    return seen


@found(repeated_statement="FROM genre")
def asked_again_for_each_one_left(session: Session) -> None:
    """The way out is an error. It is not what the loop waits for."""
    left = [1, 2, 3, 4]
    while left:
        number = left.pop()
        genre = session.scalar(select(Genre.name).order_by(Genre.id).limit(1))
        if genre is None:
            raise LookupError(number)


@silent
def asked_after_longer_and_longer_pauses(session: Session) -> int:
    """A few tries with a pause after each, until something is sold."""
    sold = select(func.count(Ticket.id)).where(Ticket.price < 0)
    for pause in (0.001, 0.002, 0.003):
        if session.scalar(sold):
            break
        time.sleep(pause)
    return 0


@found(repeated_statement="SELECT count(ticket.id)")
def asked_for_each_stall_with_a_pause(session: Session) -> list[str]:
    """The pause is there to go slowly, and the answer is the same for every stall."""
    names = []
    for stall in session.scalars(select(Stall)).all():
        if session.scalar(select(func.count(Ticket.id))) == 0:
            continue
        names.append(stall.name)
        time.sleep(0.001)
    return names


class _LostTheRace(Exception):
    pass


@silent
def tried_again_after_an_error(session: Session) -> Any:
    for attempt in range(5):
        try:
            order = session.scalars(select(Order).where(Order.id == 1)).one()
            if attempt < 2:
                raise _LostTheRace
            return order
        except _LostTheRace:
            session.rollback()
    return None


def _tried_twice(session: Session, number: int) -> Any:
    for _attempt in range(2):
        try:
            return session.scalars(select(Product).where(Product.id == number)).one()
        except _LostTheRace:
            session.rollback()
    return None


@found(repeated_statement="FROM product WHERE product.id = :")
def tried_again_for_each_product(session: Session) -> Any:
    return [_tried_twice(session, number) for number in (1, 2, 3)]
