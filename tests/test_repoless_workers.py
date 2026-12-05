"""At several repositories a worker that belongs to none, and a reader of a
multi-entry `repos` map, run with no repository bound (IMPLEMENTATION §0.5
*Stage 2: planning across repositories*)."""
from __future__ import annotations

import asyncio
import functools
import types
from pathlib import Path

import pytest

from tests.conftest import run_git_out


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.mark.parametrize("name,expected", [
    ("planning-cwd", True),
    ("payload-only", True),
    ("worktrees.alpha", False),
])
def test_the_runs_neutral_directories_belong_to_no_repository(
        leerie, two_repos, tmp_path, name, expected):
    assert leerie._is_repoless_cwd(tmp_path, tmp_path / name) is expected


def test_one_repository_has_no_repoless_cwd(leerie, monkeypatch, tmp_path):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "alpha")
    assert not leerie._is_repoless_cwd(tmp_path, tmp_path / "payload-only")


def test_the_intent_resolver_reads_from_the_neutral_cwd(
        leerie, two_repos, tmp_path):
    st = types.SimpleNamespace(data={}, run_dir=tmp_path)

    async def read():
        async with leerie._intent_reading(st) as got:
            return got

    cwd, base = asyncio.run(read())
    assert cwd == str(tmp_path / "planning-cwd")
    assert base is None


def test_a_multi_entry_map_answers_only_for_a_named_repository(
        leerie, two_repos):
    data = {"run_layout": leerie.WORKSPACE_RUN_LAYOUT,
            "repos": {"alpha": {"base_sha": "a" * 40},
                      "beta": {"base_sha": "b" * 40}}}
    assert leerie._recorded_repo_field(data, "base_sha") is None
    assert leerie._recorded_repo_field(data, "base_sha", "beta") == "b" * 40


def test_a_run_of_one_answers_with_the_entry_its_run_repo_names(leerie):
    data = {"run_layout": leerie.REPOS_MAP_LAYOUT, "run_repo": "repo.alpha",
            "repos": {"alpha": {"base_sha": "a" * 40}}}
    assert leerie._recorded_repo_field(data, "base_sha", "other") == "a" * 40


class _Spawned(BaseException):
    pass


@pytest.fixture
def state(leerie, two_repos, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    work = tmp_path / "work"
    for alias in ("alpha", "beta"):
        (work / alias).mkdir(parents=True)
    st = leerie.State(tmp_path / "state", "r1", repo_root=work)
    st.data = {
        "repos": {a: {"root": str(work / a), "base_sha": "",
                      "working_branch": "main"} for a in ("alpha", "beta")},
        "task": "t", "verbosity": "quiet", "worker_count": 0,
        "inspect_dirs": [],
        "telemetry": {"calls": 0, "cost_usd": 0.0,
                      "input_tokens": 0, "output_tokens": 0},
    }
    yield st
    st.release_lock()


def test_a_payload_only_worker_spawns_with_no_repository_bound(
        leerie, state, monkeypatch):
    seen: dict = {}
    real = leerie._worker_grants

    def grants(**kw):
        seen["grants"] = real(**kw)
        return seen["grants"]

    async def spawn(cmd, *_a, **kw):
        seen["prompt"] = kw["stdin_data"]
        raise _Spawned

    monkeypatch.setattr(leerie, "_worker_grants", grants)
    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    with pytest.raises(_Spawned):
        asyncio.run(leerie.claude_p(
            "PROMPT", "SYS", schema_key="plan_item_checker",
            cwd=leerie._payload_only_cwd(state),
            allowed_tools=leerie.PAYLOAD_ONLY_TOOLS, max_turns=3,
            autonomous=False, caps=dict(leerie.DEFAULT_CAPS), st=state,
            model="sonnet", sid="plan_item_checker"))
    readable = [str(p) for p in [*seen["grants"].ro, *seen["grants"].rw]]
    for alias in ("alpha", "beta"):
        assert str(leerie._run_repo_path(state.run_dir, alias).resolve()) \
            not in readable
    assert "## Workspace repositories" not in seen["prompt"]


_git = functools.partial(run_git_out, config=("user.email=t@example.com", "user.name=t"))


@pytest.mark.real_planning_worktree
def test_an_intent_question_is_settled_from_the_planning_trees(
        leerie, state, monkeypatch):
    for alias, entry in state.data["repos"].items():
        root = entry["root"]
        _git(root, "init", "-q", "-b", "main")
        (Path(root) / "spec.md").write_text(f"the {alias} contract\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "init")
    asyncio.run(leerie._ensure_planning_worktree(state))
    state.data["intent_questions"] = {"q": {"question": "is it asked?"}}

    spawned: list = []

    # Recorded, not asserted in place: `_run_checked_loop` takes a raise
    # from the worker as a crashed round, so an assertion here is never seen.
    async def spawn(cmd, cwd, *_a, **kw):
        spawned.append((Path(cwd), kw["stdin_data"]))
        raise leerie.WorkerError("stubbed")

    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    q = asyncio.run(leerie._settle_intent_question(
        state, "q", dict(leerie.DEFAULT_CAPS), {}, {}))
    assert spawned
    for cwd, prompt in spawned:
        assert cwd == state.run_dir / leerie.PLANNING_CWD_NAME
        assert "## Workspace repositories" in prompt
    assert "stubbed" in q["verdict"]["error"]

    async def answer(**_kw):
        return {"decision": "yes", "status": "decided", "evidence": [
            {"source": "code", "repo": "beta", "locator": "spec.md:1",
             "quote": "the beta contract"}]}

    monkeypatch.setattr(leerie, "claude_p", answer)
    q = asyncio.run(leerie._settle_intent_question(
        state, "q", dict(leerie.DEFAULT_CAPS), {}, {}))
    assert q["verdict"]["trusted"] is True


@pytest.mark.real_planning_worktree
def test_a_base_tree_reader_in_the_neutral_cwd_reads_no_repository(
        leerie, state, monkeypatch):
    """A base-tree reader of a run of several repositories, started in the
    neutral judgment cwd as classification starts `forbidden_command_extractor`
    (DESIGN §8 *A base-tree reader's repository holds only the commits it is
    given*): it spawns with no repository bound, reads each planning tree's
    files, and reads no run repository and no repository's checkout."""
    for alias, entry in state.data["repos"].items():
        root = entry["root"]
        _git(root, "init", "-q", "-b", "main")
        (Path(root) / "Makefile").write_text(f"{alias}:\n\ttrue\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "init")
    asyncio.run(leerie._ensure_planning_worktree(state))
    trees = state.data["planning_worktrees"]
    assert sorted(trees) == ["alpha", "beta"]
    seen: dict = {}

    async def spawn(cmd, *_a, **kw):
        seen["grants"] = kw["grants"]
        raise _Spawned

    monkeypatch.setattr(leerie, "_invoke_admitted", spawn)
    with pytest.raises(_Spawned):
        asyncio.run(leerie.claude_p(
            "PROMPT", "SYS", schema_key="forbidden_command_extractor",
            cwd=leerie._judgment_cwd(state),
            allowed_tools=leerie.SATISFIED_PROBE_TOOLS, max_turns=3,
            autonomous=False, caps=dict(leerie.DEFAULT_CAPS), st=state,
            model="sonnet", sid="forbidden_command_extractor"))
    grants = seen["grants"]
    granted = [Path(p) for p in (*grants.ro, *grants.rw)]

    def reads(target) -> bool:
        target = Path(target).resolve()
        return any(target == p or target.is_relative_to(p) for p in granted)

    for alias in ("alpha", "beta"):
        assert reads(Path(trees[alias]) / "Makefile"), alias
        run_repo = leerie._run_repo_path(state.run_dir, alias)
        assert run_repo.is_dir() and not reads(run_repo), alias
        checkout = state.data["repos"][alias]["root"]
        assert not reads(Path(checkout) / "Makefile"), alias
        assert not reads(Path(checkout) / ".git"), alias
