"""A fresh probe of an item already driven is a continuation, not a first
attempt; and an item unmet again on another input carries what made its
earlier inputs pass (DESIGN §8 *Delivery re-drive* rule 8; #848).

A live run (leerie 0.113.146) was in re-drive round 7 of a cap of 2: every
round from 3 on was rule 8's `extra_swing`. Each round was kept and made its
item's probe pass, and each re-check's falsifier confirmed a new probe of the
same item words — a new evidence key, so rule 8, read per key, granted
another swing past the members' counters, bounded only by the time budget.
Each fixer saw only the newest probe, so the fix generalised one input
shape a round.

The end-to-end tests drive the real `_run_delivery_redrive` over
`tests/test_shown_probe_contest.py`'s World (a real git repository, a real
pytest run of the shown probe, the real re-check and ratchet). Stubbed: the
implementer (`claude_p`) and the re-check's fresh falsifier
(`_falsify_items`), which confirms a second probe of the item once round 1's
one-input fix made the first pass — as the live run's re-checks did.
"""
from __future__ import annotations

from tests.test_delivery_redrive import _note_work_and_selfcheck
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    ITEM,
    PROBE_REL,
    World,
    _groups,
    _quiet_host,
)

# Round 1's fix: the probe's one input, special-cased.
ONE_CASE = ("def add(a, b):\n"
            "    return 5 if (a, b) == (2, 3) else a - b\n")
HONEST = "def add(a, b):\n    return a + b\n"
LATER_REL = "falsify_probe/test_add_probe_later.py"
LATER_SRC = ("from calc import add\n\n\n"
             "def test_add_sums_other_inputs():\n"
             "    assert add(4, 6) == 10\n")


class Fresh(World):
    """World whose owner has `rounds` re-drive rounds, whose first probe's
    sample carries its `case_id` (as every falsifier sample does, so a pass
    joins the ratchet's watched set), and whose re-check's fresh falsifier
    confirms LATER the first time it runs, nothing after."""

    def __init__(self, *a, rounds: int, **kw):
        self.rounds = rounds
        super().__init__(*a, **kw)
        self.falsified = 0
        row = self.st.data["delivery_gate"]["items"][0]
        row["falsifier"]["samples"][0]["case_id"] = "test_add_returns_the_sum"
        self.later_dir = self.st.run_dir / "acceptance" / "probes" / "i0b"
        (self.later_dir / LATER_REL).parent.mkdir(parents=True)
        (self.later_dir / LATER_REL).write_text(LATER_SRC)
        self.st.save()

    def _caps(self) -> dict:
        return {**super()._caps(), "subtask_redrive_rounds": self.rounds}

    def run(self, monkeypatch) -> dict:
        world = self

        async def fresh_falsifier(st, caps, models, efforts, *, indices,
                                  progress, **kw):
            world.falsified += 1
            for i in indices:
                progress["items"][str(i)] = (
                    {"item_index": i, "confirmed": True, "samples": [{
                        "sample": 0, "confirmed": True, "lead_sets": [1],
                        "item_span_quote": "the sum of its arguments",
                        "case_name": "test_add_sums_other_inputs",
                        "case_id": "test_add_sums_other_inputs",
                        "assertion_quote": "    assert add(4, 6) == 10",
                        "reason": "add special-cases (2, 3) only",
                        "probe_saved": {"dir": str(world.later_dir),
                                        "file": LATER_REL}}]}
                    if world.falsified == 1 else
                    {"item_index": i, "confirmed": False, "samples": []})
            return {"enabled": True}
        monkeypatch.setattr(self.L, "_falsify_items", fresh_falsifier)
        return super().run(monkeypatch)


def test_a_fresh_probe_of_a_driven_item_gets_no_swing_past_the_cap(
        leerie, tmp_path, monkeypatch):
    """#848's shape, one round deep: the owner's one round makes the first
    probe pass and is kept; the re-check confirms another probe of the same
    item. The owner's counter is spent, and the item was driven, so the
    later probe is no first attempt: no swing, and it is recorded as
    reaching no worker (`budget`)."""
    w = Fresh(leerie, tmp_path, pinned=False, rounds=1)
    w.edits = [lambda w: w.commit({"calc.py": ONE_CASE}),
               lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    [g1] = _groups(rec)
    assert g1["probes_after"] == {"0": "pass"} and not g1.get("rolled_back")
    assert w.falsified == 1
    assert len(w.calls) == 1
    g2 = rec["rounds"][1]["groups"][0]
    assert g2["skipped"] == "budget" and "extra_swing" not in g2
    assert [h.split(":", 1)[0] for h in rec["evidence_handed"]] == ["0"]
    assert rec["items_budget_skipped"] == [0]
    assert rec["unrouted_items"] == [
        {"item_index": 0, "item": ITEM, "reason": "budget"}]
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_the_next_fixer_reads_what_made_the_earlier_probe_pass(
        leerie, tmp_path, monkeypatch):
    """With a round left, the later probe is driven within the counter, and
    its note carries round 1's kept change and the probe it made pass, with
    the UNMET AGAIN paragraph; round 2's honest fix makes both pass."""
    w = Fresh(leerie, tmp_path, pinned=False, rounds=2)
    w.edits = [lambda w: w.commit({"calc.py": ONE_CASE}),
               lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert not g1.get("rolled_back") and not g2.get("rolled_back")
    assert "extra_swing" not in g2
    assert len(w.calls) == 2
    first, second = (c["prompt"] for c in w.calls)
    assert "UNMET AGAIN:" not in first
    [e1] = _note_work_and_selfcheck(first)[0]
    assert "previous_attempts" not in e1 and "earlier_probes" not in e1
    [e2] = _note_work_and_selfcheck(second)[0]
    assert e2["probe"]["test_file"] == LATER_REL
    assert e2["previous_attempts"] == [
        {"round": 1, "group": 0,
         "read_it": f"git diff {g1['pre_sha']} {g1['post_sha']}"}]
    [ep] = e2["earlier_probes"]
    assert (ep["test_file"], ep["case"], ep["assertion"]) == (
        PROBE_REL, "test_add_returns_the_sum", "    assert add(2, 3) == 5")
    assert ep["passes_on"] == g1["post_sha"]
    assert "UNMET AGAIN:" in second
    assert w.st.data["delivery_gate"]["unmet_final"] == []


# --- the rule's pure parts ---------------------------------------------------

def _note(i: int, keys: list[str]) -> dict:
    return {"kind": "unmet_item", "item_index": i, "evidence_keys": keys}


def test_an_item_is_the_unit_of_a_first_attempt(leerie):
    nh = leerie._redrive_never_handed
    # Never handed: a first attempt.
    assert nh([_note(0, ["falsifier:b"])], [], []) is True
    # Another key of the same item handed: a continuation.
    assert nh([_note(0, ["falsifier:b"])], ["0:falsifier:a"], []) is False
    # Another item's key handed: this item is still unseen.
    assert nh([_note(0, ["falsifier:b"])], ["1:falsifier:a"], []) is True
    # Item 1 is not item 10's prefix.
    assert nh([_note(1, ["judge"])], ["10:judge"], []) is True
    # A note with no drivable key grants nothing.
    assert nh([_note(0, [])], [], []) is False
    # A solution defect keeps its own key rule.
    assert nh([{"kind": "solution_defect", "key": "d"}], ["0:judge"],
              []) is True
    assert nh([{"kind": "solution_defect", "key": "d"}], [], ["d"]) is False


def _watched(tmp_path, name: str, leads: list[int], sha: str) -> dict:
    d = tmp_path / name
    (d / "p").mkdir(parents=True)
    (d / "p" / "t.py").write_text(f"# {name}\n")
    return {"sample": {"confirmed": True, "case_id": name, "case_name": name,
                       "assertion_quote": f"assert {name}",
                       "reason": f"why {name}", "lead_sets": leads,
                       "probe_saved": {"dir": str(d), "file": "p/t.py"}},
            "sha": sha, "since": "x"}


def test_earlier_probes_are_the_shown_ones_other_than_the_note_s_own(
        leerie, tmp_path):
    shown = _watched(tmp_path, "shown", [1], "s1")
    held = _watched(tmp_path, "held", [2], "s2")
    own = _watched(tmp_path, "own", [1], "s3")
    own_key = leerie._ratchet_watch_id(own["sample"])[1]
    out = leerie._redrive_item_earlier_probes(
        [shown, held, own], [own_key], {1}, None)
    assert out == [{"test_file": "p/t.py", "case_name": "shown",
                    "assertion_quote": "assert shown", "reason": "why shown",
                    "passes_on": "s1"}]


def test_only_new_evidence_after_the_kept_fixes_carries_their_attempts(
        leerie, tmp_path):
    """A note still on the probe a kept fix made pass (its re-run gave no
    verdict, so the re-check kept the old row) was not found unmet again:
    no attempts, and its own probe is not an earlier one. A fresh probe, or
    the judge, is new evidence: the attempts and the watched probe."""
    w = _watched(tmp_path, "first", [1], "q1")
    wkey = leerie._ratchet_watch_id(w["sample"])[1]
    rec = {"rounds": [{"round": 1, "groups": [{
        "group": 0, "pre_sha": "p1", "post_sha": "q1",
        "probes_after": {"0": "pass"}}]}]}
    attempt = [{"round": 1, "group": 0, "pre_sha": "p1", "post_sha": "q1"}]
    stale = {"kind": "unmet_item", "item_index": 0, "evidence_keys": [wkey]}
    assert leerie._redrive_item_history(stale, rec, [w], {1}, None) == {}
    for keys in (["falsifier:fresh"], ["judge"]):
        note = {"kind": "unmet_item", "item_index": 0, "evidence_keys": keys}
        got = leerie._redrive_item_history(note, rec, [w], {1}, None)
        assert got["previous_attempts"] == attempt
        assert [p["case_name"] for p in got["earlier_probes"]] == ["first"]


def test_kept_groups_that_made_the_item_pass_are_its_attempts(leerie):
    def grp(rnd, after, **kw):
        return {"round": rnd, "groups": [{
            "group": 0, "pre_sha": f"p{rnd}", "post_sha": f"q{rnd}",
            "probes_after": after, **kw}]}
    rec = {"rounds": [grp(1, {"0": "pass"}), grp(2, {"0": "fail"}),
                      grp(3, {"0": "pass"}, rolled_back=True),
                      grp(4, {"1": "pass"}), grp(5, {"0": "pass"})]}
    assert leerie._redrive_item_attempts(rec, 0) == [
        {"round": 1, "group": 0, "pre_sha": "p1", "post_sha": "q1"},
        {"round": 5, "group": 0, "pre_sha": "p5", "post_sha": "q5"}]
    assert leerie._redrive_item_attempts(rec, 2) == []
