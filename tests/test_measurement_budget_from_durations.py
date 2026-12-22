"""A measurement's budget is its own command's recorded time, never the
worker ceiling (DESIGN §9 *A measurement's budget is its own command's
recorded time*, #711).

On a TypeScript repository the scoped replacement of a forbidden suite (440
to 661 test files) timed out at 90 minutes, then took 80 and 88 minutes, every
run under the same 90-minute `worker_timeout_sec`; the next one timed out and
its tree had no test verdict for the rest of the run, because nothing read a
run's own duration back into the next run's budget.

These drive the real `_measure_axes`: the budget it hands `_measure_blt`, the
durations it records and the timeout record it serves. The command runs for
real where its duration matters to the assertion; elsewhere only the command
itself (`_measure_blt`, the process boundary) and the install are stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
import subprocess
import types

import pytest

from tests.conftest import measure_run_dir, measure_state_root
from tests.conftest import run_git_cwd_kw as _git

CMD = "run-the-suite"


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "wt"
    d.mkdir()
    _git("init", "-q", cwd=d)
    _git("config", "user.email", "t@example.com", cwd=d)
    _git("config", "user.name", "t", cwd=d)
    (d / "a.txt").write_text("one\n")
    _git("add", "-A", cwd=d)
    _git("commit", "-qm", "init", cwd=d)
    return d


def _commit(repo, text):
    (repo / "a.txt").write_text(text)
    _git("commit", "-aqm", text.strip(), cwd=repo)


@pytest.fixture
def st(tmp_path):
    return types.SimpleNamespace(
        data={"provision": {"recipe": []}}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path),
        state_root=measure_state_root(tmp_path))


@pytest.fixture(autouse=True)
def _clear_deps(leerie):
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def _measure(leerie, repo, st, caps, axes=None):
    return asyncio.run(leerie._measure_axes(
        str(repo), axes or {"tests": CMD}, st, caps, log_path=None,
        verbosity="quiet"))


def _stub_blt(leerie, monkeypatch, durations):
    """`_measure_blt` that took `durations[i]` seconds on its i-th call (a
    finished green run), or timed out when that is None; records the budget
    each call was given."""
    budgets: list[float] = []

    async def fake(axis, cmd, tree, *, timeout, **kw):
        budgets.append(timeout)
        sec = durations[len(budgets) - 1]
        if sec is None or sec > timeout:
            return {"ran": True, "measured": False, "passed": None,
                    "command": cmd, "unmeasured_reason": "timed_out",
                    "timeout_sec": int(timeout), "duration_sec": timeout,
                    "summary": f"timed out after {int(timeout)}s"}
        return {"ran": True, "measured": True, "passed": True,
                "command": cmd, "summary": "", "duration_sec": sec}
    monkeypatch.setattr(leerie, "_measure_blt", fake)
    return budgets


# --- the rule, on the issue's own numbers ----------------------------------

def test_the_issue_runs_get_budgets_their_own_durations_give(leerie):
    """440 files timed out at the 5400 s floor; 560 then finished in
    4791.35 s, 651 in 5275.29 s. Each next budget is derived from those
    records, scaled by file count, never the flat 5400."""
    floor, ceiling = 5400, 10800
    recs: list[dict] = []
    assert leerie._measurement_budget(recs, 440, floor, ceiling) == 5400
    recs.append({"sec": 5400, "files": 440, "timed_out": True})
    # Only a timeout, scaled to 560 files (6872 s) above the floor: nothing
    # says any budget can finish, so the one run left gets the ceiling.
    assert leerie._measurement_budget(recs, 560, floor, ceiling) == 10800
    recs.append({"sec": 4791.35, "files": 560, "timed_out": False})
    assert leerie._measurement_budget(recs, 651, floor, ceiling) == \
        math.ceil(1.5 * 4791.35 * 651 / 560) == 8355
    recs.append({"sec": 5275.29, "files": 651, "timed_out": False})
    # The run that timed out in the issue: 661 files, under 5400 s there.
    assert leerie._measurement_budget(recs, 661, floor, ceiling) == \
        math.ceil(1.5 * 4791.35 * 661 / 560) == 8484


def test_no_budget_exceeds_the_ceiling_and_unknown_counts_are_unscaled(
        leerie):
    recs = [{"sec": 9000, "files": None, "timed_out": False}]
    assert leerie._measurement_budget(recs, 50, 5400, 10800) == 10800
    # One side's count unknown: the record is taken as it is.
    recs = [{"sec": 4000, "files": 10, "timed_out": False}]
    assert leerie._measurement_budget(recs, None, 5400, 20000) == 6000
    assert leerie._measurement_budget(recs, 20, 5400, 20000) == 12000
    # What a timeout at the ceiling would need: headroom over the longer of
    # what it spent and the longest finished run.
    assert leerie._measurement_need(recs, 20, 10800) == 16200


# --- the real path -----------------------------------------------------------

def test_a_finished_run_sets_the_next_trees_budget(leerie, repo, st,
                                                   monkeypatch):
    """A run that took 5275 s of a 5400 s budget gives the next tree 1.5x
    its time, not the worker ceiling (on main: 5400 again)."""
    budgets = _stub_blt(leerie, monkeypatch, [5275.29, 100.0])
    caps = dict(leerie.DEFAULT_CAPS)
    first = _measure(leerie, repo, st, caps)
    assert first["tests"]["passed"] is True
    _commit(repo, "two\n")
    _measure(leerie, repo, st, caps)
    assert budgets == [5400.0, float(math.ceil(1.5 * 5275.29))]
    assert budgets[1] == 7913.0
    assert first["tests"]["duration_sec"] == 5275.29
    (fam,) = st.data["blt_durations"].values()
    assert fam == [{"sec": 5275.29, "files": None, "timed_out": False},
                   {"sec": 100.0, "files": None, "timed_out": False}]


def test_a_scoped_replacement_scales_by_its_file_count(leerie, repo, st,
                                                       monkeypatch):
    """The replacement of a forbidden suite changes its command with its
    files; its durations are recorded under the suite command and scaled
    by the file count the next run covers."""
    sizes = iter([560, 651])

    async def replacement(tree, st_, cmd, hit, forbidden, *, log_prefix):
        n = next(sizes)
        files = [f"tests/t{i}.test.ts" for i in range(n)]
        return {"command": f"scoped {n}",
                "scoped_replacement": {"files": files}}
    monkeypatch.setattr(leerie, "_scoped_test_replacement", replacement)
    st.data["process_constraints"] = {"entries": [
        {"command": CMD, "scope": "whole_suite", "test_roots": ["tests"]}]}
    budgets = _stub_blt(leerie, monkeypatch, [4791.35, 10.0])
    caps = dict(leerie.DEFAULT_CAPS)
    _measure(leerie, repo, st, caps)
    _commit(repo, "two\n")
    second = _measure(leerie, repo, st, caps)
    assert second["tests"]["command"] == "scoped 651"
    assert budgets == [5400.0, float(math.ceil(1.5 * 4791.35 * 651 / 560))]
    (fam,) = st.data["blt_durations"].values()
    assert [r["files"] for r in fam] == [560, 651]


@pytest.fixture
def _unconfined_runner(leerie, monkeypatch):
    """Run the argv `_measure_blt` builds for real (a sleeping command really
    sleeps and is really killed at its budget), minus the landlock
    confinement that a nested sandbox refuses."""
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


@pytest.mark.covers("cap:measurement_budget_max_sec")
@pytest.mark.covers("cap:measurement_budget_floor_sec")
@pytest.mark.usefixtures("_unconfined_runner")
def test_a_timeout_is_followed_by_one_run_that_can_finish(leerie, repo, st,
                                                          monkeypatch):
    """A real command that needs 2 s times out under its 1 s floor; the
    same tree is measured once more under the ceiling and gets its verdict
    (on main the second call was served from the timeout record, "not
    re-running", because the budget never changed). After a timeout at
    the ceiling, the same tree is served and the record names the time it
    would need."""
    calls: list[float] = []
    real = leerie._measure_blt

    async def spy(axis, cmd, tree, **kw):
        calls.append(kw["timeout"])
        return await real(axis, cmd, tree, **kw)
    monkeypatch.setattr(leerie, "_measure_blt", spy)
    caps = {"worker_timeout_sec": 1, "measurement_budget_floor_sec": 1,
            "measurement_budget_max_sec": 5}
    axes = {"tests": "sleep 2"}
    first = _measure(leerie, repo, st, caps, axes)["tests"]
    assert (first["unmeasured_reason"], first["timeout_sec"]) == ("timed_out",
                                                                  1)
    second = _measure(leerie, repo, st, caps, axes)["tests"]
    assert calls == [1.0, 5.0]
    assert (second["measured"], second["passed"]) == (True, True)
    assert 2.0 <= second["duration_sec"] < 5.0
    (fam,) = st.data["blt_durations"].values()
    assert [r["timed_out"] for r in fam] == [True, False]

    # A command that needs more than the ceiling: one run at it, then served.
    slow = {"tests": "sleep 8"}
    caps = {**caps, "measurement_budget_max_sec": 3}
    t1 = _measure(leerie, repo, st, caps, slow)["tests"]
    t2 = _measure(leerie, repo, st, caps, slow)["tests"]
    t3 = _measure(leerie, repo, st, caps, slow)["tests"]
    assert calls[2:] == [1.0, 3.0]
    assert t1["timeout_sec"] == 1 and "needs_sec" not in t1
    assert t2["timeout_sec"] == 3 and t2["needs_sec"] == math.ceil(1.5 * 3)
    assert t3["unmeasured_reason"] == "timed_out"
    assert t3["needs_sec"] == t2["needs_sec"]
    # The reader every surface names an unmeasured axis with says it.
    assert leerie._unmeasured_reason_text(t3) == (
        "timed out within the 3s budget; it would need at least 5s")
    assert leerie._unmeasured_reason_text(t1) == (
        "timed out within the 1s budget")


def test_the_failing_id_report_run_gets_the_axis_budget(leerie, repo, st,
                                                        monkeypatch):
    """The report run that takes a red axis's failing IDs repeats the same
    command on the same tree, so it gets the budget the command's records
    give (on main: the worker ceiling, 5400)."""
    budgets: list[float] = []

    async def fake(axis, cmd, tree, *, timeout, **kw):
        budgets.append(timeout)
        return {"ran": True, "measured": True, "passed": False,
                "command": cmd, "summary": "1 failed",
                "duration_sec": 5275.29}
    monkeypatch.setattr(leerie, "_measure_blt", fake)
    report_budgets: list[float] = []

    async def capture(tree, cmd, st_, caps, *, timeout, **kw):
        report_budgets.append(timeout)
        return {"ids": ["t::x"], "files": {"t::x": "t"}, "cases": {}}
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    caps = dict(leerie.DEFAULT_CAPS)
    for text in ("two\n", "three\n"):
        out = asyncio.run(leerie._measure_axes(
            str(repo), {"tests": CMD}, st, caps, log_path=None,
            verbosity="quiet", failing_ids_axes=frozenset({"tests"})))
        assert out["tests"]["failing_ids"] == ["t::x"]
        _commit(repo, text)
    assert report_budgets == [5400.0, 7913.0]
    assert report_budgets == budgets
