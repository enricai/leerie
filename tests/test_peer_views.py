"""Peer views: a subtask with cross-repo predecessors reads each provider
repository at its run-branch tip, never writes it, and the view goes when it
settles (DESIGN §6 *The workspace*; IMPLEMENTATION §0.5 *Peer views*)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_extra_reads import RUN_ID, _St, run  # noqa: F401


def _commit(leerie, repo: Path, tmp_path: Path, text: str) -> str:
    """Move the run branch of the bare `repo` to a new commit."""
    branch = leerie._compute_run_branch(RUN_ID)
    wt = tmp_path / f"c-{text}"
    run_git_out(repo, "worktree", "add", "-q", "--detach", str(wt), branch)
    (wt / "app.py").write_text(f"NAME = '{text}'\n")
    run_git_out(wt, "-c", "user.email=t@x", "-c", "user.name=t", "commit",
                "-qam", text)
    sha = run_git_out(wt, "rev-parse", "HEAD").strip()
    run_git_out(repo, "update-ref", f"refs/heads/{branch}", sha)
    run_git_out(repo, "worktree", "remove", "--force", str(wt))
    return sha


@pytest.fixture()
def planned(leerie, run, monkeypatch):
    """`feat-002` (web) depends on `feat-001` (api) through `feat-000`
    (web); `feat-003` (web) depends on nothing."""
    rd = run["run_dir"]
    for repo in run["repos"].values():
        run_git_out(repo, "branch", leerie._compute_run_branch(RUN_ID),
                    "main")
    (rd / "plan.json").write_text(json.dumps({"subtasks": {
        "feat-001": {"repo": "api"},
        "feat-000": {"repo": "web", "depends_on": ["feat-001"]},
        "feat-002": {"repo": "web", "depends_on": ["feat-000"]},
        "feat-003": {"repo": "web"}}}))
    (rd / "subtasks").mkdir()
    (rd / "subtasks" / "feat-002.json").write_text('{"repo": "web"}')
    monkeypatch.setattr(leerie, "_PEER_VIEWS", {})
    st = _St(rd)
    st.data["repos"] = run["recorded"]
    view = leerie._peer_view_path(rd, "api", "feat-002")
    return {**run, "st": st, "view": view}


def _make(leerie, planned, sid="feat-002"):
    with leerie._bound_repo("web"):
        asyncio.run(leerie._make_peer_views(
            planned["st"], planned["run_dir"], sid, planned["own"]))


def test_the_view_follows_the_provider_tip(leerie, planned, tmp_path):
    for text in ("one", "two"):
        sha = _commit(leerie, planned["repos"]["api"], tmp_path, text)
        _make(leerie, planned)
        assert run_git_out(planned["view"], "rev-parse",
                           "HEAD").strip() == sha
        assert (planned["view"] / "app.py").read_text() == f"NAME = '{text}'\n"


def test_workers_and_measurements_read_it_and_never_write_it(
        leerie, planned, tmp_path, monkeypatch):
    with leerie._bound_repo("web"):
        base = leerie._measurement_grants(planned["st"], planned["own"])
    _make(leerie, planned)
    view = str(planned["view"].resolve())
    with leerie._bound_repo("web"):
        got = leerie._measurement_grants(planned["st"], planned["own"])
    assert view in got.ro and got.rw == base.rw
    sub = planned["own"] / "pkg"
    sub.mkdir()
    with leerie._bound_repo("web"):
        assert view in leerie._measurement_grants(planned["st"], sub).ro

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    st = planned["st"]
    st.repo_root = tmp_path / "web"
    st.path = planned["run_dir"] / "state.json"
    real, seen = leerie._worker_grants, []

    class Derived(Exception):
        pass

    def spy(**kw):
        seen.append((kw["extra_reads"], real(**kw)))
        raise Derived

    monkeypatch.setattr(leerie, "_worker_grants", spy)
    for key in ("implementer", "conformer"):
        try:
            with leerie._bound_repo("web"), pytest.raises(Derived):
                asyncio.run(leerie.claude_p(
                    "hello", "sys", schema_key=key, cwd=str(planned["own"]),
                    allowed_tools=leerie.ACT_TOOLS, max_turns=1,
                    autonomous=True, caps=dict(leerie.DEFAULT_CAPS), st=st,
                    model="haiku", sid="feat-002"))
        finally:
            leerie._remove_worker_dirs(planned["run_dir"])
        extra, grants = seen[-1]
        assert extra == [planned["view"]]
        assert view in grants.ro and view not in grants.rw
    assert f"api: {planned['view']}" in leerie._provider_block(planned["own"])


def test_no_cross_repo_predecessor_no_view(leerie, planned):
    _make(leerie, planned, sid="feat-003")
    assert leerie._peer_view_paths(planned["own"]) == []
    assert not leerie._peer_view_path(
        planned["run_dir"], "api", "feat-003").exists()


def test_settling_releases_the_view(leerie, planned):
    _make(leerie, planned)
    with leerie._bound_subtask(planned["run_dir"], "feat-002"):
        asyncio.run(leerie._release_settled_trees(
            "feat-002", planned["run_dir"], {"status": "blocked"}))
    assert not planned["view"].exists()
    assert leerie._peer_view_paths(planned["own"]) == []
    assert str(planned["view"]) not in run_git_out(
        planned["repos"]["api"], "worktree", "list")
