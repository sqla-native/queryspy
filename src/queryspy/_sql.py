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

__all__ = ["render", "write_after_ctes"]

_STARTS_WITH_CTES = re.compile(r"\s*WITH\b", re.IGNORECASE)
_VERBS = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]"""  # quoted: skip
    r"|--[^\n]*|/\*.*?\*/"  # comment: skip
    r"|(?P<bracket>[()])"
    r"|\b(?P<verb>SELECT|INSERT|UPDATE|DELETE|MERGE|REPLACE)\b",
    re.IGNORECASE | re.DOTALL,
)

_MAX_SHAPES = 512
_rendered: dict[Any, str] = {}


def _compile(statement: Any) -> str:
    return " ".join(str(statement).split())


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


def write_after_ctes(sql: str) -> str | None:
    """``UPDATE`` for ``WITH c AS (...) UPDATE t ...``: how a statement that starts
    with CTEs writes, or ``None`` when it reads or starts with something else.

    What a CTE does is in brackets, so the first verb outside them is the
    statement's own.
    """
    if _STARTS_WITH_CTES.match(sql) is None:
        return None
    depth = 0
    for match in _VERBS.finditer(sql):
        if match["bracket"]:
            depth += 1 if match["bracket"] == "(" else -1
        elif match["verb"] and depth == 0:
            verb = match["verb"].upper()
            return None if verb == "SELECT" else verb
    return None
