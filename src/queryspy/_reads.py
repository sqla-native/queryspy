"""Who reads what a query loaded.

**This is the one place that patches SQLAlchemy.** It has events for loading an
attribute and for changing one, and none for reading one. So while a window looks for
something loaded and never read, and only then, two things are replaced:

* the descriptor of an attribute that is being watched. Its class is switched to a
  subclass that notes a read and then does what it always did. No other attribute is
  touched, so reading one costs what it always cost;
* ``InstanceState.attrs``, the way to look at an attribute through ``inspect()``
  without that descriptor.

A third thing is not SQLAlchemy's. A FastAPI route that declares no response model has
its objects read with ``vars()``, which goes past every descriptor. So ``vars`` is a
function of queryspy's in that one module, for as long.

All of it is put back when the last such window closes. Where a descriptor is not one that
can be switched, because the application or a later SQLAlchemy has its own, the
attribute cannot be watched, and its owner has to take it as read: not knowing is no
reason to report.
"""

from __future__ import annotations

import inspect
import sys
from dataclasses import dataclass, field
from typing import Any, ClassVar
from weakref import WeakKeyDictionary

from sqlalchemy import event
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.orm import InstanceState, InstrumentedAttribute, Mapper, Session
from sqlalchemy.orm.attributes import instance_state

from ._frames import AppFrame
from ._internals import attrs_property, switch

__all__ = ["Load", "install", "installed", "uninstall", "watch", "watch_encoders"]


@dataclass(eq=False)
class Load:
    """Something that one query loaded and that can be read, or not."""

    kind: ClassVar[str]
    label: str
    key: str
    statement: Any = field(repr=False)
    frame: AppFrame | None
    within: tuple[str, ...] = ()
    """The labels of what had to be read to get to this one."""
    used: bool = False

    @property
    def size(self) -> int:
        return 1

    @property
    def tells(self) -> bool:
        """Whether it means anything that nobody read it."""
        raise NotImplementedError


_loads: WeakKeyDictionary[InstanceState[Any], dict[str, list[Load]]] = WeakKeyDictionary()
"""What is watched of each object, by the name of the attribute."""

_switched: list[Any] = []
"""The descriptors to switch back, after a ``None`` that says there is something to
take back at all."""


def watch(state: InstanceState[Any], load: Load) -> None:
    """Note who reads what ``load`` brought to this object."""
    if _switch(state, load.key):
        _loads.setdefault(state, {}).setdefault(load.key, []).append(load)
    else:
        load.used = True


def _read(state: InstanceState[Any], key: str) -> None:
    for load in _loads.get(state, {}).get(key, ()):
        load.used = True


def _read_everything(state: InstanceState[Any], *arguments: Any) -> None:
    for loads in _loads.get(state, {}).values():
        for load in loads:
            load.used = True


class _WatchedAttribute(InstrumentedAttribute[Any]):
    """The descriptor of a watched attribute, noting who reads it."""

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
    if not switch(descriptor, _WatchedAttribute):
        return False
    _switched.append(descriptor)
    return True


_attrs: Any = InstanceState.__dict__.get("attrs")


def _watched_attrs(state: InstanceState[Any]) -> Any:
    _read_everything(state)
    return _attrs.__get__(state, type(state))


def _on_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """A delete cascades to what is loaded, and loads what is not."""
    for obj in session.deleted:
        _read_everything(instance_state(obj))


_ENCODERS = ("fastapi.encoders",)
"""Modules that read whatever they are given with ``vars()``."""


def _vars(obj: Any) -> Any:
    state = sqlalchemy_inspect(obj, raiseerr=False)
    if isinstance(state, InstanceState):
        _read_everything(state)
    return vars(obj)


def watch_encoders() -> None:
    """Every time a window opens: one may have been imported since the last."""
    for name in _ENCODERS:
        if _switched and name in sys.modules:
            sys.modules[name].__dict__.setdefault("vars", _vars)


def _hooked_encoders() -> list[dict[str, Any]]:
    modules = [vars(sys.modules[name]) for name in _ENCODERS if name in sys.modules]
    return [module for module in modules if module.get("vars") is _vars]


_LISTENERS: tuple[tuple[Any, str, Any, dict[str, Any]], ...] = (
    (Mapper, "pickle", _read_everything, {"raw": True}),
    (Session, "before_flush", _on_before_flush, {}),
)


def install() -> bool:
    """Get ready to watch. ``False`` where reads could not all be seen."""
    if attrs_property() is None:
        return False
    # Marked first: whatever goes wrong from here on is still taken back.
    _switched.append(None)
    for target, name, listener, options in _LISTENERS:
        event.listen(target, name, listener, **options)
    InstanceState.attrs = property(_watched_attrs)  # type: ignore[assignment,method-assign]
    return True


def uninstall() -> None:
    """Leave SQLAlchemy the way it was found."""
    if not _switched:
        return
    for target, name, listener, _ in _LISTENERS:
        event.remove(target, name, listener)
    InstanceState.attrs = _attrs  # type: ignore[method-assign]
    for module in _hooked_encoders():
        del module["vars"]
    while (descriptor := _switched.pop()) is not None:
        descriptor.__class__ = InstrumentedAttribute
    _loads.clear()


def installed() -> bool:
    return (
        any(event.contains(target, name, listener) for target, name, listener, _ in _LISTENERS)
        or InstanceState.__dict__.get("attrs") is not _attrs
        or bool(_switched)
        or bool(_hooked_encoders())
    )
