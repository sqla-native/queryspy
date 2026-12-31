# Design notes

Everything here was measured against a real session before it was written down.
Where a claim came from running code, the result is quoted.

## The rule that shapes everything

**Public SQLAlchemy event API first. One patch, for the one thing no event tells.**

This is not stylistic. `nplusone` worked by patching ORM internals, and that is why it
stopped working rather than being ported to SQLAlchemy 2.0. queryspy uses
`do_orm_execute` and `before_cursor_execute`, both documented and stable, and every
kind of finding but two is built on events alone.

## The one patch

`unused_eager_load` has to know that nobody read a relationship, and `unused_column` that
nobody read a column. SQLAlchemy has no event for that. Measured:

- `AttributeEvents` has hooks for changes, such as `append`, `remove` and `set`, and
  none for a read
- `InstanceState.unloaded` is empty after an eager load, by definition
- reading an attribute does not alter `state.dict`

So while a window asks for one of these kinds, and only then, two things are replaced:

- the descriptor of a relationship that a query eager-loaded. `Customer.orders` is an
  `InstrumentedAttribute` object, and its class is switched to a subclass that notes the
  read and then calls the original. The same is done for a column that can be large.
  Every other relationship and column keeps its own
- `InstanceState.attrs`, through which `inspect(obj)` reads without the descriptor

And one in FastAPI, if the application uses it: `vars` in `fastapi.encoders`, which is how an
endpoint without a response model reads whole objects.

Loading an object costs about 2 µs more with both kinds on. Reading a watched attribute
takes 205 ns instead of 51, and no other attribute changes.

A patch like this can break when SQLAlchemy changes, so the damage is bounded:

- Nothing is patched unless the kind is named. The N+1 detectors do not depend on it
- Everything goes back when the last window closes, after an error too, and the tests
  check that it did
- Where the descriptor is not exactly the class queryspy knows, because the application
  or a later SQLAlchemy has its own, the relationship is taken as read. The check goes
  quiet; it does not guess
- The switched attribute gives the same SQL and the same cache keys, which the tests
  compare on the oldest and the newest supported SQLAlchemy

## What SQLAlchemy does not promise

Some of what queryspy knows is not in SQLAlchemy's documentation: the cache key of a
statement, its limit, the object a query refreshes. Any release may change such a part, so
each is read in one module and has a default:

- without it queryspy reports less, never more
- it is logged once, and a pytest run ends with a list of what could not be read and which
  findings that affects. The baseline is left alone in such a run

The tests take the parts away one at a time and run a whole application on what is left.
Every week they also run on SQLAlchemy's development branch.

## `lazy_loaded_from`, never `is_relationship_load`

Measured on SQLAlchemy 2.0.51:

| Scenario | `is_relationship_load` | `lazy_loaded_from` | Queries |
| --- | --- | --- | --- |
| lazy-load loop (sync) | `True` | **set** | 4 |
| `awaitable_attrs` loop (async) | `True` | **set** | 4 |
| `selectinload` | `True` | **None** | 2 |
| `subqueryload` | `True` | **None** | 2 |
| `joinedload` | — | — | 1 |

`is_relationship_load` is `True` for the **fix** as well as the bug. A detector
keyed on it would flag `selectinload` — correctly-written code — as a problem.
Only `lazy_loaded_from` separates them.

Any change to detection has to keep both the detection and false-positive suites
passing unchanged.

## Column loads carry no `lazy_loaded_from`

Deferred columns and post-commit refreshes set `is_column_load` but leave
`lazy_loaded_from` as `None`, and `loader_strategy_path` is an empty
`RootRegistry`. So the column detector keys on `is_column_load` alone, and
attribution comes from `bind_mapper` plus the SQL template rather than the path.

## Two measurement layers, never correlated

`do_orm_execute` gives ORM records with lazy-load attribution. `before_cursor_execute`
gives the ground-truth statement count. They are reported as two separate,
clearly-labelled metrics and never stitched together, because:

- one ORM execute can produce several cursor executions (`selectinload` batching)
- flushes reach the cursor hook without ever touching the ORM hook — measured at
  one ORM execute against two statements

Correlating them is exactly the fragility that killed the predecessor.

## Class-level listeners, context-scoped recorders

Listeners are registered on the `Session` and `Engine` **classes**. `AsyncSession`
wraps a sync `Session`, so that covers async for free and users pass nothing.

*Which* recorders receive a record is scoped to a context variable, not a module
global. A global is correct for tests — one window at a time — and wrong for a
concurrent server, where interleaved requests would each record every other
request's queries.

Measured: context variables **do** propagate across SQLAlchemy's greenlet bridge,
so an async lazy load lands in the window that caused it. Registration itself is
refcounted separately, under a lock, because it is genuinely global.

## Async attribution goes through the greenlet chain

SQLAlchemy runs an async lazy load inside a spawned greenlet whose stack holds
no application frames at all — only `strategies.py`, `session.py` and friends.
Walking the live stack there returns nothing, so the most common async N+1
(`await obj.awaitable_attrs.items` in a loop) would report with no source line.

Attribution therefore falls back to `greenlet.getcurrent().parent.gr_frame`. The
import is lazy and guarded: `greenlet` is not a declared dependency, it arrives
with `sqlalchemy[asyncio]`, and it is only ever present in the situation the
fallback exists for.

## A step is a position in the test function

Over a whole test, two sequential requests look exactly like a loop: the same
statement, from the same line, twice. What separates them is where the test
function is. Two calls are two positions in its code, and a loop returns to one.

The pytest plugin knows the test function, so it finds that function's frame
and reads its position, the bytecode offset, at each statement. The frame
is looked for on the stack of the thread running the test, on the parent
greenlets, and among the tasks suspended in the event loop, because a test
client runs the app in another thread or task.

The same question comes back one level down: a function the test calls once may run
two queries one after the other. So a statement's place is the step plus the
position of every application function between the test and the statement, each
position kept once, which makes a recursion one place however deep it goes.

When the test function is not found, statements fall back to one shared step. So steps can only
split a group, never form one: at worst a finding is missed, and none is
invented.

Measured on a project generated from aegis-stack, 2,779 tests: 67 findings
without steps, 6 with them, none of them new. The 6 were an account looked up
twice in one sign-in, and a loop written in a test.

The second of those is no longer reported. A repeat needs a loop somewhere on the way
from the test to the statement. Where the only one is in the test, or in a helper of the
suite, the application did nothing twice. Which function is in a loop is read from its
bytecode: a backward jump that the current position can reach.

## A loop is read, when nothing else tells

The same query with the same values, five times: each of five orders asked for the
settings, or the code waited for a job. The two runs are identical, so no event and no
value can tell them apart. The source can. In the second, the answer is in the condition of a
`while`, or of an `if` that leaves the loop.

So for a group that repeats, and that nothing else explains, `_purpose.py` finds the line in the
file and looks at the loop around it. It never does for a suite without repeats. It only
ever excuses, and only what it recognises: a file that is not there, or a loop written in a way it
does not know, leaves the repeat reported.

## Values are compared, never reported

A walk through pages and a loop over items run the same SQL. The difference is in the
values: a loop changes one the statement compares for equality, a walk moves only its
cursor. So once a group reaches the threshold its values are read, compared and
dropped. No finding, report, panel or baseline holds one.

## Each shape of statement is rendered once

Rendering SQL is a full compile and was the largest part of the cost of a record.
SQLAlchemy's own cache key holds the structure of a statement without its values, so
queryspy renders each structure once. In a profile, less than 1% of
the time was queryspy's own grouping; the rest is SQLAlchemy and the walk up the
Python stack, which is why a compiled core would not make it faster.

## An unused eager load is a verdict on the suite

One test that does not read what a function loaded says little: the function serves
other tests. So each test notes what became of the eager loads it ran into, and the
verdict is given once, when every test has run and passed. Anything less than the whole
suite gives none, because the test that was left out may be the one that reads.

A place in the code is judged as a whole. It is the function that sent the query, not the
one that fetched the rows, and not a stand-in for the session that the suite wrote.

## Indexes are compared, not measured

`EXPLAIN` was the obvious tool and the wrong one. On a table of ten rows a database reads
them all, index or not. What a test can compare reliably is the columns a query
filters by and the columns the indexes start with.

## False alarms and missed detections

A tool that flags correct code gets uninstalled the same day, so a false alarm on common,
correct code blocks a release. The false-positive suite is a release gate weighted equally
with the detection suite.

A miss has a cost too: nobody sees it, and a green run says that the code is fine. So where
queryspy leaves a repeat out, as it does for pages and chunks, the rule for it is narrow,
and a test holds the closest real N+1 that must still be reported. For rare cases, what
counts is how often each side happens in real code. Where that does not settle it, queryspy
stays quiet.

## Quality gates

100% branch coverage · cognitive complexity ≤ 15 per function (complexipy) ·
`ruff` · `mypy --strict` · a supply-chain audit scoped to the production closure
rather than the development tree. Where a guard exists only for an environment
no test can produce, the code is restructured to be total instead of reaching
for a coverage pragma.
