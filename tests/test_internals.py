"""What queryspy reads of SQLAlchemy without SQLAlchemy documenting it.

The first half says what each part means today. It is the half that fails when a new
version of SQLAlchemy changes one, and CI runs it against the development version
every week. The second half takes the parts away, one at a time, from under a whole
application: nothing may break, and nothing may be reported that was not before.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy
from sqlalchemy import create_engine, delete, event, insert, literal, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    InstanceState,
    InstrumentedAttribute,
    Mapper,
    ORMExecuteState,
    Session,
    contains_eager,
    joinedload,
    selectinload,
)
from sqlalchemy.pool import StaticPool

from queryspy import Recorder, _internals, _reads, record
from queryspy._internals import (
    PARTS,
    UNKNOWN,
    cache_key,
    is_flushing,
    is_known,
    is_reload,
    joined_relationships,
    limit_of,
    loader_options,
    lost_parts,
    offset_of,
    order_by_of,
    outermost,
    refreshed_by,
    refreshed_object,
    savepoint_name,
    values_of_many_rows,
)
from queryspy._kinds import KINDS

from .conftest import Address, Base, User
from .scenarios.festival.catalogue import SCENARIOS
from .scenarios.festival.database import async_database, blocking_engine, database
from .scenarios.festival.market import market
from .scenarios.festival.models import Base as Festival
from .scenarios.festival.models import everything
from .test_plugin import make_shop

# ------------------------------------------------------------- what the parts mean


def test_statements_of_one_shape_share_a_key() -> None:
    def by_name(name: str) -> Any:
        return select(User).where(User.name == name)

    assert cache_key(by_name("a")) == cache_key(by_name("b")) is not None
    assert cache_key(by_name("a")) != cache_key(select(User).where(User.id == 1))


def test_the_limit_and_the_offset() -> None:
    statement = select(User).order_by(User.name, User.id)
    assert limit_of(statement) is offset_of(statement) is None
    page = statement.limit(7).offset(21)
    assert limit_of(page).value == 7
    assert offset_of(page).value == 21
    assert [clause.name for clause in order_by_of(page)] == ["name", "id"]
    both = select(User.id).union(select(Address.id)).limit(3)
    assert limit_of(both).value == 3


@pytest.mark.parametrize("statement", [text("SELECT 1"), delete(User), text("SELECT 1").columns()])
def test_a_statement_that_has_none(statement: Any) -> None:
    assert limit_of(statement) is offset_of(statement) is None
    assert order_by_of(statement) == ()


def test_the_rows_of_an_insert() -> None:
    row = {"name": "a", "bio": ""}
    assert values_of_many_rows(insert(User).values([row, row]))
    assert not values_of_many_rows(insert(User).values(row))
    assert not values_of_many_rows(insert(User))
    assert not values_of_many_rows(update(User).values(name="a"))
    assert not values_of_many_rows(delete(User))


def test_whether_a_session_is_flushing(session: Session) -> None:
    seen = []
    event.listen(session, "before_flush", lambda *_: seen.append(is_flushing(session)))
    session.add(User(name="new", bio=""))
    assert not is_flushing(session)
    session.flush()
    assert seen == [True]
    assert not is_flushing(session)


def test_the_name_of_a_savepoint(session: Session) -> None:
    connection = session.connection()
    with connection.begin_nested():
        outer = savepoint_name(connection)
        with connection.begin_nested():
            inner = savepoint_name(connection)
        assert savepoint_name(connection) == outer
        with connection.begin_nested():
            assert len({outer, inner, savepoint_name(connection), None}) == 4


def test_what_a_query_joined(session: Session) -> None:
    seen = []

    def compiled(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        seen.append(
            [[str(step) for step in path[1::2]] for path in joined_relationships(context.compiled)]
        )

    event.listen(session.get_bind(), "before_cursor_execute", compiled)
    session.scalars(
        select(User).options(joinedload(User.addresses).joinedload(Address.user))
    ).unique().all()
    session.scalars(select(User).options(selectinload(User.addresses))).all()
    session.execute(select(literal(1)))
    session.connection().execute(select(User.__table__))
    assert sorted(seen[0]) == [["User.addresses"], ["User.addresses", "Address.user"]]
    assert seen[1:] == [[]] * (len(seen) - 1)


def test_which_object_a_statement_reloads(session: Session) -> None:
    states: list[tuple[Any, Any, Any]] = []

    def executed(state: ORMExecuteState) -> None:
        lazily = state.lazy_loaded_from if state.is_select else None
        states.append((refreshed_object(state), refreshed_by(state), lazily))

    user = session.scalars(select(User)).first()
    event.listen(session, "do_orm_execute", executed)
    assert user is not None
    assert user.bio is not None
    assert user.addresses
    session.execute(text("SELECT 1"))
    session.refresh(user, ["name"])
    ours = inspect_state(user)
    assert [state[0] for state in states] == [ours, None, None, ours]
    assert [state[1] for state in states] == [None] * 4
    assert states[1][2] is ours


def test_which_object_a_query_around_this_one_refreshes() -> None:
    states: list[Any] = []
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Festival.metadata.create_all(engine)
    (mapper,) = {
        mapper
        for mapper in Festival.registry.mappers
        if any(relationship.lazy == "selectin" for relationship in mapper.relationships)
    }
    with Session(engine) as session:
        session.add_all([*everything(), *market()])
        session.commit()
        one = session.scalars(select(mapper)).first()
        event.listen(session, "do_orm_execute", lambda state: states.append(refreshed_by(state)))
        session.refresh(one)
        assert states == [None, inspect_state(one)]
    engine.dispose()


def inspect_state(obj: Any) -> InstanceState[Any]:
    return _reads.instance_state(obj)


def test_the_loader_options_of_a_query(session: Session) -> None:
    seen: dict[str, Any] = {}

    def loaded(state: InstanceState[Any], context: Any) -> None:
        query = outermost(context)
        seen["options"] = [(len(o.path), o.strategy, o.is_own_join) for o in loader_options(query)]
        seen["reload"] = is_reload(context)
        notes = _internals.notes_of(query)
        assert notes is not None
        notes["ours"] = notes.get("ours", 0) + 1
        seen["notes"] = notes["ours"]
        path = _internals.current_path(context)
        seen.setdefault("paths", set()).add(tuple(str(step) for step in path[1::2]))
        seen["nested"] = seen.get("nested") or query is not context

    event.listen(Mapper, "load", loaded, raw=True)
    try:
        session.scalars(
            select(User).options(selectinload(User.addresses).joinedload(Address.user))
        ).all()
        assert sorted(seen["options"]) == [(2, "selectin", False), (4, "joined", False)]
        assert seen["reload"] is False
        assert seen["notes"] > 2
        assert seen["paths"] == {(), ("User.addresses",)}
        assert seen["nested"] is True
        session.expunge_all()
        session.scalars(
            select(User).join(User.addresses).options(contains_eager(User.addresses))
        ).unique().all()
        assert seen["options"] == [(2, "joined", True)]
    finally:
        event.remove(Mapper, "load", loaded)


def test_a_descriptor_can_be_switched_and_back() -> None:
    assert _internals.attrs_property() is InstanceState.__dict__["attrs"]
    descriptor = InstrumentedAttribute.__new__(InstrumentedAttribute)
    assert _internals.switch(descriptor, _reads._WatchedAttribute)
    assert type(descriptor) is _reads._WatchedAttribute
    assert not _internals.switch(descriptor, _reads._WatchedAttribute)
    assert not _internals.switch(property(), _reads._WatchedAttribute)


def test_what_is_not_known_is_told_by_identity() -> None:
    assert is_known(None, User.id == 1, [])
    assert not is_known(None, UNKNOWN)
    assert repr(UNKNOWN) == "UNKNOWN"


# --------------------------------------------------------------- without the parts


def _raise(*args: Any) -> Any:
    raise AttributeError("gone")


def _without_attrs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(InstanceState, "attrs")


def _without_a_class_to_switch_to(monkeypatch: pytest.MonkeyPatch) -> None:
    class Heavier(InstrumentedAttribute[Any]):
        __slots__ = ("more",)
        inherit_cache = True

    monkeypatch.setattr(_reads, "_WatchedAttribute", Heavier)


READERS = [
    reader
    for reader in vars(_internals).values()
    if inspect.isfunction(getattr(reader, "__wrapped__", None))
]


def _without(reader: Any) -> Callable[[pytest.MonkeyPatch], None]:
    return lambda monkeypatch: monkeypatch.setattr(reader, "__wrapped__", _raise)


WAYS_TO_LOSE_ONE = {
    **{reader.__name__: _without(reader) for reader in READERS},
    "attrs": _without_attrs,
    "descriptor": _without_a_class_to_switch_to,
}


def _run_sync(work: Any) -> Recorder:
    with database() as engine, record(kinds=KINDS) as spy, Session(engine) as session:
        work(session)
    return spy


async def _run_async(work: Any) -> Recorder:
    async with async_database() as engine:
        with record(kinds=KINDS) as spy:
            async with AsyncSession(engine) as session:
                await work(session)
    return spy


def _said() -> dict[str, set[tuple[str, str]]]:
    """What queryspy reports about every function of the application."""
    blocking_engine()
    said = {}
    for name, scenario in SCENARIOS.items():
        if name == "read_through_inspect" and not hasattr(InstanceState, "attrs"):
            continue  # the application itself would not run
        if inspect.iscoroutinefunction(scenario.work):
            spy = asyncio.run(_run_async(scenario.work))
        else:
            spy = _run_sync(scenario.work)
        said[name] = {(finding.kind, finding.label) for finding in spy.findings()}
    return said


@pytest.fixture(scope="module")
def with_every_part() -> dict[str, set[tuple[str, str]]]:
    said = _said()
    assert {kind for findings in said.values() for kind, _ in findings} >= {*KINDS} - {
        "call_in_transaction"
    }
    return said


def test_there_is_a_way_to_lose_each_part() -> None:
    assert len(WAYS_TO_LOSE_ONE) == len(PARTS)
    assert len({part.name for part in PARTS}) == len(PARTS)


@pytest.mark.parametrize("lose", WAYS_TO_LOSE_ONE.values(), ids=WAYS_TO_LOSE_ONE)
def test_without_one_part_less_is_said_and_never_more(
    lose: Callable[[pytest.MonkeyPatch], None],
    with_every_part: dict[str, set[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(_internals, "_lost", {})
    lose(monkeypatch)
    said = _said()
    invented = {name: said[name] - with_every_part[name] for name in said}
    assert not any(invented.values()), {name: more for name, more in invented.items() if more}
    (part,) = lost_parts()
    assert [record.getMessage() for record in caplog.records if record.name == "queryspy"] == [
        f"queryspy: this version of SQLAlchemy has no {part.name} any more: {part.without_it}"
    ]


def test_with_every_part_none_is_missed(with_every_part: object) -> None:
    assert lost_parts() == []
    assert Base.metadata.tables


# --------------------------------------------------------------- what the user sees


PROJECT = """
from queryspy import _internals

def _gone(statement):
    raise AttributeError("gone")

_internals.limit_of.__wrapped__ = _gone
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester)
    conftest = pytester.path / "conftest.py"
    conftest.write_text(conftest.read_text() + PROJECT)
    pytester.makepyfile(
        "from shop import *\n\n\ndef test_it(session):\n    one_by_one(session)\n"
        "\n\ndef test_clean(session):\n    eager(session)\n"
    )
    return pytester


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_a_run_says_what_could_not_be_read(project: pytest.Pytester, workers: list[str]) -> None:
    arguments = ["-p", "no:asyncio", "--queryspy-strict", "--queryspy-baseline=known.json"]
    before = '{"version": 1, "tool": "queryspy", "entries": []}'
    (project.path / "known.json").write_text(before)
    result = project.runpytest_subprocess(*arguments, "--queryspy-baseline-update", *workers)
    result.stdout.fnmatch_lines(
        [
            f"queryspy does not fully support SQLAlchemy {sqlalchemy.__version__}. "
            "What it can no longer read:",
            "  - Select._limit_clause: a repeat that may be a walk through pages is not reported",
            "queryspy: baseline left unchanged because the run is incomplete",
        ]
    )
    assert (project.path / "known.json").read_text() == before


def test_the_note_at_the_end_of_a_run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = _internals.Part("Select._one", "one kind is not reported")
    monkeypatch.setattr("queryspy.pytest_plugin.lost_parts", lambda: [lost])
    pytester.makepyfile("def test_it():\n    pass\n")
    result = pytester.runpytest("-p", "no:asyncio", "--queryspy-strict")
    result.stdout.fnmatch_lines(["  - Select._one: one kind is not reported"])
