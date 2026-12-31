"""A pinned case no verdict reads is no evidence either way (DESIGN §8 *A
pinned case no verdict reads is no evidence either way*, issue #1383).

A re-drive group whose commit made an item's probe pass while breaking cases
an existing test pins is rolled back. Whether the item's probe is then
contested, or first given its one keep-both swing, rests on the
contradiction verdicts on those cases. A case can carry none: past the
judge's bound, a judge call that failed (`error`), judging that never
reached it. Such a case is unadjudicated, and it is read neither as a
conflict (it never contests) nor as a verdict against the implementation
(it never withholds the swing, which keeps it too). Measured on #1383: a
round broke 20 cases of one test file the run had changed; nothing judged
it, no swing was scheduled, and the rollback spent the item's last turn.

These drive the real pure decision functions the re-drive's contest point
calls (`_redrive_keep_both_schedule`, `_redrive_contest_items`,
`_redrive_passing_rollback`); the end-to-end break past the judge's bound
is `tests/test_redrive_unjudged_break_not_contested.py`.
"""
from __future__ import annotations


def _note(i: int = 0) -> dict:
    return {"kind": "unmet_item", "item_index": i, "item": f"item {i}",
            "claimed_by": ["s1"], "evidence_keys": [f"falsifier:k{i}"],
            "probe": {"dir": "/d", "file": f"p{i}.test.ts",
                      "case_name": "c", "reason": "r"},
            "evidence": "e"}


PINNED = [{"id": "f.test.ts :: a", "file": "f.test.ts"},
          {"id": "f.test.ts :: b", "file": "f.test.ts"}]


def test_two_broken_cases_no_verdict_get_one_swing_keeping_both(leerie):
    """The issue's scenario: two pinned cases broken and neither judged (no
    base to judge against, or past the bound). Before: no swing (every case
    had to carry `both_can_hold`) and the item contested on no verdict. Now:
    its one swing, keeping both cases, and no contest."""
    rec: dict = {"contradiction_verdicts": []}
    sched = leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], PINNED, rnd=1, gi=0)
    assert sched == {0}
    [n] = rec["keep_both_open"]
    assert n["key"] == leerie._keep_both_key(
        0, ["f.test.ts :: a", "f.test.ts :: b"])
    assert n["escalation"] is True
    assert n["keep_pinned"] == ["f.test.ts :: a", "f.test.ts :: b"]
    assert leerie._redrive_contest_items(rec, [], PINNED) == []


def test_a_failed_judge_call_is_no_verdict(leerie):
    """A judge call that failed (`error`, status left `unsettled`)
    adjudicated nothing: it neither blocks the swing nor contests — and the
    `both_can_hold` beside it contests nothing either (#1524)."""
    rec: dict = {"contradiction_verdicts": [
        {"item_index": 0, "case": "f.test.ts :: a", "status": "both_can_hold",
         "mutually_exclusive": False},
        {"item_index": 0, "case": "f.test.ts :: b", "status": "unsettled",
         "error": "WorkerError: rate limited"}]}
    assert leerie._redrive_contest_items(rec, [0], PINNED) == []
    assert leerie._redrive_adjudicated(rec, 0, PINNED) == [
        rec["contradiction_verdicts"][0]]
    assert leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], PINNED, rnd=1, gi=0) == {0}
    assert rec["keep_both_open"][0]["keep_pinned"] == [
        "f.test.ts :: a", "f.test.ts :: b"]
    only_error = {"contradiction_verdicts": [
        rec["contradiction_verdicts"][1]]}
    assert leerie._redrive_contest_items(only_error, [0], PINNED) == []


def test_only_an_irreconcilable_verdict_contests(leerie):
    """After the swing for these cases is spent, an item contests only on a
    verdict that calls one of them irreconcilable (#1524); one whose break
    only a `both_can_hold` verdict reads is not contested and is a passing
    rollback (its key read unhanded again the first time) like any other."""
    kept = [c["id"] for c in PINNED]
    driven = {f"keep_both:{i}": {"item_index": i, "keep_pinned": kept,
                                 "attempts": [{"outcome": "not_kept"}]}
              for i in (0, 1)}
    rec: dict = {"keep_both_driven": driven, "contradiction_verdicts": [
        {"item_index": 0, "case": "f.test.ts :: a",
         "status": "both_can_hold", "mutually_exclusive": False},
        {"item_index": 1, "case": "f.test.ts :: a",
         "status": "unsettled", "mutually_exclusive": True}]}
    live = [_note(0), _note(1)]
    assert leerie._redrive_keep_both_schedule(
        rec, live, [0, 1], PINNED, rnd=2, gi=0) == set()
    contest = leerie._redrive_contest_items(rec, [0, 1], PINNED)
    assert contest == [1]
    ge = {"probes_after": {"0": "pass", "1": "pass"},
          "probe_conflict": {"items": contest, "tests": PINNED}}
    assert leerie._redrive_passing_rollback(ge, live) == [
        (0, ["falsifier:k0"])]


def test_an_irreconcilable_verdict_still_withholds_the_swing(leerie):
    """What did not change: a verdict on an open case that is neither
    `both_can_hold` nor task-required — an `unsettled` the intent resolver
    did not decide `yes`, a run-written case's `exclusive` — contests at
    once, whatever the other cases carry, when a judge gave it (its answer
    recorded); an `unsettled` no judge gave is no verdict (#1533)."""
    for v in ({"status": "unsettled", "mutually_exclusive": True},
              {"status": "unsettled", "intent_decision": "no",
               "mutually_exclusive": True},
              {"status": "exclusive", "form": "run",
               "mutually_exclusive": True}):
        rec: dict = {"contradiction_verdicts": [
            {"item_index": 0, "case": "f.test.ts :: b", **v}]}
        assert leerie._redrive_keep_both_schedule(
            rec, [_note(0)], [0], PINNED, rnd=1, gi=0) == set()
        assert leerie._redrive_contest_items(rec, [0], PINNED) == [0]


def test_a_verdict_on_another_item_or_case_reads_nothing_here(leerie):
    """The verdicts that adjudicate an item's break are its own, on the
    cases still in question: another item's, or one on a case no longer
    open, are not."""
    rec: dict = {"contradiction_verdicts": [
        {"item_index": 1, "case": "f.test.ts :: a", "status": "unsettled"},
        {"item_index": 0, "case": "g.test.ts :: z", "status": "unsettled"}]}
    assert leerie._redrive_adjudicated(rec, 0, PINNED) == []
    assert leerie._redrive_contest_items(rec, [0], PINNED) == []
    assert leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], PINNED, rnd=1, gi=0) == {0}


def test_a_case_an_earlier_verdict_settled_task_required_blocks_nothing(
        leerie):
    """A break past the judge's bound is not judged again, but a case of it
    an earlier group's verdict settled task-required (an `unsettled` verdict
    the intent resolver decided `yes`) is still recorded. It conflicts with
    no item: it neither blocks the swing nor contests, and it is no case to
    keep. (The saved run behind #1383: 20 cases broken, two of them settled
    so one group earlier.)"""
    settled = {"item_index": 0, "case": "f.test.ts :: a",
               "status": "unsettled", "intent_decision": "yes"}
    assert leerie._contradiction_rule(settled) == "task_required"
    rec: dict = {"contradiction_verdicts": [settled]}
    assert leerie._redrive_adjudicated(rec, 0, PINNED) == []
    assert leerie._redrive_contest_items(rec, [0], PINNED) == []
    assert leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], PINNED, rnd=1, gi=0) == {0}
    assert rec["keep_both_open"][0]["keep_pinned"] == ["f.test.ts :: b"]
