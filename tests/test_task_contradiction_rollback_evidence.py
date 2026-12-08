"""A keep-both round the required items rolled back is evidence about the
case (DESIGN §8 *A keep-both round the required items rolled back is evidence
about the case*; issue #839).

A run broke an existing case in its base form. The task-contradiction judge
said `both_can_hold`, so the re-drive built the implementation that keeps the
case. On the round's commit the case passed as written, and the delivery
ratchet rolled the round back because its judge confirmed a required item
unmet: "no defensive-coding workaround", citing the very fallback that kept
the case. Before this rule nothing kept that result, and the final check
reused the cached `both_can_hold`. The case was a regression no round could
fix, and the run ended `unconverged`.

The real path here: the real `_check_existing_behaviour` (real git, real
pytest, the case measured in its base form), the real
`_redrive_base_form_notes` / `_redrive_base_form_attempt` /
`_redrive_base_form_settled` on the re-drive record, reading the
ratchet judge's `unmet` record (its parts with verified citations), and the
real `_pr_tracked_test_lines`. Only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_task_contradiction_judge import (
    REWRITTEN_500, RETRY_500, TASK, Judge, World, _names)

CONSTRAINT = "Fix the root cause with no defensive-coding workaround."
TASK_C = TASK + " " + CONSTRAINT
CASE = "test_does_not_retry_a_500"
FALLBACK_CITE = {"path": "client.py", "line_start": 2, "line_end": 3,
                 "quote": "if getattr(status, 'legacy', False):"}
UNMET_PARTS = [{"requirement": "no fallback branch for test-only inputs",
                "cites": [FALLBACK_CITE]}]


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def _world(leerie, tmp_path) -> World:
    w = World(leerie, tmp_path, task=TASK_C)
    w.st.data["required_items"] = [
        {"item": "Retry every request that fails with a 5xx status"},
        {"item": "Keep never retrying a 4xx status"},
        {"item": "Fix the root cause with no defensive-coding workaround"}]
    w.st.save()
    # The wave retries a 500 and rewrites the case that pinned the old
    # behaviour: its base form fails on the run's tree.
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500})
    return w


def _both_can_hold(prompt: str) -> dict:
    return {"same_behaviour": True, "mutually_exclusive": False,
            "task_quote": TASK.split(". ")[0] + ".", "term": "retry",
            "explanation": "a branch on the input keeps both"}


def _exclusive_on(item_index: int):
    def answer(prompt: str) -> dict:
        if "ROUNDS THAT KEPT THIS CASE AND WERE ROLLED BACK" not in prompt:
            return _both_can_hold(prompt)
        return {"same_behaviour": True, "mutually_exclusive": True,
                "task_quote": CONSTRAINT, "term": "", "item_index":
                item_index,
                "explanation": "keeping the case needs the fallback the "
                               "item forbids"}
    return answer


def _rolled_back_round(leerie, w, ge_extra: dict) -> str:
    """One re-drive base-form attempt over the case's note, rolled back:
    the real attempt/settle record on `delivery_redrive`."""
    rec = w.st.data.setdefault("delivery_redrive", {})
    notes = asyncio.run(leerie._redrive_base_form_notes(w.st, w.staging))
    (note,) = notes
    (cid,) = [c for c in note["cases"] if c.endswith(CASE)]
    leerie._redrive_base_form_attempt(rec, notes, rnd=1, group=0,
                                      model="sonnet", effort="low")
    ge = {"rolled_back": True, "rollback_reason": "regressed a previously "
          "met required item", "base_form_fixed": [cid], **ge_extra}
    leerie._redrive_base_form_settled(rec, notes, ge)
    w.st.save()
    return cid


def _regressed(items=(2,), confirmed=(2,), parts=None) -> dict:
    return {"ratchet_regressed": list(items), "ratchet": {
        "regressed": list(items), "judge": {
            "confirmed": list(confirmed),
            "unmet": {"2": {"parts": UNMET_PARTS if parts is None
                            else parts, "evidence": "a fallback"}}}}}


def test_a_rolled_back_keep_both_round_is_judged_again_and_moves_the_case(
        leerie, tmp_path, monkeypatch):
    """The value that matters: after a rollback on a required item the round
    made unmet, the check of the tree that ships asks the judge again with
    that evidence, and its `exclusive` on that item moves the case to
    `task_required`. On the old code the cached `both_can_hold` was reused,
    no call was made, and the case stayed a regression."""
    w = _world(leerie, tmp_path)
    judge = Judge(leerie, _exclusive_on(2))
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    assert _names(rec["changed"]) == [CASE]
    assert len(judge.calls) == 1
    cid = _rolled_back_round(leerie, w, _regressed())
    attempt = w.st.data["delivery_redrive"]["base_form_driven"][
        "base-form:tests/test_client.py"]["attempts"][-1]
    assert attempt["held"] == [cid]
    assert attempt["unmet"] == [{"item_index": 2, "parts": UNMET_PARTS}]
    # The tree that ships (a later commit; the case still fails).
    w.commit({"parse.py": "def clean(s):\n    return s.strip()\n\n# r\n"},
             "round")
    rec = w.check()
    assert len(judge.calls) == 2
    call = judge.calls[1]
    assert "ROUNDS THAT KEPT THIS CASE AND WERE ROLLED BACK" in (
        call["user_prompt"])
    assert ("- unmet: no fallback branch for test-only inputs"
            in call["user_prompt"])
    assert ("cites client.py:2-3: if getattr(status, 'legacy', False):"
            in call["user_prompt"])
    assert call["system_prompt"] == (
        leerie._load_prompt("task_contradiction_judge") + "\n\n"
        + leerie._load_prompt("_task_contradiction_evidence"))
    assert rec["changed"] == []
    assert _names(rec["task_required"]) == [CASE]
    (row,) = rec["task_required"]
    assert (row["task_quote"], row["item_index"],
            row["evidence_rounds"]) == (CONSTRAINT, 2, ["r1g0"])
    w.st.data["tracked_test_report"] = {"files": [
        {"file": "tests/test_client.py", "assertions_removed": []}]}
    lines = "\n".join(leerie._pr_tracked_test_lines(w.st.data))
    assert ("and the task says `" + CONSTRAINT + "` — re-drive round(s) "
            "r1g0 kept it passing and were rolled back on required item 2"
            in lines)
    v = w.st.data["task_contradiction_verdicts"][-1]
    assert (v["status"], v["item_index"], v["evidence_items"],
            v["evidence_rounds"]) == ("exclusive", 2, [2], ["r1g0"])


def test_without_evidence_the_benched_question_is_reused(leerie, tmp_path,
                                                         monkeypatch):
    """A rollback on anything but a judge-cited required item (here a merge
    check) is no evidence about the case: the cached verdict stands, no call
    is made, and the benched prompt alone was sent."""
    w = _world(leerie, tmp_path)
    judge = Judge(leerie, _exclusive_on(2))
    monkeypatch.setattr(leerie, "claude_p", judge)
    w.check()
    assert judge.calls[0]["system_prompt"] == leerie._load_prompt(
        "task_contradiction_judge")
    assert "ROUNDS THAT KEPT" not in judge.calls[0]["user_prompt"]
    _rolled_back_round(leerie, w, {"merge_checks_broke": ["lint"]})
    w.commit({"parse.py": "def clean(s):\n    return s.strip()\n\n# r\n"},
             "round")
    rec = w.check()
    assert len(judge.calls) == 1
    assert _names(rec["changed"]) == [CASE]


def test_an_item_the_evidence_does_not_name_needs_the_term_tie(
        leerie, tmp_path, monkeypatch):
    """`item_index` ties the case only to an item a rolled-back round that
    kept it regressed; naming another item leaves the term check, which a
    constraint sentence fails, so the case stays a regression."""
    w = _world(leerie, tmp_path)
    judge = Judge(leerie, _exclusive_on(0))
    monkeypatch.setattr(leerie, "claude_p", judge)
    w.check()
    _rolled_back_round(leerie, w, _regressed())
    w.commit({"parse.py": "def clean(s):\n    return s.strip()\n\n# r\n"},
             "round")
    rec = w.check()
    assert len(judge.calls) == 2
    assert _names(rec["changed"]) == [CASE]
    v = w.st.data["task_contradiction_verdicts"][-1]
    assert v["status"] == "unsettled"
    assert v["failures"] == ["no term ('')"]


def test_only_judge_cited_regressed_items_are_evidence(leerie):
    """A regressed item the ratchet's judge did not confirm (a watched probe,
    a command) or that it confirmed with no cited part is no evidence."""
    assert leerie._redrive_rollback_unmet(_regressed()) == [
        {"item_index": 2, "parts": UNMET_PARTS}]
    assert leerie._redrive_rollback_unmet(_regressed(confirmed=())) == []
    assert leerie._redrive_rollback_unmet(_regressed(parts=[
        {"requirement": "x", "cites": []}])) == []
    assert leerie._redrive_rollback_unmet(
        {"merge_checks_broke": ["lint"]}) == []

