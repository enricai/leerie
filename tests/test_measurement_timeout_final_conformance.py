"""A measurement timeout is no verdict: it never reaches a conformer and is
never re-run (DESIGN §8/§9). Drives the real `_run_final_conformance` and
`_run_conformance_phase` with a tests command that really sleeps past its
budget; only the conformer spawn (`claude_p`) is stubbed, and counted.

Assertions key on typed fields and counters, never on summary text.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess

import pytest

from tests.test_run_final_conformance import (  # noqa: F401  (fixtures)
    _clean_result, _restore_claude_p, _restore_measure_axes, env)

SLEEP = "sleep 30"
FAIL = "echo FAIL; exit 1"


@pytest.fixture(autouse=True)
def _unconfined_runner(leerie, monkeypatch):
    """Run the measured command for real (it really sleeps and is killed at
    its budget) minus the landlock confinement a nested sandbox refuses."""
    async def run(argv, *, cwd, timeout, **kw):
        proc = await asyncio.create_subprocess_exec(
            *[a for a in argv if a is not None][-3:], cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            raise subprocess.TimeoutExpired(argv, timeout)
        return proc.returncode, out.decode(errors="replace")
    monkeypatch.setattr(leerie, "_run_streaming", run)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


@pytest.fixture
def counters(leerie, env, monkeypatch):
    """Declare the tests command, count real runs and conformer spawns."""
    def declare(cmd, scoped=False, build=""):
        cfg = env["repo"] / ".leerie"
        cfg.mkdir(exist_ok=True)
        (cfg / "config.toml").write_text(
            f'build = "{build}"\nlint = ""\ntest = "{cmd}"\n'
            + (f'test_scoped = "{cmd}"\n' if scoped else ""))
    runs, spawns, prompts = [], [], []
    real = leerie._measure_blt

    async def spy(axis, cmd, tree, **kw):
        runs.append((axis, cmd, kw["timeout"]))
        return await real(axis, cmd, tree, **kw)
    monkeypatch.setattr(leerie, "_measure_blt", spy)

    async def stub(**kw):
        spawns.append(kw.get("sid"))
        prompts.append(kw.get("user_prompt") or "")
        return _clean_result()
    leerie.claude_p = stub
    env["caps"]["worker_timeout_sec"] = 1
    env["caps"]["measurement_budget_floor_sec"] = 1
    env["caps"]["measurement_budget_max_sec"] = 1
    return types_ns(declare, runs, spawns, prompts)


def types_ns(declare, runs, spawns, prompts):
    import types
    return types.SimpleNamespace(declare=declare, runs=runs, spawns=spawns,
                                 prompts=prompts)


def _control_spawns(env, counters):
    """Conformer spawns of the same pass on a tree whose tests axis passes:
    the final pass reviews the whole tree once whatever the axes say, so
    that single review is what a green tree costs."""
    counters.declare("true")
    _final(env)
    n = len(counters.spawns)
    counters.spawns.clear()
    counters.runs.clear()
    env["st"].data["conformance"].pop("_final", None)
    return n


def _final(env):
    return asyncio.run(env["leerie"]._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))


def test_timed_out_tests_axis_spawns_no_conformer_and_runs_once(
        env, counters):
    assert _control_spawns(env, counters) > 0, "green control reviews (r0)"
    counters.declare(SLEEP)
    _final(env)
    assert len(counters.spawns) == 0, "a timeout alone started a round"
    assert [r[0] for r in counters.runs].count("tests") == 1, counters.runs


def test_recorded_loop_shape_starts_no_round_naming_axis_unmeasured(
        env, counters):
    """Red axis -> conformer -> re-measure -> same timeout, replayed with a
    round budget that would permit the loop."""
    env["caps"]["conformance_rounds"] = 5
    assert _control_spawns(env, counters) > 0
    counters.declare(SLEEP)
    _final(env)
    assert len(counters.spawns) == 0
    assert [r[0] for r in counters.runs].count("tests") == 1
    rec = env["st"].data["conformance"]["_final"]
    assert rec["unmeasured_axes"] == ["tests"]


def test_timed_out_required_axis_never_becomes_a_pass_strict_blocks(
        env, counters):
    counters.declare(SLEEP)
    env["caps"]["strict_conformer"] = True
    with pytest.raises(SystemExit):
        _final(env)
    rec = env["st"].data["conformance"]["_final"]
    ax = rec["result"]["tests"]
    assert rec["blocked"] is True
    assert rec["unmeasured_axes"] == ["tests"]
    assert (ax["measured"], ax["unmeasured_reason"]) == (False, "timed_out")
    assert ax["passed"] is not True


def test_really_failing_command_still_reaches_the_conformer(env, counters):
    _control_spawns(env, counters)
    counters.declare(FAIL)
    _final(env)
    assert len(counters.spawns) > 0, "a real failure must be repaired"
    rec = env["st"].data["conformance"]["_final"]
    assert "unmeasured_axes" not in rec


def test_phase_timed_out_axis_adds_no_conformer_round_and_runs_once(
        env, counters):
    c = env["leerie"]
    sub = {"id": "s-1", "title": "t", "intent": "i",
           "success_criteria_seed": "x", "files_likely_touched": ["src.py"]}
    # The subtask's own worktree, on its own branch in the run's repository,
    # where a subtask's conformance runs: a round it rolls back resets that
    # branch (DESIGN §6 *A reset that does not land is pending*).
    tree = c._subtask_worktree_path(env["run_dir"], "s-1")
    subprocess.run(["git", "-C", str(c._run_repo(env["st"])), "worktree",
                    "add", "-q", "-b",
                    c._compute_subtask_branch(env["st"].run_id, "s-1"),
                    str(tree), env["run_branch"]], check=True)

    def phase():
        asyncio.run(c._run_conformance_phase(
            "s-1", env["run_dir"], str(tree), sub, env["caps"],
            env["st"], env["models"], env["efforts"]))
    counters.declare("true", scoped=True)
    phase()
    assert len(counters.spawns) > 0, "green control reviews (r0)"
    counters.spawns.clear()
    counters.runs.clear()
    counters.declare(SLEEP, scoped=True)
    phase()
    assert len(counters.spawns) == 0, "a timeout alone started a round"
    assert [r[0] for r in counters.runs].count("tests") == 1, counters.runs


def test_red_build_with_timed_out_tests_starts_round_without_attribution(
        env, counters):
    """Measured red still earns a round; the timed-out axis rides along as
    UNMEASURED, never as 'attribute failures yourself'."""
    counters.declare(SLEEP, build=FAIL)
    _final(env)
    assert len(counters.spawns) > 0, "a measured red build needs a round"
    block = [ln for p in counters.prompts for ln in p.splitlines()
             if ln.startswith("- tests:")]
    assert block, counters.prompts
    assert all("attribute failures yourself" not in ln for ln in block)
    assert all("UNMEASURED" in ln for ln in block)


def test_round_needed_predicate_and_formatter_for_timed_out_axis(leerie):
    timed = {"ran": True, "measured": False, "passed": None,
             "unmeasured_reason": "timed_out", "command": "t",
             "timeout_sec": 5}
    green = {"ran": True, "measured": True, "passed": True, "command": "b"}
    red = {"ran": True, "measured": True, "passed": False, "command": "b"}
    assert not leerie._conformance_round_needed(
        {"build": green, "lint": green, "tests": timed})
    assert leerie._conformance_round_needed(
        {"build": red, "lint": green, "tests": timed})
    assert leerie._conformance_round_needed(
        {"build": green, "lint": green, "tests": green})
    out = leerie._format_blt_results_section({"tests": timed}, "whole tree")
    assert "UNMEASURED" in out
    assert "attribute failures yourself" not in out
