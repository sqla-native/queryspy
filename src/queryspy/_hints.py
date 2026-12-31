"""Suggested fixes.

The `fix:` line is what separates a useful report from a number. A developer who
sees "11 queries" still has to go and work out what to do; a developer who sees
``.options(selectinload(User.addresses))`` can paste it.
"""

from __future__ import annotations

import re

from ._detect import Finding

__all__ = ["hint_for", "hint_for_growth"]


def _relationship_hint(finding: Finding) -> str:
    target = finding.label
    if finding.uselist is False:
        return (
            f".options(joinedload({target})) - or selectinload() if you would rather "
            f"keep it a separate query"
        )
    return f".options(selectinload({target}))"


# The key of the row, which a refresh reads again and a deferred column does not.
_WHERE_THE_KEY = re.compile(r" WHERE (?P<key>[\w.\"`]+) = [^ ]+$")
_ONLY_IN_ITS_OWN_TABLE = re.compile(r" WHERE [^ ]+ = [\w.\"`]+$")


def _column_hint(finding: Finding) -> str:
    entity = finding.entity or "the model"
    columns, _, _ = finding.sql.partition(" FROM ")
    where = _WHERE_THE_KEY.search(finding.sql)
    if where is not None and columns == f"SELECT {where['key']}":
        return (
            f"session.refresh() with the name of a relationship loads it for one {entity}: "
            f"load it with the query, .options(selectinload({entity}.<the relationship>))"
        )
    if where is not None and f"{where['key']}," in f"{columns},":
        return (
            f"if {entity} is read after a commit, use sessionmaker(expire_on_commit=False); if "
            f"the code calls session.refresh(), read the rows again in one query with "
            f".execution_options(populate_existing=True)"
        )
    if where is None and _ONLY_IN_ITS_OWN_TABLE.search(finding.sql):
        return (
            f"{entity} has columns in a table of its own: load them with the query, "
            f".options(selectin_polymorphic(<the base class>, [{entity}]))"
        )
    # A deferred column and an attribute refreshed after commit can look the same
    # at the event level, so name both causes rather than guess.
    return (
        f"if {entity} defers this column, load it with .options(undefer(...)); "
        f"if these are refreshes after a commit, use "
        f"sessionmaker(expire_on_commit=False)"
    )


# The column that says whose rows a query wants: the only one compared with a value it is
# given, or else with one that is written into it.
_COLUMN = r"(?<![\w.\"`])((?:[\w\"`]+\.)*[\w\"`]+) = "
_EQUALS_GIVEN = re.compile(_COLUMN + r"(?::\w+|\?|%s)")
_EQUALS_WRITTEN = re.compile(_COLUMN + r"(?:\d+|'[^']*')(?![\w.])")
_NO_QUOTES = str.maketrans("", "", '"`')
_AGGREGATE = re.compile(r"SELECT (count|sum|min|max|avg)\((?!.* GROUP BY )", re.IGNORECASE)
_EXISTS = re.compile(r"SELECT \(?EXISTS\b", re.IGNORECASE)
_FIRST_FEW = re.compile(r" ORDER BY .* (?:LIMIT|FETCH FIRST)\b", re.IGNORECASE)


def _column_of_the_item(sql: str) -> str | None:
    _, _, conditions = sql.partition(" WHERE ")
    columns = _EQUALS_GIVEN.findall(conditions) or _EQUALS_WRITTEN.findall(conditions)
    return columns[0].translate(_NO_QUOTES) if len(set(columns)) == 1 else None


def _repeated_hint(finding: Finding) -> str:
    if finding.same_values:
        return (
            "it had the same values every time: run it once, before the loop, and hand the "
            "answer on"
        )
    column = _column_of_the_item(finding.sql)
    if aggregate := _AGGREGATE.match(finding.sql):
        function = f"func.{aggregate[1].lower()}(...)"
        if column is None:
            return f"ask for all of them in one query, as one {function}.filter(...) for each"
        return (
            f"ask for all of them in one query: select({column}, {function})"
            f".where({column}.in_(ids)).group_by({column})"
        )
    if column and _EXISTS.match(finding.sql):
        return f"ask once which have any: select({column}).where({column}.in_(ids)).distinct()"
    if column and _FIRST_FEW.search(finding.sql):
        return (
            f"number the rows of each in one query, func.row_number().over(partition_by="
            f"{column}, order_by=...), and keep the first ones"
        )
    entity = finding.entity or "the rows"
    where = f"{column}.in_(ids)" if column else "...id.in_(ids)"
    return (
        f"fetch {entity} in one statement - e.g. select(...).where({where}) - "
        f"instead of one query per item"
    )


def _call_hint(finding: Finding) -> str:
    return (
        "call it before the first query or after session.commit(): until it answers, "
        "the transaction keeps its connection and any row locks"
    )


_WRITE_FIXES = {
    "INSERT": "session.add_all(...) and one flush, or session.execute(insert(...), rows)",
    "UPDATE": "update(...).where(...id.in_(ids)), or session.execute(update(...), rows) "
    "when each row gets values of its own",
    "DELETE": "delete(...).where(...id.in_(ids))",
}


_UPSERT = re.compile(r"\bON (?:CONFLICT|DUPLICATE KEY)\b", re.IGNORECASE)
_FROM_A_QUERY = re.compile(r"INSERT INTO [^()]+ (?:\([^()]*\) )?SELECT\b", re.IGNORECASE)


def _write_hint(finding: Finding) -> str:
    if _UPSERT.search(finding.sql):
        return "write the rows together: session.execute(statement, rows), with the same upsert"
    if _FROM_A_QUERY.match(finding.sql):
        return "copy them together: one insert(...).from_select(...) for all of the items"
    return _write_together(finding.label)


def _write_together(statement: str) -> str:
    fix = _WRITE_FIXES.get(statement.split()[0], "session.execute(statement, rows)")
    return f"write the rows together: {fix}"


def hint_for_growth(sql: str) -> str:
    """The fix for a statement that runs once for each of something."""
    if sql.split()[0].upper() in _WRITE_FIXES:
        return _write_together(sql.upper())
    return (
        "load them together: .options(selectinload(...)) for a relationship, or "
        "select(...).where(...id.in_(ids)) for a lookup"
    )


def _cartesian_hint(finding: Finding) -> str:
    others = " and ".join(finding.label.split(" + ")[1:])
    return (
        f"load {others} with selectinload() instead of joinedload(), or lazy='selectin' "
        f"on the mapping: one more query each, and no row per pair"
    )


def _blocking_hint(finding: Finding) -> str:
    return (
        "await it through an AsyncSession, or run the function that queries in a "
        "thread: await asyncio.to_thread(...)"
    )


def _index_hint(finding: Finding) -> str:
    names = [name.rsplit(".", 1) for name in finding.label.split(" + ")]
    if len(names) == 1:
        return f"index=True on {finding.label}, and a migration that creates the index"
    columns = [column for _, column in names]
    quoted = ", ".join(repr(name) for name in ("_".join(["ix", names[0][0], *columns]), *columns))
    return f"Index({quoted}), and a migration that creates it"


def _unused_hint(finding: Finding) -> str:
    return (
        f"drop the option that loads {finding.label} from this query, or pass it only "
        f"where the rows are read"
    )


def _column_not_read_hint(finding: Finding) -> str:
    return (
        f"defer({finding.label}) in the options of this query, or of the loader that brings "
        f"{finding.label.partition('.')[0]} in"
    )


_HINTS = {
    "lazy_load": _relationship_hint,
    "column_load": _column_hint,
    "repeated_statement": _repeated_hint,
    "write_loop": _write_hint,
    "cartesian_load": _cartesian_hint,
    "blocking_query": _blocking_hint,
    "missing_index": _index_hint,
    "unused_eager_load": _unused_hint,
    "unused_column": _column_not_read_hint,
    "call_in_transaction": _call_hint,
}


def hint_for(finding: Finding) -> str:
    """Return an actionable fix for a finding."""
    return _HINTS[finding.kind](finding)
