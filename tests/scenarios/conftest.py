"""Fixtures shared by the scenario tests."""
from __future__ import annotations

import site

import pytest


@pytest.fixture(autouse=True)
def _synthetic_runner_is_the_suites(monkeypatch):
    """A synthetic project's `python3 -m pytest` sees the pytest running this
    suite. tests/conftest.py gives the session its own HOME, which hides a
    `pip install --user` pytest from a child interpreter; `site` resolved the
    user base at startup, before that."""
    monkeypatch.setenv("PYTHONUSERBASE", site.getuserbase())
