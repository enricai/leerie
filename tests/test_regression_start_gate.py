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


def _env(leerie, tmp_path, monkeypatch, own_src: str, **kw):
    repo, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, own_src, **kw)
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


# --- #1500: a call inside the assertion, and a check with no verdict -------

# The call is inside the assertion statement itself: on a start without
# `add` it throws on line 5, the assertion's own line, exactly where a wrong
# sum — or an `add` that raises — fails it. Location cannot tell the two
# apart; the callee witness (`calc.add` alone, evaluated, never called) can.
# It fails only where `add` does not resolve.

# The start has `add`, and it raises: the start genuinely lacked the
# behaviour, so there is nothing for the run to have broken.
RAISING = "def add(a, b):\n    raise ValueError('unsupported')\n"
TYPE_ERROR = "def add(a, b):\n    return a + str(b)\n"

INLINE_PROBE = ("import calc\n\n\n"
                "def test_add_returns_the_sum():\n"
                "    assert calc.add(2, 3) == 5\n")
INLINE_QUOTE = "assert calc.add(2, 3) == 5"


def _outcome_reasons(leerie, monkeypatch, st) -> list[str]:
    gate = st.data["delivery_gate"]
    monkeypatch.setattr(leerie, "_shipping_tree",
                        lambda _st: gate.get("final_tree"))
    leerie._decide_outcome(st, any_commits=True)
    return list(st.data.get("outcome_reasons") or [])


def _regression_reasons(reasons: list[str]) -> list[str]:
    return [r for r in reasons if "regression check could not be settled"
            in r]


@pytest.mark.parametrize("src,quote,reason", [
    # #1500's shape: the unresolvable call inside the assertion statement.
    (INLINE_PROBE, INLINE_QUOTE, "assertion_callee_unresolved"),
    # #1496's shapes, now kept off met and off done too.
    (BINDING_PROBE, BINDING_QUOTE, "outside_assertion"),
    (IMPORT_PROBE, IMPORT_QUOTE, "case_not_run"),
])
def test_an_unsettled_regression_check_is_never_met_nor_done(
        leerie, tmp_path, monkeypatch, src, quote, reason):
    """The start summed under a private name; the run exported `add` and
    made it subtract. Whatever the probe's shape, its start gives no
    verdict — for the inline call, because the callee the assertion calls
    does not resolve there and does on the run's commit — so the regression
    is not
    discarded: the row reads `unknown` (not met) with the reason, the PR
    lists it, and the run does not end `done` on it."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, src, quote)
    (smp,) = row["falsifier"]["samples"]
    assert smp["gates"]["at_assertion"] is True
    base = smp["base_check"]
    assert (base["pre"], base["post"]) == ("unmeasured", "fail")
    assert base["pre_unmeasured"] == {"reason": reason}
    assert smp["gates"]["passes_on_base"] is None
    assert smp["confirmed"] is False
    assert row["verdict"] == "unknown"
    assert row["regression_base_unmeasured"] == (
        f"the probe's case could not be measured on the run's start "
        f"({reason})")
    (gap,) = _regression_gap(leerie, st)
    assert f"the run's start ({reason})" in gap["detail"]
    (why,) = _regression_reasons(_outcome_reasons(leerie, monkeypatch, st))
    assert why.startswith("1 required item(s) whose regression check")
    assert f"({base['reason']})" in why
    assert st.data["outcome"] == "unconverged"


def test_a_start_failing_the_inline_assertion_on_its_own_value_is_still_no_regression(
        leerie, tmp_path, monkeypatch):
    """No mode-2 inflation: the start had `add` and already subtracted. The
    probe fails at its assertion there, and the case with the judgment
    taken out passes — every value the assertion judges was computed — so
    the start truly lacked the behaviour: discarded, the row met, nothing
    listed, no outcome reason."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, BUGGY)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "fail", "fail")
    assert "pre_unmeasured" not in smp["base_check"]
    assert smp["gates"]["passes_on_base"] is False
    assert row["verdict"] == "met"
    assert "regression_base_unmeasured" not in row
    assert _regression_gap(leerie, st) == []
    assert _regression_reasons(_outcome_reasons(leerie, monkeypatch, st)) == []


@pytest.mark.parametrize("own_src", [RAISING, TYPE_ERROR],
                         ids=["raises", "type_error"])
def test_a_start_whose_call_raises_at_the_inline_assertion_is_no_regression(
        leerie, tmp_path, monkeypatch, own_src):
    """No mode-2 block: the start had `add` and it raised (a `ValueError`
    of its own, or a `TypeError` adding a string). The probe fails at its
    assertion there, and the callee witness passes — `calc.add` resolves —
    so the start genuinely lacked the behaviour: discarded, the row met,
    nothing listed, no outcome reason. A witness that ran the call would
    fail there and read no verdict, leaving an honest run unconverged."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, own_src)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "fail", "fail")
    assert "pre_unmeasured" not in smp["base_check"]
    assert smp["gates"]["passes_on_base"] is False
    assert row["verdict"] == "met"
    assert "regression_base_unmeasured" not in row
    assert _regression_gap(leerie, st) == []
    assert _regression_reasons(_outcome_reasons(leerie, monkeypatch, st)) == []


# A statement after the quoted assertion calls what the run itself adds:
# `mul` is missing on the start and correct on the run's commit.
MUL_PROBE = ("import calc\n\n\n"
             "def test_add_returns_the_sum():\n"
             "    assert calc.add(2, 3) == 5\n"
             "    assert calc.mul(2, 3) == 6\n")
WITH_MUL = BUGGY + "\n\ndef mul(a, b):\n    return a * b\n"


def test_a_statement_after_the_quoted_assertion_never_decides_the_witness(
        leerie, tmp_path, monkeypatch):
    """No mode-2 block: the start had `add` and it raised, and had no
    `mul`; the run's commit subtracts in `add` and adds a correct `mul`.
    The probe fails at its quoted assertion on both. The callee witness
    asks only whether `calc.add` resolves: the case is cut after the quoted
    assertion, so the `mul` statement — failing on the start, passing on the
    run's commit — never runs and never reads as the quoted callee
    unresolved. Discarded, the row met, nothing listed, no outcome reason.
    A witness that kept the later statement read `assertion_callee_
    unresolved` here and held the honest run unconverged."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, RAISING,
                                    final_src=WITH_MUL)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, MUL_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "fail", "fail")
    assert "pre_unmeasured" not in smp["base_check"]
    assert smp["gates"]["passes_on_base"] is False
    assert row["verdict"] == "met"
    assert "regression_base_unmeasured" not in row
    assert _regression_gap(leerie, st) == []
    assert _regression_reasons(_outcome_reasons(leerie, monkeypatch, st)) == []


def _witness_reads(leerie, monkeypatch, **by_side) -> list[tuple[str, float]]:
    """The witness runs on each side named in `by_side` answer as given —
    `"timed_out"` (no report, `why` saying so) or `"fail"` (the case failing)
    — every other run real; returns each witness run's (label, timeout)."""
    real = leerie._capture_failing_test_ids
    seen: list[tuple[str, float]] = []

    async def capture(tree, cmd, st, caps, **kw):
        label = str(kw.get("label") or "")
        if label.endswith("-witness"):
            seen.append((label, kw["timeout"]))
            side = label.rsplit("-", 2)[-2]
            if by_side.get(side) == "timed_out":
                kw["why"].update(reason="timed_out",
                                 budget_sec=int(kw["timeout"]))
                return None
            if by_side.get(side) == "fail":
                got = await real(tree, cmd, st, caps, **kw) or {}
                return {**got, "passed": [],
                        "ids": [*(got.get("ids") or []),
                                *(got.get("passed") or [])]}
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    return seen


@pytest.mark.parametrize("own_src,side", [
    # The start's witness itself timed out.
    (BUGGY, "pre"),
    # The start's witness failed, and the run's commit's timed out.
    (UNEXPORTED, "post"),
])
def test_a_witness_that_timed_out_is_no_verdict_never_the_location(
        leerie, tmp_path, monkeypatch, own_src, side):
    """A witness run that hit its budget measured nothing: the start gives
    no verdict (`timed_out`, with that run's budget), the regression is not
    discarded on the location reading, the row is not met and the run does
    not end done (DESIGN §9 *A timeout is no verdict*)."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, own_src)
    _tid_diff_met(leerie, st, repo)
    seen = _witness_reads(leerie, monkeypatch, **{side: "timed_out"})
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    base = smp["base_check"]
    assert base["pre"] == "unmeasured"
    assert base["pre_unmeasured"]["reason"] == "timed_out"
    assert base["pre_unmeasured"]["budget_sec"] == int(seen[-1][1])
    assert smp["gates"]["passes_on_base"] is None
    assert row["verdict"] == "unknown"
    (why,) = _regression_reasons(_outcome_reasons(leerie, monkeypatch, st))
    assert "(timed_out)" in why
    assert st.data["outcome"] == "unconverged"


def test_the_witness_runs_within_what_the_start_reading_left(
        leerie, tmp_path, monkeypatch):
    """Both witness runs take what is left of the budget the start's
    reading was given — less than the worker's whole timeout, never more."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    seen = _witness_reads(leerie, monkeypatch)
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert smp["base_check"]["pre_unmeasured"] == {
        "reason": "assertion_callee_unresolved"}
    assert [lbl.rsplit("-", 2)[-2] for lbl, _t in seen] == ["pre", "post"]
    assert all(0 < t < caps["worker_timeout_sec"] for _l, t in seen)
    assert seen[1][1] < seen[0][1]


def test_a_witness_failing_on_the_run_commit_too_says_nothing(
        leerie, tmp_path, monkeypatch):
    """A language whose bare callee does not evaluate without a call (or
    does not compile) fails the witness wherever it runs: failing on the
    run's commit too, where its callees are the run's own, it says nothing,
    and the start's reading rests on its location, as it did before."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    _witness_reads(leerie, monkeypatch, post="fail")
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert smp["base_check"]["pre"] == "fail"
    assert "pre_unmeasured" not in smp["base_check"]
    assert smp["gates"]["passes_on_base"] is False


def test_a_run_commit_whose_install_failed_is_not_prepared_again(
        leerie, tmp_path, monkeypatch):
    """The run's commit is prepared for the start's callee witness only
    where that side was not to be measured (served or already read): a
    commit measured here whose own install failed stays `deps_failed`,
    checked out once, never prepared again for the witness (where a second
    install that worked would measure it over its recorded failure)."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, INLINE_PROBE,
                        INLINE_QUOTE)
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    st.data.pop("probe_results", None)
    real_checkout = leerie._probe_checkout
    real_deps = leerie._ensure_worktree_deps
    checkouts: list[str] = []

    async def checkout(st_, name, sha_):
        checkouts.append(name)
        return await real_checkout(st_, name, sha_)

    async def deps(tree, st_, caps_, **kw):
        if str(kw.get("label_prefix") or "").endswith("-post"):
            return False
        return await real_deps(tree, st_, caps_, **kw)
    monkeypatch.setattr(leerie, "_probe_checkout", checkout)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, smp, own, sha, label="inst"))
    assert flips["post"] == "unmeasured"
    assert flips["post_unmeasured"] == {"reason": "deps_failed"}
    assert checkouts.count("flip-post") == 1


def test_a_failing_witness_with_no_run_commit_tree_is_no_verdict(
        leerie, tmp_path, monkeypatch):
    """The start's witness fails (no `add` there) and the run's commit —
    already read, so prepared only for the witness — cannot be installed to
    read it against: that measured nothing, so the start gives no verdict
    (`assertion_callee_unmeasured`), never the location's `fail` that would
    discard the regression (DESIGN §9 *A failed install is no
    measurement*)."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    real_deps = leerie._ensure_worktree_deps

    async def deps(tree, st_, caps_, **kw):
        if str(kw.get("label_prefix") or "").endswith("-post"):
            return False
        return await real_deps(tree, st_, caps_, **kw)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    base = smp["base_check"]
    assert (base["pre"], base["post"]) == ("unmeasured", "fail")
    assert base["pre_unmeasured"] == {"reason": "assertion_callee_unmeasured"}
    assert smp["gates"]["passes_on_base"] is None
    assert row["verdict"] == "unknown"


def test_a_run_commit_already_read_passing_still_calibrates_the_witness(
        leerie, tmp_path, monkeypatch):
    """The run's commit was read before (here: `pass`), so it is not
    measured again, yet the start's failing witness is still read against
    it: its tree is prepared for the witness whatever that reading was, and
    a callee that resolves there and not on the start is
    `assertion_callee_unresolved` — never no verdict for want of a tree."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, INLINE_PROBE,
                        INLINE_QUOTE)
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    st.data.pop("probe_results", None)
    cid = smp["case_id"]
    saved = smp["probe_saved"]
    body = (Path(saved["dir"]) / saved["file"]).read_bytes()
    leerie._probe_result_put(
        st, leerie._probe_result_key(body, cid, "tests", sha), "pass",
        sha=sha, case_id=cid, by="flip")
    msg = f"{PROBE_REL}:5: AttributeError: module 'calc' has no attribute"
    real_capture, real_checkout = (leerie._capture_failing_test_ids,
                                   leerie._probe_checkout)
    checkouts: list[str] = []

    async def checkout(st_, name, sha_):
        checkouts.append(name)
        return await real_checkout(st_, name, sha_)

    async def capture(tree, cmd, st_, caps_, **kw):
        label = str(kw.get("label") or "")
        if label.endswith("-pre") or label.endswith("-pre-witness"):
            return {"ids": [cid], "passed": [], "messages": {cid: msg}}
        return await real_capture(tree, cmd, st_, caps_, **kw)
    monkeypatch.setattr(leerie, "_probe_checkout", checkout)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, smp, own, sha, label="known"))
    assert flips["post"] == "pass"
    assert (flips["pre"], flips["pre_unmeasured"]) == (
        "unmeasured", {"reason": "assertion_callee_unresolved"})
    assert checkouts == ["flip-pre", "flip-post"]


def test_a_start_passing_the_inline_assertion_still_confirms(
        leerie, tmp_path, monkeypatch):
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, INLINE_PROBE,
                        INLINE_QUOTE)
    (smp,) = got["samples"]
    assert (smp["base_check"]["pre"], smp["base_check"]["post"]) == (
        "pass", "fail")
    assert smp["confirmed"] is True and got["confirmed"] is True


def _start_reading(leerie, monkeypatch, *, located: bool,
                   witness: str) -> None:
    """The start's readings run for real; with `located` False each failing
    case's message there names no line (a runner that reports no failure
    location). The witness run is real (`witness == "real"`) or gives no
    report (`"none"`)."""
    real = leerie._capture_failing_test_ids

    async def capture(tree, cmd, st, caps, **kw):
        label = str(kw.get("label") or "")
        if label.endswith("-witness") and witness == "none":
            return None
        got = await real(tree, cmd, st, caps, **kw)
        if label.endswith("-pre") and not located and got:
            got = {**got, "messages": {c: "failed (the runner named no line)"
                                       for c in got.get("ids") or []}}
        return got
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)


@pytest.mark.parametrize("own_src,want", [
    # No location at all: the witness decides — it fails where `add` is not
    # there, and passes where `add` subtracts or raises.
    (UNEXPORTED, ("unmeasured", "assertion_callee_unresolved")),
    (BUGGY, ("fail", None)),
    (RAISING, ("fail", None)),
])
def test_a_start_failing_with_no_location_is_read_by_its_witness(
        leerie, tmp_path, monkeypatch, own_src, want):
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, own_src)
    _tid_diff_met(leerie, st, repo)
    _start_reading(leerie, monkeypatch, located=False, witness="real")
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    base = smp["base_check"]
    assert (base["pre"], (base.get("pre_unmeasured") or {}).get(
        "reason")) == want


def test_a_witness_that_gives_no_reading_leaves_the_location_reading(
        leerie, tmp_path, monkeypatch):
    """A witness that gives no reading says nothing either way: the start's
    reading rests on its location, as before #1500 (a fail at the
    assertion's own statement)."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    _start_reading(leerie, monkeypatch, located=True, witness="none")
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    (smp,) = row["falsifier"]["samples"]
    assert smp["base_check"]["pre"] == "fail"
    assert smp["gates"]["passes_on_base"] is False


def test_bstar_base_failures_at_an_inline_assertion_whose_call_fails_are_no_verdict(
        leerie, tmp_path, monkeypatch):
    """B*'s base reruns fail the case at the inline assertion's own line,
    and the callee witness fails on that start and passes on the run's
    commit: no start failure was the judgment, so `pre_existing` gives no
    verdict (`assertion_callee_unresolved`) and the base check is
    unmeasured. The witness runs within what B*'s confirm budget has left,
    never the worker's whole timeout."""
    _r, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify_with(leerie, monkeypatch, st, caps, sha, INLINE_PROBE,
                        INLINE_QUOTE)
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    st.data.pop("probe_results", None)
    cid = smp["case_id"]
    msg = f"{PROBE_REL}:5: AttributeError: module 'calc' has no attribute"
    seen = {"pre": 0}
    budgets: list[float] = []
    real = leerie._capture_failing_test_ids

    async def capture(tree, cmd, st_, caps_, **kw):
        label = str(kw.get("label") or "")
        if label.endswith("-witness"):
            budgets.append(kw["timeout"])
        if label.endswith("-pre-witness"):
            return {"ids": [cid], "passed": [], "messages": {cid: msg}}
        if label.endswith("-pre"):
            seen["pre"] += 1
            if seen["pre"] > 1:
                return {"ids": [cid], "passed": [], "messages": {cid: msg}}
        return await real(tree, cmd, st_, caps_, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, smp, own, sha, label="bstar"))
    assert flips["b_star"]["pre_existing"] == [cid]
    assert (flips["pre"], flips["flip"]) == ("pass", False)
    assert flips["pre_unmeasured"] == {
        "reason": "assertion_callee_unresolved"}
    # The start's and the run's commit's witness, each within what B* left.
    assert len(budgets) == 2
    assert all(0 < b < caps["confirm_budget_sec"] for b in budgets)


def test_a_settled_check_restores_met_and_leaves_other_verdicts(leerie):
    norm = [leerie._delivery_norm_item(TID)]
    unsettled = {"item_index": 0, "item": TID["item"], "verdict": "met",
                 "falsifier": {"confirmed": False, "samples": [
                     {"base_check": {"passes_on_base": None,
                                     "reason": "r1"}}]}}
    (got,) = leerie._settle_regression_base_rows([unsettled], norm)
    assert (got["verdict"], got["regression_base_unmeasured"]) == (
        "unknown", "r1")
    # Its own evidence still reads met: re-read on each new head and held
    # by the ratchet as a met row is (`_redrive_met_items`,
    # `_redrive_met_unread`, `_ratchet_prior_met_all`).
    assert leerie._row_reads_met(got) is True
    assert leerie._row_reads_met({**got, "verdict": "unknown",
                                  "regression_base_unmeasured": None}) is True
    assert leerie._row_reads_met({k: v for k, v in got.items()
                                  if k != "regression_base_unmeasured"}) is False
    settled = {**got, "falsifier": {"confirmed": False, "samples": [
        {"base_check": {"passes_on_base": False}}]}}
    (back,) = leerie._settle_regression_base_rows([settled], norm)
    assert back["verdict"] == "met"
    assert "regression_base_unmeasured" not in back
    # An unmet row stays unmet; an unknown another reader wrote stays.
    for v in ("unmet", "unknown"):
        (r,) = leerie._settle_regression_base_rows(
            [{**unsettled, "verdict": v}], norm)
        assert r["verdict"] == v and "regression_base_unmeasured" not in r


_SETTLED = {"confirmed": False, "samples": [
    {"base_check": {"passes_on_base": False}}]}
_UNSETTLED = {"confirmed": False, "samples": [
    {"base_check": {"passes_on_base": None, "reason": "r1"}}]}


def _marked(**kw) -> dict:
    return {"item_index": 0, "item": TID["item"], "verdict": "unknown",
            "by": [], "regression_base_unmeasured": "r1",
            "falsifier": _SETTLED, **kw}


def test_a_marked_row_whose_check_settles_reads_its_own_sources(leerie):
    """The mark says the row's own verdict is met — no more: once the check
    settles, a mixed row whose test-outcome part is now unmet reads unmet
    (the part applied again), never a bare met over it."""
    norm = [leerie._delivery_norm_item(TID)]
    part = {"parts": ["no regressions"], "verdict": "unmet",
            "new": ["t::a"], "reason": ""}
    (r,) = leerie._settle_regression_base_rows(
        [_marked(test_outcome_part=part)], norm)
    assert (r["verdict"], r["by"], r.get("other_parts")) == (
        "unmet", ["test_id_diff"], "met")
    assert "regression_base_unmeasured" not in r
    # Still unsettled: marked again over the row's own met.
    (r,) = leerie._settle_regression_base_rows(
        [_marked(falsifier=_UNSETTLED)], norm)
    assert (r["verdict"], r["regression_base_unmeasured"]) == ("unknown",
                                                               "r1")


def test_a_recheck_verdict_of_its_own_drops_the_mark(leerie, tmp_path):
    """A re-drive re-check that reads the item `unknown` writes a verdict
    of its own over a marked row: the stale mark goes with it, so its
    settled check never turns that `unknown` into met."""
    st = leerie.State(tmp_path / "state", "run-m")
    st.data = {"required_items": [TID],
               "delivery_gate": {"unmet_final": [],
                                 "items": [_marked(falsifier=_UNSETTLED)]}}
    leerie._redrive_apply_item_verdicts(st, {
        0: {"unmet": False, "unknown": True, "by": [], "evidence": "",
            "falsifier": _SETTLED}}, "sha")
    (r,) = st.data["delivery_gate"]["items"]
    assert r["verdict"] == "unknown"
    assert "regression_base_unmeasured" not in r


def test_a_resettle_reads_the_diff_over_a_marked_row(leerie, tmp_path,
                                                     monkeypatch):
    """The diff's re-read of a test-outcome row writes its own verdict:
    unmet when it confirmed a new failing test, whatever the mark said, and
    the mark is re-derived — gone once the check settled."""
    st = leerie.State(tmp_path / "state", "run-r")
    st.data = {"required_items": [TID],
               "delivery_gate": {"unmet_final": [],
                                 "items": [_marked(by=["test_id_diff"])]}}
    monkeypatch.setattr(leerie, "_test_outcome_verdict",
                        lambda _st, _t: {"verdict": "unmet", "new": ["t::a"]})
    leerie._resettle_test_outcome_rows(st, "tree")
    (r,) = st.data["delivery_gate"]["items"]
    assert (r["verdict"], r["new"]) == ("unmet", ["t::a"])
    assert "regression_base_unmeasured" not in r


def test_an_unsettled_row_is_still_read_again_and_held_as_met(
        leerie, tmp_path, monkeypatch):
    """Real detection over the inline shape on a start without `add`: the
    row reads `unknown`, and the re-drive's met readers and the ratchet's
    prior-met set still take it, so a later head can settle it."""
    repo, own, sha, st, caps = _env(leerie, tmp_path, monkeypatch,
                                    UNEXPORTED)
    _tid_diff_met(leerie, st, repo)
    row = _detect(leerie, monkeypatch, st, caps, INLINE_PROBE, INLINE_QUOTE)
    assert row["verdict"] == "unknown"
    assert leerie._redrive_met_items(st) == {0}
    assert list(leerie._ratchet_prior_met_all(
        st, st.data["required_items"])) == [0]


@pytest.mark.parametrize("path,text,case,quote,want", [
    ("test_a.py", INLINE_PROBE, "test_add_returns_the_sum", INLINE_QUOTE,
     "import calc\n\n\ndef test_add_returns_the_sum():\n"
     "    calc.add\n"),
    # The callee of every call the assertion judges, its arguments' calls
    # too, each once, never called; indentation kept.
    ("test_a.py", "def test_a():\n    x = 1\n"
     "    assert f(1) == g(x, f(h(5)))\n",
     "test_a", "assert f(1) == g(x, f(h(5)))",
     "def test_a():\n    x = 1\n    f\n    g\n    h\n"),
    # A callee computed by a call is not evaluated: the call inside it is.
    ("test_a.py", "def test_a():\n    assert make().add(1) == 2\n",
     "test_a", "assert make().add(1) == 2", "def test_a():\n    make\n"),
    # A no-call assertion calls no callee: no witness.
    ("test_a.py", "def test_a():\n    v = 5\n    assert v == 5\n", "test_a",
     "assert v == 5", None),
    # An assertion chain's own calls are not the call judged; `await` goes
    # with the call.
    ("a.test.ts", "test('a', async () => {\n  expect(await fn(1)).toBe(2);\n"
     "});\n", "a", "expect(await fn(1)).toBe(2);",
     "test('a', async () => {\n  fn;\n});\n"),
    # A function body the assertion may call (or not) is never read: no
    # callee left, no witness.
    ("a.test.js", "test('a', () => {\n  expect(() => fn(1)).toThrow();\n"
     "});\n", "a", "expect(() => fn(1)).toThrow();", None),
    # The statement's terminator kept.
    ("ATest.java", "class ATest {\n  @Test void a() {\n"
     "    assertEquals(5, Calc.add(2, 3));\n  }\n}\n", "a",
     "assertEquals(5, Calc.add(2, 3));",
     "class ATest {\n  @Test void a() {\n    Calc.add;\n  }\n}\n"),
    ("a_spec.rb", "describe 'x' do\n  it 'a' do\n"
     "    expect(add(2, 3)).to eq(5)\n  end\nend\n", "a",
     "expect(add(2, 3)).to eq(5)",
     "describe 'x' do\n  it 'a' do\n    add\n    eq\n  end\nend\n"),
    # A grammar whose call carries no `arguments` field (its arguments in a
    # suffix child).
    ("CalcTest.kt", "class CalcTest {\n  @Test fun a() {\n"
     "    assertEquals(5, calc.add(2, 3))\n  }\n}\n", "a",
     "assertEquals(5, calc.add(2, 3))",
     "class CalcTest {\n  @Test fun a() {\n    calc.add\n  }\n}\n"),
    # Nothing after the quoted assertion runs: the case is cut there, at
    # every level up to it — the rest of its block, the statements after
    # the block — and the next case stays.
    ("test_a.py", MUL_PROBE, "test_add_returns_the_sum", INLINE_QUOTE,
     "import calc\n\n\ndef test_add_returns_the_sum():\n    calc.add\n"),
    ("test_a.py", "def test_a():\n    x = 1\n    with ctx():\n"
     "        assert f(x) == 2\n        g()\n    h()\n\n\n"
     "def test_b():\n    pass\n", "test_a", "assert f(x) == 2",
     "def test_a():\n    x = 1\n    with ctx():\n        f\n\n\n"
     "def test_b():\n    pass\n"),
    # A later statement inside a callback and after it are cut; an argument
    # beside the case's body (a timeout) stays.
    ("a.test.js", "test('a', () => {\n  foo(() => {\n"
     "    expect(f()).toBe(1);\n    g();\n  }, 5000);\n  h();\n}, 9000);\n",
     "a", "expect(f()).toBe(1);",
     "test('a', () => {\n  foo(() => {\n    f;\n  }, 5000);\n}, 9000);\n"),
    # A grammar holding the whole body under one statement node: the
    # assertion's own node is reduced, and the statement after it cut.
    ("CalcTest.kt", "class CalcTest {\n  @Test fun a() {\n"
     "    assertEquals(5, calc.add(2, 3))\n"
     "    assertEquals(6, calc.mul(2, 3))\n  }\n}\n", "a",
     "assertEquals(5, calc.add(2, 3))",
     "class CalcTest {\n  @Test fun a() {\n    calc.add\n  }\n}\n"),
    ("T.swift", "final class T: XCTestCase {\n  func testAdds() {\n"
     "    XCTAssertEqual(add(2, 3), 5)\n    XCTAssertEqual(mul(2, 3), 6)\n"
     "  }\n}\n", "T.testAdds", "XCTAssertEqual(add(2, 3), 5)",
     "final class T: XCTestCase {\n  func testAdds() {\n    add\n  }\n}\n"),
    # A quoted assertion in a helper: the case's statements after its call
    # run however it is cut — no witness.
    ("test_a.py", "def check():\n    assert calc.add(2, 3) == 5\n\n\n"
     "def test_a():\n    check()\n    assert calc.mul(2, 3) == 6\n",
     "test_a", "assert calc.add(2, 3) == 5", None),
    # No quoted assertion statement: no witness.
    ("a_test.go", "package m\nimport \"testing\"\nfunc TestA(t *testing.T) "
     "{\n\tif add(2, 3) != 5 {\n\t\tt.Fatal(\"x\")\n\t}\n}\n", "TestA",
     "t.Fatal(\"x\")", None),
])
def test_the_witness_evaluates_the_callees_in_any_language(
        leerie, path, text, case, quote, want):
    assert leerie._callee_witness_probe(path, text, case, quote) == want
