"""What queries load for nothing: relationships (``_eager.py``) and large columns
(``_columns.py``).

A query is followed from the moment it is sent, because only then it is known where in
the application that was. What it loads is known when its rows are read, and whether
that was any use at the end of the window.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import InstanceState, Mapper, ORMExecuteState

from . import _columns, _eager, _reads
from ._frames import AppFrame
from ._internals import current_path, is_reload, notes_of, outermost
from ._kinds import UNUSED_COLUMN, UNUSED_EAGER_LOAD
from ._reads import Load, watch_encoders

__all__ = [
    "Asked",
    "Use",
    "carry_on",
    "follow",
    "install",
    "installed",
    "uninstall",
    "uses",
    "watch_encoders",
]

_NOTE = "_queryspy_loads"


@dataclass(frozen=True, eq=False)
class Asked:
    """What is known of a query when it is sent. Its objects are only made when its
    rows are fetched, and another function may do that."""

    filename: str
    frame: AppFrame | None
    """Where the application sent it, unless nobody wants to know."""
    wanted_by: list[tuple[frozenset[str], list[Load]]]
    """The kinds each window looks for, and its list."""
    early: list[tuple[InstanceState[Any], Any, tuple[Any, ...]]] = field(default_factory=list)
    """What a ``subqueryload()`` brought. Its query is read before the first object of the
    query it belongs to is made, which is when that one is looked into."""

    def wants(self, kind: str) -> bool:
        return any(kind in kinds for kinds, _ in self.wanted_by)

    def add(self, load: Load) -> None:
        for kinds, loads in self.wanted_by:
            if load.kind in kinds:
                loads.append(load)


@dataclass(eq=False)
class _Followed:
    """What one query has loaded so far."""

    asked: Asked
    query: Any
    relationships: dict[Any, _eager.EagerLoad] = field(default_factory=dict)
    columns: dict[str, _columns.ColumnLoad] = field(default_factory=dict)
    by_mapper: dict[Mapper[Any], list[_columns.ColumnLoad]] = field(default_factory=dict)

    def columns_of(self, mapper: Mapper[Any]) -> list[_columns.ColumnLoad]:
        if mapper not in self.by_mapper:
            wanted = self.asked.wants(UNUSED_COLUMN) and not _columns.reads_a_dict(
                self.asked.filename
            )
            columns = _columns.large_columns(mapper) if wanted else ()
            self.by_mapper[mapper] = [self._column(mapper, *column) for column in columns]
        return self.by_mapper[mapper]

    def _column(self, mapper: Mapper[Any], key: str, label: str) -> _columns.ColumnLoad:
        if label not in self.columns:
            load = self.columns[label] = _columns.ColumnLoad(
                label=label,
                key=key,
                statement=self.query,
                frame=self.asked.frame,
                within=tuple(
                    eager.label
                    for relationship, eager in self.relationships.items()
                    if mapper.isa(relationship.mapper)
                ),
            )
            self.asked.add(load)
        return self.columns[label]


@dataclass(frozen=True)
class Use:
    """What became of something that one place of the application loads."""

    kind: str
    label: str
    statement: Any = field(repr=False)
    frame: AppFrame | None
    used: bool
    count: int


def uses(loads: Iterable[Load]) -> list[Use]:
    """One verdict per thing loaded and place, for those there is one for.

    A place that runs twice is used when either run was. What an unread relationship
    brought is unread too, and only the topmost is worth a word. That goes for one place:
    another may load the same and read it, which the rest of the suite has to know, or load
    it for nothing, which says nothing about what this one read.
    """
    places: dict[tuple[str, str, str | None, str | None], list[Load]] = defaultdict(list)
    for load in loads:
        frame = load.frame
        file, function = (None, None) if frame is None else (frame.filename, frame.function)
        places[load.kind, load.label, file, function].append(load)
    unread = {
        (label, file, function)
        for (kind, label, file, function), group in places.items()
        if kind == UNUSED_EAGER_LOAD and not any(load.used for load in group)
    }
    return [
        Use(
            kind=kind,
            label=label,
            statement=group[0].statement,
            frame=group[0].frame,
            used=any(load.used for load in group),
            count=sum(load.size for load in group),
        )
        for (kind, label, file, function), group in places.items()
        if any(load.used for load in group)
        or any(
            load.tells and unread.isdisjoint((outer, file, function) for outer in load.within)
            for load in group
        )
    ]


def follow(state: ORMExecuteState, asked: Asked) -> None:
    """Follow what this query loads, once its rows are fetched."""
    state.update_execution_options(**{_NOTE: asked})


def carry_on(state: ORMExecuteState) -> None:
    """Follow a query that SQLAlchemy sends to load a relationship. The one of a
    ``subqueryload()`` has the options of the query it belongs to, and does not keep them
    for its rows. Before SQLAlchemy 2.0.32 or so it has none, and is not followed."""
    asked: Asked | None = state.execution_options.get(_NOTE)
    if asked is not None:
        follow(state, asked)


def _begin(context: Any) -> _Followed | None:
    asked: Asked | None = context.execution_options.get(_NOTE)
    if asked is None or is_reload(context):
        # An object reloaded on its own comes with the options it was first loaded
        # with. Nobody wrote them where the reload happens.
        return None
    followed = _Followed(asked, context.query)
    if asked.wants(UNUSED_EAGER_LOAD):
        followed.relationships = _eager.asked_for(context, asked.frame)
        for load in followed.relationships.values():
            asked.add(load)
    return followed


def _on_load(state: InstanceState[Any], context: Any, *attributes: Any) -> None:
    """An object was loaded, or, with ``attributes``, a part of it was."""
    if context is None:
        # ``refresh()`` and ``merge(load=False)`` end with one that has no query.
        return
    query = outermost(context)
    notes = None if query is None else notes_of(query)
    if notes is None:
        return
    if current_path(query):
        # A ``subqueryload()``: every other query for a relationship names the outer one.
        asked: Asked | None = query.execution_options.get(_NOTE)
        if asked is not None:
            asked.early.append((state, context, attributes))
        return
    if _NOTE not in notes:
        notes[_NOTE] = _begin(query)
    followed: _Followed | None = notes[_NOTE]
    if followed is None:
        return
    early = followed.asked.early
    for loaded in early:
        _saw(followed, *loaded)
    early.clear()
    _saw(followed, state, context, attributes)


def _saw(
    followed: _Followed,
    state: InstanceState[Any],
    context: Any,
    attributes: tuple[Any, ...],
) -> None:
    _eager.saw(state, context, followed.relationships)
    if not attributes:
        _columns.saw(state, followed.columns_of(state.mapper))


_EVENTS = ("load", "refresh")


def install() -> None:
    """Start following what queries load and what is read of it."""
    if _reads.install():
        for name in _EVENTS:
            event.listen(Mapper, name, _on_load, raw=True)


def uninstall() -> None:
    """Leave SQLAlchemy the way it was found."""
    for name in _EVENTS:
        if event.contains(Mapper, name, _on_load):
            event.remove(Mapper, name, _on_load)
    _reads.uninstall()
    _columns.forget()


def installed() -> bool:
    return any(event.contains(Mapper, name, _on_load) for name in _EVENTS) or _reads.installed()
