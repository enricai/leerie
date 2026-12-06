"""An item confirmed unmet hands on the fact that makes its votes unmet,
never the prose of a verdict that claimed met (DESIGN §8 *Delivery
detection*, *A break stands only when a second judgement of the code shown
confirms it*; #768).

#768: the delivery judge answered `met` on every part of "fix the root
cause (no band-aids or defensive coding)". Code turned the hunk holding a
fallback into a defensive break against the line that rules its case out,
and the break check confirmed it. The confirmed item then reached the
re-drive carrying only that line number and the judge's prose ("the fix is
applied … no newly failing tests"). Its implementers found nothing to fix,
and the run ended unconverged.

Real git trees, the real `_delivery_judge_unmet` and
`_delivery_screen_sample`; only `claude_p` is stubbed."""
from __future__ import annotations

import asyncio

from tests.conftest import per_repo
from tests.test_delivery_decisions import (EFFORTS, GUARD, ITEM, KEPT, MODELS,
                                           PRODUCER, _decision, _part, _tree)

MET_PROSE = "the fix is applied at its root and no test newly fails"
REASON = "line 2 only ever builds kind a, so the kind-b branch never runs"


def _judge_unmet(leerie, tmp_path, monkeypatch, *, violates: bool,
                 verdict: dict | None = None) -> tuple[list, dict]:
    tree, base = _tree(tmp_path)
    st = leerie.State(tmp_path / ".leerie", "fact")
    st.data = {"task": "fix the kind dispatch", "worker_count": 0,
               "required_items": [ITEM], **per_repo(base_sha=base)}
    st.save()
    default = {"item_index": 0, "met": True, "evidence": MET_PROSE,
               "parts": [
                   {"requirement": "item", "kind": "static", "status": "met",
                    "checklist_index": 0, "cites": [KEPT]},
                   _part([_decision(GUARD, excluded_by=[PRODUCER])])]}

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "the run's code",
                              "members": [], "searches": []}]}
        if kw["schema_key"] == "delivery_break_check":
            return {"violates": violates, "reason": f"  {REASON}\n"}
        return {"verdicts": [verdict or default]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], tree, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "final",
        item_details=details))
    return unmet, details


def test_a_confirmed_break_is_the_evidence_the_item_hands_on(
        leerie, tmp_path, monkeypatch):
    """The judge called every part met; code confirmed the guard at line 6
    defensive. The item's evidence is that break and the check's reason,
    and its unmet part carries the break, not only its line numbers."""
    unmet, details = _judge_unmet(leerie, tmp_path, monkeypatch,
                                  violates=True)
    assert unmet == [{
        "item_index": 0, "item": ITEM["item"],
        "evidence": ("defensive decision at m.py:6-6 (case ruled out by "
                     f"m.py:2-2): {REASON}")}]
    assert MET_PROSE not in unmet[0]["evidence"]
    assert details[0]["unmet_votes"] == 3
    assert [p.get("fails") for p in details[0]["unmet_parts"]] == [[
        {"rule": "defensive", "path": "m.py", "line_start": 6,
         "line_end": 6, "excluded": [["m.py", 2, 2]], "reason": REASON}]]


def test_a_withdrawn_break_leaves_no_unmet_and_no_fact(
        leerie, tmp_path, monkeypatch):
    """Control: the check withdraws the break, so the hunk is met and
    there is nothing to hand on."""
    unmet, details = _judge_unmet(leerie, tmp_path, monkeypatch,
                                  violates=False)
    assert unmet == []
    assert details[0]["unmet_parts"] == []


def test_a_judges_own_unmet_part_keeps_the_judges_evidence(
        leerie, tmp_path, monkeypatch):
    """Control: a part the judge itself typed unmet, with no break, hands
    on the judge's own evidence, unchanged."""
    verdict = {"item_index": 0, "met": False,
               "evidence": "the kind-c case still returns 0 at line 10",
               "parts": [
                   {"requirement": "kind c is handled", "kind": "behavioral",
                    "status": "unmet", "checklist_index": 0,
                    "cites": [{"path": "m.py", "line_start": 10,
                               "line_end": 10, "quote": "    return 0"}]},
                   _part([_decision(KEPT)])]}
    unmet, details = _judge_unmet(leerie, tmp_path, monkeypatch,
                                  violates=True, verdict=verdict)
    assert [u["evidence"] for u in unmet] == [
        "the kind-c case still returns 0 at line 10"]
    assert [p.get("fails") for p in details[0]["unmet_parts"]] == [None]


def test_a_rejected_met_claim_hands_on_its_rejection(leerie, tmp_path):
    """A met claim whose citation does not verify on the tree is an unmet
    vote (`_delivery_screen_sample`). What it hands on states the rejection
    before the claim's prose, so the prose does not read as the finding."""
    tree, _ = _tree(tmp_path)
    raw = {"verdicts": [{"item_index": 0, "met": True, "evidence": MET_PROSE,
                         "parts": [{"requirement": "item", "kind": "static",
                                    "status": "met", "checklist_index": -1,
                                    "cites": [{"path": "m.py",
                                               "line_start": 2,
                                               "line_end": 2,
                                               "quote": "return nothing_here"}
                                              ]}]}]}
    [v] = leerie._delivery_screen_sample(raw, tree, "", {})["verdicts"]
    assert (v["met"], v["rejected"]) == (False, "part_uncited")
    assert leerie._delivery_vote_evidence(v) == (
        f"a met claim the check rejected (part_uncited): {MET_PROSE}")


def test_vote_evidence_renders_every_break_and_omits_empty_fields(leerie):
    v = {"met": False, "evidence": MET_PROSE, "parts": [
        {"status": "unmet", "fails": [
            {"rule": "defensive", "path": "a.ts", "line_start": 7,
             "line_end": 8, "excluded": [["a.ts", 3, 3], ["b.ts", 1, 2]],
             "reason": "r1"},
            {"rule": "swallowed", "path": "a.ts", "line_start": 9,
             "line_end": 9, "excluded": [], "reason": ""}]},
        {"status": "unmet", "cites": []}]}
    assert leerie._delivery_vote_evidence(v) == (
        "defensive decision at a.ts:7-8 (case ruled out by a.ts:3-3, "
        "b.ts:1-2): r1 | swallowed decision at a.ts:9-9")
    assert leerie._delivery_vote_evidence(
        {"met": False, "evidence": "  own  "}) == "own"
    assert leerie._delivery_vote_evidence(
        {"met": False, "rejected": "no_parts", "evidence": ""}) == (
        "a met claim the check rejected (no_parts)")
