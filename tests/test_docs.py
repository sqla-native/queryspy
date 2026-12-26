"""What the docs say about versions and results follows the code."""

from __future__ import annotations

import re
from pathlib import Path

import queryspy

from .scenarios import festival
from .scenarios.festival.catalogue import SCENARIOS, Scenario

DOCS = Path(__file__).resolve().parent.parent / "docs"

AREAS = {
    "mistakes": "Relationships and queries, done wrong",
    "correct": "Relationships and queries, done well",
    "mappings": "Every kind of mapping",
    "reports": "Core, `text()`, reports and paging",
    "writing": "Writes",
    "services": "Repositories, jobs, caches, resolvers",
    "web": "FastAPI, Flask, Pydantic, Jinja",
    "waiting": "Asynchronous code and threads",
}


def _area(scenario: Scenario) -> str:
    return scenario.work.__module__.rsplit(".", 1)[-1]


def _table() -> str:
    lines = ["| Area | Mistakes reported | Correct code left alone |", "| --- | --: | --: |"]
    kept = [scenario for scenario in SCENARIOS.values() if scenario.gap is None]
    for area, title in AREAS.items():
        mistakes = [bool(scenario.expected) for scenario in kept if _area(scenario) == area]
        lines.append(f"| {title} | {sum(mistakes)} | {len(mistakes) - sum(mistakes)} |")
    mistakes = [bool(scenario.expected) for scenario in kept]
    lines.append(f"| **All** | **{sum(mistakes)}** | **{len(mistakes) - sum(mistakes)}** |")
    return "\n".join(lines)


def _gaps() -> str:
    lines = ["| Scenario | Gap | Why |", "| --- | --- | --- |"]
    for name, scenario in SCENARIOS.items():
        if scenario.gap is not None:
            gap = "missed" if scenario.expected else "false alarm"
            lines.append(f"| `{name}` | {gap} | {scenario.gap} |")
    return "\n".join(lines)


def test_ci_doc_quotes_the_current_release() -> None:
    text = (DOCS / "ci.md").read_text(encoding="utf-8")
    pinned = re.findall(r"`@v(\d+\.\d+\.\d+)`", text)
    reported = re.findall(r'"version": "(\d+\.\d+\.\d+)"', text)
    assert pinned == [queryspy.__version__], "docs/ci.md: the exact-release pin example"
    assert reported == [queryspy.__version__], "docs/ci.md: the JSON report example"


def test_the_published_results_are_those_of_the_scenarios() -> None:
    """``tests/test_scenarios.py`` checks that they are true. When this fails, paste the
    table it shows into ``docs/scenarios.md``."""
    assert festival.__all__ == sorted(AREAS)
    text = (DOCS / "scenarios.md").read_text(encoding="utf-8")
    assert _table() in text, _table()
    assert _gaps() in text, _gaps()
