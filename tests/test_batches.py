"""Paging and chunked loads repeat a statement on purpose.

Each shape that is left alone here sits next to the loop it resembles, which has
to stay a finding: telling the two apart is the whole point.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any

import pytest
from sqlalchemy import (
    ARRAY,
    Engine,
    Integer,
    and_,
    any_,
    bindparam,
    create_engine,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
)
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.pool import StaticPool

from queryspy import record
from queryspy._batches import batched_as, is_one_question, key_of_the_items
from queryspy._excuses import Excuse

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


def _between(low: int, high: int) -> Any:
    return select(User.name).where(User.id >= low, User.id < high)


def _after_row(user: int, key: int) -> Any:
    return select(Address.id).where(tuple_(Address.user_id, Address.id) > (user, key)).limit(10)


def _after_row_written_out(user: int, key: int) -> Any:
    """Users from the last to the first, and the addresses of each from its first."""
    later = and_(Address.user_id == user, Address.id > key)
    return select(Address.id).where(or_(Address.user_id < user, later)).limit(10)


def _starts(*starts: int | None) -> list[dict[str, Any]]:
    return [{"start": start, "size": 10} for start in starts]


def _text(rest: str, *runs: dict[str, Any]) -> list[Any]:
    """The same text once for each run, with the values it names."""
    statement = text(f"SELECT id, name FROM user {rest}")
    for name in ("ids", "same"):
        if f":{name}" in rest:
            statement = statement.bindparams(bindparam(name, expanding=True))
    return [
        statement.bindparams(**{key: value for key, value in run.items() if f":{key}" in rest})
        for run in runs
    ]


def _addresses(rest: str, *rows: tuple[int, int]) -> list[Any]:
    """Addresses in text, once after each of these rows."""
    statement = text(f"SELECT id FROM address WHERE {rest} LIMIT 10")
    return [statement.bindparams(user=user, id=key) for user, key in rows]


def _keys(keys: Iterable[object]) -> str:
    return ", ".join(map(str, keys))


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
    "chunks of composite keys": [
        select(User.id).where(tuple_(User.id, User.name).in_([(n, "x") for n in ids]))
        for ids in (range(1, 51), range(51, 101))
    ],
    "pages by two columns": [_after_row(*row) for row in ((0, 0), (1, 10), (1, 20), (2, 5))],
    "pages by two columns that end alike": [_after_row(n, 2) for n in (1, 2, 3, 4)],
    "pages by two columns that end alike, written out": [
        _after_row_written_out(n, 2) for n in (4, 3, 2, 1)
    ],
    "pages by two columns that end alike, with a limit after them": [
        _after_row(n, 2).where(Address.id < 99) for n in (1, 2, 3, 4)
    ],
    "pages by two columns, a short one at the end": [
        _after_row(*row) for row in ((0, 7), (1, 10), (1, 20), (1, 23))
    ],
    "pages by two columns, all in one group": [_after_row(1, n) for n in (0, 10, 20)],
    "pages by two columns, written out": [
        _after_row_written_out(*row) for row in ((9, 0), (9, 10), (7, 3), (2, 60))
    ],
    "ranges of keys": [_between(n, n + 40) for n in (1, 41, 81)],
    "ranges of keys, with both ends in them": [
        select(User.name).where(User.id.between(n, n + 39)) for n in (1, 41, 81)
    ],
    "ranges of keys, the last one cut short": [_between(1, 41), _between(41, 81), _between(81, 99)],
    "ranges of keys, from the last to the first": [_between(n, n + 40) for n in (81, 41, 1)],
    "ranges of keys, downwards, the last one cut short": [
        _between(81, 121),
        _between(41, 81),
        _between(11, 41),
    ],
    "ranges of two keys": [_between(n, n + 2) for n in (1, 3, 5)],
    "ranges with neither end in them": [
        select(User.name).where(User.id > n, User.id < n + 41) for n in (0, 40, 80)
    ],
    "pages of text": _text("LIMIT :size OFFSET :start", *_starts(0, 10, 20)),
    "pages of text with the numbers in it": [
        text(f"SELECT id FROM user ORDER BY id LIMIT 10 OFFSET {n}") for n in (0, 10, 20)
    ],
    "pages of text, the way MySQL has it": [
        text(f"SELECT id FROM user ORDER BY id LIMIT {n}, 10") for n in (0, 10, 20)
    ],
    "pages of text by key": _text("WHERE id > :start LIMIT 10", *_starts(0, 10, 20)),
    "pages of text by key, with no key for the first": _text(
        "WHERE :start IS NULL OR id > :start LIMIT 10", *_starts(None, 10, 20)
    ),
    "pages of text by a key that is not a number": [
        text(f"SELECT name FROM user WHERE name > '{k}' LIMIT 10") for k in ("u000", "u010")
    ],
    "pages of text by key, with a type": _text(
        "WHERE id > CAST(:start AS bigint) ORDER BY id LIMIT CAST(:size AS int)",
        *_starts(0, 10, 20),
    ),
    "pages of text by key, with a type of several words": _text(
        "WHERE id > cast( :start as numeric(10, 2) ) LIMIT 10", *_starts(0, 10, 20)
    ),
    "pages of text with a type, with no key for the first": _text(
        "WHERE CAST(:start AS int) IS NULL OR id > CAST(:start AS int) LIMIT 10",
        *_starts(None, 10, 20),
    ),
    "pages of text, with a type": _text(
        "LIMIT 10 OFFSET CAST(:start AS bigint)", *_starts(0, 10, 20)
    ),
    "chunks of one list in text, each key with a type": [
        text(
            f"SELECT id FROM user WHERE id IN "
            f"({_keys(f'CAST({n} AS int)' for n in range(start, start + 50))})"
        )
        for start in (1, 51)
    ],
    "pages of one user's rows, with a number in the text that is a key for once": [
        text(f"SELECT id FROM address WHERE id > {n} AND user_id = 10 LIMIT 10")
        for n in (0, 10, 20)
    ],
    "pages of text by two columns": _addresses(
        "(user_id, id) > (:user, :id)", (1, 60), (1, 80), (2, 5), (4, 1)
    ),
    "pages of text by two columns, with types": _addresses(
        "(user_id, id) > (CAST(:user AS int), CAST(:id AS bigint))", (1, 60), (1, 80), (2, 5)
    ),
    "pages of text by two columns that end alike": _addresses(
        "(user_id, id) > (:user, :id)", (1, 2), (2, 2), (3, 2)
    ),
    "pages of text by two columns, one group": _addresses(
        "(user_id, id) > (:user, :id)", (1, 10), (1, 20), (1, 30)
    ),
    "pages of text by two columns, written out": _addresses(
        "(user_id < :user OR (user_id = :user AND id > :id))", (9, 60), (9, 80), (7, 5), (4, 1)
    ),
    "pages of text by two columns, written out with types": _addresses(
        "user_id > CAST(:user AS int) OR (user_id = CAST(:user AS int) AND id > CAST(:id AS int))",
        (1, 60),
        (1, 80),
        (2, 5),
    ),
    "pages of text by two columns, one of them with its table for once": _addresses(
        "address.user_id > :user OR (user_id = :user AND id > :id)", (1, 60), (1, 80), (2, 5)
    ),
    "pages of text by two columns, one of them in capitals and quotes": _addresses(
        'user_id > :user OR ("USER_ID" = :user AND id > :id)', (1, 60), (1, 80), (2, 5)
    ),
    "pages of text by what a function makes of a column, written out": _addresses(
        "(abs(user_id) > :user OR (abs(user_id) = :user AND id > :id))", (1, 60), (1, 80), (2, 5)
    ),
    "pages of one user's rows, in text": _text(
        "WHERE name <> :name LIMIT 10 OFFSET :start",
        *({"name": "u5", "start": n} for n in (0, 10, 20)),
    ),
    "pages of text that says what it returns": [
        statement.columns(User.id) for statement in _text("LIMIT 10 OFFSET :start", *_starts(0, 10))
    ],
    "pages of objects written as text": [
        select(User).from_statement(statement)
        for statement in _text("LIMIT 10 OFFSET :start", *_starts(0, 10, 20))
    ],
    "chunks of one list, in text": _text(
        "WHERE id IN :ids", {"ids": list(range(1, 51))}, {"ids": list(range(51, 70))}
    ),
    "chunks of one list, written into the text": [
        text(f"SELECT id FROM user WHERE id IN ({_keys(range(start, start + 50))})")
        for start in (1, 51, 101)
    ],
    "chunks of one list, with a name for each key, and a shorter one": [
        text(
            f"SELECT id FROM user WHERE id IN ({_keys(f':k{n}' for n in range(size))})"
        ).bindparams(**{f"k{n}": start + n for n in range(size)})
        for start, size in ((1, 50), (51, 50), (101, 7))
    ],
    "chunks of one list of pairs, written into the text": [
        text(f"SELECT id FROM user WHERE (id, name) IN (VALUES {pairs})")
        for pairs in (_keys(f"({n}, 'x')" for n in range(start, start + 50)) for start in (1, 51))
    ],
    "chunks of one list of pairs, with one left": [
        text(f"SELECT id FROM user WHERE (id, name) IN (VALUES {pairs})")
        for pairs in (
            _keys(f"({n}, 'x')" for n in range(start, end))
            for start, end in ((1, 51), (51, 101), (101, 102))
        )
    ],
    "chunks of one list of pairs": [
        select(User.id).where(tuple_(User.id, User.name).in_([(n + k, "x") for k in range(50)]))
        for n in (1, 51, 101)
    ],
    "chunks of one list that the query names twice": [
        select(Address.id).where(or_(Address.id.in_(keys), Address.user_id.in_(keys)))
        for keys in (range(1, 51), range(51, 101), range(101, 121))
    ],
    "chunks of one list named twice, in text": _text(
        "WHERE id IN :ids OR length(name) IN :same",
        *({"ids": keys, "same": keys} for keys in (list(range(1, 51)), list(range(51, 70)))),
    ),
    "pages of text that start below zero": [
        text(f"SELECT id FROM user WHERE id > {n} ORDER BY id LIMIT 10") for n in (-10, 0, 10, 20)
    ],
    "ranges that start after a key": [
        select(User.name).where(User.id > n, User.id <= n + 40) for n in (0, 40, 80)
    ],
}

LOOPS = {
    "a few after each of several rows, back and forth": [
        _after_row(*row) for row in ((1, 60), (1, 80), (1, 40), (1, 60), (3, 80))
    ],
    "a few after each of several rows of one group, with a limit after them": [
        _after_row(1, n).where(Address.id < 99) for n in (10, 11, 12)
    ],
    "a limit that moves before a row that does not": [
        select(Address.id)
        .where(Address.id > n, tuple_(Address.user_id, Address.id) > (1, 2))
        .limit(10)
        for n in (1, 2, 3)
    ],
    "rows that end alike, back and forth": [_after_row(n, 2) for n in (1, 3, 2)],
    "a few after each of several rows": [
        _after_row(*row) for row in ((1, 10), (1, 11), (1, 12), (2, 5))
    ],
    "a few before each of several rows, written out": [
        _after_row_written_out(*row) for row in ((9, 10), (9, 11), (7, 3))
    ],
    "pages by two columns, going back": [
        _after_row(*row) for row in ((1, 10), (3, 5), (2, 7), (4, 1))
    ],
    "the same row again and again": [_after_row(1, 10)] * 3,
    "two limits that are no position in an order": [
        select(User.id).where(User.id > n, User.name < f"u{n}").limit(10) for n in (10, 20, 30)
    ],
    "ranges with a gap between them": [_between(n, n + 10) for n in (1, 21, 41)],
    "ranges with a gap between them, downwards": [_between(n, n + 10) for n in (41, 21, 1)],
    "ranges that go up and down": [_between(n, n + 10) for n in (11, 21, 11)],
    "ranges of what is not the key, downwards": [
        select(Address.id).where(Address.user_id >= n, Address.user_id < n + 9) for n in (19, 10, 1)
    ],
    "ranges that overlap": [_between(n, n + 30) for n in (1, 21, 41)],
    "ranges of another size each time": [_between(1, 11), _between(11, 31), _between(31, 41)],
    "a last range that is longer": [_between(1, 11), _between(11, 21), _between(21, 90)],
    "ranges that leave out the key between them": [
        select(User.name).where(User.id > n, User.id < n + 40) for n in (0, 40, 80)
    ],
    "two lower ends": [select(User.id).where(User.id > n, User.id > n + 40) for n in (0, 40, 80)],
    "ends of two columns": [
        select(Address.email).where(Address.id >= n, Address.user_id < n + 40) for n in (1, 41, 81)
    ],
    "ranges of keys, each with a list of its own": [
        _between(n, n + 40).where(User.id.in_([n, n + 1])) for n in (1, 41, 81)
    ],
    "ranges of one key": [_between(n, n + 1) for n in (1, 2, 3)],
    "ranges of what is not the key": [
        select(Address.id).where(Address.user_id >= n, Address.user_id < n + 9) for n in (1, 10, 19)
    ],
    "ranges of keys, filtered by an item": [
        _between(n, n + 40).where(User.name == f"u{n}") for n in (1, 41, 81)
    ],
    "ranges with an end that is no value": [
        select(User.id).where(User.id > n, User.id < User.id + 1) for n in (1, 41, 81)
    ],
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
    "a few keys per item, named twice": [
        select(Address.id).where(or_(Address.id.in_(keys), Address.user_id.in_(keys)))
        for keys in ([1, 2], [3, 4], [5, 6])
    ],
    "a value below zero and one above": [
        text(f"SELECT id FROM user WHERE id = {n}") for n in (-4, 5)
    ],
    "pages of text that overlap": _text("LIMIT :size OFFSET :start", *_starts(0, 5, 10, 15)),
    "text with two offsets, one of them in a string": _text(
        "WHERE id IN (SELECT id FROM user LIMIT 10 OFFSET :start) AND name <> 'OFFSET 1'",
        *_starts(0, 10, 20),
    ),
    "one row of text at a time": [text(f"SELECT id FROM user LIMIT 1 OFFSET {n}") for n in (0, 1)],
    "the same page of text": _text("LIMIT :size OFFSET :start", *_starts(0, 0, 0)),
    "the first page of text for every item": [
        text(f"SELECT id FROM user WHERE name = 'u{n}' LIMIT 10 OFFSET {n * 10}") for n in (0, 1, 2)
    ],
    "a page of text for every item": _text(
        "WHERE name = :name LIMIT 10 OFFSET :start",
        *({"name": f"u{n}", "start": n * 10} for n in range(3)),
    ),
    "a text that leaves something else out": _text("WHERE id <> :start LIMIT 10", *_starts(0, 10)),
    "text with a page inside it": [
        text(f"SELECT id FROM user WHERE id IN (SELECT id FROM user LIMIT 5) LIMIT 10 OFFSET {n}")
        for n in (0, 10, 20)
    ],
    "text with a list for every item": _text("WHERE id IN :ids", {"ids": [1, 2]}, {"ids": [3, 4]}),
    "text with a list of its own length for every item": [
        text(f"SELECT id FROM user WHERE id IN ({_keys(range(n))})") for n in (1, 2, 3)
    ],
    "text with a short list for every item, written into it": [
        text(f"SELECT id FROM user WHERE id IN ({n}, {n + 1})") for n in (1, 3, 5)
    ],
    "text with long lists that share a key": [
        text(f"SELECT id FROM user WHERE id IN ({_keys(range(start, start + 50))})")
        for start in (1, 50, 99)
    ],
    "text with a long list for every name": [
        text(f"SELECT id FROM user WHERE name = 'u{n}' AND id IN ({_keys(range(n, n + 50))})")
        for n in (0, 50, 100)
    ],
    "text that leaves out a long list for every item": [
        text(f"SELECT id FROM user WHERE id NOT IN ({_keys(range(start, start + 50))})")
        for start in (1, 51, 101)
    ],
    "text with one pair for every item": [
        text(f"SELECT id FROM user WHERE (id, name) IN (VALUES ({n}, 'x'))") for n in (1, 2, 3)
    ],
    "text with long lists that share a pair": [
        text(
            f"SELECT id FROM user WHERE (id, name) IN "
            f"(VALUES {_keys(f'({n}, 1)' for n in range(start, end))})"
        )
        for start, end in ((1, 51), (51, 101), (50, 51))
    ],
    "text with pairs of its own for every item": [
        text(f"SELECT id FROM user WHERE (id, name) IN (VALUES (:id, 'x'), ({n}, 'y'))").bindparams(
            id=n + 1
        )
        for n in (1, 3, 5)
    ],
    "text with a typed key for every item": _text(
        "WHERE id = CAST(:start AS int)", *_starts(1, 2, 3)
    ),
    "pages of text that overlap, with a type": _text(
        "WHERE id > CAST(:start AS int) LIMIT 10", *_starts(1, 2, 3, 4)
    ),
    "a few after each of several rows, in text": _addresses(
        "(user_id, id) > (:user, :id)", (1, 10), (1, 11), (1, 12), (2, 5)
    ),
    "a few after each of several rows in text, back and forth": _addresses(
        "(user_id, id) > (:user, :id)", (1, 60), (1, 80), (1, 40), (1, 60), (3, 80)
    ),
    "a few before each of several rows in text, written out": _addresses(
        "(user_id < :user OR (user_id = :user AND id > :id))", (9, 10), (9, 11), (7, 3)
    ),
    "two limits in text that are no position in an order": _addresses(
        "user_id > :user AND id < :id", (1, 20), (2, 30), (3, 40)
    ),
    "one name in text for a limit and for whose rows they are": [
        text("SELECT id FROM address WHERE id > :id AND user_id = :id LIMIT 10").bindparams(id=n)
        for n in (1, 11, 21)
    ],
    "one name in text for columns of two tables that are called the same": [
        text(
            "SELECT address.id FROM address JOIN user ON user.id > 0 "
            "WHERE address.id > :id AND user.id = :id LIMIT 10"
        ).bindparams(id=n)
        for n in (1, 11, 21)
    ],
    "one name in text for a position and for whose rows they are": _addresses(
        "(user_id > :user OR (user_id = :user AND id > :id)) AND email = :user",
        (1, 60),
        (2, 5),
        (4, 1),
    ),
    "text with no page at all": _text("WHERE id > :start", *_starts(0, 10, 20)),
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


def test_text_given_its_values_when_it_runs(many: Session) -> None:
    page = text("SELECT id FROM user ORDER BY id LIMIT 10 OFFSET :start")
    engine = many.get_bind()
    assert isinstance(engine, Engine)
    with engine.connect() as connection:
        for run in (many.execute, connection.execute):
            with record() as spy:
                for start in (0, 10, 20):
                    assert run(page, {"start": start}).all()
            assert spy.findings() == []


_IDS = bindparam("ids", expanding=True)
_BY_KEYS = text("SELECT id FROM user WHERE id IN :ids").bindparams(_IDS)

ONE_LIST: dict[str, Callable[[list[int]], tuple[Any, ...]]] = {
    "given to text": lambda keys: (_BY_KEYS, {"ids": keys}),
    "given to an expression": lambda keys: (
        select(User.id).where(User.id.in_(_IDS)),
        {"ids": keys},
    ),
    "bound to text": lambda keys: (_BY_KEYS.bindparams(ids=keys),),
    "bound to text, next to another value": lambda keys: (
        text("SELECT id FROM user WHERE id IN :ids AND bio = :bio").bindparams(_IDS, ids=keys),
        {"bio": ""},
    ),
    "in an expression": lambda keys: (select(User.id).where(User.id.in_(keys)),),
}


@pytest.mark.parametrize("on_a_connection", [False, True])
@pytest.mark.parametrize("query", ONE_LIST.values(), ids=ONE_LIST)
def test_one_list_that_is_filled_again_for_each_query(
    many: Session, query: Callable[[list[int]], tuple[Any, ...]], on_a_connection: bool
) -> None:
    """What counts is what was in it when each query ran."""
    execute = many.connection().execute if on_a_connection else many.execute

    def found(size: int) -> list[int]:
        keys: list[int] = []
        with record() as spy:
            for key in range(1, 101):
                keys.append(key)
                if len(keys) == size:
                    assert len(execute(*query(keys)).all()) == size
                    keys.clear()
        return [finding.count for finding in spy.findings()]

    assert found(50) == []
    assert found(2) == [50]


def _by_the_driver(many: Session, statements: Sequence[tuple[Any, ...]]) -> list[int]:
    with record() as spy:
        for statement in statements:
            many.connection().exec_driver_sql(*statement).all()
    return [finding.count for finding in spy.findings()]


def test_text_for_the_driver(many: Session) -> None:
    """Its values are only known when they are written into it."""
    pages = [(f"SELECT id FROM user LIMIT 10 OFFSET {n}",) for n in (0, 10, 20)]
    assert _by_the_driver(many, pages) == []
    names = ("u000", "u010", "u020")
    by_name = [(f"SELECT id FROM user WHERE name > '{name}' LIMIT 10",) for name in names]
    assert _by_the_driver(many, by_name) == []
    named = "SELECT id FROM user WHERE bio = :bio LIMIT 10 OFFSET {}"
    given = [(named.format(n), {"bio": ""}) for n in (0, 10, 20)]
    assert _by_the_driver(many, given) == []
    page = "SELECT id FROM user LIMIT 10 OFFSET ?"
    assert _by_the_driver(many, [(page, (n,)) for n in (0, 10, 20)]) == [3]


@pytest.mark.parametrize("values", [(1, 1), (1, 2), (object(), object())])
def test_one_question_has_one_set_of_values(values: tuple[Any, Any]) -> None:
    runs = [(select(User.id).where(User.id == value), None) for value in values]
    assert is_one_question(runs) is (values[0] == values[1])


class _Undecided:
    def __eq__(self, other: object) -> bool:
        raise ValueError("neither equal nor different")


KEYS_OF_ARRAYS: dict[str, Callable[[Any], Any]] = {
    "any_()": lambda keys: select(User.id).where(User.id == any_(literal(keys, ARRAY(Integer)))),
    "func.any()": lambda keys: select(User.id).where(User.id == func.any(keys)),
    "text": lambda keys: text("SELECT id FROM t WHERE id = ANY(:ids)").bindparams(ids=keys),
    "text with a type": lambda keys: text(
        "SELECT id FROM t WHERE id = ANY (CAST(:ids AS INTEGER[]))"
    ).bindparams(ids=keys),
    "text with the array in it": lambda keys: text(
        f"SELECT id FROM t WHERE id = ANY(ARRAY[{_keys(keys)}])"
    ),
    "text with a table of the array": lambda keys: text(
        "SELECT t.id FROM t JOIN unnest(:ids) AS key ON t.id = key"
    ).bindparams(ids=keys),
}

OTHER_ARRAYS: dict[str, Callable[[Any], Any]] = {
    "not equal": lambda keys: select(User.id).where(User.id != any_(literal(keys, ARRAY(Integer)))),
    "greater, in text": lambda keys: text("SELECT id FROM t WHERE id >= ANY(:ids)").bindparams(
        ids=keys
    ),
    "a function of the same row": lambda keys: select(User.id).where(User.id == func.all(keys)),
    "tags": lambda keys: text("SELECT id FROM t WHERE tags @> :ids").bindparams(ids=keys),
    "in text, left out": lambda keys: text("SELECT id FROM t WHERE id <> ALL(:ids)").bindparams(
        ids=keys
    ),
}


def _how(statement: Callable[[Any], Any], size: int, step: int) -> Excuse | None:
    """The rules alone: SQLite has no arrays. The code around does not split a list."""
    runs = [(statement(list(range(n, n + size))), None) for n in range(0, 3 * step, step)]
    return batched_as(runs, lambda: False, lambda: False, lambda: True)


@pytest.mark.parametrize("statement", KEYS_OF_ARRAYS.values(), ids=KEYS_OF_ARRAYS)
def test_chunks_in_arrays(statement: Callable[[Any], Any]) -> None:
    assert _how(statement, 50, 50) is Excuse.CHUNKS
    assert _how(statement, 3, 3) is None
    assert _how(statement, 50, 49) is None


@pytest.mark.parametrize("statement", OTHER_ARRAYS.values(), ids=OTHER_ARRAYS)
def test_an_array_for_something_else_is_no_chunk(statement: Callable[[Any], Any]) -> None:
    assert _how(statement, 50, 50) is None


def test_values_that_cannot_be_compared_are_not_one_question() -> None:
    statement = text("SELECT id FROM user WHERE id = :id")
    assert not is_one_question([(statement, {"id": _Undecided()}), (statement, {"id": 1})])
    assert not is_one_question([("SELECT ?", None)] * 2)


def test_the_column_that_says_whose_rows_a_run_wants() -> None:
    lookup = text("SELECT id FROM user WHERE name = 'x' AND id = :id")
    runs = [(lookup, {"id": n}) for n in (1, 2, 2)]
    assert key_of_the_items(runs) == "id"
    assert key_of_the_items(runs[1:]) is None
    assert key_of_the_items([]) is None
    # One of them compares something more, or a value that cannot be compared.
    assert key_of_the_items([*runs, (text("SELECT id FROM user WHERE id = 1"), None)]) is None
    assert key_of_the_items([(lookup, {"id": _Undecided()}), (lookup, {"id": 1})]) is None


@pytest.mark.parametrize(
    "value",
    [
        r":last\:\:bigint",
        r"(:last)\:\:bigint",
        r"( :last ) \:\: bigint",
        r":last\:\:double precision",
        r":last\:\:numeric(10, 2)",
        r":last\:\:timestamp(3) with time zone",
        "CAST(:last AS timestamp(3) with time zone)",
        'CAST(:last AS app."key")',
        "(:last)",
        "CONVERT(:last, signed)",
        "convert( :last , decimal(10, 2))",
        "CONVERT(:last, UNSIGNED INTEGER)",
    ],
)
def test_the_type_of_a_value_in_text_is_no_part_of_the_question(value: str) -> None:
    """Written for PostgreSQL, whose drivers often have to be told, and for MySQL."""

    def how(rest: str, *lasts: int) -> Excuse | None:
        statement = text(f"SELECT id FROM t WHERE {rest}")
        runs = [(statement, {"last": last}) for last in lasts]
        return batched_as(runs, lambda: False, lambda: False, lambda: False)

    assert how(f"id > {value} ORDER BY id LIMIT 10", 0, 10, 20) is Excuse.PAGES
    assert how(f"id > {value} ORDER BY id LIMIT 10", 0, 1, 2) is None
    assert how(f"owner = {value} ORDER BY id LIMIT 10", 0, 10, 20) is None


def test_a_value_in_brackets_that_also_says_whose_rows_are_wanted() -> None:
    statement = text("SELECT id FROM t WHERE id > :id AND owner = (:id) ORDER BY id LIMIT 10")
    runs = [(statement, {"id": key}) for key in (0, 10, 20)]
    assert batched_as(runs, lambda: False, lambda: False, lambda: False) is None


@pytest.mark.parametrize(
    "question",
    [
        "WHERE id <=> :it LIMIT 10",
        "WHERE tags @> :it LIMIT 10",
        "WHERE net >>= :it LIMIT 10",
        "WHERE net >> :it LIMIT 10",
        "WHERE net << :it LIMIT 10",
        "ORDER BY place <-> :it LIMIT 5",
        "ORDER BY place <-> CAST(:it AS point) LIMIT 5",
        "ORDER BY place <#> :it LIMIT 5",
        "ORDER BY data ->> :it LIMIT 5",
    ],
)
def test_an_operator_that_ends_like_a_comparison_makes_no_page(question: str) -> None:
    statement = text(f"SELECT id FROM t {question}")
    for values in ((10, 20, 30), (30, 20, 10), ("[1]", "[2]")):
        runs = [(statement, {"it": value}) for value in values]
        assert batched_as(runs, lambda: False, lambda: False, lambda: False) is None


@pytest.mark.parametrize(
    "rest",
    ["WHERE tags @> '{}' AND id > :last LIMIT 10", "WHERE data->>'a' = 'x' AND id>:last LIMIT 10"],
)
def test_a_page_next_to_such_an_operator(rest: str) -> None:
    runs = [(text(f"SELECT id FROM t {rest}"), {"last": last}) for last in (0, 10, 20)]
    assert batched_as(runs, lambda: False, lambda: False, lambda: False) is Excuse.PAGES


def test_a_position_that_is_called_a_row() -> None:
    statement = text("SELECT id FROM t WHERE (day, id) > ROW (:day, :id) ORDER BY day, id LIMIT 10")
    runs = [(statement, {"day": day, "id": key}) for day, key in ((1, 60), (1, 80), (2, 5))]
    assert batched_as(runs, lambda: False, lambda: False, lambda: False) is Excuse.PAGES


def test_a_typed_key_in_text_says_whose_rows_a_run_wants() -> None:
    lookup = text("SELECT id FROM user WHERE name = 'x' AND id = CAST(:id AS bigint)")
    assert key_of_the_items([(lookup, {"id": n}) for n in (1, 2)]) == "id"
