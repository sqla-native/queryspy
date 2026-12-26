"""The detectors.

Three find an N+1. They are applied in order of precision. Each claims the records it
explains so the same queries are never reported twice:

1. ``lazy_load``          - keyed on ``lazy_loaded_from`` (constitution rule 7)
2. ``column_load``        - keyed on ``is_column_load`` alone
3. ``repeated_statement`` - the strategy-agnostic backstop over what is left

The third exists because the first two structurally cannot see a loop of
``session.get()`` calls, or parents fetched one at a time: those are not ORM
lazy loads at all, just a loop of ordinary queries. It groups statements by
their text with literal values replaced by ``?`` (``normalize_literals``), so a
loop that formats each id into the SQL is the same loop as one that binds it.

A probe is left out of it: a statement with no ``FROM`` and no bound parameter,
such as ``SELECT 1`` or ``SELECT now()``. Nothing in it depends on an item, so
running it again is a ping, a clock read or a lock check, never one query per
item (``is_probe``).

Two more work from records of their own and are off until asked for:
``write_loop``, the same thing done with writes, and ``cartesian_load``, one
query that joins two collections side by side.

The others are different problems, and one of each is enough to report:
``call_in_transaction``, a call to the outside world made while a transaction was
open, ``blocking_query``, a query that stops the event loop, ``missing_index``, a
lookup that reads a whole table, and ``unused_eager_load`` and ``unused_column``,
what a query loads and nothing reads. They are recorded only on request, and
``n_plus_one`` never means them.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ._batches import is_batched
from ._kinds import CALL_IN_TRANSACTION, CARTESIAN_LOAD, KINDS, WRITE_LOOP
from ._loads import Use, uses
from ._reads import Load
from ._sql import render
from ._writes import describe, writes_on_purpose

if TYPE_CHECKING:
    # Import-time only: _recorder imports detect() at runtime, and routing this
    # edge through TYPE_CHECKING keeps that from being a cycle.
    from ._frames import AppFrame
    from ._recorder import CallRecord, CartesianRecord, EventRecord, QueryRecord

    Placed = CallRecord | CartesianRecord | EventRecord

__all__ = [
    "Finding",
    "detect",
    "detect_calls",
    "detect_cartesian",
    "detect_events",
    "detect_unused",
    "detect_writes",
    "is_probe",
    "normalize_literals",
    "unused",
]

DEFAULT_THRESHOLD = 2
"""Two identical round trips is already the N+1 shape - one per parent row. A
higher default would let a two-item collection slip through unreported."""


# One token at a time: a quoted identifier (kept as it is), a string literal, or
# a number that is not part of a name or a bind parameter (``t1``, ``:id_1``).
_LITERAL = re.compile(
    r"""("(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])"""  # quoted identifier: keep
    r"|'(?:[^']|'')*'"  # string literal
    r"|(?<![\w:$@.])\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w.])"  # number
)


# Quoted text, so a FROM inside a string or a quoted name is not a clause.
_QUOTED = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]""")
# FROM as a keyword. Oracle's and MySQL's DUAL is a stand-in that reads nothing.
_FROM = re.compile(r"\bFROM\b(?!\s+DUAL\b)", re.IGNORECASE)
# A bound parameter: ``:name``, as ``text()`` finds it (so a ``::`` cast is
# not one, and one inside a string is), or an expanding IN list.
_PARAMETER = re.compile(r"(?<![:\w\\]):\w+(?!:)|__\[POSTCOMPILE_")


def is_probe(sql: str) -> bool:
    """Whether ``sql`` reads no table and takes no parameter.

    Such a statement returns the same thing however often it runs, so a loop of
    it cannot be one query per item. A function called with a parameter is not
    a probe: ``SELECT balance(:account)`` per account is a round trip per item.
    """
    if _PARAMETER.search(sql):
        return False
    return _FROM.search(_QUOTED.sub("", sql)) is None


def _keep_identifiers(match: re.Match[str]) -> str:
    return match.group(1) or "?"


def normalize_literals(sql: str) -> str:
    """``sql`` with every string and numeric literal replaced by ``?``.

    Values formatted into the text - ``text(f"... WHERE id = {i}")``, or
    ``literal_binds`` - would otherwise make each statement of a loop unique.
    Bound parameters are already placeholders and are left alone, as are
    identifiers, quoted or not, that happen to contain digits.
    """
    return _LITERAL.sub(_keep_identifiers, sql)


@dataclass(frozen=True)
class Finding:
    """One detected problem, aggregated over the queries that evidence it."""

    kind: str
    label: str
    count: int
    sql: str
    frame: AppFrame | None
    entity: str | None = None
    uselist: bool | None = None
    origin: str | None = None
    """Where this finding came from, when something upstream knows - the pytest
    plugin fills in the test node id. Detection never sets it."""


def _build(kind: str, label: str, group: list[QueryRecord]) -> Finding:
    first = group[0]
    return Finding(
        kind=kind,
        label=label,
        count=len(group),
        sql=first.sql,
        frame=next((r.frame for r in group if r.frame is not None), None),
        entity=first.entity,
        uselist=first.uselist,
    )


AskedFor = Callable[[Any], bool]
"""Whether a step is one the test comes back to by a loop of its own."""


def _never(step: Any) -> bool:
    return False


def _collect(
    records: list[QueryRecord],
    candidates: list[int],
    kind: str,
    key: Callable[[QueryRecord], str | None],
    threshold: int,
    claimed: set[int],
    by_step: bool,
    asked_for: AskedFor,
    is_deliberate: Callable[[list[QueryRecord]], bool] = lambda group: False,
) -> list[Finding]:
    """Group ``candidates`` (indices into ``records``) and emit findings.

    Every index in an emitted group is added to ``claimed`` so a later, less
    precise detector does not report the same queries again.

    With ``by_step`` a group is counted within each step of the test, and one
    that repeats in several steps is still one finding, described by the step
    where it repeats most. Two groups that repeat are not reported: one from a
    step the test has ``asked_for`` in a loop, and one that ``is_deliberate``.
    """
    grouped: dict[str, dict[Any, list[int]]] = defaultdict(lambda: defaultdict(list))
    for index in candidates:
        group_key = key(records[index])
        if group_key is not None:
            grouped[group_key][records[index].step if by_step else None].append(index)

    findings: list[Finding] = []
    for label, steps in grouped.items():
        groups = [
            indices
            for step, indices in steps.items()
            if len(indices) >= threshold and not asked_for(step)
        ]
        excused = [group for group in groups if is_deliberate([records[i] for i in group])]
        claimed.update(*excused)
        repeated = [group for group in groups if group not in excused]
        if not repeated:
            continue
        findings.append(_build(kind, label, [records[i] for i in max(repeated, key=len)]))
        claimed.update(*repeated)
    return findings


def _lazy_key(record: QueryRecord) -> str | None:
    if not record.is_lazy_load:
        return None
    return record.path or record.entity or record.sql


def _column_key(record: QueryRecord) -> str | None:
    if not record.is_column_load:
        return None
    return record.entity or record.sql


def _once_for_one_parent(group: list[QueryRecord]) -> bool:
    """Whether SQLAlchemy looked twice at one relationship of one object. It does
    when a new object is tied to its only counterpart: once for the one it takes
    the place of, and once more when that is flushed."""
    parents = [record.parent for record in group]
    return len(parents) == 2 and None is not parents[0] == parents[1]


def _pages_or_chunks(group: list[QueryRecord]) -> bool:
    return is_batched((record.statement, record.parameters) for record in group)


def _statement_key(record: QueryRecord) -> str | None:
    if record.is_eager_load:
        return None
    sql = record.sql
    return None if is_probe(sql) else normalize_literals(sql)


def detect(
    records: list[QueryRecord],
    *,
    threshold: int = DEFAULT_THRESHOLD,
    by_step: bool = False,
    asked_for: AskedFor = _never,
) -> list[Finding]:
    """Return every problem visible in one recording window, worst first.

    ``by_step`` counts repeats within each step of the test instead of over the
    whole window, so the same call made twice in a test is not a loop.
    """
    # Dropped before grouping, so an ignored block cannot even contribute to the
    # count that pushes an unignored group over the threshold.
    records = [record for record in records if not record.ignored]
    claimed: set[int] = set()
    everything = list(range(len(records)))

    findings = _collect(
        records,
        everything,
        "lazy_load",
        _lazy_key,
        threshold,
        claimed,
        by_step,
        asked_for,
        _once_for_one_parent,
    )
    findings += _collect(
        records, everything, "column_load", _column_key, threshold, claimed, by_step, asked_for
    )

    remaining = [i for i in everything if i not in claimed]
    findings += _collect(
        records,
        remaining,
        "repeated_statement",
        _statement_key,
        threshold,
        claimed,
        by_step,
        asked_for,
        _pages_or_chunks,
    )

    findings.sort(key=lambda f: (-f.count, f.label))
    return findings


def detect_writes(
    records: list[QueryRecord],
    *,
    threshold: int,
    by_step: bool,
    asked_for: AskedFor = _never,
) -> list[Finding]:
    """One finding per statement that wrote its rows one at a time."""
    findings = _collect(
        records,
        list(range(len(records))),
        WRITE_LOOP,
        lambda record: normalize_literals(record.sql),
        threshold,
        set(),
        by_step,
        asked_for,
        writes_on_purpose,
    )
    return [replace(finding, label=describe(finding.sql)) for finding in findings]


def detect_calls(records: Iterable[CallRecord]) -> list[Finding]:
    """One finding per host and place in the code that calls it."""
    return _by_place(CALL_IN_TRANSACTION, records)


def detect_cartesian(records: Iterable[CartesianRecord]) -> list[Finding]:
    """One finding per set of collections and place in the code that loads them."""
    return _by_place(CARTESIAN_LOAD, records)


def detect_events(records: Iterable[EventRecord]) -> list[Finding]:
    """One finding per kind, label and place in the code."""
    kinds: dict[str, list[EventRecord]] = defaultdict(list)
    for record in records:
        kinds[record.kind].append(record)
    return [finding for kind in KINDS for finding in _by_place(kind, kinds[kind])]


def detect_unused(loads: Iterable[Load]) -> list[Finding]:
    """One finding per thing and place that loaded it for nothing."""
    return [unused(use) for use in uses(loads) if not use.used]


def unused(use: Use) -> Finding:
    """What to report about ``use``. The statement is only written out where
    there is something to report."""
    return Finding(
        kind=use.kind,
        label=use.label,
        count=use.count,
        sql="" if use.used else render(use.statement),
        frame=use.frame,
    )


def _by_place(kind: str, records: Iterable[Placed]) -> list[Finding]:
    """Findings of a kind that is a problem the first time it happens."""
    grouped: dict[tuple[str, str | None, str | None], list[Placed]] = defaultdict(list)
    for record in records:
        frame = record.frame
        file, function = (None, None) if frame is None else (frame.filename, frame.function)
        grouped[record.label, file, function].append(record)
    findings = [
        Finding(
            kind=kind,
            label=group[0].label,
            count=len(group),
            sql=group[0].sql,
            frame=group[0].frame,
        )
        for group in grouped.values()
    ]
    findings.sort(key=lambda f: (-f.count, f.label))
    return findings
