from __future__ import annotations

from typing import Any, ClassVar

from sqlalchemy import JSON, Column, ForeignKey, ForeignKeyConstraint, Table, Text, select
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    DeclarativeBase,
    DynamicMapped,
    Mapped,
    WriteOnlyMapped,
    mapped_column,
    relationship,
)


class Base(AsyncAttrs, DeclarativeBase):
    pass


show_genre = Table(
    "show_genre",
    Base.metadata,
    Column("show_id", ForeignKey("show.id"), primary_key=True),
    Column("genre_id", ForeignKey("genre.id"), primary_key=True, index=True),
)


class Genre(Base):
    __tablename__ = "genre"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)


class Venue(Base):
    __tablename__ = "venue"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    city: Mapped[str]
    directions: Mapped[str] = mapped_column(default="", deferred=True)
    shows: Mapped[list[Show]] = relationship(back_populates="venue", order_by="Show.id")
    seats: Mapped[list[Seat]] = relationship()


class Seat(Base):
    """Known by its venue and its number, not by an id."""

    __tablename__ = "seat"

    venue_id: Mapped[int] = mapped_column(ForeignKey("venue.id"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    wheelchair: Mapped[bool] = mapped_column(default=False)


class Troupe(Base):
    __tablename__ = "troupe"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    shows: Mapped[list[Show]] = relationship(back_populates="troupe", order_by="Show.id")
    people: Mapped[list[Person]] = relationship(back_populates="troupe")

    @property
    def titles(self) -> list[str]:
        """Looks like an attribute and runs a query."""
        return [show.title for show in self.shows]


class Show(Base):
    __tablename__ = "show"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(unique=True)
    blurb: Mapped[str] = mapped_column(default="")
    troupe_id: Mapped[int] = mapped_column(ForeignKey("troupe.id"), index=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venue.id"), index=True)
    troupe: Mapped[Troupe] = relationship(back_populates="shows")
    venue: Mapped[Venue] = relationship(back_populates="shows")
    tickets: Mapped[list[Ticket]] = relationship(
        back_populates="show", cascade="all, delete-orphan", order_by="Ticket.id"
    )
    genres: Mapped[list[Genre]] = relationship(secondary=show_genre)
    reviews: Mapped[list[Review]] = relationship(back_populates="show", cascade="all")
    interviews: Mapped[list[Interview]] = relationship(cascade="all")
    ticket_codes: AssociationProxy[list[str]] = association_proxy("tickets", "code")

    def __str__(self) -> str:
        return f"{self.title} by {self.troupe.name}"

    @hybrid_property
    def sold(self) -> int:
        return len(self.tickets)


class Ticket(Base):
    __tablename__ = "ticket"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True)
    show_id: Mapped[int] = mapped_column(ForeignKey("show.id"), index=True)
    row_venue_id: Mapped[int]
    seat_number: Mapped[int]
    price: Mapped[int] = mapped_column(default=10)
    holder: Mapped[str] = mapped_column(default="")
    """Searched by name, and nobody added an index for it."""
    show: Mapped[Show] = relationship(back_populates="tickets")
    seat: Mapped[Seat] = relationship(viewonly=True)
    __table_args__ = (
        ForeignKeyConstraint(["row_venue_id", "seat_number"], ["seat.venue_id", "seat.number"]),
    )


class Review(Base):
    """A thread: a reply is a review of a review."""

    __tablename__ = "review"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    show_id: Mapped[int] = mapped_column(ForeignKey("show.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("review.id"), index=True)
    show: Mapped[Show] = relationship(back_populates="reviews")
    replies: Mapped[list[Review]] = relationship()


class Interview(Base):
    """A few lines to list, and a lot of text that comes with them."""

    __tablename__ = "interview"

    id: Mapped[int] = mapped_column(primary_key=True)
    headline: Mapped[str]
    transcript: Mapped[str] = mapped_column(Text)
    waveform: Mapped[Any] = mapped_column(JSON, deferred=True)
    show_id: Mapped[int] = mapped_column(ForeignKey("show.id"), index=True)


class Person(Base):
    __tablename__ = "person"
    __mapper_args__: ClassVar[Any] = {"polymorphic_on": "role", "polymorphic_identity": "person"}

    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str]
    name: Mapped[str]
    troupe_id: Mapped[int] = mapped_column(ForeignKey("troupe.id"), index=True)
    troupe: Mapped[Troupe] = relationship(back_populates="people")


class Actor(Person):
    __tablename__ = "actor"
    __mapper_args__: ClassVar[Any] = {"polymorphic_identity": "actor"}

    id: Mapped[int] = mapped_column(ForeignKey("person.id"), primary_key=True)
    agent: Mapped[str]


class Musician(Person):
    __tablename__ = "musician"
    __mapper_args__: ClassVar[Any] = {"polymorphic_identity": "musician"}

    id: Mapped[int] = mapped_column(ForeignKey("person.id"), primary_key=True)
    instrument: Mapped[str]


class Festival(Base):
    """Each relationship is loaded in a way of its own, chosen in the mapping."""

    __tablename__ = "festival"

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(unique=True)
    days: Mapped[list[Day]] = relationship(lazy="selectin")
    sponsors: Mapped[list[Sponsor]] = relationship(lazy="joined")
    rooms: DynamicMapped[Room] = relationship()
    notices: WriteOnlyMapped[Notice] = relationship()


class Day(Base):
    __tablename__ = "day"

    id: Mapped[int] = mapped_column(primary_key=True)
    festival_id: Mapped[int] = mapped_column(ForeignKey("festival.id"), index=True)


class Sponsor(Base):
    __tablename__ = "sponsor"

    id: Mapped[int] = mapped_column(primary_key=True)
    festival_id: Mapped[int] = mapped_column(ForeignKey("festival.id"), index=True)


class Room(Base):
    __tablename__ = "room"

    id: Mapped[int] = mapped_column(primary_key=True)
    festival_id: Mapped[int] = mapped_column(ForeignKey("festival.id"), index=True)


class Notice(Base):
    __tablename__ = "notice"

    id: Mapped[int] = mapped_column(primary_key=True)
    festival_id: Mapped[int] = mapped_column(ForeignKey("festival.id"), index=True)


def everything() -> list[Base]:
    """Four of each, so that every loop goes round often enough to be one."""
    genres = [Genre(name=name) for name in ("clown", "opera", "mime")]
    rows: list[Base] = [*genres]
    code = 0
    for n in range(1, 5):
        seats = [Seat(number=number) for number in (1, 2)]
        venue = Venue(id=n, name=f"Hall {n}", city="Porto", directions="Left", seats=seats)
        actor = Actor(name=f"Ana {n}", agent=f"Agency {n}")
        troupe = Troupe(
            id=n, name=f"Troupe {n}", people=[actor, Musician(name=f"Rui {n}", instrument="oboe")]
        )
        rows += [venue, troupe]
        for part in (1, 2):
            show = Show(
                title=f"Play {n}.{part}",
                blurb="Long text",
                venue=venue,
                troupe=troupe,
                genres=genres[:2],
            )
            for number in (1, 2):
                code += 1
                ticket = Ticket(code=f"T{code}", row_venue_id=n, seat_number=number)
                ticket.holder = f"Eva {code}"
                show.tickets.append(ticket)
            replies = [Review(text="Agreed", show=show)]
            show.interviews.append(
                Interview(headline=f"On {show.title}", transcript="Well, " * 9, waveform=[1, 2])
            )
            show.reviews.append(Review(text="Good", replies=replies))
            rows.append(show)
        rows.append(Festival(year=2020 + n, days=[Day()], sponsors=[Sponsor(), Sponsor()]))
    return rows


UPCOMING = select(Show).order_by(Show.id)
