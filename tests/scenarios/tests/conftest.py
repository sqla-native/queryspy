from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
from festival.models import Base, everything
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from queryspy import ignore
from queryspy._kinds import KINDS


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Every check there is, on every test."""
    for item in items:
        item.add_marker(pytest.mark.queryspy(fail_on=",".join(KINDS)))


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    with ignore():
        Base.metadata.create_all(engine)
        with Session(engine) as filler:
            filler.add_all(everything())
            filler.commit()
    with Session(engine) as session:
        yield session
    engine.dispose()


@asynccontextmanager
async def async_session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    with ignore():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as filler:
            filler.add_all(everything())
            await filler.commit()
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()
