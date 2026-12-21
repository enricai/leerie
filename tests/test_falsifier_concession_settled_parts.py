"""A falsifier's untested span in a part no probe is held to is no
concession (DESIGN §8 *A falsifier is asked only what a probe can observe*,
*One re-ask*, #1385).

Measured (#1385): a mixed item whose parts were a `reading` part and a
test-outcome part ("No regressions in existing tests", settled by the
failing-test-ID diff) drew 3 samples; each listed the test-outcome part in
`untested_scope`, as the test-outcome note told it to leave it, and each was
re-asked as conceded — 3 of the item's 6 falsifier calls. Their spans quoted
the item's sentence ("existing tests do not newly fail"), never the part's
words, so no text match could have told them apart: each entry now names
its part, copied from the item's `parts`, and code compares that string
with the parts it sent.

Final detection runs for real; only `claude_p` is stubbed. Synthetic text.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_delivery_detection import (EFFORTS, ITEM, MODELS,
                                           _detection_env, _falsifier_stub)
from tests.test_falsifier_concession_reask import _cnd, _ran_a_passing_probe

BEHAVIOUR_PART = ITEM
TEXT_PART = "a test for add is added"
OUTCOME_PART = "No regressions in existing tests"
MIXED = {"item": (ITEM + "; add a test for add; existing tests do not newly "
                  "fail"),
         "span": "S1", "verifiability": "tree",
         "parts": [BEHAVIOUR_PART, TEXT_PART, OUTCOME_PART],
         "part_checks": [{"part": OUTCOME_PART, "verifiability": "execution",
                          "check": "test_id_diff"}]}
# What the #1385 samples listed, as they quoted it: the item's sentence.
OUTCOME_SPAN = {"part": OUTCOME_PART,
                "span_quote": "existing tests do not newly fail"}
TEXT_SPAN = {"part": TEXT_PART, "span_quote": "add a test for add"}
BEHAVIOUR_SPAN = {"part": BEHAVIOUR_PART,
                  "span_quote": "the sum of its arguments"}


def _typing(*kinds: str) -> dict:
    return {"items": [{"item_index": 0, "parts": [
        {"part_index": j, "observable": k, "needs": "", "reason": "r",
         "cites": []} for j, k in enumerate(kinds)]}]}


def _detect(leerie, tmp_path, monkeypatch, scope: list[dict],
            typing: dict | None = None):
    """Detection over MIXED alone, one sample, whose first answer ran a
    probe and lists `scope` untested; a re-ask concedes nothing. The
    observability judge answers `typing` (none: every part observable)."""
    _repo, _head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                            k=1)
    st.data["required_items"] = [MIXED]
    st.save()

    def behave(kw, n):
        if not kw.get("resume_session"):
            _ran_a_passing_probe(leerie, st, kw)
            return _cnd(untested_scope=scope)
        return _cnd()
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def outer(**kw):
        if kw["schema_key"] == "observability_judge":
            calls.append(kw)
            return typing or {"items": []}
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", outer)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    fc = [c for c in calls if c["schema_key"] == "falsifier"]
    smp = st.data["delivery_gate"]["items"][0]["falsifier"]["samples"][0]
    return fc, smp


def test_a_span_only_in_the_test_outcome_part_is_not_reasked(
        leerie, tmp_path, monkeypatch):
    fc, smp = _detect(leerie, tmp_path, monkeypatch, [OUTCOME_SPAN])
    assert [c["sid"] for c in fc] == ["falsifier-i0-s0"]
    assert (smp["reasked"], smp["reask_reasons"]) == (False, [])
    # The sample was told the part is leerie's, and its words stay on the
    # record for an audit.
    assert "EXISTING TESTS ARE MEASURED BY LEERIE" in fc[0]["user_prompt"]
    assert smp["untested_scope"] == [OUTCOME_SPAN]


def test_a_behaviour_span_is_reasked_and_only_it_is_quoted_back(
        leerie, tmp_path, monkeypatch):
    fc, smp = _detect(leerie, tmp_path, monkeypatch,
                      [OUTCOME_SPAN, BEHAVIOUR_SPAN])
    assert [c["sid"] for c in fc] == ["falsifier-i0-s0",
                                      "falsifier-i0-s0-reask"]
    assert smp["reask_reasons"] == [["conceded"]]
    note = fc[1]["user_prompt"]
    assert note.startswith(leerie.FALSIFIER_CONCESSION_NOTE)
    assert json.loads(note[len(leerie.FALSIFIER_CONCESSION_NOTE):]) == {
        "observed_deviation": "", "untested_scope": [BEHAVIOUR_SPAN]}


@pytest.mark.parametrize("kind,reasked", [("reading", False),
                                          ("test_command", True)])
def test_a_span_in_a_part_every_sample_typed_reading_is_not_reasked(
        leerie, tmp_path, monkeypatch, kind, reasked):
    fc, smp = _detect(leerie, tmp_path, monkeypatch, [TEXT_SPAN],
                      _typing("test_command", kind, "test_command"))
    assert smp["reask_reasons"] == ([["conceded"]] if reasked else [])
    assert len(fc) == (2 if reasked else 1)


def test_a_part_named_as_no_listed_part_is_held_to(leerie, tmp_path,
                                                   monkeypatch):
    # The item's own words, not the part's: the sample named no part
    # leerie sent, so the span is held to and re-asked, as before.
    fc, smp = _detect(leerie, tmp_path, monkeypatch, [
        {"part": "existing tests do not newly fail",
         "span_quote": "existing tests do not newly fail"}])
    assert smp["reask_reasons"] == [["conceded"]]
    assert len(fc) == 2


def test_settled_parts_are_the_reading_and_test_outcome_parts(leerie):
    f = leerie._probe_settled_parts
    assert f(MIXED, []) == {2}
    assert f(MIXED, [1]) == {1, 2}
    assert f({"item": "x", "parts": ["a", "b"]}, [0]) == {0}
    # A whole "no regressions" item is every part the falsifier is shown.
    assert f({"item": "no regressions", "verifiability": "execution",
              "check": "test_id_diff"}, []) == {0}
    # The same set decides an item at the run's start: all settled, no
    # sample.
    rec = {"reading_parts": {"0": [0, 1]}}
    assert leerie._no_work_unprobeable([MIXED], rec) == {0}
    assert leerie._no_work_unprobeable([MIXED], {}) == set()
