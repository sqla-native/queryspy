"""Each shape of statement is rendered once, and never mistaken for another."""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from queryspy import _sql, record

from .conftest import Address, User


@pytest.fixture(autouse=True)
def renders(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """An empty cache, and every statement that had to be compiled."""
    compiled: list[object] = []
    compile_statement = _sql._compile

    def spy(statement: object) -> str:
        compiled.append(statement)
        return compile_statement(statement)

    monkeypatch.setattr(_sql, "_rendered", {})
    monkeypatch.setattr(_sql, "_compile", spy)
    return compiled


def test_a_shape_is_rendered_once(session: Session, renders: list[object]) -> None:
    with record() as spy:
        for n in range(1, 4):
            session.scalars(select(User).where(User.id == n)).all()
    (finding,) = spy.findings()
    assert finding.count == 3
    assert len(renders) == 1


def test_what_the_cache_returns_is_what_rendering_gives() -> None:
    statements = [
        select(User.id).where(User.id == 1),
        select(User.id).where(User.name == "x"),
        select(User.id).where(User.id.in_([1, 2])),
        select(Address.id).limit(3),
        text("SELECT 1"),
        text("SELECT  2"),
    ]
    expected = [" ".join(str(statement).split()) for statement in statements]
    assert [_sql.render(statement) for statement in statements] == expected
    assert [_sql.render(statement) for statement in statements] == expected


def test_what_has_no_cache_key_is_rendered_every_time(renders: list[object]) -> None:
    class Uncacheable:
        def _generate_cache_key(self) -> None:
            return None

        def __str__(self) -> str:
            return "SELECT\n  1"

    assert _sql.render(Uncacheable()) == "SELECT 1"
    assert _sql.render("SELECT\n 1") == "SELECT 1"
    assert _sql._rendered == {}
    assert len(renders) == 2


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT 1 -- one\nFROM t", "SELECT 1 FROM t"),
        ("-- all of it", ""),
        (
            "SELECT '--' AS a, \"--\" /* -- */ -- '\nFROM `--`",
            "SELECT '--' AS a, \"--\" /* -- */ FROM `--`",
        ),
    ],
)
def test_a_comment_ends_with_its_line(sql: str, expected: str) -> None:
    assert _sql.render(text(sql)) == expected


@pytest.mark.parametrize(
    "sql",
    ["# for MySQL's own\nSELECT 'a # b'", "/* a */ # b\n-- c\nSELECT 'a # b'", "SELECT 'a # b'"],
)
def test_a_comment_in_front_of_a_read_is_left_out(sql: str) -> None:
    assert _sql.render(text(sql)) == _sql.render(sql) == "SELECT 'a # b'"


def test_the_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_sql, "_MAX_SHAPES", 2)
    for name in ("a", "b", "c"):
        assert _sql.render(text(f"SELECT {name}")) == f"SELECT {name}"
    assert len(_sql._rendered) == 1


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("INSERT INTO t VALUES (1), (2) RETURNING a", ("VALUES  RETURNING a", ["(1), (2)"])),
        ("INSERT INTO t VALUES (f(1), 2)", ("VALUES (f(1), 2)", [])),
        ("INSERT INTO t VALUES (1, 2), (3", ("VALUES ", ["(1, 2), (3"])),
        ("INSERT INTO t VALUES (1), (f(2)), (3)", ("VALUES ", ["(1), (f(2)), (3)"])),
    ],
)
def test_the_rows_written_into_a_statement(sql: str, expected: tuple[str, list[str]]) -> None:
    rest, rows = _sql.cut_rows(sql)
    assert (rest.removeprefix("INSERT INTO t "), rows) == expected


def test_a_very_long_statement_is_read_in_no_time() -> None:
    started = time.perf_counter()
    for rows in ("(1, 2), " * 20_000, "(1, " * 5_000, "(1, 'x'), " * 20_000 + "(1, 'x')"):
        _sql.cut_rows(f"INSERT INTO t VALUES {rows}")
        _sql.same_lists(f"SELECT a FROM t WHERE (b, c) IN ({rows}")
    assert time.perf_counter() - started < 2


def test_rows_are_found_next_to_comments() -> None:
    sql = "INSERT INTO t VALUES /* a */ (?, ?) /* b */, /* c */ (?, ?) /* d */ RETURNING id"
    rest, rows = _sql.cut_rows(sql)
    assert rows == ["(?, ?) /* b */, /* c */ (?, ?)"]
    assert rest == "INSERT INTO t VALUES /* a */  /* d */ RETURNING id"
