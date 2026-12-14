"""Phase 1½'s failure paths (DESIGN §6½; #1200 item 5): every way
provisioning cannot go on stops the run with the cause named, records
nothing as done, and runs nothing after the failure — and a `settle_by:
install` gap clears only when every install entry exits 0.

The real functions run; only the process spawns and the worker are stubbed.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from tests.test_corepack_shim_dir import GRANTS, _state, _version
from tests.test_setup_hook_discovery import _make_state, _repo


class _Spawns:
    """`_run_streaming`: `outcome(cmd)` gives `(rc, tail)` or raises."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.cmds: list[list[str]] = []

    async def __call__(self, cmd, **kw):
        self.cmds.append(list(cmd))
        return self.outcome(list(cmd))


def _timeout(cmd):
    raise subprocess.TimeoutExpired(cmd, 1, output="partial output")


def _spawning(leerie, monkeypatch, outcome) -> _Spawns:
    spawns = _Spawns(outcome)
    monkeypatch.setattr(leerie, "_run_streaming", spawns)
    monkeypatch.setattr(leerie, "_measurement_grants", lambda *a: GRANTS)
    return spawns


# ------------------------------------------------------ mise install, enable

@pytest.mark.parametrize("install,message", [
    (_timeout, "mise install timed out"),
    (lambda cmd: (3, "E: no such version"), "mise install failed (exit 3)"),
])
def test_a_failed_toolchain_install_stops_the_run(
        leerie, tmp_path, monkeypatch, capsys, install, message):
    data = tmp_path / "data"
    _version(data, "22.19.0")             # shimless: an enable would run
    monkeypatch.setenv("MISE_DATA_DIR", str(data))
    monkeypatch.delenv("LEERIE_HOST_DIR", raising=False)
    spawns = _spawning(leerie, monkeypatch, lambda cmd: (
        install(cmd) if cmd[:2] == ["mise", "install"] else (0, "")))
    st = _state(leerie, tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(SystemExit):
        asyncio.run(leerie._run_mise_install(repo, tmp_path / "logs", st))
    err = capsys.readouterr().err
    assert message in err
    assert ("E: no such version" in err) == ("exit 3" in message)
    # Nothing after the install ran, and nothing was recorded.
    assert spawns.cmds == [["mise", "install"]]
    assert "mise_versions" not in (st.data.get("provision") or {})


@pytest.mark.parametrize("enable,message", [
    (_timeout, "corepack enable 22.19.0 timed out"),
    (lambda cmd: (2, "EACCES"), "corepack enable 22.19.0 failed (exit 2)"),
])
def test_a_failed_corepack_enable_stops_the_run(
        leerie, tmp_path, monkeypatch, capsys, enable, message):
    data = tmp_path / "data"
    first = _version(data, "22.19.0")
    _version(data, "24.1.0")              # after the failing one: never run
    spawns = _spawning(leerie, monkeypatch, enable)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._enable_corepack_shims(
            GRANTS, {"MISE_DATA_DIR": str(data)}, str(tmp_path),
            tmp_path / "p.log", "quiet"))
    assert message in capsys.readouterr().err
    assert spawns.cmds == [[str(first / "node"), str(first / "corepack"),
                            "enable", "--install-directory", str(first)]]


def test_no_node_installs_enables_nothing(leerie, tmp_path, monkeypatch):
    spawns = _spawning(leerie, monkeypatch, lambda cmd: (0, ""))
    asyncio.run(leerie._enable_corepack_shims(
        GRANTS, {"MISE_DATA_DIR": str(tmp_path / "never-made")},
        str(tmp_path), tmp_path / "p.log", "quiet"))
    assert spawns.cmds == []


# ----------------------------------------------------------- the setup hook

def _hook(tmp_path) -> Path:
    hook = _repo(tmp_path) / ".leerie-setup.sh"
    hook.write_text("#!/usr/bin/env bash\ntrue\n")
    return hook


def test_a_hook_that_runs_out_of_time_publishes_nothing(
        leerie, tmp_path, monkeypatch, capsys):
    _hook(tmp_path)
    st = _make_state(leerie, tmp_path)
    run_dir = leerie._run_dir_of(st)

    def hook_writes_then_times_out(cmd):
        (run_dir / leerie.RUN_LAYER_NEW_NAME / "upper").mkdir(parents=True)
        _timeout(cmd)
    spawns = _spawning(leerie, monkeypatch, hook_writes_then_times_out)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._run_setup_hook(_repo(tmp_path),
                                           st.run_dir / "logs", st))
    assert "did not complete within 10 minutes" in capsys.readouterr().err
    assert len(spawns.cmds) == 1
    assert not (st.data.get("provision") or {}).get("sh_hook_ran")
    assert not (run_dir / leerie.RUN_LAYER_NAME).exists()


@pytest.mark.parametrize("left", ["RUN_LAYER_NEW_NAME", "RUN_LAYER_NAME"])
def test_a_stale_layer_that_cannot_be_removed_stops_the_run(
        leerie, tmp_path, monkeypatch, capsys, left):
    _hook(tmp_path)
    st = _make_state(leerie, tmp_path)
    stale = leerie._run_dir_of(st) / getattr(leerie, left)
    stale.mkdir()
    tried: list[Path] = []

    def cannot(p):
        tried.append(Path(p))
        return False
    monkeypatch.setattr(leerie, "_rmtree_owned", cannot)
    spawns = _spawning(leerie, monkeypatch, lambda cmd: (0, ""))
    with pytest.raises(SystemExit):
        asyncio.run(leerie._run_setup_hook(_repo(tmp_path),
                                           st.run_dir / "logs", st))
    assert f"could not remove {stale}" in capsys.readouterr().err
    assert tried == [stale]
    assert spawns.cmds == []                  # the hook never ran
    assert not (st.data.get("provision") or {}).get("sh_hook_ran")


# ------------------------------------------------------ the recipe's base

def _ordered(leerie, monkeypatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []

    def die(msg, *a, **k):
        seen.append(("die", msg))
        raise SystemExit(1)
    monkeypatch.setattr(leerie, "log", lambda msg, *a, **k: seen.append(
        ("log", msg)))
    monkeypatch.setattr(leerie, "die", die)
    return seen


def _detect(leerie, tmp_path):
    st = _state(leerie, tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    caps = dict(leerie.DEFAULT_CAPS)
    return asyncio.run(leerie._detect_base_recipe(repo, st, caps, {}, {}))


def test_a_provision_worker_with_no_result_stops_the_run(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "_detect_recipe_from_lockfiles",
                        lambda root: [])

    async def no_result(**kw):
        return None, ["round 2: the recipe names no program on PATH"]
    monkeypatch.setattr(leerie, "_run_checked_loop", no_result)
    seen = _ordered(leerie, monkeypatch)
    with pytest.raises(SystemExit):
        _detect(leerie, tmp_path)
    # The rounds' warnings are logged before the run stops: they hold the
    # cause.
    assert seen[-2:] == [
        ("log", "  provision: round 2: the recipe names no program on PATH"),
        ("die", "provision worker crashed and produced no result")]


def test_an_invalid_recipe_stops_the_run(leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "_detect_recipe_from_lockfiles",
                        lambda root: [{"kind": "install", "command": "npm ci",
                                       "working_dir": "."}])

    async def no_worker(**kw):
        raise AssertionError("the table gave the base: no worker")
    monkeypatch.setattr(leerie, "_run_checked_loop", no_worker)
    seen = _ordered(leerie, monkeypatch)
    with pytest.raises(SystemExit):
        _detect(leerie, tmp_path)
    assert seen[-1][0] == "die"
    assert seen[-1][1].startswith("provision recipe failed validation: ")


# ------------------------------------------------------------ phase 1½

def test_phase_provision_without_a_planning_worktree_stops_first(
        leerie, tmp_path, monkeypatch, capsys):
    st = _state(leerie, tmp_path)
    ran: list[str] = []

    async def discover(*a, **k):
        ran.append("discover_tools")
    monkeypatch.setattr(leerie, "_discover_tools", discover)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_provision(tmp_path, st,
                                           dict(leerie.DEFAULT_CAPS), {}, {}))
    assert "no planning worktree to provision from" in capsys.readouterr().err
    assert ran == []
    assert "recipe" not in (st.data.get("provision") or {})


def test_phase_provision_whose_checkout_cannot_be_made_stops(
        leerie, tmp_path, monkeypatch, capsys):
    st = _state(leerie, tmp_path)
    st.data["planning_worktree"] = str(tmp_path / "planning")
    ran: list[str] = []

    async def discover(*a, **k):
        ran.append("discover_tools")

    async def hook_and_toolchain(*a, **k):
        ran.append("hook_and_toolchain")

    class _NoCheckout:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            raise leerie.WorkerError("provision: no checkout of the "
                                     "committed tree could be made")

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(leerie, "_discover_tools", discover)
    monkeypatch.setattr(leerie, "_provision_hook_and_toolchain",
                        hook_and_toolchain)
    monkeypatch.setattr(leerie, "_judge_checkout", _NoCheckout)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_provision(tmp_path, st,
                                           dict(leerie.DEFAULT_CAPS), {}, {}))
    assert ("phase 1½: could not make the provisioning checkout (provision: "
            "no checkout of the committed tree could be made)"
            in capsys.readouterr().err)
    assert ran == ["discover_tools"]
    assert "recipe" not in (st.data.get("provision") or {})


# ---------------------------------------------- `settle_by: install` gaps

def _settles(leerie, tmp_path, monkeypatch, recipe, rcs):
    ran: list[list[str]] = []
    monkeypatch.setattr(leerie, "_tree_recipe", lambda st, tree: recipe)

    async def contained(argv, **kw):
        ran.append(argv)
        return {"rc": rcs[len(ran) - 1]}
    monkeypatch.setattr(leerie, "_cov_contained", contained)
    got = asyncio.run(leerie._install_settles(
        tmp_path, st=object(), caps={}, sid="s1"))
    return got, ran


def _install(n: int) -> dict:
    return {"kind": "install", "command": ["inst", str(n)],
            "working_dir": "."}


@pytest.mark.parametrize("recipe,rcs,settled,ran", [
    # No install entry: nothing can settle it, and nothing runs.
    ([{"kind": "build", "command": ["b"], "working_dir": "."},
      {"kind": "install", "command": [], "working_dir": "."}],
     [], False, 0),
    # The first failure decides: the entry after it never runs.
    ([_install(1), _install(2), _install(3)], [0, 1, 0], False, 2),
    ([_install(1), _install(2)], [0, 0], True, 2),
])
def test_an_install_gap_settles_only_when_every_install_passes(
        leerie, tmp_path, monkeypatch, recipe, rcs, settled, ran):
    got, runs = _settles(leerie, tmp_path, monkeypatch, recipe, rcs)
    assert got is settled
    assert runs == [e["command"] for e in recipe[:ran]]
