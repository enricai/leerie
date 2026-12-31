"""One verdict per case, read by every re-drive reader (DESIGN §8 *The run has
one task-required set*; #1526, following #1518).

Two readers stayed outside the run's one task-required set:

1. A re-drive group read only the verdicts it recorded itself. A case of the
   set its commit broke again — a confirmed new failure in a test file the
   base had — was judged against the group's probes and, on any verdict that
   did not settle it, became a reason to contest the item's probe, a case an
   opus keep-both swing must keep, and a break handed back to be restored.
2. The set took any `exclusive` ever recorded, while the final measurement
   (and every other reader) reads the task judge's latest answer: a case
   ruled `exclusive` and later `both_can_hold` on new evidence was never
   driven, yet counted as a regression at the end.

The World tests drive the real `_run_delivery_redrive` over a real git
repository and a real pytest (the `World`s of `test_shown_probe_contest` and
`test_base_form_redrive`); only `claude_p` — the implementer — and the
judges' process boundary are stubbed. A judge call the rule must not make
fails the stub's assertion.
"""
from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace

import tests.test_defect_case_one_adjudication as dc
import tests.test_shown_probe_contest as contest
from tests.test_base_form_redrive import CASE_B
from tests.test_one_task_required_set import (FIX_A, FIX_AB, _handed,
                                              _redrive_world, _verdict)
from tests.test_redrive_unjudged_break_not_contested import _pin_src
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    HONEST,
    PIN_ID,
    PIN_REL,
    World,
    _groups,
    _quiet_host,
)
from tests.test_task_contradiction_judge import RETRY_500, REWRITTEN_500, Judge
from tests.test_task_contradiction_judge import World as JudgeWorld

PIN_CASE = f"{PIN_REL} :: tests.test_pin.{PIN_ID}"


def _phase5_exclusive(case: str) -> dict:
    """Phase 5's task-contradiction judge's `exclusive` on `case`'s base
    form, as `_task_contradiction_verdict` records it."""
    return {"case": case, "file": PIN_REL, "status": "exclusive",
            "line": 5, "line_text": "assert add(2, 2) == 0",
            "key": "k-phase5", "task_quote": "add returns the sum",
            "term": "sum", "failures": []}


# --- 1. a group reads the run's set ----------------------------------------

def test_a_case_the_run_settled_is_never_contested_nor_re_judged(
        leerie, tmp_path, monkeypatch):
    """N3's shape over a case phase 5 ruled `exclusive`: the fixer makes the
    probe pass and breaks the pinned case, in a file the run never changed.
    The group's own judge would leave it in question (Python: its facts are
    unreadable, `unsettled`), which contested the probe for good. Read from
    the run's set, the case is settled before that judge: not judged again,
    no contest, no swing, and the note tells the next fixer to change the
    test the task requires changed — never to restore it."""
    w = World(leerie, tmp_path)
    w.st.data["task_contradiction_verdicts"] = [_phase5_exclusive(PIN_CASE)]
    w.st.save()
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    first = _groups(rec)[0]
    assert first["probes_after"] == {"0": "pass"}
    assert first["new_failures"] == [PIN_CASE]
    assert "probe_conflict" not in first
    assert rec["contested_probes"] == []
    assert "keep_both_scheduled" not in first
    assert rec["keep_both_open"] == []
    assert first["task_required"] == [{"id": PIN_CASE}]
    # Not judged again against the group's probe.
    assert not rec.get("contradiction_verdicts")
    # Its note: the task requires the change; change the test.
    [note] = [n for n in rec["pending_controls"] if n["key"] == PIN_CASE]
    assert note["detail"].startswith(
        "the task requires a change this existing test case pins against: "
        "\"add returns the sum\". ")
    assert "Change this test case to what the task requires" in (
        note["detail"])
    # The item was driven again, handed that note, never contested.
    assert len(w.calls) == 2
    assert "Change this test case to what the task requires" in (
        w.calls[1]["prompt"])
    assert '"kind": "keep_both_case"' not in w.calls[1]["prompt"]


def test_a_case_no_route_settled_still_contests(leerie, tmp_path,
                                                monkeypatch):
    """The converse, on the same World: with phase 5's verdict on the case
    `both_can_hold`, nothing settles it — the group's judge is asked about
    it again and the case stays in question: the item's keep-both swing is
    told to keep it. (The facts script reads no Python case, so the
    record is an `unsettled` no judge gave, which contests nothing: DESIGN
    §8 *A pinned case no verdict reads is no evidence either way*, #1533.)"""
    w = World(leerie, tmp_path)
    w.st.data["task_contradiction_verdicts"] = [
        {**_phase5_exclusive(PIN_CASE), "status": "both_can_hold"}]
    w.st.save()
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert [v["case"] for v in rec["contradiction_verdicts"]
            if v["round"] == 1] == [PIN_CASE]
    assert g["keep_both_scheduled"] == [0]
    assert rec["keep_both_open"][0]["keep_pinned"] == [PIN_CASE]
    assert "task_required" not in g and "task_required_cases" not in g


def test_a_case_the_run_settled_is_no_case_a_keep_both_swing_keeps(
        leerie, tmp_path, monkeypatch):
    """A break no verdict calls irreconcilable gets one keep-both swing told
    to keep every open broken case, past a group's batch too. A case the run
    settled is not open: the swing keeps the others only, and the case is
    never judged again — no record of it, no part of the group's batch."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 2
    monkeypatch.setattr(contest, "PIN_SRC", _pin_src(n))
    w = World(leerie, tmp_path)
    settled = f"{PIN_REL} :: tests.test_pin.test_equal_1_is_zero"
    w.st.data["task_contradiction_verdicts"] = [_phase5_exclusive(settled)]
    w.st.save()
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    first = _groups(rec)[0]
    assert len(first["new_failures"]) == n and settled in (
        first["new_failures"])
    assert first["keep_both_scheduled"] == [0]
    kb = (rec["keep_both_open"] or [
        {"keep_pinned": rec["keep_both_driven"]["keep_both:0"][
            "keep_pinned"]}])[0]
    assert kb["keep_pinned"] == sorted(
        c for c in first["new_failures"] if c != settled)
    assert first["task_required_cases"] == [{"id": settled}]
    assert rec["contested_probes"] == []
    assert settled not in {v["case"] for v in rec["contradiction_verdicts"]}
    assert not any(leerie._contradiction_answered(v)
                   for v in rec["contradiction_verdicts"])


def test_a_run_written_form_is_not_settled_by_a_base_form_verdict(leerie):
    """`_redrive_held_task_required` holds base rows only: a verdict on the
    base form says nothing about the form the run wrote."""
    st = SimpleNamespace(data={"task_contradiction_verdicts": [
        _phase5_exclusive("t :: base"), _phase5_exclusive("t :: run")]})
    breaks = [{"id": "t :: base", "file": "t"},
              {"id": "t :: run", "file": "t", "rev": "r", "form": "run"},
              {"id": "t :: other", "file": "t"}]
    assert sorted(leerie._redrive_held_task_required(st, breaks)) == [
        "t :: base"]


def test_in_a_partly_settled_group_the_held_case_is_never_one_to_restore(
        leerie, tmp_path, monkeypatch):
    """The honest fix breaks two pinned cases; phase 5 ruled one `exclusive`.
    The group's commit is not excused (the other case is still in question),
    so it is rolled back — but the held case's note is the task-required
    one, never "keep it passing", and the keep-both swing keeps the open
    case alone."""
    monkeypatch.setattr(contest, "PIN_SRC", _pin_src(2))
    w = World(leerie, tmp_path)
    held = f"{PIN_REL} :: tests.test_pin.test_equal_1_is_zero"
    other = f"{PIN_REL} :: tests.test_pin.test_equal_2_is_zero"
    w.st.data["task_contradiction_verdicts"] = [_phase5_exclusive(held)]
    w.st.save()
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    first = _groups(rec)[0]
    assert sorted(first["new_failures"]) == [held, other]
    assert first["rolled_back"] is True
    assert first["keep_both_scheduled"] == [0]
    kb = (rec["keep_both_open"] or [next(iter(
        rec["keep_both_driven"].values()))])[0]
    assert kb["keep_pinned"] == [other]
    notes = {n["key"]: n for n in rec["pending_controls"]}
    assert notes[held]["detail"].startswith(
        "the task requires a change this existing test case pins against")
    assert not notes[other]["detail"].startswith(
        "the task requires a change")
    assert first["task_required_cases"] == [{"id": held}]
    assert "task_required" not in first


def test_the_rounds_own_cause_ruling_is_the_cause_routes_latest(leerie):
    """A cause row in the existing-behaviour record holds a case on the tree
    that record measured. The round's base-form check rules on the case
    again on the group's commit: while it still holds the case `changed`
    (its question open, or the run's form failing its check), the row holds
    nothing for the group. A judge's `exclusive` is read as it is either way:
    its latest verdict already counts the round's."""
    st = SimpleNamespace(data={
        "task_contradiction_verdicts": [_phase5_exclusive("t :: judged")],
        "existing_behaviour": {"task_required": [
            {"id": "t :: cause", "cause": ["moved_literal"],
             "qids": ["q1"]}]}})
    breaks = [{"id": "t :: cause", "file": "t"},
              {"id": "t :: judged", "file": "t"}]
    still = {"changed": [{"id": "t :: cause"}, {"id": "t :: judged"}]}
    assert sorted(leerie._redrive_held_task_required(st, breaks, still)) == [
        "t :: judged"]
    assert sorted(leerie._redrive_held_task_required(
        st, breaks, {"changed": []})) == ["t :: cause", "t :: judged"]
    assert sorted(leerie._redrive_held_task_required(st, breaks)) == [
        "t :: cause", "t :: judged"]


# --- 2. one verdict per case: its latest -----------------------------------

def test_the_latest_verdict_decides_the_set(leerie):
    """A case ruled `exclusive` and later `both_can_hold` is no longer
    task-required; one ruled the other way round is. A failed call
    adjudicates nothing and replaces no verdict."""
    def one(*statuses: str, error_last: bool = False) -> dict:
        vs = [{"case": "t :: c", "status": s, "key": f"k{i}"}
              for i, s in enumerate(statuses)]
        if error_last:
            vs.append({"case": "t :: c", "status": "unsettled",
                       "error": "timeout", "key": "kx"})
        return leerie._task_required_cases(SimpleNamespace(
            data={"task_contradiction_verdicts": vs}))
    assert one("exclusive", "both_can_hold") == {}
    assert one("exclusive", "unsettled") == {}
    assert sorted(one("both_can_hold", "exclusive")) == ["t :: c"]
    assert sorted(one("exclusive", error_last=True)) == ["t :: c"]


def test_a_superseded_row_of_the_record_settles_nothing(leerie):
    """`existing_behaviour.task_required` holds the rows the judges moved on
    the tree it measured; a judge's row is that judge's verdict, read from
    the verdict — so a row whose verdict a later one replaced settles
    nothing, while a cause question's row (no verdict of its own) does."""
    st = SimpleNamespace(data={
        "task_contradiction_verdicts": [
            {"case": "t :: judged", "status": "exclusive", "key": "a"},
            {"case": "t :: judged", "status": "both_can_hold", "key": "b"}],
        "existing_behaviour": {"task_required": [
            {"id": "t :: judged", "task_quote": "q", "term": "t"},
            {"id": "t :: cause", "cause": ["moved_literal"],
             "qids": ["q1"]}]}})
    assert sorted(leerie._task_required_cases(st)) == ["t :: cause"]


def test_a_reused_verdict_is_the_cases_latest_again(leerie, tmp_path,
                                                    monkeypatch):
    """Over the judge's real code: a case judged `both_can_hold` with no
    defect side, then `exclusive` with one (a new key), then reused with no
    defect side — the final measurement's read. The set follows that last
    read: the case is a hard target, as the final count makes it."""
    w = JudgeWorld(leerie, tmp_path)
    judge = Judge(leerie, dc._both_unless_defects)
    monkeypatch.setattr(leerie, "claude_p", judge)
    head = w.commit({"client.py": RETRY_500,
                     "tests/test_client.py": REWRITTEN_500})
    rec = {"base": w.base, "after": head, "changed": [
        {"id": dc.CID, "file": "tests/test_client.py",
         "message": "AssertionError: assert True is False", "line": 4}]}
    asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, copy.deepcopy(rec), "check"))
    bf = copy.deepcopy(rec)
    asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, bf, "redrive-r1g0",
        defects=[dc._defect_note()]))
    assert bf["task_required"] and bf["changed"] == []
    assert sorted(leerie._task_required_cases(w.st)) == [dc.CID]
    final = copy.deepcopy(rec)
    assert asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, final, "phase 5")) == 0
    assert len(judge.calls) == 2
    vs = w.st.data["task_contradiction_verdicts"]
    assert [v["status"] for v in vs] == ["exclusive", "both_can_hold"]
    # The final measurement counts the case; so does the set.
    assert [r["id"] for r in final["changed"]] == [dc.CID]
    assert leerie._task_required_cases(w.st) == {}


def test_an_exclusive_case_later_judged_both_can_hold_is_driven(
        leerie, tmp_path, monkeypatch):
    """The re-drive's half of the same rule, over the real
    `_run_delivery_redrive`: CASE_B ruled `exclusive` by phase 5 and later
    `both_can_hold` on new evidence is base-form work again — it joins the
    open work and the next group is handed it, as a case no route settled
    is (`test_a_case_no_route_settled_stays_base_form_work`)."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, None)
    w.st.data["task_contradiction_verdicts"] = [
        _verdict("exclusive"),
        _verdict("both_can_hold", evidence_rounds=["r1g0"])]
    w.st.save()
    w.edits = [lambda w: w.write(FIX_A), lambda w: w.write(FIX_AB)]
    w.run()
    assert len(w.calls) == 2
    assert CASE_B not in _handed(w)[0] and CASE_B in _handed(w)[1]
    rec = w.st.data["delivery_redrive"]
    assert rec["rounds"][0]["groups"][0]["base_form_joined"] == [CASE_B]
    assert "PIN_B" in w.a_text("HEAD")


def test_the_set_is_read_from_the_saved_state(leerie, tmp_path,
                                              monkeypatch):
    """Resume-safe: the order the verdicts were last read is saved with
    them, so the state file read back alone gives the same set — and a
    group's held cases come from it, nothing held in memory."""
    w = World(leerie, tmp_path)
    w.st.data["task_contradiction_verdicts"] = [
        _phase5_exclusive(PIN_CASE),
        {**_phase5_exclusive("t :: later"), "key": "k1"},
        {**_phase5_exclusive("t :: later"), "status": "both_can_hold",
         "key": "k2"}]
    w.st.save()
    saved = json.loads((w.st.run_dir / "state.json").read_text())
    st = SimpleNamespace(data=saved)
    assert sorted(leerie._task_required_cases(st)) == [PIN_CASE]
    assert sorted(leerie._redrive_held_task_required(st, [
        {"id": PIN_CASE, "file": PIN_REL},
        {"id": "t :: later", "file": "t"}])) == [PIN_CASE]
