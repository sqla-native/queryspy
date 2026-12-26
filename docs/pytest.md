# pytest

The plugin registers itself. There is nothing to add to `conftest.py`.

## Assertions

```python
from queryspy import (
    assert_max_queries,
    assert_num_queries,
    no_calls_in_transaction,
    no_n_plus_one,
    record,
)
```

| | |
| --- | --- |
| `assert_num_queries(n)` | Exactly `n` statements |
| `assert_max_queries(n)` | At most `n` statements |
| `no_n_plus_one()` | No N+1 |
| `no_calls_in_transaction()` | No HTTP request while a [transaction is open](detectors.md#call_in_transaction) |
| `record()` | Just record; inspect `query_count` and `findings()` yourself |

Counts are **statements that reached the driver**, flushes included — the same
thing Django's `assertNumQueries` counts. That is deliberately not the same as
the number of ORM-level executions: one `selectinload` is one ORM execute but
two statements, and a flush is a statement that never reaches the ORM hook at
all.

Every failure subclasses `AssertionError`, so pytest renders it like a failed
`assert`. A failing test body always wins — your own exception is never masked
by a queryspy assertion.

The queries of threads that a test starts count too, and those of its set-up do not:
[which queries belong to a test](detectors.md#which-queries-belong-to-a-test).

## The fixture

```python
def test_inspect(session, queryspy):
    list_users(session)
    assert queryspy.query_count == 2
    assert not queryspy.findings()
```

## The marker

```python
@pytest.mark.queryspy(max_queries=5, allow_n_plus_one=True, threshold=3)
def test_admin_report(session): ...
```

| Argument | Effect |
| --- | --- |
| `max_queries` | Per-test budget; overrides `queryspy_budget` |
| `allow_n_plus_one` | Exempt this test from the N+1 gate |
| `threshold` | Repeats required within [one step of the test](detectors.md#repeats-are-counted-per-step-of-a-test) before something is a finding |
| `fail_on` | Which finding kinds fail this test; same values as `queryspy_fail_on`, as a string or a list. `allow_n_plus_one=True` still wins |

## Command line and ini

| Option | Effect |
| --- | --- |
| `--queryspy-strict` | Fail any test that triggers an N+1 |
| `--queryspy-report=PATH` | Write a session report (`.sarif` or `.json`) |
| `--queryspy-report-format` | `auto` (default), `json`, or `sarif` |
| `queryspy_fail_on = n_plus_one` | The ini equivalent of `--queryspy-strict` |
| `queryspy_fail_on = lazy_load,column_load` | Fail only on the listed finding kinds (see below) |
| `queryspy_fail_on = n_plus_one,call_in_transaction` | Also fail on an HTTP request sent while a [transaction is open](detectors.md#call_in_transaction) |
| `queryspy_fail_on = n_plus_one,write_loop,cartesian_load` | Also fail on [rows written one at a time](detectors.md#write_loop) and on [two collections joined in one query](detectors.md#cartesian_load) |
| `queryspy_fail_on = n_plus_one,blocking_query,missing_index` | Also fail on a [synchronous query on the event loop](detectors.md#blocking_query) and on a [lookup without an index](detectors.md#missing_index) |
| `queryspy_fail_on = n_plus_one,unused_eager_load` | Also fail the run when [no test reads](detectors.md#unused_eager_load) what a query loads |
| `queryspy_fail_on = n_plus_one,unused_column` | Also fail the run when [no test reads](detectors.md#unused_column) a large column that a query loads |
| `queryspy_test_loops = true` | Also report a repeat whose [loop is in the tests](detectors.md#repeats-are-counted-per-step-of-a-test) |
| `queryspy_budget = 10` | Maximum statements per test |
| `queryspy_capture_stacks = false` | Skip source attribution |
| `queryspy_orm_only = true` | Record only what the ORM runs as a `SELECT`, the scope before 0.7: loops of Core statements and `text()` reads are not reported |
| `--queryspy-baseline=PATH` | Tolerate findings recorded in PATH ([baselines](baseline.md)) |
| `--queryspy-baseline-update` | Rewrite the baseline from this run instead of enforcing it |
| `--queryspy-baseline-prune` | Remove baseline entries that no longer occur, never add one ([pruning](baseline.md#pruning-as-you-fix-things)) |

```toml
[tool.pytest.ini_options]
queryspy_fail_on = "n_plus_one"
queryspy_budget = 25
```

### Gating on some kinds only

`queryspy_fail_on` also takes a comma-separated list of
[finding kinds](detectors.md): `lazy_load`, `column_load`,
`repeated_statement`, `write_loop`, `cartesian_load`, `blocking_query`,
`missing_index`, `unused_eager_load`, `unused_column` and `call_in_transaction`.
Only those fail a test. The first three are recorded either way, so they show up in
a report and can be baselined; the others are recorded only once they are named.

```toml
[tool.pytest.ini_options]
# Gate on the two precise detectors now; adopt the repeated-statement backstop
# later, through a baseline.
queryspy_fail_on = "lazy_load,column_load"
```

That is the adoption path the detectors' precision suggests: `lazy_load` and
`column_load` are rarely wrong, while `repeated_statement` also counts lookups
that a shared test session makes look identical. `--queryspy-strict` gates on
every kind of N+1 on top of the ones listed, and an unknown name is a usage error, so a typo cannot
quietly turn the gate off.

`unused_eager_load` and `unused_column` fail the run and not a test, because
[only the whole suite](detectors.md#one-verdict-for-the-whole-suite) can tell. Name them
in the job that runs every test.

!!! tip "Cost"

    The wrapper stays inert unless a policy asks for something, so a suite using
    neither the marker nor the flag pays nothing.

    When it is active, recording adds about 20 microseconds to a query, whatever
    the database takes to answer it. A suite of 300 short tests on SQLite, where
    queries are almost free, took about 10% longer. `scripts/benchmark.py` measures
    the cost per query and is committed, so the number stays checkable.
    About an eighth of it is stack capture; `queryspy_capture_stacks = false` keeps
    the counts and drops the source lines.

    Rendering a statement to SQL costs more than all of that, so it happens once
    per shape of statement and only when the records are read.

## Budget failures

A test over its budget lists the statements it counted, in order, with the line
that ran each one. A run of the same statement from the same line is folded into
one entry, which is usually the loop to fix:

```text
QueryCountError: expected at most 2 queries, got 4

4 statements, in order:
  1. SELECT user.id, user.name FROM user
     from tests/test_users.py:12 in test_list_users()
  2-4. SELECT address.id, address.email FROM address WHERE ? = address.user_id (3 times)
     from app/users.py:31 in list_users()
```

With `queryspy_capture_stacks = false` the list keeps the statements and drops
the lines.

## pytest-xdist

Under `pytest -n`, each worker enforces budgets and the N+1 gate for its own
tests, and hands its findings to the controller when it finishes. The report and
the baseline are written once, by the controller, from the whole run - the same
files a run without xdist writes. If a worker crashes, the report is still
written, the baseline is left unchanged, and the output names the worker, since
a run missing part of the suite must not prune baseline entries.

## Reports

```bash
pytest --queryspy-report=queryspy.sarif
```

Requesting a report **collects without enforcing**: outcomes are unchanged
unless you also pass `--queryspy-strict` or set a budget. The report is written
even when the run fails, because that is when it is most useful. Each finding
carries the test node id that produced it.

See [CI and code scanning](ci.md).
