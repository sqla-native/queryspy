"""Large columns a query loaded for nothing.

A list of articles shows their titles, and every row brings the whole text along. The
database reads it, the network carries it and Python decodes it, for nobody.

Only a column of a type that can be large is worth a word: text without a limit, JSON,
binary, arrays and vectors. An integer that nobody reads costs nothing, and a report on
every ``updated_at`` would be read by nobody either. For the same reason one object says
nothing. It takes a query that brought in several.

A column can be read in ways that no descriptor sees. Where the class, or the file that
sends the query, reads a ``__dict__``, and for a Pydantic model, which SQLModel's classes
are, the columns are taken as read.
"""

from __future__ import annotations

import dis
import functools
import inspect
import linecache
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from types import CodeType, FunctionType
from typing import Any, ClassVar
from weakref import WeakKeyDictionary

from sqlalchemy import ARRAY, JSON, Column, LargeBinary, Text
from sqlalchemy.orm import InstanceState, Mapper
from sqlalchemy.types import TypeDecorator

from ._kinds import UNUSED_COLUMN
from ._reads import Load, watch

__all__ = ["ColumnLoad", "forget", "large_columns", "reads_a_dict", "saw"]

_SEVERAL = 2

_LARGE_BY_NAME = frozenset(
    {
        "MEDIUMTEXT",
        "LONGTEXT",
        "MEDIUMBLOB",
        "LONGBLOB",
        "HSTORE",
        "VECTOR",
        "HALFVEC",
        "SPARSEVEC",
    }
)
"""Types of one database, or of pgvector, that share no base class with the rest."""

_NOT_THEIRS = frozenset({*sys.stdlib_module_names, "sqlalchemy"})

_BY_NAME = frozenset({"LOAD_GLOBAL", "LOAD_NAME"})


@dataclass(eq=False)
class ColumnLoad(Load):
    """One large column that came with the objects of one query."""

    kind: ClassVar[str] = UNUSED_COLUMN
    objects: int = 0

    @property
    def size(self) -> int:
        return self.objects

    @property
    def tells(self) -> bool:
        return self.objects >= _SEVERAL


def _is_large(type_: Any) -> bool:
    while isinstance(type_, TypeDecorator):
        type_ = type_.impl
    return (
        isinstance(type_, (Text, LargeBinary, JSON, ARRAY))
        or type(type_).__name__ in _LARGE_BY_NAME
    )


def _names_a_dict(code: CodeType) -> bool:
    return any(
        instruction.argval == ("vars" if instruction.opname in _BY_NAME else "__dict__")
        for instruction in dis.get_instructions(code)
        if instruction.opname in _BY_NAME or instruction.opname == "LOAD_ATTR"
    ) or any(_names_a_dict(inner) for inner in code.co_consts if isinstance(inner, CodeType))


@functools.cache
def reads_a_dict(filename: str) -> bool:
    """Whether a file reads objects in a way that nothing can watch."""
    try:
        code = compile("".join(linecache.getlines(filename)), filename, "exec")
    except (SyntaxError, ValueError):
        # A template, say, that has the name of its own file in its frames.
        return False
    return _names_a_dict(code)


def _exports_itself(class_: type) -> bool:
    """Whether a method of the class or of a base does. Those of Python and of
    SQLAlchemy read their own dictionaries, for reasons of their own."""
    return any(
        _names_a_dict(function.__code__)
        for base in class_.__mro__
        if base.__module__.partition(".")[0] not in _NOT_THEIRS
        for _, member in inspect.getmembers_static(base)
        for function in (getattr(member, "fget", member),)
        if isinstance(function, FunctionType) and function.__module__ == base.__module__
    )


_large: WeakKeyDictionary[Mapper[Any], tuple[tuple[str, str], ...]] = WeakKeyDictionary()


def large_columns(mapper: Mapper[Any]) -> tuple[tuple[str, str], ...]:
    """The name of each large column of an entity, and what to call it."""
    if mapper not in _large:
        _large[mapper] = tuple(_large_columns(mapper))
    return _large[mapper]


def _large_columns(mapper: Mapper[Any]) -> Iterator[tuple[str, str]]:
    class_ = mapper.class_
    if hasattr(class_, "__pydantic_serializer__") or _exports_itself(class_):
        return
    # A composite is made of its columns as soon as they are loaded.
    composed = {part.key for composite in mapper.composites for part in composite.props}
    for attribute in mapper.column_attrs:
        column = attribute.columns[0]
        if (
            isinstance(column, Column)
            and _is_large(column.type)
            and not column.primary_key
            and attribute.key not in composed
        ):
            owners = [m for m in mapper.iterate_to_root() if attribute.key in m.attrs]
            yield attribute.key, f"{owners[-1].class_.__name__}.{attribute.key}"


def saw(state: InstanceState[Any], loads: list[ColumnLoad]) -> None:
    """An object was loaded."""
    for load in loads:
        if load.key in state.dict:
            load.objects += 1
            watch(state, load)


def forget() -> None:
    _large.clear()
    reads_a_dict.cache_clear()
