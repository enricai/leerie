"""Tests for `_prune_subtask_worktree` (N31) — the post-integration cleanup
helper that removes a subtask's worktree directory (including node_modules
etc.) once its branch has been merged into staging, WITHOUT deleting the
branch itself. Distinct from `_reset_subtask_worktree`, which removes both
the worktree AND the branch to enable a corrective retry.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from tests.conftest import run_git_cwd_kw as _git


def _git_noraise(*args, cwd):
    """Like `_git`, but never raises -- for calls whose non-zero exit is
    the thing under test (e.g. an unregistered `worktree remove`)."""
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


def test_noop_when_worktree_absent(leerie, tmp_path, monkeypatch):
    """Idempotent: no worktree to prune is not an error."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    (leerie._run_worktrees(leerie_dir)).mkdir(parents=True)

    asyncio.run(leerie._prune_subtask_worktree("sid-x", leerie_dir))

    assert not (leerie._run_worktrees(leerie_dir) / "run-id-sid-x").exists()


def test_removes_worktree_dir_but_keeps_branch(leerie, tmp_path, monkeypatch):
    """The core contract: worktree directory (and node_modules-style content
    within it) is gone, but the branch ref survives for finalize/PR use."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.parent.mkdir(parents=True)
    run_repo = _run_repo(leerie, repo, leerie_dir)

    _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)
    r = _git("worktree", "add", str(wt_dir), "-b",
             "leerie/subtasks/run-id/sid-x", "leerie/runs/run-id",
             cwd=run_repo)
    assert r.returncode == 0, r.stderr
    # Simulate a bulky dependency directory left in the worktree.
    (wt_dir / "node_modules").mkdir()
    (wt_dir / "node_modules" / "dep.js").write_text("module.exports = {};\n")
    assert wt_dir.exists()

    asyncio.run(leerie._prune_subtask_worktree("sid-x", leerie_dir))

    assert not wt_dir.exists()
    show = _git("show-ref", "--verify", "--quiet",
                "refs/heads/leerie/subtasks/run-id/sid-x", cwd=run_repo)
    assert show.returncode == 0, "branch must survive pruning"
    assert _git("worktree", "list", "--porcelain", cwd=repo).stdout.count(
        "worktree ") == 1, "nothing of the run is in the user's repository"


def test_prune_does_not_touch_other_sids_worktree(leerie, tmp_path, monkeypatch):
    """Scoped to exactly one sid — a sibling wave member's worktree is
    untouched."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    leerie._run_worktrees(leerie_dir).mkdir(parents=True)
    run_repo = _run_repo(leerie, repo, leerie_dir)
    _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)

    wt_a = leerie._run_worktrees(leerie_dir) / "run-id-sid-a"
    wt_b = leerie._run_worktrees(leerie_dir) / "run-id-sid-b"
    for sid, wt in (("sid-a", wt_a), ("sid-b", wt_b)):
        r = _git("worktree", "add", str(wt), "-b",
                 f"leerie/subtasks/run-id/{sid}", "leerie/runs/run-id",
                 cwd=run_repo)
        assert r.returncode == 0, r.stderr

    asyncio.run(leerie._prune_subtask_worktree("sid-a", leerie_dir))

    assert not wt_a.exists()
    assert wt_b.exists()


def test_prune_falls_back_to_rmtree_when_git_leaves_dir_behind(
        leerie, tmp_path, monkeypatch):
    """`git worktree remove` fails (unregistered dir) but the directory
    still exists — the helper must fall back to a direct `shutil.rmtree`
    rather than leaving it behind. Mirrors the same fallback in
    `_cleanup_on_abnormal_exit`."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.mkdir(parents=True)
    (wt_dir / "leftover.txt").write_text("stray\n")
    # Never registered with git, so `git worktree remove --force` returns
    # nonzero and the directory survives that call.
    r = _git_noraise("worktree", "remove", "--force", str(wt_dir), cwd=repo)
    assert r.returncode != 0
    assert wt_dir.exists()

    asyncio.run(leerie._prune_subtask_worktree("sid-x", leerie_dir))

    assert not wt_dir.exists(), (
        "an unregistered worktree directory must still be removed via the "
        "shutil.rmtree fallback")


def test_prune_passes_a_bounded_timeout_to_run_proc(leerie, monkeypatch):
    """`_prune_subtask_worktree` must pass an explicit, non-None timeout to
    `_run_proc` for its `git worktree remove` call -- this call site fires
    unconditionally after every wave's integrate_wave, so an unbounded
    `_run_proc` (default: no timeout) can hang the orchestrator forever."""
    captured = {}

    async def fake_run_proc(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)

    async def fake_rmtree_fallback(*args, **kwargs):
        return None
    monkeypatch.setattr(leerie, "_rmtree_fallback_and_prune", fake_rmtree_fallback)

    asyncio.run(leerie._prune_subtask_worktree("sid-x", Path("/tmp/does-not-matter")))

    assert captured.get("timeout") is not None, (
        "_prune_subtask_worktree must pass an explicit, non-None timeout "
        "to _run_proc for the git worktree remove call"
    )
    assert captured["timeout"] > 0


def test_prune_survives_run_proc_timeout(leerie, tmp_path, monkeypatch):
    """If `_run_proc` raises `subprocess.TimeoutExpired` for the `git
    worktree remove` call, `_prune_subtask_worktree` must catch it and fall
    through to the existing rmtree fallback rather than letting the
    exception propagate and take down the wave."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    wt_dir = leerie._run_worktrees(leerie_dir) / "run-id-sid-x"
    wt_dir.mkdir(parents=True)
    (wt_dir / "leftover.txt").write_text("stray\n")

    async def fake_run_proc(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout") or 0)
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)

    asyncio.run(leerie._prune_subtask_worktree("sid-x", leerie_dir))

    assert not wt_dir.exists(), (
        "a TimeoutExpired from the git worktree remove call must not "
        "propagate -- it must be caught and fall through to the "
        "shutil.rmtree fallback"
    )


def test_prune_then_reset_of_sibling_still_works(leerie, tmp_path, monkeypatch):
    """After a prune, a blocked/failed sibling sid's own worktree can still
    be reset via `_reset_subtask_worktree` independently — proves the two
    helpers don't interfere via shared state (e.g. `git worktree prune`
    calls)."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    leerie._run_worktrees(leerie_dir).mkdir(parents=True)
    run_repo = _run_repo(leerie, repo, leerie_dir)
    _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)

    wt_ok = leerie._run_worktrees(leerie_dir) / "run-id-sid-ok"
    wt_blocked = leerie._run_worktrees(leerie_dir) / "run-id-sid-blocked"
    for sid, wt in (("sid-ok", wt_ok), ("sid-blocked", wt_blocked)):
        r = _git("worktree", "add", str(wt), "-b",
                 f"leerie/subtasks/run-id/{sid}", "leerie/runs/run-id",
                 cwd=run_repo)
        assert r.returncode == 0, r.stderr

    asyncio.run(leerie._prune_subtask_worktree("sid-ok", leerie_dir))
    assert not wt_ok.exists()
    assert wt_blocked.exists()

    asyncio.run(leerie._reset_subtask_worktree("sid-blocked", leerie_dir, "run-id"))
    assert not wt_blocked.exists()
    show = _git_noraise("show-ref", "--verify", "--quiet",
                "refs/heads/leerie/subtasks/run-id/sid-blocked", cwd=run_repo)
    assert show.returncode != 0


def _subtask_with_view(leerie, repo: Path, sid: str):
    """A subtask's tree in the run repository, its committed view beside it
    (a detached checkout, as `_committed_view` makes one) with a bulky
    install, and the view's own stores."""
    leerie_dir = repo / ".leerie" / "runs" / "run-id"
    run_repo = leerie._run_repo_path(leerie_dir)
    if not run_repo.exists():
        (leerie._run_worktrees(leerie_dir)).mkdir(parents=True)
        _run_repo(leerie, repo, leerie_dir)
        _git("branch", "leerie/runs/run-id", "main", cwd=run_repo)
    wt = leerie._subtask_worktree_path(leerie_dir, sid)
    r = _git("worktree", "add", str(wt), "-b",
             f"leerie/subtasks/run-id/{sid}", "leerie/runs/run-id",
             cwd=run_repo)
    assert r.returncode == 0, r.stderr
    # The tree of the run's measurement pool a view of the subtask was
    # measured in (DESIGN §8 *A view is held only by the measurement that
    # asks for it*), given back at the subtask's commit with its install.
    view = leerie._run_worktrees(leerie_dir) / leerie._worktree_dirname(
        "run-id", f"measure-{sid}")
    r = _git("worktree", "add", "--detach", str(view),
             f"leerie/subtasks/run-id/{sid}", cwd=run_repo)
    assert r.returncode == 0, r.stderr
    (view / "node_modules").mkdir()
    (view / "node_modules" / "dep.js").write_text("module.exports = {};\n")
    stores = leerie._run_worktrees(leerie_dir) / ".stores" / leerie.TREE_STORES_DIRNAME / view.name
    stores.mkdir(parents=True)
    (stores / "uv").mkdir()
    return leerie_dir, run_repo, wt, view, stores


def test_prune_keeps_the_pool_tree_its_view_was_measured_in(
        leerie, tmp_path, monkeypatch):
    """DESIGN §8 *A view is held only by the measurement that asks for it*
    (#1127): a view is no tree of the subtask's, so pruning the subtask's
    tree leaves the pool's tree at its commit — its checkout, its install
    and its stores — for the next measurement of that commit."""
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir, run_repo, wt, view, stores = _subtask_with_view(
        leerie, repo, "sid-x")

    asyncio.run(leerie._prune_subtask_worktree("sid-x", leerie_dir))

    assert not wt.exists()
    assert (view / "node_modules" / "dep.js").is_file()
    assert (stores / "uv").is_dir()
    assert str(view) in _git("worktree", "list", "--porcelain",
                             cwd=run_repo).stdout


def test_reset_keeps_the_pool_tree_its_view_was_measured_in(
        leerie, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    leerie_dir, run_repo, wt, view, stores = _subtask_with_view(
        leerie, repo, "sid-x")

    asyncio.run(leerie._reset_subtask_worktree("sid-x", leerie_dir,
                                               "run-id"))

    assert not wt.exists()
    assert (view / "node_modules" / "dep.js").is_file()
    assert (stores / "uv").is_dir()
    assert str(view) in _git("worktree", "list", "--porcelain",
                             cwd=run_repo).stdout
