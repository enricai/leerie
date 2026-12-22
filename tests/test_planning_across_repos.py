"""Planning across several repositories (DESIGN §6 *The workspace*;
IMPLEMENTATION §0.5 *Stage 2: planning across repositories*).
"""
from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path

import pytest

from tests.conftest import run_git_out

# The planning trees are the subject: each test makes real ones, under its
# own `tmp_path` state root.
pytestmark = pytest.mark.real_planning_worktree

ALIASES = ("svc-a", "svc-b")


_git = functools.partial(run_git_out, config=("user.email=t@example.com", "user.name=t"))


@pytest.fixture
def state(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    work = tmp_path / "work"
    for alias in ALIASES:
        repo = work / alias
        (repo / "docs").mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        (repo / "docs" / "spec.md").write_text(f"# {alias}\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"init {alias}")
    st = leerie.State(tmp_path / "state", "r1", repo_root=work)
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {
        "repos": {a: {"root": str(work / a), "base_sha": "",
                      "working_branch": "main"} for a in ALIASES},
        "task": "change docs/spec.md", "verbosity": "quiet",
        "worker_count": 0, "inspect_dirs": [],
        "telemetry": {"calls": 0, "cost_usd": 0.0,
                      "input_tokens": 0, "output_tokens": 0},
    }
    yield st
    st.release_lock()


def test_a_planning_tree_per_repository_from_a_neutral_cwd(leerie, state):
    cwd = Path(asyncio.run(leerie._ensure_planning_worktree(state)))
    trees = state.data["planning_worktrees"]
    assert cwd == state.run_dir / leerie.PLANNING_CWD_NAME
    assert not list(cwd.iterdir())
    assert sorted(trees) == list(ALIASES)
    for alias, tree in trees.items():
        assert (Path(tree) / "docs" / "spec.md").read_text() == f"# {alias}\n"
    assert "planning_worktree" not in state.data
    assert leerie._planning_add_dirs(state) == [trees[a] for a in ALIASES]


def test_a_planning_worker_is_granted_every_tree(leerie, state, monkeypatch):
    cwd = asyncio.run(leerie._ensure_planning_worktree(state))
    seen: dict = {}
    real = leerie._worker_grants

    def grants(**kw):
        seen["grants"] = real(**kw)
        return seen["grants"]

    class Spawned(BaseException):
        pass

    async def spawn(cmd, *_a, **kw):
        seen["cmd"], seen["prompt"] = cmd, kw["stdin_data"]
        raise Spawned

    monkeypatch.setattr(leerie, "_worker_grants", grants)
    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    with pytest.raises(Spawned):
        asyncio.run(leerie.claude_p(
            "PROMPT", "SYS", schema_key="planner", cwd=cwd,
            allowed_tools=leerie.INSPECT_TOOLS, max_turns=3,
            autonomous=False, caps=dict(leerie.DEFAULT_CAPS), st=state,
            model="sonnet", sid="planner-x"))
    cmd = seen["cmd"]
    added = [cmd[i + 1] for i, v in enumerate(cmd) if v == "--add-dir"]
    trees = state.data["planning_worktrees"]
    assert added == [trees[a] for a in ALIASES]
    for alias in ALIASES:
        tree = str(Path(trees[alias]).resolve())
        assert tree in seen["grants"].ro
        assert tree not in seen["grants"].rw
        assert f"{alias}: {trees[alias]}" in seen["prompt"]
    assert "## Workspace repositories" in seen["prompt"]


def test_task_references_are_labelled_by_alias(leerie, state):
    roots = leerie._planning_roots(state)
    task = state.data["task"]
    section = leerie._format_task_file_references(
        leerie._planning_task_files(task, roots), roots)
    for alias in ALIASES:
        assert f"- {alias}:docs/spec.md" in section
    leerie._stage_task_files(state, state.run_dir, task)
    for alias in ALIASES:
        copy = state.run_dir / "task-files" / alias / "docs" / "spec.md"
        assert copy.read_text() == f"# {alias}\n"


def test_paths_are_checked_in_the_subtasks_repository(leerie, state):
    roots = leerie._planning_roots(state)
    (roots["svc-a"] / "only" / "here").mkdir(parents=True)
    result = {"subtasks": [
        {"id": f"feat-00{i}", "repo": alias, "success_criteria_seed": "x",
         "files_likely_touched": ["only/here/deeper/x.py"]}
        for i, alias in enumerate(ALIASES)]}
    (roots["svc-a"] / "only" / "here" / "deeper").mkdir()
    phantom = [i for i in leerie.check_planner_output(
        result, roots, "feature-implementation") if "PHANTOM_PATH" in i]
    assert not any("feat-000" in i for i in phantom)
    assert any("feat-001" in i and "svc-b" in i for i in phantom)


def test_each_subtask_is_probed_in_its_own_repository(
        leerie, state, monkeypatch):
    asyncio.run(leerie._ensure_planning_worktree(state))
    calls: dict = {}

    async def probe(*, sid, cwd, **_kw):
        calls[sid] = (leerie._repo_alias(), cwd)
        return {"satisfied": False, "evidence": "not yet"}

    monkeypatch.setattr(leerie, "claude_p", probe)
    plans = [{"domain": "d", "status": "ready", "subtasks": [
        {"id": alias, "repo": alias, "success_criteria_seed": "done"}
        for alias in ALIASES]}]
    asyncio.run(leerie._filter_satisfied_subtasks(
        plans, state.config_root, state,
        {"max_parallel": 2, "max_total_workers": 99},
        {"satisfied_probe": "sonnet"}, {"satisfied_probe": None}))
    for alias in ALIASES:
        assert calls[f"satisfied_probe-{alias}"] == (
            alias, state.data["planning_worktrees"][alias])
        assert state.data["satisfied_probe_cache"][alias]["base_sha"] == (
            _git(state.config_root / alias, "rev-parse", "main"))


def test_one_repository_plans_in_its_one_tree(leerie, tmp_path):
    class St:
        run_dir = tmp_path / "r1"
        data = {"planning_worktree": "/somewhere", "inspect_dirs": ["/ref"]}

    assert leerie._judgment_cwd(St()) == "/somewhere"
    assert leerie._planning_add_dirs(St()) == ["/ref"]
    assert leerie._repo_path_label("app", "src/x.py") == "src/x.py"


def test_forbidden_commands_take_every_repositorys_scripts(leerie, state):
    roots = leerie._planning_roots(state)
    for alias, body in zip(ALIASES, ("vitest run", "jest")):
        (roots[alias] / "package.json").write_text(
            json.dumps({"name": alias, "scripts": {"test": body}}))
        (roots[alias] / "tests").mkdir()
    quote = "Never run `pnpm run test`."
    got = leerie._process_constraints(
        {"process_constraints": {"forbidden_commands": [
            {"command": "pnpm run test", "scope": "whole_suite",
             "evidence_quote": quote}]}},
        {}, sources=[quote], repo_root=roots)
    entries = {e["command"]: e for e in got["entries"]}
    assert {"pnpm run test", "vitest run", "jest"} <= set(entries)
    # The repositories disagree on a package name, so no entry carries one.
    assert not any("package_name" in e for e in entries.values())


def test_the_repo_map_is_ranked_per_repository_and_labelled(
        leerie, monkeypatch, state):
    budgets = []

    def rank(repo_map, seed_files, _symbols, token_budget=None):
        budgets.append((seed_files, token_budget))
        return repo_map["line"]

    monkeypatch.setattr(leerie, "_rank_repo_map", rank)
    text = leerie._planning_repo_map_text(
        {a: {"line": f"src/{a}.py: f"} for a in ALIASES},
        {"svc-b": ["src/svc-b.py"]})
    assert text.splitlines() == [f"{a}:src/{a}.py: f" for a in ALIASES]
    share = leerie.DEFAULT_CAPS["repo_map_tokens"] // len(ALIASES)
    assert budgets == [([], share), (["src/svc-b.py"], share)]


def test_a_collisions_artifact_is_looked_up_in_the_repo_it_names(leerie, state):
    roots = leerie._planning_roots(state)
    (roots["svc-b"] / "b.py").write_text("")
    plans = [{"domain": "d", "subtasks": [
        {"id": "x", "repo": "svc-a"}, {"id": "y", "repo": "svc-b"}]}]

    def phantom(repo):
        out = leerie.check_overlap_judge_output(
            {"collisions": [{"a_sid": "x", "b_sid": "y", "artifact_paths": [
                {"repo": repo, "path": "b.py"}]}]}, plans, roots)
        return any("PHANTOM_ARTIFACT" in i for i in out)

    assert not phantom("svc-b")
    assert phantom("svc-a")


def test_inspect_tools_are_widened_by_every_repository(
        leerie, state, monkeypatch):
    cwd = asyncio.run(leerie._ensure_planning_worktree(state))
    state.data["dangerously_skip_permissions"] = True
    monkeypatch.setattr(leerie, "_blt_verbs",
                        lambda root: [f"run-{Path(root).name}"])
    seen: dict = {}

    class Spawned(BaseException):
        pass

    async def spawn(cmd, *_a, **_kw):
        seen["cmd"] = cmd
        raise Spawned

    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    with pytest.raises(Spawned):
        asyncio.run(leerie.claude_p(
            "PROMPT", "SYS", schema_key="planner", cwd=cwd,
            allowed_tools=leerie.INSPECT_TOOLS, max_turns=3,
            autonomous=False, caps=dict(leerie.DEFAULT_CAPS), st=state,
            model="sonnet", sid="planner-y"))
    cmd = seen["cmd"]
    tools = cmd[cmd.index("--allowedTools") + 1].split(",")
    for alias in ALIASES:
        assert f"Bash(run-{alias}:*)" in tools
