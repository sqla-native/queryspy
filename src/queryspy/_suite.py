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
from ._frames import relative_to
from ._kinds import names_of
from ._loads import Use
from ._windows import Ignore

__all__ = ["Note", "is_whole_suite", "judge", "marked_at", "notes_from", "of_no_use", "says"]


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


def says(block: Ignore, root: str) -> str:
    """An ``ignore()`` as it is in the source, and where."""
    kinds = [] if block.is_for_everything else names_of(block.kinds)
    where = replace(block.frame, filename=relative_to(block.frame.filename, root))
    return f"ignore({', '.join(map(repr, kinds))}) at {where}"


def marked_at(item: pytest.Item) -> str:
    """Where the marker that rules a test was put: on a module, a class or a function,
    whose other cases it rules as well."""
    node, _marker = next(iter(item.iter_markers_with_node("queryspy")))
    function = getattr(item, "originalname", None)
    if node is not item or function is None or item.parent is None:
        return node.nodeid
    return f"{item.parent.nodeid}::{function}"


def of_no_use(judged: Iterable[tuple[str, bool]]) -> list[str]:
    """What was meant to hide something and never did, in any test. In the same order
    every time, which the workers of xdist do not keep."""
    use: dict[str, bool] = {}
    for what, was_of_use in judged:
        use[what] = use.get(what, False) or was_of_use
    return sorted(what for what, was_of_use in use.items() if not was_of_use)


def _asks_for_less(config: pytest.Config) -> bool:
    """``--lf`` leaves out whole files without a word to the plugins, and so does an
    ``--ignore``. One in ``addopts`` is how a project says what its suite is."""
    given = config.invocation_params.args
    return bool(config.getoption("lf", False)) or any(
        str(argument).startswith("--ignore") for argument in given
    )


def _always_deselects(config: pytest.Config) -> int:
    """How many options in the project's own ``addopts`` deselect tests, or none if the
    command line has one too."""
    marks, words = config.getoption("markexpr", ""), config.getoption("keyword", "")
    tests = config.getoption("deselect", None) or []
    asked = {"-m": [marks] if marks else [], "-k": [words] if words else [], "--deselect=": tests}
    own = {str(argument) for argument in config.getini("addopts")}
    for option, values in asked.items():
        if not all(value in own or f"{option}{value}" in own for value in values):
            return 0
    return sum(bool(values) for values in asked.values())


def is_whole_suite(config: pytest.Config, *, deselections: int) -> bool:
    """Whether this run was asked for every test there is.

    A path on the command line that leaves out some of ``testpaths`` asks for less. In a
    project without them, that is any but its own folder and those right below, such
    as ``tests``. So does whatever deselects tests, which happened
    ``deselections`` times, unless the project always does it: pytest says so once for
    each kind of option, and a plugin that leaves out more adds one.
    """
    if deselections > _always_deselects(config) or _asks_for_less(config):
        return False
    asked = [Path(config.invocation_params.dir, argument).resolve() for argument in config.args]
    everything = [Path(config.rootpath, path).resolve() for path in config.getini("testpaths")]
    if not everything:
        root = Path(config.rootpath).resolve()
        return all(path.is_dir() and root in (path, path.parent) for path in asked)
    return all(any(path.is_relative_to(start) for start in asked) for path in everything)
