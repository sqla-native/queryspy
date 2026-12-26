"""Statements as text.

Rendering a statement is a full compile, by far the most expensive thing done
with a record: measured at several times the cost of recording it. Most
statements of a suite are the same few shapes with other values, and SQLAlchemy
already knows how to tell: its cache key holds the structure of a statement and
none of its values. So each shape is rendered once.
"""

from __future__ import annotations

from typing import Any

__all__ = ["render"]

_MAX_SHAPES = 512
_rendered: dict[Any, str] = {}


def _compile(statement: Any) -> str:
    return " ".join(str(statement).split())


def _shape(statement: Any) -> Any:
    """The statement's cache key, or ``None`` for one SQLAlchemy cannot cache
    and for a plain string, which is its own text."""
    generate = getattr(statement, "_generate_cache_key", None)
    key = None if generate is None else generate()
    return None if key is None else key.key


def render(statement: Any) -> str:
    """The statement as a template on one line. Bound values stay placeholders."""
    shape = _shape(statement)
    if shape is None:
        return _compile(statement)
    sql = _rendered.get(shape)
    if sql is None:
        if len(_rendered) >= _MAX_SHAPES:
            _rendered.clear()
        sql = _rendered[shape] = _compile(statement)
    return sql
