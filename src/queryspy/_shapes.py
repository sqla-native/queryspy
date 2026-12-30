"""Statements without what changes from one run, driver or version to the next.

``shape_of`` leaves out the values, and is what tells whether two runs sent the same
query. ``snapshot_line`` goes further, for a line that is kept in a test: it also leaves
out the selected columns, which change with every migration, and what SQLAlchemy and the
databases write in ways of their own.
"""

from __future__ import annotations

import re

from ._detect import normalize_literals

__all__ = ["shape_of", "snapshot_line"]

# A bound parameter in the style of any driver, with the type some of them add:
# ``?``, ``%s``, ``%(id_1)s``, ``:id_1``, ``$1::INTEGER``, ``@id_1``.
_BOUND = re.compile(
    r"(?:\?|%s|%\(\w+\)s|(?<![:\w]):\w+|\$\d+|(?<!@)@\w+)"
    r"(?:::\w+(?: WITH(?:OUT)? TIME ZONE)?(?:\(\?(?:, \?)?\))?(?:\[\])?)?"
)
_LIST = re.compile(r"\?(?:\s*,\s*\?)+")
_ROWS = re.compile(r"\(\?\)(?:\s*,\s*\(\?\))+")

# A name that needs no quotes, in the quotes of any database.
_QUOTED = re.compile(r'"(\w+)"|`(\w+)`|\[([A-Za-z_]\w*)\]')
_SAVEPOINT = re.compile(r"^((?:RELEASE |ROLLBACK TO )?SAVEPOINT) .*")
_TOKENS = re.compile(
    r'"[^"]*"|`[^`]*`|[()]|\b(?:SELECT(?: DISTINCT)?|FROM|UNION|EXCEPT|INTERSECT)\b'
)


def shape_of(sql: str) -> str:
    """``sql`` without its values, nor how many there are: a list of ten keys and one
    of a thousand is the same query, and so is an ``INSERT`` of ten rows."""
    return _without_counts(normalize_literals(sql))


def _without_counts(sql: str) -> str:
    bound = _BOUND.sub("?", sql)
    return _ROWS.sub("(?)", _LIST.sub("?", bound))


def _lists_of_columns(sql: str) -> list[tuple[int, int]]:
    """Where each list of selected columns begins and ends, subqueries included. A
    ``SELECT`` that reads from nothing has only its values, and is kept."""
    found: list[tuple[int, int]] = []
    open_selects: list[int | None] = [None]
    for match in _TOKENS.finditer(sql):
        token = match.group()
        if token == "(":
            open_selects.append(None)
        elif token == ")":
            # One too many is no SQL that this can read. It is left as it is.
            open_selects = open_selects[:-1] or [None]
        elif token.startswith("SELECT"):
            open_selects[-1] = match.end()
        elif token == "FROM":
            start = open_selects[-1]
            if start is not None:
                found.append((start, match.start()))
            open_selects[-1] = None
    return found


def _without_columns(sql: str) -> str:
    kept: list[str] = []
    at = 0
    # One inside another ends before it does: the outer one leaves both out.
    for start, end in sorted(_lists_of_columns(sql)):
        if start >= at:
            kept.append(sql[at:start])
            at = end
    return " ... ".join([*kept, sql[at:]])


def snapshot_line(sql: str) -> str:
    """``SELECT ... FROM user WHERE user.id = ?``

    A number keeps its sign, as in the lines that tests already hold."""
    shape = _without_counts(normalize_literals(sql, signs=True))
    plain = _QUOTED.sub(lambda match: match[1] or match[2] or match[3], shape)
    return _SAVEPOINT.sub(r"\1", _without_columns(plain))
