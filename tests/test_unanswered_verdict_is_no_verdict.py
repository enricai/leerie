"""A record says whether a judge answered (DESIGN §8 *A record says whether
a judge answered*; issue #1543, following #1533 and #1383).

Both pinned-case judges wrote `status: "unsettled"` into a record before any
call, and the defect-case rollback defaulted a missing task verdict to
`unsettled`. So "no judge answered" read as "a judge read the pair and could
not settle it" everywhere: the contradiction judge's no-call record carried a
key and no `error`, so it was reused as an answer for the rest of the run, and
a group's `contradiction_pending` left such a case out; a base-form trade was
decided by it for good; the intent question it raised said a judge "could not
settle" the pair; and a rolled-back pinned case with no answered task verdict
went into the declared conflict's reason, the set-aside question and the
fixer's note as `unsettled`.

The rule: `status` only when a judge answered; a record no judge answered has
none and says why (`error`, or `unjudged` with a typed reason); it is never
an answer, a failed call is asked again, and a no-call record is made again
only when its inputs change (#1558); and every reader words it as no judge
answered.

Real paths: `_redrive_task_required` → `_contradiction_verdict` over a real
git repository and a real installed view (the `Judged` world of
`test_redrive_judge_every_broken_case`), the real
`_redrive_judge_base_form_trades`, `_task_contradiction_verdict`,
`_redrive_defect_case_record`, `_set_aside_question` and `_redrive_note`.
The pending count is pinned on the real `_run_delivery_redrive` in
`test_redrive_unjudged_break_not_contested`, whose pytest cases the TS-only
facts script cannot read. Stubbed: `claude_p`, and the facts
script's process boundary (`_probe_case_facts_placed`) where a test needs a
case it cannot read.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_contradiction_judge import EXCLUSIVE
from tests.test_defect_case_one_adjudication import CID, _defect_note
from tests.test_defect_rollback_is_no_verdict import _entry
from tests.test_delivery_detection import _facts_for
from tests.test_redrive_judge_every_broken_case import (_answer, _case,
                                                        _direct)
from tests.test_task_contradiction_judge import World as TaskWorld
# Its autouse isolation (B*'s host PSI pinned quiet, `_DEPS_INSTALLED`
# cleared) applies to every `World` here too.
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401

COULD_NOT_SETTLE = "could not settle"


def _resolver(answer: str) -> dict:
    """An intent resolver's settled, trusted answer quoting the task."""
    return {"decision": f"{answer}.", "answer": answer, "status": "settled",
            "evidence": [{"source": "task", "quote": "make add return the sum",
                          "locator": "task.md"}]}


def test_a_case_no_judge_could_be_asked_about_is_never_reused_as_an_answer(
        leerie, tmp_path, monkeypatch):
    """The facts script cannot read the case: no call, a record with no
    `status` that says why, never an answer. The next group, its inputs and
    tree unchanged, reads that record again with no facts run and no call
    charged to its batch (#1558). Its intent question says no judge could
    be asked."""
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, 1)
    reads: list[str] = []

    async def unreadable(st, tree, src, rel, case):
        reads.append(case)
        return {"error": "facts_failed: not a TS file"}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", unreadable)
    asked: list[str] = []

    async def claude_p(**kw):
        assert kw["schema_key"] == "intent_resolver", kw["schema_key"]
        asked.append(kw["user_prompt"])
        return _resolver("no")
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    rec: dict = {}
    for rnd in (1, 2):
        got = asyncio.run(leerie._redrive_task_required(
            w.st, w._caps(), {}, {}, w.staging, rec, rows, {0: probe},
            rnd=rnd, gi=0))
        assert got == {}
    vs = rec["contradiction_verdicts"]
    assert [(v["round"], v.get("unjudged"), "status" in v,
             "reused_from" in v) for v in vs] == [
        (1, "facts_unreadable", False, False)]
    assert not any(leerie._contradiction_answered(v) for v in vs)
    # The facts were read once (the pinned side and the probe); the second
    # group reads the first group's record, and neither spent its batch.
    assert len(reads) == 2
    assert calls == []
    assert leerie._redrive_newly_judged(rec, 1, 0) == set()
    assert leerie._redrive_newly_judged(rec, 2, 0) == set()
    # The resolver is asked once (its question is the case's), and the
    # question says no judge was asked, and why, never that one could not
    # settle the pair.
    assert len(asked) == 1
    [q] = [q["question"] for q in w.st.data["intent_questions"].values()]
    assert ("No independent judge's verdict on whether one implementation "
            "can pass both could be read (the facts script could not read a "
            "case's assertions).") in q
    assert COULD_NOT_SETTLE not in q
    assert [v["intent_decision"] for v in vs] == ["no"]


def test_a_case_no_judge_answered_ends_no_group_s_judging(
        leerie, tmp_path, monkeypatch):
    """The first break's facts cannot be read, so no judge answers it; it
    is no verdict, so it neither settles nor stops the judging: the next
    case is judged in the same group, and the task contradicts it."""
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, 2)

    async def facts(st, tree, src, rel, case):
        if "test_equal_1_" in case:
            return {"error": "facts_failed: not a TS file"}
        return {**_facts_for(Path(src).read_text()), "title": case}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", facts)

    async def claude_p(**kw):
        if kw["schema_key"] == "intent_resolver":
            return _resolver("no")
        assert kw["schema_key"] == "contradiction_judge", kw["schema_key"]
        calls.append(2)
        return _answer(EXCLUSIVE, 2)
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    rows = sorted(rows, key=lambda r: r["id"])
    assert [r["id"] for r in rows] == [_case(1), _case(2)]
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, {}, rows, {0: probe},
        rnd=1, gi=0))
    assert calls == [2]
    assert list(got) == [_case(2)]
    assert got[_case(2)]["status"] == "exclusive"


def test_a_trade_no_judge_answered_is_decided_only_by_the_resolver_s_yes(
        leerie, tmp_path, monkeypatch):
    """A base-form trade whose verdict no judge answered stays undecided
    unless the intent resolver settles its case task-required; then the
    trade is decided with no status (no judge answered) and the case is the
    run's to change."""
    w = TaskWorld(leerie, tmp_path)
    decision = {"d": "no"}

    async def verdict(st, caps, models, efforts, staging, rec, *, base, case,
                      item_index, probe, rnd, gi, fresh=True):
        v = {"case": case["id"], "file": case["file"],
             "item_index": item_index, "round": rnd, "group": gi,
             "unjudged": "facts_unreadable"}
        rec.setdefault("contradiction_verdicts", []).append(v)
        return v

    async def intent(st, caps, models, efforts, v):
        assert leerie._contradiction_asks(v)
        v["intent_qid"], v["intent_decision"] = "q", decision["d"]
    monkeypatch.setattr(leerie, "_contradiction_verdict", verdict)
    monkeypatch.setattr(leerie, "_contradiction_intent", intent)
    monkeypatch.setattr(leerie, "_diff_base", lambda st: "base")
    rec = {"base_form_trades": [
        {"case": CID, "file": "tests/test_client.py", "item_index": 0,
         "probe": {"dir": "d", "file": "p.py"}, "round": 1, "group": 0}]}
    got = asyncio.run(leerie._redrive_judge_base_form_trades(
        w.st, {}, {}, {}, tmp_path, rec))
    assert got == []
    [t] = rec["base_form_trades"]
    assert "status" not in t and "rule" not in t
    decision["d"] = "yes"
    got = asyncio.run(leerie._redrive_judge_base_form_trades(
        w.st, {}, {}, {}, tmp_path, rec))
    assert got == [CID]
    assert (t["status"], t["rule"]) == (None, "task_required")


def test_a_task_verdict_with_no_failing_line_says_no_judge_was_asked(
        leerie, tmp_path, monkeypatch):
    """No failing line of the base form: no call, a returned record with no
    `status` that says why, nothing stored."""
    w = TaskWorld(leerie, tmp_path)

    async def judge(**kw):
        raise AssertionError("no judge is asked")
    monkeypatch.setattr(leerie, "claude_p", judge)
    v = asyncio.run(leerie._task_contradiction_verdict(
        w.st, {}, {}, {}, {"id": CID, "file": "tests/test_client.py",
                           "message": "x", "line": None},
        base="b", head="h", pinned_text="x = 1\n"))
    assert (v.get("unjudged"), "status" in v) == ("no_failing_line", False)
    assert leerie._judge_status_text(v) == (
        "no judge answered (the failure names no line of the case's base "
        "form, or the run has no task)")
    assert w.st.data.get("task_contradiction_verdicts") in (None, [])


@pytest.mark.parametrize("answered", [False, True])
def test_a_rolled_back_case_with_no_answered_task_verdict_says_so_everywhere(
        leerie, tmp_path, answered):
    """The defect-case rollback records the latest answered task verdict, or
    none; the declared conflict's reason, the set-aside question and the
    fixer's note each say no judge answered when none did — and a judge's
    real answer is still named as one."""
    w = TaskWorld(leerie, tmp_path)
    # A failed call is the only record: no judge answered.
    w.st.data["task_contradiction_verdicts"] = [
        {"case": CID, "file": "tests/test_client.py", "key": "k-err",
         "error": "WorkerError: down"}]
    if answered:
        w.st.data["task_contradiction_verdicts"].append(
            {"case": CID, "status": "both_can_hold", "key": "k-both",
             "mutually_exclusive": False,
             "explanation": "keep the 500 branch behind the flag"})
    rec: dict = {}
    rows = [{"id": CID, "file": "tests/test_client.py"}]
    for rnd, key in ((4, "solution-defect-k1"), (8, "solution-defect-k2")):
        leerie._redrive_defect_case_record(
            w.st, rec, [_defect_note(key)], rows, rnd=rnd, gi=1,
            pre_sha=f"p{rnd}", commit=f"c{rnd}")
    status = "both_can_hold" if answered else None
    assert [e["verdict"]["status"]
            for e in rec["defect_case_rollbacks"][CID]] == [status, status]
    [c] = rec["conflicts"]
    if answered:
        assert ("the task-contradiction judge's latest verdict on the case "
                "is both_can_hold — neither side is driven again"
                in c["reason"])
    else:
        assert ("(r4g1, r8g1), and no task-contradiction judge answered on "
                "the case (the judge's call failed) — neither side is driven "
                "again" in c["reason"])
        assert "unsettled" not in c["reason"]
    # The set-aside question about a finding on the pair's file.
    w.st.data["delivery_redrive"] = rec
    finding = {"finding_id": "prs-0", "kind": "band_aid", "item": 0,
               "where": "client.py:1-2", "file": "client.py",
               "quote": "if status == 500:", "text": "added for the old case"}
    entry = {"finding_id": "prs-0", "reason_kind": "larger_change",
             "quote": "the existing test pins it"}
    q = leerie._set_aside_question(finding, entry, w.st)
    assert f"broke the existing test case `{CID}`" in q
    if answered:
        assert ("answered `both_can_hold`: \"keep the 500 branch behind the "
                "flag\"." in q)
    else:
        assert ("no independent judge answered whether the task requires "
                "changing it (the judge's call failed)." in q)
        assert "answered `" not in q
    # The fixer's note on the next defect on that file.
    pinned = leerie._redrive_defect_pinned_cases(rec, "client.py")
    note = {**_defect_note("solution-defect-k3"), "pinned_cases": pinned,
            "why": "w", "concrete_case": "c", "exercised": []}
    text = leerie._redrive_note([note], rnd=9, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    [pc] = _entry(text)["pinned_cases"]
    assert pc["judge_verdict"] == status
    assert "`judge_verdict` is its answer — null when no judge answered" \
        in text
