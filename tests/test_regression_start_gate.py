"""The start side of a regression probe meets a failure-location gate too
(issue #1496; DESIGN §8 *A test outcome is the failing-test-ID diff's to
settle*, *A probe has one verdict*).

A "no regressions" probe is kept only if it passes on the run's start and
fails on the final tree. The final side must fail at the probe's quoted
assertion; the start side had no such gate, so a probe the start could not
even reach — it calls a function the run itself exported, or imports a name
the start lacks — "failed on the start too", and a regression in behaviour
the start already had was discarded. Measured: three samples of one item, a
TypeScript run on 0.113.445, each failing on the start with "<fn> is not a
function" on the line binding the function's result.

The start's reading is now `fail` only when the case failed at the quoted
assertion's own statement (the binding statements the final side counts as
the assertion's are left out there), and a start the probe did not load on
or failed elsewhere on is no verdict: the item is listed for a human, never
settled met over it. A start that genuinely fails at the assertion is still
"no regression".

The real `_falsify_items`, its gates, the held-out runner, the flip runner
and B* run on a synthetic pytest repository; only `claude_p` is stubbed and
the facts' effects (no reads, no imports) beside the real statement shape
(`_case_shape_facts`, tree-sitter). Synthetic text throughout.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.test_delivery_detection import (BUGGY, EFFORTS, MODELS,
                                           PROBE_REL, _claim, _facts_for,
                                           _falsifier_stub, _placed)
from tests.test_regression_item_falsified import (FIXED, TID,
                                                  _regression_env,
                                                  _tid_diff_met)

pytestmark = pytest.mark.skipif(not HAS_TREESITTER,
                                reason="the statement shape needs a parser")

# The start had the behaviour under a private name; the run exports it as
# `add` (and breaks it). A probe written against the run's surface cannot
# reach the start's.
UNEXPORTED = "def _add(a, b):\n    return a + b\n"

# The call binds the value the assertion reads: on a start without `add` it
# throws on line 5, the binding line; on the final tree it fails on line 6.
BINDING_PROBE = ("import calc\n\n\n"
                 "def test_add_returns_the_sum():\n"
                 "    v = calc.add(2, 3)\n"
                 "    assert v == 5\n")
BINDING_QUOTE = "assert v == 5"
# Imports the name the run exported: on the start the file does not load.
IMPORT_PROBE = ("from calc import add\n\n\n"
                "def test_add_returns_the_sum():\n"
                "    assert add(2, 3) == 5\n")
IMPORT_QUOTE = "assert add(2, 3) == 5"


def _real_shape(leerie, monkeypatch) -> None:
    """The facts as `_probe_case_facts_placed` gives them: the statement
    shape read from the probe's syntax, and no effects."""
    def facts(tree, probe, case, **_kw):
        text = Path(probe).read_text()
        shape = leerie._case_shape_facts(PROBE_REL, text, case)
        assert not shape.get("error"), shape
        return {**_facts_for(text), "steps": shape["steps"],
                "asserts": shape["asserts"]}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(facts))


def _writer(leerie, monkeypatch, st, src: str, quote: str) -> None:
    def behave(kw, n):
        p = Path(kw["cwd"]) / PROBE_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src)
        return _claim(assertion_quote=quote,
                      item_span_quote="no regressions")
    _falsifier_stub(leerie, monkeypatch, st, behave)


def _detect(leerie, monkeypatch, st, caps, src: str, quote: str) -> dict:
    """Real delivery detection over the item, the falsifier writing `src`:
    the item's `delivery_gate` row."""
    _writer(leerie, monkeypatch, st, src, quote)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    (row,) = st.data["delivery_gate"]["items"]
    return row


def _falsify_with(leerie, monkeypatch, st, caps, sha, src: str,
                  quote: str) -> dict:
    _writer(leerie, monkeypatch, st, src, quote)
    progress: dict = {}
    asyncio.run(leerie._falsify_items(
        st, caps, {"falsifier": "sonnet"}, {"falsifier": "medium"}, sha=sha,
        normalized=[leerie._delivery_norm_item(TID)], indices=[0],
        parts_by_idx={}, reading={}, progress=progress, persist=None))
    return progress["items"]["0"]


def _env(leerie, tmp_path, monkeypatch, own_src: str):
    repo, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, own_src)
    _real_shape(leerie, monkeypatch)
    return repo, own, sha, st, caps


def _regression_gap(leerie, st) -> list[dict]:
    return [g for g in st.data.get("needs_human_verification") or []
            if g.get("source") == leerie.REGRESSION_BASE_GAP_SOURCE]


@pytest.mark.parametrize("src,quote,reason", [
    # The issue's shape: the call into the run's new surface throws on the
    # line binding the value the assertion reads.
    (BINDING_PROBE, BINDING_QUOTE, "outside_assertion"),
    # The probe does not load on the start at all.
    (IMPORT_PROBE, IMPORT_QUOTE, "case_not_run"),
])
def test_a_start_the_probe_cannot_reach_is_no_verdict_not_no_regression(
        leerie, tmp_path, monkeypatch, src, quote, reason):
    """The start had the behaviour (it summed), the run exported it as
    `add` and made it subtract. The probe fails at its assertion on the
    final tree and cannot reach the start's code: that start is no verdict,
    so the demonstrated regression is not discarded as "fails on the start
    too" — the sample is unconfirmed with the start's typed reason, and real
    detection lists the item for a human instead of reading it met."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, src, quote)
    got = row["falsifier"]
    (smp,) = got["samples"]
    assert smp["gates"]["fails_under_bstar"] is True
    assert smp["gates"]["at_assertion"] is True
    base = smp["base_check"]
    assert (base["pre"], base["post"]) == ("unmeasured", "fail")
    assert base["pre_unmeasured"] == {"reason": reason}
    assert smp["gates"]["passes_on_base"] is None
    assert base["reason"] == ("the probe's case could not be measured on "
                              f"the run's start ({reason})")
    assert smp["confirmed"] is False and got["confirmed"] is False
    assert st.data["delivery_gate"]["unmet_final"] == []
    (gap,) = _regression_gap(leerie, st)
    assert TID["item"] in gap["detail"]
    assert f"the run's start ({reason})" in gap["detail"]
    # No reading of the start is recorded as a fail.
    assert not [r for r in (st.data.get("probe_results") or {}).values()
                if r.get("sha") == own and r.get("verdict") == "fail"]


def test_a_start_failing_at_the_assertion_is_still_no_regression(
        leerie, tmp_path, monkeypatch):
    """No regression of the rule: the start already subtracted, so the
    same probe reaches the start's `add` and fails at its assertion there —
    the base truly lacked the behaviour, and the sample is discarded as no
    regression with the start recorded failing."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, BUGGY)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, BINDING_PROBE,
                  BINDING_QUOTE)
    got = row["falsifier"]
    (smp,) = got["samples"]
    assert smp["gates"]["fails_under_bstar"] is True
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "fail", "fail")
    assert "pre_unmeasured" not in smp["base_check"]
    assert smp["gates"]["passes_on_base"] is False
    assert smp["confirmed"] is False and got["confirmed"] is False
    assert _regression_gap(leerie, st) == []
    assert [r["verdict"] for r in (st.data.get("probe_results") or {})
            .values() if r.get("sha") == own] == ["fail"]


def test_a_start_that_passes_still_confirms_the_regression(
        leerie, tmp_path, monkeypatch):
    """The start had `add` and summed: the probe passes there and fails on
    the final tree under B* — the regression is confirmed, as before."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, BINDING_PROBE,
                        BINDING_QUOTE)
    (smp,) = got["samples"]
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "pass", "fail")
    assert smp["gates"]["passes_on_base"] is True
    assert smp["confirmed"] is True and got["confirmed"] is True


def _bstar_base_reruns(leerie, monkeypatch, cid: str,
                       message: str | None) -> None:
    """The start's first reading runs for real (the probe passes there);
    every later run on the start — B*'s base reruns — fails the case with
    `message`, or (None) does not run it at all."""
    real = leerie._capture_failing_test_ids
    seen = {"pre": 0}

    async def capture(tree, cmd, st, caps, **kw):
        label = str(kw.get("label") or "")
        if label.endswith("-pre"):
            seen["pre"] += 1
            if seen["pre"] > 1:
                return ({"ids": [], "passed": [], "messages": {}}
                        if message is None else
                        {"ids": [cid], "passed": [],
                         "messages": {cid: message}})
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)


@pytest.mark.parametrize("message,reason", [
    (f"{PROBE_REL}:5: AttributeError: module 'calc' has no attribute",
     "outside_assertion"),
    (None, "case_not_run"),
])
def test_bstar_base_failures_outside_the_assertion_are_no_verdict(
        leerie, tmp_path, monkeypatch, message, reason):
    """B* with the start as its base side: the start passed the case on its
    first reading, and every base rerun then failed it only on the binding
    line (or did not run it). B* calls it `pre_existing`, but no start
    failure was at the assertion's own statement: the start keeps its
    `pass`, gives no verdict under B* with why, no settled start `fail` is
    recorded, and the base check is unmeasured rather than "no
    regression"."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, BINDING_PROBE,
                        BINDING_QUOTE)
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    rec = smp
    st.data.pop("probe_results", None)
    _bstar_base_reruns(leerie, monkeypatch, rec["case_id"], message)
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, rec, own, sha, label="bstar"))
    assert flips["b_star"]["pre_existing"] == [rec["case_id"]]
    assert (flips["pre"], flips["post"], flips["flip"]) == (
        "pass", "fail", False)
    assert flips["pre_unmeasured"] == {"reason": reason}
    assert not [r for r in (st.data.get("probe_results") or {}).values()
                if r.get("sha") == own and r.get("verdict") == "fail"]
    st.data.pop("probe_results", None)
    out = asyncio.run(leerie._regression_base_check(
        st, caps, rec, own, sha, label="bstar2", lock=asyncio.Lock()))
    assert out["passes_on_base"] is None
    assert out["reason"] == ("the probe's case could not be measured on "
                             f"the run's start ({reason})")


def test_bstar_base_failures_at_the_assertion_are_still_pre_existing(
        leerie, tmp_path, monkeypatch):
    """No regression of the rule: base reruns failing the case at the
    quoted assertion are a start that fails it — `pre_existing` stands, the
    start's settled `fail` is recorded, and the base check reads "no
    regression"."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, BINDING_PROBE,
                        BINDING_QUOTE)
    (smp,) = got["samples"]
    st.data.pop("probe_results", None)
    _bstar_base_reruns(leerie, monkeypatch, smp["case_id"],
                       f"{PROBE_REL}:6: AssertionError: assert 1 == 5")
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, smp, own, sha, label="bstar"))
    assert flips["b_star"]["pre_existing"] == [smp["case_id"]]
    assert "pre_unmeasured" not in flips
    assert [(r["verdict"], r["settled"]) for r in
            (st.data.get("probe_results") or {}).values()
            if r.get("sha") == own] == [("fail", True)]
    st.data.pop("probe_results", None)
    out = asyncio.run(leerie._regression_base_check(
        st, caps, smp, own, sha, label="bstar2", lock=asyncio.Lock()))
    assert out["passes_on_base"] is False


@pytest.mark.parametrize("line,start,want", [
    # The final side: the binding statement is the assertion's own.
    (5, False, "fail"),
    (6, False, "fail"),
    # The start: only the assertion's own statement.
    (5, True, "broken"),
    (6, True, "fail"),
    # No location on either side counts, as before.
    (None, True, "fail"),
])
def test_the_one_verdict_reads_a_start_by_the_assertions_own_statement(
        leerie, line, start, want):
    shape = leerie._case_shape_facts(PROBE_REL, BINDING_PROBE,
                                     "test_add_returns_the_sum")
    msg = ("AttributeError" if line is None
           else f"{PROBE_REL}:{line}: AttributeError")
    assert leerie._probe_verdict(
        [msg], PROBE_REL, BINDING_PROBE, BINDING_QUOTE,
        steps=shape["steps"], asserts=shape["asserts"],
        start=start) == want


def test_the_watch_reads_a_bstar_start_failing_outside_the_assertion_as_no_verdict(
        leerie, tmp_path, monkeypatch):
    """The ratchet's watch runs the same flip runner: a watched probe that
    passes on the repair's start, then fails there under B* only on the
    binding line. The start gave no verdict under B*, so the row decides
    nothing — unmeasured, not accepted, the item in `watch_unmeasured`, no
    flip (DESIGN §8 *A probe that gives no verdict decides nothing*) —
    and the probe stays watched."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, BINDING_PROBE,
                        BINDING_QUOTE)
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    assert leerie._ratchet_watch_join(st, {0: smp}, own, own) == [0]
    st.data.pop("probe_results", None)
    _bstar_base_reruns(leerie, monkeypatch, smp["case_id"],
                       f"{PROBE_REL}:5: AttributeError: no attribute 'add'")
    out = asyncio.run(leerie._ratchet_run_watch(st, caps, own, sha,
                                                label="w"))
    (row,) = out["watch"]
    assert (row["pre"], row["post"], row["flip"]) == ("pass", "fail", False)
    assert row["pre_unmeasured"] == {"reason": "outside_assertion"}
    assert row["unmeasured"] is True and row["accepted"] is False
    assert out["watch_unmeasured"] == [0] and out["watch_flipped"] == []
    assert sorted(leerie._ratchet_watch(st)) == [0]
