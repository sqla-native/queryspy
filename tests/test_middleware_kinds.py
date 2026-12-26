"""The kinds a middleware reports only when it is asked to."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from queryspy._request import RequestReport
from queryspy.asgi import QuerySpyMiddleware as AsgiMiddleware
from queryspy.wsgi import QuerySpyMiddleware as WsgiMiddleware

from .test_cartesian_loads import Base, Link, Project


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _work(engine: Engine) -> None:
    with Session(engine) as session:
        session.scalars(select(Project)).unique().all()
        for n in (1, 2):
            session.execute(delete(Link).where(Link.id == n))


def _through_asgi(engine: Engine, **options: Any) -> None:
    def endpoint(request: object) -> PlainTextResponse:
        _work(engine)
        return PlainTextResponse("ok")

    app = AsgiMiddleware(Starlette(routes=[Route("/", endpoint)]), **options)
    assert TestClient(app).get("/").text == "ok"


def _through_wsgi(engine: Engine, **options: Any) -> None:
    def app(environ: object, start_response: Callable[..., object]) -> list[bytes]:
        _work(engine)
        start_response("200 OK", [])
        return [b"ok"]

    environ = {"REQUEST_METHOD": "GET", "PATH_INFO": "/"}
    body = WsgiMiddleware(app, **options)(environ, lambda *args: None)
    assert b"".join(body) == b"ok"
    body.close()


@pytest.mark.parametrize("serve", [_through_asgi, _through_wsgi])
@pytest.mark.parametrize(
    ("options", "kinds"),
    [
        ({}, []),
        ({"write_loops": True}, ["write_loop"]),
        ({"cartesian_loads": True}, ["cartesian_load"]),
    ],
    ids=["neither", "writes", "cartesian"],
)
def test_each_kind_is_reported_on_request(
    engine: Engine, serve: Callable[..., None], options: dict[str, bool], kinds: list[str]
) -> None:
    reports: list[RequestReport] = []
    serve(engine, on_report=reports.append, **options)
    assert [finding.kind for finding in reports[0].findings] == kinds
