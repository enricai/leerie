"""The host library on a run over more than one repository (IMPLEMENTATION
*Host side (`scripts/host-finalize.sh`)*): every run repository is brought
back into its own checkout, and `host_finalize` delivers nothing.

Real git and the real `scripts/host-finalize.sh` (bash, `jq` as on the host).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, REPO_ROOT
from tests.conftest import run_git_out as _git

HOST_FINALIZE_SH = REPO_ROOT / "scripts" / "host-finalize.sh"
RUN_ID = "run-ws"
BRANCH = f"leerie/runs/{RUN_ID}"
ALIASES = ("alpha", "beta")

pytestmark = pytest.mark.skipif(
    not HAS_JQ, reason="host-only script: needs real `jq`, which the launcher "
    "guarantees on the host and the leerie image deliberately omits")


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t",
         "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def ws(tmp_path: Path):
    """A two-repository run: `alpha` has a commit on its run branch, `beta`
    is unchanged."""
    run_dir = tmp_path / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    users, repos, tips = {}, {}, {}
    for alias in ALIASES:
        user = tmp_path / alias
        user.mkdir()
        _git(user, "init", "-q", "-b", "main")
        base = _commit(user, "base")
        work = tmp_path / f"work-{alias}"
        _git(tmp_path, "clone", "-q", str(user), str(work))
        _git(work, "checkout", "-q", "-b", BRANCH)
        tip = _commit(work, "change") if alias == "alpha" else base
        _git(tmp_path, "clone", "-q", "--bare", str(work),
             str(run_dir / f"repo.{alias}"))
        users[alias], tips[alias] = user, tip
        repos[alias] = {"run_repo": f"repo.{alias}", "base_sha": base}
    (run_dir / "state.json").write_text(json.dumps({"repos": repos}))
    (run_dir / "run.json").write_text(
        json.dumps({"run_id": RUN_ID, "branch": BRANCH}))
    return run_dir, users, tips


def _call(fn: str, run_dir: Path, users: dict) -> subprocess.CompletedProcess:
    listing = "\n".join(f"{a}={p}" for a, p in users.items())
    return subprocess.run(
        ["bash", "-c", 'set -euo pipefail; . "$1"; "$2" "$3"', "_",
         str(HOST_FINALIZE_SH), fn, str(run_dir)],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(run_dir),
             "WORKSPACE_REPOS": listing},
        capture_output=True, text=True)


def _ref(user: Path) -> str:
    return _git(user, "rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}",
                check=False)


def _run_json(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def test_every_run_repository_is_brought_back(ws):
    run_dir, users, tips = ws
    r = _call("host_bring_back_run_branch", run_dir, users)
    assert r.returncode == 0, r.stderr
    assert {a: _ref(users[a]) for a in ALIASES} == tips
    assert _run_json(run_dir)["brought_back"] == tips
    assert "brought_back_sha" not in _run_json(run_dir)


def test_a_repository_with_no_known_checkout_fails_after_the_others(ws):
    run_dir, users, tips = ws
    r = _call("host_bring_back_run_branch", run_dir, {"beta": users["beta"]})
    assert r.returncode == 1, r.stderr
    assert _ref(users["alpha"]) == ""
    assert _ref(users["beta"]) == tips["beta"]
    assert "WORKSPACE_REPOS" in r.stderr


def test_a_refused_repository_returns_2(ws):
    run_dir, users, tips = ws
    own = _git(users["alpha"], "rev-parse", "HEAD")
    _git(users["alpha"], "update-ref", f"refs/heads/{BRANCH}", own)
    r = _call("host_bring_back_run_branch", run_dir, users)
    assert r.returncode == 2, r.stderr
    assert _ref(users["alpha"]) == own
    assert _ref(users["beta"]) == tips["beta"]


def test_each_repository_has_its_own_unsettled_commits(ws):
    run_dir, users, tips = ws
    state = json.loads((run_dir / "state.json").read_text())
    base = state["repos"]["alpha"]["base_sha"]
    state["repos"]["alpha"]["unsettled"] = {"redrive": base}
    (run_dir / "state.json").write_text(json.dumps(state))
    r = _call("host_bring_back_run_branch", run_dir, users)
    assert r.returncode == 2, r.stderr
    assert _ref(users["alpha"]) == base
    assert _ref(users["beta"]) == tips["beta"]


@pytest.mark.parametrize("known", [ALIASES, ("beta",)])
def test_host_finalize_with_no_push_brings_back_and_delivers_nothing(ws, known):
    run_dir, users, tips = ws
    (run_dir / "run.json").write_text(json.dumps(
        {"run_id": RUN_ID, "branch": BRANCH, "no_push": True}))
    before = _run_json(run_dir)
    r = _call("host_finalize", run_dir, {a: users[a] for a in known})
    assert r.returncode == (0 if known == ALIASES else 1), r.stderr
    assert "stage 4" not in r.stderr
    assert "repository beta: unchanged" in r.stderr
    assert "repository alpha: unchanged" not in r.stderr
    after = _run_json(run_dir)
    after.pop("brought_back")
    # Nothing pushed, no PR recorded; beta, with no commit past its base,
    # is recorded unchanged for the outcome line, and alpha is not.
    repos = after.pop("repos")
    assert repos["beta"] == {"unchanged": "true"}
    assert after == before
    if known == ALIASES:
        assert set(repos) == {"beta"}
    else:                                   # alpha's checkout is unknown
        assert repos["alpha"]["push_error"].startswith(
            "no checkout of repository alpha is known on this host")
        assert not repos["alpha"].get("pushed_at")
        assert not repos["alpha"].get("pr_url")


# --- the launcher's verbs on such a run --------------------------------------

def _launcher(state: Path, users: dict,
              *args: str) -> subprocess.CompletedProcess:
    repos = [x for a, p in users.items() for x in ("--repo", f"{a}={p}")]
    return subprocess.run(
        ["bash", str(REPO_ROOT / "leerie"), *repos, *args],
        capture_output=True, text=True, cwd=str(state),
        env={**os.environ, "LEERIE_STATE_DIR": str(state)})


@pytest.fixture
def launched(ws, tmp_path_factory: pytest.TempPathFactory):
    """`ws`, its run under a state root outside every repository."""
    run_dir, users, tips = ws
    state = tmp_path_factory.mktemp("state")
    (state / "runs").mkdir()
    moved = Path(shutil.move(str(run_dir), str(state / "runs" / RUN_ID)))
    return state, moved, users, tips


def test_the_finalize_verb_with_no_push_brings_back_and_delivers_nothing(
        launched):
    state, run_dir, users, tips = launched
    (run_dir / "run.json").write_text(json.dumps(
        {"run_id": RUN_ID, "branch": BRANCH, "no_push": True}))
    r = _launcher(state, users, "finalize", RUN_ID)
    assert r.returncode == 0, r.stderr
    assert "stage 4" not in r.stderr
    for alias, user in users.items():
        assert _ref(user) == tips[alias]


def test_prune_keeps_the_run_until_every_repository_has_its_branch(launched):
    state, run_dir, users, tips = launched
    (run_dir / "run.json").write_text(json.dumps(
        {"run_id": RUN_ID, "branch": BRANCH,
         "finished_at": "2020-01-01T00:00:00Z"}))
    sub = f"leerie/subtasks/{RUN_ID}/s1"
    for user in users.values():
        _git(user, "branch", sub, "main")
    _git(users["alpha"], "branch", BRANCH, "main")      # blocks the swap
    old = 946684800                                     # 2000-01-01
    os.utime(run_dir, (old, old))
    r = _launcher(state, users, "prune", "--apply")
    assert r.returncode == 0, r.stderr
    assert f"kept run dir {RUN_ID}" in r.stdout
    assert run_dir.is_dir()
    _git(users["alpha"], "branch", "-D", BRANCH)
    os.utime(run_dir, (old, old))
    r = _launcher(state, users, "prune", "--apply")
    assert r.returncode == 0, r.stderr
    assert not run_dir.exists()
    for alias, user in users.items():
        assert _ref(user) == tips[alias]
        assert _git(user, "branch", "--list", sub) == ""
