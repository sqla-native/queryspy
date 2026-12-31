"""Which database transactions are open, and who is holding them.

An outside call made between a query and its commit keeps a connection, and any
row locks, for as long as the other side takes to answer. Reporting one means
knowing, at the moment of the call, whether the code making it is the code that
holds a transaction.

Nothing here listens for a transaction to end. What is kept is a weak reference
to the transaction that began, and its state is read when a call happens, so a
session that was dropped without being closed cannot leave a stale entry.

**A session's transaction, not its connection's.** The usual way to isolate a
test wraps it in an outer transaction that the session joins with a savepoint.
There ``session.commit()`` ends the session's transaction and leaves the outer
one open; in production nothing would be. ``Session.get_transaction()`` says what
the application believes, so that is what counts for a connection a session uses.

**Only transactions that began inside the window.** One that a fixture opened
earlier belongs to the test, not to the code under test.
"""

from __future__ import annotations

import asyncio
import re
import threading
import weakref
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection
from sqlalchemy.orm import Session

__all__ = ["OpenTransactions"]


_SAVEPOINT = re.compile(
    r"\s*(?:(?:RELEASE\s+|ROLLBACK\s+TO\s+)?SAVEPOINT|(?:SAVE|ROLLBACK)\s+TRANSACTION)\b",
    re.IGNORECASE,
)
"""How each dialect opens and closes one. SQL Server has its own words."""


def _actor() -> object:
    """Whoever is running: the current task, or the thread when there is none.

    A transaction held by one task says nothing about a call made by another.
    """
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return task or threading.get_ident()


@dataclass
class _Held:
    """A transaction that began in this window, and its latest statement."""

    session: weakref.ref[Session] | None = None
    began: weakref.ref[Any] | None = None
    """The session's transaction, to tell it from a later one."""
    actor: object = None
    step: int | None = None
    sql: str | None = None

    def is_open(self, connection: Connection) -> bool:
        if not connection.in_transaction():
            return False
        if self.session is None or self.began is None:
            return True
        session, began = self.session(), self.began()
        return session is not None and began is not None and session.get_transaction() is began


def _autocommits(connection: Connection) -> bool:
    """Whether the database commits each statement by itself.

    SQLAlchemy still tracks a transaction then, but the server holds none.
    """
    if connection.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
        return True
    raw = connection.connection.dbapi_connection
    # Set for the whole engine, only the driver's connection knows it. The
    # dialect method that asks is newer than the 2.0 floor.
    ask = getattr(connection.dialect, "detect_autocommit_setting", None)
    return bool(ask(raw)) if ask is not None else getattr(raw, "autocommit", None) is True


class OpenTransactions:
    """The transactions one recording window has seen begin."""

    def __init__(self) -> None:
        self._held: weakref.WeakKeyDictionary[Connection, list[_Held]] = weakref.WeakKeyDictionary()
        """The oldest first. Tests often give one connection to every session."""

    def connection_began(self, connection: Connection) -> None:
        self._held[connection] = [_Held()]

    def session_began(self, session: Session, connection: Connection) -> None:
        # Fires after the connection's own event, so the session's view wins.
        group = [
            held
            for held in self._held.get(connection, ())
            if held.session is not None and held.is_open(connection)
        ]
        # And again for each savepoint, which begins nothing new.
        if all(held.session is None or held.session() is not session for held in group):
            began = weakref.ref(session.get_transaction())
            group.append(_Held(weakref.ref(session), began))
        self._held[connection] = group

    def statement(self, connection: Connection, sql: str, step: int | None) -> None:
        """Nobody says which session sent it. With several it goes to the one that began
        last, so that what one does never makes another look busy. The savepoint that a
        session begins with is sent before it says that it began."""
        if _SAVEPOINT.match(sql):
            return
        held = next(
            (h for h in reversed(self._held.get(connection, ())) if h.is_open(connection)), None
        )
        if held is not None:
            held.actor, held.step, held.sql = _actor(), step, sql

    def last_statement(self, *, step: int | None, session: Session | None) -> str | None:
        """The latest statement of a transaction the caller is holding open.

        ``None`` when there is none. A transaction only counts once a statement
        ran in it, by the same task or thread and within the same ``step`` of
        the test: rows a test inserted beforehand are not the application's
        transaction. ``session`` narrows the search to that session.
        """
        actor = _actor()
        everything = [(conn, held) for conn, group in list(self._held.items()) for held in group]
        for connection, held in everything:
            if held.actor != actor or held.step != step:
                continue
            if session is not None and (held.session is None or held.session() is not session):
                continue
            if held.is_open(connection) and not _autocommits(connection):
                return held.sql
        return None
