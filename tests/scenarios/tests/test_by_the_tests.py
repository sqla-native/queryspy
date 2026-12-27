"""Repeats that a test asks for. What each one should give is in its name."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from festival.correct import awaited_attribute_of_one_object
from festival.mistakes import Shows, awaited_one_by_one, programme
from festival.models import UPCOMING, Show
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from .conftest import async_session


def _tickets(show: Show) -> int:
    return len(show.tickets)


@pytest.fixture
def shows(session: Session) -> list[Show]:
    return list(session.scalars(UPCOMING))


def test_silent_loop_in_a_test(session: Session) -> None:
    for title in ("Play 1.1", "Play 2.1", "Play 3.1", "Play 4.1"):
        assert Shows(session).by_title(title)


def test_silent_loop_in_a_helper_of_the_suite(shows: list[Show]) -> None:
    assert [_tickets(show) for show in shows] == [2] * 8


def test_silent_check_after_each_step(session: Session) -> None:
    for number in range(1, 6):
        assert session.scalar(select(Show.title).where(Show.id == number))


def test_found_loop_of_the_application(session: Session) -> None:
    assert programme(session)


def test_found_loop_of_the_application_in_each_pass(session: Session) -> None:
    for _ in range(4):
        programme(session)
        session.expire_all()


def _three_at_once(work: Callable[[AsyncSession], Any]) -> None:
    """The same function three times, each with a session of its own."""

    async def once() -> None:
        async with async_session() as session:
            await work(session)

    async def main() -> None:
        await asyncio.gather(once(), once(), once())

    asyncio.run(main())


def test_silent_three_at_once() -> None:
    _three_at_once(awaited_attribute_of_one_object)


def test_found_loop_of_the_application_three_at_once() -> None:
    _three_at_once(awaited_one_by_one)
