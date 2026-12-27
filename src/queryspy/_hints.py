"""Suggested fixes.

The `fix:` line is what separates a useful report from a number. A developer who
sees "11 queries" still has to go and work out what to do; a developer who sees
``.options(selectinload(User.addresses))`` can paste it.
"""

from __future__ import annotations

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


def _column_hint(finding: Finding) -> str:
    entity = finding.entity or "the model"
    # A deferred column and an attribute refreshed after commit produce the same
    # signature at the event level, so name both causes rather than guess.
    return (
        f"if {entity} defers this column, load it with .options(undefer(...)); "
        f"if these are refreshes after a commit, use "
        f"sessionmaker(expire_on_commit=False)"
    )


def _repeated_hint(finding: Finding) -> str:
    entity = finding.entity or "the rows"
    return (
        f"fetch {entity} in one statement - e.g. select(...).where(...id.in_(ids)) - "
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


def _write_hint(finding: Finding) -> str:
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
