# queryspy

**N+1 and query-budget detection for SQLAlchemy 2.0 — sync and async.**

Django developers get `assertNumQueries`, `nplusone`, and the Debug Toolbar.
SQLAlchemy developers get told to write their own `before_cursor_execute`
listener. queryspy is the missing piece: point it at the test suite you already
have and it names the line of your code that fires an N+1, with a fix you can
paste.

```
N+1 detected: 11 queries for User.addresses (lazy load)
  triggered from app/services/users.py:28 in list_users()
  SELECT address.id AS address_id, address.email AS address_email, ...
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

## Three ways to use it

<div class="grid cards" markdown>

-   __In your test suite__

    Fail any test that triggers an N+1.

    ```bash
    pytest --queryspy-strict
    ```

    [:octicons-arrow-right-24: pytest guide](pytest.md)

-   __In your running app__

    A per-request query panel for FastAPI, Starlette or Litestar.

    ```python
    app.add_middleware(QuerySpyMiddleware)
    ```

    [:octicons-arrow-right-24: ASGI guide](asgi.md)

-   __In CI__

    Annotate pull requests through GitHub code scanning.

    ```yaml
    - uses: sqla-native/queryspy@v0
    ```

    [:octicons-arrow-right-24: CI guide](ci.md)

</div>

## Why this exists

FastAPI with async SQLAlchemy is a common way to build a Python backend, and a lazy load in
a loop is as easy to write there as anywhere. queryspy finds it in the tests you already have.

It is built on `do_orm_execute`, the event SQLAlchemy 2.0 added, which says when a query is a
lazy load. Two checks that are off by default need more, and the
[design notes](design.md#the-one-patch) say what they replace, and for how long.

[About 360 scenarios](scenarios.md) are checked on every change, and the ones that
do not work yet are listed next to the others. The rules for pages, chunks and ranges are
also [modelled and proved in Lean](scenarios.md#what-is-proved). Most of queryspy is not.

!!! info "Not a profiler"

    queryspy is a testing and diagnostics tool. It does not change loader
    strategies, rewrite queries, or optimise anything. It tells you where the
    problem is and what to paste; the fix is yours.

## Coming from nplusone?

The two checks you know are here, for SQLAlchemy 2.0 and for async code:

| In nplusone | In queryspy |
| --- | --- |
| Lazy loads in a loop | [`lazy_load`](detectors.md), on by default |
| Unused eager loads | [`unused_eager_load`](detectors.md#unused_eager_load), off by default and judged over the whole test suite |
| `NPLUSONE_RAISE` in the tests | [`pytest --queryspy-strict`](pytest.md#command-line-and-ini) |
| `NPlusOneMiddleware`, `NPlusOne(app)` | `QuerySpyMiddleware` for [WSGI](wsgi.md) or [ASGI](asgi.md) |
| `with Profiler():` | [`with no_n_plus_one():`](pytest.md#assertions) |
| `with signals.ignore(signals.lazy_load):` | [`with queryspy.ignore("lazy_load"):`](pytest.md#ignoring-a-block) |
| `NPLUSONE_WHITELIST` | [`queryspy_ignore`](pytest.md#ignoring-something-everywhere), with lines such as `lazy_load User.*` |

New to you: repeated statements that are no lazy load, a `fix:` line with the code to paste,
[baselines](baseline.md) for a suite that already has findings, query budgets, and
[more checks](detectors.md#turning-the-others-on) to turn on.

Not here: Django and Peewee. Older SQLAlchemy than 2.0 is not supported either.

## Requirements

Python 3.11+, SQLAlchemy 2.0+ (CI runs the 2.0 floor, the newest 2.0.x and
2.1). Async code needs `sqlalchemy[asyncio]`, which brings greenlet: SQLAlchemy
2.1 no longer installs it by default.

Tested against **SQLite, PostgreSQL and MySQL**, sync and async (`psycopg`,
`asyncpg`, `pymysql`, `aiomysql`, `aiosqlite`), on Python 3.11 through 3.15.

The detectors, source attribution and timing are all exercised against real
database servers in CI, not only SQLite — and that job fails if the specs skip,
because a skipped suite reporting green looks like coverage that is not there.
