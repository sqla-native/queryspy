"""What queryspy is expected to say about each function of the application.

``found`` and ``silent`` are promises. ``missed`` and ``mistaken`` are known gaps:
they are strict too, so closing one means moving it to the promises.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy.orm import Session

Work = Callable[[Session], Any]
F = TypeVar("F", bound=Work)


@dataclass(frozen=True)
class Scenario:
    work: Work
    expected: dict[str, str]
    """The label of each finding, or a part of it, by kind. Empty for correct code."""
    gap: str | None = None
    """Why queryspy does not live up to it yet."""


SCENARIOS: dict[str, Scenario] = {}


def _entry(expected: dict[str, str], gap: str | None = None) -> Callable[[F], F]:
    def register(work: F) -> F:
        assert work.__name__ not in SCENARIOS, work.__name__
        SCENARIOS[work.__name__] = Scenario(work, expected, gap)
        return work

    return register


def found(**expected: str) -> Callable[[F], F]:
    """A mistake that has to be reported, as these kinds and nothing else."""
    return _entry(expected)


def silent(work: F) -> F:
    """Correct code. A report about it would be a false alarm."""
    return _entry({})(work)


def missed(why: str, **expected: str) -> Callable[[F], F]:
    """A mistake that is not reported yet."""
    return _entry(expected, why)


def mistaken(why: str) -> Callable[[F], F]:
    """Correct code that is reported all the same."""
    return _entry({}, why)
