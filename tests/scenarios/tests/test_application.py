from __future__ import annotations

import asyncio
import inspect

import festival
import pytest
from festival.catalogue import SCENARIOS, Scenario
from festival.database import blocking_engine
from sqlalchemy.orm import Session

from queryspy import ignore

from .conftest import async_session

assert festival
IS_ASYNC = {name: inspect.iscoroutinefunction(case.work) for name, case in SCENARIOS.items()}


@pytest.mark.parametrize("name", [name for name in SCENARIOS if not IS_ASYNC[name]])
def test_sync(name: str, session: Session) -> None:
    SCENARIOS[name].work(session)


async def _run(scenario: Scenario) -> None:
    async with async_session() as session:
        await scenario.work(session)  # type: ignore[arg-type]


@pytest.mark.parametrize("name", [name for name in SCENARIOS if IS_ASYNC[name]])
def test_async(name: str) -> None:
    with ignore():
        blocking_engine()
    asyncio.run(_run(SCENARIOS[name]))
