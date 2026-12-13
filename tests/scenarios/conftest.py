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
