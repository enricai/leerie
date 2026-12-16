"""The host build semaphore is one budget every run counts against (DESIGN §6
*A host-wide build semaphore*; enricai/leerie#504).

Each run used to size its own slot count, `floor((MemAvailable - 4 GiB) /
peak)`, over one set of slot files every run tried from index 0, so a run
with a small count waited on the low slots everyone takes first while higher
ones stood free, and runs with different counts together exceeded the memory
the semaphore protects. These pin the rule that replaced it, on real
processes, real `flock`s and real files:

- the budget is `MemTotal - 4 GiB`, the same for every run and never moved by
  free memory, so no build is counted twice;
- admitted claims' peaks never sum past the budget (an accounting kept by the
  holders themselves, apart from the lock files), while the per-run slot
  protocol, on the same load, does — the anti-vacuity partner;
- admission is in order of arrival: a claim waits only on claims before it;
- a build larger than the budget runs alone, and a SIGKILLed holder's share
  returns with no cleanup;
- a cancelled wait leaves no claim;
- no step of making or admitting a claim waits on another process's lock:
  a maker stalled mid-claim holds up no other claim;
- a release, a holder's death, and a claim going back to queued wake the
  claims waiting at once, not at their next poll: a claim waits on the
  locks of the claims it counted, so no sign of an end that comes before
  the end leaves it asleep (#1309);
- a claim's place is its arrival, fixed before its file exists;
- two claims that counted each other out never both hold: each counts
  again once it says it holds; a holding claim that then counts an
  earlier queued one goes back for it and wakes it;
- a process opens an older release's slot files once, so a later
  admission opens none;
- a live claim that cannot be opened is never left uncounted;
- a run of an older release (the slot protocol) and a run of this rule
  exclude each other, both ways, checked at every count.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, _run, peaks_here
from tests.model_time import HANG_SEC, auntil, until

LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"
GIB = 1024 ** 3
UNIT = 64 * 1024 ** 2
BUDGET = 48 * UNIT
POLL = 0.03
# The frozen M1 shape (prereg #504): peaks whose per-run slot count under the
# old protocol (`BUDGET // peak`) runs from 1 to 16.
PEAKS = [48, 24, 16, 12, 9, 8, 6, 5, 4, 3, 3, 4]

# One run's builds: `new` takes the real `_host_build_slot`; `legacy` is the
# slot protocol of 0.113 and earlier, inline (its own count, slots tried from
# 0, each `flock(LOCK_EX | LOCK_NB)`), so no squash-unstable revision is
# needed. Each holder accounts its own peak into a ledger of its own, under a
# lock of its own, and records any instant at which more than one holder's
# peaks sum past the budget: the accounting never reads the lock files.
_CHILD = r'''
import asyncio, fcntl, importlib.util, json, os, sys, time, types
from pathlib import Path
cfg = json.loads(sys.argv[1])
os.environ["LEERIE_HOST_DIR"] = cfg["host"]
spec = importlib.util.spec_from_file_location("leerie_child", cfg["leerie"])
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
L._mem_total_bytes = lambda *a: L._BUILD_SEM_RESERVE_BYTES + cfg["budget"]
L._BUILD_SEM_POLL_SEC = cfg["poll"]
L.log = lambda *a, **k: None
out = open(cfg["out"], "a", buffering=1)


def emit(tag, **kw):
    out.write(json.dumps(dict(tag=tag, t=time.time(), **kw)) + "\n")


def account(on):
    fd = os.open(cfg["ledger"], os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held = json.loads(os.read(fd, 1 << 16).decode() or "{}")
        if on:
            held[str(os.getpid())] = cfg["peak"]
        else:
            held.pop(str(os.getpid()), None)
        os.lseek(fd, 0, 0)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(held).encode())
        if on and len(held) > 1 and sum(held.values()) > cfg["budget"]:
            with open(cfg["violations"], "a") as v:
                v.write(json.dumps({"held": held, "t": time.time()}) + "\n")
    finally:
        os.close(fd)


async def legacy_hold(body):
    d = Path(cfg["host"]) / "build-slots"
    d.mkdir(parents=True, exist_ok=True)
    n = max(1, cfg["budget"] // cfg["peak"])
    while True:
        for i in range(n):
            fd = os.open(str(d / f"slot-{i}"), os.O_RDONLY | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                continue
            try:
                return await body()
            finally:
                os.close(fd)
        await asyncio.sleep(cfg["poll"])


async def main():
    st = types.SimpleNamespace(
        run_dir=Path(cfg["host"]).parent / "runs" / str(cfg["idx"]),
        data={"blt_peak": {"host": L._host_identity(), "commands": {
            "build": {"memory_bytes": cfg["peak"]}}}})
    emit("READY")
    while not os.path.exists(cfg["go"]):
        await asyncio.sleep(0.005)
    for k, (gap, hold) in enumerate(cfg["cycles"]):
        await asyncio.sleep(gap)
        emit("START", k=k)

        async def body():
            emit("ACQ", k=k)
            account(True)
            Path(cfg["holding"], str(os.getpid())).write_text("")
            await asyncio.sleep(hold)
            Path(cfg["holding"], str(os.getpid())).unlink()
            account(False)
            emit("REL", k=k)
        if cfg["mode"] == "new":
            async with L._host_build_slot(st, label="m1", cmd="build"):
                await body()
        else:
            await legacy_hold(body)
    emit("DONE")

asyncio.run(main())
'''


def _events(path: Path) -> list[dict]:
    return ([json.loads(x) for x in path.read_text().splitlines()]
            if path.exists() else [])


def _load(tmp_path: Path, modes: list[str], *, seed: int, cycles: int = 6,
          kills: int = 0, peaks: list[int] | None = None) -> dict:
    """Run one process per peak, `modes[i]` its protocol, through `cycles`
    claim/hold/release cycles drawn from `seed` (a tenth of the holds ten
    times the median), SIGKILLing `kills` holders mid-hold."""
    peaks = peaks or PEAKS
    host = tmp_path / "host"
    holding = tmp_path / "holding"
    for d in (host, holding):
        d.mkdir()
    ledger = tmp_path / "ledger"
    ledger.write_text("{}")
    violations = tmp_path / "violations"
    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    rng = random.Random(seed)
    go = tmp_path / "go"
    procs, outs = [], []
    for i, (pk, mode) in enumerate(zip(peaks, modes)):
        cyc = []
        for _ in range(cycles):
            hold = 0.12 * rng.lognormvariate(0, 0.35)
            if rng.random() < 0.1:
                hold *= 10
            cyc.append((rng.uniform(0, 0.05), hold))
        out = tmp_path / f"c{i}.jsonl"
        cfg = dict(host=str(host), leerie=str(LEERIE_PY), budget=BUDGET,
                   poll=POLL, peak=pk * UNIT, mode=mode, idx=i,
                   go=str(go),
                   cycles=cyc, out=str(out), ledger=str(ledger),
                   violations=str(violations), holding=str(holding))
        procs.append(subprocess.Popen(
            [sys.executable, "-I", str(child), json.dumps(cfg)]))
        outs.append(out)
    killed: list[int] = []
    try:
        t_end = time.monotonic() + 60
        while not all(any(e["tag"] == "READY" for e in _events(o))
                      for o in outs):
            assert time.monotonic() < t_end, "children never got ready"
            time.sleep(0.02)
        go.write_text("")
        t0 = time.monotonic()
        kill_at = [0.8, 1.6][:kills]
        while any(p.poll() is None for p in procs):
            assert time.monotonic() < t_end, "a run never finished its builds"
            if kill_at and time.monotonic() - t0 >= kill_at[0]:
                pid2proc = {p.pid: (p, pk) for p, pk in zip(procs, peaks)}
                cands = sorted(int(n) for n in os.listdir(holding)
                               if int(n) in pid2proc
                               and pid2proc[int(n)][1] * UNIT < BUDGET)
                if cands:
                    victim = cands[0]
                    # The kernel frees a dead build's memory as it drops its
                    # lock, so its share leaves the holders' own accounting
                    # in the same step: the ledger is held across the kill,
                    # or a build admitted the moment the lock goes would
                    # count the dead one's share as still held.
                    fd = os.open(str(ledger), os.O_RDWR)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX)
                        os.kill(victim, signal.SIGKILL)
                        pid2proc[victim][0].wait()
                        held = json.loads(os.read(fd, 1 << 16) or b"{}")
                        held.pop(str(victim), None)
                        os.lseek(fd, 0, 0)
                        os.ftruncate(fd, 0)
                        os.write(fd, json.dumps(held).encode())
                    finally:
                        os.close(fd)
                    (holding / str(victim)).unlink(missing_ok=True)
                    killed.append(victim)
                    kill_at.pop(0)
            time.sleep(0.01)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
    return {
        "host": host, "killed": killed, "procs": procs,
        "events": [_events(o) for o in outs],
        "violations": ([json.loads(x) for x in
                        violations.read_text().splitlines()]
                       if violations.exists() else []),
    }


def _overlaps(res: dict, modes: list[str]) -> list[tuple]:
    """Pairs of holds, one of each protocol, whose logged intervals (inside
    the real holds: logged after admission, before release) overlap."""
    iv: dict[str, list] = {"new": [], "legacy": []}
    for m, evs in zip(modes, res["events"]):
        acq = {}
        for e in evs:
            if e["tag"] == "ACQ":
                acq[e["k"]] = e["t"]
            elif e["tag"] == "REL":
                iv[m].append((acq.pop(e["k"]), e["t"]))
    return [(a, b) for a in iv["new"] for b in iv["legacy"]
            if a[0] < b[1] and b[0] < a[1]]


def _pin(leerie, monkeypatch, tmp_path: Path) -> Path:
    host = tmp_path / "host"
    host.mkdir(exist_ok=True)
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    monkeypatch.setattr(leerie, "_mem_total_bytes",
                        lambda *a: leerie._BUILD_SEM_RESERVE_BYTES + BUDGET)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", POLL)
    return host / "build-slots"


def _st(leerie, tmp_path: Path, peak_units: float, name: str = "r"):
    run_dir = tmp_path / "state" / "runs" / name
    run_dir.mkdir(parents=True, exist_ok=True)
    return types.SimpleNamespace(
        run_dir=run_dir,
        data={"blt_peak": peaks_here(leerie, int(peak_units * UNIT))})


def _claims(d: Path) -> list[str]:
    return sorted(n for n in os.listdir(d) if n.startswith("claim-"))


# ---- the budget --------------------------------------------------------------

def test_the_budget_is_memtotal_and_free_memory_never_moves_it(
        leerie, tmp_path):
    """Two hosts' meminfo alike but for free memory give one budget; the
    live one is `MemTotal - 4 GiB` and stays put while this process takes
    and touches 256 MiB. A budget read from MemAvailable counted a build
    admitted but not ramped twice (#504's second judged attempt: the budget
    grew to 179 % of the host)."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("MemTotal: 67108864 kB\nMemAvailable: 60000000 kB\n")
    b.write_text("MemTotal: 67108864 kB\nMemAvailable: 1000000 kB\n")
    ta, tb = leerie._mem_total_bytes(str(a)), leerie._mem_total_bytes(str(b))
    assert ta == tb == 64 * GIB
    assert leerie._host_build_budget(ta) == leerie._host_build_budget(tb) \
        == 60 * GIB
    before = leerie._host_build_budget()
    assert before == leerie._mem_total_bytes() - 4 * GIB > 0
    ballast = bytearray(256 * 1024 ** 2)
    for i in range(0, len(ballast), 4096):
        ballast[i] = 1
    assert leerie._host_build_budget() == before
    del ballast


# ---- many runs on one host: real processes, real flock -----------------------

@pytest.mark.parametrize("seed", [1, 2])
def test_admitted_peaks_never_exceed_the_budget_and_a_kill_frees_its_share(
        leerie, tmp_path, monkeypatch, seed):
    """Twelve runs of this rule, peaks 48 ... 3 of a 48-unit budget, two
    holders SIGKILLed mid-hold: no instant holds more than the budget, every
    surviving run finishes every build (the 48-unit one too), no claim file
    outlives its holder, and the next claim — the whole budget — is admitted
    at once."""
    res = _load(tmp_path, ["new"] * len(PEAKS), seed=seed, kills=2)
    assert res["violations"] == []
    assert len(res["killed"]) == 2
    for p, evs in zip(res["procs"], res["events"]):
        if p.pid not in res["killed"]:
            assert evs[-1]["tag"] == "DONE", evs[-3:]
    d = res["host"] / "build-slots"
    assert _claims(d) == []
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(res["host"]))
    monkeypatch.setattr(leerie, "_mem_total_bytes",
                        lambda *a: leerie._BUILD_SEM_RESERVE_BYTES + BUDGET)

    async def _never(sec):
        raise AssertionError(f"waited {sec}s for a budget nothing holds")
    claim = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 48), label="x",
                                            cmd="build", sleep=_never))
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)


_KILLED_HOLDER = r"""
import asyncio, importlib.util, os, sys, time, types
from pathlib import Path
host, leerie_py, total = sys.argv[1], sys.argv[2], int(sys.argv[3])
os.environ["LEERIE_HOST_DIR"] = host
spec = importlib.util.spec_from_file_location("leerie_child", leerie_py)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
L._mem_total_bytes = lambda *a: total
st = types.SimpleNamespace(run_dir=Path(host).parent / "runs" / "k",
                           data={"blt_peak": {"host": L._host_identity(),
                                 "commands": {"build": {"memory_bytes": 1 << 50}}}})
claim = asyncio.run(L._acquire_build_slot(st, label="k", cmd="build"))
print(claim.path.name, flush=True)
time.sleep(600)
"""


def test_a_sigkilled_holders_share_returns_with_no_cleanup(
        leerie, tmp_path, monkeypatch):
    """Another process holds a claim of more than the whole budget and is
    SIGKILLed: its claim file stays behind, but nothing locks it, so the
    next claim is admitted at once — no poll — and removes it."""
    d = _pin(leerie, monkeypatch, tmp_path)
    child = tmp_path / "holder.py"
    child.write_text(_KILLED_HOLDER)
    holder = subprocess.Popen(
        [sys.executable, "-I", str(child), str(d.parent), str(LEERIE_PY),
         str(leerie._BUILD_SEM_RESERVE_BYTES + BUDGET)],
        stdout=subprocess.PIPE, text=True)
    try:
        name = holder.stdout.readline().strip()
        assert _claims(d) == [name]
        polls: list[float] = []

        async def _sleep(sec):
            polls.append(sec)
            if len(polls) == 2:
                os.kill(holder.pid, signal.SIGKILL)
                holder.wait()
            await asyncio.sleep(0)
        claim = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 48), label="x",
                                                cmd="build", sleep=_sleep))
        try:
            # It waited while the holder lived, and got in on the first
            # attempt after the kill; the dead claim is gone.
            assert polls == [POLL, POLL]
            assert claim is not None and claim.ahead == 0
            assert _claims(d) == [claim.path.name]
        finally:
            leerie._release_build_claim(claim)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()
    assert _claims(d) == []


def test_the_per_run_slot_protocol_over_commits_on_the_same_load(tmp_path):
    """The anti-vacuity partner: the same twelve runs on the slot protocol
    of 0.113 (each its own count over one shared index space) put more than
    the budget in flight, and the holders' accounting sees it."""
    res = _load(tmp_path, ["legacy"] * len(PEAKS), seed=1)
    assert res["violations"], "the old protocol never over-committed"
    assert max(sum(v["held"].values()) for v in res["violations"]) > BUDGET


def test_runs_of_an_older_release_and_of_this_rule_never_over_commit(
        tmp_path):
    """Six runs of each protocol, alternating, on one host: an older run's
    build waits while a claim of this rule is held, and a claim waits while
    an older run holds a slot. No instant holds more than the budget with a
    claim of this rule among the holders; older runs among themselves are
    the old protocol, unchanged. Every run of both finishes."""
    modes = ["new", "legacy"] * (len(PEAKS) // 2)
    res = _load(tmp_path, modes, seed=3, cycles=8)
    for m, evs in zip(modes, res["events"]):
        assert evs[-1]["tag"] == "DONE", (m, evs[-3:])
    mode_of = {str(p.pid): m for p, m in zip(res["procs"], modes)}
    beside = [v for v in res["violations"]
              if any(mode_of[pid] == "new" for pid in v["held"])]
    assert beside == []
    # A claim of this rule and an older run's build never overlapped at
    # all, whatever their sizes.
    assert not _overlaps(res, modes)
    assert any(e["tag"] == "ACQ" for m, evs in zip(modes, res["events"])
               if m == "legacy" for e in evs)


def test_a_build_larger_than_the_budget_runs_alone_and_completes(tmp_path):
    """A 64-unit build of a 48-unit budget is admitted, alone (the
    accounting flags any second holder beside it), and every build after it
    still runs."""
    peaks = [64, 4, 8, 12, 16]
    res = _load(tmp_path, ["new"] * len(peaks), seed=4, cycles=4,
                peaks=peaks)
    assert res["violations"] == []
    for evs in res["events"]:
        assert evs[-1]["tag"] == "DONE"
        assert sum(e["tag"] == "ACQ" for e in evs) == 4


# ---- order of arrival ---------------------------------------------------------

def test_a_claim_waits_only_on_claims_before_it(leerie, tmp_path,
                                                monkeypatch):
    """40 of 48 units held. A 3-unit claim alone is admitted at once (it
    fits). With a 48-unit claim queued before it, it waits for that one,
    which is admitted first once the 40 are released: no size of build is
    last in line."""
    d = _pin(leerie, monkeypatch, tmp_path)

    async def main() -> tuple[bool, list[str]]:
        order: list[str] = []
        held = await leerie._acquire_build_slot(_st(leerie, tmp_path, 40, "a"),
                                                label="40", cmd="build")
        small = await asyncio.wait_for(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 3, "b"), label="3", cmd="build"), HANG_SEC)
        alone = small is not None and small.ahead == 1
        leerie._release_build_claim(small)

        async def take(units: int, name: str, after: float) -> None:
            await asyncio.sleep(after)
            async with leerie._host_build_slot(_st(leerie, tmp_path, units, name),
                                               label=name, cmd="build"):
                order.append(name)
                await asyncio.sleep(0.05)
        big = asyncio.ensure_future(take(48, "big", 0))
        smalls = [asyncio.ensure_future(take(3, f"s{i}", 0.05 + 0.02 * i))
                  for i in range(3)]
        await auntil(lambda: len(_claims(d)) == 5)
        await asyncio.sleep(10 * POLL)
        waiting = list(order)
        leerie._release_build_claim(held)
        await asyncio.wait_for(asyncio.gather(big, *smalls), HANG_SEC)
        return alone, waiting + ["|"] + order
    alone, seen = _run(main())
    assert alone
    # Nothing was admitted while the 40 were held: the 3-unit claims fit,
    # but the 48-unit one came first.
    assert seen[0] == "|"
    assert seen[1] == "big" and sorted(seen[2:]) == ["s0", "s1", "s2"]


def test_a_cancelled_wait_leaves_no_claim(leerie, tmp_path, monkeypatch):
    """A claim cancelled while it waits is removed, so the claims behind it
    no longer count it: a 40-unit claim queued behind a held 40 is
    cancelled, and an 8-unit claim after it is admitted beside the held one
    (40 + 8 fits; 40 + 40 + 8 would not)."""
    d = _pin(leerie, monkeypatch, tmp_path)

    async def main() -> tuple[list[str], bool]:
        held = await leerie._acquire_build_slot(_st(leerie, tmp_path, 40, "a"),
                                                label="held", cmd="build")
        waiter = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 40, "b"), label="waits", cmd="build"))
        queued = await auntil(lambda: len(_claims(d)) == 2 and _claims(d))
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        small = await asyncio.wait_for(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 8, "c"), label="after", cmd="build"), HANG_SEC)
        ok = small is not None and small.ahead == 1
        leerie._release_build_claim(small)
        leerie._release_build_claim(held)
        return queued, ok
    queued, ok = _run(main())
    assert len(queued) == 2
    assert ok
    assert _claims(d) == []


def _stalled_maker(d: Path) -> subprocess.Popen:
    """Another process stalled mid-claim, as a descheduled one on a loaded
    host is: it has made and locked its claim file but not yet said
    anything in it, and stays so until killed."""
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time\n"
         "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o644)\n"
         "fcntl.flock(fd, fcntl.LOCK_EX)\n"
         "print('held', flush=True)\n"
         "time.sleep(600)\n",
         str(d / "claim-a11ve0000000")],
        stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    return holder


def test_a_stalled_maker_holds_up_no_other_claim(leerie, tmp_path,
                                                 monkeypatch):
    """A 40-unit claim waits behind a held 40. Another process then stalls
    mid-claim and stays so. A new 4-unit claim is still made at once and
    waits its turn, and once the held 40 is released both are admitted
    with the stall still in place: no step of making or admitting
    a claim waits on a lock another process holds. Under one admission
    lock, a holder stalled for a second held every build up with it (#504,
    M1: most waits that outlasted the budget coming free)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)

    async def main() -> tuple[bool, bool, bool, bool]:
        held = await leerie._acquire_build_slot(_st(leerie, tmp_path, 40, "a"),
                                                label="held", cmd="build")
        waiter = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 40, "b"), label="waits", cmd="build"))
        await auntil(lambda: len(_claims(d)) == 2)
        await asyncio.sleep(10 * POLL)
        queued = not waiter.done()
        holder = await asyncio.to_thread(_stalled_maker, d)
        try:
            later = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 4, "c"), label="later", cmd="build"))
            await auntil(lambda: len(_claims(d)) == 4)
            await asyncio.sleep(10 * POLL)
            made = not later.done()
            leerie._release_build_claim(held)
            try:
                claims = await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(waiter, later)), HANG_SEC)
            except asyncio.TimeoutError:
                claims = None
            past_the_stall = claims is not None
            still_held = holder.poll() is None
        finally:
            holder.kill()
            holder.wait(HANG_SEC)
        if claims is None:
            claims = await asyncio.wait_for(asyncio.gather(waiter, later), HANG_SEC)
        # The 4 always counts the 40 before it (queued or holding); the 40
        # counts the 4 only when that one, fitting beside it, went first.
        ok = (claims[0] is not None and claims[0].ahead in (0, 1)
              and claims[1] is not None and claims[1].ahead == 1)
        for c in claims:
            leerie._release_build_claim(c)
        return queued and ok, past_the_stall, still_held, made
    ok, past_the_stall, still_held, made = _run(main())
    assert made
    assert ok
    # Admitted with the stall, which outlives `HANG_SEC`, in place.
    assert past_the_stall and still_held


def test_a_dead_claim_another_probe_holds_still_counts_for_nothing(
        leerie, tmp_path, monkeypatch):
    """A dead holder's 48-unit claim file, saying it holds, is held shared
    by another process — a probe that is not running, as on a loaded host.
    A 40-unit claim is admitted at once: a probe takes a shared lock, which
    only a holder's exclusive one refuses, so one probe never makes a dead
    claim look held to another. With an exclusive probe that claim counted
    for as long as its prober was descheduled (#504, M1: a waiter refused
    for 0.8 s with the budget free)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    dead = d / "claim-0000deadc1a1"
    dead.write_text(f"H 1 {48 * UNIT}\n")
    prober = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; "
         "fd = os.open(sys.argv[1], os.O_RDONLY); "
         "fcntl.flock(fd, fcntl.LOCK_SH); print('held', flush=True); "
         "time.sleep(600)", str(dead)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert prober.stdout.readline().strip() == "held"

        async def main():
            return await asyncio.wait_for(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 40), label="x", cmd="build"), HANG_SEC)
        try:
            claim = _run(main())
        except asyncio.TimeoutError:
            claim = None
        still_probing = prober.poll() is None
    finally:
        prober.kill()
        prober.wait(HANG_SEC)
    assert still_probing
    # Removed as dead by the first count, so it is neither ahead nor held.
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)
    assert not dead.exists()


def test_a_dead_claim_file_goes_and_a_live_one_is_locked(
        leerie, tmp_path, monkeypatch):
    """A claim file nothing locks (its holder died) is removed by the next
    count; a stalled maker's, which it still locks, is kept and counts for
    nothing until it says so. A claim's file is locked for as long as its
    maker lives."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    (d / "claim-deadbeef0000").write_text(f"Q 1 {48 * UNIT}\n")
    holder = _stalled_maker(d)
    try:
        async def main() -> tuple[list[str], bool, int]:
            claim = await asyncio.wait_for(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 4), label="x", cmd="build"), HANG_SEC)
            after = sorted(os.listdir(d))
            fd = os.open(str(claim.path), os.O_RDONLY)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    locked = False
                except OSError:
                    locked = True
            finally:
                os.close(fd)
            ahead = claim.ahead
            leerie._release_build_claim(claim)
            return after, locked, ahead
        after, locked, ahead = _run(main())
    finally:
        holder.kill()
        holder.wait(HANG_SEC)
    assert "claim-deadbeef0000" not in after
    assert "claim-a11ve0000000" in after
    assert len([n for n in after if n.startswith("claim-")]) == 2
    assert locked
    assert ahead == 0


# ---- a release wakes the waiters; place by arrival; the second count ---------

_RELEASER = r"""
import asyncio, importlib.util, os, signal, sys, time, types
from pathlib import Path
host, leerie_py, total = sys.argv[1], sys.argv[2], int(sys.argv[3])
os.environ["LEERIE_HOST_DIR"] = host
spec = importlib.util.spec_from_file_location("leerie_child", leerie_py)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
L._mem_total_bytes = lambda *a: total
L.log = lambda *a, **k: None
st = types.SimpleNamespace(run_dir=Path(host).parent / "runs" / "k",
                           data={"blt_peak": {"host": L._host_identity(),
                                 "commands": {"build": {
                                     "memory_bytes": int(sys.argv[4])}}}})
claim = asyncio.run(L._acquire_build_slot(st, label="k", cmd="build"))
print(claim.path.name, flush=True)
sys.stdin.readline()
L._release_build_claim(claim)
print("released", flush=True)
time.sleep(600)
"""


# A poll that comes after the test has given up (`HANG_SEC`): a claim admitted
# before then was woken, however slow the host is.
FAR_POLL = 10 * HANG_SEC


@pytest.mark.parametrize("end", ["release", "sigkill"])
def test_a_release_or_a_death_wakes_the_claim_waiting_on_it(
        leerie, tmp_path, monkeypatch, end):
    """Another process holds the whole budget; a claim here waits for it
    with its poll out of reach (`FAR_POLL`). When the holder releases its
    claim, or is SIGKILLed holding it, the waiting claim is admitted then,
    not at its next poll. A wait decided only by the poll held every build
    behind a release for up to a poll interval with its share free (#504,
    judged on #545)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)
    child = tmp_path / "releaser.py"
    child.write_text(_RELEASER)
    holder = subprocess.Popen(
        [sys.executable, "-I", str(child), str(d.parent), str(LEERIE_PY),
         str(leerie._BUILD_SEM_RESERVE_BYTES + BUDGET), str(BUDGET)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        name = holder.stdout.readline().strip()
        assert _claims(d) == [name]

        async def main() -> tuple[bool, object]:
            waiter = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 8), label="x", cmd="build"))
            await auntil(lambda: len(_claims(d)) == 2)
            await asyncio.sleep(10 * POLL)
            waiting = not waiter.done()
            if end == "release":
                holder.stdin.write("go\n")
                holder.stdin.flush()
            else:
                os.kill(holder.pid, signal.SIGKILL)
            try:
                return waiting, await asyncio.wait_for(
                    asyncio.shield(waiter), HANG_SEC)
            except asyncio.TimeoutError:
                waiter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await waiter
                return waiting, None
        waiting, claim = _run(main())
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(HANG_SEC)
    assert waiting
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)
    assert _claims(d) == []


# A holder of the whole budget whose claim is locked through a read-only
# descriptor beside the one it was written through. Told to, it closes the
# written one: every sign of its end is sent while its lock still stands, as
# the kernel sends a dead process's close before it drops the lock, with the
# gap between the two held open for as long as the test wants.
_SIGN_BEFORE_END = r"""
import fcntl, os, sys, time
path, state = sys.argv[1], sys.argv[2]
w = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
r = os.open(path, os.O_RDONLY)
fcntl.flock(r, fcntl.LOCK_EX | fcntl.LOCK_NB)
os.pwrite(w, state.encode().ljust(63) + b"\n", 0)
print("held", flush=True)
sys.stdin.readline()
os.close(w)
print("closed", flush=True)
time.sleep(600)
"""


def test_a_death_whose_sign_came_before_its_lock_ended_wakes_the_waiter(
        leerie, tmp_path, monkeypatch):
    """A claim waits behind a holder of the whole budget, its poll out of
    reach. The holder's claim file is closed while its lock stands, the
    waiter decides again and finds it still held, and then the holder is
    SIGKILLed, which closes nothing but the lock. The waiter is admitted at
    that death. Woken by the close, it slept on after it: the kernel reports
    a killed holder's close before it drops its lock, and a waiter that
    counted in between was never woken again (#1309)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)
    d.mkdir(parents=True)
    child = tmp_path / "holder.py"
    child.write_text(_SIGN_BEFORE_END)
    holder = subprocess.Popen(
        [sys.executable, "-I", str(child), str(d / "claim-5166beef0000"),
         f"H 1 {BUDGET}"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline() == "held\n"

        async def main() -> tuple[bool, object]:
            waiter = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 8), label="x", cmd="build"))
            await auntil(lambda: len(_claims(d)) == 2)
            await asyncio.sleep(10 * POLL)
            holder.stdin.write("go\n")
            holder.stdin.flush()
            assert holder.stdout.readline() == "closed\n"
            await asyncio.sleep(10 * POLL)
            waiting = not waiter.done()
            os.kill(holder.pid, signal.SIGKILL)
            try:
                return waiting, await asyncio.wait_for(waiter, HANG_SEC)
            except asyncio.TimeoutError:
                return waiting, None
        waiting, claim = _run(main())
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(HANG_SEC)
    assert waiting
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)
    assert _claims(d) == []


def test_a_release_ends_the_lock_while_a_copy_of_its_descriptor_is_open(
        leerie, tmp_path, monkeypatch):
    """The holder's descriptor is copied, as every child is between its fork
    and its exec, and the copy stays open. The release still admits the claim
    waiting on it. Only closed, the lock lasted as long as the copy."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)

    async def main() -> object:
        held = await leerie._acquire_build_slot(
            _st(leerie, tmp_path, 48, "h"), label="h", cmd="build")
        copy = os.dup(held.fd)
        try:
            waiter = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(leerie, tmp_path, 8), label="x", cmd="build"))
            await auntil(lambda: held.path in leerie._FLOCK_ENDS)
            await asyncio.sleep(10 * POLL)
            assert not waiter.done()
            leerie._release_build_claim(held)
            return await asyncio.wait_for(waiter, HANG_SEC)
        finally:
            os.close(copy)
    claim = _run(main())
    assert claim.ahead == 0
    leerie._release_build_claim(claim)
    assert _claims(d) == []


def test_a_cancelled_waiter_leaves_the_others_their_wait(
        leerie, tmp_path, monkeypatch):
    """Two claims of one process wait on one holder, through one thread. The
    first is cancelled: the second decides again once, for the claim that
    ended, and then waits on, to be admitted at the release, not at its poll.
    Nothing is left waiting."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)
    real_count = leerie._build_claims_ahead
    counts: list[int] = []

    def count(dd, claim):
        counts.append(claim.peak)
        return real_count(dd, claim)
    monkeypatch.setattr(leerie, "_build_claims_ahead", count)

    def flock_threads() -> set[threading.Thread]:
        return {t for t in threading.enumerate()
                if t.name == "leerie-flock-end"}

    async def main() -> tuple[int, int, object]:
        before = flock_threads()
        held = await leerie._acquire_build_slot(
            _st(leerie, tmp_path, 48, "h"), label="h", cmd="build")
        a, b = (asyncio.ensure_future(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 8, n), label=n, cmd="build"))
            for n in ("a", "b"))
        # The holder's file, and `a`'s, which `b` counts too.
        await auntil(lambda: len([p for p in leerie._FLOCK_ENDS
                                  if p.parent == d]) == 2)
        threads = len(flock_threads() - before)
        counts.clear()
        a.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await a
        await auntil(lambda: counts)
        await asyncio.sleep(10 * POLL)
        again = len(counts)
        leerie._release_build_claim(held)
        return threads, again, await asyncio.wait_for(b, HANG_SEC)
    threads, again, claim = _run(main())
    assert threads == 2
    assert again == 1
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)
    assert _claims(d) == []
    until(lambda: not [p for p in leerie._FLOCK_ENDS if p.parent == d])


def test_a_claim_going_back_to_queued_is_never_uncounted(
        leerie, tmp_path, monkeypatch):
    """A holding claim goes back to queued as a new claim file at the same
    arrival. At every step of it a later claim counts it ahead, and an
    earlier one, which counted it only as holding, counts nothing once it is
    back."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    earlier, mine, later = (leerie._make_build_claim(d, n * UNIT, at)
                            for n, at in ((1, 10), (2, 20), (3, 30)))
    leerie._write_claim_state(mine.fd, "H", 20, 2 * UNIT)
    mine.held = True
    assert list(leerie._build_claims_ahead(d, earlier)[0].values()) \
        == [2 * UNIT]
    seen: list[list[int]] = []

    def look() -> None:
        seen.append(sorted(
            leerie._build_claims_ahead(d, later)[0].values()))
    real_write, real_release = \
        leerie._write_claim_state, leerie._release_build_claim

    def write(*a):
        look()
        real_write(*a)
        look()

    def release(c):
        look()
        real_release(c)
        look()
    monkeypatch.setattr(leerie, "_write_claim_state", write)
    monkeypatch.setattr(leerie, "_release_build_claim", release)
    old = mine.path
    leerie._requeue_build_claim(mine)
    monkeypatch.undo()
    assert len(seen) == 6 and all(2 * UNIT in s for s in seen), seen
    assert seen[-1] == [1 * UNIT, 2 * UNIT]
    assert not mine.held and mine.place == (20, mine.tag)
    assert not old.exists() and mine.path.exists()
    assert leerie._build_claims_ahead(d, earlier) == ({}, False)
    for c in (earlier, mine, later):
        leerie._release_build_claim(c)
    assert _claims(d) == []


def test_a_lock_no_thread_can_wait_on_is_decided_by_the_poll(
        leerie, tmp_path, monkeypatch):
    """With no thread to be had the wait is the poll's: the claim is still
    admitted once the holder is gone."""
    d = _pin(leerie, monkeypatch, tmp_path)

    def refuse(self):
        raise RuntimeError("can't start new thread")

    async def main() -> tuple[bool, object]:
        held = await leerie._acquire_build_slot(
            _st(leerie, tmp_path, 48, "h"), label="h", cmd="build")
        monkeypatch.setattr(leerie.threading.Thread, "start", refuse)
        waiter = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 8), label="x", cmd="build"))
        await auntil(lambda: len(_claims(d)) == 2)
        await asyncio.sleep(10 * POLL)
        waiting = not waiter.done()
        leerie._release_build_claim(held)
        return waiting, await asyncio.wait_for(waiter, HANG_SEC)
    waiting, claim = _run(main())
    assert waiting and claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)


def test_a_claims_place_is_its_arrival_not_when_its_file_is_made(
        leerie, tmp_path, monkeypatch):
    """The whole budget is held. A 41-unit build arrives, then stalls before
    its claim file is made; a 40-unit build arrives after it and makes its
    claim first. Once the budget is released only one fits, and it is the
    41-unit one, which arrived first: its place was fixed when it asked, so
    a stall before its file existed cannot put a later build ahead of it.
    With a place taken from the directory at the making, the later build
    stood first (#504, judged on #545)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    real_make = leerie._make_build_claim
    real_peak = leerie._build_claim_peak
    a_asked, b_made = threading.Event(), threading.Event()

    def make(dd, peak, *rest):
        if peak == 41 * UNIT:
            assert b_made.wait(HANG_SEC)
            return real_make(dd, peak, *rest)
        claim = real_make(dd, peak, *rest)
        if peak == 40 * UNIT:
            b_made.set()
        return claim

    def peak_of(st, cmd=None):
        if st.data["blt_peak"]["commands"]["build"]["memory_bytes"] \
                == 41 * UNIT:
            a_asked.set()
        return real_peak(st, cmd)
    monkeypatch.setattr(leerie, "_make_build_claim", make)
    monkeypatch.setattr(leerie, "_build_claim_peak", peak_of)
    order: list[str] = []
    got: dict[str, object] = {}

    def take(name: str, units: int) -> None:
        got[name] = asyncio.run(leerie._acquire_build_slot(
            _st(leerie, tmp_path, units, name), label=name, cmd="build"))
        order.append(name)

    held = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 48, "h"),
                                           label="h", cmd="build"))
    a = threading.Thread(target=take, args=("a41", 41))
    b = threading.Thread(target=take, args=("b40", 40))
    a.start()
    assert a_asked.wait(HANG_SEC)
    b.start()
    try:
        assert b_made.wait(HANG_SEC)
        until(lambda: len(_claims(d)) >= 3)
        time.sleep(10 * POLL)
        assert order == []
        leerie._release_build_claim(held)
        a.join(HANG_SEC)
        time.sleep(10 * POLL)
        first = list(order)
    finally:
        for c in list(got.values()):
            leerie._release_build_claim(c)
        a.join(HANG_SEC)
        b.join(HANG_SEC)
        for c in list(got.values()):
            leerie._release_build_claim(c)
    assert first == ["a41"]
    assert order == ["a41", "b40"]


def test_two_claims_that_counted_each_other_out_never_both_hold(
        leerie, tmp_path, monkeypatch):
    """A 40-unit claim of a 48-unit budget counts a later-placed queued
    40-unit claim as nothing and fits. Before it says it is holding, the
    other — which counted before this one's file existed — says it is
    holding too. The second count then finds 80 of 48: this claim is not
    admitted while the other holds. When the other, finding this earlier
    claim holding, goes back to queued, this one is admitted (its
    going back wakes it; the poll is out of reach). Without the second
    count both would run, 80 units of a 48-unit budget."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)
    d.mkdir(parents=True)
    later = time.monotonic_ns() + 10 ** 12
    other = leerie._make_build_claim(d, 40 * UNIT, later)
    other_tag = other.tag
    real_write = leerie._write_claim_state
    raced: list[bool] = []

    def write(fd, state, arrival=0, peak=0):
        if state == "H" and fd != other.fd and not raced:
            raced.append(True)
            real_write(other.fd, "H", later, 40 * UNIT)
        return real_write(fd, state, arrival, peak)
    monkeypatch.setattr(leerie, "_write_claim_state", write)

    async def main() -> tuple[bool, object]:
        mine = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 40), label="x", cmd="build"))
        # The other one counts again: an earlier claim holds, so it goes
        # back to queued, as `_acquire_build_slot` does.
        ahead = await auntil(lambda: [a for a, earlier in [
            leerie._build_claims_ahead(d, other)] if earlier])
        assert [list(a.values()) for a in ahead] == [[40 * UNIT]]
        await asyncio.sleep(10 * POLL)
        held_apart = not mine.done()
        leerie._requeue_build_claim(other)
        try:
            return held_apart, await asyncio.wait_for(
                asyncio.shield(mine), HANG_SEC)
        except asyncio.TimeoutError:
            mine.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await mine
            return held_apart, None
    try:
        held_apart, claim = _run(main())
    finally:
        leerie._release_build_claim(other)
    assert raced
    assert other.tag != other_tag and other.place[0] == later
    assert held_apart
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)


def test_a_holding_claim_goes_back_for_an_earlier_queued_one_and_wakes_it(
        leerie, tmp_path, monkeypatch):
    """Two real claims of a 48-unit budget, the poll out of reach. A 41-unit
    build arrives first and stalls before its claim file exists; a 40-unit
    build arrives after it, counts nothing and says it is holding. The 41-unit
    claim then appears queued, and counts the 40 holding: it waits. The
    40-unit claim's second count finds the earlier queued 41: it goes back
    to queued for it and wakes it, and the 41 is admitted; the 40 after
    it. Kept holding for an earlier claim that is only queued,
    the two counted each other forever (81 of 48); going back without
    waking anyone, the 41 waited out its poll."""
    d = _pin(leerie, monkeypatch, tmp_path)
    monkeypatch.setattr(leerie, "_BUILD_SEM_POLL_SEC", FAR_POLL)
    real_make = leerie._make_build_claim
    real_peak = leerie._build_claim_peak
    real_write = leerie._write_claim_state
    real_count = leerie._build_claims_ahead
    real_requeue = leerie._requeue_build_claim
    a_asked, b_holds, a_made, a_saw_b = (threading.Event() for _ in range(4))
    stepped_back: list[bool] = []
    b_fd: list[int] = []

    def peak_of(st, cmd=None):
        if st.data["blt_peak"]["commands"]["build"]["memory_bytes"] \
                == 41 * UNIT:
            a_asked.set()
        return real_peak(st, cmd)

    def make(dd, peak, *rest):
        if peak == 41 * UNIT:
            assert b_holds.wait(HANG_SEC)
            claim = real_make(dd, peak, *rest)
            a_made.set()
            return claim
        claim = real_make(dd, peak, *rest)
        b_fd.append(claim.fd)
        return claim

    def write(fd, state, arrival=0, peak=0):
        real_write(fd, state, arrival, peak)
        if b_fd and fd == b_fd[0] and state == "H":
            b_holds.set()
            assert a_made.wait(HANG_SEC)
        return None

    def requeue(claim):
        # B goes back only once A has counted it holding, so A is waiting
        # on it when it does.
        assert claim.fd == b_fd[0] and a_saw_b.wait(HANG_SEC)
        real_requeue(claim)
        stepped_back.append(True)

    def count(dd, claim):
        ahead, earlier = real_count(dd, claim)
        if claim.peak == 41 * UNIT and 40 * UNIT in ahead.values():
            a_saw_b.set()
        return ahead, earlier
    monkeypatch.setattr(leerie, "_build_claim_peak", peak_of)
    monkeypatch.setattr(leerie, "_make_build_claim", make)
    monkeypatch.setattr(leerie, "_write_claim_state", write)
    monkeypatch.setattr(leerie, "_requeue_build_claim", requeue)
    monkeypatch.setattr(leerie, "_build_claims_ahead", count)
    got: dict[str, object] = {}

    def take(name: str, units: int) -> None:
        got[name] = asyncio.run(leerie._acquire_build_slot(
            _st(leerie, tmp_path, units, name), label=name, cmd="build"))

    a = threading.Thread(target=take, args=("a41", 41), daemon=True)
    b = threading.Thread(target=take, args=("b40", 40), daemon=True)
    a.start()
    try:
        assert a_asked.wait(HANG_SEC)
        b.start()
        a.join(HANG_SEC)
        a_first = "a41" in got and "b40" not in got
        if "a41" in got:
            leerie._release_build_claim(got["a41"])
        b.join(HANG_SEC)
    finally:
        for c in list(got.values()):
            leerie._release_build_claim(c)
        for c in [x for x in os.listdir(d) if x.startswith("claim-")]:
            # A wedged claim (the defect) is ended by unlinking it, so its
            # thread's next count lets it through and the test can end.
            with contextlib.suppress(OSError):
                os.unlink(d / c)
        a.join(FAR_POLL)
        b.join(FAR_POLL)
        for c in list(got.values()):
            leerie._release_build_claim(c)
    assert stepped_back, "the holding 40 never went back for the queued 41"
    assert a_first
    assert "b40" in got


def test_a_live_claim_that_cannot_be_opened_is_never_left_uncounted(
        leerie, tmp_path, monkeypatch):
    """A 40-unit claim holds. Opening its file to probe it fails with
    EMFILE (a process at its descriptor limit). A 40-unit claim is then not
    admitted beside it as if the budget were free: the semaphore is
    unusable, which is logged, and the build runs ungated. Taking any
    failure to open as a released claim admitted 80 of 48."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    held = leerie._make_build_claim(d, 40 * UNIT, time.monotonic_ns())
    leerie._write_claim_state(held.fd, "H", held.place[0], 40 * UNIT)
    real_open = os.open
    logged: list[str] = []

    def failing_open(path, flags, *a, **k):
        if (os.path.basename(str(path)) == held.path.name
                and not flags & (os.O_WRONLY | os.O_RDWR)):
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real_open(path, flags, *a, **k)
    monkeypatch.setattr(os, "open", failing_open)
    monkeypatch.setattr(leerie, "log", lambda m, *a, **k: logged.append(m))
    try:
        claim = _run(asyncio.wait_for(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 40), label="x", cmd="build"), HANG_SEC))
    finally:
        monkeypatch.setattr(os, "open", real_open)
        leerie._release_build_claim(held)
    if claim is not None:
        leerie._release_build_claim(claim)
    assert claim is None
    assert any("build semaphore unusable" in m and "runs ungated" in m
               for m in logged), logged
    assert _claims(d) == []


def test_a_later_admission_opens_no_slot_file(leerie, tmp_path,
                                               monkeypatch):
    """The fence on an older release's slot files is opened once per
    process and directory; a later claim only locks the descriptors it
    kept. Opening all 64 again, which takes the host directory's lock every
    count needs too, was most of an admission's time on a loaded host
    (#504, measured on the code judged on #545)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    first = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 4), label="x",
                                            cmd="build"))
    leerie._release_build_claim(first)
    assert _legacy_free_slots(d, 64) == list(range(64))
    real_open = os.open
    opened: list[str] = []

    def counting_open(path, *a, **k):
        if os.path.basename(str(path)).startswith("slot-"):
            opened.append(str(path))
        return real_open(path, *a, **k)
    monkeypatch.setattr(os, "open", counting_open)
    claim = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 4), label="y",
                                            cmd="build"))
    monkeypatch.setattr(os, "open", real_open)
    try:
        assert claim is not None
        assert opened == []
        # And the fence still holds: no slot it covers is free to an older
        # release's run.
        assert _legacy_free_slots(d, 64) == []
    finally:
        leerie._release_build_claim(claim)
    assert _legacy_free_slots(d, 64) == list(range(64))


def _slot_fds_open() -> dict[str, int]:
    """This process's open descriptors on `build-slots/slot-*` files, counted
    per directory."""
    out: dict[str, int] = {}
    for name in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):
            target = os.readlink(f"/proc/self/fd/{name}")
            if "/build-slots/slot-" in target:
                parent = target.rsplit("/", 1)[0]
                out[parent] = out.get(parent, 0) + 1
    return out


def _claim_in(leerie, monkeypatch, tmp_path: Path,
              name: str) -> tuple[object, Path]:
    """A real claim made in its own host directory `<tmp_path>/<name>`."""
    host = tmp_path / name
    host.mkdir()
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    claim = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 4, name=name),
                                            label=name, cmd="build"))
    assert claim is not None and claim.fence
    return claim, host / "build-slots"


def test_claims_in_one_directory_after_another_keep_one_set_of_slot_files(
        leerie, tmp_path, monkeypatch):
    """A process that claims in one directory after another (a test process,
    a fresh state root per test) keeps the 64 slot descriptors of the last
    only: each directory none of its claims holds fences nothing. Kept for
    every directory, they ran a 1024-descriptor process out after about 15
    (#568)."""
    _pin(leerie, monkeypatch, tmp_path)
    for i in range(5):
        claim, d = _claim_in(leerie, monkeypatch, tmp_path, f"h{i}")
        leerie._release_build_claim(claim)
    assert _slot_fds_open() == {os.path.realpath(d): 64}
    # The last directory's are kept: its next claim opens no slot file.
    real_open = os.open
    opened: list[str] = []

    def counting_open(path, *a, **k):
        if os.path.basename(str(path)).startswith("slot-"):
            opened.append(str(path))
        return real_open(path, *a, **k)
    monkeypatch.setattr(os, "open", counting_open)
    again = _run(leerie._acquire_build_slot(_st(leerie, tmp_path, 4, name="h4"),
                                            label="again", cmd="build"))
    monkeypatch.setattr(os, "open", real_open)
    leerie._release_build_claim(again)
    assert opened == []


def test_a_held_claims_fence_survives_a_claim_in_another_directory(
        leerie, tmp_path, monkeypatch):
    """Claiming in another directory closes only the slot descriptors of
    directories no claim holds: a claim still held in the first keeps all
    64 locked, so an older release's run there can take none of them."""
    _pin(leerie, monkeypatch, tmp_path)
    held, a = _claim_in(leerie, monkeypatch, tmp_path, "ha")
    try:
        other, b = _claim_in(leerie, monkeypatch, tmp_path, "hb")
        leerie._release_build_claim(other)
        open_now = _slot_fds_open()
        assert open_now[os.path.realpath(a)] == 64
        assert open_now[os.path.realpath(b)] == 64
        assert _legacy_free_slots(a, 64) == []
    finally:
        leerie._release_build_claim(held)
    assert _legacy_free_slots(a, 64) == list(range(64))


# ---- an older release's runs during the upgrade -------------------------------

_LEGACY_TRY = (
    "import fcntl, os, sys\n"
    "d, n = sys.argv[1], int(sys.argv[2])\n"
    "got = []\n"
    "for i in range(n):\n"
    "    fd = os.open(os.path.join(d, f'slot-{i}'), os.O_RDONLY | os.O_CREAT,"
    " 0o644)\n"
    "    try:\n"
    "        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "        got.append(i)\n"
    "    except OSError:\n"
    "        pass\n"
    "    os.close(fd)\n"
    "print(got)\n")


def _legacy_free_slots(d: Path, n: int) -> list[int]:
    """The slots an older release's run with count `n` could take now."""
    out = subprocess.run([sys.executable, "-c", _LEGACY_TRY, str(d), str(n)],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_an_admitted_claim_shuts_out_an_older_releases_run(
        leerie, tmp_path, monkeypatch):
    """While a claim of this rule is held, an older run with a count of 70
    can take none of its first 64 slots (only those beyond the shared
    holds); once it is released, every one is free to it again."""
    d = _pin(leerie, monkeypatch, tmp_path)

    async def main() -> list[int]:
        async with leerie._host_build_slot(_st(leerie, tmp_path, 4), label="x",
                                           cmd="build"):
            return await asyncio.to_thread(_legacy_free_slots, d, 70)
    assert _run(main()) == list(range(64, 70))
    assert _legacy_free_slots(d, 16) == list(range(16))


@pytest.mark.parametrize("slot", [0, 7, 70])
def test_a_claim_waits_while_an_older_releases_run_holds_a_slot(
        leerie, tmp_path, monkeypatch, slot):
    """An older run holds a slot (`slot-0`, one inside the 64 an admitted
    claim holds shared, one beyond them): the claim waits
    at every poll while it lives, with the whole budget free, and is
    admitted once it is gone."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; "
         "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_CREAT, 0o644); "
         "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); "
         "time.sleep(600)", str(d / f"slot-{slot}")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        polls: list[float] = []

        async def _sleep(sec):
            if sec == POLL:
                polls.append(sec)
                if len(polls) == 5:
                    holder.kill()
                    holder.wait()
            await asyncio.sleep(0)
        claim = _run(asyncio.wait_for(leerie._acquire_build_slot(
            _st(leerie, tmp_path, 4), label="x", cmd="build",
            sleep=_sleep), HANG_SEC))
        try:
            assert claim is not None and claim.ahead == 0
            assert len(polls) == 5
        finally:
            leerie._release_build_claim(claim)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()
