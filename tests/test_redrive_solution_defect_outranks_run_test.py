"""A solution defect the latest judgment found outranks a test the run wrote
(DESIGN §8 *Delivery re-drive* rule 4, *A solution defect the latest
judgment found outranks a test the run wrote*; #753).

A target repository's run (leerie 0.113.113): the run wrote a test pinning
the exact value a parser returned. The conformance, decided again on the
tree that ships, found the parser wrong on an input naming its parts in the
other order. The group handed that `solution_defect` fixed the parser; the
run's own case asserting the old value was its one new failure, so it was
rolled back ("1 test(s) newly fail"), and a fix that also changed the run's
test was rolled back as a change to a test the run added. No fix the defect
admits could be kept, and the next group's note called the run's case an
existing test to keep passing.

Now the defects a group was handed are sides of #750's rule
(`_redrive_judged_run_cases`): each run-written case its commit broke goes
to the intent resolver with the defects and every required item, and only
an all-`yes` answer lets the group's implementer change those cases in a
same-round follow-up, whose commit is measured from the start.

The re-drive tests drive the real `_run_delivery_redrive` on the base-form
World (`tests/test_base_form_redrive.py`) with no base-form case and one
residual defect in `src/a.ts`: real git, the real group loop, break
classification, licence, follow-up, clean-tree gate, added-test rule and
rollback. Stubbed: `claude_p` (implementer, intent resolver) and the
ratchet's failing-test IDs (`_ratchet_exec` reports the run's case new while
it asserts the OLD value and `src/a.ts` carries the defect's fix).
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import _world
from tests.test_redrive_base_form_outranks_run_test import (
    CASE_A, _resolver, _verdict)

RUN_REL = "src/parse.test.ts"
RUN_CASE = f"{RUN_REL} :: composes month and year"
RUN_OLD = "// asserts OLD\n"
RUN_NEW = "// asserts the value the fix gives\n"
DEFECT = {"kind": "wrong_selector", "where": "src/a.ts:1",
          "concrete_case": "a step naming year before month types 20/2001",
          "why_ships_a_defect": "the group's parts are read in a fixed order"}


def _defect_world(leerie, tmp_path, monkeypatch, *, answer: str = "yes"):
    """Base-form World with no base-form case, one residual solution defect
    in `src/a.ts` (the final conformance's), and a test the run itself
    wrote, `src/parse.test.ts`, whose case fails once `src/a.ts` carries the
    defect's fix (FIXED) while the test still asserts the OLD value — the
    #753 shape."""
    w = _world(leerie, tmp_path, monkeypatch, cases=())
    # Its implementer works on the defect it is handed, so it answers it
    # (DESIGN §8 rule 1 *Handing a round a target is not attempting it*).
    w.defect_answer = "fixed"
    w.st.data["conformance"] = {"_final": {
        "result": None, "warnings": [], "blocked": False,
        "residual_defects": [dict(DEFECT)]}}
    (w.staging / RUN_REL).write_text(RUN_OLD)
    _git(w.staging, "add", RUN_REL)
    _git(w.staging, "commit", "-qm", "the run's own test")
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    w.st.save()
    inner = leerie._ratchet_exec

    async def exec_(st, caps, staging, pre_sha, before, after, **kw):
        out = await inner(st, caps, staging, pre_sha, before, after, **kw)
        a = _git(staging, "show", "HEAD:src/a.ts")
        t = _git(staging, "show", f"HEAD:{RUN_REL}")
        if "OLD" in t and "FIXED" in a:
            out.update(new=[RUN_CASE], files={RUN_CASE: RUN_REL},
                       unmeasured=False)
        return out
    monkeypatch.setattr(leerie, "_ratchet_exec", exec_)
    w.resolved: list[dict] = []
    prev = leerie.claude_p

    async def cp(**kw):
        if kw["schema_key"] == "intent_resolver":
            w.resolved.append(kw)
            return _resolver(answer)
        return await prev(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    w.key = leerie._solution_defect_key(DEFECT)
    return w


def _fix(w) -> None:
    w.write("export const a = 1; // FIXED\n")


def _agree(w) -> None:
    (w.staging / RUN_REL).write_text(RUN_NEW)
    _git(w.staging, "commit", "-qam", "the run's test agrees with the fix")


def _group(w, i: int = 0) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][i]["groups"][0]


def test_the_run_test_changes_and_the_defect_fix_is_kept(
        leerie, tmp_path, monkeypatch):
    """#753's shape: the group handed the defect fixes it and breaks only
    the run's own case. The resolver is asked (with the defect's case and
    where), says yes, the implementer changes the run's case in the same
    round, and that commit is measured: kept, the defect driven, the run's
    test changed. On main the round was rolled back "1 test(s) newly
    fail"."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix, _agree]
    w.run()
    g = _group(w)
    assert g["notes"] == ["solution_defect"]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["new_failures"] == []
    ch = g["run_test_change"]
    assert (ch["cases"], ch["files"], ch["defects"]) == (
        [RUN_CASE], [RUN_REL], [w.key])
    assert "base_cases" not in ch
    assert "void" not in ch and ch["post_sha"] == g["post_sha"]
    # The resolver was asked about the run's case against the defect.
    [r] = w.resolved
    q = r["user_prompt"]
    assert RUN_CASE in q and "this run itself wrote earlier" in q
    assert DEFECT["concrete_case"] in q and "src/a.ts:1" in q
    assert DEFECT["why_ships_a_defect"] in q
    assert "existing test cases" not in q
    [qid] = list(w.st.data["intent_questions"])
    assert qid.startswith("intent-run-case-")
    assert w.st.data["intent_questions"][qid]["context"]["defects"] == [w.key]
    # The follow-up: the same group's implementer, told which case to
    # change and the defect whose fix outranks it.
    assert len(w.calls) == 2
    note = w.calls[1]["prompt"]
    assert "SAME-ROUND FOLLOW-UP" in note
    assert RUN_CASE in note and DEFECT["concrete_case"] in note
    assert "do not restore the defective behaviour" in note
    assert "existing test cases" not in note
    # What ships: the defect's fix and the run's test changed to agree.
    assert "FIXED" in w.a_text("HEAD")
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_NEW.rstrip()
    assert w.st.data["delivery_redrive"]["defects_driven"] == [w.key]


def test_a_resolver_no_hands_the_case_back_and_names_the_run_s_test(
        leerie, tmp_path, monkeypatch):
    """The run's case asserts what the task requires: the licence is to
    keep it (DESIGN §8 *A run-written case the sides keep is handed back,
    not a veto*, #901), so the same worker is handed it in the round. Its
    follow-up changes nothing here: the round rolls back, and the case is
    still read as the run's own — the next group is never told to keep it
    passing as an existing test (on main it was)."""
    w = _defect_world(leerie, tmp_path, monkeypatch, answer="no")
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [_fix, None, _fix, None, _fix, None]
    w.run()
    g = _group(w)
    assert len(w.resolved) == 1
    assert g["rolled_back"]
    assert g["run_test_change"]["kept_cases"] == {RUN_CASE: RUN_REL}
    assert g["run_test_change"].get("no_change")
    assert g["rollback_reason"] == f"1 test(s) newly fail: {RUN_CASE}"
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    [n] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
           if n["key"] == RUN_CASE]
    assert "this run itself wrote earlier" in n["detail"]
    assert "Keep it passing" not in n["detail"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_follow_up_that_leaves_the_run_case_red_rolls_back(
        leerie, tmp_path, monkeypatch):
    """Licensed, but the follow-up changes nothing: still a new failure, the
    round rolls back, and the next attempt is told the run's case asserts
    what the defect's fix changes and must change."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix, None] + [_fix] * 4
    w.run()
    g = _group(w)
    assert g["rolled_back"] and g["run_test_change"].get("no_change")
    [n] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
           if n["key"] == RUN_CASE]
    assert "the fix of these solution defects" in n["detail"]
    assert w.key in n["detail"]
    assert "do not restore the defective behaviour" in n["detail"]
    assert "existing test cases" not in n["detail"]
    assert "Keep it passing" not in n["detail"]


def test_the_judged_sides_conditions(leerie):
    """A handed defect is a side on its own; the other conditions are
    #750's, unchanged."""
    st = type("S", (), {})()
    st.data = {"task_contradiction_verdicts": [_verdict()]}
    run = {"id": RUN_CASE, "file": RUN_REL, "rev": "r", "form": "run"}
    other = "src/b.test.ts :: an existing test"
    note = {"kind": "solution_defect", "key": "solution-defect-k"}
    f = leerie._redrive_judged_run_cases
    cases, kept, defects = f(st, {"new": [RUN_CASE]}, [], [run], [],
                             [note])
    assert ([c["id"] for c in cases], kept, defects) == (
        [RUN_CASE], [], [note])
    # Both kinds of side together.
    cases, kept, defects = f(st, {"new": [RUN_CASE]}, [CASE_A], [run], [],
                             [note])
    assert ([v["case"] for v in kept], defects) == ([CASE_A], [note])
    # No side at all; another existing test newly failing; a base-form
    # change left; held-out material committed; a defect with no key is no
    # side.
    assert f(st, {"new": [RUN_CASE]}, [], [run], []) == ([], [], [])
    assert f(st, {"new": [RUN_CASE, other]}, [], [
        run, {"id": other, "file": "src/b.test.ts"}], [], [note]) == (
        [], [], [])
    assert f(st, {"new": [RUN_CASE], "base_form_changed": [other]}, [],
             [run], [], [note]) == ([], [], [])
    assert f(st, {"new": [RUN_CASE]}, [], [run], ["src/held.test.ts"],
             [note]) == ([], [], [])
    # A restored case with no `both_can_hold` verdict is a side all the
    # same, beside the defect (#998).
    nov = "src/a.test.ts :: other"
    cases, kept, defects = f(st, {"new": [RUN_CASE]}, [nov], [run], [],
                             [note])
    assert ([c["id"] for c in cases], kept, defects) == (
        [RUN_CASE], [{"case": nov}], [note])
    assert f(st, {"new": [RUN_CASE]}, [], [run], [],
             [{"kind": "solution_defect"}]) == ([], [], [])


def test_the_question_and_note_carry_both_kinds_of_side(leerie):
    run = {"id": RUN_CASE, "file": RUN_REL, "rev": "r", "form": "run"}
    d = {"key": "solution-defect-k", "defect_kind": "wrong_selector",
         "where": "src/a.ts:1", "concrete_case": DEFECT["concrete_case"],
         "why": DEFECT["why_ships_a_defect"]}
    q = leerie._redrive_judged_run_question(run, [_verdict()], [d], ["x"])
    assert CASE_A in q and DEFECT["concrete_case"] in q
    assert "[wrong_selector] at `src/a.ts:1`" in q
    assert "derive the companion when the file is read back" in q
    assert '(0) "x"' in q and "agree with both" in q
    lic = {"base_cases": [CASE_A], "defects": [d["key"]], "file": RUN_REL}
    note = leerie._redrive_judged_run_note([(RUN_CASE, lic)],
                                           {RUN_CASE: RUN_REL}, [d])
    assert CASE_A in note and DEFECT["concrete_case"] in note
    assert "the existing test and the defects' fix" in note
    assert note.endswith("do not leave these cases failing, and do not "
                         "break the existing cases again or restore the "
                         "defective behaviour.")
