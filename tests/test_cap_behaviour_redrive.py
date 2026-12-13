"""Behaviour of the subtask retry and re-drive caps (DESIGN §9, §13).

Only the caps no existing test drove to exhaustion are tested here. The
others carry their `covers` mark on the test that already executes them:

- subtask_continuations, failed_retries:
  test_settle_subtask_branch_coverage.py
- conformance_rounds: test_run_conformance_phase.py
- subtask_redrive_rounds, redrive_budget_sec: test_redrive_budget.py
- coverage_redrive_rounds, coverage_uncovered_share: test_coverage_redrive.py
- implementer_confidence_retries: test_declared_commands_executed.py
"""
from __future__ import annotations

import pytest

from tests.conftest import _run, run_git_cwd_kw as _git
from tests.test_oom_naming import env  # noqa: F401  (pytest fixture)

_DEFECT = {"kind": "unhandled_case", "where": "src.py:f", "file": "src.py",
           "concrete_case": "f(None) raises"}


@pytest.mark.covers("cap:completeness_retry_rounds")
@pytest.mark.parametrize("cap", [None, 0, 2])
def test_completeness_redrives_stop_at_their_cap_and_block(
        env, monkeypatch, cap):  # noqa: F811
    """A conformer that always finds an unfixed defect re-drives the
    implementer `completeness_retry_rounds` times, then blocks the subtask.
    `None` runs the shipped default."""
    leerie = env["leerie"]
    caps = dict(env["caps"])
    if cap is None:
        cap = 1
    else:
        caps["completeness_retry_rounds"] = cap
    # Room to spare in the shared counter, so the gate's own cap is what stops.
    caps["subtask_redrive_rounds"] = cap + 3
    notes: list[str] = []

    async def implementer(sid, leerie_dir, caps, st, models, efforts,
                          continuation=False, note=""):
        notes.append(note)
        (env["worktree"] / "src.py").write_text(f"A = {len(notes)}\n")
        _git("add", "src.py", cwd=env["worktree"])
        _git("commit", "-q", "-m", "work", cwd=env["worktree"])
        return {"subtask_id": sid, "status": "complete", "summary": "done",
                "criteria_results": [],
                "production_evidence": {"exercised": True, "how": "n/a",
                                        "observed": "n/a"}}

    async def conformer(sid, *a, **k):
        return {"subtask_id": sid, "solution_defects": [_DEFECT]}, [], None

    monkeypatch.setattr(leerie, "_run_implementer", implementer)
    monkeypatch.setattr(leerie, "_run_conformance_phase", conformer)

    res = _run(leerie._settle_subtask(
        env["sid"], env["run_dir"], caps, env["st"], env["models"],
        env["efforts"]))

    assert res["status"] == "blocked"
    assert f"remain after {cap} re-drive(s)" in res["blocker"]
    assert "f(None) raises" in res["blocker"]
    assert len(notes) == cap + 1
    assert all("f(None) raises" in n for n in notes[1:])
    data = env["st"].data
    assert data["subtask_status"][env["sid"]] == "blocked"
    assert (data.get("redrive_rounds") or {}).get(env["sid"], 0) == cap
