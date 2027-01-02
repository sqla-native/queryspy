"""Statement recording.

Two layers, deliberately kept apart (constitution rule 6):

* ``do_orm_execute`` gives ORM-level records with lazy-load attribution. This is
  where N+1 lives.
* ``before_execute`` gives the reads the application sends straight to a
  ``Connection`` - Core statements and ``text()`` - which never touch a
  ``Session`` and so never reach the ORM hook. Only statements the
  application's own code passed to ``Connection.execute`` are kept (see
  ``direct_caller``): a statement the ORM or a dialect issued is either already
  recorded or not the user's.
* ``before_cursor_execute`` / ``after_cursor_execute`` give the ground-truth
  statement count and the time actually spent in the driver, including flushes
  that never reach the ORM execute hook at all.

They are never correlated: a single ORM execute can produce several cursor
executions (``selectinload`` batching), and stitching the two together is
exactly the fragility that killed ``nplusone``. That is why timing is reported
per *window* and never per *finding* - the correlation needed to attribute
milliseconds to a finding is the thing we refuse to do.

Listeners are registered on the ``Session`` and ``Engine`` *classes*, not on
instances. ``AsyncSession`` wraps a sync ``Session``, so class-level listeners
cover async for free.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from sqlalchemy import Connection, Engine, TextClause, event, inspect
from sqlalchemy.orm import FromStatement, ORMExecuteState, Session

from . import _clients, _loads, _writes
from ._blocking import blocked_function
from ._cartesian import joined_side_by_side
from ._detect import (
    DEFAULT_THRESHOLD,
    Finding,
    detect,
    detect_calls,
    detect_cartesian,
    detect_events,
    detect_unused,
    detect_writes,
    ignores_of_use,
)
from ._excuses import Excused
from ._frames import AppFrame, application_codes, calling_frame, capture_app_frame, direct_caller
from ._indexes import unindexed_filter
from ._internals import UNKNOWN, refreshed_by, refreshed_object
from ._kinds import (
    BLOCKING_QUERY,
    CALL_IN_TRANSACTION,
    CARTESIAN_LOAD,
    MISSING_INDEX,
    N_PLUS_ONE_KINDS,
    SUITE_KINDS,
    WRITE_LOOP,
)
from ._reads import Load
from ._shapes import snapshot_line
from ._sql import READ, render, write_after_ctes
from ._transactions import OpenTransactions
from ._windows import Ignore, close_window, ignores, nobody, open_window, windows

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ._steps import Step, TestSteps

__all__ = [
    "CallRecord",
    "CartesianRecord",
    "EventRecord",
    "ExecutedStatement",
    "QueryRecord",
    "Recorder",
    "SlowStatement",
]

_START_KEY = "_queryspy_started"


@dataclass(frozen=True)
class SlowStatement:
    """The slowest single statement in a window."""

    sql: str
    duration_ms: float


@dataclass(frozen=True)
class ExecutedStatement:
    """One statement that reached the driver, kept so a budget failure can say
    which statements it counted."""

    sql: str
    frame: AppFrame | None
    """Where in the application's code it came from, when stacks are captured."""
    ignored: bool = False
    """Executed inside a ``queryspy.ignore()`` block."""
    flush: int | None = field(default=None, repr=False, compare=False)
    """Which flush wrote this, if one did. It decides how many statements its rows take,
    which depends on the database, and not on the application."""


@dataclass(frozen=True)
class QueryRecord:
    """One ORM-level statement execution."""

    statement: Any = field(repr=False)
    """The SQLAlchemy statement object, kept rather than rendered.

    Rendering costs a full compile, measured at roughly half of all recording
    overhead, and most records never need it: the lazy-load and column-load
    detectors key on the relationship path and the mapper. Only unclaimed
    records and the handful that become findings pay for it. See ``sql``.
    """

    is_lazy_load: bool
    """True only when ``ORMExecuteState.lazy_loaded_from`` was set.

    Constitution rule 7: this - never ``is_relationship_load`` - is the lazy-load
    discriminator. ``selectinload`` and ``subqueryload`` both report
    ``is_relationship_load=True`` while leaving ``lazy_loaded_from`` unset.
    """

    is_column_load: bool
    """A per-instance column round trip: a deferred column, or an attribute
    refreshed after expiry. ``lazy_loaded_from`` is never set for these."""

    entity: str | None
    """The mapped class this statement loads, when known."""

    path: str | None
    """The relationship path for a lazy load, e.g. ``User.addresses``."""

    uselist: bool | None
    """Whether the lazily-loaded relationship is a collection. Drives whether the
    suggested fix is ``selectinload`` or ``joinedload``."""

    frame: AppFrame | None

    ignores: tuple[Ignore, ...] = field(default=(), repr=False)
    """The ``queryspy.ignore()`` blocks this ran in.

    Still counted - a query that ran, ran - but not reported as a kind they name."""

    step: Step | None = None
    """Where the test function, and every function it called on the way here, was
    when this ran, for a window that follows a test. Records of two different
    places are never repeats of each other."""

    is_eager_load: bool = False
    """SQLAlchemy's own loader ran this: a ``selectinload`` or ``subqueryload``
    batch, or a mapped eager relationship reloaded by ``refresh()``. How often
    it runs is the ORM's batching, so it is never a repeat to report."""

    parameters: Any = field(default=None, repr=False)
    """The values passed next to the statement, if any. Compared by
    ``batched_as`` to tell paging from a loop, and never reported."""

    parent: Any = field(default=None, repr=False)
    """Which object a lazy load or a column load is for, by its identity in the database."""

    savepoint: tuple[int, Any] | None = None
    """Which savepoint a write ran in, if it ran in one."""

    sent_by_flush: dict[str, int] | None = field(default=None, repr=False, compare=False)
    """How often the flush that wrote this sent each statement, if one did."""

    @property
    def ignored(self) -> bool:
        return bool(self.ignores)

    @cached_property
    def sql(self) -> str:
        """The statement as a template, compiled on first use and then cached.

        Bind parameters stay as named placeholders, so the same query shape with
        different values compares equal - and no parameter *values* are ever in
        it.
        """
        return render(self.statement)


@dataclass(frozen=True)
class CallRecord:
    """One call to the outside world made while a transaction was open."""

    label: str
    """The HTTP method and host. Never the path or the query string, which can
    hold a token or a customer's id."""
    sql: str
    """The transaction's latest statement."""
    frame: AppFrame | None


@dataclass(frozen=True)
class CartesianRecord:
    """One query that joined two collections side by side."""

    label: str
    """The collections, as ``Customer.notes + Customer.orders``."""
    sql: str
    frame: AppFrame | None


@dataclass(frozen=True)
class EventRecord:
    """One thing that is a problem the first time it happens."""

    kind: str
    label: str
    sql: str
    frame: AppFrame | None


@dataclass
class Recorder:
    """Collects statements for one recording window."""

    capture_stacks: bool = True
    session_filter: Session | None = None
    keep_statements: bool = False
    """Keep every statement that reaches the driver in ``statements``, so a
    count failure can list them. Off by default: it costs a stack walk per
    statement on top of the count."""
    orm_only: bool = False
    """Record only what the ORM runs as a ``SELECT``, as before 0.7: no
    statements sent straight to a ``Connection``, no ``text()``."""
    steps: TestSteps | None = None
    """Follows the test function this window covers, so a repeat is counted
    within one step of it. ``None`` counts over the whole window."""
    kinds: frozenset[str] = frozenset()
    """What to look for besides an N+1, which is always recorded."""
    orm_records: list[QueryRecord] = field(default_factory=list)
    core_records: list[QueryRecord] = field(default_factory=list)
    """Reads the application sent straight to a ``Connection``: Core
    statements and ``text()`` that never passed through a ``Session``."""
    call_records: list[CallRecord] = field(default_factory=list)
    write_records: list[QueryRecord] = field(default_factory=list)
    cartesian_records: list[CartesianRecord] = field(default_factory=list)
    event_records: list[EventRecord] = field(default_factory=list)
    loads: list[Load] = field(default_factory=list)
    test_loops: bool = False
    """Also report a repeat whose loop is in the test. Needs ``steps``."""
    entered: dict[Ignore, None] = field(default_factory=dict, repr=False)
    """Every ``ignore()`` that was entered, in order."""
    of_use: set[Ignore] = field(default_factory=set, repr=False)
    """The ones that hid something that would have been reported at once."""
    transactions: OpenTransactions = field(default_factory=OpenTransactions, repr=False)
    statements: list[ExecutedStatement] = field(default_factory=list)
    cursor_count: int = 0
    db_duration_ms: float = 0.0
    slowest: SlowStatement | None = None

    @property
    def query_count(self) -> int:
        """Total statements that reached the database driver.

        This is the ground truth - it includes flush INSERTs and any Core-level
        statement, neither of which reaches the ORM execute hook.
        """
        return self.cursor_count

    def findings(self, *, threshold: int = DEFAULT_THRESHOLD) -> list[Finding]:
        """Every problem visible in what has been recorded so far, worst first."""
        return self.findings_and(None, threshold=threshold)

    def findings_and(self, excused: list[Excused] | None, *, threshold: int) -> list[Finding]:
        """The same, with what a rule left out for how it looks added to ``excused``."""
        by_step = self.steps is not None
        reads = [*self.orm_records, *self.core_records]
        return [
            *detect(
                reads,
                threshold=threshold,
                by_step=by_step,
                asked_for=self._asked_for_in_a_loop,
                excused=excused,
            ),
            *detect_writes(
                self.write_records,
                threshold=threshold,
                by_step=by_step,
                asked_for=self._written_by_the_test,
                excused=excused,
            ),
            *detect_cartesian(self.cartesian_records),
            *detect_events(self.event_records),
            *detect_unused(self.loads),
            *detect_calls(self.call_records),
        ]

    def snapshot(self) -> list[str]:
        """Which statements ran, in order, for a test to compare::

            assert spy.snapshot() == [
                "SELECT ... FROM user WHERE user.team_id = ?",
                "SELECT ... FROM address WHERE address.user_id IN (?)",
            ]

        One line for each statement that ``query_count`` counts, without values and
        without the selected columns, so that a line is the same on every database that
        gets the same query. Needs ``keep_statements``.
        """
        if self.cursor_count != len(self.statements):
            raise ValueError("snapshot() needs record(keep_statements=True)")
        return [snapshot_line(statement.sql) for statement in self.statements]

    def judged_ignores(self, *, threshold: int = DEFAULT_THRESHOLD) -> dict[Ignore, bool]:
        """Whether each ``ignore()`` that was entered hid something. One that names a
        kind this window does not look for is not here: nothing can be said about it."""
        if not self.entered:
            return {}
        looked_for = self.kinds.union(N_PLUS_ONE_KINDS)
        by_step = self.steps is not None
        of_use = self.of_use | ignores_of_use(
            [*self.orm_records, *self.core_records],
            self.write_records,
            threshold=threshold,
            by_step=by_step,
            asked_for=self._asked_for_in_a_loop,
            written_for=self._written_by_the_test,
        )
        return {
            block: block in of_use
            for block in self.entered
            if block.is_for_everything or block.kinds <= looked_for
        }

    def _asked_for_in_a_loop(self, step: Step | None) -> bool:
        steps = self.steps
        return steps is not None and not self.test_loops and steps.is_asked_for_in_a_loop(step)

    def _written_by_the_test(self, step: Step | None) -> bool:
        steps = self.steps
        return steps is not None and not self.test_loops and steps.is_written_by_the_test(step)

    def _wants(self, kind: str) -> bool:
        """Whether to record a kind that is known without its session, and that a
        recorder narrowed to one session therefore cannot claim."""
        return kind in self.kinds and self.session_filter is None

    def _observe(self, statement: str, elapsed_ms: float) -> None:
        self.db_duration_ms += elapsed_ms
        if self.slowest is None or elapsed_ms > self.slowest.duration_ms:
            self.slowest = SlowStatement(sql=" ".join(statement.split()), duration_ms=elapsed_ms)

    def _call(self, label: str, frame: AppFrame) -> None:
        sql = self.transactions.last_statement(
            step=_current_step([self]), session=self.session_filter
        )
        if sql is not None and not _is_ignored(CALL_IN_TRANSACTION, [self]):
            self.call_records.append(
                CallRecord(label=label, sql=sql, frame=frame if self.capture_stacks else None)
            )

    def _accepts(self, session: Session) -> bool:
        return self.session_filter is None or self.session_filter is session


def _resolve_session(session: Session | AsyncSession | None) -> Session | None:
    """An ``AsyncSession`` wraps a sync ``Session``; events fire on the latter."""
    if session is None:
        return None
    sync_session = getattr(session, "sync_session", None)
    if sync_session is not None:
        return sync_session  # type: ignore[no-any-return]
    return session  # type: ignore[return-value]


# Listener *registration* is genuinely global, so it is refcounted separately
# from the per-context recorder set. The lock covers threaded use, where two
# threads may open their first window at the same moment.
_registration_lock = threading.Lock()
_registration_depth = 0
_calls_depth = 0
"""Windows that watch outside calls: those hooks exist only while one is open."""
_loads_depth = 0
"""Windows that look for what is loaded for nothing, likewise."""


def _describe_entity(state: ORMExecuteState) -> str | None:
    mapper = state.bind_mapper
    if mapper is None:
        return None
    return str(mapper.class_.__name__)


def _describe_path(state: ORMExecuteState) -> tuple[str | None, bool | None]:
    """Render ``loader_strategy_path`` as ``User.addresses`` plus its cardinality."""
    path = state.loader_strategy_path
    if path is None:
        return None, None
    elements = getattr(path, "path", ())
    parts: list[str] = []
    uselist: bool | None = None
    for element in elements:
        mapped_class = getattr(element, "class_", None)
        if mapped_class is not None:
            parts.append(mapped_class.__name__)
            continue
        # Anything that is not a mapper is a mapped property; fall back to its
        # repr rather than branching on a key that real paths always carry.
        parts.append(str(getattr(element, "key", element)))
        uselist = getattr(element, "uselist", uselist)
    return (".".join(parts) if parts else None), uselist


def _reads(sql: str) -> bool:
    """Whether SQL that was written by hand reads. Its keywords are the only signal there is:
    SQLAlchemy does not parse it, so ``is_select`` is False for it."""
    return READ.match(sql) is not None and write_after_ctes(sql) is None


def _is_text_read(statement: Any) -> bool:
    if isinstance(statement, FromStatement):
        statement = statement.element
    return isinstance(statement, TextClause) and _reads(statement.text)


def _is_read(statement: Any) -> bool:
    return bool(getattr(statement, "is_select", False)) or _is_text_read(statement)


def _current_step(listeners: list[Recorder]) -> int | None:
    """The step for a record these recorders share. Every recorder that follows a
    test follows the same one, so the first to ask answers for all."""
    return next((rec.steps.current() for rec in listeners if rec.steps is not None), None)


def _current_position(listeners: list[Recorder]) -> Step | None:
    """The step for a record, and the calls that led from it to the statement."""
    return next((rec.steps.position() for rec in listeners if rec.steps is not None), None)


_just_written: WeakSet[Any] = WeakSet()
"""The state of every object a flush wrote on its own, until it is read back."""


def _on_flush(session: Session, flush_context: Any) -> None:
    """Remember what a flush wrote, for ``_reads_back_a_write``.

    Only an object that was the one of its class: a flush of many rows and then
    a refresh of each is a round trip per row that one query could replace.
    """
    changed = (obj for obj in session.dirty if session.is_modified(obj))
    written = [*session.new, *changed]
    classes = Counter(type(obj) for obj in written)
    _just_written.update(inspect(obj) for obj in written if classes[type(obj)] == 1)


def _reads_back_a_write(reloaded: Any) -> bool:
    """Whether this reload reads what the flush before it wrote.

    A repository that saves an object and refreshes it, to see the server's
    defaults, asks for that once per save. It is part of the write, and there is
    nothing to batch it with. A second reload of the same write is not."""
    if reloaded not in _just_written:
        return False
    _just_written.discard(reloaded)
    return True


def _is_refreshing(state: ORMExecuteState) -> bool:
    """Whether a mapped eager relationship is being reloaded by ``refresh()``, or
    along with an expired object.

    SQLAlchemy loads it for that one object the way it does a lazy load,
    ``lazy_loaded_from`` included, and no loader option would change that. The
    execution it is part of says which object it refreshes.
    """
    refreshed = refreshed_by(state)
    return refreshed is UNKNOWN or (refreshed is not None and refreshed is state.lazy_loaded_from)


_FILLED = (list, dict, set)
"""What a loop can empty and fill again for each of its queries."""


def _copied(value: Any) -> Any:
    return value.copy() if type(value) in _FILLED else value


def _as_it_is(statement: Any, parameters: Any) -> Any:
    """The values as they are now, those that a text was bound to before included."""
    given: dict[str, Any] = {}
    if isinstance(statement, TextClause):
        for bind in statement.get_children():
            if type(value := getattr(bind, "value", None)) in _FILLED:
                given[getattr(bind, "key", "")] = _copied(value)
    if type(parameters) is dict:
        return given | {name: _copied(value) for name, value in parameters.items()}
    return parameters or given


def _plain_record(
    statement: Any, frame: AppFrame | None, step: Step | None, parameters: Any = None
) -> QueryRecord:
    """A record with nothing ORM-specific to say: Core, or ``text()``."""
    return QueryRecord(
        statement=statement,
        is_lazy_load=False,
        is_column_load=False,
        entity=None,
        path=None,
        uselist=None,
        frame=frame,
        ignores=ignores(),
        step=step,
        parameters=_as_it_is(statement, parameters),
    )


def _orm_record(
    state: ORMExecuteState, reloaded: Any, frame: AppFrame | None, step: Step | None
) -> QueryRecord | None:
    if reloaded is None and not state.is_select:
        # ``text()`` run through a Session. Its load options do not exist, and
        # reading ``lazy_loaded_from`` would raise inside the user's execute.
        return _plain_record(state.statement, frame, step, state.parameters)
    path, uselist = _describe_path(state)
    is_lazy_load = (
        reloaded is None and state.lazy_loaded_from is not None and not _is_refreshing(state)
    )
    if reloaded is not None and _writes.is_loaded_for_its_own_load(reloaded):
        return None
    if _reads_back_a_write(reloaded):
        return None
    return QueryRecord(
        statement=state.statement,
        is_lazy_load=is_lazy_load,
        is_column_load=reloaded is not None,
        entity=_describe_entity(state),
        path=path,
        uselist=uselist,
        frame=frame,
        ignores=ignores(),
        step=step,
        is_eager_load=bool(state.is_relationship_load) and not is_lazy_load,
        parameters=_as_it_is(state.statement, state.parameters),
        parent=getattr(state.lazy_loaded_from if is_lazy_load else reloaded, "identity_key", None),
    )


_bulk_write: ContextVar[bool] = ContextVar("queryspy_bulk_write", default=False)
"""Whether the ORM took an ``update()`` or ``delete()`` it has not sent yet."""


def _is_part_of_a_bulk_write(state: ORMExecuteState) -> bool:
    """Whether this is the ``SELECT`` that finds the objects a bulk ``update()``
    or ``delete()`` will touch. The application asked for the write only, and
    where the database has ``RETURNING`` the ``SELECT`` is not even sent."""
    preparing = _bulk_write.get()
    _bulk_write.set(bool(state.is_update or state.is_delete))
    return preparing and bool(state.is_select)


def _on_orm_execute(state: ORMExecuteState) -> None:
    if _is_part_of_a_bulk_write(state):
        return
    active = windows()
    if not active:
        return
    reloaded = refreshed_object(state)
    if reloaded is UNKNOWN:
        if state.is_column_load:
            return
        reloaded = None
    is_select = bool(state.is_select) or reloaded is not None
    if not is_select and not _is_text_read(state.statement):
        return
    listeners = [
        rec for rec in active if rec._accepts(state.session) and (is_select or not rec.orm_only)
    ]
    if not listeners:
        return
    frame = capture_app_frame() if any(rec.capture_stacks for rec in listeners) else None
    record = _orm_record(state, reloaded, frame, _current_position(listeners))
    if record is not None:
        _writes.loading_from_now(reloaded)
        for recorder in listeners:
            recorder.orm_records.append(record)


def _on_core_execute(
    conn: Any,
    clauseelement: Any,
    multiparams: Any,
    params: Any,
    execution_options: Any,
) -> None:
    _bulk_write.set(False)
    _writes.loading_from_now(None)
    if _is_read(clauseelement):
        _on_direct_read(clauseelement, params)
    else:
        _on_write(conn, clauseelement, params, many=bool(multiparams))


def _on_direct_read(statement: Any, parameters: Any) -> None:
    """Record a read sent to a ``Connection``, if the application sent it."""
    # A recorder narrowed to one session wants that session's statements, and
    # a statement sent straight to a Connection belongs to no session.
    listeners = [rec for rec in windows() if rec.session_filter is None and not rec.orm_only]
    if not listeners:
        return
    direct, frame = direct_caller()
    if not direct:
        return
    wants_stacks = any(recorder.capture_stacks for recorder in listeners)
    record = _plain_record(
        statement, frame if wants_stacks else None, _current_position(listeners), parameters
    )
    for recorder in listeners:
        recorder.core_records.append(record)


def _on_write(conn: Connection, statement: Any, parameters: Any, *, many: bool) -> None:
    """Record a write of one row, whether a flush, the session or a connection
    sent it: whichever it was, the loop to fix is in the application."""
    listeners = [rec for rec in windows() if rec._wants(WRITE_LOOP)]
    if not listeners or not _writes.is_single_write(statement, many):
        return
    if _writes.is_repeated_in_flush(render(statement)):
        return
    frame = capture_app_frame()
    if frame is None:
        return
    record = replace(
        _plain_record(
            statement,
            frame if any(rec.capture_stacks for rec in listeners) else None,
            _current_position(listeners),
            parameters,
        ),
        savepoint=_writes.open_savepoint(conn),
        sent_by_flush=_writes.sent_by_flush(),
    )
    for recorder in listeners:
        recorder.write_records.append(record)


def _on_unindexed_filter(conn: Connection, compiled: Any, statement: str) -> None:
    """Record a lookup by columns that no index starts with."""
    listeners = [rec for rec in windows() if rec._wants(MISSING_INDEX)]
    if not listeners or _asked_by_the_test(listeners):
        return
    # Finding out may query the database, which is not for the recorders to see.
    with nobody():
        label = unindexed_filter(conn, compiled)
    if label is not None and not _is_ignored(MISSING_INDEX, listeners):
        _add_event(listeners, MISSING_INDEX, label, statement)


def _is_ignored(kind: str, listeners: list[Recorder]) -> bool:
    """Whether an ``ignore()`` keeps this from being reported. It is asked last, about
    something that would be, so that the ``ignore()`` is known to be of use."""
    blocks = [block for block in ignores() if kind in block.kinds]
    for recorder in listeners:
        recorder.of_use.update(blocks)
    return bool(blocks)


def _steps_of(listeners: list[Recorder]) -> TestSteps | None:
    """The test being followed, if any of the windows follows one."""
    return next((rec.steps for rec in listeners if rec.steps is not None), None)


def _asked_by_the_test(listeners: list[Recorder]) -> bool:
    """Whether no code of the application sent the statement being executed: a
    check the test makes, or a library at work on its own."""
    steps = _steps_of(listeners)
    codes = application_codes()
    return not codes or (steps is not None and steps.is_test_code(codes[0]))


def _on_compiled(compiled: Any, statement: str) -> None:
    """Record a query that joins two collections side by side."""
    listeners = [rec for rec in windows() if rec._wants(CARTESIAN_LOAD)]
    if not listeners:
        return
    label = joined_side_by_side(compiled)
    if label is None or _is_ignored(CARTESIAN_LOAD, listeners):
        return
    frame = capture_app_frame() if any(rec.capture_stacks for rec in listeners) else None
    record = CartesianRecord(label=label, sql=" ".join(statement.split()), frame=frame)
    for recorder in listeners:
        recorder.cartesian_records.append(record)


def _on_blocking_query(conn: Connection, statement: str) -> None:
    """Record a query that stops the event loop until the database answers."""
    listeners = [rec for rec in windows() if rec._wants(BLOCKING_QUERY)]
    if not listeners or conn.dialect.is_async:
        return
    steps = _steps_of(listeners)
    function = blocked_function(None if steps is None else steps.is_test_code)
    if function is None or _is_ignored(BLOCKING_QUERY, listeners):
        return
    _add_event(listeners, BLOCKING_QUERY, function, statement)


def _add_event(listeners: list[Recorder], kind: str, label: str, statement: str) -> None:
    frame = capture_app_frame() if any(rec.capture_stacks for rec in listeners) else None
    record = EventRecord(kind=kind, label=label, sql=" ".join(statement.split()), frame=frame)
    for recorder in listeners:
        recorder.event_records.append(record)


def _on_driver_sql(conn: Connection, statement: str, parameters: Any, *, many: bool) -> None:
    """``exec_driver_sql()``, the one way to run SQL that skips
    ``before_execute``. Every other statement was compiled."""
    if _reads(statement):
        _on_direct_read(statement, None)
    else:
        _on_write(conn, statement, parameters, many=many)


def _on_cursor_execute(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    active = windows()
    if not active:
        return
    compiled = getattr(context, "compiled", None)
    if compiled is None:
        _on_driver_sql(conn, statement, parameters, many=executemany)
    else:
        _on_compiled(compiled, statement)
        _on_unindexed_filter(conn, compiled, statement)
    _on_blocking_query(conn, statement)
    keeping = [rec for rec in active if rec.keep_statements]
    if keeping:
        frame = capture_app_frame() if any(rec.capture_stacks for rec in keeping) else None
        executed = ExecutedStatement(
            sql=" ".join(statement.split()),
            frame=frame,
            ignored=bool(ignores()),
            flush=_writes.flush_writing(statement),
        )
        for recorder in keeping:
            recorder.statements.append(executed)
    for recorder in active:
        recorder.cursor_count += 1
        if CALL_IN_TRANSACTION in recorder.kinds:
            recorder.transactions.statement(
                conn, " ".join(statement.split()), _current_step([recorder])
            )
    # Stack the start time on the connection: one connection runs one statement
    # at a time, so this nests correctly without any correlation between layers.
    conn.info.setdefault(_START_KEY, []).append(time.perf_counter())


def _on_cursor_execute_done(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    started = conn.info.get(_START_KEY)
    if not started:
        # The window opened after this statement began. Nothing to attribute.
        return
    elapsed_ms = (time.perf_counter() - started.pop()) * 1000
    for recorder in windows():
        recorder._observe(statement, elapsed_ms)


def _watching() -> list[Recorder]:
    return [rec for rec in windows() if CALL_IN_TRANSACTION in rec.kinds]


def _on_connection_begin(conn: Connection) -> None:
    for recorder in _watching():
        recorder.transactions.connection_began(conn)


def _on_session_begin(session: Session, transaction: Any, connection: Connection) -> None:
    for recorder in _watching():
        recorder.transactions.session_began(session, connection)


def _on_external_call(method: str, host: str) -> None:
    watching = _watching()
    if not watching:
        return
    frame = calling_frame()
    if frame is None:
        return
    for recorder in watching:
        recorder._call(f"{method} {host}", frame)


def _on_loading_query(state: ORMExecuteState) -> None:
    """Follow what is loaded by a query that the application sends."""
    if not state.is_select:
        return
    if state.is_relationship_load:
        _loads.carry_on(state)
        return
    listeners = [
        rec
        for rec in windows()
        if not SUITE_KINDS.isdisjoint(rec.kinds) and rec._accepts(state.session)
    ]
    if not listeners:
        return
    # A suite often has a session of its own, which passes on what it is given.
    # The query is still the application's, and so is its place.
    steps = _steps_of(listeners)
    frame = capture_app_frame(None if steps is None else steps.is_test_code)
    if frame is None:
        return
    wants_stacks = any(recorder.capture_stacks for recorder in listeners)
    # What becomes of it is known when the whole run is over, too late to say whether
    # it was of use to ignore it. So it is taken to be.
    wanted = [kind for kind in SUITE_KINDS if not _is_ignored(kind, listeners)]
    wanted_by = [(recorder.kinds.intersection(wanted), recorder.loads) for recorder in listeners]
    _loads.follow(state, _loads.Asked(frame.filename, frame if wants_stacks else None, wanted_by))


def _install_calls() -> None:
    event.listen(Engine, "begin", _on_connection_begin)
    event.listen(Session, "after_begin", _on_session_begin)


def _uninstall_calls() -> None:
    event.remove(Engine, "begin", _on_connection_begin)
    event.remove(Session, "after_begin", _on_session_begin)
    _clients.uninstall()


_LISTENERS: tuple[tuple[Any, str, Any], ...] = (
    (Session, "do_orm_execute", _on_orm_execute),
    (Session, "after_begin", _writes.on_session_begin),
    (Session, "before_flush", _writes.on_before_flush),
    (Session, "after_flush", _on_flush),
    (Session, "after_flush", _writes.on_flush_end),
    (Session, "after_soft_rollback", _writes.on_flush_end),
    (Engine, "before_execute", _on_core_execute),
    (Engine, "before_cursor_execute", _on_cursor_execute),
    (Engine, "after_cursor_execute", _on_cursor_execute_done),
)
"""Every listener a window needs, whichever kinds it reports."""


def _install() -> None:
    for target, name, listener in _LISTENERS:
        event.listen(target, name, listener)


def _uninstall() -> None:
    for target, name, listener in _LISTENERS:
        event.remove(target, name, listener)


def start(recorder: Recorder) -> None:
    """Begin a recording window, installing listeners if this is the first."""
    global _registration_depth, _calls_depth, _loads_depth
    with _registration_lock:
        if _registration_depth == 0:
            _install()
        _registration_depth += 1
        if CALL_IN_TRANSACTION in recorder.kinds:
            if _calls_depth == 0:
                _install_calls()
            _calls_depth += 1
            # Every time: a client may have been imported since the last window.
            _clients.install(_on_external_call)
        if not SUITE_KINDS.isdisjoint(recorder.kinds):
            if _loads_depth == 0:
                event.listen(Session, "do_orm_execute", _on_loading_query)
                _loads.install()
            _loads_depth += 1
            _loads.watch_encoders()
    open_window(recorder)


def stop(recorder: Recorder) -> None:
    """End a recording window, removing listeners once the last one closes.

    Constitution rule 4: listeners must be fully removable. The test suite
    asserts ``event.contains`` is False after teardown.
    """
    global _registration_depth, _calls_depth, _loads_depth
    close_window(recorder)
    with _registration_lock:
        _registration_depth -= 1
        if _registration_depth == 0:
            _uninstall()
        if CALL_IN_TRANSACTION in recorder.kinds:
            _calls_depth -= 1
            if _calls_depth == 0:
                _uninstall_calls()
        if not SUITE_KINDS.isdisjoint(recorder.kinds):
            _loads_depth -= 1
            if _loads_depth == 0:
                event.remove(Session, "do_orm_execute", _on_loading_query)
                _loads.uninstall()


def listeners_installed() -> bool:
    """Whether queryspy has anything registered or patched. Used by the tests."""
    return (
        any(event.contains(*listener) for listener in _LISTENERS)
        or event.contains(Engine, "begin", _on_connection_begin)
        or event.contains(Session, "after_begin", _on_session_begin)
        or _clients.installed()
        or _loads.installed()
    )
