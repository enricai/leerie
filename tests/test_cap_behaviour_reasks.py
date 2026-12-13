"""The re-ask and integration repair caps, each at a value other than its
default, with the triggering condition outlasting it: the number of re-asks
or retries follows the cap, and the outcome is the one DESIGN names for a
spent bound.

The default values are driven by the tests marked `covers("cap:...")` in the
files these import their worlds from. Only workers are stubbed. Synthetic
fixtures only."""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_clean_tree_gate import _repo as _clean_repo
from tests.test_delivery_detection import EFFORTS, MODELS, _detection_env
from tests.test_integrate_wave_judge_gate import (
    EFFORTS as INT_EFFORTS, MODELS as INT_MODELS, _caps as _int_caps,
    _conflicting_staging, _half_resolve, _real_conflict_script, _state)
from tests.test_integration_repair_loop import (
    DEFECT, SID, _run, _setup, _Workers)
from tests.test_kept_rounds_keep_merge_checks_green import (
    RED, _redrive_world)
from tests.test_redrive_commit_decided_breach import (
    NOTES, _driven, _fix_and_copy, _world as _breach_world)
from tests.test_redrive_solution_defect_outranks_run_test import (
    _defect_world, _group)
from tests.test_redrive_untried_targets import _fixer, _key, _two_groups
from tests.test_round_worker_fixes_its_merge_checks import _resumable


@pytest.mark.covers("cap:clean_tree_reasks")
def test_clean_tree_reasks_follow_the_cap(leerie, tmp_path):
    repo = _clean_repo(tmp_path)
    (repo / "helpers.py").write_text("y = 1\n")
    asked: list[str] = []

    async def reask(note):
        asked.append(note)
    left = asyncio.run(leerie._clean_tree_gate(
        repo, caps={**leerie.DEFAULT_CAPS, "clean_tree_reasks": 3},
        label="t", reask=reask, branch="main", base=None))
    assert len(asked) == 3
    assert left == ["?? helpers.py"]


@pytest.mark.covers("cap:merge_check_reasks")
def test_merge_check_reasks_follow_the_cap_then_roll_back(
        leerie, tmp_path, monkeypatch):
    w = _redrive_world(leerie, tmp_path, monkeypatch, [
        lambda w: w.write(RED, "fix: link-local mapped hosts")])
    w.caps["merge_check_reasks"] = 1
    w.caps["subtask_redrive_rounds"] = 1
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert [c["sid"] for c in seen] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-checks1"]
    assert len(g["merge_check_reasks"]) == 1
    assert g["rolled_back"] is True
    assert _git(w.staging, "rev-parse", "HEAD") == start


@pytest.mark.covers("cap:commit_breach_reasks")
def test_commit_breach_reasks_follow_the_cap_then_roll_back(
        leerie, tmp_path, monkeypatch):
    w = _breach_world(leerie, tmp_path, monkeypatch)
    w.caps["commit_breach_reasks"] = 2
    w.edits = [_fix_and_copy]            # no re-ask undoes the leak
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    w.run()
    (g,) = _driven(w)
    assert [c["sid"] for c in seen] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-breach1",
        "delivery-redrive-r1-g0-breach2"]
    assert len(g["commit_breach_reasks"]) == 2
    assert g["rolled_back"] is True
    assert g["committed_staged"] == [NOTES]
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


@pytest.mark.covers("cap:withheld_probe_reasks")
def test_withheld_probe_reasks_follow_the_cap_then_end_no_change(
        leerie, tmp_path, monkeypatch):
    w = _defect_world(leerie, tmp_path, monkeypatch)
    w.caps["withheld_probe_reasks"] = 2
    sids: list[str] = []
    inner = leerie.claude_p
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")

    async def cp(**kw):
        res = await inner(**kw)
        if kw["schema_key"] != "implementer":
            return res
        sids.append(kw["sid"])
        return {**res, "defect_answers": [
            {"defect_key": w.key, "answer": "withheld", "ran": "ran it"}]}
    monkeypatch.setattr(leerie, "claude_p", cp)
    w.edits = [None, None, None]
    w.run()
    assert sids == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-defect1",
        "delivery-redrive-r1-g0-defect2"]
    g = _group(w)
    assert len(g["withheld_probe_reasks"]) == 2
    assert g["no_change"] is True


@pytest.mark.covers("cap:untried_target_reasks")
def test_untried_target_reasks_follow_the_cap_then_hand_the_target_back(
        leerie, tmp_path, monkeypatch):
    w = _two_groups(leerie, tmp_path, monkeypatch)
    w.caps["untried_target_reasks"] = 2
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w,
                  ["not_attempted"] * 3 + ["fixed"])
    w.edits = [None, None, None,
               lambda w: w.write("export const a = 1; // guard\n", "guard")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert [c["sid"] for c in seen] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-untried1",
        "delivery-redrive-r1-g0-untried2", "delivery-redrive-r1-g1"]
    assert len(g0["untried_reasks"]) == 2
    assert g0["untried_handed_back"] == [key]
    assert g1["defects_driven"] == [key]


@pytest.mark.covers("cap:integration_repair_rounds")
def test_integration_repair_rounds_follow_the_cap_then_back_out(
        leerie, tmp_path, monkeypatch):
    st, staging, p1, _merge = _setup(leerie, tmp_path)
    workers = _Workers(staging, [[DEFECT]] * 4)
    caps = {**leerie.DEFAULT_CAPS, "integration_repair_rounds": 3}
    assert _run(leerie, st, staging, monkeypatch, workers, caps=caps) is False
    assert workers.kinds().count("integrator") == 3
    rec = st.data["integration_gate"][SID]
    assert rec["repair_rounds"] == 3
    assert rec["outcome"] == "backed_out"
    assert _git(staging, "rev-parse", "HEAD").strip() == p1
    assert st.data["subtask_status"][SID] == "unconverged"


@pytest.mark.covers("cap:integrator_crash_retries")
def test_integrator_crash_retries_follow_the_cap_then_back_out(
        leerie, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path)
    leerie_dir = tmp_path / ".leerie"
    staging, pre = _conflicting_staging(leerie, leerie_dir)
    results = {"feat-001": {"status": "complete"}}
    attempts: list[int] = []

    async def crashes(**_kw):
        attempts.append(1)
        _half_resolve(staging, "x = 9\n")
        raise leerie.WorkerError("session killed")
    monkeypatch.setattr(leerie, "_run_script", _real_conflict_script(staging))
    monkeypatch.setattr(leerie, "claude_p", crashes)
    caps = {**_int_caps(leerie), "integrator_crash_retries": 1}
    out = asyncio.run(leerie.integrate_wave(
        ["feat-001"], results, leerie_dir, caps, st, INT_MODELS,
        INT_EFFORTS))
    assert out == []
    assert len(attempts) == 2
    assert results["feat-001"]["status"] == "unconverged"
    rec = st.data["integration_gate"]["feat-001"]
    assert rec["outcome"] == "backed_out"
    assert "crashed 2 time(s)" in rec["fallback_reason"]
    assert _git(staging, "rev-parse", "HEAD").strip() == pre


@pytest.mark.covers("cap:delivery_judge_crash_retries")
def test_delivery_judge_crash_retries_follow_the_cap_then_unknown(
        leerie, tmp_path, monkeypatch):
    _repo_dir, _head, st, caps = _detection_env(
        leerie, tmp_path, monkeypatch, judged=False, k=1)
    caps["delivery_judge_crash_retries"] = 2
    calls: list[int] = []

    async def crashes(*_a, **_k):
        calls.append(1)
        raise leerie.WorkerError("session killed")

    async def no_probe(**_kw):
        return {"status": "no_probe"}
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", crashes)
    monkeypatch.setattr(leerie, "claude_p", no_probe)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    assert len(calls) == 3
    gate = st.data["delivery_gate"]
    verdicts = {r["item_index"]: r["verdict"] for r in gate["items"]}
    assert verdicts[0] == verdicts[3] == "unknown"
