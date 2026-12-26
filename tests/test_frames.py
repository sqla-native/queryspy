"""App-frame attribution, including the greenlet fallback that async needs."""

from __future__ import annotations

import sys
from types import FrameType, SimpleNamespace

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from queryspy import record
from queryspy._frames import (
    _function_name,
    _greenlet_frames,
    _is_library_frame,
    _walk,
    capture_app_frame,
)

from .conftest import User


def test_walk_returns_the_calling_frame() -> None:
    found = capture_app_frame()
    assert found is not None
    assert found.filename.endswith("test_frames.py")
    assert found.function == "test_walk_returns_the_calling_frame"


# Python 3.11 runs a list, dict or set comprehension in a frame of its own, named
# "<listcomp>" and so on; 3.12 inlined them into the function that holds them
# (PEP 709). A finding names the holder on every version, because the function is
# part of a baseline entry's identity: a baseline recorded on one version must
# match on the other.


def test_a_list_comprehension_is_attributed_to_its_function() -> None:
    [found] = [capture_app_frame() for _ in range(1)]
    assert found is not None
    assert found.function == "test_a_list_comprehension_is_attributed_to_its_function"


def test_dict_set_and_nested_comprehensions_are_attributed_to_their_function() -> None:
    expected = "test_dict_set_and_nested_comprehensions_are_attributed_to_their_function"
    [by_dict] = {n: capture_app_frame() for n in range(1)}.values()
    by_set = {capture_app_frame() for _ in range(1)}.pop()
    [[nested]] = [[capture_app_frame() for _ in range(1)] for _ in range(1)]
    assert [f.function if f else None for f in (by_dict, by_set, nested)] == [expected] * 3


def test_a_generator_expression_keeps_its_own_name() -> None:
    """Every supported version runs a generator in a frame of its own, so this
    name is already stable and existing baselines carry it."""
    found = next(capture_app_frame() for _ in range(1))
    assert found is not None
    assert found.function == "<genexpr>"


def test_a_lazy_load_in_a_comprehension_is_attributed_to_its_function(session: Session) -> None:
    with record() as spy:
        [list(user.addresses) for user in session.scalars(select(User)).all()]

    frame = spy.findings()[0].frame
    assert frame is not None
    assert frame.function == "test_a_lazy_load_in_a_comprehension_is_attributed_to_its_function"


def test_a_core_loop_in_a_comprehension_is_attributed_to_its_function(engine: Engine) -> None:
    users = User.__table__
    with engine.connect() as conn, record() as spy:
        [conn.execute(select(users).where(users.c.id == n)).all() for n in (1, 2, 3)]

    [finding] = spy.findings()
    assert finding.frame is not None
    assert (
        finding.frame.function
        == test_a_core_loop_in_a_comprehension_is_attributed_to_its_function.__name__
    )


def _stub_frame(name: str, back: object = None) -> FrameType:
    return SimpleNamespace(f_code=SimpleNamespace(co_name=name), f_back=back)  # type: ignore[return-value]


def test_function_name_sees_through_comprehension_frames_on_every_version() -> None:
    """The live tests above only reach the loop on 3.11; this reaches it anywhere."""
    holder = _stub_frame("build_report", _stub_frame("caller"))
    nested = _stub_frame("<setcomp>", _stub_frame("<dictcomp>", _stub_frame("<listcomp>", holder)))
    assert _function_name(nested) == "build_report"
    assert _function_name(holder) == "build_report"
    assert _function_name(_stub_frame("<listcomp>")) == "<listcomp>"


def test_walk_handles_a_missing_frame() -> None:
    assert _walk(None) is None


def test_walk_gives_up_past_the_depth_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("queryspy._frames._MAX_DEPTH", 0)
    assert _walk(sys._getframe()) is None


def test_no_app_frame_anywhere_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing attributable on the stack and no greenlet chain -> no frame.

    The depth cap is the lever rather than the root list, because what sits
    above pytest on the stack depends on how it was invoked: `python -m pytest`
    tops out in `<frozen runpy>` (filtered as a pseudo-file), while the `pytest`
    console script tops out in `bin/pytest`, which is under no sysconfig root
    and so reads as application code. Capping the walk makes the assertion hold
    either way.
    """
    monkeypatch.setattr("queryspy._frames._MAX_DEPTH", 0)
    assert capture_app_frame() is None


@pytest.mark.parametrize("filename", ["<frozen runpy>", "<string>", "<stdin>"])
def test_pseudo_filenames_are_never_app_code(filename: str) -> None:
    """These are not source lines anyone can open, whatever the root list says."""
    assert _is_library_frame(filename, ())


def test_real_paths_outside_the_roots_are_app_code() -> None:
    assert not _is_library_frame("/srv/app/services/users.py", ("/usr/lib/python3.12",))


def test_greenlet_frames_is_empty_on_the_main_greenlet() -> None:
    assert list(_greenlet_frames()) == []


def test_greenlet_frames_without_greenlet_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync-only install has no greenlet; the fallback must degrade quietly."""
    monkeypatch.setitem(sys.modules, "greenlet", None)
    assert list(_greenlet_frames()) == []


def test_a_search_for_greenlets_never_imports_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python looks a missing module up on disk every time it is imported, which
    would happen for every statement of a sync-only install."""
    monkeypatch.delitem(sys.modules, "greenlet", raising=False)
    assert list(_greenlet_frames()) == []
    assert "greenlet" not in sys.modules


@pytest.mark.asyncio
async def test_async_lazy_load_is_attributed_through_the_greenlet(
    async_session: AsyncSession,
) -> None:
    """Without the greenlet hop this finding would carry no source line at all."""
    with record() as spy:
        users = (await async_session.scalars(select(User))).all()
        for user in users:
            await user.awaitable_attrs.addresses

    frame = spy.findings()[0].frame
    assert frame is not None
    assert frame.filename.endswith("test_frames.py")
    assert frame.function == "test_async_lazy_load_is_attributed_through_the_greenlet"
