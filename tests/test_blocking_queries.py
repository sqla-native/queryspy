"""A synchronous query inside asynchronous code stops the whole event loop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from queryspy import Finding, Recorder, ignore, record
from queryspy.asgi import QuerySpyMiddleware

from .conftest import Base, User, seed
from .test_plugin import make_shop


@pytest.fixture
def shared() -> Iterator[Engine]:
    """An engine any thread can use."""
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed(session)
    yield engine
    engine.dispose()


def _names(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(User.name)))


async def _in_the_loop(engine: Engine) -> None:
    _names(engine)


async def _in_a_nested_call(engine: Engine) -> None:
    async def inner() -> list[str]:
        return _names(engine)

    await inner()


async def _in_a_generator(engine: Engine) -> None:
    async def rows() -> AsyncIterator[str]:
        for name in _names(engine):
            yield name

    assert [name async for name in rows()]


async def _on_a_connection(engine: Engine) -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT name FROM user")).all()


async def _in_plain_sql(engine: Engine) -> None:
    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT name FROM user").all()


async def _a_write(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(User(name="new", bio=""))
        session.flush()


async def _in_a_thread(engine: Engine) -> None:
    await asyncio.to_thread(_names, engine)


async def _creates_tables(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def _blocking(spy: Recorder) -> list[Finding]:
    return [finding for finding in spy.findings() if finding.kind == "blocking_query"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("work", "function"),
    [
        (_in_the_loop, "_in_the_loop"),
        (_in_a_nested_call, "inner"),
        (_in_a_generator, "rows"),
        (_on_a_connection, "_on_a_connection"),
        (_in_plain_sql, "_in_plain_sql"),
        (_a_write, "_a_write"),
    ],
)
async def test_a_query_that_holds_up_the_loop(
    shared: Engine, work: Callable[[Engine], Any], function: str
) -> None:
    with record(kinds="blocking_query") as spy:
        await work(shared)
    (finding,) = _blocking(spy)
    assert finding.label == function
    assert finding.count == 1
    assert finding.frame is not None
    assert finding.frame.filename == __file__
    assert finding.sql.split()[0] in {"SELECT", "INSERT"}
    assert finding.sql == " ".join(finding.sql.split())


@pytest.mark.asyncio
@pytest.mark.parametrize("work", [_in_a_thread, _creates_tables])
async def test_what_holds_up_nothing(shared: Engine, work: Callable[[Engine], Any]) -> None:
    with record(kinds="blocking_query") as spy:
        await work(shared)
    assert spy.query_count > 0
    assert _blocking(spy) == []


@pytest.mark.asyncio
async def test_an_async_session_is_silent(async_session: AsyncSession) -> None:
    async def load() -> None:
        await async_session.scalars(select(User))
        await async_session.run_sync(lambda session: session.scalars(select(User)).all())

    with record(kinds="blocking_query") as spy:
        await load()
    assert spy.query_count == 2
    assert _blocking(spy) == []


def test_code_without_a_loop_is_silent(shared: Engine) -> None:
    with record(kinds="blocking_query") as spy:
        _names(shared)
    assert _blocking(spy) == []


@pytest.mark.asyncio
async def test_it_is_off_until_named_and_follows_the_other_switches(shared: Engine) -> None:
    with record() as plain, record(kinds="blocking_query", capture_stacks=False) as bare:
        await _in_the_loop(shared)
    assert _blocking(plain) == []
    assert _blocking(bare)[0].frame is None

    with record(kinds="blocking_query") as ignored, ignore():
        await _in_the_loop(shared)
    assert _blocking(ignored) == []

    with Session(shared) as session, record(session=session, kinds="blocking_query") as narrowed:
        await _in_the_loop(shared)
    assert _blocking(narrowed) == []


@pytest.mark.parametrize(("path", "count"), [("/async", 1), ("/sync", 0)])
def test_an_endpoint(shared: Engine, path: str, count: int) -> None:
    """A plain ``def`` endpoint runs in a worker thread and blocks nobody."""

    async def dashboard(request: Request) -> PlainTextResponse:
        return PlainTextResponse(str(len(_names(shared))))

    def report(request: Request) -> PlainTextResponse:
        return PlainTextResponse(str(len(_names(shared))))

    reports: list[Any] = []
    app = QuerySpyMiddleware(
        Starlette(routes=[Route("/async", dashboard), Route("/sync", report)]),
        kinds=["blocking_query"],
        on_report=reports.append,
    )
    assert TestClient(app).get(path).text == "3"
    findings = reports[0].findings
    assert [finding.label for finding in findings] == ["dashboard"] * count


def test_what_the_report_says(pytester: pytest.Pytester) -> None:
    make_shop(pytester)
    pytester.makeini("[pytest]\nqueryspy_fail_on = blocking_query\n")
    pytester.makepyfile(
        test_it="""
        import pytest
        from shop import User, one_by_one
        from sqlalchemy import select

        async def dashboard(session):
            return session.scalars(select(User)).all()

        @pytest.mark.asyncio
        async def test_the_application(session):
            await dashboard(session)

        @pytest.mark.asyncio
        async def test_only_the_test_is_async(session):
            session.scalars(select(User)).all()
            one_by_one(session)
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*BlockingQueryError:*",
            "*blocking query: async def dashboard() holds up the event loop (1x)",
            "*triggered from *test_it.py:* in dashboard()",
            "*fix: await it through an AsyncSession, or run the function that queries in a "
            "thread: await asyncio.to_thread(...)",
        ]
    )


def test_a_coroutine_that_no_asyncio_loop_runs(shared: Engine) -> None:
    """Another library may drive it, and what that one does is not known here."""
    with record(kinds="blocking_query") as spy:
        coroutine = _in_the_loop(shared)
        with pytest.raises(StopIteration):
            coroutine.send(None)
    assert spy.query_count == 1
    assert spy.findings() == []
