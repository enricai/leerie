"""A solution defect located in a test the run wrote is a question about that
test, decided before it is handed (DESIGN §8 *A note located in a test the
run wrote is a question about that test*; #1108).

A run of leerie on its own repository (0.113.261 → 0.113.267): the task
forbade running the test runner; a kept re-drive round removed a launcher
literal a run-written test pinned, and the shipping-tree re-decision then
reported, at that test's line, that the test fails against the run's own
launcher. The defect was handed three times; every fixer answered
`not_attempted` ("the fix belongs in the stale test, which this round may
not edit"), and a round that did edit the test was rolled back as a change to
a test the run added. No measurement ever saw the case fail, so the
run-case intent question (#753/#901) was never asked, and the run ran out of
budget on the one defect no round could close.

The run-path tests drive the real `_run_delivery_redrive` on the #753 World
(`tests/test_redrive_solution_defect_outranks_run_test.py`): real git, the
real re-decision, the real group loop, the real added-test rule and
rollback. Stubbed: `claude_p` (implementer, intent resolver) and the
ratchet's failing-test IDs. No measurement reports the run's test failing —
the forbidden-runner shape. Synthetic text.
"""
from __future__ import annotations

import json

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_redrive_solution_defect_outranks_run_test import (
    DEFECT, RUN_OLD, RUN_REL, _defect_world)

RUN_NEW = "// asserts the per-repository skip\n"
STALE = {"kind": "finding_unanswered", "where": f"{RUN_REL}:1",
         "file": RUN_REL, "line": 1,
         "concrete_case": "the test pins a skip literal the launcher no "
                          "longer has",
         "why_ships_a_defect": "the run's own test fails against its code"}
BREACH = f"{RUN_REL} (a test this run added)"
UNSETTLED = {"task_asks": "none", "base_has_it": True,
             "decision": "cannot tell.", "answer": "no",
             "status": "unsettled",
             "evidence": [{"source": "task", "quote": "fix it",
                           "locator": "task.md"}]}


def _world(leerie, tmp_path, monkeypatch, defect: dict, answer: str):
    w = _defect_world(leerie, tmp_path, monkeypatch, answer=answer)
    w.st.data["conformance"]["_final"]["residual_defects"] = [dict(defect)]
    w.st.save()
    w.key = leerie._solution_defect_key(defect)
    return w


def _rewrite(w) -> None:
    (w.staging / RUN_REL).write_text(RUN_NEW)
    _git(w.staging, "commit", "-qam", "the run's test asserts the new code")


def _first(w) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]


def _implementer_prompts(w) -> list[str]:
    return [c["prompt"] for c in w.calls if "DELIVERY RE-DRIVE" in c["prompt"]]


def _run_test_questions(w) -> list[dict]:
    return [r for r in w.resolved
            if "located at line 1 of `src/parse.test.ts`" in r["user_prompt"]]


def test_yes_licenses_the_cited_lines_and_the_round_is_kept(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: the defect's typed location is the run's own test
    and no measurement sees it fail. The intent resolver is asked about the
    cited lines, answers yes, the group rewrites them, and the round is
    kept with the test changed. On main the round was rolled back as a
    change to a test the run added, and no question was asked."""
    w = _world(leerie, tmp_path, monkeypatch, STALE, "yes")
    w.edits = [_rewrite]
    w.run()
    g = _first(w)
    assert g["notes"] == ["solution_defect"]
    assert g["added_test_breach"] == []
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["defects_driven"] == [w.key]
    assert _git(w.staging, "show", f"{g['post_sha']}:{RUN_REL}") == \
        RUN_NEW.rstrip()
    # Asked by reading: the defect in words, the cited line's text, before
    # the group was handed it.
    q = _run_test_questions(w)[0]
    assert STALE["concrete_case"] in q["user_prompt"]
    assert RUN_OLD.rstrip() in q["user_prompt"]
    assert "this run itself wrote earlier" in q["user_prompt"]
    qid = next(k for k in w.st.data["intent_questions"]
               if k.startswith("intent-run-test-defect-"))
    ctx = w.st.data["intent_questions"][qid]["context"]
    assert (ctx["defect"], ctx["file"], ctx["start_line"], ctx["end_line"]) \
        == (w.key, RUN_REL, 1, 1)
    # The group's note hands the decided lines, and lifts the ban on them.
    note = _implementer_prompts(w)[0]
    assert '"decision": "change_to_agree"' in note
    assert "RUN-WRITTEN TEST LINES:" in note
    assert ("where an entry's `run_test` is `change_to_agree`, its lines "
            "of such a file are the code at fault") in note


def test_no_hands_the_defect_with_the_test_as_its_contract(
        leerie, tmp_path, monkeypatch):
    """`no`: the run's test asserts what the task requires. The defect is
    handed as a fix to the code, with no licence: a round that rewrites the
    test is still rolled back."""
    w = _world(leerie, tmp_path, monkeypatch, STALE, "no")
    w.edits = [_rewrite]
    w.run()
    g = _first(w)
    assert g["added_test_breach"] == [BREACH]
    assert g["rolled_back"] is True
    note = _implementer_prompts(w)[0]
    assert '"decision": "keep_what_it_asserts"' in note
    assert "where an entry's `run_test` is `change_to_agree`" not in note
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_OLD.rstrip()


def test_an_open_question_hands_the_defect_to_no_group(
        leerie, tmp_path, monkeypatch):
    """Unsettled: the question goes to the operator (unattended, the run
    exits `EXIT_NEEDS_ANSWERS`), and no fixer is handed a defect no round
    may close."""
    w = _world(leerie, tmp_path, monkeypatch, STALE, "yes")
    prev = leerie.claude_p

    async def cp(**kw):
        if kw["schema_key"] == "intent_resolver":
            w.resolved.append(kw)
            return dict(UNSETTLED)
        return await prev(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    with pytest.raises(SystemExit) as ex:
        w.run()
    assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
    assert _implementer_prompts(w) == []
    [qid] = [k for k in w.st.data["intent_questions"]
             if k.startswith("intent-run-test-defect-")]
    assert leerie._intent_decision(w.st, qid) is None
    assert w.st.data["intent_questions"][qid]["context"]["file"] == RUN_REL
    # The answer is the operator's: one question, asked once.
    assert len(_run_test_questions(w)) == 1


def test_a_question_left_open_hands_the_defect_to_no_group(
        leerie, tmp_path, monkeypatch):
    """Asked and still open — an operator at a terminal who answered
    neither yes nor no: the defect is recorded undecided and handed to no
    group, never as a defect no round may close."""
    w = _world(leerie, tmp_path, monkeypatch, STALE, "yes")
    prev = leerie.claude_p

    async def cp(**kw):
        if kw["schema_key"] == "intent_resolver":
            w.resolved.append(kw)
            return dict(UNSETTLED)
        return await prev(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions",
                        lambda st: None)
    w.edits = [_rewrite]
    w.run()
    assert _implementer_prompts(w) == []
    rt = w.st.data["delivery_redrive"]["run_test_notes"][w.key]
    assert (rt["file"], rt["intent_decision"]) == (RUN_REL, None)
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_OLD.rstrip()


def test_a_fixer_naming_run_test_lines_gets_them_decided(
        leerie, tmp_path, monkeypatch):
    """A defect located in the code whose fixer finds the fault in the run's
    test answers `in_run_test` with the lines. Its rewrite of them, made
    before any decision, is rolled back as a change to a test the run
    added; the answer is no attempt, and before the defect is handed again
    the same question is asked of those lines, whose `yes` lets the next
    round's group rewrite them and be kept."""
    w = _world(leerie, tmp_path, monkeypatch, DEFECT, "yes")
    w.caps["subtask_redrive_rounds"] = 5
    prev = leerie.claude_p

    async def cp(**kw):
        out = await prev(**kw)
        # Round 1's fixers (the defect reaches both groups) name the lines.
        if (kw["schema_key"] == "implementer"
                and "DELIVERY RE-DRIVE (round 1)" in kw["user_prompt"]):
            out = {**out, "defect_answers": [
                {"defect_key": w.key, "answer": "in_run_test",
                 "test_file": RUN_REL, "start_line": 1}]}
        return out
    monkeypatch.setattr(leerie, "claude_p", cp)
    w.edits = [_rewrite] * 3
    w.run()
    rounds = w.st.data["delivery_redrive"]["rounds"]
    for g0 in rounds[0]["groups"]:
        assert g0["defect_answers"][w.key] == {
            "answer": "in_run_test", "test_file": RUN_REL, "start_line": 1,
            "end_line": 1}
        assert g0["rolled_back"] is True
        assert g0["added_test_breach"] == [BREACH]
    # Not asked before the fixer named the lines; asked once after.
    assert len(_run_test_questions(w)) == 1
    prompts = _implementer_prompts(w)
    assert '"decision": "change_to_agree"' not in prompts[0]
    assert '"decision": "change_to_agree"' in prompts[-1]
    g = rounds[1]["groups"][0]
    assert g["added_test_breach"] == []
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert _git(w.staging, "show", f"{g['post_sha']}:{RUN_REL}") == \
        RUN_NEW.rstrip()


def _repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    (r / "src").mkdir()
    (r / "src/a.ts").write_text("export const a = 1;\n")
    (r / "src/old.test.ts").write_text("// base test\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / RUN_REL).write_text("one\ntwo\nthree\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "run's test")
    return r, base, _git(r, "rev-parse", "HEAD")


def test_the_site_is_a_test_the_run_added_only(leerie, tmp_path):
    r, base, head = _repo(tmp_path)
    f = leerie._redrive_run_test_site
    assert f(r, base, head, RUN_REL, 2, 3) == {
        "file": RUN_REL, "start_line": 2, "end_line": 3,
        "text": "two\nthree"}
    assert f(r, base, head, "./" + RUN_REL, 2, 1) == {
        "file": RUN_REL, "start_line": 2, "end_line": 2, "text": "two"}
    # The lines are those a question shows: cut at the file's end, none
    # past it (#1471).
    assert f(r, base, head, RUN_REL, 2, 100000) == {
        "file": RUN_REL, "start_line": 2, "end_line": 3,
        "text": "two\nthree"}
    assert f(r, base, head, RUN_REL, 4, 9) is None
    # The base had it; not a test; no line; no base.
    assert f(r, base, head, "src/old.test.ts", 1, 1) is None
    assert f(r, base, head, "src/a.ts", 1, 1) is None
    assert f(r, base, head, RUN_REL, None, None) is None
    assert f(r, base, head, RUN_REL, True, None) is None
    assert f(r, "", head, RUN_REL, 1, 1) is None


def test_the_licence_reads_a_change_to_agree_defect_only(leerie, tmp_path):
    r, _base, pre = _repo(tmp_path)
    (r / RUN_REL).write_text("one\nTWO\nthree\n")
    _git(r, "commit", "-qam", "line 2")
    post = _git(r, "rev-parse", "HEAD")
    f = leerie._redrive_located_test_licence

    def note(decision, lo=2, hi=2):
        return {"kind": "solution_defect", "key": "k",
                "run_test": {"file": RUN_REL, "start_line": lo,
                             "end_line": hi, "decision": decision}}
    assert f(r, pre, post, [note("change_to_agree")]) == [RUN_REL]
    assert f(r, pre, post, [note("keep_what_it_asserts")]) == []
    assert f(r, pre, post, [note("change_to_agree", 3, 3)]) == []
    assert f(r, pre, post, [{"kind": "solution_defect", "key": "k"}]) == []


def test_an_in_run_test_answer_keeps_its_lines_or_is_dropped(leerie):
    live = [{"kind": "solution_defect", "key": "k1"},
            {"kind": "solution_defect", "key": "k2"},
            {"kind": "solution_defect", "key": "k3"}]
    raw = [{"defect_key": "k1", "answer": "in_run_test",
            "test_file": "./" + RUN_REL, "start_line": 4, "end_line": 9,
            "quote": "x"},
           {"defect_key": "k2", "answer": "in_run_test"},
           {"defect_key": "k3", "answer": "in_run_test",
            "test_file": RUN_REL, "start_line": 5, "end_line": 2}]
    assert leerie._redrive_defect_answers(raw, live) == {
        "k1": {"answer": "in_run_test", "quote": "x", "test_file": RUN_REL,
               "start_line": 4, "end_line": 9},
        "k3": {"answer": "in_run_test", "test_file": RUN_REL,
               "start_line": 5, "end_line": 5}}
    assert "in_run_test" in leerie.REDRIVE_DEFECT_ANSWERS
    assert "in_run_test" not in leerie.REDRIVE_DEFECT_CLAIMS


def test_the_note_lets_a_re_decision_s_edit_of_decided_lines_be_taken(leerie):
    """A `change_to_agree` defect's `redecision_changes` candidate may be
    taken for those lines too; with no decided `run_test` the candidate's
    test edit is still left out, and no RUN-WRITTEN TEST LINES section."""
    note = {"kind": "solution_defect", "key": "solution-defect-k",
            "defect_kind": "finding_unanswered", "where": f"{RUN_REL}:1",
            "file": RUN_REL, "concrete_case": "stale", "why": "fails",
            "exercised": [],
            "redecision_changes": [{"pre_sha": "a", "commit": "b",
                                    "reported_fixed": True}],
            "run_test": {"file": RUN_REL, "start_line": 1, "end_line": 1,
                         "intent_qid": "q", "decision": "change_to_agree"}}

    def text(n):
        return leerie._redrive_note([n], rnd=1, merged=[], held_names=[],
                                    defect_shape="", selfcheck=None)
    took = ("but its edit of the lines a `run_test` entry decided "
            "`change_to_agree` names, which you may take too")
    t = text(note)
    assert took in t and "RUN-WRITTEN TEST LINES:" in t
    shown, _ = json.JSONDecoder().raw_decode(t, t.index("\n[") + 1)
    assert [e.get("run_test") for e in shown] == [
        {"test_file": RUN_REL, "start_line": 1, "end_line": 1,
         "decision": "change_to_agree"}]
    bare = {k: v for k, v in note.items() if k != "run_test"}
    t = text(bare)
    assert "take its production change only" in t
    assert "RUN-WRITTEN TEST LINES:" not in t
    assert "where an entry's `run_test` is `change_to_agree`" not in t
