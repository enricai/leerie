"""Phase 2¾ backstop attribution: blame the orchestrator only when phase 2¾
itself added a cycle edge; a planner-authored cycle is reported as such."""
from __future__ import annotations

import os
import asyncio

import pytest


def _st(i, deps=(), requires=(), provides=(), files=None):
    return {"id": i, "title": i, "intent": i, "provides": list(provides),
            "requires": [{"tag": t, "extent": "in_plan"} for t in requires],
            "depends_on": list(deps),
            "files_likely_touched": files or [i],
            "success_criteria_seed": i}


class _Stub:
    def __init__(self):
        self.repo_root = os.getcwd()
        self.data = {"planning_worktree": "/tmp/leerie-test-wt"}

    def save(self):
        pass


def _run(leerie, monkeypatch, plans, collisions):
    async def _fake_loop(**kwargs):
        return ({"collisions": collisions}, [])
    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    monkeypatch.setattr(leerie, "check_overlap_judge_output",
                        lambda *a, **k: [])
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_overlap_judge(
            plans, "task", _Stub(), {"judgment_check_rounds": 1}, {}, {}))


def _cyclic_plans():
    # cyc-1 -> cyc-2 via depends_on; cyc-2 -> cyc-3 via requires T;
    # cyc-3 -> cyc-1 via depends_on. Plus an unrelated overlapping pair.
    return [
        {"domain": "d1", "subtasks": [
            _st("cyc-1", deps=["cyc-2"]),
            _st("cyc-2", requires=["T"]),
            _st("cyc-3", deps=["cyc-1"], provides=["T"]),
        ]},
        {"domain": "d2", "subtasks": [
            _st("free-1", files=["shared.py"]),
            _st("free-2", files=["shared.py"]),
        ]},
    ]


def test_case_a_planner_cycle_not_blamed_on_orchestrator(
        leerie, monkeypatch, capsys):
    collisions = [{"a_sid": "free-1", "b_sid": "free-2",
                   "artifact": "shared.py", "resolution": "merge",
                   "merge_feasibility": "mf", "reason": "overlap"}]
    _run(leerie, monkeypatch, _cyclic_plans(), collisions)
    err = capsys.readouterr().err
    assert "plan cycle written by the planner" in err
    assert "added no cycle edge" in err
    assert "orchestrator logic bug" not in err
    assert "--skip-overlap-judge" not in err
    assert "(depends_on)" in err
    assert "requires:T" in err


def test_case_b_added_cycle_edge_keeps_logic_bug_message(
        leerie, monkeypatch, capsys):
    monkeypatch.setattr(leerie, "_would_cycle_after", lambda *a, **k: False)
    plans = [
        {"domain": "a", "subtasks": [_st("feat-001", deps=["bugfix-001"])]},
        {"domain": "b", "subtasks": [
            _st("bugfix-001", files=["s.py"]),
            _st("bugfix-002", deps=["feat-001"], files=["s.py"])]},
    ]
    collisions = [{"a_sid": "bugfix-001", "b_sid": "bugfix-002",
                   "artifact": "s.py", "resolution": "merge",
                   "merge_feasibility": "mf", "reason": "overlap"}]
    _run(leerie, monkeypatch, plans, collisions)
    err = capsys.readouterr().err
    assert "orchestrator logic bug" in err
    assert "post-merge acyclicity backstop" in err


def test_would_cycle_after_uses_entry_baseline(leerie):
    plans = _cyclic_plans()
    # no-op trial on an already-cyclic plan introduces nothing
    assert leerie._would_cycle_after(plans, lambda tr: None) is False
    # a trial that adds a fresh cycle elsewhere is still caught
    def add_cycle(tr):
        by = {s["id"]: s for p in tr for s in p["subtasks"]}
        by["free-1"]["depends_on"].append("free-2")
        by["free-2"]["depends_on"].append("free-1")
    assert leerie._would_cycle_after(plans, add_cycle) is True
