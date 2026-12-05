"""`extra_reads`: a worker and a measurement read named committed views
under the state root, never write them, and nothing else there is
nameable (DESIGN §6 *A worker writes only where it is granted (I5)*)."""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, run_git_out, skip_without_landlock
from tests.test_worker_confinement import _probe

RUN_ID = "extrareads00"


class _St:
    def __init__(self, run_dir: Path):
        self.run_id = RUN_ID
        self.run_dir = run_dir
        self.state_root = run_dir.parent.parent
        self.data: dict = {}


@pytest.fixture()
def run(leerie, tmp_path, monkeypatch):
    """A run of two repositories: `web` holds a committing tree, `api` the
    planning tree (made by the script) and a peer view."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "api,web")
    state_root = tmp_path / "state"
    run_dir = state_root / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    repos = {}
    for alias in ("api", "web"):
        user = tmp_path / alias
        user.mkdir()
        run_git_out(user, "init", "-q", "-b", "main")
        (user / "app.py").write_text(f"NAME = '{alias}'\n")
        run_git_out(user, "add", "-A")
        run_git_out(user, "-c", "user.email=t@x", "-c", "user.name=t",
                    "commit", "-qm", "base")
        repos[alias] = leerie._run_repo_path(run_dir, alias)
        run_git_out(tmp_path, "clone", "-q", "--bare", str(user),
                    str(repos[alias]))
    subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "planning-worktree.sh"), RUN_ID],
        env={**os.environ, "LEERIE_STATE_DIR": str(state_root),
             "LEERIE_REPO_ALIAS": "api",
             "LEERIE_GIT_DIR": str(repos["api"])},
        check=True, capture_output=True, text=True)

    def add(alias: str, name: str) -> Path:
        wt = leerie._run_worktrees(run_dir, alias) / leerie._worktree_dirname(
            RUN_ID, name)
        run_git_out(repos[alias], "worktree", "add", "-q", "--detach",
                    str(wt), "main")
        return wt

    planning = leerie._run_worktrees(run_dir, "api") / \
        leerie._worktree_dirname(RUN_ID, "planning")
    peer = add("api", "peer-feat-002")
    sibling = add("api", "feat-001")
    own = leerie._run_worktrees(run_dir, "web") / leerie._worktree_dirname(
        RUN_ID, "feat-002")
    tr = leerie._run_tree_repos(run_dir, "web") / own.name
    subprocess.run(
        ["bash", "-c", '. "$1"; leerie_tree "$2" "$3" "$4"', "_",
         str(REPO_ROOT / "scripts" / "worktree-lib.sh"), str(tr), "main",
         str(own)],
        env={**os.environ, "LEERIE_GIT_DIR": str(repos["web"]),
             "LEERIE_REPO_ALIAS": "web"},
        check=True, capture_output=True, text=True)
    (run_dir / "state.json").write_text("{}\n")
    (run_dir / "acceptance" / "set-1").mkdir(parents=True)
    worker = run_dir / "workers" / "feat-002"
    env = {"TMPDIR": str(worker / "tmp"),
           "CLAUDE_CONFIG_DIR": str(worker / "config")}
    for var in leerie._WORKER_ENV_DIRS:
        env.setdefault(var, str(worker / "cache" / var.lower()))
    for p in env.values():
        Path(p).mkdir(parents=True, exist_ok=True)
    # The checkouts a run of several records (`repos[<alias>].root`), as
    # `State` does.
    recorded = {a: {"root": str(tmp_path / a)} for a in ("api", "web")}
    return {"run_dir": run_dir, "repos": repos, "env": env, "own": own,
            "planning": planning, "peer": peer, "sibling": sibling,
            "recorded": recorded}


def _worker(leerie, run, **kw):
    with leerie._bound_repo("web"):
        return leerie._worker_grants(
            run_dir=run["run_dir"], state={}, schema_key="implementer",
            cwd=run["own"], allowed_tools=leerie.ACT_TOOLS, env=run["env"],
            state_root=run["run_dir"].parent.parent, **kw)


def _measure(leerie, run, **kw):
    with leerie._bound_repo("web"):
        return leerie._measurement_grants(_St(run["run_dir"]), run["own"],
                                          **kw)


def _added(run) -> set[str]:
    return {str(p.resolve()) for p in
            (run["planning"], run["peer"], run["repos"]["api"])}


def test_a_worker_reads_the_views_and_writes_what_it_did(leerie, run):
    base = _worker(leerie, run)
    got = _worker(leerie, run, extra_reads=[run["planning"], run["peer"]])
    assert got.rw == base.rw
    assert set(got.ro) - set(base.ro) == _added(run)


def test_a_measurement_reads_the_same(leerie, run):
    base = _measure(leerie, run)
    got = _measure(leerie, run, extra_reads=[run["planning"], run["peer"]])
    assert got.rw == base.rw
    assert set(got.ro) - set(base.ro) == _added(run)


def test_claude_p_hands_the_views_to_the_worker_grant(leerie, run,
                                                      tmp_path, monkeypatch):
    """The grant `claude_p` derives for the spawn, through the real
    `_worker_grants`; stopped there, before any CLI starts."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    st = _St(run["run_dir"])
    st.data["repos"] = run["recorded"]
    st.path = run["run_dir"] / "state.json"
    real, got = leerie._worker_grants, []

    class Derived(Exception):
        pass

    def spy(**kw):
        got.append(real(**kw))
        raise Derived

    monkeypatch.setattr(leerie, "_worker_grants", spy)
    try:
        with leerie._bound_repo("web"), pytest.raises(Derived):
            asyncio.run(leerie.claude_p(
                "hello", "sys", schema_key="implementer",
                cwd=str(run["own"]), allowed_tools=leerie.ACT_TOOLS,
                max_turns=1, autonomous=True,
                caps=dict(leerie.DEFAULT_CAPS), st=st, model="haiku",
                sid="feat-002",
                extra_reads=[run["planning"], run["peer"]]))
    finally:
        leerie._remove_worker_dirs(run["run_dir"])
    assert _added(run) <= set(got[0].ro)
    assert not _added(run) & set(got[0].rw)


@pytest.mark.parametrize("what", [
    "state.json", "acceptance/set-1", "sibling", "own", "staging",
    "run repo", "worktrees", "unmade peer", "inside a view", "link"])
def test_anything_but_a_view_of_the_run_is_refused(leerie, run, what):
    rd = run["run_dir"]
    trees = leerie._run_worktrees(rd, "api")
    link = run["planning"].parent / leerie._worktree_dirname(RUN_ID, "peer-x")
    link.symlink_to(rd / "acceptance")
    path = {
        "state.json": rd / "state.json",
        "acceptance/set-1": rd / "acceptance" / "set-1",
        "sibling": run["sibling"],
        "own": run["own"],
        "staging": leerie._staging_path(rd, "api"),
        "run repo": run["repos"]["api"],
        "worktrees": trees,
        "unmade peer": trees / leerie._worktree_dirname(RUN_ID, "peer-none"),
        "inside a view": run["peer"] / "app.py",
        "link": link,
    }[what]
    for derive in (_worker, _measure):
        with pytest.raises(SystemExit):
            derive(leerie, run, extra_reads=[path])


@skip_without_landlock
@pytest.mark.needs_landlock
def test_a_confined_child_reads_a_view_and_cannot_write_it(leerie, run):
    peer, rd = run["peer"], run["run_dir"]
    for grants in (_worker(leerie, run, extra_reads=[peer]),
                   _measure(leerie, run, extra_reads=[peer])):
        got = _probe(leerie, grants, f"""
read view|cat {peer}/app.py
git in view|git -C {peer} log -1
write view|echo x > {peer}/f
write repo|echo x >> {run['repos']['api']}/config
state|cat {rd}/state.json
sibling|cat {run['sibling']}/app.py
""", run["env"])
        assert {k for k, v in got.items() if v} == {
            "read view", "git in view"}, got
