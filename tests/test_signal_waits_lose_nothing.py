"""A child that waits for a signal says it waits only once a signal it takes
can no longer be lost (docs/TESTING.md *A handshake announces only what is
already true*; #1434).

#1434: the slow stand-in of tests/test_stopped_run_keeps_failures.py made its
`.running` marker and then called `time.sleep(600)`; the test interrupts the
run the moment the marker appears. CPython's handler only sets a flag, read
at the next bytecode or when a blocking call returns with EINTR, so an
interrupt taken after that read and before the sleep blocked woke nothing:
the stand-in slept its 600 s while leerie waited out its interrupt grace, and
CI's per-test bound ended the test (1 run in about 2,200 here under load).

The probe makes that moment certain: a thread of the child waits until the
child has announced and its main thread is blocked in its wait (not waiting
for the GIL), then takes the signal as CPython's handler does
(`_thread.interrupt_main`: the flag and the wakeup fd, no blocking call
woken). A wait through `tests/handshake.py`'s `signal_wait`
returns from it; a sleep does not.
"""
from __future__ import annotations

import ast
import os
import signal
import subprocess
import sys
from pathlib import Path

from tests.handshake import signal_wait
from tests.model_time import HANG_SEC, until
from tests.test_stopped_run_keeps_failures import SLOW_TEST

TESTS = Path(__file__).resolve().parent

# Appended to a child's source: once `MARK` exists and the main thread is
# blocked in its wait, the signal `SIGNUM` is taken the way its handler takes
# it. Blocked in its wait, not merely asleep: a thread waiting for the GIL
# sleeps too (wchan `futex_*`, or `0` in passing), and a signal taken there
# is read as it gets the GIL, before any wait. So the kernel's wait channel
# names neither, on two reads in a row.
_TAKE_WHEN_BLOCKED = '''
import _thread, os, threading, time
_main = threading.get_native_id()
def _waiting():
    task = f"/proc/self/task/{_main}"
    state = open(f"{task}/stat").read().rsplit(")", 1)[1].split()[0]
    wchan = open(f"{task}/wchan").read()
    return state == "S" and wchan != "0" and "futex" not in wchan
def _take():
    while not os.path.exists(os.environ["MARK"]):
        time.sleep(0.01)
    seen = 0
    while seen < 2:
        seen = seen + 1 if _waiting() else 0
        time.sleep(0.01)
    _thread.interrupt_main(int(os.environ["SIGNUM"]))
threading.Thread(target=_take, daemon=True).start()
'''


def _child(source: str, env: dict[str, str]) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-I", "-c", source],
                            env={**os.environ, **env},
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def test_the_slow_stand_in_ends_on_an_interrupt_taken_before_it_blocks(
        tmp_path):
    """The stand-in's own source: an interrupt taken however early after
    its marker ends it, with the KeyboardInterrupt a runner writes its
    report on."""
    flag = tmp_path / "slow.flag"
    flag.write_text("")
    p = _child(SLOW_TEST + _TAKE_WHEN_BLOCKED + "test_slow()\n",
               {"SLOW_FLAG": str(flag), "MARK": f"{flag}.running",
                "SIGNUM": str(int(signal.SIGINT))})
    try:
        assert p.wait(HANG_SEC) == -signal.SIGINT
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_a_signal_wait_runs_each_handler_and_keeps_waiting(tmp_path):
    """A handler that returns runs, and the child goes on waiting: what a
    test asserting a signal did or did not arrive needs."""
    hit, mark = tmp_path / "handled", tmp_path / "waiting"
    handler = ("import signal\n"
               "def got(*_):\n"
               f"    open({str(hit)!r}, 'w').close()\n"
               "signal.signal(signal.SIGUSR1, got)\n")
    p = _child(handler + _TAKE_WHEN_BLOCKED
               + signal_wait(f"open({str(mark)!r}, 'w').close()"),
               {"MARK": str(mark), "SIGNUM": str(int(signal.SIGUSR1))})
    try:
        until(hit.exists)
        assert p.poll() is None
    finally:
        p.kill()
        p.wait()


def _strings(tree: ast.AST):
    """Each string literal, an f-string's literal parts joined."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            yield n.lineno, n.value
        elif isinstance(n, ast.JoinedStr):
            yield n.lineno, "".join(v.value for v in n.values
                                    if isinstance(v, ast.Constant))


def test_no_child_that_handles_a_signal_sleeps_for_it():
    """A child program a test writes that installs a signal handler waits
    for the signal through `signal_wait`, never `time.sleep` or
    `signal.pause`. A child relying on the default KeyboardInterrupt cannot
    be told by reading from one SIGKILLed out of a sleep; the stand-in a
    test interrupts at its announcement is held above."""
    bad = [f"{f.relative_to(TESTS)}:{line}"
           for f in sorted(TESTS.rglob("*.py"))
           for line, s in _strings(ast.parse(f.read_text()))
           if "signal.signal(" in s
           and ("time.sleep(" in s or "signal.pause(" in s)]
    assert not bad, (
        "a child that handles a signal waits for it through "
        "tests/handshake.py's `signal_wait` (a signal taken just before a "
        "sleep blocks is lost; #1434):\n" + "\n".join(bad))
