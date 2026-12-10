"""A provisioning worker of a run of several repositories sees its bound
repository only (IMPLEMENTATION §0.5 *Stage 3*, **Per-repository
provision**; `_repo_worker_cwd`).

The defect: `tool_discovery`, `blt_discovery`, `provision` and
`provision_judge` ran in the neutral judgment cwd, so `claude_p` handed each
every repository's planning tree (`--add-dir`, the read grant) and the
`## Workspace repositories` block: repository A's provisioning read B's
manifests and could take B's tools, commands or recipe for A's. They now run
in the bound repository's planning tree, as the satisfied probe does.

Drives each worker's real step and the real `claude_p` up to the spawn.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_planning_across_repos import ALIASES, state  # noqa: F401

pytestmark = pytest.mark.real_planning_worktree


class _Spawned(BaseException):
    pass


@pytest.fixture
def spawned(leerie, state, monkeypatch):  # noqa: F811
    asyncio.run(leerie._ensure_planning_worktree(state))
    seen: dict = {}
    real = leerie._worker_grants

    def grants(**kw):
        seen["grants"] = real(**kw)
        return seen["grants"]

    async def spawn(cmd, cwd, *_a, **kw):
        seen["cmd"], seen["cwd"], seen["prompt"] = cmd, cwd, kw["stdin_data"]
        raise _Spawned

    async def registry(*_a, **_k):
        return frozenset({"uv"})
    monkeypatch.setattr(leerie, "_worker_grants", grants)
    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    monkeypatch.setattr(leerie, "_mise_registry_names", registry)
    return seen


def _tool_discovery(leerie, st):
    return leerie._discover_tools(st, dict(leerie.DEFAULT_CAPS), {}, {})


def _blt_discovery(leerie, st):
    return leerie._discover_blt(st, dict(leerie.DEFAULT_CAPS), {}, {},
                                Path(st.data["repos"][ALIASES[0]]["root"]),
                                [])


def _provision_judge(leerie, st):
    leerie._provision_record(st)["recipe"] = [
        {"kind": "install", "command": ["uv", "sync"]}]
    return leerie.phase_provision_gate(
        Path(st.data["repos"][ALIASES[0]]["root"]), st,
        dict(leerie.DEFAULT_CAPS), {}, {})


@pytest.mark.parametrize("step", [_tool_discovery, _blt_discovery,
                                  _provision_judge])
def test_a_provisioning_worker_reads_its_own_repository_only(
        leerie, state, spawned, step):  # noqa: F811
    mine, other = ALIASES
    trees = state.data["planning_worktrees"]
    with leerie._bound_repo(mine):
        with pytest.raises(_Spawned):
            asyncio.run(step(leerie, state))
    cmd = spawned["cmd"]
    added = [cmd[i + 1] for i, v in enumerate(cmd) if v == "--add-dir"]
    other_tree = str(Path(trees[other]).resolve())
    assert all(other_tree != str(Path(d).resolve()) for d in added), added
    g = spawned["grants"]
    assert not any(p == other_tree or p.startswith(other_tree + "/")
                   for p in (*g.ro, *g.rw)), (g.ro, g.rw)
    assert trees[other] not in spawned["prompt"]
    assert "## Workspace repositories" not in spawned["prompt"]
    assert Path(spawned["cwd"]).resolve() == Path(trees[mine]).resolve()
