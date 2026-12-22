"""Regression test for the teardown of `_orchestrate()`'s companions.

`_orchestrate()` runs `_run_phases` inside the blocks that start and end its
companions (DESIGN §14 *A companion is started by the block whose exit ends
it*): `_loop_watching` (the `_loop_watch` thread), `_owned_tasks` (the
`_zombie_reaper` task) and — when `--dangerously-force-strict-output` is
active — `_strict_output_proxy(run=True)` (a `_StrictOutputProxy`). Every
exit of those blocks stops and joins the thread, cancels and awaits the task,
and calls the proxy's `stop()` (`_pool.shutdown(wait=False,
cancel_futures=True)`); a `die()` at the proxy's start included (#1433).
Nothing previously exercised this under an
adversarial slow-coroutine condition — a `while
True: await asyncio.sleep(interval)` background task that swallowed
`asyncio.CancelledError` (e.g. via a bare `except:` or `except
BaseException:`) would hang `_orchestrate()` forever on every run, and no
test would catch it.

The real background coroutine is replaced with a test double that sleeps
9999 s on the model clock (`tests/model_time.py`), and the teardown must take
none of it: a sleep awaited to its end moves the clock.
"""
from __future__ import annotations

import asyncio
import contextlib
import signal
import threading
from types import SimpleNamespace

import pytest

from tests.model_time import HANG_SEC

# The backstop of a hang in real time (a thread never joined, a cancellation
# swallowed for ever) is a SIGALRM -- deliberately NOT `asyncio.wait_for`.
# The reaper's block ends it through `_end_tasks`, which waits for the task
# to end however often its caller is cancelled meanwhile
# (`_finish_despite_cancel`); if the task's own cancellation handling is
# broken (swallows CancelledError and keeps sleeping -- exactly the
# regression class this file guards against), `asyncio.wait_for`'s own
# cancellation of the outer `_orchestrate()` task is held there too, so
# `asyncio.run(asyncio.wait_for(...))` hangs right along with the bug it was
# meant to catch. A `SIGALRM` fires at the interpreter level, independent
# of asyncio task cancellation, so it cannot be defeated by the same defect.
_HARD_TIMEOUT_SEC = int(HANG_SEC)


@contextlib.contextmanager
def _hard_timeout(seconds: int):
    def _on_alarm(_signum, _frame):
        raise TimeoutError(f"hard SIGALRM timeout after {seconds}s")

    previous = signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def _make_slow_forever(entered: list):
    """Builds a stand-in for `_zombie_reaper`: sleeps
    for hours, so only a real `.cancel()` + await lets `_orchestrate()`
    return in time. Appends to `entered` right before the first sleep so the
    caller can assert the double actually started running (and was caught
    mid-sleep) rather than being cancelled before the event loop ever gave it
    a turn -- a task cancelled pre-start "succeeds" trivially regardless of
    its cancellation handling, which would make the assertion below vacuous."""
    async def _slow_forever(*_a, **_k) -> None:
        while True:
            entered.append(1)
            await asyncio.sleep(9999)
    return _slow_forever


def _args(**overrides) -> SimpleNamespace:
    base = dict(dangerously_force_strict_output=False)
    base.update(overrides)
    return SimpleNamespace(**base)


def _caps(leerie, **overrides) -> dict:
    caps = dict(leerie.DEFAULT_CAPS)
    caps["force_strict_output"] = False
    caps.update(overrides)
    return caps


@pytest.fixture(autouse=True)
def _reset_strict_proxy(leerie):
    """`_STRICT_PROXY` is a module global `_orchestrate()` sets and clears --
    reset it around each test so a failure in one test can't leak a live
    proxy/port into the next."""
    yield
    leerie._STRICT_PROXY = None


def _patched(leerie, monkeypatch) -> list:
    """Installs the reaper double and returns the shared `entered` list so
    callers can assert the double actually ran before being cancelled."""
    entered: list = []
    monkeypatch.setattr(leerie, "_zombie_reaper", _make_slow_forever(entered))
    return entered


async def _yield_to_background_tasks() -> None:
    """Stand-in body for a stubbed `_run_phases`: gives the event loop a few
    turns so `reaper_task` (scheduled but not yet run at the
    point `_run_phases` is awaited) actually enter their loop and reach
    `asyncio.sleep(9999)` before `_orchestrate()`'s `finally` cancels them.
    Real `_run_phases` awaits many things internally, so this mirrors that
    rather than special-casing the test."""
    for _ in range(5):
        await asyncio.sleep(0)


def _st(tmp_path) -> SimpleNamespace:
    """What `_loop_watch` reads of the run: its directory and state."""
    return SimpleNamespace(run_dir=tmp_path, data={})


def _assert_watch_stopped() -> None:
    assert not [t for t in threading.enumerate()
                if t.name == "leerie-loop-watch"], (
        "_orchestrate() returned with its loop-watch thread still running")


def _run_bounded(coro, model_time) -> float:
    """Runs `coro` under the SIGALRM backstop and returns the model
    time it took. Fails cleanly on a genuine hang instead of blocking the
    suite forever."""
    start = model_time.now
    try:
        with _hard_timeout(_HARD_TIMEOUT_SEC):
            asyncio.run(coro)
    except TimeoutError:
        pytest.fail(
            f"_orchestrate() did not return within {_HARD_TIMEOUT_SEC}s -- "
            f"loop-watch/reaper/proxy teardown is hanging")
    _assert_watch_stopped()
    return model_time.now - start


def _run_bounded_expect_raise(coro, exc_type, model_time) -> float:
    """Like `_run_bounded`, but expects `coro` to raise `exc_type` rather
    than return."""
    start = model_time.now
    try:
        with _hard_timeout(_HARD_TIMEOUT_SEC):
            asyncio.run(coro)
    except TimeoutError:
        pytest.fail(
            f"_orchestrate() did not propagate {exc_type.__name__} within "
            f"{_HARD_TIMEOUT_SEC}s -- loop-watch/reaper/proxy teardown is "
            f"hanging")
    except exc_type:
        _assert_watch_stopped()
        return model_time.now - start
    else:
        pytest.fail(f"expected {exc_type.__name__} to propagate")


def test_orchestrate_returns_promptly_when_run_phases_succeeds(
        leerie, monkeypatch, tmp_path, model_time):
    entered = _patched(leerie, monkeypatch)

    async def _ok(*_a, **_k) -> None:
        await _yield_to_background_tasks()

    monkeypatch.setattr(leerie, "_run_phases", _ok)

    elapsed = _run_bounded(leerie._orchestrate(
        _args(), _caps(leerie), tmp_path, _st(tmp_path),
        "both", "quiet", {}, {}), model_time)

    assert entered, ("reaper double never entered its sleep -- "
                     "cancelled before the event loop scheduled them, so "
                     "this run proves nothing about their cancellation "
                     "handling")
    assert elapsed == 0, (
        f"_orchestrate() took {elapsed:.2f}s to return after a normal "
        f"_run_phases completion -- loop-watch/reaper teardown is hanging")


def test_orchestrate_returns_promptly_when_run_phases_raises(
        leerie, monkeypatch, tmp_path, model_time):
    entered = _patched(leerie, monkeypatch)

    async def _boom(*_a, **_k) -> None:
        await _yield_to_background_tasks()
        raise leerie.WorkerError("simulated worker failure")

    monkeypatch.setattr(leerie, "_run_phases", _boom)

    elapsed = _run_bounded_expect_raise(leerie._orchestrate(
        _args(), _caps(leerie), tmp_path, _st(tmp_path),
        "both", "quiet", {}, {}), leerie.WorkerError, model_time)

    assert entered, ("reaper double never entered its sleep -- "
                     "cancelled before the event loop scheduled them, so "
                     "this run proves nothing about their cancellation "
                     "handling")
    assert elapsed == 0, (
        f"_orchestrate() took {elapsed:.2f}s to propagate a _run_phases "
        f"exception -- loop-watch/reaper teardown is hanging")


def test_orchestrate_stops_strict_proxy_promptly_on_success(
        leerie, monkeypatch, tmp_path, model_time):
    """Covers the `force_strict_output=True` variant: the finally must also
    start and stop a real `_StrictOutputProxy` (leerie:15181-15196), in
    no time either."""
    entered = _patched(leerie, monkeypatch)

    async def _ok(*_a, **_k) -> None:
        await _yield_to_background_tasks()

    monkeypatch.setattr(leerie, "_run_phases", _ok)

    elapsed = _run_bounded(leerie._orchestrate(
        _args(dangerously_force_strict_output=True),
        _caps(leerie, force_strict_output=True, max_parallel=2), tmp_path,
        _st(tmp_path), "both", "quiet", {}, {}), model_time)

    assert entered, "reaper double never entered its sleep"
    assert elapsed == 0, (
        f"_orchestrate() took {elapsed:.2f}s to return with "
        f"force_strict_output=True -- _StrictOutputProxy.stop() is hanging")
    assert leerie._STRICT_PROXY is None, (
        "_orchestrate() must clear the module-global proxy in its finally")


def test_orchestrate_stops_strict_proxy_promptly_on_raise(
        leerie, monkeypatch, tmp_path, model_time):
    entered = _patched(leerie, monkeypatch)

    async def _boom(*_a, **_k) -> None:
        await _yield_to_background_tasks()
        raise leerie.WorkerError("simulated worker failure")

    monkeypatch.setattr(leerie, "_run_phases", _boom)

    elapsed = _run_bounded_expect_raise(leerie._orchestrate(
        _args(dangerously_force_strict_output=True),
        _caps(leerie, force_strict_output=True, max_parallel=2),
        tmp_path, _st(tmp_path), "both", "quiet", {}, {}),
        leerie.WorkerError, model_time)

    assert entered, "reaper double never entered its sleep"
    assert elapsed == 0, (
        f"_orchestrate() took {elapsed:.2f}s to propagate a _run_phases "
        f"exception with force_strict_output=True -- proxy teardown is "
        f"hanging")
    assert leerie._STRICT_PROXY is None


def test_orchestrate_ends_its_clock_when_the_strict_proxy_cannot_start(
        leerie, monkeypatch, tmp_path):
    """#1433: the strict proxy's failed start `die()`s. The run's clock was
    started ahead of the `try` whose `finally` stopped it, so that exit left
    the `leerie-loop-watch` thread running past `_orchestrate()`, where a
    later test in the same process saw it. Read in the calling coroutine,
    before `asyncio.run`'s own cleanup: the clock was told to stop and its
    thread has ended when `_orchestrate()` is left."""
    stops: list[threading.Event] = []
    threads: list[threading.Thread] = []

    def _watch(st, loop, loop_thread, stop, **_k) -> None:
        stops.append(stop)
        threads.append(threading.current_thread())
        stop.wait()

    async def _boom_start(self) -> int:
        raise OSError("address already in use")

    monkeypatch.setattr(leerie, "_loop_watch", _watch)
    _patched(leerie, monkeypatch)
    monkeypatch.setattr(leerie._StrictOutputProxy, "start", _boom_start)
    seen: dict = {}

    async def outer() -> None:
        try:
            await leerie._orchestrate(
                _args(dangerously_force_strict_output=True),
                _caps(leerie, force_strict_output=True, max_parallel=2),
                tmp_path, _st(tmp_path), "both", "quiet", {}, {})
        finally:
            seen["stopped"] = [s.is_set() for s in stops]
            seen["alive"] = [t.is_alive() for t in threads]

    try:
        with _hard_timeout(_HARD_TIMEOUT_SEC), pytest.raises(SystemExit):
            asyncio.run(outer())
        assert seen == {"stopped": [True], "alive": [False]}
        assert leerie._STRICT_PROXY is None
    finally:
        # On a leerie that leaks the clock, end it here, never in a later test.
        for s in stops:
            s.set()
        for t in threads:
            t.join()
