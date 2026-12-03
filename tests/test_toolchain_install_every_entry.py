"""The toolchain install runs on EVERY entry that continues a run, before
the first measurement, and installs exactly the versions the run recorded
(DESIGN §6 *The host toolchain cache is not run state*;
`_ensure_toolchain_installed`, `_recorded_mise_tools`).

The host's toolchain cache is not run state: a resume with a persisted
`provision.recipe`, `waves` and the baseline sentinel (so
`_capture_conformance_baseline` logs "base-health baseline already captured
— skipping (resume)" and returns) used to skip `mise install` entirely, and
the first measurement ran against a cache lacking the version (#491).

The install reads only the run's state: no checkout of the base commit and
no run repository, so these tests give neither, and a test that a checkout
is never made fails if one is. Driven through the real `_run_phases` on the
resume harness of `tests/test_resume_planning_reentry.py`; the real
`_ensure_toolchain_installed` and `_run_mise_install` run, and only the
process boundary (`_run_streaming`, `_run_proc`) is stubbed. Versions are
synthetic placeholders.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from tests.test_main_exception_arms import repo  # noqa: F401
from tests.test_resume_planning_reentry import (_args, _caps, _drive,
                                                _make_state, _stub_common,
                                                run_dirs)  # noqa: F401

# Two tools, one with two versions, recorded in the order mise prints:
# the install must name each version once, sorted.
_RECORDED = {
    "zettool": [{"version": "2.0.1", "installed": True, "active": True}],
    "faketool": [{"version": "9.9.9", "installed": True, "active": True},
                 {"version": "1.2.3", "installed": True, "active": True}],
}
_INSTALL = ["faketool@1.2.3", "faketool@9.9.9", "zettool@2.0.1"]

_PERSISTED = {
    "provision": {"recipe": [{"kind": "pip", "argv": ["pip"]}],
                  "sh_hook_ran": True, "gate": "skipped",
                  "mise_versions": _RECORDED,
                  "bin_paths": ["/opt/faketool/9.9.9/bin"]},
    "waves": [["bugfix-001"]],
    "conformance": {"_baseline": {"captured": True}},
}


def _harness(leerie, monkeypatch, run_dirs, tmp_path, data: dict):
    """Resume harness with the REAL install path. `order` records the call
    sequence, `argvs` every `mise install` argv with its cwd, `installed`
    each version newly written to the cache."""
    calls: dict = {}
    _stub_common(leerie, monkeypatch, calls)
    order: list = []
    argvs: list = []
    installed: list = []
    grants_seen: list = []
    cache = tmp_path / "mise-data"
    cache.mkdir(exist_ok=True)
    monkeypatch.setenv("MISE_DATA_DIR", str(cache))

    async def gate(*a, **kw):
        calls["gate"] = calls.get("gate", 0) + 1
    monkeypatch.setattr(leerie, "phase_provision_gate", gate)

    async def no_checkout(*a, **kw):
        raise AssertionError("the install made a checkout")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", no_checkout)

    real_grants = leerie._measurement_grants

    def grants(st, tree, kind=leerie.MEASURE_KIND):
        g = real_grants(st, tree, kind)
        grants_seen.append((kind, g))
        return g
    monkeypatch.setattr(leerie, "_measurement_grants", grants)

    async def streaming(argv, *, grants, cwd=None, **kw):
        if argv[:2] == ["mise", "install"]:
            order.append("install")
            argvs.append((list(argv), cwd))
            for spec in argv[2:]:
                tool, version = spec.split("@")
                target = cache / "installs" / tool / version
                if not target.exists():
                    target.mkdir(parents=True)
                    installed.append(spec)
        return 0, ""
    monkeypatch.setattr(leerie, "_run_streaming", streaming)

    real_proc = leerie._run_proc

    async def proc(argv, *a, **kw):
        # `mise ls` / `mise bin-paths` run confined, so the mise argv is a
        # subsequence of the shim's, not its prefix.
        if "mise" in list(argv):
            raise AssertionError("a recorded-version install records nothing")
        return await real_proc(argv, *a, **kw)
    monkeypatch.setattr(leerie, "_run_proc", proc)

    async def corepack(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "_enable_corepack_shims", corepack)

    for name in ("_capture_conformance_baseline", "_measure_axes"):
        async def measured(*a, _n=name, **kw):
            order.append(_n)
            return {}
        monkeypatch.setattr(leerie, name, measured)
    execute = leerie.phase_execute

    async def traced_execute(*a, **kw):
        order.append("phase_execute")
        return await execute(*a, **kw)
    monkeypatch.setattr(leerie, "phase_execute", traced_execute)

    st = _make_state(leerie, run_dirs, {
        "task": "test task", "worker_count": 3,
        "categories": ["bug-fixing"], "plans_after_classify": [], **data})
    return st, calls, order, argvs, installed, grants_seen, cache


def test_recorded_tools_are_every_version_once_sorted(leerie):
    assert leerie._recorded_mise_tools({"mise_versions": _RECORDED}) \
        == _INSTALL
    assert leerie._recorded_mise_tools({}) == []
    assert leerie._recorded_mise_tools({"mise_versions": {}}) == []
    # An entry without a version string names nothing.
    assert leerie._recorded_mise_tools(
        {"mise_versions": {"t": [{"installed": False}, "x"]}}) == []


def test_resume_installs_the_recorded_versions_before_measuring(
        leerie, monkeypatch, run_dirs, tmp_path):
    st, calls, order, argvs, installed, grants_seen, cache = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, _PERSISTED)
    _drive(leerie, _args(), _caps(leerie), run_dirs, st)
    # The exact recorded versions, in one install, in the run's own empty
    # directory: no checkout (the harness raises on one).
    assert [a for a, _ in argvs] == [["mise", "install", *_INSTALL]]
    assert argvs[0][1] == str(st.run_dir / "toolchain")
    assert installed == _INSTALL
    # Through the toolchain kind's grant, with MISE_DATA_DIR writable.
    toolchain = [g for k, g in grants_seen if k == leerie.TOOLCHAIN_KIND]
    assert toolchain, grants_seen
    assert any(str(cache.resolve()) in g.rw for g in toolchain), toolchain[0]
    # Before the first measurement (or execution).
    later = [i for i, n in enumerate(order) if n != "install"]
    assert later, order
    assert order.index("install") < min(later), order
    assert "phase_provision" not in calls
    # The record is the run's, untouched by the install.
    assert st.data["provision"]["mise_versions"] == _RECORDED
    assert st.data["provision"]["bin_paths"] == ["/opt/faketool/9.9.9/bin"]


def test_a_resume_into_planning_installs_too(
        leerie, monkeypatch, run_dirs, tmp_path):
    """Resume into planning: recipe persisted, no `waves` yet."""
    data = {k: v for k, v in _PERSISTED.items()
            if k not in ("waves", "conformance")}
    st, calls, order, argvs, installed, *_ = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, data)
    _drive(leerie, _args(), _caps(leerie), run_dirs, st)
    assert installed == _INSTALL
    assert order.index("install") < order.index("phase_execute"), order


def test_a_run_not_yet_provisioned_is_left_to_phase_provision(
        leerie, monkeypatch, run_dirs, tmp_path):
    """Fresh-shaped entry (nothing recorded): phase_provision owns the
    install."""
    st, calls, order, *_ = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, {})
    _drive(leerie, _args(), _caps(leerie), run_dirs, st)
    assert calls.get("phase_provision") == 1
    assert "install" not in order


def test_a_run_that_pinned_nothing_installs_nothing(
        leerie, monkeypatch, run_dirs, tmp_path):
    data = json.loads(json.dumps(_PERSISTED))
    data["provision"]["mise_versions"] = {}
    st, calls, order, *_ = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, data)
    asyncio.run(leerie._ensure_toolchain_installed(st))
    assert "install" not in order


def test_a_second_call_with_the_versions_present_installs_nothing_new(
        leerie, monkeypatch, run_dirs, tmp_path):
    st, calls, order, argvs, installed, *_ = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, _PERSISTED)
    asyncio.run(leerie._ensure_toolchain_installed(st))
    assert installed == _INSTALL
    asyncio.run(leerie._ensure_toolchain_installed(st))
    assert installed == _INSTALL, "second call must install nothing new"
    assert order.count("install") == 2  # idempotent re-run


@pytest.mark.parametrize("sentinel", [True, False])
def test_the_baseline_sentinel_does_not_change_the_install(
        leerie, monkeypatch, run_dirs, tmp_path, sentinel):
    data = dict(_PERSISTED)
    if not sentinel:
        data.pop("conformance")
    st, calls, order, argvs, *_ = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, data)
    asyncio.run(leerie._ensure_toolchain_installed(st))
    assert [a for a, _ in argvs] == [["mise", "install", *_INSTALL]]


def test_measure_kind_keeps_the_toolchain_dir_read_only(
        leerie, monkeypatch, run_dirs, tmp_path):
    st, *_, cache = _harness(
        leerie, monkeypatch, run_dirs, tmp_path, _PERSISTED)
    tree = tmp_path / "tree"
    tree.mkdir()
    g = leerie._measurement_grants(st, tree, leerie.MEASURE_KIND)
    assert str(cache.resolve()) not in g.rw


def test_phase_flag_entry_installs_the_recorded_versions_first(
        leerie, monkeypatch, repo):
    """`main()`'s `--phase` short-circuit never reaches `_run_phases`: it
    runs `_resume_provision_env` then the REAL `_ensure_toolchain_installed`,
    whose install goes through `_run_mise_install` under the toolchain
    grant, all before the phase's first worker. The run directory has no
    run repository, which the install never needs."""
    from tests.test_phase_single_state import _FirstSpawn, _arm, _seed
    run_dir = _seed(leerie, repo, "phase-real-install")
    state = json.loads((run_dir / "state.json").read_text())
    state["provision"] = {"recipe": [{"kind": "pip", "argv": ["pip"]}],
                          "mise_versions": _RECORDED}
    (run_dir / "state.json").write_text(json.dumps(state))
    assert not (leerie._run_repo_path(run_dir)).exists()
    _arm(leerie, monkeypatch)
    events: list = []

    real_env = leerie._resume_provision_env

    def env_(st, env):
        events.append("env")
        return real_env(st, env)
    monkeypatch.setattr(leerie, "_resume_provision_env", env_)

    async def no_checkout(*a, **kw):
        raise AssertionError("the install made a checkout")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", no_checkout)

    real_grants = leerie._measurement_grants
    kinds: list = []

    def grants(st, tree, kind=leerie.MEASURE_KIND):
        kinds.append(kind)
        return real_grants(st, tree, kind)
    monkeypatch.setattr(leerie, "_measurement_grants", grants)

    async def streaming(argv, *, grants, **kw):
        events.append(("stream", tuple(argv), kinds[-1]))
        return 0, ""
    monkeypatch.setattr(leerie, "_run_streaming", streaming)

    async def corepack(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "_enable_corepack_shims", corepack)

    spawn = leerie.claude_p

    async def claude_p(*a, **kw):
        events.append("spawn")
        return await spawn(*a, **kw)
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(sys, "argv", ["leerie", "--phase", "judge",
                                      "--run-id", "phase-real-install"])
    with pytest.raises(_FirstSpawn):
        leerie.main()
    assert events == ["env",
                      ("stream", ("mise", "install", *_INSTALL),
                       leerie.TOOLCHAIN_KIND),
                      "spawn"], events
