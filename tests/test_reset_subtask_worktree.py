"""Tests for `_reset_subtask_worktree` — the inter-retry cleanup helper that
removes a subtask's leftover worktree directory and branch so the next
attempt's `new-worktree.sh` reaches its "fresh subtask" path.

Without this reset, a corrective retry after a "complete with no commits"
failure hits `fatal: a branch ... already exists`, the WorkerError escapes
_settle_subtask, and _gather_or_cancel takes down the whole wave.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from tests.conftest import run_git_cwd_kw as _git


def _git_noraise(*args, cwd):
    """Like `_git`, but never raises -- for calls whose non-zero exit is
    the thing under test (a stale worktree/branch collision)."""
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False,
    )


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "-b", "main", cwd=path)
    _git("config", "user.email", "test@leerie.local", cwd=path)
    _git("config", "user.name", "leerie test", cwd=path)
    _git("config", "commit.gpgsign", "false", cwd=path)
    (path / "file.txt").write_text("initial\n")
    _git("add", "file.txt", cwd=path)
    _git("commit", "-q", "-m", "initial", cwd=path)
    return path


def _run_repo(leerie, repo: Path, leerie_dir: Path) -> Path:
    """The run's own repository (DESIGN §6 *The run's own repository*): a
    bare repository at `<run-dir>/repo.<alias>` holding the run's branches,
    where every worktree of the run is registered."""
    run_repo = leerie._run_repo_path(leerie_dir)
    run_repo.parent.mkdir(parents=True, exist_ok=True)
    _git("clone", "-q", "--bare", str(repo), str(run_repo), cwd=repo)
    return run_repo


def test_noop_when_neither_worktree_nor_branch_exists(leerie, tmp_path, monkeypatch):
    """Idempotent: when the worktree and branch are already absent the helper
    returns cleanly. This is the steady-state on a fresh subtask."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    run_repo = _run_repo(leerie, repo, leerie_dir)
    (leerie._run_worktrees(leerie_dir)).mkdir(parents=True)

    # Should not raise.
    asyncio.run(leerie._reset_subtask_worktree("sid-x", leerie_dir, "run-id"))

    # No worktree dir was created; no branch was created.
    assert not (leerie._run_worktrees(leerie_dir) / "run-id-sid-x").exists()
    branches = _git("branch", "--list", "leerie/subtasks/run-id/sid-x", cwd=run_repo)
    assert branches.stdout.strip() == ""


def test_removes_existing_worktree_and_branch(leerie, tmp_path, monkeypatch):
    """After `new-worktree.sh`-equivalent setup, the helper drops both the
    worktree registration and the branch ref."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    run_repo = _run_repo(leerie, repo, leerie_dir)
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.parent.mkdir(parents=True)

    # Set up the run branch (parent of the subtask branch) and the subtask
    # worktree the way scripts/new-worktree.sh would.
    _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)
    r = _git("worktree", "add", str(wt_dir), "-b",
             "leerie/subtasks/run-id/sid-x", "leerie/runs/run-id", cwd=run_repo)
    assert r.returncode == 0, r.stderr
    assert wt_dir.exists()
    show = _git("show-ref", "--verify", "--quiet",
                "refs/heads/leerie/subtasks/run-id/sid-x", cwd=run_repo)
    assert show.returncode == 0

    asyncio.run(leerie._reset_subtask_worktree("sid-x", leerie_dir, "run-id"))

    assert not wt_dir.exists()
    show = _git_noraise("show-ref", "--verify", "--quiet",
                "refs/heads/leerie/subtasks/run-id/sid-x", cwd=run_repo)
    assert show.returncode != 0


def test_reset_falls_back_to_rmtree_when_git_leaves_dir_behind(
        leerie, tmp_path, monkeypatch):
    """`git worktree remove` fails (unregistered dir) but the directory
    still exists — the helper must fall back to a direct `shutil.rmtree`
    rather than leaving it behind, which would otherwise make the next
    `new-worktree.sh` attempt collide with a stray directory."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    run_repo = _run_repo(leerie, repo, leerie_dir)
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.mkdir(parents=True)
    (wt_dir / "leftover.txt").write_text("stray\n")
    r = _git_noraise("worktree", "remove", "--force", str(wt_dir), cwd=run_repo)
    assert r.returncode != 0
    assert wt_dir.exists()

    asyncio.run(leerie._reset_subtask_worktree("sid-x", leerie_dir, "run-id"))

    assert not wt_dir.exists(), (
        "an unregistered worktree directory must still be removed via the "
        "shutil.rmtree fallback")


def test_reset_bounds_the_worktree_removal(
        leerie, monkeypatch):
    """`_reset_subtask_worktree`'s `git worktree remove` call previously
    had no timeout, so a hung removal could block a wave forever — same
    hang class 505007d fixed for cleanup.sh/_run_script. The removal is now
    `_remove_worktree`'s, under the repository-wide worktree lock (#1334):
    its registry command carries an explicit bounded timeout."""
    captured = {}

    def fake_registry_git(at, *args, timeout=None):
        if args[:1] == ("remove",):
            captured["timeout"] = timeout
        return subprocess.CompletedProcess(["git", *at, *args], 0, "", "")
    monkeypatch.setattr(leerie, "_worktree_registry_git", fake_registry_git)

    async def fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)

    asyncio.run(leerie._reset_subtask_worktree(
        "sid-x", Path("/tmp/leerie-dir"), "run-id"))

    assert captured.get("timeout") == leerie._WORKTREE_REMOVE_TIMEOUT_SEC
    assert captured["timeout"] > 0


def test_reset_survives_a_worktree_remove_timeout(leerie, monkeypatch):
    """Execution-level pin: if `git worktree remove` times out,
    `_reset_subtask_worktree` must still complete instead of letting
    `subprocess.TimeoutExpired` propagate uncaught — the directory is
    already gone, and the registration is left to the next prune."""
    def fake_registry_git(at, *args, timeout=None):
        if args[:1] == ("remove",):
            raise subprocess.TimeoutExpired(["git", *args], timeout or 240)
        return subprocess.CompletedProcess(["git", *at, *args], 0, "", "")
    monkeypatch.setattr(leerie, "_worktree_registry_git", fake_registry_git)

    async def fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)

    # Should not raise.
    asyncio.run(leerie._reset_subtask_worktree(
        "sid-x", Path("/tmp/leerie-dir"), "run-id"))


def test_resets_so_worktree_add_b_succeeds_on_retry(leerie, tmp_path, monkeypatch):
    """The end-to-end shape this helper exists to enable: after reset, a
    fresh `git worktree add -b <branch>` succeeds where it would otherwise
    fail with `fatal: a branch ... already exists`. Mirrors the live
    container repro that motivated Fix B."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    run_repo = _run_repo(leerie, repo, leerie_dir)
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.parent.mkdir(parents=True)
    _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)

    # Attempt #1: succeeds.
    r1 = _git("worktree", "add", str(wt_dir), "-b",
              "leerie/subtasks/run-id/sid-x", "leerie/runs/run-id", cwd=run_repo)
    assert r1.returncode == 0

    # Attempt #2 without reset: fails because branch already exists.
    r2 = _git_noraise("worktree", "add", str(wt_dir) + "-again", "-b",
              "leerie/subtasks/run-id/sid-x", "leerie/runs/run-id", cwd=run_repo)
    assert r2.returncode != 0
    assert "already exists" in r2.stderr

    # Reset → attempt #3 succeeds (a fresh "new-worktree.sh" pass).
    asyncio.run(leerie._reset_subtask_worktree("sid-x", leerie_dir, "run-id"))
    r3 = _git("worktree", "add", str(wt_dir), "-b",
              "leerie/subtasks/run-id/sid-x", "leerie/runs/run-id", cwd=run_repo)
    assert r3.returncode == 0, r3.stderr
