"""Held-out and delivery-judging caps, each driven to its limit (DESIGN §13).

The caps an existing test already drives to the limit carry their
`covers("cap:...")` mark there (`acceptance_repair_rounds`,
`acceptance_rewrite_rounds`, `set_audit_samples`, `falsifier_samples`,
`tree_build_backoff_sec`, `acceptance_intermittent_repeats`,
`sweep_max_instances`, `acceptance_sets`); this file holds the rest. Each sets the cap to a
non-default value, so a hardcoded default fails it."""
from __future__ import annotations

import asyncio
import json

import pytest

from tests import test_delivery_checklist as checklist
from tests import test_delivery_judge_uninspected as packs
from tests import test_sweep_instances as sweeps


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


def _member_parts(leerie, tmp_path, monkeypatch, cap: int) -> list[str]:
    """The set-member entries of the one judge call on an item whose search
    finds three files, under `delivery_set_members=cap`; asserts on the way
    that the item was judged and met, none of it left uninspected."""
    staging = checklist._sender_tree(tmp_path)
    st = leerie.State(tmp_path / ".leerie", "cap-members")
    st.data = {"task": "route every sender through the shared client",
               "worker_count": 0, "required_items": [checklist.ITEM]}
    st.save()
    asked: list[list[dict]] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "set": "senders", "members": [],
                              "searches": [{"regex": r"send\(",
                                            "pathspec": ""}]}]}
        prompt = kw["user_prompt"]
        # The REQUIRED ITEMS section is the JSON the judge is handed.
        items, _ = json.JSONDecoder().raw_decode(
            prompt, prompt.index("[", prompt.index("REQUIRED ITEMS")))
        entries = items[0]["checklist"]
        asked.append(entries)
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": [checklist._part(e["checklist_index"])
                                        for e in entries]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], staging, st,
        {**leerie.DEFAULT_CAPS, "delivery_set_members": cap},
        checklist.MODELS, checklist.EFFORTS, "pre", routing=routing,
        item_details=details))
    assert len(asked) == 1
    assert unmet == []
    assert "not_inspected" not in routing
    assert not details.get(0, {}).get("not_inspected")
    return [e["part"] for e in asked[0] if "member_of" in e]


@pytest.mark.covers("cap:delivery_set_members")
def test_a_set_past_the_member_cap_is_judged_in_runs_within_it(
        leerie, tmp_path, monkeypatch):
    """DESIGN §8 *An item's judgment is bounded and its unit stable,
    whatever its sets hold*: three members fit a cap of 3 one entry each;
    under a cap of 2 they are cut into runs of one size, two entries, and
    the item is still judged and met."""
    found = "matches the search /send\\(/"
    assert _member_parts(leerie, tmp_path / "at", monkeypatch, 3) == [
        f"docs/d.md:1 — {found}", f"src/a.py:2 — {found}",
        f"src/b.py:2 — {found}"]
    assert _member_parts(leerie, tmp_path / "past", monkeypatch, 2) == [
        "2 places of entry 0's set, every one in path order from "
        "docs/d.md:1 to src/a.py:2",
        f"src/b.py:2 — {found}"]


@sweeps.needs_ts
@pytest.mark.covers("cap:sweep_max_files")
def test_a_sweep_past_its_cap_is_sent_back_to_be_narrowed(
        leerie, tmp_path, monkeypatch):
    from tests.test_phase_classify_satisfied_or_preserve import (
        EFFORTS, MODELS, _caps, _minimal_state)
    st = _minimal_state(leerie, tmp_path)
    tree = sweeps._repo(tmp_path / "plan")
    st.data["planning_worktree"] = str(tree)
    spec = sweeps.UI_SWEEP
    got = leerie._sweep_enumerate_cached(tree, spec, None)
    instances, files = len(got["instances"]), len(got["files"])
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
    assert files > 0
    result = {"required_items": [wide]}
    assert leerie._sweep_issues(result, tree, {"sweep_max_files": files}) == []
    limit = files - 1
    asyncio.run(leerie.phase_classify(
        "translate the UI", st, {**_caps(leerie), "sweep_max_files": limit}, False,
        MODELS, EFFORTS))
    assert len(prompts) == 2
    assert "SWEEP_TOO_BROAD: required_items[0].sweeps[0]" in prompts[1]
    assert (f"{instances} instance(s) in {files} file(s) (limits "
            f"{leerie.DEFAULT_CAPS['sweep_max_instances']} / {limit})"
            ) in prompts[1]
    assert st.data["required_items"] == [narrowed]
