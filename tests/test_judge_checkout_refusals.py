"""A worker that does not commit reads only a checkout of the committed
tree, and when that checkout cannot be made it reads nothing (DESIGN §8
*Every post-execution verdict is of the committed tree*, *A worker that
does not commit never runs in a tree leerie measures*; §6 *A repository per
committing tree (I6)*; #1200).

`_judge_checkout` raises WorkerError — the worker's crash path — on every
way no checkout is made: no commit to check out, the commit not brought
into the run repository, or `git worktree add` failing. The body (the
worker) never runs, and nothing of the attempt is left on disk or in the
run repository's worktree list. Real git, the run's own repository,
`setup-run.sh`'s staging; only the failing step is stood in for."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from tests.conftest import run_git_at
from tests.test_run_repo import _setup_run, env  # noqa: F401

NAME = "judge-x"


def _no_head(leerie, monkeypatch):
    async def none(worktree):
        return ""
    monkeypatch.setattr(leerie, "_branch_head_sha", none)


def _add_fails(leerie, monkeypatch):
    real = leerie._worktree_add_detached_async

    async def add(st, wt, sha, **kw):
        # The add went as far as git goes, then reports failure: what it
        # made must still go.
        await real(st, wt, sha, **kw)
        return subprocess.CompletedProcess(["git"], 128, "",
                                           "fatal: add refused")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)


def _bring_raises(exc):
    def arrange(leerie, monkeypatch):
        def bring(tree, sha):
            raise exc(leerie) if callable(exc) else exc
        monkeypatch.setattr(leerie, "_bring_commit", bring)
    return arrange


CASES = {
    "no-head": (_no_head, "no checkout of the committed tree"),
    "add-fails": (_add_fails, "no checkout of the committed tree"),
    "bring-run-repo-error": (_bring_raises(
        lambda lr: lr.RunRepoError("fetch into the run repository failed")),
        "fetch into the run repository failed"),
    "bring-os-error": (_bring_raises(OSError("disk gone")), "disk gone"),
    "bring-timeout": (_bring_raises(
        subprocess.TimeoutExpired(["git", "fetch"], 300)), "timed out"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_no_checkout_is_a_worker_error_and_leaves_nothing(
        leerie, env, monkeypatch, case):
    _repo, _state, st = env
    staging = _setup_run(leerie, st)
    arrange, cause = CASES[case]
    arrange(leerie, monkeypatch)
    monkeypatch.setattr(leerie, "_CALL_IDS", iter([7]))
    wt = leerie._helper_worktree_path(st, f"{NAME}-7")
    entered: list[str] = []

    async def judge() -> None:
        async with leerie._judge_checkout(st, staging, NAME) as cwd:
            entered.append(str(cwd))

    with pytest.raises(leerie.WorkerError) as e:
        asyncio.run(judge())
    msg = str(e.value)
    assert msg.startswith(f"{NAME}: "), msg
    assert cause in msg, msg
    assert entered == []
    assert not wt.exists()
    listed = run_git_at(leerie._run_repo_path(st.run_dir), "worktree",
                        "list", "--porcelain")
    assert f"{NAME}-7" not in listed, listed


def test_the_same_call_with_nothing_failing_makes_the_checkout(leerie,
                                                               env,
                                                               monkeypatch):
    """The control the refusals are read against: the harness makes a
    checkout of the committed tree, entered once, removed afterwards."""
    _repo, _state, st = env
    staging = _setup_run(leerie, st)
    monkeypatch.setattr(leerie, "_CALL_IDS", iter([7]))
    wt = leerie._helper_worktree_path(st, f"{NAME}-7")
    seen: list[str] = []

    async def judge() -> None:
        async with leerie._judge_checkout(st, staging, NAME) as cwd:
            seen.append((cwd / "app.py").read_text())

    asyncio.run(judge())
    assert seen == ["x = 1\n"]
    assert not wt.exists()
