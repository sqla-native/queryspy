"""What a project leaves out of its findings everywhere, by kind, label and place.

One line for each, written the way a run prints a baseline entry::

    lazy_load User.addresses
    lazy_load AuditLog.*
    repeated_statement SELECT ... FROM setting* at app/settings.py
    n_plus_one * at app/admin/*:export()

``*`` stands for anything, and is the only character with a meaning of its own: a label
can be SQL, where ``?`` and ``[`` are ordinary.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ._baseline import entry_for, identity_label
from ._detect import Finding
from ._kinds import parse_kinds

__all__ = ["Rule", "keep_reported", "parse_rules"]

# `` at app/models.py:load()``. A label can hold the word too, so what comes after it has
# to be a file: a name that ends in ``.py``, or a pattern.
_PLACE = re.compile(
    r" at (?P<file>[^\s:]*(?:\.py|\*[^\s:]*))(?::(?P<function>[^\s()]+)(?:\(\))?)?$"
)


@dataclass(frozen=True)
class Rule:
    """One line of the list."""

    text: str
    kinds: frozenset[str]
    label: str
    file: str
    function: str

    @property
    def has_place(self) -> bool:
        return (self.file, self.function) != ("*", "*")

    def covers(self, finding: Finding, root: str | None) -> bool:
        if finding.kind not in self.kinds:
            return False
        entry = entry_for(finding, root=root)
        # A statement is known by its shape, and can be written down in full.
        pattern = identity_label(finding.kind, self.label)
        return (
            (_fits(entry.label, pattern) or _fits(finding.label, self.label))
            and _fits((entry.file or "").replace("\\", "/"), self.file)
            and _fits(entry.function or "", self.function)
        )


def _fits(value: str, pattern: str) -> bool:
    anything = ".*".join(map(re.escape, pattern.split("*")))
    return re.fullmatch(anything, value) is not None


def _parse(line: str) -> Rule:
    text = " ".join(line.split())
    kind, _, rest = text.partition(" ")
    kinds = parse_kinds(kind)
    place = _PLACE.search(rest)
    label = rest if place is None else rest[: place.start()]
    if not kinds or not label:
        raise ValueError(
            f"{text!r} needs a kind and a label, such as 'lazy_load User.addresses' "
            "or 'lazy_load *'"
        )
    file, function = ("*", None) if place is None else place.group("file", "function")
    return Rule(text, kinds, label, file, function or "*")


def parse_rules(lines: str | Iterable[str]) -> tuple[Rule, ...]:
    """The rules of a list of lines, or of a text with one on each line. A line that
    cannot be read raises ``ValueError``: it would quietly ignore nothing."""
    lines = lines.splitlines() if isinstance(lines, str) else lines
    return tuple(_parse(line) for line in lines if line.strip())


def keep_reported(
    findings: Iterable[Finding], rules: tuple[Rule, ...], *, root: str | None
) -> tuple[list[Finding], set[Rule]]:
    """The findings that no rule covers, and the rules that covered one."""
    kept: list[Finding] = []
    of_use: set[Rule] = set()
    for finding in findings:
        covering = {rule for rule in rules if rule.covers(finding, root)}
        of_use |= covering
        if not covering:
            kept.append(finding)
    return kept, of_use
