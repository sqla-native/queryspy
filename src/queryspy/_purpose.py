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
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from functools import lru_cache
from itertools import islice
from types import CodeType
from typing import TYPE_CHECKING, Any, NamedTuple

from ._frames import AppFrame
from ._loops import is_in_loop, starts_again_after_an_error

if TYPE_CHECKING:
    from ._recorder import QueryRecord

__all__ = [
    "goes_in_rounds",
    "goes_over_items",
    "loop_of",
    "splits_a_list",
    "starts_from_each_item",
    "tries_again",
    "tries_until_it_works",
    "waits_for_an_answer",
]

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_LOOPS = (ast.For, ast.AsyncFor, ast.While, *_COMPREHENSIONS)
_LEAVES = (ast.Break, ast.Return, ast.Raise)
_ORDERED = (ast.Gt, ast.GtE, ast.Lt, ast.LtE)

_ATTEMPTS = frozenset({"range", "count"})
"""What a loop goes over when it has no items, only a number of tries."""

_TAKERS = frozenset({"pop", "popitem", "popleft"})
"""What takes an item out of a collection."""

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


def _has(node: ast.AST, kinds: tuple[type[ast.AST], ...]) -> bool:
    return any(isinstance(part, kinds) for part in _own(node))


def _tests(loop: Any) -> Iterator[ast.expr]:
    """What decides whether the loop goes on."""
    if isinstance(loop, ast.While):
        yield loop.test
    # ``if job.state != "done": continue`` decides it too, in a loop that ends by leaving.
    ways = (*_LEAVES, ast.Continue) if isinstance(loop.body[-1], _LEAVES) else _LEAVES
    for node in _own(loop):
        if isinstance(node, ast.If) and _has(node, ways):
            yield node.test
        elif isinstance(node, ast.Match) and _has(node, _LEAVES):
            yield node.subject


def _filled(target: ast.expr) -> set[str]:
    """The names that an assignment gives a value to. ``self.job = ...`` says nothing about
    the rest of ``self``, and ``names[number] = ...`` nothing about the number."""
    if isinstance(target, ast.Tuple | ast.List):
        return set[str]().union(*map(_filled, target.elts))
    if isinstance(target, ast.Subscript | ast.Starred):
        return _filled(target.value)
    return {ast.unparse(target)}


def _assignments(loop: Any) -> Iterator[tuple[Any, set[str]]]:
    """Each assignment in a loop, with the names it fills."""
    for node in _own(loop):
        if isinstance(node, ast.Assign):
            yield node, set[str]().union(*map(_filled, node.targets))
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
            yield node, _filled(node.target)


def _handed_over(loop: Any, line: int) -> set[str]:
    """What the call at ``line`` is given to fill, as in ``session.refresh(job)``. What it is
    also asked for something is no answer: a session that ``load(session)`` takes, say."""
    given: set[str] = set()
    asked: set[str] = set()
    for node in _own(loop):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            asked |= _names(node.func.value)
        if isinstance(node, ast.Expr) and _covers(node, line):
            calls = (part for part in ast.walk(node) if isinstance(part, ast.Call))
            given.update(*(_names(argument) for call in calls for argument in call.args))
    return given - asked


def _learned(loop: Any, line: int) -> set[str]:
    """What the statement at ``line`` gives a value, and everything that gets its own from
    that: ``jobs`` from ``result`` in ``jobs = result.scalars().all()``."""
    assignments = list(_assignments(loop))
    found = _handed_over(loop, line).union(
        *(names for node, names in assignments if _covers(node, line))
    )
    values = [(_names(node.value), names) for node, names in assignments]
    while more := [names for of, names in values if of & found and not names <= found]:
        found = found.union(*more)
    return found


def _is_attempts(over: Any) -> bool:
    """Whether a loop goes over a number of tries. ``range(len(items))`` goes over items."""
    return _called(over) in _ATTEMPTS and not any(_called(part) == "len" for part in over.args)


def _takes_items(loop: ast.While) -> bool:
    """``while items:`` with an ``items.pop()`` in it goes over them."""
    tested = _names(loop.test)
    return any(
        isinstance(node, ast.Call)
        and _called(node) in _TAKERS
        and ast.unparse(getattr(node.func, "value", node.func)) in tested
        for node in _own(loop)
    )


def _goes_over_pauses(loop: ast.For) -> bool:
    """``for pause in (0.1, 0.5, 2)`` with a ``sleep(pause)`` in it has no items, but a try
    for each pause. A loop over items can sleep too, for as long after each of them."""
    target = _variables(loop.target)
    return any(_sleeps(node) and not target.isdisjoint(_variables(node)) for node in _own(loop))


def _waits(loop: _Loop) -> bool:
    node = loop.node
    if isinstance(node, ast.While):
        if _takes_items(node):
            return False
    elif not isinstance(node, ast.For) or not (_is_attempts(node.iter) or _goes_over_pauses(node)):
        return False
    tests = list(_tests(node))
    learned = _learned(node, loop.line)
    return any(_covers(test, loop.line) or learned & _names(test) for test in tests)


def waits_for_an_answer(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query goes on or stops by what it
    answers: it polls for a change, or takes the next one until nothing is left."""
    return all(loop is not None and _waits(loop) for loop in map(_loop_around, group))


def _is_the_only_loop(loop: _Loop, record: QueryRecord) -> bool:
    path = () if record.step is None else record.step.path
    around = [
        node
        for node in _own(loop.function)
        if isinstance(node, _LOOPS) and _covers(node, loop.line)
    ]
    return len(around) == sum(is_in_loop(code, offset) for code, offset in path) == 1


def _tries_until_it_works(loop: _Loop) -> bool:
    node = loop.node
    if not (isinstance(node, ast.For) and _is_attempts(node.iter) and _waits(loop)):
        return False
    sent = [part for part in _own(node) if isinstance(part, ast.stmt) and _covers(part, loop.line)]
    number = _variables(node.target)
    return all(number.isdisjoint(_variables(innermost)) for innermost in sent[-1:])


def tries_until_it_works(group: list[QueryRecord]) -> bool:
    """Whether one write is tried a number of times, until its answer says that it worked:
    ``UPDATE ... WHERE version = :seen``. Each try can be for another row, but a number that
    is a part of the write counts items, and so does any other loop on the way."""
    return all(
        loop is not None and _tries_until_it_works(loop) and _is_the_only_loop(loop, record)
        for loop, record in ((_loop_around(record), record) for record in group)
    )


def tries_again(group: list[QueryRecord], same: Callable[[list[QueryRecord]], bool]) -> bool:
    """Whether these runs of one query repeat for no other reason than an error: nothing on
    the way to them is in a loop, and something is tried again when it raises.

    Each place has to ask the same again. ``map()`` over items is a loop that the way does
    not show, and there a function that tries again gets another item every time."""
    places: dict[Any, list[QueryRecord]] = defaultdict(list)
    for record in group:
        places[() if record.step is None else record.step.path].append(record)
    return all(
        any(starts_again_after_an_error(code, offset) for code, offset in path)
        and loop_of(runs[0]) is None
        and same(runs)
        for path, runs in places.items()
    )


def _pauses(node: ast.Call) -> bool:
    """``stop.wait(5)`` of an event: the pause of a worker that can be told to stop. Without a
    time it waits for something to happen, and ``asyncio.wait(tasks)`` for work."""
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr != "wait":
        return False
    return ast.unparse(function.value) != "asyncio" and bool(node.args or node.keywords)


def _sleeps(node: Any) -> bool:
    """Whether an expression waits for time to pass. ``sleep(0)`` only lets others run."""
    if not isinstance(node, ast.Call):
        return False
    name = _called(node).strip("_")
    if name == "wait_for":
        # ``asyncio.wait_for(stop.wait(), 5)``. Of anything else it is a limit, not a pause.
        return any(_called(part) == "wait" for part in node.args)
    if name != "sleep":
        return _pauses(node)
    return not any(isinstance(part, ast.Constant) and part.value == 0 for part in node.args)


def goes_in_rounds(group: list[QueryRecord]) -> bool:
    """Whether the loop around these runs of one query is one that sleeps and looks again,
    as a worker does. Each round is work of its own, and no query could do two at once."""
    return all(
        loop is not None and isinstance(loop.node, ast.While) and any(map(_sleeps, _own(loop.node)))
        for loop in map(_loop_around, group)
    )


# ------------------------------------------------------------------------- splitting


def _is_cutter(call: ast.Call) -> bool:
    """``chunks``, and ``iter_chunks(ids, 50)`` or ``in_batches(ids)`` too. ``load_batch`` is
    one piece."""
    name = _called(call).strip("_").lower()
    several = _CUTTERS - {"batch", "chunk"}
    return name in _CUTTERS or bool(call.args and not several.isdisjoint(name.split("_")))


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
    if _called(node) == "range":
        return len(node.args) == 3
    # ``enumerate(chunks(...))``, ``tqdm(chunks(...))``
    return _is_cutter(node) or any(_cuts(part, function) for part in node.args)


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
    return not any(_is_attempts(part.iter) for part in parts)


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
