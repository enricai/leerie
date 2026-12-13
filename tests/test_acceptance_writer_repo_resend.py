"""A held-out set naming another repository is sent back through the
writer's checked loop (`RESULT_REPO_MISMATCH`, `_resend_repo_mismatches`),
as `ci_checks`, `set_auditor` and `surrogate_fixer` are (IMPLEMENTATION §0.5
*Stage 3*, **Held-out sets**).

The defect: `_write_acceptance_set` discarded such a set on the first
answer, with a `reason`, so one slip of the writer's `repo` field cost a
whole held-out set the writer was never asked to correct.

Drives the real `_write_acceptance_set` with its tree builds and the set's
collection stubbed: what reaches the collection is the subject.
"""
from __future__ import annotations

import asyncio
import types

import pytest


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    run = tmp_path / "run"
    run.mkdir()
    st = types.SimpleNamespace(run_dir=run, data={"task": "t"},
                               save=lambda: None, workers=0)

    def bump(caps):
        st.workers += 1
    st.bump_workers = bump
    calls: list[dict] = []
    collected: list[dict] = []

    async def built(caps, what, build):
        return "", 0

    async def no_db(*a, **k):
        return False

    async def _no_removal(*a, **k) -> None:
        return None

    async def collect(k, st_, caps, wt, base, res, *a, measured=None):
        collected.append(res)
        return {"valid": True}
    for name, fn in (("_tree_build_with_backoff", built),
                     ("_test_db_present", no_db),
                     ("_untracked_listing", lambda *a, **k: []),
                     ("_collect_acceptance_set", collect),
                     ("_remove_acceptance_checkout", _no_removal)):
        monkeypatch.setattr(leerie, name, fn)

    def answers(*repos):
        async def writer(**kw):
            calls.append(kw)
            return {"repo": repos[min(len(calls), len(repos)) - 1],
                    "files": [{"path": "acc/test_x.py", "kind": "defect",
                               "cases": ["x"], "failure_mode": "assertion"}]}
        monkeypatch.setattr(leerie, "claude_p", writer)
    return types.SimpleNamespace(st=st, calls=calls, collected=collected,
                                 answers=answers)


def _write(leerie, w):
    caps = {**leerie.DEFAULT_CAPS, "acceptance_rewrite_rounds": 0}
    with leerie._bound_repo("alpha"):
        return asyncio.run(leerie._write_acceptance_set(
            1, "t", w.st, caps, {}, {}, "h" * 40))


def test_a_set_naming_another_repository_is_asked_again(leerie, world):
    world.answers("beta", "alpha")
    out = _write(leerie, world)
    assert out["repo"] == "alpha" and out["valid"] is True
    assert "reason" not in out
    assert len(world.calls) == 2 and world.st.workers == 2
    assert "RESULT_REPO_MISMATCH" in world.calls[1]["user_prompt"]
    assert "'beta'" in world.calls[1]["user_prompt"]
    assert world.calls[1]["sid"] != world.calls[0]["sid"]
    assert [r["repo"] for r in world.collected] == ["alpha"]


def test_a_writer_that_keeps_naming_another_is_discarded(leerie, world):
    world.answers("beta")
    out = _write(leerie, world)
    rounds = leerie.DEFAULT_CAPS["judgment_check_rounds"]
    assert len(world.calls) == rounds
    assert out["valid"] is False and out["repo"] == "alpha"
    assert out["reason"].startswith(
        "set names repo 'beta', not the repository it was written in "
        "('alpha')")
    assert world.collected == []


def test_one_repository_takes_the_first_answer(leerie, world, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    world.answers("app")
    caps = {**leerie.DEFAULT_CAPS, "acceptance_rewrite_rounds": 0}
    out = asyncio.run(leerie._write_acceptance_set(
        1, "t", world.st, caps, {}, {}, "h" * 40))
    assert out["valid"] is True and "repo" not in out
    assert len(world.calls) == 1
    assert [r["repo"] for r in world.collected] == ["app"]
    assert "repo_mismatches" not in world.collected[0]
