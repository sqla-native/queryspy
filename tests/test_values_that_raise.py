"""Comparing the values of a user's own type must never break the user's test.

An array is the common case: two of them compare to an array, and asking whether
that is true raises.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import String, TypeDecorator, column, select, table, update
from sqlalchemy.orm import Session

from queryspy import record


class Undecided:
    def __bool__(self) -> bool:
        raise RuntimeError("the truth value of an array is ambiguous")


class Vector:
    def __eq__(self, other: object) -> Any:
        return Undecided()

    __hash__ = None  # type: ignore[assignment]


class VectorType(TypeDecorator[Vector]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str:
        return "vector"


DOCS = table("user", column("id"), column("name", VectorType()))


def _reads(session: Session) -> None:
    for _ in range(3):
        session.execute(select(DOCS.c.id).where(DOCS.c.name == Vector()).limit(5)).all()


def _writes(session: Session) -> None:
    for _ in range(3):
        session.execute(update(DOCS).values(name=Vector()))


@pytest.mark.parametrize(
    ("work", "kind"), [(_reads, "repeated_statement"), (_writes, "write_loop")]
)
def test_values_that_cannot_be_compared_are_reported(
    session: Session, work: Callable[[Session], None], kind: str
) -> None:
    with record(write_loops=True) as spy:
        work(session)
    assert [(finding.kind, finding.count) for finding in spy.findings()] == [(kind, 3)]
