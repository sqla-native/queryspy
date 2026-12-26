"""Relationships a query loaded for nothing.

``selectinload(Customer.orders)`` costs a query and an object per order. When the
code no longer reads the orders the option stays, because nothing breaks.

**This is the one feature that patches SQLAlchemy.** It has events for loading an
attribute and for changing one, and none for reading one. So while a window looks
for this kind, and only then, two things are replaced:

* the descriptor of a relationship that a query has eager-loaded. Its class is
  switched to a subclass that notes a read and then does what it always did. No
  other attribute is touched, so reading a column costs what it always cost;
* ``InstanceState.attrs``, the way to look at an attribute through ``inspect()``
  without that descriptor.

Both are put back when the last such window closes. Where a descriptor is not one
that can be switched, because the application or a later SQLAlchemy has its own,
the relationship is taken as read: not knowing is no reason to report.

What was loaded is read from the options of the query as SQLAlchemy resolved them,
so a ``lazy="selectin"`` of the mapping, which nobody wrote for this query, and a
``contains_eager()``, whose join may be there to filter, do not count.
"""

from __future__ import annotations

import inspect
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary, WeakSet

from sqlalchemy import event
from sqlalchemy.orm import InstanceState, InstrumentedAttribute, Mapper, ORMExecuteState, Session
from sqlalchemy.orm.attributes import instance_state

from ._frames import AppFrame

__all__ = ["Asked", "EagerLoad", "EagerUse", "follow", "install", "installed", "uninstall", "uses"]

_EAGER = frozenset({"selectin", "joined", "subquery", "immediate"})
_NOTE = "_queryspy_eager_loads"

_loads: WeakKeyDictionary[InstanceState[Any], dict[str, list[EagerLoad]]] = WeakKeyDictionary()
"""The eager loads each object is a parent of, by the relationship's name."""

_switched: list[Any] = []
"""The descriptors to switch back."""


@dataclass(eq=False)
class EagerLoad:
    """One relationship that one query loaded because it was asked to."""

    label: str
    key: str
    within: tuple[str, ...]
    """The relationships that had to be loaded to get to this one."""
    statement: Any = field(repr=False)
    frame: AppFrame | None
    used: bool = False
    found: bool = False
    """Whether the database had anything to load. An empty collection that nobody
    read says nothing about the query: with rows in it, it might be read."""
    parents: WeakSet[InstanceState[Any]] = field(default_factory=WeakSet, repr=False)

    def found_something(self) -> bool:
        return self.found or any(state.dict.get(self.key) for state in self.parents)


@dataclass(frozen=True, eq=False)
class Asked:
    """What is known of a query when it is sent. Its objects are only made when its
    rows are fetched, and another function may do that."""

    frame: AppFrame | None
    """Where the application sent it."""
    wanted_by: list[list[EagerLoad]]
    """The lists its eager loads go to."""


@dataclass(frozen=True)
class EagerUse:
    """What became of an eager load written in one place of the application."""

    label: str
    statement: Any = field(repr=False)
    frame: AppFrame | None
    used: bool
    count: int


def uses(loads: Iterable[EagerLoad]) -> list[EagerUse]:
    """One verdict per relationship and place, for those there is one for.

    A place that runs twice is used when either run was. Under a relationship
    that nothing read, the ones below it cannot have been read either, so only
    the topmost is worth a word.
    """
    places: dict[tuple[str, str | None, str | None], list[EagerLoad]] = defaultdict(list)
    for load in loads:
        frame = load.frame
        file, function = (None, None) if frame is None else (frame.filename, frame.function)
        places[load.label, file, function].append(load)
    unread = {
        label for (label, _, _), group in places.items() if not any(load.used for load in group)
    }
    return [
        EagerUse(
            label=label,
            statement=group[0].statement,
            frame=group[0].frame,
            used=any(load.used for load in group),
            count=len(group),
        )
        for (label, _, _), group in places.items()
        if any(load.used or load.found_something() for load in group)
        and unread.isdisjoint(group[0].within)
    ]


# ------------------------------------------------------------ what was loaded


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


def _asked_for(context: Any) -> Iterator[list[Any]]:
    """The way to each relationship that an option of the query loads eagerly."""
    for key, option in context.compile_state.attributes.items():
        if not (isinstance(key, tuple) and key[0] == "loader"):
            continue
        strategy = dict(option.strategy or ()).get("lazy")
        if strategy in _EAGER and "eager_from_alias" not in option.local_opts:
            path = _relationships(key[1])
            if path and None not in path:
                yield path


def _path_of(context: Any) -> list[Any]:
    """The relationships that led to the query of ``context``, when it is one of
    SQLAlchemy's own that loads a relationship."""
    return _relationships(tuple(getattr(context.compile_state, "current_path", None) or ()))


def follow(state: ORMExecuteState, asked: Asked) -> None:
    """Follow what this query loads eagerly, once its rows are fetched."""
    state.update_execution_options(**{_NOTE: asked})


def _begin(context: Any) -> dict[Any, EagerLoad]:
    """The eager loads of the query that ``context`` runs, by relationship."""
    if context.refresh_state is not None:
        # An object reloaded on its own, with the options it was first loaded with.
        # Nobody wrote them where the reload happens.
        return {}
    asked: Asked | None = context.execution_options.get(_NOTE)
    if asked is None:
        return {}
    above = [_label(relationship) for relationship in _path_of(context)]
    loads: dict[Any, EagerLoad] = {}
    for path in sorted(_asked_for(context), key=len):
        *outer, relationship = path
        # A tree loads the same relationship at every level. A leaf has nothing
        # to read, so the levels are one load.
        if relationship not in loads:
            loads[relationship] = EagerLoad(
                label=_label(relationship),
                key=relationship.key,
                within=(*above, *map(_label, outer)),
                statement=context.query,
                frame=asked.frame,
            )
    for collection in asked.wanted_by:
        collection.extend(loads.values())
    return loads


def _on_load(state: InstanceState[Any], context: Any, *attributes: Any) -> None:
    """An object was loaded, or a part of it was."""
    if context is None:
        # ``refresh()`` and ``merge(load=False)`` end with one that has no query.
        return
    outermost = context.execution_options.get("sa_top_level_orm_context") or context
    loads = outermost.attributes.get(_NOTE)
    if loads is None:
        loads = outermost.attributes[_NOTE] = _begin(outermost)
    if outermost is not context:
        for relationship in _path_of(context)[-1:]:
            if relationship in loads:
                loads[relationship].found = True
    for relationship, load in loads.items():
        if state.mapper.isa(relationship.parent):
            _follow(state, load)


def _follow(state: InstanceState[Any], load: EagerLoad) -> None:
    if not _switch(state, load.key):
        load.used = True
        return
    load.found = load.found or bool(state.dict.get(load.key))
    load.parents.add(state)
    _loads.setdefault(state, {}).setdefault(load.key, []).append(load)


# -------------------------------------------------------------- what was read


def _read(state: InstanceState[Any], key: str) -> None:
    for load in _loads.get(state, {}).get(key, ()):
        load.used = True


def _read_everything(state: InstanceState[Any], *arguments: Any) -> None:
    for loads in _loads.get(state, {}).values():
        for load in loads:
            load.used = True


class _WatchedAttribute(InstrumentedAttribute[Any]):
    """The descriptor of an eager-loaded relationship, noting who reads it."""

    __slots__ = ()
    inherit_cache = True

    def __get__(self, instance: Any, owner: Any) -> Any:
        if instance is not None:
            _read(instance_state(instance), self.key)
        return super().__get__(instance, owner)

    def __set__(self, instance: Any, value: Any) -> None:
        # What was there is compared with what replaces it.
        _read(instance_state(instance), self.key)
        super().__set__(instance, value)

    def __delete__(self, instance: Any) -> None:
        _read(instance_state(instance), self.key)
        super().__delete__(instance)


def _switch(state: InstanceState[Any], key: str) -> bool:
    """Whether reads of this attribute are noted from here on."""
    descriptor = inspect.getattr_static(state.class_, key, None)
    if type(descriptor) is _WatchedAttribute:
        return True
    if type(descriptor) is not InstrumentedAttribute:
        return False
    try:
        descriptor.__class__ = _WatchedAttribute
    except TypeError:
        return False
    _switched.append(descriptor)
    return True


_attrs = InstanceState.__dict__["attrs"]


def _watched_attrs(state: InstanceState[Any]) -> Any:
    _read_everything(state)
    return _attrs.__get__(state, type(state))


def _on_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """A delete cascades to what is loaded, and loads what is not."""
    for obj in session.deleted:
        _read_everything(instance_state(obj))


_LISTENERS: tuple[tuple[Any, str, Any, dict[str, Any]], ...] = (
    (Mapper, "load", _on_load, {"raw": True}),
    (Mapper, "refresh", _on_load, {"raw": True}),
    (Mapper, "pickle", _read_everything, {"raw": True}),
    (Session, "before_flush", _on_before_flush, {}),
)


def install() -> None:
    """Start following what queries load eagerly and what is read of it."""
    for target, name, listener, options in _LISTENERS:
        event.listen(target, name, listener, **options)
    InstanceState.attrs = property(_watched_attrs)  # type: ignore[assignment,method-assign]


def uninstall() -> None:
    """Leave SQLAlchemy the way it was found."""
    for target, name, listener, _ in _LISTENERS:
        event.remove(target, name, listener)
    InstanceState.attrs = _attrs  # type: ignore[method-assign]
    while _switched:
        _switched.pop().__class__ = InstrumentedAttribute
    _loads.clear()


def installed() -> bool:
    return (
        any(event.contains(target, name, listener) for target, name, listener, _ in _LISTENERS)
        or InstanceState.__dict__["attrs"] is not _attrs
        or bool(_switched)
    )
