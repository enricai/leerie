"""Every file the launcher stub writes for a process that waits for it is
published whole (docs/TESTING.md *A file waited for is published whole*;
#1571, #1432, #454).

#1571: the stub's `nerdctl run` wrote `run.argv` at its own name, one write
per argument, and `_launch_and_read_argv` returned the first non-empty read:
an argv of its first lines only, without the `-e` the test asked about. The
reader-side guard (`tests/test_handshakes_are_published.py`) could not see it:
the read was inside `run_argv`, a helper, not in the function that waited.

So this holds the writer, whatever reads it: the kernel's own account of how
each file came to be (inotify) says it appeared by a rename, never created at
its name and filled there. No timing decides the verdict: an in-place write
is seen as a create every time, however fast it is.
"""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher_stub_run import PUBLISHED, make_world

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="inotify is Linux's")

_IN_CREATE, _IN_MOVED_TO = 0x100, 0x080
_EVENT = struct.Struct("iIII")

# Files of the world a `run` writes in place, which no process waits to
# appear: the log of every call, appended to, and the container store, read
# by the stub's own later calls and by tests after the launch.
_STORES = {"nerdctl.calls", "containers"}


class _Watch:
    """inotify on some directories: what was created at a name, and what
    was renamed to one."""

    def __init__(self, dirs: list[Path]):
        self._libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert self.fd >= 0, os.strerror(ctypes.get_errno())
        self.dirs = {}
        for d in dirs:
            wd = self._libc.inotify_add_watch(
                self.fd, os.fsencode(d), _IN_CREATE | _IN_MOVED_TO)
            assert wd >= 0, os.strerror(ctypes.get_errno())
            self.dirs[wd] = d

    def events(self) -> list[tuple[str, Path]]:
        buf = b""
        while True:
            try:
                chunk = os.read(self.fd, 1 << 16)
            except BlockingIOError:
                break
            buf += chunk
        out, i = [], 0
        while i < len(buf):
            wd, mask, _, n = _EVENT.unpack_from(buf, i)
            name = buf[i + _EVENT.size:i + _EVENT.size + n].rstrip(b"\0")
            kind = "created" if mask & _IN_CREATE else "renamed-in"
            out.append((kind, self.dirs[wd] / os.fsdecode(name)))
            i += _EVENT.size + n
        return out

    def close(self) -> None:
        os.close(self.fd)


def test_the_stubs_run_publishes_every_file_it_is_waited_for_by(
        tmp_path: Path):
    w = make_world(tmp_path)
    world = w["world"]
    state = tmp_path / "state-root"
    state.mkdir()
    # An argv of many writes, as a real launch's is.
    argv = ["--namespace", "leerie", "run", "--rm", "--name", "leerie-1-2",
            "-v", f"{state}:/leerie-state",
            "-e", "LEERIE_RUN_ID_FILE=/leerie-state/run-id",
            *[a for k in range(40) for a in ("-e", f"V{k}=x")],
            "-e", "LEERIE_LOGIN_RELAY_EVERY_SEC=7", "-w", "/work", "img"]
    watch = _Watch([world, state])
    try:
        subprocess.run(
            [str(w["bin"] / "nerdctl"), *argv], check=True, timeout=60,
            env={**os.environ, "STUB_RUN_SECONDS": "0",
                 "STUB_CREATED_SECONDS": "0", "STUB_RUN_ID": "r-1",
                 "LEERIE_LOG_NAME": "repo"})
        events = watch.events()
    finally:
        watch.close()

    created = {p for k, p in events if k == "created"}
    renamed = {p for k, p in events if k == "renamed-in"}
    waited = {world / n for n in PUBLISHED} | {state / "run-id"}
    assert created & waited == set(), (
        "created at its own name, so a poll can read it part written: "
        f"{sorted(map(str, created & waited))}")
    assert renamed == waited, sorted(map(str, renamed ^ waited))
    # Whatever else a run makes at its name is a temp beside a published
    # file or one of the stub's stores: a new file a test waits for is
    # published too, or this names it.
    rest = {p.name for p in created if not p.name.endswith(".tmp")}
    assert rest == _STORES, sorted(rest)

    # What was published is whole.
    assert (world / "run.argv").read_text().splitlines() == argv[2:]
    assert (world / "run.ns").read_text() == "leerie\n"
    assert (world / "run.log-name").read_text() == "repo"
    assert (world / "container.state").read_text() == "running\n"
    assert (world / "container.pid").read_text().strip().isdigit()
    assert (state / "run-id").read_text() == "r-1\n"
    assert not list(world.glob("*.tmp")) and not list(state.glob("*.tmp"))
