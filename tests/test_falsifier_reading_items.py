"""A falsifier is asked only what a probe can observe (DESIGN §8, #947).

The falsifier is a runtime probe through a public entry point. An item that
is only the files' own text — what the change names or leaves out, that a
test exists — gives it nothing to exercise: on run b1901421 three such
items took 15 of detection's 36 falsifier calls, each answer
`could_not_demonstrate`, and item 0's samples each went through both
re-asks. The observability judge already types every part `reading` (a
fact about the files), `test_command` or `neither`; an item every part of
which every sample typed `reading` draws no falsifier sample, so neither
re-ask fires. A split vote, a failed sample, a mixed item or an item
carrying a test outcome stays asked.

Final detection runs for real (judge pass, observability, falsifier, rows);
only `claude_p` is stubbed. Synthetic text throughout.
"""
from __future__ import annotations

import asyncio

from tests.stub_helpers import _prompt_checklists
from tests.test_delivery_detection import EFFORTS, MODELS, _detection_env

# _detection_env's items: 0 "add(2, 3) returns 5 …" (behaviour), 1 external,
# 2 untouched_paths, 3 "the module keeps its name" (the files' own text).
BEHAVIOUR, TEXT = 0, 3


def _typed(i: int, *kinds: str) -> dict:
    return {"item_index": i, "parts": [
        {"part_index": j, "observable": k, "needs": "", "reason": "r",
         "cites": []} for j, k in enumerate(kinds)]}


def _stub(leerie, monkeypatch, obs):
    """claude_p: the judge reads every asked item met, citing calc.py;
    observability sample n answers `obs(n)`; a falsifier sample answers
    `could_not_demonstrate` with no probe — the answer that is re-asked."""
    calls: list[dict] = []

    async def fake(**kw):
        calls.append(kw)
        key = kw["schema_key"]
        if key == "delivery_enumerator":
            return {"sets": []}
        if key == "delivery_judge":
            return {"verdicts": [{
                "item_index": i, "met": True, "evidence": "read",
                "parts": [{"requirement": "r", "kind": "static",
                           "status": "met", "checklist_index": j,
                           "cites": [{"path": "calc.py", "line_start": 1,
                                      "line_end": 1,
                                      "quote": "def add(a, b):"}]}
                          for j in entries]}
                for i, entries in sorted(
                    _prompt_checklists(kw["user_prompt"]).items())]}
        if key == "observability_judge":
            n = sum(1 for c in calls if c["schema_key"] == key) - 1
            return obs(n)
        assert key == "falsifier", key
        return {"verdict": "could_not_demonstrate", "probe_path": "",
                "case_name": "", "assertion_quote": "", "item_span_quote": "",
                "entry_point": "", "reason": "nothing to probe"}
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _detect(leerie, tmp_path, monkeypatch, obs):
    _repo, _head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                            judged=False, k=3)
    calls = _stub(leerie, monkeypatch, obs)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    rows = {r["item_index"]: r for r in st.data["delivery_gate"]["items"]}
    return st, rows, calls


def _falsifier_items(calls) -> list[int]:
    """The item each falsifier call (sample or re-ask) was about, by the
    sample id the falsifier names it with (`…-i<k>-…`)."""
    out = []
    for c in calls:
        if c["schema_key"] != "falsifier":
            continue
        out.append(int(c["sid"].split("-i", 1)[1].split("-", 1)[0]))
    return out


def _all_reading(n):
    return {"items": [_typed(BEHAVIOUR, "test_command"),
                      _typed(TEXT, "reading")]}


def test_an_item_every_sample_typed_reading_draws_no_falsifier_call(
        leerie, tmp_path, monkeypatch):
    st, rows, calls = _detect(leerie, tmp_path, monkeypatch, _all_reading)
    asked = _falsifier_items(calls)
    # The behaviour item is still falsified, every sample, and the text
    # item never is: no sample, so no re-ask either.
    assert TEXT not in asked
    assert asked.count(BEHAVIOUR) == 3
    gate = st.data["delivery_gate"]
    assert gate["observability"]["reading_parts"] == {str(TEXT): [0]}
    # The cited judge's verdict stands, and the row says why no probe ran.
    assert rows[TEXT]["verdict"] == "met"
    assert rows[TEXT]["falsifier_not_asked"] == "reading"
    assert rows[TEXT]["falsifier"] is None
    assert rows[BEHAVIOUR]["verdict"] == "met"
    assert "falsifier_not_asked" not in rows[BEHAVIOUR]
    assert len(rows[BEHAVIOUR]["falsifier"]["samples"]) == 3
    # The typing ran before the falsifier, so it could decide what is asked.
    order = [c["schema_key"] for c in calls
             if c["schema_key"] in ("observability_judge", "falsifier")]
    assert order[:3] == ["observability_judge"] * 3
    assert set(order[3:]) == {"falsifier"}


def test_a_split_vote_keeps_the_item_asked(leerie, tmp_path, monkeypatch):
    def obs(n):
        kind = "test_command" if n == 2 else "reading"
        return {"items": [_typed(BEHAVIOUR, "test_command"),
                          _typed(TEXT, kind)]}
    st, rows, calls = _detect(leerie, tmp_path, monkeypatch, obs)
    assert _falsifier_items(calls).count(TEXT) == 3
    assert st.data["delivery_gate"]["observability"]["reading_parts"] == {}
    assert "falsifier_not_asked" not in rows[TEXT]


def test_a_failed_sample_keeps_the_item_asked(leerie, tmp_path, monkeypatch):
    def obs(n):
        if n == 0:
            raise leerie.WorkerError("down")
        return _all_reading(n)
    st, rows, calls = _detect(leerie, tmp_path, monkeypatch, obs)
    assert _falsifier_items(calls).count(TEXT) == 3
    assert st.data["delivery_gate"]["observability"]["reading_parts"] == {}


# --- the decision rule -------------------------------------------------------

def _payload(leerie):
    items = [{"item": "a", "parts": ["names nothing from the report",
                                     "rejects an empty name"]},
             {"item": "a test for f exists"},
             {"item": "b", "parts": ["x", "y"]}]
    return leerie._observability_payload(items, [0, 1, 2])


def test_reading_is_unanimous_over_every_part_and_sample(leerie):
    p = _payload(leerie)
    f = leerie._observability_reading_parts
    every = {"items": [_typed(0, "reading", "test_command"),
                       _typed(1, "reading"), _typed(2, "reading", "reading")]}
    assert f([every] * 3, p) == {0: [0], 1: [0], 2: [0, 1]}
    # A sample that leaves a part out has not typed it `reading`.
    short = {"items": [_typed(0, "reading", "test_command"),
                       _typed(1, "reading"), _typed(2, "reading")]}
    assert f([every, every, short], p) == {0: [0], 1: [0], 2: [0]}
    # Fewer answering samples than OBSERVABILITY_SAMPLES is no unanimity.
    assert f([every, every, None], p) == {}
    assert f([every] * 2, p) == {}
    neither = {"items": [_typed(1, "neither"),
                         _typed(2, "reading", "reading")]}
    assert f([every, every, neither], p) == {2: [0, 1]}
    # A sample that leaves an item out has not typed it at all.
    assert f([every, every, {"items": [_typed(1, "reading")]}], p) == {
        1: [0]}


def test_an_item_carrying_a_test_outcome_is_asked_whatever_its_typing(
        leerie, tmp_path, monkeypatch):
    _repo, _head, st, _caps = _detection_env(leerie, tmp_path, monkeypatch,
                                             judged=False)
    normalized = [
        {"item": "keeps its name", "verifiability": "tree"},
        {"item": "fix it; existing tests do not newly fail",
         "verifiability": "tree",
         "parts": ["fix it", "existing tests do not newly fail"],
         "part_checks": [{"part": "existing tests do not newly fail",
                          "verifiability": "execution",
                          "check": "test_id_diff"}]},
        {"item": "no regressions", "verifiability": "execution",
         "check": "test_id_diff"}]
    st.data["delivery_gate"] = {"observability": {
        "sha": "0" * 40, "samples": 3, "unobservable": {},
        "reading_parts": {"0": [0], "1": [0, 1], "2": [0]}}}
    assert leerie._falsifier_reading_only(st, normalized) == {0}
    # An item only some of whose parts are `reading` is asked.
    st.data["delivery_gate"]["observability"]["reading_parts"] = {
        "0": [0], "1": [0]}
    normalized[0] = {"item": "x", "parts": ["names nothing", "rejects ''"]}
    assert leerie._falsifier_reading_only(st, normalized) == set()
    # An older record, written before the key existed, leaves every item
    # asked.
    st.data["delivery_gate"] = {"observability": {
        "sha": "0" * 40, "samples": 3, "unobservable": {}}}
    assert leerie._falsifier_reading_only(st, normalized) == set()


# --- the re-drive's re-check -------------------------------------------------

def test_the_recheck_falsifies_no_item_the_typing_found_text_only(
        leerie, tmp_path, monkeypatch):
    _repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                           judged=False)
    st.data["delivery_gate"] = {"observability": {
        "sha": "0" * 40, "samples": 3, "unobservable": {},
        "reading_parts": {str(TEXT): [0]}}}
    st.save()
    seen: list[list[int]] = []

    async def falsify(*_a, indices, progress, **_kw):
        seen.append(list(indices))
        return {"enabled": True}
    monkeypatch.setattr(leerie, "_falsify_items", falsify)
    out = {BEHAVIOUR: {"unmet": False, "by": [], "evidence": ""},
           TEXT: {"unmet": False, "by": [], "evidence": ""}}
    asyncio.run(leerie._redrive_falsify_met(
        st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir), out))
    assert seen == [[BEHAVIOUR]]
