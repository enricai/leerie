"""A move leerie makes in the user's checkout is recorded as leerie's (#757,
DESIGN §6 *Where leerie last left the ref*).

finalize brings the run branch back, then its rebaser rebases the user's
`leerie/runs/<id>` onto the base and pushes it. The bring-back that runs after
it (the launcher's EXIT trap, a `finalize` re-run, a resumed run's exit) used
to compare the user's ref against `brought_back_sha` alone, so it took the
rebase for the user's own move: a false "leaving it as it is" on every rebased
run, and a resumed run's later commits never brought back.

Real `host_finalize`, real git, a real bare origin and the run's own
repository; only the rebaser's python seam is stubbed, by a `python3` that
performs a real `git rebase` in the rebaser's worktree and writes the
`rebased` verdict, and `gh`.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, run_git_out

pytestmark = pytest.mark.skipif(
    not HAS_JQ,
    reason="host-only script: needs real `jq`, which the launcher guarantees "
           "on the host and the leerie image deliberately omits",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HOST_FINALIZE_SH = REPO_ROOT / "scripts" / "host-finalize.sh"
RUN_ID = "c0ffee757abc"
BRANCH = f"leerie/runs/{RUN_ID}"

_git = run_git_out


def _commit(tree: Path, name: str, msg: str) -> None:
    (tree / name).write_text(f"{name}\n")
    _git(tree, "add", "-A")
    _git(tree, "-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm", msg)


@pytest.fixture
def run(tmp_path):
    """A user checkout with a bare origin, a run directory whose own
    repository (`repo.app`) holds the run branch one commit past the base,
    and a base that moved on since, so finalize's rebase really moves the
    user's ref."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    _git(user, "remote", "add", "origin", str(origin))
    _commit(user, "a.txt", "base")
    _git(user, "push", "-q", "-u", "origin", "main")

    state = tmp_path / "state"
    run_dir = state / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    repo = run_dir / "repo.app"
    _git(tmp_path, "init", "-q", "--bare", str(repo))
    _git(repo, "fetch", "-q", str(user), "+refs/heads/main:refs/heads/main")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", BRANCH, str(wt), "main")
    _commit(wt, "b.txt", "run work")
    (run_dir / "state.json").write_text(json.dumps(
        {"run_repo": "repo.app", "completed_waves": 1, "waves": [["s1"]]}))
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": RUN_ID, "branch": BRANCH, "working_branch": "main",
        "pr_base_branch": "main", "finished_at": "2026-12-06T00:00:00+00:00",
    }))

    _commit(user, "c.txt", "upstream")
    _git(user, "push", "-q", "origin", "main")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    py = bin_dir / "python3"
    # The seam script is the first argument after the interpreter's flags;
    # its 4th argument is the rebaser's worktree, its last the verdict file.
    py.write_text("""#!/usr/bin/env bash
argv=("$@")
while [ "$#" -gt 0 ] && case "$1" in -) false ;; -?*) true ;; *) false ;; esac
do shift; done
if [ -f "$1" ] && grep -q 'run_rebaser' "$1"; then
  wt="$5"; for out; do :; done
  git -C "$wt" -c user.email=t@x -c user.name=t rebase -q main >&2 || exit 1
  printf '%s' '{"status":"rebased","final_branch_state":"ok","confidence":{"resolution":9}}' > "$out"
  exit 0
fi
exec /usr/bin/python3 "${argv[@]}"
""")
    py.chmod(0o755)
    for name, body in (("gh", "echo https://github.com/o/r/pull/1"),
                       ("sleep", "exit 0")):
        p = bin_dir / name
        p.write_text(f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/usr/local/bin",
           "USER_REPO": str(user), "HOME": str(tmp_path),
           "LEERIE_REPO_ALIAS": "app",
           "LEERIE_STATE_HOST_DIR": str(state)}
    return user, run_dir, repo, wt, origin, env


def _host(fn: str, run_dir: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; . "$1"; {fn} "$2"', "_",
         str(HOST_FINALIZE_SH), str(run_dir)],
        env=env, capture_output=True, text=True)


def _run_json(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def _finalize(user, run_dir, repo, env):
    run_tip = _git(repo, "rev-parse", BRANCH)
    r = _host("host_finalize", run_dir, env)
    assert r.returncode == 0, r.stderr
    rebased = _git(user, "rev-parse", BRANCH)
    # The rebase really moved the user's ref, onto the moved base.
    assert rebased != run_tip
    assert _git(user, "rev-parse", f"{BRANCH}^") == _git(user, "rev-parse", "main")
    return run_tip, rebased


def test_the_rebase_is_recorded_as_leeries_own_move(run):
    user, run_dir, repo, _wt, origin, env = run
    run_tip, rebased = _finalize(user, run_dir, repo, env)
    rj = _run_json(run_dir)
    assert rj["brought_back_sha"] == run_tip
    assert rj["rebased_from_sha"] == run_tip
    assert rj["rebased_sha"] == rebased
    assert _git(origin, "rev-parse", BRANCH) == rebased


def test_the_next_bring_back_leaves_the_rebased_copy_without_a_word(run):
    """The EXIT trap's bring-back after finalize: nothing new in the run, so
    the rebased (and pushed) ref stays, and nothing is reported."""
    user, run_dir, repo, _wt, _origin, env = run
    run_tip, rebased = _finalize(user, run_dir, repo, env)
    r = _host("host_bring_back_run_branch", run_dir, env)
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""
    assert _git(user, "rev-parse", BRANCH) == rebased
    assert _run_json(run_dir)["brought_back_sha"] == run_tip


def test_a_resumed_runs_later_commit_is_brought_back(run):
    """A run resumed after finalize commits past the tip finalize rebased:
    its commit reaches the user's ref, a fast-forward of what was brought
    back, and is recorded."""
    user, run_dir, repo, wt, _origin, env = run
    run_tip, _rebased = _finalize(user, run_dir, repo, env)
    _commit(wt, "d.txt", "resumed work")
    later = _git(repo, "rev-parse", BRANCH)
    r = _host("host_bring_back_run_branch", run_dir, env)
    assert r.returncode == 0, r.stderr
    assert "leaving it" not in r.stderr
    assert _git(user, "rev-parse", BRANCH) == later
    assert _git(user, "rev-parse", f"{BRANCH}^") == run_tip
    assert _run_json(run_dir)["brought_back_sha"] == later


def test_a_users_commit_on_the_rebased_copy_is_still_theirs(run):
    """Only leerie's own move is leerie's: once the user commits on top of
    the rebased copy, the ref is theirs and a later run commit is not
    brought over it (rc 2: the run's commit is in no ref of theirs)."""
    user, run_dir, repo, wt, _origin, env = run
    _run_tip, _rebased = _finalize(user, run_dir, repo, env)
    _git(user, "checkout", "-q", BRANCH)
    _commit(user, "mine.txt", "user's own")
    mine = _git(user, "rev-parse", BRANCH)
    _commit(wt, "d.txt", "resumed work")
    r = _host("host_bring_back_run_branch", run_dir, env)
    assert r.returncode == 2
    assert "leaving it as it is" in r.stderr
    assert _git(user, "rev-parse", BRANCH) == mine
