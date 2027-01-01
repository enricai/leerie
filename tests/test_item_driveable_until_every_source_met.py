"""An unmet item stays driveable until every source of its unmet reading
reads met on the current tree (DESIGN §8 *Delivery re-drive* rule 3 *An item
is driveable until every source of its unmet reading reads met*; #1576).

Measured (leerie 0.113.481, unconverged, 438 worker calls): an item's unmet
reading rested on its confirmed probe and on the judge's unmet parts — a
line an intent ruling decided must change. The probe passed, a keep-both
swing was scheduled for it, the item was waited out for the swing, the swing
(shown only the probe and the pinned case) changed nothing, and its turn
closed the item's judge lines. In the next round the ruled read's cites
still named the line number the ruling was asked at (20126, the guard had
moved to 20145), so the item blamed to no subtask, became a record, and —
its judge key handed once — was reported nowhere; the final judge read it
unmet on that line.

The behavioural tests drive the real `_run_delivery_redrive` over a real git
repository and a real pytest (`tests/test_shown_probe_contest.py`'s World);
only `claude_p` and the delivery judge's model call are stubbed. The carry
test drives the real `_settle_reading_splits` over real commits.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

from tests.test_keep_both_redrive import _inject_verdict
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    HONEST,
    ITEM,
    World,
    _quiet_host,
)

JUDGE_EV = ("intent ruling intent-x: the task requires the run not to do what "
            "these lines do — calc.py: the guard the run added")
PART = {"requirement": "root-cause fix, no defensive guard",
        "kind": "behavioral", "status": "unmet",
        "cites": [{"path": "calc.py", "line_start": 1, "line_end": 1,
                   "quote": "def add(a, b):"}]}


def _probe_and_judge_world(leerie, tmp_path, monkeypatch) -> World:
    """World's item 0, unmet on its confirmed probe AND on the judge's unmet
    parts; the judge reads it unmet again on every re-check (the ruled line
    stands whatever the probe does)."""
    w = World(leerie, tmp_path)
    gate = w.st.data["delivery_gate"]
    u = gate["unmet_final"][0]
    u["by"] = ["falsifier", "judge"]
    u["evidence_by"] = {**u["evidence_by"], "judge": JUDGE_EV}
    u["evidence"] = u["evidence_by"]["falsifier"] + " | " + JUDGE_EV
    row = gate["items"][0]
    row["by"] = ["judge", "falsifier"]
    row["judge"] = {"item_index": 0, "samples": 1, "unmet_votes": 1,
                    "unmet_parts": [PART]}
    w.st.save()
    reads: list[int] = []

    async def judge(task, items, staging, st, caps, models, efforts,
                    phase_label, *a, **kw):
        only = kw.get("only")
        idx = [i for i in (only if only is not None else range(len(items)))]
        reads.append(len(reads))
        details = kw.get("item_details")
        if details is not None:
            for i in idx:
                details[i] = {"unmet_parts": [PART],
                              "call_ids": [f"c{len(reads)}"]}
        return ([{"item_index": i, "item": ITEM, "evidence": JUDGE_EV,
                  "by": ["judge"]} for i in idx if i == 0], 1, None)
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", judge)
    w.judge_reads = reads
    return w


def _drive(w, leerie, monkeypatch, *, rounds: int):
    calls: list[dict] = []

    async def fake_claude_p(**kw):
        assert kw["schema_key"] == "implementer", kw["schema_key"]
        calls.append({"model": kw["model"], "prompt": kw["user_prompt"],
                      "sid": kw.get("sid")})
        w.kw = kw
        edit = w.edits.pop(0) if w.edits else None
        if edit:
            edit(w)
        return {"status": "complete", "summary": "done"}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    caps = w._caps()
    caps["subtask_redrive_rounds"] = rounds
    asyncio.run(leerie._run_delivery_redrive(
        w.st.run_dir, w.st, caps, {"implementer": "sonnet"},
        {"implementer": "low"}))
    return w.st.data["delivery_redrive"], calls


def _sibling(w) -> None:
    """A second subtask `s2`, in another file, claims item 0 too, so each
    round has a group for it after `s1`'s."""
    plan_p = w.st.run_dir / "plan.json"
    plan = json.loads(plan_p.read_text())
    plan["subtasks"]["s2"] = {
        "id": "s2", "title": "Other", "intent": "other",
        "change_kind": "fix", "files_likely_touched": ["other.py"],
        "claims": {"sites": [], "items": [
            {"item_index": 0, "kind": "deliverable"}]}}
    plan_p.write_text(json.dumps(plan))
    w.st.data["subtask_status"]["s2"] = "complete"
    w.st.save()


def test_a_swing_owns_the_probe_alone_and_the_items_reading_stays_driven(
        leerie, tmp_path, monkeypatch):
    """Round 1, group 0 (s1) makes the probe pass, breaks a `both_can_hold`
    pinned case and schedules the item's keep-both swing. While the swing is
    open the item's probe goes to no group — #683: s2 must not contest it —
    but its judge reading still stands, so s2 is handed the item without the
    probe. Round 2's swing changes nothing: its turn is a turn at the probe
    alone, and closes nothing of the item's reading."""
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w = _probe_and_judge_world(leerie, tmp_path, monkeypatch)
    _sibling(w)
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    (r1g0, r1g1), (r2g0, r2g1) = (rec["rounds"][0]["groups"],
                                  rec["rounds"][1]["groups"])
    assert [r1g0["members"], r1g1["members"]] == [["s1"], ["s2"]]
    assert r1g0["keep_both_scheduled"] == [0] and r1g0["rolled_back"]
    # s2 is handed the item's reading, never its probe, so it cannot contest.
    assert r1g1["notes"] == ["unmet_item"] and "skipped" not in r1g1
    assert not r1g1.get("handed_probes")
    assert rec["contested_probes"] == []
    [s2_prompt] = [c["prompt"] for c in calls
                   if c["sid"] == "delivery-redrive-r1-g1"]
    assert "intent-x" in s2_prompt and '"0:judge"' in s2_prompt
    assert "falsify_probe/test_add_probe.py" not in s2_prompt
    assert '"0:falsifier:' not in s2_prompt
    # Nor the probe's evidence: it is shown the judge's reading alone.
    assert "a falsifier probe of the item" not in s2_prompt
    assert JUDGE_EV.replace("—", "\\u2014") in s2_prompt
    # The swing that changed nothing closed its probe's ask and its own —
    # never the item's judge reading: no ask it closed is the reading's.
    assert r2g0["notes"] == ["keep_both_case"] and r2g0["no_change"]
    assert len(r2g0["unmoved"]) == 2
    assert all(":judge" not in a for a in r2g0["unmoved"])
    assert [a.split(":")[1] for a in sorted(r2g0["unmoved"])] == [
        "falsifier", "0"]
    # s2's reading was closed by s2's own turn that changed nothing (rule 3
    # *A turn is taken once*), never by the swing's.
    assert r1g1["no_change"] and r1g1["unmoved"] == ["item-0:judge"]
    assert list(r1g1["answered"]) == ["item-0:judge"]
    assert [c["model"] for c in calls][:4] == [
        "sonnet", "sonnet", "opus", "sonnet"]


def test_a_skipped_group_reports_the_items_it_leaves_unmet(
        leerie, tmp_path, monkeypatch, capsys):
    """A group the pass does not drive reads its unmet items where the
    outcome reads them: round 2's s2 group has nothing left to drive — its
    turn at the item's reading closed it until read again — yet the item is
    still unmet in `unmet_final`, so its skip line names it, as closed for
    it, never "0 unmet item(s)" (#1576)."""
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w = _probe_and_judge_world(leerie, tmp_path, monkeypatch)
    _sibling(w)
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec, _ = _drive(w, leerie, monkeypatch, rounds=3)
    r2g1 = rec["rounds"][1]["groups"][1]
    assert r2g1["skipped"] == "nothing_left"
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]
    out = capsys.readouterr()
    [line] = [ln for ln in (out.out + out.err).splitlines()
              if "delivery re-drive r2g1: skipped" in ln]
    assert "leaves 1 unmet item(s) 0 (0 closed for it" in line, line


def test_a_passing_probe_answers_its_own_ask_and_never_the_reading(leerie):
    """A kept commit whose probe passes answers the probe's ask; the item's
    reading is answered by the turn, and not at all when the fixer left it
    untried — the probe passing never closes it (#1576)."""
    note = {"kind": "unmet_item", "key": "item-3", "item_index": 3,
            "evidence_keys": ["falsifier:p", "judge"], "reading": "r",
            "probe": {"file": "t.py"}}
    ge = {"probes_after": {"3": "pass"}, "untried": {"items": ["3:judge"]}}
    leerie._redrive_record_turn(ge, [note], ())
    assert ge.get("answered") == {"item-3:falsifier:p": "r"}
    done = leerie._redrive_answered({"rounds": [
        {"round": 1, "groups": [ge]}]}, "A", 2)
    assert leerie._redrive_is_answered(note, done) is False
    # A located reading asks once per cited line, on the reading's key.
    located = {**note, "locations": [{"path": "a.py", "start_line": 4,
                                      "end_line": 4}]}
    asks = leerie._redrive_asks(located)
    assert asks[0] == "item-3:falsifier:p"
    assert len(asks) == 2 and asks[1].startswith("item-3:judge@")


def test_an_item_that_is_no_note_now_is_unrouted_whatever_was_handed(
        leerie):
    """An item still unmet whose evidence builds no note on the current tree
    (a `no_code_target` record) reaches no worker now: recorded with its
    reason even though round 1 handed its judge key (#1576)."""
    entries = leerie._redrive_unrouted_entries([], [
        {"item_index": 1, "item": "x", "reason": "no_code_target",
         "keys": ["judge"]}])
    assert leerie._redrive_unrouted_items(entries, {"1:judge"}, [],
                                          False) == [
        {"item_index": 1, "item": "x", "reason": "no_code_target"}]
    # A note whose handed keys reached a worker is still not listed.
    note = {"kind": "unmet_item", "item_index": 2, "item": "y",
            "keys": ["judge"], "evidence_keys": ["judge"],
            "undriven": {"reason": "no_code_target", "probed": ""}}
    entries = leerie._redrive_unrouted_entries([note], [])
    assert leerie._redrive_unrouted_items(entries, {"2:judge"}, [],
                                          False) == []


def test_a_ratchet_vote_whose_own_part_is_unmet_is_never_met(leerie):
    """A ratchet vote is its typed parts' reading: `met: true` beside an
    owned part typed `unmet` is an unmet vote (#669, #1576)."""
    entries = [{"checklist_index": 0, "part": "p"}]
    part = {"requirement": "p", "kind": "static", "checklist_index": 0,
            "cites": []}
    got = leerie._ratchet_owned_verdict(
        {"item_index": 0, "met": True,
         "parts": [{**part, "status": "unmet"}]}, entries)
    assert got["met"] is False
    got = leerie._ratchet_owned_verdict(
        {"item_index": 0, "met": True,
         "parts": [{**part, "status": "met"},
                   {**part, "status": "unmet"}]}, entries)
    assert got["met"] is False
    # Every part met stays met; an uninspected one keeps the flag given.
    assert leerie._ratchet_owned_verdict(
        {"item_index": 0, "met": True,
         "parts": [{**part, "status": "met"}]}, entries)["met"] is True
    assert leerie._ratchet_owned_verdict(
        {"item_index": 0, "met": False,
         "parts": [{**part, "status": "not_inspected"}]},
        entries)["met"] is False


def test_a_ruled_reads_cites_are_where_the_ruled_lines_stand_now(
        leerie, tmp_path, monkeypatch):
    """A `yes` ruling asked at line 1 of `src/ruled.py`; a later commit adds
    two lines above it. The read that ruling decides cites the ruled line at
    line 3 — so its offending location is line 3, the line the run wrote —
    never line 1, where the ruling was asked (#1576)."""
    from tests.test_split_ruling_binds_ruled_lines import (
        FILES, World as SplitWorld, _split, _vote)
    w = SplitWorld(leerie, tmp_path, monkeypatch)
    _split(w)
    ruled = FILES["src/ruled.py"]
    unmet, d = w.read([_vote(True)],
                      change={"src/ruled.py": "# one\n# two\n" + ruled})
    assert [u["item_index"] for u in unmet] == [0]
    assert d["reading_split"]["verdict"] == "unmet"
    cites = [c for p in d["unmet_parts"] for c in p["cites"]
             if c["path"] == "src/ruled.py"]
    assert [(c["line_start"], c["line_end"], c["quote"]) for c in cites] == [
        (3, 3, ruled)]
    assert leerie._delivery_unmet_locations(d["unmet_parts"]) == [
        {"path": "src/ruled.py", "start_line": 3, "end_line": 3}]
    # Line 3 is the commit that moved it, line 1 a comment now.
    blame = subprocess.run(
        ["git", "-C", str(w.tree), "blame", "-L", "1,1", "--porcelain",
         "HEAD", "--", "src/ruled.py"], capture_output=True, text=True,
        check=True).stdout
    assert "# one" in blame
