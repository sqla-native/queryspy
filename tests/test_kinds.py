"""Naming the kinds of finding, in the options that take them."""

from __future__ import annotations

import pytest

from queryspy import (
    BlockingQueryError,
    CallInTransactionError,
    CartesianLoadError,
    NPlusOneError,
    QuerySpyError,
    record,
)
from queryspy._hints import _HINTS
from queryspy._kinds import KINDS, N_PLUS_ONE_KINDS, parse_kinds, requested_kinds
from queryspy._report import _HEADLINES
from queryspy._serialize import _RULES
from queryspy.api import error_for


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", set()),
        ("none", set()),
        ("n_plus_one", {*N_PLUS_ONE_KINDS}),
        (" write_loop , blocking_query,", {"write_loop", "blocking_query"}),
        (["cartesian_load", "none"], {"cartesian_load"}),
        (frozenset({"lazy_load"}), {"lazy_load"}),
    ],
)
def test_a_value_names_kinds(value: object, expected: set[str]) -> None:
    assert parse_kinds(value) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["write_loops", ["lazy_load", "typo"]])
def test_an_unknown_name_is_an_error(value: object) -> None:
    with pytest.raises(ValueError, match=r"unknown value '(write_loops|typo)'; expected one of"):
        parse_kinds(value)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="expected one of none, n_plus_one, lazy_load"):
        record(kinds=value).__enter__()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("flag", "kind"),
    [
        ("external_calls", "call_in_transaction"),
        ("write_loops", "write_loop"),
        ("cartesian_loads", "cartesian_load"),
    ],
)
def test_the_older_flags_name_a_kind_each(flag: str, kind: str) -> None:
    flags = dict.fromkeys(("external_calls", "write_loops", "cartesian_loads"), False)
    assert requested_kinds("blocking_query", **flags) == {"blocking_query"}
    assert requested_kinds("blocking_query", **{**flags, flag: True}) == {"blocking_query", kind}


def test_every_kind_can_be_described() -> None:
    assert set(KINDS) == set(_HINTS) == set(_HEADLINES) == set(_RULES)


@pytest.mark.parametrize(
    ("kinds", "error"),
    [
        ({"lazy_load", "blocking_query"}, NPlusOneError),
        ({"write_loop"}, NPlusOneError),
        ({"cartesian_load"}, CartesianLoadError),
        ({"blocking_query"}, BlockingQueryError),
        ({"call_in_transaction"}, CallInTransactionError),
        ({"cartesian_load", "blocking_query"}, QuerySpyError),
    ],
)
def test_the_error_follows_the_kinds(kinds: set[str], error: type[Exception]) -> None:
    assert error_for(kinds) is error
