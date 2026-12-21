"""Tests for the mid-run sibling-satisfied no-commits rescue
(DESIGN §8 *The mid-run sibling case*).

The defect: a test-only subtask whose entire deliverable a *sibling subtask*
already committed to the run branch (in an earlier wave, same run) reaches its
implementer, correctly reports `complete` with nothing to commit, and the
mechanical `check_branch_has_commits` no-op gate fails it as `no_commits`. The
plan-time `_filter_satisfied_subtasks` probe judged the BASE tree and could not
see the sibling's mid-run commit. A retry reproduces the identical no-op (the
work exists on the branch the subtask is measured against), the retry cap is
exhausted, and the wave dies — a deterministic loop that repeats on `resume`.

The first fix re-ran the `satisfied_probe` on the run-branch HEAD and settled
`complete` when it judged the criteria met. Settle-by-execution replaced that
override (DESIGN §8 *Settled by execution*): a verification-only subtask is
settled by running its `verify` commands. Re-driving every other no-commits
claim brought the loop back, so a no-op a sibling already delivered is now
settled on evidence (DESIGN §8 *A no-op a sibling already delivered is
settled on evidence*): a sibling's integration on its surface, its verify
commands passing, and this probe, all three. The probe never settles a claim
alone. The behavioural tests for that live in
tests/test_nothing_to_change_settle.py; the helper tests below pin the
probe's own contract.

These tests pin the helper's contract (stubbed `claude_p`, mirroring
test_filter_satisfied_subtasks.py) and source-couple the settle wiring
(mirroring test_empty_handoff_keeps_committed_work.py) so the fix can't be
silently reverted.
"""
from __future__ import annotations

import ast
import inspect
import subprocess
from pathlib import Path

from tests.conftest import _run, run_git_repo_first
from tests.source_calls import call_at, call_offsets, call_sites, if_testing


_CAPS = {"max_parallel": 4, "max_total_workers": 999}
_MODELS = {"satisfied_probe": "sonnet"}
_EFFORTS = {"satisfied_probe": None}


def _make_state(leerie, run_dir: Path):
    st = leerie.State.__new__(leerie.State)
    # claude_p derives the checkout write-denial from this
    # (_repo_write_denials); State.__new__ skips __init__, so it
    # must be set explicitly or both that and the §12 cwd guard
    # silently no-op.
    st.repo_root = "/leerie-test-user-repo"
    st.run_id = "test-run-midrun"
    st.run_dir = run_dir
    st.path = run_dir / "state.json"
    st.data = {
        "telemetry": {"calls": 0, "cost_usd": 0.0,
                      "input_tokens": 0, "output_tokens": 0},
        "verbosity": "quiet",
        "worker_count": 0,
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    st.path.write_text("{}")
    return st


def _sub(sid, **kw):
    s = {"id": sid, "title": sid, "success_criteria_seed": f"{sid} done"}
    s.update(kw)
    return s


def _patch_probe(leerie, monkeypatch, verdict):
    """Patch claude_p so the HEAD re-probe returns `verdict` (a dict with at
    least {satisfied}), or raises WorkerError when verdict == "CRASH". Records
    the cwd the probe was invoked with so we can assert it ran against the
    worktree (HEAD), not some other dir."""
    seen = {}

    async def fake_claude_p(*, user_prompt, sid, cwd=None, **_kw):
        seen["sid"] = sid
        seen["cwd"] = cwd
        seen["max_turns"] = _kw.get("max_turns")
        if verdict == "CRASH":
            raise leerie.WorkerError("probe boom")
        return verdict

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    # _load_prompt reads prompts/satisfied_probe.md off disk; keep it cheap and
    # decoupled from the real prompt text.
    monkeypatch.setattr(leerie, "_load_prompt", lambda *_a, **_k: "SYS")
    return seen



# ---------------------------------------------------------------------------
# _probe_criteria_satisfied_on_head — the helper contract
# ---------------------------------------------------------------------------

def test_satisfied_on_head_returns_drop_record(leerie, tmp_path, monkeypatch):
    st = _make_state(leerie, tmp_path / "run")
    seen = _patch_probe(leerie, monkeypatch, {
        "satisfied": True, "evidence": "sibling committed the test file",
        "checked": ["tests/test_x.py"]})
    drop = _run(leerie._probe_criteria_satisfied_on_head(
        _sub("test-003"), str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS))
    assert drop is not None
    assert drop["reason"] == "already_satisfied_mid_run"
    assert drop["evidence"] == "sibling committed the test file"
    assert drop["checked"] == ["tests/test_x.py"]
    # probed against the worktree (HEAD), and under a distinct sid namespace
    assert seen["cwd"] == str(tmp_path / "wt")
    assert seen["sid"] == "satisfied_probe-head-test-003"
    # The HEAD-probe's own larger budget, not the pre-schedule probe's
    # 20 — consequence-justified: a cap-out at this site had no recovery
    # below the run level, and the previously identical cap of 20 was
    # measured killing a run (all six HEAD-probe attempts for a genuine
    # no-op — two pre-spawn, four rescue — died at turns=21, 2026-09-29
    # — DESIGN §8). Asserted on the value claude_p RECEIVES, executing
    # the real helper.
    assert seen["max_turns"] == 40


def test_not_satisfied_returns_none(leerie, tmp_path, monkeypatch):
    # A genuine lazy/broken no-op: probe says not satisfied → no rescue, the
    # subtask must fall through to the existing retry path.
    st = _make_state(leerie, tmp_path / "run")
    _patch_probe(leerie, monkeypatch, {"satisfied": False, "evidence": "gap"})
    drop = _run(leerie._probe_criteria_satisfied_on_head(
        _sub("test-003"), str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS))
    assert drop is None


def test_no_criterion_never_probes(leerie, tmp_path, monkeypatch):
    # Without a success_criteria_seed there is nothing to judge → return None
    # WITHOUT calling claude_p (which would raise if reached).
    st = _make_state(leerie, tmp_path / "run")

    async def boom(**_kw):
        raise AssertionError("claude_p must not be called with no criterion")
    monkeypatch.setattr(leerie, "claude_p", boom)
    monkeypatch.setattr(leerie, "_load_prompt", lambda *_a, **_k: "SYS")

    sub = _sub("test-003")
    sub["success_criteria_seed"] = "   "  # blank/whitespace → no criterion
    drop = _run(leerie._probe_criteria_satisfied_on_head(
        sub, str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS))
    assert drop is None


def test_probe_crash_fails_safe_to_none(leerie, tmp_path, monkeypatch):
    # A probe WorkerError must NOT rescue — fail safe toward the retryable
    # no-op path (a probe crash must never mask a real lazy no-op).
    st = _make_state(leerie, tmp_path / "run")
    _patch_probe(leerie, monkeypatch, "CRASH")
    drop = _run(leerie._probe_criteria_satisfied_on_head(
        _sub("test-003"), str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS))
    assert drop is None


def test_budget_exhaustion_propagates(leerie, tmp_path, monkeypatch):
    # bump_workers' WorkerBudgetExhausted is the hard backstop and must
    # propagate, not be swallowed into a silent no-rescue. Mirrors
    # test_filter_satisfied_subtasks.py's budget test.
    st = _make_state(leerie, tmp_path / "run")
    caps = {"max_parallel": 4, "max_total_workers": 0}

    async def unreached(**_kw):
        raise AssertionError("claude_p must not run once budget is exhausted")
    monkeypatch.setattr(leerie, "claude_p", unreached)
    monkeypatch.setattr(leerie, "_load_prompt", lambda *_a, **_k: "SYS")

    try:
        _run(leerie._probe_criteria_satisfied_on_head(
            _sub("test-003"), str(tmp_path / "wt"), st, caps, _MODELS, _EFFORTS))
        raised = False
    except leerie.WorkerBudgetExhausted:
        raised = True
    assert raised, "budget exhaustion must propagate"


# ---------------------------------------------------------------------------
# _settle_subtask wiring — source-coupling guards (mirror
# test_empty_handoff_keeps_committed_work.py::TestSettleWiring)
# ---------------------------------------------------------------------------

class TestSettleWiring:
    """The post-execution no-commits settle never asks the probe directly:
    a verification-only subtask is decided by EXECUTION, and any other
    claim goes through `_settle_nothing_to_change`. That helper asks the
    probe only after the sibling precondition and the execution. The
    behavioural half lives in tests/test_nothing_to_change_settle.py,
    tests/test_settle_subtask_branch_coverage.py and
    tests/test_settle_by_execution.py; these guards pin where each call
    sits."""

    @staticmethod
    def _no_commits_region(src: str) -> str:
        # Ends at the next check of a completed result, the scope check — a
        # call, not a comment: the comment this used to end on went with the
        # old dirty-worktree check (00d4946), which left four of these
        # guards failing on a missing end, not on the wiring; and the
        # clean-tree gate it then ended on now runs before the no-commits
        # branch (I1 before anything reads the tree, DESIGN §8 *A worker
        # leaves its tree clean*).
        start = src.find("if commit_err")
        assert start != -1, "the no-commits branch is missing"
        end = call_at(src, "check_diff_scope", start=start)
        return src[start:end]

    def test_no_commits_branch_never_asks_the_head_probe(self, leerie):
        region = self._no_commits_region(
            inspect.getsource(leerie._settle_subtask))
        assert not call_offsets(region, "_probe_criteria_satisfied_on_head")

    def test_no_commits_branch_routes_the_rest_through_the_evidence_settle(
            self, leerie):
        region = self._no_commits_region(
            inspect.getsource(leerie._settle_subtask))
        gate = call_at(region, "_verification_only", "subtask")
        settle = call_at(region, "_settle_nothing_to_change")
        block = call_at(region, "_block_unbacked_claim", start=settle)
        assert gate < settle < block
        assert if_testing(leerie._settle_subtask,
                          "_verification_only(subtask)")
        assert {type(c.stmt) for c in call_sites(
            leerie._settle_subtask, "_block_unbacked_claim")} == {ast.Return}

    def test_the_evidence_settle_checks_in_order(self, leerie):
        """Execution first, the probe next (never asked when execution
        fails), then provenance, which reads the files the probe says it
        read (DESIGN §8 *Whether the base had it is read from the base*)."""
        src = inspect.getsource(leerie._settle_nothing_to_change)
        order = [call_at(src, name) for name in (
            "_settle_by_execution", "_probe_criteria_satisfied_on_head",
            "_sibling_deliveries", "_settle_already_satisfied")]
        assert order == sorted(order)

    def test_no_commits_branch_executes_only_verification_only(self, leerie):
        region = self._no_commits_region(
            inspect.getsource(leerie._settle_subtask))
        gate = call_at(region, "_verification_only", "subtask")
        call = call_at(region, "_settle_by_execution")
        assert gate < call

    def test_the_head_probe_survives_only_before_the_implementer(self,
                                                                 leerie):
        """One call site remains: the pre-spawn probe, which precedes the
        first `_run_implementer` call."""
        src = inspect.getsource(leerie._settle_subtask)
        calls = call_offsets(src, "_probe_criteria_satisfied_on_head")
        assert len(calls) == 1
        assert calls[0] < call_at(src, "_run_implementer")

    def test_execution_settle_goes_through_the_shared_helper(self, leerie):
        region = self._no_commits_region(
            inspect.getsource(leerie._settle_subtask))
        assert call_offsets(region, "_settle_already_satisfied")
        assert '"reason": "settled_by_execution"' in region

    @staticmethod
    def _rescue_region(leerie):
        return inspect.getsource(leerie._settle_already_satisfied)

    def test_rescued_result_is_complete_with_drop_record(self, leerie):
        region = self._rescue_region(leerie)
        assert 'st.data.setdefault("dropped_subtasks", {})[sid] = drop' in region
        assert 'return {"subtask_id": sid, "status": "complete"' in region

    def test_rescue_writes_conformance_sentinel(self, leerie):
        """The settle early-returns before the normal conformance block, so
        it must write a `conformance[sid]` sentinel itself — otherwise
        `_get_progress` (which keys `in_conformer` on a missing conformance
        entry for a `complete` subtask) would count the subtask as
        perpetually in-conformer."""
        region = self._rescue_region(leerie)
        conf_idx = region.find('setdefault("conformance", {})[sid]')
        ret_idx = region.find('return {"subtask_id": sid, "status": "complete"')
        assert conf_idx != -1 and ret_idx != -1 and conf_idx < ret_idx


class TestRescueScopeProvenanceAgnostic:
    """DESIGN §8 *Scope*: the rescue judges WHETHER the criteria are met on
    HEAD, not WHO met them — so it fires identically whether a sibling
    committed the deliverable this run or it was already on the base tree.
    `_probe_criteria_satisfied_on_head` therefore returns a drop record on any
    `satisfied: True`, with no provenance check."""

    def test_helper_rescues_regardless_of_provenance(self, leerie, tmp_path,
                                                     monkeypatch):
        # The probe just reports satisfied=True; the helper does not (and
        # cannot) inspect whether a sibling vs the base tree satisfied it.
        st = _make_state(leerie, tmp_path / "run")
        _patch_probe(leerie, monkeypatch, {
            "satisfied": True,
            "evidence": "criteria already met on base tree (no sibling)",
            "checked": ["src/x.py"]})
        drop = _run(leerie._probe_criteria_satisfied_on_head(
            _sub("feat-009"), str(tmp_path / "wt"), st, _CAPS, _MODELS,
            _EFFORTS))
        assert drop is not None
        assert drop["reason"] == "already_satisfied_mid_run"
        # no provenance field / no sibling-only gate
        assert "evidence" in drop


class TestRescuedSubtaskIntegratesAsNoOp:
    """The rescued subtask returns `status: complete` and flows into
    `integrate_wave` → `integrate.sh` → `git merge --no-ff <branch>`. Its
    branch has ZERO commits ahead of the run branch (that is why it was
    rescued), so the merge must be a clean no-op (exit 0, no commit, no
    conflict) — otherwise a rescued subtask would break integration. This
    pins the git-level property `integrate.sh` relies on."""

    def test_no_ff_merge_of_zero_commit_branch_is_clean_noop(self, tmp_path):
        d = tmp_path
        run_git_repo_first(d, "init", "-q", "-b", "main")
        run_git_repo_first(d, "config", "user.email", "t@leerie.local")
        run_git_repo_first(d, "config", "user.name", "leerie test")
        (d / "base.py").write_text("base\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "base")
        # run branch and the rescued subtask branch at the SAME sha
        # (subtask committed nothing — its deliverable is already on run).
        run_git_repo_first(d, "branch", "run")
        run_git_repo_first(d, "branch", "leerie/subtasks/r/test-003")
        run_git_repo_first(d, "checkout", "-q", "run")
        head_before = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(d),
            capture_output=True, text=True).stdout.strip()
        # exactly integrate.sh's merge command
        r = subprocess.run(
            ["git", "merge", "--no-ff", "-m", "leerie: integrate test-003",
             "leerie/subtasks/r/test-003"],
            cwd=str(d), capture_output=True, text=True)
        assert r.returncode == 0, f"merge must be clean: {r.stderr}"
        head_after = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(d),
            capture_output=True, text=True).stdout.strip()
        # up-to-date: no new commit, no conflict
        assert head_before == head_after
        assert "up to date" in (r.stdout + r.stderr).lower()


class TestSettleAlreadySatisfiedDirectly:
    """`_settle_already_satisfied` itself — previously exercised only via
    `inspect.getsource` source-coupling pins in this file and in
    `test_pre_spawn_settle_is_integrable.py` / `test_provider_subset_pre_spawn_probe.py`,
    never actually invoked. Both real callers (the pre-spawn provider-subset
    probe and this file's mid-run no-commits rescue) reach it only through a
    stubbed `claude_p`/full-phase harness, so its own state-write contract —
    `dropped_subtasks`, `subtask_status`, the `blocked` pop, and the
    `conformance[sid]` sentinel with `reviewed: False` — had no direct
    coverage."""

    def test_writes_all_four_state_fields_and_returns_terminal_result(
            self, leerie, tmp_path):
        st = _make_state(leerie, tmp_path / "run")
        st.data["blocked"] = {"test-003": "no_commits"}
        drop = {"reason": "already_satisfied_mid_run",
                "evidence": "sibling committed the deliverable"}

        result = leerie._settle_already_satisfied("test-003", drop, st)

        assert st.data["dropped_subtasks"]["test-003"] == drop
        assert st.data["subtask_status"]["test-003"] == "complete"
        # The blocked entry for this sid is cleared...
        assert "test-003" not in st.data["blocked"]
        conf = st.data["conformance"]["test-003"]
        assert conf["result"] is None
        assert conf["reviewed"] is False
        assert any("satisfied rescue" in w for w in conf["warnings"])

        assert result["subtask_id"] == "test-003"
        assert result["status"] == "complete"
        assert "already satisfied" in result["summary"]
        assert result["criteria_results"] == []

    def test_deliberately_absent_from_unreviewed_subtasks(
            self, leerie, tmp_path):
        """`reviewed: False` is literally true (no conformer ran), but this
        subtask must not be counted among `unreviewed_subtasks` — that
        classifier is for a review that was attempted and died, and a
        zero-commit rescue never needed one."""
        st = _make_state(leerie, tmp_path / "run")
        leerie._settle_already_satisfied("test-004", {"reason": "x"}, st)

        assert "test-004" not in (st.data.get("unreviewed_subtasks") or [])

    def test_custom_summary_and_criteria_results_are_honored(
            self, leerie, tmp_path):
        st = _make_state(leerie, tmp_path / "run")
        criteria = [{"criterion": "x", "met": True, "evidence": "y"}]
        result = leerie._settle_already_satisfied(
            "test-005", {"reason": "provider_subset"}, st,
            summary="custom summary text", criteria_results=criteria)

        assert result["summary"] == "custom summary text"
        assert result["criteria_results"] == criteria

    def test_save_is_invoked_so_the_write_survives_a_crash(
            self, leerie, tmp_path):
        st = _make_state(leerie, tmp_path / "run")
        saved = {"n": 0}
        original_save = st.path.write_text
        st.save = lambda: saved.__setitem__("n", saved["n"] + 1)

        leerie._settle_already_satisfied("test-006", {"reason": "x"}, st)

        assert saved["n"] == 1
