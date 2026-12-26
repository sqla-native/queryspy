"""``refresh()`` loads one object because the caller asked for that object."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import ForeignKey, create_engine, select
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    immediateload,
    mapped_column,
    relationship,
)

from queryspy import Recorder, record

from .conftest import Member, Team, User


def _kinds(spy: Recorder) -> list[tuple[str, int]]:
    return [(finding.kind, finding.count) for finding in spy.findings()]


def _create(session: Session, name: str) -> Team:
    team = Team(name=name)
    session.add(team)
    session.flush()
    session.refresh(team)
    return team


def test_reading_back_each_write_is_not_a_finding(session: Session) -> None:
    """A repository that refreshes what it saves asks once per save."""
    with record() as spy:
        teams = [_create(session, name) for name in ("a", "b", "c")]
        for team in teams:
            team.name += "!"
            session.flush()
            session.refresh(team)
    assert spy.findings() == []


def _never_written(session: Session) -> None:
    for team in session.scalars(select(Team)).all():
        session.refresh(team)


def _written_together(session: Session) -> None:
    teams = [Team(name=name) for name in ("a", "b", "c")]
    session.add_all(teams)
    session.flush()
    for team in teams:
        session.refresh(team)


def _refreshed_again(session: Session) -> None:
    team = _create(session, "a")
    for _ in range(3):
        session.refresh(team)


def _written_without_a_change(session: Session) -> None:
    for team in session.scalars(select(Team)).all():
        team.name = str(team.name)
        session.flush()
        session.refresh(team)


@pytest.mark.parametrize(
    "work", [_never_written, _written_together, _refreshed_again, _written_without_a_change]
)
def test_any_other_loop_of_refreshes_is_reported(
    session: Session, work: Callable[[Session], None]
) -> None:
    with record() as spy:
        work(session)
    assert _kinds(spy) == [("column_load", 3)]


def test_an_eager_relationship_reloaded_with_its_object_is_not_a_lazy_load(
    session: Session,
) -> None:
    """SQLAlchemy marks it as one, and no loader option would change it: the
    mapping already says ``selectin``. The refreshes themselves are reported."""
    with record() as spy:
        for team in session.scalars(select(Team)).all():
            session.refresh(team, ["members"])
    assert _kinds(spy) == [("column_load", 3)]


def test_what_an_eager_load_brings_in_is_not_what_was_refreshed() -> None:
    """The refreshed object asked for its rooms once. Each room asking for its
    chairs is one query per room, by the mapping's own ``lazy="immediate"``."""

    class Model(DeclarativeBase):
        id: Mapped[int] = mapped_column(primary_key=True)

    class Chair(Model):
        __tablename__ = "chair"
        room_id: Mapped[int] = mapped_column(ForeignKey("room.id"))

    class Room(Model):
        __tablename__ = "room"
        house_id: Mapped[int] = mapped_column(ForeignKey("house.id"))
        chairs: Mapped[list[Chair]] = relationship(Chair, lazy="immediate")

    class House(Model):
        __tablename__ = "house"
        rooms: Mapped[list[Room]] = relationship(Room, lazy="selectin")

    engine = create_engine("sqlite://")
    Model.metadata.create_all(engine)
    with Session(engine) as session:
        house = House(rooms=[Room(), Room(), Room()])
        session.add(house)
        session.commit()
        with record() as spy:
            session.refresh(house)
    engine.dispose()
    assert _kinds(spy) == [("lazy_load", 3)]


def test_a_lazy_load_is_still_one_next_to_a_refresh(session: Session) -> None:
    with record() as spy:
        for user in session.scalars(select(User)).all():
            session.refresh(user)
            list(user.addresses)
    assert sorted(_kinds(spy)) == [("column_load", 3), ("lazy_load", 3)]


def test_immediateload_runs_one_query_per_parent(session: Session) -> None:
    """The same loader without a refresh is an N+1 the options asked for."""
    with record() as spy:
        session.scalars(select(User).options(immediateload(User.addresses))).all()
    assert _kinds(spy) == [("lazy_load", 3)]


def test_a_write_before_the_window_changes_nothing(session: Session) -> None:
    session.add(Team(name="a", members=[Member(handle="m")]))
    session.commit()
    with record() as spy:
        for team in session.scalars(select(Team)).all():
            session.refresh(team)
    assert _kinds(spy) == [("column_load", 4)]
