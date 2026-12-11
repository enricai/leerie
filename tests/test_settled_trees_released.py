"""A settled subtask's trees go when it settles (DESIGN §6 *A settled
subtask's trees go when it settles*).

A `complete` subtask's worktree, tree repository and committed view used to
stand until its whole wave was integrated: 14 views of 1.5 GB and seven
worker trees of 1.2 GB on the navegando run a70fb4a6. Now its trees go as it
settles, and whatever reads it later makes them again from the branch in the
run repository. Its committed view is no tree of its own: a tree of the
run's measurement pool, held while a measurement of it runs and given back
at its commit (DESIGN §8 *A view is held only by the measurement that asks
for it*, #1127). Real git, through the real scripts and helpers; nothing is
stubbed but what a test names.
"""
from __future__ import annotations

import functools
import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import os
from pathlib import Path
from unittest import mock

import pytest

from tests.test_run_repo import RUN_ID, _git, _setup_run, _St, _subtask, \
    _user_repo
from tests.test_tree_repos import _commit

from tests.conftest import PerRepoFields, in_view_leases, per_repo

pytestmark = pytest.mark.real_planning_worktree

SUB = f"leerie/subtasks/{RUN_ID}/s1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = _user_repo(tmp_path)
    state = tmp_path / "state"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("LEERIE_STATE_DIR", str(state))
    return repo, state, _St(repo, state)


def _settled(leerie, st) -> tuple[Path, str]:
    """A subtask tree with one commit, taken as a worker's exit takes it."""
    _setup_run(leerie, st)
    wt = _subtask(leerie, st, "s1")
    head = _commit(wt, "w.txt")
    asyncio.run(leerie._take_after_worker(wt))
    return wt, head


def _registered(run_repo: Path) -> str:
    return _git(run_repo, "worktree", "list", "--porcelain")


def test_a_complete_subtasks_trees_go_when_it_settles(leerie, env):
    _repo, _state, st = env
    wt, head = _settled(leerie, st)
    view = asyncio.run(in_view_leases(leerie, leerie._committed_view(st, wt)))
    assert view is not None and view.is_dir()
    leerie._DEPS_INSTALLED.add(os.path.realpath(wt))

    asyncio.run(leerie._release_settled_trees(
        "s1", st.run_dir, {"status": "complete"}))

    assert not wt.exists()
    assert not (leerie._run_tree_repos(st.run_dir) / wt.name).exists()
    # The pool's tree its view was measured in stays, at the subtask's
    # commit, for the next measurement of it.
    assert _git(view, "rev-parse", "HEAD") == head
    assert str(view) in _registered(leerie._run_repo_path(st.run_dir))
    # A tree made again at its path installs afresh.
    assert os.path.realpath(wt) not in leerie._DEPS_INSTALLED
    # The work is the branch's, in the run repository.
    assert _git(leerie._run_repo_path(st.run_dir), "rev-parse", SUB) == head


def test_a_blocked_subtask_keeps_its_tree(leerie, env):
    _repo, _state, st = env
    wt, head = _settled(leerie, st)
    view = asyncio.run(in_view_leases(leerie, leerie._committed_view(st, wt)))

    asyncio.run(leerie._release_settled_trees(
        "s1", st.run_dir, {"status": "blocked"}))

    assert (wt / "w.txt").is_file()
    assert _git(wt, "rev-parse", "HEAD") == head
    assert _git(view, "rev-parse", "HEAD") == head      # the pool's


def test_a_released_subtasks_view_is_made_again_from_its_branch(leerie, env):
    _repo, _state, st = env
    wt, head = _settled(leerie, st)
    asyncio.run(leerie._release_settled_trees(
        "s1", st.run_dir, {"status": "complete"}))
    assert not wt.exists()

    assert asyncio.run(leerie._view_ref(st, wt)) == SUB
    view = asyncio.run(in_view_leases(leerie, leerie._committed_view(st, wt)))
    assert view is not None
    assert _git(view, "rev-parse", "HEAD") == head
    assert (view / "w.txt").read_text() == "x\n"


def test_a_re_drive_makes_the_released_tree_again(leerie, env):
    _repo, _state, st = env
    wt, head = _settled(leerie, st)
    asyncio.run(leerie._release_settled_trees(
        "s1", st.run_dir, {"status": "complete"}))

    again = _subtask(leerie, st, "s1")

    assert again == wt
    assert _git(wt, "rev-parse", "HEAD") == head
    assert _git(wt, "symbolic-ref", "--short", "HEAD") == SUB
    assert (leerie._run_tree_repos(st.run_dir) / wt.name / "HEAD").is_file()


def test_a_coverage_evaluation_reads_the_branch_and_gives_its_view_back(
        leerie, env, monkeypatch):
    _repo, _state, st = env
    wt, head = _settled(leerie, st)
    asyncio.run(leerie._release_settled_trees(
        "s1", st.run_dir, {"status": "complete"}))
    view = leerie._helper_worktree_path(st, "measure-1")
    seen: list[tuple[Path, str]] = []
    real_bin = leerie._vitest_coverage_bin

    def spy(tree):
        seen.append((Path(tree), _git(tree, "rev-parse", "HEAD")
                     if Path(tree).is_dir() else ""))
        return real_bin(tree)

    monkeypatch.setattr(leerie, "_vitest_coverage_bin", spy)

    rec = asyncio.run(leerie._evaluate_subtask_coverage(
        "s1", st, dict(leerie.DEFAULT_CAPS), st.run_dir))

    # Measured in a view made from the branch at the settled commit (this
    # repository has no vitest), not refused for want of a tree.
    assert seen == [(view, head)], seen
    assert rec["measured"] is False and "vitest" in rec["why"], rec
    # Given back to the pool when the evaluation ended, at its commit.
    with leerie._MEASURE_POOL_LOCK:
        (e,) = leerie._measure_pool(st, False)
    assert (e["path"], e["tip"], e["lessees"]) == (view, head, 0)

    missing = asyncio.run(leerie._evaluate_subtask_coverage(
        "s9", st, dict(leerie.DEFAULT_CAPS), st.run_dir))
    assert missing == {"measured": False, "why": "no subtask branch"}


def _drive_wave(leerie, monkeypatch, wave: list[str], settle,
                evaluate) -> list[str]:
    """`phase_execute` over one wave with one slot, its real settle, release
    and re-drive loops; the settle, the evaluation, the tree removal and
    integration are stubs that log to the returned events."""
    st = mock.Mock()
    st.data = {"waves": [wave], "completed_waves": 0,
               "subtask_status": {}, "integration_gate": {},
               "skip_base_baseline": True, **per_repo(base_sha="0" * 40)}
    st.save = mock.Mock()
    st.repo_get = functools.partial(PerRepoFields.repo_get, st)
    st.repo_set = functools.partial(PerRepoFields.repo_set, st)
    st.repo_root = "/tmp/repo"
    st.path = "/tmp/state.json"
    st.run_id = RUN_ID
    st.run_dir = Path("/nonexistent-leerie-run-dir")
    caps = dict(leerie.DEFAULT_CAPS)
    caps["max_parallel"] = 1
    events: list[str] = []

    async def prune(sid, _dir):
        events.append(f"release {sid}")

    async def settle_logged(sid, *a, **k):
        note = k.get("redrive_note")
        events.append(f"settle {sid}" + (" re-drive" if note else ""))
        return await settle(sid, note)

    async def evaluate_logged(sid, *a, **k):
        events.append(f"evaluate {sid}")
        return await evaluate(sid)

    async def integrate(wave, results, *_a, **_k):
        events.append("integrate")
        return [s for s in wave if results[s]["status"] == "complete"]

    monkeypatch.setattr(leerie, "_run_script", mock.AsyncMock(
        return_value=mock.Mock(returncode=0, stderr="")))
    monkeypatch.setattr(leerie, "_prune_leerie_worktrees", mock.Mock())
    monkeypatch.setattr(leerie, "_disk_free_ratio", lambda p: 0.9)
    monkeypatch.setattr(leerie, "_degrade_max_parallel_for_wave",
                        lambda max_parallel, demand: max_parallel)
    monkeypatch.setattr(leerie, "_scan_conflict_markers",
                        mock.AsyncMock(return_value=None))
    monkeypatch.setattr(leerie, "_prune_subtask_worktree", prune)
    monkeypatch.setattr(leerie, "_settle_subtask", settle_logged)
    monkeypatch.setattr(leerie, "integrate_wave", integrate)
    monkeypatch.setattr(leerie, "_evaluate_subtask_coverage",
                        evaluate_logged)
    monkeypatch.setattr(leerie, "_assert_repo_unchanged", mock.AsyncMock())
    monkeypatch.setattr(leerie, "_ensure_run_repo_or_die", mock.AsyncMock())
    monkeypatch.setattr(leerie, "_refresh_run_repo_base_or_die",
                        mock.AsyncMock())
    monkeypatch.setattr(leerie, "_wave_sids_not_integrated",
                        mock.AsyncMock(return_value=[]))
    # The run repository's branch tip a re-drive round starts at.
    monkeypatch.setattr(leerie, "_ref_sha",
                        mock.AsyncMock(return_value="1" * 40))
    monkeypatch.setattr(leerie, "_branch_head_sha",
                        mock.AsyncMock(return_value="1" * 40))

    asyncio.run(leerie.phase_execute(Path("/nonexistent-leerie-run-dir"),
                                     st, caps, {}, {}))
    return events


_COMPLETE = {"status": "complete", "intent": "x", "criteria_results": []}


async def _unmeasured(_sid):
    return {"measured": False, "why": "stub"}


def test_phase_execute_releases_each_subtask_before_the_next_settles(
        leerie, monkeypatch):
    """The wave loop releases a settled subtask's trees as it settles, not
    after the wave: with one slot, the first subtask is evaluated and
    released before the second starts, and both before integration."""
    async def settle(_sid, _note):
        return dict(_COMPLETE)

    events = _drive_wave(leerie, monkeypatch, ["a", "b"], settle,
                         _unmeasured)

    # Each subtask's coverage is evaluated once, in the view its settle
    # left, before its trees go; the coverage pass does not measure again.
    assert events[:7] == ["settle a", "evaluate a", "release a",
                          "settle b", "evaluate b", "release b",
                          "integrate"], events


def test_a_coverage_re_drives_settle_is_evaluated_before_its_trees_go(
        leerie, monkeypatch):
    """#904: a coverage re-drive's settle is followed at once by the
    coverage evaluation at the same tip. That evaluation runs in the view
    the settle measured, before its trees go — never after, in a view made
    again and installed from nothing — and the loop does not measure it a
    second time."""
    reads: list[str] = []

    async def settle(_sid, _note):
        return dict(_COMPLETE)

    async def evaluate(_sid):
        reads.append("read")
        if len(reads) == 1:     # the first settle's lines are unexecuted
            return {"measured": True, "uncovered": {"src/a.ts": [3]},
                    "share": 1.0}
        return {"measured": True, "uncovered": {}, "share": 0.0}

    events = _drive_wave(leerie, monkeypatch, ["a"], settle, evaluate)

    assert events == ["settle a", "evaluate a", "release a",
                      "settle a re-drive", "evaluate a", "release a",
                      "integrate", "release a"], events


def test_a_blocked_re_drives_complete_settle_is_evaluated_before_its_trees_go(
        leerie, monkeypatch):
    """The same reader follows a blocked re-drive that ends `complete`: its
    coverage evaluation runs before its trees go, and once."""
    async def settle(_sid, note):
        if note is None:
            return {"status": "blocked", "blocker": "needs a fixture",
                    "intent": "x", "criteria_results": []}
        return dict(_COMPLETE)

    events = _drive_wave(leerie, monkeypatch, ["a"], settle, _unmeasured)

    # A blocked settle keeps its worktree (nothing is pruned); the
    # complete re-drive is read, then released.
    assert events == ["settle a",
                      "settle a re-drive", "evaluate a", "release a",
                      "integrate", "release a"], events


def test_coverage_redrive_changed_is_every_rounds_diff(leerie, env):
    """What the coverage re-drives changed is read from the rounds the run
    recorded and the branch, so an evaluation at a re-drive's settle — before
    the loop sees the result — has it: each round's files, never the
    subtask's own earlier work."""
    _repo, _state, st = env
    wt, before = _settled(leerie, st)
    with leerie._bound_subtask(st.run_dir, "s1"):
        assert asyncio.run(leerie._coverage_redrive_changed(st, "s1")) \
            == set()
        one = _commit(wt, "one.test.ts")
        asyncio.run(leerie._take_after_worker(wt))
        _commit(wt, "two.test.ts")
        asyncio.run(leerie._take_after_worker(wt))
        st.data["coverage_redrive"] = {"s1": {"rounds": [
            {"round": 1, "pre_sha": before},
            {"round": 2, "pre_sha": one}]}}
        assert asyncio.run(leerie._coverage_redrive_changed(st, "s1")) \
            == {"one.test.ts", "two.test.ts"}
        # A round with no start commit (no branch then) adds nothing.
        st.data["coverage_redrive"]["s1"]["rounds"] = [
            {"round": 1, "pre_sha": ""}, {"round": 2, "pre_sha": one}]
        assert asyncio.run(leerie._coverage_redrive_changed(st, "s1")) \
            == {"two.test.ts"}
