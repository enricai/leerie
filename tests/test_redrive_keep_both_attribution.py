"""A break is blamed on what the commit changed (DESIGN §8 *A break is blamed
on what the commit changed*; #1577).

A rolled-back re-drive round broke a pinned case. A keep-both swing is keyed
to what its commit changed of the item: a probe it turned from failing to
passing, or an unmet part whose cited lines it changed — never a probe that
already passed on the round's start, which held beside the pinned case there.
The swing's note carries the item's unmet parts and its evidence (a ruling's
decision in it), and the swing is kept only when what it was told to change
changed on the tree it leaves: a swing that changes nothing spends nothing.

Measured on a TypeScript run (0.113.481): a group removed a guard an intent
ruling said must change, as the item's unmet part asked, and broke a pinned
case; the item's probe passed before and after. The swing was keyed to the
probe, its note named neither the guard nor the ruling, the opus round
committed nothing, and the swing was recorded kept and spent.

The behavioural test drives the real `_run_delivery_redrive` over the real git
repository and real pytest of `test_shown_probe_contest`'s World. Only
`claude_p` and `_contradiction_verdict` (injected `both_can_hold`, as the real
judge answered on the measured run) are stubbed.
"""
from __future__ import annotations

import asyncio
import json

from tests.conftest import run_git_out as _git
from tests.test_keep_both_redrive import _inject_verdict
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    PIN_ID,
    World,
    _groups,
    _quiet_host,
)

# The start: `add` sums, behind a guard the intent ruling found is a
# band-aid — it keeps the pinned `add(2, 2) == 0` passing, and the probe
# `add(2, 3) == 5` passes too.
GUARD = "    if a == b:"
GUARDED = ("def add(a, b):\n" + GUARD + "\n        return 0\n"
           "    return a + b\n")
UNGUARDED = "def add(a, b):\n    return a + b\n"
RULING = ("intent ruling intent-carry-0: the task requires the run not to do "
          "what these lines do — calc.py: if a == b: — the ruling's decision: "
          "the equal-arguments guard is a band-aid that only keeps the pinned "
          "case passing; it must go")
PART = {"requirement": "no band-aid: the equal-arguments guard must go",
        "kind": "behavioral",
        "cites": [{"path": "calc.py", "line_start": 2, "line_end": 2,
                   "quote": GUARD}]}


def _start_guarded(w: World, part: dict = PART) -> None:
    """The run's tree carries the guarded `add`; the item is unmet on the
    judge's reading (its `part`, by default citing the guard; its evidence
    the ruling) as well as on its probe."""
    L, st = w.L, w.st
    w.commit({"calc.py": GUARDED}, "guarded add")
    head = _git(w.staging, "rev-parse", "HEAD")
    gate = st.data["delivery_gate"]
    gate["final_sha"] = head
    gate["final_tree"] = _git(w.staging, "rev-parse", "HEAD^{tree}")
    [u] = gate["unmet_final"]
    u["by"] = ["falsifier", "judge"]
    u["evidence_by"] = {**u["evidence_by"], "judge": RULING}
    u["evidence"] = u["evidence"] + " | " + RULING
    [row] = gate["items"]
    row["by"] = ["falsifier", "judge"]
    row["judge"] = {"unmet_parts": [part]}
    final = asyncio.run(L._evaluate_acceptance_sets(
        st, w._caps(), str(w.staging), w.sets, "start"))
    st.data["acceptance"]["gate"] = {"final_sha": head, "final": final}
    st.save()
    w.head = head


def test_a_swing_is_keyed_to_the_removed_ruled_line_and_no_change_spends_nothing(
        leerie, tmp_path, monkeypatch):
    """Round 1 removes the ruled guard: the pinned case breaks, the probe
    passes on the round's start and on its commit. The swing it schedules is
    told to change the guard's lines, not to make the probe pass; its note
    carries the part, its cited line and the ruling's decision. Round 2's
    swing changes nothing: recorded `no_change`, its set not spent, and the
    ledger never reads it kept."""
    w = World(leerie, tmp_path)
    _start_guarded(w)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": UNGUARDED})]
    rec = w.run(monkeypatch)
    g1 = _groups(rec)[0]
    # Behaviour first — what the swing was shown and what it came to, read by
    # value from the records every version keeps.
    assert g1["rolled_back"] is True
    [kb] = rec["keep_both_open"]
    assert len(w.calls) >= 2, "the swing was never driven"
    swing = w.calls[1]["prompt"]
    assert GUARD in swing, "the swing was not shown the ruled line"
    assert "the ruling's decision: the equal-arguments guard" in swing
    assert PART["requirement"] in swing
    assert [a["outcome"] for a in rec["keep_both_driven"][kb["key"]][
        "attempts"]] == ["no_change"]
    assert leerie._redrive_keep_both_spent(rec, 0, kb["keep_pinned"]) is False
    # Blamed on the removed line alone: the probe that passed on the round's
    # start is no side, so no judge was asked about it and the swing is not
    # told to make it pass.
    assert [v for v in rec.get("contradiction_verdicts") or []
            if v.get("round") == 1] == []
    assert kb["targets"] == {"probe": False, "parts": [PART]}
    # The round: the probe passed before and after, the pin broke.
    assert g1["probes_after"] == {"0": "pass"}
    assert g1["rolled_back"] is True
    assert g1["probes_passing_before"] == [0]
    assert g1["parts_changed"] == {"0": [PART]}
    assert g1.get("keep_both_scheduled") == [0]
    # No judge was asked about a probe that already passed beside the pin.
    assert [v for v in rec.get("contradiction_verdicts") or []
            if v.get("round") == 1] == []
    assert rec["contested_probes"] == []
    # The swing is told to change the guard's lines, not to pass the probe.
    assert kb["targets"] == {"probe": False, "parts": [PART]}
    assert kb["unmet_parts"] == [PART]
    assert RULING in kb["evidence"]
    assert any(PIN_ID in c for c in kb["keep_pinned"])
    assert kb["key"] == leerie._keep_both_key(0, kb["keep_pinned"], [PART])
    assert kb["key"] != leerie._keep_both_key(0, kb["keep_pinned"])
    # Round 2's swing: shown the guard, the part and the ruling, typed.
    assert "keep_both_case" in swing
    shown, _end = json.JSONDecoder().raw_decode(swing, swing.index("[\n {"))
    [e] = [x for x in shown if x["kind"] == "keep_both_case"]
    assert e["change"] == {"make_probe_pass": False,
                           "change_lines_of": [PART["requirement"]]}
    assert e["unmet_parts"][0]["cites"][0]["quote"] == GUARD
    assert e["unmet_parts"][0]["requirement"] == PART["requirement"]
    assert "the ruling's decision: the equal-arguments guard" in e["evidence"]
    # It changed nothing: no attempt, nothing spent, never kept.
    g2 = _groups(rec)[1]
    assert g2.get("escalation_swing") is True
    assert g2["no_change"] is True
    d = rec["keep_both_driven"][kb["key"]]
    assert [a["outcome"] for a in d["attempts"]] == ["no_change"]
    assert leerie._redrive_keep_both_spent(rec, 0, kb["keep_pinned"]) is False
    assert leerie._redrive_keep_both_kept(kb, g2) is False
    # The guard still stands: nothing was kept for the item.
    assert GUARD in (w.staging / "calc.py").read_text()


def test_a_break_of_nothing_the_commit_changed_of_the_item_gets_no_swing(
        leerie, tmp_path, monkeypatch):
    """The same round, but the item's part cites a line the commit leaves
    as it was (`return a + b`) and its probe passed before the round: the
    commit changed nothing of the item, so the break is blamed on no item —
    no judge is asked, no swing scheduled, nothing contested."""
    other = {**PART, "requirement": "add returns the sum",
             "cites": [{"path": "calc.py", "line_start": 4, "line_end": 4,
                        "quote": "    return a + b"}]}
    w = World(leerie, tmp_path)
    _start_guarded(w, other)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": UNGUARDED})]
    rec = w.run(monkeypatch)
    g1 = _groups(rec)[0]
    assert g1["probes_after"] == {"0": "pass"}
    assert rec["keep_both_open"] == []
    assert "keep_both_scheduled" not in g1
    assert [v for v in rec.get("contradiction_verdicts") or []
            if v.get("round") == 1] == []
    assert rec["contested_probes"] == []
    assert g1["probes_passing_before"] == [0]
    assert "parts_changed" not in g1
    # The pinned case still never ships broken.
    assert GUARD in (w.staging / "calc.py").read_text()


def test_cites_changed_reads_the_quote_where_it_stands(leerie, tmp_path):
    """A cite's lines are located by their quote at the range's start — its
    number may have drifted — and read against the range's changed runs: a
    removal or rewrite of them is a change, a change elsewhere in the file is
    not, nor is a quote the start does not hold."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    body = "".join(f"line {k}\n" for k in range(1, 21))
    (repo / "f.txt").write_text(body.replace("line 10\n", "the guard\n"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a")
    pre = _git(repo, "rev-parse", "HEAD")
    # Drifted number: the quote is on line 10, the cite says 3.
    cite = {"path": "f.txt", "line_start": 3, "line_end": 3,
            "quote": "the guard"}
    git_args = leerie._git_at(repo)

    def after(text: str) -> str:
        (repo / "f.txt").write_text(text)
        _git(repo, "commit", "-qam", "b")
        sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "reset", "-q", "--hard", pre)
        return sha

    removed = after(body.replace("line 10\n", ""))
    elsewhere = after(body.replace("line 10\n", "the guard\n")
                      .replace("line 17\n", "line seventeen\n"))
    assert leerie._cites_changed(git_args, pre, removed, [cite]) is True
    assert leerie._cites_changed(git_args, pre, elsewhere, [cite]) is False
    assert leerie._cites_changed(
        git_args, pre, removed,
        [{**cite, "quote": "not in the file"}]) is False
    assert leerie._redrive_parts_changed(
        repo, pre, removed, {4: [{"cites": [cite]}],
                             5: [{"cites": [{**cite, "quote": "line 2"}]}]}
    ) == {4: [{"cites": [cite]}]}


def test_kept_only_when_what_it_was_told_to_change_changed(leerie):
    """A swing's group that changed the tree and broke nothing is kept only
    when its targets changed: its probe passes when told to make it pass,
    its key is in `keep_both_changed` when told to change lines."""
    probe = {"key": "k", "item_index": 0,
             "targets": {"probe": True, "parts": []}}
    lines = {"key": "k", "item_index": 0,
             "targets": {"probe": False, "parts": [PART]}}
    assert leerie._redrive_keep_both_kept(
        probe, {"probes_after": {"0": "pass"}}) is True
    assert leerie._redrive_keep_both_kept(
        probe, {"probes_after": {"0": "fail"}}) is False
    assert leerie._redrive_keep_both_kept(
        lines, {"probes_after": {"0": "pass"}}) is False
    assert leerie._redrive_keep_both_kept(
        lines, {"probes_after": {"0": "pass"},
                "keep_both_changed": ["k"]}) is True
    assert leerie._redrive_keep_both_kept(
        lines, {"no_change": True, "keep_both_changed": ["k"]}) is False
    rec: dict = {}
    leerie._redrive_keep_both_settled(
        rec, [{**lines, "keep_pinned": ["a"]}], {"no_change": True})
    assert rec["keep_both_driven"]["k"]["attempts"][-1]["outcome"] \
        == "no_change"
    assert leerie._redrive_keep_both_spent(rec, 0, ["a"]) is False
    assert leerie._redrive_keep_both_open(
        {"keep_both_open": [lines], **rec}) == []


def test_a_part_only_swing_reads_no_probe_verdict(leerie):
    """An earlier verdict that the item's probe and a case cannot both hold
    judged the probe: it withholds the swing of a probe the commit made pass,
    never that of an item the commit changed only through its parts."""
    rec = {"contradiction_verdicts": [
        {"case": "c", "item_index": 0, "status": "unsettled",
         "mutually_exclusive": True}]}
    note = {"kind": "unmet_item", "item_index": 0, "item": "x",
            "probe": {"file": "p.py"}, "evidence": RULING}
    assert leerie._redrive_keep_both_schedule(
        rec, [note], [0], [{"id": "c"}], rnd=1, gi=0) == set()
    assert leerie._redrive_keep_both_schedule(
        rec, [note], [], [{"id": "c"}], rnd=1, gi=0,
        parts={0: [PART]}, handed={0: [PART]}) == {0}
    [kb] = rec["keep_both_open"]
    assert kb["targets"] == {"probe": False, "parts": [PART]}
    assert kb["unmet_parts"] == [PART] and kb["evidence"] == RULING


def test_an_item_with_no_shown_probe_is_swung_on_its_parts(leerie):
    """An item unmet on the judge's reading alone, whose part's lines the
    rolled-back commit changed, gets its swing too — told to change those
    lines, with no probe to make pass and none shown."""
    rec: dict = {}
    note = {"kind": "unmet_item", "item_index": 2, "item": "x",
            "evidence": RULING, "claimed_by": ["s1"]}
    assert leerie._redrive_keep_both_schedule(
        rec, [note], [], [{"id": "c"}], rnd=1, gi=0,
        parts={2: [PART]}, handed={2: [PART]}) == {2}
    [kb] = rec["keep_both_open"]
    assert kb["targets"] == {"probe": False, "parts": [PART]}
    assert "probe" not in kb
    text = leerie._redrive_note([kb], rnd=2, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    shown, _end = json.JSONDecoder().raw_decode(text, text.index("[\n {"))
    [e] = shown
    assert "probe" not in e
    assert e["change"] == {"make_probe_pass": False,
                           "change_lines_of": [PART["requirement"]]}
    assert e["unmet_parts"][0]["cites"][0]["quote"] == GUARD
    assert leerie._redrive_probe_sets([kb]) == []
    assert leerie._redrive_keep_both_kept(
        kb, {"keep_both_changed": [kb["key"]]}) is True


def test_a_swing_owns_what_it_drives_and_no_other_source(leerie):
    """While a swing on the item's parts is open, the item's other groups
    are handed its probe but not the judge's reading the swing drives, and
    the swing's turn answers that reading's asks, never the probe's (#1576's
    rule: a swing owns only what it drives)."""
    n = {"kind": "unmet_item", "key": "item-0", "item_index": 0,
         "reading": "r", "probe": {"file": "p.py"},
         "evidence_keys": ["falsifier:abc", "judge"],
         "by": ["falsifier", "judge"],
         "evidence_by": {"falsifier": "probe fails", "judge": RULING},
         "evidence": "probe fails | " + RULING}
    parts = {0: {"probe": False, "parts": [PART]}}
    m = leerie._redrive_swing_withheld(n, parts)
    assert m["evidence_keys"] == ["falsifier:abc"]
    assert m["by"] == ["falsifier"] and m["evidence"] == "probe fails"
    assert m["probe"] == {"file": "p.py"}
    probe = leerie._redrive_swing_withheld(
        n, {0: {"probe": True, "parts": []}})
    assert probe["evidence_keys"] == ["judge"] and "probe" not in probe
    assert leerie._redrive_swing_withheld(
        n, {0: {"probe": True, "parts": [PART]}}) is None
    assert leerie._redrive_swing_withheld(n, {1: parts[0]}) is n
    asks = leerie._redrive_swing_asks(n, parts[0])
    assert asks == ["item-0:judge"]
    assert leerie._redrive_swing_asks(
        n, {"probe": True, "parts": []}) == ["item-0:falsifier:abc"]
