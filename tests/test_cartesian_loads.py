"""Two collections joined into one query multiply its rows."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import ForeignKey, create_engine, insert, select, text
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    contains_eager,
    joinedload,
    lazyload,
    mapped_column,
    relationship,
    selectinload,
)

from queryspy import CartesianRecord, Finding, ignore, record, render_finding
from queryspy._cartesian import joined_side_by_side


class Base(DeclarativeBase):
    id: Mapped[int] = mapped_column(primary_key=True)


class Author(Base):
    __tablename__ = "author"
    books: Mapped[list[Book]] = relationship(back_populates="author")
    links: Mapped[list[Link]] = relationship()


class Book(Base):
    __tablename__ = "book"
    author_id: Mapped[int] = mapped_column(ForeignKey("author.id"))
    author: Mapped[Author] = relationship(back_populates="books")
    pages: Mapped[list[Page]] = relationship()
    reviews: Mapped[list[Review]] = relationship()


class Link(Base):
    __tablename__ = "link"
    author_id: Mapped[int] = mapped_column(ForeignKey("author.id"))


class Page(Base):
    __tablename__ = "page"
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"))


class Review(Base):
    __tablename__ = "review"
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"))


class Project(Base):
    __tablename__ = "project"
    members: Mapped[list[Member]] = relationship(lazy="joined")
    tasks: Mapped[list[Task]] = relationship(lazy="joined")


class Member(Base):
    __tablename__ = "member"
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))


class Task(Base):
    __tablename__ = "task"
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id"))


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Author(books=[Book(pages=[Page()], reviews=[Review()])], links=[Link()]))
        session.add(Project())
        session.commit()
        session.expunge_all()
        yield session
    engine.dispose()


def _labels(session: Session, statement: Any) -> list[str]:
    with record(cartesian_loads=True) as spy:
        session.execute(statement).unique().all()
    assert all(finding.kind == "cartesian_load" for finding in spy.findings())
    return [finding.label for finding in spy.findings()]


BOTH = (joinedload(Author.links), joinedload(Author.books))

PRODUCTS = {
    "two options": (select(Author).options(*BOTH), "Author.books + Author.links"),
    "limited": (select(Author).options(*BOTH).limit(2), "Author.books + Author.links"),
    "the mapping's own joins": (select(Project), "Project.members + Project.tasks"),
    "inside a selectinload": (
        select(Author).options(
            selectinload(Author.books).options(joinedload(Book.pages), joinedload(Book.reviews))
        ),
        "Book.pages + Book.reviews",
    ),
    "below one joined collection": (
        select(Author).options(
            joinedload(Author.books).options(joinedload(Book.pages), joinedload(Book.reviews))
        ),
        "Book.pages + Book.reviews",
    ),
    "through a scalar": (
        select(Book).options(
            joinedload(Book.author).joinedload(Author.links), joinedload(Book.pages)
        ),
        "Author.links + Book.pages",
    ),
    "a chain next to a collection": (
        select(Author).options(
            joinedload(Author.books).joinedload(Book.pages), joinedload(Author.links)
        ),
        "Author.books + Author.links",
    ),
}

FINE = {
    "one collection": select(Author).options(joinedload(Author.books)),
    "a chain": select(Author).options(joinedload(Author.books).joinedload(Book.pages)),
    "a chain through a scalar": select(Book).options(
        joinedload(Book.author).joinedload(Author.links)
    ),
    "a collection and a scalar": select(Book).options(
        joinedload(Book.author), joinedload(Book.pages)
    ),
    "the fix": select(Author).options(joinedload(Author.books), selectinload(Author.links)),
    "joins the query wrote itself": select(Author)
    .join(Author.books)
    .join(Author.links)
    .options(contains_eager(Author.books), contains_eager(Author.links)),
    "the mapping's joins switched off": select(Project).options(lazyload("*")),
    "columns": select(Project.id),
    "Core": select(Author.__table__),
    "text": text("SELECT id FROM author"),
}


@pytest.mark.parametrize(("statement", "label"), PRODUCTS.values(), ids=PRODUCTS.keys())
def test_collections_side_by_side_are_reported(db: Session, statement: Any, label: str) -> None:
    assert _labels(db, statement) == [label]


@pytest.mark.parametrize("statement", FINE.values(), ids=FINE.keys())
def test_what_does_not_multiply_is_not(db: Session, statement: Any) -> None:
    assert _labels(db, statement) == []


def test_one_finding_per_place(db: Session) -> None:
    """Reported the first time, and once however often the place runs again, also
    when SQLAlchemy takes the statement from its cache."""

    def elsewhere() -> None:
        db.get(Project, 1, populate_existing=True)

    db.scalars(select(Project)).unique().all()
    with record(cartesian_loads=True) as spy:
        for _ in range(3):
            db.scalars(select(Project)).unique().all()
        elsewhere()
    found = [finding for finding in spy.findings() if finding.kind == "cartesian_load"]
    assert [(finding.count, finding.frame.function) for finding in found] == [  # type: ignore[union-attr]
        (3, "test_one_finding_per_place"),
        (1, "elsewhere"),
    ]
    assert isinstance(spy.cartesian_records[0], CartesianRecord)


def test_the_report_says_what_to_change(db: Session) -> None:
    with record(cartesian_loads=True) as spy:
        db.scalars(select(Author).options(*BOTH)).unique().all()
    (finding,) = spy.findings()
    text = render_finding(finding)
    assert text.startswith(
        "cartesian load: Author.books + Author.links joined side by side in one query (1x)"
    )
    assert "fix: load Author.links with selectinload() instead of joinedload()" in text
    assert finding.sql.startswith("SELECT author.id")
    assert " FROM author LEFT OUTER JOIN " in finding.sql


def test_every_collection_but_the_first_is_named_in_the_fix() -> None:
    finding = Finding("cartesian_load", "A.x + A.y + A.z", 1, "SELECT 1", None)
    assert "fix: load A.y and A.z with selectinload()" in render_finding(finding)


def test_off_unless_asked_for(db: Session) -> None:
    with record() as spy:
        db.scalars(select(Project)).unique().all()
    assert spy.findings() == []


def test_a_narrowed_window_does_not_claim_it(db: Session) -> None:
    with record(session=db, cartesian_loads=True) as spy:
        db.scalars(select(Project)).unique().all()
    assert spy.findings() == []


def test_an_ignored_block_is_left_out(db: Session) -> None:
    with record(cartesian_loads=True) as spy, ignore():
        db.scalars(select(Project)).unique().all()
    assert spy.findings() == []


def test_without_stacks_there_is_no_line(db: Session) -> None:
    with record(cartesian_loads=True, capture_stacks=False) as spy:
        db.scalars(select(Project)).unique().all()
    (finding,) = spy.findings()
    assert finding.frame is None


def test_a_write_has_nothing_joined(db: Session) -> None:
    with record(cartesian_loads=True) as spy:
        db.execute(insert(Project).values(id=9))
    assert spy.findings() == []


def test_an_unknown_compiled_form_is_not_a_finding() -> None:
    """The record is SQLAlchemy's own; without it there is nothing to say."""
    assert joined_side_by_side(None) is None
    assert joined_side_by_side(object()) is None
