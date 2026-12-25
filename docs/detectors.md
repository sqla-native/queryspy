# What it catches

Three detectors find an N+1. They are applied in order of precision, and each
**claims** the queries it explains, so the same round trips are never reported
twice. A fourth, off until you ask for it, finds a different problem.

| Detector | Signal | Catches |
| --- | --- | --- |
| `lazy_load` | `ORMExecuteState.lazy_loaded_from` is set | A relationship lazily loaded once per parent row |
| `column_load` | `is_column_load` alone | A deferred column, or an attribute refreshed after commit, loaded per instance |
| `repeated_statement` | Identical SQL template repeated | Everything the ORM hooks cannot see |
| [`call_in_transaction`](#call_in_transaction) | An HTTP client is called while a transaction is open | A payment, an email or an S3 upload between a query and its commit |

The default threshold is **2**: two identical round trips is already the N+1
shape, one per parent row. A higher default would let a two-item collection slip
through unreported.

## lazy_load

The classic. One query for the parents, then one more per parent:

```python
for user in session.scalars(select(User)).all():
    print(user.addresses)  # one query, per user
```

```
N+1 detected: 3 queries for User.addresses (lazy load)
  fix: .options(selectinload(User.addresses))
```

For a many-to-one the suggestion changes to `joinedload`, because the row is
already on the other side of the join.

## column_load

Deferred columns behave the same way, one round trip per instance:

```python
for user in session.scalars(select(User)).all():
    print(user.bio)  # bio is deferred: one query, per user
```

The same signal fires for attributes refreshed after a commit — SQLAlchemy
expires them by default, so touching them reloads per instance. The two share a
signature at the event level, so the hint names both causes: `undefer()` for a
deferred column, `expire_on_commit=False` for the refresh case.

## repeated_statement

This one matters more than it looks. None of these are ORM lazy loads, so no
relationship-load hook will ever fire for them — but they are still N round
trips where one would do:

```python
for user_id in user_ids:
    session.get(User, user_id)  # N queries
```

```python
for user_id in user_ids:
    user = await repo.get_user(user_id)  # N queries, through your own layer
```

It also catches the case where parents are fetched one at a time while
relationships are eagerly configured — measured at 6 queries across two repeated
templates, with `lazy_loaded_from` unset on every one.

It is not limited to the ORM. A loop of Core statements on a `Connection`, sync
or async, and a loop of `text()` reads count too:

```python
with engine.connect() as conn:
    for user_id in user_ids:
        conn.execute(select(users).where(users.c.id == user_id))  # N queries
```

Statements are compared with their literal values replaced by `?`, so a loop
that formats each value into the SQL - `text(f"... WHERE id = {user_id}")` - is
the same finding as one that binds it.

Only statements your own code passes to `execute()` are considered. The Core
statements a dialect runs to check a table exists or to reflect it, and the
ones the ORM or another library runs for you, are not yours and are never
reported.

A probe is never a repeat: a statement with no `FROM` and no bound parameter,
such as `SELECT 1`, `SELECT now()` or MySQL's `SELECT 1 FROM DUAL`. Nothing in
it depends on an item, so running it again in a test is a ping, a clock read
or a lock check, not one query per item. A function called with a parameter is
not a probe, so `SELECT balance(:account_id)` once per account is still
reported. A constant written with `literal()` renders as a parameter; write
`select(1)` or `text("SELECT 1")` for a probe.

Suites that adopted queryspy before 0.7 and are not ready for the Core and
`text()` loops yet can keep the old scope with `queryspy_orm_only = true` (or
`record(orm_only=True)`): only statements the ORM runs as a `SELECT` are
recorded. The query count and budgets still cover every statement.

## call_in_transaction

A transaction starts at the first query and lasts until the commit. Whatever
happens in between, it keeps its connection and every row it locked:

```python
def pay(session, order_id):
    order = session.get(Order, order_id, with_for_update=True)
    requests.post("https://api.example.com/charges", json=...)  # up to 30 seconds
    order.paid = True
    session.commit()
```

While the other side is thinking, the database shows this connection as `idle in
transaction`. When it slows down, every request like this one holds a connection,
and the pool runs out for requests that never call it.

```
outside call in an open transaction: POST api.example.com (1x)
  triggered from app/payments.py:12 in pay()
  last statement: SELECT "order".id, "order".paid FROM "order" WHERE ...
  fix: call it before the first query or after session.commit(): until it answers,
  the transaction keeps its connection and any row locks
```

One call is enough to report; `threshold` does not apply.

### Turning it on

It is not an N+1, so `--queryspy-strict` and `n_plus_one` do not include it. Name
it:

```toml
[tool.pytest.ini_options]
queryspy_fail_on = "n_plus_one,call_in_transaction"
```

or check one block:

```python
from queryspy import no_calls_in_transaction

with no_calls_in_transaction():
    pay(session, order_id)
```

`record(external_calls=True)` records without failing, and both middlewares take
`external_calls=True`.

### Which clients

`requests`, `urllib3`, `httpx`, `httpx2` and `aiohttp`, sync and async, and what is
built on them: `boto3` goes through `urllib3`. None of these has a hook that covers
the whole process, so queryspy wraps one method of each for as long as a window is
open and puts the original back afterwards. A client is only wrapped if your
application has already imported it.

Only the method and the host are reported. The path and the query string can hold
a token or a customer's id, so they are never recorded.

A mocked call is seen too, with `responses`, `respx`, `pytest-httpx` or
`httpx.MockTransport`. The exception is a mock that replaces the very method
queryspy wraps, `requests_mock` for one: start it in a fixture, not inside the
test, so that queryspy wraps the mock.

### What it leaves out

- a call before the first query, or after a commit, a rollback or a close
- the transaction that wraps a test in order to roll it back: the session's own
  commit is what counts
- rows the test inserted before it called your code, which is an earlier
  [step](#repeats-are-counted-per-step-of-a-test)
- a transaction another task or thread holds, so a call handed to
  `asyncio.gather()` or to a worker thread is missed
- an engine or connection in `AUTOCOMMIT`, where nothing is held
- `localhost`, loopback addresses and in-process transports such as `TestClient`
- a database driver that speaks HTTP: there the request is the query

## Repeats are counted per step of a test

A test does one thing after another, and the same queries run again without any
loop:

```python
def test_rename(client):
    client.get("/projects")  # lists the projects
    client.post("/projects/1", data={"name": "x"})
    client.get("/projects")  # lists them again
```

Under pytest, a repeat is counted within one **step**: one call in the test
function. The two `get` calls are two steps, so nothing is reported. A loop is
one step however many times it goes round, whether it is in the test or
anywhere under one of its calls, so an endpoint that queries once per row is
reported from a single request.

It holds when the query is not issued under the test's own stack: through
`TestClient`, an async client, sync and async endpoints, and middleware that
runs the app in a task of its own. If the test function cannot be found, for
example in a doctest or while fixtures set up, the statements are compared with
each other as one step.

This applies to the gate and to the `queryspy` fixture. A `record()` or
`no_n_plus_one()` block counts over the whole block, because you chose what goes
inside it.

## What it will not flag

A tool that flags correct code gets uninstalled the same day, so the
false-positive suite is a release gate weighted equally with detection. None of
these produce a finding:

- a single query
- `selectinload` — two queries **by design**
- `subqueryload` — likewise
- `joinedload` — one query
- `undefer`
- a relationship configured `lazy="selectin"` loaded over a batch of parents
- bulk inserts and updates
- autoflush INSERTs preceding a SELECT
- `metadata.create_all()`, `drop_all()` and reflection inside a test
- statements that differ in shape, not only in their values
- a probe repeated: `SELECT 1`, `SELECT now()`, a lock or session check
- the same call made twice, one after the other, in a test

!!! warning "Why `is_relationship_load` is not the signal"

    `selectinload` and `subqueryload` both report `is_relationship_load=True`.
    A detector keyed on that flag would report the **fix** as the bug. Only
    `lazy_loaded_from` separates them — see the [design notes](design.md).

## Tuning the threshold

```python
with no_n_plus_one(threshold=5):
    ...
```

```python
@pytest.mark.queryspy(threshold=5)
def test_batch_job(session): ...
```

Raise it when a small, bounded number of round trips is genuinely acceptable.
There is no need to raise it for a test that makes the same call twice: under
pytest it counts within [one step](#repeats-are-counted-per-step-of-a-test).
Prefer a query budget when what you actually care about is the total.
