"""Rendering findings for humans.

Output is tuned for a pytest failure message: the headline first, then where in
*your* code it came from, then the SQL, then the fix.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._detect import Finding
from ._hints import hint_for, hint_for_growth
from ._kinds import CALL_IN_TRANSACTION

if TYPE_CHECKING:
    from ._frames import AppFrame
    from ._growth import Growth
    from ._recorder import ExecutedStatement, SlowStatement

__all__ = [
    "render_finding",
    "render_findings",
    "render_growth",
    "render_statements",
    "render_timing",
]

_MAX_SQL = 120
_MAX_STATEMENT_LINES = 40
"""Runs of statements listed in a count failure before the rest are summed up.
A budget blown by a thousand queries should still fit on a screen."""

_HEADLINES = {
    "lazy_load": "N+1 detected: {count} queries for {label} (lazy load)",
    "column_load": "N+1 detected: {count} column loads for {label}",
    "repeated_statement": "{count} identical queries",
    "write_loop": "write loop: {count} single-row statements for {label}",
    "cartesian_load": "cartesian load: {label} joined side by side in one query ({count}x)",
    "blocking_query": "blocking query: async def {label}() holds up the event loop ({count}x)",
    "missing_index": "missing index: no index starts with {label} ({count}x)",
    "unused_eager_load": "unused eager load: nothing read {label} ({count}x)",
    "unused_column": "unused column: {label} came with {count} objects and nothing read it",
    "call_in_transaction": "outside call in an open transaction: {label} ({count}x)",
}


def _truncate(sql: str) -> str:
    if len(sql) <= _MAX_SQL:
        return sql
    return sql[: _MAX_SQL - 3] + "..."


def _is_there(loop: AppFrame, frame: AppFrame | None) -> bool:
    """Whether the line that sent the query is the one that the loop comes back to."""
    return frame is not None and (loop.filename, loop.lineno) == (frame.filename, frame.lineno)


def render_finding(finding: Finding) -> str:
    """Render one finding as an indented, multi-line block."""
    lines = [_HEADLINES[finding.kind].format(count=finding.count, label=finding.label)]
    if finding.frame is not None:
        lines.append(f"  triggered from {finding.frame}")
    if finding.loop is not None and not _is_there(finding.loop, finding.frame):
        lines.append(f"  in the loop at {finding.loop}")
    lead = "last statement: " if finding.kind == CALL_IN_TRANSACTION else ""
    lines.append(f"  {lead}{_truncate(finding.sql)}")
    lines.append(f"  fix: {hint_for(finding)}")
    return "\n".join(lines)


def render_findings(findings: list[Finding]) -> str:
    """Render every finding, worst first."""
    return "\n\n".join(render_finding(finding) for finding in findings)


def render_growth(growths: list[Growth], findings: list[Finding]) -> str:
    """Every statement that ran more often when there was more data, with the fix of
    the finding from the same line, if that line is one."""
    fixes = {finding.frame: hint_for(finding) for finding in findings if finding.frame}
    blocks = []
    for growth in growths:
        statement = growth.statement
        lines = [f"{growth.before} before, {growth.after} after: {_truncate(statement.sql)}"]
        if statement.frame is not None:
            lines.append(f"  triggered from {statement.frame}")
        fix = fixes.get(statement.frame) if statement.frame else None
        lines.append(f"  fix: {fix or hint_for_growth(statement.sql)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render_timing(db_duration_ms: float, slowest: SlowStatement | None) -> str:
    """One line of timing, naming the slowest statement when it dominates.

    Timing is reported per window, never per finding: attributing milliseconds
    to a finding would mean correlating the ORM and cursor layers, which is the
    one thing the recorder refuses to do.
    """
    line = f"{db_duration_ms:.1f}ms in the database"
    if slowest is None:
        return line
    share = slowest.duration_ms / db_duration_ms if db_duration_ms else 0.0
    if share < 0.5:
        return line
    return (
        f"{line}, {slowest.duration_ms:.1f}ms of it in one statement:\n  {_truncate(slowest.sql)}"
    )


def _runs(statements: list[ExecutedStatement]) -> list[tuple[int, int, ExecutedStatement]]:
    """Consecutive identical statements from the same line, as (first, count, statement)."""
    runs: list[tuple[int, int, ExecutedStatement]] = []
    for position, statement in enumerate(statements, start=1):
        if runs and runs[-1][2] == statement:
            first, count, _ = runs[-1]
            runs[-1] = (first, count + 1, statement)
        else:
            runs.append((position, 1, statement))
    return runs


def render_statements(statements: list[ExecutedStatement]) -> str:
    """Every statement a count failure counted, in order, with where it came from.

    A run of the same statement from the same line - the shape of an N+1 - is
    one entry with its count, so the loop is visible at a glance instead of
    being a screenful of identical lines.
    """
    runs = _runs(statements)
    noun = "statement" if len(statements) == 1 else "statements"
    lines = [f"{len(statements)} {noun}, in order:"]
    for first, count, statement in runs[:_MAX_STATEMENT_LINES]:
        position = str(first) if count == 1 else f"{first}-{first + count - 1}"
        repeat = "" if count == 1 else f" ({count} times)"
        lines.append(f"  {position}. {_truncate(statement.sql)}{repeat}")
        if statement.frame is not None:
            lines.append(f"     from {statement.frame}")
    hidden = runs[_MAX_STATEMENT_LINES:]
    if hidden:
        rest = sum(count for _, count, _ in hidden)
        lines.append(f"  ... and {rest} more")
    return "\n".join(lines)
