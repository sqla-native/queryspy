"""Telling from a function's bytecode whether a place in it is inside a loop."""

from __future__ import annotations

import dis
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext, suppress

import pytest

from queryspy._loops import is_in_loop, starts_again_after_an_error


def _here() -> bool:
    """Whether the line that calls this is in a loop."""
    frame = sys._getframe(1)
    return is_in_loop(frame.f_code, frame.f_lasti)


def _for() -> tuple[list[bool], list[bool]]:
    outside = [_here()]
    for _ in range(2):
        inside = [_here()]
    outside.append(_here())
    return inside, outside


def _while() -> tuple[list[bool], list[bool]]:
    inside: list[bool] = []
    while len(inside) < 2:
        inside.append(_here())
    return inside, [_here()]


def _while_true() -> tuple[list[bool], list[bool]]:
    inside: list[bool] = []
    while True:
        inside.append(_here())
        if len(inside) == 2:
            break
    return inside, [_here()]


def _continue_in_an_except() -> tuple[list[bool], list[bool]]:
    inside = []
    for value in ("1", "x"):
        try:
            int(value)
        except ValueError:
            inside.append(_here())
            continue
        inside.append(_here())
    return inside, [_here()]


def _with_in_a_loop() -> tuple[list[bool], list[bool]]:
    inside = []
    for _ in range(2):
        with nullcontext():
            inside.append(_here())
    with nullcontext():
        outside = [_here()]
    return inside, outside


def _nested() -> tuple[list[bool], list[bool]]:
    inside = []
    for _ in range(2):
        inside.append(_here())
        for _ in range(2):
            inside.append(_here())
        inside.append(_here())
    return inside, [_here()]


def _condition_in_a_loop() -> tuple[list[bool], list[bool]]:
    inside = []
    for value in range(4):
        if (value and value % 2) or _here() is None:
            inside.append(_here())
    return inside, [_here()]


def _comprehensions() -> tuple[list[bool], list[bool]]:
    inside = [_here() for _ in range(2)]
    inside += {n: _here() for n in range(2)}.values()
    inside += {_here() for _ in range(2)}
    inside += (_here() for _ in range(2))
    return inside, [_here()]


def _the_iterable() -> tuple[list[bool], list[bool]]:
    """It is read once, before the loop starts."""
    outside: list[bool] = []

    def rows() -> list[int]:
        frame = sys._getframe(1)
        outside.append(is_in_loop(frame.f_code, frame.f_lasti))
        return [1, 2]

    inside = []
    for _ in rows():
        inside.append(_here())
    return inside, outside


def _the_next_item() -> tuple[list[bool], list[bool]]:
    """A generator runs from the ``for`` line itself, once per item."""
    inside: list[bool] = []

    def rows() -> Iterator[int]:
        frame = sys._getframe(1)
        inside.append(is_in_loop(frame.f_code, frame.f_lasti))
        yield 1

    for _ in rows():
        pass
    return inside, [_here()]


def _the_next_item_after_an_except() -> tuple[list[bool], list[bool]]:
    """The items come one after the other, also when only an ``except`` goes on to the next."""
    inside: list[bool] = []

    def rows() -> Iterator[str]:
        frame = sys._getframe(1)
        for value in ("x", "1"):
            inside.append(is_in_loop(frame.f_code, frame.f_lasti))
            yield value

    def first_number() -> int:
        for value in rows():
            try:
                return int(value)
            except ValueError:
                continue
        return 0

    first_number()
    return inside, [_here()]


def _retry() -> tuple[list[bool], list[bool]]:
    """What comes back only after an exception is one piece of work, tried again."""

    def attempt() -> bool:
        frame = sys._getframe(1)
        tries.append(is_in_loop(frame.f_code, frame.f_lasti))
        if len(tries) < 2:
            raise ValueError
        return True

    def run() -> bool:
        while True:
            try:
                return attempt()
            except ValueError:
                continue

    tries: list[bool] = []
    run()
    return [True], tries


def _after_an_except() -> tuple[list[bool], list[bool]]:
    """Python 3.12 puts the code of an ``except`` last and jumps back from it."""
    outside = []
    try:
        int("x")
    except ValueError:
        outside.append(_here())
    outside.append(_here())
    return [True], outside


def _after_an_except_with_a_with() -> tuple[list[bool], list[bool]]:
    """Later versions of Python jump back from this one."""
    outside = []
    try:
        int("x")
    except ValueError:
        with nullcontext():
            outside.append(_here())
    outside.append(_here())
    return [True], outside


def _after_a_with_that_swallows() -> tuple[list[bool], list[bool]]:
    outside = []
    with suppress(ValueError):
        outside.append(_here())
        int("x")
    outside.append(_here())
    return [True], outside


def _an_except_and_the_rest_of_the_loop() -> tuple[list[bool], list[bool]]:
    inside = []
    for value in ("1", "x"):
        try:
            int(value)
        except ValueError:
            inside.append(_here())
        inside.append(_here())
    return inside, [_here()]


def _a_loop_in_an_except() -> tuple[list[bool], list[bool]]:
    try:
        int("x")
    except ValueError:
        outside = [_here()]
        inside = [_here() for _ in range(2)]
        for _ in range(2):
            inside.append(_here())
    return inside, [*outside, _here()]


def _an_except_in_a_retry() -> tuple[list[bool], list[bool]]:
    """What follows the inner ``except`` can raise, and only then is it all done again."""
    outside = []
    while True:
        try:
            try:
                int("x")
            except ValueError:
                outside.append(_here())
            outside.append(_here())
            if len(outside) < 4:
                raise KeyError
            return [True], outside
        except KeyError:
            continue


@pytest.mark.parametrize(
    "function",
    [
        _for,
        _while,
        _while_true,
        _continue_in_an_except,
        _with_in_a_loop,
        _nested,
        _condition_in_a_loop,
        _comprehensions,
        _the_iterable,
        _the_next_item,
        _the_next_item_after_an_except,
        _retry,
        _after_an_except,
        _after_an_except_with_a_with,
        _after_a_with_that_swallows,
        _an_except_and_the_rest_of_the_loop,
        _a_loop_in_an_except,
        _an_except_in_a_retry,
    ],
)
def test_a_place_is_in_a_loop_only_when_it_runs_again(function: object) -> None:
    inside, outside = function()  # type: ignore[operator]
    assert set(inside) == {True}
    assert set(outside) == {False}


async def _rows() -> AsyncIterator[int]:
    yield 1
    yield 2


@pytest.mark.asyncio
async def test_waiting_is_not_a_loop() -> None:
    """``await`` jumps back to itself until its answer comes."""
    frame = sys._getframe()
    seen: list[bool] = []

    async def look() -> None:
        seen.append(is_in_loop(frame.f_code, frame.f_lasti))

    await look()
    for _ in range(1):
        await look()
    await look()
    async for _ in _rows():
        await look()
    async with nullcontext():
        await look()
    assert seen == [False, True, False, True, True, False]


@pytest.mark.asyncio
async def test_what_is_next_to_an_async_for_in_a_loop() -> None:
    """An ``async for`` ends by an exception, and the loop around it goes on all the same."""
    inside, outside = [], [_here()]
    for _ in range(2):
        inside.append(_here())
        async for _ in _rows():
            inside.append(_here())
        inside.append(_here())
    outside.append(_here())
    async for _ in _rows():
        inside.append(_here())
    outside.append(_here())
    assert set(inside) == {True}
    assert set(outside) == {False}


@pytest.mark.asyncio
async def test_an_except_in_a_retry_of_a_coroutine() -> None:
    outside: list[bool] = []
    while len(outside) < 4:
        try:
            try:
                int("x")
            except ValueError:
                outside.append(_here())
            outside.append(_here())
            raise KeyError
        except KeyError:
            continue
    assert outside == [False] * 4


def _tried() -> bool:
    """Whether the line that calls this runs again if something is raised, and only then."""
    frame = sys._getframe(1)
    return starts_again_after_an_error(frame.f_code, frame.f_lasti)


def test_what_is_tried_again_after_an_error() -> None:
    tried = []
    for _attempt in range(5):
        try:
            tried.append(_tried())
            if len(tried) == 2:
                tried.append(_tried())
                break
            raise ValueError
        except ValueError:
            continue
    assert tried == [True] * 3


def test_what_is_tried_once_or_for_each_item() -> None:
    tried = [_tried()]
    for value in ("1", "x"):
        try:
            tried.append(_tried())
            int(value)
        except ValueError:
            continue
        tried.append(_tried())
    try:
        tried.append(_tried())
        int("x")
    except ValueError:
        tried.append(_tried())
    tried.append(_tried())
    assert tried == [False] * len(tried)


def test_without_what_python_does_not_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is called a loop for want of knowing where an exception goes."""

    def places(source: str) -> list[bool]:
        code = compile(source, "x.py", "exec")
        calls = [i for i in dis.get_instructions(code) if i.opname.startswith("CALL")]
        return [is_in_loop(code, i.offset) for i in calls]

    class Bytecode:
        def __init__(self, code: object) -> None:
            """Without ``exception_entries``."""

    monkeypatch.setattr(dis, "Bytecode", Bytecode)
    assert set(places("try: a()\nexcept E:\n    with b: c()\nd()")) == {False}
    assert True in places("for a in b: c()")


def test_a_place_in_no_loop_at_all() -> None:
    assert not _here()
