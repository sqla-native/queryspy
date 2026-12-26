"""Queries that stop an event loop.

A plain ``Session`` in an ``async def`` works, and nothing says that while the
database answers no other request of the process makes progress. What gives it
away is the driver: SQLAlchemy knows whether a dialect is asynchronous, and a
statement on one that is not, sent by a thread that runs an event loop, blocks
that loop.

The function to change is the ``async def`` the query was made under. Where the
application has none on the way, nothing is reported: a plain ``def`` endpoint
runs in a worker thread, which runs no loop, and a plain test that a framework
happens to run inside a loop blocks nobody.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from types import CodeType

from ._frames import application_codes

__all__ = ["blocked_function"]

_ASYNC = inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR

_CREATES_TABLES = "_run_ddl_visitor"
"""What ``create_all()`` runs under. It belongs to a startup, before there is
anyone to keep waiting, and it asks the database which tables exist."""


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def blocked_function(is_test_code: Callable[[CodeType], bool] | None) -> str | None:
    """The ``async def`` of the application that waits for the statement being
    executed, when the thread that executes it is running an event loop."""
    if not _in_event_loop():
        return None
    return next(
        (
            code.co_name
            for code in application_codes(unless_under=_CREATES_TABLES)
            if code.co_flags & _ASYNC and not (is_test_code is not None and is_test_code(code))
        ),
        None,
    )
