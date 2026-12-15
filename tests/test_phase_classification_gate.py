"""Tests for phase_classification_gate (DESIGN §8 *Independent adversarial
verification*): the classifier-coverage gate that runs an independent
classification_judge, gates on a non-empty miscategorizations array, and
re-drives phase_classify via _run_checked_loop.

Two tiers, mirroring test_phase_adherence_gate.py:
1. Source-coupling wiring pins.
2. Behavioral integration with stubbed claude_p + phase_classify.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from tests.source_calls import call_at, call_offsets
from tests.stub_helpers import _d1_covered


def _minimal_state(leerie, tmp_path, run_id="test-classification-gate-aaa"):
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / run_id).mkdir(parents=True)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "test", "worker_count": 0, "categories": ["documentation"]}
    st.save()
    return st


def _caps(leerie):
    caps = dict(leerie.DEFAULT_CAPS)
    caps["judgment_check_rounds"] = 3
    return caps


MODELS = {"classification_judge": "opus"}
EFFORTS = {"classification_judge": "medium"}


# === Tier 1: source-coupling wiring ========================================

class TestWiring:
    def test_invokes_classification_judge(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert 'schema_key="classification_judge"' in src

    def test_drop_marker_matches_the_orchestrator(self, leerie):
        """The tests below assert on `_DROP_MARKER`, a hand-written copy of
        the drop-list opener. Two of those assertions are negative and would
        pass against any reworded message, so without this coupling a reword
        in `leerie.py` would quietly make them vacuous rather than red."""
        src = inspect.getsource(leerie.phase_classification_gate)
        assert _DROP_MARKER in src, (
            f"the orchestrator no longer emits {_DROP_MARKER!r}; update the "
            "constant and re-check the two negative assertions that use it")

    def test_uses_run_checked_loop(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert call_offsets(src, "_run_checked_loop")

    def test_re_drives_phase_classify(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert call_offsets(src, "phase_classify")

    def test_dies_on_exhaustion(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert call_offsets(src, "die")

    def test_persists_audit_key(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert 'classification_coverage_gate' in src

    def test_called_in_run_phases_after_classify(self, leerie):
        src = inspect.getsource(leerie._run_phases)
        assert call_offsets(src, "phase_classification_gate")
        # Ordering: classify precedes the gate precedes provision.
        i_classify = call_at(src, "phase_classify")
        i_gate = call_at(src, "phase_classification_gate")
        i_prov = call_at(src, "phase_provision")
        assert i_classify < i_gate < i_prov

    def test_run_phases_returns_when_gate_routes_to_no_work(self, leerie):
        """The caller must stop the pipeline when the gate signals it
        already routed to the no-work terminal state — otherwise a
        finished_at-stamped run would fall through into provision/plan."""
        src = inspect.getsource(leerie._run_phases)
        i_gate = call_at(src, "phase_classification_gate")
        # The assignment + return-on-True must appear shortly after the call.
        tail = src[i_gate:i_gate + 400]
        assert "routed_to_no_work" in tail
        assert "return" in tail

    def test_consults_likely_already_satisfied_before_dying(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert "likely_already_satisfied" in src
        i_satisfied = src.index('st.data.get("likely_already_satisfied")')
        # The gate's failure, the last: the die()s before it refuse other
        # things.
        i_die_call = call_offsets(src, "die")[-1]
        assert i_satisfied < i_die_call, (
            "the already-satisfied check must be consulted BEFORE the "
            "die() call — die() calls sys.exit() and is unreachable "
            "afterward")

    def test_routes_to_finish_no_work_run(self, leerie):
        src = inspect.getsource(leerie.phase_classification_gate)
        assert call_offsets(src, "_finish_no_work_run")

    def test_return_type_is_bool(self, leerie):
        sig = inspect.signature(leerie.phase_classification_gate)
        assert sig.return_annotation in ("bool", bool)


# === Tier 2: behavioral ====================================================

def test_clean_classification_passes_without_re_drive(leerie, tmp_path,
                                                      monkeypatch):
    st = _minimal_state(leerie, tmp_path)

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [], "rationale": "ok"}

    async def fake_phase_classify(*a, **k):
        pytest.fail("phase_classify must NOT be re-driven on a clean gate")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert st.data.get("classification_coverage_gate") is not None


def test_clean_classification_logs_gate_clean(leerie, tmp_path, monkeypatch,
                                             capsys):
    """Regression pin: the success-path log line must actually execute.
    (A `return False` placed BEFORE this log() call would silently make
    it dead code — this happened during development of the Fix 2 routing
    change and no prior test caught it, since nothing asserted on the
    clean-path log output.)"""
    st = _minimal_state(leerie, tmp_path)

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [], "rationale": "ok"}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    out = capsys.readouterr().out
    assert "classification gate clean" in out


def test_miscategorization_triggers_re_drive_then_converges(leerie, tmp_path,
                                                            monkeypatch):
    st = _minimal_state(leerie, tmp_path)
    calls = {"n": 0}

    async def fake_claude_p(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"categories_reviewed": ["documentation"],
                    "miscategorizations": [{
                        "kind": "missing_category",
                        "category": "feature-implementation",
                        "concrete_work_evidence": "ships a landing page",
                    }], "rationale": "misses feature"}
        return {"categories_reviewed": ["documentation",
                                        "feature-implementation"],
                "miscategorizations": [], "rationale": "ok now"}

    redrives = {"n": 0}

    async def fake_phase_classify(*a, **k):
        redrives["n"] += 1
        st.data["categories"] = ["documentation", "feature-implementation"]

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert redrives["n"] == 1
    assert st.data["classification_coverage_gate"]["miscategorizations"] == []


def test_persistent_miscategorization_dies(leerie, tmp_path, monkeypatch):
    st = _minimal_state(leerie, tmp_path)

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": "feature-implementation",
                    "concrete_work_evidence": "ships a landing page",
                }], "rationale": "still misses"}

    async def fake_phase_classify(*a, **k):
        pass  # never fixes it

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))


def test_vague_miscategorization_does_not_gate(leerie, tmp_path, monkeypatch):
    """Anti-gaming: a miscategorization missing concrete_work_evidence is
    dropped and does NOT gate."""
    st = _minimal_state(leerie, tmp_path)

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": "feature-implementation",
                    "concrete_work_evidence": "",  # vague
                }], "rationale": "hand-wave"}

    async def fake_phase_classify(*a, **k):
        pytest.fail("a vague miscategorization must not re-drive")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))


def test_judge_crash_degrades_without_dying(leerie, tmp_path, monkeypatch):
    st = _minimal_state(leerie, tmp_path)

    async def fake_claude_p(**kwargs):
        raise leerie.WorkerError("judge crashed")

    async def fake_phase_classify(*a, **k):
        pass

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    # Degrades to the classifier's own categories — no SystemExit.
    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert st.data["categories"] == ["documentation"]


# === Fix 2: routing exhaustion to the cleared-but-empty terminal state ====
# Root-cause fix for the sibling-service incident: a task whose deliverable is
# already on HEAD can make classification unable to converge on a category
# set — the classifier's own investigation already explains why (the diff
# doesn't exist), so exhaustion should route to the SAME terminal state
# _detect_no_work produces post-plan, not die().

def test_exhaustion_routes_to_no_work_when_likely_already_satisfied(
        leerie, tmp_path, monkeypatch):
    st = _minimal_state(leerie, tmp_path)
    # The classifier's last real invocation would have persisted these
    # fields itself (test_already_satisfied_schema.py pins that write) —
    # simulate that here since fake_phase_classify below is a stub.
    st.data["likely_already_satisfied"] = True
    st.data["likely_already_satisfied_evidence"] = (
        "resolveActAsFdUser + all 4 route fixes + all named test files "
        "already present on HEAD at commit 2535ec6")
    st.save()

    async def fake_claude_p(**kwargs):
        # Same miscategorization every round — never resolved.
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": "testing",
                    "concrete_work_evidence": "regression tests required",
                }], "rationale": "still misses testing"}

    async def fake_phase_classify(*a, **k):
        pass  # never resolves the gap — exhaustion is the point

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert routed is True
    assert st.data["no_work_required"] is True
    assert st.data["finished_at"]
    assert st.data["waves"] == []


def test_exhaustion_still_dies_when_not_likely_already_satisfied(
        leerie, tmp_path, monkeypatch):
    """Control: the field absent (the common case) must not change
    existing behavior — exhaustion still die()s exactly as before."""
    st = _minimal_state(leerie, tmp_path)
    assert "likely_already_satisfied" not in st.data

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": "testing",
                    "concrete_work_evidence": "regression tests required",
                }], "rationale": "still misses testing"}

    async def fake_phase_classify(*a, **k):
        pass

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert st.data.get("no_work_required") is not True


def test_exhaustion_still_dies_when_satisfied_true_but_evidence_empty(
        leerie, tmp_path, monkeypatch):
    """The evidence-required discipline applies here too: a bare
    likely_already_satisfied=True with no evidence must not silently
    grant a no-work exit — same EMPTY_EVIDENCE spirit as
    prescribed_procedure."""
    st = _minimal_state(leerie, tmp_path)
    st.data["likely_already_satisfied"] = True
    st.data["likely_already_satisfied_evidence"] = ""
    st.save()

    async def fake_claude_p(**kwargs):
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": "testing",
                    "concrete_work_evidence": "regression tests required",
                }], "rationale": "still misses testing"}

    async def fake_phase_classify(*a, **k):
        pass

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))


def test_exhaustion_routes_to_no_work_when_an_earlier_round_found_it_satisfied(
        leerie, tmp_path, monkeypatch):
    """Root-cause fix for a SECOND occurrence of the sibling-service-shaped
    incident, after Fix 2 above already shipped: phase_classification_gate
    re-invokes phase_classify fresh on every re-classify round via
    _on_feedback, and each round's prompt is entirely focused on fixing
    the category set the judge rejected — not on re-confirming
    likely_already_satisfied. A real run hit exactly this: an early
    re-classify round explicitly found the task's deliverable already on
    HEAD and set the field, but the LAST round (the one judged on
    exhaustion) reverted to a bare category guess with no such assertion,
    and the gate died instead of routing to the no-work exit. The fix is
    OR-accumulation in phase_classify's own write site: once any round
    within this gate call sets the field with evidence, a later round
    that omits it must not clear it.

    Unlike every other test in this file, this one does NOT stub
    phase_classify — it stubs only claude_p and lets the REAL
    phase_classify run, so this test actually exercises the fixed
    write-site code end-to-end through the gate's real re-invocation
    loop. A version of this test that stubs phase_classify (as the rest
    of this file's tests do) would be vacuous here: the fake would have
    to perform the OR-preservation itself to reproduce the scenario,
    which proves nothing about whether phase_classify's own code does it
    (verified: such a version keeps passing even with the real fix fully
    reverted). tests/test_phase_classify_satisfied_or_preserve.py covers
    the same write site in isolation with more edge cases; this test is
    the composition proof that the two layers work together."""
    st = _minimal_state(leerie, tmp_path)
    first_evidence = (
        "ConfirmDialog + all 7 named fixes + all test files already "
        "present on HEAD at commit cb4f8be")

    classifier_calls = {"n": 0}
    judge_calls = {"n": 0}

    async def fake_claude_p(**kwargs):
        schema_key = kwargs.get("schema_key")
        if schema_key == "classifier":
            classifier_calls["n"] += 1
            if classifier_calls["n"] == 1:
                # The first re-classify round: finds it satisfied, with
                # evidence (mirrors the real incident's round 2).
                return {**_d1_covered(), "categories": ["documentation"],
                        "likely_already_satisfied": True,
                        "likely_already_satisfied_evidence": first_evidence}
            # Every LATER re-classify round: reverts to a bare category
            # guess, omitting the satisfied claim entirely (mirrors the
            # real incident's final, exhausting round).
            return {**_d1_covered(), "categories": ["documentation"]}
        # classification_judge: a DIFFERENT miscategorization category each
        # round (never repeating a prior round's issue signature), so
        # _run_checked_loop's oscillation guard never cuts the loop short —
        # it must run the full judgment_check_rounds=3 rounds, which is
        # what drives phase_classify's re-classify calls past the first one
        # and into the "later round reverts" branch above.
        judge_calls["n"] += 1
        missing_cat = ["testing", "feature-implementation", "refactoring"][
            (judge_calls["n"] - 1) % 3]
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": missing_cat,
                    "concrete_work_evidence": f"round {judge_calls['n']} finding",
                }], "rationale": "still misses a category"}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)

    # phase_classify's own _invoke does models["classifier"] (bracket
    # access, not .get()) — every other test in this file stubs
    # phase_classify entirely so that line never runs; this test is the
    # first to let the real phase_classify execute, so it needs its own
    # models/efforts dicts that also cover "classifier".
    models = dict(MODELS, classifier="sonnet")
    efforts = dict(EFFORTS, classifier="medium")

    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, models, efforts))
    assert routed is True
    assert st.data["no_work_required"] is True
    assert st.data["finished_at"]
    assert st.data["waves"] == []
    # The evidence surfaced in no_work_reasons must be the earlier round's
    # real finding, not a blank/overwritten value — proving the OR-preserved
    # evidence (not just the boolean) survived into the terminal state.
    assert first_evidence in str(st.data["no_work_reasons"])


def test_fresh_state_unaffected_by_or_preservation(leerie, tmp_path):
    """Control: a brand-new State with no pre-existing
    likely_already_satisfied key must behave identically to before this
    fix — nothing to OR-preserve when nothing was ever set."""
    st = _minimal_state(leerie, tmp_path)
    assert "likely_already_satisfied" not in st.data


# === Regression: barnacle classification-gate exhaustion (2026-07-31) ======
#
# Real incident: a task genuinely needing all three of bug-fixing +
# feature-implementation + testing cycled bug-fixing -> feature-implementation
# -> bug-fixing,testing across 3 rounds, never holding all three at once, and
# died at gate exhaustion. Root-caused to two compounding, independent
# defects, each pinned by its own isolated test below (deliberately NOT one
# combined end-to-end simulation with a hand-rolled "additive classifier"
# stub: an earlier version of this test used exactly that shape and turned
# out to be vacuous against BOTH fixes — the stub's own logic re-added
# whatever a prior round had stripped, so it passed identically whether
# either fix was present or reverted. Verified live: reverting either fix
# individually left that version of the test still green. Two narrow,
# directly-causal tests below replace it, each independently confirmed to
# fail when its OWN target fix (and only that fix) is reverted.)

def test_gate_survives_partial_progress_across_rounds(leerie, tmp_path, monkeypatch):
    """Fix 1: _run_checked_loop's oscillation guard must not abort on a
    round whose issues are a proper subset of an earlier round's — that is
    genuine partial progress, not a repeat. Isolates the guard fix at the
    phase_classification_gate layer by stubbing phase_classify directly
    (mirrors this file's existing convention), so no classifier
    self-check interaction is involved — only the gate's own outer
    _run_checked_loop call is exercised.

    Verified non-vacuous: reverting _run_checked_loop's `issue_set in
    seen_issue_sets` back to `any(issue_set <= seen for seen in
    seen_issue_sets)` makes this test die (SystemExit) at round 1 instead
    of reaching round 2's clean pass — the round-1 issue set ({testing})
    is a proper subset of round 0's ({feature-implementation, testing}),
    which the old guard treated as a false repeat."""
    st = _minimal_state(leerie, tmp_path)
    judge_calls = {"n": 0}

    async def fake_judge(**kwargs):
        judge_calls["n"] += 1
        if judge_calls["n"] == 1:
            # Round 0: two miscategorizations at once.
            return {"categories_reviewed": ["documentation"],
                     "miscategorizations": [
                         {"kind": "missing_category",
                          "category": "feature-implementation",
                          "concrete_work_evidence": "ev1"},
                         {"kind": "missing_category", "category": "testing",
                          "concrete_work_evidence": "ev2"}]}
        if judge_calls["n"] == 2:
            # Round 1: feature-implementation was fixed; testing is still
            # open. {testing} is a proper subset of round 0's
            # {feature-implementation, testing} — must NOT be treated as
            # a repeat.
            return {"categories_reviewed":
                     ["documentation", "feature-implementation"],
                     "miscategorizations": [
                         {"kind": "missing_category", "category": "testing",
                          "concrete_work_evidence": "ev3"}]}
        # Round 2: clean.
        return {"categories_reviewed":
                 ["documentation", "feature-implementation", "testing"],
                 "miscategorizations": []}

    classify_calls = []

    async def fake_phase_classify(*a, **k):
        classify_calls.append(1)
        if len(classify_calls) == 1:
            st.data["categories"] = ["documentation", "feature-implementation"]
        else:
            st.data["categories"] = [
                "documentation", "feature-implementation", "testing"]
        st.save()
        return {}

    monkeypatch.setattr(leerie, "claude_p", fake_judge)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    assert routed is False, "must converge, not route to no-work"
    assert judge_calls["n"] == 3, (
        "must reach round 2's clean judge call — a false abort on the "
        f"round-1 proper subset would stop at 2 calls, got {judge_calls['n']}")
    assert st.data["categories"] == [
        "documentation", "feature-implementation", "testing"]


def test_judge_confirmed_prevents_same_work_risk_from_stripping_within_classify(
        leerie, tmp_path, monkeypatch):
    """Fix 2: check_classifier_output's SAME_WORK_RISK/TEST_OWNERSHIP_RISK
    advisories must yield when both categories in a flagged pair are
    judge-confirmed — otherwise phase_classify's own inner retry loop
    keeps re-flagging a pair the independent classification_judge already
    vetted, on every round, forever (bounded only by judgment_check_rounds).
    Isolates the fix at the phase_classify layer directly (not through the
    gate), since this defect lives entirely inside phase_classify's own
    inner _run_checked_loop call.

    Verified non-vacuous: calling phase_classify with judge_confirmed
    omitted (the pre-fix default behavior) against the identical classifier
    stub makes SAME_WORK_RISK fire every round (the classifier keeps
    proposing the same pair, unaware anything is wrong), running 2 rounds
    before the loop's own repeat-detection aborts it — versus 1 round when
    judge_confirmed covers the pair and the advisory never fires at all."""
    st = _minimal_state(leerie, tmp_path)
    st.data["categories"] = ["bug-fixing"]
    st.save()
    calls = {"n": 0}

    async def stub(**kwargs):
        if kwargs.get("schema_key") == "forbidden_command_extractor":
            return {"forbidden_commands": []}
        calls["n"] += 1
        # Classifier keeps proposing the same pair every round — it has no
        # reason to change since it isn't given the judge's confirmation
        # through any other channel in this isolated test.
        return {**_d1_covered(), "categories": ["bug-fixing", "feature-implementation"]}

    monkeypatch.setattr(leerie, "claude_p", stub)
    models = dict(MODELS, classifier="sonnet")
    efforts = dict(EFFORTS, classifier="medium")

    result = asyncio.run(leerie.phase_classify(
        "task", st, _caps(leerie), False, models, efforts,
        judge_confirmed=frozenset({"bug-fixing", "feature-implementation"})))

    assert calls["n"] == 1, (
        "with the pair judge-confirmed, SAME_WORK_RISK must never fire, so "
        f"the loop accepts round 0 immediately: got {calls['n']} calls")
    assert st.data["categories"] == ["bug-fixing", "feature-implementation"]


def test_vague_spurious_category_does_not_block_implicit_confirmation(
        leerie, tmp_path, monkeypatch):
    """A spurious_category entry with empty concrete_work_evidence is a
    vague, ungated claim — it never surfaces in the gate's own `issues`
    (same anti-gaming rule as missing_category), so it must not silently
    exclude that category from judge_confirmed's implicit-confirmation-via-
    categories_reviewed path either: a category the gate effectively
    ignored this round (the objection was too vague to gate on) must still
    count as reviewed-without-real-objection.

    Made directly observable (not just "doesn't gate", which
    test_vague_miscategorization_does_not_gate above already covers for
    missing_category) by inspecting the judge_confirmed set actually
    passed into the re-invoked phase_classify on a round that DOES gate
    (a real missing_category alongside the vague spurious one) — proving
    the taint doesn't leak forward via judge_confirmed's cross-round
    accumulation. Verified non-vacuous: dropping this fix's
    `and (m.get("concrete_work_evidence") or "").strip()` guard on the
    `spurious` set (leerie.py ~13945) makes 'feature-implementation'
    absent from the captured judge_confirmed set below."""
    st = _minimal_state(leerie, tmp_path)
    st.data["categories"] = ["bug-fixing", "feature-implementation"]
    st.save()

    judge_calls = {"n": 0}
    captured_confirmed = {}

    async def fake_judge(**kwargs):
        judge_calls["n"] += 1
        if judge_calls["n"] == 1:
            return {"categories_reviewed":
                     ["bug-fixing", "feature-implementation"],
                     "miscategorizations": [
                         # Vague: no evidence — must not gate, must not taint.
                         {"kind": "spurious_category",
                          "category": "feature-implementation",
                          "concrete_work_evidence": ""},
                         # Real: gates, drives a second round.
                         {"kind": "missing_category", "category": "testing",
                          "concrete_work_evidence": "real evidence"}]}
        return {"categories_reviewed":
                 ["bug-fixing", "feature-implementation", "testing"],
                 "miscategorizations": []}

    async def fake_phase_classify(task, s, caps, clarify, models,
                                    efforts, judge_confirmed=frozenset(),
                                    review_note=""):
        captured_confirmed["set"] = set(judge_confirmed)
        st.data["categories"] = ["bug-fixing", "feature-implementation", "testing"]
        st.save()
        return {}

    monkeypatch.setattr(leerie, "claude_p", fake_judge)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)

    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    assert routed is False
    assert captured_confirmed["set"] == {
        "bug-fixing", "feature-implementation", "testing"}, (
        "feature-implementation (implicitly reviewed, only vaguely "
        "objected to) must still be judge_confirmed alongside bug-fixing "
        "(implicit) and testing (explicit missing_category): got "
        f"{captured_confirmed['set']}")


# === judge_confirmed retracts on an evidenced spurious finding =============
# Root cause of a measured production failure (run 47ee1e9e, v0.29.0):
# judge_confirmed was monotonic, so a category confirmed in an early round
# could never be dropped when a later round concretely objected to it. The
# re-classify prompt then carried "drop X" and "keep X" together — an order no
# classifier can satisfy — and the gate burned every round and died at phase 1.
# These tests deliberately assert nothing about WHY the judge's verdict
# changed: the recorded rationales argue a round-independent fact about the
# task, not the category that had joined, so refinement is not the
# explanation. Retraction is correct either way — the latest evidenced verdict
# is the one the gate must act on.

def _judge_rounds(leerie, monkeypatch, responses):
    """Drive the gate with canned judge responses; return the re-classify
    feedback the re-driven phase_classify actually received (its
    `review_note`, shown after the cut task — DESIGN §8 *Requirement
    coverage*)."""
    seen: list[str] = []
    calls = iter(responses)

    async def fake_claude_p(**kwargs):
        return next(calls)

    async def fake_phase_classify(task, st, *a, **k):
        seen.append(k.get("review_note", ""))

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "phase_classify", fake_phase_classify)
    return seen


# The re-classify prompt's drop-list opener, named once so three tests share
# one spelling. The constant is a hand-written COPY of the orchestrator's
# string, so on its own it cannot detect a reword: two of the three uses are
# negative assertions that pass trivially against any other wording.
# `TestWiring::test_drop_marker_matches_the_orchestrator` is what makes the
# drift detectable.
_DROP_MARKER = "The review found these categories spurious"


def _miscat(kind, category, evidence="concrete: the task ships no such work"):
    return {"kind": kind, "category": category,
            "concrete_work_evidence": evidence}


def test_evidenced_spurious_retracts_an_earlier_confirmation(
        leerie, tmp_path, monkeypatch):
    """The keep-list must not re-order a category the same feedback drops."""
    st = _minimal_state(leerie, tmp_path)
    seen = _judge_rounds(leerie, monkeypatch, [
        # r0: reviews [bug-fixing, documentation] clean, asks for testing.
        {"categories_reviewed": ["bug-fixing", "documentation"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "needs tests"},
        # r1: now objects to documentation — run 47ee1e9e's shape exactly.
        {"categories_reviewed": ["bug-fixing", "testing", "documentation"],
         "miscategorizations": [_miscat("spurious_category", "documentation")],
         "rationale": "docs are incidental"},
        {"categories_reviewed": ["bug-fixing", "testing"],
         "miscategorizations": [], "rationale": "clean"},
    ])

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    # Assert the VALUE of the second re-classify prompt, not that a keep-list
    # exists: the bug shipped a keep-list that was present and wrong.
    assert len(seen) == 2, seen
    second = seen[1]
    keep_line = [ln for ln in second.splitlines() if "keep every one" in ln]
    assert keep_line, second
    assert "documentation" not in keep_line[0], keep_line[0]
    assert "'testing'" in keep_line[0] and "'bug-fixing'" in keep_line[0]
    # ...and it is named in the drop list instead.
    assert _DROP_MARKER in second, second
    assert "'documentation'" in second.split(_DROP_MARKER)[1]


def test_vague_spurious_does_not_retract(leerie, tmp_path, monkeypatch):
    """A spurious entry with no concrete evidence never gates, so it must not
    strip the category either — the converse of the anti-gaming rule already
    pinned by test_vague_spurious_category_does_not_block_implicit_confirmation.
    """
    st = _minimal_state(leerie, tmp_path)
    seen = _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["bug-fixing", "documentation"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "needs tests"},
        {"categories_reviewed": ["bug-fixing", "testing", "documentation"],
         "miscategorizations": [
             _miscat("spurious_category", "documentation", ""),
             _miscat("missing_category", "refactoring")],
         "rationale": "hand-wave on docs"},
        {"categories_reviewed": ["bug-fixing", "testing"],
         "miscategorizations": [], "rationale": "clean"},
    ])

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    keep_line = [ln for ln in seen[1].splitlines() if "keep every one" in ln][0]
    assert "documentation" in keep_line, keep_line
    assert _DROP_MARKER not in seen[1]


def test_narrower_later_round_does_not_retract(leerie, tmp_path, monkeypatch):
    """OR-accumulation must survive the retraction fix: a round reviewing a
    NARROWER set says nothing about the categories it did not look at. Pins
    the 2026-07-31 regression (DESIGN §8) from the other direction."""
    st = _minimal_state(leerie, tmp_path)
    seen = _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["bug-fixing", "documentation"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "needs tests"},
        # Reviews only bug-fixing this round; documentation simply wasn't up
        # for debate and must survive.
        {"categories_reviewed": ["bug-fixing"],
         "miscategorizations": [_miscat("missing_category", "refactoring")],
         "rationale": "also refactoring"},
        {"categories_reviewed": ["bug-fixing"],
         "miscategorizations": [], "rationale": "clean"},
    ])

    asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    keep_line = [ln for ln in seen[1].splitlines() if "keep every one" in ln][0]
    for cat in ("documentation", "testing", "bug-fixing", "refactoring"):
        assert cat in keep_line, (cat, keep_line)


def test_exhaustion_reports_the_real_reclassify_count(
        leerie, tmp_path, monkeypatch, capsys):
    """The message printed caps['judgment_check_rounds'] (3) regardless of
    what ran. Feedback fires only while rnd < max_rounds - 1, so a 3-round
    budget re-classifies at most TWICE. Asserts the number, not that a
    number is present — die() writes to stderr, so reading the exception
    args would silently assert against an empty string."""
    st = _minimal_state(leerie, tmp_path)
    # Mirrors the shape of the measured production failure: two DISTINCT
    # rounds (each firing a re-classify) then a repeat that trips the
    # oscillation guard. Three judge calls, two re-classifies, cap of 3.
    seen = _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["bug-fixing"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "r0"},
        {"categories_reviewed": ["bug-fixing", "testing"],
         "miscategorizations": [_miscat("missing_category", "refactoring")],
         "rationale": "r1"},
        {"categories_reviewed": ["bug-fixing", "testing"],
         "miscategorizations": [_miscat("missing_category", "refactoring")],
         "rationale": "r2 repeats r1"},
    ])

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))

    err = capsys.readouterr().err
    assert "exhausted after 2 re-classify rounds" in err, err
    # The message's count must equal what actually ran, not the cap.
    assert len(seen) == 2, seen
    assert "3 re-classify" not in err, err
    # The remediation now names the escape hatch.
    assert "--skip-classification-check" in err, err


def test_skip_flag_never_spawns_the_judge(leerie, tmp_path, monkeypatch):
    """--skip-classification-check is a full bypass: no worker, categories
    untouched, and it never claims the run has no work."""
    st = _minimal_state(leerie, tmp_path)
    st.data["skip_classification_check"] = True

    async def fail_claude_p(**kwargs):
        pytest.fail("classification_judge must not spawn when skipped")

    monkeypatch.setattr(leerie, "claude_p", fail_claude_p)

    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    assert routed is False
    assert st.data["categories"] == ["documentation"]
    # A bypass is not a clean-pass judgment: no verdict recorded, matching
    # integrate_wave / phase_planning_coverage_gate / _filter_satisfied_subtasks.
    assert "classification_coverage_gate" not in st.data


def test_exhaustion_count_reflects_an_early_oscillation_abort(
        leerie, tmp_path, monkeypatch, capsys):
    """When every round repeats the same issue set the guard aborts after a
    single re-classify. The old message still claimed 3."""
    st = _minimal_state(leerie, tmp_path)
    seen = _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["documentation"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "r"} for _ in range(3)])

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))

    assert len(seen) == 1, seen
    err = capsys.readouterr().err
    assert "exhausted after 1 re-classify round " in err, err


def test_replays_the_recorded_non_converging_transcript(
        leerie, tmp_path, monkeypatch):
    """Regression corpus: the judge responses recorded for run 47ee1e9e
    (v0.29.0), which died at phase 1 without reaching the planner.

    Round 0 reviewed [bug-fixing, documentation] clean and asked for testing;
    round 1 objected to documentation once testing had joined the set. Under
    the monotonic judge_confirmed those two rounds produced a re-classify
    prompt ordering the classifier to keep and drop documentation at once,
    and the gate exhausted. The evidence strings are the recorded shape —
    multi-sentence prose with paths and punctuation — so the drop-list
    formatting is exercised on a real payload, not a toy one."""
    st = _minimal_state(leerie, tmp_path)
    st.data["categories"] = ["bug-fixing", "documentation"]
    st.save()

    r0_ev = ("the module's existing unit tests exercise session/attach/resume "
             "ordering, but none cover the same-origin child-frame realm race "
             "described in the report — which is why this regression shipped "
             "undetected.")
    r1_ev = ("the task is a regression fix in the frame-init module plus the "
             "associated registry-check logic — pure runtime behavior. The "
             "input report is the bug filing itself, not a documentation "
             "deliverable to produce or update.")

    seen = _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["bug-fixing", "documentation"],
         "miscategorizations": [
             _miscat("missing_category", "testing", r0_ev)],
         "rationale": "root-cause fix plus the tests that would have caught it"},
        {"categories_reviewed": ["bug-fixing", "testing", "documentation"],
         "miscategorizations": [
             _miscat("spurious_category", "documentation", r1_ev)],
         "rationale": "docs are incidental to the code change"},
        # With the fix the third round finally reviews a set it accepts.
        {"categories_reviewed": ["bug-fixing", "testing"],
         "miscategorizations": [], "rationale": "covers the work"},
    ])

    # The whole point: this must NOT raise SystemExit.
    routed = asyncio.run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))

    assert routed is False
    assert len(seen) == 2, seen
    contradictory = [t for t in seen
                     if _DROP_MARKER in t
                     and "documentation" in t.split("keep every one")[-1]]
    assert not contradictory, "gate re-sent the contradictory prompt"


def test_the_skip_flag_is_actually_seeded_on_a_fresh_run(leerie):
    """The producer half, which `test_skip_flag_never_spawns_the_judge` is
    blind to.

    That test hand-sets `st.data["skip_classification_check"]`, so it pins
    the CONSUMER and passes no matter what `_run_phases` writes — the exact
    shape that let `--skip-coverage-check` ship inert on every fresh run
    (`test_phase_planning_coverage_gate.py`'s
    `test_the_flag_is_actually_seeded_on_a_fresh_run`). This flag repeated
    it: the key was first added under `if args.resume:` only, so `.get()`
    returned None on every fresh run and the gate ran anyway — while the
    gate's own exhaustion `die()` tells the operator to re-run with the very
    flag a fresh re-run ignores.

    The general rule is derived in `test_state_fields.py`; this is the named
    pin in the file about this gate. The walk is imported, not
    re-implemented (`tests/test_no_duplicate_state_walks.py`).
    """
    from tests.test_state_fields import _state_init_branch_keys

    resume_keys, fresh_keys = _state_init_branch_keys(leerie)
    assert "skip_classification_check" in resume_keys
    assert "skip_classification_check" in fresh_keys, (
        "--skip-classification-check is inert on every fresh run: the key is "
        "never seeded, so the short-circuit reads None and the gate runs")


def test_refuses_to_send_a_contradictory_reclassify_prompt(
        leerie, tmp_path, monkeypatch, capsys):
    """The keep/drop disjointness guard must actually fire when violated.

    `_check`'s retraction makes the overlap unreachable through normal flow,
    so without driving it directly this is a `die()` that exists in source
    and is never called — the shape CLAUDE.md's structure-vs-substance table
    names. Forcing `_gating_spurious_categories` to report a category the
    gate has already confirmed reproduces the pre-fix state exactly.
    """
    st = _minimal_state(leerie, tmp_path)
    # The helper is consulted twice per round: once by `_check` (where it
    # drives the retraction) and once by the feedback builder (where it
    # drives the drop list). Reporting nothing to the first and a confirmed
    # category to the second simulates the retraction having silently
    # stopped working — the precise pre-fix state, and the only way the
    # keep-list and drop-list can intersect.
    seen_calls = []

    def _diverging(judge_result):
        seen_calls.append(1)
        return set() if len(seen_calls) == 1 else {"documentation"}

    monkeypatch.setattr(leerie, "_gating_spurious_categories", _diverging)
    _judge_rounds(leerie, monkeypatch, [
        {"categories_reviewed": ["documentation"],
         "miscategorizations": [_miscat("missing_category", "testing")],
         "rationale": "r0"},
    ])

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie), False, MODELS, EFFORTS))

    err = capsys.readouterr().err
    assert "both keep and drop" in err, err
    assert "documentation" in err, err
