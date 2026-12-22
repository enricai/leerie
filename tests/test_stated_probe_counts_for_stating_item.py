"""A confirmed probe is evidence against every item that states its
behaviour (DESIGN §8, #988).

On a finished run a sample of the task's whole-change quality item probed a
behaviour another, behavioural item states, named that item in its verified
`stated_by`, and was confirmed. Only the quality item read unmet; the
behavioural item read `met` on the same tree, and the evidence went under
the root-cause sentence. A confirmed sample now counts against each item its
verified `stated_by` names: that item's row reads unmet by `falsifier`, its
`unmet_final` entry carries the probe in its own words, and its falsifier
record holds the sample, so the re-check re-runs that probe as its own.

Final detection runs for real (judge pass, observability, rows); `claude_p`
and the falsifier's sampling are stubbed. Synthetic text throughout.
"""
from __future__ import annotations

import asyncio

from tests.test_delivery_detection import (EFFORTS, MODELS, _detection_env,
                                           _falsifier_stub)

# _detection_env's items: 0 "add(2, 3) returns 5, the sum of its arguments"
# (behaviour), 1 external, 2 untouched_paths, 3 "the module keeps its name".
STATING, PROBED = 0, 3
QUOTE = "returns 5"


def _sample(confirmed: bool, stated_by: list[dict], **extra) -> dict:
    return {"sample": 0, "confirmed": confirmed,
            "item_span_quote": "keeps its name", "case_name": "c",
            "assertion_quote": "assert add(2, 3) == 5",
            "probe_saved": {"dir": "/nowhere/i3-x", "file": "t/test_p.py"},
            "stated_by": stated_by, **extra}


def _detect(leerie, tmp_path, monkeypatch, sample: dict, seed=None):
    """Detection with the judge reading every item met and item PROBED's
    falsifier recording `sample` (`seed(st, sha)` first, sha the commit
    read); returns rows by index and unmet_final by index."""
    _repo, _head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                            judged=False)
    if seed is not None:
        seed(st, asyncio.run(leerie._branch_head_sha(
            str(leerie._staging_path(st.run_dir)))))
    _falsifier_stub(leerie, monkeypatch, st, lambda kw, n: None)

    async def falsify(_st, _caps, _models, _efforts, *, indices, progress,
                      **_kw):
        items = progress.setdefault("items", {})
        for i in indices:
            smp = (sample if i == PROBED else
                   _sample(False, [], item_span_quote="x"))
            items[str(i)] = {"item_index": i,
                             "confirmed": bool(smp["confirmed"]),
                             "samples": [smp]}
        return {"enabled": True}
    monkeypatch.setattr(leerie, "_falsify_items", falsify)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    return ({r["item_index"]: r for r in gate["items"]},
            {u["item_index"]: u for u in gate["unmet_final"]})


def test_the_stating_item_reads_unmet_with_the_probe_in_its_words(
        leerie, tmp_path, monkeypatch):
    rows, unmet = _detect(leerie, tmp_path, monkeypatch, _sample(
        True, [{"item_index": STATING, "item_quote": QUOTE}]))
    assert rows[STATING]["verdict"] == "unmet"
    assert rows[STATING]["by"] == ["falsifier"]
    # Filed under the stating item, in its own words.
    assert unmet[STATING]["evidence_by"]["falsifier"] == (
        f"a falsifier probe of the item's words \"{QUOTE}\" fails under B* "
        "on the final tree")
    carried = [s for s in rows[STATING]["falsifier"]["samples"]
               if "stated" in s]
    assert len(carried) == 1
    assert carried[0]["stated"] == {"from_item": PROBED,
                                    "item_span_quote": "keeps its name"}
    assert carried[0]["item_span_quote"] == QUOTE
    # The saved probe the re-check re-runs is the stating item's now.
    assert carried[0]["probe_saved"] == {"dir": "/nowhere/i3-x",
                                         "file": "t/test_p.py"}
    assert rows[STATING]["falsifier"]["confirmed"] is True
    # The probed item stays unmet, its own words kept.
    assert rows[PROBED]["verdict"] == "unmet"
    assert unmet[PROBED]["evidence_by"]["falsifier"] == (
        "a falsifier probe of the item's words \"keeps its name\" fails "
        "under B* on the final tree")


def test_a_quote_not_in_the_named_items_words_counts_for_nothing(
        leerie, tmp_path, monkeypatch):
    rows, unmet = _detect(leerie, tmp_path, monkeypatch, _sample(
        True, [{"item_index": STATING, "item_quote": "returns 6"}]))
    assert rows[STATING]["verdict"] == "met"
    assert STATING not in unmet
    assert rows[PROBED]["verdict"] == "unmet"


def test_an_unconfirmed_sample_counts_for_nothing(leerie, tmp_path,
                                                  monkeypatch):
    rows, unmet = _detect(leerie, tmp_path, monkeypatch, _sample(
        False, [{"item_index": STATING, "item_quote": QUOTE}]))
    assert rows[STATING]["verdict"] == "met"
    assert rows[PROBED]["verdict"] == "met"
    assert not unmet


def test_a_reused_met_read_of_the_stating_item_is_read_again(
        leerie, tmp_path, monkeypatch):
    """A met read of the stating item kept for this commit is no read of a
    tree where a confirmed probe of its words fails: its row is rebuilt."""
    def seed(st, sha):
        st.data["delivery_item_reads"] = {sha: {str(STATING): {
            "row": {"item_index": STATING, "item": "kept", "verdict": "met",
                    "by": []}, "unmet": None}}}
        st.save()
    rows, unmet = _detect(leerie, tmp_path, monkeypatch, _sample(
        True, [{"item_index": STATING, "item_quote": QUOTE}]), seed=seed)
    assert rows[STATING]["verdict"] == "unmet"
    assert rows[STATING]["by"] == ["falsifier"]
    assert unmet[STATING]["evidence_by"]["falsifier"] == (
        f"a falsifier probe of the item's words \"{QUOTE}\" fails under B* "
        "on the final tree")


def test_a_reused_met_read_stays_when_nothing_states_it(leerie, tmp_path,
                                                         monkeypatch):
    def seed(st, sha):
        st.data["delivery_item_reads"] = {sha: {str(STATING): {
            "row": {"item_index": STATING, "item": "kept", "verdict": "met",
                    "by": []}, "unmet": None}}}
        st.save()
    rows, unmet = _detect(leerie, tmp_path, monkeypatch,
                          _sample(True, []), seed=seed)
    assert rows[STATING] == {"item_index": STATING, "item": "kept",
                             "verdict": "met", "by": []}
    assert STATING not in unmet


# --- the bar the stating item's own sample meets ----------------------------

TID_PART = {"item": "add works and no existing test newly fails",
            "parts": ["add works", "no existing test newly fails"],
            "part_checks": [{"part": "no existing test newly fails",
                             "check": "test_id_diff",
                             "verifiability": "execution"}]}


def test_a_named_test_outcome_part_needs_a_base_pass(leerie):
    """The entry's named part, not its quote, decides the bar (#1387): the
    quote copies item 1's sentence, which no part's text contains, and the
    part it names is item 1's test outcome, so the copy counts only once
    its probe passed on the run's start."""
    normalized = [{"item": "the module keeps its name"}, TID_PART]
    sentence = "add works and no existing test newly fails"
    stated = [{"item_index": 1, "item_quote": sentence,
               "part": "no existing test newly fails"}]
    plain = _sample(True, stated, item_span_quote="keeps its name")
    based = _sample(True, stated, item_span_quote="keeps its name",
                    gates={"passes_on_base": True})
    assert leerie._falsifier_stated_samples(
        {"0": {"samples": [plain]}}, normalized) == {}
    got = leerie._falsifier_stated_samples({"0": {"samples": [based]}},
                                           normalized)
    assert [(s["item_span_quote"], s["item_part"]) for s in got[1]] == [
        (sentence, "no existing test newly fails")]
    # The same quote naming item 1's other part needs no base pass.
    other = _sample(True, [{"item_index": 1, "item_quote": sentence,
                            "part": "add works"}],
                    item_span_quote="keeps its name")
    got = leerie._falsifier_stated_samples({"0": {"samples": [other]}},
                                           normalized)
    assert [(s["item_span_quote"], s["item_part"]) for s in got[1]] == [
        (sentence, "add works")]


def test_a_carried_sample_is_never_itself_a_source(leerie):
    normalized = [{"item": "alpha does a"}, {"item": "beta does b"},
                  {"item": "gamma does c"}]
    carried = {**_sample(True, [{"item_index": 2, "item_quote": "does c"}]),
               "stated": {"from_item": 0, "item_span_quote": "does a"}}
    assert leerie._falsifier_stated_samples(
        {"1": {"samples": [carried]}}, normalized) == {}


# --- the re-drive's re-check ------------------------------------------------

def test_the_recheck_makes_the_stating_item_unmet(leerie, tmp_path,
                                                  monkeypatch):
    _repo, _head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                            judged=False)
    st.data["delivery_gate"] = {"items": [
        {"item_index": STATING, "verdict": "met", "by": []},
        {"item_index": PROBED, "verdict": "met", "by": []}]}
    st.save()

    async def falsify(*_a, indices, progress, **_kw):
        items = progress.setdefault("items", {})
        for i in indices:
            smp = (_sample(True, [{"item_index": STATING,
                                   "item_quote": QUOTE}])
                   if i == PROBED else _sample(False, [],
                                               item_span_quote="x"))
            items[str(i)] = {"item_index": i,
                             "confirmed": bool(smp["confirmed"]),
                             "samples": [smp]}
        return {"enabled": True}
    monkeypatch.setattr(leerie, "_falsify_items", falsify)
    out = {STATING: {"unmet": False, "by": [], "evidence": ""},
           PROBED: {"unmet": False, "by": [], "evidence": ""}}
    asyncio.run(leerie._redrive_falsify_met(
        st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir), out))
    assert out[STATING]["unmet"] is True
    assert out[STATING]["by"] == ["falsifier"]
    assert out[STATING]["evidence_by"]["falsifier"] == (
        f"a falsifier probe of the item's words \"{QUOTE}\" fails under B* "
        "on the re-checked tree")
    samples = out[STATING]["falsifier"]["samples"]
    # Its own fresh sample first, then the carried one.
    assert [s.get("stated", {}).get("from_item") for s in samples] == [
        None, PROBED]
    assert out[PROBED]["unmet"] is True
