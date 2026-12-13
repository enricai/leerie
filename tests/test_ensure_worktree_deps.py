"""`_ensure_worktree_deps` — apply the provision recipe to a worktree once.

Extracted from `_capture_conformance_baseline` (DESIGN §6½): deps live only in
worktrees, so a tree nothing has installed into cannot run the suite at all.

The memo is module-level (`_DEPS_INSTALLED`) rather than run state, because it
records a per-process filesystem fact. That makes it leak across tests exactly
the way `_active_admissions` does, and conftest's `leerie` fixture is
session-scoped — so this file resets it around every test. Without that, the
once-per-worktree assertions below are order-dependent and would also poison
unrelated files that drive the baseline.
"""
from __future__ import annotations

import asyncio
import subprocess
import types

import pytest

from tests.conftest import measure_run_dir, measure_state_root


@pytest.fixture(autouse=True)
def _clear_deps_memo(leerie):
    leerie._DEPS_INSTALLED.clear()
    leerie._DEPS_FAILED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()
    leerie._DEPS_FAILED.clear()


@pytest.fixture
def st(tmp_path):
    return types.SimpleNamespace(
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True),
        data={"provision": {"recipe": [
            {"kind": "install", "command": ["pnpm", "install"]},
        ]}},
        save=lambda: None,
    )


@pytest.fixture
def streaming(leerie, monkeypatch):
    calls = []

    def install(exc=None):
        async def _fake(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if exc is not None:
                raise exc
            return (0, "ok")
        monkeypatch.setattr(leerie, "_run_streaming", _fake)
        return calls
    return install


def _go(leerie, tree, st, caps=None):
    return asyncio.run(leerie._ensure_worktree_deps(
        str(tree), st, caps or {}, log_path=None, verbosity="quiet"))


# --------------------------------------------------------------------------
# Once per worktree
# --------------------------------------------------------------------------

def test_installs_on_first_call(leerie, st, streaming, tmp_path):
    calls = streaming()
    _go(leerie, tmp_path, st)
    assert [c[0] for c in calls] == [["pnpm", "install"]]
    # Confined to the tree it installs into, with its temp the tree's own
    # private temp directory (DESIGN §6 *Leerie's runs of the repository's
    # commands are confined too*, *A confined command's scratch is short
    # and private*).
    g = calls[0][1]["grants"]
    assert str(tmp_path.resolve()) in g.rw
    own = leerie._measure_dir(st, tmp_path)
    assert str(own) in g.rw
    assert dict(g.env)["TMPDIR"] == str(leerie._private_tmp(own))
    assert dict(g.env)["TMPDIR"] in g.rw


def test_second_call_on_the_same_tree_installs_nothing(leerie, st, streaming,
                                                       tmp_path):
    """THE LOAD-BEARING ASSERTION. Measured on the motivating run, 263
    installs ran across 161 worker logs — ~2.8 per worktree. A memo that
    returns without re-running is the entire point, and only a call-count
    assertion catches an implementation that re-installs anyway."""
    calls = streaming()
    _go(leerie, tmp_path, st)
    _go(leerie, tmp_path, st)
    assert len(calls) == 1


def test_a_different_tree_does_install(leerie, st, streaming, tmp_path):
    """ANTI-VACUITY PARTNER: without this, the test above passes against an
    implementation that never installs at all."""
    calls = streaming()
    _go(leerie, tmp_path / "a", st)
    _go(leerie, tmp_path / "b", st)
    assert len(calls) == 2


def test_memo_is_keyed_on_the_resolved_path(leerie, st, streaming, tmp_path):
    """`/x` and `/x/./` are the same worktree. Keying on the raw string
    would install twice for the same tree."""
    calls = streaming()
    _go(leerie, tmp_path, st)
    _go(leerie, str(tmp_path) + "/.", st)
    assert len(calls) == 1


# --------------------------------------------------------------------------
# Which recipe entries run
# --------------------------------------------------------------------------

def test_only_install_and_build_kinds_run(leerie, streaming, tmp_path):
    calls = streaming()
    st = types.SimpleNamespace(data={"provision": {"recipe": [
        {"kind": "install", "command": ["pnpm", "install"]},
        {"kind": "build", "command": ["pnpm", "build"]},
        {"kind": "verify", "command": ["pnpm", "test"]},
        {"kind": "install"},                       # no command
    ]}}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True))
    _go(leerie, tmp_path, st)
    assert [c[0] for c in calls] == [["pnpm", "install"], ["pnpm", "build"]]


def test_empty_or_absent_recipe_is_a_no_op(leerie, streaming, tmp_path):
    calls = streaming()
    _go(leerie, tmp_path, types.SimpleNamespace(data={}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True)))
    assert calls == []


def test_working_dir_is_resolved_under_the_tree(leerie, streaming, tmp_path):
    calls = streaming()
    st = types.SimpleNamespace(data={"provision": {"recipe": [
        {"kind": "install", "command": ["pnpm", "i"], "working_dir": "web"},
    ]}}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True))
    _go(leerie, tmp_path, st)
    assert calls[0][1]["cwd"] == str(tmp_path / "web")


def test_entry_env_layers_over_the_process_env(leerie, streaming, tmp_path):
    """`_run_streaming(env=None)` means 'inherit everything', so an explicit
    dict must still carry PATH — replacing rather than layering would strip
    it and every command would fail to resolve."""
    calls = streaming()
    st = types.SimpleNamespace(data={"provision": {"recipe": [
        {"kind": "install", "command": ["pnpm", "i"],
         "env": {"UV_THREADPOOL_SIZE": "4"}},
    ]}}, save=lambda: None,
        run_dir=measure_run_dir(tmp_path, beside=True),
        state_root=measure_state_root(tmp_path, beside=True))
    _go(leerie, tmp_path, st)
    env = calls[0][1]["env"]
    assert env["UV_THREADPOOL_SIZE"] == "4"
    assert "PATH" in env, "entry env must layer over os.environ, not replace it"


# --------------------------------------------------------------------------
# Non-fatal
# --------------------------------------------------------------------------

@pytest.mark.parametrize("exc", [
    subprocess.TimeoutExpired(cmd="pnpm install", timeout=1),
    OSError("disk full"),
])
def test_a_failing_install_never_raises(leerie, st, streaming, tmp_path, exc):
    """A failed install is deliberately left to surface as whatever the
    subsequent BLT command reports — that is the more useful signal, and it
    is already classified (`_runner_missing` demotes a missing runner to
    'could not measure' rather than RED)."""
    streaming(exc)
    _go(leerie, tmp_path, st)   # must not raise


# --------------------------------------------------------------------------
# Wiring: _measure_axes owns the install, lazily
# --------------------------------------------------------------------------

def _repo(tmp_path, name="wt"):
    import subprocess
    d = tmp_path / name
    d.mkdir()
    for a in (["init", "-q"], ["config", "user.email", "t@e.com"],
              ["config", "user.name", "t"]):
        subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
    (d / "a.txt").write_text("x\n")
    subprocess.run(["git", "add", "-A"], cwd=d, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "i"], cwd=d, check=True,
                   capture_output=True)
    return d


def _measure(leerie, tree, st, axes):
    return asyncio.run(leerie._measure_axes(
        str(tree), axes, st, {}, log_path=None, verbosity="quiet"))


def test_measure_installs_before_the_first_real_measurement(
        leerie, st, streaming, tmp_path):
    calls = streaming()
    d = _repo(tmp_path)
    _measure(leerie, d, st, {"tests": "pytest"})
    assert [c[0] for c in calls][0] == ["pnpm", "install"], (
        "deps must be present before the axis command runs")


def test_measure_does_not_install_when_every_axis_is_absent(
        leerie, st, streaming, tmp_path):
    """The docs-only case, and the reason the install is lazy rather than
    eager at worktree creation: `_run_implementer` declines to pre-install
    precisely because a config-only or docs-only subtask correctly skips it.
    Measured, 44 of 91 subtasks in the motivating run touched zero source
    files."""
    calls = streaming()
    d = _repo(tmp_path)
    _measure(leerie, d, st, {"tests": "", "build": "", "lint": ""})
    assert calls == []


def test_measure_does_not_install_when_every_axis_is_a_memo_hit(
        leerie, st, streaming, tmp_path):
    """Serving a recorded verdict needs no dependencies."""
    calls = streaming()
    d = _repo(tmp_path)
    _measure(leerie, d, st, {"tests": "pytest"})
    n = len(calls)
    _measure(leerie, d, st, {"tests": "pytest"})
    assert len(calls) == n, "a memo hit must not install"


def test_measure_installs_once_across_repeated_rounds(
        leerie, st, streaming, tmp_path):
    """Pre- and post-round measurements of a changing tree still install
    only once for that worktree."""
    import subprocess
    calls = streaming()
    d = _repo(tmp_path)
    _measure(leerie, d, st, {"tests": "pytest"})
    (d / "a.txt").write_text("changed\n")
    subprocess.run(["git", "commit", "-aqm", "c"], cwd=d, check=True,
                   capture_output=True)
    _measure(leerie, d, st, {"tests": "pytest"})
    installs = [c for c in calls if c[0] == ["pnpm", "install"]]
    assert len(installs) == 1


@pytest.mark.covers("cap:deps_install_retries")
def test_a_failing_install_is_retried_a_bounded_number_of_times(
        leerie, st, streaming, tmp_path):
    """A broken install is retried once per later measurement, but only
    `deps_install_retries` times (review round 10 M2): one outage must not
    unmeasure the tree for the whole run, and a permanently broken install
    must not multiply the cost this function exists to remove."""
    calls = streaming(OSError("boom"))
    got = [_go(leerie, tmp_path, st) for _ in range(6)]
    assert got == [False] * 6
    assert len(calls) == 1 + leerie.DEFAULT_CAPS["deps_install_retries"]
    calls.clear()
    assert _go(leerie, tmp_path, st, {"deps_install_retries": 0}) is False
    assert calls == []
