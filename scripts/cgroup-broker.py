#!/usr/bin/env python3
"""Cgroup broker for leerie worker containment.

Why this exists (DESIGN §6 *Memory containment*): the orchestrator runs
as the dropped-privilege `leerie` user (rootful) or a nested-userns-
remapped identity (rootless), but cgroup enforcement — creating a worker
cgroup, setting its limits, enrolling the worker PID, tearing it down —
requires an identity that actually owns (or was delegated) the relevant
cgroup subtree:
  - Migrating a task into a cgroup requires write access to
    `cgroup.procs` of the destination AND the nearest common ancestor of
    source and destination (NOT the source itself). Workers are born in
    a container-runtime-owned scope (`/system.slice/nerdctl-*.scope`
    locally, the machine scope on Fly, or — rootless — a scope the
    rootless containerd's own cgroup driver created).
  - A cgroup subtree keeps its controller limit files (`pids.max`,
    `memory.max`) owned by whoever created it. Real root, or a UID that
    was delegated the parent directory and created the subtree itself,
    can set these; anyone else cannot.

This broker is launched by `scripts/container-entry.sh` at PID 1
*before* the privilege drop to `leerie` — real root in the rootful case,
the rootlesskit-mapped host UID in the rootless case — and the
orchestrator drives it over a descriptor it inherits, one end of a socket
pair made here (`spawn`), regardless of which identity that is. No
pathname exists to connect to, so only the orchestrator can reach it
(DESIGN §6 *No leerie service is reachable by a path from a process it
does not serve*). It is the single most-privileged surface in the worker
path, so it is deliberately
tiny and validates every input.

Rootless: rootlesskit maps the container's "root" to the real host UID,
which has no privilege over the top-level `/sys/fs/cgroup` — but systemd
already delegates a writable subtree per login session at
`/sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/`, chowned
to that UID. `container-entry.sh` anchors `leerie.slice` there instead of
the top level (via `LEERIE_CGROUP_V2_ROOT`, below) when it detects
rootless mode. The broker runs as that same delegated UID, and any
cgroup it creates under that subtree gets that UID's ownership on every
interface file, so create/enroll/limit-set all work directly. The
common-ancestor requirement for migration is satisfied because
`user@<uid>.service` — the ancestor of both the worker's native container
scope and our `leerie.slice` — is exactly what's delegated.

Protocol (one request per message on the descriptor, carrying the
client's reply socket; one newline-terminated response on that socket):
  ping                          -> OK
  probe                         -> OK <hierarchy>   (round-trips create+enroll+destroy of a throwaway cgroup)
  create <sid> <mem_bytes> <pids_max>  -> OK | ERR <msg>
  enroll <sid> <pid>            -> OK | ERR <msg>
  destroy <sid>                 -> OK | ERR <msg>
  stat <sid>                    -> OK <pids.current> <pids.max> <pids.events.max> <memory.events.oom_kill> | ERR <msg>
  kills <sid>                   -> OK <oom_kill> <pids_denied> <pids_denied_above> | ERR <msg>
                                    (read-only; -1 when unreadable. Whether the
                                    limits killed a confined command, read from
                                    the kernel's counters, never from its output:
                                    see _v2_kills / _v1_kills.)
  peak <sid>                    -> OK <memory peak bytes> <pids peak> | ERR <msg>
                                    (read-only; -1 when unreadable. v2 reads
                                    memory.peak / pids.peak; v1 has no pids
                                    peak, so it reads memory.max_usage_in_bytes
                                    and reports -1 for pids — the orchestrator
                                    polls `stat`'s pids.current instead.)
  slice                         -> OK <leerie.slice memory.max, -1 if unset> <live sibling worker cgroups> <unreclaimable bytes, -1 if unreadable>
                                    (read-only. Used to gate worker admission on
                                    measured slice headroom: slice memory.max
                                    minus UNRECLAIMABLE usage — page cache is
                                    excluded, so this is not memory.current.
                                    Per-worker sizing is load-independent and
                                    does NOT consume the live-sibling count.)
  cpu                           -> OK <the tightest CPU quota on leerie.slice and its ancestors, in thousandths of a CPU; -1 if none>
                                    (read-only. The quota caps the host's CPU
                                    budget, DESIGN §6 *CPU is one host-wide
                                    budget, and a command waits for its share
                                    of it*. v2 reads each level's cpu.max; v1
                                    the cpu controller's cfs quota and period
                                    on this process's own cpu cgroup and its
                                    ancestors.)

`<sid>` is validated against `^[A-Za-z0-9._-]+$` and only ever composed
into `leerie-w-<sid>` under the fixed slice — no path traversal. `<pid>`,
`<mem_bytes>`, `<pids_max>` must be non-negative integers.

cgroup v1 vs v2 (both reproduced): on v2 (Colima, and rootless via the
delegated user slice) we write the unified
`<v2-root>/leerie.slice/leerie-w-<sid>/{pids,memory}.max`. On v1/hybrid
(Fly Firecracker VMs) the unified mount has no controllers, so we write
the split hierarchies (`/sys/fs/cgroup/pids/leerie.slice/...`,
`/sys/fs/cgroup/memory/leerie.slice/...`) — v1/hybrid is always rooted at
the literal `/sys/fs/cgroup`, since it's only ever observed on Fly
(rootful Firecracker), never rootless. The hierarchy is detected once
at startup and reported by `probe` so the orchestrator's telemetry records
which path was taken.

Enrollment order is the client's, and it matters: a process's children are
born in whatever cgroup it is in when it forks, so the orchestrator creates
the cgroup, starts the process as a gate blocked on a pipe, enrolls the
gate's pid here, and only then releases it to `exec` the real command
(DESIGN §6 *Enrollment holds the spawn*). Enrolling after a free-running
spawn leaked 71 of 72 build descendants on rootful.
"""

import contextlib
import os
import re
import signal
import socket
import sys
import time

SLICE = "leerie.slice"
# v1/hybrid (Fly Firecracker VMs) is always the literal cgroupfs root — it's
# never observed rootless, so this one is not overridable.
V1_ROOT = "/sys/fs/cgroup"
# v2 unified root. Rootful (Colima, Fly): the literal cgroupfs root.
# Rootless: container-entry.sh sets LEERIE_CGROUP_V2_ROOT to the
# systemd-delegated user slice (see module docstring) before launching us,
# since we have no privilege over the true top level there.
V2_ROOT = os.environ.get("LEERIE_CGROUP_V2_ROOT", "/sys/fs/cgroup")
# The cgroupfs mount itself, whatever V2_ROOT is: `kills` reads every cgroup
# above a worker's up to here, past the delegated slice on a rootless host
# (the user slice's own task limit is one of them).
CGROUPFS_ROOT = "/sys/fs/cgroup"
_SID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# `destroy` waits for the killed subtree to actually drain before rmdir'ing
# (see _drain_then_rmdir). 10s is derived from measurement, not intuition:
# SIGKILL -> fully-reaped, worst of 3 on a loaded host (loadavg 66/32 cores,
# the regime drains actually happen in), was 37ms at 10 procs, 40ms at 100,
# 531ms at 500 and 1667ms at 1200 — roughly linear above 500 at ~1.62ms/proc.
# The largest tree observed in real logs is 3385, which extrapolates to ~5.2s.
# A 2s budget therefore covers the median conformer (984 procs, ~1.3s) but
# NOT that tail; 10s covers ~6300 with margin. The figures were measured with
# `sleep`, the cheapest possible process — real subprocesses (node, pytest)
# unmap more memory and hold more fds, so these are a lower bound.
#
# Note the drain is now a backstop rather than the primary fix: the
# orchestrator reaps its own tracked subprocesses before calling destroy
# (DESIGN §6 *Reap the worker's own subprocesses before destroying its
# cgroup*), so what remains here is the residual race of a tree still dying.
# The orchestrator's destroy is fire-and-forget on a finished worker, so this
# wait is off the critical path.
_DESTROY_DRAIN_TIMEOUT_SEC = 10.0
_DESTROY_DRAIN_POLL_SEC = 0.05
# v1 waits for a migration that has already either succeeded or failed, not
# for an in-flight async kill (v1 has no `cgroup.kill`) — so a long wait
# cannot change the outcome, and _v1_destroy pays it twice, once per
# controller dir. Short enough to stay off the critical path, long enough to
# cover a pid dying between the procs read and its migration write.
_V1_DRAIN_TIMEOUT_SEC = 0.5

# Hierarchy is one of: "v2", "v1", "none". Decided at startup by _detect().
_HIER = "none"


def _log(msg: str) -> None:
    # PID 1's stdout is the container log; prefix so these lines are greppable.
    print(f"[cgroup-broker] {msg}", file=sys.stderr, flush=True)


def _detect() -> str:
    """Decide which cgroup hierarchy is usable. v2 if the unified mount
    exposes controllers we can enable; v1 if the split controller mounts
    exist; else none."""
    try:
        if os.path.isfile(f"{V2_ROOT}/cgroup.controllers"):
            # Unified. Ensure pids+memory are delegatable into children.
            _write(f"{V2_ROOT}/{SLICE}/cgroup.subtree_control",
                   "+pids +memory", swallow=True, mkparent=True)
            ctrls = _read(f"{V2_ROOT}/{SLICE}/cgroup.controllers")
            if "pids" in ctrls and "memory" in ctrls:
                return "v2"
        # v1/hybrid: split controllers each at their own mount. Always at
        # the literal root — never observed rootless (see V1_ROOT above).
        if os.path.isdir(f"{V1_ROOT}/pids") and os.path.isdir(f"{V1_ROOT}/memory"):
            return "v1"
    except OSError as e:
        _log(f"detect error: {e}")
    return "none"


def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _write(path: str, val: str, swallow: bool = False,
           mkparent: bool = False) -> None:
    if mkparent:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "w") as f:
            f.write(val)
    except OSError:
        if not swallow:
            raise


# --- pids.* parsers (for the read-only `stat` verb) ------------------------
# Missing/unreadable files (containment off, race with destroy) degrade to
# safe sentinels rather than raising: current/events → 0, max → -1 ("no cap
# known"), so the orchestrator never false-detects exhaustion from a read
# error. `pids.max` may be the literal string "max" (unlimited).

def _pids_current(path: str) -> int:
    try:
        return int(_read(path).strip())
    except ValueError:
        return 0


def _pids_max(path: str) -> int:
    raw = _read(path).strip()
    if not raw or raw == "max":
        return -1
    try:
        return int(raw)
    except ValueError:
        return -1


def _pids_events_max(path: str) -> int:
    # cgroup v2 pids.events: newline-separated "<key> <count>" lines. The
    # `max` key counts fork denials — the definitive PID-exhaustion signal.
    for line in _read(path).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "max":
            try:
                return int(parts[1])
            except ValueError:
                return 0
    return 0


def _memory_events_oom(path: str) -> int:
    # cgroup v2/v1 memory.events: newline-separated "<key> <count>" lines.
    # The `oom_kill` key counts times the OOM killer fired inside this
    # cgroup — the definitive memory-exhaustion signal (mirrors
    # _pids_events_max above). Missing/unreadable file degrades to 0.
    for line in _read(path).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "oom_kill":
            try:
                return int(parts[1])
            except ValueError:
                return 0
    return 0


def _event_count(path: str, key: str) -> int:
    """`<key> <count>` from a cgroup events file, or -1 when the file or the
    key cannot be read: unlike the `stat` parsers above, `kills` must tell
    "nothing happened" from "could not look" (DESIGN §9 *A kill is read from
    the cgroup's kill counters*)."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return -1
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == key:
            try:
                return int(parts[1])
            except ValueError:
                return -1
    return -1


# --- v2 paths --------------------------------------------------------------

def _v2_dir(sid: str) -> str:
    return f"{V2_ROOT}/{SLICE}/leerie-w-{sid}"


def _v2_create(sid: str, mem: int, pids: int) -> None:
    d = _v2_dir(sid)
    os.makedirs(d, exist_ok=True)
    if pids > 0:
        _write(f"{d}/pids.max", str(pids))
    if mem > 0:
        _write(f"{d}/memory.max", str(mem))
        # Match _cgroup_create's prior behavior: no swap padding to delay OOM.
        _write(f"{d}/memory.swap.max", "0", swallow=True)


def _v2_enroll(sid: str, pid: int) -> None:
    _write(f"{_v2_dir(sid)}/cgroup.procs", str(pid))


def _drain_then_rmdir(d: str, budget_sec: float) -> str | None:
    """Wait for `d/cgroup.procs` to drain, then rmdir it. Returns None on
    success or the OSError message once `budget_sec` is exhausted.

    The budget is a parameter rather than a constant because the two
    hierarchies are waiting for different things. On v2 the wait is for an
    ASYNCHRONOUS `cgroup.kill` the kernel is already carrying out, so it
    should be generous. On v1 there is no `cgroup.kill` at all: `_v1_destroy`
    migrates survivors to the parent first, and that either worked or did
    not before we get here — if it failed the processes are still alive and
    unmigrated, so `cgroup.procs` will never drain and a long wait buys
    nothing (twice over, since v1 loops two controller dirs). A short v1
    budget still covers the one race that matters there: a pid dying between
    the read of `cgroup.procs` and the write that migrates it.

    `cgroup.kill` is ASYNCHRONOUS: it delivers SIGKILL and returns, while
    the kernel tears the processes down over the following moments. An
    immediate `os.rmdir` therefore races that teardown and loses with
    EBUSY, leaking the directory — measured, 115 stale `leerie-w-*` dirs of
    which 88 were `-conformer`, whose test-suite subprocess trees reach
    hundreds of PIDs and take correspondingly longer to die. The
    orchestrator had been naming the cause all along: `cgroup destroy
    failed (ERR Device or resource busy); dir may be leaked`.

    Polls the real completion signal (procs draining) rather than sleeping
    a fixed interval, because how long teardown takes scales with the tree
    the worker built. Still returns the error when the budget runs out, so
    a genuine leak is reported rather than silently swallowed by retrying."""
    # Already gone: destroy is idempotent, and there is nothing to drain.
    # Without this, FileNotFoundError (an OSError like any other) would be
    # retried for the whole budget — 10s per call, 20s on v1's two dirs —
    # in a cleanup path that runs for every worker.
    if not os.path.isdir(d):
        return None
    deadline = time.monotonic() + budget_sec
    err: str | None = None
    while True:
        if not _read(f"{d}/cgroup.procs").strip():
            try:
                os.rmdir(d)
                return None
            except FileNotFoundError:
                # Reaped concurrently between the isdir() guard above and
                # here. Same disposition as the guard: already-gone is
                # success. Without this arm the retry loop would spend the
                # whole budget and then report a leak for a dir that is in
                # fact gone.
                return None
            except OSError as e:
                # Drained but still busy (e.g. a child cgroup, or a PID
                # reaped between the read and the rmdir) — keep retrying
                # within the same budget.
                err = str(e.strerror or e)
        if time.monotonic() >= deadline:
            if err is None:
                err = "Device or resource busy"
            return err
        time.sleep(_DESTROY_DRAIN_POLL_SEC)


def _v2_destroy(sid: str) -> str | None:
    """SIGKILL the worker subtree, wait for it to drain, then rmdir. Returns
    None on success, or the OSError message on failure (e.g. a lingering
    process kept it busy for the whole drain budget)."""
    d = _v2_dir(sid)
    _write(f"{d}/cgroup.kill", "1", swallow=True)
    return _drain_then_rmdir(d, _DESTROY_DRAIN_TIMEOUT_SEC)


def _peak_value(path: str) -> int:
    # A peak file holds one integer; absent (kernel without it) or
    # unreadable degrades to -1, "unknown", never 0, which would read as a
    # measured zero.
    raw = _read(path).strip()
    try:
        return int(raw)
    except ValueError:
        return -1


def _v2_peak(sid: str) -> tuple[int, int]:
    d = _v2_dir(sid)
    return (_peak_value(f"{d}/memory.peak"), _peak_value(f"{d}/pids.peak"))


def _v2_stat(sid: str) -> tuple[int, int, int, int]:
    d = _v2_dir(sid)
    return (_pids_current(f"{d}/pids.current"),
            _pids_max(f"{d}/pids.max"),
            _pids_events_max(f"{d}/pids.events"),
            _memory_events_oom(f"{d}/memory.events"))


def _v2_denied_above(d: str) -> int:
    """Fork denials by a pids limit ABOVE cgroup `d`, summed over every
    ancestor up to the cgroupfs root.

    Where a denial is counted depends on the kernel. Before 6.13 (and under
    `pids_localevents`) it is counted in the cgroup the fork came from, so
    `d`'s own `pids.events` already holds it and this is 0. From 6.13 it is
    counted only at the cgroup whose limit was hit (`pids.events.local`) and
    above it (`pids.events`), never at the forking cgroup: an uncapped `d`
    under an exhausted ancestor reads 0 itself. `d` offering
    `pids.events.local` says which kernel this is. -1 when an ancestor's
    file cannot be read on a kernel that has them."""
    if not os.path.exists(f"{d}/pids.events.local"):
        return 0
    root = os.path.realpath(CGROUPFS_ROOT)
    total = 0
    cur = os.path.dirname(os.path.realpath(d))
    while cur.startswith(root + "/"):
        n = _event_count(f"{cur}/pids.events.local", "max")
        if n < 0:
            return -1
        total += n
        cur = os.path.dirname(cur)
    return total


def _v2_kills(sid: str) -> tuple[int, int, int]:
    d = _v2_dir(sid)
    # oom_kill is recorded at the killed process's own cgroup wherever the
    # limit sits, so this cgroup's count is complete on every kernel.
    return (_event_count(f"{d}/memory.events", "oom_kill"),
            _event_count(f"{d}/pids.events", "max"),
            _v2_denied_above(d))


# --- v1 paths (split controllers) -----------------------------------------

def _v1_dirs(sid: str) -> tuple[str, str]:
    return (f"{V1_ROOT}/pids/{SLICE}/leerie-w-{sid}",
            f"{V1_ROOT}/memory/{SLICE}/leerie-w-{sid}")


def _v1_create(sid: str, mem: int, pids: int) -> None:
    pdir, mdir = _v1_dirs(sid)
    os.makedirs(pdir, exist_ok=True)
    os.makedirs(mdir, exist_ok=True)
    if pids > 0:
        _write(f"{pdir}/pids.max", str(pids))
    if mem > 0:
        _write(f"{mdir}/memory.limit_in_bytes", str(mem))


def _v1_enroll(sid: str, pid: int) -> None:
    pdir, mdir = _v1_dirs(sid)
    # v1: enroll into every controller hierarchy via its tasks/cgroup.procs.
    _write(f"{pdir}/cgroup.procs", str(pid))
    _write(f"{mdir}/cgroup.procs", str(pid))


def _v1_destroy(sid: str) -> str | None:
    """rmdir both v1 controller dirs. Returns None on success, or the
    first OSError message encountered (pids dir checked before memory
    dir, matching _v1_dirs' ordering)."""
    pdir, mdir = _v1_dirs(sid)
    # v1 has no cgroup.kill; move survivors to the parent then rmdir.
    # Migration is likewise not instantaneous, so the same drain-then-rmdir
    # discipline applies here as on v2 (see _drain_then_rmdir).
    err = None
    for d in (pdir, mdir):
        for pid in _read(f"{d}/cgroup.procs").split():
            _write(f"{os.path.dirname(d)}/cgroup.procs", pid, swallow=True)
        e = _drain_then_rmdir(d, _V1_DRAIN_TIMEOUT_SEC)
        if e is not None and err is None:
            err = e
    return err


def _v1_peak(sid: str) -> tuple[int, int]:
    # v1 keeps a high-water mark for memory only; the pids controller has
    # none, so the client polls pids.current through `stat`.
    _pdir, mdir = _v1_dirs(sid)
    return (_peak_value(f"{mdir}/memory.max_usage_in_bytes"), -1)


def _v1_stat(sid: str) -> tuple[int, int, int, int]:
    # We do not read pids.events on v1 — always report events_max=0 and let
    # detection fall back to the current >= max comparison. (Newer kernels
    # do expose pids.events under the v1 pids controller, but skipping it
    # keeps v1 handling simple and portable across kernels that may or may
    # not have it.) memory.events IS present under the v1 memory
    # controller on modern kernels and carries the same oom_kill key, so
    # we read it from mdir (mirrors the split-controller layout in
    # _v1_dirs/_v1_create/_v1_enroll).
    pdir, mdir = _v1_dirs(sid)
    return (_pids_current(f"{pdir}/pids.current"),
            _pids_max(f"{pdir}/pids.max"),
            0,
            _memory_events_oom(f"{mdir}/memory.events"))


def _v1_kills(sid: str) -> tuple[int, int, int]:
    # v1 counts every denial in the cgroup the fork came from, whatever limit
    # denied it, so nothing above is read. v1 has no memory.events: its
    # oom_kill count is in memory.oom_control.
    pdir, mdir = _v1_dirs(sid)
    return (_event_count(f"{mdir}/memory.oom_control", "oom_kill"),
            _event_count(f"{pdir}/pids.events", "max"),
            0)


# --- slice-wide read (N9: per-worker sizing must be aware of the shared
# leerie.slice budget and how many sibling worker cgroups are actually
# live right now, not merely how many exist — see N17: finished runs'
# empty leerie-w-* dirs persist, so a bare directory count overcounts). --

def _slice_dir() -> str:
    return f"{V2_ROOT}/{SLICE}" if _HIER == "v2" else f"{V1_ROOT}/memory/{SLICE}"


def _slice_memory_max() -> int:
    # v2: unified memory.max under the slice. v1: split memory controller's
    # memory.limit_in_bytes. Either may read "max"/be absent (no configured
    # ceiling) -> -1, meaning "no shared budget known" to the caller.
    path = (f"{V2_ROOT}/{SLICE}/memory.max" if _HIER == "v2"
            else f"{V1_ROOT}/memory/{SLICE}/memory.limit_in_bytes")
    raw = _read(path).strip()
    if not raw or raw == "max":
        return -1
    try:
        return int(raw)
    except ValueError:
        return -1


def _slice_unreclaimable() -> int:
    """Bytes in the slice the kernel CANNOT free under pressure. Returns -1
    when unreadable, which the caller treats as "unknown" and fails open.

    Deliberately not `memory.current`: that counts page cache, which is
    reclaimable, and on a live host 10.4 GiB of the 20.5 GiB in use was
    `inactive_file`. Gating admission on `memory.current` would therefore
    under-report headroom by half and stall a fleet with ample room.

    v2 counts anon + unevictable + unreclaimable slab. Anon is included
    because worker cgroups run with `memory.swap.max=0`, so it cannot be
    paged out. v1's memory controller spells the same quantities
    `total_rss` / `total_unevictable`."""
    raw = _read(f"{_slice_dir()}/memory.stat")
    if not raw:
        return -1
    fields = ("anon", "unevictable", "slab_unreclaimable") if _HIER == "v2" \
        else ("total_rss", "total_unevictable")
    vals: dict[str, int] = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in fields:
            try:
                vals[parts[0]] = int(parts[1])
            except ValueError:
                return -1
    # Require the primary anon/rss key; the others are best-effort extras
    # that some kernels omit, and treating their absence as a read failure
    # would fail open far more often than necessary.
    primary = fields[0]
    if primary not in vals:
        return -1
    return sum(vals.values())


def _live_sibling_count() -> int:
    # A worker cgroup is "live" iff it currently has enrolled processes —
    # cgroup.procs is non-empty. Finished runs' cgroups persist empty (N17)
    # and must not be counted; counting bare `leerie-w-*` directories
    # overcounted 7x when this was measured live.
    d = _slice_dir()
    try:
        entries = os.listdir(d)
    except OSError:
        return 0
    procs_name = "cgroup.procs"
    count = 0
    for name in entries:
        if not name.startswith("leerie-w-"):
            continue
        if _read(f"{d}/{name}/{procs_name}").strip():
            count += 1
    return count


# Minimum age before an empty worker cgroup is considered abandoned rather
# than in-flight. The hazard is narrow but real: `create` and `enroll` are
# two separate client round-trips, so a freshly created cgroup legitimately
# has an empty `cgroup.procs` for the moment between them — and a
# *concurrently running second run* has its own broker, which this one does
# not serialize against (two brokers were observed live on one host).
#
# An hour is far beyond that window and far below the age of a real orphan:
# measured on the host that motivated this, the 115 abandoned directories
# spanned 14 days while every live worker's directory was minutes old.
_ORPHAN_MIN_AGE_SEC = 3600.0

# Hard ceiling on the whole sweep. It runs before the first request is
# read, so any time spent here is time the orchestrator's first broker
# request waits on — and a request that times out fails open, degrading
# worker sizing silently. A partial sweep is strictly better than a delayed
# answer: whatever is missed is reclaimed on the next start.
_SWEEP_TOTAL_BUDGET_SEC = 5.0


def _sweep_orphaned_worker_cgroups() -> int:
    """Remove empty, old `leerie-w-*` directories left by earlier runs.
    Returns how many were reclaimed.

    Worker cgroups live on the HOST cgroupfs (workers run with
    `--cgroupns=host`), so they outlive the container that made them. Before
    the drain-then-rmdir fix they accumulated without bound — `cgroup.kill`
    is asynchronous, so an immediate `rmdir` raced kernel teardown and lost
    with EBUSY, worst for conformers whose process trees reach hundreds of
    PIDs. That is fixed, and nothing has leaked since; but nothing reclaims
    what already leaked either, and a SIGKILLed orchestrator still skips its
    own cleanup. This is the reclaim half.

    **Deliberately cross-run.** It removes other runs' abandoned
    directories, not just this run's: that is the point — the accumulated
    pile belongs to runs that are long gone. The two guards that make it
    safe are `cgroup.procs` being empty (never true of a live worker with
    processes in it) and `_ORPHAN_MIN_AGE_SEC` (covers the create/enroll
    window, including a concurrent run's, which no cross-broker lock could).

    Scoping by "is a container with this run id still around" was
    considered and rejected: a resumed run keeps its original `--run-id`
    while getting a NEW container, so that predicate reports false-dead on
    every resumed run — checked against the live host, where it would have
    deleted both running runs' cgroups.

    Runs before the first request is read (see `_start`), so no client of
    THIS broker can be mid-create while it walks."""
    _started = time.monotonic()
    if _HIER not in ("v1", "v2"):
        # No usable hierarchy: `_slice_dir()` would fall back to the v1
        # memory path on a host the broker has just declared unusable, and
        # walking it is meaningless.
        return 0
    now = time.time()
    # Count WORKERS, not directories: v1 splits one worker across two
    # controller dirs, so a per-dir tally double-reports it.
    reclaimed: set[str] = set()
    # Names whose removal failed in AT LEAST ONE controller dir. Subtracted
    # at the end so a worker is counted only when every dir it owns is gone.
    failed: set[str] = set()
    # v1 splits a worker across two controller dirs; v2 has one. Walk
    # whatever the detected hierarchy actually uses rather than assuming.
    roots = ([f"{V1_ROOT}/pids/{SLICE}", f"{V1_ROOT}/memory/{SLICE}"]
             if _HIER == "v1" else [_slice_dir()])
    for root in roots:
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for name in entries:
            # Checked at the TOP of the loop, before the four `continue`s
            # below. Sitting after them, the budget bounded only removals —
            # and since each `_drain_then_rmdir(d, 0.0)` is microseconds,
            # that made it effectively unreachable, while the genuinely
            # unbounded part (one `_read` plus one `os.stat` per entry, on
            # every broker start) was never checked at all. A slice holding
            # tens of thousands of live-or-young entries is exactly the case
            # the ceiling exists for, and it is the case the old placement
            # could not see.
            if time.monotonic() - _started >= _SWEEP_TOTAL_BUDGET_SEC:
                _log(f"orphan sweep hit its {_SWEEP_TOTAL_BUDGET_SEC:.0f}s "
                     f"budget; {len(reclaimed - failed)} reclaimed, "
                     f"stopping early")
                return len(reclaimed - failed)
            if not name.startswith("leerie-w-"):
                continue
            d = f"{root}/{name}"
            if _read(f"{d}/cgroup.procs").strip():
                continue
            try:
                age = now - os.stat(d).st_mtime
            except OSError:
                continue
            if age < _ORPHAN_MIN_AGE_SEC:
                continue
            # Reuse the real teardown rather than a bare os.rmdir: it
            # already handles already-gone.
            #
            # Budget 0.0, NOT a retry window. A sweep candidate is by
            # construction already drained, so retrying buys nothing — and
            # an `rmdir` that fails here usually fails *permanently*: a
            # worker whose tests shelled out to a container runtime leaves
            # CHILD cgroups, so the parent's own `cgroup.procs` is empty
            # while `rmdir` returns ENOTEMPTY forever. With a per-dir retry
            # window each such orphan would tax every future broker start,
            # and this runs before the first request is read, so the
            # orchestrator's first `slice` request waits out that delay and,
            # past its timeout, silently degrades to /proc/meminfo sizing.
            if _drain_then_rmdir(d, 0.0) is None:
                reclaimed.add(name)
            else:
                # v1 splits one worker across pids/ and memory/. If either
                # dir survives, the worker is half-removed, not reclaimed —
                # and the ENOTEMPTY case above is exactly the one that
                # persists. Counting the name from the successful half
                # would report a reclaim the next `create` still has to
                # clean up after.
                failed.add(name)
    return len(reclaimed - failed)


# --- dispatch --------------------------------------------------------------

def _quota_milli(quota: int, period: int) -> int:
    return (quota * 1000) // period if quota > 0 and period > 0 else -1


def _cpu_quota_milli(top: str = "/sys/fs/cgroup") -> int:
    """The tightest CPU quota (thousandths of a CPU) on the cgroup the
    workers' commands run in and every ancestor this process can read, or
    -1 when none is set. v2: `cpu.max` from `leerie.slice` up to the
    cgroupfs root `top`. v1: `cpu.cfs_quota_us`/`cpu.cfs_period_us` from
    this process's own cpu cgroup up."""
    best = -1
    if _HIER == "v2":
        d = f"{V2_ROOT}/{SLICE}"
        while True:
            parts = _read(f"{d}/cpu.max").split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                q = _quota_milli(int(parts[0]), int(parts[1]))
                if q > 0 and (best < 0 or q < best):
                    best = q
            if os.path.normpath(d) == top or not d.startswith(top):
                break
            d = os.path.dirname(d)
        return best
    rel = ""
    for line in _read("/proc/self/cgroup").splitlines():
        _n, ctrls, path = (line.split(":", 2) + ["", ""])[:3]
        if "cpu" in ctrls.split(","):
            rel = path
            base = next((f"{V1_ROOT}/{m}" for m in (ctrls, "cpu,cpuacct",
                                                     "cpu")
                         if os.path.isdir(f"{V1_ROOT}/{m}")), None)
            break
    else:
        return -1
    if base is None:
        return -1
    d = os.path.normpath(f"{base}/{rel}")
    while True:
        quota, period = (_read(f"{d}/cpu.cfs_quota_us").strip(),
                         _read(f"{d}/cpu.cfs_period_us").strip())
        if quota.isdigit() and period.isdigit():
            q = _quota_milli(int(quota), int(period))
            if q > 0 and (best < 0 or q < best):
                best = q
        if d == base or not d.startswith(base):
            break
        d = os.path.dirname(d)
    return best


def _valid_sid(sid: str) -> bool:
    return bool(_SID_RE.match(sid)) and ".." not in sid


def _do(verb: str, args: list[str]) -> str:
    if _HIER == "none":
        return "ERR no usable cgroup hierarchy"
    create = _v2_create if _HIER == "v2" else _v1_create
    enroll = _v2_enroll if _HIER == "v2" else _v1_enroll
    destroy = _v2_destroy if _HIER == "v2" else _v1_destroy
    stat = _v2_stat if _HIER == "v2" else _v1_stat
    peak = _v2_peak if _HIER == "v2" else _v1_peak
    kills = _v2_kills if _HIER == "v2" else _v1_kills

    if verb == "create":
        sid, mem, pids = args[0], int(args[1]), int(args[2])
        if not _valid_sid(sid):
            return "ERR bad sid"
        if mem < 0 or pids < 0:
            return "ERR bad limit"
        create(sid, mem, pids)
        return "OK"
    if verb == "enroll":
        sid, pid = args[0], int(args[1])
        if not _valid_sid(sid) or pid <= 0:
            return "ERR bad sid/pid"
        enroll(sid, pid)
        return "OK"
    if verb == "destroy":
        sid = args[0]
        if not _valid_sid(sid):
            return "ERR bad sid"
        # The PIDs cgroup.kill is about to kill. They reparent to the
        # orchestrator as zombies, and only the client can wait for them, so
        # name them in the reply (DESIGN §6 *Zombie reaping*). v1 migrates
        # survivors alive instead of killing them: nothing to name.
        killed = (_read(f"{_v2_dir(sid)}/cgroup.procs").split()
                  if _HIER == "v2" else [])
        err = destroy(sid)
        if err is not None:
            return f"ERR {err}"
        return " ".join(["OK", *(p for p in killed if p.isdigit())])
    if verb == "stat":
        sid = args[0]
        if not _valid_sid(sid):
            return "ERR bad sid"
        cur, mx, ev, oom = stat(sid)
        return f"OK {cur} {mx} {ev} {oom}"
    if verb == "kills":
        sid = args[0]
        if not _valid_sid(sid):
            return "ERR bad sid"
        oom, denied, above = kills(sid)
        return f"OK {oom} {denied} {above}"
    if verb == "peak":
        sid = args[0]
        if not _valid_sid(sid):
            return "ERR bad sid"
        mem_peak, pids_peak = peak(sid)
        return f"OK {mem_peak} {pids_peak}"
    if verb == "slice":
        return (f"OK {_slice_memory_max()} {_live_sibling_count()} "
                f"{_slice_unreclaimable()}")
    if verb == "cpu":
        return f"OK {_cpu_quota_milli()}"
    return f"ERR unknown verb {verb}"


def _handle(line: str) -> str:
    parts = line.strip().split()
    if not parts:
        return "ERR empty"
    verb, args = parts[0], parts[1:]
    if verb == "ping":
        return "OK"
    if verb == "probe":
        # End-to-end round-trip on a throwaway sid: the true test of the
        # path workers use (create + enroll a real pid + destroy).
        # Per-probe random suffix so two concurrent containers' startup
        # probes never share `leerie-w-PROBE` under the same VM slice
        # (the --cgroupns=host case). Without it, one container's probe
        # `destroy` (v2 cgroup.kill) could SIGKILL another's probe child
        # or rmdir its cgroup mid-probe — the same cross-run collision
        # class the run-scoped worker cgroup name fixes (see leerie.py
        # `_cgroup_worker_sid`). os.urandom is unique regardless of PID
        # namespace (a container's PIDs reset from 1, so a PID suffix
        # would not be); `PROBE-<8hex>` passes `_valid_sid`.
        sid = f"PROBE-{os.urandom(4).hex()}"
        try:
            child = os.fork()
            if child == 0:  # noqa: SIM115 — child just idles until killed
                signal.pause()
                os._exit(0)
            _do("create", [sid, "0", "64"])
            r = _do("enroll", [sid, str(child)])
            # Reap the child BEFORE destroy: on v2 `_do("destroy")` writes
            # cgroup.kill, which SIGKILLs the enrolled child — if PID 1 then
            # reaps the zombie before our os.kill/waitpid, those would raise
            # ProcessLookupError/ChildProcessError and falsely fail an
            # otherwise-healthy probe. Kill+reap here, tolerate already-gone.
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, signal.SIGKILL)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(child, 0)
            _do("destroy", [sid])
            return f"OK {_HIER}" if r == "OK" else f"ERR probe enroll: {r}"
        except OSError as e:
            return f"ERR probe: {e}"
    try:
        return _do(verb, args)
    except (OSError, ValueError, IndexError) as e:
        return f"ERR {type(e).__name__}: {e}"


def serve(ctrl: socket.socket) -> None:
    """Answer requests on `ctrl`, the broker's end of the descriptor pair
    the orchestrator holds the other end of, until the orchestrator's end
    is closed. Each request is one message: the request line, carrying one
    descriptor (the client's reply socket) on which the response goes back.

    There is no pathname to connect to (DESIGN §6 *No leerie service is
    reachable by a path from a process it does not serve*): a process that
    does not hold the orchestrator's descriptor cannot send the broker
    anything. A world-connectable
    `/run/leerie-cgroup.sock` let a held-out evaluation create cgroups that
    outlived its sandbox, and let any worker `destroy` another's (review
    round 21, isolation R3)."""
    while True:
        try:
            data, fds, _flags, _addr = socket.recv_fds(ctrl, 4096, 1)
        except InterruptedError:
            continue
        except OSError as e:
            _log(f"control socket error, stopping: {e}")
            return
        if not data and not fds:
            # Every holder of the orchestrator's end has closed it.
            return
        if not fds:
            continue
        with socket.socket(fileno=fds[0]) as reply:
            for extra in fds[1:]:
                os.close(extra)
            try:
                # A reply is a few bytes into an empty socket; the timeout
                # only bounds a client that is already gone.
                reply.settimeout(5.0)
                resp = _handle(data.decode(errors="replace"))
                reply.sendall((resp + "\n").encode())
            except OSError as e:
                _log(f"reply error: {e}")


def _start() -> None:
    """What the broker does before it answers anything: detect the
    hierarchy and sweep what earlier runs left."""
    global _HIER
    _HIER = _detect()
    # Emit V2_ROOT so a rootless bug report can distinguish "v2 at the
    # systemd-delegated user slice" from "v2 at the top-level cgroupfs" —
    # the whole rootless path is best-effort, so this is the only positive
    # signal of which root the broker actually operated under.
    _log(f"hierarchy={_HIER} v2_root={V2_ROOT}")

    # Before the first request is read, so no client of this broker can be
    # mid-create while the walk runs. Best-effort: a sweep failure must
    # never stop the broker from starting, since nothing else can enforce
    # containment.
    try:
        _reclaimed = _sweep_orphaned_worker_cgroups()
        if _reclaimed:
            _log(f"swept {_reclaimed} orphaned leerie-w-* cgroup dir(s)")
    except Exception as e:  # noqa: BLE001 - startup must not be fatal
        _log(f"orphan sweep failed (non-fatal): {e}")


# The variable that names the orchestrator's descriptor to the process it
# is handed to. The orchestrator reads it once and removes it
# (`_adopt_cgroup_broker`), so nothing it starts is told the number.
FD_ENV = "LEERIE_CGROUP_BROKER_FD"


def spawn(log_path: str | None = None) -> int:
    """Start a broker in a child process (its own session, so it outlives
    the caller's terminal) and return the caller's end of a fresh
    `SOCK_SEQPACKET` pair, inheritable, for the orchestrator to be handed.
    The child keeps the other end and nothing else: no pathname exists.
    Called at the slice-owning identity, before the privilege drop:
    `container-entry.sh` (through `--spawn`) on the local runtimes, the
    launch wrapper (`scripts/remote/seed-common.sh`) on Fly and EC2."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    pid = os.fork()
    if pid == 0:
        try:
            ours.close()
            # Never PID 1's (or the wrapper's) stdio: a broker holding the
            # container's output pipe delays its EOF past PID 1's exit. Redirect
            # before anything else — before `setsid()` and before the parent
            # execs CMD — so there is no window in which this child is visible
            # (in `/proc/<pid1>/task/*/children`) while still holding the
            # inherited pipe on fd 1/2 (CI flake: the probe read `pipe:[...]`).
            null = os.open(os.devnull, os.O_RDONLY)
            os.dup2(null, 0)
            os.close(null)
            if log_path:
                out = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                              0o600)
            else:
                out = os.open(os.devnull, os.O_WRONLY)
            os.dup2(out, 1)
            os.dup2(out, 2)
            os.close(out)
            os.setsid()
            _start()
            serve(theirs)
        except BaseException as e:  # noqa: BLE001 - a child never returns
            with contextlib.suppress(Exception):
                _log(f"broker stopped: {e!r}")
        finally:
            os._exit(0)
    theirs.close()
    fd = ours.detach()
    os.set_inheritable(fd, True)
    return fd


def main(argv: list[str]) -> int:
    """`cgroup-broker.py --spawn [--log PATH] -- CMD [ARGS...]`: start the
    broker (`spawn`), then exec CMD with the orchestrator's descriptor
    inherited and named in `LEERIE_CGROUP_BROKER_FD`. `container-entry.sh`
    execs this as PID 1, with CMD the privilege drop and the orchestrator,
    so PID 1 is still the orchestrator's chain and the broker is its child,
    as the background launch it replaces was."""
    log_path = None
    args = list(argv)
    if not args or args[0] != "--spawn":
        print("usage: cgroup-broker.py --spawn [--log PATH] -- CMD [ARGS...]",
              file=sys.stderr)
        return 2
    args.pop(0)
    if args[:1] == ["--log"] and len(args) >= 2:
        log_path = args[1]
        del args[:2]
    if args[:1] != ["--"] or len(args) < 2:
        print("usage: cgroup-broker.py --spawn [--log PATH] -- CMD [ARGS...]",
              file=sys.stderr)
        return 2
    cmd = args[1:]
    # Best-effort, as the background launch it replaces was: without a
    # broker the orchestrator's probe fails and its fail-closed gate decides.
    try:
        os.environ[FD_ENV] = str(spawn(log_path))
    except OSError as e:
        print(f"cgroup-broker: cannot start: {e}", file=sys.stderr)
    # The broker's own root, not the orchestrator's business.
    os.environ.pop("LEERIE_CGROUP_V2_ROOT", None)
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        print(f"cgroup-broker: cannot exec {cmd[0]}: {e}", file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
