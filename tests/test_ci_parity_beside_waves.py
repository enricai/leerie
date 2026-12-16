"""The base's merge checks run beside the waves (DESIGN §9 *The base's merge
checks run beside the waves*, issue #830).

A measurement runs no earlier than its inputs are ready and blocks nothing
that does not read it: discovery is decided on the untouched staging before
the first wave; the base is the run's recorded cut; selecting and running the
checks is a task beside the waves, in a tree at that cut; every
reader awaits it before it reads; any other way out of the waves cancels it.

Driven through the real `phase_execute`, `_capture_ci_parity_baseline`,
`_run_ci_parity_baseline`, `_finish_if_every_fix_absent_on_base` and
`_run_phases`. Stubbed: the subtask settle and integration (workers), the
browser suite's run at the base (a process), and, on the real-git path, only
`tests/test_ci_parity.py`'s stubs (the `ci_checks` worker, the broker, the
host-pressure gate) with the check's process held behind an event.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import PY, _check, _commit, _git, env  # noqa: E402,F401
from test_phase_execute_wave_flow import _mock_st, _patch_common  # noqa: E402
from tests.conftest import _run  # noqa: E402
from tests.model_time import HANG_SEC

BASE = "b" * 40
SUITE = {"check_id": "e2e", "argv": ["npx", "playwright", "test"],
         "runner": "playwright", "template": "npx playwright test {test_files}",
         "env": [], "prerequisites": [], "requires": ["browser"],
         "source": {"file": ".github/workflows/e2e.yml"}}


def _discovered() -> dict:
    """What `_discover_ci_checks` recorded before the base-health baseline:
    the record every wave reads a command's environment from."""
    return {"discovery": {"config_files": [".github/workflows/ci.yml"],
                          "checks": [], "excluded": []},
            "axis_env": {"build": {"APP_MODE": "ci"}}}


def _stub_base_phase(leerie, monkeypatch, suite_runs):
    """Phase 4's other steps as no-ops, and the browser suite's run at the
    base as `suite_runs` (a coroutine function taking the `ci` record)."""
    monkeypatch.setattr(leerie, "_warn_scoped_degraded_once",
                        lambda *a, **k: None)

    async def _noop(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_discover_ci_checks", _noop)
    monkeypatch.setattr(leerie, "_capture_conformance_baseline", _noop)

    async def _head(*a, **k):
        return BASE
    monkeypatch.setattr(leerie, "_branch_head_sha", _head)

    async def _suite(st, caps, ci, base_sha, **_k):
        await suite_runs(ci, base_sha)
    monkeypatch.setattr(leerie, "_establish_browser_suite", _suite)


def _phase_state(leerie, tmp_path, waves):
    st = _mock_st(waves, skip_base_baseline=False, ci_parity=_discovered())
    # The run's recorded cut, the baseline's base (`_diff_base`).
    st.repo_set("base_sha", BASE)
    st.run_dir = tmp_path / "run"
    # The plan's subtasks, as a run records them: the no-work check reads
    # each fix subtask's repository from them.
    st.data["plan_snapshot"] = {"subtasks": {
        sid: {"id": sid} for wave in waves for sid in wave}}
    leerie._staging_path(tmp_path).mkdir(parents=True)
    return st


# ---- the first wave does not wait for the base's checks ---------------------

def test_first_wave_starts_while_the_base_checks_run(leerie, tmp_path,
                                                     monkeypatch):
    """The issue's shape: the base's browser suite is still running when
    wave 1's first subtask is settled, and every step after the waves reads
    its finished record. Fails on a phase 4 that awaits the baseline before
    the waves: the settle then sees `baseline_done`."""
    st = _phase_state(leerie, tmp_path, [["feat-001"], ["feat-002"]])
    caps = dict(leerie.DEFAULT_CAPS, max_parallel=2)
    _patch_common(leerie, monkeypatch)
    seen: list[dict] = []
    gate: dict = {}

    async def suite_runs(ci, base_sha):
        # Bounded, so a phase 4 that awaits it first ends instead of hanging.
        try:
            await asyncio.wait_for(gate["release"].wait(), 5)
        except asyncio.TimeoutError:
            pass
        ci["browser_suite"] = {**SUITE, "viable": True,
                               "base": {"rc": 1, "passed": 150, "failed": 2,
                                        "skipped": 0, "load_error": 0}}

    _stub_base_phase(leerie, monkeypatch, suite_runs)

    async def settle(sid, *a, **k):
        ci = st.data["ci_parity"]
        seen.append({"sid": sid, "baseline_done": ci.get("baseline_done"),
                     "axis_env": ci.get("axis_env"),
                     "discovery": "discovery" in ci})
        if sid == "feat-001":
            gate["release"].set()
        return {"status": "complete", "intent": "x", "criteria_results": []}
    monkeypatch.setattr(leerie, "_settle_subtask", settle)

    async def integrate(*a, **k):
        return list(st.data["waves"][st.data["completed_waves"]])
    monkeypatch.setattr(leerie, "integrate_wave", integrate)

    async def drive():
        gate["release"] = asyncio.Event()
        return await leerie.phase_execute(tmp_path, st, caps, {}, {})

    assert _run(drive()) is False
    # Wave 1 ran on discovery's whole record, the baseline still running.
    assert seen[0] == {"sid": "feat-001", "baseline_done": None,
                       "axis_env": {"build": {"APP_MODE": "ci"}},
                       "discovery": True}
    # After the waves, every reader reads the finished baseline.
    ci = st.data["ci_parity"]
    assert ci["baseline_done"] is True
    assert ci["base_sha"] == BASE
    assert ci["axis_env"] == {"build": {"APP_MODE": "ci"}}
    assert ci["browser_suite"]["viable"] is True
    assert ci["browser_suite"]["base"]["passed"] == 150
    assert leerie._browser_suite(st)["check_id"] == "e2e"
    assert leerie._ci_parity_baseline_keys(st) == []


# ---- a reader inside the waves waits for it ---------------------------------

def test_the_no_work_check_waits_for_the_base_checks(leerie, tmp_path,
                                                     monkeypatch):
    """`_finish_if_every_fix_absent_on_base` runs before each wave; its
    falsifier reads the browser channel. Called while the base's suite is
    still running, it waits and reads the finished channel."""
    st = _phase_state(leerie, tmp_path, [["fix-001"]])

    async def suite_runs(ci, base_sha):
        await asyncio.sleep(0.3)
        ci["browser_suite"] = {**SUITE, "viable": True, "base": {"rc": 0}}

    _stub_base_phase(leerie, monkeypatch, suite_runs)
    monkeypatch.setattr(leerie, "_symptom_absent_fix_ids",
                        lambda st_: ({"fix-001"}, {"fix-001"}))
    read: list = []

    async def falsify(st_, caps, models, efforts, base_sha, subtasks, claims,
                      cache, **k):
        read.append(leerie._browser_suite(st_))
        claims.clear()  # a probe shows it unmet: the run proceeds
    monkeypatch.setattr(leerie, "_falsify_satisfied_drops", falsify)

    async def drive():
        task = await leerie._capture_ci_parity_baseline(
            tmp_path, st, {}, {}, {})
        assert task is not None and not task.done()
        done = await leerie._finish_if_every_fix_absent_on_base(
            st, {}, {}, {})
        return done, task.done()

    assert _run(drive()) == (False, True)
    assert read[0] is not None and read[0]["check_id"] == "e2e"
    assert st.data["ci_parity"]["baseline_done"] is True


def test_a_cancelled_reader_does_not_cancel_the_base_checks(leerie, tmp_path,
                                                            monkeypatch):
    """A reader cancelled while it waits (a sibling's failure cancels it)
    leaves the baseline running to its record."""
    st = _phase_state(leerie, tmp_path, [["feat-001"]])

    async def suite_runs(ci, base_sha):
        await asyncio.sleep(0.3)
        ci["browser_suite"] = {**SUITE, "viable": True, "base": {"rc": 0}}

    _stub_base_phase(leerie, monkeypatch, suite_runs)

    async def drive():
        task = await leerie._capture_ci_parity_baseline(
            tmp_path, st, {}, {}, {})
        reader = asyncio.ensure_future(leerie._await_ci_parity_baseline(st))
        await asyncio.sleep(0.05)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        await leerie._await_ci_parity_baseline(st)
        return task.cancelled()

    assert _run(drive()) is False
    assert st.data["ci_parity"]["baseline_done"] is True
    assert st.data["ci_parity"]["browser_suite"]["viable"] is True


def test_an_error_in_the_base_checks_is_advisory_at_the_reader(
        leerie, tmp_path, monkeypatch, capsys):
    """As phase 4 treated it: logged, the run proceeds without CI parity,
    and nothing is recorded as done, so a resume runs it again."""
    st = _phase_state(leerie, tmp_path, [["feat-001"]])

    async def suite_runs(ci, base_sha):
        raise RuntimeError("leerie bug")

    _stub_base_phase(leerie, monkeypatch, suite_runs)

    async def drive():
        await leerie._capture_ci_parity_baseline(tmp_path, st, {}, {}, {})
        await leerie._await_ci_parity_baseline(st)

    _run(drive())
    out = capsys.readouterr()
    assert "CI parity baseline errored (RuntimeError: leerie bug)" in (
        out.err + out.out)
    assert st.data["ci_parity"] == _discovered()


def test_an_error_no_reader_awaited_is_logged_when_the_waves_are_left(
        leerie, tmp_path, monkeypatch, capsys):
    """The waves left before any reader awaited a baseline that already
    ended in an error (a no-work end): its error is logged as a reader
    would log it, never left unretrieved, and nothing is recorded as
    done."""
    st = _phase_state(leerie, tmp_path, [["feat-001"]])

    async def suite_runs(ci, base_sha):
        raise RuntimeError("leerie bug")

    _stub_base_phase(leerie, monkeypatch, suite_runs)

    async def drive():
        task = await leerie._capture_ci_parity_baseline(
            tmp_path, st, {}, {}, {})
        await asyncio.wait([task])
        await leerie._cancel_ci_parity_baseline(st)

    _run(drive())
    out = capsys.readouterr()
    assert "CI parity baseline errored (RuntimeError: leerie bug)" in (
        out.err + out.out)
    assert "never retrieved" not in out.err + out.out
    assert st.data["ci_parity"] == _discovered()
    assert leerie._ci_parity_baseline_keys(st) == []


# ---- what reads the base is decided before the waves move staging -----------

def test_the_base_commit_is_read_before_staging_moves(env, monkeypatch):
    """Real git, real check: while the base's checks are held, a wave
    commits to staging a change that breaks the build. The baseline still
    measures the base — its commit, and the build green there — because the
    base commit was read before it returned, and the check runs in a tree
    detached at it."""
    leerie, st = env["leerie"], env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    base = _git(env["staging"], "rev-parse", "HEAD").strip()
    st.repo_set("base_sha", base)  # the cut, as `phase_execute` records it
    real_run = leerie._ci_run
    gate: dict = {}

    async def held_run(*a, **k):
        await asyncio.wait_for(gate["release"].wait(), HANG_SEC)
        return await real_run(*a, **k)
    monkeypatch.setattr(leerie, "_ci_run", held_run)

    async def drive():
        gate["release"] = asyncio.Event()
        task = await leerie._capture_ci_parity_baseline(
            env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
            {"ci_checks": "medium"})
        assert task is not None and not task.done()
        _commit(env, {"BROKEN": "x\n"})  # a wave's integration
        gate["release"].set()
        await leerie._await_ci_parity_baseline(st)

    _run(drive())
    moved = _git(env["staging"], "rev-parse", "HEAD").strip()
    assert moved != base
    ci = st.data["ci_parity"]
    assert ci["base_sha"] == base
    rec = {c["id"]: c for c in ci["checks"]}["build"]
    assert (rec["gate"], rec["base"]["rc"]) == ("plain", 0)


@pytest.mark.xfail(
    strict=True, raises=AssertionError,
    reason="#1307: the finished baseline replaces what the waves measured")
def test_what_a_wave_measured_beside_the_base_checks_is_kept(env,
                                                             monkeypatch):
    """Real git, real check: while the base's checks are held, a wave's run
    of the build on its own commit is kept in that tree's one record. It is
    still there once the baseline has finished, so the final pass reads it
    (DESIGN §8 *An axis whose command is a gate's command is that check, in
    the same record*)."""
    leerie, st = env["leerie"], env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    st.repo_set("base_sha", _git(env["staging"], "rev-parse", "HEAD").strip())
    real_run = leerie._ci_run
    gate: dict = {}

    async def held_run(*a, **k):
        await asyncio.wait_for(gate["release"].wait(), HANG_SEC)
        return await real_run(*a, **k)
    monkeypatch.setattr(leerie, "_ci_run", held_run)

    async def drive():
        gate["release"] = asyncio.Event()
        await leerie._capture_ci_parity_baseline(
            env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
            {"ci_checks": "medium"})
        _commit(env, {"a-wave.txt": "x\n"})
        tree = _git(env["staging"], "rev-parse", "HEAD^{tree}").strip()
        leerie._ci_remember(st, tree, {"build": {"rc": 0, "passed": True}},
                            "a wave")
        before = leerie._ci_recorded_results(st, tree)
        gate["release"].set()
        await leerie._await_ci_parity_baseline(st)
        return before, leerie._ci_recorded_results(st, tree)

    before, after = _run(drive())
    # `raise`, not `assert`: only the defect itself is the expected failure.
    if before != {"build": {"rc": 0, "passed": True, "by": "a wave"}}:
        raise RuntimeError(f"the wave's result was not recorded: {before}")
    if not st.data["ci_parity"].get("baseline_done"):
        raise RuntimeError("the baseline did not finish")
    assert after == before


def test_cancelling_gives_the_base_tree_back_and_saves_nothing(env,
                                                               monkeypatch):
    """Real git: a baseline cancelled mid-check (the waves left by a stop)
    gives its tree back to the run's measurement pool — kept, not removed,
    since #1107 (DESIGN §8 *Leerie's measurement trees are keyed by what
    they hold, not by who asks*: the next take's move undoes what a cut-short
    check left) — and it is not recorded as done, so a resume runs it again
    (no check finished, so none is kept)."""
    leerie, st = env["leerie"], env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    st.repo_set("base_sha", _git(env["staging"], "rev-parse", "HEAD").strip())
    gate: dict = {}

    trees: list = []

    async def held_run(*a, **k):
        trees.append(k["tree"])
        gate["started"].set()
        # Bounded, so a baseline run to its end before it returns fails
        # instead of hanging.
        await asyncio.wait_for(asyncio.Event().wait(), HANG_SEC)
    monkeypatch.setattr(leerie, "_ci_run", held_run)

    async def drive():
        gate["started"] = asyncio.Event()
        task = await leerie._capture_ci_parity_baseline(
            env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
            {"ci_checks": "medium"})
        await gate["started"].wait()
        assert trees[0] == leerie._helper_worktree_path(st, "measure-1")
        assert trees[0].is_dir()
        [held] = leerie._measure_pool(st, False)
        assert held["path"] == trees[0] and held["lessees"] == 1
        await leerie._cancel_ci_parity_baseline(st)
        return task.cancelled()

    assert _run(drive()) is True
    # Given back (no lessee left), the tree kept for the next measurement.
    [e] = leerie._measure_pool(st, False)
    assert e["path"] == trees[0] and e["lessees"] == 0
    assert trees[0].is_dir()
    assert "baseline_done" not in st.data["ci_parity"]
    assert "checks" not in st.data["ci_parity"].get("baseline_progress", {})
    assert leerie._ci_parity_baseline_keys(st) == []


# ---- any other way out of the waves cancels it ------------------------------

def test_leaving_the_waves_by_a_stop_cancels_the_base_checks(
        leerie, monkeypatch, tmp_path):
    """`_run_phases` calls `phase_execute` in a `try` whose `finally`
    cancels a baseline still running: a `die` inside a wave leaves no
    baseline running on, and its teardown has run."""
    from tests.test_forbidden_commands import _pc
    from tests.test_resume_planning_reentry import (
        _args, _caps, _plan, _stub_common, EFFORTS, MODELS)
    root = tmp_path / ".leerie-state"
    run_id = "ci-beside-aaa111"
    run_dir = root / "runs" / run_id
    (run_dir / "subtasks").mkdir(parents=True)
    sub = {"id": "feat-001", "depends_on": [], "requires": [],
           "provides": [], "runs_commands": []}
    plans = [_plan("feature", sub)]
    _stub_common(leerie, monkeypatch, {})
    st = leerie.State(root, run_id)
    st.data = {"task": "t", "worker_count": 3, "categories": ["feature"],
               "plans_after_classify": [], **_pc("pnpm run test"),
               **{k: plans for k in (
                   "plans_after_plan", "plans_after_reconcile",
                   "plans_after_overlap_judge", "plans_after_adherence_gate",
                   "plans_after_coverage_gate", "plans_after_filters")}}
    st.save()
    ended: list[str] = []

    async def checks_at_base():
        try:
            await asyncio.Event().wait()
        finally:
            ended.append("teardown")

    async def execute(leerie_dir, st_, *a, **k):
        leerie._CI_PARITY_BASELINE_TASKS[
            (str(st_.run_dir), leerie._repo_alias())] = (
            asyncio.ensure_future(checks_at_base()))
        await asyncio.sleep(0)
        leerie.die("wave 1: a stop")
    monkeypatch.setattr(leerie, "phase_execute", execute)

    async def drive():
        try:
            await leerie._run_phases(
                _args(), _caps(leerie), run_dir, st, "codebase", "normal",
                MODELS, EFFORTS)
        except SystemExit:
            ended.append("left _run_phases")

    asyncio.run(drive())
    # Torn down before `_run_phases` was left, not by the loop's shutdown.
    assert ended == ["teardown", "left _run_phases"]
    assert leerie._ci_parity_baseline_keys(st) == []
