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
has to stay without any report at all.

| Area | Mistakes reported | Correct code left alone |
| --- | --: | --: |
| Relationships and queries, done wrong | 72 | 0 |
| Relationships and queries, done well | 0 | 62 |
| Every kind of mapping | 25 | 27 |
| Core, `text()`, reports and paging | 16 | 23 |
| Writes | 11 | 17 |
| Repositories, jobs, caches, resolvers | 17 | 16 |
| FastAPI, Flask, Pydantic, Jinja | 19 | 15 |
| Asynchronous code and threads | 18 | 10 |
| **All** | **178** | **170** |

## Known gaps

These do not work yet. CI checks them too: when a change closes one, the build fails until
it moves to the table above.

| Scenario | Gap | Why |
| --- | --- | --- |
| `nobody_reads_what_a_subquery_brings` | missed | what is loaded below a subqueryload() is not followed |
| `another_statement_each_time` | missed | the text differs by more than its values |
| `one_count_for_each_table` | missed | the text differs by more than its values |
| `names_after_each` | missed | going through a text key in order looks like paging |

## What the numbers do not say

The scenarios were written by the people who write queryspy, and a scenario that turned up a
fault was kept and the fault fixed. So this is a list of what is known to work and what is
known not to, and not an estimate of how many of your mistakes it will find. If it is silent
about a mistake of yours, or wrong about correct code, that is a scenario worth adding:
[open an issue](https://github.com/sqla-native/queryspy/issues) with the function.

The [scenarios themselves](https://github.com/sqla-native/queryspy/tree/main/tests/scenarios/festival)
are short, and also serve as examples of each fix.
