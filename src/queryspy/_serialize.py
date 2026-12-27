"""Machine-readable findings: JSON for tooling, SARIF for GitHub code scanning.

SARIF is normally a static-analysis format and these findings are produced at
runtime, but the shape fits exactly: a rule id, a message, and a source
location. Uploading it to GitHub code scanning puts each N+1 as an annotation on
the line of the pull request that causes it.
"""

from __future__ import annotations

import json
from typing import Any

from ._detect import Finding
from ._frames import AppFrame, relative_to
from ._hints import hint_for

__all__ = ["to_dict", "to_json", "to_sarif"]

_SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_INFO_URI = "https://github.com/sqla-native/queryspy"

_RULES: dict[str, tuple[str, str]] = {
    "lazy_load": (
        "Relationship lazily loaded per row",
        "A relationship was loaded once per parent row. Load it eagerly instead.",
    ),
    "column_load": (
        "Column loaded per instance",
        "A deferred column, or an attribute refreshed after commit, was loaded once per instance.",
    ),
    "repeated_statement": (
        "Identical statement repeated",
        "The same statement ran several times with different parameters. Fetch "
        "the rows in one statement instead.",
    ),
    "write_loop": (
        "Rows written one at a time",
        "The same INSERT, UPDATE or DELETE ran once per row. Send the rows together instead.",
    ),
    "cartesian_load": (
        "Two collections joined in one query",
        "The query returns a row for every pair of their items, so its size is their "
        "product. Load all but one of them with selectinload().",
    ),
    "blocking_query": (
        "Blocking query in async code",
        "A synchronous driver was used inside an async function, so the event loop served "
        "nothing else until the database answered.",
    ),
    "missing_index": (
        "Lookup without an index",
        "No index starts with a column this query filters on, so the database reads the "
        "whole table. That is invisible on test data and slow on a real table.",
    ),
    "unused_eager_load": (
        "Relationship loaded and never read",
        "The query asks for a relationship that nothing reads afterwards. Drop the loader "
        "option, or pass it only where the related rows are used.",
    ),
    "unused_column": (
        "Large column loaded and never read",
        "The query loads a text, JSON or binary column that nothing reads afterwards. Leave "
        "it out with defer() or load_only().",
    ),
    "call_in_transaction": (
        "Outside call in an open transaction",
        "An HTTP request was sent between a query and its commit, so the transaction "
        "kept its connection and any row locks until the other side answered.",
    ),
}


def to_dict(finding: Finding, *, root: str | None = None) -> dict[str, Any]:
    """One finding as a plain, JSON-safe mapping."""
    payload: dict[str, Any] = {
        "kind": finding.kind,
        "label": finding.label,
        "count": finding.count,
        "sql": finding.sql,
        "entity": finding.entity,
        "hint": hint_for(finding),
    }
    if finding.origin is not None:
        payload["origin"] = finding.origin
    if finding.frame is not None:
        payload["location"] = _location(finding.frame, root)
    if finding.loop is not None:
        payload["loop"] = _location(finding.loop, root)
    return payload


def _location(frame: AppFrame, root: str | None) -> dict[str, Any]:
    return {
        "file": relative_to(frame.filename, root),
        "line": frame.lineno,
        "function": frame.function,
    }


def to_json(
    findings: list[Finding], *, version: str, root: str | None = None, indent: int = 2
) -> str:
    """The whole result set as JSON."""
    document = {
        "tool": "queryspy",
        "version": version,
        "findings": [to_dict(finding, root=root) for finding in findings],
    }
    return json.dumps(document, indent=indent, sort_keys=False) + "\n"


def _sarif_result(finding: Finding, root: str | None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ruleId": finding.kind,
        "level": "warning",
        "message": {"text": _message(finding)},
    }
    if finding.frame is not None:
        result["locations"] = [_sarif_location(finding.frame, root)]
    if finding.loop is not None:
        result["relatedLocations"] = [
            {**_sarif_location(finding.loop, root), "message": {"text": "The loop it runs in"}}
        ]
    return result


def _sarif_location(frame: AppFrame, root: str | None) -> dict[str, Any]:
    return {
        "physicalLocation": {
            "artifactLocation": {"uri": relative_to(frame.filename, root)},
            "region": {"startLine": frame.lineno},
        }
    }


def _message(finding: Finding) -> str:
    prefix = f"[{finding.origin}] " if finding.origin else ""
    return f"{prefix}{finding.count}x {finding.label} ({finding.kind}). {hint_for(finding)}"


def _sarif_rules(findings: list[Finding]) -> list[dict[str, Any]]:
    """Only describe rules that actually fired, so the tool block stays honest."""
    seen = [kind for kind in _RULES if any(f.kind == kind for f in findings)]
    return [
        {
            "id": kind,
            "name": kind,
            "shortDescription": {"text": _RULES[kind][0]},
            "fullDescription": {"text": _RULES[kind][1]},
            "helpUri": f"{_INFO_URI}#what-it-catches",
            "defaultConfiguration": {"level": "warning"},
        }
        for kind in seen
    ]


def to_sarif(
    findings: list[Finding], *, version: str, root: str | None = None, indent: int = 2
) -> str:
    """SARIF 2.1.0, ready to upload to GitHub code scanning."""
    document = {
        "$schema": _SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "queryspy",
                        "version": version,
                        "informationUri": _INFO_URI,
                        "rules": _sarif_rules(findings),
                    }
                },
                "results": [_sarif_result(finding, root) for finding in findings],
            }
        ],
    }
    return json.dumps(document, indent=indent) + "\n"
