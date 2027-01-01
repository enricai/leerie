"""A keep-both swing before a reconcilable probe is contested (DESIGN §8
*Delivery re-drive* rule 4, *A keep-both swing before a reconcilable probe is
contested*).

When making a required item's probe pass broke a case an existing test pins
AND the contradiction judge found both CAN hold (`both_can_hold`), the probe
is not contested at once: its item gets one escalated keep-both swing for the
broken cases on `MODEL_KEEP_BOTH_ESCALATION` at `EFFORT_KEEP_BOTH_ESCALATION` before the
conflict rule could contest it. The swing is the item's for one set of cases
(`keep_pinned`): a swing that still breaks those cases spends the set, never
swung again, and the probe is then contested only on a verdict that calls a
case irreconcilable — a `both_can_hold` verdict is no such evidence (#1524), so
the item is driven again on the normal path within its rounds.

The behavioural tests drive the real `_run_delivery_redrive` over the real
git repository and real pytest of `test_shown_probe_contest`'s World (the same
probe-re-run, failing-test-ID B* confirmation, base-form check). Only
`claude_p` (the implementer) and `_contradiction_verdict` are stubbed: the
real contradiction judge reads TS assertion spans and answers `unsettled` for
this Python World, so the judge's `both_can_hold`/`unsettled` verdict is
injected directly, recorded in `rec` exactly as the real path records it.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    FITTED,
    HONEST,
    PIN_ID,
    PIN_REL,
    PROBE_REL,
    World,
    _groups,
    _quiet_host,
)


def _inject_verdict(leerie, monkeypatch, status: str) -> None:
    """Make the contradiction judge answer `status` for every (pinned case,
    probe) pair, recording the verdict in `rec` as `_contradiction_verdict`
    does. The intent resolver is a no-op (consulted only on `unsettled`, and
    these tests never want an intent `yes` to make a case task-required)."""
    async def verdict(st, caps, models, efforts, staging, rec, *, base,
                      case, item_index, probe, rnd, gi, fresh=True):
        # A verdict the judge answered: its answer fields are recorded.
        v = {"case": str(case.get("id") or ""), "file": case.get("file"),
             "item_index": item_index, "probe_test_file": probe.get("file"),
             "round": rnd, "group": gi, "status": status,
             "mutually_exclusive": status != "both_can_hold"}
        rec.setdefault("contradiction_verdicts", []).append(v)
        return v

    async def intent(st, caps, models, efforts, v):
        return None
    monkeypatch.setattr(leerie, "_contradiction_verdict", verdict)
    monkeypatch.setattr(leerie, "_contradiction_intent", intent)


def _drive(w, leerie, monkeypatch, *, rounds: int = 3):
    """Run the real re-drive, recording each implementer call's model, effort
    and prompt. Returns `(rec, calls)`."""
    calls: list[dict] = []

    async def fake_claude_p(**kw):
        assert kw["schema_key"] == "implementer", kw["schema_key"]
        calls.append({"model": kw["model"], "effort": kw["effort"],
                      "prompt": kw["user_prompt"]})
        w.kw = kw
        edit = w.edits.pop(0) if w.edits else None
        if edit:
            edit(w)
        ans = w.answers.pop(0) if w.answers else {}
        return {"status": "complete", "summary": "done", **ans}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    caps = w._caps()
    caps["subtask_redrive_rounds"] = rounds
    asyncio.run(leerie._run_delivery_redrive(
        w.st.run_dir, w.st, caps, {"implementer": "sonnet"},
        {"implementer": "low"}))
    return w.st.data["delivery_redrive"], calls


# --- behavioural, over the real loop -------------------------------------

def test_reconcilable_probe_gets_one_keep_both_swing_then_keeps_both(
        leerie, tmp_path, monkeypatch):
    """Round 1 makes the probe pass (HONEST) and breaks the pinned case; the
    judge says both_can_hold, so the probe is scheduled for one keep-both
    swing, NOT contested, and the group is rolled back. Round 2 drives that
    swing on opus/high; its commit (FITTED) makes the probe pass AND keeps
    the pinned case, so it is kept and the item is met."""
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    # Exactly two drives: the probe, then the one keep-both swing. A kept
    # swing credits the item met in its own round — no wasted third drive.
    g1, g2 = _groups(rec)
    # Round 1: scheduled, not contested, rolled back.
    assert g1["probes_after"] == {"0": "pass"}
    assert g1["rolled_back"] is True
    assert g1.get("keep_both_scheduled") == [0]
    assert "probe_conflict" not in g1
    assert rec["contested_probes"] == []
    assert [n["item_index"] for n in rec["keep_both_open"]] == [0]
    assert rec["keep_both_open"][0]["keep_pinned"]  # names the pinned case(s)
    assert any(PIN_ID in c for c in rec["keep_both_open"][0]["keep_pinned"])
    # Round 2: the swing ran on opus/high (never the sonnet/low default).
    assert len(calls) == 2
    assert calls[1]["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION == "opus"
    assert calls[1]["effort"] == leerie.EFFORT_KEEP_BOTH_ESCALATION == "high"
    # The prompt showed it as a keep_both_case with the probe and keep_pinned.
    assert "keep_both_case" in calls[1]["prompt"]
    assert PROBE_REL in calls[1]["prompt"]
    # The swing kept both.
    assert g2["probes_after"] == {"0": "pass"}
    assert not g2.get("rolled_back")
    assert _git(w.staging, "show", "HEAD:calc.py") == FITTED.rstrip("\n")
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    # Bounded: the set is recorded driven and kept, under its item's key.
    [kb] = rec["keep_both_open"]
    d = rec["keep_both_driven"][kb["key"]]
    assert d["attempts"][-1]["outcome"] == "kept"
    assert d["attempts"][-1]["model"] == "opus"


def test_a_swing_that_still_breaks_the_pin_is_not_repeated_nor_contested(
        leerie, tmp_path, monkeypatch):
    """The swing is bounded to one per set of cases. Round 1 schedules it;
    round 2's swing (HONEST again) makes the probe pass but still breaks the
    same pinned case. That set is spent, so it is NOT re-scheduled — and its
    only verdict is `both_can_hold`, no evidence of a conflict, so it is not
    contested either (#1524): later rounds drive the item again on the
    normal path (sonnet), and the run ends with it unmet."""
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": HONEST + "# again\n"})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=4)
    gs = _groups(rec)
    assert gs[0].get("keep_both_scheduled") == [0]
    # Exactly one swing was ever scheduled.
    assert sum(1 for g in gs if g.get("keep_both_scheduled")) == 1
    # Round 2 ran the swing on opus/high and it did not keep both.
    assert calls[1]["model"] == "opus" and calls[1]["effort"] == "high"
    [d] = rec["keep_both_driven"].values()
    assert d["attempts"][-1]["outcome"] == "not_kept"
    # Never contested on a `both_can_hold` verdict: driven again instead.
    assert rec["contested_probes"] == []
    assert all("probe_conflict" not in g for g in gs)
    assert len(gs) > 2 and len(calls) == len(gs)
    assert [(c["model"], c["effort"]) for c in calls[2:]] == [
        ("sonnet", "low")] * (len(calls) - 2)
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_an_unsettled_probe_gets_no_swing_and_contests_at_once(
        leerie, tmp_path, monkeypatch):
    """Regression-safety: only a `both_can_hold` verdict earns a swing. An
    `unsettled` conflict (the judge could not verify a joint implementation)
    gets no keep-both note and contests at once, exactly as before this
    mechanism — no extra escalated round spent on a conflict the judge did
    not find reconcilable."""
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "unsettled")
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert g["rolled_back"] is True
    assert "keep_both_scheduled" not in g
    assert rec["keep_both_open"] == []
    assert rec["keep_both_driven"] == {}
    assert [c["item_index"] for c in rec["contested_probes"]] == [0]
    assert len(calls) == 1


def test_a_sibling_group_never_contests_an_item_before_its_swing(
        leerie, tmp_path, monkeypatch):
    """#683: two subtasks claim item 0 in different files, so a round has two
    groups, each handed the item. Group 0 makes the probe pass (HONEST),
    breaks the pinned case, and schedules the item's one keep-both swing.
    Group 1 of the same round must not be handed the item: handed it, it
    broke the same `both_can_hold` case and contested the item before its
    swing ran. Then round 2's swing (opus/high, FITTED) keeps both, and the
    round's later group is not handed the item either."""
    w = World(leerie, tmp_path)
    plan_p = w.st.run_dir / "plan.json"
    plan = json.loads(plan_p.read_text())
    plan["subtasks"]["s2"] = {
        "id": "s2", "title": "Other", "intent": "other",
        "change_kind": "fix", "files_likely_touched": ["other.py"],
        "claims": {"sites": [], "items": [
            {"item_index": 0, "kind": "deliverable"}]}}
    plan_p.write_text(json.dumps(plan))
    w.st.data["subtask_status"]["s2"] = "complete"
    _inject_verdict(leerie, monkeypatch, "both_can_hold")

    # The swing is the opus call; any other drive writes the honest fix that
    # breaks the pin. (Every prompt names `keep_both_case` in its kind
    # legend, so the prompt cannot tell them apart.)
    class Edits(list):
        def pop(self, i: int = 0):
            return lambda w: w.commit({"calc.py": FITTED if (
                w.kw["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION)
                else HONEST})

        def __bool__(self) -> bool:
            return True
    w.edits = Edits()
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    r1, r2 = rec["rounds"][:2]
    assert [g["members"] for g in r1["groups"]] == [["s1"], ["s2"]]
    g10, g11 = r1["groups"]
    # Round 1, group 0: scheduled the swing, not contested, rolled back.
    assert g10["probes_after"] == {"0": "pass"}
    assert g10.get("keep_both_scheduled") == [0]
    assert g10["rolled_back"] is True
    # Round 1, group 1: not handed the item — nothing left to drive.
    assert g11.get("skipped") == "nothing_left"
    assert "probe_conflict" not in g11
    # Nobody contested it.
    assert rec["contested_probes"] == []
    # Round 2: the swing ran on opus/high and kept both; the round's later
    # group was not handed the item it had just driven.
    g20, g21 = r2["groups"]
    assert g20["notes"] == ["keep_both_case"]
    assert g20["probes_after"] == {"0": "pass"}
    assert not g20.get("rolled_back")
    assert g21.get("skipped") == "nothing_left"
    assert [(c["model"], c["effort"]) for c in calls] == [
        ("sonnet", "low"), ("opus", "high")]
    [d] = rec["keep_both_driven"].values()
    assert [a["outcome"] for a in d["attempts"]] == ["kept"]
    assert _git(w.staging, "show", "HEAD:calc.py") == FITTED.rstrip("\n")
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_swing_past_the_cap_is_told_its_round_and_no_budget(
        leerie, tmp_path, monkeypatch):
    """The note names the round's ordinal and no budget it is a round "of"
    (DESIGN §8 *Delivery re-drive* rule 8, *The note names its round and
    states no budget*; #981). With `subtask_redrive_rounds` at 1, round 1
    draws the member's one round and round 2 is the keep-both swing, which
    runs past that cap drawing nothing: the note had told its worker "round
    2 of 1", a budget it was not past."""
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=1)
    # The swing ran past the cap: two drives, the member's counter at 1.
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert [g.get("escalation_swing", False) for g in _groups(rec)] == [
        False, True]
    heads = [c["prompt"][c["prompt"].index("DELIVERY RE-DRIVE"):]
             .split("\n", 1)[0] for c in calls]
    assert [h[:h.index(".") + 1] for h in heads] == [
        "DELIVERY RE-DRIVE (round 1).", "DELIVERY RE-DRIVE (round 2)."]


# --- pure-function guards (fast, no World) --------------------------------

def _note(i: int = 0):
    return {"kind": "unmet_item", "item_index": i, "item": f"item {i}",
            "claimed_by": ["s1"],
            "probe": {"dir": "/d", "file": f"p{i}.test.ts",
                      "case_name": "c", "reason": "r"},
            "evidence": "e"}


def test_schedule_only_when_every_broken_case_is_both_can_hold(leerie):
    """No verdict on an item's broken pinned cases may be other than
    `both_can_hold`; one `unsettled`/`exclusive` case means no clean joint
    target, so no swing — it contests. A case with no verdict blocks
    nothing."""
    pinned = [{"id": "f.ts :: a"}, {"id": "f.ts :: b"}]
    rec = {"contradiction_verdicts": [
        {"item_index": 0, "case": "f.ts :: a", "status": "both_can_hold",
         "mutually_exclusive": False},
        {"item_index": 0, "case": "f.ts :: b", "status": "unsettled",
         "mutually_exclusive": True}]}
    sched = leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], pinned, rnd=1, gi=0)
    assert sched == set()
    assert rec.get("keep_both_open", []) == []
    # Flip the second to both_can_hold: now it schedules, keeping both cases.
    rec["contradiction_verdicts"][1]["status"] = "both_can_hold"
    sched = leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], pinned, rnd=1, gi=0)
    assert sched == {0}
    [n] = rec["keep_both_open"]
    assert n["kind"] == "keep_both_case"
    assert n["key"] == leerie._keep_both_key(0, ["f.ts :: a", "f.ts :: b"])
    assert n["escalation"] is True and n["claimed_by"] == ["s1"]
    assert n["keep_pinned"] == ["f.ts :: a", "f.ts :: b"]
    # A pinned case left UNJUDGED — no verdict at all — is no evidence
    # either way (DESIGN §8 *A pinned case no verdict reads is no evidence
    # either way*, #1383): it blocks nothing, and the swing keeps it too.
    rec2 = {"contradiction_verdicts": [
        {"item_index": 0, "case": "f.ts :: a", "status": "both_can_hold",
         "mutually_exclusive": False}]}
    assert leerie._redrive_keep_both_schedule(
        rec2, [_note(0)], [0], pinned, rnd=1, gi=0) == {0}
    assert rec2["keep_both_open"][0]["keep_pinned"] == [
        "f.ts :: a", "f.ts :: b"]
    # Judging stops behind a case no item reconciles, and that case's own
    # verdict blocks the swing: what sits behind it never decides.
    rec3 = {"contradiction_verdicts": [
        {"item_index": 0, "case": "f.ts :: a", "status": "unsettled",
         "mutually_exclusive": True}]}
    assert leerie._redrive_keep_both_schedule(
        rec3, [_note(0)], [0], pinned, rnd=1, gi=0) == set()
    assert rec3.get("keep_both_open", []) == []


def test_schedule_is_bounded_to_one_per_set(leerie):
    pinned = [{"id": "f.ts :: a"}]
    rec = {"contradiction_verdicts": [
        {"item_index": 0, "case": "f.ts :: a", "status": "both_can_hold"}],
        "keep_both_driven": {"keep_both:0": {
            "item_index": 0, "keep_pinned": ["f.ts :: a"],
            "attempts": [{"outcome": "x"}]}}}
    # Its set already driven: never scheduled again.
    assert leerie._redrive_keep_both_schedule(
        rec, [_note(0)], [0], pinned, rnd=2, gi=0) == set()
    assert rec.get("keep_both_open", []) == []


def test_keep_both_open_offers_until_one_finished_attempt(leerie):
    note = {"kind": "keep_both_case", "key": "keep_both:0", "item_index": 0}
    rec = {"keep_both_open": [note], "keep_both_driven": {}}
    assert leerie._redrive_keep_both_open(rec) == [note]
    # An interrupted attempt does not finish it.
    rec["keep_both_driven"]["keep_both:0"] = {"attempts": [
        {"outcome": "interrupted"}]}
    assert leerie._redrive_keep_both_open(rec) == [note]
    # One finished attempt closes it.
    rec["keep_both_driven"]["keep_both:0"]["attempts"].append(
        {"outcome": "not_kept"})
    assert leerie._redrive_keep_both_open(rec) == []


def _open(leerie, n, *, readings, answered=(), keep_both_open=()):
    # A group's start: the swing withholds what it drives, then the open
    # rule reads what is left (#1576).
    n = leerie._redrive_swing_withheld(
        n, {i: {"probe": True, "parts": []} for i in keep_both_open})
    return n is not None and leerie._redrive_open_at_start(
        n, failing=(), held=(), cleared=(), settled=(), readings=readings,
        answered=set(answered))


def test_route_table_and_open_rule(leerie):
    r = leerie._REDRIVE_ROUTES["keep_both_case"]
    assert r == {"owner": "claimers", "open": "read", "runnable": None}
    n = {"kind": "keep_both_case", "key": "keep_both:0", "item_index": 0,
         "reading": "swing"}
    assert _open(leerie, n, readings={"keep_both:0": "swing"},
                 keep_both_open={0}) is True
    # Its one attempt finished: no longer offered, so no longer open.
    assert _open(leerie, n, readings={}) is False


def test_an_item_waits_for_its_pending_swing(leerie):
    """An item's note is not open while its own keep-both swing is scheduled
    and unfinished (`keep_both_open`); another item's swing leaves it open,
    and a swing that answered it closes it."""
    n = {"kind": "unmet_item", "key": "item-0", "item_index": 0,
         "reading": "r1"}
    now = {"item-0": "r1"}
    assert _open(leerie, n, readings=now) is True
    assert _open(leerie, n, readings=now, keep_both_open={1}) is True
    assert _open(leerie, n, readings=now, keep_both_open={0}) is False
    ge = {"probes_after": {"0": "pass"}}
    leerie._redrive_record_turn(ge, [
        {"kind": "keep_both_case", "key": "keep_both:0", "item_index": 0,
         "reading": "swing", "probe": {"file": "p"},
         "item_asks": {"item-0": "r1"}}], ())
    assert ge["answered"]["item-0"] == "r1"
    assert _open(leerie, n, readings=now,
                 answered=leerie._redrive_answered(
                     {"rounds": [{"round": 1, "groups": [ge]}]}, "A", 2)
                 ) is False


def test_probe_sets_collects_keep_both_notes(leerie):
    """Hook that makes the swing's probe measurable: a keep_both_case note's
    probe joins the self-check sets, so its re-run produces a `probes_after`
    verdict (without it a kept swing would read as zero progress)."""
    kb = {"kind": "keep_both_case", "item_index": 3,
          "probe": {"dir": "/d", "file": "p3.test.ts"}}
    [s] = leerie._redrive_probe_sets([kb])
    assert s["item_index"] == 3 and s["defect_files"] == ["p3.test.ts"]


def test_note_renders_the_keep_both_clause_and_keep_pinned(leerie):
    n = {"kind": "keep_both_case", "key": "keep_both:0", "item_index": 0,
         "item": "add returns the sum",
         "probe": {"file": "p.test.ts", "case_name": "sums",
                   "reason": "subtracts"},
         "keep_pinned": ["t.ts :: pins zero"]}
    text = leerie._redrive_note(
        [n], rnd=1, merged=[], held_names=[],
        defect_shape="", selfcheck=None)
    assert "kind=keep_both_case means" in text
    assert "t.ts :: pins zero" in text          # the keep_pinned case is shown
    assert "p.test.ts" in text                   # the probe is shown
    assert "never weaken, edit or delete the pinned test" in text
