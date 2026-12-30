"""``assert_constant_queries``: more data must not mean more queries."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import event, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, joinedload, selectinload

from queryspy import (
    ExecutedStatement,
    QueryGrowthError,
    QuerySpyError,
    assert_constant_queries,
    ignore,
    record,
)
from queryspy._growth import Growth, grown
from queryspy._report import render_growth
from queryspy._shapes import shape_of

from .conftest import Address, User

Work = Callable[[Session], Any]


def _add(session: Session, count: int) -> None:
    session.add_all(
        User(name=f"new{number}", bio="", addresses=[Address(email="x")]) for number in range(count)
    )
    session.commit()
    session.expunge_all()


def _measure(session: Session, work: Work, *, start: int | None = None, more: int = 4) -> None:
    if start is not None:
        for table in (Address, User):
            session.query(table).delete()
        _add(session, start)
    with assert_constant_queries() as measured:
        with measured():
            work(session)
        _add(session, more)
        with measured():
            work(session)


def _lazy(session: Session) -> None:
    for user in session.scalars(select(User)):
        list(user.addresses)


def _lookups(session: Session) -> None:
    for number in session.scalars(select(User.id)).all():
        session.scalar(select(User.name).where(User.id == number))


def _written_into_the_text(session: Session) -> None:
    for number in session.scalars(select(User.id)).all():
        session.execute(text(f"SELECT name FROM user WHERE id = {number}"))


def _writes(session: Session) -> None:
    for number in session.scalars(select(User.id)).all():
        session.execute(insert(Address), {"email": "x", "user_id": number})


GROWS = {
    "a lazy load": _lazy,
    "a lookup": _lookups,
    "values written into the text": _written_into_the_text,
    "a write for each row": _writes,
}


def _with_an_empty_cache_first() -> Work:
    """The first run also fills a cache, so the totals of the two are the same."""
    cache: list[str] = []

    def work(session: Session) -> None:
        for number in () if cache else range(4):
            session.execute(text(f"SELECT name, {number} FROM user"))
        cache.append("full")
        _lazy(session)

    return work


STAYS = {
    "selectinload": lambda s: s.scalars(select(User).options(selectinload(User.addresses))).all(),
    "joinedload": lambda s: (
        s.scalars(select(User).options(joinedload(User.addresses))).unique().all()
    ),
    "a list of keys": lambda s: s.scalars(
        select(User).where(User.id.in_(s.scalars(select(User.id)).all()))
    ).all(),
    "an insert of many rows": lambda s: s.execute(
        insert(Address).returning(Address.id),
        [{"email": "x", "user_id": number} for number in s.scalars(select(User.id)).all()],
    ).all(),
    "an insert of many rows, in one statement": lambda s: s.execute(
        insert(Address).values(
            [{"email": "x", "user_id": number} for number in s.scalars(select(User.id)).all()]
        )
    ),
    "the same query twice, whatever the data": lambda s: [
        s.scalars(select(User)).all() for _ in range(2)
    ],
}


@pytest.mark.parametrize("work", GROWS.values(), ids=GROWS)
@pytest.mark.parametrize("start", [None, 0, 1])
def test_a_query_for_each_row_fails(session: Session, work: Work, start: int | None) -> None:
    with pytest.raises(QueryGrowthError, match="queries grew with the data"):
        _measure(session, work, start=start)


@pytest.mark.parametrize("work", STAYS.values(), ids=STAYS)
@pytest.mark.parametrize("start", [None, 1])
def test_the_same_queries_for_more_rows_pass(
    session: Session, work: Work, start: int | None
) -> None:
    _measure(session, work, start=start)


def test_nothing_to_load_for_is_not_the_start_of_growth(session: Session) -> None:
    """``selectinload`` has no second query to send when there are no users."""
    _measure(session, STAYS["selectinload"], start=0)


def test_a_cache_does_not_hide_a_loop(session: Session) -> None:
    with pytest.raises(QueryGrowthError, match=r"3 before, 7 after: SELECT address\.id"):
        _measure(session, _with_an_empty_cache_first())


def test_the_message_says_what_grew_and_how_to_fix_it(session: Session) -> None:
    def both(session: Session) -> None:
        _lazy(session)
        _lookups(session)
        _writes(session)

    with pytest.raises(QueryGrowthError) as raised:
        _measure(session, both, more=2)
    lines = str(raised.value).splitlines()
    assert lines[0] == "queries grew with the data: 12, then 18"
    assert [line.partition(":")[0] for line in lines if " before, " in line] == [
        "3 before, 5 after"
    ] * 3
    assert sum("in _lazy()" in line or "in _lookups()" in line for line in lines) == 2
    assert "  fix: .options(selectinload(User.addresses))" in lines
    assert any("fix: fetch User in one statement" in line for line in lines)
    assert any("fix: write the rows together: session.add_all" in line for line in lines)


def test_a_growth_no_finding_explains_still_gets_a_fix(session: Session) -> None:
    """One row more, and one query more: too few for a finding."""

    def work(session: Session) -> None:
        for number in session.scalars(select(User.id).where(User.name.startswith("new"))).all():
            with session.no_autoflush:
                session.scalar(select(User.name).where(User.id == number))

    with (
        pytest.raises(QueryGrowthError, match=r"1 before, 2 after") as raised,
        assert_constant_queries() as measured,
    ):
        for _ in range(2):
            _add(session, 1)
            with measured():
                work(session)
    assert "fix: " in str(raised.value)


def test_pages_grow_and_are_reported(session: Session) -> None:
    """Paging is no finding, but it is not constant either. ``ignore()`` is for that."""

    def work(session: Session) -> None:
        start = 0
        while session.scalars(select(User.id).order_by(User.id).limit(3).offset(start)).all():
            start += 3

    with pytest.raises(QueryGrowthError, match="fix: load them together"):
        _measure(session, work)

    def on_purpose(session: Session) -> None:
        with ignore():
            work(session)
        session.scalars(select(User)).all()

    _measure(session, on_purpose)


def test_growth_without_a_place_in_the_source() -> None:
    growth = Growth(1, 3, ExecutedStatement("SELECT 1", None))
    assert render_growth([growth], []).splitlines()[1].startswith("  fix: ")


def test_the_largest_growth_comes_first() -> None:
    def ran(**times: int) -> list[ExecutedStatement]:
        return [ExecutedStatement(sql, None) for sql, count in times.items() for _ in range(count)]

    found = grown(ran(A=1, B=1, C=5), ran(A=2, B=9, C=6, D=1, E=2))
    assert [(g.statement.sql, g.before, g.after) for g in found] == [
        ("B", 1, 9),
        ("E", 0, 2),
        ("A", 1, 2),
        ("C", 5, 6),
    ]


def test_a_flush_counts_once_however_many_statements_it_takes() -> None:
    def written(*flushes: int | None) -> list[ExecutedStatement]:
        return [ExecutedStatement("INSERT INTO t", None, flush=flush) for flush in flushes]

    assert grown(written(1), written(2, 2, 2)) == []
    (each,) = grown(written(1), written(2, 2, 3, 3))
    assert (each.before, each.after) == (1, 2)
    (last,) = grown([], [*written(1), ExecutedStatement("insert into t", None), *written(2, 3)])
    assert last.statement.flush == 3
    (loose,) = grown(written(None), written(None, None))
    assert (loose.before, loose.after) == (1, 2)


def test_one_flush_does_not_grow_without_returning(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way of MySQL: the key of each new row is only known after an ``INSERT`` of its own."""
    monkeypatch.setattr(Address.__table__, "implicit_returning", False)

    def work(session: Session) -> None:
        keys = session.scalars(select(User.id)).all()
        session.add_all(Address(email="x", user_id=number) for number in keys)
        session.flush()

    with record() as spy:
        work(session)
    assert spy.query_count == 4
    session.rollback()
    _measure(session, work)


def test_what_is_ignored_does_not_end_the_comparison() -> None:
    statements = [ExecutedStatement("A", None, ignored=True), *[ExecutedStatement("B", None)] * 3]
    (growth,) = grown([], statements)
    assert (growth.statement.sql, growth.after) == ("B", 3)


def test_a_flush_for_each_row_grows(session: Session) -> None:
    def work(session: Session) -> None:
        for number in session.scalars(select(User.id)).all():
            session.add(Address(email="x", user_id=number))
            session.flush()

    with pytest.raises(QueryGrowthError, match=r"3 before, 7 after: INSERT INTO address"):
        _measure(session, work)


def test_a_lookup_in_a_listener_grows_with_the_objects_of_one_flush(session: Session) -> None:
    def check(mapper: Any, connection: Any, address: Address) -> None:
        connection.execute(select(User.name).where(User.id == address.user_id)).one()

    def work(session: Session) -> None:
        keys = session.scalars(select(User.id)).all()
        session.add_all(Address(email="x", user_id=number) for number in keys)
        session.flush()

    event.listen(Address, "before_insert", check)
    try:
        with (
            pytest.raises(QueryGrowthError, match=r"3 before, 7 after: SELECT user\.name"),
            assert_constant_queries() as measured,
        ):
            for _ in range(2):
                with measured():
                    work(session)
                session.rollback()
                session.execute(insert(User), [{"name": "x", "bio": ""}] * 4)
                session.commit()
    finally:
        event.remove(Address, "before_insert", check)


def test_every_measure_is_compared_with_the_one_before(session: Session) -> None:
    def work(times: int) -> None:
        for _ in range(times):
            session.scalars(select(User)).all()

    for times, grows in (((1, 1, 1), False), ((3, 1, 1), False), ((1, 1, 2), True)):
        try:
            with assert_constant_queries() as measured:
                for count in times:
                    with measured():
                        work(count)
        except QueryGrowthError:
            assert grows
        else:
            assert not grows


def test_an_ignored_loop_may_grow(session: Session) -> None:
    def work(session: Session) -> None:
        with ignore("lazy_load"):
            _lazy(session)

    _measure(session, work)


def test_one_measure_compares_nothing(session: Session) -> None:
    with (
        pytest.raises(QuerySpyError, match="measure the same work twice"),
        assert_constant_queries() as measured,
        measured(),
    ):
        session.scalars(select(User)).all()


def test_no_query_at_all_proves_nothing() -> None:
    with (
        pytest.raises(QuerySpyError, match="proves nothing"),
        assert_constant_queries() as measured,
    ):
        for _ in range(2):
            with measured():
                pass


def test_the_error_of_the_test_wins(session: Session) -> None:
    with pytest.raises(KeyError, match="mine"), assert_constant_queries() as measured:
        with measured():
            _lazy(session)
        raise KeyError("mine")


def test_a_measure_can_be_looked_at(session: Session) -> None:
    with assert_constant_queries() as measured:
        for _ in range(2):
            with measured() as spy:
                session.scalars(select(User)).all()
            assert spy.query_count == 1


@pytest.mark.asyncio
async def test_asynchronous_code(async_session: AsyncSession) -> None:
    async def work() -> None:
        for user in (await async_session.scalars(select(User))).all():
            await user.awaitable_attrs.addresses

    with (
        pytest.raises(QueryGrowthError, match=r"selectinload\(User\.addresses\)"),
        assert_constant_queries() as measured,
    ):
        with measured():
            await work()
        await async_session.run_sync(_add, 3)
        with measured():
            await work()


@pytest.mark.parametrize(
    ("sql", "shape"),
    [
        ("SELECT a FROM t WHERE id IN (?, ?, ?)", "SELECT a FROM t WHERE id IN (?)"),
        ("SELECT a FROM t WHERE id IN (%s,%s)", "SELECT a FROM t WHERE id IN (?)"),
        ("SELECT a FROM t WHERE id IN (%(id_1_1)s, %(id_1_2)s)", "SELECT a FROM t WHERE id IN (?)"),
        ("SELECT a FROM t WHERE id IN (:id_1, :id_2)", "SELECT a FROM t WHERE id IN (?)"),
        (
            "SELECT a FROM t WHERE id IN ($1::INTEGER, $2::INTEGER)",
            "SELECT a FROM t WHERE id IN (?)",
        ),
        ("SELECT a FROM t WHERE id IN (@p1, @p2)", "SELECT a FROM t WHERE id IN (?)"),
        ("SELECT a FROM t WHERE id IN (1, 2, 3)", "SELECT a FROM t WHERE id IN (?)"),
        ("SELECT a FROM t WHERE id IN (-1, 2, -3)", "SELECT a FROM t WHERE id IN (?)"),
        (
            "SELECT a FROM t WHERE (a, b) IN ((?, ?), (?, ?))",
            "SELECT a FROM t WHERE (a, b) IN ((?))",
        ),
        ("INSERT INTO t (a, b) VALUES (?, ?), (?, ?)", "INSERT INTO t (a, b) VALUES (?)"),
        (
            "SELECT p0::INTEGER FROM (VALUES (%(a__0)s, 0), (%(a__1)s, 1)) AS s(p0, sen)",
            "SELECT p0::INTEGER FROM (VALUES (?)) AS s(p0, sen)",
        ),
        (
            "SELECT a FROM t WHERE b > $1::TIMESTAMP WITHOUT TIME ZONE AND c = $2::NUMERIC(5, 2)[]",
            "SELECT a FROM t WHERE b > ? AND c = ?",
        ),
        ("SELECT a::text, @@version FROM t1", "SELECT a::text, @@version FROM t1"),
    ],
)
def test_a_shape_has_no_values_and_no_count_of_them(sql: str, shape: str) -> None:
    assert shape_of(sql) == shape
