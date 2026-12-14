"""A tree is removed by its directory first, then its registration (DESIGN
§6; #1200).

`git worktree remove` reads the tree it removes: one whose `.git` is gone
(a view move that stopped after removing it, a worker that deleted it) is
refused, and the directory deleted after it left the registration that
stops the next `git worktree add` at that path ("a missing but already
registered worktree"). Every single-tree remover of a run repository goes
through `_remove_worktree`; each row below is one of them, run on a real
registered tree of the run's own repository whose `.git` was removed."""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from tests.test_run_repo import _setup_run, env  # noqa: F401  (fixture)


def _registered(leerie, st, wt) -> bool:
    listed = subprocess.run(
        ["git", "--git-dir", str(leerie._run_repo(st)), "worktree", "list",
         "--porcelain"], capture_output=True, text=True, check=True).stdout
    return f"worktree {os.path.realpath(wt)}" in listed.splitlines()


def _head(staging: Path) -> str:
    return subprocess.run(["git", "-C", str(staging), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _kept(leerie, st, wt):
    asyncio.run(leerie._kept_teardown(leerie._run_repo(st), wt))


def _peer(leerie, st, wt):
    leerie._remove_peer_view(st.run_dir, leerie._repo_alias(), wt)


def _writer(leerie, st, wt):
    asyncio.run(leerie._remove_acceptance_checkout(st, wt))


def _planning(leerie, st, wt):
    # A no-work run's exit reaps its planning (judgment) worktree.
    st.data["planning_worktree"] = str(wt)
    leerie._finish_no_work_run(st, {"d": "already there"})


@pytest.mark.parametrize("remove", [_kept, _peer, _writer, _planning],
                         ids=["kept_teardown", "peer_view",
                              "writer_checkout", "no_work_planning_tree"])
def test_a_tree_with_no_git_is_removed_and_made_again(leerie, env, remove):
    _repo, _state, st = env
    head = _head(_setup_run(leerie, st))
    wt = leerie._helper_worktree_path(st, "removal")
    assert leerie._worktree_add_detached(st, wt, head).returncode == 0
    os.unlink(wt / ".git")
    assert _registered(leerie, st, wt)
    remove(leerie, st, wt)
    assert not os.path.lexists(wt)
    assert not _registered(leerie, st, wt)
    again = leerie._worktree_add_detached(st, wt, head)
    assert again.returncode == 0, again.stderr
    assert (wt / ".git").is_file()


@pytest.mark.parametrize("scope", ["judge_checkout", "acceptance_tree"])
def test_a_scoped_tree_whose_git_was_removed_leaves_no_registration(
        leerie, env, scope):
    _repo, _state, st = env
    staging = _setup_run(leerie, st)
    head = _head(staging)
    seen: list[Path] = []

    async def body():
        cm = (leerie._judge_checkout(st, staging, "removal")
              if scope == "judge_checkout"
              else leerie._acceptance_tree(st, dict(leerie.DEFAULT_CAPS),
                                           head, "removal", "t",
                                           install=False))
        async with cm as wt:
            seen.append(Path(wt))
            assert _registered(leerie, st, wt)
            os.unlink(Path(wt) / ".git")       # the worker removed it
    asyncio.run(body())
    assert seen
    assert not os.path.lexists(seen[0])
    assert not _registered(leerie, st, seen[0])
