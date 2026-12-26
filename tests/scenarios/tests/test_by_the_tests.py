"""Repeats that a test asks for. What each one should give is in its name."""

from __future__ import annotations

import pytest
from festival.mistakes import Shows, programme
from festival.models import UPCOMING, Show
from sqlalchemy import select
from sqlalchemy.orm import Session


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
