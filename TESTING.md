# Testing procedure

Nine layers, each answering a question the one before it cannot. The point of
writing them down is that "the tests pass" is not a claim until you know which
tests, on what, proving what.

| # | Layer | Question it answers | Where it runs |
| --- | --- | --- | --- |
| 1 | Unit + robustness | Does the logic do what it says on ordinary and unusual input? | every run |
| 2 | Coverage (100% branch) | Did every branch execute? | every run |
| 3 | Types, lint, complexity | Is it the kind of code we agreed to keep? | every run |
| 4 | Real databases | Does it work anywhere other than SQLite? | CI + on demand |
| 5 | Examples | Does it work against a real app, end to end? | CI + on demand |
| 6 | The examples' own gate | Has detection regressed in either direction? | CI + on demand |
| 7 | Packaging | Does what we publish work for someone who installs it? | CI + release |
| 8 | Docs | Do the links and pages still build? | CI + release |
| 9 | Mutation | Are the tests any *good*, or merely numerous? | occasional, local |

## The short version

```bash
./scripts/verify.sh          # layers 1-3, 5-8. No Docker. ~1 minute.
./scripts/verify.sh --all    # adds layer 4. Needs Docker.
```

Run `--all` before any PR touching `_recorder.py`, `_detect.py` or `_frames.py`.

## What to run for what you changed

| You changed | Run |
| --- | --- |
| Detection (`_detect`, `_recorder`, `_frames`) | `verify.sh --all`, then a scoped mutation run |
| A middleware (`asgi`, `wsgi`, `_middleware`) | `verify.sh` |
| The pytest plugin | `verify.sh` |
| Output (`_report`, `_serialize`, `_panel`, `_hints`) | `verify.sh` |
| Anything in the hot path | `verify.sh` **plus** `python scripts/benchmark.py` |
| Docs only | `mkdocs build --strict` |

---

## 1-3. The default run

```bash
coverage run -m pytest -n 4 --dist loadgroup && coverage combine && coverage report  # 100% branch, enforced
ruff check . && ruff format --check .
mypy
complexipy src/queryspy --max-complexity-allowed 15
```

Hermetic: SQLite in-memory, no Docker, no network. A fork clones and gets green.

`tests/test_baseline_properties.py` holds what must be true of every baseline, and Hypothesis
makes up the statements. CI tries the same ones on each run; a local run tries new ones, and
prints the smallest statement that breaks a promise. Add that one as an example of its own.

Coverage is 100% **including branches** and is not negotiable. Do not lower
`fail_under`, do not reach for `# pragma: no cover`, and do not weaken a gate to
fit a change — restructure the code so the branch does not exist. There are two
examples of that in the codebase (`_library_roots` uses a set intersection;
`capture_app_frame` uses one loop over two frame sources).

### An application with promises

`tests/scenarios` is a project of its own: a ticket office with a mistake or a good habit
in each function. `tests/test_scenarios.py` runs it once, the way a user would, with every
kind of finding turned on, and compares each function with what
`tests/scenarios/festival/catalogue.py` promises:

- `found`: reported as exactly these kinds, about exactly these labels
- `silent`: not reported at all
- `missed` and `mistaken`: known gaps. They are strict too, so closing one fails the
  suite until the function is moved to the promises

When a report from the real world turns out wrong, its shape is added there first.

## 4. Real databases

```bash
docker compose up -d --wait
./scripts/test-integration.sh
docker compose down -v
```

Postgres and MySQL, sync and async, across `psycopg`, `asyncpg`, `pymysql` and
`aiomysql`. SQLite is in-process, uses `?` parameters and has its own driver, so
a green SQLite suite is evidence about SQLite.

These skip when the URLs are unset. **CI fails if they skip** — a skipped suite
reporting green looks like coverage that is not there.

## 5-6. Examples

```bash
pytest examples -q
pytest examples -q --queryspy-strict --queryspy-baseline=examples/queryspy-baseline.json
```

The examples are validation, not decoration: they assert middleware counts,
response headers, source attribution, concurrent-request isolation, streaming
WSGI responses, timing, the panel and all three detectors against real FastAPI
and Flask apps.

The second command is the interesting one. The examples' deliberate N+1s live in
a committed baseline, so it fails if detection regresses in **either**
direction — a new finding appears, or a known one stops being found and shows up
as stale. CI greps for `no longer occur` to catch the second case, which would
otherwise pass silently, and sets `pipefail` so the first case still fails
through the `tee` that saves the log. It runs on Python 3.11 as well as a newer
version, since the baseline must match on both.

When you deliberately change what the examples do, regenerate:

```bash
pytest examples -q --queryspy-baseline=examples/queryspy-baseline.json \
                   --queryspy-baseline-update
```

## 7. Packaging

```bash
python scripts/check_packed_consumer.py     # only our files, then wheel -> clean venv -> real use
python scripts/audit_production_surface.py  # pip-audit the production closure
```

The first builds the wheel, installs it into a throwaway virtualenv with none of
the dev tooling, and uses it the way a consumer would — including checking
`py.typed` shipped and the `pytest11` entry point resolves. Neither is provable
from the source tree.

The second audits **what consumers install** (queryspy plus SQLAlchemy), not the
development tree. Advisories in dev tooling are Dependabot's job and do not
block a release.

## 8. Docs

```bash
mkdocs build --strict
```

`--strict` turns a broken link or an orphaned page into a failure rather than a
warning nobody reads.

## 9. Mutation testing

**An occasional, targeted audit. Not a per-PR gate, and never in CI.**

100% coverage proves every line *ran*. It says nothing about whether an
assertion would notice if the line changed. Mutation testing is the only layer
that answers that.

```bash
mutmut run --max-children 2 "queryspy._detect.*"
mutmut results
mutmut show <mutant>
```

Scope every run to the one or two files whose logic you reworked. The runner
re-executes the suite per mutant, so a whole-package run is slow to impractical.
`--max-children 2` is deliberate: this machine is short on RAM, and two
concurrent runs are never acceptable.

**Verify a kill without re-running mutmut.** Hand-apply the surviving mutation
to the source, run the plain suite, confirm your new test fails, then
`git checkout --` to revert. That decouples the slow "find survivors" step from
a fast "prove the kill" step.

Treat each survivor by the doctrine:

- add a test that kills it; or
- delete or simplify code whose mutant is behaviourally equivalent, with a
  CHANGELOG note; or
- for a genuine equivalent, leave a comment saying so and why.

A survivor is information either way. Some of them mean the test suite has a
hole; some mean the code has a branch that does not need to exist.

### The 2026-08-09 audit

First full run: **1,547 mutants, 1,190 killed, 356 survived, 1 timeout — a 77%
score** against a suite at 100% branch coverage. That gap is the whole argument
for this layer.

Seven survivors were real gaps in the detection core and were fixed
(`tests/test_mutation_gaps.py`, which names the mutant each test kills):

| Mutation | What it proved was unchecked |
| --- | --- |
| `-f.count` → `+f.count` | "Findings are worst first" is claimed in the README, the API reference and three docstrings. Nothing asserted it. |
| `continue` → `break` in `_collect` | A group below the threshold must be skipped, not stop the scan. One harmless early query would have suppressed every later finding. |
| `* 1000` → `/ 1000` in timing | Every timing test asserted only `> 0`, which holds in any unit. A conversion wrong by a factor of a million would have shipped. |
| `or` → `and` in `_lazy_key` | The fallback chain when a lazy load has no path — would have collapsed unrelated relationships into one group. |
| `or` → `and` in `_column_key` | Same, for column loads. |
| `entity` → `None` in `_column_hint` | All four mutants of this function survived: the hint was rendered in tests but never actually read. |
| `slowest` → `None` in `_detail` | The dominant-statement line in a count failure was rendered and never asserted. |

The remaining ~349 survivors were triaged and deliberately left. They cluster in
`_panel` (HTML attribute strings), `_serialize` (JSON key names), and the
`__init__`/config plumbing of the middlewares — places where a mutant changes
output cosmetically and pinning it would mean asserting on exact markup, which
makes tests brittle without making the library safer. Revisit if any of that
output becomes a contract someone depends on.

**Verify every fix by hand.** After adding a test, hand-apply the mutation, run
the suite, and confirm it fails. Six of the seven above passed that check
immediately; the seventh did not, and the reason is worth remembering — the
first "worst first" test used two real relationships but the second lazy load
hit the identity map, so only one finding was produced. Sorting a one-element
list cannot fail, so the test passed against the mutant and proved nothing. A
test written for a survivor is not a kill until you have watched it fail.

### The 2026-12-12 audit (0.7 changes)

Scoped to `_detect`, `_frames`, `_report` and `pytest_plugin`: 663 killed,
187 survived, 1 timeout. Nothing survived in `_detect`, the xdist hand-over
(`_encode`, `_decode`, `pytest_testnodedown`) or `render_statements`.

Two lessons from it:

- **mutmut maps each function to the tests that called it during its stats
  run, so a module-level cache hides tests from it.** `_frames` caches its
  plumbing and library verdicts per file; only the first test to fill the cache
  was mapped to `_plumbing`, `_is_plumbing` and `_is_library_cached`, and their
  mutants "survived" against that one test. Applied by hand, every one of them
  fails the plain suite. The one real gap there, a cache that stops caching, is
  now pinned by `test_frame_verdicts_are_cached`.
- **The real xdist tests skip under mutmut** (`MUTANT_UNDER_TEST`), because
  their workers inherit mutmut's environment. Mutants in the lost-worker branch
  of `pytest_sessionfinish` therefore survive the mutmut run regardless, and
  were checked by hand against the plain suite instead. Three survived there
  too: the note's wording, its list of workers, and the report's root. They are
  now pinned.

`_first_caller` gained exact tests on synthetic frame chains, including the
depth cap at its boundary. The remaining survivors are in code this release did
not change: `_library_roots`, `_walk` and `_greenlet_frames` (the same
cache-mapping effect, through `_roots`), help strings in `pytest_addoption`, and
`_report` formatting.

### The 2026-12-26 audit (0.11 changes)

Scoped to `_batches`, `_writes`, `_cartesian` and the functions that changed in
`_detect`, `_recorder`, `_hints` and `pytest_plugin`: 1107 killed, 32 survived.

The real gaps, now pinned:

| Mutation | What it proved was unchecked |
| --- | --- |
| step → `None` in `_on_write` and `detect_writes` | Writes were never required to repeat from one place, only reads were. |
| statement → `None` in the flush lookup | A flush that writes two tables was only tested with one. |
| `watched \|=` → `watched =` | A kind the session names has to be recorded in a test whose marker names another, or the report misses it. |
| default budget → `None` | A marker without `max_queries` keeps the budget of the session. |

One mutant showed that a conversion in `_writes` did nothing, and it was removed.
The survivors left are equivalent: `strict=` on sequences of one length, and the
default of an attribute every statement has.

### The audit of the changes after 0.11 (2026-12-26)

Scoped to `_eager`, `_suite`, `_loops`, `_blocking`, `_indexes`, `_steps`, and to what
changed in `_detect`, `_frames`, `_recorder` and `pytest_plugin`. The widest run killed
1068 and left 88; the functions that changed were then run again on their own, with
679 killed and 26 left. Each one left was read, and the doubtful ones were applied by
hand to the plain suite.

The real gaps, now pinned:

| Mutation | What it proved was unchecked |
| --- | --- |
| `{}` and `()` → `None` in `_read` | An object that no eager load follows is read through the same descriptor, and would have crashed. |
| `step.key` for every step of a loader path | A wildcard option of one entity has a name there and not a property. |
| `[:1]` → `[:2]` over a key | Only the first column of a primary key starts an index. |
| the schema of a table → `None` | A `schema_translate_map` that says nothing about the table was never tried. |
| `SAWarning` dropped from a warning filter | A warning of the driver would have become an error in the application. |
| `return False` → `return True` in `_in_event_loop` | A coroutine that something other than asyncio runs. |
| the start directory of pytest dropped | Whether the whole suite was asked for, from another directory. |

**One survivor was a design mistake.** Whether an eager load had found anything was also
read from the parents still in memory, so a verdict could depend on when the garbage
collector ran. Nothing needed it, and it was removed.

Functions that every test runs through take the whole suite per mutant. Name the test
files that cover the change in `pytest_add_cli_args_test_selection`, in a copy of the
project, and check what is left against the plain suite by hand. The cache of
`_loops._repeated` hides tests from mutmut like the one of `_frames` does; take the
decorator off in that copy.

### The audit of the loops, the ignores and the growth check (2026-12-26)

Scoped to `_purpose`, `_growth`, `_set_up`, `_writes`, `_windows`, `_suite`, `_batches`,
`_detect` and `_hints`. 113 survived the run. Those in what had changed were applied by hand
to the plain suite, and the ones that still survived are now pinned:

| Mutation | What it proved was unchecked |
| --- | --- |
| arguments of the write half of `ignores_of_use` | Whether an ignored write loop was of use, and that a loop of the test does not count. |
| `function` → `None` in `_cuts` | A list split in one place, given a name, and looped over through another call. |
| `and` → `or` in `_runs_again` | A loop that ended before the query says nothing about it. |
| the number of a flush → `None` | One `INSERT` per new row in one flush, which only the MySQL tests had seen. |
| `continue` → `break` over ignored statements | What came after an ignored statement was not compared. |

What is left is equivalent, wording, or a run that is quoted instead of another of the same
statement.

`tests/test_internals.py` cannot run on mutated code, since it looks for functions that
mutmut has replaced. Take it out of the copy, and check `_may_be_pages` by hand with it.

### The audit of the ignore list, the snapshots and the partial runs (2026-12-26)

Scoped to `_ignore_list`, `_shapes`, `_suite`, and what changed in `_detect`, `_baseline` and
`_middleware`. Two mutations proved that something was unchecked, and are now pinned:

| Mutation | What it proved was unchecked |
| --- | --- |
| the ignore list left out of the response headers | The number of findings in a header, next to a report without them. |
| no default for `--lf` | A run without the plugin of pytest that adds it, which would crash. |

What runs in a pytest of its own is out of reach for mutmut: apply those by hand. Add one
change that does nothing to every such list. If it is reported as killed, no test ran.

### The audit of the concurrent requests (2026-12-27)

Scoped by hand to `_concurrent` and `_tasks`, and to what changed in `_steps`, `_recorder`,
`_batches`, `_purpose`, `_indexes` and `_loads`. What survived is now pinned, or gone where
the code turned out to do nothing:

| Mutation | What it proved was unchecked |
| --- | --- |
| `co_cellvars` or `co_freevars` left out | A request that a function inside uses, which Python keeps apart. |
| a plain test asked outside of a task | An application that asks itself, one request after the other. |
| the write half of `ignores_of_use` | An `ignore()` around rows that a library writes for the test. |
| pages by a number that skip a row | Told from the next few rows after each item only by being numbers. |

Mutations did not find a race. A worker thread is given to the next request before the last
one has woken up, so two requests named the same thread, about once in 200 runs and only on
a busy machine. Repeat what reads another thread, with several runs side by side:

```bash
for i in 1 2 3 4 5 6; do (for n in $(seq 25); do pytest -q tests/test_concurrent_requests.py; done) & done; wait
```

## Benchmarks

```bash
python scripts/benchmark.py
```

Best-of-7, because a single run swung from 14% to 0.9% on consecutive attempts
and was useless for publishing a number. Re-run it before making any performance
claim in the docs — the docs blamed the wrong bottleneck in three files once
already, and the benchmark is committed so that stays checkable.
