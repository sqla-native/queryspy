"""FastAPI reads the objects of a route in ways of its own."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, encoders
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, ForeignKey, Text, create_engine, select
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    selectinload,
)
from sqlalchemy.pool import StaticPool
from starlette.testclient import TestClient

from queryspy import _reads, record
from queryspy._recorder import listeners_installed


class Base(DeclarativeBase):
    pass


class Album(Base):
    __tablename__ = "album"
    id: Mapped[int] = mapped_column(primary_key=True)
    notes: Mapped[str] = mapped_column(Text)
    songs: Mapped[list[Song]] = relationship()


class Song(Base):
    __tablename__ = "song"
    id: Mapped[int] = mapped_column(primary_key=True)
    album_id: Mapped[int] = mapped_column(ForeignKey("album.id"))


class AlbumOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int


class FullAlbumOut(AlbumOut):
    notes: str
    songs: list[AlbumOut]


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(Album(notes="long", songs=[Song(), Song()]) for _ in range(3))
        session.commit()
    yield engine
    engine.dispose()


def _app(engine: Engine) -> FastAPI:
    app = FastAPI()

    def albums() -> Any:
        with Session(engine) as session:
            query = select(Album).options(selectinload(Album.songs))
            return session.scalars(query).all()

    app.get("/as-they-are", response_model=None)(albums)
    app.get("/ids", response_model=list[AlbumOut])(albums)
    app.get("/full", response_model=list[FullAlbumOut])(albums)
    app.get("/one", response_model=None)(lambda: albums()[0])
    return app


UNREAD = ["Album.notes", "Album.songs"]


@pytest.mark.parametrize(
    ("path", "unread"), [("/as-they-are", []), ("/full", []), ("/ids", UNREAD), ("/one", [])]
)
def test_what_a_route_returns(engine: Engine, path: str, unread: list[str]) -> None:
    with record(kinds="unused_column,unused_eager_load") as spy:
        response = TestClient(_app(engine)).get(path)
    assert response.status_code == 200
    assert response.json()
    assert sorted(finding.label for finding in spy.findings()) == unread
    assert not listeners_installed()
    assert not hasattr(encoders, "vars")


def test_only_for_these_kinds() -> None:
    with record():
        assert not hasattr(encoders, "vars")
    with record(kinds="unused_column"):
        assert encoders.vars is _reads._vars
        assert listeners_installed()


def test_an_encoder_imported_later_is_hooked_by_the_next_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with record(kinds="unused_column"):
        with monkeypatch.context() as patch:
            patch.delitem(sys.modules, "fastapi.encoders")
            with record(kinds="unused_column"):
                pass
        delattr(encoders, "vars")
        with record(kinds="unused_column"):
            assert hasattr(encoders, "vars")
    assert not hasattr(encoders, "vars")


def test_what_somebody_else_put_there_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    def theirs(obj: Any) -> Any:
        return obj

    monkeypatch.setattr(encoders, "vars", theirs, raising=False)
    with record(kinds="unused_column"):
        assert encoders.vars is theirs
    assert encoders.vars is theirs


def test_an_object_that_is_not_mapped() -> None:
    class Plain:
        def __init__(self) -> None:
            self.name = "x"

    with record(kinds="unused_column"):
        assert encoders.jsonable_encoder([Plain()]) == [{"name": "x"}]
