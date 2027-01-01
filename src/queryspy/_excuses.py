"""Repeats that were seen and not reported.

Some rules know that a repeat is no problem. Others go by how it looks: values that move
on like pages, a loop that cuts a list. Those can be wrong, and nobody would see it, so a
run says what they left out. It is no finding: it fails nothing, and neither a report nor a
baseline has it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from ._frames import relative_to

if TYPE_CHECKING:
    from ._detect import Finding

__all__ = ["Excuse", "Excused", "say_what_was_excused"]


class Excuse(Enum):
    """Why a repeat is left alone, in the words that a run uses for it."""

    CERTAIN = "no guess"
    PAGES = "pages of a result"
    CHUNKS = "chunks of a list"
    KEY_RANGES = "ranges of a key"
    ANSWER = "waiting for an answer"
    ROUNDS = "rounds of a worker"
    RETRY = "tried again after an error"


@dataclass(frozen=True)
class Excused:
    """One repeat, described as the finding it would have been."""

    finding: Finding
    excuse: Excuse


def _where(finding: Finding, root: str) -> str:
    # The loop says more than the function that sent the query, which can serve many.
    frame = finding.loop or finding.frame
    if frame is None:
        return finding.label
    return str(replace(frame, filename=relative_to(frame.filename, root)))


def say_what_was_excused(excused: Iterable[Excused], *, root: str, with_places: bool) -> list[str]:
    """The lines for the end of a run: how many there are of each, or where. One for each
    place, however many tests and statements came by, with the most that one repeated."""
    places: dict[tuple[str, str], int] = {}
    for each in excused:
        key = (each.excuse.value, _where(each.finding, root))
        places[key] = max(each.finding.count, places.get(key, 0))
    start = (
        "queryspy: 1 repeat looks deliberate and was not reported:"
        if len(places) == 1
        else f"queryspy: {len(places)} repeats look deliberate and were not reported:"
    )
    if with_places:
        lines = [f"  - {why} at {where}, {count} times" for (why, where), count in places.items()]
        return [start, *sorted(lines)]
    kinds = Counter(why for why, _where in places)
    counts = ", ".join(f"{why} ({number})" for why, number in sorted(kinds.items()))
    return [f"{start} {counts}", "  run with -v to see where"]
