"""N+1 and query-budget detection for SQLAlchemy 2.0, sync and async.

::

    from queryspy import assert_max_queries, no_n_plus_one

    def test_list_users(session):
        with no_n_plus_one():
            list_users(session)
"""

from __future__ import annotations

from ._detect import DEFAULT_THRESHOLD, Finding, detect
from ._frames import AppFrame
from ._recorder import (
    CallRecord,
    CartesianRecord,
    EventRecord,
    ExecutedStatement,
    QueryRecord,
    Recorder,
    SlowStatement,
)
from ._report import render_finding, render_findings, render_statements
from ._serialize import to_dict, to_json, to_sarif
from .api import (
    BlockingQueryError,
    CallInTransactionError,
    CartesianLoadError,
    MissingIndexError,
    NPlusOneError,
    QueryCountError,
    QueryGrowthError,
    QuerySpyError,
    UnusedColumnError,
    UnusedEagerLoadError,
    assert_constant_queries,
    assert_max_queries,
    assert_num_queries,
    ignore,
    no_calls_in_transaction,
    no_n_plus_one,
    record,
)

__all__ = [
    "DEFAULT_THRESHOLD",
    "AppFrame",
    "BlockingQueryError",
    "CallInTransactionError",
    "CallRecord",
    "CartesianLoadError",
    "CartesianRecord",
    "EventRecord",
    "ExecutedStatement",
    "Finding",
    "MissingIndexError",
    "NPlusOneError",
    "QueryCountError",
    "QueryGrowthError",
    "QueryRecord",
    "QuerySpyError",
    "Recorder",
    "SlowStatement",
    "UnusedColumnError",
    "UnusedEagerLoadError",
    "assert_constant_queries",
    "assert_max_queries",
    "assert_num_queries",
    "detect",
    "ignore",
    "no_calls_in_transaction",
    "no_n_plus_one",
    "record",
    "render_finding",
    "render_findings",
    "render_statements",
    "to_dict",
    "to_json",
    "to_sarif",
]

__version__ = "0.17.0"
