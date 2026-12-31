"""Every part of SQLAlchemy that queryspy uses and SQLAlchemy does not document.

Such a part can change in any release. So each one is read here and nowhere else,
by a function that says what it falls back to. Two rules hold for all of them:

* **the default makes queryspy say less, never more.** A check that lost its footing
  goes quiet about what it can no longer tell. It does not guess;
* **it is not kept secret.** The first time a part is missing it is logged, and a
  pytest run says at the end which checks were affected. A gate that silently
  stopped looking would be worse than none.

A part that is still there and means something else cannot be noticed here. That is
what ``tests/test_internals.py`` is for, which CI also runs against the development
version of SQLAlchemy.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final, NamedTuple, ParamSpec, TypeVar

from sqlalchemy.orm import InstanceState, InstrumentedAttribute
from sqlalchemy.sql.dml import ValuesBase
from sqlalchemy.sql.selectable import GenerativeSelect

__all__ = [
    "PARTS",
    "UNKNOWN",
    "LoaderOption",
    "Part",
    "attrs_property",
    "cache_key",
    "current_path",
    "is_flushing",
    "is_known",
    "is_reload",
    "joined_relationships",
    "limit_of",
    "loader_options",
    "lost_parts",
    "note_lost",
    "notes_of",
    "offset_of",
    "order_by_of",
    "outermost",
    "refreshed_by",
    "refreshed_object",
    "savepoint_name",
    "switch",
    "values_of_many_rows",
]

P = ParamSpec("P")
T = TypeVar("T")
_logger = logging.getLogger("queryspy")

UNKNOWN: Final = type("Unknown", (), {"__repr__": lambda self: "UNKNOWN"})()
"""What a reader returns where ``None`` already means that there is nothing."""


def is_known(*values: Any) -> bool:
    """By identity: comparing a part of a statement with ``==`` makes SQL."""
    return all(value is not UNKNOWN for value in values)


@dataclass(frozen=True)
class Part:
    name: str
    without_it: str
    """What happens to the findings when it is gone."""


PARTS: list[Part] = []
_lost: dict[Part, None] = {}


def lost_parts() -> list[Part]:
    """The parts that turned out to be missing, in the order it was noticed."""
    return list(_lost)


def note_lost(names: Iterable[str]) -> None:
    """Take over what another process noticed."""
    _lost.update((part, None) for part in PARTS if part.name in names)


def _lose(part: Part) -> None:
    if part in _lost:
        return
    _lost[part] = None
    _logger.warning(
        "queryspy: this version of SQLAlchemy has no %s any more: %s", part.name, part.without_it
    )


def _part(name: str, without_it: str) -> Part:
    PARTS.append(Part(name, without_it))
    return PARTS[-1]


def _reads(
    name: str, *, default: Any, without_it: str
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """A reader that returns ``default`` when what it reads is not there, whatever
    that raises. It runs inside the application's own queries."""
    part = _part(name, without_it)

    def decorate(read: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(read)
        def reader(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                return reader.__wrapped__(*args, **kwargs)
            except Exception:
                _lose(part)
                return default  # type: ignore[no-any-return]

        return reader

    return decorate


# ----------------------------------------------------------------- statements


@_reads("ClauseElement._generate_cache_key", default=None, without_it="every query costs more")
def cache_key(statement: Any) -> Any:
    """What a statement and any other of the same shape have in common, or ``None``
    for one that SQLAlchemy cannot cache."""
    key = statement._generate_cache_key()
    return None if key is None else key.key


@_reads(
    "Select._limit_clause",
    default=UNKNOWN,
    without_it="a repeat that may be a walk through pages is not reported",
)
def limit_of(statement: Any) -> Any:
    return statement._limit_clause if isinstance(statement, GenerativeSelect) else None


@_reads(
    "Select._offset_clause",
    default=UNKNOWN,
    without_it="a repeat that may be a walk through pages is not reported",
)
def offset_of(statement: Any) -> Any:
    return statement._offset_clause if isinstance(statement, GenerativeSelect) else None


@_reads(
    "Select._order_by_clauses",
    default=UNKNOWN,
    without_it="missing_index does not report a query with a limit",
)
def order_by_of(statement: Any) -> Any:
    return statement._order_by_clauses if isinstance(statement, GenerativeSelect) else ()


@_reads(
    "Insert._multi_values",
    default=True,
    without_it="write_loop does not report statements made with insert() or update()",
)
def values_of_many_rows(statement: Any) -> bool:
    """Whether the rows of a statement are in its own ``VALUES``."""
    return isinstance(statement, ValuesBase) and bool(statement._multi_values)


@_reads(
    "ORMCompileState.attributes",
    default=(),
    without_it="cartesian_load reports nothing",
)
def joined_relationships(compiled: Any) -> tuple[tuple[Any, ...], ...]:
    """The way to each relationship that a compiled query joined, which SQLAlchemy
    writes down while it compiles."""
    compile_state: Any = getattr(compiled, "compile_state", None)
    if not hasattr(compile_state, "current_path"):
        # Core, or DDL. Only a query of the ORM has relationships.
        return ()
    return tuple(
        key[1]
        for key in compile_state.attributes
        if isinstance(key, tuple) and key[0] == "eager_row_processor"
    )


# ------------------------------------------------------------ sessions and connections


@_reads(
    "Session._flushing",
    default=True,
    without_it="write_loop may miss a loop that runs after a flush that a listener refused",
)
def is_flushing(session: Any) -> bool:
    return bool(session._flushing)


@_reads(
    "NestedTransaction._savepoint",
    default=UNKNOWN,
    without_it="write_loop does not report writes inside a savepoint",
)
def savepoint_name(connection: Any) -> Any:
    """The name of the innermost savepoint that is open. A connection uses each once."""
    return connection.get_nested_transaction()._savepoint


# -------------------------------------------------------------- queries of the ORM


@_reads(
    "load_options._refresh_state",
    default=UNKNOWN,
    without_it="column_load reports nothing",
)
def refreshed_object(state: Any) -> Any:
    """The object whose missing columns this statement loads, or ``None``.

    The same as ``is_column_load``, except that SQLAlchemy 2.0.13 does not say so
    for the columns a subclass keeps in a table of its own.
    """
    options = state.execution_options.get("_sa_orm_load_options")
    return None if options is None else options._refresh_state


@_reads(
    "QueryContext.load_options",
    default=UNKNOWN,
    without_it="lazy_load does not report a relationship loaded while another query runs",
)
def refreshed_by(state: Any) -> Any:
    """The object that the query around this one refreshes, or ``None``."""
    outer = state.execution_options.get("sa_top_level_orm_context")
    return None if outer is None else outer.load_options._refresh_state


# ----------------------------------------------------- queries while they are read

_NO_LOADS = "unused_eager_load and unused_column report nothing"


class LoaderOption(NamedTuple):
    path: tuple[Any, ...]
    """Mapped entities, each followed by one of its attributes: a property, or a
    name where the option is a wildcard."""
    strategy: str | None
    is_own_join: bool
    """Whether it is a ``contains_eager()``, whose join the query wrote."""


@_reads("QueryContext.refresh_state", default=True, without_it=_NO_LOADS)
def is_reload(context: Any) -> bool:
    """Whether the query loads one object again that is there already."""
    return context.refresh_state is not None


@_reads("ORMCompileState.attributes, of a query being read", default=(), without_it=_NO_LOADS)
def loader_options(context: Any) -> tuple[LoaderOption, ...]:
    """The loader options of a query, as SQLAlchemy resolved them."""
    return tuple(
        LoaderOption(
            tuple(key[1]),
            dict(option.strategy or ()).get("lazy"),
            "eager_from_alias" in option.local_opts,
        )
        for key, option in context.compile_state.attributes.items()
        if isinstance(key, tuple) and key[0] == "loader"
    )


@_reads("ORMCompileState.current_path", default=(), without_it=_NO_LOADS)
def current_path(context: Any) -> tuple[Any, ...]:
    """The way to the relationship that a query of SQLAlchemy's own loads."""
    return tuple(context.compile_state.current_path)


@_reads("QueryContext.execution_options", default=None, without_it=_NO_LOADS)
def outermost(context: Any) -> Any:
    """The query of the application that this one is part of: itself, unless
    SQLAlchemy sent it to load a relationship."""
    return context.execution_options.get("sa_top_level_orm_context") or context


@_reads("QueryContext.attributes", default=None, without_it=_NO_LOADS)
def notes_of(context: Any) -> dict[Any, Any] | None:
    """A place to keep something for as long as a query is being read."""
    notes: dict[Any, Any] = context.attributes
    return notes


# ------------------------------------------------------------- reading attributes

_ATTRS = _part("InstanceState.attrs", _NO_LOADS)
_DESCRIPTOR = _part("InstrumentedAttribute, as a class that can be switched", _NO_LOADS)


def attrs_property() -> property | None:
    """The way to look at an attribute without its descriptor."""
    found = InstanceState.__dict__.get("attrs")
    if not hasattr(found, "__get__"):
        _lose(_ATTRS)
        return None
    return found


def switch(descriptor: Any, to: type[InstrumentedAttribute[Any]]) -> bool:
    """Whether the class of a descriptor could be switched to a subclass. One that
    is not SQLAlchemy's own is left alone, which says nothing about SQLAlchemy."""
    if type(descriptor) is not InstrumentedAttribute:
        return False
    try:
        descriptor.__class__ = to
    except TypeError:
        _lose(_DESCRIPTOR)
        return False
    return True
