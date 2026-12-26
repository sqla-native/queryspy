from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
from festival.database import async_database, blocking_engine, database
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from queryspy._kinds import KINDS


@pytest.fixture(scope="session", autouse=True)
def filled() -> None:
    """Before the first test, so that none of them is the one that fills it."""
    blocking_engine()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Every check there is, on every test."""
    for item in items:
        item.add_marker(pytest.mark.queryspy(fail_on=",".join(KINDS)))


@pytest.fixture
def session() -> Iterator[Session]:
    with database() as engine, Session(engine) as session:
        yield session


@asynccontextmanager
async def async_session() -> AsyncIterator[AsyncSession]:
    async with async_database() as engine, AsyncSession(engine) as session:
        yield session
