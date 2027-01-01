"""The fix is named by the shape of the query, so that it can be pasted and not only read."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

import pytest
from sqlalchemy import (
    ForeignKey,
    bindparam,
    create_engine,
    exists,
    func,
    insert,
    literal,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert as upsert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, aliased, mapped_column
from sqlalchemy.pool import StaticPool

from queryspy import record
from queryspy._detect import Finding
from queryspy._hints import hint_for

from .conftest import Address, Team, User

Work = Callable[[Session], object]
IDS = (1, 2, 3)


def _refresh_each(session: Session, names: list[str] | None = None) -> None:
    for user in session.scalars(select(User)).all():
        session.refresh(user, names)


def _read_after_a_commit(session: Session) -> None:
    users = session.scalars(select(User)).all()
    session.commit()
    assert [user.name for user in users]


ADVICE: dict[str, tuple[Work, str]] = {
    "a lookup": (
        lambda session: [session.get(User, n) for n in IDS],
        "fetch User in one statement - e.g. select(...).where(user.id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by another column, with a value in the text": (
        lambda session: [
            session.execute(text(f"SELECT id FROM address WHERE user_id = {n}")).all() for n in IDS
        ],
        "fetch the rows in one statement - e.g. select(...).where(user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a value in one dict that is filled again": (
        lambda session: [
            session.execute(text("SELECT id FROM address WHERE user_id = :n"), given).all()
            for given in [{"n": 0}]
            for n in IDS
            if given.update(n=n) is None
        ],
        "fetch the rows in one statement - e.g. select(...).where(user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a parameter in one dict that is filled again": (
        lambda session: [
            session.scalars(select(Address).where(Address.user_id == bindparam("n")), given).all()
            for given in [{"n": 0}]
            for n in IDS
            if given.update(n=n) is None
        ],
        "fetch Address in one statement - e.g. select(...).where(address.user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a value that changes and one that does not": (
        lambda session: [
            session.execute(
                text("SELECT id FROM address WHERE user_id = :n AND email = 'x'"), {"n": n}
            ).all()
            for n in IDS
        ],
        "fetch the rows in one statement - e.g. select(...).where(user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a column of an alias": (
        lambda session: [
            session.scalars(select(other).where(other.user_id == n)).all()
            for other in [aliased(Address)]
            for n in IDS
        ],
        "fetch Address in one statement - e.g. select(...).where(address.user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a column of a subquery without a name": (
        lambda session: [
            session.execute(select(counts).where(counts.c.user_id == n)).all()
            for counts in [select(Address.user_id).distinct().subquery()]
            for n in IDS
        ],
        "fetch Address in one statement - e.g. select(...).where(user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "a running total of each": (
        lambda session: [
            session.execute(
                text("SELECT count(*) OVER (ORDER BY id) FROM address WHERE user_id = :n"),
                {"n": n},
            ).all()
            for n in IDS
        ],
        "fetch the rows in one statement - e.g. select(...).where(user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "a count since a moment of its own": (
        lambda session: [
            session.scalar(
                select(func.count(Address.id)).where(Address.user_id == n, Address.id > 9 - n)
            )
            for n in IDS
        ],
        "ask for all of them in one query, as one func.count(...).filter(...) for each",
    ),
    "a count since a moment of its own, in text": (
        lambda session: [
            session.scalar(
                text("SELECT count(*) FROM address WHERE user_id = :n AND id > :last"),
                {"n": n, "last": 9 - n},
            )
            for n in IDS
        ],
        "ask for all of them in one query, as one func.count(...).filter(...) for each",
    ),
    "by one of two columns": (
        lambda session: [
            session.scalars(
                select(User).where(User.name != "x", User.bio == "", User.id == n)
            ).all()
            for n in IDS
        ],
        "fetch User in one statement - e.g. select(...).where(user.id.in_(ids)) - "
        "instead of one query per item",
    ),
    "by one of two columns, in text": (
        lambda session: [
            session.execute(
                text(f"SELECT id FROM address WHERE email = '{n}' AND user_id = :n"), {"n": 1}
            ).all()
            for n in IDS
        ],
        "fetch the rows in one statement - e.g. select(...).where(email.in_(ids)) - "
        "instead of one query per item",
    ),
    "by a column of the table that is joined": (
        lambda session: [
            session.scalars(select(Address.id).join(User).where(User.name == f"u{n}")).all()
            for n in IDS
        ],
        "fetch Address in one statement - e.g. select(...).where(user.name.in_(ids)) - "
        "instead of one query per item",
    ),
    "a sum that is never empty": (
        lambda session: [
            session.scalar(
                select(func.coalesce(func.sum(Address.id), 0)).where(Address.user_id == n)
            )
            for n in IDS
        ],
        "ask for all of them in one query: select(address.user_id, func.sum(...))"
        ".where(address.user_id.in_(ids)).group_by(address.user_id)",
    ),
    "by two columns": (
        lambda session: [
            session.scalars(select(User).where(User.id == n, User.name == f"u{n}")).all()
            for n in IDS
        ],
        "fetch User in one statement - e.g. select(...).where(...id.in_(ids)) - "
        "instead of one query per item",
    ),
    "the same every time": (
        lambda session: [session.scalar(select(User.name).where(User.id == 1)) for _ in IDS],
        "it had the same values every time: run it once, before the loop, and hand the answer on",
    ),
    "a count": (
        lambda session: [
            session.scalar(select(func.count()).where(Address.user_id == n)) for n in IDS
        ],
        "ask for all of them in one query: select(address.user_id, func.count(...))"
        ".where(address.user_id.in_(ids)).group_by(address.user_id)",
    ),
    "the largest of a range": (
        lambda session: [
            session.scalar(select(func.max(User.id)).where(User.id > n, User.id < n + 9))
            for n in IDS
        ],
        "ask for all of them in one query, as one func.max(...).filter(...) for each",
    ),
    "a count of each group": (
        lambda session: [
            session.execute(
                select(func.count(Address.id)).where(Address.user_id == n).group_by(Address.email)
            ).all()
            for n in IDS
        ],
        "fetch Address in one statement - e.g. select(...).where(address.user_id.in_(ids)) - "
        "instead of one query per item",
    ),
    "whether there is one": (
        lambda session: [session.scalar(select(exists().where(Address.user_id == n))) for n in IDS],
        "ask once which have any: select(address.user_id).where(address.user_id.in_(ids))"
        ".distinct()",
    ),
    "the newest of each": (
        lambda session: [
            session.scalars(
                select(Address).where(Address.user_id == n).order_by(Address.id.desc()).limit(1)
            ).all()
            for n in IDS
        ],
        "number the rows of each in one query, func.row_number().over(partition_by="
        "address.user_id, order_by=...), and keep the first ones",
    ),
    "one row, with a limit for nothing": (
        lambda session: [
            session.scalars(select(User.name).where(User.id == n).limit(1)).all() for n in IDS
        ],
        "fetch User in one statement - e.g. select(...).where(user.id.in_(ids)) - "
        "instead of one query per item",
    ),
    "a refresh": (
        _refresh_each,
        "if User is read after a commit, use sessionmaker(expire_on_commit=False); if the code "
        "calls session.refresh(), read the rows again in one query with "
        ".execution_options(populate_existing=True)",
    ),
    "read after a commit": (
        _read_after_a_commit,
        "if User is read after a commit, use sessionmaker(expire_on_commit=False); if the code "
        "calls session.refresh(), read the rows again in one query with "
        ".execution_options(populate_existing=True)",
    ),
    "a refresh of a relationship": (
        lambda session: _refresh_each(session, ["addresses"]),
        "session.refresh() with the name of a relationship loads it for one User: load it with "
        "the query, .options(selectinload(User.<the relationship>))",
    ),
    "a deferred column": (
        lambda session: [user.bio for user in session.scalars(select(User)).all()],
        "if User defers this column, load it with .options(undefer(...)); if these are refreshes "
        "after a commit, use sessionmaker(expire_on_commit=False); if the database fills it in on "
        "each write, set eager_defaults=True in __mapper_args__",
    ),
    "an upsert": (
        lambda session: [
            session.execute(upsert(Team).values(id=n, name="x").on_conflict_do_nothing())
            for n in IDS
        ],
        "write the rows together: session.execute(statement, rows), with the same upsert",
    ),
    "a copy": (
        lambda session: [
            session.execute(
                insert(Team).from_select(["name"], select(User.name).where(User.id == n))
            )
            for n in IDS
        ],
        "copy them together: one insert(...).from_select(...) for all of the items",
    ),
    "a row with a function in it": (
        lambda session: [
            session.execute(insert(Team).values(name=func.upper(literal(f"x{n}")))) for n in IDS
        ],
        "write the rows together: session.add_all(...) and one flush, or "
        "session.execute(insert(...), rows)",
    ),
}


@pytest.mark.parametrize(("work", "advice"), ADVICE.values(), ids=ADVICE)
def test_the_fix_for_a_shape(session: Session, work: Work, advice: str) -> None:
    with record(kinds="write_loop") as spy:
        work(session)
    assert [hint_for(finding) for finding in spy.findings()] == [advice]


def test_the_columns_of_a_subclass() -> None:
    class Models(DeclarativeBase):
        pass

    class Animal(Models):
        __tablename__ = "animal"
        id: Mapped[int] = mapped_column(primary_key=True)
        kind: Mapped[str]
        __mapper_args__: ClassVar = {"polymorphic_on": "kind", "polymorphic_identity": "animal"}

    class Dog(Animal):
        __tablename__ = "dog"
        id: Mapped[int] = mapped_column(ForeignKey("animal.id"), primary_key=True)
        tricks: Mapped[int]
        __mapper_args__: ClassVar = {"polymorphic_identity": "dog"}

    engine = create_engine("sqlite://", poolclass=StaticPool)
    Models.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(Dog(tricks=n) for n in IDS)
        session.commit()
        session.expunge_all()
        with record() as spy:
            animals = session.scalars(select(Animal)).all()
            assert [animal.tricks for animal in animals if isinstance(animal, Dog)] == [*IDS]
    engine.dispose()
    assert [hint_for(finding) for finding in spy.findings()] == [
        "Dog has columns in a table of its own: load them with the query, "
        ".options(selectin_polymorphic(<the base class>, [Dog]))"
    ]


def test_the_rows_of_an_array_are_sent_together() -> None:
    sql = "INSERT INTO team (name) SELECT * FROM unnest(:names)"
    finding = Finding("write_loop", "INSERT team", 3, sql, None)
    assert hint_for(finding) == (
        "send the rows together: one statement, with arrays that hold all of the items"
    )
