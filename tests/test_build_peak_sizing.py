"""F1 sizing (DESIGN §6 *The repo's own build peak*, *A host-wide build
semaphore*, *At the measured ceiling, a resource kill is an environment
limit*).

Every measurement reads its command's `memory.peak` / `pids.peak` and
records it under that command for this host (*A peak is its command's, on
the host that measured it*); the run raises its worker caps to `max(ceiling,
1.25 x peak + 0.3 GiB)` and `max(pids cap, ceil(1.5 x pids peak))` from this
host's uncapped peaks, and each command claims its own peak against one
host-wide flock budget `MemTotal - 4 GiB` every run reads alike (`tests/
test_host_build_budget.py` pins the budget's own properties).
"""
from __future__ import annotations

import asyncio
import fcntl
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import _run, peaks_here
from tests.model_time import HANG_SEC

GIB = 1024 ** 3


class _St:
    def __init__(self, tmp_path: Path, data: dict | None = None):
        self.state_root = tmp_path / "state"
        self.run_dir = self.state_root / "runs" / "r1"
        self.run_dir.mkdir(parents=True)
        self.run_id = "r1"
        self.data = data or {}
        self.saves = 0

    def save(self):
        self.saves += 1


# ---- caps raised to the measured peak --------------------------------------

def test_benched_funeralworks_peak_gives_the_benched_caps(leerie, tmp_path):
    """Bench F4/P4: peak 17.81 GiB / 2852 pids -> 22.56 GiB / 4278 pids."""
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, int(17.81 * GIB),
                                                2852)})
    caps = {"worker_memory_max_bytes": 10624 * 1024 ** 2,
            "worker_pids_max": 2048}
    leerie._apply_blt_peak(st, caps)
    assert round(caps["worker_memory_max_bytes"] / GIB, 2) == 22.56
    assert caps["worker_pids_max"] == 4278 == math.ceil(1.5 * 2852)
    assert st.data["blt_peak"]["worker_memory_max_bytes"] == \
        caps["worker_memory_max_bytes"]


def test_caps_are_only_ever_raised(leerie, tmp_path):
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, 2 * GIB, 100)})
    caps = {"worker_memory_max_bytes": 12 * GIB, "worker_pids_max": 2048}
    leerie._apply_blt_peak(st, caps)
    assert caps == {"worker_memory_max_bytes": 12 * GIB,
                    "worker_pids_max": 2048}


def test_uncapped_runs_stay_uncapped(leerie, tmp_path):
    """No memory cap resolved (no containment): the peak does not invent
    one."""
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, 9 * GIB, 10)})
    caps = {"worker_memory_max_bytes": None, "worker_pids_max": 2048}
    leerie._apply_blt_peak(st, caps)
    assert caps["worker_memory_max_bytes"] is None


def test_each_command_keeps_its_largest_peak_and_caps_take_the_largest(
        leerie, tmp_path):
    st = _St(tmp_path)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}
    leerie._note_peak(st, "make build", {"memory_bytes": 6 * GIB,
                                         "pids": 3000}, caps)
    leerie._note_peak(st, "make lint", {"memory_bytes": 1 * GIB,
                                        "pids": 50}, caps)
    leerie._note_peak(st, "pytest", {"memory_bytes": 10 * GIB,
                                     "pids": 900}, caps)
    leerie._note_peak(st, "pytest", {"memory_bytes": 4 * GIB,
                                     "pids": 100}, caps)
    rec = st.data["blt_peak"]
    assert rec["host"] == leerie._host_identity()
    assert {c: p["memory_bytes"] for c, p in rec["commands"].items()} == {
        "make build": 6 * GIB, "make lint": 1 * GIB, "pytest": 10 * GIB}
    # Caps from the largest memory peak and the largest pids peak.
    assert caps["worker_memory_max_bytes"] == int(12.5 * GIB) + int(0.3 * GIB)
    assert caps["worker_pids_max"] == 4500
    assert "slots" not in rec and "axis" not in rec


def test_a_missing_peak_writes_nothing(leerie, tmp_path):
    st = _St(tmp_path)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}
    leerie._note_peak(st, "make build", None, caps)
    leerie._note_peak(st, "make build", {"memory_bytes": 0, "pids": 3}, caps)
    assert "blt_peak" not in st.data
    assert caps["worker_memory_max_bytes"] == 8 * GIB


# ---- a peak is its command's, on the host that measured it (#1213) --------

# Run A of #1213 as its state recorded it on its first host (16 vCPUs): one
# figure, the baseline's build axis, with the caps it raised there.
_RUN_A = {"memory_bytes": 12729454592, "pids": 703, "axis": "build",
          "worker_memory_max_bytes": 16233940787, "worker_pids_max": 2048}


def _second_host(leerie, monkeypatch):
    """The 6-vCPU, 15.6 GiB host run A resumed on: an 11.6 GiB budget."""
    monkeypatch.setattr(leerie, "_mem_total_bytes",
                        lambda *a: int(15.6 * GIB))
    monkeypatch.setattr(leerie, "_host_cpu_list", lambda: list(range(6)))


def test_a_peak_another_host_measured_sizes_no_claim_and_no_cap(
        leerie, tmp_path, monkeypatch):
    """#1213 as saved: on the second host every claim was 11.9 GiB of an
    11.6 GiB budget and the ceiling 16.2 GB. A peak this host never measured
    sizes nothing: the claim is the build-alone one, the caps stay as
    this host resolved them, and a kill is no environment limit."""
    _second_host(leerie, monkeypatch)
    for rec in (dict(_RUN_A),
                {"host": [64 * GIB, 16],
                 "commands": {"pnpm run build": {"memory_bytes": 12729454592,
                                                 "pids": 703}}}):
        st = _St(tmp_path / str(len(rec)), {"blt_peak": rec})
        assert leerie._host_build_budget() < 12 * GIB
        assert leerie._build_claim_peak(st, "pnpm knip") == \
            leerie._BUILD_PEAK_BYTES
        assert leerie._build_claim_peak(st, "pnpm run build") == \
            leerie._BUILD_PEAK_BYTES
        caps = {"worker_memory_max_bytes": 6 * GIB, "worker_pids_max": 2048}
        leerie._apply_blt_peak(st, caps)
        assert caps == {"worker_memory_max_bytes": 6 * GIB,
                        "worker_pids_max": 2048}
        assert leerie._at_measured_ceiling(st) is False


def test_this_hosts_measurement_replaces_another_hosts_record(
        leerie, tmp_path, monkeypatch):
    _second_host(leerie, monkeypatch)
    st = _St(tmp_path, {"blt_peak": dict(_RUN_A)})
    caps = {"worker_memory_max_bytes": 6 * GIB, "worker_pids_max": 2048}
    leerie._note_peak(st, "pnpm run build",
                      {"memory_bytes": int(7.5 * GIB), "pids": 400}, caps)
    assert st.data["blt_peak"]["host"] == [int(15.6 * GIB), 6]
    assert list(st.data["blt_peak"]["commands"]) == ["pnpm run build"]
    assert leerie._build_claim_peak(st, "pnpm run build") == int(7.5 * GIB)
    assert caps["worker_memory_max_bytes"] == \
        int(1.25 * 7.5 * GIB) + int(0.3 * GIB)
    assert leerie._at_measured_ceiling(st) is True


def test_each_command_claims_its_own_peak(leerie, tmp_path, monkeypatch):
    """A lint claims what the lint took, not the build's peak; a command
    never measured here, and a claim of no single command, claim the
    build-alone peak, never another command's (#1248). Through the real
    claim: the claim file says the peak."""
    host = tmp_path / "host"
    host.mkdir()
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    monkeypatch.setattr(leerie, "_mem_total_bytes", lambda *a: 16 * GIB)
    st = _St(tmp_path)
    caps = {"worker_memory_max_bytes": 20 * GIB, "worker_pids_max": 2048}
    leerie._note_peak(st, "pnpm run build",
                      {"memory_bytes": 11 * GIB, "pids": 900}, caps)
    leerie._note_peak(st, "pnpm knip", {"memory_bytes": 2 * GIB, "pids": 40},
                      caps, capped=True)
    got = {}
    for cmd in ("pnpm knip", "pnpm run build", "pnpm lint", None):
        claim = _run(leerie._acquire_build_slot(st, label="x", cmd=cmd))
        try:
            got[cmd] = claim.peak
        finally:
            leerie._release_build_claim(claim)
    assert got == {"pnpm knip": 2 * GIB, "pnpm run build": 11 * GIB,
                   "pnpm lint": int(4.16 * GIB), None: int(4.16 * GIB)}


def test_a_build_measured_after_only_a_lint_claims_no_lints_peak(
        leerie, tmp_path):
    """The converse of a lint claiming the build's peak (#1213): with only a
    0.3 GiB lint recorded here, an unmeasured build claims the build-alone
    peak, not the lint's."""
    st = _St(tmp_path)
    leerie._note_peak(st, "pnpm lint", {"memory_bytes": int(0.3 * GIB),
                                        "pids": 10}, {}, capped=True)
    assert leerie._build_claim_peak(st, "pnpm lint") == int(0.3 * GIB)
    assert leerie._build_claim_peak(st, "pnpm run build") == \
        int(4.16 * GIB)


def test_unmeasured_commands_of_two_runs_overlap_on_a_16_gib_host(
        leerie, tmp_path, monkeypatch):
    """#1248 as saved: four runs resumed on a 15.6 GiB host (budget 11.6
    GiB), each with its first host's record and nothing measured here. Every
    claim was a worker's 6.3 GiB, so the host admitted one command at a time
    and a 2 h test suite held every other run. An unmeasured claim is a
    build command's alone (4.16 GiB): through the real `_acquire_build_slot`
    two are admitted beside each other, and the third waits for them."""
    _second_host(leerie, monkeypatch)
    host = tmp_path / "host"
    host.mkdir()
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))

    class _Waits(Exception):
        pass

    async def _no_wait(_sec):
        raise _Waits

    held, outcome = [], []
    try:
        for i, cmd in enumerate(("pnpm run test", "pnpm knip",
                                 "pnpm run build")):
            st = _St(tmp_path / f"run{i}", {"blt_peak": dict(_RUN_A)})
            try:
                claim = _run(leerie._acquire_build_slot(
                    st, label=f"run{i}", cmd=cmd, sleep=_no_wait))
            except _Waits:
                outcome.append((cmd, "waits"))
                continue
            held.append(claim)
            outcome.append((cmd, claim.peak))
    finally:
        for claim in held:
            leerie._release_build_claim(claim)
    assert leerie._host_build_budget() == int(15.6 * GIB) - 4 * GIB
    assert outcome == [("pnpm run test", int(4.16 * GIB)),
                       ("pnpm knip", int(4.16 * GIB)),
                       ("pnpm run build", "waits")]


def test_a_capped_peak_sizes_its_claim_and_raises_no_cap(leerie, tmp_path):
    """A command run under the worker ceiling records its peak for its own
    claims only: a command pressed against the ceiling would otherwise raise
    it by 1.25x every time it ran."""
    st = _St(tmp_path)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}
    for _ in range(3):
        leerie._note_peak(st, "ci check", {"memory_bytes": 8 * GIB,
                                           "pids": 5000}, caps, capped=True)
    assert caps == {"worker_memory_max_bytes": 8 * GIB,
                    "worker_pids_max": 2048}
    assert leerie._build_claim_peak(st, "ci check") == 8 * GIB
    assert leerie._at_measured_ceiling(st) is False
    # The same command measured uncapped is no longer capped-only.
    leerie._note_peak(st, "ci check", {"memory_bytes": GIB, "pids": 10}, caps)
    assert st.data["blt_peak"]["commands"]["ci check"]["capped"] is False
    assert caps["worker_memory_max_bytes"] == 10 * GIB + int(0.3 * GIB)


@pytest.mark.parametrize("total,budget", [
    (64 * GIB, 60 * GIB),
    (8 * GIB, 4 * GIB),
    (3 * GIB, 0),              # under the reserve: every claim runs alone
    (None, 0),                 # unreadable meminfo: the same
])
def test_budget(leerie, monkeypatch, total, budget):
    # None: the live read, made unreadable.
    monkeypatch.setattr(leerie, "_mem_total_bytes", lambda *a: None)
    assert leerie._host_build_budget(total) == budget


def test_mem_total_parses_meminfo(leerie, tmp_path):
    p = tmp_path / "meminfo"
    p.write_text("MemTotal:    4096 kB\nMemAvailable:    2048 kB\n")
    assert leerie._mem_total_bytes(str(p)) == 4096 * 1024
    assert leerie._mem_total_bytes(str(tmp_path / "absent")) is None


# ---- the host-wide semaphore ------------------------------------------------

def test_slots_are_shared_through_the_host_dir(leerie, tmp_path, monkeypatch):
    host = tmp_path / "host"
    host.mkdir()
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    # Two 1 GiB builds on a 16 GiB host (a 12 GiB budget) both fit.
    monkeypatch.setattr(leerie, "_mem_total_bytes", lambda *a: 16 * GIB)
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, GIB)})
    assert leerie._build_sem_dir(st) == host / "build-slots"

    # Two holders, each in its own task, both holding the run's lock
    # shared (the lock, then the slot): each is admitted, the second with
    # the first ahead of it.
    async def go():
        both = asyncio.Event()
        held: list = []

        async def hold(label):
            async with leerie._build_class_slot(st, label=label) as slot:
                held.append(slot)
                if len(held) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), HANG_SEC)
                return slot
        return await asyncio.gather(hold("a"), hold("b"))
    assert sorted(_run(go())) == [0, 1]


def test_without_the_mount_slots_live_under_the_state_root(leerie, tmp_path,
                                                           monkeypatch):
    monkeypatch.delenv(leerie._HOST_DIR_ENV, raising=False)
    st = _St(tmp_path)
    assert leerie._build_sem_dir(st) == \
        tmp_path / "state" / ".host" / "build-slots"


def test_a_full_semaphore_waits_and_a_dead_holder_frees_its_slot(
        leerie, tmp_path, monkeypatch):
    """Another process (an older release's run, in another container) holds
    `slot-0`, the slot it takes; the acquirer waits, and is admitted once
    that process is gone — the kernel drops a flock with its holder, even
    on SIGKILL."""
    host = tmp_path / "host"
    (host / "build-slots").mkdir(parents=True)
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, GIB)})
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl, os, sys, time; "
         "fd = os.open(sys.argv[1], os.O_RDONLY | os.O_CREAT, 0o644); "
         "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); "
         "time.sleep(600)", str(host / "build-slots" / "slot-0")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        sleeps: list = []

        async def _sleep(sec):
            sleeps.append(sec)
            if len(sleeps) == 2:
                holder.kill()
                holder.wait()
            await asyncio.sleep(0)
        claim = _run(leerie._acquire_build_slot(st, label="x",
                                                sleep=_sleep))
        try:
            assert claim is not None and claim.ahead == 0
            assert len(sleeps) == 2  # waited while the holder lived
        finally:
            leerie._release_build_claim(claim)
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()


def test_a_slot_file_another_identity_made_still_locks(leerie, tmp_path,
                                                       monkeypatch):
    """Slot files are opened read-only, so one that is not writable to
    this identity (made by another run's identity) still serves: an
    admitted claim holds it, and an older release's run cannot take it."""
    host = tmp_path / "host"
    (host / "build-slots").mkdir(parents=True)
    slot = host / "build-slots" / "slot-0"
    slot.write_text("")
    slot.chmod(0o444)
    monkeypatch.setenv(leerie._HOST_DIR_ENV, str(host))
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, GIB)})
    claim = _run(leerie._acquire_build_slot(st, label="x"))
    try:
        assert claim is not None and claim.fence
        with pytest.raises(BlockingIOError):
            other = os.open(str(slot), os.O_RDONLY)
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(other)
    finally:
        leerie._release_build_claim(claim)


def test_an_unusable_dir_runs_ungated(leerie, tmp_path, monkeypatch):
    monkeypatch.delenv(leerie._HOST_DIR_ENV, raising=False)
    st = _St(tmp_path)
    blocker = tmp_path / "state" / ".host"
    blocker.write_text("not a dir")  # mkdir of build-slots fails
    assert _run(leerie._acquire_build_slot(st, label="x")) is None


def test_only_build_and_test_axes_take_a_slot(leerie, tmp_path, monkeypatch):
    import contextlib
    taken: list = []

    @contextlib.asynccontextmanager
    async def _slot(st, *, label, cmd=None):
        taken.append((label, cmd))
        yield 0
    monkeypatch.setattr(leerie, "_build_class_slot", _slot)

    async def _measure(axis, cmd, tree, **kw):
        return {"ran": True, "measured": True, "passed": True,
                "command": cmd, "summary": ""}
    monkeypatch.setattr(leerie, "_measure_blt", _measure)

    async def _deps(*a, **k):
        return True
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", _deps)
    st = _St(tmp_path)
    # A tree beside the run directory, never holding it (DESIGN §6
    # *Leerie's runs of the repository's commands are confined too*).
    tree = tmp_path / "wt"
    tree.mkdir()
    _run(leerie._measure_axes(
        str(tree), {"build": "b", "lint": "l", "tests": "t"}, st,
        dict(leerie.DEFAULT_CAPS), log_path=tmp_path / "log",
        verbosity="quiet", memo=False))
    # Each claims its own whole command's peak.
    assert taken == [("baseline-build", "b"), ("baseline-tests", "t")]


def test_every_measurement_reads_its_peak(leerie, tmp_path, monkeypatch):
    seen: dict = {}

    async def _contained(argv, **kw):
        seen.update(kw, argv=argv)
        return {"rc": 0, "tail": "ok", "timed_out": False, "contained": True,
                "oom_kill": 0, "pids_denied": 0,
                "peak": {"memory_bytes": 5 * GIB, "pids": 321}}
    monkeypatch.setattr(leerie, "_run_contained", _contained)
    res = _run(leerie._measure_blt(
        "build", "pnpm run build", str(tmp_path),
        grants=leerie.WorkerGrants((), ()), timeout=HANG_SEC,
        log_path=tmp_path / "log", verbosity="quiet",
        run_id="abc", forbidden=[]))
    assert res["passed"] is True
    assert res["peak"] == {"memory_bytes": 5 * GIB, "pids": 321}
    assert seen["argv"] == ["bash", "-c", "pnpm run build"]
    assert (seen["memory_max_bytes"], seen["pids_max"]) == (0, 0)
    assert seen["measure"] is True and seen["run_id"] == "abc"


# ---- environment limit at the measured ceiling -----------------------------

def test_worker_kill_at_the_measured_ceiling_retries_once_then_unconverges(
        leerie, tmp_path):
    st = _St(tmp_path, {"blt_peak": peaks_here(leerie, GIB, 1)})
    st.data["subtask_status"] = {}
    assert leerie._environment_limit_hit(st, "s1", "oom", 1) is None
    assert st.data["subtask_status"]["s1"] == "in_progress"
    res = leerie._environment_limit_hit(st, "s1", "oom", 2)
    assert res["status"] == "unconverged"
    assert st.data["unconverged_subtasks"]["s1"]["kind"] == \
        "environment_limit"


def test_unsized_runs_keep_the_ordinary_oom_retry(leerie, tmp_path):
    assert leerie._at_measured_ceiling(_St(tmp_path)) is False
    assert leerie._at_measured_ceiling(
        _St(tmp_path / "b", {"blt_peak": peaks_here(leerie, 1)})) is True


def test_unshared_host_user_can_use_its_own_dir(leerie, tmp_path,
                                                monkeypatch):
    """The rootless shape, live: a process in a nested user namespace whose
    single map entry makes the outer owner its own uid (`unshare --user
    --map-user`, as container-entry.sh drops to leerie) can create and lock
    slot files in a directory the outer identity owns."""
    if shutil.which("unshare") is None:
        pytest.skip("unshare not available")
    host = tmp_path / "host"
    host.mkdir()
    probe = subprocess.run(
        ["unshare", "--user", "--map-user=4242", "--map-group=4242",
         sys.executable, "-c",
         "import fcntl, os, sys; d = os.path.join(sys.argv[1], "
         "'build-slots'); os.makedirs(d, exist_ok=True); "
         "fd = os.open(os.path.join(d, 'slot-0'), os.O_RDONLY | os.O_CREAT, "
         "0o644); fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
         "print(os.getuid())", str(host)],
        capture_output=True, text=True)
    if probe.returncode != 0 and "Operation not permitted" in probe.stderr:
        pytest.skip("unprivileged user namespaces are disabled here")
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "4242"
    assert (host / "build-slots" / "slot-0").exists()


# ---- the baseline measures, records and applies; resume re-applies ---------

def _baseline_harness(leerie, tmp_path, monkeypatch, data):
    import types
    leerie_dir = tmp_path / "leerie_dir"
    (leerie._staging_path(leerie_dir)).mkdir(parents=True)
    run_dir = tmp_path / "state" / "runs" / "r1"
    (run_dir / "logs").mkdir(parents=True)
    st = types.SimpleNamespace(state_root=tmp_path / "state",
                               run_dir=run_dir, run_id="r1",
                               repo_root=tmp_path / "repo", data=data,
                               save=lambda: None)
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {
        "build": "make build", "lint": "make lint", "test": "pytest"})
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_mem_total_bytes", lambda *a: 40 * GIB)
    return leerie_dir, st


def test_baseline_measures_every_axis_and_raises_the_caps(
        leerie, tmp_path, monkeypatch):
    leerie_dir, st = _baseline_harness(
        leerie, tmp_path, monkeypatch,
        {"provision": {"recipe": []}, "verbosity": "quiet"})
    measured: list = []

    async def _contained(argv, **kw):
        measured.append((argv[2], kw["measure"], kw["memory_max_bytes"]))
        mem = {"make build": 9, "make lint": 1, "pytest": 3}[argv[2]] * GIB
        return {"rc": 0, "tail": "ok", "timed_out": False, "contained": True,
                "oom_kill": 0, "pids_denied": 0,
                "peak": {"memory_bytes": mem, "pids": 2500}}
    monkeypatch.setattr(leerie, "_run_contained", _contained)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}

    _run(leerie._capture_conformance_baseline(leerie_dir, st, caps))

    assert sorted(m[0] for m in measured) == ["make build", "make lint",
                                              "pytest"]
    assert all(m[1] is True and m[2] == 0 for m in measured)
    rec = st.data["blt_peak"]
    assert rec["host"] == [40 * GIB, len(leerie._host_cpu_list())]
    assert {c: p["memory_bytes"] for c, p in rec["commands"].items()} == {
        "make build": 9 * GIB, "make lint": GIB, "pytest": 3 * GIB}
    assert caps["worker_memory_max_bytes"] == int(1.25 * 9 * GIB) + \
        int(0.3 * GIB)
    assert caps["worker_pids_max"] == 3750


def test_resume_reapplies_the_recorded_peak(leerie, tmp_path, monkeypatch):
    leerie_dir, st = _baseline_harness(leerie, tmp_path, monkeypatch, {
        "conformance": {"_baseline": {"axes": {}, "red_axes": []}}})
    st.data["blt_peak"] = peaks_here(leerie, 9 * GIB, 2500)

    async def _never(*a, **k):
        raise AssertionError("a resumed baseline must not re-measure")
    monkeypatch.setattr(leerie, "_run_contained", _never)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}

    _run(leerie._capture_conformance_baseline(leerie_dir, st, caps))

    assert caps["worker_pids_max"] == 3750
    assert caps["worker_memory_max_bytes"] > 11 * GIB


def test_peak_client_degrades_to_none(leerie, monkeypatch):
    assert leerie._cgroup_peak(None) is None

    def _down(payload, timeout=5.0):
        raise OSError("no broker")
    monkeypatch.setattr(leerie, "_cgroup_request", _down)
    assert leerie._cgroup_peak("x") is None


# ---- a capped command's claim is its own recorded peak ---------------------

def test_a_merge_check_claims_its_own_peak_across_labels_and_db_wrappers(
        leerie, tmp_path, monkeypatch):
    """A merge check that needs a database runs behind a wrapper named for
    the call's label, which differs every round. The real `_ci_run` claims
    and records under the check's own words, so its second run, under
    another label, claims what its first took — capped, so no cap rises."""
    import contextlib
    import types
    tree = tmp_path / "tree"
    tree.mkdir()
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    run_dir = tmp_path / "state" / "runs" / "r1"
    run_dir.mkdir(parents=True)
    st = types.SimpleNamespace(run_dir=run_dir, run_id="r1",
                               repo_root=tmp_path / "repo", data={},
                               save=lambda: None)
    monkeypatch.setattr(leerie, "_db_reset_rule_patterns", lambda root: [])
    monkeypatch.setattr(leerie, "_measurement_grants",
                        lambda *a, **k: leerie.WorkerGrants((), ()))
    monkeypatch.setattr(leerie, "_test_db_argv",
                        lambda st_, tree_, name: ["db-wrap", name, "--"])
    claims: list = []

    @contextlib.asynccontextmanager
    async def _slot(st_, *, label, cmd=None):
        claims.append((cmd, leerie._build_claim_peak(st_, cmd)))
        yield 0
    monkeypatch.setattr(leerie, "_build_class_slot", _slot)
    ran: list = []

    async def _contained(argv, **kw):
        ran.append((argv, kw["measure"]))
        return {"rc": 0, "tail": "", "timed_out": False, "contained": True,
                "oom_kill": 0, "pids_denied": 0, "killed": False,
                "peak": {"memory_bytes": 2 * GIB, "pids": 40}}
    monkeypatch.setattr(leerie, "_run_contained", _contained)
    caps = {"worker_memory_max_bytes": 8 * GIB, "worker_pids_max": 2048}
    rec = {"requires": ["database"]}
    for label in ("redrive-r1-post-knip", "redrive-r2-post-knip"):
        _run(leerie._ci_run(["pnpm", "knip"], tree=tree, rec=rec, st=st,
                            caps=caps, label=label))
    assert [a[0][:2] for a in ran] == [["db-wrap", "ci-redrive-r1-post-knip"],
                                       ["db-wrap", "ci-redrive-r2-post-knip"]]
    assert all(m is True for _, m in ran)
    assert claims == [("pnpm knip", leerie._BUILD_PEAK_BYTES),
                      ("pnpm knip", 2 * GIB)]
    assert list(leerie._host_peaks(st)) == ["pnpm knip"]
    assert leerie._host_peaks(st)["pnpm knip"]["capped"] is True
    assert caps == {"worker_memory_max_bytes": 8 * GIB,
                    "worker_pids_max": 2048}
