"""Repeats are counted per step of the test, not over the whole test.

A test that loads a page, saves, and loads the page again runs the page's
queries twice without any loop. Two separate calls in the test are two steps,
and a statement is a repeat only within one of them; a loop stays on one call,
so it is still one step however many times it goes round.

These run real pytest sessions, with a real ASGI app behind Starlette's
``TestClient``, which runs the app in another thread: no frame of the test is on
the stack that issues the query there.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from queryspy import AppFrame, Finding, QueryRecord, detect
from queryspy._steps import Step

from .test_plugin import BOILERPLATE, make_shop

HELPERS = """

def find(session, name):
    return session.scalars(select(User).where(User.name == name)).one()


@pytest.fixture
def app():
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        for n in range(2):
            s.add(User(name=f"u{n}", addresses=[Address(email=f"{n}@x.com")]))
        s.commit()

    def count():
        with Session(engine) as s:
            return PlainTextResponse(str(len(s.scalars(select(User)).all())))

    def loop():
        with Session(engine) as s:
            for user in s.scalars(select(User)).all():
                list(user.addresses)
        return PlainTextResponse("ok")

    async def async_page(request):
        return count()

    async def async_loop(request):
        return loop()

    def sync_page(request):
        return count()

    def sync_loop(request):
        return loop()

    yield Starlette(
        routes=[
            Route("/page", async_page),
            Route("/loop", async_loop),
            Route("/sync-page", sync_page),
            Route("/sync-loop", sync_loop),
        ]
    )
    engine.dispose()


class InATask:
    \"\"\"Middleware that runs the app in a task of its own.\"\"\"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        import asyncio

        await asyncio.create_task(self.app(scope, receive, send))


@pytest.fixture
def client(app):
    from starlette.testclient import TestClient

    return TestClient(app)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    make_shop(pytester, BOILERPLATE + HELPERS)
    return pytester


def outcomes(project: pytest.Pytester, *args: str) -> dict[str, int]:
    result = project.runpytest("--queryspy-strict", *args)
    counts = result.parseoutcomes()
    counts.pop("warnings", None)
    return counts


@pytest.mark.parametrize("path", ["/page", "/sync-page"])
def test_two_requests_are_two_steps(project: pytest.Pytester, path: str) -> None:
    project.makepyfile(f"""
        def test_it(client):
            assert client.get("{path}").text == "2"
            assert client.get("{path}").text == "2"
    """)
    assert outcomes(project) == {"passed": 1}


@pytest.mark.parametrize("path", ["/loop", "/sync-loop"])
def test_a_loop_inside_one_of_two_requests_is_still_reported(
    project: pytest.Pytester, path: str
) -> None:
    project.makepyfile(f"""
        def test_it(client):
            client.get("{path}")
            client.get("{path}")
    """)
    assert outcomes(project) == {"failed": 1}


def test_two_calls_are_two_steps_even_on_one_line(project: pytest.Pytester) -> None:
    project.makepyfile("""
        from shop import find

        def test_it(session):
            assert find(session, "u0").id != find(session, "u1").id
    """)
    assert outcomes(project) == {"passed": 1}


@pytest.mark.parametrize(
    "body",
    [
        "for name in ('u0', 'u1'): find(session, name)",
        "[find(session, name) for name in ('u0', 'u1')]",
        "list(map(lambda name: find(session, name), ('u0', 'u1')))",
        "tuple(find(session, name) for name in ('u0', 'u1'))",
    ],
)
def test_a_loop_is_one_step(project: pytest.Pytester, body: str) -> None:
    project.makepyfile(f"""
        from shop import find

        def both(session):
            {body}

        def test_it(session):
            both(session)
    """)
    assert outcomes(project) == {"failed": 1}


ASYNC_CLIENT = """
import pytest
from shop import InATask
from httpx2 import ASGITransport, AsyncClient


def connect(app):
    return AsyncClient(transport=ASGITransport(app), base_url="http://test")

"""


@pytest.mark.parametrize("app", ["app", "InATask(app)"])
@pytest.mark.parametrize("kind", ["", "sync-"])
def test_two_requests_through_an_async_client_are_two_steps(
    project: pytest.Pytester, app: str, kind: str
) -> None:
    project.makepyfile(
        ASYNC_CLIENT
        + f"""
@pytest.mark.asyncio
async def test_two_pages(app):
    async with connect({app}) as client:
        await client.get("/{kind}page")
        await client.get("/{kind}page")

@pytest.mark.asyncio
async def test_a_loop(app):
    async with connect({app}) as client:
        await client.get("/{kind}loop")
"""
    )
    assert outcomes(project) == {"passed": 1, "failed": 1}


def test_async_calls_and_lazy_loads_follow_the_test_too(project: pytest.Pytester) -> None:
    project.makepyfile("""
        import asyncio
        import pytest
        from shop import User
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from sqlalchemy.pool import StaticPool
        from shop import Base

        async def find(session, name):
            return (await session.scalars(select(User).where(User.name == name))).first()

        @pytest.fixture
        def engine():
            return create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)

        async def create(engine):
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

        @pytest.mark.asyncio
        async def test_two_calls(engine):
            await create(engine)
            async with AsyncSession(engine) as session:
                await find(session, "u0")
                await find(session, "u1")
            await engine.dispose()

        @pytest.mark.asyncio
        async def test_gathered(engine):
            await create(engine)

            async def one(name):
                async with AsyncSession(engine) as session:
                    await find(session, name)

            await asyncio.gather(one("u0"), one("u1"))
            await engine.dispose()

        @pytest.mark.asyncio
        async def test_a_loop_in_a_task(engine):
            await create(engine)

            async def both():
                async with AsyncSession(engine) as session:
                    for name in ("u0", "u1"):
                        await find(session, name)

            await asyncio.gather(both())
            await engine.dispose()
    """)
    assert outcomes(project) == {"passed": 3}
    assert outcomes(project, "-o", "queryspy_test_loops=true") == {"passed": 1, "failed": 2}


def test_every_kind_is_counted_per_step(project: pytest.Pytester) -> None:
    project.makepyfile("""
        from shop import User
        from sqlalchemy import select, text

        def test_lazy_loads(session):
            first, second, _ = session.scalars(select(User)).all()
            assert first.addresses
            assert second.addresses

        def test_column_loads(session):
            first, second, _ = session.scalars(select(User)).all()
            session.expire_all()
            assert first.name == "u0"
            assert second.name == "u1"

        def test_core(session):
            connection = session.connection()
            query = text('SELECT name FROM "user" WHERE id = :id')
            assert connection.execute(query, {"id": 1}).scalar() == "u0"
            assert connection.execute(query, {"id": 2}).scalar() == "u1"
    """)
    assert outcomes(project) == {"passed": 3}


def test_the_threshold_counts_within_a_step(project: pytest.Pytester) -> None:
    """Raising it no longer hides a loop by the steps around it."""
    project.makepyfile("""
        import pytest
        from shop import find

        def look_up(session, *names):
            for name in names:
                find(session, name)

        @pytest.mark.queryspy(threshold=3)
        def test_under(session):
            look_up(session, "u0", "u1")
            look_up(session, "u0", "u1")

        @pytest.mark.queryspy(threshold=3)
        def test_at(session):
            look_up(session, "u0", "u1", "u2")
    """)
    assert outcomes(project) == {"passed": 1, "failed": 1}


def test_the_fixture_counts_per_step_and_an_explicit_window_does_not(
    project: pytest.Pytester,
) -> None:
    project.makepyfile("""
        from shop import find
        from queryspy import record

        def look_up(session, *names):
            for name in names:
                find(session, name)

        def test_it(session, queryspy):
            with record() as window:
                find(session, "u0")
                find(session, "u1")
            assert len(window.findings()) == 1
            assert queryspy.findings() == []
            look_up(session, "u0", "u1", "u2")
            (finding,) = queryspy.findings()
            assert finding.count == 3
            assert finding.frame.function == "find"
    """)
    result = project.runpytest()
    result.assert_outcomes(passed=1)


def test_a_finding_names_the_step_that_repeats(project: pytest.Pytester) -> None:
    """Not whichever place ran the same statement first."""
    project.makepyfile("""
        from shop import User
        from sqlalchemy import select

        def innocent(session):
            return session.get(User, 1)

        def culprit(session):
            for pk in (2, 3):
                session.get(User, pk)

        def test_it(session):
            innocent(session)
            culprit(session)
    """)
    result = project.runpytest("--queryspy-strict")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*2 identical queries*", "*in culprit()*"])


def test_classes_decorators_and_doctests(project: pytest.Pytester) -> None:
    project.makepyfile("""
        import functools
        import unittest
        from shop import Address, User, find, n_plus_one

        def decorated(function):
            @functools.wraps(function)
            def inner(*args, **kwargs):
                return function(*args, **kwargs)
            return inner

        class TestGroup:
            def test_method(self, session):
                find(session, "u0")
                find(session, "u1")

        @decorated
        def test_decorated(session):
            find(session, "u0")
            find(session, "u1")

        def loop():
            '''
            >>> from shop import open_session, n_plus_one
            >>> for session in open_session(): n_plus_one(session)
            '''
    """)
    make_shop(
        project,
        BOILERPLATE
        + HELPERS
        + """

def open_session():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = Session(engine)
    s.add_all([User(name="a", addresses=[]), User(name="b", addresses=[])])
    s.commit()
    yield s
    s.close()
    engine.dispose()
""",
    )
    result = project.runpytest("--queryspy-strict", "--doctest-modules")
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["*N+1 detected: 2 queries for User.addresses*"])


def test_what_runs_outside_the_test_is_one_step(project: pytest.Pytester) -> None:
    """The fixture's window is open while other fixtures set up. No test function
    is running then, so those statements are compared with each other."""
    project.makepyfile("""
        import pytest
        from shop import find

        @pytest.fixture
        def seeded(queryspy, session):
            for name in ("u0", "u1"):
                find(session, name)

        def test_it(seeded, queryspy, session):
            (finding,) = queryspy.findings()
            assert finding.count == 2
            find(session, "u2")
            (finding,) = queryspy.findings()
            assert finding.count == 2
    """)
    project.runpytest().assert_outcomes(passed=1)


def test_asyncio_run_inside_a_plain_test(project: pytest.Pytester) -> None:
    """The test is then below the event loop, on the parent greenlet's stack."""
    project.makepyfile("""
        import asyncio
        from shop import Base, User
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

        async def look(times):
            engine = create_async_engine("sqlite+aiosqlite://")
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with AsyncSession(engine) as session:
                for _ in range(times):
                    (await session.scalars(select(User))).all()
            await engine.dispose()

        def test_two_runs():
            asyncio.run(look(1))
            asyncio.run(look(1))

        def test_a_loop_in_one():
            asyncio.run(look(2))
    """)
    assert outcomes(project) == {"passed": 1, "failed": 1}


def test_a_decorated_async_test_is_found_under_its_wrapper(project: pytest.Pytester) -> None:
    project.makepyfile(
        ASYNC_CLIENT
        + """
import functools

def decorated(function):
    @functools.wraps(function)
    async def inner(*args, **kwargs):
        return await function(*args, **kwargs)
    return inner

@pytest.mark.asyncio
@decorated
async def test_two_pages(app):
    async with connect(InATask(app)) as client:
        await client.get("/page")
        await client.get("/page")
"""
    )
    assert outcomes(project) == {"passed": 1}


def test_a_loop_run_in_two_steps_is_one_finding(project: pytest.Pytester) -> None:
    """The largest one describes it, and the other is not reported again as a
    repeated statement."""
    project.makepyfile("""
        from shop import User
        from sqlalchemy import select

        def read(session, limit):
            for user in session.scalars(select(User).limit(limit)).all():
                list(user.addresses)
            session.expunge_all()

        def test_it(session, queryspy):
            read(session, 2)
            read(session, 3)
            (finding,) = queryspy.findings()
            assert (finding.kind, finding.count) == ("lazy_load", 3)
    """)
    project.runpytest().assert_outcomes(passed=1)


def test_the_test_s_variables_are_released_when_it_ends(project: pytest.Pytester) -> None:
    project.makepyfile("""
        import gc
        import weakref
        from shop import find

        class Marker:
            pass

        kept = []

        def test_one(session, queryspy):
            gc.disable()
            marker = Marker()
            kept.extend([weakref.ref(marker), queryspy])
            find(session, "u0")

        def test_two():
            gc.enable()
            assert kept[0]() is None
    """)
    project.runpytest().assert_outcomes(passed=2)


POSITIONS = """

def by_name(session, name):
    return session.scalars(select(User).where(User.name == name)).one()


def compare(session):
    left = by_name(session, "u0")
    right = by_name(session, "u1")
    return left, right


def compare_addresses(session):
    left, right = compare(session)
    return list(left.addresses), list(right.addresses)


def compare_with_text(session):
    query = text("SELECT id FROM user WHERE name = :name")
    left = session.execute(query, {"name": "u0"}).one()
    right = session.execute(query, {"name": "u1"}).one()
    return left, right


def names(session, wanted):
    return [by_name(session, name) for name in wanted]


def descend(session, wanted):
    if wanted:
        by_name(session, wanted[0])
        descend(session, wanted[1:])


async def compare_async(session):
    left = (await session.scalars(select(User).where(User.name == "u0"))).one()
    right = (await session.scalars(select(User).where(User.name == "u1"))).one()
    return left, right


async def names_async(session, wanted):
    for name in wanted:
        (await session.scalars(select(User).where(User.name == name))).one()
"""


def test_two_calls_inside_the_application_are_two_places(project: pytest.Pytester) -> None:
    """The test makes one call. What that call does one after the other is no more
    a loop than what the test does, for a query and for a lazy load."""
    project.makepyfile(service="from shop import *\nfrom sqlalchemy import text" + POSITIONS)
    project.makepyfile("""
        import service

        def test_two_lookups(session):
            service.compare(session)

        def test_two_lazy_loads(session):
            service.compare_addresses(session)

        def test_two_text_queries(session):
            service.compare_with_text(session)
    """)
    assert outcomes(project) == {"passed": 3}


def test_writes_in_two_places_are_not_a_loop(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nqueryspy_fail_on = write_loop\n")
    project.makepyfile("""
        from shop import User
        from sqlalchemy import update

        def rename(session, name):
            session.execute(update(User).where(User.name == name).values(name=name + "!"))

        def rename_both(session):
            rename(session, "u0")
            rename(session, "u1")

        def rename_all(session):
            for name in ("u0", "u1"):
                rename(session, name)

        def test_two_places(session):
            rename_both(session)

        def test_a_loop(session):
            rename_all(session)
    """)
    counts = project.runpytest().parseoutcomes()
    assert (counts["passed"], counts["failed"]) == (1, 1)


@pytest.mark.parametrize("by_step", [False, True])
@pytest.mark.parametrize(
    ("ran", "found"),
    [
        # Each place that repeats enough, and most of all first.
        ("aaabb", [("a", 3), ("b", 2)]),
        ("bbaaa", [("a", 3), ("b", 2)]),
        ("ababa", [("a", 3), ("b", 2)]),
        # What is left over goes with the largest.
        ("caab", [("a", 4)]),
        ("aabbbc", [("b", 4), ("a", 2)]),
        # No place does by itself, and together they do.
        ("ab", [("a", 2)]),
        ("-ab", [("a", 3)]),
        ("--a", [("a", 3)]),
        ("a", []),
    ],
)
def test_every_place_that_repeats_is_reported(
    ran: str, found: list[tuple[str | None, int]], by_step: bool
) -> None:
    records = [_ran_at(place, Step(1, 1, ())) for place in ran]
    assert _places(detect(records, by_step=by_step)) == found


def test_a_place_that_repeats_in_two_steps_is_reported_once() -> None:
    """With what happened in the larger of them."""
    records = [
        _ran_at(place, Step(1, step, ()))
        for step, places in enumerate(["aa", "bbaaa", "aa", "c", "bb"])
        for place in places
    ]
    assert _places(detect(records, by_step=True)) == [("a", 3), ("b", 2)]


def _ran_at(place: str, step: Step) -> QueryRecord:
    return QueryRecord(
        statement=text("SELECT id FROM user"),
        is_lazy_load=False,
        is_column_load=False,
        entity=None,
        path=None,
        uselist=None,
        frame=None if place == "-" else AppFrame("app.py", 1, place),
        step=step,
    )


def _places(findings: list[Finding]) -> list[tuple[str | None, int]]:
    return [(f.frame.function if f.frame else None, f.count) for f in findings]


def test_a_loop_inside_the_application_is_one_place(project: pytest.Pytester) -> None:
    """A recursion too: each level is deeper on the stack, and does the same."""
    project.makepyfile(service="from shop import *\nfrom sqlalchemy import text" + POSITIONS)
    project.makepyfile("""
        import service

        def test_loop(session):
            service.names(session, ["u0", "u1", "u2"])

        def test_recursion(session):
            service.descend(session, ["u0", "u1", "u2"])
    """)
    assert outcomes(project) == {"failed": 2}


def test_places_are_found_through_an_async_session(project: pytest.Pytester) -> None:
    project.makeini("[pytest]\nasyncio_mode = auto\n")
    project.makepyfile(
        service="from shop import *\nfrom sqlalchemy import text" + POSITIONS,
        test_async="""
            import pytest_asyncio
            import service
            from shop import Address, Base, User
            from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
            from sqlalchemy.pool import StaticPool

            @pytest_asyncio.fixture
            async def db():
                engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                async with AsyncSession(engine) as s:
                    s.add_all(User(name=f"u{n}", addresses=[Address(email="e")]) for n in range(3))
                    await s.commit()
                    s.expunge_all()
                    yield s
                await engine.dispose()

            async def test_two_places(db):
                await service.compare_async(db)
                await db.run_sync(service.compare_addresses)

            async def test_a_loop(db):
                await service.names_async(db, ["u0", "u1", "u2"])
        """,
    )
    assert outcomes(project) == {"passed": 1, "failed": 1}


THREADS = """
import asyncio
import anyio.to_thread
from sqlalchemy import text


def name_of(engine, number):
    with Session(engine) as session:
        return session.scalar(select(User.name).where(User.id == number))


async def by_anyio(*given):
    return await anyio.to_thread.run_sync(name_of, *given)


async def by_asyncio(*given):
    return await asyncio.to_thread(name_of, *given)


async def two_places(ask, engine):
    first = await ask(engine, 1)
    return first, await ask(engine, 1)


async def two_on_a_line(ask, engine):
    return (await ask(engine, 1), await ask(engine, 1))


async def one_for_each(ask, engine):
    return [await ask(engine, number) for number in (1, 2)]


async def all_at_once(ask, engine):
    return await asyncio.gather(*(ask(engine, number) for number in (1, 2)))


async def through_a_helper(ask, engine):
    async def helper(number):
        return await ask(engine, number)

    for number in (1, 2):
        await helper(number)
"""

IN_A_THREAD = """
    import asyncio
    import pytest
    import service
    from shop import *

    @pytest.fixture
    def engine():
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={{"check_same_thread": False}}
        )
        Base.metadata.create_all(engine)
        yield engine
        engine.dispose()

    def test_plain(engine):
        asyncio.run(service.{work}(service.{ask}, engine))

    async def _run(engine):
        await service.{work}(service.{ask}, engine)

    @pytest.mark.asyncio
    async def test_async(engine):
        await _run(engine)

    def test_request(engine):
        from starlette.applications import Starlette
        from starlette.responses import PlainTextResponse
        from starlette.routing import Route
        from starlette.testclient import TestClient

        async def page(request):
            await service.{work}(service.{ask}, engine)
            return PlainTextResponse("ok")

        assert TestClient(Starlette(routes=[Route("/", page)])).get("/").text == "ok"
"""


@pytest.mark.parametrize("ask", ["by_anyio", "by_asyncio"])
@pytest.mark.parametrize(
    ("work", "expected"),
    [
        ("two_places", "passed"),
        ("two_on_a_line", "passed"),
        ("one_for_each", "failed"),
        ("all_at_once", "failed"),
        ("through_a_helper", "failed"),
    ],
)
def test_a_query_given_to_a_thread_is_at_the_place_that_waits_for_it(
    project: pytest.Pytester, ask: str, work: str, expected: str
) -> None:
    """Async code often hands its queries to a helper in a thread, whose stack starts
    there. A loop over two is enough to be found, although a new thread may get to its
    query before the coroutine waits for it."""
    project.makepyfile(service="from shop import *" + THREADS)
    project.makepyfile(IN_A_THREAD.format(work=work, ask=ask))
    assert outcomes(project) == {expected: 3}


def test_the_loop_around_a_thread_is_named(project: pytest.Pytester) -> None:
    project.makepyfile(service="from shop import *" + THREADS)
    project.makepyfile(IN_A_THREAD.format(work="through_a_helper", ask="by_asyncio"))
    result = project.runpytest("--queryspy-strict", "-k", "request")
    result.stdout.fnmatch_lines(["*in the loop at *service.py:* in through_a_helper*"])


WRITTEN_ONCE = """

def in_the_condition(session, numbers):
    number = next(numbers)
    while name_of(session, number) and (number := next(numbers, None)):
        pass


def in_a_finally(session, numbers):
    for number in numbers:
        try:
            if number == 1:
                continue
        finally:
            name_of(session, number)


def name_of(session, number):
    return session.scalar(select(User.name).where(User.id == number))


def two_on_a_line(session, numbers):
    return max(name_of(session, 1), name_of(session, 2))
"""


@pytest.mark.parametrize(
    ("work", "expected"),
    [("in_the_condition", "failed"), ("in_a_finally", "failed"), ("two_on_a_line", "passed")],
)
def test_what_python_copies_is_still_one_place(
    project: pytest.Pytester, work: str, expected: str
) -> None:
    project.makepyfile(service="from shop import *" + WRITTEN_ONCE)
    project.makepyfile(f"""
        import service

        def test_it(session):
            service.{work}(session, iter((1, 2)))
    """)
    assert outcomes(project) == {expected: 1}


def test_two_calls_in_an_assert_are_two_places(project: pytest.Pytester) -> None:
    """Older versions of pytest give everything in an ``assert`` the same position."""
    project.makepyfile(service="from shop import *" + WRITTEN_ONCE)
    project.makepyfile("""
        import service

        def check(session):
            assert service.name_of(session, 1) != service.name_of(session, 2)

        def test_in_a_helper(session):
            check(session)

        def test_it(session):
            assert service.name_of(session, 1) != service.name_of(session, 2)
    """)
    assert outcomes(project) == {"passed": 2}
