"""What a test has going on at the same time is told apart.

A test that sends three requests at once waits for all three in one place, and each runs
the queries of the endpoint. The application repeats nothing. What it does repeat, within
one request or in tasks that it starts, is still an N+1.

The clients and the frameworks here are real, and so are the threads and tasks.
"""

from __future__ import annotations

import asyncio
import threading
from types import CodeType
from typing import Any

import pytest

from queryspy._concurrent import Askers
from queryspy._steps import TestSteps

SHOP = """
import asyncio

import pytest
from fastapi import Depends, FastAPI
from flask import Flask
from sqlalchemy import ForeignKey, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from starlette.middleware.base import BaseHTTPMiddleware


class Base(DeclarativeBase):
    pass


class Shop(Base):
    __tablename__ = "shop"
    id: Mapped[int] = mapped_column(primary_key=True)
    items: Mapped[list["Item"]] = relationship()


class Item(Base):
    __tablename__ = "item"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop_id: Mapped[int] = mapped_column(ForeignKey("shop.id"))


engine = create_engine("sqlite:///shop.db")
Base.metadata.create_all(engine)
with Session(engine) as filling:
    filling.add_all([Shop(items=[Item()]) for _ in range(4)])
    filling.commit()


def find(number):
    with Session(engine) as session:
        return session.get(Shop, number).id


def count_items():
    with Session(engine) as session:
        return sum(len(shop.items) for shop in session.scalars(select(Shop)))


async def find_soon(number):
    await asyncio.sleep(0)
    return find(number)


async def find_all(numbers):
    return await asyncio.gather(*(find_soon(number) for number in numbers))


class PassedOn(BaseHTTPMiddleware):
    # It runs the endpoint in a task of its own.
    async def dispatch(self, request, call_next):
        return await call_next(request)


def make_app(*, passed_on=True):
    app = FastAPI()
    if passed_on:
        app.add_middleware(PassedOn)

    def own_session():
        with Session(engine) as session:
            yield session

    @app.get("/async/{number}")
    async def in_the_loop(number: int):
        return await find_soon(number)

    @app.get("/sync/{number}")
    def in_a_thread(number: int):
        return find(number)

    @app.get("/session/{number}")
    def with_a_dependency(number: int, session: Session = Depends(own_session)):
        return session.get(Shop, number).id

    @app.get("/loop/{number}")
    async def lazy_loads(number: int):
        return count_items()

    @app.get("/tasks/{number}")
    async def tasks(number: int):
        return await find_all([1, 2, 3])

    @app.get("/itself/{number}")
    async def asks_itself(number: int):
        async with client(app) as own:
            for each in (1, 2, 3):
                await own.get(f"/async/{each}")

    return app


def client(app):
    from httpx2 import ASGITransport, AsyncClient

    return AsyncClient(transport=ASGITransport(app), base_url="http://test")


def visit_all(app):
    # The application asks itself, one request after the other.
    for number in (1, 2, 3):
        app.test_client().get(f"/find/{number}")


def make_flask():
    app = Flask(__name__)
    app.add_url_rule("/find/<int:number>", "find", lambda number: str(find(number)))
    app.add_url_rule("/loop/<int:number>", "loop", lambda number: str(count_items()))
    return app
"""

HEADER = """
import asyncio
from concurrent.futures import ThreadPoolExecutor

import anyio
import pytest
from starlette.testclient import TestClient

from shop import *

THREE = (1, 2, 3)
"""


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeini(
        "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"
        "queryspy_fail_on = n_plus_one\n"
    )
    pytester.makepyfile(shop=SHOP)
    return pytester


def _reported(project: pytest.Pytester, tests: str, *args: str) -> set[str]:
    """The tests that failed, each because of a repeat."""
    project.makepyfile(test_it=HEADER + tests)
    result = project.runpytest_subprocess("-rA", *args)
    lines = result.outlines
    failed = {line.partition("::")[2].split(" ")[0] for line in lines if line.startswith("FAILED")}
    assert all("NPlusOneError" in line for line in lines if line.startswith("FAILED")), lines
    assert result.parseoutcomes().get("passed", 0) + len(failed) > 0, lines
    assert "errors" not in result.parseoutcomes(), lines
    return failed


REQUESTS = """
@pytest.mark.parametrize("path", ["async", "sync", "session"])
async def test_gather(path):
    async with client(make_app()) as http:
        await asyncio.gather(*(http.get(f"/{path}/{n}") for n in THREE))


@pytest.mark.parametrize("path", ["async", "sync", "session"])
async def test_task_group(path):
    async with client(make_app()) as http, asyncio.TaskGroup() as group:
        for n in THREE:
            group.create_task(http.get(f"/{path}/{n}"))


@pytest.mark.parametrize("path", ["async", "sync", "session"])
def test_threads(path):
    with TestClient(make_app()) as http, ThreadPoolExecutor(3) as pool:
        list(pool.map(http.get, [f"/{path}/{n}" for n in THREE]))


def test_an_event_loop_of_the_test():
    async def main():
        async with client(make_app()) as http:
            await asyncio.gather(*(http.get(f"/sync/{n}") for n in THREE))

    asyncio.run(main())


def test_flask():
    app = make_flask()
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda n: app.test_client().get(f"/find/{n}"), THREE))
"""


def test_requests_sent_at_once_are_no_repeat(project: pytest.Pytester) -> None:
    assert _reported(project, REQUESTS) == set()


def test_they_are_when_asked_for(project: pytest.Pytester) -> None:
    everything = _reported(project, REQUESTS, "-o", "queryspy_test_loops=true")
    assert len(everything) == 11


def test_what_one_request_repeats_is_reported(project: pytest.Pytester) -> None:
    tests = """
@pytest.mark.parametrize("path", ["async", "loop", "tasks"])
async def test_gather(path):
    async with client(make_app()) as http:
        await asyncio.gather(*(http.get(f"/{path}/{n}") for n in (1, 2)))


@pytest.mark.parametrize("path", ["async", "itself"])
async def test_no_middleware(path):
    async with client(make_app(passed_on=False)) as http:
        await asyncio.gather(*(http.get(f"/{path}/{n}") for n in (1, 2)))


@pytest.mark.parametrize("path", ["find", "loop"])
def test_flask(path):
    app = make_flask()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda n: app.test_client().get(f"/{path}/{n}"), (1, 2)))


def test_visit_all():
    visit_all(make_flask())
"""
    assert _reported(project, tests) == {
        "test_gather[loop]",
        "test_gather[tasks]",
        "test_no_middleware[itself]",
        "test_flask[loop]",
        "test_visit_all",
    }


TASKS = """
async def test_gather():
    await asyncio.gather(*map(find_soon, THREE))


async def test_task_group():
    async with asyncio.TaskGroup() as group:
        for n in THREE:
            group.create_task(find_soon(n))


async def test_task_group_of_anyio():
    async with anyio.create_task_group() as group:
        for n in THREE:
            group.start_soon(find_soon, n)


async def test_wait():
    await asyncio.wait([asyncio.create_task(find_soon(n)) for n in THREE])


async def test_with_a_time_limit():
    await asyncio.gather(*(asyncio.wait_for(find_soon(n), 5) for n in THREE))


async def test_one_after_the_other():
    first, second = [asyncio.create_task(find_soon(n)) for n in (1, 2)]
    await first
    await second


async def test_a_helper_of_the_test():
    async def one(n):
        return await find_soon(n)

    await asyncio.gather(*map(one, THREE))


def test_an_event_loop_of_the_test():
    async def main():
        await asyncio.gather(*map(find_soon, THREE))

    asyncio.run(main())
"""


def test_tasks_that_the_test_waits_for_are_no_repeat(project: pytest.Pytester) -> None:
    assert _reported(project, TASKS) == set()


def test_tasks_of_the_application_are(project: pytest.Pytester) -> None:
    tests = """
async def test_gather():
    await find_all(THREE)


async def test_gather_in_a_gather():
    await asyncio.gather(find_all(THREE), find_all(THREE))


def test_an_event_loop_of_the_test():
    asyncio.run(find_all(THREE))


async def test_a_loop_in_each_task():
    async def one():
        count_items()

    await asyncio.gather(one(), one())
"""
    assert _reported(project, tests) == {
        "test_gather",
        "test_gather_in_a_gather",
        "test_an_event_loop_of_the_test",
        "test_a_loop_in_each_task",
    }


# --------------------------------------------------------------- one asker at a time


def _is_in_this_file(code: CodeType) -> bool:
    return code.co_filename == __file__


class _Asked:
    def __init__(self) -> None:
        self.askers = Askers(_is_in_this_file)
        self.answers: list[int | None] = []

    def ask(self) -> None:
        self.answers.append(self.askers.current())

    async def ask_soon(self) -> None:
        await asyncio.sleep(0)
        self.ask()


def _http(**more: Any) -> dict[str, Any]:
    return {"type": "http", "path": "/", "headers": [], **more}


@pytest.mark.parametrize(
    "request_",
    [
        {"scope": _http()},
        {"environ": {"REQUEST_METHOD": "GET", "wsgi.input": None}},
    ],
    ids=["ASGI", "WSGI"],
)
def test_a_request_is_what_the_standard_says_it_is(request_: dict[str, Any]) -> None:
    asked = _Asked()

    def asgi(scope: Any) -> None:
        asked.ask()

    def wsgi(environ: Any) -> None:
        asked.ask()

    call = asgi if "scope" in request_ else wsgi
    (whole,) = request_.values()
    call(whole)
    call(whole)
    call(dict(whole))
    first, again, another = asked.answers
    assert first is not None
    assert first == again != another
    asked.answers.clear()
    for missing in whole:
        call({key: value for key, value in whole.items() if key != missing})
    call(None)
    call([*whole])
    assert set(asked.answers) == {None}


def test_a_request_that_only_a_function_inside_uses() -> None:
    """Python keeps such a variable apart from the others of both functions."""
    asked = _Asked()

    def holds_it() -> None:
        scope = _http()
        keep = lambda: scope  # noqa: E731
        asked.ask()
        keep()

    def is_inside(scope: Any) -> Any:
        def inner() -> None:
            asked.ask()
            assert scope

        return inner

    holds_it()
    is_inside(_http())()
    assert None not in asked.answers
    assert len(set(asked.answers)) == 2


def test_the_outermost_request_counts() -> None:
    asked = _Asked()

    def outer(scope: Any) -> None:
        asked.ask()
        inner(_http(path="/inner"))

    def inner(scope: Any) -> None:
        asked.ask()

    outer(_http())
    assert len(set(asked.answers)) == 1


def test_the_outermost_request_counts_for_a_thread_too() -> None:
    """An application that asks itself twice, whose endpoints run in a thread."""
    asked = _Asked()

    async def outer(scope: Any) -> None:
        for _ in range(2):
            await inner(_http(path="/inner"))

    async def inner(scope: Any) -> None:
        await asyncio.to_thread(asked.ask)

    asyncio.run(outer(_http()))
    assert len(asked.answers) == 2
    assert len(set(asked.answers)) == 1


def test_an_answer_is_not_given_to_another_request_later() -> None:
    """Python gives the ``id()`` of a mapping that is gone to the next one."""
    asked = _Asked()

    def call(scope: Any) -> None:
        asked.ask()

    for _ in range(50):
        call(_http())
    assert len(set(asked.answers)) == 50


def test_only_in_a_task_when_asked_for_that() -> None:
    asked = _Asked()

    def call(scope: Any) -> int | None:
        return asked.askers.current(in_a_task=True)

    async def in_a_task() -> int | None:
        return call(_http())

    assert call(_http()) is None
    assert asyncio.run(in_a_task()) is not None


async def _gathered(*work: Any) -> None:
    await asyncio.gather(*work)


def test_a_task_keeps_its_number() -> None:
    asked = _Asked()

    async def twice() -> None:
        await asked.ask_soon()
        await asked.ask_soon()

    asyncio.run(_gathered(twice(), twice()))
    first, second, *again = asked.answers
    assert None not in (first, second)
    assert first != second
    assert again == [first, second]


def test_a_task_that_nobody_waits_for() -> None:
    asked = _Asked()

    async def main() -> None:
        task = asyncio.create_task(asked.ask_soon())
        while not task.done():
            await asyncio.sleep(0)

    asyncio.run(main())
    assert asked.answers == [None]


class _Group:
    """An application's own, with names that ``asyncio`` uses too."""

    def __init__(self, tasks: Any) -> None:
        self._tasks = tasks

    async def __aenter__(self) -> None:
        pass

    async def __aexit__(self, *exc: object) -> None:
        for _ in range(3):
            await asyncio.sleep(0)


async def wait(fs: Any) -> None:
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.mark.parametrize("kept", [None, 3, "text", [None]])
def test_other_things_of_the_same_name(kept: Any) -> None:
    asked = _Asked()

    async def main() -> None:
        task = asyncio.create_task(asked.ask_soon())
        async with _Group(kept):
            pass
        await task
        task = asyncio.create_task(asked.ask_soon())
        await wait(kept)
        await task

    asyncio.run(main())
    assert asked.answers == [None, None]


def test_a_task_that_runs_next_to_the_test() -> None:
    """The test waits for something else meanwhile."""
    asked = _Asked()

    async def main() -> None:
        task = asyncio.create_task(asked.ask_soon())
        await asyncio.wait_for(asyncio.sleep(0.05), 5)
        await task

    asyncio.run(main())
    assert asked.answers == [None]


def test_a_task_that_only_a_library_waits_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """An event loop runs the outermost task, and no code of the project waits for it."""
    asked = _Asked()

    async def main() -> None:
        await asyncio.gather(asked.ask_soon())

    monkeypatch.setattr("queryspy._concurrent.is_library_code", lambda code: True)
    asyncio.run(main())
    assert asked.answers == [None]


def test_a_helper_that_asks_one_after_the_other(project: pytest.Pytester) -> None:
    """The test waits for both in one place, and the queries run in another thread."""
    test = """
class Checks:
    def asks_twice(self, path):
        with TestClient(make_app()) as client:
            for_all = client.get(f"/{path}/1"), client.get(f"/{path}/1")
        assert [answer.status_code for answer in for_all] == [200, 200]

    @pytest.mark.parametrize("path", ["sync", "async", "loop"])
    def test_it(self, path):
        self.asks_twice(path)


class TestIt(Checks):
    pass
"""
    assert _reported(project, test) == {"TestIt::test_it[loop]"}


def test_a_group_that_lists_the_task_that_waits_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library may keep every task it knows of in one place, which leads in a circle."""
    asked = _Asked()

    class Group:
        def __init__(self) -> None:
            self._tasks = {asyncio.current_task()}

        async def __aenter__(self) -> None:
            self._tasks.add(asyncio.create_task(asked.ask_soon()))

        async def __aexit__(self, *_: object) -> None:
            await asyncio.sleep(0.05)

    async def main() -> None:
        async with Group():
            pass

    monkeypatch.setattr("queryspy._concurrent.is_library_code", lambda code: True)
    asyncio.run(main())
    assert asked.answers == [None]


def test_a_thread_that_no_request_waits_for() -> None:
    asked = _Asked()
    thread = threading.Thread(target=asked.ask)
    thread.start()
    thread.join()
    assert asked.answers == [None]


def test_a_thread_whose_answer_nobody_waits_for() -> None:
    asked = _Asked()

    def work(future: asyncio.Future[None]) -> None:
        asked.ask()
        assert not future.done()

    async def main() -> None:
        given_up = asyncio.get_running_loop().create_future()
        thread = threading.Thread(target=work, args=(given_up,))
        thread.start()
        thread.join()

    asyncio.run(main())
    assert asked.answers == [None]


def test_a_thread_that_is_handed_on() -> None:
    """The next request may get the thread before the one that had it wakes up."""
    asked = _Asked()
    mine = _http()

    async def answer(scope: Any, future: asyncio.Future[None]) -> None:
        await asyncio.sleep(0.05)
        assert None not in (scope, future)

    def work(future: asyncio.Future[None]) -> None:
        asked.ask()
        assert not future.done()

    async def main() -> None:
        over = asyncio.get_running_loop().create_future()
        over.set_result(None)
        tasks = [asyncio.create_task(answer(_http(), over)) for _ in range(20)]
        waiting = asyncio.get_running_loop().create_future()
        tasks.append(asyncio.create_task(answer(mine, waiting)))
        thread = threading.Thread(target=work, args=(waiting,))
        await asyncio.sleep(0)
        thread.start()
        thread.join()
        await asyncio.gather(*tasks)

    asyncio.run(main())
    assert asked.answers == [id(mine)]


@pytest.fixture
def steps() -> TestSteps:
    return TestSteps(_http.__code__, lambda filename: False)


def test_nothing_is_kept_when_the_test_is_over(steps: TestSteps) -> None:
    def call(scope: Any) -> int | None:
        return steps.position().asker

    assert call(_http()) is not None
    steps.close()
    assert call(_http()) is None
