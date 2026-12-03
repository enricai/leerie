"""The re-drive budget is charged worker time, not wall time (DESIGN §13
*The re-drive budget is worker time, not wall time*; #604).

`redrive_spent_sec` used to be charged the wall time of each re-drive
window, so the measurements leerie runs around a round and its waits for the
execution lock spent the budget meant for fixing rounds: in four measured
runs the delivery re-drive's charged window had no worker running for 69–82%
of it, and one stopped on its budget with fixable items open. These tests
drive the real paths — `_invoke` (only the process boundary mocked), the
wave-end re-drive round, `phase_execute`'s in-settle clock and a delivery
re-drive group — with a slow measurement and a short worker, and assert the
charged value.
"""
from __future__ import annotations

import asyncio
import json
import time

from tests.test_delivery_redrive import World
from tests.test_redrive_budget import _mock_st, _settle_script, patched  # noqa: F401


class _SlowStream:
    """A worker's stdout: each line after `delay` seconds, then EOF."""

    def __init__(self, lines: list[str], delay: float):
        self._lines = [(x + "\n").encode() for x in lines]
        self._delay = delay

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._lines:
            raise StopAsyncIteration
        await asyncio.sleep(self._delay)
        return self._lines.pop(0)

    async def read(self, n: int = -1) -> bytes:
        return b""


class _Proc:
    def __init__(self, lines: list[str], delay: float):
        self.stdout = _SlowStream(lines, delay)
        self.stderr = _SlowStream([], 0)
        self.returncode = 0
        # Unowned, so a kill on a failure path finds nothing
        # (tests/test_invoke_streaming.py's `_MockProc`).
        self.pid = 999_999_999

    def kill(self):
        pass

    async def wait(self):
        return 0


_RESULT = json.dumps({"type": "result", "subtype": "success", "num_turns": 1,
                      "structured_output": {"ok": True}, "is_error": False})


def test_invoke_counts_its_process_never_its_wait_for_the_lock(
        leerie, tmp_path, monkeypatch):
    """A real `_invoke` that waits 1.0 s for the execution lock (a held-out
    evaluation holds it) and whose process then runs 0.4 s is 0.4 s of
    worker time on the scope's clock and on the root clock — not 1.4 s."""
    cd = tmp_path / ".leerie"
    (cd / "logs").mkdir(parents=True)
    spawned: dict[str, float] = {}

    async def spawn(*cmd, **kw):
        spawned["at"] = time.monotonic()
        return _Proc([_RESULT], 0.4)
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)

    async def main():
        async def evaluation():
            async with leerie._exec_lock().exclusive():
                await asyncio.sleep(1.0)
        held = asyncio.ensure_future(evaluation())
        await asyncio.sleep(0.05)
        root0 = leerie._worker_seconds()
        t0 = time.monotonic()
        with leerie._worker_clock() as clock:
            out = await leerie._invoke(
                ["claude", "-p", "x"], cwd=str(tmp_path), timeout=60,
                sid="w1", leerie_dir=cd, verbosity="quiet",
                grants=leerie.WorkerGrants(("/",), ()))
        wall = time.monotonic() - t0
        waited = spawned["at"] - t0
        await held
        scoped = clock.seconds()
        root = leerie._worker_seconds() - root0
        await asyncio.sleep(0.3)
        return out, scoped, root, wall, waited, clock.seconds()
    out, scoped, root, wall, waited, later = asyncio.run(main())
    assert out["structured_output"] == {"ok": True}
    assert waited >= 0.9                     # it did wait for the lock
    assert wall >= 1.3
    # The process (plus its teardown under load), never the 1.0 s wait.
    assert 0.4 <= scoped < 1.25
    assert abs(root - scoped) < 0.05
    # The session ended with the process: nothing keeps ticking.
    assert later == scoped


def test_overlapping_workers_count_once(leerie):
    """Two workers of one window running at once charge their union."""
    async def worker(start: float, length: float):
        await asyncio.sleep(start)
        with leerie._worker_session():
            await asyncio.sleep(length)

    async def main():
        with leerie._worker_clock() as clock:
            await asyncio.gather(worker(0.0, 0.5), worker(0.2, 0.5))
            await asyncio.sleep(0.5)         # a measurement after them
        return clock.seconds()
    got = asyncio.run(main())
    assert 0.7 <= got < 1.0                  # union 0.7, not 1.0 nor 1.7


def test_in_settle_redrive_is_charged_its_own_workers_only(
        patched, monkeypatch, tmp_path):
    """`phase_execute`'s settle of `a` opens its in-settle re-drive clock,
    measures for 1.0 s and runs a 0.2 s worker, while its sibling `b` runs
    a 0.8 s worker in the same window: the wave is charged `a`'s 0.2 s —
    neither its 1.2 s of wall time nor `b`'s worker."""
    leerie = patched
    st = _mock_st([["a", "b"]])
    calls = _settle_script(leerie, monkeypatch,
                           {"a": ["complete"], "b": ["complete"]})
    scripted = leerie._settle_subtask

    async def settle(sid, leerie_dir, caps, st_, models, efforts,
                     redrive_note=None):
        if sid == "a":
            leerie._open_redrive_clock(st_, "a")
            await asyncio.sleep(1.0)                 # measurement
            with leerie._worker_session():
                await asyncio.sleep(0.2)             # a's re-driven worker
        else:
            await asyncio.sleep(0.1)
            with leerie._worker_session():
                await asyncio.sleep(0.8)             # the sibling's worker
        return await scripted(sid, leerie_dir, caps, st_, models, efforts,
                              redrive_note=redrive_note)
    monkeypatch.setattr(leerie, "_settle_subtask", settle)
    asyncio.run(leerie.phase_execute(tmp_path, st, dict(leerie.DEFAULT_CAPS),
                                     {}, {}))
    assert sorted(c[0] for c in calls) == ["a", "b"]
    # a's worker only: wall time would be >= 1.2, the union with b 1.0.
    assert 0.2 <= st.data["redrive_spent_sec"] < 0.9


def test_delivery_redrive_group_is_charged_its_worker_not_its_measurements(
        leerie, tmp_path, monkeypatch):
    """A delivery re-drive group whose every set measurement takes 1.0 s and
    whose implementer runs 0.2 s is charged the 0.2 s."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    measure = leerie._evaluate_acceptance_sets
    implementer = leerie.claude_p

    async def slow_measure(*a, **k):
        await asyncio.sleep(1.0)
        return await measure(*a, **k)

    async def session(**kw):
        with leerie._worker_session():
            await asyncio.sleep(0.2)
            return await implementer(**kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", slow_measure)
    monkeypatch.setattr(leerie, "claude_p", session)
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert rec["done"] and len(w.calls) == 1
    assert w.st.data["acceptance"]["gate"]["final"][0]["passed"]
    # The worker only: the group's measurements alone take >= 1.0 s.
    assert 0.2 <= w.st.data["redrive_spent_sec"] < 1.0
