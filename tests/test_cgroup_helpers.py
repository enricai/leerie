"""Tests for the cgroup containment helpers in leerie.py.

Since the containment fix, these helpers (`_cgroup_probe`,
`_cgroup_create`, `_cgroup_enroll`, `_cgroup_destroy` in
`orchestrator/leerie.py`) are thin clients of the cgroup broker
(`scripts/cgroup-broker.py`): they send a text request over a Unix
socket and act on the response. The direct cgroupfs writes moved to the
broker, which runs at an identity that owns (or was delegated) the cgroup
subtree — real root rootful, the rootlesskit-mapped host UID rootless —
the only identities where cgroup enrollment / limit-setting works (see
DESIGN §6 *Memory containment* and the reproduced delegation constraint).

So these tests mock `_cgroup_request` (the socket round-trip) and pin the
client contracts:

  1. Probe passes only when the broker answers `OK <hierarchy>`; a broker
     `ERR ...` or an unreachable socket makes it False (and records the
     hierarchy on success).
  2. Probe failure makes `_cgroup_create` a no-op returning None.
  3. create/enroll/destroy send the right payloads and treat any non-`OK`
     response (or socket OSError) as failure without raising.

The broker's own cgroupfs behavior (v1 vs v2 paths, sid validation) is
covered separately by an in-container reproduction, not unit tests — it
requires a real cgroup hierarchy the test host lacks.
"""
from __future__ import annotations

import asyncio
import importlib.util
import itertools
import re
from pathlib import Path

import pytest


def _load_broker():
    """Load scripts/cgroup-broker.py as a module (same technique as
    tests/test_cgroup_broker.py) so tests can call its real `_valid_sid`
    rather than re-declaring the sid regex — a drift-proof coupling."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "cgroup-broker.py"
    spec = importlib.util.spec_from_file_location("cgroup_broker", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def reset_probe_memo(leerie):
    """Reset the module-level probe memo + hierarchy before every test so
    one test's `_CGROUP_PROBE_RESULT` doesn't leak into the next."""
    leerie._CGROUP_PROBE_RESULT = None
    leerie._CGROUP_HIERARCHY = None
    yield
    leerie._CGROUP_PROBE_RESULT = None
    leerie._CGROUP_HIERARCHY = None


def _stub_broker(leerie, monkeypatch, responses, calls=None):
    """Replace `_cgroup_request` with a stub that records every payload it
    was sent and returns queued responses. `responses` is either a single
    string (returned for every call) or a callable(payload) -> str. A
    string starting with 'RAISE' makes the stub raise OSError.

    When `calls` (a list) is passed, each invocation's full `(payload,
    timeout)` pair is appended to it — used by the N18 timeout-parity
    tests below, which need to see what timeout `_cgroup_destroy` actually
    requested, not just the payload."""
    sent = []

    def fake(payload, timeout=5.0):
        sent.append(payload)
        if calls is not None:
            calls.append((payload, timeout))
        resp = responses(payload) if callable(responses) else responses
        if resp.startswith("RAISE"):
            raise OSError(resp[len("RAISE"):].strip() or "connection refused")
        return resp

    monkeypatch.setattr(leerie, "_cgroup_request", fake)
    return sent


# ---- probe ----------------------------------------------------------------

def test_probe_success_records_hierarchy(leerie, monkeypatch):
    sent = _stub_broker(leerie, monkeypatch, "OK v2")
    assert leerie._cgroup_probe() is True
    assert leerie._CGROUP_HIERARCHY == "v2"
    assert sent == ["probe"]


def test_probe_success_v1(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "OK v1")
    assert leerie._cgroup_probe() is True
    assert leerie._CGROUP_HIERARCHY == "v1"


def test_probe_failure_on_broker_err(leerie, monkeypatch):
    """Broker answers ERR (e.g. no usable hierarchy on a v1/hybrid host):
    probe is False."""
    _stub_broker(leerie, monkeypatch, "ERR no usable cgroup hierarchy")
    assert leerie._cgroup_probe() is False


def test_probe_failure_when_broker_unreachable(leerie, monkeypatch):
    """Socket connect raises (broker never launched): probe is False,
    degrades gracefully."""
    _stub_broker(leerie, monkeypatch, "RAISE no such file")
    assert leerie._cgroup_probe() is False


def test_probe_memoizes(leerie, monkeypatch):
    """Once probe runs, the result is cached; a second call does not
    re-hit the broker."""
    sent = _stub_broker(leerie, monkeypatch, "OK v2")
    first = leerie._cgroup_probe()
    second = leerie._cgroup_probe()
    assert first is second is True
    assert sent == ["probe"]  # only one round-trip


# ---- create ---------------------------------------------------------------

def test_create_sends_payload_and_returns_sid(leerie, monkeypatch):
    sent = _stub_broker(
        leerie, monkeypatch,
        lambda p: "OK v2" if p == "probe" else "OK")
    sid = leerie._cgroup_create("test-sid", 256 * 1024**2, 64)
    assert sid == "test-sid"
    assert f"create test-sid {256 * 1024**2} 64" in sent


def test_create_returns_none_when_probe_failed(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "RAISE unreachable")
    assert leerie._cgroup_create("sid", 1 << 30, 64) is None


def test_create_returns_none_on_broker_reject(leerie, monkeypatch):
    """Probe passes but the create is rejected (e.g. bad sid): None, no
    raise, worker runs uncapped."""
    _stub_broker(
        leerie, monkeypatch,
        lambda p: "OK v2" if p == "probe" else "ERR bad sid")
    assert leerie._cgroup_create("sid", 1 << 30, 64) is None


# ---- enroll ---------------------------------------------------------------

def test_enroll_sends_payload(leerie, monkeypatch):
    sent = _stub_broker(leerie, monkeypatch, "OK")
    assert leerie._cgroup_enroll("sid-b", 12345) is None
    assert sent == ["enroll sid-b 12345"]


def test_enroll_returns_reason_on_broker_err(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "ERR bad sid/pid")
    assert leerie._cgroup_enroll("sid", 1) == "ERR bad sid/pid"


def test_enroll_returns_reason_on_unreachable(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "RAISE refused")
    reason = leerie._cgroup_enroll("sid", 1)
    assert reason is not None and "refused" in reason


# ---- destroy --------------------------------------------------------------

def test_destroy_sends_payload(leerie, monkeypatch):
    sent = _stub_broker(leerie, monkeypatch, "OK")
    leerie._cgroup_destroy("sid-c")
    assert sent == ["destroy sid-c"]


def test_destroy_handles_none(leerie, monkeypatch):
    """None sid (containment was off for this worker) is a no-op — the
    broker must not even be contacted."""
    sent = _stub_broker(leerie, monkeypatch, "OK")
    leerie._cgroup_destroy(None)
    assert sent == []


def test_destroy_swallows_unreachable(leerie, monkeypatch):
    """A socket error during teardown is swallowed (best-effort)."""
    _stub_broker(leerie, monkeypatch, "RAISE gone")
    leerie._cgroup_destroy("sid-d")  # must not raise


def test_destroy_logs_broker_err_reply(leerie, monkeypatch):
    """N17: an `ERR ...` destroy reply (e.g. rmdir failed) must be logged,
    not silently discarded — a failed teardown was previously
    indistinguishable from a successful one."""
    _stub_broker(leerie, monkeypatch, "ERR Directory not empty")
    logged = []
    monkeypatch.setattr(leerie, "log", lambda msg: logged.append(msg))
    leerie._cgroup_destroy("sid-e")
    assert any("sid-e" in m and "Directory not empty" in m for m in logged)


def test_destroy_ok_reply_does_not_log(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "OK")
    logged = []
    monkeypatch.setattr(leerie, "log", lambda msg: logged.append(msg))
    leerie._cgroup_destroy("sid-f")
    assert logged == []


# ---- N18: destroy's client timeout must not undercut the broker's drain
# budget (scripts/cgroup-broker.py's `_DESTROY_DRAIN_TIMEOUT_SEC`), or the
# client abandons a still-legitimately-draining destroy before the broker
# finishes rmdir'ing it -- and since workers run with --cgroupns=host, the
# leerie-w-<sid> directory lives on the HOST cgroupfs and outlives the
# container, so a broker killed mid-drain (run/container teardown proceeding
# because nothing was left waiting) permanently orphans it. --------------

def test_destroy_uses_a_timeout_that_covers_the_broker_drain_budget(leerie, monkeypatch):
    """`_cgroup_destroy` must request a timeout >= the broker's own
    `_DESTROY_DRAIN_TIMEOUT_SEC` (10.0s) -- the old bare 5.0s
    `_cgroup_request` default undercut it. Loads the real broker module
    (not a hand-copied constant) so this can never silently drift from the
    broker's actual budget, mirroring the SCHEMAS["integrator"] /
    collect-subtrees.sh drift-guard discipline documented in CLAUDE.md."""
    broker_mod = _load_broker()
    calls = []
    _stub_broker(leerie, monkeypatch, "OK", calls=calls)
    leerie._cgroup_destroy("sid-g")
    assert len(calls) == 1
    payload, timeout = calls[0]
    assert payload == "destroy sid-g"
    assert timeout >= broker_mod._DESTROY_DRAIN_TIMEOUT_SEC, (
        f"client destroy timeout {timeout}s is shorter than the broker's "
        f"own drain budget {broker_mod._DESTROY_DRAIN_TIMEOUT_SEC}s -- a "
        f"still-legitimately-draining destroy would be abandoned early "
        f"(N18)")


def test_cgroup_destroy_timeout_constant_matches_the_documented_margin(leerie):
    """Regression pin for the constant itself, independent of how
    `_cgroup_destroy` happens to use it -- a future refactor that keeps the
    call site correct but shrinks the constant back toward (or below) 5.0s
    would defeat the fix silently."""
    broker_mod = _load_broker()
    assert leerie._CGROUP_DESTROY_TIMEOUT_SEC >= broker_mod._DESTROY_DRAIN_TIMEOUT_SEC


def test_invoke_finally_reaps_before_destroying_cgroup(leerie):
    """M10: `_invoke`'s (the worker-spawning helper `claude_p` calls)
    success-path `finally:` block must call
    `descendant_tracker.stop_and_reap()` BEFORE `_cgroup_destroy(cgroup_sid)`
    — a backgrounded subprocess the tracker hasn't reaped yet is still a
    cgroup member, and destroying (rmdir) a non-empty cgroup fails EBUSY.
    Source-coupled rather than behavioral: driving `_invoke` end-to-end
    requires a real/stubbed subprocess and cgroup, which is exercised by the
    in-container reproduction, not this unit suite."""
    import ast

    from tests.source_calls import call_sites, first_call, source_tree

    fn = source_tree(leerie._invoke)
    # `stop_and_reap()` is also called on the timeout/abort exception paths
    # above the success-path `finally:` block — start from `final_stat`'s
    # read, inside that block, so this pins the finally-block instance.
    (final_stat,) = [c for c in call_sites(fn, "_cgroup_stat")
                     if isinstance(c.stmt, ast.Assign)
                     and ast.unparse(c.stmt.targets[0]) == "final_stat"]
    assert any(final_stat.stmt in ast.walk(ast.Module(body=t.finalbody,
                                                       type_ignores=[]))
               for t in ast.walk(fn) if isinstance(t, ast.Try)
               ), "final_stat is not read in a finally: block of _invoke"
    reap = first_call(fn, "stop_and_reap", after=final_stat)
    # Direct or through `_off_loop` (N18: destroy blocks for the broker's
    # whole drain — seconds — so it must not sit on the event loop): the
    # same call either way.
    first_call(fn, "_cgroup_destroy", "cgroup_sid", after=reap)


# ---- fail-closed gate + recording (unified) -------------------------------

class _FakeState:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.saved = False

    def save(self):
        self.saved = True


def test_gate_records_and_passes_when_enforced(leerie, monkeypatch):
    """When containment is enforced, the outcome is recorded and the run
    proceeds (no raise)."""
    monkeypatch.setattr(leerie, "_cgroup_probe", lambda: True)
    monkeypatch.setattr(leerie, "_CGROUP_HIERARCHY", "v2")
    st = _FakeState({"task": "t"})
    leerie._enforce_and_record_cgroup_containment(st, allow_uncapped=False)
    assert st.data["cgroup_containment"] == {"enforced": True,
                                             "hierarchy": "v2"}
    assert st.saved


def test_gate_dies_when_unenforced_and_not_waived(leerie, monkeypatch):
    """The fix's core safety property: an unenforced run die()s by
    default rather than running uncapped (what caused the crash). The
    outcome is still recorded before the die()."""
    monkeypatch.setattr(leerie, "_cgroup_probe", lambda: False)
    st = _FakeState({"task": "t"})
    with pytest.raises(SystemExit):
        leerie._enforce_and_record_cgroup_containment(st, allow_uncapped=False)
    assert st.data["cgroup_containment"]["enforced"] is False


def test_gate_warns_and_continues_when_waived(leerie, monkeypatch):
    """--dangerously-allow-uncapped downgrades the fatal gate to a
    warning and lets the run proceed."""
    monkeypatch.setattr(leerie, "_cgroup_probe", lambda: False)
    st = _FakeState({"task": "t"})
    leerie._enforce_and_record_cgroup_containment(st, allow_uncapped=True)
    assert st.data["cgroup_containment"]["enforced"] is False


def test_gate_merges_into_existing_state(leerie, monkeypatch):
    """Regression for the resume-corruption bug: the gate must MERGE the
    outcome into an already-populated st.data, never replace it. The
    earlier design blind-saved an empty dict + one key in main() before
    st was loaded, discarding task/waves/etc. and bricking resume — so
    the gate now runs in _run_phases after st.data is populated and merges."""
    monkeypatch.setattr(leerie, "_cgroup_probe", lambda: True)
    monkeypatch.setattr(leerie, "_CGROUP_HIERARCHY", "v2")
    st = _FakeState({"task": "do a thing", "waves": [["a"]],
                     "worker_count": 3})
    leerie._enforce_and_record_cgroup_containment(st, allow_uncapped=False)
    # Existing keys survive.
    assert st.data["task"] == "do a thing"
    assert st.data["waves"] == [["a"]]
    assert st.data["worker_count"] == 3
    # New key added.
    assert st.data["cgroup_containment"] == {"enforced": True,
                                             "hierarchy": "v2"}


def test_gate_takes_state_and_flag(leerie):
    """Pins the unified signature (st, allow_uncapped) — the gate now
    lives with the state recording, not as a state-free main() call."""
    import inspect
    sig = inspect.signature(leerie._enforce_and_record_cgroup_containment)
    assert list(sig.parameters) == ["st", "allow_uncapped"]


# ---- stat (PID-exhaustion + memory-OOM probe, DESIGN §6) ------------------

def test_stat_parses_ok_quadruple(leerie, monkeypatch):
    sent = _stub_broker(leerie, monkeypatch, "OK 256 256 42 3")
    assert leerie._cgroup_stat("feat-001") == (256, 256, 42, 3)
    assert sent == ["stat feat-001"]


def test_stat_none_sid_returns_none_without_calling(leerie, monkeypatch):
    sent = _stub_broker(leerie, monkeypatch, "OK 1 2 3 4")
    assert leerie._cgroup_stat(None) is None
    assert sent == []  # short-circuits before the socket round-trip


def test_stat_broker_unreachable_returns_none(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "RAISE no broker")
    assert leerie._cgroup_stat("feat-001") is None


def test_stat_broker_error_returns_none(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "ERR bad sid")
    assert leerie._cgroup_stat("feat-001") is None


def test_stat_malformed_ok_returns_none(leerie, monkeypatch):
    # Wrong arity (including the pre-widening 4-token response) or
    # non-integer fields must not crash the caller.
    _stub_broker(leerie, monkeypatch, "OK 256 256 42")
    assert leerie._cgroup_stat("feat-001") is None
    _stub_broker(leerie, monkeypatch, "OK a b c d")
    assert leerie._cgroup_stat("feat-001") is None


def test_stat_unlimited_max_passthrough(leerie, monkeypatch):
    # Broker reports -1 for an uncapped cgroup; the client passes it through
    # so the detector's `mx > 0` guard suppresses false exhaustion.
    _stub_broker(leerie, monkeypatch, "OK 5 -1 0 0")
    assert leerie._cgroup_stat("feat-001") == (5, -1, 0, 0)


def test_stat_reports_oom_kill_count(leerie, monkeypatch):
    # The 4th token is memory.events' oom_kill counter — the memory-OOM
    # signal `_invoke`'s no-envelope path checks (DESIGN §6 *Detecting
    # memory OOM*), mirroring pids.events.max's role for fork denial.
    _stub_broker(leerie, monkeypatch, "OK 10 1024 0 2")
    assert leerie._cgroup_stat("feat-001") == (10, 1024, 0, 2)


# ---- a cgroup is one spawn's own (DESIGN §6 *Memory containment*). Its
#      teardown is v2 cgroup.kill, so a name two live spawns share lets the
#      first to end SIGKILL the other: in two runs of one host, or two
#      workers of one run given one sid (#1296). -------------------------

RUN = "279400a6d7d79916565abba313a4df0ec9fdd8b91b7fbf73872ad475ec898c8c"


def test_one_sid_never_names_one_cgroup_twice(leerie):
    """Asked again for the same run and sid, the name is another: what one
    spawn destroys is never another's. It still says whose it is."""
    names = [leerie._cgroup_worker_sid(RUN, "judge-classifier-ab")
             for _ in range(100)]
    assert len(set(names)) == 100
    assert all(re.fullmatch(r"279400a6d7d7-judge-classifier-ab-[0-9a-f]{12}",
                            n) for n in names)


def test_a_restarted_count_gives_no_cgroup_name_again(leerie, monkeypatch):
    """Every container's orchestrator is process 1 counting calls from 1,
    and all share one slice: the name comes from neither."""
    monkeypatch.setattr(leerie.os, "getpid", lambda: 1)
    names = []
    for _container in range(2):
        monkeypatch.setattr(leerie, "_CALL_IDS", itertools.count(1))
        names.append(leerie._cgroup_worker_sid("replay", "replay-classifier"))
    assert names[0] != names[1]


def test_worker_sid_without_a_run_is_the_label_and_its_own_part(leerie):
    for run in (None, ""):
        assert re.fullmatch(r"classifier-[0-9a-f]{12}",
                            leerie._cgroup_worker_sid(run, "classifier"))


def test_two_commands_of_one_name_run_in_two_cgroups(leerie, tmp_path,
                                                     monkeypatch):
    """The real `_run_contained` twice at once under one `name`: each
    destroys the cgroup it made, and neither the other's."""
    made, destroyed = [], []

    def create(sid, _mem, _pids):
        made.append(sid)
        return sid
    monkeypatch.setattr(leerie, "_cgroup_create", create)
    monkeypatch.setattr(leerie, "_cgroup_destroy", destroyed.append)
    monkeypatch.setattr(leerie, "_cgroup_kills", lambda _sid: (0, 0, 0))
    monkeypatch.setattr(leerie, "_cgroup_stat", lambda _sid: (0, 0, 0, 0))

    async def streamed(*_a, **_kw):
        await asyncio.sleep(0)
        return 0, ""
    monkeypatch.setattr(leerie, "_run_streaming", streamed)

    async def both():
        await asyncio.gather(*(leerie._run_contained(
            ["true"], grants=leerie.WorkerGrants((), ()), cwd=str(tmp_path),
            name="heldout-a/b c", run_id=RUN, memory_max_bytes=0, pids_max=0,
            timeout=5, log_path=tmp_path / "x.log", label="x")
            for _ in range(2)))
    asyncio.run(both())
    assert len(set(made)) == 2 and sorted(made) == sorted(destroyed)
    broker = _load_broker()
    assert all(broker._valid_sid(n) for n in made)


def test_worker_sid_passes_broker_validation(leerie):
    """The composed sid must satisfy the broker's OWN `_valid_sid` — else
    create is rejected and the worker runs uncapped. Coupled to the live
    broker (not a copied regex) so it can't drift if `_SID_RE` changes."""
    broker = _load_broker()
    scoped = leerie._cgroup_worker_sid(
        "279400a6d7d79916565abba313a4df0ec9fdd8b91b7fbf73872ad475ec898c8c",
        "fit-judge-docs-001-d0")
    assert broker._valid_sid(scoped)


# ---- destroy's killed PIDs reach the zombie reaper ------------------------

def test_destroy_marks_the_killed_pids_reapable(leerie, monkeypatch):
    """`OK <pid>…` names what cgroup.kill killed; those zombies are ours to
    wait for (DESIGN §6 *Zombie reaping*)."""
    _stub_broker(leerie, monkeypatch, "OK 1761 1764")
    monkeypatch.setattr(leerie, "_REAPABLE_PIDS", set())
    monkeypatch.setattr(leerie, "_ASYNCIO_MANAGED_PIDS", {1764})
    logged = []
    monkeypatch.setattr(leerie, "log", lambda msg: logged.append(msg))
    leerie._cgroup_destroy("sid-k")
    # 1764 is a PID asyncio owns: never handed to the reaper.
    assert leerie._REAPABLE_PIDS == {1761}
    assert logged == []


def test_destroy_err_reply_marks_nothing(leerie, monkeypatch):
    _stub_broker(leerie, monkeypatch, "ERR Device or resource busy")
    monkeypatch.setattr(leerie, "_REAPABLE_PIDS", set())
    monkeypatch.setattr(leerie, "log", lambda msg: None)
    leerie._cgroup_destroy("sid-l")
    assert leerie._REAPABLE_PIDS == set()


def test_a_killed_daemon_is_reaped_so_its_pid_is_free(leerie, monkeypatch):
    """End to end with a real process: a daemon left the command's session,
    was SIGKILLed by a teardown and is now our zombie. While it is a zombie
    `kill(pid, 0)` still succeeds (which is what makes a PID-lock daemon
    refuse to restart); once destroy's reply reaches the reaper it is
    waited for and the PID is free."""
    import asyncio
    import os
    import signal

    pid = os.fork()
    if pid == 0:  # the "daemon"
        os.setsid()
        signal.pause()
        os._exit(0)
    os.kill(pid, signal.SIGKILL)
    deadline = __import__("time").monotonic() + 5
    while __import__("time").monotonic() < deadline:
        with open(f"/proc/{pid}/stat") as f:
            if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                break
    os.kill(pid, 0)  # a zombie: still "running" to a PID-lock check

    _stub_broker(leerie, monkeypatch, f"OK {pid}")
    monkeypatch.setattr(leerie, "_REAPABLE_PIDS", set())
    monkeypatch.setattr(leerie, "_ASYNCIO_MANAGED_PIDS", set())
    leerie._cgroup_destroy("sid-z")

    async def one_tick():
        task = asyncio.ensure_future(leerie._zombie_reaper(interval_sec=0.01))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(one_tick())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
