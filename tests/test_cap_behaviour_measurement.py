"""The measurement, B* confirm and install caps, each driven at and past its
boundary through the code that reads it (DESIGN §9).

Every cap is overridden to a value that is not its default, so a path that
ignored the cap would give different numbers. No test waits in real time: the
gate and the confirm take a fake clock, and the measured commands are stubbed
at the process boundary. tests/test_ensure_worktree_deps.py also runs
`deps_install_retries` at its default.
"""
from __future__ import annotations

import asyncio
import math
import types

import pytest

from tests.conftest import measure_run_dir, measure_state_root
from tests.conftest import run_git_cwd_kw as _git


class _Clock:
    """A fake monotonic clock: `sleep` advances it, as do reruns."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds


def _caps(leerie, **over):
    return {**leerie.DEFAULT_CAPS, **over}


# --- the host-pressure gate --------------------------------------------------

def _gate(leerie, readings, **caps):
    clock = _Clock()
    it = iter(readings)
    return asyncio.run(leerie._confirm_gate(
        _caps(leerie, **caps), read_psi=lambda: next(it),
        sleep=clock.sleep, clock=clock))


@pytest.mark.covers("cap:confirm_psi_cpu_max")
def test_pressure_at_the_limit_waits_and_just_below_it_does_not(leerie):
    below = _gate(leerie, [24.9], confirm_psi_cpu_max=25)
    assert (below["waited_sec"], below["timed_out"]) == (0.0, False)
    at = _gate(leerie, [25.0, 24.9], confirm_psi_cpu_max=25)
    assert at["waited_sec"] == float(leerie._CONFIRM_GATE_POLL_SEC)
    assert (at["psi"], at["timed_out"]) == (24.9, False)


@pytest.mark.covers("cap:confirm_gate_wait_sec")
def test_the_gate_gives_up_at_its_wait_ceiling(leerie):
    poll = leerie._CONFIRM_GATE_POLL_SEC
    ceiling = 3 * poll
    # Pressure drops on the reading taken at the ceiling: still in time.
    g = _gate(leerie, [99.0] * 3 + [0.0], confirm_gate_wait_sec=ceiling)
    assert (g["waited_sec"], g["timed_out"]) == (float(ceiling), False)
    # One reading later: gave up at the ceiling, never slept beyond it.
    g = _gate(leerie, [99.0] * 4 + [0.0], confirm_gate_wait_sec=ceiling)
    assert (g["waited_sec"], g["timed_out"], g["psi"]) == (
        float(ceiling), True, 99.0)


# --- the confirm -------------------------------------------------------------

def _confirm(leerie, *, psi, cost=0.0, **caps):
    """A confirm of one deterministic regression whose reruns each take
    `cost` fake seconds; returns the verdict and the sides run, in order."""
    clock = _Clock()
    calls: list[str] = []

    async def run_base(timeout):
        calls.append("base")
        clock.t += cost
        return set()

    async def run_final(timeout):
        calls.append("final")
        clock.t += cost
        return {"x"}
    verdict = asyncio.run(leerie._confirm_new_failures(
        ["x"], run_base, run_final, _caps(leerie, **caps), label="t",
        observed="unseen", read_psi=lambda: psi, sleep=clock.sleep,
        clock=clock))
    return verdict, calls


@pytest.mark.covers("cap:confirm_pairs")
@pytest.mark.parametrize("pairs", [1, 4])
def test_a_quiet_host_runs_exactly_confirm_pairs(leerie, pairs):
    v, calls = _confirm(leerie, psi=0.0, confirm_pairs=pairs,
                        confirm_pairs_escalated=9)
    assert (v["pairs_required"], v["pairs_run"]) == (pairs, pairs)
    assert calls == ["base", "final"] * pairs
    assert v["new"] == ["x"]


@pytest.mark.covers("cap:confirm_pairs_escalated")
@pytest.mark.parametrize("pairs", [2, 7])
def test_a_gate_that_times_out_runs_the_escalated_pairs(leerie, pairs):
    v, calls = _confirm(leerie, psi=99.0, confirm_pairs=1,
                        confirm_pairs_escalated=pairs)
    assert v["gate"]["timed_out"] is True
    assert (v["pairs_required"], v["pairs_run"]) == (pairs, pairs)
    assert calls == ["base", "final"] * pairs


@pytest.mark.covers("cap:confirm_budget_sec")
def test_the_confirm_stops_where_its_budget_is_spent(leerie):
    """Three pairs of 10 s reruns need 60 s: all run inside exactly that, and
    with 50 s the sixth rerun never starts."""
    v, calls = _confirm(leerie, psi=0.0, cost=10.0, confirm_budget_sec=60)
    assert (v["pairs_run"], v["budget_exhausted"]) == (3, False)
    assert len(calls) == 6 and v["new"] == ["x"]

    v, calls = _confirm(leerie, psi=0.0, cost=10.0, confirm_budget_sec=50)
    assert (v["pairs_run"], v["budget_exhausted"]) == (2, True)
    assert len(calls) == 5
    assert v["new"] == [] and v["budget_short_unsettled"] == ["x"]


# --- discovery repeats -------------------------------------------------------

def _discover(leerie, tmp_path, monkeypatch, reps):
    """`_intermittent_discovery` over one coupled test file whose every run
    fails one case; returns the result and the repeat runs made."""
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "t.test.ts").write_text("")
    repeats: list[str] = []

    async def capture(tree, cmd, st, caps, *, label, files=None, **kw):
        if "-repeat" in label:
            repeats.append(label)
        leerie._record_rerun_cost(st, len(files), 2.0, 1.0)
        return {"ids": ["t.test.ts :: x"],
                "files": {"t.test.ts :: x": "t.test.ts"}, "messages": {},
                "durations": {"t.test.ts": 1.0}, "wall_sec": 2.0}

    async def head(_s):
        return "h"

    async def changed(_s, _b):
        return ["src/a.ts"]
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_changed_files", changed)
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: "x")
    monkeypatch.setattr(leerie, "resolve_test_file_globs", lambda _r: [])
    monkeypatch.setattr(leerie, "_coupled_test_files",
                        lambda *a, **k: {"t.test.ts": ["src/a.ts"]})
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"test_file_durations": {"t.test.ts": 1.0}}
    st.repo_root = tmp_path
    result = asyncio.run(leerie._intermittent_discovery(
        st, _caps(leerie, confirm_intermittent_repeats=reps), str(staging),
        "x", "base", suspects={"t.test.ts :: seen": "t.test.ts"},
        log_path=tmp_path / "t.log", label="t", clock=_Clock()))
    return result, repeats


@pytest.mark.covers("cap:confirm_intermittent_repeats")
@pytest.mark.parametrize("reps", [1, 3])
def test_discovery_reruns_the_coupled_file_that_many_times(
        leerie, tmp_path, monkeypatch, reps):
    d, repeats = _discover(leerie, tmp_path, monkeypatch, reps)
    assert (d["repeats_required"], d["repeats_run"]) == (reps, reps)
    assert len(repeats) == reps
    assert d["fail_counts"] == {"t.test.ts :: x": reps}


@pytest.mark.covers("cap:confirm_intermittent_repeats")
def test_zero_repeats_turns_discovery_off(leerie, tmp_path, monkeypatch):
    d, repeats = _discover(leerie, tmp_path, monkeypatch, 0)
    assert d["skipped"] == "disabled"
    assert (d["repeats_run"], repeats) == (0, [])


# --- the measurement budget --------------------------------------------------

def _budgets_given(leerie, tmp_path, monkeypatch, durations, **caps):
    """The timeout `_measure_axes` hands each run of one command on
    successive trees, the i-th run finishing in `durations[i]` seconds."""
    repo = tmp_path / "wt"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    st = types.SimpleNamespace(
        data={"provision": {"recipe": []}}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path),
        state_root=measure_state_root(tmp_path))
    budgets: list[float] = []

    async def measure(axis, cmd, tree, *, timeout, **kw):
        budgets.append(timeout)
        return {"ran": True, "measured": True, "passed": True,
                "command": cmd, "summary": "",
                "duration_sec": durations[len(budgets) - 1]}
    monkeypatch.setattr(leerie, "_measure_blt", measure)
    monkeypatch.setattr(leerie, "_DEPS_INSTALLED", set())
    for i in range(len(durations)):
        (repo / "a.txt").write_text(f"{i}\n")
        _git("add", "-A", cwd=repo)
        _git("commit", "-qm", str(i), cwd=repo)
        asyncio.run(leerie._measure_axes(
            str(repo), {"tests": "run-the-suite"}, st, _caps(leerie, **caps),
            log_path=None, verbosity="quiet"))
    return budgets


@pytest.mark.covers("cap:measurement_budget_floor_sec")
def test_a_quick_run_never_lowers_the_budget_below_the_floor(
        leerie, tmp_path, monkeypatch):
    # 1.5 x 10 s is under the floor; 1.5 x 90 s is over it.
    budgets = _budgets_given(
        leerie, tmp_path, monkeypatch, [10.0, 90.0, 1.0],
        measurement_budget_floor_sec=100, measurement_budget_max_sec=1000)
    assert budgets == [100.0, 100.0, float(math.ceil(1.5 * 90))]


@pytest.mark.covers("cap:measurement_budget_max_sec")
def test_a_slow_run_never_raises_the_budget_past_the_ceiling(
        leerie, tmp_path, monkeypatch):
    # 1.5 x 130 s is under the ceiling; 1.5 x 190 s is over it.
    budgets = _budgets_given(
        leerie, tmp_path, monkeypatch, [130.0, 190.0, 1.0],
        measurement_budget_floor_sec=100, measurement_budget_max_sec=200)
    assert budgets == [100.0, 195.0, 200.0]


# --- install attempts --------------------------------------------------------

@pytest.mark.covers("cap:deps_install_retries")
@pytest.mark.parametrize("retries", [0, 1, 4])
def test_a_broken_install_is_attempted_once_plus_its_retries(
        leerie, tmp_path, monkeypatch, retries):
    attempts: list[list[str]] = []

    async def broken(cmd, **kw):
        attempts.append(cmd)
        raise OSError("boom")
    monkeypatch.setattr(leerie, "_run_streaming", broken)
    st = types.SimpleNamespace(
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True),
        data={"provision": {"recipe": [
            {"kind": "install", "command": ["pnpm", "install"]}]}},
        save=lambda: None)
    got = [asyncio.run(leerie._ensure_worktree_deps(
        str(tmp_path), st, _caps(leerie, deps_install_retries=retries),
        log_path=None, verbosity="quiet")) for _ in range(retries + 4)]
    assert got == [False] * (retries + 4)
    assert len(attempts) == 1 + retries


# --- the coverage ratchet ----------------------------------------------------

@pytest.mark.covers("cap:ci_coverage_epsilon_pct")
@pytest.mark.parametrize("final,green", [
    (91.25, True),     # a drop of exactly epsilon is rounding
    (91.2499, False),  # any more is a regression
])
def test_the_coverage_ratchet_fires_only_past_epsilon(leerie, final, green):
    key = "src/**/*.ts|branches"
    rec = {"id": "cov", "selected": True, "ratchet": "coverage", "cwd": ".",
           "coverage": {"thresholds": [
               {"glob": "src/**/*.ts", "metric": "branches", "min": 95}]},
           "base": {"coverage": {key: 91.5}}}
    st = types.SimpleNamespace(data={"ci_parity": {
        "checks": [rec],
        "measured": {"head": {"results": {
            "cov": {"rc": 0, "coverage": {key: final}}}}}}})
    note = {"kind": "ci_check", "id": "cov", "why": "coverage_ratchet",
            "key": "n"}
    got = leerie._redrive_checks_read(
        st, _caps(leerie, ci_coverage_epsilon_pct=0.25), [note], "head",
        ["src/lib/a.ts"])
    assert got == {"n": {"green": green, "diagnostics": []}}
