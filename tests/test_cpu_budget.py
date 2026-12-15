"""CPU is one host-wide budget, and a command waits for its share of it
(DESIGN §6).

#508: 32 vCPUs with 10–15 runs ran at load 50–70 under 49–69% steal, because
every run sized its commands as if it were alone. The rule: one budget of
the host's usable CPUs (measured: steal over a recent window, the commands'
cgroup quota), divided among the host's runs, each claim admitted strictly
in arrival order and only with its whole entitlement, its CPUs fixed from
then until it ends, each command pinned to what it was granted before it
runs anything.

Real processes, real `flock`s, real affinity, real `/proc/stat` and the
real shim; several real orchestrator processes share one ledger directory
where the rule is about more than one. Nothing of the ledger is stubbed: a
fixed `budget.json` (a figure dated in the future, so none re-measures it)
stands in for a host's measured budget where a test needs a known one.
"""
from __future__ import annotations

import ast
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.conftest import _run
from tests.source_calls import call_at

REPO = Path(__file__).resolve().parent.parent
LEERIE_PY = REPO / "orchestrator" / "leerie.py"
SHIM = REPO / "scripts" / "landlock_exec.py"
WORKER_SHELL = REPO / "scripts" / "worker-shell.py"
CPUS = sorted(os.sched_getaffinity(0))
needs_cpus = pytest.mark.skipif(
    len(CPUS) < 4, reason="the budget's division needs at least four CPUs")


def _fix_budget(ledger: Path, budget: int, cpus: list[int] | None = None
                ) -> None:
    """A measured figure of `budget` CPUs that none re-measures."""
    ledger.mkdir(parents=True, exist_ok=True)
    (ledger / "budget.json").write_text(json.dumps({
        "budget": budget, "cpus": cpus or CPUS, "steal": 0.0,
        "quota": None, "window_sec": 5.0, "sample": [0, 0, len(CPUS)],
        "at": time.time() + 3600}))


@pytest.fixture
def ledger(leerie, tmp_path, monkeypatch):
    d = tmp_path / "host" / "cpu-ledger"
    monkeypatch.setattr(leerie, "_CPU_LEDGER_DIR", d)
    monkeypatch.setattr(leerie, "_CPU_QUOTA", (time.monotonic() + 3600,
                                                None))
    monkeypatch.setattr(leerie, "_CPU_RUN_RECORD", None)
    monkeypatch.setattr(leerie, "_CPU_LIVE_WORKERS", 0)
    yield d
    rec = leerie._CPU_RUN_RECORD
    if rec is not None:
        with contextlib.suppress(OSError):
            os.close(rec[2])


def _runs(d: Path) -> list[str]:
    return sorted(n for n in os.listdir(d)
                  if n.startswith("r") and n[1:13].isdigit())


def _ledger_view(d: Path) -> tuple[list[str], list[tuple[int, str, dict]]]:
    """The runs and the claim records in one view under the ledger lock."""
    import fcntl
    lk = os.open(str(d / "ledger.lock"), os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(lk, fcntl.LOCK_SH)
        runs = _runs(d)
        recs = []
        for n in sorted(os.listdir(d)):
            if n.startswith("c") and n[1:13].isdigit():
                try:
                    recs.append((int(n[1:13]), n,
                                 json.loads((d / n).read_text() or "{}")))
                except (OSError, ValueError):
                    continue
    finally:
        os.close(lk)
    return runs, recs


def _records(d: Path) -> list[tuple[int, str, dict]]:
    """The ledger's records as a reader under its lock sees them (shared:
    no writer is mid-write), without reaping: `(seq, name, record)`."""
    return _ledger_view(d)[1]


# --- the figure ------------------------------------------------------------

def test_an_entitlement_is_the_runs_share_divided_by_its_live_demand(leerie):
    """`⌊budget / runs⌋`, the remainder to the oldest runs; within it, the
    share divided by what the run has live (its live workers and its claims
    that are not a worker's command), never by `max_parallel`; a ceiling
    caps it; a process with no run record counts as one run more."""
    e = leerie._cpu_entitlement
    # A lone run: the whole budget for its measurement.
    assert e(32, 1, 0, None, 1) == 32
    # Four runs: a quarter each, from the first claim on.
    assert [e(32, 4, r, None, 1) for r in range(4)] == [8, 8, 8, 8]
    assert [e(30, 4, r, None, 1) for r in range(4)] == [8, 8, 7, 7]
    # A capped command: the run's unit, at most its own ceiling. Eight runs
    # on 32 CPUs, one command each: 4 (the superseded reserve for
    # `max_parallel` 5 absent workers gave 1).
    assert e(32, 1, 0, 6, 1) == 6
    assert [e(32, 8, r, 6, 1) for r in range(8)] == [4] * 8
    assert e(32, 2, 1, 6, 4) == 4
    assert e(32, 1, 0, 1, 1) == 1
    # A measurement beside live workers: one unit each.
    assert e(32, 1, 0, None, 4) == 8
    assert e(32, 1, 0, None, 40) == 1
    # No run record: one more run than the ledger shows, the newest.
    assert e(32, 0, None, None, 1) == 32
    assert e(32, 3, None, None, 1) == 8
    for budget in (1, 5, 17, 32):
        for runs in (1, 2, 3, 7):
            shares = [e(budget, runs, r, None, 1) for r in range(runs)]
            if budget >= runs:
                assert sum(shares) == budget
            assert all(x >= 1 for x in shares)
    # Live demand is never below one.
    assert e(32, 1, 0, None, 0) == 32


def test_a_runs_share_now_has_no_floor_and_the_shares_sum_to_the_budget(
        leerie):
    """The share a run holds against the others right now (#578): the
    budget divided by the runs, the oldest taking the remainder, and zero
    for the newest when there are more runs than CPUs, so the shares always
    sum to the budget. A claim's own size still never drops below one."""
    s = leerie._cpu_run_share
    assert [s(32, 1, 0)] == [32]
    assert [s(32, 5, r) for r in range(5)] == [7, 7, 6, 6, 6]
    assert [s(2, 3, r) for r in range(3)] == [1, 1, 0]
    for budget in (1, 2, 5, 17, 32):
        for runs in (1, 2, 3, 7, 40):
            assert sum(s(budget, runs, r) for r in range(runs)) == budget
    assert leerie._cpu_entitlement(2, 3, 2, None, 1) == 1


def test_usable_cpus_are_the_cpus_within_the_quota(leerie):
    u = leerie._usable_cpus
    assert u(32, None) == 32
    assert u(32, 6.5) == 6
    assert u(32, 30.0) == 30
    assert u(8, 0.2) == 1


def test_the_figure_is_one_per_host_and_re_read_once_stale(leerie, tmp_path):
    """The CPUs within the quota, steal not subtracted; younger than the
    refresh period it is read as it is."""
    d = tmp_path / "ledger"
    d.mkdir()
    f = leerie._cpu_budget_figure(d, None, now=1000.0, cpus=list(range(8)))
    assert f["budget"] == 8 and "steal" not in f
    assert json.loads((d / "budget.json").read_text())["budget"] == 8
    f = leerie._cpu_budget_figure(d, 3.5, now=1003.0, cpus=list(range(8)))
    assert f["budget"] == 8
    f = leerie._cpu_budget_figure(d, 3.5, now=1010.0, cpus=list(range(8)))
    assert f["budget"] == 3 and f["quota"] == 3.5


def test_a_first_claim_on_a_fresh_host_gets_every_cpu(leerie, ledger):
    """The real affinity, no stand-in figure: a lone claim gets every CPU
    this process has."""
    c = leerie._cpu_claim("first", None)
    try:
        fig = json.loads((ledger / "budget.json").read_text())
        assert fig["budget"] == len(CPUS)
        assert sorted(c.cpus) == CPUS
    finally:
        leerie._cpu_release(c)
    assert not [n for n in os.listdir(ledger) if n.startswith("c")]


# --- the ledger, across processes -------------------------------------------

_CHILD = textwrap.dedent("""
    import importlib.util, json, os, subprocess, sys, time
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("leerie", sys.argv[1])
    L = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(L)
    if hasattr(L, "_configure_cpu_ledger"):  # absent before the budget
        L._configure_cpu_ledger(Path(sys.argv[2]))
        L._CPU_QUOTA = (time.monotonic() + 3600, None)
    mode, out = sys.argv[3], sys.argv[4]
    """)


def _child(script: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", _CHILD + textwrap.dedent(script),
         str(LEERIE_PY), *args], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)


# Each run registers, waits until every run has (runs start long before
# their first command), then runs commands through the real
# `_run_streaming`, each wanting every CPU. Each command samples what it sees
# through its whole life. A run whose commands have ended stays registered
# until the test writes `over`: a run's share is of the runs there are, so one
# that left early would rightly hand the others more than a fourth.
_RUNS = r"""
import asyncio
L._cpu_register_run()
Path(out + ".reg").write_text("1")
while len(list(Path(out).parent.glob("*.reg"))) < int(sys.argv[5]):
    time.sleep(0.01)
probe = ("import json, os, shutil, subprocess, sys, time\n"
         "node = shutil.which('node')\n"
         "seen = []\n"
         "end = time.monotonic() + float(sys.argv[1])\n"
         "while True:\n"
         "    n = int(subprocess.run(['nproc'], capture_output=True, "
         "text=True).stdout)\n"
         "    ap = (int(subprocess.run([node, '-e', 'console.log(require(\"os\")"
         ".availableParallelism())'], capture_output=True, text=True).stdout)"
         " if node else None)\n"
         "    seen.append({'aff': sorted(os.sched_getaffinity(0)), "
         "'cpu_count': (os.cpu_count() if sys.version_info >= (3, 13) "
         "else int(os.environ['PYTHON_CPU_COUNT'])), 'nproc': n, 'ap': ap})\n"
         "    if time.monotonic() > end and len(seen) >= 3: break\n"
         "print('SEEN ' + json.dumps(seen))\n")
async def one(i):
    rc, tail = await L._run_streaming(
        [sys.executable, "-c", probe, str(0.3 + (i % 3) * 0.2)],
        grants=L.WorkerGrants(("/",), ()), label=f"{mode}-{i}",
        verbosity="quiet", cpu_share=False, tail_lines=4)
    seen = json.loads(tail.split("SEEN ", 1)[1].splitlines()[0])
    return rc, seen
async def main():
    res = await asyncio.gather(*(one(i) for i in range(int(mode))))
    Path(out).write_text(json.dumps(res))
asyncio.run(main())
while not (Path(out).parent / "over").exists():
    time.sleep(0.01)
"""


@needs_cpus
def test_concurrent_runs_never_hold_more_than_the_budget(leerie, tmp_path):
    """Four orchestrator processes, each a registered run running three
    commands at once that would each take every CPU. Sampled throughout:
    the CPUs each run holds, counted up to its share now, never sum past
    the budget (#578: what a run holds past its share — here its claims'
    unit floors at one CPU — is not its to keep from a run within its
    share, so a CPU may be time-shared between two runs, never between two
    claims of one run); within a run a claim is admitted only once every
    older claim of that run is (FIFO); and a claim's CPUs never change while
    it is held. Every command saw exactly what it was granted — its
    affinity, `nproc`, `os.cpu_count()` and Node's `availableParallelism()`
    — at every sample of its life, never more than its run's quarter of the
    budget, which its run's live claims divide."""
    d = tmp_path / "host" / "cpu-ledger"
    budget = min(8, len(CPUS))
    _fix_budget(d, budget)
    procs = [_child(_RUNS, str(d), "3", str(tmp_path / f"out{k}"), "4")
             for k in range(4)]
    over, twice, unfair, moved, samples = [], [], [], [], 0
    first: dict[str, list[int]] = {}
    while (all(p.poll() is None for p in procs)
           and not all((tmp_path / f"out{k}").exists() for k in range(4))):
        runs, recs = _ledger_view(d)
        samples += 1
        share = {n: leerie._cpu_run_share(budget, len(runs), i)
                 for i, n in enumerate(runs)}
        held = {n: 0 for n in runs}
        for r in recs:
            if r[2].get("run") in held:
                held[r[2]["run"]] += len(r[2].get("cpus") or [])
        if sum(min(held[n], share[n]) for n in runs) > budget:
            over.append((held, share))
        per_run: dict[str, list[int]] = {}
        for r in recs:
            per_run.setdefault(r[2].get("run"), []).extend(
                r[2].get("cpus") or [])
        for run, xs in per_run.items():
            if len(xs) != len(set(xs)):
                twice.append((run, xs))
        for run in per_run:
            granted = [bool(r[2].get("cpus")) for r in recs
                       if r[2].get("run") == run]
            if any(g and not all(granted[:i])
                   for i, g in enumerate(granted)):
                unfair.append([(r[0], r[2].get("run"), r[2].get("cpus"))
                               for r in recs])
        for _s, name, r in recs:
            if r.get("cpus"):
                if first.setdefault(name, r["cpus"]) != r["cpus"]:
                    moved.append((name, first[name], r["cpus"]))
        time.sleep(0.01)
    (tmp_path / "over").write_text("")
    for p in procs:
        assert p.wait() == 0, p.stderr.read()[-3000:]
    seen = [s for k in range(4)
            for s in json.loads((tmp_path / f"out{k}").read_text())]
    assert len(seen) == 12 and all(rc == 0 for rc, _ in seen)
    assert samples > 20 and len(first) == 12
    assert over == [] and twice == [] and unfair == [] and moved == []
    node = shutil.which("node") is not None
    for _rc, life in seen:
        assert len(life) >= 3
        aff = life[0]["aff"]
        assert 1 <= len(aff) <= -(-budget // 4)
        for s in life:
            assert s["aff"] == aff
            assert s["nproc"] == s["cpu_count"] == len(aff)
            assert s["ap"] == (len(aff) if node else None)
    assert not [n for n in os.listdir(d) if n.startswith("c")]


_REPRO = """
import asyncio
if hasattr(L, "_cpu_register_run"):
    L._cpu_register_run()
Path(out + ".reg").write_text("1")
while len(list(Path(out).parent.glob("*.reg"))) < 2:
    time.sleep(0.01)
L._cgroup_create = lambda sid, m, p: sid
L._cgroup_enroll = lambda sid, pid: None
L._cgroup_stat = lambda sid: (0, 0, 0, 0)
L._cgroup_destroy = lambda sid: None
probe = ("import json, os, time; time.sleep(0.5); "
         "print('SEEN ' + json.dumps(sorted(os.sched_getaffinity(0))))")
async def main():
    r = await L._run_contained(
        [sys.executable, "-c", probe], grants=L.WorkerGrants(("/",), ()),
        cwd=str(Path(out).parent), name="exec-m", run_id="abcdef123456",
        memory_max_bytes=0, pids_max=64, timeout=60,
        log_path=Path(out + ".log"), label=mode)
    Path(out).write_text(r["tail"].split("SEEN ", 1)[1].splitlines()[0])
asyncio.run(main())
"""


@needs_cpus
def test_two_runs_measuring_at_once_share_the_cpus_not_double_them(
        leerie, tmp_path):
    """#508's failure on its smallest scale: two runs on one host each run an
    uncapped measurement at the same time. Before the budget each saw every
    CPU, so together they asked for twice the host; now each holds its half,
    and the two sets are disjoint."""
    host = tmp_path / "host"
    d = host / "cpu-ledger"
    _fix_budget(d, len(CPUS))
    env = {**os.environ, "LEERIE_HOST_DIR": str(host)}
    procs = [subprocess.Popen(
        [sys.executable, "-c", _CHILD + textwrap.dedent(_REPRO),
         str(LEERIE_PY), str(d), f"m{k}", str(tmp_path / f"o{k}")],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for k in range(2)]
    for p in procs:
        assert p.wait(timeout=120) == 0, p.stderr.read()[-3000:]
    a, b = (json.loads((tmp_path / f"o{k}").read_text()) for k in range(2))
    assert len(a) + len(b) <= len(CPUS)
    assert set(a).isdisjoint(b)
    assert sorted([len(a), len(b)]) == [len(CPUS) // 2,
                                        len(CPUS) - len(CPUS) // 2]


_HOLD = """
L._cpu_register_run()
c = L._cpu_claim(mode, 3)
p = subprocess.Popen([sys.executable, "-c",
                      "import subprocess, sys, time; "
                      "subprocess.Popen([sys.executable, '-c', "
                      "'import time; time.sleep(120)']); time.sleep(120)"],
                     preexec_fn=lambda: os.sched_setaffinity(0, c.cpus))
Path(out).write_text(json.dumps({"pid": p.pid, "cpus": c.cpus}))
while not Path(out + ".release").exists():
    time.sleep(0.02)
L._cpu_release(c)
Path(out + ".released").write_text("1")
time.sleep(120)
"""


def _tree(pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for n in os.listdir("/proc"):
        if n.isdigit():
            try:
                raw = Path(f"/proc/{n}/stat").read_bytes()
            except OSError:
                continue
            kids.setdefault(int(raw[raw.rindex(b")") + 2:].split()[1]),
                            []).append(int(n))
    out, todo = [], [pid]
    while todo:
        x = todo.pop()
        out.append(x)
        todo += kids.get(x, [])
    return out


def _wait_for(pred, timeout: float = 20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.05)
    return pred()


@needs_cpus
def test_a_held_claim_never_changes_and_a_run_arriving_gets_its_whole_share(
        leerie, ledger, tmp_path):
    """Another run, alone when it claimed, holds 3 of a budget of 4 with a
    running process tree. This run registers, so each run's share is now 2
    and the holder is one past its own: this run's measurement is admitted
    at once with its whole 2 — the one CPU no claim holds and one of the
    holder's — never with 1, and never waiting for the holder to end
    (#578; the superseded rule kept it waiting the holder's whole life).
    The holder's tree keeps its 3 CPUs the whole time: nothing resizes a
    held claim, the kernel time-shares the CPU the two now both hold."""
    _fix_budget(ledger, 4)
    out = tmp_path / "holder.json"
    holder = _child(_HOLD, str(ledger), "holder", str(out))
    tree: list[int] = []
    try:
        info = _wait_for(lambda: out.exists() and json.loads(out.read_text()))
        assert len(info["cpus"]) == 3
        tree = _wait_for(lambda: len(_tree(info["pid"])) >= 2
                         and _tree(info["pid"]))
        leerie._cpu_register_run()
        assert len(_runs(ledger)) == 2
        c = leerie._cpu_claim_start("measurement", None)
        assert c.granted.wait(5.0)
        assert len(c.cpus) == 2
        assert len(set(c.cpus) & set(info["cpus"])) == 1
        for _ in range(10):
            time.sleep(0.05)
            for pid in tree:
                assert sorted(os.sched_getaffinity(pid)) == info["cpus"]
        recs = {r[1]: r[2] for r in _records(ledger)}
        assert sorted(recs[c.record]["cpus"]) == sorted(c.cpus)
        assert sorted(x for n, r in recs.items() if n != c.record
                      for x in r["cpus"]) == info["cpus"]
        leerie._cpu_release(c)
        Path(str(out) + ".release").write_text("1")
        assert _wait_for(lambda: (Path(str(out) + ".released")).exists())
    finally:
        holder.kill()
        holder.wait()
        for pid in tree:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


_HOLD_ALL_AND_QUEUE = """
L._cpu_register_run()
c = L._cpu_claim(mode, None)
q = L._cpu_claim_start(mode + "-next", None)
while q.record is None:
    time.sleep(0.01)
Path(out).write_text(json.dumps({"cpus": c.cpus, "next": q.record}))
time.sleep(120)
"""


@needs_cpus
def test_a_run_arriving_while_another_holds_the_whole_budget_starts_at_once(
        leerie, ledger, tmp_path):
    """#578: a run alone on the host had its want-less measurement admitted
    with the whole budget, then queued its next want-less claim; runs that
    arrived afterwards waited behind both for the holder's whole life — the
    first claim of each, a 1-CPU held-out sandbox probe, never granted. Now
    the second run's probe is admitted at once with 1 CPU, and its
    measurement after it with its whole share, 2 of the budget of 4, both
    on CPUs the over-share holder holds (none is free). The holder's CPUs
    never change, and its own queued claim still waits: its run is over its
    share, and no CPU is free."""
    _fix_budget(ledger, 4)
    out = tmp_path / "holder.json"
    holder = _child(_HOLD_ALL_AND_QUEUE, str(ledger), "holder", str(out))
    try:
        info = _wait_for(lambda: out.exists() and json.loads(out.read_text()))
        assert len(info["cpus"]) == 4
        leerie._cpu_register_run()
        assert len(_runs(ledger)) == 2
        probe = leerie._cpu_claim_start("held-out sandbox probe", 1)
        assert probe.granted.wait(5.0)
        assert len(probe.cpus) == 1 and set(probe.cpus) <= set(info["cpus"])
        leerie._cpu_release(probe)
        m = leerie._cpu_claim_start("measurement", None)
        assert m.granted.wait(5.0)
        assert len(m.cpus) == 2 and set(m.cpus) <= set(info["cpus"])
        recs = {r[1]: r[2] for r in _records(ledger)}
        assert recs[info["next"]]["cpus"] == []
        assert sorted(x for n, r in recs.items()
                      if n not in (m.record, info["next"])
                      for x in r["cpus"]) == info["cpus"]
        leerie._cpu_release(m)
    finally:
        holder.kill()
        holder.wait()


_HOLD_UNDER_A_LONG_NAME = """
L._cpu_register_run()
Path(out + ".reg").write_text("1")
while not Path(out + ".go").exists():
    time.sleep(0.01)
c = L._cpu_claim("final pass: runner " + " ".join(
    f"tests/case_{i:05d}.test" for i in range(6000)), None)
Path(out).write_text(json.dumps({"cpus": c.cpus, "record": c.record}))
time.sleep(120)
"""


@needs_cpus
def test_a_held_claim_whose_record_is_long_holds_back_no_one(
        leerie, ledger, tmp_path):
    """#585: a run's final pass, handed every test file, held its CPUs under
    a record of 95,733 bytes; every other process read its first 64 KiB,
    could not parse it and took it for a waiter with no run record, which
    held back every claim behind it — while its owner held it, so nobody
    ever admitted it. Read whole, it is what it is: a claim of the other
    run holding its 2 of a budget of 4, and this run's measurement is
    admitted at once with its whole share, the other 2."""
    _fix_budget(ledger, 4)
    out = tmp_path / "holder.json"
    holder = _child(_HOLD_UNDER_A_LONG_NAME, str(ledger), "holder", str(out))
    try:
        assert _wait_for(lambda: Path(str(out) + ".reg").exists())
        leerie._cpu_register_run()
        assert len(_runs(ledger)) == 2
        Path(str(out) + ".go").write_text("1")
        info = _wait_for(lambda: out.exists() and json.loads(out.read_text()))
        assert len(info["cpus"]) == 2
        assert os.path.getsize(ledger / info["record"]) > 1 << 16
        m = leerie._cpu_claim_start("measurement", None)
        assert m.granted.wait(5.0)
        assert len(m.cpus) == 2
        assert sorted(m.cpus + info["cpus"]) == CPUS[:4]
        leerie._cpu_release(m)
    finally:
        holder.kill()
        holder.wait()


_LINK_A_RECORD = """
import fcntl
L._cpu_register_run()
d = Path(sys.argv[2])
payload = json.loads(sys.argv[5])
lk = os.open(str(d / "ledger.lock"), os.O_RDONLY | os.O_CREAT, 0o644)
fcntl.flock(lk, fcntl.LOCK_EX)
claims, runs = L._cpu_records(d, {})
name, fd = L._cpu_link_record(d, "c", L._cpu_next_seq(claims, runs),
                              {"run": L._CPU_RUN_RECORD[1], **payload})
if mode == "corrupt":
    os.ftruncate(fd, 0)
    os.pwrite(fd, b'{"want": null, "run": ', 0)
os.close(lk)
Path(out).write_text(name)
time.sleep(120)
"""


def test_a_record_that_does_not_parse_makes_the_ledger_unusable(
        leerie, ledger, tmp_path, monkeypatch, capsys):
    """A record held by a live process that does not parse is never taken
    for a waiter (which would hold back every claim behind it, forever):
    the ledger is unusable for this process, which says so, and its claim
    runs unbudgeted rather than never (DESIGN §6 *CPU is one host-wide
    budget*, 8.)."""
    monkeypatch.setattr(leerie, "_LOGGED_ONCE", set())
    _fix_budget(ledger, 4)
    out = tmp_path / "corrupt"
    kid = _child(_LINK_A_RECORD, str(ledger), "corrupt", str(out), "{}")
    try:
        assert _wait_for(lambda: out.exists() and out.read_text())
        c = leerie._cpu_claim_start("measurement", None)
        assert c.granted.wait(5.0)
        assert c.cpus == [] and c.record is None
        said = capsys.readouterr().out
        assert f"the ledger {ledger} is unusable" in said
        assert "commands run unbudgeted" in said
        leerie._cpu_release(c)
    finally:
        kid.kill()
        kid.wait()


@needs_cpus
def test_a_waiter_its_owner_never_admits_holds_back_no_one(
        leerie, ledger, tmp_path):
    """#585: only a waiter's owner admits it, so another process's waiter
    that held back every claim behind it made every run on the host wait
    for that one process to step. Here its owner never steps: the other
    run's measurement waits in an empty budget of 4 shared by two runs.
    This run's measurement is admitted at once with its whole share, 2, on
    CPUs other than the 2 set aside for the stalled waiter — and its next
    claim, which only those 2 could serve, waits: the room is kept, so the
    waiter is never starved once its owner steps."""
    _fix_budget(ledger, 4)
    out = tmp_path / "stalled"
    kid = _child(_LINK_A_RECORD, str(ledger), "stalled", str(out),
                 json.dumps({"name": "measurement", "want": None,
                             "worker": False, "cpus": []}))
    try:
        assert _wait_for(lambda: out.exists() and out.read_text())
        leerie._cpu_register_run()
        assert len(_runs(ledger)) == 2
        m = leerie._cpu_claim_start("measurement", None)
        assert m.granted.wait(5.0)
        assert sorted(m.cpus) == CPUS[2:4]
        nxt = leerie._cpu_claim_start("next", None)
        assert not nxt.granted.wait(1.5)
        recs = {r[1]: r[2] for r in _records(ledger)}
        assert recs[out.read_text()]["cpus"] == []
        assert recs[nxt.record]["cpus"] == []
        leerie._cpu_release(nxt)
        leerie._cpu_release(m)
    finally:
        kid.kill()
        kid.wait()


_LINK_A_WAITER_WITH_NO_RUN = """
import fcntl
d = Path(sys.argv[2])
lk = os.open(str(d / "ledger.lock"), os.O_RDONLY | os.O_CREAT, 0o644)
fcntl.flock(lk, fcntl.LOCK_EX)
claims, runs = L._cpu_records(d, {})
name, fd = L._cpu_link_record(d, "c", L._cpu_next_seq(claims, runs),
                              {"name": mode, "want": None, "worker": False,
                               "run": None, "cpus": []})
os.close(lk)
Path(out).write_text(name)
time.sleep(120)
"""


@needs_cpus
def test_a_waiter_with_no_run_record_its_owner_never_admits_keeps_its_room(
        leerie, ledger, tmp_path):
    """#585: a process with no run record sizes its claim as one run more
    than the ledger shows, the newest (`_cpu_entitlement(rank=None)`). Its
    waiter, which it never admits, has exactly that room set aside — 2 of
    a budget of 4 beside this one registered run — so this run's 2-CPU
    claim is admitted at once on the other 2. The oldest run's share would
    set aside all 4 and leave this run waiting on a process that never
    steps."""
    _fix_budget(ledger, 4)
    out = tmp_path / "no-run"
    kid = _child(_LINK_A_WAITER_WITH_NO_RUN, str(ledger), "measurement",
                 str(out))
    try:
        assert _wait_for(lambda: out.exists() and out.read_text())
        leerie._cpu_register_run()
        assert len(_runs(ledger)) == 1
        c = leerie._cpu_claim_start("capped", 2)
        assert c.granted.wait(5.0)
        assert sorted(c.cpus) == CPUS[2:4]
        recs = {r[1]: r[2] for r in _records(ledger)}
        assert recs[out.read_text()]["cpus"] == []
        leerie._cpu_release(c)
    finally:
        kid.kill()
        kid.wait()


_RUN_ONLY = """
L._cpu_register_run()
Path(out).write_text("1")
time.sleep(120)
"""


def test_the_runs_on_the_host_divide_the_budget_and_a_dead_one_stops(
        leerie, ledger, tmp_path):
    """Three other runs and this one: a measurement here gets a quarter of
    9 (the oldest run takes the remainder). One run SIGKILLed: its record is
    reaped and the next measurement gets a third."""
    _fix_budget(ledger, 9)
    kids = [_child(_RUN_ONLY, str(ledger), "run", str(tmp_path / f"r{k}"))
            for k in range(3)]
    try:
        assert _wait_for(lambda: all((tmp_path / f"r{k}").exists()
                                     for k in range(3)))
        leerie._cpu_register_run()
        with leerie._cpu_claimed("m1", None) as c:
            assert len(c.cpus) == 2
        kids[0].send_signal(signal.SIGKILL)
        kids[0].wait()
        with leerie._cpu_claimed("m2", None) as c:
            assert len(c.cpus) == 3
        assert len(_runs(ledger)) == 3
    finally:
        for k in kids:
            k.kill()
            k.wait()


def _worker_claim(leerie, width):
    c = leerie._cpu_claim_start("worker-command", width, worker=True)
    assert c.granted.wait(10.0)
    return c


def test_a_measurement_keeps_room_for_its_runs_live_workers(leerie, ledger,
                                                           monkeypatch):
    """A lone run on 8 CPUs with three workers live: its measurement gets
    one unit of four, 2, and each worker's command 2 (a worker's command is
    its session's, not counted again), together the budget."""
    # An 8-CPU host whatever this one is: these claims are in-process and
    # pin nothing, and a grant is only ever drawn from the CPUs the process
    # may run on (`_host_cpu_list`), which a 4-CPU runner cannot offer.
    monkeypatch.setattr(leerie, "_host_cpu_list", lambda: list(range(8)))
    _fix_budget(ledger, 8, list(range(8)))
    leerie._cpu_register_run()
    leerie._configure_cpu_share(4)
    try:
        for _ in range(3):
            leerie._cpu_worker_live(1)
        with leerie._cpu_claimed("measurement", None) as m:
            assert len(m.cpus) == 2
            ws = [_worker_claim(leerie, 8) for _ in range(3)]
            assert [len(w.cpus) for w in ws] == [2, 2, 2]
            assert len(set(m.cpus).union(*(w.cpus for w in ws))) == 8
            for w in ws:
                leerie._cpu_release(w)
        for _ in range(3):
            leerie._cpu_worker_live(-1)
        with leerie._cpu_claimed("alone", None) as m:
            assert len(m.cpus) == 8
    finally:
        leerie._configure_cpu_share(1)


@needs_cpus
def test_a_claim_is_sized_from_what_its_run_has_live_not_max_parallel(
        leerie, ledger):
    """A run of `max_parallel` 4 on 4 CPUs with no worker live: its capped
    command gets all 4, not the 1 a reserve for four absent workers left
    it. One worker live: the command gets half, and that worker's own
    command the other half; with the capped command gone, the worker's next
    command gets all 4, since its session is the run's only demand."""
    _fix_budget(ledger, 4, CPUS[:4])
    leerie._cpu_register_run()
    leerie._configure_cpu_share(4)
    try:
        with leerie._cpu_claimed("capped", 4) as c:
            assert len(c.cpus) == 4
        leerie._cpu_worker_live(1)
        with leerie._cpu_claimed("capped", 4) as c:
            assert len(c.cpus) == 2
            w = _worker_claim(leerie, 4)
            assert len(w.cpus) == 2
            assert not set(w.cpus) & set(c.cpus)
            leerie._cpu_release(w)
        w = _worker_claim(leerie, 4)
        assert len(w.cpus) == 4
        leerie._cpu_release(w)
        leerie._cpu_worker_live(-1)
    finally:
        leerie._configure_cpu_share(1)


_HOLD_STILL = """
c = L._cpu_claim(mode, None)
Path(out).write_text(json.dumps(c.cpus))
time.sleep(120)
"""


def test_a_dead_holders_cpus_free_and_its_waiter_is_admitted(leerie, ledger,
                                                            tmp_path):
    """A holder SIGKILLed mid-claim never released anything: the kernel
    dropped its record's lock, so the next reader reaps it and the waiter
    behind it is admitted."""
    _fix_budget(ledger, 2)
    out = tmp_path / "held.json"
    holder = _child(_HOLD_STILL, str(ledger), "doomed", str(out))
    try:
        assert len(_wait_for(lambda: out.exists()
                             and json.loads(out.read_text()))) == 2
        c = leerie._cpu_claim_start("waiter", 2)
        # A whole-budget holder is never shrunk: the waiter waits.
        assert not c.granted.wait(1.0)
        holder.send_signal(signal.SIGKILL)
        holder.wait()
        assert c.granted.wait(60)
        assert len(c.cpus) == 2
        leerie._cpu_release(c)
    finally:
        holder.kill()
        holder.wait()


_CHURN = """
lost = 0
for i in range(int(mode)):
    c = L._cpu_claim(f"churn-{i}", 1)
    if not (L._cpu_ledger_dir() / c.record).exists():
        lost += 1
    time.sleep(0.005)
    if not (L._cpu_ledger_dir() / c.record).exists():
        lost += 1
    L._cpu_release(c)
Path(out).write_text(json.dumps(lost))
"""


def test_no_reader_ever_takes_a_live_record_for_a_dead_one(leerie, tmp_path):
    """Records are created, locked and filled before they are linked in,
    under the ledger lock: three processes claiming and releasing 60 times
    each while each reaps what it reads never lose a live record."""
    d = tmp_path / "host" / "cpu-ledger"
    _fix_budget(d, max(1, min(3, len(CPUS))))
    procs = [_child(_CHURN, str(d), "60", str(tmp_path / f"lost{k}"))
             for k in range(3)]
    for p in procs:
        assert p.wait(timeout=240) == 0, p.stderr.read()[-3000:]
    assert [json.loads((tmp_path / f"lost{k}").read_text())
            for k in range(3)] == [0, 0, 0]


def test_a_record_is_linked_in_only_under_the_ledger_lock(leerie, ledger):
    """While another holder has the ledger lock, a claim is not yet in the
    ledger at all; once the lock is free it is, and its record is locked."""
    import fcntl
    _fix_budget(ledger, 1)
    fd = os.open(str(ledger / "ledger.lock"), os.O_RDONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    c = leerie._cpu_claim_start("blocked", 1)
    try:
        time.sleep(0.6)
        assert not [n for n in os.listdir(ledger)
                    if n.startswith("c") or n.startswith(".t-")]
        assert c.record is None and not c.granted.is_set()
    finally:
        os.close(fd)
    assert c.granted.wait(5.0) and c.record is not None
    probe = os.open(str(ledger / c.record), os.O_RDONLY)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
    finally:
        os.close(probe)
        leerie._cpu_release(c)


# --- what a command sees ------------------------------------------------------

# What a pinned Python command counts as its CPUs: `os.cpu_count()` where the
# interpreter honours `PYTHON_CPU_COUNT` (3.13+), else that variable itself —
# an older interpreter counts the host whatever its pin (DESIGN §6 *CPU is one
# host-wide budget*), so the grant it is told is what can be asserted there.
_PY_COUNT = ("(os.cpu_count() if sys.version_info >= (3, 13) "
             "else int(os.environ['PYTHON_CPU_COUNT']))")
_PY_COUNT_SH = _PY_COUNT.replace("'", '"')


def test_the_shim_pins_the_command_and_its_cpu_count(tmp_path):
    """`--cpus`: the command, and what it starts, run on exactly those CPUs,
    and Python's own count agrees."""
    want = CPUS[-2:] if len(CPUS) >= 2 else CPUS
    r = subprocess.run(
        [sys.executable, "-I", "-S", str(SHIM), "--cpus",
         ",".join(map(str, want)), "--ro", "/", "--rw", "/dev/null", "--",
         sys.executable, "-c",
         "import os, subprocess, sys; print(sorted(os.sched_getaffinity(0)), "
         f"{_PY_COUNT}, subprocess.run(['nproc'], capture_output=True, "
         "text=True).stdout.strip())"],
        capture_output=True, text=True, timeout=60, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"{want} {len(want)} {len(want)}"


def test_a_pin_the_kernel_refuses_is_logged_and_the_command_runs(tmp_path):
    """As before the budget: the command runs, on every CPU, and says why."""
    mark = tmp_path / "ran"
    r = subprocess.run(
        [sys.executable, "-I", "-S", str(SHIM), "--cpus", "99999",
         "--ro", "/", "--rw", str(tmp_path), "--", "sh", "-c",
         f"nproc > {mark}"],
        capture_output=True, text=True, timeout=60, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert mark.read_text().strip() == str(len(CPUS))
    assert "could not set the command's CPU share" in r.stderr


@needs_cpus
def test_a_streamed_command_is_pinned_before_it_runs_and_counts_its_cpus(
        leerie, ledger, tmp_path):
    """No cgroup (containment off): the command is still held behind the
    spawn gate and pinned before it runs, and Python's own count agrees."""
    _fix_budget(ledger, 3)
    rc, tail = _run(leerie._run_streaming(
        [sys.executable, "-c",
         "import os, sys; print('SEEN', len(os.sched_getaffinity(0)), "
         f"{_PY_COUNT})"],
        grants=leerie.WorkerGrants(("/",), ()), cwd=str(tmp_path),
        label="pinned", verbosity="quiet"))
    assert rc == 0 and "SEEN 3 3" in tail


def test_every_confined_spawn_names_its_cpus(leerie):
    """Every `_confined_argv` call names `cpus`; None only for a worker's
    CLI (whose commands claim their own) and for `_run_streaming`'s (pinned
    at its spawn gate): paired with the tests above, which run what those
    calls build."""
    tree = ast.parse(LEERIE_PY.read_text())
    calls = [(f.name, n) for f in ast.walk(tree)
             if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
             for n in ast.walk(f) if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "_confined_argv"]
    # Six callers build a confined spawn (the four mise queries share
    # `_run_confined_capture`), so the walk is never vacuous.
    assert len(calls) >= 6
    for fn, c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert "cpus" in kw, f"line {c.lineno}: _confined_argv without cpus="
        if isinstance(kw["cpus"], ast.Constant) and kw["cpus"].value is None:
            assert fn == "_run_streaming" or (
                isinstance(kw.get("cli"), ast.Constant)
                and kw["cli"].value is True), f"line {c.lineno}"


def test_without_a_ledger_a_claim_is_not_budgeted_and_says_so(
        leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_CPU_LEDGER_DIR", None)
    monkeypatch.delenv(leerie._HOST_DIR_ENV, raising=False)
    monkeypatch.setattr(leerie, "_LOGGED_ONCE", set())
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)
    c = leerie._cpu_claim("alone", None)
    assert c.granted.is_set() and c.cpus == [] and c.agent is None
    assert leerie._cpus_arg(c) is None
    assert any("not budgeted" in m for m in logged)


def test_an_entry_names_the_host_wide_ledger(leerie, tmp_path, monkeypatch):
    """On every runtime the ledger is in the host directory every run
    shares: the launcher's mount locally, the state root's `.host` where
    there is none (Fly, EC2) — never a per-run or `/tmp` path."""
    class _St:
        state_root = tmp_path / "state"
        run_dir = tmp_path / "state" / "runs" / "r1"
    host = tmp_path / "hostmount"
    host.mkdir()
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    assert leerie._host_shared_dir(_St()) / leerie._CPU_LEDGER_DIRNAME == \
        host / "cpu-ledger"
    monkeypatch.delenv(leerie._HOST_DIR_ENV)
    assert leerie._host_shared_dir(_St()) / leerie._CPU_LEDGER_DIRNAME == \
        tmp_path / "state" / ".host" / "cpu-ledger"
    src = LEERIE_PY.read_text()
    entry = call_at(src, "_require_confinement", "st.run_dir", "leerie_root",
                    "config_root")
    conf = call_at(src, "_configure_cpu_ledger",
                   "_host_shared_dir(st) / _CPU_LEDGER_DIRNAME")
    assert conf < entry and "def main" in src[:conf]


# --- a worker's commands --------------------------------------------------------

def _worker_shell(cmd: str, env: dict, cwd: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-I", "-S", str(WORKER_SHELL), cmd], cwd=str(cwd),
        env={**os.environ, **env}, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)


@needs_cpus
def test_a_workers_command_claims_its_cpus_through_its_shell(
        leerie, ledger, tmp_path, monkeypatch):
    """The worker's session holds nothing; each command its shell runs
    claims on the orchestrator's socket, capped at the worker's width, sees
    exactly its grant, and holds it until its last process exits — a
    background child included."""
    _fix_budget(ledger, 4)
    monkeypatch.setattr(leerie, "_WORKER_CPU_WIDTH", 3)
    monkeypatch.setattr(leerie, "_CPU_SERVER", None)
    srv = leerie._cpu_claim_server()
    env = {leerie._CPU_SOCKET_ENV: str(srv.path)}
    p = _worker_shell(
        "python3 -c 'import os, sys; print(sorted(os.sched_getaffinity(0)), "
        f"{_PY_COUNT_SH}, os.environ.get(\"LEERIE_CPU_SOCKET\"))'; "
        "(sleep 1.5 >/dev/null 2>&1 &) ; nproc", env, tmp_path)
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    lines = out.splitlines()
    aff = json.loads(lines[0].split("] ")[0] + "]")
    assert len(aff) == 3 and lines[0].endswith(" 3 None")
    assert lines[1] == "3"
    # The background `sleep` still holds the claim.
    recs = _records(ledger)
    assert len(recs) == 1 and sorted(recs[0][2]["cpus"]) == aff
    assert recs[0][2]["want"] == 3
    # Released once that last process is gone.
    assert _wait_for(lambda: not _records(ledger), 10)


@needs_cpus
def test_a_workers_command_waits_its_turn_however_long_it_takes(
        leerie, ledger, tmp_path, monkeypatch):
    """A command whose turn comes only after the shell's claim deadline has
    passed still gets it and runs: the deadline is for sending the claim,
    never for the wait (on the real launcher, every command that waited
    longer than it had its claim closed and did not run)."""
    _fix_budget(ledger, 2)
    monkeypatch.setattr(leerie, "_WORKER_CPU_WIDTH", 2)
    monkeypatch.setattr(leerie, "_CPU_CLAIM_REQUEST_SEC", 0.3)
    monkeypatch.setattr(leerie, "_CPU_SERVER", None)
    srv = leerie._cpu_claim_server()
    held = leerie._cpu_claim("held", None)
    mark = tmp_path / "ran"
    p = _worker_shell(f"nproc > {mark}",
                      {leerie._CPU_SOCKET_ENV: str(srv.path)}, tmp_path)
    try:
        assert _wait_for(lambda: len(_records(ledger)) == 2, 5)
        time.sleep(1.5)
        assert p.poll() is None and not mark.exists()
    finally:
        leerie._cpu_release(held)
    _out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    assert mark.read_text().strip() == "2"


def test_a_workers_command_that_cannot_claim_does_not_run(leerie, tmp_path):
    mark = tmp_path / "ran"
    p = _worker_shell(f"touch {mark}",
                      {"LEERIE_CPU_SOCKET": str(tmp_path / "no.sock")},
                      tmp_path)
    _out, err = p.communicate(timeout=60)
    assert p.returncode == 126 and not mark.exists()
    assert "cannot claim the command's CPUs" in err


def test_a_waiting_workers_command_that_goes_away_leaves_the_queue(
        leerie, ledger, monkeypatch):
    """A command killed while it waits for its turn takes its place in the
    queue with it."""
    _fix_budget(ledger, 1)
    monkeypatch.setattr(leerie, "_CPU_SERVER", None)
    srv = leerie._cpu_claim_server()
    held = leerie._cpu_claim("held", None)
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(srv.path))
        s.sendall(b"claim\n")
        assert _wait_for(lambda: len(_records(ledger)) == 2, 5)
        s.close()
        assert _wait_for(lambda: len(_records(ledger)) == 1, 5)
    finally:
        leerie._cpu_release(held)


def test_invoke_hands_a_workers_cli_the_claim_socket(leerie, ledger,
                                                     tmp_path, monkeypatch):
    """The session itself claims nothing; its CLI starts with the socket
    its commands claim on."""
    from tests.test_spawn_held_enrollment import _Proc
    spawned: list = []
    claims: list = []
    monkeypatch.setattr(leerie, "_cgroup_create", lambda sid, m, p: sid)
    monkeypatch.setattr(leerie, "_cgroup_enroll", lambda sid, pid: None)
    monkeypatch.setattr(leerie, "_cgroup_destroy", lambda sid: None)
    monkeypatch.setattr(leerie, "_cgroup_stat", lambda sid: None)
    monkeypatch.setattr(leerie, "_CPU_SERVER", None)
    real_start = leerie._cpu_claim_start
    monkeypatch.setattr(leerie, "_cpu_claim_start",
                        lambda *a, **k: claims.append(a) or real_start(*a,
                                                                       **k))

    async def _spawn(*cmd, **kw):
        spawned.append(list(cmd))
        return _Proc(4321)
    monkeypatch.setattr("asyncio.create_subprocess_exec", _spawn)
    leerie_dir = tmp_path / ".leerie"
    (leerie_dir / "logs").mkdir(parents=True)
    with __import__("contextlib").suppress(Exception):
        _run(leerie._invoke(
            ["claude", "-p", "x"], cwd=str(tmp_path), timeout=60,
            sid="planner-s0", leerie_dir=leerie_dir, verbosity="quiet",
            worker_memory_max_bytes=1 << 30, worker_pids_max=64,
            run_id="deadbeef1234", grants=leerie.WorkerGrants(("/",), ())))
    assert spawned and claims == []
    argv = spawned[0]
    i = argv.index("--cpu-socket")
    assert argv[i + 1] == str(leerie._CPU_SERVER.path)
    assert "--cpus" not in argv


# --- the quota ------------------------------------------------------------------

def test_the_broker_reads_the_tightest_quota_on_the_slice_and_up(tmp_path):
    """`cpu.max` on `leerie.slice` and every level up to the cgroupfs root:
    the tightest one is the cap, `-1` when none is set."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_broker_cpu", REPO / "scripts" / "cgroup-broker.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    root = tmp_path / "sys" / "fs" / "cgroup"
    sl = root / "user.slice" / "leerie.slice"
    sl.mkdir(parents=True)
    (sl / "cpu.max").write_text("max 100000\n")
    (root / "user.slice" / "cpu.max").write_text("250000 100000\n")
    (root / "cpu.max").write_text("800000 100000\n")
    b._HIER, b.V2_ROOT = "v2", str(root / "user.slice")
    assert b._cpu_quota_milli(top=str(root)) == 2500
    (sl / "cpu.max").write_text("150000 100000\n")
    assert b._cpu_quota_milli(top=str(root)) == 1500
    for f in (sl / "cpu.max", root / "user.slice" / "cpu.max",
              root / "cpu.max"):
        f.write_text("max 100000\n")
    assert b._cpu_quota_milli(top=str(root)) == -1
    # The verb, over a tree outside the real root: its first level only.
    (sl / "cpu.max").write_text("50000 100000\n")
    assert b._handle("cpu") == "OK 500"


def test_the_orchestrator_caps_the_budget_by_the_brokers_quota(
        leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_CPU_QUOTA", None)
    monkeypatch.setattr(leerie, "_cgroup_request", lambda v: "OK 2500")
    assert leerie._cgroup_cpu_quota() == 2.5
    monkeypatch.setattr(leerie, "_CPU_QUOTA", None)
    monkeypatch.setattr(leerie, "_cgroup_request", lambda v: "OK -1")
    assert leerie._cgroup_cpu_quota() is None
    monkeypatch.setattr(leerie, "_CPU_QUOTA", None)
    monkeypatch.setattr(leerie, "_CPU_QUOTA_LOGGED", False)
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)

    def _down(v):
        raise OSError(107, "Transport endpoint is not connected")
    monkeypatch.setattr(leerie, "_cgroup_request", _down)
    assert leerie._cgroup_cpu_quota() is None
    assert any("no CPU quota readable" in m for m in logged)
