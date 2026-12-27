# API reference

## Assertions

All the context managers live in `queryspy`:

```python
from queryspy import (
    assert_constant_queries,  # more data, and no more statements
    assert_max_queries,  # at most n statements
    assert_num_queries,  # exactly n statements
    no_calls_in_transaction,  # no HTTP request while a transaction is open
    no_n_plus_one,  # no N+1
    record,  # record only
)
```

Each accepts an optional `session=` to narrow ORM-level records to one session, except
`assert_constant_queries()`, which takes nothing and gives a function to
[measure with](pytest.md#more-data-no-more-queries).
`record()` also accepts `capture_stacks=False`, `keep_statements=True` and
`orm_only=True`, which records only what the ORM runs as a `SELECT`, as before
0.7. `kinds=` names what to record besides an N+1, as a string or a list of the names in
[Finding](#finding). `external_calls=True`, `write_loops=True` and `cartesian_loads=True`
are the older way to name `call_in_transaction`, `write_loop` and `cartesian_load`.
`no_n_plus_one()` accepts `threshold=`.

`ignore("lazy_load", ...)` keeps a block [out of the findings](pytest.md#ignoring-a-block), for
the kinds it names or for all of them.

## Recorder

Returned by every context manager.

| Member | Type | Meaning |
| --- | --- | --- |
| `query_count` | `int` | Statements that reached the driver, flushes included |
| `db_duration_ms` | `float` | Time actually spent in the driver |
| `slowest` | `SlowStatement \| None` | The single slowest statement, with its duration |
| `orm_records` | `list[QueryRecord]` | ORM-level executions |
| `call_records` | `list[CallRecord]` | HTTP requests sent while a transaction was open: `label`, `sql`, `frame` |
| `write_records` | `list[QueryRecord]` | Single-row writes, with `write_loops=True` |
| `cartesian_records` | `list[CartesianRecord]` | Queries that joined two collections: `label`, `sql`, `frame` |
| `event_records` | `list[EventRecord]` | Blocking queries and missing indexes: `kind`, `label`, `sql`, `frame` |
| `snapshot()` | `list[str]` | [Which statements ran](pytest.md#which-statements-ran), without values; needs `keep_statements=True` |
| `findings(threshold=2)` | `list[Finding]` | Problems, worst first |

## Finding

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | `str` | `lazy_load`, `column_load`, `repeated_statement`, `write_loop`, `cartesian_load`, `blocking_query`, `missing_index`, `unused_eager_load`, `unused_column` or `call_in_transaction` |
| `label` | `str` | `User.addresses`, an entity name, the SQL, `UPDATE orders`, `Author.articles + Author.links` or `POST api.example.com` |
| `count` | `int` | Round trips, or calls, this finding aggregates |
| `sql` | `str` | The statement template; for a call, the last statement before it |
| `frame` | `AppFrame \| None` | Where in your code it came from |
| `loop` | `AppFrame \| None` | [The loop](detectors.md#where-the-loop-is) that repeats it, where it is known |
| `entity` | `str \| None` | Mapped class, when known |
| `uselist` | `bool \| None` | Whether the relationship is a collection |
| `origin` | `str \| None` | Set by the pytest plugin to the test node id |

## QueryRecord

One ORM-level statement execution.

| Field | Meaning |
| --- | --- |
| `sql` | Statement template — bind parameters stay as placeholders. Rendered lazily and cached, because rendering is expensive and most records are never reported |
| `is_lazy_load` | `lazy_loaded_from` was set. **Not** `is_relationship_load` |
| `is_column_load` | Per-instance column round trip |
| `is_eager_load` | One of SQLAlchemy's own loader queries, never a repeat |
| `parameters` | Values passed next to the statement, kept to tell paging from a loop. Never in a finding, a report or a baseline |
| `entity`, `path`, `uselist`, `frame` | Attribution |

## Exceptions

```
AssertionError
└── QuerySpyError
    ├── BlockingQueryError
    ├── CallInTransactionError
    ├── CartesianLoadError
    ├── MissingIndexError
    ├── NPlusOneError
    ├── QueryCountError
    ├── QueryGrowthError
    ├── UnusedColumnError
    └── UnusedEagerLoadError
```

## Rendering and serialisation

```python
from queryspy import render_finding, render_findings, to_dict, to_json, to_sarif
```

`to_json` and `to_sarif` take `version=` and an optional `root=` for
repo-relative paths.

## ASGI and WSGI

```python
from queryspy.asgi import QuerySpyMiddleware, RequestReport  # FastAPI, Starlette, Litestar
from queryspy.wsgi import QuerySpyMiddleware, RequestReport  # Flask, Pyramid, Bottle
```

See the [ASGI](asgi.md) and [WSGI](wsgi.md) guides.

`RequestReport` carries `method`, `path`, `query_count`, `findings`,
`duration_ms`, `db_duration_ms`, `slowest`, a `clean` property and `render()`.
