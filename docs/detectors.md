# What it catches

Three detectors find an N+1. They are applied in order of precision, and each
**claims** the queries it explains, so the same round trips are never reported
twice. Seven more are [off until you name them](#turning-the-others-on).

| Detector | Signal | Catches |
| --- | --- | --- |
| `lazy_load` | `ORMExecuteState.lazy_loaded_from` is set | A relationship lazily loaded once per parent row |
| `column_load` | `is_column_load` alone | A deferred column, or an attribute refreshed after commit, loaded per instance |
| `repeated_statement` | Identical SQL template repeated | Everything the ORM hooks cannot see |
| [`write_loop`](#write_loop) | One write statement per row, repeated | An `INSERT`, `UPDATE` or `DELETE` per item, a `flush()` or `commit()` in a loop |
| [`cartesian_load`](#cartesian_load) | Two collections joined into one query | `joinedload()` of two collections, whose rows multiply |
| [`blocking_query`](#blocking_query) | A synchronous driver called in the thread of a running event loop | A sync `Session` inside an `async def` |
| [`missing_index`](#missing_index) | The columns a query filters by, compared with the table's indexes | A lookup that reads the whole table |
| [`unused_eager_load`](#unused_eager_load) | A relationship loaded by an option and never read | A `selectinload()` that nothing needs any more |
| [`unused_column`](#unused_column) | A large column loaded and never read | An article's whole text, loaded for a list of titles |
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
expires them by default, so touching them reloads per instance. Where the query does not tell
the two apart, the hint names both causes: `undefer()` for a deferred column,
`expire_on_commit=False` for the refresh case. The columns of a subclass that has a table of its
own load the same way, and the hint is `selectin_polymorphic()`.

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

### What to do instead

The `fix:` line goes by what the query asks for:

| The query, for each item | What does it for all of them |
| --- | --- |
| rows by a key | `select(...).where(order.id.in_(ids))` |
| the same values every time | run it once and hand the answer on |
| a count, a sum, a maximum | the same function with `group_by()` |
| whether there is any | the keys that have one, `distinct()` |
| the newest one, or the first few | `func.row_number()` over the rows of each |

### Where the loop is

`user_by_id()` runs one query for one user, and there is nothing to fix in it. The loop that
calls it is what has to change, so under pytest a finding names that too:

```text
12 identical queries
  triggered from app/queries.py:9 in user_by_id()
  in the loop at app/reports.py:34 in monthly_report()
```

It is the innermost loop of your own code on the way to the query, for every kind that is
about repeats: `lazy_load`, `column_load`, `repeated_statement` and `write_loop`. Two loops
over one function are two findings, and
[two entries in a baseline](baseline.md#what-counts-as-the-same-finding).

A query that a coroutine gives to a thread is followed to the line that waits for it, for
`asyncio.to_thread()`, anyio and the `run_in_threadpool()` of Starlette and FastAPI. With
`loop.run_in_executor()` the way ends where the thread starts, so two calls of one helper
count as one place.

The line is left out when the loop is around the query itself, because that is the line
already shown. It is also left out when no loop is in sight: `map()`, a template or a
serializer repeats the call, a function calls itself, or the loop started a task or a thread
for each item. Outside pytest, `record()` and the middlewares name only where the query was
sent.

### Paging and chunks

Reading a table page by page repeats one statement on purpose, and so does
splitting a long list of ids. Neither is reported:

- **pages**: the page size stays the same and only the `OFFSET`, or only the key
  each page starts after, moves in one direction by a page or more
- **pages by several columns**: `(day, id) > (:day, :id)`, or the same written with `OR`
- **chunks**: only one `IN` list changes, no value appears twice, and every list
  has the same length except a shorter one. The full ones hold 50 values or more. A value
  may appear twice where the loop says that it cuts a list, as described below
- **ranges of a key**: `id >= 0 AND id < 1000`, then `id >= 1000 AND id < 2000`, each
  starting where the last one ended, or the same from the last key to the first

Pages written as `text()` are known by the words in front of the values: `LIMIT 10
OFFSET :start`, or `WHERE id > :last ... LIMIT 10`. A value may have a type, as in
`CAST(:last AS bigint)` or `(:last)::bigint`. Chunks are known there too, as `IN (1, 2)`,
as `IN (:a, :b)`, as pairs in `(a, b) IN (...)` and as an array in `= ANY(:ids)`. A list of
another length does not make it another query: a loop that writes the lines of each order into an
`IN` is one finding.

A shorter list is a chunk where the loop says so: `for start in range(0, len(ids), 20)`, or a
function called `batched`, `chunks`, `iter_chunks` or the like. Without that, two ids at a time look the
same as the two lines of each order, and are reported.

Asking for "the ten names after this one" for every customer, sorted by name, moves on like
pages do. It is reported where the loop compares with its own item, as in
`Customer.name > customer.name`, or gives it to SQL written by hand, as in
`{"name": customer.name}`. Where a helper makes that comparison it is missed, unless
the values go the wrong way: after `second <= 5` the next page is further down, so
`second <= 6` in a `for` loop over items is reported.

The same goes for two numbers less than a page apart, such as the last message that each of two
readers has seen. A `for` loop over page starts worked out in advance is reported as well when
its last step is shorter than a page. Leave that last start out, or page with a `while` loop.

Several tasks or threads that share out the pages or ranges of one table each see only some of
them, so there are gaps between those of one task. Ranges of a key are reported then, and so can
pages be that are read from the last to the first. Put an
[`ignore("repeated_statement")`](pytest.md#ignoring-a-block) around such a loop.

### Waiting for an answer

Asking the same question again is a repeat when each item of a list asks it, and none when the
code waits for the answer to change. queryspy reads the source of the loop to tell:

```python
while session.scalar(select(Job.state).where(Job.id == job_id)) != "done":
    time.sleep(1)  # not reported: the answer decides whether to go on

for order in orders:
    session.scalar(select(Settings.currency))  # reported: one answer would do
```

The same goes for `session.refresh(job)` until `job.state` changes, and for a queue that is
read until nothing is left. The answer may get another name on the way, as in `jobs =
result.scalars().all()` and then `if not jobs: break`. The values have to be the same every time, and the loop has to be
a `while`, a number of attempts such as `for attempt in range(5)`, or a list of pauses, as in
`for pause in (0.1, 0.5, 2)` with a `time.sleep(pause)`. Going over a list by number
with `range(len(orders))`, or by taking items out of it until it is empty, is a loop over items.
Where the source cannot
be read, the repeat is reported.

A `while` loop that sleeps between its rounds is left alone too, whatever it asks for. So is one
that waits for an event for some seconds: `stop.wait(5)`, `asyncio.wait_for(stop.wait(), 5)`, or
`await stop.wait()` in an `asyncio.timeout(5)` or in anyio's `move_on_after(5)`. Each
round of a worker is work of its own:

```python
while not stopping:
    session.scalars(select(Message).where(Message.id > last)).all()  # not reported
    time.sleep(5)
```

A `for` loop with a pause goes over items and is still reported, and so is a `for` loop inside
of a round. `sleep(0)` only lets other tasks run, so it does not count.

What is tried again after an error is left alone as well, in a loop or in a decorator:

```python
for attempt in range(3):
    try:
        return session.scalars(next_job).one()  # not reported
    except OperationalError:
        session.rollback()
```

It has to ask with the same values again. A retry for each item of a list is still reported, and
so are the retries of a library such as tenacity, whose loop is in its own code. The way to the
query says what is a retry, so this is known under pytest only.

## Turning the others on

`--queryspy-strict` and `n_plus_one` mean the three kinds above. Name the others:

```toml
[tool.pytest.ini_options]
queryspy_fail_on = "n_plus_one,write_loop,cartesian_load,blocking_query"
```

Outside pytest, `record()` and both middlewares take the same names:

```python
with record(kinds="write_loop,missing_index") as spy:
    ...
```

`write_loops=True`, `cartesian_loads=True` and `external_calls=True` still work and
name one kind each. All but `unused_eager_load`, `unused_column` and
`call_in_transaction` need a window that is not narrowed with `session=`.

## write_loop

The N+1 of writing:

```python
for order_id in order_ids:
    session.execute(update(Order).where(Order.id == order_id).values(status="shipped"))
```

```
write loop: 24 single-row statements for UPDATE orders
  triggered from app/orders.py:31 in ship()
  UPDATE orders SET status=:status WHERE orders.id = :id_1
  fix: write the rows together: update(...).where(...id.in_(ids)), or
  session.execute(update(...), rows) when each row gets values of its own
```

It covers the ORM, Core, `text()` and `exec_driver_sql()`, and a `flush()` or
`commit()` per item. A flush counts once, however many statements the ORM splits it
into. These loops have a reason and are left alone:

- many rows per statement: `add_all()` and one flush, a list of rows, a multi-row
  `VALUES`, arrays in `unnest()`, an `UPDATE` for each chunk of a long list, or with a `CASE`
  that has a value for each key
- a savepoint per row, so that a bad row can be skipped
- the same `UPDATE` or `DELETE` with the same values, run until nothing is left, or with a time
  that moves on, as in `while session.execute(delete(...).where(Log.at < now())).rowcount`. The
  same `UPDATE` for every item of a list is reported. Rows may move to another table on the way:
  `WITH old AS (DELETE ... RETURNING *) INSERT INTO archive ...`
- a write that is tried again after an error, with the same values or another `datetime`

A test that is rolled back at the end often gives its session
`join_transaction_mode="create_savepoint"`, where each `commit()` ends a savepoint. Those do not
count as a savepoint per row, so a `commit()` per item is reported there too. To skip a bad row,
open the savepoint with `session.begin_nested()`.

An `UPDATE` with a version column that is tried until its `rowcount` says that it worked is
reported, when a test makes it fail at first. It looks like a loop over items that stops at the
first one that is not there. Put it in an [`ignore()`](pytest.md#ignoring-a-block).

A worker that takes one job at a time is reported as well, when it reads a row with
`with_for_update(skip_locked=True)`, changes it and commits. The `UPDATE` for each job is on
purpose there, and looks like one for each item. Put an `ignore("write_loop")` around the loop, or
claim the job with one `UPDATE ... RETURNING`.

It is off by default because a test often creates its rows one at a time.

## cartesian_load

```python
select(Author).options(joinedload(Author.articles), joinedload(Author.links))
```

One query, so no count sees it. It returns a row for every pair of an article and a
link: 200 of each are 40,000 rows for one author, folded back into 400 objects.

```
cartesian load: Author.articles + Author.links joined side by side in one query (1x)
  triggered from app/authors.py:18 in profile()
  SELECT author.id, article_1.id AS id_1, link_1.id AS id_2 FROM author LEFT OUTER JOIN ...
  fix: load Author.links with selectinload() instead of joinedload(), or
  lazy='selectin' on the mapping: one more query each, and no row per pair
```

It reports what SQLAlchemy joined, so `lazy="joined"` on the mapping and two
collections inside a `selectinload()` count, and a chain such as
`joinedload(Author.articles).joinedload(Article.tags)`, a scalar next to a
collection and `contains_eager()` do not. One query is enough to report;
`threshold` does not apply. It cannot know that two collections stay small, which is
why it is off by default: wrap such a query in [`ignore()`](api.md).

## blocking_query

```python
@app.get("/orders/{order_id}")
async def show_order(order_id: int):
    with Session(engine) as session:  # a synchronous engine
        return session.get(Order, order_id)
```

An event loop does one thing at a time. While the driver waits for the database, no
other request of this process moves, however many are waiting.

```
blocking query: async def show_order() holds up the event loop (1x)
  triggered from app/orders.py:14 in show_order()
  SELECT orders.id, orders.customer_id FROM orders WHERE orders.id = ?
  fix: await it through an AsyncSession, or run the function that queries in a thread:
  await asyncio.to_thread(...)
```

One statement is enough to report; `threshold` does not apply. It is reported when a
synchronous driver runs in a thread whose event loop is running, under an `async def` of
your application. These are left alone:

- `asyncio.to_thread()`, an executor, and a plain `def` endpoint, which the framework
  runs in a thread
- async drivers, including what runs inside `run_sync()`
- `create_all()` and `drop_all()`
- a query that an `async def` test or one of its fixtures sends itself

Loops other than asyncio's are not looked at.

## missing_index

```python
select(Order).where(Order.customer_id == customer_id)  # no index on customer_id
```

It answers at once in a test, where the table holds ten rows. In production the
database reads every order to find those of one customer.

```
missing index: no index starts with orders.customer_id (1x)
  triggered from app/orders.py:22 in orders_of()
  SELECT orders.id, orders.customer_id FROM orders WHERE orders.customer_id = ?
  fix: index=True on orders.customer_id, and a migration that creates the index
```

It compares `=` and `IN` filters with the primary key, the unique constraints and the
indexes of the table. No `EXPLAIN` is run: on a table of ten rows every database prefers
to read them all. When the mapping knows of no fitting index, the database is asked
once per table, because a migration may have created one. Your own event listeners
see those questions; the query count and budgets do not.

It stays quiet when any other filter of the query can use an index, and for:

- `Boolean` and `Enum` columns, and the column that says which subclass a row is, where an
  index rarely helps. The same goes for a column whose name ends in `status`, `state`,
  `type`, `kind`, `stage`, `role`, `level` or `priority`
- an `OR`, a comparison with another column, `LIKE`, ranges and functions
- a `LIMIT` over an indexed `ORDER BY`
- views, and tables with an index on an expression
- `text()` and statements a test sends itself

What it cannot know is how large the table will be. A settings table with a dozen rows
needs no index, which is why this is off by default: list it in the
[baseline](baseline.md), or wrap the query in [`ignore()`](api.md).

## unused_eager_load

```python
def customers(session):
    return session.scalars(select(Customer).options(selectinload(Customer.orders)))
```

It costs a query and an object per order. When the page stops showing orders the option
stays, because nothing breaks.

```
unused eager load: nothing read Customer.orders (4x)
  triggered from app/customers.py:9 in customers()
  SELECT customer.id, customer.name FROM customer
  fix: drop the option that loads Customer.orders from this query, or pass it only
  where the rows are read
```

### One verdict for the whole suite

A function like this one serves many tests, and most of them look at something else. One
test that ignores the orders proves nothing. So with `unused_eager_load` in
`queryspy_fail_on` each test only takes notes, and the verdict comes at the end of the
run: an eager load is reported when **no test** read it. The run then fails, although
each of its tests passed.

Only a run of the whole suite can say that. With a file, `-k`, `-m` or `testpaths`
leaving tests out, or with a failed test, there is no verdict and the run says nothing
about eager loads. Under pytest-xdist the notes of all workers are put together.

To ask one test instead, name it in the marker. `record()` and the middlewares judge
their own window too:

```python
@pytest.mark.queryspy(fail_on="unused_eager_load")
def test_customer_page(client): ...
```

### What counts

Reading, setting or deleting the attribute, `inspect(obj).attrs`, pickling, and a delete
that cascades to it all count as a read. A relationship read for one row is used for all
of them. These say nothing:

- `lazy="selectin"` or `lazy="joined"` in the mapping: nobody wrote them in this query
- `contains_eager()`, whose join may be there to filter
- a relationship that was empty for every row
- everything below a relationship that is itself unread: only the topmost is named

Reading `obj.__dict__` directly is not seen. An eager load chained below a lazy load is
missed, and before SQLAlchemy 2.0.32 one chained below a `subqueryload()` is too.

SQLAlchemy has no event for reading an attribute, so this check and `unused_column`
[replace two parts of it](design.md#the-one-patch) while they are on. No other check does.

## unused_column

```python
def headlines(session):
    return [article.title for article in session.scalars(select(Article))]
```

Every query for `Article` brings the whole text of each article with it, and a list of
titles needs none of them. On ten test rows nobody notices.

```
unused column: Article.body came with 50 objects and nothing read it
  triggered from app/articles.py:14 in headlines()
  SELECT article.id, article.title, article.body FROM article
  fix: defer(Article.body) in the options of this query, or of the loader that brings
  Article in
```

Only columns that can hold a lot are looked at: `Text`, `JSON`, `LargeBinary`, arrays,
`HSTORE`, the long types of MySQL and vectors. A name or a number that nobody reads costs
next to nothing and is never reported. Nor is a query that brings a single object.

The verdict is one for [the whole suite](#one-verdict-for-the-whole-suite), like that of
`unused_eager_load`: a column is reported when no test read it after this query. These count
as a read of every column:

- a class or a function that uses `vars()` or `__dict__`
- Pydantic and SQLModel classes, and `composite()` attributes
- a FastAPI endpoint that returns the objects without a response model

A column below an eager load that is itself unread is left to `unused_eager_load`.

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
function. The two `get` calls are two steps, so nothing is reported. The same holds inside
the functions the test calls: two queries on two lines of your code are two places,
and only a repeat from one place is a loop. A loop is
one step however many times it goes round, whether it is in the test or
anywhere under one of its calls, so an endpoint that queries once per row is
reported from a single request.

A loop in the test itself is left out. A test that sends one request per case repeats
the queries of the endpoint, and there is nothing in the application to fix:

```python
def test_every_status(client):
    for status in ("open", "paid", "shipped"):
        assert client.get(f"/orders?status={status}").status_code == 200
```

The same goes for a helper in `conftest.py` or below a `test` or `tests` directory. A
helper in a test module outside of such a directory still counts as the application's.
A loop inside a library, such as a serializer, that is called once per pass of a test's loop
is missed.

Requests that a test sends at the same time are told apart as well, and so are the tasks it
waits for. What one of them repeats is still reported:

```python
async def test_two_buyers_and_one_seat(client):
    await asyncio.gather(client.post("/seats/7"), client.post("/seats/7"))
```

That holds for `asyncio.gather()`, task groups, and clients in a thread pool, with an ASGI or
a WSGI application. The same goes for requests that a helper of the tests sends one after the
other through `TestClient`. A `gather()` that the application writes is a loop of the
application, except where it sends requests to itself: those can be missed.

For `write_loop`, rows that a library writes for the test are the test's too, such as those
of `UserFactory.create_batch(10)`.

`queryspy_test_loops = true` reports all of these again.

It holds when the query is not issued under the test's own stack: through
`TestClient`, an async client, sync and async endpoints, and middleware that
runs the app in a task of its own. If the test function cannot be found, for
example in a doctest or while fixtures set up, the statements are compared with
each other as one step.

This applies to the gate and to the `queryspy` fixture. A `record()` or
`no_n_plus_one()` block counts over the whole block, because you chose what goes
inside it.

## Which queries belong to a test

Those between the start and the end of the test function, wherever they run:

- **threads** that start while the test runs count, a `ThreadPoolExecutor` for one, and
  `ignore()` reaches them too. A thread that was already running, started by an earlier test
  or by the framework, belongs to no test, unless it runs an endpoint for an event loop that
  the test started. Outside pytest, `record()` covers its own thread
  and the tasks it starts
- **set-up** does not count: fixtures, and `setUp()` and `asyncSetUp()` of a
  `unittest.TestCase`

This holds for findings and for query budgets alike.

### Checking the set-up too

A fixture that calls your code can have an N+1 like any other caller. With
`queryspy_fixtures = true` each fixture, and each `setUp()`, is looked at on its own:

```text
queryspy: found in what runs before the tests

N+1 detected: 40 queries for Order.lines (lazy load)
  triggered from app/invoices.py:18 in create_all()
  fix: .options(selectinload(Order.lines))
```

It fails the run and not a test, once for each place, however many tests use the fixture. The
kinds are those of `queryspy_fail_on`, without the two that need the whole suite. A loop that a
fixture writes itself is left alone, like one in a test, and budgets and markers do not apply.
What runs after a `yield`, in `tearDown()` or in a cleanup is never looked at. pytest's own
`setup_method()` and `setUpClass()` are not looked at either.

## What it will not flag

A tool that flags correct code gets uninstalled the same day, so a false alarm on common,
correct code blocks a release. The
[scenarios page](scenarios.md) lists how much is checked, and what is known not to work.
None of these produce a finding:

- a single query
- `selectinload` — two queries **by design**, more for thousands of parents
- `subqueryload` — likewise
- `joinedload` — one query
- `undefer`
- a relationship configured `lazy="selectin"` loaded over a batch of parents
- bulk inserts and updates
- autoflush INSERTs preceding a SELECT
- `metadata.create_all()`, `drop_all()` and reflection inside a test
- statements that differ in shape, not only in their values
- a probe repeated: `SELECT 1`, `SELECT now()`, a lock or session check
- the same call made twice, one after the other, in a test or in the code it calls
- a loop written in a test
- pages of a result, and a long list or range of ids split into chunks
- polling: the same question until its answer changes
- the two looks SQLAlchemy takes at a one-to-one relationship when it gets a new object
- `refresh()` right after the flush that wrote the object
- the `SELECT` the ORM runs by itself before a bulk `update()` or `delete()`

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
pytest it counts within [one step](#repeats-are-counted-per-step-of-a-test). A run of the
whole suite [names the markers](pytest.md#ignoring-a-block) whose `threshold` nothing needs.
Prefer a query budget when what you actually care about is the total.
