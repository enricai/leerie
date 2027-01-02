"""A worker's turn at a re-drive target is taken once (DESIGN §8 *Delivery
re-drive* rule 3 *A turn is taken once*; #1285, #944).

In one run a re-drive round ran 19 groups in a row on one item key handed on
a reading: each worker found nothing to change, committed nothing, and the
next group was handed the same key on the same tree. Earlier rules closed a
target one kind at a time; here every kind closes the same way. A turn that
leaves the tree as it was closes what it was handed for that round, and
`subtask_redrive_rounds` of them close it on that commit. A reading answered
stays closed until the target is read anew; executed evidence (a confirmed
probe, a held-out set, a merge check) is open again on any other commit it
fails on.

The real re-drive runs (`tests/test_delivery_redrive.py`'s World: a real git
repo, the real routing, group loop, ratchet and records). Only the workers
(`claude_p`), the judge's model call and the probe runner's report are
stubbed.
"""
from __future__ import annotations

import json

import pytest

from tests.test_delivery_redrive import World, _git
from tests.test_falsifier_probe_shown import (CASE, ITEMS, PROBE_REL, _row,
                                              _save_probe, _unmet)
from tests.test_judge_backed_item_answered import _world as _judge_world
from tests.test_solution_defect_driven_once import CASE as DEFECT_CASE
from tests.test_solution_defect_driven_once import _residual

CID = f"{PROBE_REL} :: {CASE}"
GOOD = "export const a = 1; // EXPORTED\n"


def _probe_world(leerie, tmp_path, monkeypatch) -> tuple[World, dict]:
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS, unmet=_unmet(),
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}],
                      "s2": [{"item_index": 0, "kind": "deliverable"}]})
    w.install(monkeypatch)
    inner = leerie._evaluate_acceptance_sets

    async def runner(st, caps, tree, sets, label, *, rev="HEAD",
                     confirm=True):
        # The probe's runner: its case passes once src/a.ts says EXPORTED,
        # reported as the real runner reports it (the passing cases and the
        # commit run), so the real `_saved_probe_rerun_verdict` records it.
        out = await inner(st, caps, tree, sets, label, rev=rev,
                          confirm=confirm)
        sha = _git(w.staging, "rev-parse", rev)
        text = w.a_text(rev)
        res = []
        for s_, r in zip(sets, out):
            rel = s_["defect_files"][0]
            if rel == PROBE_REL:
                ok = "EXPORTED" in text
                r = {**r, "passed": ok, "failing_files": [] if ok else [rel]}
                if ok:
                    r["passing_cases"] = {rel: [CID]}
            res.append({**r, "sha": sha})
        return res
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", runner)
    row = _row(_save_probe(w.st.run_dir), lead_sets=[])
    row["falsifier"]["samples"][0]["case_id"] = CID
    w.st.data["delivery_gate"].update(items=[row])
    w.st.save()
    return w, row


def test_a_later_group_is_not_handed_an_item_whose_probe_passes_on_its_start(
        leerie, tmp_path, monkeypatch):
    w, _row_ = _probe_world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write(GOOD)]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g0, g1 = rec["rounds"][0]["groups"]
    assert g0["members"] == ["s1"] and g1["members"] == ["s2"]
    # Group 0 made the probe pass, measured by its own re-run of it.
    assert g0["probes_after"] == {"0": "pass"}
    assert w.a_text(g0["post_sha"]) == GOOD.strip()
    # Group 1 starts on that commit: the item is closed there, never handed
    # on, and the group is skipped without a draw or a worker.
    assert g1["closed"] == ["item-0"]
    assert g1["skipped"] == "nothing_left"
    assert "pre_sha" not in g1 and "charge_draws" not in g1
    assert g1["notes"] == []
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0"]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert _git(w.staging, "rev-parse", "HEAD") == g0["post_sha"]


def test_a_later_group_is_still_handed_an_item_whose_probe_still_fails(
        leerie, tmp_path, monkeypatch):
    # The converse: group 0 does not make the probe pass, so group 1's start
    # reads no pass and the item reaches it as before.
    w, _row_ = _probe_world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // tried\n"),
               lambda w: (w.staging / "src" / "b.ts").write_text("// b\n")
               or _git(w.staging, "commit", "-qam", "b")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert g0["probes_after"] == {"0": "fail"}
    assert "closed" not in g1
    assert g1["notes"] == ["unmet_item"] and "pre_sha" in g1
    assert [c["sid"] for c in w.calls][:2] == ["delivery-redrive-r1-g0",
                                          "delivery-redrive-r1-g1"]
    assert '"kind": "unmet_item"' in w.calls[1]["prompt"]


# --- A reading, not a measurement ------------------------------------------

N = 6
DECLINED = {"text": None, "answers": [
    {"item_key": "0:judge", "answer": "not_attempted"}]}


def _claimed_by_many(w: World, *, item: bool = True) -> None:
    """N subtasks of one file each: N groups a round, each claiming item 0
    (or no item: a defect naming none of their files goes to them all)."""
    p = w.dir / "plan.json"
    plan = json.loads(p.read_text())
    claims = [{"item_index": 0, "kind": "deliverable"}] if item else []
    plan["subtasks"] = {f"s{i}": {
        "id": f"s{i}", "title": f"T{i}", "intent": "x", "change_kind": "fix",
        "files_likely_touched": [f"src/f{i}.ts"],
        "claims": {"sites": [], "items": claims}} for i in range(1, N + 1)}
    p.write_text(json.dumps(plan))
    w.st.data["subtask_status"] = {
        f"s{i}": "complete" for i in range(1, N + 1)}
    w.st.save()


def _drives(w: World) -> list[str]:
    """The sessions that drove a group, its re-asks left out."""
    return [s for s in w.sids if "untried" not in s]


def test_a_reading_no_worker_changed_anything_for_is_handed_once(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: six groups routed one item on the judge's reading,
    each worker and its re-ask committing nothing. Before the rule: 24
    drives, four rounds of six, every member's draw handed back once."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0,
                     replies=[dict(DECLINED) for _ in range(60)])
    _claimed_by_many(w)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _drives(w) == ["delivery-redrive-r1-g0"]
    [rd] = rec["rounds"]
    g0, *rest = rd["groups"]
    assert g0["no_change"] is True
    assert g0["unmoved"] == list(g0["answered"]) == ["item-0:judge"]
    assert [g["closed"] for g in rest] == [["item-0"]] * (N - 1)
    assert {g["skipped"] for g in rest} == {"nothing_left"}
    # Charged once, and the charge stands.
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert "round_refunds" not in w.st.data
    # Answered is not met: the item stays unmet, and it did reach a worker.
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]
    assert "unrouted_items" not in rec


def test_a_defect_no_worker_changed_anything_for_is_handed_once(
        leerie, tmp_path, monkeypatch):
    """The same of a solution defect whose `where` names no subtask's file,
    so every group is routed it (24 drives before the rule)."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0,
                     replies=[{"text": None} for _ in range(60)])
    _claimed_by_many(w, item=False)
    w.st.data["delivery_gate"].update(unmet_final=[], items=[])
    w.st.data["required_items"] = []
    w.st.data["conformance"] = _residual("src/elsewhere.ts:3",
                                         "src/elsewhere.ts")
    w.st.save()
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _drives(w) == ["delivery-redrive-r1-g0"]
    assert DEFECT_CASE in w.prompts[0]
    [key] = rec["rounds"][0]["groups"][0]["answered"]
    assert key.startswith("solution-defect-")
    assert w.st.data["redrive_rounds"] == {"s1": 1}


def _judge_after(leerie, monkeypatch, reads: list) -> None:
    """The i-th read of item 0 after a commit: `None` leaves it uninspected,
    a string is the evidence it is unmet on."""
    left = list(reads)

    async def judge(task, its, staging, st, caps, models, efforts,
                    phase_label, **kw):
        got = left.pop(0) if len(left) > 1 else left[0]
        if got is None:
            kw["routing"]["not_inspected"] = [0]
            return [], 1, None
        return [{"item_index": 0, "item": its[0]["item"],
                 "evidence": got}], 1, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", judge)


def test_a_target_no_longer_read_open_is_handed_to_no_later_group(
        leerie, tmp_path, monkeypatch):
    """The issue's other half: group 0 commits without trying the item, so
    it answered nothing, but the read after its commit leaves the item
    uninspected: no reading of it exists, and the round's later groups are
    not handed the one it replaced."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0, replies=[
        {**DECLINED, "text": "export const a = 1; // try\n"},
        *[dict(DECLINED) for _ in range(60)]])
    _claimed_by_many(w)
    _judge_after(leerie, monkeypatch, [None])
    w.run()
    assert _drives(w) == ["delivery-redrive-r1-g0"]
    groups = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert "answered" not in groups[0]
    assert [g["closed"] for g in groups[1:]] == [["item-0"]] * (N - 1)


def test_a_new_reading_is_handed_on_as_it_reads_now(
        leerie, tmp_path, monkeypatch):
    """Read again unmet on a kept tree, the item is open again: the next
    worker is shown that reading, never the one the round began with."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=1, replies=[
        {"text": "export const a = 1; // FIXED\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]},
        *[dict(DECLINED) for _ in range(60)]])
    _claimed_by_many(w)
    _judge_after(leerie, monkeypatch, ["only half of X is done"])
    w.run()
    assert "X is never done" in w.prompts[0]
    assert len(_drives(w)) == 2
    second = w.prompts[w.sids.index(_drives(w)[1])]
    assert "only half of X is done" in second
    assert "X is never done" not in second
    got = [g["answered"]["item-0:judge"]
           for rd in w.st.data["delivery_redrive"]["rounds"]
           for g in rd["groups"] if g.get("answered")]
    assert len(got) == len(set(got)) == 2


def test_a_worker_whose_call_failed_answered_nothing(
        leerie, tmp_path, monkeypatch):
    """It had no turn: its round goes back and the next group is handed the
    same reading."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0,
                     replies=[dict(DECLINED) for _ in range(60)])
    _claimed_by_many(w)
    inner, failed = leerie.claude_p, []

    async def cp(**kw):
        if not failed:
            failed.append(kw["sid"])
            raise leerie.WorkerError("the session broke")
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    w.run()
    g0, g1, *rest = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert failed == ["delivery-redrive-r1-g0"]
    assert "the session broke" in g0["implementer"]["error"]
    assert "answered" not in g0 and "unmoved" not in g0
    assert _drives(w) == ["delivery-redrive-r1-g1"]
    assert list(g1["answered"]) == ["item-0:judge"]
    assert {g["skipped"] for g in rest} == {"nothing_left"}
    assert w.st.data["redrive_rounds"] == {"s1": 0, "s2": 1}


# --- Executed evidence ------------------------------------------------------

def _outline(w: World) -> list[list[str]]:
    return [[g.get("skipped") or "drive" for g in rd["groups"]]
            for rd in w.st.data["delivery_redrive"]["rounds"]]


def test_a_failing_probe_nobody_changed_anything_for_takes_two_turns(
        leerie, tmp_path, monkeypatch):
    """Six groups routed one item on a confirmed probe, no worker committing
    anything: one turn a round, and as many on that commit as a subtask has
    rounds (2). Before the rule: 24 drives."""
    w, _row_ = _probe_world(leerie, tmp_path, monkeypatch)
    _claimed_by_many(w)
    w.run()
    assert _outline(w) == [["drive"] + ["nothing_left"] * (N - 1)] * 2
    groups = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert "answered" not in groups[0]   # the probe still fails
    assert [a.split(":")[:2] for a in groups[0]["unmoved"]] == [
        ["item-0", "falsifier"]]
    assert [g["closed"] for g in groups[1:]] == [["item-0"]] * (N - 1)


def test_a_commit_opens_a_failing_probe_to_the_next_group(
        leerie, tmp_path, monkeypatch):
    """The converse: each group's commit leaves the probe failing on another
    tree, so the round's every group is handed it."""
    w, _row_ = _probe_world(leerie, tmp_path, monkeypatch)
    _claimed_by_many(w)
    w.edits = [lambda w, i=i: w.write(f"export const a = 1; // try {i}\n")
               for i in range(N)]
    w.run()
    assert _outline(w)[0] == ["drive"] * N


def test_a_red_check_nobody_changed_anything_for_takes_two_turns(
        leerie, tmp_path, monkeypatch):
    """A red gate that names no file is routed to every group. Measured on a
    recorded run: four groups in a row were handed one, none changed
    anything."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0,
                     replies=[{"text": None} for _ in range(60)])
    _claimed_by_many(w, item=False)
    w.st.data["delivery_gate"].update(unmet_final=[], items=[])
    w.st.data["required_items"] = []
    w.st.save()
    monkeypatch.setattr(leerie, "_ci_parity_unmet", lambda st: [
        {"id": "lint", "why": "red", "cwd": ".", "argv": ["lint"]}])
    w.run()
    assert _outline(w) == [["drive"] + ["nothing_left"] * (N - 1)] * 2
    [g0, g1, *_] = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert g0["unmoved"] == ["ci-lint"] and g1["closed"] == ["ci-lint"]


def test_a_held_out_set_nobody_fixes_keeps_its_rounds(
        leerie, tmp_path, monkeypatch):
    """A set's failure goes to one group a round already: its two rounds are
    what they were."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    w.run()
    assert len(w.calls) == 2
    assert [c["effort"] for c in w.calls][0] == "low"


# --- What a judgment of a defect is -----------------------------------------

@pytest.mark.parametrize("entry", [{"error": "boom"},
                                   {"discarded": "the tree moved"}])
def test_a_judgment_that_read_nothing_reopens_no_defect(
        leerie, tmp_path, monkeypatch, entry):
    """A re-decision that failed, or was discarded, is in the history but
    reported nothing: the defect's reading is the one already answered."""
    w = _judge_world(leerie, tmp_path, monkeypatch, n_sets=0,
                     replies=[{"text": None} for _ in range(60)])
    _claimed_by_many(w, item=False)
    w.st.data["delivery_gate"].update(unmet_final=[], items=[])
    w.st.data["required_items"] = []
    w.st.data["conformance"] = _residual("src/elsewhere.ts:3",
                                         "src/elsewhere.ts")
    w.st.save()
    judged: list[int] = []

    async def redecide(leerie_dir, st, *a, **k):
        judged.append(1)
        st.data["conformance"].setdefault("_redecisions", []).append(
            dict(entry))
    monkeypatch.setattr(leerie, "_redecide_every_repository", redecide)
    w.run()
    assert len(judged) > 1
    assert _drives(w) == ["delivery-redrive-r1-g0"]


# --- The record, by value ---------------------------------------------------

ITEM_NOTE = {"kind": "unmet_item", "key": "item-0", "item_index": 0,
             "evidence_keys": ["judge"], "reading": "r1"}
PROBE_NOTE = {**ITEM_NOTE, "evidence_keys": ["judge", "falsifier:x"],
              "probe": {"file": "p.test.ts"}}
SWING_NOTE = {"kind": "keep_both_case", "key": "keep_both:0",
              "item_index": 0, "reading": "swing", "escalation": True,
              "probe": {"file": "p.test.ts"},
              "item_asks": {"item-0:falsifier:x": "r1"}}
DEFECT_NOTE = {"kind": "solution_defect", "key": "d1", "reading": "j1"}
BASE_NOTE = {"kind": "base_form_case", "key": "base-form-t", "reading": "c1"}
SET_NOTE = {"kind": "defect", "key": "0:t", "file": "t"}
CHECK_NOTE = {"kind": "ci_check", "key": "ci-lint"}
# One ask per source (#1576): the probe's and the judge's reading's.
PROBE_ASK = "item-0:falsifier:x"
JUDGE_ASK = "item-0:judge"


@pytest.mark.parametrize("ge,live,unmoved,answered", [
    # Nothing changed: every ask is closed, every reading answered, tried
    # or not.
    ({"no_change": True, "untried": {"items": ["0:judge"],
                                     "defects": ["d1"]}},
     [ITEM_NOTE, DEFECT_NOTE, BASE_NOTE],
     ["base-form-t", "d1", "item-0:judge"],
     {"item-0:judge": "r1", "d1": "j1", "base-form-t": "c1"}),
    ({"no_change": True}, [SET_NOTE, CHECK_NOTE], ["0:t", "ci-lint"], None),
    # A probe's ask is answered by its probe passing alone; the item's
    # reading, beside it, by the turn — never by the probe (#1576).
    ({"no_change": True, "probes_after": {"0": "fail"}}, [PROBE_NOTE],
     [PROBE_ASK, JUDGE_ASK], {JUDGE_ASK: "r1"}),
    ({"no_change": True}, [PROBE_NOTE], [PROBE_ASK, JUDGE_ASK],
     {JUDGE_ASK: "r1"}),
    ({"probes_after": {"0": "pass"}}, [PROBE_NOTE], None,
     {PROBE_ASK: "r1", JUDGE_ASK: "r1"}),
    # A swing's turn is its item's too.
    ({"probes_after": {"0": "pass"}}, [SWING_NOTE], None,
     {"keep_both:0:escalation": "swing", "item-0:falsifier:x": "r1"}),
    ({"no_change": True, "probes_after": {"0": "fail"}}, [SWING_NOTE],
     ["item-0:falsifier:x", "keep_both:0:escalation"], None),
    # A commit answers what it tried; a defect is `defects_driven`'s.
    ({}, [ITEM_NOTE, DEFECT_NOTE, SET_NOTE], None, {"item-0:judge": "r1"}),
    ({"untried": {"items": ["0:judge"]}}, [ITEM_NOTE], None, None),
    # Its reading left untried stays open though its probe passed (#1576).
    ({"probes_after": {"0": "pass"}, "untried": {"items": ["0:judge"]}},
     [PROBE_NOTE], None, {PROBE_ASK: "r1"}),
    # A commit rolled back closes nothing; a turn that moved nothing stands.
    ({"rolled_back": True}, [ITEM_NOTE, BASE_NOTE], None, None),
    ({"rolled_back": True, "no_change": True}, [ITEM_NOTE],
     ["item-0:judge"], {"item-0:judge": "r1"}),
])
def test_what_a_turn_closes(leerie, ge, live, unmoved, answered):
    ge = dict(ge)
    leerie._redrive_record_turn(ge, live, ())
    assert (ge.get("unmoved"), ge.get("answered")) == (unmoved, answered)


def _round(n: int, *groups: dict) -> dict:
    return {"round": n, "groups": list(groups)}


def test_where_a_closed_ask_stays_closed(leerie):
    """A turn that left commit A as it was closes the set there: for its own
    round, then on A once there were as many as the cap. Nowhere else."""
    turn = {"pre_sha": "A", "unmoved": ["0:t"]}
    one = {"rounds": [_round(1, turn)]}
    two = {"rounds": [_round(1, turn), _round(2, turn)]}

    def closed(rec, at, rnd, note=SET_NOTE):
        return leerie._redrive_is_answered(
            note, leerie._redrive_answered(rec, at, 2, rnd))
    assert closed(one, "A", 1) and not closed(one, "A", 2)
    assert not closed(one, "B", 1)
    assert closed(two, "A", 3) and not closed(two, "B", 3)
    assert not closed(two, "A", 3, {**SET_NOTE, "escalation": True})
    # Each source of an item is its own ask: its probe's closed leaves its
    # reading open, so the item stays open (#1576).
    gone = {"rounds": [_round(1, {"pre_sha": "A", "unmoved": [PROBE_ASK]})]}
    assert not closed(gone, "A", 1, PROBE_NOTE)
    assert not closed(gone, "A", 1, ITEM_NOTE)
    both = {"rounds": [_round(1, {"pre_sha": "A",
                                  "unmoved": [PROBE_ASK, JUDGE_ASK]})]}
    assert closed(both, "A", 1, PROBE_NOTE)
    # A reading answered is closed on every commit, until it is read again.
    read = {"rounds": [_round(1, {"pre_sha": "A",
                                  "answered": {"item-0:judge": "r1"}})]}
    assert closed(read, "B", 5, ITEM_NOTE)
    assert not closed(read, "B", 5, {**ITEM_NOTE, "reading": "r2"})


def test_a_group_answers_only_the_lines_it_was_shown(leerie):
    """Another owner's cited lines are another question (#772)."""
    note = {**ITEM_NOTE, "locations": [{"path": "a"}, {"path": "b"}],
            "location_owners": [["s1"], ["s2", "s3"]]}
    own1 = leerie._redrive_own_note(note, ["s1"])
    own2 = leerie._redrive_own_note(note, ["s2"])
    assert own1["locations"] == [{"path": "a"}]
    assert own2["locations"] == [{"path": "b"}]
    assert own2["location_owners"] == [["s2", "s3"]]
    assert "locations" not in leerie._redrive_own_note(note, ["s9"])
    ge1: dict = {"no_change": True, "pre_sha": "A"}
    leerie._redrive_record_turn(ge1, [own1], ())
    done = leerie._redrive_answered({"rounds": [_round(1, ge1)]}, "A", 2, 1)
    assert leerie._redrive_is_answered(own1, done)
    assert not leerie._redrive_is_answered(own2, done)
    assert not leerie._redrive_is_answered(note, done)
    ge2: dict = {"no_change": True, "pre_sha": "A"}
    leerie._redrive_record_turn(ge2, [own2], ())
    done = leerie._redrive_answered(
        {"rounds": [_round(1, ge1, ge2)]}, "B", 2, 1)
    assert leerie._redrive_is_answered(note, done)


def test_the_latest_note_of_a_target(leerie):
    old = {**ITEM_NOTE, "claimed_by": ["s1", "s2"], "evidence": "then"}
    new = {**old, "reading": "r2", "evidence": "now"}

    def latest(cur, members=("s1",)):
        return leerie._redrive_latest_note(old, cur, list(members))
    assert latest({"item-0": new})["evidence"] == "now"
    # Read again unchanged: still the note as it reads now, never the
    # routed copy (#1582).
    same = {**old, "evidence": "rebuilt"}
    assert latest({"item-0": same})["evidence"] == "rebuilt"
    # Gone, no longer these members', or scheduled as the next round's
    # escalation: closed.
    assert latest({}) is None
    assert latest({"item-0": new}, ["s9"]) is None
    assert latest({"item-0": {**new, "escalation": True}}) is None
