"""Every case a re-drive round's commit breaks is weighed against every side
the round was handed before it is given back to the round's worker (DESIGN
§8 *A round's worker sees the existing test cases its commit broke*, *Every
break is weighed against every side the round was handed before it is given
back*; rule 8 *A defect's fix that breaks a pinned case is one question*;
#1336).

Measured on three recorded groups of a target repository (TypeScript): an
item handed on a reading — "no defensive fallback", "remove this unused
export" — named the very code an existing test pinned. The task-contradiction
judge was given the task and the handed solution defects, never the reading,
ruled the case `both_can_hold`, and the broken-case hand-back asked the
worker to keep the case passing: 10 of 10 confined trials restored the code
the item told them to remove. Shown the readings, the judge ruled those
cases `exclusive` 27 of 27 times. And a case a commit broke while it made a
probe pass was never handed back at all: the round was rolled back and its
progress discarded, though handed back the round's worker repaired such
breaks in 16 of 16 trials.

The real `_run_delivery_redrive` over the real git `World`s of
`tests/test_delivery_redrive.py` and `tests/test_contradiction_judge.py`;
stubbed: `claude_p` (implementer and judges), the delivery judge's model
call, and which case the base-form check reports broken. Synthetic text.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_contradiction_judge import (BOTH_CAN_HOLD, Judged,
                                            _fix_and_update_test)
from tests.test_delivery_redrive import World, _git
from tests.test_shown_probe_contest import HONEST, PIN_ID, PROBE_REL, _groups

ITEM = {"item": "a does X without the BUG fallback", "span": "S1",
        "verifiability": "tree"}
TASK = "Make a do X. Remove the BUG fallback from a."
QUOTE = "Remove the BUG fallback from a."
# The line the handed reading cites, and the base line the pinned case
# fails at: the round's fix removes it.
CITED = "export const a = 1; // BUG"
CASE = "src/a.ts :: keeps the BUG fallback"
PLAN = "KEEP-BOTH-PLAN: keep the fallback behind the old input only"


def _world(leerie, tmp_path, monkeypatch, judge, *, repairs: bool = False):
    """Item 0 handed on the judge's reading, which cites `CITED`. The round
    removes it (the item met); its base-form check then reports `CASE`
    broken, failing at line 1 of `src/a.ts` as the base has it. `judge`
    answers the task-contradiction judge from its prompt."""
    w = World(leerie, tmp_path, n_sets=0, items=[ITEM],
              unmet=[{"item_index": 0, "item": ITEM["item"],
                      "evidence": "a still keeps the BUG fallback",
                      "by": ["judge"]}],
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.st.data["task"] = TASK
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "item": ITEM["item"], "verdict": "unmet",
         "by": ["judge"], "judge": {"unmet_parts": [
             {"requirement": "the BUG fallback is removed", "kind": "static",
              "cites": [{"path": "src/a.ts", "line_start": 1, "line_end": 1,
                         "quote": CITED}]}]}}]
    w.st.save()
    w.install(monkeypatch)
    w.judged: list[str] = []
    w.drives: list[dict] = []

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "task_contradiction_judge":
            w.judged.append(kw["user_prompt"])
            return judge(kw["user_prompt"])
        assert (kw.get("sid") or "").startswith("delivery-redrive"), kw
        w.drives.append({"prompt": kw["user_prompt"], "sid": kw["sid"]})
        if len(w.drives) == 1:
            w.write("export const a = 1; // ITEM\n", "remove the fallback")
        elif repairs:
            w.write("export const a = 1; // ITEM BUG\n", "keep both")
        return {"status": "complete", "summary": "done",
                "item_answers": [{"item_key": "0:judge", "answer": "fixed"}]}

    async def fake_judge(task, its, staging, st, caps, models, efforts,
                         phase_label, **kw):
        text = (Path(staging) / "src" / "a.ts").read_text()
        return ([] if "ITEM" in text else
                [{"item_index": 0, "item": ITEM["item"],
                  "evidence": "a still keeps the BUG fallback"}]), 1, None
    real = leerie._base_form_regressions

    async def base_form(st, caps, staging, before, **kw):
        out = await real(st, caps, staging, before, **kw)
        if kw.get("reach_of") and "BUG" not in _git(
                staging, "show", "HEAD:src/a.ts"):
            out["changed"] = [*out["changed"], {
                "id": CASE, "file": "src/a.ts", "line": 1,
                "message": "AssertionError: expected the BUG fallback"}]
        return out
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    return w


def _exclusive_when_the_reading_is_shown(prompt: str) -> dict:
    """The judge as benched: shown the reading that cites the pinned line,
    no implementation keeps the case and meets the item; without it, the
    task's general words leave both standing."""
    if "[item 0], read unmet" in prompt and CITED in prompt:
        return {"same_behaviour": True, "mutually_exclusive": True,
                "task_quote": QUOTE, "term": "", "item_index": 0,
                "explanation": "the item removes what the case pins"}
    return {"same_behaviour": True, "mutually_exclusive": False,
            "task_quote": QUOTE, "term": "BUG", "explanation": PLAN}


def _always_both(prompt: str) -> dict:
    return {"same_behaviour": True, "mutually_exclusive": False,
            "task_quote": QUOTE, "term": "BUG", "explanation": PLAN}


def _group(w) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]


def test_a_break_the_handed_reading_requires_is_never_handed_back(
        leerie, tmp_path, monkeypatch):
    """The judge is shown the item's reading — its unmet part and the line
    it cites — and rules the case `exclusive`: task-required, so the round
    is kept on its fix and nobody is asked to restore the fallback. On the
    old code the judge saw no reading, ruled `both_can_hold`, and the
    worker was handed the case back to make it pass again."""
    w = _world(leerie, tmp_path, monkeypatch,
               _exclusive_when_the_reading_is_shown)
    w.run()
    g = _group(w)
    assert w.judged and all(
        "SIDES THE FIXING ROUND WAS HANDED, WHOSE FIX BROKE THIS CASE:" in p
        and "- reading: a still keeps the BUG fallback" in p
        and f"cites src/a.ts:1-1: {CITED}" in p for p in w.judged)
    [v] = [v for v in w.st.data["task_contradiction_verdicts"]
           if v.get("case") == CASE]
    assert (v["status"], v["item_index"], v["evidence_items"],
            v["evidence_sides"]) == ("exclusive", 0, [0], 1)
    assert "broken_case_reasks" not in g
    assert [d["sid"] for d in w.drives] == ["delivery-redrive-r1-g0"]
    assert not g.get("rolled_back")
    assert w.a_text("HEAD") == "export const a = 1; // ITEM"


def test_a_break_both_sides_can_hold_is_handed_back_naming_the_side(
        leerie, tmp_path, monkeypatch):
    """The judge, shown the reading, still finds one implementation keeps
    both: the case is handed back, once, its note naming what it was
    weighed against and the judge's plan; the worker keeps both and the
    round is kept on that commit."""
    w = _world(leerie, tmp_path, monkeypatch, _always_both, repairs=True)
    w.run()
    g = _group(w)
    assert [d["sid"][:29] for d in w.drives] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-broken"]
    [asked] = g["broken_case_reasks"]
    assert asked["cases"] == [CASE]
    back = w.drives[1]["prompt"]
    assert CASE in back
    assert ("Keep this too: the required items and solution defects this "
            "round was handed — an independent judge found one "
            f"implementation keeps both: {PLAN}") in back
    assert not g.get("rolled_back")
    assert w.a_text("HEAD") == "export const a = 1; // ITEM BUG"


@pytest.mark.usefixtures("pytest_facts")
def test_a_break_a_passing_probe_made_is_handed_back_before_any_swing(
        leerie, tmp_path, monkeypatch):
    """A commit makes item 0's probe pass and breaks a pinned case the
    contradiction judge rules `both_can_hold`. Its worker is handed the case
    back in the round, the probe named beside it; only when it leaves it
    broken is the round rolled back, and the keep-both swing follows as
    before. On the old code the round was rolled back at once."""
    w = Judged(leerie, tmp_path, [BOTH_CAN_HOLD])
    # A hand-back resumes the drive's own session (`_clean_tree_reasker`).
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    # The drive breaks the pin; its untried re-ask and the hand-back change
    # nothing; the swing makes the probe pass again.
    w.edits = [_fix_and_update_test, None, None,
               lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    g1 = _groups(rec)[0]
    [asked] = g1["broken_case_reasks"]
    assert any(PIN_ID in c for c in asked["cases"])
    # The first round's hand-back (a later round that breaks it is handed
    # it back as well).
    back = next(c["prompt"] for c in w.calls
                if "Your commit broke the test case(s) below" in c["prompt"])
    assert (f"Keep this too: required item 0's probe `{PROBE_REL}` — an "
            "independent judge found one implementation keeps both: "
            f"{BOTH_CAN_HOLD['explanation']}") in back
    # Handed back before the round's end: the swing is the next round's.
    assert w.calls.index(next(c for c in w.calls if c["prompt"] == back)) < (
        len(w.calls) - 1)
    assert g1["rolled_back"] is True and g1.get("keep_both_scheduled") == [0]
    assert rec["keep_both_driven"]["keep_both:0"]["attempts"]


@pytest.fixture
def pytest_facts(leerie, monkeypatch):
    from tests.test_contradiction_judge import _facts_for, _placed
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, src, case: _facts_for(Path(src).read_text())))


def test_the_weighed_verdicts_name_each_side_and_set_aside_an_exclusive(
        leerie):
    """The values the hand-back is built from: this group's `both_can_hold`
    contradiction verdicts name the probe or held-out case and the judge's
    plan; a case the round's base-form check found holds beside the round's
    sides (`sides_hold`) names them; another group's verdict names nothing;
    a case any verdict of the group ruled `exclusive` is set aside (a
    conflict)."""
    newv = {"base_form": {"sides_hold": {"t :: c": "TASK-PLAN"}}}
    rec = {"contradiction_verdicts": [
        {"case": "t :: c", "status": "both_can_hold", "round": 2, "group": 1,
         "item_index": 3, "probe_test_file": "p/test_x.py",
         "explanation": "PROBE-PLAN"},
        {"case": "t :: c", "status": "both_can_hold", "round": 2, "group": 0,
         "item_index": 4, "probe_test_file": "p/other.py",
         "explanation": "another group's"},
        {"case": "t :: f", "status": "exclusive", "round": 2, "group": 1,
         "item_index": 3, "probe_test_file": "p/test_x.py"}]}
    keep, exclusive = leerie._redrive_weighed_verdicts(rec, newv, rnd=2, gi=1)
    assert keep == {"t :: c": [
        {"side": "required item 3's probe `p/test_x.py`",
         "explanation": "PROBE-PLAN"},
        {"side": "the required items and solution defects this round was "
                 "handed", "explanation": "TASK-PLAN"}]}
    assert exclusive == {"t :: f"}
    rows = leerie._redrive_open_breaks(
        {"new": ["t :: c", "t :: f"]}, [{"id": "t :: c", "file": "t"}],
        exclusive, keep)
    assert [(r["id"], r["form"], r["weighed"]) for r in rows] == [
        ("t :: c", None, keep["t :: c"])]


def test_a_reading_side_is_shown_with_its_parts_and_a_defect_as_before(
        leerie):
    """`_task_contradiction_side_row`: an item handed on a reading keeps its
    index, the reading and the cited parts; a defect note its typed fields."""
    parts = [{"requirement": "r", "cites": [
        {"path": "a.ts", "line_start": 1, "line_end": 2, "quote": "q"}]}]
    assert leerie._task_contradiction_side_row(
        {"kind": "unmet_item", "item_index": 2, "evidence": "E",
         "parts": parts}) == {"item": 2, "reading": "E", "parts": parts}
    assert leerie._task_contradiction_side_row(
        {"kind": "solution_defect", "where": "a.ts:1", "file": "a.ts",
         "item": 1, "concrete_case": "c", "why_ships_a_defect": "w"}) == {
        "where": "a.ts:1", "file": "a.ts", "item": 1, "concrete_case": "c",
        "why": "w"}


def test_the_side_named_is_the_verdict_this_round_s_check_returned(
        leerie, tmp_path, monkeypatch):
    """A verdict the check reuses from the record is never appended again,
    so the last entry for a case can be another round's, given other sides.
    The side handed back is the one the round's own check returned: the
    cached `both_can_hold` names its plan, the later entry for the same case
    (given other sides) does not, and a case whose verdict was given no
    sides names none."""
    st = leerie.State(tmp_path / "state", "run-c")
    cached = {"case": "t :: c", "status": "both_can_hold",
              "evidence_sides": 2, "explanation": "THIS-ROUND-PLAN",
              "key": "k1"}
    st.data["task_contradiction_verdicts"] = [
        cached, {"case": "t :: c", "status": "both_can_hold",
                 "evidence_sides": 1, "explanation": "LATER-OTHER-SIDES",
                 "key": "k2"}]
    answers = {"t :: c": cached,
               "t :: d": {"case": "t :: d", "status": "both_can_hold",
                          "explanation": "NO-SIDES"}}

    async def verdict(st_, caps, models, efforts, row, **kw):
        return answers[row["id"]]

    monkeypatch.setattr(leerie, "_task_contradiction_verdict", verdict)
    bf = {"base": "b", "after": "a",
          "changed": [{"id": "t :: c", "file": "t"},
                      {"id": "t :: d", "file": "t"}]}
    moved = asyncio.run(leerie._task_required_broken_cases(
        st, {}, {}, {}, bf, "r1g0", sides=[{"kind": "solution_defect"}]))
    assert moved == 0
    assert bf["sides_hold"] == {"t :: c": "THIS-ROUND-PLAN"}
    keep, exclusive = leerie._redrive_weighed_verdicts(
        {}, {"base_form": bf}, rnd=1, gi=0)
    assert keep == {"t :: c": [
        {"side": "the required items and solution defects this round was "
                 "handed", "explanation": "THIS-ROUND-PLAN"}]}
    assert exclusive == set()
