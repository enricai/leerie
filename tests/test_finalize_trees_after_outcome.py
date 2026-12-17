"""#871: removing a finished run's trees never holds back its outcome, and
never silently stops halfway (DESIGN §6 *Removing a finished run's trees
never holds back its outcome*).

- Finalize records the outcome and `finished_at` (state and `run.json`)
  before `cleanup.sh` is started, on the pushing path and on the
  empty-branch no-work exit.
- `cleanup.sh` removes a run's trees concurrently, each under its own bound:
  N trees whose removals each wait for all N to start finish only when they
  run at once.
- A tree still on disk after cleanup is recorded in `worktrees_left` with
  its reason, and preflight's reap takes such a run without the idle wait.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_worktree_reap import _repo, _run

REPO_ROOT = Path(__file__).resolve().parent.parent
CLEANUP_SH = REPO_ROOT / "scripts" / "cleanup.sh"


def _finalizable_state(leerie, tmp_path: Path, *, base: str | None = None):
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    st = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    st.data["waves"] = [["feat-001"]]
    st.data["completed_waves"] = 1
    st.data["worker_count"] = 2
    st.data["subtask_status"] = {"feat-001": "complete"}
    st.repo_set("working_branch", "main")
    if base:
        st.repo_set("base_sha", base)
    st.save()
    return st


def _finalize_seeing_disk_at_cleanup(leerie, monkeypatch, tmp_path,
                                     *, rev_count: str, base: str | None):
    """Run phase_finalize; return (what state.json and run.json held on disk
    when cleanup.sh started, the State)."""
    seen: dict = {}

    async def _fake_run_script(name, *args, st, **_kw):
        if name == "cleanup.sh":
            seen["state"] = json.loads((st.run_dir / "state.json").read_text())
            rj = st.run_dir / "run.json"
            seen["run_json"] = (json.loads(rj.read_text()) if rj.exists()
                                else {})
        return subprocess.CompletedProcess(["bash", name, *args], 0, "", "")

    async def _fake_run_proc(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 0, rev_count + "\n", "")

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    monkeypatch.setattr(leerie, "_run_proc", _fake_run_proc)
    monkeypatch.setattr(leerie, "capture_repo_deps", _noop)
    monkeypatch.setattr(leerie, "_store_tracked_test_report", _noop)
    st = _finalizable_state(leerie, tmp_path, base=base)
    caps = dict(leerie.DEFAULT_CAPS)
    try:
        asyncio.run(leerie.phase_finalize(
            st.leerie_root, st, no_push=True, no_verify=False,
            caps=caps, models={}, efforts={}))
    finally:
        st.release_lock()
    return seen, st


def test_finalize_records_its_outcome_before_removing_trees(
        leerie, monkeypatch, tmp_path):
    seen, st = _finalize_seeing_disk_at_cleanup(
        leerie, monkeypatch, tmp_path, rev_count="3", base=None)
    assert seen, "cleanup.sh was never run"
    # The values the run ends with were already on disk when removal began.
    assert st.data["finished_at"]
    assert seen["state"].get("finished_at") == st.data["finished_at"]
    assert seen["state"].get("outcome") == st.data["outcome"]
    assert seen["run_json"].get("finished_at") == st.data["finished_at"]


def test_the_empty_branch_exit_records_no_work_before_removing_trees(
        leerie, monkeypatch, tmp_path):
    seen, st = _finalize_seeing_disk_at_cleanup(
        leerie, monkeypatch, tmp_path, rev_count="0", base="abc123")
    assert seen, "cleanup.sh was never run"
    assert st.data["current_phase"].startswith(leerie._NOTHING_TO_PUSH_PHASE)
    assert seen["state"].get("finished_at") == st.data["finished_at"]
    assert seen["state"].get("outcome") == st.data["outcome"]
    assert seen["state"].get("current_phase") == st.data["current_phase"]


@pytest.mark.parametrize("script", ["timeout", "said"])
def test_a_tree_cleanup_leaves_is_recorded_with_why(
        leerie, monkeypatch, tmp_path, script):
    st = _finalizable_state(leerie, tmp_path)
    wts = leerie._run_worktrees(st.run_dir)
    kept, gone = wts / "r1-feat-001", wts / "r1-feat-002"

    async def _fake_run_script(name, *args, **_kw):
        kept.mkdir(parents=True)
        (wts / ".stores").mkdir()          # `_release_run_dir`'s, not a tree
        if script == "timeout":
            raise subprocess.TimeoutExpired(["bash", name, *args], 600)
        return subprocess.CompletedProcess(
            ["bash", name, *args], 0, "",
            f"cleanup: could not remove /elsewhere/{gone.name}\n"
            f"cleanup: could not remove /resolved/{wts.name}/{kept.name}\n")

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    try:
        asyncio.run(leerie._cleanup_run_worktrees(st))
    finally:
        st.release_lock()
    reason = ("cleanup.sh timed out after 600 s" if script == "timeout"
              else f"cleanup: could not remove /resolved/{wts.name}/"
                   f"{kept.name}")
    expected = [{"path": str(kept), "reason": reason}]
    assert st.data["worktrees_left"] == expected
    on_disk = json.loads((st.run_dir / "state.json").read_text())
    assert on_disk["worktrees_left"] == expected


def test_a_clean_removal_records_nothing_left(leerie, monkeypatch, tmp_path):
    st = _finalizable_state(leerie, tmp_path)
    st.data["worktrees_left"] = [{"path": "/stale", "reason": "earlier"}]

    async def _fake_run_script(name, *args, **_kw):
        return subprocess.CompletedProcess(["bash", name, *args], 0, "", "")

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    try:
        asyncio.run(leerie._cleanup_run_worktrees(st))
    finally:
        st.release_lock()
    assert st.data["worktrees_left"] == []


def test_a_recent_run_recording_left_trees_is_reaped(leerie, tmp_path,
                                                     monkeypatch):
    repo = _repo(tmp_path)
    runs = tmp_path / "state" / "runs"
    runs.mkdir(parents=True)
    monkeypatch.chdir(repo)
    def recorded(rid: str, phase: str) -> Path:
        d = _run(leerie, runs, repo, rid, old=False)
        tree = leerie._run_worktrees(d) / f"{rid}-feat-001"
        (d / "state.json").write_text(json.dumps(
            {"finished_at": "2026-12-08T00:00:00+00:00",
             "current_phase": phase,
             "worktrees_left": [{"path": str(tree),
                                 "reason": "cleanup.sh timed out after 600 s"}]}))
        return tree

    finalized = recorded("left1", "phase 6: finalize")
    no_work = recorded("left2", "done: no work required")
    # Resumed past its completion guard and died mid-phase: the trees it
    # rebuilt are not the ones its finalize recorded.
    moved_on = recorded("left3", "phase 5: execute")
    recent = _run(leerie, runs, repo, "recent1", old=False)
    rep = leerie._reap_idle_worktrees(runs, "self")
    assert rep["reaped"] == ["left1", "left2"]
    assert rep["skipped_recent"] == ["left3", "recent1"]
    assert not finalized.exists() and not no_work.exists()
    assert moved_on.is_dir()
    assert (leerie._run_worktrees(recent) / "recent1-feat-001").is_dir()


N_TREES = 4


def test_cleanup_removes_trees_at_once(tmp_path):
    """Each tree's removal (`leerie_rm_owned`'s `rm`) waits (up to 3 s,
    then goes on) until all N have started. Removed one after another, none
    ever sees another running; removed at once, every one does. No tree's
    registration is removed by `git worktree remove` there: the scoped prune
    under the repository-wide lock drops them (#1334)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    real_git = shutil.which("git")
    real_rm = shutil.which("rm")
    sleep = shutil.which("sleep")
    subprocess.run([real_git, "init", "-q", "-b", "main"], cwd=repo,
                   check=True)
    run_id = "r871"
    run_dir = repo / ".leerie" / "runs" / run_id
    wts = run_dir / "worktrees.app"
    trees = [wts / f"t{i}" for i in range(N_TREES)]
    for t in trees:
        (t / "node_modules" / "m").mkdir(parents=True)
        (t / "node_modules" / "m" / "f.js").write_text("x")
    (run_dir / "state.json").write_text('{"task": "t"}')
    log = tmp_path / "removals.log"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "rm").write_text(f"""#!/usr/bin/env bash
case "${{*: -1}}" in
  */"{wts.name}"/t[0-9]*)
    echo "start $$" >> "{log}"
    SECONDS=0
    while [ "$SECONDS" -lt 3 ]; do
      n=0
      while read -r w _; do [ "$w" = start ] && n=$((n + 1)); done < "{log}"
      [ "$n" -ge {N_TREES} ] && break
      "{sleep}" 0.05
    done
    echo "end $$" >> "{log}" ;;
esac
exec "{real_rm}" "$@"
""")
    (fake_bin / "rm").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "LEERIE_STATE_DIR"}
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    env["LEERIE_REPO_ALIAS"] = "app"
    env["CLEANUP_SH_TEST_WORKTREE_REMOVE_TIMEOUT"] = "30"
    r = subprocess.run([str(CLEANUP_SH), "--run-id", run_id], cwd=repo,
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    running = most = 0
    for line in log.read_text().splitlines():
        running += 1 if line.startswith("start ") else -1
        most = max(most, running)
    assert most == N_TREES
    assert [t for t in trees if t.exists()] == []


def test_owner_aware_removal_chmods_only_a_directory_missing_a_bit(tmp_path):
    """`leerie_rm_owned` restores the owner's bits top-down, but only where
    one is missing: a tree with an install has tens of thousands of
    directories, and a `chmod` process for each cost minutes."""
    tree = tmp_path / "tree"
    for i in range(40):
        (tree / "node_modules" / f"m{i}").mkdir(parents=True)
    locked = tree / "node_modules" / "m0" / "ro"
    (locked / "inner").mkdir(parents=True)
    (locked / "inner" / "f").write_text("x")
    locked.chmod(0o500)
    calls = tmp_path / "chmod.calls"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "chmod").write_text(
        f'#!/usr/bin/env bash\necho "$2" >> "{calls}"\n'
        f'exec "{shutil.which("chmod")}" "$@"\n')
    (fake_bin / "chmod").chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    lib = REPO_ROOT / "scripts" / "worktree-lib.sh"
    r = subprocess.run(
        ["bash", "-c", f'. "{lib}"; leerie_rm_owned "$1"', "_", str(tree)],
        env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert not tree.exists()
    assert calls.read_text().split() == [str(locked)]
