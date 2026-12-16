"""`LEERIE_PROGRESS_INTERVAL_S` paces the "still streaming" heartbeat a long
Fly transfer prints (`scripts/remote/_log.sh` `_seed_progress_bg`;
IMPLEMENTATION §2½: "Set to `0` to suppress. Unset → default `10`").

The heartbeat writes to the controlling terminal (it re-opens stderr on
`/dev/tty`, so a captured pipe is never held open), so it runs here under a
pseudo-terminal that is the shell's controlling terminal, and the
terminal's output is what is read.
"""
from __future__ import annotations

import fcntl
import os
import re
import select
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest

from tests.model_time import HANG_SEC

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="TIOCSCTTY on a fresh session")

LOG_SH = Path(__file__).resolve().parent.parent / "scripts" / "remote" / "_log.sh"
RUN_FOR_S = 2.6


def _terminal_output(interval: str | None) -> str:
    """What the terminal shows while the heartbeat runs RUN_FOR_S seconds
    with `LEERIE_PROGRESS_INTERVAL_S` set to `interval` (None: unset)."""
    master, slave = os.openpty()

    def own_terminal() -> None:
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
    env = {k: v for k, v in os.environ.items()
           if k != "LEERIE_PROGRESS_INTERVAL_S"}
    if interval is not None:
        env["LEERIE_PROGRESS_INTERVAL_S"] = interval
    script = (f'. "{LOG_SH}"; _seed_progress_bg seed_repo & hb=$!; '
              f'sleep {RUN_FOR_S}; kill "$hb" 2>/dev/null; '
              'wait "$hb" 2>/dev/null; echo END')
    p = subprocess.Popen(["bash", "-c", script], stdin=slave, stdout=slave,
                         stderr=slave, preexec_fn=own_terminal, env=env)
    os.close(slave)
    out = b""
    deadline = time.monotonic() + HANG_SEC
    try:
        while time.monotonic() < deadline and b"END" not in out:
            ready, _, _ = select.select([master], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=HANG_SEC)
        os.close(master)
    text = out.decode(errors="replace")
    assert "END" in text, text
    return text


def _beats(text: str) -> list[int]:
    return [int(s) for s in re.findall(
        r"seed_repo: still streaming \((\d+)s elapsed\)", text)]


def test_the_interval_paces_the_heartbeat():
    """A beat a second: the first within its first two seconds, each later
    one later (a loaded host may drop the last beat, never add one)."""
    beats = _beats(_terminal_output("1"))
    assert beats and beats[0] in (1, 2), beats
    assert beats == sorted(set(beats)) and len(beats) <= 3, beats


@pytest.mark.parametrize("interval", ["0", None])
def test_zero_suppresses_it_and_unset_waits_the_default(interval):
    """`0` prints nothing at all; unset waits the default ten seconds, so
    nothing within this run's span either."""
    assert _beats(_terminal_output(interval)) == []
