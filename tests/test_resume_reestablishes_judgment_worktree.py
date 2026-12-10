"""A run resumed past planning re-establishes the judgment worktree before
any judgment worker spawns (DESIGN §12 *Judgment-worker isolation*, L2;
issue #611).

The worktree is a filesystem fact an abnormal exit removes, not run state.
`_run_phases` used to establish it only inside its `waves` guard, so a run
resumed into execution — where contract-literal extraction, the re-plan
judges and the satisfied-probe still spawn with `cwd=_judgment_cwd(st)` —
spawned them into a directory that did not exist, and the extraction died
on `FileNotFoundError`, losing its evidence.

Driven for real: the real `_run_phases` on a resume whose state already
holds `waves`, the real `_ensure_planning_worktree` and
`scripts/planning-worktree.sh` over a real repository. Only the phases
around the judgment worker are stubbed; the first judgment worker after the
re-entry (contract-literal extraction) records what its cwd holds."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out as git


class _Args:
    """Every flag unset, like a bare `resume`."""
    resume = True
    task = None
    answers = None

    def __getattr__(self, name):
        return False


class _Stop(BaseException):   # not swallowed by the advisory `except`s
    pass


@pytest.mark.real_planning_worktree
def test_resume_into_execution_recreates_the_judgment_worktree(
        leerie, tmp_path, monkeypatch):
    from tests.test_met_items_refalsified_after_kept_rounds import (
        Replay, _fix_mul)
    r = Replay(leerie, tmp_path, monkeypatch, edit=_fix_mul)
    st = r.st
    st.data.update({"waves": [["s1"]], "completed_waves": 1,
                    "current_phase": "phase 5: conformance",
                    "worker_count": 1, "task": "t"})
    st.data.pop("finished_at", None)
    # As an abnormal exit leaves it: the state still names the planning
    # worktree, the directory is gone.
    gone = (leerie._run_worktrees(st.run_dir)
            / leerie._worktree_dirname(st.run_dir.name, "planning"))
    st.data["planning_worktree"] = str(gone)
    st.save()
    shutil.rmtree(gone, ignore_errors=True)
    assert not gone.exists()
    user_tip = git(st.repo_root, "rev-parse", "HEAD")

    seen: list[dict] = []

    async def extract(leerie_dir, s, *a, **k):
        cwd = Path(leerie._judgment_cwd(s))
        seen.append({
            "cwd": cwd, "is_dir": cwd.is_dir(),
            "head": (git(cwd, "rev-parse", "HEAD") if cwd.is_dir()
                     else None)})
        raise _Stop

    async def noop(*a, **k):
        return None

    async def none_list(*a, **k):
        return []
    monkeypatch.setattr(leerie, "_extract_contract_literals", extract)
    for name in ("phase_execute", "_run_pr_review", "_run_final_conformance",
                 "_run_delivery_recheck", "_run_acceptance_gate",
                 "_refresh_shipping_test_id_diff",
                 "_select_active_oauth_token", "_run_delivery_prejudge",
                 "_run_delivery_detection", "_assert_repo_unchanged"):
        monkeypatch.setattr(leerie, name, noop)
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions",
                        lambda *a, **k: None)
    async def _no_answers(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_apply_set_aside_answers", _no_answers)
    monkeypatch.setattr(leerie, "_delivery_recheck_due", lambda *a: False)
    try:
        asyncio.run(leerie._run_phases(
            _Args(), dict(r.caps), st.run_dir, st, "codebase", "normal",
            {}, {}))
    except _Stop:
        pass
    finally:
        st.release_lock()

    assert len(seen) == 1, seen
    got = seen[0]
    assert got["cwd"] == gone
    assert got["is_dir"] is True, (
        "a judgment worker past planning spawned into a missing cwd")
    # The tree it reads is the working branch's tip, as on a fresh run.
    assert got["head"] == user_tip
    assert st.data["planning_worktree"] == str(gone.resolve())
