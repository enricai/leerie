"""conftest's `_no_tree_build_backoff` (#541): a test whose subject is not the
tree-build backoff does not wait it.

`_tree_build_with_backoff` waits `tree_build_backoff_sec` (30 s), then 60 s,
between held-out tree-build attempts — right in production (DESIGN §8 *A
validity tree that could not be built is a measurement failure*), real wall
time in every test that goes through a failing build. The fixture runs the
real function with no wait; the attempts, the teardown between them and the
returned error are the real ones. Tests whose subject IS the spacing opt out
with `@pytest.mark.real_tree_build_backoff`."""
from __future__ import annotations

import asyncio
import time

import pytest

from tests.model_time import HANG_SEC
from tests.test_acceptance_unmeasured_resume import (EFFORTS, MODELS, TASK,
                                                     _caps, _failing_add,
                                                     _one_set)


def test_a_failing_build_is_retried_without_the_production_wait(
        leerie, tmp_path, monkeypatch):
    """The real phase, default caps (`tree_build_backoff_sec` 30), `git
    worktree add` failing at the process boundary: every attempt is still
    made and the set is unmeasured, but the 30 s + 60 s are not waited."""
    assert leerie.DEFAULT_CAPS["tree_build_backoff_sec"] == 30
    st, _head = _one_set(leerie, tmp_path, monkeypatch)
    failed = _failing_add(leerie, monkeypatch)
    caps = _caps(leerie, acceptance_sets=1)
    assert caps["tree_build_backoff_sec"] == 30
    t0 = time.monotonic()
    acc = asyncio.run(leerie.phase_acceptance_write(
        TASK, st, caps, MODELS, EFFORTS))
    took = time.monotonic() - t0
    assert acc["sets"] == []
    assert [u["index"] for u in acc["unmeasured"]] == [1]
    assert "synthetic-host-event" in acc["unmeasured"][0]["error"]
    assert "after 3 attempt(s)" in acc["unmeasured"][0]["error"]
    assert len(failed) == 3
    assert took < HANG_SEC, took     # the production waits are 90 s


@pytest.mark.real_tree_build_backoff
def test_the_marker_keeps_the_real_spacing(leerie):
    """Opted out: the real function, a real sleep between attempts."""
    assert leerie._tree_build_with_backoff.__module__ == leerie.__name__
    assert leerie._tree_build_with_backoff.__qualname__ == \
        "_tree_build_with_backoff"
    at: list[float] = []

    async def build() -> str:
        at.append(time.monotonic())
        return "synthetic" if len(at) < 3 else ""
    error, n = asyncio.run(leerie._tree_build_with_backoff(
        {"deps_install_retries": 2, "tree_build_backoff_sec": 1}, "t", build))
    assert (error, n) == ("", 3)
    assert at[1] - at[0] >= 1
    assert at[2] - at[1] >= 2
