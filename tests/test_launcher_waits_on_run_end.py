"""A launch's host-side work starts when its run has ended, not when the
container runtime says the container exited (DESIGN §6 *A launch's host-side
work starts when its run has ended*).

Run a41a09fd, 2026-11-07, host load 110-175: the orchestrator recorded its
end (`orchestrator.exit_code`, 0) at 22:56:12 and exited. 55 s later the
runtime's shim stopped answering containerd (`get state ... context deadline
exceeded`, 144 times), `nerdctl ps` listed the container `Unknown`, and the
launcher's `nerdctl run --rm -i` client sat in a futex wait for 42 minutes,
until the shim went away. The client then returned non-zero, so the
launcher skipped the push and the PR of a run that had ended done.

The real launcher, against the harness's stub `nerdctl` and, with
`STUB_SHIM=1`, a stub shim: the parent of the container's init, which the
launcher finds in the host's /proc as it finds the real one
(`tests/launcher_stub_run.py`, `_SHIM`).
"""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ
from tests.launcher_stub_run import launch, make_world, marked_pids, reap
from tests.handshake import published
from tests.model_time import HANG_SEC

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"),
                       reason="reads /proc"),
    pytest.mark.skipif(not HAS_JQ, reason="the local finalize reads run.json "
                       "with jq, which the container image lacks"),
]

RID = "run-ended-0001"
GRACE = "2"


def _world(tmp_path: Path) -> tuple[dict, Path]:
    """A world with an `origin`, whose state root holds the run the container
    runs: finished and already pushed, so a finalize that reaches it says so
    and pushes nothing."""
    w = make_world(tmp_path)
    origin = w["world"] / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "-C", str(w["repo"]), "remote", "add", "origin",
                    str(origin)], check=True)
    run_dir = w["state"] / "runs" / RID
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": RID,
        "repos": {"repo": {"branch": f"leerie/runs/{RID}",
                           "pushed_at": "2026-11-07T22:56:30Z"}},
        "working_branch": "main", "finished_at": "2026-11-07T22:55:43Z"}))
    return w, run_dir


def _shim_env(run_dir: Path, **extra: str) -> dict:
    env = {"STUB_SHIM": "1", "STUB_RUN_ID": RID,
           "STUB_END_FILE": str(run_dir / "orchestrator.exit_code"),
           "LEERIE_RUN_END_GRACE_S": GRACE}
    env.update(extra)
    return env


def _start(w: dict, env: dict) -> tuple[subprocess.Popen, Path]:
    log = w["world"] / f"launch-{uuid.uuid4().hex}.log"
    with open(log, "wb") as f:
        p = launch(w, ["a task"], env_extra=env, stdout=f,
                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    return p, log


def _init_pid(w: dict) -> int:
    return int(published(w["world"] / "container.pid"))


def _alive(pid: int) -> bool:
    """Running, not a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.mark.parametrize("reap_init", ["1", "0"])
def test_an_ended_run_is_finished_though_the_runtime_never_answers(
        tmp_path: Path, reap_init: str):
    """The run records its end; the shim never exits, so the client never
    returns, and the runtime's `rm -f` never returns either. The launcher
    stops waiting once the grace has run out and no process of the
    container is left (an init the shim reaped, or one left a zombie), does
    its finalize with the run's code, and names the container it could not
    remove. Falsified: `_wait_run` back to a bare `wait` (the launcher is
    still waiting at the deadline); the zombie arm of
    `_launch_container_is_empty` dropped (the `0` case waits for good);
    `_remove_launch_container`'s bound dropped (the EXIT trap waits on the
    hung `rm -f`)."""
    w, run_dir = _world(tmp_path)
    try:
        p, log = _start(w, _shim_env(run_dir, STUB_RUN_SECONDS="1",
                                STUB_END_CODE="0", STUB_SHIM_HANG="1",
                                STUB_SHIM_REAP=reap_init, STUB_RM_HANG="1"))
        try:
            rc = p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            raise AssertionError("the launcher is still waiting on the "
                                 "runtime:\n" + log.read_text())
        out = log.read_text(errors="replace")
        assert rc == 0, out
        assert "no process of its container" in out, out
        assert "finishing from the run directory" in out, out
        # The finalize ran, for this run, with the run's code: a skip would
        # say "finalize: skipped".
        assert f"finalize: run {RID} is already pushed" in out, out
        assert "finalize: skipped" not in out, out
        assert ("could not remove container" in out
                and f"nerdctl --namespace leerie rm -f {w['cid']}" in out), out
        calls = (w["world"] / "nerdctl.calls").read_text().splitlines()
        # Its processes are gone: no kill waits on the runtime.
        assert not any(c.startswith("--namespace leerie kill") for c in calls), calls
    finally:
        reap(w["mark"])


@pytest.mark.parametrize("run_seconds", ["300", "1"])
def test_a_run_that_has_not_ended_is_waited_on(tmp_path: Path,
                                               run_seconds: str):
    """No end recorded: the launcher waits on the client however long it
    takes, the grace long past, and a TERM still stops it at once. Both
    while the container still runs (`300`) and once it has ended without a
    record (`1`: a crash, whose container is empty and whose runtime does
    not answer), which keeps the old behaviour. Falsified: `_wait_run`
    starting the grace without the run's end record (the `1` case
    finishes)."""
    w, run_dir = _world(tmp_path)
    try:
        p, log = _start(w, _shim_env(run_dir, STUB_RUN_SECONDS=run_seconds,
                                STUB_SHIM_HANG="1"))
        init = _init_pid(w)
        time.sleep(int(GRACE) + 6)
        assert p.poll() is None, log.read_text()
        assert _alive(init) == (run_seconds == "300")
        assert "finishing from the run directory" not in log.read_text()
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=HANG_SEC) == 143, log.read_text()
    finally:
        reap(w["mark"])


@pytest.mark.parametrize("hang", ["0", "1"])
def test_an_ended_run_whose_container_still_runs_is_stopped(
        tmp_path: Path, hang: str):
    """The run records its end, the last thing it writes, but the
    container's processes go on (its init lives on for 10 minutes after the
    record; #1252). Past the grace the launcher says so, kills the
    container, and finishes with the run's code only once they are gone,
    whether the runtime then reports the exit (`0`) or does not answer
    (`1`). Falsified: the kill dropped from `_wait_run` (the launcher is
    still waiting at the deadline); the kill waited on (`1`: it never
    returns); `_launch_container_is_empty` returning
    success without reading the shim's children (no kill is sent)."""
    w, run_dir = _world(tmp_path)
    try:
        p, log = _start(w, _shim_env(run_dir, STUB_RUN_SECONDS="1",
                                STUB_END_CODE="0", STUB_LINGER="600",
                                STUB_SHIM_HANG=hang, STUB_RM_HANG=hang,
                                STUB_KILL_HANG=hang))
        init = _init_pid(w)
        try:
            rc = p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            raise AssertionError("the launcher is still waiting on an ended "
                                 "run's container:\n" + log.read_text())
        assert not _alive(init)
        out = log.read_text(errors="replace")
        assert rc == 0, out
        assert "cannot show that none of the container's processes" in out, out
        calls = (w["world"] / "nerdctl.calls").read_text().splitlines()
        assert f"--namespace leerie kill {w['cid']}" in calls, calls
        assert f"finalize: run {RID} is already pushed" in out, out
    finally:
        reap(w["mark"])


@pytest.mark.parametrize("end_code,client_rc,rc,line", [
    ("0", "255", 0, f"finalize: run {RID} is already pushed"),
    ("", "3", 3, "finalize: skipped — container exited with code 3"),
])
def test_the_run_finishes_with_its_own_code(tmp_path: Path, end_code,
                                            client_rc, rc, line):
    """A runtime that does answer, with a code that is not the run's (the
    client returned non-zero once the shim went away, for a run that
    ended 0): the launch finishes with the run's recorded code. With no
    record (a crash), the runtime's code stands. Falsified: the override
    after the three run forms dropped (the `0` case is skipped)."""
    w, run_dir = _world(tmp_path)
    try:
        env = _shim_env(run_dir, STUB_RUN_SECONDS="1", STUB_RUN_RC=client_rc)
        if end_code:
            env["STUB_END_CODE"] = end_code
        p, log = _start(w, env)
        got = p.wait(timeout=60)
        out = log.read_text(errors="replace")
        assert got == rc, out
        assert line in out, out
    finally:
        reap(w["mark"])


def _shim_pid(mark: str) -> int:
    """The stub shim among the processes carrying `mark`."""
    for pid in marked_pids(mark):
        try:
            comm = Path(f"/proc/{pid}/comm").read_text().strip()
        except OSError:
            continue
        if comm == "containerd-shim":
            return pid
    raise AssertionError("no shim carries the mark")


def test_another_worlds_shim_never_answers_for_this_one(tmp_path: Path):
    """Another launch's container is on the host first: its run never
    recorded an end, and its shim, which no longer answers, has reaped its
    init, so it has no process left; the shape of a shim a killed test
    session leaves behind (#1420). This world's run then ends while its
    container's processes go on. The launcher reads its own container's
    shim, whose init still runs, and stops the container. Falsified: every
    world's container ID one constant (the launcher, scanning the host's
    /proc, reads the other world's empty shim first and finishes "from the
    run directory", leaving this world's init running)."""
    other, _ = _world(tmp_path / "other")
    op = None
    w, run_dir = _world(tmp_path / "this")
    try:
        op, _ = _start(other, _shim_env(other["state"] / "runs" / RID,
                                        STUB_RUN_SECONDS="0",
                                        STUB_SHIM_HANG="1"))
        _init_pid(other)
        decoy = _shim_pid(other["mark"])
        p, log = _start(w, _shim_env(run_dir, STUB_RUN_SECONDS="1",
                                STUB_END_CODE="0", STUB_LINGER="600"))
        init = _init_pid(w)
        shim = _shim_pid(w["mark"])
        if str(decoy) > str(shim):
            pytest.skip(f"this host's PIDs put this world's shim ({shim}) "
                        f"before the other's ({decoy}) in /proc's order")
        try:
            rc = p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            raise AssertionError("the launcher is still waiting on an ended "
                                 "run's container:\n" + log.read_text())
        out = log.read_text(errors="replace")
        assert not _alive(init), out
        assert rc == 0, out
        assert "cannot show that none of the container's processes" in out, out
        assert "no process of its container" not in out, out
        calls = (w["world"] / "nerdctl.calls").read_text().splitlines()
        assert f"--namespace leerie kill {w['cid']}" in calls, calls
    finally:
        reap(w["mark"])
        reap(other["mark"])
        if op is not None:
            op.wait(timeout=HANG_SEC)
