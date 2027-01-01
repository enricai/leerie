"""A new probe that pulls against a kept probe is a trade-off, not unmet
evidence (DESIGN §8, #793).

Measured (#793, leerie 0.113.129): two required items pulled one heuristic
in opposite directions — "normalise random or ID-like path segments so one
resource counts as one target" and "no regressions", whose probes kept
differently named fixed endpoints apart. Every detection pass confirmed a
fresh pair at a harder edge of the line between them; every round made both
pass and was kept; after 7 passes and 8 rounds the run had neither regressed
nor converged. Nothing related a new probe to the probes the run already
kept. Now a sample the gates confirmed is compared, before it counts, with
every probe in the ratchet's watched set by `probe_tradeoff_judge`; a
verified pull leaves it unconfirmed, recorded in `probe_tradeoffs` and
listed in the PR.

Through the real `_run_delivery_detection` / `_falsify_items` path (and the
re-drive's `_redrive_falsify_met`), only `claude_p` stubbed. Item 0 plays
the probed item, item 3 the item whose probe the run kept.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_delivery_detection import (EFFORTS, ITEMS, MODELS, _claim,
                                           _demonstrate, _detection_env,
                                           _falsifier_stub)
from tests.test_falsifier_reading_settled import _answer

NEW_QUOTE = "assert add(2, 3) == 5"
KEPT_CASE = "test_add_keeps_negatives"
KEPT_QUOTE = "assert add(-2, -3) == -5"
KEPT_SRC = ("from calc import add\n\n\n"
            f"def {KEPT_CASE}():\n"
            f"    {KEPT_QUOTE}\n")
PROPERTY = "whether the arguments are negative"


def _pair(**over) -> dict:
    return {"kept": 0, "same_entry_point": True, "opposite_outcomes": True,
            "separating_property": PROPERTY, "line_stated": False,
            "line_exact": False, "task_quote": "", "new_quote": NEW_QUOTE,
            "kept_quote": KEPT_QUOTE,
            # Both inputs on one side: the probes conflict on any line
            # (DESIGN §8 point 8).
            "new_input_has_property": True, "kept_input_has_property": True,
            "new_input_quote": NEW_QUOTE, "kept_input_quote": KEPT_QUOTE,
            # What code agrees from those two (`_probe_tradeoff_agree`),
            # for tests deciding a pair directly.
            "same_side": True, **over}


def _watched_run(leerie, tmp_path, monkeypatch, *, watched: bool = True):
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          k=1)
    if watched:
        d = tmp_path / "kept-probes" / "i3"
        d.mkdir(parents=True)
        (d / "test_kept_probe.py").write_text(KEPT_SRC)
        st.data["delivery_ratchet"] = {"watch": {"3": {
            "sample": {"confirmed": True,
                       "case_id": f"test_kept_probe.py::{KEPT_CASE}",
                       "case_name": KEPT_CASE, "assertion_quote": KEPT_QUOTE,
                       "probe_saved": {"dir": str(d),
                                       "file": "test_kept_probe.py"}},
            "sha": head, "since": "r1g0"}}}
        st.save()
    return st, caps, head


def _stub(leerie, monkeypatch, st, answer):
    """Item 0's sample demonstrates; every other item's concedes. The
    probe-tradeoff judge answers `answer` (a dict, or an exception to
    raise)."""
    def behave(kw, n):
        if "falsifier-i0-" in kw["sid"]:
            return {**_demonstrate(kw, n), "reading_settled": True,
                    "conflicts_with": [], "stated_by": []}
        return _claim(verdict="could_not_demonstrate", probe_path="",
                      reading_settled=True, conflicts_with=[], stated_by=[])
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def with_judge(**kw):
        if kw["schema_key"] == "probe_tradeoff_judge":
            calls.append(kw)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", with_judge)
    return calls


def _detect(leerie, st, caps):
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    row0 = next(r for r in gate["items"] if r["item_index"] == 0)
    return gate, row0, row0["falsifier"]["samples"][0]


def _judge_calls(calls):
    return [c for c in calls if c["schema_key"] == "probe_tradeoff_judge"]


def _one_verdicts_draws(leerie, calls) -> dict:
    """The judge calls of one verdict: `PROBE_TRADEOFF_SAMPLES` draws of
    one payload, each its own session (DESIGN §8 point 7, #1025). Returns
    the first."""
    judge = _judge_calls(calls)
    assert len(judge) == leerie.PROBE_TRADEOFF_SAMPLES
    assert len({c["user_prompt"] for c in judge}) == 1
    assert len({c["sid"] for c in judge}) == len(judge)
    return judge[0]


class TestAProbePullingAgainstAKeptProbeIsATradeoff:
    def test_a_verified_pull_is_not_unmet_evidence(
            self, leerie, tmp_path, monkeypatch):
        """#793's shape: the new probe fails under B*, and the judge finds it
        and item 3's kept probe pin opposite sides of a line the task does
        not fix. Item 0 is not unmet, the trade-off is recorded, and the PR
        lists it."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        calls = _stub(leerie, monkeypatch, st,
                      {"pairs": [_pair()], "explanation": "they pull"})
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        (v,) = st.data["probe_tradeoffs"]
        assert smp["tradeoff"] == {"key": v["key"], "status": "pulls",
                                   "pulls_against": [3]}
        assert row0["falsifier"]["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        assert v["item_index"] == 0 and v["status"] == "pulls"
        assert v["case_name"] == "test_add_returns_the_sum"
        assert v["assertion_quote"] == NEW_QUOTE
        (p,) = v["pairs"]
        assert (p["item_index"], p["case_name"], p["status"],
                p["failures"]) == (3, KEPT_CASE, "pulls", [])
        assert p["separating_property"] == PROPERTY
        # The judge was shown the task, every item, both probes' sources.
        call = _one_verdicts_draws(leerie, calls)
        assert call["allowed_tools"] == leerie.PAYLOAD_ONLY_TOOLS
        assert call["autonomous"] is False
        prompt = call["user_prompt"]
        assert "KEPT probe 0 (it passes), for item 3" in prompt
        assert KEPT_SRC in prompt and NEW_QUOTE in prompt
        for j, it in enumerate(ITEMS):
            assert f"[item {j}] {it['item']}" in prompt
        # The PR names both probes and the line between them.
        lines = leerie._pr_probe_tradeoff_lines(st.data)
        assert lines[2].startswith("- Item 0's probe ")
        assert "was not counted as unmet" in lines[2]
        assert lines[3] == (
            f"  - item 3's kept probe `test_kept_probe.py` (\"{KEPT_CASE}\", "
            f"`{KEPT_QUOTE}`), on {PROPERTY}")
        body = leerie._format_pr_end_state_section(st.data)
        assert "## Trade-offs between required items" in body

    @pytest.mark.parametrize("pair, status", [
        # The kept probe's quote is not in its file: unverified.
        (_pair(kept_quote="assert add(1, 1) == 2"), "unsettled"),
        # The task states the line, code can decide it exactly and the
        # words take the new probe's side; the kept probe is not of the
        # other side here (same direction), so nothing is withdrawn — the
        # opposite-outcome case is
        # tests/test_opposite_probes_never_both_enforced.py.
        (_pair(line_stated=True, line_exact=True, line_side="new",
               opposite_outcomes=False, task_quote="add(2, 3) returns 5"),
         "holds"),
        # Same kind of outcome on different inputs: no pull.
        (_pair(opposite_outcomes=False), "holds"),
        # Another entry point.
        (_pair(same_entry_point=False), "holds"),
        # A stated line whose quote is in neither the task nor an item.
        (_pair(line_stated=True, task_quote="negatives stay negative"),
         "unsettled"),
        # A pair naming no kept probe is dropped.
        (_pair(kept=4), "unsettled"),
    ])
    def test_anything_but_a_verified_pull_stays_unmet(
            self, leerie, tmp_path, monkeypatch, pair, status):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, {"pairs": [pair], "explanation": "x"})
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["status"] == status
        assert smp["tradeoff"]["pulls_against"] == []
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert leerie._pr_probe_tradeoff_lines(st.data) == []

    def test_no_kept_probe_asks_nothing(self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch,
                                    watched=False)
        calls = _stub(leerie, monkeypatch, st, None)
        gate, _row0, smp = _detect(leerie, st, caps)
        assert _judge_calls(calls) == []
        assert smp["confirmed"] is True and "tradeoff" not in smp
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_a_failed_call_decides_nothing(self, leerie, tmp_path,
                                           monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, leerie.WorkerError("the CLI died"))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        # No judge answered: no status, on the record or the sample (DESIGN
        # §8 *A record says whether a judge answered*, #1556).
        assert smp["tradeoff"]["status"] is None
        (v,) = st.data["probe_tradeoffs"]
        assert "the CLI died" in v["error"] and "status" not in v
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]


class TestTheRedriveRecheckDoesNotReopenTheItem:
    def test_a_pulling_probe_leaves_a_met_item_met(self, leerie, tmp_path,
                                                   monkeypatch):
        """The re-drive's re-check re-falsifies a met item on staging
        (`_redrive_falsify_met`): a probe pulling against a kept probe no
        longer makes it unmet again, so the round is not re-driven."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [_pair()], "explanation": "they pull"})
        out = {0: {"unmet": False, "by": [], "evidence": ""}}
        asyncio.run(leerie._redrive_falsify_met(
            st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir),
            out))
        assert out[0]["unmet"] is False and out[0]["by"] == []
        assert out[0]["falsifier"]["confirmed"] is False
        assert out[0]["falsifier"]["samples"][0]["tradeoff"]["status"] \
            == "pulls"

    def test_a_probe_that_holds_still_reopens_it(self, leerie, tmp_path,
                                                 monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [_pair(opposite_outcomes=False)],
               "explanation": "same direction"})
        out = {0: {"unmet": False, "by": [], "evidence": ""}}
        asyncio.run(leerie._redrive_falsify_met(
            st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir),
            out))
        assert out[0]["unmet"] is True and out[0]["by"] == ["falsifier"]


class TestTheJudgesRegistration:
    def test_a_payload_only_sonnet_judgment_worker(self, leerie):
        assert "probe_tradeoff_judge" in leerie.WORKER_TYPES
        assert "probe_tradeoff_judge" in leerie.PLANNING_WORKER_TYPES
        assert "probe_tradeoff_judge" not in leerie.MODEL_DEFAULT_PER_WORKER
        assert leerie.EFFORT_DEFAULT_PER_WORKER["probe_tradeoff_judge"] \
            == "medium"
        assert "probe_tradeoffs" in leerie.STATE_FIELDS
        pair = leerie.SCHEMAS["probe_tradeoff_judge"]["properties"][
            "pairs"]["items"]
        assert set(pair["required"]) == {
            "kept", "same_entry_point", "opposite_outcomes",
            "separating_property", "line_stated", "line_side",
            "line_exact", "task_quote", "new_quote", "kept_quote",
            "same_line_as", "new_input_has_property",
            "kept_input_has_property", "new_input_quote",
            "kept_input_quote"}


KEPT2_CASE = "test_add_keeps_zero"
KEPT2_QUOTE = "assert add(0, 0) == 0"
KEPT2_SRC = ("from calc import add\n\n\n"
             f"def {KEPT2_CASE}():\n"
             f"    {KEPT2_QUOTE}\n")


def test_a_new_probe_is_compared_with_every_kept_probe_of_an_item(
        leerie, tmp_path, monkeypatch):
    """#799: item 3 has two kept probes — a second confirmed probe a later
    kept repair measured passing joins the watched set beside the first
    (`_ratchet_watch_join`), never in its place — so the new probe is
    compared with both, and it pulls against the second only. Before #799
    the second replaced the first, and the judge never saw the first."""
    st, caps, head = _watched_run(leerie, tmp_path, monkeypatch)
    d = tmp_path / "kept-probes" / "i3-second"
    d.mkdir(parents=True)
    (d / "test_kept_zero.py").write_text(KEPT2_SRC)
    assert leerie._ratchet_watch_join(st, {3: {
        "confirmed": True, "case_id": f"test_kept_zero.py::{KEPT2_CASE}",
        "case_name": KEPT2_CASE, "assertion_quote": KEPT2_QUOTE,
        "probe_saved": {"dir": str(d), "file": "test_kept_zero.py"}}},
        head, "r2g0") == [3]
    calls = _stub(leerie, monkeypatch, st, {"pairs": [
        _pair(kept=0, same_entry_point=False),
        _pair(kept=1, kept_quote=KEPT2_QUOTE,
              kept_input_quote=KEPT2_QUOTE)], "explanation": "x"})
    _gate, _row0, smp = _detect(leerie, st, caps)
    call = _one_verdicts_draws(leerie, calls)
    prompt = call["user_prompt"]
    assert "KEPT probe 0 (it passes), for item 3" in prompt
    assert "KEPT probe 1 (it passes), for item 3" in prompt
    assert KEPT_SRC in prompt and KEPT2_SRC in prompt
    (v,) = st.data["probe_tradeoffs"]
    assert [(p["case_name"], p["status"]) for p in v["pairs"]] == [
        (KEPT_CASE, "holds"), (KEPT2_CASE, "pulls")]
    assert smp["tradeoff"]["status"] == "pulls"
    assert smp["tradeoff"]["pulls_against"] == [3]
    assert smp["confirmed"] is False


def _stub_contested(leerie, monkeypatch, st, judge, resolver):
    """As `_stub`, but item 0's sample says the item's words do not settle
    what its probe asserts (`reading_settled` false): a contested reading,
    the intent resolver's question. The resolver answers `resolver`."""
    def behave(kw, n):
        if "falsifier-i0-" in kw["sid"]:
            return {**_demonstrate(kw, n), "reading_settled": False,
                    "conflicts_with": [], "stated_by": []}
        return _claim(verdict="could_not_demonstrate", probe_path="",
                      reading_settled=True, conflicts_with=[], stated_by=[])
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def with_judges(**kw):
        if kw["schema_key"] in ("probe_tradeoff_judge", "intent_resolver"):
            calls.append(kw)
            return judge if kw["schema_key"] == "probe_tradeoff_judge" \
                else resolver
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", with_judges)
    return calls


def _resolver_calls(calls):
    return [c for c in calls if c["schema_key"] == "intent_resolver"]


def _reading_questions(st) -> list[str]:
    return [qid for qid, q in (st.data.get("intent_questions") or {}).items()
            if q.get("source") == "reading"]


class TestAReadingSettledYesDoesNotExemptTheProbe:
    """#819 (leerie 0.113.146): two samples of item 1 were recognised as
    pulling against item 2's kept probe, but a third — the same item, the
    same pull — had its reading contested, the resolver settled it `yes`,
    and it was counted unmet with no trade-off check: the check ran only
    for samples with no `reading`. The re-drive drove it and its commit
    broke item 2's kept probe; the group was rolled back, the fifth in a
    row. The trade-off is now decided first, whatever the reading."""

    def test_a_contested_probe_that_pulls_is_not_unmet_and_asks_nothing(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        calls = _stub_contested(
            leerie, monkeypatch, st,
            {"pairs": [_pair()], "explanation": "they pull"},
            _answer("yes", task_asks="all"))
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        (v,) = st.data["probe_tradeoffs"]
        assert smp["tradeoff"] == {"key": v["key"], "status": "pulls",
                                   "pulls_against": [3]}
        assert len(_judge_calls(calls)) == leerie.PROBE_TRADEOFF_SAMPLES
        # No answer could make a pulling probe evidence: never asked.
        assert "reading" not in smp
        assert _resolver_calls(calls) == []
        assert _reading_questions(st) == []
        assert row0["falsifier"]["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]

    def test_a_contested_probe_that_holds_is_then_the_readings_to_settle(
            self, leerie, tmp_path, monkeypatch):
        st, caps, head = _watched_run(leerie, tmp_path, monkeypatch)
        calls = _stub_contested(
            leerie, monkeypatch, st,
            {"pairs": [_pair(opposite_outcomes=False)],
             "explanation": "same direction"},
            _answer("yes", task_asks="all"))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["tradeoff"]["status"] == "holds"
        assert smp["tradeoff"]["pulls_against"] == []
        assert smp["reading"]["decision"] == "yes"
        assert smp["confirmed"] is True
        assert len(_judge_calls(calls)) == leerie.PROBE_TRADEOFF_SAMPLES
        assert len(_resolver_calls(calls)) == 1
        # The question keeps the sample with its trade-off verdict, so a
        # resume that replays it reads the same one.
        (qid,) = _reading_questions(st)
        assert qid == f"intent-reading-i0-s0-{head[:12]}"
        assert st.data["intent_questions"][qid]["context"]["sample"][
            "tradeoff"]["status"] == "holds"
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
