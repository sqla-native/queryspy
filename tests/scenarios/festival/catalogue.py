"""What queryspy is expected to say about each function of the application.

``found`` and ``silent`` are promises. ``missed`` and ``mistaken`` are known gaps:
they are strict too, so closing one means moving it to the promises.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

import sqlalchemy
from sqlalchemy.orm import Session

Work = Callable[[Session], Any]
F = TypeVar("F", bound=Work)

SQLALCHEMY = tuple(int(part) for part in re.findall(r"\d+", sqlalchemy.__version__)[:3])


@dataclass(frozen=True)
class Scenario:
    work: Work
    expected: dict[str, str]
    """The label of each finding, or a part of it, by kind, with " and " between two of
    one kind. Empty for correct code."""
    gap: str | None = None
    """Why queryspy does not live up to it yet."""
    since: tuple[int, ...] = ()
    """The first SQLAlchemy that says enough for it."""

    @property
    def holds(self) -> bool:
        return self.gap is None and self.since <= SQLALCHEMY


SCENARIOS: dict[str, Scenario] = {}


def _entry(
    expected: dict[str, str], gap: str | None = None, since: tuple[int, ...] = ()
) -> Callable[[F], F]:
    def register(work: F) -> F:
        assert work.__name__ not in SCENARIOS, work.__name__
        SCENARIOS[work.__name__] = Scenario(work, expected, gap, since)
        return work

    return register


def found(*, since: tuple[int, ...] = (), **expected: str) -> Callable[[F], F]:
    """A mistake that has to be reported, as these kinds and nothing else."""
    return _entry(expected, since=since)


def silent(work: F) -> F:
    """Correct code. A report about it would be a false alarm."""
    return _entry({})(work)


def missed(why: str, **expected: str) -> Callable[[F], F]:
    """A mistake that is not reported yet."""
    return _entry(expected, why)


def mistaken(why: str) -> Callable[[F], F]:
    """Correct code that is reported all the same."""
    return _entry({}, why)
