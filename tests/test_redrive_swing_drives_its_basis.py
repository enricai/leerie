"""A swing past the members' counters drives only what granted it (DESIGN §8
*Delivery re-drive* rule 8 *A swing drives only what granted it*; #1508).

A five-subtask run (leerie 0.113.450) reached a re-drive round whose owners'
counters were spent. Two solution defects no worker was handed granted rule
8's swing, but the group was handed every open note it held, among them an
item's later probe: the item had been driven already, so that probe was a
continuation, which the rule drives only within the counters. Making the
probe pass broke a pinned case, the commit was rolled back, and both defect
fixes — which the round's own judgment had just confirmed — went with it.

The end-to-end tests drive the real `_run_delivery_redrive` over
`tests/test_redrive_item_fresh_probe_continuation.py`'s `Fresh` world (real
git, a real pytest run of the shown probes, the real re-check, ratchet and
charge): the owner's one round makes the item's first probe pass and is
kept, and the re-check's falsifier confirms a later probe of the same item.
Stubbed besides the implementer (`claude_p`) and that falsifier: the
judgment of solution defects (`_final_defects_record`), which reports one
defect in `calc.py`, never handed, once the first round has run.
"""
from __future__ import annotations

from tests.test_redrive_item_fresh_probe_continuation import (
    HONEST,
    LATER_REL,
    ONE_CASE,
    Fresh,
)
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    ITEM,
    PROBE_REL,
    _quiet_host,
)

# The defect's fix: it leaves `add`'s one-input special case alone, so the
# item's later probe still fails after it — it was never handed.
DEFECT_FIX = ONE_CASE + "# a negative operand is handled\n"
DEFECT = {"kind": "missing_behavior", "where": "calc.add",
          "file": "calc.py", "concrete_case": "add(-1, 1) returns -2",
          "why_ships_a_defect": "add of a negative operand is wrong"}


def _defect_after_round_one(leerie, w, monkeypatch) -> str:
    """Report DEFECT as the judgment's residue once a worker has run, and
    return its key."""
    real = leerie._final_defects_record

    def record(st):
        if w.calls:
            return {"residual_defects": [dict(DEFECT)]}, ""
        return real(st)
    monkeypatch.setattr(leerie, "_final_defects_record", record)
    return leerie._solution_defect_key(DEFECT)


def test_a_defect_granted_swing_hands_no_spent_item_s_later_probe(
        leerie, tmp_path, monkeypatch):
    """#1508's shape: round 2's group holds the item's later probe (its
    owner's counter spent by round 1, which drove the item) and a defect no
    worker was handed. The defect grants the swing, so the swing drives the
    defect alone; the later probe is what it is with no swing: not handed,
    its item recorded as reaching no worker (`budget`), still unmet."""
    w = Fresh(leerie, tmp_path, pinned=False, rounds=1)
    w.edits = [lambda w: w.commit({"calc.py": ONE_CASE}),
               lambda w: w.commit({"calc.py": DEFECT_FIX})]
    dkey = _defect_after_round_one(leerie, w, monkeypatch)
    rec = w.run(monkeypatch)
    r1 = rec["rounds"][0]["groups"][0]
    r2 = rec["rounds"][1]["groups"][0]
    first_key = r1["handed_probes"][0]["key"]
    assert not r1.get("extra_swing")
    assert r2["extra_swing"] is True
    assert r2["swing_basis"] == [{"kind": "solution_defect", "key": dkey}]
    assert r2["swing_deferred"] == ["item-0"]
    assert r2["notes"] == ["solution_defect"]
    assert r2["defects_driven"] == [dkey]
    assert "handed_probes" not in r2
    # What the worker was told: the defect, never the later probe.
    assert len(w.calls) == 2
    assert "negative operand" in w.calls[1]["prompt"]
    assert LATER_REL not in w.calls[1]["prompt"]
    # Charged as handed: the defect, and no new key of item 0.
    assert rec["evidence_handed"] == [first_key]
    assert rec["defects_handed"] == [dkey]
    # Recorded exactly as with no swing: reaching no worker, for budget.
    assert rec["items_budget_skipped"] == [0]
    assert rec["unrouted_items"] == [
        {"item_index": 0, "item": ITEM, "reason": "budget"}]
    # Bounds unchanged: one swing, one draw past the cap, nothing reads met.
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    assert [g.get("extra_swing") for r in rec["rounds"]
            for g in r["groups"]].count(True) == 1
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_a_swing_whose_basis_is_an_item_still_drives_that_item(
        leerie, tmp_path, monkeypatch):
    """The owner's counter is spent before the re-drive starts and no worker
    was handed the item: the item grants the swing, and the swing drives it
    — its probe handed, its key charged — with nothing deferred."""
    w = Fresh(leerie, tmp_path, pinned=False, rounds=1)
    w.st.data["redrive_rounds"] = {"s1": 1}
    w.st.save()
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    g = rec["rounds"][0]["groups"][0]
    assert g["extra_swing"] is True
    [b] = g["swing_basis"]
    assert b["kind"] == "unmet_item" and b["key"].startswith("0:")
    assert "swing_deferred" not in g
    assert [h["key"] for h in g["handed_probes"]] == [b["key"]]
    assert PROBE_REL in w.calls[0]["prompt"]
    assert b["key"] in rec["evidence_handed"]
    assert g["probes_after"] == {"0": "pass"}


def test_swing_notes_are_the_basis_s_and_nothing_else(leerie):
    """Each kind both ways: an item note is driven when one of its keys is a
    basis key (all its keys ride with it), a defect when its key is; an item
    whose keys the basis does not hold, a defect it does not name and every
    other kind are not. Inputs disagree: the same key string under the
    other kind, and an item key under another item index."""
    notes = [
        {"kind": "unmet_item", "item_index": 0, "evidence_keys": ["a", "b"],
         "key": "item-0"},
        {"kind": "unmet_item", "item_index": 1, "evidence_keys": ["a"],
         "key": "item-1"},
        {"kind": "solution_defect", "key": "d-basis"},
        {"kind": "solution_defect", "key": "d-other"},
        {"kind": "solution_defect", "key": "0:a"},
        {"kind": "keep_both_case", "key": "kb", "item_index": 0},
        {"kind": "control_regression", "key": "d-basis"},
        {"kind": "ci_check", "key": "ci-x"},
    ]
    basis = [{"kind": "unmet_item", "key": "0:a"},
             {"kind": "unmet_item", "key": "0:b"},
             {"kind": "solution_defect", "key": "d-basis"}]
    got = leerie._redrive_swing_notes(notes, basis)
    assert [n["key"] for n in got] == ["item-0", "d-basis"]
    assert got[0] is notes[0] and got[1] is notes[2]
    assert leerie._redrive_swing_notes(notes, []) == []
    # Agreement with the basis builder: what grants is what is driven.
    handed, dh = ["1:z"], ["d-other"]
    built = leerie._redrive_swing_basis(notes, handed, dh)
    assert [n["key"] for n in leerie._redrive_swing_notes(notes, built)] == [
        "item-0", "d-basis", "0:a"]
