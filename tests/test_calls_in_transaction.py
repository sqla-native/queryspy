"""Outside calls made while a transaction is open.

The clients here are the real ones, talking to a real server on this machine.
``_is_local`` is switched off for them, since a call to this machine is exactly
what queryspy leaves out.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import aiohttp
import httpx
import httpx2
import pytest
import requests
import urllib3
from sqlalchemy import Engine, create_engine, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import queryspy
from queryspy import CallInTransactionError, Recorder, _clients, _recorder, _transactions
from queryspy._clients import _is_local
from queryspy._recorder import listeners_installed
from queryspy._request import RequestReport
from queryspy.asgi import QuerySpyMiddleware as AsgiMiddleware
from queryspy.wsgi import QuerySpyMiddleware as WsgiMiddleware

from .conftest import User


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _answer(self) -> None:
        self.send_response(302 if self.path == "/moved" else 200)
        if self.path == "/moved":
            self.send_header("Location", "/")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    do_GET = do_POST = _answer

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as httpd:
        httpd.daemon_threads = True
        httpd.block_on_close = False
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{httpd.server_port}"
        httpd.shutdown()


@pytest.fixture
def outside(server: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """The server's URL, treated as if it were another machine."""
    monkeypatch.setattr(_clients, "_is_local", lambda host: False)
    return server


def _requests(url: str) -> None:
    with requests.Session() as client:
        client.get(url)


def _urllib3(url: str) -> None:
    with urllib3.PoolManager() as pool:
        pool.request("GET", url)


def _httpx(url: str) -> None:
    with httpx.Client() as client:
        client.get(url)


def _httpx2(url: str) -> None:
    with httpx2.Client() as client:
        client.get(url)


SYNC_CLIENTS = (_requests, _urllib3, _httpx, _httpx2)


async def _async_httpx(url: str) -> None:
    async with httpx.AsyncClient() as client:
        await client.get(url)


async def _async_httpx2(url: str) -> None:
    async with httpx2.AsyncClient() as client:
        await client.get(url)


async def _aiohttp(url: str) -> None:
    async with aiohttp.ClientSession() as client, client.get(url):
        pass


async def _aiohttp_with_base_url(url: str) -> None:
    async with aiohttp.ClientSession(url) as client, client.get("/"):
        pass


ASYNC_CLIENTS = (_async_httpx, _async_httpx2, _aiohttp, _aiohttp_with_base_url)


def _labels(recorder: Recorder) -> list[tuple[str, int]]:
    return [(f.label, f.count) for f in recorder.findings() if f.kind == "call_in_transaction"]


# --- detection ---------------------------------------------------------------


@pytest.mark.parametrize("call", SYNC_CLIENTS)
def test_a_call_between_a_query_and_its_commit_is_reported_once(
    session: Session, outside: str, call: Callable[[str], None]
) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        call(outside)

    (finding,) = recorder.findings()
    assert (finding.kind, finding.label, finding.count) == (
        "call_in_transaction",
        "GET 127.0.0.1",
        1,
    )
    assert "FROM user" in finding.sql
    assert finding.frame is not None
    assert finding.frame.function == call.__name__
    code = call.__code__
    lines = {line for _, _, line in code.co_lines()}
    assert finding.frame.lineno in lines - {code.co_firstlineno}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ASYNC_CLIENTS)
async def test_an_async_call_is_reported(
    async_session: AsyncSession, outside: str, call: Callable[[str], object]
) -> None:
    with queryspy.record(external_calls=True) as recorder:
        (await async_session.scalars(select(User))).all()
        await call(outside)  # type: ignore[misc]

    (finding,) = recorder.findings()
    assert (finding.label, finding.count) == ("GET 127.0.0.1", 1)
    assert finding.frame is not None
    assert finding.frame.function == call.__name__


def test_a_call_over_a_connection_that_is_already_open_is_seen(
    session: Session, outside: str
) -> None:
    with requests.Session() as client:
        client.get(outside)
        with queryspy.record(external_calls=True) as recorder:
            session.scalars(select(User)).all()
            client.get(outside)
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_a_redirect_is_one_call(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        _requests(f"{outside}/moved")
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_calls_are_grouped_by_place_and_the_busiest_comes_first(
    session: Session, outside: str
) -> None:
    def rarely() -> None:
        _requests(outside)

    def in_a_loop() -> None:
        with httpx.Client() as client:
            for _ in range(3):
                client.post(outside)

    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        rarely()
        in_a_loop()
    assert _labels(recorder) == [("POST 127.0.0.1", 3), ("GET 127.0.0.1", 1)]


def test_a_transaction_on_a_plain_connection_counts(engine, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder, engine.begin() as connection:
        connection.execute(text("SELECT count(*) FROM user"))
        _requests(outside)
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_a_flush_holds_the_transaction_too(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.add(User(name="new", bio=""))
        session.flush()
        _requests(outside)
    (finding,) = recorder.findings()
    assert finding.sql.startswith("INSERT INTO user")


def test_the_mock_transport_stands_for_the_outside_world(session: Session) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with (
        queryspy.record(external_calls=True) as recorder,
        httpx.Client(transport=transport) as client,
    ):
        session.scalars(select(User)).all()
        client.get("https://api.example.com/charges?token=secret")
    (finding,) = recorder.findings()
    assert finding.label == "GET api.example.com"
    assert "secret" not in queryspy.to_json([finding], version="0")


# --- silence -----------------------------------------------------------------


def test_nothing_is_watched_unless_asked(session: Session, outside: str) -> None:
    original = requests.Session.send
    with queryspy.record() as recorder:
        assert requests.Session.send is original
        session.scalars(select(User)).all()
        _requests(outside)
    assert recorder.findings() == []


def test_a_call_before_the_first_query_is_fine(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        _requests(outside)
        session.scalars(select(User)).all()
    assert recorder.findings() == []


@pytest.mark.parametrize("end", ["commit", "rollback", "close"])
def test_a_call_after_the_transaction_ended_is_fine(
    session: Session, outside: str, end: str
) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        getattr(session, end)()
        _requests(outside)
    assert recorder.findings() == []


def test_work_added_after_a_commit_holds_nothing_yet(session: Session, outside: str) -> None:
    """The session has begun again, but has not gone back to the database."""
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        session.commit()
        session.add(User(name="later", bio=""))
        assert session.in_transaction()
        _requests(outside)
    assert recorder.findings() == []


def test_a_commit_inside_an_outer_test_transaction_counts_as_a_commit(engine, outside: str) -> None:
    """The rollback-per-test recipe: the outer transaction is the test's own."""
    with (
        queryspy.record(external_calls=True) as recorder,
        engine.connect() as connection,
        connection.begin() as outer,
        Session(connection, join_transaction_mode="create_savepoint") as session,
    ):
        connection.execute(text("SELECT count(*) FROM user"))
        session.scalars(select(User)).all()
        session.commit()
        assert connection.in_transaction()
        _requests(outside)
        assert recorder.findings() == []

        session.scalars(select(User)).all()
        _requests(outside)
        assert _labels(recorder) == [("GET 127.0.0.1", 1)]
        outer.rollback()


def test_another_session_on_the_connection_does_not_hide_it(engine, outside: str) -> None:
    """Such as one that writes an audit row and commits. In production it has a
    connection of its own, and the first one is as open as before."""
    with (
        queryspy.record(external_calls=True) as recorder,
        engine.connect() as connection,
        connection.begin() as outer,
        Session(connection, join_transaction_mode="create_savepoint") as session,
    ):
        session.scalars(select(User.name)).all()
        with Session(connection, join_transaction_mode="create_savepoint") as another:
            another.scalars(select(User.id)).all()
            another.commit()
        _requests(outside)
        assert _labels(recorder) == [("GET 127.0.0.1", 1)]
        assert "user.name" in recorder.findings()[0].sql.replace('"', "")

        session.commit()
        _requests(outside)
        assert _labels(recorder) == [("GET 127.0.0.1", 1)]
        outer.rollback()


def test_a_savepoint_does_not_begin_another_transaction(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User.name)).all()
        with session.begin_nested():
            session.connection()
            _requests(outside)
            # A loop may open thousands of them.
            (transactions,) = recorder.transactions._held.values()
            assert len(transactions) == 1
    (finding,) = recorder.findings()
    assert finding.sql.startswith("SELECT")


def test_what_another_session_sends_does_not_make_one_look_busy(engine, outside: str) -> None:
    """The first began and sent nothing, as a session of the test itself may have."""
    with (
        queryspy.record(external_calls=True) as recorder,
        engine.connect() as connection,
        connection.begin() as outer,
        Session(connection, join_transaction_mode="create_savepoint") as session,
        Session(connection, join_transaction_mode="create_savepoint") as another,
    ):
        session.connection()
        another.scalars(select(User)).all()
        another.commit()
        _requests(outside)
        outer.rollback()
    assert recorder.findings() == []


@pytest.mark.parametrize(
    ("sql", "is_work"),
    [
        ("SAVEPOINT a", False),
        ("RELEASE SAVEPOINT a", False),
        ("ROLLBACK TO SAVEPOINT a", False),
        ("SAVE TRANSACTION a", False),
        ("ROLLBACK TRANSACTION a", False),
        ("SELECT savepoint FROM a", True),
        ("ROLLBACK", True),
    ],
)
def test_a_savepoint_is_no_work(engine, sql: str, is_work: bool) -> None:
    transactions = _transactions.OpenTransactions()
    with engine.begin() as connection:
        transactions.connection_began(connection)
        transactions.statement(connection, sql, None)
        assert transactions.last_statement(step=None, session=None) == (sql if is_work else None)


def test_a_finished_transaction_someone_still_refers_to_is_finished(engine, outside: str) -> None:
    with (
        queryspy.record(external_calls=True) as recorder,
        engine.connect() as connection,
        connection.begin() as outer,
        Session(connection, join_transaction_mode="create_savepoint") as session,
    ):
        with session.begin() as finished:
            session.scalars(select(User)).all()
        assert connection.in_transaction()
        assert not finished.is_active
        _requests(outside)
        outer.rollback()
    assert recorder.findings() == []


def test_a_transaction_from_before_the_window_belongs_to_the_test(engine, outside: str) -> None:
    with engine.begin() as connection:
        connection.execute(text("SELECT count(*) FROM user"))
        with queryspy.record(external_calls=True) as recorder:
            connection.execute(text("SELECT count(*) FROM team"))
            _requests(outside)
    assert recorder.findings() == []


def test_a_session_that_was_dropped_holds_nothing(engine, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder, engine.connect() as connection:
        session = Session(connection)
        session.scalars(select(User)).all()
        del session
        gc.collect()
        assert connection.in_transaction()
        _requests(outside)
    assert recorder.findings() == []


def test_a_plain_connection_after_its_commit_is_fine(engine, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder, engine.connect() as connection:
        connection.execute(text("SELECT count(*) FROM user"))
        connection.commit()
        _requests(outside)
    assert recorder.findings() == []


@pytest.mark.parametrize("scope", ["engine", "connection"])
def test_autocommit_holds_no_transaction(outside: str, scope: str) -> None:
    if scope == "connection":
        engine = create_engine("sqlite://").execution_options(isolation_level="AUTOCOMMIT")
    else:
        engine = create_engine("sqlite://", isolation_level="AUTOCOMMIT")
        if not hasattr(engine.dialect, "detect_autocommit_setting"):
            pytest.skip("this SQLAlchemy cannot tell for SQLite")
    with queryspy.record(external_calls=True) as recorder, engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        _requests(outside)
    engine.dispose()
    assert recorder.findings() == []


@pytest.mark.parametrize("autocommit", [True, False])
def test_an_older_sqlalchemy_takes_the_drivers_word(
    engine, outside: str, autocommit: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(engine.dialect), "detect_autocommit_setting", None, raising=False)
    with queryspy.record(external_calls=True) as recorder, engine.connect() as connection:
        connection.execute(text("SELECT count(*) FROM user"))
        driver = SimpleNamespace(dbapi_connection=SimpleNamespace(autocommit=autocommit))
        with monkeypatch.context() as patch:
            patch.setattr(type(connection), "connection", driver)
            _requests(outside)
    assert (recorder.findings() == []) is autocommit


@pytest.mark.asyncio
async def test_another_task_holding_a_transaction_is_not_this_ones_problem(
    async_engine, outside: str
) -> None:
    holding, called = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with AsyncSession(async_engine) as session:
            (await session.scalars(select(User))).all()
            holding.set()
            await called.wait()

    async def call() -> None:
        await holding.wait()
        await _async_httpx(outside)
        called.set()

    with queryspy.record(external_calls=True) as recorder:
        await asyncio.gather(hold(), call())
    assert recorder.findings() == []


def test_a_driver_that_speaks_http_is_not_an_outside_call(session: Session, outside: str) -> None:
    """Some databases are reached over HTTP: the query itself is the request."""
    engine = session.get_bind()

    @event.listens_for(engine, "do_execute")
    def over_http(cursor, statement, parameters, context) -> None:
        exec(  # compiled under SQLAlchemy's own path, as a dialect would be
            compile("call(url)", f"{queryspy._frames._roots()[0]}/dialects/http.py", "exec"),
            {"call": _call_from_the_driver, "url": outside},
        )

    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        session.scalars(select(User)).all()
    assert _labels(recorder) == []


# A driver lives in site-packages; give this function a path that does too.
_namespace: dict[str, Callable[[str], None]] = {}
exec(
    compile(
        "import requests\ndef call(url):\n    with requests.Session() as s: s.get(url)\n",
        requests.__file__,
        "exec",
    ),
    _namespace,
)
_call_from_the_driver = _namespace["call"]


def test_a_call_with_no_application_code_behind_it_is_not_reported(
    session: Session, outside: str
) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        window = contextvars.copy_context()
        thread = threading.Thread(target=window.run, args=(_call_from_the_driver, outside))
        thread.start()
        thread.join()
    assert _labels(recorder) == []


def test_ignore_covers_calls(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        with queryspy.ignore():
            _requests(outside)
    assert recorder.findings() == []


def test_a_recorder_for_one_session_ignores_the_others(engine, session, outside: str) -> None:
    with (
        Session(engine) as other,
        queryspy.record(session=session, external_calls=True) as recorder,
        engine.connect() as connection,
    ):
        other.scalars(select(User)).all()
        connection.execute(text("SELECT count(*) FROM user"))
        _requests(outside)
        assert recorder.findings() == []
        session.scalars(select(User)).all()
        _requests(outside)
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_a_call_to_this_machine_is_not_reported(session: Session, server: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        _requests(server)
    assert recorder.findings() == []


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("localhost", True),
        ("app.localhost", True),
        ("testserver", True),
        ("127.0.0.1", True),
        ("127.8.8.8", True),
        ("::1", True),
        ("10.0.0.1", False),
        ("api.example.com", False),
        ("notlocalhost", False),
    ],
)
def test_what_counts_as_this_machine(host: str, local: bool) -> None:
    assert _is_local(host) is local


def test_an_ipv6_pool_keeps_its_host(monkeypatch: pytest.MonkeyPatch) -> None:
    with urllib3.HTTPConnectionPool("::1") as pool:
        assert _clients._from_pool(pool, ("GET", "/"), {}) == ("GET", "//[::1]")
        assert _clients._from_pool(pool, (), {"method": "GET"}) == ("GET", "//[::1]")


# --- the hooks ---------------------------------------------------------------


def test_every_client_is_put_back_after_the_last_window() -> None:
    before = [getattr(owner, name) for owner, name in _hooked_methods()]
    with queryspy.record(external_calls=True), queryspy.record(external_calls=True):
        pass
    with queryspy.record(external_calls=True):
        assert _clients.installed()
        assert all(
            getattr(owner, name) is not original
            for (owner, name), original in zip(_hooked_methods(), before, strict=True)
        )
        with queryspy.record(external_calls=True):
            pass
        assert _clients.installed(), "an inner window must not unhook the outer one"
    assert [getattr(owner, name) for owner, name in _hooked_methods()] == before
    assert not listeners_installed()


@pytest.mark.parametrize(
    ("target", "name", "listener"),
    [
        (Engine, "begin", _recorder._on_connection_begin),
        (Session, "after_begin", _recorder._on_session_begin),
    ],
)
def test_one_listener_left_behind_counts(target: type, name: str, listener: object) -> None:
    """What the tests about cleaning up rely on."""
    event.listen(target, name, listener)
    assert listeners_installed()
    event.remove(target, name, listener)
    assert not listeners_installed()


def test_one_wrapped_client_left_behind_counts() -> None:
    _clients.install(lambda method, host: None)
    assert listeners_installed()
    _clients.uninstall()
    assert not listeners_installed()


def _hooked_methods() -> list[tuple[type, str]]:
    import sys

    return [
        (getattr(sys.modules[target.module], target.owner), target.method)
        for target in _clients._TARGETS
    ]


def test_a_client_that_is_not_imported_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.delitem(sys.modules, "aiohttp")
    original = aiohttp.ClientSession._request
    with queryspy.record(external_calls=True):
        assert aiohttp.ClientSession._request is original


def test_a_mock_started_inside_the_window_survives_it(session: Session, outside: str) -> None:
    original = requests.Session.send
    with queryspy.record(external_calls=True):
        wrapper = requests.Session.send
        requests.Session.send = lambda self, request, **kwargs: wrapper(self, request, **kwargs)
        mock = requests.Session.send
    assert requests.Session.send is mock, "queryspy must not undo someone else's patch"
    _requests(outside)
    requests.Session.send = wrapper  # the mock puts back what it found
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        _requests(outside)
    assert requests.Session.send is original
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_a_failure_in_the_detector_never_reaches_the_call(
    session: Session, outside: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: object, **kwargs: object) -> None:
        raise RuntimeError("bug in queryspy")

    monkeypatch.setattr(_transactions.OpenTransactions, "last_statement", broken)
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        _requests(outside)
    assert recorder.findings() == []


def test_the_clients_own_error_comes_through(session: Session, monkeypatch) -> None:
    monkeypatch.setattr(_clients, "_is_local", lambda host: False)
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        with pytest.raises(requests.ConnectionError):
            _requests("http://127.0.0.1:1")
    assert _labels(recorder) == [("GET 127.0.0.1", 1)]


def test_a_client_without_a_url_is_passed_through() -> None:
    """A relative URL with no base: the client raises, queryspy stays out of it."""

    async def run() -> None:
        async with aiohttp.ClientSession() as client:
            with pytest.raises(aiohttp.InvalidURL):
                await client.get("/relative")

    with queryspy.record(external_calls=True) as recorder:
        asyncio.run(run())
    assert recorder.findings() == []


# --- the API and the report --------------------------------------------------


def test_the_context_manager_fails_on_a_call(session: Session, outside: str) -> None:
    with pytest.raises(CallInTransactionError) as raised, queryspy.no_calls_in_transaction():
        session.scalars(select(User)).all()
        _requests(outside)
    message = str(raised.value)
    assert "outside call in an open transaction: GET 127.0.0.1 (1x)" in message
    assert "in _requests()" in message
    assert "last statement: SELECT" in message
    assert "session.commit()" in message


def test_the_context_manager_is_silent_about_an_n_plus_one(session: Session) -> None:
    with queryspy.no_calls_in_transaction(session=session) as recorder:
        for user in session.scalars(select(User)).all():
            user.addresses  # noqa: B018
    assert [f.kind for f in recorder.findings()] == ["lazy_load"]


def test_no_n_plus_one_does_not_watch_calls(session: Session, outside: str) -> None:
    with queryspy.no_n_plus_one():
        session.scalars(select(User)).all()
        _requests(outside)


def test_without_stacks_the_call_is_still_reported(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True, capture_stacks=False) as recorder:
        session.scalars(select(User)).all()
        _requests(outside)
        _httpx(outside)
    (finding,) = recorder.findings()
    assert finding.frame is None
    assert finding.count == 2


def test_sarif_describes_the_rule(session: Session, outside: str) -> None:
    with queryspy.record(external_calls=True) as recorder:
        session.scalars(select(User)).all()
        _requests(outside)
    assert "Outside call in an open transaction" in queryspy.to_sarif(
        recorder.findings(), version="0"
    )


# --- pytest ------------------------------------------------------------------

_SUITE = """
import httpx, pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

@pytest.fixture
def session():
    with Session(create_engine("sqlite://", poolclass=StaticPool)) as session:
        yield session

client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

def charge(session):
    session.execute(text("SELECT 1"))
    client.post("https://api.example.com/charges")

def notify():
    client.post("https://api.example.com/notify")
"""


def _run(pytester: pytest.Pytester, body: str, *args: str, ini: str = "") -> pytest.RunResult:
    pytester.makeini(f"[pytest]\n{ini}\n")
    pytester.makepyfile(_SUITE + body)
    return pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)


_CHARGE = "def test_charge(session):\n    charge(session)\n"
_WATCH = "queryspy_fail_on = call_in_transaction"


def test_the_gate_fails_a_test_when_the_kind_is_named(pytester: pytest.Pytester) -> None:
    result = _run(pytester, _CHARGE, ini=_WATCH)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*CallInTransactionError*",
            "*outside call in an open transaction: POST api.example.com (1x)*",
        ]
    )


@pytest.mark.parametrize("args", [(), ("--queryspy-strict",)])
def test_the_n_plus_one_gate_leaves_calls_alone(
    pytester: pytest.Pytester, args: tuple[str, ...]
) -> None:
    result = _run(pytester, _CHARGE, *args, ini="queryspy_fail_on = n_plus_one")
    result.assert_outcomes(passed=1)


def test_strict_adds_to_the_named_kinds(pytester: pytest.Pytester) -> None:
    result = _run(pytester, _CHARGE, "--queryspy-strict", ini=_WATCH)
    result.assert_outcomes(failed=1)


def test_what_the_test_set_up_is_not_the_applications_transaction(
    pytester: pytest.Pytester,
) -> None:
    body = (
        "def test_notify(session):\n"
        "    session.execute(text('SELECT 1'))  # arrange\n"
        "    notify()\n"
    )
    _run(pytester, body, ini=_WATCH).assert_outcomes(passed=1)


def test_the_marker_can_ask_and_can_exempt(pytester: pytest.Pytester) -> None:
    body = (
        "@pytest.mark.queryspy(fail_on='call_in_transaction')\n" + _CHARGE + "\n"
        "@pytest.mark.queryspy(fail_on='none')\n"
        "def test_exempt(session):\n    charge(session)\n\n"
        "def test_unmarked(session):\n    charge(session)\n"
    )
    _run(pytester, body).assert_outcomes(failed=1, passed=2)


def test_allowing_an_n_plus_one_does_not_allow_a_call(pytester: pytest.Pytester) -> None:
    body = "@pytest.mark.queryspy(allow_n_plus_one=True)\n" + _CHARGE
    _run(pytester, body, ini=_WATCH).assert_outcomes(failed=1)


def test_an_n_plus_one_next_to_a_call_keeps_its_own_error(pytester: pytest.Pytester) -> None:
    body = (
        "def loop(session):\n"
        "    for n in range(3): session.execute(text('SELECT :n'), {'n': n})\n"
        "    notify()\n\n"
        "def test_both(session):\n    loop(session)\n"
    )
    result = _run(pytester, body, ini="queryspy_fail_on = n_plus_one, call_in_transaction")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*NPlusOneError*", "*outside call in an open transaction*"])


def test_a_baseline_holds_a_known_call(pytester: pytest.Pytester) -> None:
    baseline = "--queryspy-baseline=known.json"
    _run(pytester, _CHARGE, baseline, "--queryspy-baseline-update", ini=_WATCH).assert_outcomes(
        passed=1
    )
    assert "POST api.example.com" in (pytester.path / "known.json").read_text()
    result = _run(pytester, _CHARGE, baseline, ini=_WATCH)
    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*no longer occur*")


def test_the_fixture_watches_when_the_kind_is_named(pytester: pytest.Pytester) -> None:
    body = (
        "@pytest.mark.queryspy(fail_on='none')\n"
        "def test_inspect(session, queryspy):\n"
        "    charge(session)\n"
        "    assert [f.kind for f in queryspy.findings()] == ['call_in_transaction']\n"
    )
    _run(pytester, body, ini=_WATCH).assert_outcomes(passed=1)


# --- a web application -------------------------------------------------------


@pytest.fixture
def shared_engine() -> Iterator[Engine]:
    """One database for the thread of the test and the one the app runs in."""
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    yield engine
    engine.dispose()


def _charge_in_a_request(engine: Engine, url: str) -> None:
    with Session(engine) as session:
        session.execute(text("SELECT 1"))
        _requests(url)


@pytest.mark.parametrize("watch", [True, False])
def test_the_asgi_middleware_watches_on_request(shared_engine, outside: str, watch: bool) -> None:
    def endpoint(request: object) -> PlainTextResponse:
        _charge_in_a_request(shared_engine, outside)
        return PlainTextResponse("ok")

    reports: list[RequestReport] = []
    app = AsgiMiddleware(
        Starlette(routes=[Route("/", endpoint)]), external_calls=watch, on_report=reports.append
    )
    assert TestClient(app).get("/").text == "ok"
    kinds = [finding.kind for finding in reports[0].findings]
    assert kinds == (["call_in_transaction"] if watch else [])


def test_calling_the_application_is_not_an_outside_call(session: Session) -> None:
    """A test may hold a transaction while its client calls the app in process."""
    app = Starlette(routes=[Route("/", lambda request: PlainTextResponse("ok"))])
    with queryspy.no_calls_in_transaction():
        session.scalars(select(User)).all()
        assert TestClient(app, base_url="https://app.example.com").get("/").text == "ok"


@pytest.mark.parametrize("watch", [True, False])
def test_the_wsgi_middleware_watches_on_request(shared_engine, outside: str, watch: bool) -> None:
    def app(environ: object, start_response: Callable[..., object]) -> list[bytes]:
        _charge_in_a_request(shared_engine, outside)
        start_response("200 OK", [])
        return [b"ok"]

    reports: list[RequestReport] = []
    middleware = WsgiMiddleware(app, external_calls=watch, on_report=reports.append)
    body = middleware({"REQUEST_METHOD": "GET", "PATH_INFO": "/"}, lambda *args: None)
    assert b"".join(body) == b"ok"
    body.close()
    kinds = [finding.kind for finding in reports[0].findings]
    assert kinds == (["call_in_transaction"] if watch else [])
