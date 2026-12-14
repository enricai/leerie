"""What a delivery re-drive group was handed is one charge, whatever kind of
evidence it holds: a group a crash or a kill cut off before its verdict hands
back its solution defects' keys as it hands back its items' keys, once per
draw (DESIGN §8 *Delivery re-drive* rule 8; #1002).

Before this rule a defect's key was charged into `defects_handed` apart from
the group's in-flight record, whose `handed` held item keys only, so a resume
that rolled the cut-off group back left the defect handed. With its owners'
round counters spent, rule 8's swing at it was then refused, the next group
was skipped for `budget` with re-drive time left, the pass ended with the
defect open and nothing in the log said why, and the run ended `unconverged`.

Real path: `_run_final_conformance` hands the defect to the re-drive, the real
`_run_delivery_redrive` drives it, and its resume path
(`_resolve_in_flight_redrive`, run by `_run_delivery_redrive` itself on
entry, the real rollback on a real staging tree) runs after a reload of the
state from disk (`State.load()`). Real git, State and run repository; only
`claude_p` is stubbed. A kill is a `BaseException` raised inside the
implementer's session.
"""
from __future__ import annotations

import asyncio

from tests.test_defect_rollback_is_no_verdict import _fixer, _groups
from tests.test_defect_standing_from_shipped_tree import LATE, _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_N, _pass_and_redrive, _world)

FIXED = "export const b = 2; // keeps late results"


class Killed(BaseException):
    """The process dying mid-session: nothing after it runs."""


def _spent_world(leerie, tmp_path, monkeypatch, kill_on: set[int]):
    """The issue's shape: the defect's only owner has spent its re-drive
    rounds, so the defect's one drive is rule 8's swing; the fixer is killed
    on the attempts numbered in `kill_on` and commits the fix otherwise."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.st.data["redrive_rounds"] = {"s2": 1}
    w.st.save()
    # Every review of a tree the re-drive leaves finds nothing new.
    wk.reviews += [[] for _ in range(6)]
    fix = _fixer(w, dirty_on=set())
    n = {"i": 0}

    def attempt() -> None:
        n["i"] += 1
        if n["i"] in kill_on:
            raise Killed()
        fix()
    wk.fixes[LATE["explanation"]] = attempt
    return w, wk, m, e


def _resume(leerie, w, m, e) -> None:
    """A new process: the state is read back from disk, and the re-drive
    settles what the last one left in flight before anything else."""
    w.st.load()
    try:
        asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))
    except Killed:
        pass


def _first(leerie, w, m, e) -> None:
    try:
        _pass_and_redrive(leerie, w, m, e)
    except Killed:
        pass


def test_a_defect_whose_swing_was_cut_off_is_driven_again_and_fixed(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _spent_world(leerie, tmp_path, monkeypatch, kill_on={1})
    key = leerie._solution_defect_key(_reported(LATE))
    _first(leerie, w, m, e)
    flight = w.st.data["delivery_redrive"]["in_flight"]
    # The cut-off group's charge names the defect it was handed.
    assert flight["handed"] == [
        {"key": key, "n": 1, "kind": "solution_defect"}]
    _resume(leerie, w, m, e)
    rec = w.st.data["delivery_redrive"]
    assert len(wk.redrives()) == 2
    # Its drive was on record: the second session continues the same swing
    # (#1174), and uses the key's once.
    (g,) = [g for g in _groups(rec) if not g.get("skipped")]
    assert g.get("interrupted") is None and g["extra_swing"] is True
    assert g["continued"] == ["process_ended"]
    assert not [g for g in _groups(rec) if g.get("skipped")]
    assert rec["defects_handed"] == [key]
    assert rec["handed_refunds"] == [f"{key}@1"]
    assert rec["handed_draws"] == {key: 1}
    assert "in_flight" not in rec
    assert FIXED in (w.staging / "src/b.ts").read_text()


def test_a_defect_cut_off_on_every_attempt_is_driven_at_most_twice(
        leerie, tmp_path, monkeypatch, capsys):
    """The bound (#544, for defects as for items): the redone draw, cut off
    again, stays spent; the next group is skipped for `budget`, and the log
    says so with the defect it leaves open."""
    w, wk, m, e = _spent_world(leerie, tmp_path, monkeypatch,
                               kill_on={1, 2, 3})
    key = leerie._solution_defect_key(_reported(LATE))
    _first(leerie, w, m, e)
    _resume(leerie, w, m, e)
    capsys.readouterr()
    _resume(leerie, w, m, e)
    out = capsys.readouterr()
    log = out.out + out.err
    rec = w.st.data["delivery_redrive"]
    assert len(wk.redrives()) == 2
    assert rec["defects_handed"] == [key]
    assert rec["handed_refunds"] == [f"{key}@1"]
    assert rec["handed_draws"] == {key: 1}
    assert f"solution defect {key} was cut off before a verdict again" in log
    last = _groups(rec)[-1]
    assert last["skipped"] == "budget" and "extra_swing" not in last
    assert (f"delivery re-drive r{rec['rounds'][-1]['round']}g0: skipped "
            "(budget) — it leaves 0 unmet item(s), 1 solution defect(s), "
            "0 other note(s) open") in log
    assert rec["done"] is True
    assert LATE["quote"] in (w.staging / "src/b.ts").read_text()


def test_a_pause_hands_a_defect_back_uncounted(leerie):
    """leerie's own account pause hands every key back, however often, and
    counts none (DESIGN §13 *An account pause is not charged*); an item's
    key and a defect's key go back each to its own list."""
    rec = {"evidence_handed": ["0:judge"], "defects_handed": ["d0", "d1"],
           "handed_draws": {"0:judge": 1, "d1": 2},
           "handed_refunds": ["d1@2"]}
    charge = [{"key": "0:judge", "n": 1},
              {"key": "d1", "n": 2, "kind": "solution_defect"}]
    leerie._redrive_refund_handed(rec, charge, "usage")
    assert rec["evidence_handed"] == []
    assert rec["defects_handed"] == ["d0"]
    assert rec["handed_draws"] == {"0:judge": 0, "d1": 1}
    assert rec["handed_refunds"] == ["d1@2"]


def test_a_charge_names_each_new_key_once_with_its_kind(leerie):
    rec = {"evidence_handed": ["0:judge"], "defects_handed": ["d0"],
           "handed_draws": {"0:judge": 1, "d0": 1, "d1": 1}}
    live = [{"kind": "unmet_item", "item_index": 0,
             "evidence_keys": ["judge", "falsifier:ab"]},
            {"kind": "solution_defect", "key": "d0"},
            {"kind": "solution_defect", "key": "d1"}]
    charge = leerie._redrive_charge_handed(rec, live)
    assert charge == [{"key": "0:falsifier:ab", "n": 1},
                      {"key": "d1", "n": 2, "kind": "solution_defect"}]
    assert rec["evidence_handed"] == ["0:falsifier:ab", "0:judge"]
    assert rec["defects_handed"] == ["d0", "d1"]
    assert rec["handed_draws"] == {"0:judge": 1, "d0": 1, "d1": 2,
                                   "0:falsifier:ab": 1}
