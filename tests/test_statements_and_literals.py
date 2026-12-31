"""Literal normalization, the Core caller check, and the statement list a count
failure prints."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Engine, select

from queryspy import (
    AppFrame,
    ExecutedStatement,
    _frames,
    assert_max_queries,
    assert_num_queries,
    record,
)
from queryspy._baseline import canonical_label, entry_for, load
from queryspy._detect import Finding, normalize_literals
from queryspy._recorder import _is_text_read
from queryspy._report import _MAX_STATEMENT_LINES, render_statements

from .conftest import User

USERS = User.__table__


# --------------------------------------------------------------- normalization


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM t WHERE id = 5", "SELECT * FROM t WHERE id = ?"),
        ("SELECT * FROM t WHERE v > 3.25", "SELECT * FROM t WHERE v > ?"),
        ("SELECT * FROM t WHERE v > 1e10", "SELECT * FROM t WHERE v > ?"),
        # a sign is part of the value, and a minus between two values is not
        ("SELECT * FROM t WHERE v = -4", "SELECT * FROM t WHERE v = ?"),
        ("SELECT * FROM t WHERE v=-4.5e-3", "SELECT * FROM t WHERE v=?"),
        ("SELECT * FROM t WHERE v IN (-1, -2,-3)", "SELECT * FROM t WHERE v IN (?, ?,?)"),
        ("SELECT * FROM t WHERE v between -5 and -1", "SELECT * FROM t WHERE v between ? and ?"),
        ("SELECT * FROM t LIMIT -1", "SELECT * FROM t LIMIT ?"),
        ("SELECT a - 4, a -4, a-4 FROM t", "SELECT a - ?, a -?, a-? FROM t"),
        ("SELECT a - -4, 3*-4 FROM t", "SELECT a - ?, ?*? FROM t"),
        ("SELECT brand -4 FROM t", "SELECT brand -? FROM t"),
        ("SELECT a FROM t WHERE v = --4", "SELECT a FROM t WHERE v = --?"),
        ("SELECT \"a = -4\", '= -4' FROM t", 'SELECT "a = -4", ? FROM t'),
        ("SELECT * FROM t WHERE v = -:v", "SELECT * FROM t WHERE v = -:v"),
        ("SELECT * FROM t WHERE n = 'ann'", "SELECT * FROM t WHERE n = ?"),
        ("SELECT * FROM t WHERE n = 'o''neil'", "SELECT * FROM t WHERE n = ?"),
        ("SELECT * FROM t WHERE n = ''", "SELECT * FROM t WHERE n = ?"),
        ("SELECT * FROM t WHERE id IN (1, 2, 3)", "SELECT * FROM t WHERE id IN (?, ?, ?)"),
        # names that contain digits are not values
        ("SELECT t1.c2 FROM s3.t1", "SELECT t1.c2 FROM s3.t1"),
        ('SELECT "col 1" FROM "2024"', 'SELECT "col 1" FROM "2024"'),
        ('SELECT "a""9" FROM t', 'SELECT "a""9" FROM t'),
        ("SELECT `c 9` FROM t", "SELECT `c 9` FROM t"),
        ("SELECT [c 9] FROM t", "SELECT [c 9] FROM t"),
        # an array of PostgreSQL has brackets too, and what is in them are values
        (
            "SELECT * FROM t WHERE id = ANY(ARRAY[1, 22])",
            "SELECT * FROM t WHERE id = ANY(ARRAY[?, ?])",
        ),
        ("SELECT array['a']", "SELECT array[?]"),
        ("SELECT tag_array[1] FROM t", "SELECT tag_array[1] FROM t"),
        ("SELECT * FROM t WHERE t.a[1] = 2", "SELECT * FROM t WHERE t.a[1] = ?"),
        # bound parameters, in every paramstyle, are already placeholders
        ("SELECT * FROM t WHERE id = :id_1", "SELECT * FROM t WHERE id = :id_1"),
        ("SELECT * FROM t WHERE id = %(id_1)s", "SELECT * FROM t WHERE id = %(id_1)s"),
        ("SELECT * FROM t WHERE id = $1", "SELECT * FROM t WHERE id = $1"),
        ("SELECT * FROM t WHERE id = @p1", "SELECT * FROM t WHERE id = @p1"),
        ("SELECT * FROM t WHERE id = ?", "SELECT * FROM t WHERE id = ?"),
        (
            "SELECT * FROM t WHERE id IN (__[POSTCOMPILE_id_1])",
            "SELECT * FROM t WHERE id IN (__[POSTCOMPILE_id_1])",
        ),
    ],
)
def test_normalize_literals(sql: str, expected: str) -> None:
    assert normalize_literals(sql) == expected


def test_normalize_literals_is_idempotent() -> None:
    once = normalize_literals("SELECT a FROM t WHERE x = 'y' AND z = 3")
    assert normalize_literals(once) == once


def test_canonical_label_normalizes_literals_and_aliases() -> None:
    label = "SELECT t.id AS t_id FROM t WHERE t.id = 7"
    assert canonical_label(label) == "SELECT t.id FROM t WHERE t.id = ?"


def test_a_baseline_written_with_a_literal_still_matches(tmp_path: object) -> None:
    """0.6 wrote labels as rendered. 0.7 groups by the normalized text, and the
    file side is normalized on load, so an old entry keeps matching."""
    path = tmp_path / "b.json"  # type: ignore[operator]
    path.write_text(
        '{"entries": [{"kind": "repeated_statement", '
        '"label": "SELECT u.name FROM u WHERE u.active = 1", "file": null, "function": null}]}'
    )
    finding = Finding("repeated_statement", "SELECT u.name FROM u WHERE u.active = ?", 2, "", None)
    assert entry_for(finding) in load(path)


@pytest.mark.parametrize(
    ("before", "now"),
    [
        ("SELECT a FROM t WHERE id = -?", "SELECT a FROM t WHERE id = ?"),
        ("SELECT a FROM t WHERE v IN (-?, ?,-?)", "SELECT a FROM t WHERE v IN (...)"),
        ("SELECT a FROM t WHERE v BETWEEN -? AND -?", "SELECT a FROM t WHERE v BETWEEN ? AND ?"),
        ("SELECT a -? FROM t", "SELECT a -? FROM t"),
    ],
)
def test_a_baseline_written_with_a_sign_still_matches(before: str, now: str) -> None:
    assert canonical_label(before) == now
    assert canonical_label(now) == now


@pytest.mark.parametrize(
    "lists",
    [
        ("(?, ?, ?)", "(?)"),
        ("(1, 2)", "(-3)"),
        ("(:id_1, :id_2)", "( :id_1 )"),
        ("(%s,%s)", "(%(a)s)"),
        ("($1::INTEGER, $2::INTEGER)", "($1::INTEGER)"),
        ("((?, 'x'), (?, 'y'))", "((?, 'x'))"),
        ("(VALUES (?, ?), (?, ?))", "(VALUES (?, ?))"),
    ],
)
def test_a_list_of_any_length_is_the_same_statement(lists: tuple[str, str]) -> None:
    for keys in lists:
        assert canonical_label(f"DELETE FROM t WHERE v IN {keys} AND b = ?") == (
            "DELETE FROM t WHERE v IN (...) AND b = ?"
        )


def test_an_array_of_any_length_is_the_same_statement() -> None:
    for keys in ("1", "1, 2", "?,?", "-1, 2", "1, -2"):
        label = f"SELECT a FROM t WHERE v = ANY(ARRAY[{keys}]) AND b = ARRAY[1, 2]"
        assert canonical_label(label) == (
            "SELECT a FROM t WHERE v = ANY(ARRAY[...]) AND b = ARRAY[?, ?]"
        )


@pytest.mark.parametrize("rest", ["IN (SELECT a FROM u)", "IN (?, a)", "IN (__[POSTCOMPILE_v_1])"])
def test_what_is_no_list_of_values_stays(rest: str) -> None:
    assert canonical_label(f"SELECT a FROM t WHERE v {rest}") == f"SELECT a FROM t WHERE v {rest}"


@pytest.mark.parametrize(
    ("sql", "is_read"),
    [
        ("SELECT 1", True),
        ("select 1", True),
        ("   \n SELECT 1", True),
        ("(SELECT 1) UNION (SELECT 2)", True),
        ("WITH x AS (SELECT 1) SELECT * FROM x", True),
        ("WITH x AS (SELECT 1), y AS (SELECT 2) (SELECT * FROM x)", True),
        ("(WITH x AS (SELECT 1) SELECT * FROM x)", True),
        ("WITH gone AS (DELETE FROM t RETURNING *) SELECT * FROM gone", False),
        ("WITH new AS ( insert into t values (1) returning a) SELECT a FROM new", False),
        ("/* a */ -- b\n WITH x AS (SELECT 1) MERGE INTO t USING x ON a = 1", False),
        ("WITH merge AS (SELECT 1) SELECT * FROM merge", True),
        ("WITH a AS (SELECT 1), replace (x, y) AS (SELECT 1, 2) SELECT * FROM a", True),
        ("WITH a AS (SELECT (delete) FROM t), b (update) AS (SELECT 1) SELECT * FROM a", True),
        ("WITH a AS (SELECT * FROM t FOR UPDATE) SELECT replace(b, 'x', 'y') FROM a", True),
        ("WITH x AS (SELECT ')' AS \"UPDATE\") SELECT * FROM x FOR UPDATE", True),
        ("WITH x AS (SELECT 1) -- UPDATE\n SELECT * FROM x", True),
        ("WITH x AS (SELECT 1", True),
        ("WITH x AS (SELECT 1) UPDATE t SET a = 1", False),
        ("with recursive x(n) as (select 1) insert into t select n from x", False),
        ("WITH x AS (SELECT ')') /* ( SELECT */ DELETE FROM t", False),
        ("UPDATE t SET a = 1", False),
        ("INSERT INTO t VALUES (1)", False),
        ("DELETE FROM t", False),
        ("SELECTED", False),
        ("PRAGMA table_info(t)", False),
    ],
)
def test_text_read_detection(sql: str, is_read: bool) -> None:
    from sqlalchemy import text

    assert _is_text_read(text(sql)) is is_read


def test_only_text_clauses_are_text_reads() -> None:
    assert _is_text_read(select(USERS)) is False


# ------------------------------------------------------------- direct_caller


def test_direct_caller_outside_any_execute() -> None:
    """With no SQLAlchemy execution on the stack there is no caller to name."""
    assert _frames.direct_caller() == (False, None)


def test_a_wrapped_listener_still_finds_the_application(engine: Engine) -> None:
    """A wrapper between the event and the listener - a decorator, or the
    trampoline mutmut puts around every function - is not the caller."""
    from sqlalchemy import event

    namespace: dict[str, object] = {}
    exec(  # the wrapper lives in a pseudo-file, i.e. counts as library code
        compile("def wrap(f):\n    return lambda *a: f(*a)\n", "<wrapper>", "exec"),
        namespace,
    )
    seen: list[tuple[bool, object]] = []
    listener = namespace["wrap"](lambda *args: seen.append(_frames.direct_caller()))  # type: ignore[operator]
    event.listen(engine, "before_execute", listener)
    try:
        with engine.connect() as conn:
            conn.execute(select(USERS))
    finally:
        event.remove(engine, "before_execute", listener)
    [(direct, frame)] = seen
    assert direct is True
    assert frame.function == "test_a_wrapped_listener_still_finds_the_application"  # type: ignore[attr-defined]


def test_direct_caller_when_everything_is_plumbing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_frames, "_PLUMBING", ("",))
    monkeypatch.setattr(_frames, "_PLUMBING_VERDICTS", {})
    assert _frames.direct_caller() == (False, None)


def test_direct_caller_gives_up_at_the_depth_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_frames, "_MAX_DEPTH", 0)
    assert _frames.direct_caller() == (False, None)


def _chain(*filenames: str) -> Any:
    """A fake frame chain, innermost first: just what ``_first_caller`` reads."""
    frame = None
    for filename in reversed(filenames):
        frame = SimpleNamespace(f_code=SimpleNamespace(co_filename=filename), f_back=frame)
    return frame


PLUMBING = ("/sa/",)


@pytest.fixture
def fresh_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_frames, "_PLUMBING_VERDICTS", {})


@pytest.mark.usefixtures("fresh_verdicts")
def test_first_caller_skips_wrappers_then_plumbing() -> None:
    frame = _chain(
        "/q/listener.py",
        "/trampoline.py",
        "/sa/events.py",
        "/sa/base.py",
        "/app/x.py",
        "/app/main.py",
    )
    found = _frames._first_caller(frame, PLUMBING)
    assert found is not None
    assert found.f_code.co_filename == "/app/x.py"


@pytest.mark.usefixtures("fresh_verdicts")
def test_first_caller_without_a_frame_past_the_plumbing() -> None:
    assert (
        _frames._first_caller(_chain("/q/listener.py", "/sa/events.py", "/sa/base.py"), PLUMBING)
        is None
    )
    assert _frames._first_caller(_chain("/q/listener.py", "/app/x.py"), PLUMBING) is None


@pytest.mark.usefixtures("fresh_verdicts")
def test_first_caller_depth_cap_is_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller at index ``_MAX_DEPTH - 1`` is found; one frame further is not."""
    monkeypatch.setattr(_frames, "_MAX_DEPTH", 4)
    within = _chain("/q/listener.py", "/sa/events.py", "/sa/base.py", "/app/x.py")
    beyond = _chain("/q/listener.py", "/sa/events.py", "/sa/base.py", "/sa/more.py", "/app/x.py")
    found = _frames._first_caller(within, PLUMBING)
    assert found is not None
    assert found.f_code.co_filename == "/app/x.py"
    assert _frames._first_caller(beyond, PLUMBING) is None


def test_frame_verdicts_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each file is classified once: the walk runs on every Core execute."""
    monkeypatch.setattr(_frames, "_PLUMBING_VERDICTS", {})
    monkeypatch.setattr(_frames, "_LIBRARY_VERDICTS", {})
    assert _frames._is_plumbing("/sa/base.py", PLUMBING) is True
    assert _frames._is_plumbing("/app/x.py", PLUMBING) is False
    assert _frames._PLUMBING_VERDICTS == {"/sa/base.py": True, "/app/x.py": False}
    assert _frames._is_library_cached("<string>") is True
    assert _frames._is_library_cached(__file__) is False
    library_verdicts = dict(_frames._LIBRARY_VERDICTS)
    assert library_verdicts == {"<string>": True, __file__: False}


# ---------------------------------------------------------- statement lists


HERE = AppFrame(filename="/repo/app.py", lineno=7, function="handler")
ELSEWHERE = AppFrame(filename="/repo/app.py", lineno=9, function="handler")


def test_render_statements_numbers_and_attributes() -> None:
    text = render_statements(
        [ExecutedStatement("SELECT a", HERE), ExecutedStatement("SELECT b", None)]
    )
    assert text.splitlines() == [
        "2 statements, in order:",
        "  1. SELECT a",
        "     from /repo/app.py:7 in handler()",
        "  2. SELECT b",
    ]


def test_render_statements_folds_a_run() -> None:
    statements = [ExecutedStatement("SELECT p", HERE)] + [
        ExecutedStatement("SELECT c", ELSEWHERE) for _ in range(5)
    ]
    lines = render_statements(statements).splitlines()
    assert lines[0] == "6 statements, in order:"
    assert lines[3] == "  2-6. SELECT c (5 times)"


def test_render_statements_does_not_fold_across_lines() -> None:
    statements = [ExecutedStatement("SELECT c", HERE), ExecutedStatement("SELECT c", ELSEWHERE)]
    lines = render_statements(statements).splitlines()
    assert "  1. SELECT c" in lines
    assert "  2. SELECT c" in lines


def test_render_statements_does_not_fold_separated_repeats() -> None:
    a, b = ExecutedStatement("SELECT a", HERE), ExecutedStatement("SELECT b", HERE)
    lines = render_statements([a, b, a]).splitlines()
    assert [line for line in lines if line.startswith("  ") and ". " in line] == [
        "  1. SELECT a",
        "  2. SELECT b",
        "  3. SELECT a",
    ]


def test_render_statements_caps_long_lists() -> None:
    statements = [ExecutedStatement(f"SELECT {n}", None) for n in range(_MAX_STATEMENT_LINES + 7)]
    lines = render_statements(statements).splitlines()
    assert lines[-1] == "  ... and 7 more"
    assert lines[-2] == f"  {_MAX_STATEMENT_LINES}. SELECT {_MAX_STATEMENT_LINES - 1}"


def test_render_statements_at_exactly_the_cap_hides_nothing() -> None:
    statements = [ExecutedStatement(f"SELECT {n}", None) for n in range(_MAX_STATEMENT_LINES)]
    assert "more" not in render_statements(statements)


def test_render_statements_truncates_long_sql() -> None:
    long = "SELECT " + ", ".join(f"c{n}" for n in range(100))
    line = render_statements([ExecutedStatement(long, None)]).splitlines()[1]
    assert line.endswith("...")
    assert len(line) < len(long)


def test_statements_are_not_kept_by_default(engine: Engine) -> None:
    """Keeping them costs a stack walk per statement; a plain window pays nothing."""
    with engine.connect() as conn, record() as spy:
        conn.execute(select(USERS))
    assert spy.statements == []
    assert spy.query_count == 1


def test_kept_statements_carry_their_line(engine: Engine) -> None:
    with engine.connect() as conn, record(keep_statements=True) as spy:
        conn.execute(select(USERS))
    [statement] = spy.statements
    assert statement.sql.startswith("SELECT")
    assert statement.frame is not None
    assert statement.frame.function == "test_kept_statements_carry_their_line"


def test_kept_statements_without_stacks(engine: Engine) -> None:
    with engine.connect() as conn, record(keep_statements=True, capture_stacks=False) as spy:
        conn.execute(select(USERS))
    [statement] = spy.statements
    assert statement.frame is None


def test_kept_statements_include_flushes(session: object) -> None:
    from .conftest import Address

    with record(keep_statements=True) as spy:
        session.add(Address(email="new@x", user_id=1))  # type: ignore[attr-defined]
        session.flush()  # type: ignore[attr-defined]
    assert [s.sql.split()[0] for s in spy.statements] == ["INSERT"]


def test_only_the_recorder_that_asked_keeps_statements(engine: Engine) -> None:
    with record() as plain, record(keep_statements=True) as keeping, engine.connect() as conn:
        conn.execute(select(USERS))
    assert plain.statements == []
    assert len(keeping.statements) == 1


def test_assert_max_queries_lists_the_statements(session: object) -> None:
    with pytest.raises(AssertionError) as raised, assert_max_queries(1):
        for user in session.scalars(select(User)).all():  # type: ignore[attr-defined]
            list(user.addresses)
    message = str(raised.value)
    assert "4 statements, in order:" in message
    assert "2-4." in message
    assert "(3 times)" in message
    assert "in test_assert_max_queries_lists_the_statements()" in message


def test_assert_num_queries_lists_the_statements(engine: Engine) -> None:
    with (
        pytest.raises(AssertionError, match="1 statement, in order:"),
        engine.connect() as conn,
        assert_num_queries(2),
    ):
        conn.execute(select(USERS))


def test_assert_num_queries_with_nothing_run_lists_nothing() -> None:
    with pytest.raises(AssertionError) as raised, assert_num_queries(1):
        pass
    assert "expected exactly 1 query, got 0" in str(raised.value)
    assert "in order" not in str(raised.value)
