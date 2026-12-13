"""Behaviour tests for the worker process and resource caps (DESIGN §13).

Each test drives the code that consumes a cap and asserts what it does with
the value. The process is faked (no `claude` binary, no broker); everything
between the cap and the fake is leerie's own code.

Caps already executed elsewhere carry their `covers` mark there:
`worker_idle_warn_sec` (test_invoke_watchdog), `max_rate_limit_wait_sec`
(test_main_exception_arms) and `auth_retry_max_sec`
(test_transient_transport_retry, test_terminal_auth_routing).
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess

import pytest

from tests.test_invoke_watchdog import (
    _OK_ENVELOPE,
    _DelayedProc,
    _make_state,
)

GIB = 1024 ** 3


@pytest.fixture
def state(leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie.State, "bump_workers", lambda self, caps: None)
    return _make_state(leerie, tmp_path / "runs" / "test-run-d1")


def _call(leerie, st, caps, schema_key="classifier"):
    return asyncio.run(leerie.claude_p(
        user_prompt="x", system_prompt="y", schema_key=schema_key,
        cwd=str(st.run_dir), allowed_tools="Read", max_turns=10,
        autonomous=False, caps=caps, st=st, model="sonnet", sid="t-cap"))


class _HungProc(_DelayedProc):
    """Says nothing and exits only once its process group is signalled."""

    def __init__(self):
        super().__init__([json.dumps(_OK_ENVELOPE)], pre_delay_sec=3600)
        self.stopped = asyncio.Event()

    async def wait(self):
        await self.stopped.wait()
        return -9


def _spy_invoke(leerie, monkeypatch) -> dict:
    """Record what `claude_p` hands the worker process layer."""
    seen: dict = {}

    async def spy(cmd, cwd, timeout, *args, **kwargs):
        seen.update(kwargs, timeout=timeout)
        return _OK_ENVELOPE

    monkeypatch.setattr(leerie, "_invoke", spy)
    return seen


# ---- worker_timeout_sec / worker_timeout_explicit -------------------------

@pytest.mark.covers("cap:worker_timeout_sec", "cap:worker_timeout_explicit")
@pytest.mark.parametrize("global_cap, explicit, expected", [
    (5400, False, "table"),   # the per-worker table lowers the default
    (5400, True, 5400),       # an explicit global bypasses the table
    (60, False, 60),          # a global under the table entry bounds it
    (9999, True, 9999),       # and may exceed the default
])
def test_the_worker_is_started_with_the_resolved_timeout(
        leerie, monkeypatch, state, global_cap, explicit, expected):
    table = leerie.TIMEOUT_DEFAULT_PER_WORKER["classifier"]
    assert 60 < table < 5400
    seen = _spy_invoke(leerie, monkeypatch)

    _call(leerie, state, {**leerie.DEFAULT_CAPS,
                          "worker_timeout_sec": global_cap,
                          "worker_timeout_explicit": explicit})

    assert seen["timeout"] == (table if expected == "table" else expected)


@pytest.mark.covers("cap:worker_timeout_sec")
def test_a_worker_past_the_timeout_is_stopped(leerie, monkeypatch, state):
    procs: list[_HungProc] = []

    async def fake_exec(*cmd, **kwargs):
        procs.append(_HungProc())
        return procs[-1]

    real_killpg = os.killpg
    signalled: list[int] = []

    def killpg(pgid, sig):
        if not procs or pgid != procs[-1].pid:
            return real_killpg(pgid, sig)
        signalled.append(sig)
        procs[-1].stopped.set()

    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    monkeypatch.setattr(leerie.os, "killpg", killpg)

    with pytest.raises(subprocess.TimeoutExpired) as raised:
        asyncio.run(leerie._invoke(
            ["claude", "-p", "x"], cwd=str(state.run_dir), timeout=0.2,
            sid="t-timeout", leerie_dir=state.run_dir, verbosity="quiet",
            grants=leerie.WorkerGrants(("/",), ())))

    assert raised.value.timeout == 0.2
    assert signalled[0] == signal.SIGTERM


# ---- worker_memory_max_bytes / worker_pids_max ----------------------------

@pytest.mark.covers("cap:worker_memory_max_bytes", "cap:worker_pids_max")
def test_the_broker_is_asked_for_the_memory_and_pids_limits(
        leerie, monkeypatch, state):
    requests: list[str] = []

    def request(line, **kwargs):
        requests.append(line)
        return "OK"

    async def fake_exec(*cmd, **kwargs):
        return _DelayedProc([json.dumps(_OK_ENVELOPE)])

    monkeypatch.setattr(leerie, "_cgroup_probe", lambda: True)
    monkeypatch.setattr(leerie, "_cgroup_request", request)
    monkeypatch.setattr(leerie, "_cgroup_slice_info", lambda: None)
    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

    result = _call(leerie, state, {**leerie.DEFAULT_CAPS,
                                   "worker_memory_max_bytes": 3 * GIB,
                                   "worker_pids_max": 321})

    assert result == {"ok": True}
    creates = [r.split() for r in requests if r.startswith("create ")]
    assert [c[2:] for c in creates] == [[str(3 * GIB), "321"]]


# ---- worker_demand_estimate_bytes -----------------------------------------

@pytest.mark.covers("cap:worker_demand_estimate_bytes")
def test_admission_waits_for_headroom_of_the_demand_estimate(
        leerie, monkeypatch, state):
    """Two readings: 10 GiB free is short of a 12 GiB estimate, so the spawn
    waits; 20 GiB free admits it."""
    readings = [(64 * GIB, 0, 54 * GIB), (64 * GIB, 0, 44 * GIB)]
    events: list[str] = []
    real_sleep = asyncio.sleep

    def slice_info():
        events.append("read")
        return readings.pop(0) if len(readings) > 1 else readings[0]

    async def sleep(seconds):
        if seconds == leerie._WORKER_MEMORY_ADMISSION_POLL_SEC:
            events.append("wait")
            seconds = 0
        await real_sleep(seconds)

    async def spy(*args, **kwargs):
        events.append("spawn")
        return _OK_ENVELOPE

    leerie._active_admissions.clear()
    monkeypatch.setattr(leerie, "_cgroup_slice_info", slice_info)
    monkeypatch.setattr(leerie.asyncio, "sleep", sleep)
    monkeypatch.setattr(leerie, "_invoke", spy)

    _call(leerie, state, {**leerie.DEFAULT_CAPS,
                          "worker_demand_estimate_bytes": 12 * GIB})

    assert events == ["read", "wait", "read", "spawn"]
    assert not leerie._active_admissions


@pytest.mark.covers("cap:worker_demand_estimate_bytes")
@pytest.mark.parametrize("estimate, expected", [(4 * GIB, 5), (12 * GIB, 2)])
def test_a_wave_is_sized_by_the_demand_estimate(
        leerie, monkeypatch, estimate, expected):
    monkeypatch.setattr(leerie, "_cgroup_slice_info",
                        lambda: (64 * GIB, 0, 34 * GIB))  # 30 GiB free

    assert leerie._degrade_max_parallel_for_wave(5, estimate) == expected


# ---- worker_memory_max_cli ------------------------------------------------

@pytest.mark.covers("cap:worker_memory_max_cli",
                    "cap:worker_memory_max_bytes")
@pytest.mark.parametrize("cli, expected", [("3G", 3 * GIB), (None, 9 * GIB)])
def test_the_cli_value_replaces_the_derived_ceiling(
        leerie, monkeypatch, tmp_path, cli, expected):
    monkeypatch.delenv(leerie.WORKER_MEMORY_MAX_ENV, raising=False)
    monkeypatch.setattr(leerie, "_auto_worker_memory_max",
                        lambda max_parallel: 9 * GIB)
    monkeypatch.setattr(leerie, "_configure_cpu_share", lambda n: None)
    caps = {**leerie.DEFAULT_CAPS, "worker_memory_max_cli": cli}

    leerie._resolve_memory_caps(caps, tmp_path)

    assert caps["worker_memory_max_bytes"] == expected


# ---- token_probe_cache_sec ------------------------------------------------

@pytest.mark.covers("cap:token_probe_cache_sec")
@pytest.mark.parametrize("cache_sec, probes", [(1000, 2), (100, 4)])
def test_a_token_probe_is_reused_within_the_cache_window(
        leerie, monkeypatch, state, cache_sec, probes):
    """Two selections 500 s apart over two tokens."""
    probed: list[str] = []
    now = [10_000.0]

    def probe(token):
        probed.append(token)
        return {"five_hour_util": 0.5 if token == "tok-a" else 0.1,
                "seven_day_util": 0.1, "seven_day_opus_util": None,
                "five_hour_resets_at": None, "seven_day_resets_at": None}

    monkeypatch.setattr(leerie, "_TOKEN_PROBE_CACHE", {})
    monkeypatch.setattr(leerie, "_probe_token_usage_a", probe)
    monkeypatch.setattr(leerie.time, "monotonic", lambda: now[0])
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKENS", "tok-a,tok-b")
    caps = {**leerie.DEFAULT_CAPS, "token_probe_cache_sec": cache_sec}

    async def select_twice():
        await leerie._select_active_oauth_token(state, caps)
        now[0] += 500
        await leerie._select_active_oauth_token(state, caps)

    # The loop's own clock is time.monotonic too; keep it off the fake one.
    loop = asyncio.new_event_loop()
    try:
        loop.time = lambda: 0.0
        loop.run_until_complete(select_twice())
        loop.run_until_complete(loop.shutdown_default_executor())
    finally:
        loop.close()

    assert len(probed) == probes
    assert state.data["active_oauth_token"] == "tok-b"
