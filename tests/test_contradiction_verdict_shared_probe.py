"""A contradiction verdict reused for another item handing the same probe is
recorded for that item (DESIGN §8 *Delivery re-drive* rule 4; #1097).

Measured on one run (leerie 0.113.255, a TypeScript repository): one falsifier
probe was confirmed for items 4, 5 and 8, a re-drive group made it pass and
broke two pinned cases, and the judge ruled every pair `both_can_hold`. The
verdict is keyed by the pair (case form, probe), so the second and third
items got the first item's record back — `item_index` 4 — and nothing was
recorded for them. `_redrive_keep_both_schedule` reads verdicts per item, found
none for 5 and 8, and they were contested ("not driven again") on a pair the
judge had ruled reconcilable.

The rule: the answer is reused (no second call), and the record is the asking
item's — its own item, round and group, and its own intent question.

Every test drives the real `_run_delivery_redrive` over a real git repository
and a real pytest (`tests/test_contradiction_judge.py`'s `Judged` world), the
only stubs `claude_p` (implementer, judge, intent resolver) and the facts
script's read of a pytest file.
"""
from __future__ import annotations

import copy
import json

import pytest

from tests.test_contradiction_judge import (  # noqa: F401  (fixture import)
    BOTH_CAN_HOLD,
    EXCLUSIVE,
    Judged,
    _fix_and_update_test,
    _quiet_host,
    pytest_facts,
)
from tests.test_shown_probe_contest import ITEM, PIN_ID, _groups

N_ITEMS = 3


def _share_probe(w: Judged, n: int) -> None:
    """Items 1..n-1, each unmet on the very probe item 0 was confirmed on
    (the same saved file), all claimed by `s1`: one probe, several items."""
    d = w.st.data
    row0 = d["delivery_gate"]["items"][0]
    u0 = d["delivery_gate"]["unmet_final"][0]
    for i in range(1, n):
        d["required_items"].append(
            dict(d["required_items"][0], item=f"{ITEM} (item {i})"))
        r = copy.deepcopy(row0)
        r["item_index"] = i
        r["falsifier"]["item_index"] = i
        d["delivery_gate"]["items"].append(r)
        d["delivery_gate"]["unmet_final"].append(
            dict(u0, item_index=i, item=f"{ITEM} (item {i})"))
    w.st.save()
    plan_p = w.st.run_dir / "plan.json"
    plan = json.loads(plan_p.read_text())
    plan["subtasks"]["s1"]["claims"]["items"] = [
        {"item_index": i, "kind": "deliverable"} for i in range(n)]
    plan_p.write_text(json.dumps(plan))


def _one_round(w: Judged, monkeypatch) -> None:
    caps = w._caps()
    caps["subtask_redrive_rounds"] = 1
    monkeypatch.setattr(w, "_caps", lambda: caps)


@pytest.mark.usefixtures("pytest_facts")
def test_every_item_on_a_reconcilable_shared_probe_gets_its_swing(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: three items, one probe, the group makes it pass and
    breaks the pinned case, the judge rules the pair `both_can_hold`. Every
    item gets its keep-both swing; none is contested."""
    w = Judged(leerie, tmp_path, [BOTH_CAN_HOLD] * N_ITEMS)
    _share_probe(w, N_ITEMS)
    w.edits = [_fix_and_update_test]
    _one_round(w, monkeypatch)
    rec = w.run(monkeypatch)
    # Round 1 makes the probe pass and breaks the pin; the swing follows.
    g, swing = _groups(rec)
    # One question, one call: the answer is reused for the other items.
    assert len(w.judged) == 1
    vs = rec["contradiction_verdicts"]
    assert [(v["item_index"], v["status"]) for v in vs] == [
        (i, "both_can_hold") for i in range(N_ITEMS)]
    assert all(PIN_ID in v["case"] for v in vs)
    assert len({v["key"] for v in vs}) == 1
    assert [v.get("reused_from") for v in vs] == [None] + [
        {"item_index": 0, "round": 1, "group": 0}] * (N_ITEMS - 1)
    # Each record is the asking item's own.
    assert [(v["round"], v["group"]) for v in vs] == [(1, 0)] * N_ITEMS
    # The scheduler finds every item's verdict: all scheduled, none contested.
    assert g.get("keep_both_scheduled") == list(range(N_ITEMS))
    assert "probe_conflict" not in g and g["rolled_back"] is True
    assert not rec.get("contested_probes")
    # The next group drives every item's swing, each on opus/high.
    assert "probe_conflict" not in swing
    driven = rec["keep_both_driven"]
    assert sorted(d["item_index"] for d in driven.values()) == list(
        range(N_ITEMS))
    assert {(a["model"], a["effort"]) for d in driven.values()
            for a in d["attempts"]} == {("opus", "high")}


@pytest.mark.usefixtures("pytest_facts")
def test_a_reused_unsettled_answer_asks_each_items_own_question(
        leerie, tmp_path, monkeypatch):
    """An `unsettled` answer goes to the intent resolver, whose question names
    the item and carries its words. Reused for item 1, the answer must be
    asked as item 1's question — never stand on item 0's decision."""
    w = Judged(leerie, tmp_path,
               [{**EXCLUSIVE, "same_input_by_meaning": False}] * 2)
    _share_probe(w, 2)
    w.edits = [_fix_and_update_test]
    _one_round(w, monkeypatch)
    rec = w.run(monkeypatch)
    assert len(w.judged) == 1
    vs = rec["contradiction_verdicts"]
    assert [(v["item_index"], v["status"]) for v in vs] == [
        (0, "unsettled"), (1, "unsettled")]
    q0, q1 = (v["intent_qid"] for v in vs)
    assert q0.endswith("-i0") and q1.endswith("-i1")
    # Two questions asked, each with its own item's words.
    assert len(w.resolved) == 2
    assert "(item 1)" not in w.resolved[0]["user_prompt"]
    assert "(item 1)" in w.resolved[1]["user_prompt"]
    assert "required item 1" in w.resolved[1]["user_prompt"]
