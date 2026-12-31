"""What happens before a test: fixtures, and the ``setUp()`` of a ``unittest`` case.

It is left out of the test it is for, and with ``queryspy_fixtures`` it is looked at on
its own. A fixture that calls the application's code can have an N+1 like any other
caller, and often it is the only one that calls it with enough rows to show.

A fixture runs once per test that needs it, and says the same thing each time. So what
is found is kept once for each place and reported at the end of the run, instead of
failing every test behind it. The loops a fixture writes itself are the suite's, and are
left alone like those of a test.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from ._detect import DEFAULT_THRESHOLD, Finding
from ._excuses import Excused
from ._frames import is_library_code, relative_to
from ._recorder import Recorder
from ._steps import code_of, following
from ._suite import says
from ._windows import adopting_threads, outside_the_test
from .api import record

__all__ = ["SetUps", "once_each"]


def once_each(findings: Iterable[Finding]) -> list[Finding]:
    """One finding for each thing, place and loop, by the set-up where it repeats most."""
    places: dict[tuple[Any, ...], Finding] = {}
    for finding in findings:
        places_of = [
            None if frame is None else (frame.filename, frame.function)
            for frame in (finding.frame, finding.loop)
        ]
        key = (finding.origin, finding.kind, finding.label, *places_of)
        if key not in places or finding.count > places[key].count:
            places[key] = finding
    return list(places.values())


@dataclass
class SetUps:
    """A plugin of its own, so that a run that does not ask for it has no hook more."""

    root: str
    is_test_file: Callable[[str], bool]
    test_loops: bool
    window: dict[str, Any]
    """What to record, as arguments of ``record()``."""
    found: list[Finding] = field(default_factory=list)
    hiding: list[tuple[str, bool]] = field(default_factory=list)
    """Every ``ignore()`` on the way, and whether it hid something."""
    excused: list[Excused] = field(default_factory=list)
    """What repeats and is not reported, for how it looks."""

    @contextmanager
    def check(self, function: Any) -> Iterator[None]:
        """Look at what ``function`` does while this is open, and nothing else does."""
        code = code_of(function)
        if code is None or is_library_code(code):
            with outside_the_test():
                yield
            return
        with (
            outside_the_test(),
            record(**self.window) as recorder,
            adopting_threads(recorder),
            following(recorder, code, self.is_test_file, test_loops=self.test_loops),
        ):
            yield
        self._note(recorder, f"{relative_to(code.co_filename, self.root)}::{code.co_qualname}")

    def _note(self, recorder: Recorder, origin: str) -> None:
        found = recorder.findings_and(self.excused, threshold=DEFAULT_THRESHOLD)
        said = [replace(finding, origin=origin) for finding in found]
        self.found = once_each([*self.found, *said])
        judged = recorder.judged_ignores()
        self.hiding.extend((says(block, self.root), of_use) for block, of_use in judged.items())

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[Any]
    ) -> Generator[None, object, object]:
        with self.check(fixturedef.func):
            return (yield)
