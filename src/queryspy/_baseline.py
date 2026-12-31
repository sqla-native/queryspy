"""Baseline (ratchet) mode: fail on new findings, tolerate known ones.

Turning the gate on for the first time is the hard part of adopting any linter.
A suite that lights up in twenty places gets the gate switched back off, and
then nothing improves. A baseline records what is already there so the gate can
fail on *regressions* from day one, while the existing list is worked down.

**Identity deliberately excludes the line number and the count.** A finding is
the same finding after an unrelated edit shifts it down forty lines, or after a
fixture grows and turns eleven queries into fourteen. Keying on either would
make baselines expire constantly, which is the failure mode that makes people
abandon them.

**It is also stable across SQLAlchemy versions.** SQLAlchemy 2.0 renders an ORM
``SELECT`` with an alias per column (``project.id AS project_id``) and 2.1 does
not, so the same statement has two texts. Labels are compared with every
``AS <alias>`` removed, which also lets a baseline recorded on one version gate
a suite running on the other.

Literal values are replaced by ``?`` on both sides too. Since 0.7 a
``repeated_statement`` label is written that way, so that a loop formatting
each value into its SQL is one finding rather than one per value; normalizing
the file side as well keeps a baseline written by 0.6 matching.

**A repeated statement is known by its shape.** Adding a column to a model
renames every ``SELECT`` on its table, which read as a baseline full of new
findings after every migration. Since 0.8 the outermost select list is collapsed
to ``...`` (``DISTINCT`` kept) and schema qualifiers are dropped, so a new column,
or a schema one engine renders and another does not, keeps the entry, while a
new ``WHERE``, join, ``DISTINCT`` or call site is still new. The label stays
readable SQL, so a baseline diff still says what changed. Files written before
0.8 are reshaped as they are read.

**The loop is a part of it.** A project that keeps its queries in functions of their own
has the loops elsewhere, and a new loop over a function that is already in the file is a
new N+1. The loop is known by its file and function, like the query. An entry without one,
as every file from before 0.13 has, stands for any loop, and so does a finding whose loop
is not known.

**It also excludes which test found it.** Findings are attributed to the ORM
call site, so two tests exercising the same helper produce one entry, not two.
That is the intent: a baseline tracks code locations that have a problem, not
occurrences in a test suite. Adding a test that touches known-bad code is not a
regression, and should not fail the build; changing the code so a *new* place
has the problem is, and does.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ._detect import BEFORE_A_SIGN, Finding, normalize_literals
from ._frames import relative_to
from ._sql import same_lists

__all__ = [
    "BaselineEntry",
    "canonical_label",
    "entry_for",
    "identity_label",
    "load",
    "moved",
    "prune",
    "save",
    "split",
    "stale",
    "statement_shape",
]

# `AS` followed by one identifier, bare or quoted the way the dialects quote
# them: "double", `backtick` or [bracket].
_ALIAS = re.compile(r' AS (?:"[^"]*"|`[^`]*`|\[[^\]]*\]|\w+)')


# Up to 0.13.1 a label kept the sign of a number: ``id = -?``.
_SIGN = re.compile(rf"({BEFORE_A_SIGN})-\?")


def canonical_label(label: str) -> str:
    """``label`` with every ``AS <alias>`` removed and literals replaced by ``?``. Up to
    0.16.1 a label also kept the length of a list that was written into its SQL.

    The aliases are rendering, not identity: SQLAlchemy 2.0 writes
    ``SELECT project.id AS project_id`` where 2.1 writes ``SELECT project.id``.
    """
    return same_lists(_SIGN.sub(r"\1?", normalize_literals(_ALIAS.sub("", label))))


# A name as the dialects write one: bare, "double", `backtick` or [bracket].
_NAME = r'(?:"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|\w+)'
_SELECT_HEAD = re.compile(r"(SELECT)\b(\s+DISTINCT\b)?", re.IGNORECASE)
# What decides where the select list ends: quoted text is skipped, parentheses
# nest, and the first FROM outside them ends it.
_LIST_TOKENS = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|\(|\)|\bFROM\b""", re.IGNORECASE
)
# A schema on a column, ``s.t.c`` or ``db.s.t.c``: every name but the last two. All of
# them at once, because a label is reshaped again when its file is read. Not on a name
# that continues a dotted chain, or that sits inside a quoted one.
_SCHEMA_ON_COLUMN = re.compile(rf"(?<![\w.\"`\]])(?:{_NAME}\.)+(?={_NAME}\.{_NAME})")
# A schema on a table, ``FROM s.t``: the first of two names after FROM or JOIN. Of a
# longer name the pattern above has left two.
_SCHEMA_ON_TABLE = re.compile(rf"\b(FROM|JOIN)(\s+){_NAME}\.(?={_NAME})", re.IGNORECASE)


def _top_level_from(sql: str, start: int) -> int | None:
    depth = 0
    for match in _LIST_TOKENS.finditer(sql, start):
        token = match.group()
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0 and token.upper() == "FROM":
            return match.start()
    return None


def _collapse_select_list(sql: str) -> str:
    head = _SELECT_HEAD.match(sql)
    if head is None:
        return sql
    end = _top_level_from(sql, head.end())
    if end is None:
        return sql
    return f"{head.group(1)}{head.group(2) or ''} ... {sql[end:]}"


def statement_shape(sql: str) -> str:
    """``sql`` with its outermost select list collapsed to ``...`` and its
    schemas dropped: what a repeated statement is known by across runs.

    The columns change when a model gains one, and the schema is the engine's
    to decide; neither makes the statement a different query. A statement that
    does not start with ``SELECT`` keeps its text, schemas aside.
    """
    shape = _collapse_select_list(sql)
    return _SCHEMA_ON_TABLE.sub(r"\1\2", _SCHEMA_ON_COLUMN.sub("", shape))


def identity_label(kind: str, label: str) -> str:
    """The label a baseline compares. Only a statement is reshaped: a lazy or
    column load is named by its model or relationship path, not by SQL."""
    label = canonical_label(label)
    return statement_shape(label) if kind == "repeated_statement" else label


@dataclass(frozen=True)
class BaselineEntry:
    """A known finding, identified by what does not move."""

    kind: str
    label: str
    file: str | None
    function: str | None
    loop_file: str | None = None
    loop_function: str | None = None

    @property
    def of_any_loop(self) -> BaselineEntry:
        return replace(self, loop_file=None, loop_function=None)

    def as_dict(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "kind": self.kind,
            "label": self.label,
            "file": self.file,
            "function": self.function,
        }
        if self.loop_file:
            item["loop"] = {"file": self.loop_file, "function": self.loop_function}
        return item

    def __str__(self) -> str:
        where = f" at {self.file}:{self.function}()" if self.file else ""
        loop = f" in a loop at {self.loop_file}:{self.loop_function}()" if self.loop_file else ""
        return f"{self.kind} {self.label}{where}{loop}"


def _order(entry: BaselineEntry) -> tuple[str, ...]:
    return (
        entry.kind,
        entry.label,
        entry.file or "",
        entry.function or "",
        entry.loop_file or "",
        entry.loop_function or "",
    )


class _Known:
    """Whether an entry is one of ``entries``, by a loop that either side may not know."""

    def __init__(self, entries: Iterable[BaselineEntry]) -> None:
        self._entries = frozenset(entries)
        self._of_some_loop = {entry.of_any_loop for entry in self._entries}

    def __contains__(self, entry: BaselineEntry) -> bool:
        anywhere = entry.of_any_loop
        if entry == anywhere:
            return entry in self._of_some_loop
        return entry in self._entries or anywhere in self._entries


def entry_for(finding: Finding, *, root: str | None = None) -> BaselineEntry:
    """The baseline identity of a finding."""
    frame, loop = finding.frame, finding.loop
    return BaselineEntry(
        kind=finding.kind,
        label=identity_label(finding.kind, finding.label),
        file=None if frame is None else relative_to(frame.filename, root),
        function=None if frame is None else frame.function,
        loop_file=None if loop is None else relative_to(loop.filename, root),
        loop_function=None if loop is None else loop.function,
    )


def load(path: Path) -> set[BaselineEntry]:
    """Read a baseline file. A missing file is an empty baseline, not an error.

    Labels are canonicalized on the way in, so a file written with SQLAlchemy
    2.0's aliases, or before statements were known by their shape, still
    matches.
    """
    if not path.exists():
        return set()
    document = json.loads(path.read_text(encoding="utf-8"))
    return {_entry_from(item) for item in document.get("entries", [])}


def _entry_from(item: dict[str, Any]) -> BaselineEntry:
    """The identity of one entry as the file holds it."""
    loop = item.get("loop") or {}
    return BaselineEntry(
        kind=item["kind"],
        label=identity_label(item["kind"], item["label"]),
        file=item.get("file"),
        function=item.get("function"),
        loop_file=loop.get("file"),
        loop_function=loop.get("function"),
    )


def save(
    path: Path,
    findings: list[Finding],
    *,
    version: str,
    root: str | None = None,
    keep: Iterable[BaselineEntry] = (),
) -> int:
    """Write a baseline from these findings, and from the entries to ``keep``. Returns
    how many were recorded."""
    entries = sorted(
        {entry_for(finding, root=root) for finding in findings}.union(keep), key=_order
    )
    document = {
        "tool": "queryspy",
        "version": version,
        "entries": [entry.as_dict() for entry in entries],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, document)
    return len(entries)


def _write(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def moved(before: set[BaselineEntry], after: set[BaselineEntry]) -> list[str]:
    """How a baseline changed, one line for each kind that did."""
    lines = []
    for kind in sorted({entry.kind for entry in before ^ after}):
        added = sum(entry.kind == kind for entry in after - before)
        removed = sum(entry.kind == kind for entry in before - after)
        total = sum(entry.kind == kind for entry in after)
        lines.append(f"{kind}: {added} added, {removed} removed, {total} now")
    return lines


def prune(path: Path, gone: list[BaselineEntry]) -> None:
    """Remove these entries from the file and touch nothing else.

    The entries that stay are written back as they were, not in today's form, so
    the diff of a pruned baseline holds only deletions.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    removed = set(gone)
    document["entries"] = [e for e in document["entries"] if _entry_from(e) not in removed]
    _write(path, document)


def split(
    findings: list[Finding], baseline: set[BaselineEntry], *, root: str | None = None
) -> tuple[list[Finding], list[Finding]]:
    """Partition findings into (new, already known)."""
    new: list[Finding] = []
    known: list[Finding] = []
    tolerated = _Known(baseline)
    for finding in findings:
        target = known if entry_for(finding, root=root) in tolerated else new
        target.append(finding)
    return new, known


def stale(
    baseline: set[BaselineEntry], seen: list[Finding], *, root: str | None = None
) -> list[BaselineEntry]:
    """Baseline entries that no longer occur - fixed, or moved.

    Surfaced so the file gets pruned as things improve, rather than quietly
    accumulating entries that protect nothing.
    """
    occurred = _Known(entry_for(finding, root=root) for finding in seen)
    return sorted((entry for entry in baseline if entry not in occurred), key=_order)
