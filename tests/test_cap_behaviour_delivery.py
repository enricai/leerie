"""Held-out and delivery-judging caps, each driven to its limit (DESIGN §13).

The caps an existing test already drives to the limit carry their
`covers("cap:...")` mark there (`acceptance_repair_rounds`,
`acceptance_rewrite_rounds`, `set_audit_samples`, `falsifier_samples`,
`tree_build_backoff_sec`); this file holds the rest. Each sets the cap to a
non-default value, so a hardcoded default fails it."""
from __future__ import annotations

import asyncio
import json

import pytest

from tests import test_acceptance_gate as gate
from tests import test_acceptance_held_case_intermittent as held
from tests import test_delivery_checklist as checklist
from tests import test_delivery_judge_uninspected as packs
from tests import test_sweep_instances as sweeps


@pytest.mark.covers("cap:acceptance_intermittent_repeats")
def test_a_passing_held_case_is_rerun_exactly_the_capped_number_of_times(
        leerie, tmp_path, monkeypatch):
    async def no_wait(caps, **_kw):
        return {"waited_sec": 0.0, "timed_out": False, "psi": 0.0,
                "readable": True}
    monkeypatch.setattr(leerie, "_confirm_gate", no_wait)
    repo, own = held._repo(tmp_path)
    st = held._st(leerie, tmp_path, repo, own)
    marker = held._Counter(st.run_dir, "runs")
    # Would first fail on run 6: beyond the first run plus 3 reruns.
    s_, _cid = held._set(leerie, st, repo, marker, held._base_for("PPPPPF"))
    res = held._evaluate(
        leerie, st, repo, [s_],
        held._caps(leerie, acceptance_intermittent_repeats=3))
    assert marker.read_text() == "4"
    assert res["passed"] is True
    assert res["discovery"]["repeats_required"] == 3
    assert res["discovery"]["repeats_run"] == 3
    assert res["discovery"]["found"] == []


@pytest.mark.covers("cap:acceptance_sets")
def test_the_phase_writes_the_capped_number_of_sets(leerie, tmp_path,
                                                    monkeypatch):
    repo, head = gate._repo(tmp_path)
    st = gate._st(leerie, tmp_path, repo, head)
    files = {"acc/test_defect_sum.py": ("defect", gate.DEFECT_TEST, ["sums"]),
             "acc/test_control_zero.py": ("control", gate.CONTROL_TEST,
                                          ["zero"])}
    seen = gate._writer_stub(leerie, monkeypatch,
                             {k: files for k in range(1, 6)})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, gate._caps(leerie, 3), gate.MODELS,
        gate.EFFORTS))
    assert sorted(kw["sid"] for kw in seen) == [
        "acceptance-1", "acceptance-2", "acceptance-3"]
    assert [s["index"] for s in acc["sets"]] == [1, 2, 3]
    assert acc["written"] == 3


@pytest.mark.covers("cap:d1_pack_items")
def test_no_judge_call_asks_more_items_than_the_pack_cap(leerie, tmp_path,
                                                         monkeypatch):
    st, run_dir = packs._state(leerie, tmp_path)
    calls = packs._judge(
        leerie, monkeypatch,
        lambda idx, sid: [packs._judge_verdict(i, True) for i in idx])
    unmet = asyncio.run(leerie._run_delivery_prejudge(
        run_dir, st, {**leerie.DEFAULT_CAPS, "d1_pack_items": 10},
        packs.MODELS, packs.EFFORTS))
    assert unmet == []
    asked = {c["sid"]: c["indices"] for c in calls}
    assert asked == {
        "delivery_judge-pre-p0-s0": list(range(0, 10)),
        "delivery_judge-pre-p1-s0": list(range(10, 20)),
        "delivery_judge-pre-p2-s0": list(range(20, 30)),
        "delivery_judge-pre-p3-s0": list(range(30, 34)),
    }


@pytest.mark.covers("cap:delivery_set_members")
def test_a_set_past_the_member_cap_reaches_the_judge_unlisted_and_never_met(
        leerie, tmp_path, monkeypatch):
    """Three files match the search; under a cap of 2 the set is one
    `unlisted` entry, and a judge answering met leaves the item
    uninspected."""
    staging = checklist._sender_tree(tmp_path)
    st = leerie.State(tmp_path / ".leerie", "cap-members")
    st.data = {"task": "route every sender through the shared client",
               "worker_count": 0, "required_items": [checklist.ITEM]}
    st.save()
    prompts: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "set": "senders", "members": [],
                              "searches": [{"regex": r"send\(",
                                            "pathspec": ""}]}]}
        prompts.append(kw["user_prompt"])
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": [checklist._part(0),
                                        checklist._part(1),
                                        checklist._part(2)]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], staging, st,
        {**leerie.DEFAULT_CAPS, "delivery_set_members": 2}, checklist.MODELS,
        checklist.EFFORTS, "pre", routing=routing, item_details=details))
    assert '"unlisted": true' in prompts[0]
    assert "src/a.py:2" not in prompts[0]
    assert unmet == []
    assert routing.get("not_inspected") == [0]
    assert details[0].get("not_inspected") is True


@sweeps.needs_ts
@pytest.mark.covers("cap:sweep_max_instances", "cap:sweep_max_files")
@pytest.mark.parametrize("cap", ["sweep_max_instances", "sweep_max_files"])
def test_a_sweep_past_its_cap_is_sent_back_to_be_narrowed(
        leerie, tmp_path, monkeypatch, cap):
    from tests.test_phase_classify_satisfied_or_preserve import (
        EFFORTS, MODELS, _caps, _minimal_state)
    st = _minimal_state(leerie, tmp_path)
    tree = sweeps._repo(tmp_path / "plan")
    st.data["planning_worktree"] = str(tree)
    spec = sweeps.UI_SWEEP
    got = leerie._sweep_enumerate_cached(tree, spec, None)
    sizes = {"sweep_max_instances": len(got["instances"]),
             "sweep_max_files": len(got["files"])}
    base = sweeps._d1_covered()
    item = {**base["required_items"][0], "parts": [spec["part"]]}
    wide = {**item, "sweeps": [spec]}
    narrowed = {**item, "sweeps": []}
    prompts: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] != "classifier":
            return {"forbidden_commands": []}
        prompts.append(kw["user_prompt"])
        return json.loads(json.dumps(
            {**base, "categories": ["bug-fixing"],
             "required_items": [wide if len(prompts) == 1 else narrowed]}))
    monkeypatch.setattr(leerie, "claude_p", fake)

    # Exactly at the limit the sweep is accepted; one under, it is not.
    assert sizes[cap] > 0
    result = {"required_items": [wide]}
    assert leerie._sweep_issues(result, tree, {cap: sizes[cap]}) == []
    limit = sizes[cap] - 1
    asyncio.run(leerie.phase_classify(
        "translate the UI", st, {**_caps(leerie), cap: limit}, False,
        MODELS, EFFORTS))
    assert len(prompts) == 2
    assert "SWEEP_TOO_BROAD: required_items[0].sweeps[0]" in prompts[1]
    limits = {"sweep_max_instances": leerie.DEFAULT_CAPS["sweep_max_instances"],
              "sweep_max_files": leerie.DEFAULT_CAPS["sweep_max_files"],
              cap: limit}
    assert (f"{sizes['sweep_max_instances']} instance(s) in "
            f"{sizes['sweep_max_files']} file(s) (limits "
            f"{limits['sweep_max_instances']} / "
            f"{limits['sweep_max_files']})") in prompts[1]
    assert st.data["required_items"] == [narrowed]
