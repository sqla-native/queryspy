"""Whether a test run saw the whole suite, which is what it takes to say that something
no longer occurs."""

from __future__ import annotations

from pathlib import Path

import pytest

__all__ = ["is_whole_suite"]


def _asks_for_less(config: pytest.Config) -> bool:
    """``--lf`` leaves out whole files without a word to the plugins, and so does an
    ``--ignore``. One in ``addopts`` is how a project says what its suite is."""
    given = config.invocation_params.args
    return bool(config.getoption("lf", False)) or any(
        str(argument).startswith("--ignore") for argument in given
    )


def _always_deselects(config: pytest.Config) -> int:
    """How many options in the project's own ``addopts`` deselect tests, or none if the
    command line has one too."""
    marks, words = config.getoption("markexpr", ""), config.getoption("keyword", "")
    tests = config.getoption("deselect", None) or []
    asked = {"-m": [marks] if marks else [], "-k": [words] if words else [], "--deselect=": tests}
    own = {str(argument) for argument in config.getini("addopts")}
    for option, values in asked.items():
        if not all(value in own or f"{option}{value}" in own for value in values):
            return 0
    return sum(bool(values) for values in asked.values())


def is_whole_suite(config: pytest.Config, *, deselections: int) -> bool:
    """Whether this run was asked for every test there is.

    A path on the command line that leaves out some of ``testpaths`` asks for less. In a
    project without them, that is any but its own folder and those right below, such
    as ``tests``. So does whatever deselects tests, which happened
    ``deselections`` times, unless the project always does it: pytest says so once for
    each kind of option, and a plugin that leaves out more adds one.
    """
    if deselections > _always_deselects(config) or _asks_for_less(config):
        return False
    asked = [Path(config.invocation_params.dir, argument).resolve() for argument in config.args]
    everything = [Path(config.rootpath, path).resolve() for path in config.getini("testpaths")]
    if not everything:
        root = Path(config.rootpath).resolve()
        return all(path.is_dir() and root in (path, path.parent) for path in asked)
    return all(any(path.is_relative_to(start) for start in asked) for path in everything)
