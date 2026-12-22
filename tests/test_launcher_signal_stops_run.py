"""DESIGN §6 *container boundary's hidden precondition*, mechanism 2: a TERM
or INT to the launcher stops the run promptly (review round 27 O1).

bash runs a trap only once the foreground command returns. With
`nerdctl run` in the foreground, `kill -TERM <launcher>` waited for the
whole run (354 s on a real one) before the trap killed anything. The
launcher now runs the client in the background and `wait`s for it.

Real launcher, stub `nerdctl` whose container runs for minutes: the signal
ends the launcher within seconds with 128+signal, the container is killed
(`nerdctl kill`), the client has exited, and the EXIT trap's clean-up ran.

Review round 28 B1: a TERM after nerdctl wrote the cidfile (container
created) but before the task started found `nerdctl kill` failing and, the
cidfile being non-empty, left the client unsignalled; the launcher waited
for the whole run (24.3 s on the reviewer's 2 s window and 20 s run).
Inverted with the stub's created window.
"""
from __future__ import annotations

import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.launcher_stub_run import (describe_marked, launch, make_world,
                                    marked_pids, reap)
from tests.handshake import published
from tests.model_time import HANG_SEC

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="reads /proc")

CONTAINER_SECONDS = "300"


def _where_it_waits(w: dict) -> str:
    """What a launcher still running HANG_SEC after the signal was doing:
    the stub's calls (a `kill` of the world's container ID means its trap
    ran) and every process of the launch. Taken before `reap`, which kills
    them."""
    calls = w["world"] / "nerdctl.calls"
    return ("\nnerdctl calls:\n"
            + (calls.read_text() if calls.exists() else "(none)\n")
            + "processes:\n" + describe_marked(w["mark"]))


@pytest.mark.parametrize("sig,rc", [(signal.SIGTERM, 143),
                                    (signal.SIGINT, 130)])
def test_a_signal_stops_the_run_promptly(tmp_path: Path, sig, rc):
    w = make_world(tmp_path)
    try:
        proc = launch(w, ["--no-push", "a task"],
                      env_extra={"STUB_RUN_SECONDS": CONTAINER_SECONDS},
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL)
        pidfile = w["world"] / "container.pid"
        deadline = time.monotonic() + 60
        while not pidfile.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, "launcher exited before the run"
            time.sleep(0.05)
        assert pidfile.exists(), "the run never started"
        container = int(published(pidfile))
        time.sleep(0.3)
        proc.send_signal(sig)
        try:
            got = proc.wait(timeout=HANG_SEC)
        except subprocess.TimeoutExpired:
            pytest.fail(f"the launcher was still running {HANG_SEC}s after "
                        f"{sig.name}: its trap waits for the run to finish"
                        + _where_it_waits(w))
        assert got == rc, got
        calls = (w["world"] / "nerdctl.calls").read_text().splitlines()
        assert f"--namespace leerie kill {w['cid']}" in calls, calls
        # The container and its client are gone, not left behind.
        assert container not in marked_pids(w["mark"])
        assert marked_pids(w["mark"]) == []
        # The EXIT trap ran after the signal trap: the cidfile is removed.
        assert not list(w["state"].glob(".cidfile-*"))
    finally:
        reap(w["mark"])


def test_a_signal_in_the_created_window_stops_the_run_promptly(
        tmp_path: Path):
    w = make_world(tmp_path)
    state = w["world"] / "container.state"
    try:
        proc = launch(w, ["--no-push", "a task"],
                      env_extra={"STUB_RUN_SECONDS": CONTAINER_SECONDS,
                                 "STUB_CREATED_SECONDS": CONTAINER_SECONDS},
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while not state.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, "launcher exited before the run"
            time.sleep(0.05)
        assert published(state).strip() == "created"
        assert "nerdctl" in describe_marked(w["mark"])
        proc.send_signal(signal.SIGTERM)
        try:
            got = proc.wait(timeout=HANG_SEC)
        except subprocess.TimeoutExpired:
            pytest.fail("the launcher waited for the run after a TERM in "
                        "the created window" + _where_it_waits(w))
        assert got == 143, got
        # The client was stopped before it started the container: none is
        # left that would start it when its window ends.
        assert "nerdctl" not in describe_marked(w["mark"])
        assert published(state).strip() == "created"
        assert not (w["world"] / "container.pid").exists()
    finally:
        reap(w["mark"])
