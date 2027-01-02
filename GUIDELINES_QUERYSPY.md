# GUIDELINES_QUERYSPY.md

## Core Philosophy — this library must be trustworthy enough to leave on

`queryspy` detects N+1 access patterns and enforces query budgets for
SQLAlchemy 2.0, sync and async. It is a **testing and diagnostics** tool, not a
query optimiser and not a profiler. It does not rewrite your queries, does not
change loader strategies, and does not run in production hot paths.

The library exists because `nplusone` — still the only thing anyone recommends
for this in Python — last shipped to PyPI in **May 2018**, predates SQLAlchemy
2.0 entirely, and worked by monkeypatching ORM internals. That last detail is
why it rotted, and it is the first rule below.

---

### 1. Architecture assumptions (never break these)

- **Public SQLAlchemy event API first. SQLAlchemy is patched in one module, to
  learn that an attribute was read, while a kind that needs it is asked for.** Detection is built on
  `do_orm_execute` / `before_cursor_execute`, both documented, both stable. The
  predecessor patched the ORM for everything, and stopped working with the next
  version of it. If a feature seems to need a patch, look for the event first.

  **`unused_eager_load` and `unused_column` are the exception** (`_reads.py`). No
  event says that an attribute was read, which was measured (section 3). A patch
  there is held to these terms, and one for anything else needs an amendment here
  with a measurement of its own:

  - nothing is patched unless a window names one of the two kinds, and no other
    kind may depend on it
  - only what a query brought is touched: the class of the descriptor of an
    eager-loaded relationship, or of a column whose type can be large, is switched
    to a subclass, and `InstanceState.attrs` is wrapped. Measured for columns: about
    2 µs more to load an object, 205 ns instead of 51 to read a watched one, and
    nothing for the others
  - `vars` is replaced in `fastapi.encoders`, if it was imported: an endpoint
    without a response model reads objects with it, past every descriptor
  - the last window to close puts everything back, after an error too, and
    `listeners_installed()` covers it
  - anything not recognised counts as read, so a change in SQLAlchemy makes the
    check say less and never more
  - SQL and cache keys stay identical, on the oldest and the newest SQLAlchemy

  **Every part SQLAlchemy does not document is read in one module, `_internals.py`,
  and has a default.** Reading more of them to make a check better is fine. Each one:

  - is a function there, with what it falls back to and what that costs the findings.
    No other module reads an undocumented attribute
  - has a default that makes queryspy say less, never more. `UNKNOWN` is for where
    `None` already means that there is nothing
  - is logged the first time it is missing, and named at the end of a pytest run, which
    then leaves the baseline alone. A gate that quietly stopped looking is worse than none
  - has a test in `tests/test_internals.py` that says what it means today, and is taken
    away there from under the whole festival application: nothing may break, and nothing
    may be reported that was not before
  - works on the oldest and the newest SQLAlchemy. CI also tries the development branch
    every week, so a change is known before it is released

- **What a test has going on at once is told apart by the request, then by the task**
  (`_concurrent.py`). A request is known by the `scope` of ASGI or the `environ` of WSGI on
  the way to the statement, which are standards. A task counts only when code of the test
  waits for it: one the application started is where many an N+1 is. `asyncio` does not
  document what a task waits for before Python 3.14, so that is read from what `gather()`
  and the task groups keep. Whatever is not recognised counts together, as it did before.

- **HTTP clients are the one thing queryspy wraps** (`_clients.py`), only for
  `call_in_transaction`, only while a window asks for it, and one documented
  method per client where the client has one. None of them has a hook that covers
  every session in the process. Measured and dropped: `sys.addaudithook` cannot
  be removed, which breaks the removal rule below, and does not see a request
  sent over an open connection; the time a transaction sits idle means nothing
  in a test, where a mock answers at once. The original goes back when the last
  window closes, someone else's patch is never undone, and an error in the hook
  never reaches the call.

- **An open transaction is the session's, not the connection's**
  (`_transactions.py`). Under a test's outer rollback transaction the connection
  never commits, and reporting on it would flag every correct test of that kind.
  State is read when the call happens and never tracked through end events, so
  nothing can go stale. The transaction must have begun in the window, and its
  latest statement must come from the same task or thread and the same step.

- **`lazy_loaded_from` is the ONLY valid lazy-load discriminator.** Measured on
  SQLAlchemy 2.0.51:

  | Scenario | `is_relationship_load` | `lazy_loaded_from` |
  |---|---|---|
  | true lazy load (sync and `awaitable_attrs`) | True | **set** |
  | `selectinload` | True | **None** |
  | `subqueryload` | True | **None** |

  `is_relationship_load` is True for the *fix* as well as the bug. Keying
  detection on it would flag correctly-written code. Any change to detection
  must re-run the spike matrix in `tests/test_false_positives.py` and
  `tests/test_detection.py`.

- **Column loads carry no `lazy_loaded_from`.** Deferred columns and
  post-commit attribute refreshes are detected on `is_column_load` alone, and
  attributed via `bind_mapper` plus the SQL template — `loader_strategy_path`
  is an empty `RootRegistry` for these.

- **The two measurement layers are never correlated.** `do_orm_execute`
  produces ORM records; `before_cursor_execute` produces the raw count. One ORM
  execute can yield several cursor executions (`selectinload` batching), and
  flushes reach the cursor hook without ever touching the ORM hook. They are
  reported as two clearly-labelled metrics. Stitching them together is exactly
  the fragility that killed `nplusone`.

- **Listeners are registered on the `Session` and `Engine` classes**, not on
  instances. `AsyncSession` wraps a sync `Session`, so class-level registration
  covers async for free and users pass nothing.

- **Which recorders receive a record is scoped to a context variable, never a
  module global.** A global is correct for tests, where one window is open at a
  time, and wrong for a concurrent server: interleaved requests would each
  record every other request's queries. `asyncio` copies the context at task
  creation, so a window still covers the tasks it spawns, while a window opened
  inside one request stays invisible to every other request.

  Measured: context variables **do** propagate across SQLAlchemy's greenlet
  bridge, so an async lazy load lands in the window that caused it. Listener
  *registration* is refcounted separately, under a lock, because registration is
  genuinely global while the recorder set is not.

- **Listeners must be fully removable.** `stop()` removes them once the last
  window closes; `tests/test_lifecycle.py` asserts `event.contains` returns
  False afterwards, including when the recorded body raised.

- **Async attribution goes through the greenlet parent chain.** SQLAlchemy runs
  an async lazy load inside a spawned greenlet whose stack holds no application
  frames at all — only `strategies.py`, `session.py` and friends. Walking the
  live stack there returns nothing, so `await obj.awaitable_attrs.items` in a
  loop would report with no source line: the headline feature silently absent on
  the most common async pattern. `_frames.py` therefore falls back to
  `greenlet.getcurrent().parent.gr_frame` and walks from there.

  The `greenlet` import is **lazy and guarded**, and does not breach the
  single-dependency rule: `greenlet` is not declared anywhere in this project,
  it arrives with `sqlalchemy[asyncio]`, and it is only ever present in exactly
  the situation the fallback exists for. A sync-only install has no greenlet and
  degrades quietly to no fallback — which is covered by a test.

- **Under pytest, a repeat is counted within one step of the test**
  (`_steps.py`): the position of the test function when the statement ran. Steps
  may only split a group of statements, never form one, so every way of not
  finding the test function must end in the shared `None` step. Nothing in the
  lookup may keep a reference to its own frame: that cycle keeps the test's
  variables alive, and with them its sessions and connections.

  A repeat whose only loop is in the suite is left out (`_loops.py`). Code of the
  suite is a `conftest.py`, anything below a `test` or `tests` directory, and the
  test function itself. A helper in any other file counts as the application's.

- **A finding names the function that sends the query and the loop that repeats it**
  (`loop_of` in `_purpose.py`). In one large project the two were in different functions in 51
  of 55 places. The loop comes from the way to the statement that `_steps.py` keeps, so it is
  known under pytest only, and a baseline entry or a finding without one stands for any loop.

- **The way to a statement goes on through a thread** to the coroutine that waits for it
  (`waiting_for_this_thread` in `_tasks.py`), when `asyncio.to_thread()` or anyio gave it the
  work. The thread first lets the coroutine get to where it waits: a place that depends on
  timing would split a loop. Where a coroutine gives work away in one place and waits in
  another, as with `run_in_executor()`, the way ends at the thread, every time.

- **What a loop is for is read from its source** (`_purpose.py`), and only for a repeat that
  its statements and values do not explain. It may excuse a repeat, or take back the excuse
  of looking like pages when the loop compares with its own item. A `while` that sleeps
  between its rounds is a worker, not a loop over items. It never reports anything
  by itself. What it does not recognise, a missing file included, changes nothing.

- **What runs before a test is looked at on its own** (`_set_up.py`), only with
  `queryspy_fixtures`, and fails the run instead of the tests behind it. It is never part of
  a test's findings or budget.

- **An unused eager load is judged over the whole suite** (`_suite.py`), and only
  when every test ran and passed. One test cannot tell. A place is the function
  that sent the query, seen through a session the suite wrote.

- Support line: **Python 3.11+, SQLAlchemy 2.0+**. `pytest` is an extra, never a
  dependency — `queryspy` must stay importable inside a production process.
  CI proves the 2.0 floor (2.0.13), the newest 2.0.x and the newest release
  (2.1 since 2026-09-24). A new SQLAlchemy minor is a support event, not a
  dependency bump: run the examples' strict gate on it before claiming it.

- **Anything that identifies a finding across runs must survive SQLAlchemy's
  rendering changes.** 2.1 stopped writing a column alias per ORM `SELECT`
  column (`project.id AS project_id` became `project.id`), which silently
  re-keyed every `repeated_statement` baseline entry. Baseline identity
  therefore compares labels with every `AS <alias>` removed
  (`canonical_label` in `_baseline.py`), on both the finding and the file side,
  so old files keep matching. Detection itself keys on the rendered text within
  one run, where the version cannot change. For the same reason a
  `repeated_statement` entry is known by its shape (`statement_shape`): the
  outermost select list collapsed and schemas dropped, since a migration adding
  a column, or an engine rendering a schema, does not make it another query.
  It must survive Python's frame changes too: 3.11 runs a list, dict or set
  comprehension in a frame of its own, 3.12 does not, so the function a finding
  names is seen through comprehension frames (`_function_name` in
  `_frames.py`). CI runs the examples' strict gate on 3.11 as well as a newer
  Python, so a baseline recorded on one is proven on the other.

### 2. False alarms on common, correct code block a release

A linter that flags correctly-written code gets uninstalled the same day. The
false-positive suite (`tests/test_false_positives.py`) therefore carries the
same weight as the detection suite, and both are release gates.

Every one of these must stay silent: a single query, `selectinload`,
`subqueryload`, `joinedload`, `undefer`, a relationship configured
`lazy="selectin"` loaded over a batch of parents, bulk inserts, autoflush
INSERTs preceding a SELECT, a repeated probe: a statement with no `FROM`
and no bound parameter, such as `SELECT 1`, which cannot depend on an item, and
the same call made twice in sequence, in a test or in the code it calls, a loop
written in a test, requests that a test sends at the same time and tasks that it waits
for, pages of a
result, chunks of one long list, one question asked until its answer changes or asked again
after an error, a `while` loop that sleeps between its rounds, a `refresh()` of what the
last flush wrote, and the `SELECT` the ORM runs before a bulk write. For `write_loop`: one flush, many rows per
statement, a savepoint per row (but not the one that a `commit()` of a rolled back test
opens), a purge repeated until nothing is left, rows that a factory
writes with nothing of the application on the way. For
`cartesian_load`: a chain, a scalar next to a collection, `contains_eager()`. For
`blocking_query`: a worker thread, an async driver, `create_all()`, a query of the
test's own. For `missing_index`: any other filter with an index, an `OR`, a boolean or
an enum, a column named like one, a `LIMIT` over an indexed order, a view. For `unused_eager_load`: a
relationship of the mapping, `contains_eager()`, an empty collection, a read for one
row, a run of part of the suite. For
`call_in_transaction`: a call
outside the transaction, a commit under a test's rollback transaction, a call
after rows the test itself inserted, an in-process test client, this machine, and
a driver that speaks HTTP.

`tests/scenarios` is the same list as an application: a project with a mistake or a good
habit in each function, run under the plugin with every kind turned on, and compared
with what `catalogue.py` promises. A known gap is written there too, and closing one
fails the suite until it is moved to the promises. A new kind adds its cases there.

Common code comes first, but a miss is not free. A false alarm is seen, and can be
silenced with `ignore()`, a threshold or the baseline. A missed N+1 is seen by nobody, and
a green run says that the code is fine. Only false alarms get reported to us, so excuses
pile up unless something holds them back:

- For rare cases, weigh how often each side happens in real code.
- Every excuse must be narrow, and must have a test for the closest real N+1 that it must
  still report.
- When that does not settle it, do not report.

### 3. Declined by measurement, not by omission

**There is no event for reading an attribute.** Measured on SQLAlchemy 2.0.51, and the
reason section 1 has an exception:

- `AttributeEvents` exposes only mutation hooks — `append`, `remove`, `set`,
  `bulk_replace`, `init_collection` — and **no** read, get or access event
- `InstanceState.unloaded` is empty after an eager load, by definition
- reading an attribute does not alter `state.dict`

Unused eager loads were declined for that until 0.12. The other way to see a read,
taking over the user's model instrumentation through `sqlalchemy.ext.instrumentation`,
stays declined: it changes the user's own application. If SQLAlchemy ever grows a read
event, `_eager.py` moves to it and the patch goes.

**Query plans are not asked for.** On the few rows of a test every database reads the whole
table, with or without an index, so `EXPLAIN` in a test says nothing about production.

**Django ORM support is a non-goal.** This org is `sqla-native`, and Django is
the one ecosystem that already has working tools.

### 4. Public API

- `record()` — the recording window; everything else is built on it.
- `assert_num_queries(n)` / `assert_max_queries(n)` — count **statements that
  reached the driver**, flushes included, which is what Django's
  `assertNumQueries` counts.
- `assert_constant_queries()` — measures the same work twice or more and fails on a
  statement that runs more often with more data. Statements are compared by shape, one by
  one and never by their total, and the writes of one flush count once.
- `no_n_plus_one()` — fails on any N+1.
- `ignore(*kinds)` — keeps a block out of the findings, never out of a count. A block that hid
  nothing in a whole run is named at the end, and fails nothing.
- `queryspy_ignore` and the middlewares' `ignore=` — the same for a whole project, by kind,
  label and place, written the way a baseline entry is printed (`_ignore_list.py`). It is
  applied where findings are collected, so a report, a baseline and the gate all agree.
- `Recorder.snapshot()` — the statements as lines that a test can keep (`_shapes.py`). The
  lines are public: changing how one reads breaks somebody's test and needs a changelog
  entry. They must stay the same on every database CI runs.
- `no_calls_in_transaction()` — fails on an HTTP request sent while a transaction
  is open. The six kinds that are not an N+1 are never part of `n_plus_one` or
  `--queryspy-strict`: a suite turns them on by name, and they are recorded only
  then. The names are the same in `queryspy_fail_on`, the marker's `fail_on=`,
  `record(kinds=...)` and the middlewares (`_kinds.py`).
- `Recorder.findings(threshold=...)` / `Recorder.query_count`.
- pytest: the `queryspy` fixture, `@pytest.mark.queryspy(...)`,
  `--queryspy-strict`, the `--queryspy-baseline` options (`-update` may add
  entries, `-prune` may only remove them, and only a run of the whole suite that passed may
  remove any), and the `queryspy_budget` / `queryspy_fail_on` /
  `queryspy_capture_stacks` / `queryspy_orm_only` / `queryspy_test_loops` /
  `queryspy_fixtures` / `queryspy_ignore` ini options.
  `queryspy_fail_on` (and the marker's `fail_on=`) takes `none`, `n_plus_one`,
  or a list of finding kinds; an unknown name must fail loudly rather than gate
  nothing.

All assertion failures subclass `AssertionError` so pytest renders them like a
failed `assert`. A failing test body must never be masked by a queryspy
assertion — the body's own exception wins.

### 5. Implementation rules

- **Exactly one runtime dependency: `sqlalchemy>=2.0`.** Adding a second
  requires an explicit amendment to this document, argued on its own merits, in
  its own PR.
- The `fix:` line is not decoration. Every finding kind must suggest something a
  developer can paste. If a new kind cannot, it is not ready to ship.
- **Know where the cost actually is, by measuring it.** `scripts/benchmark.py`
  is committed for exactly this. Until 0.3 these guidelines asserted that stack
  capture was the largest per-query cost; measurement showed otherwise —
  rendering the statement was, at roughly half of all recording overhead, and
  recording made queries 2.7x slower. Rendering is now deferred until a record
  is reported (`QueryRecord.sql` is a `cached_property`), which took overhead to
  ~40% of baseline. Stack capture is about a quarter of what remains and stays
  opt-out (`capture_stacks=False`, `queryspy_capture_stacks = false`). Re-run
  the benchmark before making a performance claim in the docs.
- Keep the pytest wrapper inert when no policy asks for anything, so a suite
  that uses neither the marker nor the flag pays nothing.

### 6. Evidence, not assumption

A green suite on one backend, one schema shape and well-formed input is not
evidence that the library works. Every layer this project touches is close
enough to SQLAlchemy's internals that "it should be fine" has already been wrong
several times.

Concretely, all of these are release gates:

- **Real databases.** `tests/integration` runs the detectors, attribution and
  timing against Postgres and MySQL, sync and async, on top of the SQLite suite.
  CI fails if they skip.
- **Unusual mappings.** `tests/test_robustness.py` covers nested relationship
  paths, self-referential trees, joined-table inheritance, several engines in
  one window, Core-level execution and hand-edited baseline files.
- **The examples dogfood the gate.** Their deliberate N+1s live in a committed
  baseline and CI runs them under `--queryspy-strict`, so detection regressing
  in *either* direction - a new finding, or a known one disappearing - fails.
- **Mutation testing, occasionally.** 100% coverage says a line ran, not that an
  assertion would notice it changing. The first audit scored 77% and found seven
  real gaps in the detection core, including that "findings are worst first" was
  documented in four places and asserted in none. See `TESTING.md`.

When adding a feature, ask what shape of schema, backend or input would break it
and add that case. When a claim goes in the docs, add the thing that proves it.

And when you write a test to close a gap, **watch it fail first**. One of the
seven above passed against its own mutant on the first attempt, because the
scenario produced a single finding and sorting one element cannot go wrong. A
test is not a kill until you have seen it red.

### 7. Non-negotiable style

- **100% test coverage** (branch included) on `src/queryspy`, enforced by
  `coverage` with `fail_under = 100`.
- **Cognitive complexity ≤ 15 per function**, enforced by **complexipy**. It is
  a native binary with no dependency on a type checker, so the lint gate can
  never be held hostage by a parser's release cycle — the same reasoning that
  moved `@nest-native/jobs` from ESLint to Biome.
- `ruff check`, `ruff format --check`, and `mypy --strict` are all release gates.
- Prefer designing a branch out over contorting a test to reach it. Where a
  guard exists only for an environment no test can produce, restructure the code
  to be total instead (see `_library_roots` using a set intersection).

### 8. Strictness scope

The non-negotiables above — 100% coverage, complexity ≤ 15, the single runtime
dependency — govern the **core package** (`src/queryspy`). Non-core code
(`examples/`, `scripts/`, `docs/`, dev tooling) runs lighter rules: dependency
updates there may merge on green CI without ceremony.

### 9. Security and supply chain (MANDATORY)

- Every PR includes a supply-chain pass.
- **Audit scope:** the release gate audits the *published* surface. Build the
  wheel, install it into a clean virtualenv, and `pip-audit` that closure — the
  production closure is `queryspy` plus SQLAlchemy, which is exactly what
  consumers install. Advisories confined to dev tooling or the examples are
  Dependabot's job and do not block a release.
- No secrets in code, tests, examples, logs, or docs.

### 10. Releasing

Bump `version` in `pyproject.toml` **and** `__version__` in
`src/queryspy/__init__.py` to the same value, along with the release quoted in
`docs/ci.md` (the `@vX.Y.Z` pin and the JSON example, which `tests/test_docs.py`
holds to `__version__`), then tag `vX.Y.Z` and push the tag.
`.github/workflows/release.yml` publishes to PyPI via **Trusted Publishing**
(OIDC — no token, no secret). Verify the version appears on PyPI and that the
tag points at the release commit.

---

## Local verification (mutation testing)

Mutation testing is an **occasional, targeted audit — not a per-PR gate, and
never in CI.** Run it deliberately after reworking a file's logic, to find out
whether its tests actually pin the behaviour.

- Scope it: `mutmut run --paths-to-mutate src/queryspy/_detect.py`. Never run it
  across the whole package — the runner re-executes the suite per mutant.
- **Verify a kill without re-running mutmut.** Hand-apply the surviving mutation
  to the source, run the plain suite, confirm your new test fails, then
  `git checkout --` to revert. This decouples the slow "find survivors" step
  from a fast "prove the kill" step.
- Treat each survivor by the doctrine: add a test that kills it; delete or
  simplify redundant code whose mutant is behaviourally equivalent (with a
  CHANGELOG note); or, for a genuine equivalent, leave a comment saying so.
- Machine constraint: never run two mutation sessions concurrently.
