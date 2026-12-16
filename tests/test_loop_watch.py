"""A stopped event loop is recorded from outside it (DESIGN §14).

`_loop_watch` is a thread beside the orchestrator's event loop. These tests
stop a real loop in a real blocking call — a `flock` another process holds,
the shape of a host-wide lock — and read what the thread wrote:

- one `start` record while the loop is still stopped, naming the blocking
  frame and the loop thread's kernel state, and one `end` record with the
  stall's length once the loop answers;
- a run log line at each end;
- memory samples that go on through the stall;
- the loop's own running total (`_loop_stalled_sec`), which each worker call
  record carries as `loop_stall_sec`;
- the run report's total.

A healthy loop writes no stall record.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import state_root_of
from tests.model_time import HANG_SEC

STALL = 2.0      # the watch's threshold in these tests
PING = 0.02
AFTER = 0.6      # the lock is let go this long after `held_lock`'s wait
SAMPLES = 3      # memory samples the watch takes while the loop is stopped


@pytest.fixture(autouse=True)
def _a_run_of_its_own(request, monkeypatch):
    """The watch reads the process's own totals: how long its loop stood
    still and since when its run log is silent. Neither is an earlier
    test's, however long this session has taken."""
    if "leerie" in request.fixturenames:
        leerie = request.getfixturevalue("leerie")
        monkeypatch.setattr(leerie, "_LOOP_STALLED_SEC", 0.0)
        monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic())


def _st(tmp_path: Path) -> SimpleNamespace:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return SimpleNamespace(run_dir=run_dir,
                           data={"current_phase": "phase 5: execute",
                                 "worker_count": 1})


def _records(st, name: str) -> list[dict]:
    p = st.run_dir / name
    return [json.loads(l) for l in p.read_text().splitlines()] \
        if p.exists() else []


def _hold_the_loop_in_a_lock(lock: Path) -> None:
    """A synchronous wait on the event loop: a `flock` another process
    holds."""
    with open(lock) as f:
        fcntl.flock(f, fcntl.LOCK_EX)


def _watched(leerie, st, during, stall_sec: float = STALL) -> None:
    async def run() -> None:
        stop = threading.Event()
        t = threading.Thread(
            target=leerie._loop_watch, daemon=True,
            args=(st, asyncio.get_running_loop(), threading.current_thread(),
                  stop),
            kwargs={"stall_sec": stall_sec, "ping_sec": PING,
                    "sample_sec": 0.2})
        t.start()
        try:
            await asyncio.sleep(0.1)
            await during()
            await asyncio.sleep(0.2)
        finally:
            stop.set()
            t.join()
    asyncio.run(run())


@pytest.fixture
def held_lock(tmp_path):
    """A lock file another process holds until AFTER seconds after the watch
    of `_st(tmp_path)`'s run wrote a stall down and then took SAMPLES memory
    samples: what the watch does in a stall still going on is there to read
    however late it got its turn."""
    lock = tmp_path / "host.lock"
    lock.write_text("")
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, sys, time\n"
         "f = open(sys.argv[1])\n"
         "fcntl.flock(f, fcntl.LOCK_EX)\n"
         "print('held', flush=True)\n"
         "sys.stdin.read()\n", str(lock)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    run = SimpleNamespace(run_dir=tmp_path / "run")

    def let_go() -> None:
        deadline = time.monotonic() + HANG_SEC

        def until(name: str, count: int) -> None:
            while (len(_records(run, name)) < count
                   and time.monotonic() < deadline):
                time.sleep(0.02)
        until("stalls.ndjson", 1)
        until("memory.ndjson", len(_records(run, "memory.ndjson")) + SAMPLES)
        time.sleep(AFTER)
        holder.stdin.close()
    threading.Thread(target=let_go, daemon=True).start()
    try:
        yield lock
    finally:
        holder.wait(timeout=2 * HANG_SEC)


def test_a_loop_stopped_in_a_lock_is_recorded_naming_the_call(
        leerie, tmp_path, monkeypatch, held_lock):
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lines.append)
    st = _st(tmp_path)

    async def during() -> None:
        _hold_the_loop_in_a_lock(held_lock)

    t0, at = time.time(), time.monotonic()
    _watched(leerie, st, during)
    watched_sec = time.monotonic() - at

    recs = _records(st, "stalls.ndjson")
    assert [r["event"] for r in recs] == ["start", "end"]
    start, end = recs
    assert start["stall"] == end["stall"] == 1
    # Seen while it lasted: the blocking call is named, not just timed.
    assert start["frame"].startswith("_hold_the_loop_in_a_lock (")
    assert any(" in _hold_the_loop_in_a_lock" in f for f in start["stack"])
    assert start["main_thread"]["state"] == "S"   # asleep in the kernel
    assert start["phase"] == "phase 5: execute"
    assert STALL <= start["blocked_sec"]
    # The end has the whole length, the time the lock was held on after the
    # start's record included (each is rounded to 0.1 s); the process was
    # blocked, not busy.
    assert (start["blocked_sec"] + AFTER - 0.1 <= end["blocked_sec"]
            <= watched_sec + 0.1)
    assert end["cpu_sec"] < end["blocked_sec"] / 2
    assert 0 <= end["watcher_lag_sec"] < end["blocked_sec"]
    # The loop's own total took the stall before anything resumed.
    assert leerie._loop_stalled_sec() == pytest.approx(end["blocked_sec"],
                                                       abs=0.15)
    # One log line at each end.
    assert [l.split(" ")[3] for l in lines] == ["blocked", "resumed"]
    assert "_hold_the_loop_in_a_lock" in lines[0]
    assert "_hold_the_loop_in_a_lock" in lines[1]
    # Memory samples went on while the loop was stopped.
    during_stall = [
        s for s in _records(st, "memory.ndjson")
        if t0 + 0.2 < datetime.fromisoformat(s["ts"]).timestamp()
        < t0 + 0.1 + end["blocked_sec"]]
    assert len(during_stall) >= SAMPLES


def test_a_stall_the_run_stops_right_after_still_gets_its_records(
        leerie, tmp_path, monkeypatch):
    """The loop comes out of a stall and `_orchestrate`'s finally stops the
    watch before its next tick: the stopping pass settles the answer already
    in, so the stall — unseen while it lasted, the watch asleep — still gets
    both records."""
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lines.append)
    st = _st(tmp_path)

    at = time.monotonic()
    _session_with_one_stall(leerie, st, 1.0)
    session_sec = time.monotonic() - at
    recs = _records(st, "stalls.ndjson")
    assert [r["event"] for r in recs] == ["start", "end"]
    start, end = recs
    assert (start["frame"], start["stack"], start["main_thread"]) == (
        None, None, None)
    assert 1.0 <= end["blocked_sec"] <= session_sec + 0.1
    assert leerie._loop_stalled_sec() == pytest.approx(end["blocked_sec"],
                                                       abs=0.15)
    assert lines[0].startswith("orchestrator event loop was blocked ")
    assert lines[0].endswith(", unseen while it lasted")
    assert lines[1].startswith("orchestrator event loop resumed after ")
    assert "blocked in" not in lines[1]


def test_a_live_loop_writes_no_stall(leerie, tmp_path, monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lines.append)
    st = _st(tmp_path)

    async def during() -> None:
        for _ in range(20):
            time.sleep(STALL / 40)     # short holds, far under the threshold
            await asyncio.sleep(0)

    _watched(leerie, st, during, stall_sec=HANG_SEC)
    assert (st.run_dir / "stalls.ndjson").read_text() == ""
    assert lines == []
    assert leerie._loop_stalled_sec() == 0.0


def test_each_worker_call_carries_the_stall_it_ran_through(
        leerie, tmp_path, monkeypatch):
    """`claude_p` records, per attempt, the seconds the loop stood still
    while it ran: one attempt whose own wait stopped the loop, one that holds
    nothing of its own (leerie's synchronous preparation may still stall
    it, and is then rightly recorded)."""
    monkeypatch.setattr(leerie, "log", lambda *_: None)
    monkeypatch.setattr(leerie.State, "bump_workers", lambda self, caps: None)
    envelope = {"type": "result", "subtype": "success", "num_turns": 1,
                "total_cost_usd": 0.0, "is_error": False,
                "terminal_reason": "completed", "result": '{"ok": true}',
                "structured_output": {"ok": True},
                "usage": {"input_tokens": 1, "output_tokens": 1}}
    holds = iter([2.0, 0.0])

    async def stub_invoke(*_a, **_k):
        time.sleep(next(holds))        # the loop stops for this long
        return envelope

    monkeypatch.setattr(leerie, "_invoke", stub_invoke)
    run_dir = tmp_path / "runs" / "r"
    run_dir.mkdir(parents=True)
    st = leerie.State.__new__(leerie.State)
    st.repo_root = "/leerie-test-user-repo"
    st.run_id = "r"
    st.leerie_root = state_root_of(run_dir)
    st.run_dir = run_dir
    st.path = run_dir / "state.json"
    st.data = {"telemetry": {"calls": 0, "cost_usd": 0.0, "input_tokens": 0,
                             "output_tokens": 0}, "verbosity": "quiet"}
    st.path.write_text("{}")

    async def during() -> None:
        for sid in ("w-1", "w-2"):
            await leerie.claude_p(
                user_prompt="x", system_prompt="y", schema_key="classifier",
                cwd=str(run_dir), allowed_tools="Read", max_turns=1,
                autonomous=False, caps={"worker_timeout_sec": 60,
                                        "max_total_workers": 9},
                st=st, model="sonnet", sid=sid)

    _watched(leerie, st, during, stall_sec=1.0)
    calls = _records(st, "calls.ndjson")
    assert len(calls) == 2
    # The first attempt ran through its own 2 s hold (plus whatever
    # synchronous work of claude_p's ran with it). The second held nothing
    # of its own, so it carries at most leerie's own synchronous stretches —
    # whatever the watch recorded, never the first attempt's stall.
    assert calls[0]["loop_stall_sec"] >= 2.0
    assert calls[1]["loop_stall_sec"] < 2.0
    ends = [r["blocked_sec"] for r in _records(st, "stalls.ndjson")
            if r["event"] == "end"]
    assert sum(c["loop_stall_sec"] for c in calls) == pytest.approx(
        sum(ends), abs=0.25)


def _session_with_one_stall(leerie, st, hold: float) -> None:
    """One invocation's watch over a loop held from before the watch's first
    question until `hold` s after it, then stopped at once."""
    async def run() -> None:
        loop, stop, asked = (asyncio.get_running_loop(), threading.Event(),
                             threading.Event())
        answer_soon = loop.call_soon_threadsafe

        def ask(*a, **k):
            asked.set()
            return answer_soon(*a, **k)
        loop.call_soon_threadsafe = ask
        t = threading.Thread(
            target=leerie._loop_watch, daemon=True,
            args=(st, loop, threading.current_thread(), stop),
            # The watch sleeps far past the stall: it never sees it live.
            kwargs={"stall_sec": 0.3, "ping_sec": 2 * HANG_SEC,
                    "sample_sec": 2 * HANG_SEC})
        t.start()
        assert asked.wait(HANG_SEC)
        time.sleep(hold)
        await asyncio.sleep(0)        # the answer runs
        stop.set()                    # ...and the run stops at once
        t.join()
    asyncio.run(run())


def test_a_resumed_run_numbers_its_stalls_after_the_earlier_ones(
        leerie, tmp_path, monkeypatch):
    """Two invocations of one run append to one stream: the second's stall is
    stall 2, so the report counts both rather than merging them."""
    monkeypatch.setattr(leerie, "log", lambda *_: None)
    st = _st(tmp_path)
    _session_with_one_stall(leerie, st, 0.6)
    _session_with_one_stall(leerie, st, 1.0)
    recs = _records(st, "stalls.ndjson")
    assert [(r["event"], r["stall"]) for r in recs] == [
        ("start", 1), ("end", 1), ("start", 2), ("end", 2)]
    report = leerie._derive_run_report(st.run_dir)["loop_stalls"]
    assert report["stalls"] == 2
    assert report["blocked_sec"] == pytest.approx(
        recs[1]["blocked_sec"] + recs[3]["blocked_sec"], abs=0.05)
    assert report["blocked_sec"] >= 1.3


def test_the_report_totals_the_stalls(leerie, tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    assert leerie._derive_run_report(run_dir)["loop_stalls"] == "absent"
    (run_dir / "stalls.ndjson").write_text("")
    assert leerie._derive_run_report(run_dir)["loop_stalls"] == {
        "stalls": 0, "blocked_sec": 0.0}
    (run_dir / "stalls.ndjson").write_text("".join(json.dumps(r) + "\n" for r in [
        {"event": "start", "stall": 1, "blocked_sec": 60.2},
        {"event": "end", "stall": 1, "blocked_sec": 1285.4},
        {"event": "start", "stall": 2, "blocked_sec": 61.0},
        {"event": "end", "stall": 2, "blocked_sec": 70.0},
        # the run died in its third stall: the start alone still counts
        {"event": "start", "stall": 3, "blocked_sec": 64.5},
    ]))
    report = leerie._derive_run_report(run_dir)
    assert report["loop_stalls"] == {"stalls": 3, "blocked_sec": 1419.9}
    assert report["streams"]["loop_stalls"] == 5
