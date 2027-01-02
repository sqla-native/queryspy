# queryspy

**N+1 and query-budget detection for SQLAlchemy 2.0 — sync and async.**

Django developers get `assertNumQueries`, `nplusone`, and the Debug Toolbar.
SQLAlchemy developers get told to write their own `before_cursor_execute`
listener. `queryspy` is the missing piece: point it at your existing test suite
and it tells you which line of your code fires an N+1, and what to do about it.

```
N+1 detected: 11 queries for User.addresses (lazy load)
  triggered from app/services/users.py:28 in list_users()
  SELECT address.id AS address_id, address.email AS address_email, address.user_id ...
  fix: .options(selectinload(User.addresses))
```

Queries often live in functions of their own, with the loop somewhere else. Then it names both:

```
12 identical queries
  triggered from app/queries.py:9 in user_by_id()
  in the loop at app/reports.py:34 in monthly_report()
  SELECT user.id, user.name FROM user WHERE user.id = :id_1
  fix: fetch User in one statement - e.g. select(...).where(user.id.in_(ids)) - instead of one query per item
```

## Install

```bash
pip install queryspy
```

One runtime dependency: SQLAlchemy. The pytest plugin registers itself.

**[Full documentation →](https://sqla-native.github.io/queryspy/)**

## Quick start

Run your existing suite in strict mode and see what lights up:

```bash
pytest --queryspy-strict
```

Or assert deliberately, in the tests where it matters:

```python
from queryspy import assert_max_queries, no_n_plus_one


def test_list_users(session):
    with no_n_plus_one():
        list_users(session)


def test_list_users_is_two_queries(session):
    with assert_max_queries(2):
        list_users(session)
```

Or test for an N+1 by its definition: more data must not mean more queries.

```python
def test_list_users_whatever_their_number(session):
    with assert_constant_queries() as measured:
        with measured():
            list_users(session)
        add_users(session, 5)
        with measured():
            list_users(session)
```

[How it compares the two →](https://sqla-native.github.io/queryspy/pytest/#more-data-no-more-queries)

Mark the places where an N+1 is a deliberate trade-off:

```python
@pytest.mark.queryspy(allow_n_plus_one=True)
def test_admin_report(session): ...
```

Or, in application code, for a block you know is doing round trips on purpose:

```python
with queryspy.ignore("lazy_load"):
    for account in accounts:
        audit(account.owner)
```

Queries there are still counted, and other mistakes in the block are still reported. A run of
the whole suite names the blocks that no longer hide anything.

## What it catches

Three detectors find an N+1. They are applied in order of precision, and each
claims the queries it explains, so nothing is reported twice. Seven more are off
until you name them in `queryspy_fail_on`.

| Detector | Catches |
|---|---|
| `lazy_load` | A relationship lazily loaded once per parent row |
| `column_load` | A deferred column, or an attribute refreshed after commit, loaded per instance |
| `repeated_statement` | The same statement executed N times — a `session.get()` loop, parents fetched one at a time, a Core `connection.execute()` or `text()` query in a loop, anything the ORM hooks cannot see |
| [`write_loop`](https://sqla-native.github.io/queryspy/detectors/#write_loop) | An `INSERT`, `UPDATE` or `DELETE` per row, or a `flush()` or `commit()` in a loop |
| [`cartesian_load`](https://sqla-native.github.io/queryspy/detectors/#cartesian_load) | Two collections joined into one query, which returns a row for every pair of their items |
| [`blocking_query`](https://sqla-native.github.io/queryspy/detectors/#blocking_query) | A synchronous query inside an `async def`, which stops every other request of the process until it is answered |
| [`missing_index`](https://sqla-native.github.io/queryspy/detectors/#missing_index) | A lookup by columns that no index starts with, so the database reads the whole table |
| [`unused_eager_load`](https://sqla-native.github.io/queryspy/detectors/#unused_eager_load) | A relationship that a query loads and no test ever reads |
| [`unused_column`](https://sqla-native.github.io/queryspy/detectors/#unused_column) | A large column, such as the text of every article in a list, that no test ever reads |
| [`call_in_transaction`](https://sqla-native.github.io/queryspy/detectors/#call_in_transaction) | A `requests`, `urllib3`, `httpx` or `aiohttp` call between a query and its commit, which keeps the connection and any row locks until the other side answers |

[About 370 scenarios](https://sqla-native.github.io/queryspy/scenarios/) are checked on
every change: mistakes that must be reported, and correct code that must not be. The page
also lists what is known not to work.

The third matters more than it looks. A loop of `await session.get(User, uid)`
is not an ORM lazy load at all — no relationship-load hook will ever fire for
it — but it is still N round trips where one would do. Statements that differ
only in inlined literals (`WHERE id = 1`, `WHERE id = 2`) count as the same
statement.

## Async

Async is not symmetric with sync, and it is worth knowing why.

In async SQLAlchemy a plain lazy load raises `MissingGreenlet` rather than
silently N+1'ing, so the classic lazy-load bug is loud. What is *quiet* in async
code is:

```python
users = (await session.scalars(select(User))).all()
for user in users:
    await user.awaitable_attrs.addresses  # one query per user
```

`queryspy` catches that (it does set `lazy_loaded_from`), along with
`session.get()` loops and per-item repository calls. `AsyncSession` needs no
special setup — it wraps a sync `Session`, and the listeners are registered on
the class.

Async findings are attributed to your source line too. That takes a little work:
SQLAlchemy runs an async lazy load inside a spawned greenlet whose stack holds
no application frames at all, so `queryspy` walks up the greenlet chain to find
the caller. Without that, exactly the case you most want to diagnose would
report with no source line.

## In your running app

A per-request query panel for FastAPI, Starlette, Litestar — or Flask and
anything else on WSGI. No framework dependency, no new packages.

```python
from queryspy.asgi import QuerySpyMiddleware  # FastAPI, Starlette, Litestar

app.add_middleware(QuerySpyMiddleware, budget=10)

from queryspy.wsgi import QuerySpyMiddleware  # Flask, Pyramid, Bottle

app.wsgi_app = QuerySpyMiddleware(app.wsgi_app, budget=10)
```

```
WARNING queryspy: GET /projects - 12 queries in 41.3ms

N+1 detected: 11 queries for Project.tasks (lazy load)
  triggered from app/api/projects.py:31 in list_projects()
  fix: .options(selectinload(Project.tasks))
```

Or open the panel — the thing FastAPI has never had a Debug Toolbar equivalent
for:

```python
app.add_middleware(QuerySpyMiddleware, panel=True)  # then GET /__queryspy__
```

Recent requests, query counts, how much of the wall clock was actually spent in
the database, and every finding with its source line and fix. One self-contained
HTML page — no CDN, nothing fetched from anywhere. Off by default.

Concurrent requests are isolated from each other: recording is scoped to a
context variable, so interleaved requests never record each other's queries.
Failed requests still report — the report is most useful precisely when the
request blew up.

[ASGI guide →](https://sqla-native.github.io/queryspy/asgi/)

## In CI

```bash
pytest --queryspy-report=queryspy.sarif
```

SARIF uploads to GitHub code scanning, which puts each N+1 as an annotation on
the line of the pull request that causes it. There is an Action for the whole
sequence:

```yaml
permissions:
  security-events: write

- uses: sqla-native/queryspy@v0
  with:
    args: tests/
```

Requesting a report **collects without enforcing** — outcomes are unchanged
unless you also gate. Adopting the report first and the gate second is usually
the shorter path on a suite that has never been measured.

Under pytest-xdist each worker hands its findings to the controller, which
writes the report and the baseline once, from the whole run. If a worker
crashes, the report is still written and the baseline is left unchanged.

[CI guide →](https://sqla-native.github.io/queryspy/ci/)

## Adopting it on a codebase that already has N+1s

Turning the gate on and watching twenty tests go red is how a linter gets
switched back off. Record what is already there, then fail only on new ones:

```bash
pytest --queryspy-baseline=queryspy-baseline.json --queryspy-baseline-update
pytest --queryspy-baseline=queryspy-baseline.json --queryspy-strict
```

A finding is identified by `(kind, label, file, function)` — not by line number,
count, or which test found it — so the baseline survives unrelated edits instead
of expiring on every reformat. Entries that stop occurring get reported, and
`--queryspy-baseline-prune` removes them without ever adding one.

[Baselines →](https://sqla-native.github.io/queryspy/baseline/)

## API

| | |
|---|---|
| `record()` | The recording window. `spy.query_count`, `spy.findings()`. |
| `assert_num_queries(n)` | Exactly `n` statements. |
| `assert_max_queries(n)` | At most `n` statements. |
| `assert_constant_queries()` | More data, and no more statements. |
| `no_n_plus_one()` | No N+1. |
| `no_calls_in_transaction()` | No HTTP request while a transaction is open. |

Query counts are **statements that reached the driver**, flushes included — the
same thing Django's `assertNumQueries` counts. Timing is available too
(`spy.db_duration_ms`, `spy.slowest`), and it is often the real story: twelve
queries where one takes 31 of the 39 milliseconds is a slow query wearing an
N+1's clothes.

Every failure subclasses `AssertionError`, so pytest renders it like a failed
`assert`. A failing test body always wins over a queryspy assertion; your own
exception is never masked.

### pytest options

| Option | Effect |
|---|---|
| `--queryspy-strict` | Fail any test that triggers an N+1 |
| `queryspy_budget = 10` | Maximum statements per test; a failure lists the statements in order |
| `queryspy_fail_on = n_plus_one` | The ini equivalent of `--queryspy-strict` |
| `queryspy_fail_on = lazy_load,column_load` | Fail only on the listed finding kinds |
| `queryspy_fail_on = n_plus_one,write_loop,missing_index` | Also fail on kinds that are off by default |
| `queryspy_ignore = lazy_load User.*` | Leave these findings out everywhere, one on each line |
| `queryspy_test_loops = true` | Also report a repeat whose loop is in the tests |
| `queryspy_fixtures = true` | Also check what fixtures and `setUp()` do |
| `queryspy_capture_stacks = false` | Skip source attribution |
| `queryspy_orm_only = true` | Report only ORM loops, as before 0.7 |
| `queryspy` fixture | A live recorder, for tests that want to inspect queries themselves |

## Coming from nplusone?

The two checks you know are here, for SQLAlchemy 2.0 and for async code:

| In nplusone | In queryspy |
|---|---|
| Lazy loads in a loop | `lazy_load`, on by default |
| Unused eager loads | `unused_eager_load`, off by default and judged over the whole test suite |
| `NPLUSONE_RAISE` in the tests | `pytest --queryspy-strict` |
| `NPlusOneMiddleware`, `NPlusOne(app)` | `QuerySpyMiddleware` from `queryspy.wsgi` or `queryspy.asgi` |
| `with Profiler():` | `with no_n_plus_one():` |
| `with signals.ignore(signals.lazy_load):` | `with queryspy.ignore("lazy_load"):` |
| `NPLUSONE_WHITELIST` | `queryspy_ignore`, with lines such as `lazy_load User.*` |

New to you: repeated statements that are no lazy load, a `fix:` line with the code to paste,
[baselines](https://sqla-native.github.io/queryspy/baseline/) for a suite that already has
findings, query budgets, and
[more checks](https://sqla-native.github.io/queryspy/detectors/#turning-the-others-on) to turn on.

Not here: Django and Peewee. Older SQLAlchemy than 2.0 is not supported either.

## Checked with proofs

When a repeat is left alone is the hard part of a tool like this. The rules for pages, chunks and
ranges, how a loop is told from code that only jumps back, and what a baseline tolerates are
modelled in [Lean 4](https://github.com/sqla-native/queryspy-proofs), a language for proofs that a machine checks. Writing the proofs turned up
errors that no test had, and each is fixed or listed as a limit. They cover these parts and not the
whole of queryspy: [what is proved, and what is not](https://sqla-native.github.io/queryspy/scenarios/#what-is-proved).

## What it does not do

Not a profiler, not a query optimiser, not a production APM. It does not change
loader strategies or rewrite queries. It tells you where the problem is and what
to paste; the fix is yours.

Django is out of scope. This is `sqla-native`, and Django is the one
ecosystem that already has working tools.

## Requirements

Python 3.11+, SQLAlchemy 2.0+ (CI runs the 2.0 floor, the newest 2.0.x and
2.1). Async code needs `sqlalchemy[asyncio]`, which brings greenlet: SQLAlchemy
2.1 no longer installs it by default.

Tested against **SQLite, PostgreSQL and MySQL**, sync and async (`psycopg`,
`asyncpg`, `pymysql`, `aiomysql`, `aiosqlite`), on Python 3.11 through 3.15. The
real-database suite runs in CI and fails if it skips.

## License

MIT
