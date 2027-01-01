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
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from ._batches import batched_as, is_one_question, key_of_the_items
from ._excuses import Excuse, Excused
from ._kinds import CALL_IN_TRANSACTION, CARTESIAN_LOAD, KINDS, WRITE_LOOP
from ._loads import Use, uses
from ._purpose import (
    goes_in_rounds,
    goes_over_items,
    loop_of,
    splits_a_list,
    starts_from_each_item,
    tries_again,
    waits_for_an_answer,
)
from ._reads import Load
from ._sql import render, same_lists
from ._writes import describe, writes_on_purpose

if TYPE_CHECKING:
    # Import-time only: _recorder imports detect() at runtime, and routing this
    # edge through TYPE_CHECKING keeps that from being a cycle.
    from ._frames import AppFrame
    from ._recorder import CallRecord, CartesianRecord, EventRecord, QueryRecord
    from ._windows import Ignore

    Placed = CallRecord | CartesianRecord | EventRecord

__all__ = [
    "Finding",
    "detect",
    "detect_calls",
    "detect_cartesian",
    "detect_events",
    "detect_unused",
    "detect_writes",
    "ignores_of_use",
    "is_probe",
    "normalize_literals",
    "unused",
]

DEFAULT_THRESHOLD = 2
"""Two identical round trips is already the N+1 shape - one per parent row. A
higher default would let a two-item collection slip through unreported."""


# What a minus follows when it is a sign: an operator or a word that a value comes after.
# Behind a name, a value or a bracket it takes one from the other.
BEFORE_A_SIGN = (
    r"(?:[=<>(\[,+*/%]\s*|-\s+|(?i:\b(?:SELECT|WHERE|AND|OR|NOT|BETWEEN|LIKE|IN|IS"
    r"|WHEN|THEN|ELSE|LIMIT|OFFSET|BY|RETURNING))\s+)"
)
# One token at a time: a quoted identifier (kept as it is), a string literal, or
# a number that is not part of a name or a bind parameter (``t1``, ``:id_1``). The
# brackets of ``ARRAY[1, 2]`` are no quotes.
_LITERAL = re.compile(
    r"""("(?:[^"]|"")*"|`[^`]*`|(?<!\b(?i:ARRAY))\[[^\]]*\])"""  # quoted identifier: keep
    r"|'(?:[^']|'')*'"  # string literal
    rf"|(?:({BEFORE_A_SIGN})-|(?<![\w:$@.]))"  # a sign, or the start of a value
    r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w.])"  # number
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
    return match[1] or f"{match[2] or ''}?"


def _keep_signs(match: re.Match[str]) -> str:
    return match[1] or (f"{match[2]}-?" if match[2] else "?")


def normalize_literals(sql: str, *, signs: bool = False) -> str:
    """``sql`` with every string and numeric literal replaced by ``?``.

    Values formatted into the text - ``text(f"... WHERE id = {i}")``, or
    ``literal_binds`` - would otherwise make each statement of a loop unique.
    Bound parameters are already placeholders and are left alone, as are
    identifiers, quoted or not, that happen to contain digits.

    A sign is part of the number: a loop over -4 and 5 runs one statement.
    ``signs`` leaves it in the text.
    """
    return _LITERAL.sub(_keep_signs if signs else _keep_identifiers, sql)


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
    loop: AppFrame | None = None
    """The innermost loop that the queries came from, where it is known: under pytest.
    ``frame`` is where they were sent, which is often a function that does nothing wrong."""
    origin: str | None = None
    """Where this finding came from, when something upstream knows - the pytest
    plugin fills in the test node id. Detection never sets it."""
    same_values: bool = False
    """Whether a repeated statement was given the same values every time, so that one run
    would do."""
    key: str | None = None
    """The column that a repeated statement compared with another value in each run, as the
    SQL names it."""


def _runs(group: list[QueryRecord]) -> list[tuple[Any, Any]]:
    return [(record.statement, record.parameters) for record in group]


def _build(kind: str, label: str, group: list[QueryRecord]) -> Finding:
    first = group[0]
    runs = _runs(group) if kind == "repeated_statement" else []
    return Finding(
        kind=kind,
        label=label,
        count=len(group),
        sql=first.sql,
        frame=next((r.frame for r in group if r.frame is not None), None),
        entity=first.entity,
        uselist=first.uselist,
        loop=_loop(first),
        same_values=bool(runs) and is_one_question(runs),
        key=key_of_the_items(runs),
    )


_Place = tuple[str, str] | None


def _place(frame: AppFrame | None) -> _Place:
    return None if frame is None else (frame.filename, frame.function)


def _loop(record: QueryRecord) -> AppFrame | None:
    # Without the stacks a finding names no place, this one included.
    return None if record.frame is None else loop_of(record)


AskedFor = Callable[[Any], bool]
"""Whether a step is one the test comes back to by a loop of its own."""


def _never(step: Any) -> bool:
    return False


@dataclass
class _Repeats:
    """One search for what repeats among ``records``, from the most precise kind to
    the least. A record that one kind explains is claimed, and no later kind looks at it.

    With ``by_step`` a group is counted within each step of the test. What repeats in
    several steps is still one finding for each place in the code and each loop that leads
    there, described by the step where it repeats most. Two groups that repeat are not
    reported: one from a step the test has ``asked_for`` in a loop, and one that is
    deliberate.
    """

    records: list[QueryRecord]
    threshold: int
    by_step: bool
    asked_for: AskedFor
    heeds_ignores: bool = True
    claimed: set[int] = field(default_factory=set)
    of_use: set[Ignore] = field(default_factory=set)
    """The ``ignore()`` blocks around what was found, for a search that does not heed them."""
    excused: list[Excused] | None = None
    """Where to put what repeats and is not reported for how it looks, if anywhere."""

    def find(
        self,
        kind: str,
        key: Callable[[QueryRecord], str | None],
        excuse_for: Callable[[list[QueryRecord]], Excuse | None],
    ) -> list[Finding]:
        findings: list[Finding] = []
        for label, steps in self._group(kind, key).items():
            self._claim_what_is_let_go(steps.values())
            groups = [
                indices
                for step, indices in steps.items()
                if len(indices) >= self.threshold and not self.asked_for(step)
            ]
            repeated = self._not_excused(kind, label, groups, excuse_for)
            if not repeated:
                continue
            places: dict[tuple[_Place, _Place], list[list[int]]] = defaultdict(list)
            for group in repeated:
                # All of a group came the same way, so by the same loop.
                loop = _place(_loop(self.records[group[0]]))
                for place, indices in self._by_place(group).items():
                    places[place, loop].append(indices)
            findings += [
                _build(kind, label, self._at(max(groups, key=len))) for groups in places.values()
            ]
            self.claimed.update(*repeated)
            for group in repeated:
                self.of_use.update(
                    block
                    for record in self._at(group)
                    for block in record.ignores
                    if kind in block.kinds
                )
        return findings

    def _claim_what_is_let_go(self, groups: Iterable[list[int]]) -> None:
        """What repeats, and less often than the threshold. A less precise kind would put it
        together with something else, and a higher threshold would report more."""
        for indices in groups:
            if DEFAULT_THRESHOLD <= len(indices) < self.threshold:
                self.claimed.update(indices)

    def _not_excused(
        self,
        kind: str,
        label: str,
        groups: list[list[int]],
        excuse_for: Callable[[list[QueryRecord]], Excuse | None],
    ) -> list[list[int]]:
        repeated = []
        for group in groups:
            records = self._at(group)
            excuse = excuse_for(records)
            if excuse is None:
                repeated.append(group)
                continue
            self.claimed.update(group)
            if self.excused is not None and excuse is not Excuse.CERTAIN:
                self.excused.append(Excused(_build(kind, label, records), excuse))
        return repeated

    def _by_place(self, group: list[int]) -> dict[_Place, list[int]]:
        """The places of a group that repeat enough to be one each. Fixing one, or putting
        up with it, does nothing about another. The rest goes with the largest."""
        places: dict[_Place, list[int]] = defaultdict(list)
        for index in group:
            places[_place(self.records[index].frame)].append(index)
        largest = max(places, key=lambda place: len(places[place]))
        enough = {
            place: indices for place, indices in places.items() if len(indices) >= self.threshold
        }
        found = enough or {largest: []}
        found[largest] = found[largest] + [
            index for index in group if _place(self.records[index].frame) not in enough
        ]
        return found

    def _group(
        self, kind: str, key: Callable[[QueryRecord], str | None]
    ) -> dict[str, dict[Any, list[int]]]:
        grouped: dict[str, dict[Any, list[int]]] = defaultdict(lambda: defaultdict(list))
        for index, record in enumerate(self.records):
            label = None if index in self.claimed else key(record)
            if label is None:
                continue
            if self.heeds_ignores and any(kind in block.kinds for block in record.ignores):
                # Before grouping, so an ignored block cannot even contribute to the
                # count that pushes another group over the threshold. And claimed: a
                # less precise kind would only give the same thing another name.
                self.claimed.add(index)
                continue
            grouped[label][record.step if self.by_step else None].append(index)
        return grouped

    def _at(self, indices: list[int]) -> list[QueryRecord]:
        return [self.records[index] for index in indices]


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


def _in_rounds(group: list[QueryRecord]) -> Excuse | None:
    if goes_in_rounds(group):
        return Excuse.ROUNDS
    return Excuse.RETRY if tries_again(group, _asked_again) else None


def _asked_again(group: list[QueryRecord]) -> bool:
    return len({record.parent for record in group}) == 1 and is_one_question(_runs(group))


def _once_or_in_rounds(group: list[QueryRecord]) -> Excuse | None:
    return Excuse.CERTAIN if _once_for_one_parent(group) else _in_rounds(group)


def _on_purpose(group: list[QueryRecord]) -> Excuse | None:
    """Whether one statement repeats because the work is done that way: a page or a
    piece of a list at a time, or until its answer changes."""
    runs = _runs(group)
    batched = batched_as(
        runs,
        lambda: splits_a_list(group),
        lambda: starts_from_each_item(group),
        lambda: goes_over_items(group),
    )
    if batched is not None:
        return batched
    if is_one_question(runs) and waits_for_an_answer(group):
        return Excuse.ANSWER
    return _in_rounds(group)


def _waits_for_one_object(group: list[QueryRecord]) -> Excuse | None:
    """Whether one object is refreshed until it is what the application waits for."""
    keys = {record.parent for record in group}
    is_one = len(keys) == 1 and keys != {None}
    return Excuse.ANSWER if is_one and waits_for_an_answer(group) else _in_rounds(group)


def _text_key(sql: str) -> str:
    return same_lists(normalize_literals(sql))


def _statement_key(record: QueryRecord) -> str | None:
    if record.is_eager_load:
        return None
    sql = record.sql
    return None if is_probe(sql) else _text_key(sql)


def detect(
    records: list[QueryRecord],
    *,
    threshold: int = DEFAULT_THRESHOLD,
    by_step: bool = False,
    asked_for: AskedFor = _never,
    excused: list[Excused] | None = None,
) -> list[Finding]:
    """Return every problem visible in one recording window, worst first.

    ``by_step`` counts repeats within each step of the test instead of over the
    whole window, so the same call made twice in a test is not a loop. What a rule left
    out for how it looks goes to ``excused``.
    """
    findings = _reads_of(_Repeats(records, threshold, by_step, asked_for, excused=excused))
    findings.sort(key=lambda f: (-f.count, f.label))
    return findings


def _reads_of(repeats: _Repeats) -> list[Finding]:
    return [
        *repeats.find("lazy_load", _lazy_key, _once_or_in_rounds),
        *repeats.find("column_load", _column_key, _waits_for_one_object),
        *repeats.find("repeated_statement", _statement_key, _on_purpose),
    ]


def detect_writes(
    records: list[QueryRecord],
    *,
    threshold: int,
    by_step: bool,
    asked_for: AskedFor = _never,
    excused: list[Excused] | None = None,
) -> list[Finding]:
    """One finding per statement that wrote its rows one at a time."""
    findings = _writes_of(_Repeats(records, threshold, by_step, asked_for, excused=excused))
    return [replace(finding, label=describe(finding.sql)) for finding in findings]


def _writes_of(repeats: _Repeats) -> list[Finding]:
    return repeats.find(WRITE_LOOP, _write_key, writes_on_purpose)


def _write_key(record: QueryRecord) -> str | None:
    # One flush that wrote several rows, in a statement each: that was up to SQLAlchemy.
    if record.sent_by_flush is not None and record.sent_by_flush.get(record.sql, 1) > 1:
        return None
    return _text_key(record.sql)


def ignores_of_use(
    reads: list[QueryRecord],
    writes: list[QueryRecord],
    *,
    threshold: int,
    by_step: bool,
    asked_for: AskedFor,
    written_for: AskedFor,
) -> set[Ignore]:
    """The ``ignore()`` blocks without which more would be reported about these."""
    of_reads = _Repeats(reads, threshold, by_step, asked_for, heeds_ignores=False)
    of_writes = _Repeats(writes, threshold, by_step, written_for, heeds_ignores=False)
    _reads_of(of_reads)
    _writes_of(of_writes)
    return of_reads.of_use | of_writes.of_use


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
    grouped: dict[tuple[str, _Place], list[Placed]] = defaultdict(list)
    for record in records:
        grouped[record.label, _place(record.frame)].append(record)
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
