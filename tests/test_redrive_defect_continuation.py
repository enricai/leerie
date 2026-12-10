"""A solution defect in lines a kept re-drive round wrote is that round's
continuation, not a first attempt: it is driven within its owners' counters
and never buys rule 8's swing past them (DESIGN §8 *Delivery re-drive* rule 8
*A defect in a kept round's own lines is that round's continuation*; #1033).

A live run on a target repository had a cap of 2 re-drive rounds per subtask
and reached round 7: rounds 6 and 7 were rule 8's `extra_swing`, each on a
defect the re-decision first reported in lines the previous kept round had
written (git blame against the kept groups' commit ranges). A re-decision
mints a new key for every defect it first reports, so read per key every kept
swing whose own lines carried the next defect bought another, bounded only by
`redrive_budget_sec`.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` with the real re-decision inside it.
Real git, State and run repository; only `claude_p` is stubbed (the harness
of `tests/test_redecided_defects_are_redriven.py`): round 1 is handed LATE,
and its kept commit fixes LATE and, in the same change, writes NEW, which the
judgment after it reports with `introduced_by` naming round 1.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)


def _run(leerie, tmp_path, monkeypatch, *, cap: int, spent: int,
         writes_new: bool = True):
    """Run the final conformance and the re-drive with `cap` rounds per
    subtask, `spent` of them already drawn by s2, the defect's only owner.
    With `writes_new`, round 1's fix of LATE writes NEW in the same commit."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = cap
    w.st.data["redrive_rounds"] = {"s2": spent}
    w.st.save()

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            third = NEW["quote"] if writes_new else GOOD_N
            _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, third]) + "\n",
                    "s2: late fixed")
    wk.fixes[LATE["explanation"]] = late_fix

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += ([[dict(NEW)]] if writes_new else []) + [[] for _ in range(6)]
    _pass_and_redrive(leerie, w, m, e)
    return w, wk


def _groups(rec: dict) -> list[dict]:
    return [g for r in rec["rounds"] for g in r["groups"]]


def _begins(w) -> dict[str, dict]:
    """The `begin` events of `rounds.ndjson`, by round id."""
    path = w.st.run_dir / "rounds.ndjson"
    return {ev["round"]: ev for ev in map(json.loads,
                                          path.read_text().splitlines())
            if ev.get("event") == "begin"}


def test_a_defect_a_kept_round_wrote_gets_no_swing_past_the_cap(
        leerie, tmp_path, monkeypatch):
    """#1033's shape: round 1 draws s2's one round and its commit writes NEW.
    The judgment of that commit, made in the round (#1121), finds NEW in its
    lines and asks its worker back — but this harness leaves no session to
    resume, so the hand-back fails and the worker is shown nothing (the
    in-round repair is `tests/test_redrive_own_defect_in_round.py`'s). NEW is
    then what #1033 left: no key handed, no swing past the cap, no draw past
    it — the round left for it is skipped for budget — and NEW stays open on
    the tree that ships with the record of who wrote it."""
    w, wk = _run(leerie, tmp_path, monkeypatch, cap=1, spent=0)
    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    r1, r2 = _groups(rec)
    assert r1["defects_driven"] == [late_key] and not r1.get("rolled_back")
    [reask] = r1["own_defect_reasks"]
    assert reask["defects"] == [new_key]
    assert "no session recorded" in reask["error"]
    assert r2["skipped"] == "budget"
    assert [x["round"] for x in rec["defects_introduced"][new_key]] == [1]
    assert not any(g.get("extra_swing") for g in _groups(rec))
    assert w.st.data["redrive_rounds"] == {"s2": 1}
    assert new_key not in rec["defects_handed"]
    assert len(wk.redrives()) == 1
    assert NEW["explanation"] not in wk.redrives()[0]
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, NEW["quote"]]) + "\n"
    assert [r for r in _begins(w) if r.startswith("delivery re-drive")] == [
        "delivery re-drive r1g0"]


def test_a_defect_a_kept_round_wrote_is_driven_within_the_counters(
        leerie, tmp_path, monkeypatch):
    """The same defect with a round left on s2: it is that round's
    continuation, driven like any other work — the pass re-enters for it —
    as an ordinary round, not a swing, and fixed."""
    w, wk = _run(leerie, tmp_path, monkeypatch, cap=2, spent=0)
    rec = w.st.data["delivery_redrive"]
    new_key = leerie._solution_defect_key(_reported(NEW))
    r1, r2 = _groups(rec)
    assert r2["defects_driven"] == [new_key]
    assert not r1.get("extra_swing") and not r2.get("extra_swing")
    assert "swing_basis" not in r2
    assert w.st.data["redrive_rounds"] == {"s2": 2}
    assert "swing_basis" not in _begins(w)["delivery re-drive r2g0"]
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"


def test_a_defect_no_kept_round_wrote_keeps_its_swing_and_says_why(
        leerie, tmp_path, monkeypatch):
    """A defect in the implementation's own lines, no worker handed it, and
    its owner's counter already spent: rule 8's one swing drives it, and the
    group and its round's `begin` event record that defect as what granted
    the swing."""
    w, wk = _run(leerie, tmp_path, monkeypatch, cap=1, spent=1,
                 writes_new=False)
    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    [r1] = _groups(rec)
    assert r1["extra_swing"] is True
    basis = [{"kind": "solution_defect", "key": late_key}]
    assert r1["swing_basis"] == basis
    assert _begins(w)["delivery re-drive r1g0"]["swing_basis"] == basis
    assert w.st.data["redrive_rounds"] == {"s2": 2}
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"


def test_the_swing_basis_is_work_no_worker_produced(leerie):
    """Each kind, both ways: an item none of whose keys was handed grants one
    entry per evidence key, an item one of whose keys was handed none; a
    defect not handed grants itself unless a kept group wrote its lines."""
    notes = [
        {"kind": "unmet_item", "item_index": 0, "evidence_keys": ["a", "b"]},
        {"kind": "unmet_item", "item_index": 1, "evidence_keys": ["c"]},
        {"kind": "solution_defect", "key": "d-own"},
        {"kind": "solution_defect", "key": "d-handed"},
        {"kind": "solution_defect", "key": "d-wrote",
         "introduced_by": [{"round": 2, "group": 0}]},
        {"kind": "ci_check", "key": "ci-x"},
    ]
    handed, dh = ["1:z"], ["d-handed"]
    assert leerie._redrive_swing_basis(notes, handed, dh) == [
        {"kind": "unmet_item", "key": "0:a"},
        {"kind": "unmet_item", "key": "0:b"},
        {"kind": "solution_defect", "key": "d-own"}]
    assert leerie._redrive_never_handed(notes, handed, dh)
    assert not leerie._redrive_never_handed(notes[1:2] + notes[3:], handed, dh)


def test_a_continuation_is_open_while_an_author_has_a_round(leerie):
    """`_redrive_continuation_open` reads the authoring group's members'
    counters: open while one of them has a round, closed once spent, and
    never for a defect already handed or one no kept group wrote."""
    st = SimpleNamespace(data={"redrive_rounds": {"s1": 2, "s2": 1}})
    caps = {"subtask_redrive_rounds": 2, "redrive_budget_sec": 3600}
    rec = {"defects_handed": ["d-handed"], "rounds": [
        {"round": 1, "groups": [{"group": 0, "members": ["s1"]},
                                {"group": 1, "members": ["s2"]}]}]}
    by = [{"round": 1, "group": 1}]
    by_spent = [{"round": 1, "group": 0}]
    assert leerie._redrive_continuation_open(st, caps, rec, [
        {"kind": "solution_defect", "key": "d", "introduced_by": by}])
    assert not leerie._redrive_continuation_open(st, caps, rec, [
        {"kind": "solution_defect", "key": "d", "introduced_by": by_spent}])
    assert not leerie._redrive_continuation_open(st, caps, rec, [
        {"kind": "solution_defect", "key": "d-handed", "introduced_by": by}])
    assert not leerie._redrive_continuation_open(st, caps, rec, [
        {"kind": "solution_defect", "key": "d"}])
