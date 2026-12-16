"""bugfix-004: the cgroup broker must not inherit PID 1's stdio.

A background child that inherits PID 1's stdout/stderr can hold the
container's output pipe open past PID 1's own exit, delaying EOF on the
launcher's read side and contributing to the reported hang-on-exit. The
broker is forked by `cgroup-broker.py --spawn` (container-entry.sh's final
exec), which points its stdin at /dev/null and its stdout/stderr at its log.
"""
from __future__ import annotations

import os
import re
import select
from pathlib import Path

from tests.model_time import HANG_SEC

REPO_ROOT = Path(__file__).resolve().parent.parent
ENTRY = REPO_ROOT / "scripts" / "container-entry.sh"


def _eof_past_parent(*, redirect_child_stdio: bool) -> tuple[bool, bool]:
    """Fork a "PID 1" that owns a pipe's write end, backgrounds a child and
    exits. Returns whether the reader sees EOF while that child still lives,
    and whether it does once the child, which lives until told otherwise,
    has gone."""
    read_fd, write_fd = os.pipe()
    until_fd, let_go_fd = os.pipe()
    parent_pid = os.fork()
    if parent_pid == 0:
        if os.fork() == 0:
            # The long-lived background child (stands in for cgroup-broker.py).
            os.close(let_go_fd)
            if redirect_child_stdio:
                os.close(write_fd)
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, 1)
                os.close(devnull)
            os.read(until_fd, 1)
            os._exit(0)
        # "PID 1" exits immediately, orphaning the background child.
        os._exit(0)

    def eof(within: float) -> bool:
        return (bool(select.select([read_fd], [], [], within)[0])
                and os.read(read_fd, 1) == b"")
    os.close(write_fd)
    os.close(until_fd)
    os.waitpid(parent_pid, 0)
    try:
        # EOF is waited for where it must come; where the child holds the
        # pipe there is none to come, however long one looks.
        early = eof(HANG_SEC if redirect_child_stdio else 0)
        os.close(let_go_fd)
        return early, eof(HANG_SEC)
    finally:
        os.close(read_fd)


def test_unredirected_background_child_delays_pipe_eof_past_parent_exit():
    """The child's own copy of the write end holds the pipe open."""
    assert _eof_past_parent(redirect_child_stdio=False) == (False, True)


def test_redirected_background_child_lets_reader_see_eof_promptly():
    """With its stdio elsewhere, EOF comes with the parent's exit."""
    assert _eof_past_parent(redirect_child_stdio=True) == (True, True)


def _broker_stdio(tmp_path: Path) -> dict:
    """Run the real `cgroup-broker.py --spawn` with its stdout a pipe (PID
    1's output, standing in for the container's), and report what the
    forked broker's fds 0-2 are."""
    import json
    import subprocess
    import sys
    broker = REPO_ROOT / "scripts" / "cgroup-broker.py"
    log = tmp_path / "broker.log"
    # The broker redirects its stdio in its first syscalls after fork, but it
    # becomes visible as our child the instant the fork returns — a brief
    # window in which fd 1 can still be the inherited pipe. The invariant is
    # that it redirects *promptly*, not *before it is first observable*, so
    # poll for the settled fds rather than sample once and race the setup.
    probe = (
        "import json, os, time\n"
        "kid = open(f'/proc/self/task/{os.getpid()}/children').read().split()[0]\n"
        "deadline = time.monotonic() + 5\n"
        "while True:\n"
        "    fds = {n: os.readlink(f'/proc/{kid}/fd/{n}') for n in ('0','1','2')}\n"
        "    if not fds['1'].startswith('pipe:') or time.monotonic() > deadline:\n"
        "        break\n"
        "    time.sleep(0.01)\n"
        "print(json.dumps(fds))\n")
    root = tmp_path / "cg"
    root.mkdir()
    r = subprocess.run(
        [sys.executable, str(broker), "--spawn", "--log", str(log), "--",
         sys.executable, "-c", probe],
        capture_output=True, text=True, timeout=HANG_SEC,
        env={**os.environ, "LEERIE_CGROUP_V2_ROOT": str(root)})
    assert r.returncode == 0, r.stderr
    return {"fds": json.loads(r.stdout), "log": str(log)}


def test_broker_stdin_is_not_pid1s(tmp_path):
    got = _broker_stdio(tmp_path)
    assert got["fds"]["0"] == "/dev/null"


def test_broker_stdout_and_stderr_are_its_log_not_pid1s(tmp_path):
    """PID 1's stdout here is the `subprocess.run` pipe; the broker, which
    outlives the exec, must not hold it open."""
    got = _broker_stdio(tmp_path)
    assert got["fds"]["1"] == got["log"]
    assert got["fds"]["2"] == got["log"]
    assert not got["fds"]["1"].startswith("pipe:")
