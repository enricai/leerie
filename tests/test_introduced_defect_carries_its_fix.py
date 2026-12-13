"""A solution defect a judgment reports for the first time, in lines a kept
re-drive group's commit wrote, is handed on with that attempt and the cases
it fixed (DESIGN §8 *Delivery re-drive* rule 1 *A defect a kept fix wrote
is handed with that fix*; #980).

Before this rule a defect's history was found by its key alone
(`previous_attempts`, `previous_rollback`), and a defect first reported by
a judgment has a new key. In #980 a kept round fixed a rule that was too
loose by adding a guard; the next judgment cleared that defect and
reported a new one quoting exactly the guard's lines. The next round's note
held the new defect alone: no attempt, and the cleared defect's case was in
no record it read. Its fixer edited the guard, a case an earlier round had
fixed failed again, and the residual defects went 2, 2, 3.

The rule: git blame of a new defect's typed lines on the judged commit
names the commits that wrote them; a kept group whose range holds one
introduced it. Its note carries that group's change to read and the cases
of the defects it was handed that a judgment cleared, as cases that must
keep holding; the re-decision records `introduced_by` for telemetry.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` with the real re-decision inside it.
Real git, State and run repository; only `claude_p` is stubbed (the harness
of `tests/test_redecided_defects_are_redriven.py`).
"""
from __future__ import annotations

import json

from tests.test_defect_standing_from_shipped_tree import _reported, _restamp
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)


def _entry(prompt: str, case: str) -> dict:
    """The typed note entry whose concrete case is `case`."""
    rest = prompt[prompt.index("\n[") + 1:]
    arr, _ = json.JSONDecoder().raw_decode(rest)
    [e] = [x for x in arr if x.get("concrete_case") == case]
    return e


def test_a_defect_in_a_kept_fixs_lines_is_handed_with_that_fix(
        leerie, tmp_path, monkeypatch):
    """#980's shape: round 1 is handed LATE; its kept commit fixes LATE at
    line 1 and, in the same change, writes NEW at line 3. The judgment
    after it clears LATE and reports NEW, a new key. Round 2's NEW entry
    names round 1's real commit range and LATE's case as a case that must
    keep holding."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    def late_fix() -> None:
        # Round 2's note names LATE's case too (as one to keep fixed): the
        # stub fixes only what the checkout still holds.
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts",
                    "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
                    "s2: late fixed, n written")
    wk.fixes[LATE["explanation"]] = late_fix

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    [r1] = rec["rounds"][0]["groups"]
    assert not r1.get("rolled_back") and r1["defects_driven"] == [late_key]
    # The judgment after round 1 cleared LATE and kept its row.
    assert rec["defects_cleared"][late_key]["concrete_case"] == (
        LATE["explanation"])
    assert rec["defects_introduced"][new_key] == [
        {"round": 1, "group": 0, "pre_sha": r1["pre_sha"],
         "post_sha": r1["post_sha"],
         "keep_fixed": [rec["defects_cleared"][late_key]],
         "keep_items": [], "in_round": True}]
    # Telemetry: that re-decision names round 1 as NEW's author.
    first_redecision = next(
        x for x in w.st.data["conformance"]["_redecisions"]
        if new_key in (x.get("new_defects") or []))
    assert first_redecision["introduced_by"] == {
        new_key: [{"round": 1, "group": 0, "keep_items": []}]}

    first, second = wk.redrives()
    assert "INTRODUCED BY" not in first
    entry = _entry(second, NEW["explanation"])
    assert entry["introduced_by"] == [{
        "round": 1, "group": 0,
        "read_it": f"git diff {r1['pre_sha']} {r1['post_sha']}",
        "keep_fixed": [{"where": "src/b.ts:1", "file": "src/b.ts",
                        "concrete_case": LATE["explanation"]}]}]
    assert "INTRODUCED BY: a solution_defect with `introduced_by`" in second
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"



def test_a_cleared_defect_the_author_did_not_answer_fixed_is_no_keep_fixed(
        leerie, tmp_path, monkeypatch):
    """#980's shape, but round 1 answers LATE `not_reproduced` (DESIGN §8
    rule 1 *A fixer answers every defect it is handed, typed*; #979): its
    commit still writes NEW and LATE is still cleared, so round 1 is NEW's
    author, but its change is not one that fixed LATE, and LATE's case is
    not handed on as one it fixed. (An answer that is an attempt: one
    `not_attempted` would hand LATE back untried, #1088.)"""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts",
                    "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
                    "s2: late fixed, n written")
    wk.fixes[LATE["explanation"]] = late_fix
    wk.answer[LATE["explanation"]] = "not_reproduced"

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    [r1] = rec["rounds"][0]["groups"]
    assert r1["defect_answers"][late_key]["answer"] == "not_reproduced"
    assert rec["defects_cleared"][late_key]["concrete_case"] == (
        LATE["explanation"])
    assert rec["defects_introduced"][new_key] == [
        {"round": 1, "group": 0, "pre_sha": r1["pre_sha"],
         "post_sha": r1["post_sha"], "keep_fixed": [],
         "keep_items": [], "in_round": True}]
    # The first note to carry NEW (LATE, left untried, is handed back
    # first: #1088).
    entry = _entry(next(p for p in wk.redrives()
                        if NEW["explanation"] in p), NEW["explanation"])
    assert entry["introduced_by"] == [{
        "round": 1, "group": 0,
        "read_it": f"git diff {r1['pre_sha']} {r1['post_sha']}",
        "keep_fixed": []}]

def test_a_new_defect_in_lines_no_group_wrote_carries_none(
        leerie, tmp_path, monkeypatch):
    """Round 1 fixes LATE and leaves the rest of the file as the pass wrote
    it; the review then finds NEW in a line the pass wrote. No kept group
    wrote it, so its note names no author."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    # A step after the first review, before the pass, writes NEW's line, so
    # the review of a later tree is the first to read it (DESIGN §9 *A
    # review made again on a later tree judges only code that changed*;
    # #1148).
    _commit(w, "src/b.ts", "\n".join([LATE["quote"], FILLER, NEW["quote"]])
            + "\n", "later step")
    _restamp(w)
    wk.fixes[LATE["explanation"]] = lambda: _commit(
        w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
        "s2: late fixed")

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    new_key = leerie._solution_defect_key(_reported(NEW))
    redecided = w.st.data["conformance"]["_redecisions"]
    assert any(new_key in (x.get("new_defects") or []) for x in redecided)
    assert all(x.get("introduced_by") == {} for x in redecided
               if "error" not in x)
    assert new_key not in (rec.get("defects_introduced") or {})
    second = wk.redrives()[-1]
    assert "introduced_by" not in _entry(second, NEW["explanation"])
    assert "INTRODUCED BY" not in second


def test_a_rolled_back_author_is_not_shown(leerie):
    """A group rolled back since the judgment is no author: its lines are
    gone from the tree."""
    made = {"round": 1, "group": 0, "pre_sha": "a1", "post_sha": "b1",
            "keep_fixed": []}
    rec = {"rounds": [{"round": 1, "groups": [
        {"group": 0, "pre_sha": "a1", "post_sha": "b1"}]}],
        "defects_introduced": {"k": [made]}}
    assert leerie._redrive_defect_introducers(rec, "k") == [made]
    rec["rounds"][0]["groups"][0]["rolled_back"] = True
    assert leerie._redrive_defect_introducers(rec, "k") == []
    assert leerie._redrive_defect_introducers(rec, "other") == []
