"""The workspace repository set and the bound repository.

DESIGN §6 *The workspace*; IMPLEMENTATION §0.5 *Stage 2: the bound
repository*.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.fixture
def state(leerie, tmp_path, monkeypatch, two_repos):
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    st = leerie.State(tmp_path / "state", "r1", repo_root=Path("/work"))
    yield st
    st.release_lock()


def test_unbound_access_raises_with_several_repositories(leerie, state):
    with pytest.raises(leerie.RepoUnbound):
        leerie._repo_alias()
    with pytest.raises(leerie.RepoUnbound):
        state.repo_root
    with pytest.raises(leerie.RepoUnbound):
        state.repo_get("base_sha")
    assert state.config_root == Path("/work")


def test_each_task_keeps_its_own_binding(leerie, state):
    async def use(alias, mine, other):
        with leerie._bound_repo(alias):
            state.repo_set("working_branch", f"branch-{alias}")
            mine.set()
            await other.wait()
            return (leerie._repo_alias(), state.repo_root,
                    state.repo_get("working_branch"))

    async def both():
        a, b = asyncio.Event(), asyncio.Event()
        return await asyncio.gather(use("svc-a", a, b), use("svc-b", b, a))

    assert asyncio.run(both()) == [
        (alias, Path("/work") / alias, f"branch-{alias}")
        for alias in ("svc-a", "svc-b")]
    with pytest.raises(leerie.RepoUnbound):
        leerie._repo_alias()


def test_binding_an_unknown_alias_dies(leerie, two_repos):
    with pytest.raises(SystemExit):
        with leerie._bound_repo("svc-c"):
            pass


def test_layout_depends_on_the_repository_count(leerie):
    assert leerie._run_layout_for(1) == leerie.RUN_LAYOUT_VERSION == 5
    assert leerie._run_layout_for(2) == leerie.WORKSPACE_RUN_LAYOUT == 6


@pytest.mark.parametrize("recorded", [["svc-a"], ["svc-a", "svc-c"]])
def test_another_workspace_is_refused(leerie, state, recorded, capsys):
    state.data = {"repos": {a: {} for a in recorded}}
    with pytest.raises(SystemExit):
        leerie._refuse_other_workspace(state, "resume")
    assert "svc-b" in capsys.readouterr().err


def test_the_same_workspace_is_continued(leerie, state):
    state.data = {"repos": {"svc-b": {}, "svc-a": {}}}
    leerie._refuse_other_workspace(state, "resume")


def test_a_script_serves_the_named_repository(leerie, state, monkeypatch):
    seen: dict = {}

    async def run_proc(argv, **kw):
        seen.update(kw)

    monkeypatch.setattr(leerie, "_run_proc", run_proc)
    asyncio.run(leerie._run_script("cleanup.sh", st=state, alias="svc-b"))
    assert seen["env"]["LEERIE_REPO_ALIAS"] == "svc-b"
    assert Path(seen["cwd"]) == state.run_dir / "repo.svc-b"
    assert seen["env"]["LEERIE_GIT_DIR"] == seen["cwd"]


def test_differing_pr_bases_never_equal_one_branch(leerie):
    data = {"repos": {"svc-a": {"pr_base_branch": "main"},
                      "svc-b": {"pr_base_branch": "develop"}}}
    assert leerie._recorded_pr_base(data) == "svc-a=main, svc-b=develop"
    assert leerie._recorded_pr_base({"repos": {"svc-a": {}}}) is None
