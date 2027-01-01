"""A re-drive probe is contested only on a verdict that calls a broken case
irreconcilable, and a keep-both swing is the item's for one set of cases
(DESIGN §8 *A pinned case no verdict reads is no evidence either way*, *A
keep-both swing before a reconcilable probe is contested*; issue #1524).

Measured (#1524): a group made an item's probe pass and broke 13 pinned
cases — past `_REDRIVE_CONTEST_TESTS_MAX`, so none was judged. An earlier
round's `both_can_hold` verdict on one of them contested the item, and its
swing, keyed by the item alone and spent on a different pair of cases, was
never offered for the new set: a person was asked to decide 12 cases no
verdict read and one a verdict said can hold.

The World tests drive the real `_run_delivery_redrive` over a real git
repository and a real pytest (the World of `test_shown_probe_contest`, with
`test_redrive_unjudged_break_not_contested`'s pin file of `n` cases); only
`claude_p` is stubbed, playing the implementer. The earlier verdicts and the
spent swing are seeded in `delivery_redrive` as a resumed run carries them.
"""
from __future__ import annotations

import pytest

from tests.test_redrive_unjudged_break_not_contested import (
    KEEPS_BOTH,
    _drove,
    _world,
)
from tests.test_shown_probe_contest import HONEST, PIN_REL
# Its autouse isolation (B*'s host PSI pinned quiet, `_DEPS_INSTALLED`
# cleared) applies to every `World` here too.
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401

N = 11  # one past a group's batch; off JS/TS no judge is asked anyway


def _case(k: int) -> str:
    return f"{PIN_REL} :: tests.test_pin.test_equal_{k}_is_zero"


ALL = sorted(_case(k) for k in range(1, N + 1))
OTHER_PAIR = ["tests/test_other.py::test_a", "tests/test_other.py::test_b"]


def _seed(w, *, verdict: dict | None, driven_keep: list[str]) -> None:
    """An earlier round's verdict on case 1 for item 0, and item 0's
    finished (kept) swing for `driven_keep`, under the key a run before
    #1524 wrote (`keep_both:0`)."""
    w.st.data["delivery_redrive"] = {
        "contradiction_verdicts": [verdict] if verdict else [],
        "keep_both_driven": {"keep_both:0": {
            "item_index": 0, "keep_pinned": list(driven_keep),
            "attempts": [{"round": 0, "group": 0, "model": "opus",
                          "effort": "high", "outcome": "kept"}],
            "outcome": "kept"}}}
    w.st.save()


def _verdict(status: str, **extra) -> dict:
    """A verdict the judge answered (its answer fields recorded): an
    `unsettled` with no call is no verdict (DESIGN §8 *A pinned case no
    verdict reads is no evidence either way*, #1533)."""
    return {"case": _case(1), "file": PIN_REL, "item_index": 0,
            "probe_test_file": "falsify_probe/test_add_probe.py",
            "round": 0, "group": 0, "status": status, "key": "k",
            "mutually_exclusive": status != "both_can_hold", **extra}


def test_a_new_case_set_gets_its_own_swing_not_a_contest(
        leerie, tmp_path, monkeypatch):
    """#1524 itself: 11 broken cases, none judged this round; the one
    earlier verdict on them is `both_can_hold`; the item's swing was spent on
    a different pair. The new set gets its own swing — told to keep all 11,
    on the keep-both escalation — and is never contested; the swing keeps
    both and the item is met."""
    w = _world(leerie, tmp_path, monkeypatch, N)
    _seed(w, verdict=_verdict("both_can_hold"), driven_keep=OTHER_PAIR)
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    assert first["probes_after"] == {"0": "pass"}
    assert sorted(first["new_failures"]) == ALL
    assert first["rolled_back"] is True
    assert "probe_conflict" not in first
    assert first["keep_both_scheduled"] == [0]
    assert rec["contested_probes"] == []
    # No judge answered this round (the facts script reads no Python case,
    # so the round's records are `unsettled` with no call): the only verdict
    # is the seeded one.
    assert [v["round"] for v in rec["contradiction_verdicts"]
            if leerie._contradiction_answered(v)] == [0]
    [kb] = rec["keep_both_open"]
    assert kb["keep_pinned"] == ALL
    assert kb["key"] == leerie._keep_both_key(0, ALL) != "keep_both:0"
    # The swing ran on its own key, on opus/high, and kept both.
    d = rec["keep_both_driven"][kb["key"]]
    [att] = d["attempts"]
    assert att["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION
    assert att["effort"] == leerie.EFFORT_KEEP_BOTH_ESCALATION
    assert att["keep_pinned"] == ALL
    assert att["outcome"] == "kept"
    assert len(w.calls) == 2
    assert all(f"test_equal_{k}_is_zero" in w.calls[1]["prompt"]
               for k in range(1, N + 1))
    assert not second.get("rolled_back")
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    # The old swing's record is untouched.
    assert rec["keep_both_driven"]["keep_both:0"]["keep_pinned"] == OTHER_PAIR
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_spent_set_read_only_by_both_can_hold_is_driven_again(
        leerie, tmp_path, monkeypatch):
    """The swing for these very cases is spent (a finished swing, under the
    old key, was told to keep all of them). The break's only verdict is
    `both_can_hold`: no second swing, and no contest either — rolled back
    and driven again on the normal path, where the fix that keeps both is
    kept."""
    w = _world(leerie, tmp_path, monkeypatch, N)
    _seed(w, verdict=_verdict("both_can_hold"), driven_keep=ALL)
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    assert first["rolled_back"] is True
    assert "keep_both_scheduled" not in first
    assert "probe_conflict" not in first
    assert rec["contested_probes"] == []
    assert rec["keep_both_open"] == []
    assert list(rec["keep_both_driven"]) == ["keep_both:0"]
    # Driven again on the normal path, not the escalation.
    assert not second.get("rolled_back")
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert w.st.data["delivery_gate"]["unmet_final"] == []


@pytest.mark.parametrize("verdict", [
    _verdict("unsettled"),
    _verdict("exclusive", form="run", rev="r0"),
], ids=["unsettled", "run_written_exclusive"])
def test_an_irreconcilable_verdict_still_contests_at_once(
        leerie, tmp_path, monkeypatch, verdict):
    """A verdict that calls a broken case irreconcilable — `unsettled` with
    no intent `yes`, or a run-written case's `exclusive` the resolver did not
    make task-required — still contests the item at once, new set or not:
    no swing, rolled back, not driven again."""
    w = _world(leerie, tmp_path, monkeypatch, N)
    _seed(w, verdict=verdict, driven_keep=OTHER_PAIR)
    rec = w.run(monkeypatch)
    [g] = _drove(rec)
    assert g["rolled_back"] is True
    assert "keep_both_scheduled" not in g
    assert g["probe_conflict"]["items"] == [0]
    [c] = rec["contested_probes"]
    assert c["item_index"] == 0
    assert sorted(t["id"] for t in c["tests"]) == ALL
    assert len(w.calls) == 1
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


# --- the rules, pure ------------------------------------------------------

def test_the_key_is_the_item_and_its_set(leerie):
    k = leerie._keep_both_key
    assert k(3, ["b", "a"]) == k(3, ["a", "b", "a"])
    assert k(3, ["a"]) != k(3, ["a", "b"])
    assert k(3, ["a"]) != k(4, ["a"])
    assert k(3, ["a"]).startswith("keep_both:3:")


def test_a_set_is_spent_only_by_a_finished_swing_that_kept_all_of_it(leerie):
    """Read by content: a pre-#1524 record (`keep_both:<i>`, record-level
    `keep_pinned`) and a per-attempt `keep_pinned` read the same; an
    interrupted attempt spends nothing; another item's swing spends nothing."""
    spent = leerie._redrive_keep_both_spent
    rec = {"keep_both_driven": {
        "keep_both:0": {"item_index": 0, "keep_pinned": ["a", "b"],
                        "attempts": [{"outcome": "not_kept"}]},
        "keep_both:1:x": {"item_index": 1, "keep_pinned": ["a"],
                          "attempts": [
                              {"outcome": "kept", "keep_pinned": ["c"]},
                              {"outcome": "interrupted",
                               "keep_pinned": ["d"]}]}}}
    assert spent(rec, 0, ["a"]) and spent(rec, 0, ["b", "a"])
    assert not spent(rec, 0, ["a", "c"])
    assert spent(rec, 1, ["c"])
    assert not spent(rec, 1, ["d"])  # interrupted: not finished
    assert not spent(rec, 1, ["a"])  # the attempt's own set wins
    assert not spent(rec, 2, ["a"])


def test_contest_rests_only_on_an_irreconcilable_verdict(leerie):
    pinned = [{"id": "f :: a"}, {"id": "f :: b"}]
    bch = {"item_index": 0, "case": "f :: a", "status": "both_can_hold",
           "mutually_exclusive": False}
    uns = {"item_index": 1, "case": "f :: b", "status": "unsettled",
           "mutually_exclusive": True}
    rec = {"contradiction_verdicts": [bch, uns]}
    assert leerie._redrive_contest_items(rec, [0, 1, 2], pinned) == [1]


def test_one_open_swing_per_item_and_a_new_set_after_it_finishes(leerie):
    note = {"kind": "unmet_item", "item_index": 0, "item": "x",
            "probe": {"file": "p"}, "claimed_by": ["s1"]}
    rec: dict = {"contradiction_verdicts": []}
    sched = leerie._redrive_keep_both_schedule
    assert sched(rec, [note], [0], [{"id": "a"}], rnd=1, gi=0) == {0}
    # Still open: a sibling group's new set waits for it.
    assert sched(rec, [note], [0], [{"id": "b"}], rnd=1, gi=1) == set()
    [open_] = rec["keep_both_open"]
    leerie._redrive_keep_both_attempt(rec, [open_], rnd=2, group=0,
                                      model="opus", effort="high")
    leerie._redrive_keep_both_settled(rec, [open_], {"rolled_back": True})
    assert leerie._redrive_keep_both_open(rec) == []
    # The set it was told to keep is spent; a new set gets its own swing.
    assert sched(rec, [note], [0], [{"id": "a"}], rnd=3, gi=0) == set()
    assert sched(rec, [note], [0], [{"id": "a"}, {"id": "b"}],
                 rnd=3, gi=0) == {0}
    assert [n["key"] for n in leerie._redrive_keep_both_open(rec)] == [
        leerie._keep_both_key(0, ["a", "b"])]


def test_an_item_waits_for_its_open_swing_whatever_its_key(leerie):
    n = {"kind": "unmet_item", "key": "item-0", "item_index": 0,
         "reading": "r"}

    def open_(kb: set) -> bool:
        m = leerie._redrive_swing_withheld(
            n, {i: {"probe": True, "parts": []} for i in kb})
        return m is not None and leerie._redrive_open_at_start(
            m, failing={}, held={}, cleared=set(), settled=set(),
            readings={"item-0": "r"}, answered=set())
    assert open_(set()) is True
    assert open_({1}) is True
    assert open_({0}) is False
