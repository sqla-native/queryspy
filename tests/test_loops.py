"""Telling from a function's bytecode whether a place in it is inside a loop."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext

import pytest

from queryspy._loops import is_in_loop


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
        _retry,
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


def test_a_place_in_no_loop_at_all() -> None:
    assert not _here()
