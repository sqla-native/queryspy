"""Whether a place in a function is inside a loop, read from its bytecode.

A repeat has a cause: something came back to the same place. When the loop is in
the test, the test asked for the repeat and the application has nothing to fix.
The stack says where every function is, and the bytecode of each says whether
that place runs again.

The line numbers of a loop would not do. Python moves the code of an ``except``
to the end of the function, past the lines that follow the loop, so a range from
the first instruction of a loop to the last would cover those too. What is in a
loop is what can reach the jump back to its start.

A jump back is not always a loop: Python 3.12 also jumps back from an ``except`` to
the lines after the ``try``. It is one when the function cannot get to the jump
without passing what it goes back to.

Exceptions are not followed inside a loop. A place that comes back to the start only
when it raises is a retry, not a loop over items.
"""

from __future__ import annotations

import dis
from collections import defaultdict
from functools import lru_cache
from itertools import chain, pairwise
from types import CodeType

__all__ = ["is_in_loop"]

_JUMPS = frozenset((*dis.hasjrel, *dis.hasjabs))

# What ends an instruction's path: nothing after it runs next.
_LEAVES = ("RETURN_", "RAISE_", "RERAISE", "INTERPRETER_EXIT")
_CONDITIONAL = ("JUMP_IF_",)


def _falls_through(name: str) -> bool:
    if name.startswith("JUMP_"):
        return name.startswith(_CONDITIONAL)
    return name == "RETURN_GENERATOR" or not name.startswith(_LEAVES)


def _is_waiting(name: str) -> bool:
    """The jump an ``await`` makes while it waits, which is no loop."""
    return name.endswith("NO_INTERRUPT")


def _way_back(instructions: list[dis.Instruction]) -> dict[int, list[int]]:
    """For every offset, the offsets of the instructions that can run before it."""
    before: dict[int, list[int]] = defaultdict(list)
    for instruction, following in pairwise(instructions):
        if _falls_through(instruction.opname):
            before[following.offset].append(instruction.offset)
    for instruction in instructions:
        if instruction.opcode in _JUMPS:
            before[instruction.argval].append(instruction.offset)
    return before


def _raised_from(code: CodeType, instructions: list[dis.Instruction]) -> dict[int, list[int]]:
    """For the start of every ``except``, the offsets that can raise into it.

    ``dis`` does not document where it keeps these. Without them no ``except`` can be
    reached, so a jump back from one is no loop."""
    raised: dict[int, list[int]] = defaultdict(list)
    for entry in getattr(dis.Bytecode(code), "exception_entries", ()):
        raised[entry.target].extend(
            instruction.offset
            for instruction in instructions
            if entry.start <= instruction.offset < entry.end
        )
    return raised


def _leading_to(end: int, start: int, *ways: dict[int, list[int]]) -> set[int]:
    """What can run before ``end``, back to ``start`` and no further."""
    found: set[int] = set()
    waiting = [end]
    while waiting:
        offset = waiting.pop()
        if offset not in found:
            found.add(offset)
            if offset != start:
                waiting.extend(chain.from_iterable(way.get(offset, ()) for way in ways))
    return found


def _jumps_back(instruction: dis.Instruction) -> bool:
    return (
        instruction.opcode in _JUMPS
        and instruction.argval <= instruction.offset
        and not _is_waiting(instruction.opname)
    )


@lru_cache(maxsize=1024)
def _repeated(code: CodeType) -> frozenset[int]:
    """Every offset of ``code`` that is inside a loop."""
    instructions = list(dis.get_instructions(code))
    before = _way_back(instructions)
    raised = _raised_from(code, instructions)
    for instruction in instructions:
        # An ``async for`` ends by an exception, and what follows it runs next all the same.
        if instruction.opname == "END_ASYNC_FOR":
            before[instruction.offset].extend(raised[instruction.offset])
    first = instructions[0].offset
    found: set[int] = set()
    for instruction in filter(_jumps_back, instructions):
        start, end = instruction.argval, instruction.offset
        passed = _leading_to(end, start, before, raised)
        if start in passed and first not in passed:
            found |= {start} | _leading_to(end, start, before)
    # A frame that is making a call can point past the instruction, at the room
    # the interpreter keeps after it, so an instruction reaches up to the next.
    ends = [following.offset for following in instructions[1:]]
    return frozenset(
        offset
        for instruction, end in zip(instructions, [*ends, len(code.co_code)], strict=True)
        if instruction.offset in found
        for offset in range(instruction.offset, end)
    )


def is_in_loop(code: CodeType, offset: int) -> bool:
    """Whether the instruction at ``offset`` runs again before ``code`` returns."""
    return offset in _repeated(code)
