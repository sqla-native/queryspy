"""What a loop is for, read from its source.

A repeat of one query with the same values looks the same whether each customer of a
list asks for the settings again, or the code waits for a job to finish. A few keys in
an ``IN`` look the same whether they are the lines of one order or a small batch. The
queries cannot tell. The loop around them can: one that waits decides from the answer
whether to go on, or sleeps between its rounds, and one that splits a list says where it
cuts.

This is only asked about a group that repeats, where the queries leave it open, so a run
without one never reads a source file. Anything that is not recognised, a file that is
not there included, changes nothing about what the queries say.
"""

from __future__ import annotations

import ast
import linecache
from collections import deque
from collections.abc import Iterator
from functools import lru_cache
from itertools import islice
from types import CodeType
from typing import TYPE_CHECKING, Any, NamedTuple

from ._frames import AppFrame
from ._loops import is_in_loop

if TYPE_CHECKING:
    from ._recorder import QueryRecord

__all__ = [
    "goes_in_rounds",
    "goes_over_items",
    "loop_of",
    "splits_a_list",
    "starts_from_each_item",
    "waits_for_an_answer",
]

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_LOOPS = (ast.For, ast.AsyncFor, ast.While, *_COMPREHENSIONS)
_LEAVES = (ast.Break, ast.Return, ast.Raise)
_ORDERED = (ast.Gt, ast.GtE, ast.Lt, ast.LtE)

_ATTEMPTS = frozenset({"range", "count"})
"""What a loop goes over when it has no items, only a number of tries."""

_CUTTERS = frozenset(
    {"batch", "batched", "batches", "chunk", "chunked", "chunks", "grouper", "ichunked", "sliced"}
)
"""What the functions that split a list are called, in ``itertools`` and elsewhere."""


class _Loop(NamedTuple):
    node: Any
    line: int
    """The line in it that is being run."""
    function: ast.AST
    """What it is written in: a function, or the module."""


def _line_of(code: CodeType, offset: int) -> int | None:
    # There is one position for every two bytes, the room after an instruction included.
    return next(islice(code.co_positions(), offset // 2, None))[0]


def _holder(code: CodeType) -> str:
    """The function that ``code`` is written in, seen through comprehensions, which have
    a frame of their own in some versions of Python only."""
    return code.co_qualname.split(".<locals>.<")[0].rpartition(".")[2]


def loop_of(record: QueryRecord) -> AppFrame | None:
    """The innermost loop on the way to the query: the line in it that comes round
    again. Known only for a window that follows a test."""
    path = () if record.step is None else record.step.path
    for code, offset in path:
        if is_in_loop(code, offset):
            line = _line_of(code, offset) or code.co_firstlineno
            return AppFrame(code.co_filename, line, _holder(code))
    return None


def _covers(node: Any, line: int) -> bool:
    return bool(node.lineno <= line <= node.end_lineno)


def _own(node: ast.AST) -> Iterator[Any]:
    """Everything in a function or a loop, from the outside to the inside, without the
    functions written in it. Not recursive: a long expression is a deep tree."""
    waiting = deque(ast.iter_child_nodes(node))
    while waiting:
        child = waiting.popleft()
        if not isinstance(child, _FUNCTIONS):
            yield child
            waiting.extend(ast.iter_child_nodes(child))


def _runs_again(loop: Any, line: int) -> bool:
    """Whether the loop comes back to a line of it. What it goes over is asked for once."""
    if isinstance(loop, ast.For | ast.AsyncFor):
        return _covers(loop, line) and line >= loop.body[0].lineno
    return isinstance(loop, _LOOPS) and _covers(loop, line)


@lru_cache(maxsize=256)
def _loop_at(filename: str, line: int) -> _Loop | None:
    """The innermost loop around a line."""
    try:
        module = ast.parse("".join(linecache.getlines(filename)))
    except (SyntaxError, ValueError, RecursionError):
        return None
    functions = [
        node for node in ast.walk(module) if isinstance(node, _FUNCTIONS) and _covers(node, line)
    ]
    # ``walk`` goes from the outside to the inside, and so does ``_own``.
    function = functions[-1] if functions else module
    loops = [node for node in _own(function) if _runs_again(node, line)]
    return _Loop(loops[-1], line, function) if loops else None


def _loop_around(record: QueryRecord) -> _Loop | None:
    place = loop_of(record) or record.frame
    return None if place is None else _loop_at(place.filename, place.lineno)


# --------------------------------------------------------------------------- waiting


def _called(node: Any) -> str:
    """The name of the function that an expression calls, if it is a call."""
    function = getattr(node, "func", None)
    return str(getattr(function, "attr", getattr(function, "id", "")))


def _names(node: ast.AST) -> set[str]:
    return {
        ast.unparse(part) for part in ast.walk(node) if isinstance(part, ast.Name | ast.Attribute)
    }


def _tests(loop: Any) -> Iterator[ast.expr]:
    """What decides whether the loop goes on."""
    if isinstance(loop, ast.While):
        yield loop.test
    for node in _own(loop):
        if isinstance(node, ast.If) and any(isinstance(part, _LEAVES) for part in _own(node)):
            yield node.test


def _learned(loop: Any, line: int) -> set[str]:
    """What the statement at ``line`` gives a value: the names it assigns, or the
    objects it hands over, as ``session.refresh(job)`` does."""
    found: set[str] = set()
    for node in _own(loop):
        if isinstance(node, ast.Assign | ast.AnnAssign) and _covers(node, line):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update(*map(_names, targets))
        elif isinstance(node, ast.Expr) and _covers(node, line):
            calls = (part for part in ast.walk(node) if isinstance(part, ast.Call))
            found.update(*(_names(argument) for call in calls for argument in call.args))
    return found


def _waits(loop: _Loop) -> bool:
    node = loop.node
    counts = isinstance(node, ast.For) and _called(node.iter) in _ATTEMPTS
    if not counts and not isinstance(node, ast.While):
        return False
    tests = list(_tests(node))
    learned = _learned(node, loop.line)
    return any(_covers(test, loop.line) or learned & _names(test) for test in tests)


def waits_for_an_answer(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query goes on or stops by what it
    answers: it polls for a change, or takes the next one until nothing is left."""
    return all(loop is not None and _waits(loop) for loop in map(_loop_around, group))


def _sleeps(node: Any) -> bool:
    """Whether an expression waits for time to pass. ``sleep(0)`` only lets others run."""
    if not isinstance(node, ast.Call) or _called(node).strip("_") != "sleep":
        return False
    return not any(isinstance(part, ast.Constant) and part.value == 0 for part in node.args)


def goes_in_rounds(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query is one that sleeps and looks again,
    as a worker does. Each round is work of its own, and no query could do two at once."""
    return all(
        loop is not None and isinstance(loop.node, ast.While) and any(map(_sleeps, _own(loop.node)))
        for loop in map(_loop_around, group)
    )


# ------------------------------------------------------------------------- splitting


def _cuts(node: Any, function: ast.AST) -> bool:
    """Whether an expression makes the pieces of a list: ``range()`` with a step, a
    function with a name for it, or a comprehension over one of those."""
    if isinstance(node, _COMPREHENSIONS):
        return any(_cuts(part.iter, function) for part in node.generators)
    if isinstance(node, ast.Name):
        assigned = (part for part in _own(function) if isinstance(part, ast.Assign))
        return any(
            _cuts(part.value, function)
            for part in assigned
            if not isinstance(part.value, ast.Name) and node.id in _names(part.targets[0])
        )
    if not isinstance(node, ast.Call):
        return False
    name = _called(node).strip("_")
    if name == "range":
        return len(node.args) == 3
    # ``enumerate(chunks(...))``, ``tqdm(chunks(...))``
    return name in _CUTTERS or any(_cuts(part, function) for part in node.args)


def _splits(loop: _Loop) -> bool:
    node = loop.node
    if isinstance(node, ast.While):
        return False
    over = [part.iter for part in getattr(node, "generators", (node,))]
    return any(_cuts(part, loop.function) for part in over)


def _variables(node: ast.AST) -> set[str]:
    return {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}


def _over_items(loop: _Loop) -> bool:
    node = loop.node
    if isinstance(node, ast.While) or _splits(loop):
        return False
    parts = getattr(node, "generators", (node,))
    return not any(_called(part.iter) in _ATTEMPTS for part in parts)


def goes_over_items(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query is known, and goes over items."""
    return all(loop is not None and _over_items(loop) for loop in map(_loop_around, group))


def _starts_from_an_item(loop: _Loop) -> bool:
    if not _over_items(loop):
        return False
    node = loop.node
    parts = getattr(node, "generators", (node,))
    items = set[str]().union(*(_variables(part.target) for part in parts))
    return any(
        isinstance(part, ast.Compare)
        and isinstance(part.ops[0], _ORDERED)
        and not items.isdisjoint(_variables(part))
        for part in _own(node)
    )


def starts_from_each_item(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query goes over items and asks for what
    comes after each, or before it: the next few names after every name, say. A page is
    asked for with the end of the one before."""
    return all(loop is not None and _starts_from_an_item(loop) for loop in map(_loop_around, group))


def splits_a_list(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query goes over the pieces of a list."""
    return all(loop is not None and _splits(loop) for loop in map(_loop_around, group))
