"""DESIGN §12 isolation and adherence checks: the fires/quiet cases no other
test executes.

The rest of those subsections is covered by tests in the files that own each
mechanism, marked `covers("check:...")` there (`tests/coverage_marks.py`
collects them).
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_repo_first


@pytest.mark.covers("check:l4-the-sentinel-always-reports-halts-only-on-request")
def test_stop_on_repo_change_stays_quiet_on_an_untouched_checkout(
        leerie, tmp_path, monkeypatch):
    """The flag halts on a delta, not on being set."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git_repo_first(repo, "init", "-q", ".")
    run_git_repo_first(repo, "config", "user.email", "t@t")
    run_git_repo_first(repo, "config", "user.name", "t")
    run_git_repo_first(repo, "config", "commit.gpgsign", "false")
    (repo / "src.txt").write_text("original\n")
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-qm", "init")

    class _St:
        repo_root = repo
        run_id = "r1"
        data = {"stop_on_repo_change": True}

        def save(self) -> None:
            pass

    st = _St()
    st.data["repo_state_before_planning"] = asyncio.run(
        leerie._snapshot_repo_state(str(repo)))
    assert st.data["repo_state_before_planning"]["ok"]
    logs: list[str] = []
    monkeypatch.setattr(leerie, "log", logs.append)
    monkeypatch.setattr(leerie, "die", lambda m, code=1: pytest.fail(m))

    asyncio.run(leerie._assert_repo_unchanged(st, "phase 2 (plan)"))

    assert not [m for m in logs if m.startswith("WARNING")]


@pytest.mark.covers(
    "check:an-independent-semantic-judge-is-the-secondary-layer-for-the")
def test_judge_alone_rejects_a_plan_the_floor_passes(
        leerie, monkeypatch, tmp_path):
    """Manual substitution: every prescribed command runs, so only the judge
    can see the violation, and it must still send the plan back."""
    root = tmp_path / ".leerie"
    (root / "runs" / "adherence-judge-only").mkdir(parents=True)
    st = leerie.State(root, "adherence-judge-only")
    st.data = {
        "task": "test", "worker_count": 0,
        "prescribed_procedure": {
            "is_prescribed": True, "commands": ["recon generate"],
            "forbid_manual": True, "evidence": "task said so"},
    }
    st.save()

    def plan(sid: str) -> list[dict]:
        return [{"domain": "feature-implementation", "status": "ready",
                 "subtasks": [{
                     "id": sid, "title": sid, "intent": sid,
                     "success_criteria_seed": sid,
                     "runs_commands": ["recon generate"],
                     "files_likely_touched": [], "provides": [],
                     "requires": [], "depends_on": [], "size": "small"}]}]

    scores = [2.0, 9.0]

    async def fake_claude_p(**kwargs):
        score = scores.pop(0)
        return {"user_prescribed_a_procedure": True,
                "instruction_adherence": score,
                "violations": [] if score > 8 else ["writes code by hand"],
                "rationale": "r"}

    replans: list[str] = []

    async def fake_phase_plan(task, st_, caps, models, efforts,
                              replan_round=0):
        replans.append(task)
        return plan("feat-002")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_plan", fake_phase_plan)

    result = asyncio.run(leerie.phase_adherence_gate(
        plan("feat-001"), "test", st,
        {**leerie.DEFAULT_CAPS, "judgment_check_rounds": 3},
        {"adherence_judge": "sonnet"}, {"adherence_judge": "high"}))

    assert len(replans) == 1
    assert "writes code by hand" in replans[0]
    assert result[0]["subtasks"][0]["id"] == "feat-002"
