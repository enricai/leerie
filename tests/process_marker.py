"""Finding and ending what a test session started, by the marker every one
of its processes carries, from outside the session as well as inside it.

Every process a test starts carries `PYTEST_LEERIE_TEST_ID` (conftest's
`_no_process_outlives_its_test` puts it in the test's environment and in
every explicit `env` a `Popen` is given), and its value is a path of
dot-separated parts: `<session>.<test>`, and `<session>.<test>.<part>` for a
part of a test one of its own assertions names (a launch world's processes,
`child_marker`). A scan for a prefix finds everything beneath it, so the
same scan serves a test's teardown (its own marker), an assertion about one
launch (its part) and the end of a whole session (the session's).

Run as a script, this is the session's watchdog (#1451). A test's teardown
runs inside the pytest process, so whatever ends that process without it --
pytest-timeout's `thread` method (`os._exit`), an xdist worker killed, the
`timeout` around a run signalling its process group, SIGKILL -- left every
process the test had started in a session of its own running for good: a
launch world's stub `nerdctl`, its `tail -f` of the run log and the
launcher's lock holder lived 3.5 days that way. The watchdog is another
process, in a session of its own (so the signal that ends its pytest's group
does not reach it), and it waits for nothing but its parent to be gone.

Stdlib only, and nothing beside it imported: it runs as `python3 -I`.
"""
from __future__ import annotations

import contextlib
import os
import signal
import sys
import time

TEST_PROCESS_ENV = "PYTEST_LEERIE_TEST_ID"

# What the scans call, bound when this module is imported. A teardown scan
# runs before the test's monkeypatches are undone (`monkeypatch` is torn down
# after every fixture set up later), so a test patching `open`, `os.listdir`,
# `os.stat` or `os.kill` would otherwise blind or break it
# (tests/test_repo_change_warn_default.py's `no_open` raises AssertionError).
_open = open
_os_getpid, _os_getuid = os.getpid, os.getuid
_os_isdir, _os_listdir, _os_stat = os.path.isdir, os.listdir, os.stat
_os_kill, _os_waitpid = os.kill, os.waitpid


def processes_marked(prefix: str) -> list[int]:
    """The PIDs, other than this process, whose `TEST_PROCESS_ENV` is
    `prefix` or lies beneath it (`prefix.` followed by more parts). /proc is
    a fixed kernel format; a process that is gone or not ours is skipped.

    Empty where there is no /proc. The guarantee this backs is CI's (Linux),
    and a bare os.listdir("/proc") here raised FileNotFoundError in the
    autouse teardown that calls it, erroring the teardown of every test on
    macOS -- a dev host reads as "nothing left behind", the same answer it
    gave before this scan existed."""
    if not _os_isdir("/proc"):
        return []
    key = f"{TEST_PROCESS_ENV}=".encode()
    exact, below = prefix.encode(), f"{prefix}.".encode()
    me, uid, out = _os_getpid(), _os_getuid(), []
    for name in _os_listdir("/proc"):
        if not name.isdigit() or int(name) == me:
            continue
        try:
            if _os_stat(f"/proc/{name}").st_uid != uid:
                continue
            with _open(f"/proc/{name}/environ", "rb") as f:
                env = f.read()
        except OSError:
            continue
        for item in env.split(b"\0"):
            if item.startswith(key):
                value = item[len(key):]
                if value == exact or value.startswith(below):
                    out.append(int(name))
                break
    return out


def kill_marked(prefix: str, rounds: int = 5) -> list[int]:
    """SIGKILL every process `processes_marked(prefix)` finds, again while
    new ones appear (a fork between a scan and its kill), and reap the ones
    that are this process's own children. Returns what it killed."""
    killed: list[int] = []
    for _ in range(rounds):
        pids = processes_marked(prefix)
        if not pids:
            break
        for pid in pids:
            with contextlib.suppress(OSError):
                _os_kill(pid, signal.SIGKILL)
                killed.append(pid)
        for pid in pids:
            with contextlib.suppress(ChildProcessError, OSError):
                _os_waitpid(pid, os.WNOHANG)
    return killed


def watch(parent: int, session: str) -> None:
    """Once `parent` is no longer this process's parent (it ended, however
    it ended), kill everything carrying `session`. The signals that end a
    test run (a terminal's ^C, `timeout`'s TERM, a hang-up) are ignored: the
    watchdog's whole job starts when they have done theirs."""
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    while os.getppid() == parent:
        time.sleep(0.2)
    kill_marked(session)


if __name__ == "__main__":
    watch(int(sys.argv[1]), sys.argv[2])
