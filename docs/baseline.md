# Baselines

Turning the gate on for the first time is the hard part of adopting any linter.
A suite that lights up in twenty places gets the gate switched back off, and then
nothing improves.

A baseline records what is already there, so the gate fails on **regressions**
from day one while the existing list gets worked down.

## Record what you have

```bash
pytest --queryspy-baseline=queryspy-baseline.json --queryspy-baseline-update
```

```
queryspy: wrote 23 baseline entries to queryspy-baseline.json
```

Updating is a **recording** run, not an enforcing one — it will not fail, even
with `--queryspy-strict`. Commit the file.

The next update also says how the file moved:

```
queryspy: wrote 21 baseline entries to queryspy-baseline.json
  lazy_load: 0 added, 3 removed, 14 now
  repeated_statement: 1 added, 0 removed, 7 now
```

Only a run of the whole suite that passes takes entries out. After `-k`, a path, `--lf` or a
failed test, an update adds what is new and keeps the rest.

What your configuration always leaves out does not count: with `addopts = -m "not slow"`, the
other tests are the whole suite. Set `testpaths` if your tests are not in one folder at the top
of the project, so that queryspy knows what the whole suite is.

## Then turn the gate on

```bash
pytest --queryspy-baseline=queryspy-baseline.json --queryspy-strict
```

Those 23 are tolerated. Anything new fails the build.

## What counts as "the same finding"

Identity is `(kind, label, file, function, loop)`: what repeats, the function that sends the
query, and the function with the loop that repeats it. The last one matters when queries live
in functions of their own. `user_by_id()` may be in the file because an old import calls it
for every row, and a **new** loop over it still fails the build:

```json
{
  "kind": "repeated_statement",
  "label": "SELECT ... FROM user WHERE user.id = :id_1",
  "file": "app/queries.py",
  "function": "user_by_id",
  "loop": {"file": "app/importer.py", "function": "import_rows"}
}
```

An entry without a `loop` stands for any loop over that query. That is every entry written
before 0.13, so upgrading fails nothing, and the ones whose loop queryspy
[cannot see](detectors.md#where-the-loop-is). Run `--queryspy-baseline-update` once, on the
whole suite, to write the loops down.

These are deliberately **excluded**:

| Excluded | Why |
| --- | --- |
| Line number | An unrelated edit above shifts every finding down. Keying on the line would expire the whole baseline on a formatting change |
| Count | A bigger fixture turns 11 queries into 14. Same bug |
| Which test found it | Findings are attributed to the ORM call site, so two tests exercising the same helper are one entry |
| Column aliases in the SQL | SQLAlchemy 2.0 renders `SELECT project.id AS project_id`; 2.1 renders `SELECT project.id`. Labels are compared with every `AS <alias>` removed, so a baseline recorded on one version gates a suite on the other, and a file written before 0.5 still matches |
| The selected columns | Adding a column to a model renames every `SELECT` on its table. A `repeated_statement` is known by its shape: the outermost select list becomes `...`, with `DISTINCT` kept (`SELECT ... FROM project WHERE project.id = :pk_1`). A new `WHERE`, join, `DISTINCT` or call site is still a new entry |
| Schemas | The engine decides them: a model can render `billing.invoice` on Postgres and `invoice` on SQLite. Schema qualifiers are dropped from a statement's label, so a baseline recorded on one gates the other |
| The Python version | Python 3.11 runs a list, dict or set comprehension in a frame of its own; 3.12 runs it inside the function that holds it. A finding inside a comprehension is attributed to that function on every version, so a baseline recorded on one gates a suite on the other |
| Literal values | `text(f"... WHERE id = {i}")` is one finding however many values it runs with, so a value written into the SQL is compared as `?` |

Files written by an earlier version are read the same way, so upgrading never
turns a baseline into new findings: the labels are reshaped as they load, and
the next `--queryspy-baseline-update` writes them in the new form.

Excluding which test found a finding has a consequence worth being explicit
about: **adding a test that touches known-bad code is not a regression** and
will not fail the build. Changing the code so a *new* place has the problem is,
and does.

## Pruning as you fix things

When a baselined finding stops occurring, queryspy says so:

```
queryspy: 2 baseline entries no longer occur:
  - lazy_load User.addresses at app/services/users.py:cities() in a loop at app/report.py:rows()
  - column_load User at app/api/profile.py:get_profile()
  run with --queryspy-baseline-prune to remove them
```

Stale entries are reported rather than removed automatically, because silently
dropping them would hide the one thing you want to see: that a fix landed.
When you are ready, remove them:

```bash
pytest --queryspy-baseline=queryspy-baseline.json --queryspy-strict --queryspy-baseline-prune
```

Pruning only ever removes. A new finding still fails the run instead of joining
the file, and the entries that stay are not rewritten, so the diff holds nothing
but deletions. That makes it the command to give a team whose rule is that the
baseline only shrinks; `--queryspy-baseline-update` also adds whatever it finds.

A run that does not pass leaves the file alone, since a test that stopped early
never reached the rest of its queries.

Nor does a run of a part of the suite, with `-k`, `-m`, `--lf` or a path that leaves tests
out: it cannot tell what the other tests still produce, so it reports no entry as gone and
prunes nothing.

!!! warning "A baseline is not a budget"

    Baselines suppress **findings** only. `queryspy_budget` and
    `@pytest.mark.queryspy(max_queries=...)` are unaffected — a baselined N+1
    still counts toward how many queries a test is allowed to run.

## In CI

```yaml
- run: pytest --queryspy-baseline=queryspy-baseline.json --queryspy-strict
```

Pair it with a report so new findings still annotate the pull request:

```bash
pytest --queryspy-baseline=queryspy-baseline.json \
       --queryspy-strict \
       --queryspy-report=queryspy.sarif
```

Note that the report contains **all** findings, baselined or not — it is a
picture of the codebase, while the gate is a picture of the change.
