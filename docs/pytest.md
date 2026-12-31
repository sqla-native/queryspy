# pytest

The plugin registers itself. There is nothing to add to `conftest.py`.

## Assertions

```python
from queryspy import (
    assert_constant_queries,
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
| `assert_constant_queries()` | [More data, and no more queries](#more-data-no-more-queries) |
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

## More data, no more queries

`assert_constant_queries()` tests for an N+1 by its definition. Measure the same work with a
little data and then with more:

```python
from queryspy import assert_constant_queries


def test_list_users(session):
    add_users(session, 1)
    with assert_constant_queries() as measured:
        with measured():
            list_users(session)
        add_users(session, 5)
        session.expunge_all()
        with measured():
            list_users(session)
```

```text
QueryGrowthError: queries grew with the data: 2, then 7

1 before, 6 after: SELECT address.id, address.email FROM address WHERE ? = address.user_id
  triggered from app/users.py:31 in list_users()
  fix: .options(selectinload(User.addresses))
```

There is no threshold, and it does not matter why a query repeats. That finds what one run
cannot tell, and it takes a test that adds data. What to know:

- each measured block is compared with the one before, statement by statement. A statement
  fails it when it ran more often, or at least twice where it did not run at all
- a longer `IN` list is the same statement, and so is an `INSERT` of more rows. The statements
  of one flush count once
- add at least two rows, and give each new one what the code reads: users without
  addresses still cost a query each, but users who share a company may not
- `session.expunge_all()` between the two keeps the second run from finding the objects of
  the first one in the session
- work that is meant to grow, such as an export that reads page by page, fails it. Put that
  part in [`ignore()`](#ignoring-a-block)

It works the same around `await` and around a test client.

## Which statements ran

A count says that something changed, and a snapshot says what:

```python
from queryspy import record


def test_list_users(session):
    with record(keep_statements=True) as spy:
        list_users(session)
    assert spy.snapshot() == [
        "SELECT ... FROM user WHERE user.team_id = ? LIMIT ?",
        "SELECT ... FROM address WHERE address.user_id IN (?)",
    ]
```

It is a plain list with one line for each statement, in order. A line has no values, and
`...` in place of the selected columns, so a new column in a model changes nothing, while a
new filter, join or order does. Names lose their quotes and parameters are always `?`:
SQLite, PostgreSQL and MySQL give the same lines when they get the same query. They do not
always: an `INSERT` has a `RETURNING` only where the database knows it, and a new version of
SQLAlchemy may write a query another way.

The fixture has it too, as `queryspy.snapshot()`. A tool that fills in expected values, such
as `inline-snapshot`, can write the list for you.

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

## Ignoring a block

For code that repeats a query on purpose, in the application itself:

```python
with queryspy.ignore("lazy_load"):
    for account in accounts:
        audit(account.owner)
```

It takes the names that `queryspy_fail_on` takes, one or more. Anything else in the block is
still reported, so name the kind: `ignore()` without a name covers everything, the next
mistake in that block included. The queries still count towards a budget.

A run of the whole suite that passes says which of them hid nothing, and which
`allow_n_plus_one=True` and `threshold=` did not either:

```text
queryspy: nothing to hide in this run, so these can go:
  - ignore('lazy_load') at app/audit.py:12 in audit_all()
  - allow_n_plus_one=True on tests/test_admin.py::test_report
  - threshold=5 on tests/test_admin.py::test_export
```

It fails nothing. A block that no test reaches is not listed, nor one that names a kind this
run did not look for. For `unused_eager_load` and `unused_column` a block counts as needed
whenever it has a query in it.

## Repeats that look deliberate

Some repeats are left out for how they look: the values move on like
[pages](detectors.md#paging-and-chunks), or the loop cuts a list or waits for an answer. That
can be wrong, so the end of a run says how many there were:

```text
queryspy: 3 repeats look deliberate and were not reported: chunks of a list (1), pages of a result (2)
  run with -v to see where
```

With `-v` it names each place:

```text
queryspy: 3 repeats look deliberate and were not reported:
  - chunks of a list at app/export.py:31 in write_all(), 12 times
  - pages of a result at app/export.py:18 in customers(), 40 times
  - pages of a result at app/moments.py:262 in ask_for_new(), 2 times
```

The last one is worth a look: a function that asks something of each new moment has no pages.
The line is no finding. It fails nothing, and reports and baselines do not have it. It covers
the kinds that fail a test, or every kind that is looked for when the run writes a report or
uses a baseline.

## Ignoring something everywhere

What a project never wants to hear about goes in its configuration, one on each line:

```toml
[tool.pytest.ini_options]
queryspy_ignore = [
    "lazy_load AuditLog.*",
    "n_plus_one * at app/admin/*",
    "repeated_statement SELECT ... FROM setting* at app/settings.py:load()",
    "lazy_load User.* at app/users.py:cities() in a loop at app/report.py:rows()",
]
```

A line is a kind, a label and, if need be, a place: the same way a
[baseline entry](baseline.md#pruning-as-you-fix-things) is printed, so you can copy one. `*`
stands for anything and is the only special character. The kind takes the names that
`queryspy_fail_on` takes, and a line that cannot be read stops the run.

A file in such a line ends in `.py` and has no space or colon in its name. For any other, write
`*` where it differs: `app/my*views/users.py`, `app/report.*`.

What is on the list is in no report and no baseline either. The queries still count towards
a budget. A run of the whole suite that passes names the lines that hid nothing, next to the
idle `ignore()` blocks.

Use a [baseline](baseline.md) for what you mean to fix, and this for what you do not. The
[middlewares](asgi.md#options) take the same lines as `ignore=`.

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
| `queryspy_ignore = lazy_load User.*` | Leave findings [out everywhere](#ignoring-something-everywhere) |
| `queryspy_test_loops = true` | Also report a repeat whose [loop is in the tests](detectors.md#repeats-are-counted-per-step-of-a-test), or that comes from requests a test sends at once |
| `queryspy_fixtures = true` | Also check [what fixtures and `setUp()` do](detectors.md#checking-the-set-up-too) |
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
