"""Every row the pass adds is asked too (DESIGN §9; #1007).

#1007: the restatement judge (#789, #886) was asked only by the shipping-tree
re-decision. The final conformance pass added each refused set-aside as a row
of its own beside the round's reported row, and a set-aside the operator
answered `yes` after the pass was appended the same way. Once in
`_final.residual_defects` they are standing defects, which nothing merges: one
unchanged mechanism was four rows, handed to five re-drive rounds (20
hand-offs). The rule: each pass round asks the judge about its unfixed reported
rows and its set-asides, of one another, and the after-pass answers are asked
of the recorded rows and of one another; each group is one row, keeping the
other members' typed anchors; without a complete answer every row is kept.

Real path: `_run_pr_review`, `_run_final_conformance`,
`_pass_round_restatements`, `_restatement_links`, `_adjudicate_set_asides`,
`_stop_for_intent_questions` and `_apply_set_aside_answers` on a real git
repository, State and run repository (tests/test_intent_resolver.py's world);
only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import sys

from tests.test_intent_resolver import (
    FINDING, _efforts, _models, _review, _setup, _verdict)
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401

# A second finding of the same defect, in other words (the first review often
# reports one defect twice).
AGAIN = {**FINDING, "explanation": "A POST answered 303 is re-sent as a GET "
                                   "and its body is dropped."}
REPORTED = {"kind": "unhandled_path", "where": "src.py:1 f()",
            "file": "src.py", "line": 1, "fixed": False,
            "concrete_case": "f() drops the body of a POST answered 303",
            "why_ships_a_defect": "the 303 case the item names is not handled"}
SET_ASIDE = [{"finding_id": f, "reason_kind": "larger_change",
              "quote": "A 303 is followed as a GET."} for f in ("pr-0", "pr-1")]


def _workers(leerie, monkeypatch, *, conformer: dict, same: dict | None,
             verdict: dict | None = None) -> list[dict]:
    """The stubbed workers: the conformer returns `conformer`; the intent
    resolver `verdict` (a settled `yes` by default); the restatement judge
    answers each candidate `same[id]` (else ""), or — `same` None — with an
    incomplete answer."""
    calls: list[dict] = []

    async def fake(**kw):
        sk = kw["schema_key"]
        calls.append(dict(kw))
        if sk == "conformer":
            return conformer
        if sk == "intent_resolver":
            return verdict if verdict is not None else _verdict()
        if sk == "restatement_judge":
            if same is None:
                return {"answers": []}
            prompt = kw["user_prompt"]
            ids = [ln.split('"id": "', 1)[1].split('"', 1)[0]
                   for ln in prompt.split("CANDIDATE ROWS:", 1)[1].splitlines()
                   if '"id": "' in ln]
            return {"answers": [{"id": c, "same_as": same.get(c, "")}
                                for c in ids]}
        raise AssertionError(f"unexpected worker {sk}")
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _final(leerie, env) -> dict:  # noqa: F811
    env["caps"]["conformance_rounds"] = 1
    asyncio.run(leerie._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], _models(leerie),
        _efforts(leerie)))
    return env["st"].data["conformance"]["_final"]


def _of(calls: list[dict], sk: str) -> list[dict]:
    return [c for c in calls if c["schema_key"] == sk]


def test_a_reported_row_and_its_set_asides_are_one_row(env, monkeypatch):  # noqa: F811
    """#1007 itself: the round reports the defect and sets aside the two
    findings of it; the judge names both findings the reported row. One row
    enters the pass's record — the reported one, with the findings' item —
    and the resolver is not asked about either set-aside."""
    leerie = env["leerie"]
    st = _setup(env)
    _review(leerie, env, monkeypatch, [FINDING, AGAIN])
    calls = _workers(leerie, monkeypatch, conformer=_clean_result(
        solution_defects=[dict(REPORTED)], set_aside=SET_ASIDE),
        same={"pr-0": "reported-0", "pr-1": "reported-0"})
    fin = _final(leerie, env)

    [judge] = _of(calls, "restatement_judge")
    assert judge["sid"] == "restatement_judge-final-r0"
    for c in ("reported-0", "pr-0", "pr-1"):
        assert f'"id": "{c}"' in judge["user_prompt"]
    [row] = fin["residual_defects"]
    assert (row["kind"], row["where"], row["file"], row["line"]) == (
        "unhandled_path", "src.py:1 f()", "src.py", 1)
    # The set-asides' anchor is kept on the group's one row.
    assert row["item"] == 0
    assert _of(calls, "intent_resolver") == []
    assert not st.data.get("intent_questions")


def test_two_set_asides_of_one_defect_are_one_question_and_one_row(
        env, monkeypatch):  # noqa: F811
    """No reported row: the judge names `pr-1` the same defect as `pr-0`. One
    question (pr-0's) is asked, and its `yes` is one refused row."""
    leerie = env["leerie"]
    st = _setup(env)
    _review(leerie, env, monkeypatch, [FINDING, AGAIN])
    calls = _workers(leerie, monkeypatch, conformer=_clean_result(
        set_aside=SET_ASIDE), same={"pr-1": "pr-0"})
    fin = _final(leerie, env)

    [row] = fin["residual_defects"]
    assert row["kind"] == "set_aside_refused"
    assert row["concrete_case"].startswith("[pr-0] ")
    assert len(_of(calls, "intent_resolver")) == 1
    assert sorted(st.data["intent_questions"]) == ["intent-finding-pr-0"]


def test_a_fixed_reported_row_takes_no_set_aside_with_it(env, monkeypatch):  # noqa: F811
    """A reported row the round fixed is no residual of the pass (its commits
    ship), so it is no candidate: the set-aside cannot be grouped under it
    and leave with it."""
    leerie = env["leerie"]
    _setup(env)
    _review(leerie, env, monkeypatch, [FINDING])
    calls = _workers(leerie, monkeypatch, conformer=_clean_result(
        solution_defects=[dict(REPORTED, fixed=True)],
        set_aside=SET_ASIDE[:1]), same={"pr-0": "reported-0"})
    fin = _final(leerie, env)

    # One candidate, nothing standing: nothing to ask.
    assert _of(calls, "restatement_judge") == []
    [row] = fin["residual_defects"]
    assert row["kind"] == "set_aside_refused"
    assert row["concrete_case"].startswith("[pr-0] ")


def test_without_a_complete_answer_every_row_is_kept(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _setup(env)
    _review(leerie, env, monkeypatch, [FINDING, AGAIN])
    calls = _workers(leerie, monkeypatch, conformer=_clean_result(
        solution_defects=[dict(REPORTED)], set_aside=SET_ASIDE), same=None)
    fin = _final(leerie, env)

    assert _of(calls, "restatement_judge")
    assert [r["kind"] for r in fin["residual_defects"]] == [
        "unhandled_path", "set_aside_refused", "set_aside_refused"]


def _answered_after_the_pass(leerie, env, monkeypatch, after: dict):  # noqa: F811
    """The pass records the reported row and leaves both set-asides open
    (the judge finds three defects, the resolver settles neither); the
    operator answers both `yes`; then the after-pass apply, whose judge
    answers `after`."""
    st = _setup(env)
    _review(leerie, env, monkeypatch, [FINDING, AGAIN])
    _workers(leerie, monkeypatch, conformer=_clean_result(
        solution_defects=[dict(REPORTED)], set_aside=SET_ASIDE), same={},
        verdict=_verdict(status="unsettled"))
    fin = _final(leerie, env)
    assert [r["kind"] for r in fin["residual_defects"]] == ["unhandled_path"]
    for q in ("intent-finding-pr-0", "intent-finding-pr-1"):
        st.data["answers"][q] = "yes"
    st.save()

    class _In:
        def isatty(self):
            return False
    monkeypatch.setattr(sys, "stdin", _In())
    leerie._stop_for_intent_questions(st)
    calls = _workers(leerie, monkeypatch, conformer={}, same=after)
    args = (st, env["caps"], _models(leerie), _efforts(leerie))
    asyncio.run(leerie._apply_set_aside_answers(*args))
    asyncio.run(leerie._apply_set_aside_answers(*args))
    return st, fin, calls


def test_answers_after_the_pass_that_restate_the_record_add_no_row(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    st, fin, calls = _answered_after_the_pass(
        leerie, env, monkeypatch,
        {"intent-finding-pr-0": "defect-0",
         "intent-finding-pr-1": "intent-finding-pr-0"})
    [judge] = _of(calls, "restatement_judge")
    assert judge["sid"] == "restatement_judge-answers"
    assert '"defect_id": "defect-0"' in judge["user_prompt"]
    assert [r["kind"] for r in fin["residual_defects"]] == ["unhandled_path"]
    for q in ("intent-finding-pr-0", "intent-finding-pr-1"):
        assert st.data["intent_questions"][q]["driven"] is True


def test_answers_after_the_pass_of_one_defect_are_one_row(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _st, fin, _calls = _answered_after_the_pass(
        leerie, env, monkeypatch,
        {"intent-finding-pr-1": "intent-finding-pr-0"})
    rows = fin["residual_defects"]
    assert [r["kind"] for r in rows] == ["unhandled_path",
                                         "set_aside_refused"]
    assert rows[1]["concrete_case"].startswith("[pr-0] ")


def test_group_anchors_on_values(env):  # noqa: F811
    """`_fill_group_anchors` and `_group_members` on values whose
    members disagree: a row with no file takes the first member's file with
    that member's lines (its own stale lines dropped); the item and the
    contract come from the first member that has each; an anchor the row has
    is never replaced; an id that is neither a shown finding nor a reported
    row is skipped."""
    leerie = env["leerie"]
    findings = {
        "pr-1": {"finding_id": "pr-1", "file": "a.py", "line": 3,
                 "item": 2},
        "pr-2": {"finding_id": "pr-2", "file": "b.py", "line": 9,
                 "line_end": 12, "item": 5},
        "unmet-contract": {"finding_id": "unmet-contract", "file": "",
                           "item": "contract"},
    }
    res = {"solution_defects": [
        {"kind": "bug", "where": "c.py:1", "file": "c.py", "line": 1,
         "concrete_case": "x", "why_ships_a_defect": "y", "item": 7}]}
    locs = leerie._group_members(
        ["unmet-contract", "pr-1", "nope", "reported-0", "reported-9",
         "pr-2"], res, findings)
    assert [loc.get("file") for loc in locs] == ["", "a.py", "c.py", "b.py"]

    no_file = {"kind": "set_aside_refused", "where": "item 0", "file": "",
               "line": 40, "line_end": 44, "concrete_case": "[unmet-0] z"}
    assert leerie._fill_group_anchors(no_file, locs) == {
        "kind": "set_aside_refused", "where": "item 0",
        "concrete_case": "[unmet-0] z",
        "file": "a.py", "line": 3, "item": 2, "contract": True,
        "member_claims": ["x (y)"]}
    # The input row is not changed in place.
    assert no_file["file"] == "" and no_file["line"] == 40

    anchored = {"kind": "bug", "where": "d.py:4", "file": "d.py", "line": 4,
                "item": 1, "concrete_case": "w"}
    assert leerie._fill_group_anchors(anchored, locs) == dict(
        anchored, contract=True, member_claims=["x (y)"])
    assert leerie._fill_group_anchors(anchored, []) == anchored
