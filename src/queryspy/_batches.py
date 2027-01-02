"""Repeats that are the fix, not the problem.

Reading a table page by page, or a long list of keys in chunks, runs one
statement over and over on purpose. Its text is the same as that of a loop over
items. What differs is how the values change from one run to the next: a loop
over items changes a value the statement compares for equality, while a walk
moves only its cursor, and a chunked load only the members of one ``IN`` list or the
ends of one range of keys.

The values are read here, compared with each other and dropped. They are never
stored on a finding, and never reach a report or a baseline.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any, NamedTuple

from sqlalchemy import Column, TextClause
from sqlalchemy.orm import FromStatement
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import BindParameter, Case, ClauseElement
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.sql.selectable import Alias, TextualSelect

from ._excuses import Excuse
from ._internals import is_known, limit_of, offset_of
from ._sql import cut_rows, render

__all__ = [
    "batched_as",
    "differs_in_bounds",
    "is_one_question",
    "key_of_the_items",
    "writes_many_rows",
]

_RANGES = frozenset({operators.gt, operators.ge, operators.lt, operators.le})

_SMALLEST_CHUNK = 50
"""How long a list has to be to count as a chunk by itself. One customer's ten orders
are an ``IN`` list too, and a loop over customers sends one per customer."""


@dataclass(frozen=True)
class _Range:
    column: Any
    low: Any
    high: Any
    """The first value that is no longer in it."""


@dataclass(frozen=True)
class _Values:
    """The values one run of a statement was given, by the part they play."""

    limit: Any = None
    offset: Any = None
    plain: list[Any] = field(default_factory=list)
    bounds: list[Any] = field(default_factory=list)
    ways: list[int] = field(default_factory=list)
    """Which way pages go by each of the bounds: up (1) after ``id > 5``, down (-1) after
    ``id < 5``. 0 where that is not clear."""
    lists: list[Any] = field(default_factory=list)
    range: _Range | None = None
    after_a_row: bool = False
    """Whether the bounds are one position in an order of several columns:
    ``(a, b) > (5, 7)``, or the same written with ``OR``."""


def _value(bind: Any, parameters: Mapping[str, Any]) -> Any:
    return parameters.get(bind.key, bind.effective_value)


def _bind_of(clause: Any) -> Any:
    return clause if isinstance(clause, BindParameter) else None


def _is_any(clause: Any) -> bool:
    """``= ANY (array)``, by ``any_()`` or by ``func.any()``: ``IN`` as PostgreSQL has it."""
    return getattr(clause, "operator", None) is operators.any_op or (
        isinstance(clause, FunctionElement) and getattr(clause, "name", "").lower() == "any"
    )


def _roles(statement: ClauseElement) -> dict[int, str]:
    """What each bound parameter is for, by ``id``; one not listed is plain."""
    roles = {
        id(limit_of(statement)): "limit",
        id(offset_of(statement)): "offset",
    }
    node: Any
    nodes = list(visitors.iterate(statement))
    cursors: set[Any] = set()
    for node in nodes:
        operator = getattr(node, "operator", None)
        if operator in _RANGES or operator is operators.between_op:
            parts = [*visitors.iterate(node.left), *visitors.iterate(node.right)]
            roles.update((id(part), "bounds") for part in parts)
            cursors.update(part for part in parts if isinstance(part, Column))
        elif operator is operators.in_op:
            roles[id(node.right)] = "lists"
        elif operator is operators.eq and _is_any(node.right):
            roles.update((id(part), "lists") for part in visitors.iterate(node.right))
    for node in nodes:
        # ``a > 5 OR (a = 5 AND b > 7)``: the next page by two columns, spelled out.
        if getattr(node, "operator", None) is operators.eq and node.left in cursors:
            roles[id(node.right)] = "bounds"
    return roles


def _sides(node: Any) -> list[tuple[int, Any, bool]]:
    """What ``node`` compares its left side with, if it asks for a range: on which
    side of the rows the value is, the value, and whether the range ends just past it."""
    operator = getattr(node, "operator", None)
    if operator is operators.between_op:
        low, high = node.right.clauses
        return [(-1, low, False), (1, high, True)]
    if operator not in _RANGES:
        return []
    above = operator in (operators.gt, operators.ge)
    return [(-1 if above else 1, node.right, operator in (operators.gt, operators.le))]


def _ways(statement: ClauseElement) -> dict[int, int]:
    """Which way pages go by the value a range starts at, by the ``id`` of the value."""
    nodes: list[Any] = list(visitors.iterate(statement))
    if any(getattr(node, "operator", None) is operators.inv for node in nodes):
        # ``NOT (a <= 5 AND ...)`` turns what is inside it around.
        return {}
    ways: dict[int, int] = {}
    for node in nodes:
        sides = _sides(node)
        ways.update((id(clause), -side) for side, clause, _ in sides)
        if len(sides) == 1:
            ways[id(node.left)] = sides[0][0]
    return ways


def _ends(statement: ClauseElement, given: Mapping[str, Any]) -> Iterator[tuple[Any, int, Any]]:
    """Each end of a range that a query asks for: the column, on which side of its
    rows the end is, and the value, with the upper one just past the last row."""
    node: Any
    for node in visitors.iterate(statement):
        for side, clause, past in _sides(node):
            bind = _bind_of(clause)
            value = None if bind is None else _value(bind, given)
            yield node.left, side, value + 1 if past and isinstance(value, int) else value


def _range_of(ends: list[tuple[Any, int, Any]]) -> _Range | None:
    """The one range of a column that a query is limited to on both sides."""
    if len(ends) != 2 or {side for _, side, _ in ends} != {-1, 1}:
        return None
    (column, _, low), (other, _, high) = sorted(ends, key=lambda end: end[1])
    return _Range(column, low, high) if column is other else None


# A value in SQL that was written by hand, after the word that says what it is for.
# ``LIMIT 20, 10`` is MySQL's way to write an offset and a limit.
_VALUE = r"(?::\w+|-?\d+|'(?:[^']|'')*')"
_TYPE = r"(?:\(\s*\d+(?:\s*,\s*\d+)?\s*\))?"
# ``CAST(:id AS bigint)``, ``:id::bigint`` and ``(:id)::bigint`` are the value, for a driver
# that has to be told its type. So are MySQL's ``CONVERT(:id, signed)`` and ``> (:id)``.
_TYPED = re.compile(
    rf"\bCAST\s*\(\s*(?P<cast>{_VALUE})\s+AS\s+[\w\s.\"]{{1,60}}"
    rf"{_TYPE}[\w\s]{{0,30}}(?:\[\s*\]\s*)*\)"
    rf"|(?:(?P<typed>{_VALUE})|\(\s*(?P<bracketed>{_VALUE})\s*\))"
    rf"\s*::\s*[\w.\"]+(?:\s+(?:precision|varying))?{_TYPE}"
    r"(?:\s+with(?:out)?\s+time\s+zone)?(?:\[\s*\])*"
    rf"|\bCONVERT\s*\(\s*(?P<converted>{_VALUE})\s*,\s*\w+(?:\s+\w+)?{_TYPE}\s*\)"
    rf"|(?<=[<>=])\s*\(\s*(?P<alone>{_VALUE})\s*\)(?!\s*::)",
    re.IGNORECASE,
)
# ``e <=> :e``, ``tags @> :tags`` and ``data ->> 'a'`` put nothing in an order.
_LESS_OR_MORE = r"(?<![-+*/<>=~!@#%^&|?])(?:<=|>=|<(?!>)|>)"
_TEXT_ROLES = re.compile(
    rf"\bLIMIT\s+(?P<skipped>{_VALUE})\s*,\s*(?P<page>{_VALUE})"
    rf"|(?:\bLIMIT|\bFETCH\s+(?:FIRST|NEXT))\s+(?P<limit>{_VALUE})"
    rf"|\bOFFSET\s+(?P<offset>{_VALUE})"
    rf"|{_LESS_OR_MORE}\s*(?:(?P<bounds>{_VALUE})"
    rf"|(?:ROW\s*)?(?P<row>\(\s*{_VALUE}(?:\s*,\s*{_VALUE})+\s*\)))",
    re.IGNORECASE,
)
_COLUMN = r"(?<![\w.\"`])((?:[\w\"`]+\.)*[\w\"`]+)"
_COMPARED = re.compile(rf"{_COLUMN}\s*=\s*({_VALUE})(?![\w.])")
_ORDERED = re.compile(rf"{_COLUMN}\s*{_LESS_OR_MORE}\s*(:\w+)")
# ``day = :day``, next to ``day > :day``: the next page by two columns, spelled out.
_EQUAL = re.compile(r"(?<![<>!])=\s*(:\w+)")
# ``IN (1, 2)``, ``IN (:a, :b)``, ``IN ((1, 'x'), (2, 'y'))``, which SQLite
# writes with ``VALUES`` in front, ``= ANY(ARRAY[1, 2])``, and
# one name for all of them: the keys of one run. An expanding ``IN :ids`` is rendered as
# ``IN (__[POSTCOMPILE_ids])``. Of what a query leaves out there are no chunks.
_ROW = rf"\(\s*{_VALUE}(?:\s*,\s*{_VALUE})*\s*\)"
_MEMBER = rf"(?:{_VALUE}|{_ROW})"
_MEMBERS = rf"{_MEMBER}(?:\s*,\s*{_MEMBER})*"
_TEXT_LISTS = re.compile(
    rf"(?P<left_out>\bNOT\s+)?\bIN\s*\(\s*(?:(?:VALUES\s*)?(?P<keys>{_MEMBERS})"
    rf"|__\[POSTCOMPILE_(?P<expanding>\w+)\])\s*\)"
    rf"|(?<![<>!])=\s*ANY\s*\(\s*ARRAY\s*\[\s*(?P<array>{_MEMBERS})\s*\]"
    r"|(?:(?<![<>!])=\s*ANY|\bUNNEST)\s*\(\s*(?:CAST\s*\(\s*)?(?P<bound>:\w+)",
    re.IGNORECASE,
)
_ONE_MEMBER = re.compile(rf"(?P<row>{_ROW})|(?P<value>{_VALUE})")
_ONE_VALUE = re.compile(_VALUE)
_NAMED = re.compile(r"(?<!:):(\w+)")
_NOT = re.compile(r"\bNOT\b", re.IGNORECASE)
_LISTS = (list, tuple, set, frozenset)
_NAMES_OF_ROLES = {"skipped": "offset", "page": "limit", "limit": "limit", "offset": "offset"}

# ``?``, ``%s``, ``%(name)s`` or ``$1``: a value that only the driver was given.
_DRIVER_VALUE = re.compile(r"\?|%s|%\(\w+\)s|\$\d")


def _written(value: str) -> Any:
    """A value written into the text."""
    return value if value[0] == "'" else int(value)


def _given_to(statement: TextClause | str, given: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(statement, str):
        return {}
    binds = [node for node in visitors.iterate(statement) if isinstance(node, BindParameter)]
    return {bind.key: _value(bind, given) for bind in binds}


def _lists_of_text(sql: str, value_of: Callable[[str], Any]) -> tuple[str, list[Any]]:
    """The text without the keys that it asks for, and those."""
    lists: list[Any] = []

    def take(match: re.Match[str]) -> str:
        if match["left_out"]:
            return match[0]
        if match["expanding"]:
            lists.append(value_of(f":{match['expanding']}"))
            return "IN (...)"
        keys: list[Any] = [
            tuple(map(value_of, _ONE_VALUE.findall(member["row"])))
            if member["row"]
            else value_of(member["value"])
            for member in _ONE_MEMBER.finditer(match[match.lastgroup or 0])
        ]
        # One name can stand for all of them. One pair of keys is only one.
        is_one_name = len(keys) == 1 and match[match.lastgroup or 0].lstrip()[0] != "("
        lists.append(keys[0] if is_one_name and isinstance(keys[0], _LISTS) else keys)
        return "IN (...)"

    return _TEXT_LISTS.sub(take, sql), lists


def _text_of(statement: TextClause | str) -> str:
    """SQL that was written by hand, without the types of its values."""
    return _TYPED.sub(lambda match: match[match.lastgroup or 0], render(statement))


class _Bound(NamedTuple):
    at: int
    value: str
    way: int


def _is_same(column: str, other: str) -> bool:
    """Whether two names in a text can be one column. ``e.day`` and ``day`` can, and ``e.id``
    and ``o.id`` can not."""
    one, two = (re.sub(r"[`\"]", "", name).lower().split(".")[::-1] for name in (column, other))
    return all(a == b for a, b in zip(one, two, strict=False))


def _keys_of_text(sql: str) -> set[str]:
    """The values that say whose rows are wanted: compared for equality with a column that
    is not compared with them by order as well."""
    by_order = _ORDERED.findall(sql)
    return {
        name
        for column, name in _COMPARED.findall(sql)
        if not any(name == value and _is_same(column, other) for other, value in by_order)
    }


def _bounds_of_text(sql: str) -> tuple[list[_Bound], bool, set[str]]:
    """The bounds in the text, each with its way as in ``_ways``, whether they are one
    position in an order of several columns, and those that say whose rows are wanted too."""
    turned = _NOT.search(sql) is not None
    found: list[_Bound] = []
    after_a_row = False
    for match in _TEXT_ROLES.finditer(sql):
        if match["row"]:
            # The values of a row have no way of their own.
            after_a_row = True
            found.extend(_Bound(match.start(), one, 0) for one in _ONE_VALUE.findall(match["row"]))
        elif match["bounds"]:
            way = 0 if turned else 1 if match[0][0] == ">" else -1
            found.append(_Bound(match.start(), match["bounds"], way))
    names = {bound.value for bound in found if bound.value[0] == ":"}
    for match in _EQUAL.finditer(sql):
        if match[1] in names:
            after_a_row = True
            found.append(_Bound(match.start(), match[1], 0))
    # ``id > :id AND owner = :id`` has one name for two things.
    return sorted(found, key=lambda bound: bound.at), after_a_row, names & _keys_of_text(sql)


def _read_text(statement: TextClause | str, given: Mapping[str, Any]) -> _Values | None:
    """The values of SQL that was written by hand, by the words in front of them. What
    is left of the text has to stay the same, like any other value."""
    sql = _text_of(statement)
    if isinstance(statement, str) and _DRIVER_VALUE.search(sql):
        return None
    values = _given_to(statement, given)
    roles: dict[str, list[Any]] = {"limit": [], "offset": []}
    placed: set[str] = set()

    def value_of(written: str) -> Any:
        placed.add(written[1:])
        return values[written[1:]] if written[0] == ":" else _written(written)

    sql, lists = _lists_of_text(sql, value_of)
    for match in _TEXT_ROLES.finditer(sql):
        for name, role in _NAMES_OF_ROLES.items():
            if match[name] is not None:
                roles[role].append(value_of(match[name]))
    if len(roles["limit"]) > 1 or len(roles["offset"]) > 1:
        # One of a subquery as well: which of them makes the pages is not clear.
        return None
    bounds, after_a_row, keys = _bounds_of_text(sql)
    return _Values(
        limit=next(iter(roles["limit"]), None),
        offset=next(iter(roles["offset"]), None),
        bounds=[value_of(bound.value) for bound in bounds],
        ways=[bound.way for bound in bounds],
        plain=[
            _TEXT_ROLES.sub("", sql),
            *(value for name, value in values.items() if name not in placed),
            *map(value_of, sorted(keys)),
        ],
        lists=lists,
        after_a_row=after_a_row,
    )


def _named(parameters: Any) -> Mapping[str, Any]:
    return parameters if isinstance(parameters, Mapping) else {}


def _read(statement: Any, parameters: Any) -> _Values | None:
    """The values of one run, or ``None`` when they cannot be told apart."""
    given = _named(parameters)
    while isinstance(statement, FromStatement | TextualSelect):
        statement = statement.element
    if isinstance(statement, TextClause | str):
        return _read_text(statement, given)
    roles = _roles(statement)
    single: dict[str, Any] = {}
    many: dict[str, list[Any]] = {"plain": [], "bounds": [], "lists": []}
    known = _ways(statement)
    ways: list[int] = []
    for node in visitors.iterate(statement):
        bind = _bind_of(node)
        if bind is None:
            continue
        role = roles.get(id(bind), "plain")
        if role == "bounds":
            ways.append(known.get(id(bind), 0))
        if role in many:
            many[role].append(_value(bind, given))
        else:
            single[role] = _value(bind, given)
    ends = list(_ends(statement, given))
    after_a_row = len(many["bounds"]) > len(ends)
    return _Values(**single, **many, ways=ways, range=_range_of(ends), after_a_row=after_a_row)


def _all_equal(values: Iterable[Any]) -> bool:
    first, *rest = values
    return all(value == first for value in rest)


def _moves_one_way(cursor: Sequence[Any]) -> bool:
    steps = list(pairwise(cursor))
    return all(a < b for a, b in steps) or all(a > b for a, b in steps)


def _full_pages(cursor: Sequence[Any], size: int) -> bool:
    """Whether each step skips a page or more. Only a number says how far it
    moved; the last step may be short, because it follows the last page."""
    if not all(isinstance(value, int) for value in cursor):
        return True
    return all(abs(b - a) >= size for a, b in list(pairwise(cursor))[:-1])


def _is_against(cursor: Sequence[Any], way: int) -> bool:
    """Whether a cursor moves back over what its own comparison has just asked for, as
    in ``id <= 5`` and then ``id <= 6``. The next page is never there."""
    first, last = cursor[cursor[0] is None], cursor[-1]
    return bool(last < first if way > 0 else way < 0 and last > first)


def _is_walk(
    runs: list[_Values], is_per_item: Callable[[], bool], goes_over_items: Callable[[], bool]
) -> bool:
    """Paging, by ``OFFSET`` or by a key that every page starts after."""
    size = runs[0].limit
    if not isinstance(size, int) or size < 2 or not _all_equal(run.limit for run in runs):
        return False
    if not _all_equal(run.lists for run in runs):
        return False
    if not _all_equal(run.offset for run in runs):
        cursor = [run.offset for run in runs]
        return _all_equal(run.bounds for run in runs) and _is_cursor(cursor, size)
    ways, bounds = runs[0].ways, list(zip(*(run.bounds for run in runs), strict=True))
    moving = [place for place, bound in enumerate(bounds) if not _all_equal(bound)]
    # Where each page ends at the second line of another customer, only the customer of
    # ``(customer, line) > (5, 2)`` moves. The values of a row have no way of their own.
    ends_alike = len(moving) == 1 and ways[moving[0]] == 0 and 0 in ways[moving[0] + 1 :]
    if len(moving) == 1 and not (runs[0].after_a_row and ends_alike):
        (place,) = moving
        return _is_walk_by_key(ways[place], bounds[place], size, is_per_item, goes_over_items)
    # Two limits that move without being one position ask for the first few of
    # each month, say.
    if ends_alike:
        moving.append(moving[0] + 1)
    rows = list(zip(*(bounds[place] for place in moving), strict=True))
    found = bool(rows) and runs[0].after_a_row and _moves_on(rows, size)
    return found and (size >= _SMALLEST_CHUNK or not is_per_item())


def _is_walk_by_key(
    way: int,
    cursor: Sequence[Any],
    size: int,
    is_per_item: Callable[[], bool],
    goes_over_items: Callable[[], bool],
) -> bool:
    if not _is_cursor(cursor, size):
        return False
    # The few names after each name of a sorted list move on like pages do. Only a number
    # shows that they do not overlap. The last step may be shorter than a page. It may
    # follow the last page, or be a loop over a few items: two have no other step.
    counts = all(isinstance(value, int) for value in cursor)
    if _is_against(cursor, way) and goes_over_items():
        # Pages from the last to the first, with starts worked out in advance: each is one
        # page from the next. Moments in whole seconds are any number of them apart.
        return counts and all(abs(b - a) == size for a, b in pairwise(cursor))
    if counts and _full_pages([*cursor, cursor[-1]], size):
        return True
    return size >= _SMALLEST_CHUNK or not is_per_item()


def _moves_on(rows: Sequence[tuple[Any, ...]], size: int) -> bool:
    """Whether several values together are the last row of the page before: the one
    sorted by first moves one way or stays, and no page comes twice or overlaps."""
    first = [row[0] for row in rows]
    one_way = all(a <= b for a, b in pairwise(first)) or all(a >= b for a, b in pairwise(first))
    steps = list(pairwise(rows))
    # While only the last one moves, it is a key like any other.
    within = [(a[-1], b[-1]) for a, b in steps if a[:-1] == b[:-1]]
    return (
        one_way
        and all(a != b for a, b in steps)
        and len({a < b for a, b in within}) < 2
        and all(_full_pages([a[-1], b[-1], b[-1]], size) for a, b in steps[:-1] if a[:-1] == b[:-1])
    )


def _is_split_by_key(runs: list[_Values]) -> bool:
    """A table read from its first key to its last, a range of them at a time."""
    ranges = [run.range for run in runs if run.range is not None]
    if len(ranges) < len(runs) or not _all_equal((r.limit, r.offset, r.lists) for r in runs):
        return False
    if not getattr(ranges[0].column, "primary_key", False):
        return False
    sizes = [part.high - part.low for part in ranges]
    return (
        sizes[0] > 1
        and _all_equal(sizes[:-1])
        and sizes[-1] <= sizes[0]
        and (
            all(before.high == after.low for before, after in pairwise(ranges))
            or all(before.low == after.high for before, after in pairwise(ranges))
        )
    )


def _is_cursor(cursor: Sequence[Any], size: int) -> bool:
    if cursor[0] is None:
        # ``:last IS NULL OR id > :last``, before there is a last one.
        cursor = cursor[1:]
    return _moves_one_way(cursor) and _full_pages(cursor, size)


def _is_chunked(runs: list[_Values], is_split: Callable[[], bool]) -> bool:
    """One list of keys, cut into pieces of one size with a shorter one left."""
    if not _all_equal((run.limit, run.offset, run.bounds) for run in runs):
        return False
    changing: list[tuple[Any, ...]] = []
    for keys in zip(*(run.lists for run in runs), strict=True):
        # ``a IN (...) OR b IN (...)`` with one list for both is one list all the same.
        if not _all_equal(keys) and keys not in changing:
            changing.append(keys)
    if len(changing) != 1:
        return False
    chunks = changing[0]
    sizes = sorted((len(chunk) for chunk in chunks), reverse=True)
    if sizes[0] < 2 or not _all_equal(sizes[:-1]):
        return False
    if len(set().union(*chunks)) < sum(sizes):
        return sizes[0] >= _SMALLEST_CHUNK and is_split()
    return sizes[0] >= _SMALLEST_CHUNK or is_split()


def _same_but_for_the_cursor(runs: Iterable[tuple[Any, Any]]) -> list[_Values]:
    """The values of every run, or none at all when a plain one changes. A loop
    over items is ruled out by its second run, without reading the others."""
    known: list[_Values] = []
    for statement, parameters in runs:
        values = _read(statement, parameters)
        if values is None:
            return []
        known.append(values)
        if values.plain != known[0].plain:
            return []
    return known


def _may_be_pages(statement: Any) -> bool:
    """Whether a statement has a limit that SQLAlchemy no longer names, so that a
    walk through pages cannot be told from a loop. Its text still shows it."""
    if is_known(limit_of(statement), offset_of(statement)):
        return False
    return "LIMIT" in render(statement)


def batched_as(
    runs: Iterable[tuple[Any, Any]],
    is_split: Callable[[], bool],
    is_per_item: Callable[[], bool],
    goes_over_items: Callable[[], bool],
) -> Excuse | None:
    """Whether these runs of one statement, each given as the statement and the
    parameters it was executed with, page through a result or split one list, and which.

    ``is_split`` tells whether the code around them splits a list, which decides about
    pieces that are too short to be sure of. ``is_per_item`` tells whether it asks from
    each item of a list, which is no way to go through pages. ``goes_over_items`` tells
    whether there is a list of items at all, for a cursor that goes the wrong way."""
    runs = list(runs)
    try:
        if _may_be_pages(runs[0][0]):
            return Excuse.PAGES
        known = _same_but_for_the_cursor(runs)
        if not known:
            return None
        if _is_walk(known, is_per_item, goes_over_items):
            return Excuse.PAGES
        if _is_chunked(known, is_split):
            return Excuse.CHUNKS
        return Excuse.KEY_RANGES if _is_split_by_key(known) else None
    except Exception:
        # The values are of the application's own types, and comparing them can
        # raise anything: two arrays have no truth value, a date and a number no
        # order. Nothing was recognised, so nothing is excused.
        return None


def is_one_question(runs: Iterable[tuple[Any, Any]]) -> bool:
    """Whether these runs of one statement were all given the same values."""
    try:
        known = [_read(*run) for run in runs]
        return known[0] is not None and _all_equal(known)
    except Exception:
        return False


def _compared(statement: Any, parameters: Any) -> list[tuple[str, Any]]:
    """Each column that a run compares with a value, and the value."""
    given = _named(parameters)
    if isinstance(statement, TextClause | str):
        values = _given_to(statement, given)
        return [
            (column, values[value[1:]] if value[0] == ":" else value)
            for column, value in _COMPARED.findall(_text_of(statement))
        ]
    return [(_name_of(node.left), _value(node.right, given)) for node in _equalities(statement)]


def _equalities(statement: Any) -> list[Any]:
    nodes: list[Any] = list(visitors.iterate(statement))
    return [
        node
        for node in nodes
        if getattr(node, "operator", None) is operators.eq
        and isinstance(node.left, Column)
        and _bind_of(node.right) is not None
    ]


def _name_of(column: Any) -> str:
    """``post.author_id``, for a column of an alias of ``post`` too."""
    table = column.table
    while isinstance(table, Alias):
        table = table.element
    name = str(getattr(table, "name", ""))
    # SQLAlchemy names a subquery without a name only when it writes the statement.
    return f"{name}.{column.name}" if name.isidentifier() else str(column.name)


def _not_compared(statement: Any, parameters: Any) -> list[Any]:
    """Every other value of a run."""
    given = _named(parameters)
    if isinstance(statement, TextClause | str):
        sql = _text_of(statement)
        names = {value[1:] for _, value in _COMPARED.findall(sql)}
        rest = [value for name, value in _given_to(statement, given).items() if name not in names]
        return [_COMPARED.sub("", sql), *rest]
    compared = {id(node.right) for node in _equalities(statement)}
    nodes: list[Any] = list(visitors.iterate(statement))
    return [
        _value(node, given)
        for node in nodes
        if isinstance(node, BindParameter) and id(node) not in compared
    ]


def key_of_the_items(runs: Iterable[tuple[Any, Any]]) -> str | None:
    """The column that says whose rows each run wants, if there is one: the only one that
    was compared with another value in some of them, with nothing else that differs. A date
    for each item is lost in a list of keys."""
    runs = list(runs)
    try:
        if not _all_equal([_not_compared(*run) for run in runs]):
            return None
        places = zip(*(_compared(*run) for run in runs), strict=True)
        changing = {place[0][0] for place in places if not _all_equal(place)}
    except Exception:
        # As in ``batched_as``: comparing the application's own types can raise.
        return None
    return changing.pop() if len(changing) == 1 else None


def differs_in_bounds(runs: Sequence[tuple[Any, Any]]) -> bool:
    """Whether these runs of one statement differ only in what they compare by order."""
    try:
        known = [_read(*run) for run in runs]
        rest = [replace(run, bounds=[], range=None) for run in known if run and run.bounds]
        # One name in a text can stand for a bound and for a key.
        keys = [_compared(*run) for run in runs]
        return len(rest) == len(known) and _all_equal(rest) and _all_equal(keys)
    except Exception:
        # As in ``batched_as``: comparing the application's own types can raise.
        return False


# --------------------------------------------------------------- several rows per write


def _rows_of_text(statement: TextClause | str, given: Mapping[str, Any]) -> list[Any] | None:
    """What a write in text has besides the rows it was given, if those are several. One
    array for each column makes as many rows as it has values."""
    rest, rows = cut_rows(render(statement))
    values = _given_to(statement, given)
    in_rows = {name for part in rows for name in _NAMED.findall(part)}
    arrays = [values.get(name) for name in in_rows]
    if not rows or any(isinstance(array, _LISTS) and len(array) < 2 for array in arrays):
        return None
    return [rest, *(value for name, value in values.items() if name not in in_rows)]


def _keys_with_a_value_each(statement: Any, parameters: Any) -> list[Any]:
    """The keys of an ``UPDATE`` that has a value for each of them, in a ``CASE``."""
    values = _read(statement, parameters)
    if values is None or len(values.lists) != 1:
        return []
    keys = values.lists[0]
    nodes: list[Any] = list(visitors.iterate(statement))
    in_cases = [
        _value(part, _named(parameters))
        for node in nodes
        if isinstance(node, Case)
        for part in visitors.iterate(node)
        if isinstance(part, BindParameter)
    ]
    return keys if len(keys) > 1 and all(key in in_cases for key in keys) else []


def _gives_each_key_a_value(runs: Sequence[tuple[Any, Any]]) -> bool:
    """Whether every run does, and for keys of its own. Two kinds that each run asks for
    are no rows of its own."""
    seen: set[Any] = set()
    for run in runs:
        keys = _keys_with_a_value_each(*run)
        if not keys or not seen.isdisjoint(keys):
            return False
        seen.update(keys)
    return True


def writes_many_rows(runs: Sequence[tuple[Any, Any]]) -> bool:
    """Whether each of these runs of one statement writes several rows with values of their
    own: in a list after ``VALUES``, in arrays, or in a ``CASE`` with one for each key."""
    statement = runs[0][0]
    try:
        if isinstance(statement, TextClause | str):
            texts = [_rows_of_text(text, _named(given)) for text, given in runs]
            return texts[0] is not None and _all_equal(texts)
        return getattr(statement, "is_update", False) and _gives_each_key_a_value(runs)
    except Exception:
        # As in ``batched_as``: comparing the application's own types can raise.
        return False
