"""The ratchet reads an item on its declared parts, as the delivery judge
does (DESIGN §8 *The ratchet reads an item on its declared parts*; issue
#1014).

Two finished runs rolled back a re-drive round that had fixed an item: the
ratchet's read of the met items, given neither the item's checklist nor its
test-outcome parts, typed "no regressions in existing tests" `behavioral`
and predicted that a test "should now fail". Its votes confirmed a met item
regressed, ahead of (or against) the round's failing-test-ID diff, which
owns that part. Here the real re-drive runs over a real slow pytest closure
and real merge checks; only `claude_p` (the workers), the broker cgroup, the
host-pressure gate and the re-drive's held-out evaluator are stubbed, as in
`test_ratchet_read_runs_first.py`.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import ModuleType

import pytest

from tests.test_kept_rounds_keep_merge_checks_green import GREEN
from tests.test_merge_checks_run_first import (_round_runs,
                                               _slow_redrive_world, _spy)

OWN = "Root-cause fixes only, with no band-aids or defensive coding"
OUTCOME = "Existing tests do not newly fail"
CHECK = {"part": OUTCOME, "verifiability": "execution",
         "check": "test_id_diff"}
MIXED = {"item": ("Fix root causes with no band-aids or defensive coding, "
                  "and no regressions in existing tests."),
         "span": "S2", "verifiability": "tree",
         "parts": [OUTCOME, OWN], "part_checks": [CHECK]}
OUTCOME_ONLY = {"item": "No regressions in existing tests.", "span": "S2",
                "verifiability": "tree", "parts": [OUTCOME],
                "part_checks": [CHECK]}
# The test file a "should now fail" prediction cites.
TEST_FILE = "tests/test_a.py"
PREDICTION = ("The existing test expects the old value for that input and "
              "was not updated, so it should now fail.")


def _part(index: int | None, *, kind: str, status: str, requirement: str,
          quote: str, path: str = "src/a.ts") -> dict:
    return {"requirement": requirement, "kind": kind, "status": status,
            **({} if index is None else {"checklist_index": index}),
            "cites": [{"path": path, "line_start": 1, "line_end": 1,
                       "quote": quote}]}


def _world(leerie: ModuleType, tmp_path: Path,
           monkeypatch: pytest.MonkeyPatch, item: dict, parts: list[dict]
           ) -> tuple[object, dict, object, list[dict]]:
    """A re-drive group over a slow real closure, with `item` met before it
    as item 1, and a read of the met items recorded cheaper than the tests,
    so it runs ahead of them. Every ratchet judge sample answers item 1
    `met: false` with `parts`. Returns the world, the group's record, the
    test-stage spy and every ratchet-judge payload."""
    w = _slow_redrive_world(leerie, tmp_path, monkeypatch,
                            comment_only=False)
    # A new list: World holds the shared module-level `ITEMS` list itself,
    # which an append would change for every later test.
    w.st.data["required_items"] = [w.st.data["required_items"][0],
                                   copy.deepcopy(item)]
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 1, "item": item["item"], "verdict": "met", "by": [],
         "judge": {"met_evidence": "src/a.ts holds"}}]
    w.st.data["delivery_ratchet"] = {"read_sec": 0.01}
    w.st.save()
    w.edits = [lambda w: w.write(GREEN, "fix: narrowed")]
    implementer = leerie.claude_p
    judged: list[dict] = []

    async def workers(**kw):
        if kw["schema_key"] == "implementer":
            return await implementer(**kw)
        if kw["schema_key"] == "verifiability_classifier":
            return {"items": [{"item_index": i, "verifiability": "in_tree",
                               "reason": "r"} for i in (0, 1)]}
        assert kw["schema_key"] == "delivery_ratchet", kw["schema_key"]
        judged.append(kw)
        return {"verdicts": [{"item_index": 1, "met": False,
                              "parts": parts, "evidence": PREDICTION,
                              "evidence_files": ["src/a.ts"]}]}
    monkeypatch.setattr(leerie, "claude_p", workers)
    tests, _checks = _spy(leerie, monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    return w, g1, tests, judged


def _entries(kw: dict) -> list:
    """The PREVIOUSLY VERIFIED ITEMS a ratchet-judge call was given."""
    head = "Re-verify each against the CURRENT tree):\n"
    text = kw["user_prompt"]
    body = text[text.index(head) + len(head):]
    body = body[:body.index("\n\nCHANGES SINCE THAT VERIFICATION")]
    return json.loads(body)


# The judge's "no regressions" restatement, typed `behavioral`, answering no
# entry (-1), no index at all, or the declared position of the test-outcome
# part (1), which is not an entry of the checklist: the checklist leaves it
# out, so its only entry is `OWN` at 0. The owned part is met, or not
# inspected: either way no owned part is unmet, so the vote's `met: false`
# rests only on the prediction.
@pytest.mark.parametrize("stale,own", [(-1, "met"), (None, "met"),
                                       (1, "met"), (-1, "not_inspected")])
def test_a_predicted_test_failure_never_rejects_the_round(
        leerie, tmp_path, monkeypatch, stale, own):
    parts = [_part(0, kind="static", status=own, requirement=OWN,
                   quote="export const a = 1"),
             _part(stale, kind="behavioral", status="unmet",
                   requirement="no regressions in existing tests",
                   quote="it(\"keeps the old value\", () => {",
                   path=TEST_FILE)]
    _w, g1, tests, judged = _world(leerie, tmp_path, monkeypatch, MIXED,
                                   parts)
    # The read found nothing it owns unmet, so the round's tests ran ...
    assert not g1.get("tests_not_run")
    assert _round_runs(tests, "redrive-r1g0") != []
    # ... and no read of item 1 rolled it back.
    assert g1["ratchet"]["regressed"] == []
    assert g1["ratchet"]["judge"]["confirmed"] == []
    assert g1["ratchet"]["judge"]["sample1_flags"] == []
    assert 1 not in (g1.get("ratchet_regressed") or [])
    # The judge was given the delivery judge's entry: its checklist less
    # the test-outcome part, that part named.
    (entry,) = _entries(judged[0])
    assert entry["item_index"] == 1
    assert entry["checklist"] == [{"checklist_index": 0, "part": OWN}]
    assert entry["test_outcome_parts"] == [OUTCOME]
    assert entry["prior_verified_evidence"] == "src/a.ts holds"


def test_an_owned_part_read_unmet_still_rejects_the_round_first(
        leerie, tmp_path, monkeypatch):
    parts = [_part(0, kind="static", status="unmet", requirement=OWN,
                   quote="export const a = 1"),
             _part(-1, kind="behavioral", status="unmet",
                   requirement="no regressions in existing tests",
                   quote="it(\"keeps the old value\", () => {",
                   path=TEST_FILE)]
    _w, g1, tests, judged = _world(leerie, tmp_path, monkeypatch, MIXED,
                                   parts)
    assert g1["rolled_back"] is True
    assert g1["ratchet_regressed"] == [1]
    assert g1["tests_not_run"] == \
        "the read of the met items rejected the round first"
    assert _round_runs(tests, "redrive-r1g0") == []
    assert len(judged) == 3
    # What the rollback hands on is the owned part alone.
    (read,) = [p["requirement"] for p in
               g1["ratchet"]["judge"]["unmet"]["1"]["parts"]]
    assert read == OWN


def test_an_item_whose_only_part_is_a_test_outcome_is_never_read(
        leerie, tmp_path, monkeypatch):
    parts = [_part(0, kind="behavioral", status="unmet",
                   requirement="no regressions in existing tests",
                   quote="it(\"keeps the old value\", () => {",
                   path=TEST_FILE)]
    _w, g1, tests, judged = _world(leerie, tmp_path, monkeypatch,
                                   OUTCOME_ONLY, parts)
    assert judged == []
    assert not g1.get("tests_not_run")
    assert _round_runs(tests, "redrive-r1g0") != []
    assert g1["ratchet"]["regressed"] == []
    # The round's failing-test-ID diff settles it: the execution route.
    assert 1 in g1["ratchet"]["execution"]
    assert 1 not in ((g1["ratchet"].get("judge") or {}).get("judged") or [])


def test_the_candidates_leave_out_an_item_no_judge_owns(leerie):
    normalized = [leerie._delivery_norm_item(x) for x in (
        {"item": "a keeps its guard", "verifiability": "tree"},
        MIXED, OUTCOME_ONLY,
        {"item": "no regressions", "verifiability": "execution",
         "check": "test_id_diff"})]
    prior = {0: "e", 1: "e", 2: "e", 3: "e"}
    assert leerie._ratchet_judge_candidates(normalized, prior) == [0, 1]
    assert [leerie._test_outcome_only_item(x) for x in normalized] == [
        False, False, True, False]


def test_a_verdict_is_read_from_the_parts_its_item_owns(leerie):
    entries = [{"checklist_index": 0, "part": OWN}]
    met = {"requirement": OWN, "kind": "static", "status": "met",
           "checklist_index": 0, "cites": []}
    extra = {"requirement": "no regressions", "kind": "behavioral",
             "status": "unmet", "checklist_index": -1, "cites": []}
    outcome = {**extra, "kind": "test_outcome", "checklist_index": 0}
    got = leerie._ratchet_owned_verdict(
        {"item_index": 1, "met": False, "parts": [met, extra]}, entries)
    assert (got["met"], got["parts"], got["parts_not_owned"]) == (
        True, [met], 1)
    # Only parts no judge owns: no vote either way.
    got = leerie._ratchet_owned_verdict(
        {"item_index": 1, "met": False, "parts": [extra, outcome]}, entries)
    assert (got["met"], got["parts"], got["parts_not_owned"]) == (
        None, [], 2)
    # An owned part not inspected beside a dropped one: no vote, since the
    # judge's `met: false` may rest on the dropped part alone.
    unread = {**met, "status": "not_inspected"}
    got = leerie._ratchet_owned_verdict(
        {"item_index": 1, "met": False, "parts": [unread, extra]}, entries)
    assert (got["met"], got["parts"]) == (None, [unread])
    # With nothing dropped, a verdict is read as given.
    whole = {"item_index": 1, "met": False, "parts": [unread]}
    assert leerie._ratchet_owned_verdict(whole, entries) == whole
    # An owned unmet part stays an unmet vote.
    unmet = {**met, "status": "unmet"}
    got = leerie._ratchet_owned_verdict(
        {"item_index": 1, "met": False, "parts": [unmet, extra]}, entries)
    assert (got["met"], got["parts"]) == (False, [unmet])
    # A verdict that came with no parts is read as given.
    bare = {"item_index": 1, "met": False, "parts": []}
    assert leerie._ratchet_owned_verdict(bare, entries) == bare
