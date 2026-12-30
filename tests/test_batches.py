"""Paging and chunked loads repeat a statement on purpose.

Each shape that is left alone here sits next to the loop it resembles, which has
to stay a finding: telling the two apart is the whole point.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pytest
from sqlalchemy import Engine, bindparam, create_engine, or_, select, text, tuple_
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.pool import StaticPool

from queryspy import record

from .conftest import Address, Base, User

ROWS = 120


@pytest.fixture
def many() -> Iterator[Session]:
    """120 users with one address each, ids from 1."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            User(id=n, name=f"u{n:03}", bio="", addresses=[Address(id=n, email=f"{n % 7}")])
            for n in range(1, ROWS + 1)
        )
        session.commit()
        session.expunge_all()
        yield session
    engine.dispose()


def _counts(session: Session, statements: Sequence[Any]) -> list[int]:
    """The findings' counts for these statements, each run once in a loop."""
    with record() as spy:
        for statement in statements:
            session.execute(statement).all()
    return [finding.count for finding in spy.findings()]


def _page(size: int, offset: int) -> Any:
    return select(User.id).order_by(User.id).limit(size).offset(offset)


def _after(key: Any, size: int = 10) -> Any:
    return select(User.id).where(User.id > key).order_by(User.id).limit(size)


def _named_after(key: str) -> Any:
    return select(User.name).where(User.name > key).order_by(User.name).limit(10)


def _in(keys: Sequence[int]) -> Any:
    return select(User.name).where(User.id.in_(keys))


DELIBERATE = {
    "offset pages": [_page(10, n) for n in (0, 10, 20, 30)],
    "offset pages, last to first": [_page(10, n) for n in (30, 20, 10)],
    "pages of two": [_page(2, n) for n in (0, 2, 4)],
    "pages by key": [_after(n) for n in (0, 10, 20, 24)],
    "pages by key, last to first": [
        select(User.id).where(User.id < n).order_by(User.id.desc()).limit(10) for n in (99, 89, 79)
    ],
    "pages by a key that is not a number": [_named_after(k) for k in ("u000", "u010", "u020")],
    "the bound written first": [
        select(User.id).where(bindparam(None, n) < User.id).limit(10) for n in (0, 10, 20)
    ],
    "pages of one user's rows": [
        select(Address.id).where(Address.user_id == 5).limit(10).offset(n) for n in (0, 10, 20)
    ],
    "chunks of one list": [_in(range(1, 51)), _in(range(51, 101)), _in(range(101, 121))],
    "chunks, the short one first": [_in(range(101, 121)), _in(range(1, 51)), _in(range(51, 101))],
    "one chunk and the rest": [_in(range(1, 51)), _in(range(51, 61))],
    "chunks of one list that the query names twice": [
        select(Address.id).where(or_(Address.id.in_(keys), Address.user_id.in_(keys)))
        for keys in (range(1, 51), range(51, 101), range(101, 121))
    ],
    "chunks of composite keys": [
        select(User.id).where(tuple_(User.id, User.name).in_([(n, "x") for n in ids]))
        for ids in (range(1, 51), range(51, 101))
    ],
}

LOOPS = {
    "the first page for every user": [
        select(Address.id).where(Address.user_id == n).limit(10).offset(0) for n in (1, 2, 3)
    ],
    "one row at a time": [_page(1, n) for n in (0, 1, 2)],
    "pages that overlap": [_page(10, n) for n in (0, 1, 2, 3)],
    "pages that overlap, further in": [_page(10, n) for n in (20, 21, 22, 23)],
    "pages that overlap after the first": [_page(10, n) for n in (0, 10, 11, 30)],
    "the last page twice": [_page(10, n) for n in (0, 10, 10)],
    "the last page twice, backwards": [_page(10, n) for n in (20, 10, 10)],
    "the same page again and again": [_page(10, 0)] * 3,
    "back and forth": [_page(10, n) for n in (0, 10, 0, 10)],
    "the neighbours of every row": [_after(n) for n in (1, 2, 3, 4)],
    "another size every time": [_page(size, size) for size in (10, 20, 30)],
    "the page moves with the item": [
        select(User.id).where(User.id > n).limit(10).offset(n * 10) for n in (1, 2, 3)
    ],
    "pages of another list every time": [
        select(User.id).where(User.id.in_([n, n + 1])).limit(10).offset(n * 10) for n in (1, 2, 3)
    ],
    "a range per item, with no page size": [select(User.id).where(User.id > n) for n in (1, 50)],
    "two bounds that both move": [
        select(User.id).where(User.id > n, User.id < n + 90).limit(10) for n in (0, 10, 20)
    ],
    "a few keys per item": [_in([1, 2]), _in([3, 4]), _in([5, 6])],
    "chunks that share a key": [_in(range(1, 51)), _in(range(50, 100))],
    "lists of any length": [_in(range(1, 61)), _in(range(61, 81)), _in(range(81, 91))],
    "chunks filtered by an item": [
        _in(range(1, 51)).where(User.name == "a"),
        _in(range(51, 101)).where(User.name == "b"),
    ],
    "chunks, each from another key": [
        _in(range(1, 51)).where(User.id > 1),
        _in(range(51, 101)).where(User.id > 2),
    ],
    "two lists that both change": [
        _in(range(n, n + 50)).where(User.id.in_(range(n + 1, n + 51))) for n in (1, 51)
    ],
    "text says nothing about its values": [
        text("SELECT id FROM user LIMIT :size OFFSET :start").bindparams(size=10, start=n)
        for n in (0, 10, 20)
    ],
}


@pytest.mark.parametrize("statements", DELIBERATE.values(), ids=DELIBERATE.keys())
def test_paging_and_chunks_are_not_a_repeat(many: Session, statements: Sequence[Any]) -> None:
    assert _counts(many, statements) == []


@pytest.mark.parametrize("statements", LOOPS.values(), ids=LOOPS.keys())
def test_a_loop_that_resembles_them_is_reported(many: Session, statements: Sequence[Any]) -> None:
    assert _counts(many, statements) == [len(statements)]


def _given(run: Callable[..., Any], starts: Sequence[Any]) -> list[int]:
    statement = select(User.id).order_by(User.id).limit(10).offset(bindparam("start"))
    with record() as spy:
        for start in starts:
            run(statement, {"start": start}).all()
    return [finding.count for finding in spy.findings()]


def test_values_passed_next_to_the_statement_are_read_too(many: Session) -> None:
    engine = many.get_bind()
    assert isinstance(engine, Engine)
    assert _given(many.execute, (0, 10, 20)) == []
    assert _given(many.execute, (0, 0, 0)) == [3]
    with engine.connect() as connection:
        assert _given(connection.execute, (0, 10, 20)) == []
        assert _given(connection.execute, (0, 0, 0)) == [3]


def test_values_that_do_not_compare_are_reported(many: Session) -> None:
    """Nothing is recognised in them, so nothing is excused, and nothing raises."""
    with record() as spy:
        for key in (5, "u010"):
            many.execute(select(User.id).where(User.id > key).limit(10)).all()
    assert [finding.count for finding in spy.findings()] == [2]


def test_the_loader_s_own_batches_are_not_a_repeat(many: Session) -> None:
    """``selectinload`` splits more than 500 parents into several statements, and
    two relationships to one table load it with the same text."""
    many.add_all(User(id=n, name="x", bio="") for n in range(1001, 2101))
    many.commit()
    with record() as spy:
        many.scalars(select(User).options(selectinload(User.addresses))).all()
    assert spy.query_count > 2
    assert spy.findings() == []
