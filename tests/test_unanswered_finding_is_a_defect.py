"""Silence never decides a finding (DESIGN §9 *What the re-decision judges,
and how a defect leaves it*; #968).

#968: the review of the tree that ships made a verified, quote-checked
finding on a required item (`prs-0`). The shipping-tree re-decision's round
fixed it in its own checkout — which does not ship — said so in its summary,
reported no `solution_defects` row and set nothing aside. The re-decision
built its rows only from the round's reported rows, its set-asides and the
standing defects, so the finding left no row, the item shipped `met` with
the bug in it, and nothing in the outcome depended on it. The rule: every
finding the round is shown on a required item is answered by its id; one
left unanswered is decided by whether the code that ships still has it
(#1381): `yes` is an unfixed solution defect of the tree that ships, built
from the finding itself; `no` adds no row; a question the resolver leaves
open is an unsettled row the operator answers — unless the restatement judge
finds it the same defect as another row, or its item is one the outcome
already vetoes as still unmet on the tree that ships.

#1381: before that, silence was itself the verdict — every unanswered
finding was a row with no question asked, so each kept re-drive round's
re-decision refilled the open-defect queue (52% of arrivals across 67
re-decisions; findings the resolver had decided `no` on other trees came
back as open defects through silence alone).

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_restatement_links`, `_adjudicate_set_asides` and
`_decide_outcome` on real git, State and run repository; only `claude_p` is
stubbed (tests/test_defect_standing_from_shipped_tree.py's harness).
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_defect_standing_from_shipped_tree import (
    CONTRACT_STILL, CONTRACT_UNMET, EMPTY, FIXED_BOTH, _reported, _run)
from tests.test_run_final_conformance import _clean_result
from tests.test_standing_defect_incorrect_adjudicated import _resolver_calls
from tests.test_standing_defect_same_finding_settled import (
    ITEM, SHIPPED, _redecide)

UNANSWERED = "finding_unanswered"
FIXED_IN_CHECKOUT = ("I fixed the guard to reject only when the input is "
                     "actually empty; no test covers the new path.")


def _world(leerie, tmp_path, monkeypatch, *, finding: dict | None = None,
           unmet_on_shipping: list[int] | None = None,
           contract: tuple[dict, dict] | None = None):
    """The shipped review reports `finding` (SHIPPED: on required item 0, at
    src/b.ts:2, whose code is still there); nothing stands from the pass,
    and final delivery detection read the items on the tree that ships,
    `unmet_on_shipping` unmet (none: the item reads met, as in #968).
    `contract`: the defect contract's (pre-pass, recheck) verdicts, the
    shipped review reports nothing, and the pass's standing defects, both
    fixed by a later step, stand while the branch moves on (what makes the
    re-decision run); their code is gone, so they leave."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=(FIXED_BOTH if contract
                              else [FIXED_BOTH[0], EMPTY["quote"]]),
                       shipped_review=([] if contract else
                                       [dict(finding or SHIPPED)]),
                       move=bool(contract), contract=contract)
    w.st.data["required_items"] = [ITEM]
    if not contract:
        w.st.data["conformance"]["_final"]["residual_defects"] = []
    gate = w.st.data["delivery_gate"]
    gate["unmet_final"] = [{"item_index": i, "evidence": "still unmet"}
                           for i in unmet_on_shipping or []]
    gate["final_tree"] = leerie._shipping_tree(w.st)
    w.st.save()
    return w, wk, m, e


def _silent(cwd, prompt: str) -> dict:
    """The #968 round: shown `prs-0`, it fixes it in its checkout, says so in
    prose, and neither reports a row nor sets anything aside."""
    assert "prs-0" in prompt
    return _clean_result(summary=FIXED_IN_CHECKOUT)


def test_a_finding_fixed_only_in_its_checkout_ships_as_a_defect(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _silent
    # The code that ships still has it (the round fixed it only in its own
    # checkout): the resolver, reading the tree that ships, says so.
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert "error" not in rec, rec.get("error")
    [row] = rec["residual_defects"]
    assert (row["kind"], row["where"], row["concrete_case"], row["file"],
            row["line"], row["item"]) == (
        UNANSWERED, "src/b.ts:2-2",
        "[prs-0] the shipped review: an empty list still crashes",
        "src/b.ts", 2, 0)
    assert rec["new_defects"] == [leerie._solution_defect_key(row)]
    assert (w.st.data["conformance"]["_redecisions"][-1]["new_defects"]
            == [leerie._solution_defect_key(row)])
    # The outcome reads it: the item is met, yet the run is not `done`.
    reason = leerie._residual_defects_reason(w.st)
    assert reason is not None and reason.startswith(
        "1 solution defect(s) on the tree that ships")
    # Named where its code is on the tree that ships, with the words it was
    # reported with (DESIGN §9 *A carried defect is reported where its code
    # is on the tree the report is of*; #1481).
    assert (f"[{UNANSWERED}] src/b.ts:2 (where it was found: src/b.ts:2-2)"
            in reason)
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_a_finding_set_aside_by_its_id_is_the_adjudications_not_a_row(
        leerie, tmp_path, monkeypatch):
    """Answered by its id and decided `no` by the resolver: no row at all."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)

    def aside(cwd, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": "prs-0", "reason_kind": "out_of_scope",
             "quote": "make b handle an empty list"}])
    wk.rejudge = aside
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []
    assert leerie._residual_defects_reason(w.st) is None


def test_a_finding_the_judge_finds_a_reported_row_is_that_one_row(
        leerie, tmp_path, monkeypatch):
    """The round reports the defect in its own words (fixed in its checkout)
    and leaves `prs-0` unanswered by id; the restatement judge finds them one
    defect: the reported row is the one row."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    reported = dict(_reported(EMPTY), fixed=True)

    def reports(cwd, prompt: str) -> dict:
        return _clean_result(solution_defects=[reported])
    wk.rejudge = reports
    wk.same = {"prs-0": "reported-0"}
    rec = _redecide(leerie, w, m, e)
    # The group's one row keeps the finding's item (#1007) and its words
    # (#1376), and carries the code at its line on the commit it judged
    # (#1483).
    assert rec["residual_defects"] == [
        dict(leerie._residual_defect_row(reported), item=0,
             member_claims=[SHIPPED["explanation"]],
             quote=EMPTY["quote"], lines_of=rec["sha"])]
    assert rec["same_defects"] == {"prs-0": "reported-0"}


def test_the_judge_asked_finds_them_different_two_rows(
        leerie, tmp_path, monkeypatch):
    """The control of the one above: the judge names nothing, so the
    unanswered finding is a row of its own beside the reported one."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    reported = dict(_reported(EMPTY), fixed=True)
    wk.rejudge = lambda cwd, prompt: _clean_result(solution_defects=[reported])
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert [r["kind"] for r in rec["residual_defects"]] == ["bug", UNANSWERED]
    # The re-decision's call; a pass round asks under its own sid (#1007).
    [judge] = [c for c in wk.calls if c["schema_key"] == "restatement_judge"
               and c["sid"] == "restatement_judge"]
    assert '"id": "prs-0"' in judge["prompt"]


def test_a_finding_on_no_required_item_stays_the_conformers_call(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         finding=dict(SHIPPED, item_id=None))
    wk.rejudge = _silent
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []


def test_on_an_item_still_unmet_on_the_tree_that_ships_it_adds_nothing(
        leerie, tmp_path, monkeypatch):
    """The outcome already vetoes `done` on the unmet item; the unanswered
    finding on it adds no row, as an open set-aside there adds none."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, unmet_on_shipping=[0])
    wk.rejudge = _silent
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_an_unanswered_unmet_contract_is_a_defect_of_the_tree_that_ships(
        leerie, tmp_path, monkeypatch):
    """The defect contract, still unmet on the recheck, is shown as
    `unmet-contract` — a finding on no item index, so no item verdict vetoes
    it; the round leaves it unanswered: one row, and the run is not done."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         contract=(CONTRACT_UNMET, CONTRACT_STILL))

    def silent(cwd, prompt: str) -> dict:
        assert "(finding_id unmet-contract)" in prompt
        return _clean_result(summary=FIXED_IN_CHECKOUT)
    wk.rejudge = silent
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert "error" not in rec, rec.get("error")
    [row] = rec["residual_defects"]
    assert (row["kind"], row["where"], row["concrete_case"]) == (
        UNANSWERED, "the defect contract",
        f"[unmet-contract] {CONTRACT_UNMET['evidence']}")
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_an_unmet_contract_set_aside_by_its_id_is_the_adjudications(
        leerie, tmp_path, monkeypatch):
    """The control: answered by its id, decided `no` — no row."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         contract=(CONTRACT_UNMET, CONTRACT_STILL))
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "unmet-contract", "reason_kind": "larger_change",
         "quote": "make b handle late and empty results"}])
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []


# ---- #1381: silence is decided, never itself the verdict ----------------


def _silence_questions(leerie, w) -> list[tuple[str, dict]]:
    return [(qid, q) for qid, q in w.st.data["intent_questions"].items()
            if (q.get("context") or {}).get("unanswered")]


def test_1381_an_unanswered_finding_is_asked_whether_the_code_has_it(
        leerie, tmp_path, monkeypatch):
    """The yes path's substance: the silence is one question about the code
    that ships, asked at that commit, decided by a majority of draws, and
    the row names that decision."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _silent
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    [(qid, q)] = _silence_questions(leerie, w)
    ctx = q["context"]
    assert (ctx["reason_kind"], ctx["at"], ctx["shipping_tree"]) == (
        "incorrect", rec["sha"], True)
    assert "neither reported it nor set it aside" in q["question"]
    assert q["question"].endswith(
        "Does the code there still have the defect this finding reports?")
    assert len(_resolver_calls(wk)) == leerie.INTENT_CODE_CLAIM_SAMPLES
    [row] = rec["residual_defects"]
    assert row["kind"] == UNANSWERED
    assert row["why_ships_a_defect"].startswith(
        f"not answered, but the code it is about still has it ({qid}): ")


def test_1381_an_unanswered_finding_the_code_does_not_have_adds_no_row(
        leerie, tmp_path, monkeypatch):
    """The drain: the resolver, reading the tree that ships, decides the
    code there does not have what the finding reports — no row, and the run
    is not held by it (on main the silence alone made a row)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _silent
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert "error" not in rec, rec.get("error")
    assert rec["residual_defects"] == []
    assert rec["open_set_asides"] == []
    assert len(_silence_questions(leerie, w)) == 1
    assert leerie._residual_defects_reason(w.st) is None


@pytest.mark.parametrize("answer, kinds", [("yes", [UNANSWERED]), ("no", [])])
def test_1381_an_open_question_is_the_operators_never_a_done(
        leerie, tmp_path, monkeypatch, answer, kinds):
    """The resolver leaves the silence's question open: an unsettled row
    holds the outcome until the operator answers at the stop; `yes` is the
    unanswered finding's row, `no` takes the row out."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _silent
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [row] = rec["residual_defects"]
    assert row["kind"] == leerie.SET_ASIDE_UNSETTLED_KIND
    assert row["why_ships_a_defect"].startswith("not answered on a required "
                                                "item, and no settled verdict "
                                                "says yet that the code it is "
                                                "about does not have it")
    [o] = rec["open_set_asides"]
    assert o["unanswered"] is True
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"
    w.st.data.setdefault("answers", {})[o["qid"]] = answer
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert [r["kind"] for r in rec["residual_defects"]] == kinds
    assert rec["open_set_asides"] == []


def test_1381_a_decision_step_recorded_by_an_earlier_leerie_is_decided_again(
        leerie, tmp_path, monkeypatch):
    """A re-decision stopped after its set-aside step under a leerie that
    added the unanswered rows after that step (`set_asides@<sha>`) is
    continued here: that step held no decision on the silence, so its
    record is not this leerie's (`decisions@<sha>`) and the unanswered
    finding is decided on the continuation, not dropped."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _silent
    wk.resolve = "yes"
    real = leerie._adjudicate_set_asides

    async def stopping(*a, **k):
        raise leerie.RateLimitedExit(None, "rate limited")
    monkeypatch.setattr(leerie, "_adjudicate_set_asides", stopping)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(leerie, w, m, e)
    pending = w.st.data["conformance"]["_shipped_pending"]
    sha, steps = pending["sha"], pending["steps"]
    steps[f"set_asides@{sha}"] = {"res": steps[f"round@{sha}"]["res"],
                                  "opened": []}
    w.st.save()
    monkeypatch.setattr(leerie, "_adjudicate_set_asides", real)
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m, e))
    rec = w.st.data["conformance"]["_shipped"]
    assert [r["kind"] for r in rec["residual_defects"]] == [UNANSWERED]
