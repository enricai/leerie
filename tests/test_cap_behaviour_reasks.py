"""The re-ask caps, each at a value other than its
default, with the triggering condition outlasting it: the number of re-asks
follows the cap, and the outcome is the one DESIGN names for a
spent bound.

The default values are driven by the tests marked `covers("cap:...")` in the
files these import their worlds from. Only workers are stubbed. Synthetic
fixtures only."""
from __future__ import annotations

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_kept_rounds_keep_merge_checks_green import (
    RED, _redrive_world)
from tests.test_redrive_commit_decided_breach import (
    NOTES, _driven, _fix_and_copy, _world as _breach_world)
from tests.test_redrive_solution_defect_outranks_run_test import (
    _defect_world, _group)
from tests.test_redrive_untried_targets import _fixer, _key, _two_groups
from tests.test_round_worker_fixes_its_merge_checks import _resumable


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
