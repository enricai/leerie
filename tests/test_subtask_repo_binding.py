"""Each per-subtask helper acts in its subtask's own repository.

DESIGN §6 *The workspace*, *One repo per subtask*; IMPLEMENTATION §0.5
*Stage 2: the bound repository*.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

ALIASES = ("svc-a", "svc-b")


def _run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    run_dir = tmp_path / "runs" / "20261203-abcdef-two"
    (run_dir / "subtasks").mkdir(parents=True)
    for alias in ALIASES:
        (run_dir / "subtasks" / f"feat-{alias}.json").write_text(
            json.dumps({"id": f"feat-{alias}", "repo": alias}))
    return run_dir


def test_a_subtask_tree_is_in_its_own_repositorys_worktrees(
        leerie, tmp_path, monkeypatch):
    run_dir = _run_dir(tmp_path, monkeypatch)
    for alias in ALIASES:
        sid = f"feat-{alias}"
        assert leerie._sid_repo(run_dir, sid) == alias
        assert leerie._subtask_worktree_path(run_dir, sid).parent == \
            leerie._run_worktrees(run_dir, alias)
        # The sid's own repository, whatever the caller has bound.
        with leerie._bound_repo("svc-a"):
            assert leerie._subtask_worktree_path(run_dir, sid).parent.name \
                == f"worktrees.{alias}"


def test_concurrent_resets_each_act_on_their_own_run_repository(
        leerie, tmp_path, monkeypatch):
    run_dir = _run_dir(tmp_path, monkeypatch)
    seen: dict[str, set[str]] = {a: set() for a in ALIASES}

    async def fake_run_proc(argv, **_kw):
        mine = leerie._repo_alias()
        await asyncio.sleep(0.01)
        assert leerie._repo_alias() == mine
        seen[mine].add(argv[argv.index("--git-dir") + 1])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)
    monkeypatch.setattr(leerie, "_prune_leerie_worktrees", lambda *_a: None)
    monkeypatch.setattr(leerie, "_drop_view", lambda *_a: None)

    async def both():
        await asyncio.gather(*(
            leerie._reset_subtask_worktree(f"feat-{a}", run_dir, run_dir.name)
            for a in ALIASES))

    asyncio.run(both())
    assert seen == {a: {str(leerie._run_repo_path(run_dir, a))}
                    for a in ALIASES}


def test_a_view_is_dropped_from_its_trees_repository(
        leerie, tmp_path, monkeypatch):
    run_dir = _run_dir(tmp_path, monkeypatch)
    tree = leerie._subtask_worktree_path(run_dir, "feat-svc-b")
    view = tree.parent / leerie._worktree_dirname(
        run_dir.name, f"view-{tree.name}")
    store = (leerie._stores_home(run_dir, "svc-b")
             / leerie.TREE_STORES_DIRNAME / view.name)
    view.mkdir(parents=True)
    store.mkdir(parents=True)
    # Unbound: the alias comes from the tree's own path.
    leerie._drop_view(run_dir, tree)
    assert not view.exists() and not store.exists()
