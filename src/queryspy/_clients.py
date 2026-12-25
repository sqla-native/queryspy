"""Noticing outside calls: the HTTP clients an application is likely to use.

None of them offers a hook that covers every session in the process, so while a
window asks for it, one method per client is wrapped and calls ``on_call`` before
running. This is the only place queryspy replaces anything, and never a part of
SQLAlchemy. Two alternatives were measured and dropped: ``sys.addaudithook``
cannot be removed again and does not see a request sent over a connection that is
already open, and the time a transaction sits idle says nothing in a test, where
the outside world answers at once.

The wrapped method is the one below the client's own dispatch where there is a
choice, so in-process transports stay out: Starlette's ``TestClient`` and httpx's
``ASGITransport`` are how a test calls the application, not an outside call.
"""

from __future__ import annotations

import functools
import ipaddress
import sys
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from typing import Any, NamedTuple
from urllib.parse import urlsplit

__all__ = ["install", "installed", "uninstall"]

OnCall = Callable[[str, str], None]
"""Called with the HTTP method and the host."""

_inside: ContextVar[bool] = ContextVar("queryspy_inside_call", default=False)
"""Whether a wrapped call is running: requests goes through urllib3, and both
call themselves again for a redirect. The outermost call is the one to report.
No async client is built on another."""


def _argument(args: tuple[Any, ...], kwargs: dict[str, Any], position: int, name: str) -> Any:
    return args[position] if len(args) > position else kwargs[name]


def _from_request(client: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str]:
    """requests and httpx: the one argument is a request with a method and a URL."""
    request = _argument(args, kwargs, 0, "request")
    return request.method, str(request.url)


def _from_pool(pool: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str]:
    """urllib3: the pool is the host, and the URL only a path."""
    host = f"[{pool.host}]" if ":" in pool.host else pool.host
    return _argument(args, kwargs, 0, "method"), f"//{host}"


def _from_session(session: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str]:
    """aiohttp: the URL may be relative to the session's base."""
    url = str(_argument(args, kwargs, 1, "str_or_url"))
    if urlsplit(url).hostname is None:
        url = str(getattr(session, "_base_url", ""))
    return _argument(args, kwargs, 0, "method"), url


class _Target(NamedTuple):
    module: str
    owner: str
    method: str
    describe: Callable[[Any, tuple[Any, ...], dict[str, Any]], tuple[str, str]]
    is_async: bool = False


_HTTPX = tuple(
    _Target(module, owner, method, _from_request, is_async)
    # httpx2 is the maintained continuation of httpx, under the same names.
    for module in ("httpx", "httpx2")
    for owner, method, is_async in (
        ("HTTPTransport", "handle_request", False),
        ("AsyncHTTPTransport", "handle_async_request", True),
        # Stands in for the outside world in a test, unlike ASGITransport.
        ("MockTransport", "handle_request", False),
        ("MockTransport", "handle_async_request", True),
    )
)

_TARGETS = (
    _Target("requests", "Session", "send", _from_request),
    _Target("urllib3", "HTTPConnectionPool", "urlopen", _from_pool),
    *_HTTPX,
    # The method every public one goes through, and the one aioresponses mocks.
    _Target("aiohttp", "ClientSession", "_request", _from_session, is_async=True),
)

_LOCAL_NAMES = frozenset({"localhost", "testserver"})


def _is_local(host: str) -> bool:
    """This machine: a test server or a sidecar, not a call that leaves it."""
    if host in _LOCAL_NAMES or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _notice(target: _Target, on_call: OnCall, client: Any, args: Any, kwargs: Any) -> None:
    # Diagnostics must never fail the call they observe.
    with suppress(Exception):
        method, url = target.describe(client, args, kwargs)
        host = urlsplit(url).hostname
        if host is not None and not _is_local(host):
            on_call(method.upper(), host)


def _wrap(target: _Target, original: Any, on_call: OnCall) -> Any:
    if target.is_async:

        @functools.wraps(original)
        async def call_async(self: Any, *args: Any, **kwargs: Any) -> Any:
            _notice(target, on_call, self, args, kwargs)
            return await original(self, *args, **kwargs)

        return call_async

    @functools.wraps(original)
    def call(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _inside.get():
            return original(self, *args, **kwargs)
        token = _inside.set(True)
        try:
            _notice(target, on_call, self, args, kwargs)
            return original(self, *args, **kwargs)
        finally:
            _inside.reset(token)

    return call


_wrapped: dict[tuple[type, str], tuple[Any, Any]] = {}
"""What is wrapped now: the class and method, to the original and the wrapper."""


def install(on_call: OnCall) -> None:
    """Wrap every client that is already imported.

    One that is not imported yet cannot be in use, and importing it here would
    make every test pay for a client nobody calls.
    """
    for target in _TARGETS:
        owner = getattr(sys.modules.get(target.module), target.owner, None)
        if owner is None or (owner, target.method) in _wrapped:
            continue
        original = getattr(owner, target.method)
        wrapper = _wrap(target, original, on_call)
        setattr(owner, target.method, wrapper)
        _wrapped[owner, target.method] = (original, wrapper)


def uninstall() -> None:
    """Put the originals back.

    A mock that replaced a method after ``install`` is left where it is. It holds
    the wrapper and will put that back, so the entry stays and the next
    ``uninstall`` removes it; until then the wrapper only passes calls through.
    """
    for (owner, method), (original, wrapper) in list(_wrapped.items()):
        if getattr(owner, method) is wrapper:
            setattr(owner, method, original)
            del _wrapped[owner, method]


def installed() -> bool:
    """Whether any client is wrapped. Used by the tests."""
    return bool(_wrapped)
