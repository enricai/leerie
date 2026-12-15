"""Every exit of a local launch, run whole: the container is stopped and
removed, the run's branch comes back, its dependency capture is named, and
only then does what those steps read go (DESIGN §6 *container boundary's
hidden precondition*, *A container a launch starts never outlives that
launch*, *The run's own repository*).

Five test files each held a part of this by reading the text of the
launcher's trap lines. #1295 moved one step of a trap into a function, every
exit still did what it did, and one of them was red on `main` (#1297). So the
exits are run: the real launcher, a stub `nerdctl`
(`tests/launcher_stub_run.py`), and a run whose own repository holds a commit.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, run_git_out
from tests.launcher_stub_run import (containers, launch, make_world,
                                     marked_pids, reap)

pytestmark = pytest.mark.skipif(
    not (HAS_JQ and sys.platform.startswith("linux")),
    reason="the bring-back needs the host's `jq`, and the test reads /proc")

RUN_ID = "c0ffee123456"
BRANCH = f"leerie/runs/{RUN_ID}"
CLIENT_KILLED = "the client killed"

# How the launch ends -> its exit status.
EXITS = {
    "the run ends": 0,
    "the run fails": 3,
    signal.SIGINT: 130,
    signal.SIGTERM: 143,
    signal.SIGHUP: 129,
    # The kernel's OOM kill of `nerdctl` (DESIGN §6): the container runs on,
    # no signal reaches the launcher, and only its own end can stop it.
    CLIENT_KILLED: 137,
}


def _run_of(w: dict) -> str:
    """The run the container names: its repository holds a commit the user's
    has not, and it recorded a capture. Returns that commit."""
    run_dir = w["state"] / "runs" / RUN_ID
    repo, tree = run_dir / "repo.repo", w["world"] / "tree"
    run_dir.mkdir(parents=True)
    run_git_out(w["world"], "clone", "-q", "--bare", str(w["repo"]),
                str(repo))
    run_git_out(repo, "worktree", "add", "-q", "-b", BRANCH, str(tree))
    run_git_out(tree, "-c", "user.email=t@t.invalid", "-c", "user.name=t",
                "commit", "-q", "--allow-empty", "-m", "run work")
    (run_dir / "state.json").write_text(json.dumps({"run_repo": repo.name}))
    (run_dir / "run.json").write_text(json.dumps(
        {"run_id": RUN_ID, "repos": {"repo": {"branch": BRANCH}}}))
    (run_dir / "captured-deps.json").write_text(json.dumps([{
        "from_run": RUN_ID, "setup_packages": ["libpq-dev"],
        "replace": False}]))
    return run_git_out(tree, "rev-parse", "HEAD")


def _until(what: str, holds) -> None:
    deadline = time.monotonic() + 120
    while not holds():
        assert time.monotonic() < deadline, f"never: {what}"
        time.sleep(0.05)


def _parent(pid: int) -> int:
    stat = Path(f"/proc/{pid}/stat").read_text()
    return int(stat[stat.rindex(")") + 2:].split()[1])


@pytest.mark.parametrize("how", EXITS, ids=lambda h: getattr(h, "name", h))
def test_every_exit_of_a_launch_ends_it_whole(tmp_path: Path, how) -> None:
    w = make_world(tmp_path)
    tip = _run_of(w)
    ends_itself = how in ("the run ends", "the run fails")
    env = {"STUB_RUN_ID": RUN_ID,
           "STUB_RUN_SECONDS": "0" if ends_itself else "600"}
    if how == "the run fails":
        env["STUB_RUN_RC"] = "3"
    log = tmp_path / "log"
    try:
        with open(log, "wb") as out:
            proc = launch(w, ["--no-push", "a task"], env_extra=env,
                          stdout=out, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL)
        if not ends_itself:
            # The stub writes the cidfile after the container's PID.
            _until("the container runs", lambda: proc.poll() is not None
                   or any(f.read_text() for f in
                          w["state"].glob(".cidfile-*")))
            assert proc.poll() is None, log.read_text()
            container = int((w["world"] / "container.pid").read_text())
            if how == CLIENT_KILLED:
                os.kill(_parent(container), signal.SIGKILL)
            else:
                proc.send_signal(how)
        rc = proc.wait(timeout=120)
        said = log.read_text()
        assert rc == EXITS[how], said

        # The container: stopped, then removed, by the ID in the cidfile.
        calls = [c.split()[2:] for c in (
            w["world"] / "nerdctl.calls").read_text().splitlines()
            if c.split()[2:3] in (["kill"], ["rm"])]
        assert calls[-2:] == [["kill", "stubcid"], ["rm", "-f", "stubcid"]]
        assert all(c == ["kill", "stubcid"] for c in calls[:-1]), calls
        assert containers(w) == {}

        # The run: its branch is the user's, its capture named, not applied.
        assert run_git_out(w["repo"], "rev-parse", BRANCH) == tip, said
        assert f"leerie config --apply-capture {RUN_ID}" in said
        assert not (w["repo"] / ".leerie").exists()

        # What those steps read, and the staged credentials, are gone.
        assert [p.name for pattern in (".cidfile-*", ".runid-*")
                for p in w["state"].glob(pattern)] == []
        assert list((w["home"] / ".cache/leerie").glob("cfg-*")) == []
        _until("no process of the launch is left",
               lambda: not marked_pids(w["mark"]))
    finally:
        reap(w["mark"])
