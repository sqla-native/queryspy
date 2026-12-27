"""The kinds of finding, and how the options name them."""

from __future__ import annotations

from collections.abc import Iterable

__all__ = [
    "BLOCKING_QUERY",
    "CALL_IN_TRANSACTION",
    "CARTESIAN_LOAD",
    "KINDS",
    "MISSING_INDEX",
    "N_PLUS_ONE_KINDS",
    "SUITE_KINDS",
    "UNUSED_COLUMN",
    "UNUSED_EAGER_LOAD",
    "WRITE_LOOP",
    "names_of",
    "parse_kinds",
    "requested_kinds",
]

N_PLUS_ONE_KINDS = ("lazy_load", "column_load", "repeated_statement")
"""The kinds of N+1, in detector order: most precise first. Always recorded."""

WRITE_LOOP = "write_loop"
CARTESIAN_LOAD = "cartesian_load"
BLOCKING_QUERY = "blocking_query"
MISSING_INDEX = "missing_index"
UNUSED_EAGER_LOAD = "unused_eager_load"
UNUSED_COLUMN = "unused_column"
CALL_IN_TRANSACTION = "call_in_transaction"

KINDS = (
    *N_PLUS_ONE_KINDS,
    WRITE_LOOP,
    CARTESIAN_LOAD,
    BLOCKING_QUERY,
    MISSING_INDEX,
    UNUSED_EAGER_LOAD,
    UNUSED_COLUMN,
    CALL_IN_TRANSACTION,
)
"""Every finding kind."""

SUITE_KINDS = frozenset({UNUSED_EAGER_LOAD, UNUSED_COLUMN})
"""The kinds that no single test can tell: what one does not read, another may."""


def parse_kinds(value: str | Iterable[str]) -> frozenset[str]:
    """The kinds a value names.

    ``none`` names nothing, ``n_plus_one`` every kind of N+1, and anything else is
    a comma-separated string or an iterable of kind names. An unknown name raises
    ``ValueError``, so a typo cannot quietly turn a check off.
    """
    names = value.split(",") if isinstance(value, str) else list(value)
    kinds: set[str] = set()
    for raw in names:
        name = raw.strip()
        if name in ("", "none"):
            continue
        if name == "n_plus_one":
            kinds.update(N_PLUS_ONE_KINDS)
        elif name in KINDS:
            kinds.add(name)
        else:
            expected = ", ".join(("none", "n_plus_one", *KINDS))
            raise ValueError(f"unknown value {name!r}; expected one of {expected}")
    return frozenset(kinds)


def names_of(kinds: frozenset[str]) -> list[str]:
    """The shortest way to name these kinds, in the order they are documented."""
    if not kinds.issuperset(N_PLUS_ONE_KINDS):
        return [kind for kind in KINDS if kind in kinds]
    return ["n_plus_one", *(kind for kind in KINDS if kind in kinds.difference(N_PLUS_ONE_KINDS))]


def requested_kinds(
    kinds: str | Iterable[str], *, external_calls: bool, write_loops: bool, cartesian_loads: bool
) -> frozenset[str]:
    """What to record besides an N+1. The flags are the older way to name three."""
    flags = {
        CALL_IN_TRANSACTION: external_calls,
        WRITE_LOOP: write_loops,
        CARTESIAN_LOAD: cartesian_loads,
    }
    return parse_kinds(kinds) | {kind for kind, wanted in flags.items() if wanted}
