"""``refresh()`` loads one object because the caller asked for that object."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import ForeignKey, create_engine, event, select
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


def _change(user: User) -> str:
    """One read. SQLAlchemy writes the new name before it, and for that it has to load the
    expired user once more."""
    user.name = "changed"
    return user.bio


def _expired(session: Session) -> list[User]:
    users = list(session.scalars(select(User)))
    session.commit()
    return users


def test_an_object_loaded_again_for_the_flush_of_its_own_load(session: Session) -> None:
    first, *_ = _expired(session)
    with record() as spy:
        _change(first)
    assert [record.is_column_load for record in spy.orm_records] == [True]
    assert spy.findings() == []


def _each_object(session: Session, users: list[User]) -> None:
    for user in users[:2]:
        _change(user)


def _one_object_after_each_commit(session: Session, users: list[User]) -> None:
    for _ in range(2):
        _change(users[0])
        session.commit()


def _others_in_the_flush(session: Session, users: list[User]) -> None:
    """The flush that the read of one starts has to load two others."""
    first, *others = users
    for user in others[:2]:
        user.name = "changed"
    assert first.bio is not None


@pytest.mark.parametrize(
    "work", [_each_object, _one_object_after_each_commit, _others_in_the_flush]
)
def test_a_loop_of_loads_with_a_flush_in_each_is_reported(
    session: Session, work: Callable[[Session, list[User]], None]
) -> None:
    users = _expired(session)
    with record() as spy:
        work(session, users)
    assert [kind for kind, _ in _kinds(spy)] == ["column_load"]


def test_a_listener_that_loads_the_object_again_and_again(session: Session) -> None:
    """Only the one load that SQLAlchemy needs for the flush is left out."""
    first, *_ = _expired(session)

    def refresh_it(session: Session, context: object, instances: object) -> None:
        for _ in range(3):
            session.refresh(first, ["name"])

    first.name = "changed"
    event.listen(session, "before_flush", refresh_it)
    with record() as spy:
        assert first.bio is not None
    assert {kind for kind, _ in _kinds(spy)} == {"column_load"}


def test_a_read_and_a_later_flush_are_two_loads(session: Session) -> None:
    first, *_ = _expired(session)
    with record() as spy:
        assert first.bio is not None
        session.commit()
        first.name = "changed"
        session.flush()
    assert [record.is_column_load for record in spy.orm_records] == [True, True]


def test_a_load_in_the_flush_of_one_that_is_left_out(session: Session) -> None:
    """In the second round the read is that of a write, so it is not in the records, and
    only the load inside it says that there was a second round. The commit has one more."""
    first, *_ = _expired(session)
    with record() as spy:
        for turn in range(2):
            session.commit()
            if turn:
                first.name = "a"
                session.commit()
                first.name = "b"
            assert first.bio is not None
    assert _kinds(spy) == [("column_load", 3)]
