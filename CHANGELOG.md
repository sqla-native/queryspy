# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **A query that a coroutine gives to a thread** now belongs to the line that waits for it, for
  `asyncio.to_thread()`, anyio and the `run_in_threadpool()` of Starlette and FastAPI. Two
  queries from two lines, through one helper, were reported as a repeat and are left alone. A
  loop over the helper is reported with the line of the loop.
- **An object that is read after a commit and a change** is loaded twice by SQLAlchemy, once to
  write it and once to read it. That counts as one load now.

### Fixed

- **A loop of two whose query is in the condition of a `while`, or in a `finally`,** was missed:
  Python has that code twice, which looked like two places.
- A loop of two in an async test, through `asyncio.to_thread()`, could be missed.
- Under pytest, a query from a thread that an event loop gave its work to could keep variables of
  the application until the next garbage collection. A session does not load an object again that
  is still there, so a test could send fewer queries than without queryspy.
- **The `fix:` for a relationship of a relationship** is code that runs:
  `.options(defaultload(Order.customer).selectinload(Customer.addresses))`.
- The `fix:` for a query with the same values every time no longer speaks of a loop, which there
  may not be.

## [0.18.3] - 2027-01-01

### Fixed

- **A read in hand-written SQL with a comment in front** was not recorded, so its loops were
  missed: `/* page */ SELECT ...` and `-- name: get_user`, in `text()` and in
  `exec_driver_sql()`. The comment is no part of the question: one that changes with each
  request makes no difference.
- **An operator that ends in `<` or `>`**, such as `<->`, `<=>` and `@>`, was taken for the key of a
  page in hand-written SQL, so a search for each item was missed.
- `id > CONVERT(:last, signed)` and `id > (:last)` are pages of hand-written SQL too, and are no
  longer reported.

## [0.18.2] - 2027-01-01

### Fixed

- **One list of keys that is emptied and filled again for each query**, as in
  `batch.clear()` after every 50, was reported although it is one long list in chunks. Each query
  now counts with the keys that it ran with. A write for each item that reuses one list was
  missed for the same reason.

## [0.18.1] - 2027-01-01

### Fixed

- **Pages in `text()` whose values have a type** are left alone: `WHERE id > CAST(:last AS bigint)
  ... LIMIT 20`, or `(:last)::bigint`. PostgreSQL's drivers often have to be told. The same goes
  for the offset, the limit and the keys of an `IN`.
- **Pages by several columns in `text()`** are left alone, as those in SQLAlchemy's own
  expressions are: `(day, id) > (:day, :id)`, and the same written with `OR`.
- **The next few rows after each item, in `text()`,** passed for pages and are reported now, where
  the loop gives the item to the query: `{"name": customer.name}`. So is a page for each item
  whose text has one name for the item and for where the page starts.
- **One dict that is filled again for each query** counted with its last values for all of them. A
  write for each item in a `while` loop was missed, and the `fix:` line of a loop said that the
  values were the same every time.
- **A worker that waits with a limit** is left alone: `async with asyncio.timeout(5): await
  stop.wait()`, or the same with anyio's `move_on_after(5)`.
- **Rows moved to another table in steps** are no `write_loop`:
  `WITH old AS (DELETE ... RETURNING *) INSERT INTO archive ...`, until none is left.
- The packages no longer hold two backup files and a cache of the test run. Nothing used them.

## [0.18.0] - 2027-01-01

### Fixed

- **A `commit()` for each item was never reported in a test that is rolled back at the end**, when
  the session has `join_transaction_mode="create_savepoint"`, as SQLAlchemy recommends. Suites with
  `write_loop` on can see new findings from this.
- **The same `UPDATE` for every item of a list**, as in `n = n + 1` for each order, passed for a
  purge and is a `write_loop` now. So is an `UPDATE` for each pair of keys whose new values are
  the same as the keys.
- **Waiting with a list of pauses** is left alone: `for pause in (0.1, 0.5, 2)` with a
  `time.sleep(pause)`.
- **What is tried again after an error** is left alone under pytest, if it asks with the same
  values. A run says so with the other repeats that look deliberate.
- **Rows flushed a few at a time** are left alone when SQLAlchemy sends a statement for each of
  them, as it does for `row.n = Item.n + 1`.
- **A purge with the time in it** is left alone:
  `while session.execute(delete(Log).where(Log.at < now())).rowcount`.
- **The `fix:` line no longer drops a condition.** Where each item has a second value of its own,
  such as a date, it does not name one column for `in_()` and `group_by()`. It also names a column
  of an alias by its table, and does not add a `group_by()` to a window function.

## [0.17.0] - 2026-12-31

### Changed

- **The `fix:` line goes by the shape of the query.** A repeat that had the same values every
  time says to run it once. A count or a sum for each item says to group, the newest row of each
  to number the rows, an `EXISTS` to ask once which have any, an upsert not to use `add_all()`,
  and the columns of a subclass to use `selectin_polymorphic()`. The column whose value is another
  one each time is named: `select(...).where(address.user_id.in_(ids))`.

### Fixed

- **Waiting for an answer is recognised in more of the ways to write it:** when the answer gets
  another name before it decides, as in `jobs = result.scalars().all()` and `if not jobs: break`,
  when the loop goes on with `continue` until it is there, and in a `match`.
- **A worker that pauses with an event** is one that sleeps between its rounds:
  `while not stopping.wait(5)`.
- **A helper called `iter_chunks` or `in_batches`** cuts a list like one called `chunks`.
- **Chunks in SQL written by hand** are left alone: `IN (1, 2, ...)`, `IN (:a, :b, ...)`, pairs
  of keys, and arrays in `= ANY(...)`, the last one in Core as well.
- **`write_loop` left out writes of several rows only when they were Core.** It now knows a
  `VALUES` list with several rows in `text()` and in SQL for the driver, `unnest()` of arrays,
  and an `UPDATE` with a `CASE` that has a value for each key.
- **A loop over items by number**, `for n in range(len(orders))`, or by `orders.pop()` until none
  is left, no longer passes for a number of attempts. A baseline can gain entries from this.
- **Lists of different lengths written into the SQL** are one statement, so a loop with a list
  for each item is found. Its label says `IN (...)`. Older baselines still match.
- **A write after a comment**, as in `/* job */ DELETE ...`, is seen, and a `--` comment in `text()`
  no longer hides what follows it. It is left out of the label, so a baseline entry with one
  comes back as new. A write inside of a CTE that a
  `SELECT` returns the rows of is a `write_loop` and no longer a `repeated_statement`.

## [0.16.1] - 2026-12-31

### Fixed

- **A query in an `except` is not in a loop for being there.** Python 3.12 jumps back from an
  `except` to the lines after the `try`, and that passed for a loop of the application. So a test
  that called a function in a loop got a `repeated_statement` for a query on a cache miss. Later
  versions of Python do the same when there is a `with` inside the `except`.
- **What comes before an `async for` in a loop is in that loop.** When a test called such a
  function in a loop of its own, the N+1 was taken for the loop of the test and not reported. A
  baseline can gain entries from this.
- **`unused_eager_load` and `unused_column` go by place.** What one function loaded below a
  relationship that it read was not reported when another function loaded that relationship and
  did not read it.

## [0.16.0] - 2026-12-31

### Fixed

- **`ignore()` blocks of tasks that overlap.** When two tasks of a test each had a block open and
  the one opened first closed first, the threads of the test went by the wrong one of the two.
- **`unused_column` reported a column that a test had read,** when that test also loaded the same
  relationship elsewhere without reading it.
- **A listener that flushes a session of its own no longer ends the flush around it.** The rows
  of the outer flush were then reported as a `write_loop`.
- **A savepoint that has ended excuses nothing.** Writes in a loop passed for one savepoint per row
  when another savepoint was opened and closed before each.
- **`call_in_transaction` with several sessions on one connection,** as test suites often have it.
  One that committed hid the open transaction of another.
- **A higher `threshold` never reports more.** Two relationships that load the same table, each
  below the threshold, were put together as a `repeated_statement`.
- **Values in `ARRAY[1, 2]` are values.** A loop that writes them into its SQL is one
  `repeated_statement`. A query snapshot with such an array needs an update.
- **The next few rows after each of several `(a, b)` positions are reported** when their numbers
  show that they overlap, or go back and forth. They passed for pages.
- **Pages by `(a, b)` that all end at the same `b`** are pages, as when each customer has as many
  lines as a page. They were reported as a `repeated_statement`.

A baseline can gain entries from these.

## [0.15.0] - 2026-12-31

### Added

- **A run says which repeats it left out for how they look**, such as pages of a result or
  chunks of a list, and with `-v` where they are. These rules go by values and by the source of
  the loop, so one can be wrong, and until now nobody could see it. The line is no finding: it
  fails nothing, and reports and baselines do not have it.

### Changed

- **Values that go against their own comparison no longer pass for pages.** A `for` loop over
  moments that asks for the lines up to each, `second <= :second ORDER BY second DESC LIMIT 41`,
  was left out when the moments came in order. The page after `second <= 5` is further down, never
  at `second <= 6`. A `while` loop that takes what is due stays quiet, and so do pages by whole
  numbers from the last to the first, each a page from the next. A baseline can gain entries from this.

## [0.14.0] - 2026-12-30

### Changed

- **A negative number written into the SQL is a value like any other.** A loop that sends
  `WHERE id = -4` and then `WHERE id = 5` is one repeated statement; the two were counted apart.
  A label now says `id = ?` where it said `id = -?`. Existing baselines and `queryspy_ignore`
  lines match without an update, and the lines of a query snapshot stay as they are.
- **A write that starts with a CTE is a write.** `text("WITH ... UPDATE ...")` in a loop was
  reported as a `repeated_statement`. It is a `write_loop` now, for `INSERT`, `UPDATE`, `DELETE`,
  `MERGE` and `REPLACE`, so like every other write it is reported only when write loops are asked
  for. A `WITH ... INSERT` that adds the same row each time is one too.
- **The next few rows after each of two numbers are reported.** A loop over two readers that
  asks for ten messages after the last one each has read was taken for two pages. Where the
  source shows a loop over items, and the numbers are less than a page apart, it is a
  `repeated_statement` now. A baseline can gain entries from this.

### Fixed

- **With anyio 4.17, requests that a test sends at the same time to plain `def` endpoints of
  FastAPI or Starlette were reported as a repeat.** anyio 4.17 also keeps its threads from one
  test to the next. Their queries now belong to the test whose event loop they work for, where
  they could be left out of its findings and its budget before.
- A long list cut into chunks is no longer reported when a key is in it twice, and neither is a
  table read by ranges of its key from the last to the first.
- One list loaded in chunks is no longer reported when the statement names the list twice, as in
  `or_(T.a.in_(chunk), T.b.in_(chunk))`.

## [0.13.1] - 2026-12-27

### Fixed

- A baseline now keeps a repeated statement whose table has a name of three or more parts, such
  as `db.schema.table` in `text()`. The finding was reported as new on every run, and its entry
  as no longer occurring. Existing files match without an update. A line of `queryspy_ignore`
  copied from such an entry works now too.

## [0.13.0] - 2026-12-27

### Added

- **A finding names the loop.** Where queries live in functions of their own, the function that
  sends the query has nothing to fix. Under pytest the report now also says
  `in the loop at app/reports.py:34 in monthly_report()`. `Finding.loop` has it, and so do the
  JSON and SARIF reports.
- A run of the whole suite also names the markers whose `threshold=` hides nothing, next to the
  `allow_n_plus_one=True` that nothing needs.
- A line of `queryspy_ignore` can end with the loop, as a baseline entry is printed.

### Changed

- **A new loop over a query that is already in the baseline is a new finding.** The entry was
  only known by the function that sends the query, so any other loop over it passed
  `--queryspy-strict`. A baseline entry now has a `loop`. Entries without one stand for any
  loop, so upgrading fails nothing; run `--queryspy-baseline-update` once, on the whole suite,
  to write the loops down. If you merge baseline files with a script of your own, make `loop` a
  part of what it compares.
- Two loops over one query in the same test are two findings. Before, only the larger was
  reported.

### Fixed

- A `while` loop that sleeps between its rounds, such as a worker that looks for new messages,
  is no longer reported as an N+1.

## [0.12.1] - 2026-12-27

### Fixed

- **A project that always deselects some tests never had a run of the whole suite.** With
  `addopts = -m "not slow"`, entries that were gone were not reported or pruned, and an update
  kept them. The checks that judge the whole suite never ran either. Only what the command line leaves out counts now.
- In a project without `testpaths`, a run of one folder of tests, such as `tests/unit`, still
  counted as the whole suite, and an update removed the entries of the others.

## [0.12.0] - 2026-12-27

### Added

- **`blocking_query`: a synchronous query inside an `async def`**, which stops every
  other request of the process until the database answers. Work in a thread, async
  drivers and `create_all()` are not reported.
- **`missing_index`: a lookup by columns that no index starts with.** The filters of a
  query are compared with the indexes of the mapping and then of the database. No query
  plan is involved, because a plan for ten test rows says nothing about production.
- **`unused_eager_load`: a relationship that a query loads and no test reads.** One test
  cannot tell, so the verdict is given at the end of a run of the whole suite, also under
  pytest-xdist and with a baseline.

- **`unused_column`: a large column that a query loads and no test reads**, such as the
  text of every article in a list of titles. Only types that can hold a lot are looked at,
  and only when one query brought at least two objects. The verdict is one for the whole
  suite.

  SQLAlchemy has no event for reading an attribute, so the last two checks replace two parts
  of it while they are on and put them back afterwards. No other check does. The design notes
  say what exactly.

  All four are off until you name them.
- **`assert_constant_queries()`: more data must not mean more queries.** Measure the same work
  twice, with more rows the second time. It fails with every statement that ran more often, and
  needs no threshold.
- **`ignore()` takes the kinds to ignore**, as in `ignore("lazy_load")`. Anything else in the block
  is still reported. Without a name it ignores everything, as before.
- **A run of the whole suite names each `ignore()` and each `allow_n_plus_one=True` that hid
  nothing**, so they can be removed. It fails nothing.
- **`queryspy_ignore` leaves findings out everywhere**, by kind, label and place, as in
  `lazy_load AuditLog.*` or `n_plus_one * at app/admin/*`. The middlewares take the same lines
  as `ignore=`. A run of the whole suite names the lines that hid nothing.
- **`Recorder.snapshot()`: which statements ran, in order**, as a list of short texts to
  compare in a test. They have no values and no selected columns, and are the same on SQLite,
  PostgreSQL and MySQL for the same query. The `queryspy` fixture has it too.
- `--queryspy-baseline-update` says how many entries of each kind were added and removed.
- **`queryspy_fixtures = true` checks what runs before a test**: fixtures, and `setUp()` of a
  `unittest.TestCase`. A finding fails the run once, and not every test that uses the fixture.
- `record()` and both middlewares take `kinds=`, with the same names as
  `queryspy_fail_on`.
- `BlockingQueryError`, `MissingIndexError`, `UnusedEagerLoadError`, `UnusedColumnError` and
  `QueryGrowthError`.
- A page in the docs with every scenario that is checked, and the ones that do not work yet.
- A pytest run says when queryspy cannot read something in the installed SQLAlchemy, and
  what that means for the findings. Each part of SQLAlchemy it uses without a documented
  promise now has a default, which can only make it report less.

### Changed

- **A repeat whose loop is in a test is no longer reported.** A test that sends one
  request per case repeats the queries of the endpoint, and nothing in the application
  is wrong. A loop in a helper in `conftest.py` or below a `tests` directory counts as
  the test's too. `queryspy_test_loops = true` brings the old behaviour back.

- **Under pytest, the queries of threads that a test starts count**, for findings and for
  budgets, so a test that sends queries from a thread pool may go over its budget. A thread
  that was running before the test belongs to no test.
- **`setUp()` and `asyncSetUp()` of a `unittest.TestCase` no longer count**, like fixtures.
- Pages by several columns and a table read in ranges of its key are no longer reported as a
  repeat, nor are the two looks SQLAlchemy takes at a one-to-one relationship when it gets a
  new object.

- **Requests that a test sends at the same time are no longer reported as a repeat**, and
  neither are tasks that the test itself waits for: `asyncio.gather()`, task groups, clients in
  a thread pool. Nor are requests that a helper of the tests sends one after the other through
  `TestClient`. What one request or task repeats still is, and so is a `gather()` of the
  application. `queryspy_test_loops = true` brings the old behaviour back.
- `write_loop` leaves out rows that a library writes for the test with nothing of the
  application on the way, such as those of a factory.

- **The same query asked until its answer changes is no longer reported**: polling, `refresh()`
  in a loop that waits, and a queue read until it is empty. queryspy reads the source of the loop,
  and one that goes over items is still a repeat.
- Pages written as `text()` are no longer reported, and neither are short pieces of a list where the
  loop says that it splits one.
- `QueryRecord.ignored` can no longer be passed in. `QueryRecord.ignores` holds the blocks.

### Fixed

- The next few rows after each item, sorted by a text, were taken for pages and missed.
- **A second place with the same N+1 was not reported.** When one test or one request repeated
  the same thing in two functions, only the one that repeated more was named, and a baseline
  entry for it hid the other. Each is a finding of its own now.
- **`--queryspy-baseline-update` on a part of the suite removed the entries of every test that
  did not run.** Now only a run of the whole suite that passes removes entries. For the same
  reason a run of a part no longer reports entries as gone, and `--queryspy-baseline-prune`
  does nothing there.
- `--lf` and `--ignore` on the command line count as a part of the suite.
- The queries of a `unittest.IsolatedAsyncioTestCase` were never seen.
- Objects read with `select(...).from_statement(text(...))` in a loop were missed.
- On older SQLAlchemy 2.0 versions, the columns a subclass keeps in a table of its own
  were not reported when they were loaded one row at a time.

### Upgrading

A baseline may list loops that were in tests, or requests sent at the same time. They are
reported as stale: prune them with `--queryspy-baseline-prune`. It may also be missing a second
place in a test it already lists, which 0.11 did not report: fix it, or record it with
`--queryspy-baseline-update`.

## [0.11.3] - 2026-12-27

### Fixed

- A baseline now keeps a repeated statement whose table has a name of three or more parts, such
  as `db.schema.table` in `text()`. The finding was reported as new on every run, and its entry
  as no longer occurring. Existing files match without an update.

The same fix is in 0.13.1.

## [0.11.2] - 2026-12-27

### Fixed

- **A project that always deselects some tests never had a run of the whole suite.** With
  `addopts = -m "not slow"`, entries that were gone were not reported or pruned, and an update
  kept them. Only what the command line leaves out counts now.
- In a project without `testpaths`, a run of one folder of tests, such as `tests/unit`, still
  counted as the whole suite, and an update removed the entries of the others.

The same fixes are in 0.12.1.

## [0.11.1] - 2026-12-27

### Fixed

- **`--queryspy-baseline-update` on a part of the suite removed the entries of every test that
  did not run.** Now only a run of the whole suite that passes removes entries. For the same
  reason a run of a part no longer reports entries as gone, and `--queryspy-baseline-prune`
  does nothing there.

The same fix is in 0.12.0.

## [0.11.0] - 2026-12-26

### Added

- **`write_loop`: rows written one statement at a time.** An `INSERT`, `UPDATE` or
  `DELETE` per item, or a `flush()` or `commit()` in a loop, through the ORM, Core,
  `text()` or `exec_driver_sql()`. A savepoint per row, many rows per statement and a
  purge repeated until nothing is left are not reported.
- **`cartesian_load`: two collections joined into one query**, which returns a row for
  every pair of their items. It reports what SQLAlchemy joined, so `lazy="joined"` on
  the mapping counts too. On its own it raises the new `CartesianLoadError`.

  Both are off until asked for: name them in `queryspy_fail_on` or the marker's
  `fail_on=`, or pass `write_loops=True` and `cartesian_loads=True` to `record()` or
  to either middleware.
- A loop of `exec_driver_sql()` reads is a `repeated_statement`.

### Changed

- **Under pytest a repeat has to come from one place in your code, not only from one
  call in the test.** Two queries on two lines of a function the test calls once are no
  longer a loop. A window you open yourself with `record()` or `no_n_plus_one()` still
  counts over the whole block.
- **A suite run under queryspy is faster.** Each shape of statement is rendered once
  instead of once per record, and `greenlet` is no longer searched for on disk for every
  query where it is not installed. A suite of 300 short tests on SQLite took 30% longer
  under 0.10, or 45% without `greenlet`, and takes 7 to 10% longer now.

### Fixed

These were reported and are correct code:

- pages of a result, by `OFFSET` or by key, and a long list of ids split into chunks
- the queries `selectinload()` and `subqueryload()` run, when there are enough parents
  to split them or two relationships load the same table
- a relationship mapped as eager, reloaded by `refresh()` or with an expired object,
  which was called a lazy load
- `refresh()` of an object right after the flush that wrote it
- the `SELECT` the ORM runs by itself before a bulk `update()` or `delete()`

### Upgrading

A baseline written by an earlier version still works: entries that no longer match are
listed as stale, so record it again to drop them.

## [0.10.0] - 2026-12-25

### Added

- **A fourth finding, `call_in_transaction`: an HTTP request sent while a
  transaction is open.** Between a query and its commit the transaction keeps its
  connection and any row locks, so a slow answer from the other side drains the
  pool and blocks other writers. It is off until asked for: name it in
  `queryspy_fail_on` or in the marker's `fail_on=`, use the new
  `no_calls_in_transaction()`, or pass `external_calls=True` to `record()` or to
  either middleware. It covers `requests`, `urllib3` (and with it `boto3`),
  `httpx`, `httpx2` and `aiohttp`, sync and async. A test's own rollback
  transaction, rows the test inserted beforehand, calls to this machine and an
  in-process test client are not reported.

### Changed

- **`allow_n_plus_one=True` and `--queryspy-strict` are about N+1 only.** The
  marker no longer switches off a kind that is not an N+1, and the flag adds the
  N+1 kinds to the ones `queryspy_fail_on` names instead of replacing them.
  Nothing changes for a suite that does not name `call_in_transaction`.

## [0.9.0] - 2026-12-18

### Changed

- **Repeats are counted per step of a test, not over the whole test.** A test
  that loads a page, saves and loads the page again runs the page's queries
  twice without any loop, and was reported as an N+1. The pytest gate and the
  `queryspy` fixture now count within one step: one call in the test function.
  Two calls are two steps, even on one line; a loop in the test, or anywhere
  under one call, is one step and is still reported. It works through
  Starlette's and FastAPI's `TestClient`, an async client, sync and async
  endpoints, and middleware that runs the app in a task of its own. `threshold`
  counts within a step too, so a marker that raised it only to allow for
  sequential calls can go. An explicit `record()` or `no_n_plus_one()` block
  still counts over the whole block. Baseline entries that came from sequential
  calls are now listed as no longer occurring. A finding that repeats in
  one step and also ran once in an earlier one now names the place that repeats,
  which can show up as a new entry.

### Added

- **`--queryspy-baseline-prune`** removes the baseline entries that no longer
  occur and never adds one, for projects whose rule is that a baseline only
  shrinks. The gate still applies during the run, the entries that stay are not
  rewritten, and a run that does not pass leaves the file alone.

### Fixed

- **An entry from an exempt test is no longer called stale.** Findings were only
  recorded for a test that could fail on them, so with a baseline and no gate,
  or under `allow_n_plus_one=True`, the entries those tests had put in the
  baseline were listed as no longer occurring. They are now recorded whenever a
  baseline is in use.

## [0.8.1] - 2026-12-13

### Fixed

- **A finding inside a comprehension names the same function on every Python.**
  Python 3.11 runs a list, dict or set comprehension in a frame of its own, so
  a finding there was attributed to `<listcomp>`, `<dictcomp>` or `<setcomp>`;
  3.12 and later run it inside the function that holds it and name that
  function. The function is part of a baseline entry's identity, so a baseline
  recorded on one version did not match on the other. 3.11 now names the
  holder too. A generator expression keeps its own frame on every version and
  is unchanged.

## [0.8.0] - 2026-12-13

### Changed

- **A repeated statement is known to a baseline by its shape.** Adding a column
  to a model renamed every `SELECT` on its table, so the baseline read as all
  new after a migration and had to be rewritten, which hides whether anything
  really changed. A `repeated_statement` entry now has its outermost select
  list collapsed to `...` (`DISTINCT` kept) and its schema qualifiers dropped,
  so a new column, or a schema one engine renders and another does not, keeps
  the entry. A new `WHERE`, join, `DISTINCT` or call site is still new. Files
  written by earlier versions are reshaped as they load and keep matching; the
  next `--queryspy-baseline-update` writes the new labels.

### Fixed

- **A repeated probe is no longer reported.** 0.7 began recording statements
  sent straight to a `Connection` and `text()` reads, and with them the
  `SELECT 1` a test repeats to check a lock or a connection. A statement with
  no `FROM` and no bound parameter (`SELECT 1`, `SELECT now()`,
  `SELECT 1 FROM DUAL`) reads no table and does not depend on an item, so it
  cannot be one query per item. A function called with a parameter still
  counts. Checked on SQLite, Postgres and MySQL.

### Added

- **`queryspy_orm_only = true`** (and `record(orm_only=True)`) keeps the
  detection scope before 0.7: only statements the ORM runs as a `SELECT` are
  recorded, so loops of Core statements and `text()` reads are not reported. A
  suite can upgrade without new findings and turn the wider detection on later.
  Query counts and budgets still cover every statement.

## [0.7.0] - 2026-12-12

### Fixed

- **pytest-xdist.** Each worker used to write the report and the baseline
  from its own share of the tests, and the controller, which runs no tests,
  finished last and overwrote both: `pytest -n 2 --queryspy-baseline-update`
  wrote a baseline with no entries, the report came out empty, and every
  worker called the baseline entries it did not happen to run stale. Workers
  now hand their findings to the controller, which writes the report and
  settles the baseline once, from the whole run. If a worker crashes, the
  report is still written, the baseline is left unchanged and the run says
  which worker stopped, because a partial run must not prune entries.

### Added

- **Loops of statements sent straight to a `Connection` are reported** as
  `repeated_statement`, sync and async, with the line of the loop. Before,
  only statements run through a `Session` were recorded, so a Core
  `conn.execute(select(...))` loop went unreported. Only statements the
  application's own code passed to `execute()` count: the ones a dialect, the
  ORM, a migration tool or another library runs on its behalf are left out, so
  `create_all()` and reflection inside a test stay silent (checked on SQLite,
  Postgres and MySQL).
- **`text()` reads run through a `Session` are recorded.** SQLAlchemy does not
  parse textual SQL, so they were dropped as non-`SELECT`s; a `text()` whose
  first keyword is `SELECT` or `WITH` is now a read like any other.
- **Statements with their values formatted into the SQL group together.**
  `repeated_statement` compares statements with string and numeric literals
  replaced by `?`, so `text(f"... WHERE id = {i}")` in a loop is one finding,
  as the same loop with a bound parameter already was. Its label is written
  the same way. Baselines normalize the stored label on load, so a file written
  by 0.6 keeps matching.
- **A budget failure lists the statements it counted**, in order, each with
  the line of your code that ran it. A run of the same statement from the same
  line, the shape of an N+1, is one entry with its count. This applies to
  `queryspy_budget`, the marker's `max_queries`, `assert_max_queries()` and
  `assert_num_queries()`. `record(keep_statements=True)` and
  `Recorder.statements` expose the same list.

### Changed

- **More findings under `--queryspy-strict` and `queryspy_fail_on =
  repeated_statement`.** The new detection above can report loops that 0.6
  missed. `lazy_load` and `column_load` are unchanged, so a suite gating on
  those two only sees no difference.
- Recording costs about 1.5 µs more per statement (roughly 3% of the
  benchmark's baseline query time), for the `Connection` check.

## [0.6.0] - 2026-10-22

### Removed

- **Python 3.10**, which reached its end of life on 2026-10-01. `requires-python`
  is now `>=3.11`, so pip keeps a Python 3.10 project on queryspy 0.5.1.

## [0.5.1] - 2026-10-21

### Added

- **Python 3.15**, declared in the classifiers and run in the CI test matrix
  next to 3.10 through 3.14. The floor stays at 3.10.

## [0.5.0] - 2026-10-04

### Added

- **`queryspy_fail_on` takes a list of finding kinds** (#14). Besides `none` and
  `n_plus_one`, it accepts a comma-separated list of `lazy_load`,
  `column_load` and `repeated_statement`, and only those kinds fail a test; the
  rest are still recorded for reports and baselines. A suite can gate on the
  two precise detectors at once and adopt the repeated-statement backstop
  later. The `queryspy` marker takes the same values as `fail_on=` (a string
  or a list). An unknown name is a usage error, so a typo cannot turn the gate
  off; `--queryspy-strict` still gates on every kind.

### Fixed

- **A baseline no longer breaks when SQLAlchemy is upgraded to 2.1.** SQLAlchemy
  2.0 renders an ORM `SELECT` with an alias per column
  (`SELECT project.id AS project_id`) and 2.1 does not, and a
  `repeated_statement` finding's baseline identity included that text. After the
  upgrade every such entry reported "no longer occurs", and the same findings
  came back as new and failed `--queryspy-strict`. Baseline labels are now
  compared with every `AS <alias>` removed, both for findings and for entries
  read from a file, so existing baselines keep working on either version.
  Detection itself was unaffected.
- **The examples install `sqlalchemy[asyncio]`.** SQLAlchemy 2.1 no longer
  installs greenlet by default, and the async FastAPI example cannot import
  without it. Async applications need the same extra.

- The committed `[tool.mutmut]` config used deprecated keys and **crashed
  mutmut** on startup, so the workflow the constitution documented had never
  actually run.
- **The Flask example could fail under concurrent requests, and hid it as a
  wrong count.** Its engine was `sqlite://` with `StaticPool`: one DBAPI
  connection handed to every session, so two WSGI threads shared a connection
  record, one checked it in twice (SQLAlchemy's "Double checkin attempted"),
  and the other read rows back as `None` and died mid-request — which
  `test_concurrent_wsgi_requests_are_isolated` reported as `1 == 4` because it
  never looked at the status codes. Provoked deterministically with a tiny
  thread switch interval: 56 failed requests in 1,500 pairs; 0 after the fix.
  The example now uses a file database (SQLAlchemy's default `QueuePool`, one
  connection per thread, as a real SQLite deployment has), and the test asserts
  both responses were 200 before it compares counts. Attribution was never at
  fault; `main` had been red on that run since 2026-08-09. (#16)
- **`action.yml` was unparseable to Dependabot.** One unquoted input
  description contained `security-events: write`, which strict YAML reads as a
  nested mapping; GitHub's own Actions parser is lenient, so the action ran
  fine, but Dependabot's github-actions updater had failed every weekly run
  since 2026-08-09 and produced no actions bumps. Quoted. (#15)

- Dependabot was configured to send version updates for Python dependencies,
  which are declared as floors rather than pins. Those PRs changed nothing —
  CI resolves to the latest matching release regardless — while narrowing the
  declared floor, and would have arrived every week indefinitely. Version
  updates are now off for pip; **security updates are unaffected**, and GitHub
  Actions bumps stay on because those are genuinely pinned.


No library code changed, so there is nothing to release. What changed is the
evidence that the library works.

### CI

- A new job runs the suite and the examples' strict gate on the newest
  SQLAlchemy 2.0.x, against the same committed baseline as the 2.1 run.

### Testing

- **First mutation audit.** 1,547 mutants, **1,190 killed, 356 survived, 1
  timeout — a 77% score against a suite at 100% branch coverage.** Seven
  survivors were real gaps in the detection core and are now closed
  (`tests/test_mutation_gaps.py`), most notably: "findings are worst first" was
  documented in four places and asserted in none; a `continue` becoming `break`
  in the grouping loop would have let one harmless early query suppress every
  later finding; and the milliseconds conversion in timing could have been wrong
  by a factor of a million without a single test noticing, because every timing
  assertion only checked `> 0`.
- **`TESTING.md`** — the nine verification layers, what each one proves, which
  to run for what you changed, and the audit results.
- **`scripts/verify.sh`** — runs the whole hermetic ladder in about a minute;
  `--all` adds the real databases.

- **Real databases.** `tests/integration` runs the three detectors, source
  attribution, timing and the false-positive gate against **PostgreSQL and
  MySQL**, sync and async (`psycopg`, `asyncpg`, `pymysql`, `aiomysql`) — on top
  of the SQLite suite everything used to rest on. SQLite is in-process, uses `?`
  parameters and has its own driver, so "it works on SQLite" was never evidence
  that it worked anywhere else. The specs skip when the URLs are unset, so a
  clone still runs green without Docker; CI runs them with service containers
  and **fails if they skip**.
- **Unusual mappings and hand-edited input** (`tests/test_robustness.py`):
  nested relationship paths, self-referential trees, joined-table inheritance,
  two engines in one window, Core-level execution, an empty window,
  `threshold=1`, corrupt and partial baseline files, and a panel rendering fifty
  findings.
- **All three detectors now have end-to-end examples.** Previously only
  `lazy_load` did — including `repeated_statement`, which is the shape no
  relationship-load hook can see and therefore the strongest argument for the
  library.
- **Streaming WSGI responses, timing and thread concurrency** are exercised
  against the real Flask app, not only in unit tests.
- **The examples dogfood the gate they document.** Their deliberate N+1s live in
  a committed baseline and CI runs them under `--queryspy-strict`, so detection
  regressing in either direction — a new finding, or a known one disappearing —
  fails the build.
- A committed `compose.yaml` and `scripts/test-integration.sh` for running the
  gated suite locally.

### Documented behaviour that was previously only implicit

- On joined-table inheritance a finding names the mapper that **declares** the
  relationship (`Employee.notes`), not the one queried (`Manager`). That is
  correct — `selectinload(Employee.notes)` is the option that fixes it — and it
  is now asserted, including that the suggested fix actually resolves the
  finding.
- `QueryRecord.sql` is compiled with the **default** dialect, never the
  backend's, so a finding's identity and therefore a baseline entry stay stable
  across SQLite, Postgres and MySQL. Backend placeholder styles (`%(id_1)s`,
  `%s`, `?`) must never leak into it.

## [0.4.1] - 2026-08-09

### Fixed

- **Reporting could break the request it was observing.** The middleware reports
  from a `finally` around the application call, and nothing guarded it. A
  user-supplied `on_report` callback that raised — or a misconfigured logging
  handler — would fail a request that was otherwise healthy, and, worse,
  *replace* the application's own exception with the diagnostics one, destroying
  the traceback the developer needed.

  Reporting can no longer raise. Failures are logged with their own traceback
  rather than swallowed silently; if the logger is what broke, there is nowhere
  left to report it and the request still wins. Applies to both the ASGI and
  WSGI middleware.

  The pytest plugin always had this property — "a failing test body always wins"
  — and it simply had never been extended to the middleware.

### Added

- Dependabot for dev tooling and GitHub Actions. Nothing here reaches consumers
  (the production closure is SQLAlchemy alone), but an unmaintained toolchain
  rots quietly.

## [0.4.0] - 2026-08-08

Closes the two gaps against `nplusone` that were worth closing. The others —
unused eager-load detection, Django and Peewee support — remain declined, for
the reasons in the design notes.

### Added

- **WSGI middleware** (`queryspy.wsgi.QuerySpyMiddleware`) for Flask and any
  other WSGI application. Same options and same panel as the ASGI middleware.
  This is the half of `nplusone`'s audience the ASGI middleware could not reach.

  A WSGI app returns an *iterable*, and for a streaming response the queries
  keep coming after `__call__` has returned — so the recording window stays open
  and the returned iterable is wrapped. The report is emitted when it is
  exhausted or closed, whichever comes first, which means streaming responses
  are counted in full rather than reporting the one query issued before the body
  started.

- **`queryspy.ignore()`** — suppress findings for a block that is deliberately
  doing what queryspy would otherwise flag. Queries inside it are **still
  counted**: a query that ran, ran, and a budget that quietly under-reported
  would be worse than no budget. Nests, works outside a recording window, and
  follows the work across SQLAlchemy's greenlet bridge. Blunt by design — for
  tolerating specific known findings use a baseline, for tolerating more round
  trips raise the threshold.

- A Flask example under `examples/flask_app/`, asserted in CI like the others.

### Changed

- `RequestReport` moved to `queryspy._request` and the shared middleware
  behaviour to `queryspy._middleware`, so the two protocol modules hold only
  their own plumbing. `from queryspy.asgi import RequestReport` is unchanged.

## [0.3.0] - 2026-08-05

### Added

- **Debug panel** — the ASGI middleware can serve a self-contained HTML page at
  `/__queryspy__` (`panel=True`): recent requests, query counts, database time,
  and every finding with its source line and fix. No CDN, no external
  stylesheet, nothing fetched from anywhere. Off by default, with bounded
  history. It renders query *shapes* only — bind parameters are never captured
  anywhere in queryspy, so values cannot appear.
- **Query timing** — `Recorder.db_duration_ms` and `Recorder.slowest` measure
  time actually spent in the driver. Surfaced in query-count failures, in the
  middleware's log line and `RequestReport`, and in the panel. Reported per
  *window*, never per finding: attributing milliseconds to a finding would mean
  correlating the ORM and cursor layers, which the recorder refuses to do.
  Deliberately **not** a gate — wall-clock assertions are flaky in CI.
- **Baselines** — `--queryspy-baseline=PATH` tolerates known findings so the
  gate fails only on new ones, and `--queryspy-baseline-update` records them.
  Identity is `(kind, label, file, function)`, excluding line number, count and
  which test found it, so a baseline survives unrelated edits. Entries that stop
  occurring are reported rather than silently dropped.
- `scripts/benchmark.py`, committed so the performance claims in the docs stay
  checkable.

### Changed

- **Statement rendering is deferred**, cutting recording overhead from roughly
  172% to ~40% of baseline — queries go from 2.7x slower to about 1.4x.
  `str(state.statement)` is a full compile and used to run on every recorded
  query; `QueryRecord.sql` is now a `cached_property`, so only unclaimed records
  and the handful that become findings pay for it.

### Fixed

- **The docs named the wrong bottleneck.** The README, pytest guide and
  constitution all claimed stack capture was the largest per-query cost.
  Measured, it was around 9%; statement rendering was roughly half. Corrected,
  and the benchmark is now committed so the claim can be re-checked.
- Stale-baseline output said "1 baseline entry no longer occur".

## [0.2.0] - 2026-08-04

### Added

- **ASGI middleware** (`queryspy.asgi.QuerySpyMiddleware`) — a per-request query
  panel for FastAPI, Starlette and Litestar. Pure ASGI3, no framework
  dependency, no new packages. Reports counts and findings per request, with
  optional `x-queryspy-queries` / `x-queryspy-findings` headers and an
  `on_report` hook for routing to metrics.
- **Machine-readable reports** — `--queryspy-report=PATH` writes the whole
  session as JSON or SARIF (`to_json` / `to_sarif` are public). SARIF uploads to
  GitHub code scanning, putting each N+1 on the line of the pull request that
  causes it. Requesting a report collects without enforcing, and is written even
  when the run fails.
- **GitHub Action** (`action.yml`) — runs pytest with the report flag, uploads
  the SARIF, and preserves the pytest exit code. It deliberately does not
  install Python or your dependencies.
- **Documentation site** at <https://sqla-native.github.io/queryspy/>.
- `Finding.origin`, carrying the test node id into reports.

### Changed

- **Recording is now scoped to a context variable rather than a module global.**
  A global is correct for tests, where one window is open at a time, and wrong
  for a concurrent server: interleaved requests each recorded every other
  request's queries. Context copies at task creation mean a window still covers
  the tasks it spawns, while a window opened inside one request stays invisible
  to the others. Verified that context variables propagate across SQLAlchemy's
  greenlet bridge, so async lazy loads land in the window that caused them.
  Listener registration is refcounted separately, under a lock, because it is
  genuinely global.

### Not shipped

- **Unused eager-load detection**, deliberately. Measured: `AttributeEvents`
  exposes only mutation hooks with no read/get/access event,
  `InstanceState.unloaded` is empty after an eager load, and reading an
  attribute does not alter `state.dict`. The only routes are patching
  `InstrumentedAttribute.__get__` — precisely what killed `nplusone` — or taking
  over the user's entire model instrumentation. Declined rather than smuggled
  in; see the design notes.
- **Django ORM support.** Out of scope for `sqla-native`, and Django is the one
  ecosystem that already has working tools.

## [0.1.0] - 2026-08-04

Initial release.

### Added

- Recording window (`record()`) built entirely on SQLAlchemy 2.0's public
  `do_orm_execute` and `before_cursor_execute` events — no monkeypatching.
- Three detectors: `lazy_load` (keyed on `lazy_loaded_from`), `column_load`
  (deferred columns and post-commit refreshes), and `repeated_statement` (the
  strategy-agnostic backstop that catches `session.get()` loops).
- Source attribution: each finding names the line of your own code that
  triggered it, with an actionable `fix:` suggestion. Async lazy loads run
  inside a spawned greenlet with no application frames on its stack, so
  attribution walks the greenlet parent chain to recover the caller.
- Assertions: `assert_num_queries`, `assert_max_queries`, `no_n_plus_one`.
- pytest plugin: the `queryspy` fixture, `@pytest.mark.queryspy(...)`,
  `--queryspy-strict`, and the `queryspy_budget` / `queryspy_fail_on` /
  `queryspy_capture_stacks` ini options.
- Async support with no extra setup — `AsyncSession` wraps a sync `Session`,
  and listeners are registered on the class.

[0.18.3]: https://github.com/sqla-native/queryspy/releases/tag/v0.18.3
[0.18.2]: https://github.com/sqla-native/queryspy/releases/tag/v0.18.2
[0.18.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.18.1
[0.18.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.18.0
[0.17.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.17.0
[0.16.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.16.1
[0.16.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.16.0
[0.15.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.15.0
[0.14.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.14.0
[0.13.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.13.1
[0.13.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.13.0
[0.12.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.12.1
[0.12.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.12.0
[0.11.3]: https://github.com/sqla-native/queryspy/releases/tag/v0.11.3
[0.11.2]: https://github.com/sqla-native/queryspy/releases/tag/v0.11.2
[0.11.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.11.1
[0.11.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.11.0
[0.10.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.10.0
[0.9.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.9.0
[0.8.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.8.1
[0.8.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.8.0
[0.7.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.7.0
[0.6.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.6.0
[0.5.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.5.1
[0.5.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.5.0
[0.4.1]: https://github.com/sqla-native/queryspy/releases/tag/v0.4.1
[0.4.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.4.0
[0.3.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.3.0
[0.2.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.2.0
[0.1.0]: https://github.com/sqla-native/queryspy/releases/tag/v0.1.0
