"""Tests for the orchestrator memory sampler.

The `_loop_watch` thread writes one ndjson line per ~30s
(`MEMORY_SAMPLE_SEC`) to `.leerie/runs/<run-id>/memory.ndjson` while
_orchestrate() is alive — a thread, so the samples go on through a stalled
event loop (DESIGN §14 *A stopped event loop is recorded from outside it*).
Each line records RSS, current phase, worker count, open FDs, and thread
count — the four axes we need to tell "natural heavy run" from "real
orchestrator leak."

The contract these tests pin:

- `_collect_memory_sample` returns the documented keys with sensible
  types (positive RSS, current phase from st.data, worker_count
  defaulted, open_fds/thread_count never None).
- `_loop_watch` writes valid ndjson at the configured interval to
  `memory.ndjson` under the run dir.
- Stopping the watch writes a final sample line.
- A failure inside `_collect_memory_sample` does not kill the watch
  or the orchestrator — telemetry that crashes its host is worse than
  no telemetry.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.model_time import HANG_SEC, auntil


def _make_st(tmp_path: Path, phase: str = "phase 2: planning",
             worker_count: int = 3) -> SimpleNamespace:
    """A minimal State stand-in. `_loop_watch` only reads `run_dir`
    and the `current_phase` / `worker_count` keys on `data`; a
    SimpleNamespace mirrors that surface without dragging in the full
    State machinery (atomic save, lock, etc.)."""
    run_dir = tmp_path / "runs" / "test-run"
    run_dir.mkdir(parents=True)
    return SimpleNamespace(
        run_dir=run_dir,
        data={"current_phase": phase, "worker_count": worker_count},
    )


def _watch(leerie, st, *, sample_sec: float, during) -> None:
    """Run the real `_loop_watch` thread beside a live event loop for as long
    as `during(st)` (a coroutine function) runs, then stop and join it."""
    async def run() -> None:
        stop = threading.Event()
        t = threading.Thread(
            target=leerie._loop_watch, daemon=True,
            args=(st, asyncio.get_running_loop(), threading.current_thread(),
                  stop),
            kwargs={"sample_sec": sample_sec, "ping_sec": 0.01,
                    "stall_sec": 30.0})
        t.start()
        try:
            await during(st)
        finally:
            stop.set()
            t.join()
    asyncio.run(run())


def _samples(run_dir: Path) -> list[str]:
    p = run_dir / "memory.ndjson"
    return p.read_text().splitlines() if p.exists() else []


def _sleep(sec: float):
    async def during(_st) -> None:
        await asyncio.sleep(sec)
    return during


def test_collect_returns_expected_keys(leerie, tmp_path):
    st = _make_st(tmp_path)
    sample = leerie._collect_memory_sample(st)
    assert set(sample.keys()) == {
        "ts", "rss_kb", "phase", "worker_count", "open_fds", "thread_count",
    }
    assert sample["phase"] == "phase 2: planning"
    assert sample["worker_count"] == 3
    # RSS should be positive on any real OS where the test runs (the
    # value's KB-vs-bytes interpretation differs by platform, but
    # ru_maxrss is always > 0 for a live process).
    assert sample["rss_kb"] > 0
    # open_fds may be -1 on platforms without /proc (e.g. macOS host),
    # but thread_count is always >= 1 via threading.active_count().
    assert sample["thread_count"] >= 1


def test_collect_defaults_when_state_keys_missing(leerie, tmp_path):
    """If `current_phase` / `worker_count` are absent the collector
    falls back to documented sentinels rather than KeyError-ing."""
    run_dir = tmp_path / "runs" / "bare"
    run_dir.mkdir(parents=True)
    st = SimpleNamespace(run_dir=run_dir, data={})
    sample = leerie._collect_memory_sample(st)
    assert sample["phase"] == "<unknown>"
    assert sample["worker_count"] == 0


def test_sampler_writes_ndjson_lines(leerie, tmp_path):
    """Valid-JSON lines in memory.ndjson: the first at once, the next at a
    tick, and the stop sample."""
    st = _make_st(tmp_path)

    async def during(st) -> None:
        await auntil(lambda: len(_samples(st.run_dir)) >= 2)
    _watch(leerie, st, sample_sec=0.05, during=during)
    lines = (st.run_dir / "memory.ndjson").read_text().splitlines()
    for line in lines:
        obj = json.loads(line)
        assert "rss_kb" in obj and "phase" in obj
    assert len(lines) >= 3


def test_stop_writes_final_sample(leerie, tmp_path):
    """Stopping the watch writes one final sample, so we capture state at
    orchestrator exit."""
    st = _make_st(tmp_path, phase="phase 6: finalize", worker_count=11)

    async def during(st) -> None:
        await auntil(lambda: _samples(st.run_dir))
        st.data["current_phase"] = "phase 7: done"

    # No tick comes before the stop: the stop sample is the second line and
    # sees the later phase.
    _watch(leerie, st, sample_sec=10 * HANG_SEC, during=during)
    samples = [json.loads(l) for l
               in (st.run_dir / "memory.ndjson").read_text().splitlines()]
    assert [x["phase"] for x in samples] == ["phase 6: finalize",
                                             "phase 7: done"]
    assert samples[-1]["worker_count"] == 11


def test_collector_exception_does_not_kill_sampler(leerie, tmp_path,
                                                   monkeypatch):
    """If `_collect_memory_sample` raises, the watch swallows it and keeps
    looping. The orchestrator must not be taken down by a telemetry-side
    bug: the watch still stops cleanly when asked."""
    st = _make_st(tmp_path)

    def boom(_st):
        raise RuntimeError("synthetic collector failure")

    monkeypatch.setattr(leerie, "_collect_memory_sample", boom)
    _watch(leerie, st, sample_sec=0.02, during=_sleep(0.08))
    # memory.ndjson was never created (every collect failed before the write).
    assert not (st.run_dir / "memory.ndjson").exists()


def test_sampler_follows_run_dir_rename(leerie, tmp_path):
    """Regression: the sampler must re-resolve `st.run_dir` on every tick.
    Capturing the path once outside the loop silently strands every sample
    after a run-dir rename (e.g. external move), because the old directory
    no longer exists and `open("a")` raises FileNotFoundError (which the
    sampler swallows).

    The original sampler ship (`2df0eb6`) had this bug; it surfaced as a
    46-minute run with only 3 memory.ndjson lines, all written before the
    rename. Pin the contract so a future refactor doesn't recapture the
    path."""
    original = tmp_path / "runs" / "aaaaaa1234567890"
    original.mkdir(parents=True)
    final = tmp_path / "runs" / "feat-final-abc123"
    st = SimpleNamespace(
        run_dir=original,
        data={"current_phase": "phase 1: classify", "worker_count": 1},
    )
    seen: dict = {}

    async def during(st) -> None:
        seen["pre"] = len(await auntil(lambda: _samples(original)))
        os.rename(original, final)
        st.run_dir = final
        # Two more: one may have been on its way at the rename.
        await auntil(lambda: len(_samples(final)) >= seen["pre"] + 2)

    _watch(leerie, st, sample_sec=0.03, during=during)
    samples = (final / "memory.ndjson").read_text().splitlines()
    assert len(samples) > seen["pre"], (
        f"sampler stranded after run-dir rename: {seen['pre']} sample(s) "
        f"at rename time, {len(samples)} sample(s) after. No "
        "post-rename writes landed — the sampler likely captured "
        "st.run_dir outside the loop instead of re-resolving each tick.")
