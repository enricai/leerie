"""At several repositories each command and worker in a repository's tree
reads that repository's mise tools file only (IMPLEMENTATION §0.5 *Stage 3*,
**The mise tools file**).

The defect: `_discover_tools` laid each repository's file on the process
(`os.environ`), so every command after the last repository's provisioning
read the LAST repository's tools — alpha's install, build and tests ran
against beta's tools — and `resume` laid none at all. The file is now chosen
by the tree, in the one place every command (`_run_streaming`,
`_run_confined_capture`) and worker (`_invoke`) in a tree passes through.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import types

import pytest

from tests.model_time import HANG_SEC
from tests.test_invoke_token_env import _patch_invoke_internals
from tests.test_per_repo_measurement import _git_tree

VAR = "MISE_GLOBAL_CONFIG_FILE"


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.fixture
def trees(leerie, two_repos, tmp_path):
    run = tmp_path / "run"
    out = {}
    for alias in ("alpha", "beta"):
        tree = leerie._run_worktrees(run, alias) / f"t-{alias}"
        _git_tree(tree)
        out[alias] = tree
    return types.SimpleNamespace(run=run, **out)


def _write_tools(leerie, run, alias):
    path = leerie._tools_file_path(run, alias)
    path.write_text(f'[tools]\n"{alias}-tool" = "1"\n')
    return str(path)


BOUND = [None, "alpha", "beta"]


def _bound(leerie, alias):
    return leerie._bound_repo(alias) if alias else contextlib.nullcontext()


@pytest.mark.parametrize("bound", BOUND)
def test_a_command_in_each_tree_reads_its_own_repositorys_file(
        leerie, trees, bound):
    a = _write_tools(leerie, trees.run, "alpha")
    b = _write_tools(leerie, trees.run, "beta")
    # The process carries whichever file was provisioned last: never read.
    inherited = {"PATH": "/usr/bin", VAR: b}
    with _bound(leerie, bound):
        assert leerie._tree_stores_for(inherited, trees.alpha)[VAR] == a
        assert leerie._tree_stores_for(inherited, trees.beta)[VAR] == b
        assert leerie._tree_tools_file_for(
            dict(inherited), trees.alpha)[VAR] == a


@pytest.mark.parametrize("bound", BOUND)
def test_a_repository_with_no_file_reads_no_other_repositorys(
        leerie, trees, bound):
    a = _write_tools(leerie, trees.run, "alpha")
    with _bound(leerie, bound):
        env = leerie._tree_stores_for({VAR: a}, trees.beta)
        assert VAR not in env
        assert leerie._tree_stores_for({}, trees.alpha)[VAR] == a


def test_a_worker_in_each_tree_reads_its_own_repositorys_file(
        leerie, trees, monkeypatch):
    a = _write_tools(leerie, trees.run, "alpha")
    b = _write_tools(leerie, trees.run, "beta")
    monkeypatch.setenv(VAR, a)
    for tree, want in ((trees.alpha, a), (trees.beta, b)):
        captured: list = []
        with pytest.MonkeyPatch.context() as mp:
            _patch_invoke_internals(leerie, mp, captured)

            async def go():
                # Bound to alpha throughout: beta's tree still reads beta's.
                with contextlib.suppress(Exception), \
                        leerie._bound_repo("alpha"):
                    await leerie._invoke(
                        ["claude", "-p"], cwd=str(tree), timeout=60,
                        sid="w", leerie_dir=trees.run, verbosity="quiet",
                        grants=leerie.WorkerGrants(("/",), ()))
            asyncio.run(go())
        assert captured and captured[0][VAR] == want


def test_a_confined_capture_in_a_tree_reads_its_own_repositorys_file(
        leerie, trees, monkeypatch):
    """`mise ls --current` in the provisioning checkout: the version record
    is the one this repository's tools give."""
    a = _write_tools(leerie, trees.run, "alpha")
    b = _write_tools(leerie, trees.run, "beta")
    seen: list = []

    async def fake_run_proc(argv, *, cwd, env, timeout, pass_fds):
        seen.append(env.get(VAR))
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)
    monkeypatch.setattr(leerie, "_confined_argv", lambda g, cmd, **k: cmd)
    grants = leerie.WorkerGrants(("/",), ())
    for tree in (trees.alpha, trees.beta):
        asyncio.run(leerie._run_confined_capture(
            ["mise", "ls"], grants=grants, cwd=str(tree), env={VAR: a},
            timeout=HANG_SEC, label="mise ls"))
    assert seen == [a, b]


@pytest.mark.parametrize("bound", BOUND)
def test_resume_lays_no_repositorys_file_on_the_process(
        leerie, trees, bound):
    st = types.SimpleNamespace(data={"repos": {
        "alpha": {"provision": {"tools_file": "/r/a.toml"}},
        "beta": {"provision": {"tools_file": "/r/b.toml"}}}},
        run_dir=trees.run)
    env: dict[str, str] = {}
    with _bound(leerie, bound):
        leerie._resume_provision_env(st, env)
    assert VAR not in env


def test_discovery_lays_no_repositorys_file_on_the_process(
        leerie, trees, tmp_path, monkeypatch):
    monkeypatch.delenv(VAR, raising=False)

    async def registry(*_a, **_k):
        return frozenset({"uv"})

    async def fake_claude(**kw):
        return {"tools": [{"tool": "uv", "version": "latest",
                           "evidence": "uv.lock"}]}

    async def latest(st, tool, version):
        return "0.9.1", ""
    monkeypatch.setattr(leerie, "_mise_registry_names", registry)
    monkeypatch.setattr(leerie, "claude_p", fake_claude)
    monkeypatch.setattr(leerie, "_mise_latest", latest)
    trees.run.mkdir(exist_ok=True)
    st = types.SimpleNamespace(
        data={"planning_worktrees": {"alpha": str(trees.alpha),
                                     "beta": str(trees.beta)}},
        run_dir=trees.run, save=lambda: None, bump_workers=lambda c: None)
    for alias in ("alpha", "beta"):
        with leerie._bound_repo(alias):
            asyncio.run(leerie._discover_tools(
                st, dict(leerie.DEFAULT_CAPS), {}, {}))
    assert VAR not in os.environ
    a = leerie._tools_file_path(trees.run, "alpha")
    b = leerie._tools_file_path(trees.run, "beta")
    assert a.is_file() and b.is_file()
    assert leerie._tree_stores_for({}, trees.alpha)[VAR] == str(a)
