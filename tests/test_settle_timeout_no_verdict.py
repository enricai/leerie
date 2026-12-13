"""A verify command that hits its time budget is no verdict (DESIGN §8 *A
verify command that hits its time budget is no verdict*; §9 *A timeout is
no verdict*, *A measurement's budget is its own command's recorded time*).

The defect (#1156): a settle's verify command that timed out was "not
passed", so it was a `fail`; B* reran it under what was left of the confirm
budget — shorter than the run that had already timed out — and that rerun's
timeout "confirmed" the red. The subtask was blocked, re-driven, and the
same command ran again on the same commit under the same budget.

These drive the REAL `_settle_by_execution` / `_settle_nothing_to_change`
over a real git worktree (the harness of tests/test_settle_by_execution.py);
only the process boundary (`_run_contained`), the host-pressure gate and the
satisfied-probe worker are stubbed.
"""
from __future__ import annotations

import pytest

from tests.conftest import _run
from tests.test_oom_naming import env  # noqa: F401  (pytest fixture)
from tests.test_settle_by_execution import (_caps, _sub,  # noqa: F401
                                            harness)

FLOOR, CEILING = 120, 300


def _caps_t(h, **over):
    return _caps(h, worker_timeout_sec=999, confirm_budget_sec=60,
                 measurement_budget_floor_sec=FLOOR,
                 measurement_budget_max_sec=CEILING, **over)


def _process(leerie, monkeypatch, outcomes):
    """Stub the process boundary: each call pops the next outcome
    ("timeout", or an int exit code) and records the budget it was given."""
    budgets: list[float] = []

    async def _contained(argv, **kw):
        budgets.append(kw["timeout"])
        o = outcomes.pop(0)
        if o == "timeout":
            return {"rc": None, "tail": "", "timed_out": True,
                    "contained": True, "oom_kill": 0, "pids_denied": 0,
                    "peak": None}
        return {"rc": o, "tail": f"exit {o}", "timed_out": False,
                "contained": True, "oom_kill": 0, "pids_denied": 0,
                "peak": None}
    monkeypatch.setattr(leerie, "_run_contained", _contained)
    return budgets


def _settle(h, sub, caps):
    return _run(h["leerie"]._settle_by_execution(
        sub, str(h["worktree"]), h["st"], caps, sid=h["sid"]))


SUITE = ["pnpm", "exec", "vitest", "run", "--coverage"]


def test_a_timed_out_run_is_unmeasured_never_a_confirmed_fail(
        harness, monkeypatch):
    budgets = _process(harness["leerie"], monkeypatch, ["timeout"] * 5)
    res = _settle(harness, _sub(SUITE), _caps_t(harness))
    assert res["verdict"] == "unmeasured"
    cmd = res["commands"][0]
    assert cmd["unmeasured"] == {"reason": "timed_out", "budget_sec": FLOOR}
    assert cmd["passed"] is False and cmd["attempts"] == 1
    # One run, at the measurement floor — never worker_timeout_sec — and no
    # B* rerun (nothing measured, nothing to confirm).
    assert budgets == [FLOOR]
    assert harness["gates"] == []
    assert f"timed out under its {FLOOR}s budget" in res["why"]
    # Never kept as the command's red on the commit.
    leerie = harness["leerie"]
    kept = leerie._ci_recorded_results(harness["st"], res["sha"])
    assert not any(isinstance(v, dict) and v.get("confirmed_red")
                   for v in kept.values())


def test_the_same_commit_is_never_rerun_under_a_budget_it_timed_out_under(
        harness, monkeypatch):
    leerie = harness["leerie"]
    budgets = _process(leerie, monkeypatch, ["timeout"] * 5)
    caps = _caps_t(harness)
    verdicts = [_settle(harness, _sub(SUITE), caps)["verdict"]
                for _ in range(2)]
    # The stub times out at once, so its recorded time gives the same floor
    # budget: the second settle on the commit is served, not run.
    assert verdicts == ["unmeasured"] * 2
    assert budgets == [FLOOR]
    # A real timeout records about its budget, which says the floor cannot
    # finish: the next settle runs once at the ceiling, then never again.
    env_ = leerie._ci_argv_env(harness["st"], SUITE, {})
    key = leerie._duration_family("verify", leerie.shlex.join(SUITE), env_)
    harness["st"].data["blt_durations"][key] = [
        {"sec": float(FLOOR), "files": None, "timed_out": True}]
    verdicts = [_settle(harness, _sub(SUITE), caps)["verdict"]
                for _ in range(2)]
    assert verdicts == ["unmeasured"] * 2
    assert budgets == [FLOOR, CEILING]


def test_the_budget_is_the_commands_own_recorded_time(harness, monkeypatch):
    leerie = harness["leerie"]
    env_ = leerie._ci_argv_env(harness["st"], SUITE, {})
    key = leerie._duration_family("verify", leerie.shlex.join(SUITE), env_)
    harness["st"].data.setdefault("blt_durations", {})[key] = [
        {"sec": 160.0, "files": None, "timed_out": False}]
    budgets = _process(leerie, monkeypatch, [0])
    res = _settle(harness, _sub(SUITE), _caps_t(harness))
    assert res["verdict"] == "pass"
    assert budgets == [240]  # 1.5 x 160, over the 120 s floor
    recs = harness["st"].data["blt_durations"][key]
    assert len(recs) == 2 and recs[-1]["timed_out"] is False


def test_a_rerun_that_times_out_confirms_nothing(harness, monkeypatch):
    budgets = _process(harness["leerie"], monkeypatch,
                       [1, "timeout", "timeout"])
    res = _settle(harness, _sub(SUITE), _caps_t(harness))
    # The first run measured a red: still a fail, but the reruns gave no
    # verdict, so it is not kept as the commit's confirmed red.
    assert res["verdict"] == "fail"
    assert res["commands"][0]["rc"] == 1
    assert "unmeasured" not in res["commands"][0]
    assert len(budgets) == 3 and all(b <= FLOOR for b in budgets)
    leerie = harness["leerie"]
    kept = leerie._ci_recorded_results(harness["st"], res["sha"])
    assert not any(isinstance(v, dict) and v.get("confirmed_red")
                   for v in kept.values())


def test_a_no_op_whose_verify_timed_out_rests_on_the_probe(
        harness, monkeypatch):
    leerie = harness["leerie"]
    _process(leerie, monkeypatch, ["timeout"] * 5)
    probed: list = []

    async def _probe(subtask, worktree, st, caps, models, efforts, **kw):
        probed.append(kw.get("executed"))
        kw["verdict"].update({"satisfied": True})
        return {"evidence": "coverage met on HEAD", "checked": ["x"]}
    monkeypatch.setattr(leerie, "_probe_criteria_satisfied_on_head", _probe)
    sub = {**_sub(SUITE, vo=False), "id": harness["sid"],
           "success_criteria_seed": "the modules are covered"}
    settled, why = _run(leerie._settle_nothing_to_change(
        harness["sid"], sub, str(harness["worktree"]), harness["st"],
        _caps_t(harness), {}, {}, res={}))
    assert why == "" and settled is not None
    assert settled["status"] == "complete"
    # The probe was asked, and told no execution passed.
    assert len(probed) == 1 and probed[0]["verdict"] == "unmeasured"
    drop = harness["st"].data["dropped_subtasks"][harness["sid"]]
    assert "executed" not in drop
    assert "timed out" in drop["verify_unmeasured"]
