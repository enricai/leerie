"""A defect's fix that breaks a pinned case is one question (DESIGN §8
*Delivery re-drive* rule 8; issue #1001).

Whether the task requires changing what an existing test pins was decided
twice, from inputs that never met. The task-contradiction judge saw the case
and the task, never the solution defect whose fix broke the case nor the
set-aside resolver's "yes" about it, and its verdict was cached under a key
holding neither. The resolver saw the defect, never the case nor that
verdict. Every restoring round became a refused set-aside, every removing
round was rolled back for the case, and the re-decision re-found the defect
under a new key each time, so the per-key bound never applied: one run
alternated over two pinned cases for seven rounds (about 3 h) with no
conflict ever declared.

The rule: the judge's input and key carry the defects whose fix broke the
case (an `exclusive` then keeps the fix); a rollback records the pair by the
case; the next defect on that file carries the case and the verdict and is
driven once more, escalated; a second rollback of the case, under any key, is
a declared conflict and no defect on those files is driven again; the
resolver's question about a finding on that file carries the same verdict.

Real paths: the real `_check_existing_behaviour` and
`_task_required_broken_cases` (real git, real pytest, the case measured in
its base form), and the real `_run_final_conformance` →
`_run_delivery_redrive` (its real note builder, model routing and outcome).
Only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_defect_rollback_is_no_verdict import _entry
from tests.test_defect_standing_from_shipped_tree import LATE, _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_N, _pass_and_redrive)
from tests.test_redecided_defects_are_redriven import _world as _rd_world
from tests.test_task_contradiction_judge import (
    REWRITTEN_500, RETRY_500, TASK, Judge, World)

FIRST = TASK.split(". ")[0] + "."
RESOLVER_YES = ("Yes: the task forbids band-aids, so keeping an old test's "
                "expectation is no reason to leave this in place.")
CID = "tests/test_client.py::test_does_not_retry_a_500"


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def _defect_note(key: str = "solution-defect-aaaa") -> dict:
    """A refused set-aside on item 0, as the re-drive hands it."""
    return {"kind": "solution_defect", "key": key,
            "defect_kind": "set_aside_refused", "where": "client.py:1-2",
            "file": "client.py", "item": 0,
            "concrete_case": "[prs-0] the clause is there only to keep the "
                             "old 500 case passing",
            "why": f"set aside, but the task requires it "
                   f"(intent-finding-shipped-x): {RESOLVER_YES}"}


def _both_unless_defects(prompt: str) -> dict:
    if "SIDES THE FIXING ROUND WAS HANDED, WHOSE FIX BROKE" not in prompt:
        return {"same_behaviour": True, "mutually_exclusive": False,
                "task_quote": FIRST, "term": "retry",
                "explanation": "a branch on the status keeps both"}
    return {"same_behaviour": True, "mutually_exclusive": True,
            "task_quote": FIRST, "term": "", "item_index": 0,
            "explanation": "resolving the defect removes what the case pins"}


def test_the_judge_reads_the_defect_whose_fix_broke_the_case(
        leerie, tmp_path, monkeypatch):
    """The value that matters: a broken case first judged without its defect
    side (`both_can_hold`, cached) is judged AGAIN when the group whose
    commit broke it was handed a solution defect — the defect's concrete
    case and the resolver's answer in the judge's input — and an
    `exclusive` tied through the defect's required item moves the case to
    `task_required`. On the old code the cached verdict was reused and the
    case stayed the round's regression."""
    w = World(leerie, tmp_path)
    judge = Judge(leerie, _both_unless_defects)
    monkeypatch.setattr(leerie, "claude_p", judge)
    head = w.commit({"client.py": RETRY_500,
                     "tests/test_client.py": REWRITTEN_500})
    # The base form's measured failure, as `_base_form_regressions` records
    # it: the case, its file, the runner's message and the failing line of
    # the base form (line 4, `assert should_retry(500) is False`). Given, not
    # measured: B* is not this rule, and a loaded host reads it mixed.
    rec = {"base": w.base, "after": head, "changed": [
        {"id": CID, "file": "tests/test_client.py",
         "message": "AssertionError: assert True is False", "line": 4}]}
    assert asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, copy.deepcopy(rec), "check")) == 0
    assert len(judge.calls) == 1
    first = w.st.data["task_contradiction_verdicts"][-1]
    assert (first["status"], first["line_text"]) == (
        "both_can_hold", "assert should_retry(500) is False")
    bf = copy.deepcopy(rec)
    moved = asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, bf, "redrive-r1g0", sides=[_defect_note()]))
    assert moved == 1
    assert len(judge.calls) == 2
    call = judge.calls[1]
    assert ("SIDES THE FIXING ROUND WAS HANDED, WHOSE FIX BROKE "
            "THIS CASE:") in call["user_prompt"]
    assert ("Solution defect at client.py:1-2 (`client.py`), on [item 0]:"
            in call["user_prompt"])
    assert RESOLVER_YES in call["user_prompt"]
    assert call["system_prompt"] == (
        leerie._load_prompt("task_contradiction_judge") + "\n\n"
        + leerie._load_prompt("_task_contradiction_sides"))
    second = w.st.data["task_contradiction_verdicts"][-1]
    assert second["key"] != first["key"]
    assert (second["status"], second["evidence_items"],
            second["evidence_sides"]) == ("exclusive", [0], 1)
    assert bf["changed"] == []
    (row,) = bf["task_required"]
    assert (row["id"], row["item_index"], row["evidence_sides"],
            row["task_quote"]) == (CID, 0, 1, FIRST)
    # Without a defect side, the input and the verdict are the old ones:
    # the cached `both_can_hold` is reused, no call is made.
    bf2 = copy.deepcopy(rec)
    assert asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, bf2, "check")) == 0
    assert len(judge.calls) == 2


def _verdict(st, status: str, explanation: str, case: str = CID) -> None:
    st.data.setdefault("task_contradiction_verdicts", []).append(
        {"case": case, "status": status, "explanation": explanation,
         "key": f"k-{status}"})


def test_the_pair_is_recorded_by_the_case_and_a_second_rollback_is_a_conflict(
        leerie, tmp_path):
    """The bound is the case's, not the defect key's: the re-decision
    re-finds the defect under a new key each time, and the second rolled-back
    break of the same case — under that new key — declares one conflict
    naming both sides."""
    w = World(leerie, tmp_path)
    _verdict(w.st, "both_can_hold", "keep the 500 branch behind the flag")
    rec: dict = {}
    rows = [{"id": CID, "file": "tests/test_client.py"}]
    assert leerie._redrive_defect_case_record(
        w.st, rec, [_defect_note("solution-defect-k1")], rows, rnd=4, gi=1,
        pre_sha="p4", commit="c4") == []
    (e,) = rec["defect_case_rollbacks"][CID]
    assert (e["round"], e["group"], e["test_file"], e["verdict"]) == (
        4, 1, "tests/test_client.py",
        {"status": "both_can_hold",
         "explanation": "keep the 500 branch behind the flag",
         "key": "k-both_can_hold"})
    assert [d["key"] for d in e["defects"]] == ["solution-defect-k1"]
    # A resume replaying the same verdict records nothing more.
    assert leerie._redrive_defect_case_record(
        w.st, rec, [_defect_note("solution-defect-k1")], rows, rnd=4, gi=1,
        pre_sha="p4", commit="c4") == []
    assert len(rec["defect_case_rollbacks"][CID]) == 1
    assert leerie._redrive_defect_pinned_cases(rec, "./client.py") == [
        {"case": CID, "test_file": "tests/test_client.py",
         "status": "both_can_hold",
         "explanation": "keep the 500 branch behind the flag",
         "key": "k-both_can_hold", "rollbacks": 1, "conflict": False}]
    assert leerie._redrive_defect_pinned_cases(rec, "parse.py") == []
    # A group handed no solution defect records nothing.
    assert leerie._redrive_defect_case_record(
        w.st, rec, [{"kind": "base_form_case", "key": "b"}], rows, rnd=5,
        gi=0, pre_sha="p5", commit="c5") == []
    # The second rollback, under a NEW key (the defect re-found).
    (c,) = leerie._redrive_defect_case_record(
        w.st, rec, [_defect_note("solution-defect-k2")], rows, rnd=8, gi=1,
        pre_sha="p8", commit="c8")
    assert c["pairs"] == [["solution-defect-k1", CID],
                          ["solution-defect-k2", CID]]
    assert (c["defect_case"], c["files"], c["round"]) == (
        CID, ["client.py"], 8)
    assert c["reason"].startswith(
        "the delivery re-drive declared a conflict: fixing the solution "
        f"defect(s) at `client.py:1-2` broke existing test `{CID}` in 2 "
        "rolled-back rounds (r4g1, r8g1), and the task-contradiction "
        "judge's latest verdict on the case is both_can_hold")
    assert leerie._redrive_conflicts(rec) == [c]
    assert leerie._redrive_defect_pinned_cases(rec, "client.py")[0][
        "conflict"] is True
    # Declared once per case.
    assert leerie._redrive_defect_case_record(
        w.st, rec, [_defect_note("solution-defect-k3")], rows, rnd=9, gi=0,
        pre_sha="p9", commit="c9") == []
    assert len(rec["conflicts"]) == 1
    # The final check's judge reads every recorded pair's defects, deduped
    # by content: one row (the three notes differ only by key).
    assert leerie._task_contradiction_side_evidence(w.st, CID) == []
    w.st.data["delivery_redrive"] = rec
    assert leerie._task_contradiction_side_evidence(w.st, CID) == [
        {"where": "client.py:1-2", "file": "client.py", "item": 0,
         "concrete_case": _defect_note()["concrete_case"],
         "why": _defect_note()["why"]}]


def _pair(cid: str, n: int, *, conflict: bool) -> dict:
    """A re-drive record holding `n` rolled-back breaks of `cid` by a fix of
    a defect on `src/b.ts` (the file LATE is on)."""
    es = [{"round": r, "group": 0, "pre_sha": "p", "commit": "c",
           "test_file": "src/b.test.ts",
           "defects": [{"key": f"solution-defect-old{r}", "where": "src/b.ts",
                        "file": "src/b.ts", "concrete_case": "old",
                        "why": "old"}],
           "verdict": {"status": "both_can_hold",
                       "explanation": "keep late results AND the pinned "
                                      "ordering",
                       "key": "kv"}}
          for r in range(1, n + 1)]
    out: dict = {"defect_case_rollbacks": {cid: es}}
    if conflict:
        out["conflicts"] = [{"pairs": [[e["defects"][0]["key"], cid]
                                       for e in es],
                             "round": n, "defect_case": cid,
                             "files": ["src/b.ts"],
                             "reason": "the delivery re-drive declared a "
                                       "conflict: PINNED-PAIR"}]
    return out


def _models(leerie, monkeypatch) -> list[tuple[str, str | None, str | None]]:
    """Record (sid, model, effort) of every re-drive implementer call,
    passing each call through to the stub already installed."""
    seen: list = []
    inner = leerie.claude_p

    async def rec(**kw):
        if (kw.get("sid") or "").startswith("delivery-redrive"):
            seen.append((kw["sid"], kw.get("model"), kw.get("effort")))
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", rec)
    return seen


def test_the_next_defect_on_the_file_carries_the_pair_and_is_escalated(
        leerie, tmp_path, monkeypatch):
    """After one rolled-back break, a defect on the same file — whatever its
    key — is driven once more on the keep-both escalation, its note carrying
    the pinned case and the judge's joint behaviour."""
    w, wk, m, e = _rd_world(leerie, tmp_path, monkeypatch,
                            [LATE["quote"], FILLER, GOOD_N],
                            first_review=[dict(LATE)])
    w.st.data["delivery_redrive"] = _pair("src/b.test.ts::keeps order", 1,
                                          conflict=False)
    w.st.save()
    seen = _models(leerie, monkeypatch)
    _pass_and_redrive(leerie, w, m, e)
    first = wk.redrives()[0]
    assert _entry(first)["pinned_cases"] == [
        {"case": "src/b.test.ts::keeps order", "test_file": "src/b.test.ts",
         "judge_verdict": "both_can_hold",
         "judge_explanation": "keep late results AND the pinned ordering"}]
    assert "PINNED CASES:" in first
    assert seen[0][1:] == (leerie.MODEL_KEEP_BOTH_ESCALATION,
                           leerie.EFFORT_KEEP_BOTH_ESCALATION)
    assert leerie.MODEL_KEEP_BOTH_ESCALATION != m["implementer"]


def test_a_declared_pair_conflict_drives_no_defect_on_its_files(
        leerie, tmp_path, monkeypatch):
    """After the case's second rolled-back break, a defect on that file is
    a side of a declared conflict: never handed to a group again, whatever
    its key, and the outcome names the conflict."""
    w, wk, m, e = _rd_world(leerie, tmp_path, monkeypatch,
                            [LATE["quote"], FILLER, GOOD_N],
                            first_review=[dict(LATE)])
    w.st.data["delivery_redrive"] = _pair("src/b.test.ts::keeps order", 2,
                                          conflict=True)
    w.st.save()
    _pass_and_redrive(leerie, w, m, e)
    assert wk.redrives() == []
    rec = w.st.data["delivery_redrive"]
    assert rec["done"] is True
    assert leerie._solution_defect_key(_reported(LATE)) not in (
        rec["defects_handed"])
    assert [c["reason"] for c in leerie._redrive_conflicts(rec)] == [
        "the delivery re-drive declared a conflict: PINNED-PAIR"]


def test_the_set_aside_question_carries_the_pairs_verdict(leerie, tmp_path):
    """The resolver's question about a finding on the pair's file names the
    case and the judge's verdict, and the verdict is part of the question:
    an answer given without it is not reused."""
    w = World(leerie, tmp_path)
    finding = {"finding_id": "prs-0", "kind": "band_aid", "item": 0,
               "where": "client.py:1-2", "file": "client.py",
               "quote": "if status == 500:",
               "text": "the clause looks added only to keep the old case"}
    entry = {"finding_id": "prs-0", "reason_kind": "larger_change",
             "quote": "the existing test pins it"}
    plain = leerie._set_aside_question(finding, entry, w.st)
    assert CID not in plain
    qid0 = leerie._shipped_set_aside_qid(finding, entry)
    w.st.data["intent_questions"] = {qid0: {
        "source": "set_aside", "context": {
            "finding": finding, "reason_kind": "larger_change"}}}
    w.st.data.setdefault("answers", {})[qid0] = "yes"
    assert leerie._shipped_set_aside_question_id(
        w.st, finding, entry, "") == qid0
    _verdict(w.st, "both_can_hold", "keep the 500 branch behind the flag")
    rec: dict = {}
    leerie._redrive_defect_case_record(
        w.st, rec, [_defect_note()], [{"id": CID,
                                       "file": "tests/test_client.py"}],
        rnd=4, gi=1, pre_sha="p", commit="c")
    w.st.data["delivery_redrive"] = rec
    pinned = leerie._set_aside_pinned(w.st, finding, entry)
    assert pinned == [{"case": CID, "status": "both_can_hold",
                       "explanation": "keep the 500 branch behind the flag",
                       "key": "k-both_can_hold"}]
    q = leerie._set_aside_question(finding, entry, w.st)
    assert (f"broke the existing test case `{CID}` and was rolled back for "
            "it" in q)
    assert ("answered `both_can_hold`: \"keep the 500 branch behind the "
            "flag\"." in q)
    assert q.index("the existing test pins it") < q.index(CID) < q.index(
        "Does the task require")
    # A claim about the code is the code's to decide: no pinned case.
    code_entry = {**entry, "reason_kind": "incorrect"}
    assert leerie._set_aside_pinned(w.st, finding, code_entry) == []
    assert CID not in leerie._set_aside_question(finding, code_entry, w.st)
    new = leerie._shipped_set_aside_question_id(w.st, finding, entry, "")
    assert new != qid0
    assert new == leerie._shipped_set_aside_qid(finding, entry, "", pinned)
    assert leerie._settled_set_aside_question(
        w.st, finding, entry, "", pinned) is None


def test_a_defect_fix_that_breaks_a_pinned_case_twice_is_one_conflict(
        leerie, tmp_path, monkeypatch):
    """The issue's loop, driven through the real group loop: the group
    handed a solution defect fixes it and breaks a pinned case (its own
    base-form check against its start), so it is rolled back. The ratchet's
    judge is handed that defect as the case's other side; the rollback
    records the pair by the case; the defect, driven once more, is escalated
    with the case on its note; its fix breaks the case again, and the second
    rollback declares one conflict naming both. The defect has no typed
    file, so it is linked by its key. On the old code the same defect was
    driven, on sonnet, in every round its owner's budget allowed."""
    from tests.test_base_form_redrive import CASE_A, PIN, _world
    from tests.test_redrive_solution_defect_outranks_run_test import (
        DEFECT, _fix)
    w = _world(leerie, tmp_path, monkeypatch, cases=())
    w.st.data["conformance"] = {"_final": {
        "result": None, "warnings": [], "blocked": False,
        "residual_defects": [dict(DEFECT)]}}
    w.st.save()
    key = leerie._solution_defect_key(DEFECT)

    async def base_form(st, caps, staging, before, **kw):
        text = _git(staging, "show", "HEAD:src/a.ts")
        # The defect's fix (FIXED) removes what the pinned case asserts:
        # against the group's start, the case newly fails.
        fails = [CASE_A] if kw.get("reach_of") and "FIXED" in text else []
        return {"files": [PIN], "unmeasured": [], "unsettled": [],
                "passed": [], "changed": [
                    {"id": c, "file": PIN, "message": "expected 2 to be 5"}
                    for c in fails]}
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    handed: list[list[str]] = []
    inner = leerie._task_required_broken_cases

    async def judged(*a, **kw):
        # Whichever path runs the round's base-form check (ahead of its
        # tests or in the ratchet), the task-contradiction judging of its
        # broken cases is handed the group's defects (its sides, #1336).
        handed.append([n["key"] for n in kw.get("sides") or ()])
        return await inner(*a, **kw)
    monkeypatch.setattr(leerie, "_task_required_broken_cases", judged)
    w.edits = [_fix, _fix, _fix, _fix]
    w.run()
    rec = w.st.data["delivery_redrive"]
    groups = [g for r in rec["rounds"] for g in r.get("groups") or []
              if not g.get("skipped")]
    assert [(g.get("notes"), g.get("rolled_back")) for g in groups] == [
        (["solution_defect"], True)] * 2
    assert [g.get("base_form_changed") for g in groups] == [[CASE_A]] * 2
    # The ratchet's judge was handed the defect as each break's other side.
    assert handed == [[key], [key]]
    es = rec["defect_case_rollbacks"][CASE_A]
    assert [[d["key"] for d in e["defects"]] for e in es] == [[key]] * 2
    assert [e["commit"] for e in es] == [g["post_sha"] for g in groups]
    # The second drive carried the case and ran on the keep-both escalation.
    first, second = [c["prompt"] for c in w.calls]
    assert "PINNED CASES:" not in first
    assert "PINNED CASES:" in second and CASE_A in second
    assert w.models == ["sonnet", leerie.MODEL_KEEP_BOTH_ESCALATION]
    (c,) = [c for c in leerie._redrive_conflicts(rec)
            if c.get("defect_case") == CASE_A]
    assert c["pairs"] == [[key, CASE_A]]
    assert f"defect(s) at `{DEFECT['where']}` broke" in c["reason"]
    assert rec["done"] is True
