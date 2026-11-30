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
  a maker stalled mid-claim holds up no other claim, and a claim named
  behind a later one is made again behind it;
- a run of an older release (the slot protocol) and a run of this rule
  exclude each other, both ways, checked at every poll.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import random
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, _run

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
        data={"blt_peak": {"memory_bytes": cfg["peak"]}})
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
            async with L._host_build_slot(st, label="m1"):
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
                    os.kill(victim, signal.SIGKILL)
                    pid2proc[victim][0].wait()
                    # The kernel frees a dead build's memory: its share
                    # leaves the holders' own accounting with it.
                    fd = os.open(str(ledger), os.O_RDWR)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX)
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


def _st(tmp_path: Path, peak_units: float, name: str = "r"):
    run_dir = tmp_path / "state" / "runs" / name
    run_dir.mkdir(parents=True, exist_ok=True)
    return types.SimpleNamespace(
        run_dir=run_dir,
        data={"blt_peak": {"memory_bytes": int(peak_units * UNIT)}})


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
    claim = _run(leerie._acquire_build_slot(_st(tmp_path, 48), label="x",
                                            sleep=_never))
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
                           data={"blt_peak": {"memory_bytes": 1 << 50}})
claim = asyncio.run(L._acquire_build_slot(st, label="k"))
print(claim.path.name, flush=True)
time.sleep(60)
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
        claim = _run(leerie._acquire_build_slot(_st(tmp_path, 48), label="x",
                                                sleep=_sleep))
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
    _pin(leerie, monkeypatch, tmp_path)

    async def main() -> tuple[bool, list[str]]:
        order: list[str] = []
        held = await leerie._acquire_build_slot(_st(tmp_path, 40, "a"),
                                                label="40")
        small = await asyncio.wait_for(leerie._acquire_build_slot(
            _st(tmp_path, 3, "b"), label="3"), 1)
        alone = small is not None and small.ahead == 1
        leerie._release_build_claim(small)

        async def take(units: int, name: str, after: float) -> None:
            await asyncio.sleep(after)
            async with leerie._host_build_slot(_st(tmp_path, units, name),
                                               label=name):
                order.append(name)
                await asyncio.sleep(0.05)
        big = asyncio.ensure_future(take(48, "big", 0))
        smalls = [asyncio.ensure_future(take(3, f"s{i}", 0.05 + 0.02 * i))
                  for i in range(3)]
        await asyncio.sleep(0.4)
        waiting = list(order)
        leerie._release_build_claim(held)
        await asyncio.wait_for(asyncio.gather(big, *smalls), 5)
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
        held = await leerie._acquire_build_slot(_st(tmp_path, 40, "a"),
                                                label="held")
        waiter = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(tmp_path, 40, "b"), label="waits"))
        await asyncio.sleep(0.1)
        queued = _claims(d)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        small = await asyncio.wait_for(leerie._acquire_build_slot(
            _st(tmp_path, 8, "c"), label="after"), 1)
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
    host is: it holds `admission.lock` (the lock an earlier form of this
    rule took) and its own `pending-` file exclusive, until killed."""
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time\n"
         "for p in sys.argv[1:]:\n"
         "    fd = os.open(p, os.O_RDONLY | os.O_CREAT, 0o644)\n"
         "    fcntl.flock(fd, fcntl.LOCK_EX)\n"
         "print('held', flush=True)\n"
         "time.sleep(60)\n",
         str(d / "admission.lock"), str(d / "pending-a11ve0000000")],
        stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    return holder


def test_a_stalled_maker_holds_up_no_other_claim(leerie, tmp_path,
                                                 monkeypatch):
    """A 40-unit claim waits behind a held 40. Another process then stalls
    mid-claim and stays so. A new 4-unit claim is still made at once and
    waits its turn, and once the held 40 is released both are admitted
    within a few polls, with the stall still in place: no step of making or
    admitting a claim waits on a lock another process holds. Under one
    admission lock, a holder stalled for a second held every build up with
    it (#504, M1: most waits that outlasted the budget coming free)."""
    d = _pin(leerie, monkeypatch, tmp_path)

    async def main() -> tuple[bool, float | None, bool, bool]:
        held = await leerie._acquire_build_slot(_st(tmp_path, 40, "a"),
                                                label="held")
        waiter = asyncio.ensure_future(leerie._acquire_build_slot(
            _st(tmp_path, 40, "b"), label="waits"))
        await asyncio.sleep(10 * POLL)
        queued = len(_claims(d)) == 2 and not waiter.done()
        holder = await asyncio.to_thread(_stalled_maker, d)
        try:
            later = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(tmp_path, 4, "c"), label="later"))
            await asyncio.sleep(10 * POLL)
            made = len(_claims(d)) == 3 and not later.done()
            leerie._release_build_claim(held)
            t0 = time.monotonic()
            try:
                claims = await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(waiter, later)), 2.0)
                waited: float | None = time.monotonic() - t0
            except asyncio.TimeoutError:
                claims, waited = None, None
            still_held = holder.poll() is None
        finally:
            holder.kill()
            holder.wait(10)
        if claims is None:
            claims = await asyncio.wait_for(asyncio.gather(waiter, later), 5)
        ok = (claims[0] is not None and claims[0].ahead == 0
              and claims[1] is not None and claims[1].ahead == 1)
        for c in claims:
            leerie._release_build_claim(c)
        return queued and ok, waited, still_held, made
    ok, waited, still_held, made = _run(main())
    assert made
    assert ok
    assert still_held
    # Admitted with the stall in place, and promptly: a poll is 0.03 s;
    # 1 s leaves room for a loaded host and none for the 60 s stall.
    assert waited is not None and waited < 1.0


def test_a_claim_named_behind_a_later_one_is_made_again_behind_it(
        leerie, tmp_path, monkeypatch):
    """Another maker names its 48-unit claim with a later place than this
    one's (the same `seq`, a greater tag) between this one's listing and
    its naming, and may already be admitted without counting this one. So
    this claim, finding it once named, is made again behind it: it then
    counts the 48 units and waits for them. Kept where it was, its 8 units
    would be admitted beside the 48 — over the budget."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    other = d / "pending-0therma4e000"
    maker = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; "
         "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_CREAT, 0o644); "
         "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); "
         "time.sleep(60)", str(other)],
        stdout=subprocess.PIPE, text=True)
    real_rename = os.rename
    named: list[str] = []

    def rename(src, dst):
        base = os.path.basename(str(dst))
        if base.startswith("claim-") and not named:
            seq = base.split("-")[1]
            theirs = d / f"claim-{seq}-{48 * UNIT}-ffffffffffff"
            real_rename(str(other), str(theirs))
            named.append(theirs.name)
        return real_rename(src, dst)
    try:
        assert maker.stdout.readline().strip() == "held"
        monkeypatch.setattr(os, "rename", rename)

        async def main() -> tuple[bool, object]:
            asker = asyncio.ensure_future(leerie._acquire_build_slot(
                _st(tmp_path, 8), label="x"))
            await asyncio.sleep(10 * POLL)
            waiting = not asker.done()
            maker.kill()
            await asyncio.to_thread(maker.wait, 10)
            return waiting, await asyncio.wait_for(asker, 5)
        waiting, claim = _run(main())
    finally:
        if maker.poll() is None:
            maker.kill()
        maker.wait(10)
    assert named
    # Made again one place past the other's: 1 -> 2.
    assert claim is not None and claim.seq == 2
    leerie._release_build_claim(claim)
    assert waiting


def test_a_dead_claim_another_probe_holds_still_counts_for_nothing(
        leerie, tmp_path, monkeypatch):
    """A dead holder's 48-unit claim file is held, shared, by another
    process — a probe that is not running, as on a loaded host. A 40-unit
    claim behind it is admitted at once: a probe takes a shared lock, which
    only a holder's exclusive one refuses, so one probe never makes a dead
    claim look held to another. With an exclusive probe that claim counted
    for as long as its prober was descheduled (#504, M1: a waiter refused
    for 0.8 s with the budget free)."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    dead = d / f"claim-000000000001-{48 * UNIT}-0000deadc1a1"
    dead.write_text("")
    prober = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; "
         "fd = os.open(sys.argv[1], os.O_RDONLY); "
         "fcntl.flock(fd, fcntl.LOCK_SH); print('held', flush=True); "
         "time.sleep(60)", str(dead)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert prober.stdout.readline().strip() == "held"

        async def main():
            return await asyncio.wait_for(leerie._acquire_build_slot(
                _st(tmp_path, 40), label="x"), 1.0)
        try:
            claim = _run(main())
        except asyncio.TimeoutError:
            claim = None
        still_probing = prober.poll() is None
    finally:
        prober.kill()
        prober.wait(10)
    assert still_probing
    # Removed as dead by the first scan, so it is neither ahead nor held.
    assert claim is not None and claim.ahead == 0
    leerie._release_build_claim(claim)
    assert not dead.exists()


def test_a_dead_makers_pending_file_goes_and_a_claim_is_locked_when_named(
        leerie, tmp_path, monkeypatch):
    """A claim is made at once beside a maker stalled mid-claim. A
    `pending-` file nothing locks (a maker that died before naming its
    claim) is removed by the next scan; the stalled maker's, which it still
    locks, is kept. A claim file never exists unlocked while its maker
    lives: it is locked before it bears a claim's name."""
    d = _pin(leerie, monkeypatch, tmp_path)
    d.mkdir(parents=True)
    (d / "pending-deadbeef0000").write_text("")
    holder = _stalled_maker(d)
    try:
        async def main() -> tuple[list[str], bool]:
            claim = await asyncio.wait_for(leerie._acquire_build_slot(
                _st(tmp_path, 4), label="x"), 1.0)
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
            leerie._release_build_claim(claim)
            return after, locked
        after, locked = _run(main())
    finally:
        holder.kill()
        holder.wait(10)
    assert "pending-deadbeef0000" not in after
    assert "pending-a11ve0000000" in after
    assert len([n for n in after if n.startswith("claim-")]) == 1
    assert [n for n in after if n.startswith("claim-000000000001-")]
    assert locked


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
        async with leerie._host_build_slot(_st(tmp_path, 4), label="x"):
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
         "time.sleep(60)", str(d / f"slot-{slot}")],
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
            _st(tmp_path, 4), label="x", sleep=_sleep), 10))
        try:
            assert claim is not None and claim.ahead == 0
            assert len(polls) == 5
        finally:
            leerie._release_build_claim(claim)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()
