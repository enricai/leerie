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


def test_a_link_view_is_fixed_for_its_tip(leerie, planned, tmp_path,
                                          monkeypatch):
    # The provider's link view at one tip is never rebuilt for another: a
    # moved tip makes a new view beside it, the old one left as it was
    # while a tree holds it, and removed once none does.
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {})
    st, api = planned["st"], planned["repos"]["api"]
    old_tree, new_tree = "/x/consumer-old", "/x/consumer-new"
    views = []
    for text, holder in (("one", old_tree), ("two", new_tree)):
        sha = _commit(leerie, api, tmp_path, text)
        held = leerie._LINK_VIEW_REFS.setdefault(holder, set())
        v = asyncio.run(leerie._link_provider_view(st, "api", held,
                                                    sha))
        assert v == leerie._link_provider_view_path(
            planned["run_dir"], "api", sha)
        assert held == {str(v)}
        views.append((v, sha, text))
    (v1, sha1, _), (v2, sha2, _) = views
    assert v1 != v2
    for v, sha, text in views:
        assert run_git_out(v, "rev-parse", "HEAD").strip() == sha
        assert (v / "app.py").read_text() == f"NAME = '{text}'\n"

    # A tree is granted the views it holds, and no other.
    own = str(planned["own"].resolve())
    leerie._LINK_VIEW_REFS[own] = {str(v1)}
    assert leerie._link_provider_reads(planned["own"]) == [v1]
    with leerie._bound_repo("web"):
        ro = leerie._measurement_grants(st, planned["own"]).ro
    assert str(v1.resolve()) in ro and str(v2.resolve()) not in ro

    # Removed only once nothing holds it.
    del leerie._LINK_VIEW_REFS[own]
    asyncio.run(leerie._drop_unheld_link_views(st))
    assert v1.is_dir() and v2.is_dir()
    del leerie._LINK_VIEW_REFS[old_tree]
    asyncio.run(leerie._drop_unheld_link_views(st))
    assert not v1.exists() and v2.is_dir()
    assert str(v1) not in run_git_out(api, "worktree", "list")


def test_a_worker_in_a_linked_tree_reads_its_link_views(
        leerie, planned, tmp_path, monkeypatch):
    # The tree's link environment (a GOWORK) reaches a worker started in
    # it: its grant reads the provider views the tree holds, as a command
    # leerie runs there does, and writes none of them.
    from tests.test_extra_reads import _worker
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {})
    st, api = planned["st"], planned["repos"]["api"]
    sha = _commit(leerie, api, tmp_path, "one")
    own = str(planned["own"].resolve())
    held = leerie._LINK_VIEW_REFS.setdefault(own, set())
    v = asyncio.run(leerie._link_provider_view(st, "api", held, sha))
    linked = _worker(leerie, planned)
    del leerie._LINK_VIEW_REFS[own]
    unlinked = _worker(leerie, planned)
    assert set(linked.ro) - set(unlinked.ro) == {str(v.resolve()),
                                                str(api.resolve())}
    assert linked.rw == unlinked.rw


def test_a_running_worker_holds_the_link_views_its_grant_names(
        leerie, planned, tmp_path, monkeypatch):
    # While a worker started in a linked tree runs, its tree is linked again
    # at a new tip and lets its old view go: the reap leaves the view the
    # worker's grant names, and takes it once the worker ends.
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {})
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    st, api = planned["st"], planned["repos"]["api"]
    st.repo_root = tmp_path / "web"
    st.path = planned["run_dir"] / "state.json"
    sha = _commit(leerie, api, tmp_path, "one")
    own = str(planned["own"].resolve())
    held = leerie._LINK_VIEW_REFS.setdefault(own, set())
    v = asyncio.run(leerie._link_provider_view(st, "api", held, sha))
    during = []

    class Ran(Exception):
        pass

    async def worker(*_a, **_k):
        del leerie._LINK_VIEW_REFS[own]          # re-linked elsewhere
        await leerie._drop_unheld_link_views(st)
        during.append(v.is_dir())
        raise Ran

    monkeypatch.setattr(leerie, "_invoke_admitted", worker)
    try:
        with leerie._bound_repo("web"), pytest.raises(Ran):
            asyncio.run(leerie.claude_p(
                "hello", "sys", schema_key="implementer",
                cwd=str(planned["own"]), allowed_tools=leerie.ACT_TOOLS,
                max_turns=1, autonomous=True,
                caps=dict(leerie.DEFAULT_CAPS), st=st, model="haiku",
                sid="feat-002"))
    finally:
        leerie._remove_worker_dirs(planned["run_dir"])
    assert during == [True]
    assert leerie._LINK_VIEW_REFS == {}
    asyncio.run(leerie._drop_unheld_link_views(st))
    assert not v.exists()
