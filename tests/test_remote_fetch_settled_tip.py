"""A remote run's fetch publishes only a settled tip (DESIGN §6 *A remote
run's fetch publishes the same tip*; *Only a settled tip is brought back*).

On Fly and EC2 the fetch (`fetch_branch`, `fetch_state_ec2`) is the
bring-back point, and it reaches a run stopped mid-step: a post-setup die()
stamps `finished_at`, and finalize's recovery stamps it on a run whose
orchestrator is gone. These drive the real fetchers end to end — only the
machine transport is stubbed, routed to a real git repository on disk
standing in for the machine's run repository — and assert the user's branch
against the commits themselves.

Host-only (jq): the fetch computes the settled tip with host-finalize.sh's
`_host_settled_tip`, which reads state.json with jq (tests/test_jq_gate_wiring.py).
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, run_bash, run_git_out, run_git_repo_first
from tests.stub_helpers import _make_stub_timeout
from tests.test_ec2_fetch_branch import (
    EC2_FETCH_SH,
    EC2_LIB_SH,
    _base_env,
    _make_stub_aws,
    _make_stub_ssh,
    _setup_instance,
)
from tests.test_fetch_branch_sh import FETCH_SH, _flyctl_stub

pytestmark = pytest.mark.skipif(not HAS_JQ, reason="host-only: needs jq")

RUN_ID = "feat-settled-0123abcd"
RUN_BRANCH = f"leerie/runs/{RUN_ID}"
INCOMING = f"refs/leerie/incoming/{RUN_ID}"


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    run_git_repo_first(repo, "add", name)
    run_git_repo_first(repo, "-c", "user.email=t@t", "-c", "user.name=T",
                       "commit", "-q", "-m", name)
    return run_git_out(repo, "rev-parse", "HEAD")


def _machine_repo(work: Path) -> tuple[str, str]:
    """A machine-side repository whose run branch holds a settled commit S
    and, on top of it, a round's commit X that has no verdict yet."""
    work.mkdir(parents=True, exist_ok=True)
    run_git_repo_first(work, "init", "-q")
    _commit(work, "base")
    settled = _commit(work, "settled-work")
    raw = _commit(work, "round-without-verdict")
    run_git_repo_first(work, "branch", RUN_BRANCH)
    return settled, raw


def _user_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "user"
    repo.mkdir()
    run_git_repo_first(repo, "init", "-q")
    _commit(repo, "user-readme")
    return repo


def _run_dir_files(run_dir: Path, unsettled: object) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({
        "finished_at": "2026-01-01T00:00:00Z", "branch": RUN_BRANCH,
        "working_branch": "main"}))
    state = {"task": "t"}
    if unsettled is not None:
        state["unsettled"] = unsettled
    (run_dir / "state.json").write_text(json.dumps(state))


def _fetch_fly(tmp_path: Path, unsettled_of) -> tuple[subprocess.CompletedProcess, Path, str, str]:
    machine = tmp_path / "machine"
    settled, raw = _machine_repo(machine)
    machine_runs = tmp_path / "machine_runs"
    _run_dir_files(machine_runs / RUN_ID, unsettled_of(settled, raw))
    user = _user_repo(tmp_path)
    _flyctl_stub(tmp_path, machine_runs, machine)
    result = run_bash(
        f"source {FETCH_SH}; fetch_branch",
        env={"LEERIE_MACHINE_ID": "m-1", "LEERIE_FLY_APP": "leerie",
             "USER_REPO": str(user),
             "PATH": f"{tmp_path}:/usr/bin:/bin:/usr/local/bin"},
    )
    return result, user, settled, raw


def _fetch_ec2(tmp_path: Path, unsettled_of) -> tuple[subprocess.CompletedProcess, Path, str, str]:
    _root, work = _setup_instance(tmp_path)
    settled, raw = _machine_repo(work)
    run_dir = work / ".leerie" / "runs" / RUN_ID
    _run_dir_files(run_dir, unsettled_of(settled, raw))
    (leerie._run_repo_path(run_dir)).symlink_to(work / ".git")
    user = _user_repo(tmp_path)
    exec_log = tmp_path / "exec_log.txt"
    _make_stub_aws(tmp_path / "aws", exec_log, work)
    _make_stub_ssh(tmp_path / "ssh", exec_log, work)
    _make_stub_timeout(tmp_path)
    result = run_bash(
        f"source {EC2_LIB_SH}; source {EC2_FETCH_SH}; fetch_state_ec2",
        env=_base_env(tmp_path, user),
    )
    return result, user, settled, raw


FETCHERS = pytest.mark.parametrize("fetch", [_fetch_fly, _fetch_ec2],
                                   ids=["fly-fetch_branch", "ec2-fetch_state_ec2"])


def _ref(repo: Path, ref: str) -> str:
    return run_git_out(repo, "rev-parse", "-q", "--verify", ref, check=False)


@FETCHERS
def test_a_round_without_a_verdict_is_held_back(tmp_path, fetch):
    """The run stopped with a step still recorded: the user's branch is the
    settled commit, never the round's commit a resume would take back, and
    the round's commit is kept under the incoming ref."""
    result, user, settled, raw = fetch(
        tmp_path, lambda s, r: {"redrive": s})
    assert result.returncode == 0, result.stderr
    assert settled != raw
    assert _ref(user, f"refs/heads/{RUN_BRANCH}") == settled
    assert _ref(user, INCOMING) == raw
    assert "no verdict yet" in result.stderr


@FETCHERS
def test_nothing_in_flight_brings_back_the_tip(tmp_path, fetch):
    """Nothing recorded: the tip is published exactly as before, and no
    incoming ref is left behind (pre-registration bar 3)."""
    result, user, _settled, raw = fetch(tmp_path, lambda s, r: None)
    assert result.returncode == 0, result.stderr
    assert _ref(user, f"refs/heads/{RUN_BRANCH}") == raw
    assert _ref(user, INCOMING) == ""


@FETCHERS
def test_an_unreadable_registry_publishes_nothing(tmp_path, fetch):
    """A registry entry that names no commit: the settled tip cannot be
    told, so the user's branch is not created and the fetch fails."""
    result, user, _settled, raw = fetch(
        tmp_path, lambda s, r: {"redrive": "not-a-commit"})
    assert result.returncode == 1
    assert _ref(user, f"refs/heads/{RUN_BRANCH}") == ""
    assert _ref(user, INCOMING) == raw


def test_an_earlier_fetch_is_replaced_by_the_settled_tip(tmp_path):
    """The remote rule replaces the branch, as it always did: a second fetch
    after the run settled moves the user's branch from the held commit to
    the final tip and drops the incoming ref."""
    result, user, settled, raw = _fetch_fly(
        tmp_path, lambda s, r: {"redrive": s})
    assert result.returncode == 0, result.stderr
    assert _ref(user, f"refs/heads/{RUN_BRANCH}") == settled
    state = tmp_path / "machine_runs" / RUN_ID / "state.json"
    state.write_text(json.dumps({"task": "t"}))
    again = run_bash(
        f"source {FETCH_SH}; fetch_branch",
        env={"LEERIE_MACHINE_ID": "m-1", "LEERIE_FLY_APP": "leerie",
             "USER_REPO": str(user),
             "PATH": f"{tmp_path}:/usr/bin:/bin:/usr/local/bin"},
    )
    assert again.returncode == 0, again.stderr
    assert _ref(user, f"refs/heads/{RUN_BRANCH}") == raw
    assert _ref(user, INCOMING) == ""
