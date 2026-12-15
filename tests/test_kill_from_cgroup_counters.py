"""A kill is read from the cgroup's kill counters, not from output text (#549).

DESIGN §9 *A kill is read from the cgroup's kill counters*: the kill's
signature (`_FORK_EAGAIN_MARKERS`) is also what a genuine failure prints —
EAGAIN from a non-blocking read — and since #547 reads every line for it,
such a genuine red became no verdict (`resource_killed`). Every command
whose kill decides a verdict now runs in a cgroup of its own, and the
broker's `kills` verb reports that cgroup's `oom_kill`, its `pids.events`
`max`, and the `pids.events.local` `max` summed over the cgroups above it.

The readers run the real path — real bash/python, real confinement, the real
`_run_contained` / `_run_streaming` / spawn gate and the real
`_capture_conformance_baseline` / `_measure_axes` / `_run_acceptance_file` /
`_acceptance_parse_probe` — with only the broker socket (`_cgroup_request`,
the process boundary) answered by a fake. The broker's side runs the real
`scripts/cgroup-broker.py` over fake cgroupfs trees, and one test feeds its
real `kills` reply to the real leerie parser.

Every reader decides a kill at one point, `_resource_killed` (`_measure_blt`
through `_axis_unmeasurable(full, ran)`). A command whose enrollment the
broker refused ran outside its cgroup, so nothing that cgroup reports is the
command's: its kill is left to the text.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

from tests.test_acceptance_gate import _caps, _repo, _st as _acc_st
from tests.test_resource_kill_anywhere_in_output import (KILL_THEN_TAIL,
                                                        _baseline, _state)

_BROKER_PATH = (Path(__file__).resolve().parent.parent
                / "scripts" / "cgroup-broker.py")

# A GENUINE failure whose output carries a kill marker: a non-blocking read
# of an empty pipe raises BlockingIOError, "[Errno 11] Resource temporarily
# unavailable", and python exits 1. No limit is near.
EAGAIN_RED = ("python3 -c 'import os; r, w = os.pipe(); "
              "os.set_blocking(r, False); os.read(r, 1)' || exit 1")
# A command the limits killed without saying so: no marker anywhere.
SILENT_RED = "seq 1 5; exit 1"

ZERO = "OK 0 0 0"


def _fake_broker(leerie, monkeypatch, kills: list[str],
                 enroll: str = "OK", stat: str = "OK 1 -1 0 0") -> list[str]:
    """Answer the broker socket. `kills` are the `kills` replies in order
    (the read before the spawn, then the one after); the last repeats.
    `enroll` is the reply to `enroll`, `stat` to `stat`."""
    seen: list[str] = []
    replies = list(kills)

    def req(payload: str, timeout: float = 5.0) -> str:
        verb = payload.split()[0]
        seen.append(verb)
        if verb == "probe":
            return "OK v2"
        if verb == "create":
            return "OK"
        if verb == "enroll":
            return enroll
        if verb == "stat":
            return stat
        if verb == "peak":
            return "OK 1000 3"
        if verb == "kills":
            return replies.pop(0) if len(replies) > 1 else replies[0]
        if verb == "destroy":
            return "OK"
        return "ERR unknown"

    monkeypatch.setattr(leerie, "_cgroup_request", req)
    monkeypatch.setattr(leerie, "_CGROUP_PROBE_RESULT", None)
    return seen


def _later(leerie, tmp_path, cmd):
    tree = tmp_path / "leerie_dir" / "worktrees" / "staging"
    tree.mkdir(parents=True)
    st = _state(tmp_path, tmp_path / "repo")
    return asyncio.run(leerie._measure_axes(
        str(tree), {"tests": cmd}, st, {"measurement_budget_floor_sec": 60, "measurement_budget_max_sec": 60},
        log_path=st.run_dir / "logs" / "m.log", verbosity="quiet",
        memo=False))["tests"]


def _verdict(ax: dict) -> tuple:
    return (ax["ran"], ax["measured"], ax["passed"],
            ax.get("unmeasured_reason"))


MEASURED_RED = (True, True, False, None)
KILLED = (True, False, None, "resource_killed")


# ---- a genuine EAGAIN failure stays a measured red -------------------------

def test_a_genuine_eagain_failure_is_measured_red_at_the_baseline(
        leerie, tmp_path, monkeypatch):
    seen = _fake_broker(leerie, monkeypatch, [ZERO])
    b = _baseline(leerie, tmp_path, monkeypatch, EAGAIN_RED)
    ax = b["axes"]["tests"]
    assert _verdict(ax) == MEASURED_RED
    assert "Resource temporarily unavailable" in ax["summary"]
    assert b["red_axes"] == ["tests"]
    # The counters were read before the spawn and after the exit.
    assert seen.count("kills") == 2
    assert seen.index("kills") < seen.index("enroll")


def test_a_genuine_eagain_failure_is_measured_red_later(leerie, tmp_path,
                                                         monkeypatch):
    seen = _fake_broker(leerie, monkeypatch, [ZERO])
    ax = _later(leerie, tmp_path, EAGAIN_RED)
    assert _verdict(ax) == MEASURED_RED
    assert "Resource temporarily unavailable" in ax["summary"]
    # The later measurement now has a cgroup of its own.
    assert seen.count("create") == 1 and seen.count("kills") == 2


# ---- a real kill is no verdict, said or not --------------------------------

@pytest.mark.parametrize("kills", [
    ["OK 0 0 0", "OK 0 3 0"],      # its own pids limit / a legacy kernel
    ["OK 0 0 7", "OK 0 0 8"],      # a limit above it was hit while it ran
    ["OK 0 0 0", "OK 1 0 0"],      # the OOM killer took one of its processes
], ids=["own-pids-denial", "ancestor-limit-hit", "oom-kill"])
def test_a_counted_kill_without_any_message_is_no_verdict(
        leerie, tmp_path, monkeypatch, kills):
    _fake_broker(leerie, monkeypatch, kills)
    assert _verdict(_later(leerie, tmp_path, SILENT_RED)) == KILLED


def test_a_counted_kill_is_no_verdict_at_the_baseline(leerie, tmp_path,
                                                      monkeypatch):
    _fake_broker(leerie, monkeypatch, ["OK 0 0 0", "OK 0 2 0"])
    b = _baseline(leerie, tmp_path, monkeypatch, SILENT_RED)
    assert _verdict(b["axes"]["tests"]) == KILLED
    assert "tests" not in b["red_axes"]


def test_limits_above_hit_before_it_ran_are_not_its_kill(leerie, tmp_path,
                                                        monkeypatch):
    """The counts above are cumulative: only their rise over the command's
    life is its kill."""
    _fake_broker(leerie, monkeypatch, ["OK 0 0 9", "OK 0 0 9"])
    assert _verdict(_later(leerie, tmp_path, SILENT_RED)) == MEASURED_RED


# ---- the text decides only where no counter can ----------------------------

@pytest.mark.parametrize("kills", [
    ["OK -1 -1 -1"],               # the kernel offers none of them
    ["OK 0 0 -1"],                 # one above could not be read
    ["ERR no such cgroup"],        # the broker could not read
], ids=["all-unreadable", "above-unreadable", "broker-error"])
def test_unreadable_counters_fall_back_to_the_kill_text(
        leerie, tmp_path, monkeypatch, kills):
    _fake_broker(leerie, monkeypatch, kills)
    assert _verdict(_later(leerie, tmp_path, KILL_THEN_TAIL)) == KILLED


def test_a_counter_that_rose_wins_over_one_that_could_not_be_read(
        leerie, tmp_path, monkeypatch):
    _fake_broker(leerie, monkeypatch, ["OK 0 0 -1", "OK 0 1 -1"])
    assert _verdict(_later(leerie, tmp_path, SILENT_RED)) == KILLED


# ---- held-out runs ----------------------------------------------------------

def _held_out(leerie, tmp_path, body):
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{body}; ' + '{test_files}"\n')
    st = _acc_st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text("def test_x():\n    pass\n")
    return asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p"))


def test_a_held_out_file_failing_with_eagain_is_a_measured_failure(
        leerie, tmp_path, monkeypatch):
    seen = _fake_broker(leerie, monkeypatch, [ZERO])
    assert _held_out(leerie, tmp_path, EAGAIN_RED) is False
    assert seen.count("kills") == 2


@pytest.mark.parametrize("kills", [
    ["OK 0 0 0", "OK 0 4 0"],
    ["OK 0 0 7", "OK 0 0 8"],
    ["OK 0 0 0", "OK 1 0 0"],
], ids=["own-pids-denial", "ancestor-limit-hit", "oom-kill"])
def test_a_held_out_file_the_limits_killed_is_no_verdict(
        leerie, tmp_path, monkeypatch, kills):
    _fake_broker(leerie, monkeypatch, kills)
    assert _held_out(leerie, tmp_path, SILENT_RED) is None


@pytest.mark.parametrize("kills,killed,reason", [
    ([ZERO], False, "failed before reaching the parse check"),
    (["OK 0 0 0", "OK 2 0 0"], True,
     "the test command was killed by the container's limits"),
], ids=["genuine-eagain", "oom-killed"])
def test_the_parse_probe_reads_the_kill_from_the_counters(
        leerie, tmp_path, monkeypatch, kills, killed, reason):
    _fake_broker(leerie, monkeypatch, kills)
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{EAGAIN_RED}; ' + '{test_files}"\n')
    st = _acc_st(leerie, tmp_path, repo, head)
    (repo / "test_probe_me.py").write_text("x = 1\n")
    probe = leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "test_probe_me.py",
        ["test_probe_me.py"], st.run_dir / "logs" / "p.log", "p")
    if killed:
        with pytest.raises(leerie.WorkerError, match=reason):
            asyncio.run(probe)
        return
    got, why = asyncio.run(probe)
    assert got is None
    assert reason in why


# ---- a refused enrollment: the counters are not the command's --------------
#
# The broker refused to enroll the process, so the command ran where it was
# spawned and its own cgroup stayed empty: zeros there say nothing about it.
# Before the fix those zeros read as "not killed" and overruled the kill text,
# so a real kill became a measured red.

REFUSED = "ERR enroll failed: no such process"


def _contained(leerie, tmp_path, name, measure=False):
    """The real `_run_contained` on the kill-then-tail command, confined to a
    measurement grant of a staging tree, as `_measure_blt` runs it."""
    tree = tmp_path / "leerie_dir" / "worktrees" / "staging"
    tree.mkdir(parents=True)
    st = _state(tmp_path, tmp_path / "repo")
    return asyncio.run(leerie._run_contained(
        ["bash", "-c", KILL_THEN_TAIL],
        grants=leerie._measurement_grants(st, tree), cwd=str(tree),
        name=name, run_id=None, memory_max_bytes=0, pids_max=0, timeout=60,
        log_path=st.run_dir / "logs" / f"{name}.log", label=name,
        measure=measure))


def test_a_refused_enrollment_leaves_the_kill_to_the_text_later(
        leerie, tmp_path, monkeypatch):
    seen = _fake_broker(leerie, monkeypatch, [ZERO], enroll=REFUSED)
    assert _verdict(_later(leerie, tmp_path, KILL_THEN_TAIL)) == KILLED
    assert "enroll" in seen


def test_a_refused_enrollment_leaves_the_kill_to_the_text_held_out(
        leerie, tmp_path, monkeypatch):
    seen = _fake_broker(leerie, monkeypatch, [ZERO], enroll=REFUSED)
    assert _held_out(leerie, tmp_path, KILL_THEN_TAIL) is None
    assert "enroll" in seen


def test_a_refused_enrollment_is_neither_contained_nor_counted(
        leerie, tmp_path, monkeypatch):
    """The value `_run_contained` hands every reader: killed None (the
    counters cannot say), contained False, and nothing else the empty cgroup
    reports — its stat counts and its peak are no more the command's than
    its kill counters — while the command still ran."""
    _fake_broker(leerie, monkeypatch, [ZERO], enroll=REFUSED,
                 stat="OK 0 -1 4 2")
    ran = _contained(leerie, tmp_path, "refused", measure=True)
    assert ran["rc"] == 1
    assert ran["killed"] is None
    assert ran["contained"] is False
    assert (ran["oom_kill"], ran["pids_denied"], ran["peak"]) == (0, 0, None)


def test_an_enrolled_command_keeps_its_cgroups_readings(leerie, tmp_path,
                                                        monkeypatch):
    """The converse of the above: enrolled, the same stat and peak replies
    are the command's."""
    _fake_broker(leerie, monkeypatch, [ZERO], stat="OK 0 -1 4 2")
    ran = _contained(leerie, tmp_path, "enrolled-m", measure=True)
    assert (ran["oom_kill"], ran["pids_denied"]) == (2, 4)
    assert ran["peak"]["memory_bytes"] == 1000


def test_an_accepted_enrollment_still_reads_the_counters(leerie, tmp_path,
                                                          monkeypatch):
    """The converse: enrolled, zero counters overrule the same kill text."""
    _fake_broker(leerie, monkeypatch, [ZERO])
    ran = _contained(leerie, tmp_path, "enrolled")
    assert ran["rc"] == 1
    assert ran["killed"] is False
    assert ran["contained"] is True


# ---- `_kills_verdict` --------------------------------------------------------

@pytest.mark.parametrize("before,after,want", [
    ((0, 0, 0), (0, 0, 0), False),
    ((0, 0, 4), (0, 0, 4), False),
    ((0, 0, 4), (0, 0, 5), True),
    ((0, 0, 0), (1, 0, 0), True),
    ((0, 0, 0), (0, 1, 0), True),
    ((0, 0, 0), (-1, 0, 0), None),
    ((0, 0, -1), (0, 0, 3), None),
    (None, (0, 0, 3), None),
    (None, (0, 2, 3), True),
    ((0, 0, 0), None, None),
    # a cgroup whose name was used before: its old counts are not this kill
    ((0, 2, 0), (0, 2, 0), False),
    ((1, 0, 0), (1, 0, 0), False),
    ((0, 2, 0), (0, 3, 0), True),
])
def test_kills_verdict(leerie, before, after, want):
    assert leerie._kills_verdict(before, after) is want


# ---- the broker's `kills` verb over fake cgroupfs trees ----------------------

def _load_broker(name: str):
    spec = importlib.util.spec_from_file_location(name, _BROKER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _events(d: Path, name: str, **kv: int) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join(f"{k} {v}\n" for k, v in kv.items()))


@pytest.fixture
def v2(tmp_path, monkeypatch):
    """A rootless-shaped v2 tree: the worker cgroup under leerie.slice under
    a delegated user service, under a user slice, under the cgroupfs root."""
    mod = _load_broker("cgroup_broker_kills")
    fs = tmp_path / "cgroup"
    user = fs / "user.slice" / "user-1000.slice"
    service = user / "user@1000.service"
    monkeypatch.setattr(mod, "CGROUPFS_ROOT", str(fs))
    monkeypatch.setattr(mod, "V2_ROOT", str(service))
    monkeypatch.setattr(mod, "_HIER", "v2")
    w = service / mod.SLICE / "leerie-w-run-cmd"
    _events(w, "memory.events", low=0, oom=1, oom_kill=1)
    _events(w, "pids.events", max=0)
    return mod, fs, user, service, w


def _hierarchical(fs: Path, user: Path, service: Path, w: Path,
                  user_max: int) -> None:
    _events(w, "pids.events.local", max=0)
    _events(service / "leerie.slice", "pids.events.local", max=0)
    _events(service, "pids.events.local", max=0)
    _events(user, "pids.events.local", max=user_max)
    _events(user.parent, "pids.events.local", max=0)


def test_kills_sums_the_limits_above_on_a_hierarchical_kernel(v2):
    mod, fs, user, service, w = v2
    _hierarchical(fs, user, service, w, user_max=6)
    assert mod._handle("kills run-cmd") == "OK 1 0 6"


def test_kills_reads_nothing_above_on_a_kernel_counting_the_forking_cgroup(v2):
    """No `pids.events.local` on the cgroup: a denial is counted in its own
    `pids.events`, whatever limit denied it."""
    mod, fs, user, service, w = v2
    _events(user, "pids.events.local", max=6)  # never read
    _events(w, "pids.events", max=4)
    assert mod._handle("kills run-cmd") == "OK 1 4 0"


def test_kills_says_unreadable_rather_than_zero(v2):
    mod, fs, user, service, w = v2
    _hierarchical(fs, user, service, w, user_max=6)
    (service / "pids.events.local").unlink()
    (w / "memory.events").unlink()
    assert mod._handle("kills run-cmd") == "OK -1 0 -1"


def test_kills_on_v1_reads_oom_control_and_the_forking_cgroup(tmp_path,
                                                             monkeypatch):
    mod = _load_broker("cgroup_broker_kills_v1")
    root = tmp_path / "cgroup"
    monkeypatch.setattr(mod, "V1_ROOT", str(root))
    monkeypatch.setattr(mod, "_HIER", "v1")
    pdir, mdir = (Path(p) for p in mod._v1_dirs("run-cmd"))
    _events(mdir, "memory.oom_control", oom_kill_disable=0, under_oom=0,
            oom_kill=3)
    _events(pdir, "pids.events", max=5)
    assert mod._handle("kills run-cmd") == "OK 3 5 0"
    (pdir / "pids.events").unlink()
    assert mod._handle("kills run-cmd") == "OK 3 -1 0"


def test_the_real_broker_reply_parses_in_leerie(leerie, v2, monkeypatch):
    mod, fs, user, service, w = v2
    _hierarchical(fs, user, service, w, user_max=6)
    monkeypatch.setattr(leerie, "_cgroup_request",
                        lambda payload, timeout=5.0: mod._handle(payload))
    assert leerie._cgroup_kills("run-cmd") == (1, 0, 6)
