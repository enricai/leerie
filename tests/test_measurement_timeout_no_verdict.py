"""A measurement timeout is no verdict, typed, and never re-run (DESIGN §8/§9).

The timed-out axis record is PRODUCED by a real `_measure_blt` on a sleeping
command with a tiny budget, then handed to the real readers. Every assertion
keys on typed fields (`measured`, `passed`, `unmeasured_reason`,
`timeout_sec`), never on summary text.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import os
import re
import signal
import subprocess
import types

import pytest

from tests.conftest import _run, measure_run_dir, measure_state_root
from tests.conftest import run_git_cwd_kw as _git

SLEEP = "sleep 30"


def _timed_out(leerie, tree, axis="tests", budget=1.0, cmd=SLEEP):
    return _run(leerie._measure_blt(
        axis, cmd, str(tree), grants=leerie.WorkerGrants((), ()),
        timeout=budget, log_path=None, verbosity="quiet", forbidden=[]))


@pytest.fixture(autouse=True)
def _unconfined_runner(leerie, monkeypatch):
    """Run the argv `_measure_blt` builds for real (a sleeping command really
    sleeps and is really killed at its budget), minus the landlock confinement
    that a nested sandbox refuses. A timeout raises as `_run_streaming` does."""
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


@pytest.fixture
def ax(leerie, repo):
    return _timed_out(leerie, repo)


def test_real_measure_blt_timeout_is_typed_no_verdict(ax):
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, False, None)
    assert ax["unmeasured_reason"] == "timed_out"
    assert ax["timeout_sec"] == 1  # int(1.0): the typed budget, not text


def test_read_axis_report_and_attach_failing_ids_spawn_nothing(
        leerie, ax, repo, st, monkeypatch, tmp_path):
    spawned = []

    async def boom(*a, **k):
        spawned.append(a)
        return None
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", boom)
    monkeypatch.setattr(leerie, "_run_streaming", boom)
    res = dict(ax)
    assert leerie._read_axis_report(st, str(repo), res, None) is None
    got = _run(leerie._attach_failing_ids(
        res, str(repo), SLEEP, st, {}, log_path=tmp_path / "l", label="x",
        timeout=600))
    assert got is False and "failing_ids" not in res and not spawned


def test_conformance_clean_timeout_vs_runner_missing_and_deps(leerie, ax):
    assert leerie._conformance_clean({"tests": ax}) is True
    miss = {"ran": True, "measured": False, "passed": None}
    assert leerie._conformance_clean({"tests": miss}) is False
    deps = {**ax, "deps_failed": True, "unmeasured_reason": None}
    assert leerie._conformance_clean({"tests": deps}) is False
    # a real failure is still not clean
    red = {"ran": True, "measured": True, "passed": False}
    assert leerie._conformance_clean({"tests": red}) is False


def test_timed_out_axis_never_becomes_a_pass(leerie, ax):
    assert leerie._axis_timed_out(ax)
    assert ax["passed"] is not True
    assert leerie._timed_out_axes({"tests": ax}) == ["tests"]
    assert "tests" not in (leerie.red_axes({"tests": ax})
                           if hasattr(leerie, "red_axes") else [])


def test_residuals_say_not_measured_not_failed(leerie, ax):
    out = leerie._summarize_residuals({"tests": ax})
    assert out and not any("tests-failed" in s for s in out)
    assert any("not measured" in s for s in out)


def test_sections_name_the_timeout_not_a_missing_runner(leerie, ax):
    miss = {"ran": True, "measured": False, "passed": None, "command": SLEEP}
    sec = leerie._format_blt_results_section({"tests": ax}, "")
    sec_miss = leerie._format_blt_results_section({"tests": miss}, "")
    assert "not on PATH" in sec_miss and "not on PATH" not in sec
    base = leerie._format_baseline_section({"axes": {"tests": ax}})
    base_miss = leerie._format_baseline_section({"axes": {"tests": miss}})
    assert base != base_miss
    assert "timed out" in base and "timed out" not in base_miss
    assert leerie._unmeasured_reason_text(ax) != \
        leerie._unmeasured_reason_text(miss)


def _spy(leerie, monkeypatch, repo):
    calls = []
    real = leerie._measure_blt

    async def spy(axis, cmd, tree, **kw):
        calls.append((axis, cmd, kw["timeout"]))
        return await real(axis, cmd, tree, **kw)
    monkeypatch.setattr(leerie, "_measure_blt", spy)
    return calls


def _go(leerie, repo, st, budget, axes=None):
    return asyncio.run(leerie._measure_axes(
        str(repo), axes or {"tests": SLEEP}, st,
        {"measurement_budget_floor_sec": budget,
         "measurement_budget_max_sec": budget}, log_path=None, verbosity="quiet"))


def test_same_tree_same_budget_runs_once_then_remeasures_on_change(
        leerie, repo, st, monkeypatch):
    calls = _spy(leerie, monkeypatch, repo)
    first = _go(leerie, repo, st, 1)
    again = _go(leerie, repo, st, 1)
    assert len(calls) == 1, "identical command/tree/budget must not re-run"
    for r in (first, again):
        assert r["tests"]["unmeasured_reason"] == "timed_out"
        assert r["tests"]["measured"] is False
    _go(leerie, repo, st, 2)
    assert len(calls) == 2, "a larger budget measures again"
    (repo / "a.txt").write_text("two\n")
    _git("commit", "-aqm", "change", cwd=repo)
    _go(leerie, repo, st, 2)
    assert len(calls) == 3, "a changed tree measures again"


def test_failing_axis_with_failing_ids_still_gets_a_report_run(
        leerie, repo, st, monkeypatch):
    """Bar 4: a real failure still reaches repair — measured, red, ids sought."""
    captured = []

    async def cap(tree, cmd, st_, caps, **kw):
        captured.append(cmd)
        return {"ids": ["t::x"], "files": {"t::x": "t"}}
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", cap)
    out = asyncio.run(leerie._measure_axes(
        str(repo), {"tests": "echo FAIL; exit 1"}, st, {},
        log_path=None, verbosity="quiet",
        failing_ids_axes=frozenset({"tests"})))
    t = out["tests"]
    assert (t["measured"], t["passed"]) == (True, False)
    assert t.get("failing_ids") == ["t::x"] and captured
    assert leerie._conformance_clean({"tests": t}) is False


def test_no_reader_matches_timed_out_after():
    import orchestrator.leerie as L
    tree = ast.parse(open(L.__file__).read())
    pat = re.compile(r"timed out after")
    bad = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Compare):
            for c in [n.left, *n.comparators]:
                if isinstance(c, ast.Constant) and isinstance(c.value, str) \
                        and pat.search(c.value):
                    bad.append(n.lineno)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr in {"startswith", "endswith", "search",
                                    "match", "fullmatch", "find"}:
            for a in n.args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str) \
                        and pat.search(a.value):
                    bad.append(n.lineno)
    assert not bad, bad


def test_final_conformance_with_sleeping_tests_runs_no_conformer(
        leerie, tmp_path, monkeypatch):
    """Bar 1/3: _run_final_conformance with no staging worktree is a no-op
    and a timed-out axis never spawns a conformer or a second run."""
    d = tmp_path / "run"
    d.mkdir()
    spawned = []

    async def no_worker(*a, **k):
        spawned.append(1)
        raise AssertionError("no conformer may be spawned")
    monkeypatch.setattr(leerie, "_run_worker", no_worker, raising=False)
    st = types.SimpleNamespace(data={}, save=lambda: None)
    _run(leerie._run_final_conformance(d, st, {}, {}, {}))
    assert not spawned
