"""A resumed run's second finalize publishes over leerie's own pushed rebase
(#761, DESIGN §6 *Finalization*, *`pushed_at` gates re-finalize by branch
position*).

finalize rebases `leerie/runs/<id>` onto the base and pushes that rebased
copy (`run.json` `rebased_sha`, rebased from `rebased_from_sha`). A run
resumed afterwards commits past the commit that was rebased, and the
bring-back moves the user's ref to that new tip (#757), which does not
descend from the pushed copy. The `pushed_at` short-circuit used to take
that for an origin someone else moved: "origin has diverged … not
re-pushing", rc 0, and the resumed run's work never reached its PR.

Real `host_finalize`, real git, a real bare origin and the run's own
repository; only the rebaser's python seam is stubbed, by a `python3` that
performs a real `git rebase` in the rebaser's worktree, and `gh`, which
records its calls.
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
RUN_ID = "c0ffee761abc"
BRANCH = f"leerie/runs/{RUN_ID}"
PR_URL = "https://github.com/o/r/pull/1"

_git = run_git_out


def _commit(tree: Path, name: str, msg: str) -> None:
    (tree / name).write_text(f"{name}\n")
    _git(tree, "add", "-A")
    _git(tree, "-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm", msg)


@pytest.fixture
def run(tmp_path):
    """A user checkout with a bare origin, a run whose own repository holds
    the run branch one commit past the base, and a base that moved on since,
    so finalize's rebase really moves the user's ref."""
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
        "run_id": RUN_ID, "repos": {"repo": {"branch": BRANCH}},
        "working_branch": "main",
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
    # `gh pr view` answers the state the test sets in GH_PR_STATE; each
    # `gh pr create` opens the next numbered PR.
    gh_log = tmp_path / "gh.log"
    (bin_dir / "gh").write_text(f"""#!/bin/sh
echo "$*" >> "{gh_log}"
case "$1 $2" in
  "pr view") echo "${{GH_PR_STATE:-OPEN}}" ;;
  "pr create") echo "https://github.com/o/r/pull/$(grep -c '^pr create' "{gh_log}")" ;;
esac
""")
    (bin_dir / "gh").chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "sleep").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/usr/local/bin",
           "USER_REPO": str(user), "HOME": str(tmp_path),
           "LEERIE_STATE_HOST_DIR": str(state)}
    return user, run_dir, repo, wt, origin, env, gh_log


def _finalize(run_dir: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", 'set -euo pipefail; . "$1"; host_finalize "$2"', "_",
         str(HOST_FINALIZE_SH), str(run_dir)],
        env=env, capture_output=True, text=True)


def _run_json(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def _pr_creates(gh_log: Path) -> int:
    if not gh_log.exists():
        return 0
    return sum(1 for line in gh_log.read_text().splitlines()
               if line.startswith("pr create"))


def _first_finalize_then_resume(run):
    """finalize once (rebase + push + PR), then the resumed run commits past
    the tip that was rebased. Returns (pushed copy, later run tip)."""
    user, run_dir, repo, wt, origin, env, gh_log = run
    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    first = _run_json(run_dir)
    pushed = _git(origin, "rev-parse", BRANCH)
    assert pushed == first["rebased_sha"]
    assert first["repos"]["repo"]["pr_url"] == PR_URL
    assert _pr_creates(gh_log) == 1
    _commit(wt, "d.txt", "resumed work")
    return pushed, _git(repo, "rev-parse", BRANCH)


def test_the_resumed_runs_work_reaches_origin_rebased(run):
    user, run_dir, repo, wt, origin, env, gh_log = run
    pushed, later = _first_finalize_then_resume(run)

    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    assert "diverged" not in r.stderr

    published = _git(origin, "rev-parse", BRANCH)
    assert published != pushed
    # Origin holds the user's ref, the resumed tip rebased onto the base: the
    # resumed commit is on it, its root is the base as origin has it.
    assert published == _git(user, "rev-parse", BRANCH)
    files = _git(origin, "ls-tree", "--name-only", published).split()
    assert sorted(files) == ["a.txt", "b.txt", "c.txt", "d.txt"]
    assert _git(origin, "rev-parse", f"{BRANCH}~2") == \
        _git(origin, "rev-parse", "main")
    rj = _run_json(run_dir)
    assert rj["rebased_from_sha"] == later
    assert rj["rebased_sha"] == published
    # The PR the first finalize opened is still open and follows the push;
    # no second one.
    assert rj["repos"]["repo"]["pr_url"] == PR_URL
    assert _pr_creates(gh_log) == 1


def test_a_merged_pr_gets_a_new_one_for_the_resumed_work(run):
    """The recorded PR was merged (or closed): it does not hold the
    republished commits, so the second finalize opens a new PR and records
    it, as a first push would."""
    user, run_dir, repo, wt, origin, env, gh_log = run
    pushed, _later = _first_finalize_then_resume(run)

    r = _finalize(run_dir, {**env, "GH_PR_STATE": "MERGED"})
    assert r.returncode == 0, r.stderr
    assert _git(origin, "rev-parse", BRANCH) == _git(user, "rev-parse", BRANCH)
    assert _git(origin, "rev-parse", BRANCH) != pushed
    assert _pr_creates(gh_log) == 2
    assert _run_json(run_dir)["repos"]["repo"]["pr_url"] == "https://github.com/o/r/pull/2"


def test_an_origin_someone_else_moved_is_left_as_it_is(run):
    """Only leerie's own pushed copy is superseded: a commit someone else
    pushed on top of it keeps the short-circuit, and origin is untouched."""
    user, run_dir, repo, wt, origin, env, gh_log = run
    pushed, _later = _first_finalize_then_resume(run)
    other = run_dir.parent.parent.parent / "other"
    _git(run_dir.parent.parent.parent, "clone", "-q", "-b", BRANCH,
         str(origin), str(other))
    _commit(other, "theirs.txt", "someone else's")
    _git(other, "push", "-q", "origin", BRANCH)
    theirs = _git(origin, "rev-parse", BRANCH)
    assert theirs != pushed

    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    assert "origin has diverged" in r.stderr
    assert _git(origin, "rev-parse", BRANCH) == theirs
    assert _pr_creates(gh_log) == 1
