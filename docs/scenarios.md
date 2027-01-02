# What is checked

queryspy is tested on a whole application, the way you would test yours. It is a ticket
office and a market: 25 or so mapped classes, FastAPI and Flask endpoints, templates,
repositories, jobs, resolvers, reports and asynchronous code. Each of its functions either
makes a mistake or does the same work well, and its declaration says what queryspy has to
say about it:

```python
@found(lazy_load="Show.tickets")
def template_with_a_loop(session): ...


@silent
def template_with_a_loop_loaded(session): ...
```

CI runs them on every change, on the oldest and the newest SQLAlchemy, with every kind of
finding turned on. A mistake has to be reported as exactly the kinds it names. Correct code
has to stay without any report at all. One mistake, `nobody_reads_what_a_subquery_brings`,
needs SQLAlchemy 2.0.32 or newer to be seen.

| Area | Mistakes reported | Correct code left alone |
| --- | --: | --: |
| Relationships and queries, done wrong | 72 | 0 |
| Relationships and queries, done well | 0 | 63 |
| Every kind of mapping | 26 | 27 |
| Core, `text()`, reports and paging | 18 | 25 |
| Writes | 14 | 20 |
| Repositories, jobs, caches, resolvers | 17 | 16 |
| FastAPI, Flask, Pydantic, Jinja | 19 | 15 |
| Asynchronous code and threads | 23 | 16 |
| **All** | **189** | **182** |

## Known gaps

These do not work yet. CI checks them too: when a change closes one, the build fails until
it moves to the table above.

| Scenario | Gap | Why |
| --- | --- | --- |
| `another_statement_each_time` | missed | the text differs by more than its values |
| `one_count_for_each_table` | missed | the text differs by more than its values |

## What is proved

A scenario is one example. Some rules have to be right for every number of pages, items and tasks,
so they are modelled in [Lean 4](https://github.com/sqla-native/queryspy-proofs), where a machine checks the proofs. Among them:

- for keys that are whole numbers, paging by `OFFSET` or by a key and ranges of a primary key are
  never reported, unless the source shows a query for each item of a list
- the pieces of a list without a key twice are never reported, if they have 50 keys or the source
  shows the cut
- a loop by a key that is reported stays reported however much longer it runs
- a higher threshold never adds a finding
- after a baseline is updated, the same run finds nothing new, and a new loop is found where the
  file names the loops of that place
- a place that runs again is known to be in a loop, and an `except` that goes on to later code is
  not taken for one

The proofs are about a model of the code, and the model is compared with the code on random cases.
They cover a few of the functions of queryspy and not the whole of it: how it hooks into SQLAlchemy,
reads SQL written by hand, and tells from the source that a loop waits for an answer or is a worker
is not covered. The
[repository](https://github.com/sqla-native/queryspy-proofs) says what else is not, what the rules are proved to get wrong, and which errors
the proofs found. Its tags have the numbers of the versions they are about, and a version without
one was not checked.

## What the numbers do not say

The scenarios were written by the people who write queryspy, and a scenario that turned up a
fault was kept and the fault fixed. So this is a list of what is known to work and what is
known not to, and not an estimate of how many of your mistakes it will find. If it is silent
about a mistake of yours, or wrong about correct code, that is a scenario worth adding:
[open an issue](https://github.com/sqla-native/queryspy/issues) with the function.

The [scenarios themselves](https://github.com/sqla-native/queryspy/tree/main/tests/scenarios/festival)
are short, and also serve as examples of each fix.
