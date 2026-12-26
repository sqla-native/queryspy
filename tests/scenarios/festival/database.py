"""Databases with the same rows in them, one for whoever asks.

They are filled once, into a file, and copied from there: a few hundred scenarios would
otherwise spend most of their time on adding the same rows."""

from __future__ import annotations

import atexit
import shutil
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from functools import cache
from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool, StaticPool

from .market import market
from .models import Base, everything


@cache
def _filled() -> Path:
    folder = tempfile.mkdtemp(prefix="festival-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    path = Path(folder, "festival.db")
    engine = create_engine(f"sqlite:///{path}", poolclass=NullPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([*everything(), *market()])
        session.commit()
    engine.dispose()
    return path


def _copied() -> sqlite3.Connection:
    copy = sqlite3.connect(":memory:", check_same_thread=False)
    source = sqlite3.connect(_filled())
    source.backup(copy)
    source.close()
    return copy


@contextmanager
def database() -> Iterator[Engine]:
    engine = create_engine("sqlite://", poolclass=StaticPool, creator=_copied)
    yield engine
    engine.dispose()


@asynccontextmanager
async def async_database() -> AsyncIterator[AsyncEngine]:
    with tempfile.TemporaryDirectory() as folder:
        path = shutil.copy(_filled(), folder)
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=StaticPool)
        async with engine.connect():
            pass  # Otherwise tasks that start together open a connection each.
        yield engine
        await engine.dispose()


@cache
def blocking_engine() -> Engine:
    """The engine of the synchronous half of the application."""
    engine = create_engine("sqlite://", poolclass=StaticPool, creator=_copied)
    engine.connect().close()
    return engine
