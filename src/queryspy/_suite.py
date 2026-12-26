"""What queries load for nothing, judged over a whole test run.

A repository function that loads each customer with its orders serves many tests,
and most of them look at something else. One test that does not read the orders
says nothing about the function. What says something is that no test does.

So each test only notes what became of what its queries loaded. The verdict
comes at the end, and only from a run that can give one: every test was there, and
every test passed. One that was deselected, or stopped at a failure, may have been
the one that reads it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from ._detect import Finding, unused
from ._loads import Use

__all__ = ["Note", "is_whole_suite", "judge", "notes_from"]


@dataclass(frozen=True)
class Note:
    """What one test saw of one thing that was loaded."""

    finding: Finding
    """What to report if nothing else read it."""
    used: bool


def notes_from(uses: Iterable[Use], origin: str) -> list[Note]:
    return [Note(replace(unused(use), origin=origin), use.used) for use in uses]


def judge(notes: Iterable[Note]) -> list[Finding]:
    """What every test left unread, each with its first test."""
    places: dict[tuple[str, str, str | None, str | None], list[Note]] = defaultdict(list)
    for note in notes:
        frame = note.finding.frame
        file, function = (None, None) if frame is None else (frame.filename, frame.function)
        places[note.finding.kind, note.finding.label, file, function].append(note)
    return [
        replace(group[0].finding, count=sum(note.finding.count for note in group))
        for group in places.values()
        if not any(note.used for note in group)
    ]


def is_whole_suite(config: pytest.Config, *, deselected: bool) -> bool:
    """Whether this run was asked for every test there is.

    A path on the command line that leaves out some of ``testpaths``, or that is
    not a directory, asks for less.
    """
    if deselected:
        return False
    asked = [Path(config.invocation_params.dir, argument).resolve() for argument in config.args]
    everything = [Path(config.rootpath, path).resolve() for path in config.getini("testpaths")]
    if not everything:
        return all(path.is_dir() for path in asked)
    return all(any(path.is_relative_to(start) for start in asked) for path in everything)
