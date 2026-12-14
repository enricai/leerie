"""Fixtures shared by the scenario tests."""
from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _synthetic_runner_is_the_suites(monkeypatch):
    """A synthetic project's `python3 -m pytest` sees the pytest running this
    suite. tests/conftest.py gives the session its own HOME, which hides a
    `pip install --user` pytest from a child interpreter. The directory is
    read off the imported module: an xdist worker starts under that HOME, so
    its `site` user base already points there."""
    monkeypatch.setenv("PYTHONPATH",
                       str(Path(pytest.__file__).resolve().parents[1]),
                       prepend=os.pathsep)


@pytest.fixture(autouse=True)
def _no_outer_worker_git(monkeypatch):
    """Run inside a leerie worker, PATH leads with that worker's `git`
    wrapper (`scripts/cli-bin`). A scenario's own workers would take it for
    the real git (`LEERIE_REAL_GIT`), and the two wrappers then exec each
    other for ever."""
    monkeypatch.setenv("PATH", os.pathsep.join(
        d for d in os.environ["PATH"].split(os.pathsep)
        if Path(d).parts[-2:] != ("scripts", "cli-bin")))


@pytest.fixture(autouse=True)
def _no_outer_pytest_addopts(monkeypatch):
    """A scenario run's commands are a synthetic project's own: they must not
    inherit the `PYTEST_ADDOPTS` of whoever runs this suite. A leerie run that
    measures it names its JUnit report there, which the inner command cannot
    write, so a passing run read as `unconverged`."""
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
