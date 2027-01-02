"""Statements as text.

Rendering a statement is a full compile, by far the most expensive thing done
with a record: measured at several times the cost of recording it. Most
statements of a suite are the same few shapes with other values, and SQLAlchemy
already knows how to tell: its cache key holds the structure of a statement and
none of its values. So each shape is rendered once.
"""

from __future__ import annotations

import re
from typing import Any

from ._internals import cache_key

__all__ = ["COMMENTS", "READ", "cut_rows", "render", "same_lists", "write_after_ctes"]

COMMENTS = r"(?:\s|(?:--|#)[^\n]*\n|/\*(?:[^*]|\*(?!/))*\*/)*"
"""What can stand before a statement: a tag of the application's, say."""

READ = re.compile(rf"(?P<comments>{COMMENTS})(?:\({COMMENTS})*(?:SELECT|WITH)\b", re.IGNORECASE)
"""How a statement starts that reads, unless a write follows its CTEs."""

_STARTS_WITH_CTES = re.compile(rf"{COMMENTS}WITH\b", re.IGNORECASE)
_TOKENS = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]"""  # quoted: skip
    r"|--[^\n]*|/\*.*?\*/"  # comment: skip
    r"|\((?:\s*(?P<inside>INSERT|UPDATE|DELETE|MERGE)\s+(?!AS\b)[^\s)])?"  # a CTE that writes
    r"|(?P<end>\))"
    # not the name of a CTE: ``merge AS (...)``, ``replace (x) AS (...)``
    r"|\b(?P<verb>SELECT|INSERT|UPDATE|DELETE|MERGE|REPLACE)\b(?!\s*(?:\([\w\s,]*\)\s*)?\bAS\b)"
    rf"|\b(?P<rows>VALUES|UNNEST){COMMENTS}(?=\(|ROW\b)",
    re.IGNORECASE | re.DOTALL,
)

# One value, as a placeholder of any driver or a name, with the type some of them add.
_PLACE = r"(?:\?|%s|%\(\w+\)s|:\w+|\$\d+)(?:::[\w ]+(?:\([\d?, ]*\))?)?"
_KEYS = rf"(?:{_PLACE}|\(\s*{_PLACE}(?:\s*,\s*{_PLACE})*\s*\))"
_SOME_KEYS = rf"{_KEYS}(?:\s*,\s*{_KEYS})*"
_KEY_LIST = re.compile(rf"\bIN\s*\(\s*(?:VALUES\s*)?{_SOME_KEYS}\s*\)", re.IGNORECASE)
_KEY_ARRAY = re.compile(rf"(\bANY\s*\(\s*ARRAY\s*\[)\s*{_SOME_KEYS}\s*\]", re.IGNORECASE)

_NEXT_ROW = re.compile(rf"{COMMENTS}(?:,{COMMENTS})?(?:ROW\s*)?\(", re.IGNORECASE)

_LINE_COMMENT = re.compile(
    r"""(?P<kept>'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|/\*.*?\*/)|--[^\n]*""", re.DOTALL
)
# ``IN (VALUES (1, 'a'), (2, 'b'))``, ``ANY (SELECT unnest(:ids))``: keys, and no rows.
_ASKS_FOR = re.compile(
    rf"\b(?:IN|ANY){COMMENTS}\({COMMENTS}(?:SELECT\b{COMMENTS})?$", re.IGNORECASE
)

_MAX_SHAPES = 512
_rendered: dict[Any, str] = {}


def _compile(statement: Any) -> str:
    sql = str(statement)
    if read := READ.match(sql):
        # A name or the number of a request in front of a query is no part of what it asks.
        sql = sql[read.end("comments") :]
    if "--" in sql:
        # On one line, all that follows such a comment would be a part of it.
        sql = _LINE_COMMENT.sub(lambda match: match["kept"] or " ", sql)
    return " ".join(sql.split())


def render(statement: Any) -> str:
    """The statement as a template on one line. Bound values stay placeholders."""
    # A plain string is its own text.
    shape = None if isinstance(statement, str) else cache_key(statement)
    if shape is None:
        return _compile(statement)
    sql = _rendered.get(shape)
    if sql is None:
        if len(_rendered) >= _MAX_SHAPES:
            _rendered.clear()
        sql = _rendered[shape] = _compile(statement)
    return sql


def same_lists(sql: str) -> str:
    """``sql`` without the length of a list of keys that was written into it, which is the
    only difference between a query for two of them and one for three."""
    return _KEY_ARRAY.sub(r"\1...]", _KEY_LIST.sub("IN (...)", sql))


def write_after_ctes(sql: str) -> str | None:
    """``UPDATE`` for ``WITH c AS (...) UPDATE t ...``: how a statement that starts
    with CTEs writes, or ``None`` when it reads or starts with something else.

    What a CTE does is in brackets, so the first verb outside them is the
    statement's own. Behind it a ``SELECT`` may only return what a CTE wrote.
    """
    if _STARTS_WITH_CTES.match(sql) is None:
        return None
    depth = 0
    inside: str | None = None
    for match in _TOKENS.finditer(sql):
        if match[0][0] == "(":
            depth += 1
            inside = inside or match["inside"]
        elif match["end"]:
            depth -= 1
        elif match["verb"] and depth == 0:
            verb = match["verb"] if match["verb"].upper() != "SELECT" else inside
            return verb and verb.upper()
    return None


def _end_of_brackets(sql: str, start: int) -> int:
    """Where the brackets that open just before ``start`` are closed."""
    depth = 1
    for match in _TOKENS.finditer(sql, start):
        depth += (match[0][0] == "(") - bool(match["end"])
        if depth == 0:
            return match.end()
    return len(sql)


def cut_rows(sql: str) -> tuple[str, list[str]]:
    """The text without the rows that are written into it, and those: every list after
    ``VALUES`` with more than one row in it, and the arrays that ``unnest()`` makes rows of."""
    kept: list[str] = []
    cut: list[str] = []
    at = 0
    for match in _TOKENS.finditer(sql):
        if not match["rows"] or match.start() < at or _ASKS_FOR.search(sql, at, match.start()):
            continue
        rows, end = 0, match.end()
        while (row := _NEXT_ROW.match(sql, end)) is not None:
            rows, end = rows + 1, _end_of_brackets(sql, row.end())
        if rows > 1 or match["rows"].upper() == "UNNEST":
            kept.append(sql[at : match.end()])
            cut.append(sql[match.end() : end])
            at = end
    return "".join([*kept, sql[at:]]), cut
