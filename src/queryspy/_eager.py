"""Relationships a query loaded for nothing.

``selectinload(Customer.orders)`` costs a query and an object per order. When the
code no longer reads the orders the option stays, because nothing breaks.

What was loaded is read from the options of the query as SQLAlchemy resolved them,
so a ``lazy="selectin"`` of the mapping, which nobody wrote for this query, and a
``contains_eager()``, whose join may be there to filter, do not count.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy.orm import InstanceState

from ._frames import AppFrame
from ._internals import current_path, loader_options
from ._kinds import UNUSED_EAGER_LOAD
from ._reads import Load, watch

__all__ = ["EagerLoad", "asked_for", "saw"]

_EAGER = frozenset({"selectin", "joined", "subquery", "immediate"})


@dataclass(eq=False)
class EagerLoad(Load):
    """One relationship that one query loaded because it was asked to."""

    kind: ClassVar[str] = UNUSED_EAGER_LOAD
    found: bool = False
    """Whether the database had anything to load. An empty collection that nobody
    read says nothing about the query: with rows in it, it might be read."""

    @property
    def tells(self) -> bool:
        return self.found


def _relationships(path: Any) -> list[Any]:
    """The relationships along a loader path, which alternates between a mapped
    entity and the name or the property of one of its attributes."""
    found = []
    for entity, step in zip(path[::2], path[1::2], strict=False):
        name = step if isinstance(step, str) else step.key
        found.append(entity.mapper.relationships.get(name))
    return found


def _label(relationship: Any) -> str:
    return f"{relationship.parent.class_.__name__}.{relationship.key}"


def _paths(context: Any) -> Iterator[list[Any]]:
    """The way to each relationship that an option of the query loads eagerly."""
    for option in loader_options(context):
        if option.strategy in _EAGER and not option.is_own_join:
            path = _relationships(option.path)
            if path and None not in path:
                yield path


def asked_for(context: Any, frame: AppFrame | None) -> dict[Any, EagerLoad]:
    """The eager loads of the query that ``context`` runs, by relationship."""
    loads: dict[Any, EagerLoad] = {}
    for path in sorted(_paths(context), key=len):
        *outer, relationship = path
        # A tree loads the same relationship at every level. A leaf has nothing
        # to read, so the levels are one load.
        if relationship not in loads:
            loads[relationship] = EagerLoad(
                label=_label(relationship),
                key=relationship.key,
                within=tuple(map(_label, outer)),
                statement=context.query,
                frame=frame,
            )
    return loads


def saw(state: InstanceState[Any], context: Any, loads: dict[Any, EagerLoad]) -> None:
    """An object was loaded, or a part of it was."""
    # The path is empty for what the query itself selects.
    for relationship in _relationships(current_path(context)):
        if relationship in loads:
            loads[relationship].found = True
    for relationship, load in loads.items():
        if state.mapper.isa(relationship.parent):
            load.found = load.found or bool(state.dict.get(load.key))
            watch(state, load)
