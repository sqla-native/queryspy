"""Two collections joined into one query.

``joinedload(User.orders)`` next to ``joinedload(User.notes)`` returns a row for
every pair of an order and a note: 200 of each are 40,000 rows for one user,
which the ORM folds back into 400 objects. It is one query, so no count sees it.

Which relationships a query really joined is not worked out here from its
options. SQLAlchemy writes it down while it compiles the statement, with the
mapping's own ``lazy="joined"``, wildcards and ``join_depth`` already applied,
and ``contains_eager()``, whose joins the query wrote itself, left out. Measured
on 2.0.13 and 2.1; where that record is missing, nothing is reported.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

__all__ = ["joined_side_by_side"]

_JOINED = "eager_row_processor"

_Path = tuple[Any, ...]


def _collections(compile_state: Any) -> dict[Any, list[_Path]]:
    """The collections a statement joined, each as its path from the entity it
    hangs off, by that entity."""
    found: dict[Any, list[_Path]] = defaultdict(list)
    for key in getattr(compile_state, "attributes", ()):
        match key:
            case (str(kind), (entity, *_, relationship) as path) if kind == _JOINED:
                if getattr(relationship, "uselist", False):
                    found[entity].append(path)
    return found


def _below(path: _Path, others: list[_Path]) -> list[_Path]:
    return [other for other in others if len(other) > len(path) and other[: len(path)] == path]


def _siblings(paths: list[_Path]) -> list[_Path]:
    """The topmost collections of which none is inside another. One inside the
    other is a chain, whose rows are only the rows of the last."""
    inside = [below for path in paths for below in _below(path, paths)]
    top = [path for path in paths if path not in inside]
    if len(top) != 1:
        return top
    return _siblings(_below(top[0], paths))


def _name(path: _Path) -> str:
    return f"{path[-1].parent.class_.__name__}.{path[-1].key}"


def joined_side_by_side(compiled: Any) -> str | None:
    """``Customer.notes + Customer.orders`` when a compiled statement multiplies
    those collections with each other, else ``None``."""
    compile_state = getattr(compiled, "compile_state", None)
    for paths in _collections(compile_state).values():
        siblings = _siblings(paths)
        if siblings:
            return " + ".join(sorted(map(_name, siblings)))
    return None
