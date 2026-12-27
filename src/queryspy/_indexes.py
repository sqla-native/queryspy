"""Filters that no index helps with.

``WHERE customer_id = ?`` on a table of ten test rows is instant whether or not
the column has an index, and reads every row of the table in production. A test
cannot measure that. It can compare the columns a query filters on with the
indexes there are.

The query plan is not asked for. On a small table a database reads all the rows
even where it has the index, so a plan from a test database says little about
production. What is asked is narrower: whether any filter of the query starts an
index. The mapping answers first. Only when it knows of none is the database
asked, once per table, because an index may exist in a migration alone.

A query is left alone when anything in it could make up for the index: another
filter that has one, a sort by an indexed column under a ``LIMIT``, an ``OR``. So
are booleans and enums, which hold too few values for an index to help, and columns whose
name says the same about them, such as ``status``.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import Boolean, Column, Connection, Engine, Enum, Index, Table, inspect
from sqlalchemy.exc import SAWarning, SQLAlchemyError
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList, Grouping
from sqlalchemy.sql.schema import UniqueConstraint
from sqlalchemy.sql.selectable import Alias

from ._internals import is_known, limit_of, order_by_of

__all__ = ["unindexed_filter"]

_Columns = list[Column[Any]]

_LOOKS_UP = (operators.eq, operators.in_op)

_FEW_VALUES = frozenset({"kind", "level", "priority", "role", "stage", "state", "status", "type"})
"""The last word in the name of a column that holds one of a few values, often as a plain
string. Most rows share theirs with many others, so a database reads the table anyway."""

_candidates: WeakKeyDictionary[Any, _Columns] = WeakKeyDictionary()
"""What each compiled statement filters on without an index, by its mapping.
SQLAlchemy compiles a statement once and reuses it, so this is worked out once."""

_in_database: WeakKeyDictionary[Engine, dict[tuple[str | None, str], frozenset[str] | None]] = (
    WeakKeyDictionary()
)
"""The first column of every index of a table, as the database has it."""


def _table_of(column: Any) -> Table | None:
    """The table a column belongs to, seen through an alias."""
    table = getattr(column, "table", None)
    while isinstance(table, Alias):
        table = table.element
    return table if isinstance(table, Table) else None


def _columns_in(clause: Any) -> _Columns:
    """The columns ``clause`` mentions, as their tables define them."""
    found = []
    for node in visitors.iterate(clause):
        if isinstance(node, Column):
            table = _table_of(node)
            if table is not None:
                found.append(table.c[node.key])
    return found


def _conjuncts(clause: Any) -> Iterator[Any]:
    """The conditions that all have to hold."""
    if isinstance(clause, Grouping):
        yield from _conjuncts(clause.element)
    elif isinstance(clause, BooleanClauseList) and clause.operator is operators.and_:
        for part in clause.clauses:
            yield from _conjuncts(part)
    elif clause is not None:
        yield clause


def _filters(compiled: Any) -> list[Any]:
    """Every condition of a statement: the ones it was written with, and the ones
    SQLAlchemy added, such as those of ``with_loader_criteria()``."""
    statements = (compiled.statement, getattr(compiled.compile_state, "statement", None))
    return [
        condition
        for statement in statements
        for condition in _conjuncts(getattr(statement, "whereclause", None))
    ]


def _sorted_by(statement: Any) -> _Columns | None:
    """The columns a statement sorts by, when it stops after some rows, or ``None``
    when SQLAlchemy does not say."""
    limit, order = limit_of(statement), order_by_of(statement)
    if not is_known(limit, order):
        return None
    if limit is None:
        return []
    return [column for clause in order for column in _columns_in(clause)]


def _holds_few_values(column: Column[Any]) -> bool:
    if isinstance(column.type, (Boolean, Enum)):
        return True
    return column.name.lower().rpartition("_")[2] in _FEW_VALUES


def _looked_up(condition: Any) -> Column[Any] | None:
    """The column a condition compares with given values."""
    if not isinstance(condition, BinaryExpression) or condition.operator not in _LOOKS_UP:
        return None
    sides = (condition.left, condition.right)
    if not any(isinstance(side, BindParameter) for side in sides):
        return None
    columns = [column for side in sides if isinstance(side, Column) for column in _columns_in(side)]
    return columns[0] if columns and not _holds_few_values(columns[0]) else None


def _joins(condition: Any) -> bool:
    """Whether a condition ties two tables together, which filters neither."""
    return (
        isinstance(condition, BinaryExpression)
        and isinstance(condition.left, Column)
        and isinstance(condition.right, Column)
    )


def _starts_an_index(column: Column[Any]) -> bool:
    """Whether the mapping has an index that begins with ``column``."""
    table = column.table
    starts: _Columns = [*table.primary_key.columns][:1]
    for constraint in (*table.indexes, *table.constraints):
        if isinstance(constraint, Index):
            starts += _columns_in(constraint.expressions[0])
        elif isinstance(constraint, UniqueConstraint):
            starts += [*constraint.columns][:1]
    return any(column is start for start in starts)


def _kinds_of_rows(statement: Any) -> frozenset[Any]:
    """The columns that say which class a row is of. SQLAlchemy filters by them on
    its own, and there are too few kinds for an index to be of use."""
    described = getattr(statement, "column_descriptions", ())
    mappers = [inspect(each["entity"]).mapper for each in described if each.get("entity")]
    return frozenset(mapper.polymorphic_on for mapper in mappers)


def _without_an_index(compiled: Any) -> _Columns:
    conditions = [condition for condition in _filters(compiled) if not _joins(condition)]
    mentioned = [column for condition in conditions for column in _columns_in(condition)]
    sorted_by = _sorted_by(compiled.statement)
    if sorted_by is None or any(map(_starts_an_index, [*mentioned, *sorted_by])):
        return []
    kinds = _kinds_of_rows(compiled.statement)
    looked_up = [column for column in map(_looked_up, conditions) if column is not None]
    looked_up = [column for column in looked_up if column not in kinds]
    return [column for column in dict.fromkeys(looked_up) if column.table is looked_up[0].table]


def _ask(connection: Connection, name: str, schema: str | None) -> frozenset[str] | None:
    inspector = inspect(connection)
    if name not in inspector.get_table_names(schema):
        return None
    starts = [*inspector.get_pk_constraint(name, schema)["constrained_columns"][:1]]
    for index in inspector.get_indexes(name, schema):
        first = index["column_names"][0]
        if first is None:
            return None
        starts.append(first)
    for constraint in inspector.get_unique_constraints(name, schema):
        starts.append(constraint["column_names"][0])
    return frozenset(starts)


def _database_starts(connection: Connection, table: Table) -> frozenset[str] | None:
    """The first column of every index of ``table`` in the database, or ``None``
    when it cannot say: a view, a temporary table, an index on an expression."""
    translated = connection.get_execution_options().get("schema_translate_map") or {}
    key = (translated.get(table.schema, table.schema), table.name)
    known = _in_database.setdefault(connection.engine, {})
    if key not in known:
        # SQLAlchemy warns about an index it cannot describe, which is one more way
        # of not being able to say.
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            try:
                known[key] = _ask(connection, key[1], key[0])
            except (SQLAlchemyError, SAWarning, NotImplementedError):
                known[key] = None
    return known[key]


def unindexed_filter(connection: Connection, compiled: Any) -> str | None:
    """``orders.customer_id`` when a statement looks rows up by columns of which
    none starts an index, else ``None``.

    May ask the database, on the connection that is about to run the statement.
    """
    if compiled.compile_state is None:
        return None
    if compiled not in _candidates:
        _candidates[compiled] = _without_an_index(compiled)
    columns = _candidates[compiled]
    if not columns:
        return None
    table = columns[0].table
    starts = _database_starts(connection, table)
    if starts is None or any(column.name in starts for column in columns):
        return None
    return " + ".join(f"{table.name}.{column.name}" for column in columns)
