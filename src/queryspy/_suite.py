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


def is_whole_suite(config: pytest.Config, *, deselected: bool) -> bool:
    """Whether this run was asked for every test there is.

    A path on the command line that leaves out some of ``testpaths``, or that is
    not a directory, asks for less.
    """
    if deselected or _asks_for_less(config):
        return False
    asked = [Path(config.invocation_params.dir, argument).resolve() for argument in config.args]
    everything = [Path(config.rootpath, path).resolve() for path in config.getini("testpaths")]
    if not everything:
        return all(path.is_dir() for path in asked)
    return all(any(path.is_relative_to(start) for start in asked) for path in everything)
