"""No work rests on the bar a met item has, so the falsifier is asked first
(DESIGN §8).

Barnacle #788 (leerie 0.100.0, run 8978e20f): three held-out sets were
discarded as fixed on HEAD and two as invalid, the no-work judge said it had
not run the tests, and the run ended as no work. The falsifier probe batch 1
confirmed on the tree merged as #808 still fails on that HEAD.

These run the real `_settle_pending_no_work`, `_no_work_unless_falsified` and
`_falsify_no_work`; the held-out results and the falsifier itself
(`_falsify_items`, a worker) are stubbed, and HEAD is a fixed sha.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_acceptance_no_work import (  # noqa: F401  (fixture import)
    _SETS,
    _results,
    _sibling,
    _st,
    finished,
)

HEAD = "a" * 40
ITEMS = [{"item": "the reported GET stays a GET", "verifiability": "tree"},
         {"item": "the fix is at the root cause", "verifiability": "tree"},
         {"item": "a human checks the live site", "verifiability": "external"}]


def _stubs(leerie, monkeypatch, confirm: set[int], *, skipped=None,
           raises=None, typing=None):
    """`_falsify_items` stubbed to confirm the items in `confirm`, and the
    observability typing that runs before it (`claude_p`) answering
    `typing(n)` for its sample n — raised when it is an exception; by
    default it types nothing, so every part stays observable. Returns the
    falsifier's calls, the typing's calls and the order of both."""
    calls: list[dict] = []
    typed: list[dict] = []
    order: list[str] = []

    async def head(_tree):
        return HEAD

    async def observability(**kw):
        assert kw["schema_key"] == "observability_judge", kw["schema_key"]
        typed.append(kw)
        order.append("observability_judge")
        got = typing(len(typed) - 1) if typing else {"items": []}
        if isinstance(got, Exception):
            raise got
        return got

    async def fake(st, caps, models, efforts, **kw):
        calls.append(kw)
        order.append("falsifier")
        if raises is not None:
            raise raises
        for i in kw["indices"]:
            ok = i in confirm
            kw["progress"]["items"][str(i)] = {"confirmed": ok, "samples": [{
                "confirmed": ok, "verdict": ("unmet_demonstrated" if ok
                                             else "could_not_demonstrate"),
                "case_name": f"variant {i} still fails",
                "probe_path": f"src/probe-i{i}.test.ts",
                "reason": f"the probe of item {i} fails under B*"}]}
        return {"enabled": True, **({"skipped": skipped} if skipped else {})}

    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_falsify_items", fake)
    monkeypatch.setattr(leerie, "claude_p", observability)
    return calls, typed, order


def _falsifier(leerie, monkeypatch, confirm: set[int], *, skipped=None,
               raises=None):
    return _stubs(leerie, monkeypatch, confirm, skipped=skipped,
                  raises=raises)[0]


def _settle(leerie, monkeypatch, st, results, acceptance=None, items=None):
    async def on_head(st_, caps):
        return results
    monkeypatch.setattr(leerie, "_acceptance_results_on_head", on_head)
    st.data["acceptance"] = acceptance or {"sets": _SETS}
    st.data["required_items"] = items if items is not None else ITEMS
    st.data["no_work_pending"] = True
    st.data["no_work_confirmation"] = {"classifier_evidence": "c",
                                       "judge_evidence": "j"}
    return asyncio.run(leerie._settle_pending_no_work_failing_open(
        st, dict(leerie.DEFAULT_CAPS), {}, {}))


def test_a_shown_item_disputes_a_no_work_with_no_valid_set(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    calls = _falsifier(leerie, monkeypatch, {1})
    assert _settle(leerie, monkeypatch, st, None) is False
    assert finished == []
    [kw] = calls
    assert kw["base_claim"] is True and kw["sha"] == HEAD
    assert kw["indices"] == [0, 1]            # never the external item
    acc = st.data["no_work_acceptance"]
    assert acc["verdict"] == "falsifier dispute"
    assert [d["item_index"] for d in acc["falsifier"]] == [1]
    ev = st.data["no_work_dispute"]["judge_evidence"]
    assert "the fix is at the root cause" in ev
    assert "variant 1 still fails" in ev and "variant 0" not in ev
    assert st.data["acceptance_dispute"]["falsifier"] is True
    assert "no_work_pending" not in st.data
    assert st.data["no_work_falsifier"]["sha"] == HEAD


def test_every_set_fixed_on_head_is_falsified_too(leerie, tmp_path,
                                                 monkeypatch, finished):
    """The #788 shape: no valid set, every written one fixed on HEAD."""
    st = _st(leerie, tmp_path)
    _falsifier(leerie, monkeypatch, {1})
    acc = {"sets": [], "written": 2, "discarded": [
        {"index": 1, "reason": "fixed_on_head_by_execution"},
        {"index": 2, "reason": "fixed_on_head_by_execution"}]}
    assert _settle(leerie, monkeypatch, st, None, acc) is False
    assert finished == []
    rec = st.data["no_work_acceptance"]
    assert rec["verdict"] == "falsifier dispute" and rec["discarded"]


def test_passing_sets_and_no_shown_item_end_as_no_work(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    calls = _falsifier(leerie, monkeypatch, set())
    assert _settle(leerie, monkeypatch, st, _results([True, True, True]))
    assert len(calls) == 1 and len(finished) == 1
    assert st.data["no_work_acceptance"]["verdict"] == "pass"
    assert st.data["no_work_falsifier"]["confirmed"] == []
    assert "acceptance_dispute" not in st.data


def test_a_failing_set_disputes_without_the_falsifier(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    calls = _falsifier(leerie, monkeypatch, {0, 1})
    assert _settle(leerie, monkeypatch, st,
                   _results([False, True, True])) is False
    assert calls == [] and st.data["no_work_acceptance"]["verdict"] == "dispute"


def test_a_shown_item_after_a_prior_dispute_is_accepted_at_the_bound(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    _sibling(st, "run-prev", dispute={"failing_sets": 0, "falsifier": True,
                                      "cases": ["item 1: x"]})
    _falsifier(leerie, monkeypatch, {1})
    assert _settle(leerie, monkeypatch, st, None) is True
    assert len(finished) == 1
    assert "variant 1 still fails" in next(iter(finished[0].values()))
    assert st.data["no_work_acceptance"]["verdict"] == "accepted after dispute"
    assert st.data["acceptance_dispute"]["accepted"] is True


def test_a_falsifier_that_cannot_run_leaves_the_no_work(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    _falsifier(leerie, monkeypatch, set(), skipped="no scoped test runner")
    assert _settle(leerie, monkeypatch, st, None) is True
    assert st.data["no_work_acceptance"]["verdict"] == "no valid sets"
    assert st.data["no_work_falsifier"]["skipped"] == "no scoped test runner"


def test_budget_exhaustion_in_the_falsifier_stops_the_run(
        leerie, tmp_path, monkeypatch, finished):
    st = _st(leerie, tmp_path)
    _falsifier(leerie, monkeypatch, set(),
               raises=leerie.WorkerBudgetExhausted("worker budget exhausted"))
    with pytest.raises(leerie.WorkerBudgetExhausted):
        _settle(leerie, monkeypatch, st, None)
    assert finished == []


# --- a falsifier is asked only what a probe can observe, at the start too ---
#
# #1056 (leerie 0.113.252, outcome `no_work`, correct): the no-work falsifier
# spent 12 of its 23 calls on two items no probe at the run's start can show
# unmet — "no name from the report appears anywhere" (only the files' own
# text) and "fix the root cause and introduce no test regressions" (the
# files' own text plus a test outcome, with no change to regress). These run
# the real `_settle_pending_no_work` → `_falsify_no_work` →
# `_observability_verdicts`; only `claude_p` (the typing) and `_falsify_items`
# are stubbed. Synthetic text throughout.

(BEHAVIOUR, READING, ROOT_AND_NO_REGRESSION, OUTCOME_ONLY,
 BEHAVIOUR_AND_OUTCOME, EXTERNAL, WHOLE_OUTCOME) = range(7)
TYPED_ITEMS = [
    {"item": "the reported GET stays a GET", "verifiability": "tree"},
    {"item": "no name taken from the report appears anywhere",
     "verifiability": "tree"},
    {"item": "fix the root cause and introduce no test regressions",
     "verifiability": "tree",
     "parts": ["fix the root cause", "introduce no test regressions"],
     "part_checks": [{"part": "introduce no test regressions",
                      "check": "test_id_diff",
                      "verifiability": "execution"}]},
    {"item": "the existing suite still passes", "verifiability": "tree",
     "parts": ["the existing suite still passes"],
     "part_checks": [{"part": "the existing suite still passes",
                      "check": "test_id_diff",
                      "verifiability": "execution"}]},
    {"item": "a HEAD stays a HEAD and no test regresses",
     "verifiability": "tree",
     "parts": ["a HEAD stays a HEAD", "no test regresses"],
     "part_checks": [{"part": "no test regresses", "check": "test_id_diff",
                      "verifiability": "execution"}]},
    {"item": "a human checks the live site", "verifiability": "external"},
    {"item": "introduce no regressions", "verifiability": "execution",
     "check": "test_id_diff"},
]


def _parts(i: int, *kinds: str) -> dict:
    return {"item_index": i, "parts": [
        {"part_index": j, "observable": k, "needs": "", "reason": "r",
         "cites": []} for j, k in enumerate(kinds)]}


def _typing(text_kind=lambda n: "reading"):
    """Sample n types the behaviour parts `test_command` and the text-only
    parts `text_kind(n)`; a test-outcome part is typed `test_command`, as a
    judge reading "no test regresses" would."""
    def typing(n):
        t = text_kind(n)
        return {"items": [
            _parts(BEHAVIOUR, "test_command"),
            _parts(READING, t),
            _parts(ROOT_AND_NO_REGRESSION, t, "test_command"),
            _parts(OUTCOME_ONLY, "test_command"),
            _parts(BEHAVIOUR_AND_OUTCOME, "test_command", "test_command")]}
    return typing


def _typed_settle(leerie, tmp_path, monkeypatch, typing):
    st = _st(leerie, tmp_path)
    calls, typed, order = _stubs(leerie, monkeypatch, set(), typing=typing)
    payloads: list[list[int]] = []
    real = leerie._observability_payload

    def spy(normalized, indices):
        indices = list(indices)
        payloads.append(indices)
        return real(normalized, indices)
    monkeypatch.setattr(leerie, "_observability_payload", spy)
    ended = _settle(leerie, monkeypatch, st, None, items=TYPED_ITEMS)
    return st, ended, calls, typed, order, payloads


def test_items_no_probe_at_the_start_can_show_unmet_draw_no_sample(
        leerie, tmp_path, monkeypatch, finished):
    st, ended, calls, typed, order, payloads = _typed_settle(
        leerie, tmp_path, monkeypatch, _typing())
    assert ended is True and len(finished) == 1
    # The typing ran on HEAD, before any sample, over the items detection
    # would type: never the external one nor the whole test-outcome one.
    assert order == ["observability_judge"] * 3 + ["falsifier"]
    assert payloads == [[0, 1, 2, 3, 4]]
    obs = st.data["delivery_gate"]["observability"]
    assert obs["sha"] == HEAD
    assert obs["reading_parts"] == {str(READING): [0],
                                    str(ROOT_AND_NO_REGRESSION): [0]}
    # Only items with a part a probe can show unmet at the start are
    # sampled: the behaviour item, and the mixed one whole for its behaviour.
    [kw] = calls
    assert kw["indices"] == [BEHAVIOUR, BEHAVIOUR_AND_OUTCOME]
    rec = st.data["no_work_falsifier"]
    assert rec["not_asked"] == [READING, ROOT_AND_NO_REGRESSION, OUTCOME_ONLY,
                                WHOLE_OUTCOME]
    assert rec["sha"] == HEAD and rec["confirmed"] == []


def test_a_split_vote_keeps_a_text_item_asked_at_the_start(
        leerie, tmp_path, monkeypatch, finished):
    st, _e, calls, _t, _o, _p = _typed_settle(
        leerie, tmp_path, monkeypatch,
        _typing(lambda n: "test_command" if n == 2 else "reading"))
    [kw] = calls
    assert kw["indices"] == [BEHAVIOUR, READING, ROOT_AND_NO_REGRESSION,
                             BEHAVIOUR_AND_OUTCOME]
    assert st.data["no_work_falsifier"]["not_asked"] == [OUTCOME_ONLY,
                                                         WHOLE_OUTCOME]


def test_a_failed_typing_withdraws_only_the_test_outcomes(
        leerie, tmp_path, monkeypatch, finished):
    st, _e, calls, typed, _o, _p = _typed_settle(
        leerie, tmp_path, monkeypatch,
        lambda n: leerie.WorkerError("observability sample failed"))
    assert len(typed) == 3
    [kw] = calls
    assert kw["indices"] == [BEHAVIOUR, READING, ROOT_AND_NO_REGRESSION,
                             BEHAVIOUR_AND_OUTCOME]
    assert st.data["no_work_falsifier"]["not_asked"] == [OUTCOME_ONLY,
                                                         WHOLE_OUTCOME]


def test_no_sample_at_all_when_no_item_is_probeable_at_the_start(
        leerie, tmp_path, monkeypatch, finished):
    items = [TYPED_ITEMS[i] for i in (READING, ROOT_AND_NO_REGRESSION,
                                      OUTCOME_ONLY, EXTERNAL)]

    def typing(n):
        return {"items": [_parts(0, "reading"),
                          _parts(1, "reading", "test_command"),
                          _parts(2, "test_command")]}
    st = _st(leerie, tmp_path)
    calls, typed, _o = _stubs(leerie, monkeypatch, {0, 1, 2}, typing=typing)
    assert _settle(leerie, monkeypatch, st, None, items=items) is True
    assert calls == [] and len(typed) == 3 and len(finished) == 1
    assert st.data["no_work_falsifier"] == {"sha": HEAD, "confirmed": [],
                                            "not_asked": [0, 1, 2]}
    assert st.data["no_work_acceptance"]["verdict"] == "no valid sets"


def test_detection_on_the_same_commit_reuses_the_start_typing(
        leerie, tmp_path, monkeypatch, finished):
    st, _e, _c, typed, _o, _p = _typed_settle(
        leerie, tmp_path, monkeypatch, _typing())
    assert len(typed) == 3              # the typing of the run's start
    normalized = [leerie._delivery_norm_item(it) for it in TYPED_ITEMS]
    rec = asyncio.run(leerie._observability_verdicts(
        st, dict(leerie.DEFAULT_CAPS), {}, {}, staging=tmp_path, sha=HEAD,
        task="t", normalized=normalized, indices=[0, 1, 2, 3, 4]))
    assert len(typed) == 3              # no new sample: the record is reused
    assert rec["reading_parts"] == {str(READING): [0],
                                    str(ROOT_AND_NO_REGRESSION): [0]}
