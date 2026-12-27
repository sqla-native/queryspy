"""Whether code sends more queries when there is more data.

That is what an N+1 is. A repeat within one run is only a sign of it, which needs a
threshold and can be deliberate. Two runs over a different number of rows need neither:
whatever ran more often the second time ran once for each of something.

Each statement is compared with itself, and not the two totals. A cache that was filled
by the first run would hide a loop in the total, and so would a query that is skipped.
A statement that runs for the first time is not growth, because an empty list has
nothing to load for: one that runs twice where there was none is.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from ._recorder import ExecutedStatement
from ._shapes import shape_of

__all__ = ["Growth", "grown"]


@dataclass(frozen=True)
class Growth:
    """A statement that ran more often when there was more data."""

    before: int
    after: int
    statement: ExecutedStatement


def _by_shape(statements: Iterable[ExecutedStatement]) -> dict[str, list[ExecutedStatement]]:
    """Every run of each statement. What one flush writes counts once: without
    ``RETURNING`` it takes one ``INSERT`` per new row, and the application cannot help it."""
    shapes: dict[str, list[ExecutedStatement]] = defaultdict(list)
    for statement in statements:
        if statement.ignored:
            continue
        runs = shapes[shape_of(statement.sql)]
        if statement.flush is None or statement.flush not in {run.flush for run in runs[-1:]}:
            runs.append(statement)
    return shapes


def grown(before: Iterable[ExecutedStatement], after: Iterable[ExecutedStatement]) -> list[Growth]:
    """What ran more often in the second run, the largest growth first."""
    first = _by_shape(before)
    found = [
        Growth(len(first.get(shape, ())), len(runs), runs[-1])
        for shape, runs in _by_shape(after).items()
        if len(runs) > max(len(first.get(shape, ())), 1)
    ]
    return sorted(found, key=lambda growth: growth.before - growth.after)
