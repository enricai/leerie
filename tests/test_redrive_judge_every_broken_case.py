"""Every broken pinned case gets a contradiction verdict, in bounded batches
(DESIGN §8 *A pinned case no verdict reads is no evidence either way*; issue
#1533, following #1524).

The contradiction judge used to read a re-drive group's broken pinned cases
all or nothing: a commit breaking more than `_REDRIVE_CONTEST_TESTS_MAX` was
not judged at all, and no later group judged it either. A case the task
contradicts (`exclusive`) past that bound was never recognised as
task-required, so its item was driven to keep it until its rounds ran out
(measured: a TypeScript repository on 0.113.451, 13 cases broken, none ever
judged, the run `unconverged`).

Now what is bounded is the judge's calls, never which cases are read: a
group newly adjudicates at most `_REDRIVE_CONTEST_TESTS_MAX` cases, a case
past that batch is pending, and the next group that breaks it reuses every
recorded verdict and judges the next batch. An `unsettled` recorded with no
call is no verdict.

The World tests drive the real `_run_delivery_redrive` over a real git
repository and a real pytest (the `World` of `test_shown_probe_contest`, with
`test_redrive_unjudged_break_not_contested`'s pin file of `n` cases); only
`claude_p` (the implementer and the judge) and the facts script's process
boundary (`_probe_case_facts_placed`, which reads TypeScript only) are
stubbed.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

import tests.test_shown_probe_contest as contest
from tests.conftest import attempted_handed_targets
from tests.test_contradiction_judge import BOTH_CAN_HOLD, EXCLUSIVE
from tests.test_delivery_detection import _facts_for, _placed
from tests.test_redrive_unjudged_break_not_contested import (KEEPS_BOTH,
                                                             _drove, _pin_src)
from tests.test_shown_probe_contest import HONEST, PIN_REL, World
# Its autouse isolation (B*'s host PSI pinned quiet, `_DEPS_INSTALLED`
# cleared) applies to every `World` here too.
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401


def _case(k: int) -> str:
    return f"{PIN_REL} :: tests.test_pin.test_equal_{k}_is_zero"


def _pin_agrees(n: int) -> str:
    """The pin file rewritten to the item's behaviour: what a fix the task
    requires commits beside the code."""
    return "from calc import add\n\n\n" + "".join(
        f"def test_equal_{k}_is_zero():\n    assert add({k}, {k}) == {2 * k}\n\n\n"
        for k in range(1, n + 1))


def _order(n: int) -> list[int]:
    """The cases 1..n in the order the re-drive reads them: by case ID."""
    return sorted(range(1, n + 1), key=_case)


def _answer(base: dict, k: int) -> dict:
    """`base`'s answer for pinned case `k`, quoting that case's own assertion
    and the probe's, so code verifies the evidence."""
    return {**base, "evidence": [
        {"test": "pinned", "quote": f"assert add({k}, {k}) == 0"},
        {"test": "independent", "quote": "assert add(2, 3) == 5"}]}


class Judged(World):
    """`World` whose pin file holds `n` cases the honest fix breaks, whose
    judge answers `exclusive` on the cases in `exclusive` and `both_can_hold`
    on the rest, recording each case it was asked about per implementer
    turn. The facts script's title is the case name, so the judge's prompt
    names the pinned case it is asked about."""

    def __init__(self, leerie, tmp_path: Path, monkeypatch, n: int, *,
                 exclusive: set[int], rounds: int = 3):
        monkeypatch.setattr(contest, "PIN_SRC", _pin_src(n))
        super().__init__(leerie, tmp_path)
        self.n, self.exclusive, self.rounds = n, exclusive, rounds
        self.asked: list[list[int]] = [[]]
        monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
            lambda tree, src, case: {**_facts_for(Path(src).read_text()),
                                     "title": case}))

    def _caps(self) -> dict:
        return {**super()._caps(),
                "subtask_redrive_rounds": getattr(self, "rounds", 2)}

    def run(self, monkeypatch) -> dict:
        world = self

        async def fake_claude_p(**kw):
            if kw["schema_key"] == "contradiction_judge":
                [k] = {int(m) for m in re.findall(r"test_equal_(\d+)_is_zero",
                                                  kw["user_prompt"])}
                world.asked[-1].append(k)
                return _answer(EXCLUSIVE if k in world.exclusive
                               else BOTH_CAN_HOLD, k)
            assert kw["schema_key"] == "implementer", kw["schema_key"]
            world.asked.append([])
            world.calls.append({"prompt": kw["user_prompt"],
                                "sid": kw.get("sid")})
            edit = world.edits.pop(0) if world.edits else None
            if edit:
                edit(world)
            return attempted_handed_targets(
                kw, {"status": "complete", "summary": "done"})
        monkeypatch.setattr(self.L, "claude_p", fake_claude_p)
        asyncio.run(self.L._run_delivery_redrive(
            self.st.run_dir, self.st, self._caps(),
            {"implementer": "sonnet"}, {"implementer": "low"}))
        return self.st.data["delivery_redrive"]


def test_a_case_past_the_batch_the_task_contradicts_is_judged_and_the_item_converges(
        leerie, tmp_path, monkeypatch):
    """#1533 itself: the honest fix breaks MAX + 1 pinned cases, every one of
    which the task contradicts — the last one past the group's batch. The
    first group judges the batch (all `exclusive`, task-required), leaves
    the last one pending, and schedules the item's keep-both swing for it.
    The swing fixes the code and rewrites the pinned cases to the item's
    behaviour; the batch's cases are already in the run's task-required set,
    and it judges the pending one against the swing's probe in one call.
    Every break is settled task-required: the commit stands and the item is
    met. On origin/main no case is ever judged and the item ends unmet."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 1
    w = Judged(leerie, tmp_path, monkeypatch, n,
               exclusive=set(range(1, n + 1)))
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": HONEST,
                                   PIN_REL: _pin_agrees(n)})]
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    order = _order(n)
    last = order[-1]
    # Group 1: the batch of MAX cases judged, one call each; the last pending.
    assert w.asked[1] == order[:-1]
    assert first["contradiction_calls"] == leerie._REDRIVE_CONTEST_TESTS_MAX
    assert first["contradiction_pending"] == [_case(last)]
    assert first["rolled_back"] is True
    assert "probe_conflict" not in first
    assert sorted(t["id"] for t in first["task_required_cases"]) == sorted(
        _case(k) for k in order[:-1])
    # The pending case, no verdict calling it irreconcilable: its swing.
    assert first["keep_both_scheduled"] == [0]
    assert rec["keep_both_open"][0]["keep_pinned"] == [_case(last)]
    # Group 2, the swing: one call, on the pending case alone, against the
    # swing's probe — the batch's cases already in the run's task-required
    # set — and every break settled task-required: kept.
    assert w.asked[2] == [last]
    assert second["contradiction_calls"] == 1
    assert "contradiction_pending" not in second
    assert sorted(t["id"] for t in second["task_required"]) == sorted(
        _case(k) for k in range(1, n + 1))
    assert not second.get("rolled_back")
    assert rec["contested_probes"] == []
    assert (w.staging / "calc.py").read_text() == HONEST
    assert (w.staging / PIN_REL).read_text() == _pin_agrees(n)
    v = [x for x in rec["contradiction_verdicts"]
         if x["case"] == _case(last)]
    assert [x["status"] for x in v] == ["exclusive"]
    assert _case(last) in leerie._task_required_cases(w.st)
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_judged_both_can_hold_past_the_batch_they_stay_cases_to_keep(
        leerie, tmp_path, monkeypatch):
    """Every case judged `both_can_hold`: each is a case to keep. The first
    group judges its batch and its swing keeps every case, the pending one
    too; the swing breaks them all again, judges the last one (one call,
    the rest reused), contests nothing and is rolled back; the item is
    driven again to the fix that keeps both."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 1
    w = Judged(leerie, tmp_path, monkeypatch, n, exclusive=set())
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": HONEST + "\n"}),
               lambda w: w.commit({"calc.py": KEEPS_BOTH})]
    rec = w.run(monkeypatch)
    first, swing, third = _drove(rec)
    allc = sorted(_case(k) for k in range(1, n + 1))
    order = _order(n)
    assert w.asked[1] == order[:-1]
    assert first["contradiction_pending"] == [_case(order[-1])]
    assert first["keep_both_scheduled"] == [0]
    [kb] = rec["keep_both_open"]
    assert kb["keep_pinned"] == allc
    assert w.asked[2] == [order[-1]]
    assert swing["contradiction_calls"] == 1
    assert swing["rolled_back"] is True
    assert "probe_conflict" not in swing
    assert rec["contested_probes"] == []
    assert sorted(swing["new_failures"]) == allc
    assert not any(leerie._contradiction_rule(v) == "task_required"
                   for v in rec["contradiction_verdicts"])
    assert w.asked[3] == []
    assert not third.get("rolled_back")
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def _direct(leerie, tmp_path, monkeypatch, n: int):
    """A Judged world, a `claude_p` counting judge calls, its `n` base rows
    and the probe, for driving `_redrive_task_required` directly."""
    w = Judged(leerie, tmp_path, monkeypatch, n, exclusive=set())
    calls: list[int] = []

    async def judge(**kw):
        assert kw["schema_key"] == "contradiction_judge", kw["schema_key"]
        [k] = {int(m) for m in re.findall(r"test_equal_(\d+)_is_zero",
                                          kw["user_prompt"])}
        calls.append(k)
        return _answer(BOTH_CAN_HOLD, k)
    monkeypatch.setattr(leerie, "claude_p", judge)
    rows = [{"id": _case(k), "file": PIN_REL} for k in range(1, n + 1)]
    probe = {"dir": str(w.st.run_dir / "acceptance" / "probes" / "i0"),
             "file": w.probe_rel, "case_name": "test_add_returns_the_sum"}
    return w, calls, rows, probe


def test_a_resumed_group_spends_no_more_than_its_batch(leerie, tmp_path,
                                                       monkeypatch):
    """The batch is read from state: a group interrupted after newly
    judging some cases, resumed, judges only the rest of its batch — the
    verdicts it already recorded reused, never asked again — and the next
    group judges what is left."""
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    n = m + 5
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, n)
    rec: dict = {}
    # The interrupted pass: 4 cases judged by group (1, 0) before the crash.
    rows = sorted(rows, key=lambda r: r["id"])
    asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows[:4], {0: probe},
        rnd=1, gi=0))
    order = _order(n)
    assert calls == order[:4]
    # Resumed: the same group's pass over every break.
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {0: probe},
        rnd=1, gi=0))
    assert got == {}
    assert calls == order[:m]
    assert leerie._redrive_newly_judged(rec, 1, 0) == {
        _case(k) for k in order[:m]}
    # The next group: the batch's verdicts reused, the remaining 5 judged.
    asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {0: probe},
        rnd=2, gi=0))
    assert calls == order
    assert leerie._redrive_newly_judged(rec, 2, 0) == {
        _case(k) for k in order[m:]}


@pytest.mark.parametrize("n", [1, 10, 11, 25])
def test_calls_per_group_never_exceed_the_batch_and_every_case_is_reached(
        leerie, tmp_path, monkeypatch, n):
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, n)
    rec: dict = {}
    groups = 0
    while len(calls) < n:
        before = len(calls)
        asyncio.run(leerie._redrive_task_required(
            w.st, w._caps(), {}, {}, w.staging, rec, rows, {0: probe},
            rnd=groups + 1, gi=0))
        groups += 1
        assert 0 < len(calls) - before <= m
    assert sorted(calls) == list(range(1, n + 1))
    assert groups == -(-n // m)


def test_an_unsettled_no_judge_gave_is_no_verdict(leerie):
    """An `unsettled` recorded with no call (the facts script read no case;
    the record's shape before #1543, still on disk in runs that started
    earlier) and a failed call adjudicate nothing; a judge's `unsettled`
    does."""
    pinned = [{"id": "c1", "file": "f"}]
    no_call = {"case": "c1", "item_index": 0, "status": "unsettled",
               "failures": ["the pinned case's facts could not be read"]}
    failed = {"case": "c1", "item_index": 0, "status": "unsettled",
              "error": "boom"}
    judged = {"case": "c1", "item_index": 0, "status": "unsettled",
              "mutually_exclusive": True, "failures": ["x"]}
    for v in (no_call, failed):
        rec = {"contradiction_verdicts": [v]}
        assert leerie._redrive_adjudicated(rec, 0, pinned) == []
        assert leerie._redrive_contest_items(rec, [0], pinned) == []
    rec = {"contradiction_verdicts": [judged]}
    assert leerie._redrive_adjudicated(rec, 0, pinned) == [judged]
    assert leerie._redrive_contest_items(rec, [0], pinned) == [0]
