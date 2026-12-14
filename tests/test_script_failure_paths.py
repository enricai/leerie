"""Shell-only refusals and scopes, run as the real scripts on synthetic
repositories (#1200; DESIGN §6 *The run's own repository*, *When
integration cannot succeed*, *Never a repository-global git operation*,
*No database server leerie starts is ever unconfined*).

- `integrate.sh`: no staging and no subtask branch exit 2 and merge nothing;
  a conflict exits 1 with staging left mid-merge for the integrator and the
  run repository's branch unmoved; a clean merge exits 0 and takes the run
  branch back into the run repository.
- `cleanup.sh`: `--branches` deletes this run's branches only; `--all-runs`
  cleans every run; with no flag it offers only the most recent unfinished
  run and removes nothing unless told yes; an unknown argument exits 2
  before touching anything.
- `sandbox-db.sh`: a malformed call exits 125 and never runs its command.
  Nothing here starts a server, binds a port or writes `/tmp`.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, init_git_repo, run_git_out
from tests.test_integrate_interrupted_merge import RUN_ID, _branch

_git = run_git_out
SCRIPTS = REPO_ROOT / "scripts"
WTS = "worktrees.app"


# --- integrate.sh ----------------------------------------------------------

@pytest.fixture()
def run(leerie, tmp_path, monkeypatch):
    """A run made by the real `setup-run.sh` in the run's own repository,
    with subtask `a` (clean against the run branch) and `b` (conflicting)
    made by the real `new-worktree.sh`."""
    from tests.conftest import per_repo
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "f.txt").write_text("base\n")
    (repo / ".gitignore").write_text(".leerie/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    root = repo / ".leerie"
    monkeypatch.setenv("LEERIE_STATE_DIR", str(root))
    monkeypatch.chdir(repo)
    st = leerie.State(root, RUN_ID)
    st.repo_root = repo
    st.data = {"task": "t", **per_repo(working_branch="main")}
    st.save()
    run_repo = leerie._ensure_run_repo(st)
    subprocess.run(["bash", str(SCRIPTS / "setup-run.sh"), RUN_ID, "main"],
                   cwd=run_repo, check=True, capture_output=True)
    staging = leerie._staging_path(st.run_dir)
    _branch(run_repo, "b", "f.txt", "b\n")
    _branch(run_repo, "a", "a.txt", "a\n")
    (staging / "f.txt").write_text("earlier\n")
    _git(staging, "commit", "-qam", "earlier integration")
    from tests.conftest import worker_exit
    worker_exit(staging)
    yield run_repo, staging
    st.release_lock()


def _integrate(run_repo: Path, sid: str, run_id: str = RUN_ID
               ) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPTS / "integrate.sh"), sid,
                           run_id], cwd=run_repo, capture_output=True,
                          text=True)


def _run_branch(run_repo: Path) -> str:
    return _git(run_repo, "rev-parse", f"refs/heads/leerie/runs/{RUN_ID}")


def test_integrate_without_staging_exits_2(run):
    run_repo, staging = run
    head = _git(staging, "rev-parse", "HEAD")
    r = _integrate(run_repo, "a", run_id="20261028-no-such-run")
    assert r.returncode == 2
    assert "run-branch worktree missing" in r.stderr
    assert _git(staging, "rev-parse", "HEAD") == head


def test_integrate_of_a_branch_that_does_not_exist_exits_2(run):
    run_repo, staging = run
    head = _git(staging, "rev-parse", "HEAD")
    r = _integrate(run_repo, "zz")
    assert r.returncode == 2
    assert f"branch leerie/subtasks/{RUN_ID}/zz does not exist" in r.stderr
    assert _git(staging, "rev-parse", "HEAD") == head
    assert not _git(staging, "rev-parse", "-q", "--verify", "MERGE_HEAD",
                    check=False)


def test_a_conflict_exits_1_and_leaves_staging_mid_merge(run):
    run_repo, staging = run
    before = _run_branch(run_repo)
    r = _integrate(run_repo, "b")
    assert r.returncode == 1
    assert "conflict: b" in r.stderr
    merge_head = _git(staging, "rev-parse", "-q", "--verify", "MERGE_HEAD",
                      check=False)
    assert merge_head == _git(run_repo, "rev-parse",
                              f"refs/heads/leerie/subtasks/{RUN_ID}/b")
    assert _run_branch(run_repo) == before


def test_a_clean_merge_exits_0_and_takes_the_run_branch(run):
    run_repo, staging = run
    r = _integrate(run_repo, "a")
    assert r.returncode == 0, r.stderr
    assert "integrated: a" in r.stdout
    head = _git(staging, "rev-parse", "HEAD")
    assert _run_branch(run_repo) == head
    assert _git(staging, "rev-parse", "HEAD^2") == _git(
        run_repo, "rev-parse", f"refs/heads/leerie/subtasks/{RUN_ID}/a")
    assert (staging / "a.txt").read_text() == "a\n"


# --- cleanup.sh ------------------------------------------------------------

def _cleanup_repo(tmp_path: Path, runs: dict[str, str]) -> Path:
    """A repository holding, per run id, a run directory with a state file
    (`runs[id]`) and a worktrees directory, its run branch and two subtask
    branches. Runs from before per-run repositories: the cwd's repository."""
    repo = init_git_repo(tmp_path / "repo")
    for run_id, state in runs.items():
        run_dir = repo / ".leerie" / "runs" / run_id
        (run_dir / WTS / "staging").mkdir(parents=True)
        (run_dir / WTS / "staging" / "x").write_text("x")
        (run_dir / "state.json").write_text(state)
        _git(repo, "branch", f"leerie/runs/{run_id}", "main")
        for sid in ("feat-001", "feat-002"):
            _git(repo, "branch", f"leerie/subtasks/{run_id}/{sid}", "main")
    return repo


def _cleanup(repo: Path, *args: str, stdin: str = ""
             ) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "LEERIE_STATE_DIR"}
    return subprocess.run(["bash", str(SCRIPTS / "cleanup.sh"), *args],
                          cwd=repo, env=env, input=stdin,
                          capture_output=True, text=True, timeout=120)


def _branches(repo: Path) -> set[str]:
    return set(_git(repo, "for-each-ref", "--format=%(refname:short)",
                    "refs/heads/leerie/").split())


def _trees(repo: Path) -> dict[str, bool]:
    runs = repo / ".leerie" / "runs"
    return {d.name: (d / WTS / "staging").exists()
            for d in sorted(runs.iterdir())}


def _all_branches(*run_ids: str) -> set[str]:
    return {b for r in run_ids for b in (
        f"leerie/runs/{r}", f"leerie/subtasks/{r}/feat-001",
        f"leerie/subtasks/{r}/feat-002")}


# `run-a` is a prefix of `run-ab`: a branch pattern that matched by prefix
# would reach the other run's branches.
RUNS = {"run-a": '{"started_at": "2026-01-01T00:00:00"}',
        "run-ab": '{"started_at": "2026-01-02T00:00:00", '
                  '"finished_at": "2026-01-02T01:00:00"}'}


def test_branches_deletes_only_this_runs_branches(tmp_path):
    repo = _cleanup_repo(tmp_path, RUNS)
    r = _cleanup(repo, "--run-id", "run-a", "--branches")
    assert r.returncode == 0, r.stderr
    assert _branches(repo) == _all_branches("run-ab")
    assert _trees(repo) == {"run-a": False, "run-ab": True}


def test_all_runs_cleans_every_run_and_keeps_branches(tmp_path):
    repo = _cleanup_repo(tmp_path, RUNS)
    r = _cleanup(repo, "--all-runs")
    assert r.returncode == 0, r.stderr
    assert _trees(repo) == {"run-a": False, "run-ab": False}
    assert _branches(repo) == _all_branches("run-a", "run-ab")
    assert all((repo / ".leerie" / "runs" / k / "state.json").is_file()
               for k in RUNS)


def _three_runs(tmp_path: Path) -> Path:
    return _cleanup_repo(tmp_path, {
        **RUNS,
        # Unfinished and newer than run-a: the one offered.
        "run-c": '{"started_at": "2026-01-03T00:00:00"}'})


@pytest.mark.parametrize("answer", ["n\n", "\n", "maybe\n"])
def test_the_default_mode_removes_nothing_unless_told_yes(tmp_path, answer):
    repo = _three_runs(tmp_path)
    r = _cleanup(repo, stdin=answer)
    assert r.returncode == 0, r.stderr
    assert "most-recently-failed run is run-c" in r.stdout
    assert "cleanup: aborted" in r.stdout
    assert _trees(repo) == {"run-a": True, "run-ab": True, "run-c": True}


@pytest.mark.parametrize("answer", ["y\n", "YES\n"])
def test_the_default_mode_cleans_only_the_newest_unfinished_run(
        tmp_path, answer):
    repo = _three_runs(tmp_path)
    r = _cleanup(repo, stdin=answer)
    assert r.returncode == 0, r.stderr
    assert "most-recently-failed run is run-c" in r.stdout
    assert _trees(repo) == {"run-a": True, "run-ab": True, "run-c": False}
    assert _branches(repo) == _all_branches("run-a", "run-ab", "run-c")


def test_an_unknown_argument_exits_2_and_touches_nothing(tmp_path):
    repo = _cleanup_repo(tmp_path, RUNS)
    r = _cleanup(repo, "--all-runs", "--bogus")
    assert r.returncode == 2
    assert "cleanup.sh: unrecognized arg: --bogus" in r.stderr
    assert _trees(repo) == {"run-a": True, "run-ab": True}
    assert _branches(repo) == _all_branches("run-a", "run-ab")


# --- sandbox-db.sh ---------------------------------------------------------

NAME = "leerie_0123456789abcdef_test"


@pytest.mark.parametrize("argv,why", [
    ([], "usage"),
    (["pkg"], "usage"),
    (["pkg", NAME], "usage"),
    (["pkg", NAME, "-x", "touch"], "usage"),
    (["pkg", NAME, "--"], "no command"),
], ids=["none", "one", "two", "no-separator", "no-command"])
def test_a_malformed_call_exits_125_and_runs_nothing(tmp_path, argv, why):
    marker = tmp_path / "ran"
    full = [*argv, str(marker)] if argv[-1:] == ["touch"] else argv
    r = subprocess.run(["bash", str(SCRIPTS / "sandbox-db.sh"), *full],
                       capture_output=True, text=True, timeout=60,
                       cwd=tmp_path)
    assert r.returncode == 125
    assert why in r.stderr
    assert r.stdout == ""
    assert not marker.exists()
