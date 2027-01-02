"""The delivery verdict's unmet entries are read once — by the one account of
the run's unmet items — and what the re-drive may drive is a typed projection
of it (DESIGN §8 *Delivery re-drive* rule 8; #1582).

Before, the driveable notes re-read the entries themselves: an entry whose
sources were recorded without each one's own evidence (an older leerie's, or
a re-check whose judge crashed) gave a note whose evidence for that source
was empty, so with its item's keep-both swing open the item's judge reading
was handed with no evidence at all. And a routed note could be handed as it
was stored when routed rather than as its target reads now.

Real path: `tests/test_item_driveable_until_every_source_met.py`'s world
(real git, real pytest, the real `_run_delivery_redrive`; only `claude_p`
and the judge's model call stubbed).
"""
from __future__ import annotations

from tests.test_item_driveable_until_every_source_met import (
    JUDGE_EV, _drive, _probe_and_judge_world, _sibling)
from tests.test_keep_both_redrive import _inject_verdict
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    HONEST,
    _quiet_host,
)


def test_a_source_recorded_without_its_own_evidence_is_handed_with_evidence(
        leerie, tmp_path, monkeypatch):
    """Item 0 is unmet on its probe and on the judge; its entry records the
    falsifier's own evidence only (a re-check whose judge crashed writes
    it so). Round 1's s1 group schedules the item's keep-both swing, so s2
    is handed the item without its probe: it must be handed the judge's
    reading WITH evidence — the entry's, the account's fallback for a
    source with none of its own — never an empty one."""
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w = _probe_and_judge_world(leerie, tmp_path, monkeypatch)
    u = w.st.data["delivery_gate"]["unmet_final"][0]
    u["evidence_by"] = {"falsifier": u["evidence_by"]["falsifier"]}
    w.st.save()
    _sibling(w)
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    r1g0, r1g1 = rec["rounds"][0]["groups"]
    assert r1g0["keep_both_scheduled"] == [0]
    assert r1g1["notes"] == ["unmet_item"] and not r1g1.get("handed_probes")
    [s2_prompt] = [c["prompt"] for c in calls
                   if c["sid"] == "delivery-redrive-r1-g1"]
    assert '"0:judge"' in s2_prompt
    # The judge's reading reaches s2 with its evidence.
    assert JUDGE_EV.replace("—", "\\u2014") in s2_prompt
    assert '"evidence": ""' not in s2_prompt


def test_the_account_gives_every_source_its_evidence(leerie):
    """One reading of an entry: its sources (the judge when it names none,
    an empty list included), and each source's own evidence, else the
    entry's whole evidence."""
    items = leerie._unmet_item_ledger([
        {"item_index": 0, "by": ["judge", "falsifier"], "evidence": "J | F"},
        {"item_index": 1, "by": ["judge", "falsifier"], "evidence": "J | F",
         "evidence_by": {"falsifier": "F"}},
        {"item_index": 2, "by": [], "evidence": "E"},
        {"item_index": 3, "settled_by": "untouched_paths", "evidence": "U"},
    ], ())["items"]
    assert [(it["by"], it["evidence_by"]) for it in items] == [
        (["judge", "falsifier"], {"judge": "J | F", "falsifier": "J | F"}),
        (["judge", "falsifier"], {"judge": "J | F", "falsifier": "F"}),
        (["judge"], {"judge": "E"}),
        (["untouched_paths"], {"untouched_paths": "U"})]


def test_a_note_is_a_projection_of_the_account_naming_what_it_cannot_hand(
        leerie):
    """The driveable note of an entry with no per-source evidence carries
    the entry's evidence, never an empty one; a source a conflict froze is
    named `frozen` on the note, and on the record of an item left with no
    source a fixer can be handed."""
    claims = {0: {"claimed_by": ["s1"]}, 1: {"claimed_by": ["s1"]}}
    notes, records = leerie._redrive_item_notes(
        [{"item_index": 0, "item": "a", "by": ["judge", "falsifier"],
          "evidence": "the judge's reading | a probe"},
         {"item_index": 1, "item": "b", "by": ["falsifier"],
          "evidence": "a probe"}],
        claims, 2, [{"item_index": 0}, {"item_index": 1}], contested={0})
    [n] = notes
    assert (n["by"], n["evidence"], n["evidence_by"], n["frozen"]) == (
        ["judge"], "the judge's reading | a probe",
        {"judge": "the judge's reading | a probe"}, ["falsifier"])
    [r] = records
    assert (r["item_index"], r["reason"]) == (1, "unreproducible")
    assert "frozen" not in r
    _n, [r0] = leerie._redrive_item_notes(
        [{"item_index": 0, "item": "a", "by": ["falsifier", "judge"],
          "evidence": "x"}],
        {0: {"kind": "process", "claimed_by": ["s1"]}}, 1,
        [{"item_index": 0}], contested={0})
    assert (r0["reason"], r0["frozen"]) == ("no_code_target", ["falsifier"])


def test_a_routed_note_is_handed_as_its_target_reads_now(leerie):
    """A routed `read` note stored without what the note carries now is
    never handed as stored: with its reading unchanged it is the current
    note — whose evidence a withheld probe leaves the judge's, named — and
    with its target gone it is closed."""
    stored = {"kind": "unmet_item", "key": "item-0", "item_index": 0,
              "item": "a", "by": ["judge", "falsifier"], "reading": "r1",
              "evidence": "J | F", "claimed_by": ["s1"],
              "evidence_keys": ["falsifier:p", "judge"],
              "probe": {"dir": "d", "file": "f"}}
    cur = {**stored, "evidence_by": {"judge": "J", "falsifier": "F"}}
    got = leerie._redrive_latest_note(stored, {"item-0": cur}, ["s1"])
    assert got == cur and got is not stored
    held = leerie._redrive_swing_withheld(
        got, {0: {"probe": True, "parts": []}})
    assert (held["by"], held["evidence"], held["withheld"]) == (
        ["judge"], "J", {"falsifier": "keep_both_swing"})
    assert leerie._redrive_latest_note(stored, {}, ["s1"]) is None
    # A note of a kind that is not read again is its routed self.
    control = {"kind": "control_regression", "key": "k"}
    assert leerie._redrive_latest_note(control, {}, ["s1"]) is control
