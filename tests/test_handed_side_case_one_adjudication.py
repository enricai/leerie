"""An item's lines that a ruling requires changed are a side of the one
question a broken pinned case is (DESIGN §8 *Delivery re-drive* rule 8;
issue #1599).

Two rulings on the same lines went opposite ways: one kept an existing
test's case (the task keeps it), the other required the lines that make
that case pass changed (the required item "fix the root cause"). The group
handed the item's lines changed them, broke the case and was rolled back;
the task-contradiction judge, never shown the ruling, answered
`both_can_hold`. Because the group was handed only the item's lines — no
probe, set case, base-form case or defect — its breaks were never measured:
no keep-both swing, no pair recorded, no conflict, and the item ended unmet
with the outcome naming nothing.

The rule: the breaks are measured for every handed side, an item's changed
lines included; the base-form judge reads those lines and the ruling beside
the defects, in its input and key; the pair is recorded by the case; the
first rollback schedules the item's one keep-both swing carrying both
rulings and the case's verdict; the second rollback of the case is one
declared conflict naming the case and the item's lines, which are handed to
no group again, and the outcome names it.

Real paths: the real `_run_delivery_redrive` over the real git repository
and real pytest of `test_shown_probe_contest`'s World (only `claude_p`
stubbed), the real `_decide_outcome`, and the real
`_task_required_broken_cases` over `test_task_contradiction_judge`'s World.
"""
from __future__ import annotations

import asyncio
import copy
import json

from tests.test_defect_case_one_adjudication import CID, FIRST, _defect_note
from tests.test_redrive_keep_both_attribution import (
    GUARD, PART, RULING, UNGUARDED, _start_guarded)
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    World,
    _groups,
    _quiet_host,
)
from tests.test_task_contradiction_judge import (
    REWRITTEN_500, RETRY_500, Judge)
from tests.test_task_contradiction_judge import World as JudgeWorld

# The existing test case the guard keeps passing, as the re-drive names it.
CASE = "tests/test_pin.py :: tests.test_pin.test_add_of_equal_numbers_is_zero"
# The ruling that keeps that case: an intent question whose typed context
# names it among the base cases it keeps.
QK = "intent-base-form-run-keeps-the-pin"
DECISION_K = ("Yes. The task never asks for equal arguments to change, and "
              "its no-regressions rule keeps the existing case as written.")
JOINT = ("Both can hold: sum every pair of arguments and keep the zero only "
         "where the pinned case's own input asks for it.")


def _rulings_on_the_pin(w: World) -> None:
    """The keep side, decided before the re-drive: a settled, trusted
    ruling naming the case, and the case's answered task verdict."""
    w.st.data["intent_questions"] = {QK: {
        "qid": QK, "source": "contradiction",
        "question": "Does the run's test have to change to match the base?",
        "context": {"case": "tests/test_run_calc.py :: test_run_written",
                    "base_cases": [CASE], "form": "run"},
        "verdict": {"answer": "yes", "decision": DECISION_K,
                    "status": "settled", "trusted": True, "evidence": []}}}
    w.st.data["task_contradiction_verdicts"] = [{
        "case": CASE, "file": "tests/test_pin.py", "key": "k-pin",
        "status": "both_can_hold", "mutually_exclusive": False,
        "same_behaviour": True, "explanation": JOINT}]
    w.st.save()


def _lines_only(w: World) -> None:
    """Item 0 unmet on the judge's reading alone: its only work is the
    ruled guard line (no falsifier probe), as on the measured run."""
    gate = w.st.data["delivery_gate"]
    [u] = gate["unmet_final"]
    u["by"] = ["judge"]
    u["evidence_by"] = {"judge": RULING}
    u["evidence"] = RULING
    [row] = gate["items"]
    row["by"] = ["judge"]
    row.pop("falsifier", None)
    w.st.save()


def test_lines_a_ruling_requires_changed_that_break_a_pinned_case_are_swung_once_then_one_conflict(
        leerie, tmp_path, monkeypatch):
    """Round 1, handed only the item's ruled guard line, removes it and
    breaks the pinned case: rolled back, the pair recorded by the case, and
    one keep-both swing scheduled carrying the ruling that keeps the case
    and its `both_can_hold` verdict beside the item's own ruling. The swing
    removes the guard again and breaks the case again: the second rollback
    declares one conflict naming the item's lines and the case, no third
    round is driven on those lines, and the outcome names the conflict. On
    the old code both rounds were plain `unmet_item` drives, no swing, no
    record, no conflict, and the outcome said nothing of the clash."""
    w = World(leerie, tmp_path)
    _start_guarded(w)
    _lines_only(w)
    _rulings_on_the_pin(w)
    w.edits = [lambda w: w.commit({"calc.py": UNGUARDED})] * 3
    rec = w.run(monkeypatch)
    gs = _groups(rec)
    # Two drives, the second the escalated swing; nothing after the conflict.
    assert [(g.get("notes"), g.get("rolled_back")) for g in gs] == [
        (["unmet_item"], True), (["keep_both_case"], True)]
    assert len(w.calls) == 2
    g1 = gs[0]
    assert g1["parts_changed"] == {"0": [PART]}
    assert g1["keep_both_scheduled"] == [0]
    [kb] = rec["keep_both_open"]
    assert kb["keep_pinned"] == [CASE]
    # Both rulings and the verdict, by value, on the swing's note.
    assert kb["pinned_verdicts"] == [{
        "case": CASE,
        "verdict": {"status": "both_can_hold", "explanation": JOINT},
        "rulings": [{"qid": QK, "answer": "yes", "decision": DECISION_K}]}]
    assert RULING in kb["evidence"]
    swing = w.calls[1]["prompt"]
    shown, _end = json.JSONDecoder().raw_decode(swing, swing.index("[\n {"))
    [e] = [x for x in shown if x["kind"] == "keep_both_case"]
    assert e["why_each_is_kept"] == [{
        "case": CASE,
        "task_verdict": {"status": "both_can_hold", "explanation": JOINT},
        "rulings": [{"question": QK, "answer": "yes",
                     "decision": DECISION_K}]}]
    assert "the ruling's decision: the equal-arguments guard" in e["evidence"]
    # The pair, by the case: both rollbacks, the item's changed guard line.
    es = rec["defect_case_rollbacks"][CASE]
    assert [(e_["round"], e_["group"], e_["defects"]) for e_ in es] == [
        (1, 0, []), (2, 0, [])]
    assert [e_["commit"] for e_ in es] == [g["post_sha"] for g in gs]
    for e_ in es:
        [row] = e_["items"]
        assert (row["kind"], row["item"], row["requirement"]) == (
            "item_lines", 0, PART["requirement"])
        assert [c["quote"] for c in row["cites"]] == [GUARD]
        assert RULING in row["why"]
    assert es[0]["verdict"]["status"] == "both_can_hold"
    # One conflict, naming the item's lines and the case.
    [c] = [c for c in leerie._redrive_conflicts(rec)
           if c.get("defect_case") == CASE]
    assert c["pairs"] == [["item-lines:0", CASE]]
    assert [x["item"] for x in c["items"]] == [0]
    assert c["reason"].startswith(
        "the delivery re-drive declared a conflict: changing the lines of "
        "required item 0 (calc.py:2-2) that a ruling or the delivery judge "
        f"requires changed broke existing test `{CASE}` in 2 rolled-back "
        "rounds (r1g0, r2g0), and the task-contradiction judge's latest "
        "verdict on the case is both_can_hold")
    assert c["reason"].endswith("neither side is driven again")
    # The item stays unmet, and the run's outcome names the conflict.
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]
    leerie._decide_outcome(w.st, any_commits=True)
    assert c["reason"] in w.st.data["outcome_reasons"]


def test_the_item_lines_a_conflict_stops_are_handed_to_no_group(leerie):
    """After the conflict, a note of the item whose every part cites the
    conflicted lines and that has no probe is not driven; one with other
    work keeps it, without the conflicted part, naming the case."""
    row = {"kind": "item_lines", "item": 0, "requirement": "r",
           "cites": [{"path": "calc.py", "line_start": 2, "line_end": 2,
                      "quote": GUARD}], "why": "w"}
    rec = {"conflicts": [{"pairs": [["item-lines:0", CASE]],
                          "defect_case": CASE, "items": [row]}]}
    other = {"requirement": "o", "kind": "static", "cites": [
        {"path": "calc.py", "line_start": 4, "line_end": 4,
         "quote": "    return a + b"}]}
    note = {"kind": "unmet_item", "item_index": 0, "evidence": "e"}
    assert leerie._redrive_item_note_paired(rec, note, [PART]) is None
    kept = leerie._redrive_item_note_paired(
        rec, {**note, "unmet_parts": [PART, other]}, [PART, other])
    assert kept["unmet_parts"] == [other]
    assert kept["conflicted_cases"] == [CASE]
    probed = leerie._redrive_item_note_paired(
        rec, {**note, "probe": {"file": "p.py"}}, [PART])
    assert probed["conflicted_cases"] == [CASE]
    # Another item, and an item with no conflict, are untouched.
    assert leerie._redrive_item_note_paired(
        rec, {**note, "item_index": 1}, [PART]) == {**note, "item_index": 1}
    assert leerie._redrive_item_note_paired({}, note, [PART]) is note


def _exclusive_unless_lines(prompt: str) -> dict:
    if "REQUIRED ITEMS' LINES WHOSE CHANGE BROKE THIS CASE" not in prompt:
        return {"same_behaviour": True, "mutually_exclusive": False,
                "task_quote": FIRST, "term": "retry",
                "explanation": "a branch on the status keeps both"}
    return {"same_behaviour": True, "mutually_exclusive": True,
            "task_quote": FIRST, "term": "", "item_index": 0,
            "explanation": "changing the lines removes what the case pins"}


def test_the_judge_reads_the_item_lines_and_ruling_whose_change_broke_the_case(
        leerie, tmp_path, monkeypatch):
    """A broken case first judged with no item side (`both_can_hold`,
    cached) is judged AGAIN when the group was handed an item's lines whose
    change broke it — the requirement, the cited lines and the ruling in the
    judge's input and key — and an `exclusive` tied through the item moves
    the case to `task_required`. A defect row's bytes are what they were."""
    w = JudgeWorld(leerie, tmp_path)
    judge = Judge(leerie, _exclusive_unless_lines)
    monkeypatch.setattr(leerie, "claude_p", judge)
    head = w.commit({"client.py": RETRY_500,
                     "tests/test_client.py": REWRITTEN_500})
    rec = {"base": w.base, "after": head, "changed": [
        {"id": CID, "file": "tests/test_client.py",
         "message": "AssertionError: assert True is False", "line": 4}]}
    assert asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, copy.deepcopy(rec), "check")) == 0
    first = w.st.data["task_contradiction_verdicts"][-1]
    assert first["status"] == "both_can_hold"
    ruling = ("intent ruling intent-split-0: the task requires the run not to "
              "do what these lines do — the ruling's decision: the status "
              "branch is a band-aid kept only for the old case")
    [side] = leerie._redrive_part_sides(
        [{"kind": "unmet_item", "item_index": 0, "evidence": ruling}],
        {0: [{"requirement": "no band-aid", "kind": "static", "cites": [
            {"path": "client.py", "line_start": 1, "line_end": 2,
             "quote": "def should_retry(status):"}]}]})
    bf = copy.deepcopy(rec)
    assert asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, bf, "redrive-r1g0", defects=[side])) == 1
    call = judge.calls[-1]["user_prompt"]
    assert "REQUIRED ITEMS' LINES WHOSE CHANGE BROKE THIS CASE:" in call
    assert "[item 0] no band-aid:" in call
    assert "- cites client.py:1-2: def should_retry(status):" in call
    assert f"- why they must change: {ruling}" in call
    assert "SOLUTION DEFECTS WHOSE FIX BROKE THIS CASE" not in call
    second = w.st.data["task_contradiction_verdicts"][-1]
    assert second["key"] != first["key"]
    assert (second["status"], second["evidence_items"]) == ("exclusive", [0])
    # Counted as the item's lines, never as a solution defect: the PR line
    # names what broke the case.
    assert (second.get("evidence_lines"), second.get("evidence_defects")) \
        == (1, None)
    assert bf["changed"] == []
    [moved] = bf["task_required"]
    assert (moved["id"], moved["item_index"], moved.get("evidence_lines"),
            moved.get("evidence_defects")) == (CID, 0, 1, None)
    lines = leerie._pr_tracked_test_lines({
        "tracked_test_report": {"files": [
            {"file": "tests/test_client.py", "assertions_removed": []}]},
        "existing_behaviour": {"task_required": [moved]}})
    [line] = [x for x in lines if "the task asks for what" in x]
    assert line.endswith(" — changing required item 0's lines, as a ruling "
                         "or the delivery judge requires, broke it")
    assert "solution defect" not in line
    # A defect row carries no `kind`: its bytes, and the keys it is in, are
    # the rule-#1001 ones.
    row = leerie._task_contradiction_defect_row(_defect_note())
    assert "kind" not in row
    assert row == {"where": "client.py:1-2", "file": "client.py", "item": 0,
                   "concrete_case": _defect_note()["concrete_case"],
                   "why": _defect_note()["why"]}


def test_the_rounds_base_form_judging_is_handed_the_item_lines_its_commit_changed(
        leerie, tmp_path, monkeypatch):
    """On the real group loop: the round's base-form check (ahead of its
    tests or in the ratchet) hands the task-contradiction judging of each
    case its commit broke the item lines that commit changed — the handed
    guard line, with the ruling — beside any defects. On the old code it
    was handed the group's defects only: nothing, for a group handed only
    an item's lines."""
    from tests.test_shown_probe_contest import PIN_REL
    w = World(leerie, tmp_path)
    _start_guarded(w)
    _lines_only(w)

    async def base_form(st, caps, staging, before, **kw):
        # Against the group's start, the guard's removal breaks the case in
        # its base form.
        text = (staging / "calc.py").read_text()
        fails = [CASE] if kw.get("reach_of") and GUARD not in text else []
        return {"files": [PIN_REL], "unmeasured": [], "unsettled": [],
                "passed": [], "changed": [
                    {"id": c, "file": PIN_REL, "message": "assert 4 == 0",
                     "line": 4} for c in fails]}
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    handed: list[list[tuple]] = []

    async def judged(*a, **kw):
        handed.append([(d.get("kind"), d.get("item"),
                        tuple(c["quote"] for c in d.get("cites") or ()),
                        RULING in str(d.get("why") or ""))
                       for d in kw.get("defects") or ()])
        return 0
    monkeypatch.setattr(leerie, "_task_required_broken_cases", judged)
    w.edits = [lambda w: w.commit({"calc.py": UNGUARDED})] * 3
    rec = w.run(monkeypatch)
    assert _groups(rec)[0]["base_form_changed"] == [CASE]
    assert handed[0] == [("item_lines", 0, (GUARD,), True)]
