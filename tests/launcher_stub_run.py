"""Run the real `leerie` launcher, end to end, against a stub `nerdctl`.

Single owner for the tests that need the launcher's own control flow around
the container (its traps, its background helpers, the argv it hands the
container): `test_launcher_stage_keepalive.py`,
`test_launcher_signal_stops_run.py`, `test_launcher_double_dash.py` and
`test_launcher_repo_top_level.py`.

The stubs are built from shell builtins and absolute paths only (they never
call a program by name, so they can never resolve to themselves), and they
are three: `nerdctl`, `buildctl` and `cat`. `run` records its argv, writes
the cidfile, and "runs the container": a `sleep` whose PID it records, so `kill` can end it the way
`nerdctl kill` ends a container. It also keeps leerie's namespace's
container store (`containers(w)`, `seed_container`), which `ps -a`, `inspect`
and `rm` read: `run` puts its container there, and its `--rm` is the
client's, as nerdctl's is, so it happens only if the client is still alive
once the container exits (`STUB_RM_LAG` delays it, `STUB_CLIENT_RM=0`
withholds it). `rm` without `-f` refuses a running container, as nerdctl's
does; removing a container takes one line naming its image out of the
world's `inuse` file.

Every file the stub writes for a process that waits for it (`PUBLISHED` in
the world, and the run-id file it writes for the orchestrator) is published
whole through the stub's `pub`: written beside its name and renamed in. A
file filled at its own name one write at a time is found by a poll part
written: #1571's `run.argv`, one write per argument, was read with its first
lines only (docs/TESTING.md *A file waited for is published whole*).
`tests/test_launcher_stub_publishes_whole.py` watches each appear. The
cidfile is written in place, as the runtime's own is: the launcher reads it
only once the client has written it, and never waits for it to appear.

The world answers every step of a launch, the image step too, so a test's
verdict is about its subject and never about the host's BuildKit
(docs/TESTING.md *A test's world is its own, not the host's*; #1254).
`images.<namespace>` holds that namespace's images, one `name|size` line
each; `make_world(images=, inuse=)` sets leerie's, by default this
checkout's base (`BASE`) alone. `images` and `image inspect`/`rm` read it. A build writes its
result where BuildKit's worker does (the namespace the world's `buildctl`,
conftest's BUILDCTL_STUB, names), and `pull` and `tag` move it on, so a world
with no base builds one, moves it into leerie's namespace and runs on it.
`STUB_BUILDCTL_RC=1` is a host with no BuildKit daemon. An image command or a
build output the store does not model fails and names itself. The launch sees
neither the host's runtime directory nor its `BUILDKIT_HOST` (`launch_env`):
a rootless containerd there would run the move's stand-in registry inside the
host's own. `tests/test_launcher_stub_run_images.py` proves each state.

The world decides its own AppArmor state, not the host: the launcher's
probes (`runtime_has_apparmor`, `runtime_apparmor_current` in
scripts/runtime-install.sh) read the kernel's LSM list, its loaded profiles'
names and the installed profile with `cat`, which the world's `cat` answers
from the world (`make_world(apparmor=...)`): "current" (the default: the
kernel runs AppArmor and this checkout's profile is loaded), "none" (no
AppArmor) or "stale" (a different profile installed). Any other `cat` is the
real one. Read from the host, these runs passed only where the loaded profile
was this checkout's: red on a host with an older one, and on any runner whose
kernel lists `apparmor`. The paths are read from runtime-install.sh, and
`tests/test_launcher_stub_run_apparmor.py` proves each state reaches the
launcher.

Every process a launch starts carries the world's own test marker,
`w["mark"]` (`conftest.child_marker`: beneath the running test's), so
`processes_marked(w["mark"])` is what of this launch is still alive, and the
test's teardown and the session's watchdog end whatever a red test (an
orphaned `sleep`, a launcher still waiting) leaves behind, however the test
ends (#1451).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterable
from pathlib import Path

from tests.conftest import BUILDCTL_STUB, child_marker
from tests.process_marker import (TEST_PROCESS_ENV, kill_marked,
                                  processes_marked)
from tests.repo_image_block_extract import base_image_key

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"
VERSION = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json")
                     .read_text())["version"]
# The base image this checkout's launch runs on, as a leerie of this version
# builds it: named by what it is built from (DESIGN §6 *What leerie keeps is
# keyed on what it was made from*).
BASE = f"leerie/{base_image_key()}:{VERSION}"
SLEEP = shutil.which("sleep") or "/bin/sleep"
CAT = shutil.which("cat") or "/bin/cat"
MV = shutil.which("mv") or "/bin/mv"
PROFILE = REPO_ROOT / "scripts" / "apparmor" / "leerie-container"


def _probe_paths() -> dict[str, str]:
    """The kernel files and installed profile the launcher's AppArmor
    probes read, and the profile's name, from runtime-install.sh's own
    assignments."""
    src = (REPO_ROOT / "scripts" / "runtime-install.sh").read_text()
    names = ("_RUNTIME_LSM_FILE", "_RUNTIME_AA_PROFILES_DIR",
             "LEERIE_APPARMOR_DEST", "LEERIE_APPARMOR_PROFILE")
    return {n: re.search(rf"^{n}=(\S+)$", src, re.M).group(1) for n in names}


_CAT_STUB = r"""#!/bin/bash
w="__WORLD__/kernel"
case "$1" in
  "__LSM__") exec "__CAT__" "$w/lsm" ;;
  "__NAMES__"/*) exec "__CAT__" "$w/names" ;;
  "__DEST__") exec "__CAT__" "$w/installed" ;;
esac
exec "__CAT__" "$@"
"""

APPARMOR_STATES = ("current", "none", "stale")

# What the stub's `run` publishes in the world, in the order it does: the
# run's record (run.argv last, so its presence means the record is all there),
# then the container's state and pid.
PUBLISHED = ("run.ns", "run.log-name", "run.argv", "container.state",
             "container.pid")

_STUB = r"""#!/bin/bash
w="__WORLD__"
printf '%s\n' "$*" >> "$w/nerdctl.calls"
ns=""
if [ "$1" = "--namespace" ]; then ns=$2; shift 2; fi
if [ "$1" = "--hosts-dir" ]; then shift 2; fi
# The image store: `images.<namespace>`, one `name|size` line per image.
# Every image has one digest: no test tells two images' contents apart.
DIGEST="sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
i_load() {
  local l
  IMGS=()
  [ -f "$w/images.$ns" ] || return 0
  while IFS= read -r l; do [ -z "$l" ] || IMGS+=("$l"); done < "$w/images.$ns"
}
i_has() {
  local l
  i_load
  for l in ${IMGS[@]+"${IMGS[@]}"}; do
    [ "${l%%|*}" != "$1" ] || { IMG_SIZE=${l#*|}; return 0; }
  done
  return 1
}
i_del() {
  local l keep=()
  i_load
  for l in ${IMGS[@]+"${IMGS[@]}"}; do
    [ "${l%%|*}" = "$1" ] || keep+=("$l")
  done
  printf '%s\n' ${keep[@]+"${keep[@]}"} > "$w/images.$ns"
}
i_put() { i_del "$1"; printf '%s\n' "$1|$2" >> "$w/images.$ns"; }
# The container store, leerie's namespace's: one `name|id|status|pid
# label|image` line per container, rewritten with builtins only.
cstore="$w/containers"
c_get() {
  local n i s l m
  [ -f "$cstore" ] || return 1
  while IFS='|' read -r n i s l m; do
    if [ -n "$n" ] && { [ "$n" = "$1" ] || [ "$i" = "$1" ]; }; then
      C_NAME=$n C_ID=$i C_ST=$s C_LB=$l C_IM=$m
      return 0
    fi
  done < "$cstore"
  return 1
}
c_put() {
  local keep=() l
  if [ -f "$cstore" ]; then
    while IFS= read -r l; do
      [ -z "$l" ] || [ "${l%%|*}" = "$1" ] || keep+=("$l")
    done < "$cstore"
  fi
  keep+=("$1|$2|$3|$4|$5")
  printf '%s\n' "${keep[@]}" > "$cstore"
}
c_del() {
  local keep=() l gone=""
  while IFS= read -r l; do
    [ -z "$l" ] || [ "${l%%|*}" = "$1" ] || keep+=("$l")
  done < "$cstore"
  printf '%s\n' ${keep[@]+"${keep[@]}"} > "$cstore"
  # The image it was created from is one container less in use.
  if [ -n "$C_IM" ] && [ -f "$w/inuse" ]; then
    keep=()
    while IFS= read -r l; do
      if [ -z "$gone" ] && [ "$l" = "$C_IM" ]; then gone=1; else keep+=("$l"); fi
    done < "$w/inuse"
    printf '%s\n' ${keep[@]+"${keep[@]}"} > "$w/inuse"
  fi
}
# A file a test (or the launcher) waits for is published whole: `pub FILE
# FORMAT ARGS...` writes it beside its name and renames it in, so a reader
# that finds it reads all of it, never a file still being filled one write
# at a time (docs/TESTING.md *A file waited for is published whole*; #1571).
pub() {
  local f=$1 fmt=$2
  shift 2
  printf "$fmt" "$@" > "$f.tmp"
  "__MV__" -f "$f.tmp" "$f"
}
case "$1" in
  namespace) exit 0 ;;
  images)
    fmt="" prev=""
    for a in "$@"; do [ "$prev" = --format ] && fmt=$a; prev=$a; done
    i_load
    for l in ${IMGS[@]+"${IMGS[@]}"}; do
      n=${l%%|*}
      o="${fmt//\{\{.Repository\}\}/${n%:*}}"
      o="${o//\{\{.Tag\}\}/${n##*:}}"
      printf '%s\n' "${o//\{\{.Size\}\}/${l#*|}}"
    done
    exit 0 ;;
  image)
    name="${!#}"
    case "$2" in
      rm)
        if [ -n "${STUB_RM_FAIL:-}" ]; then
          printf 'nerdctl: %s\n' "$STUB_RM_FAIL" >&2; exit 1
        fi
        while IFS= read -r l; do
          if [ "$ns" = leerie ] && [ "$l" = "$name" ]; then
            printf 'Error: conflict: unable to remove %s: in use by a container\n' "$name" >&2
            exit 1
          fi
        done < "$w/inuse"
        i_has "$name" || { printf 'Error: %s: not found\n' "$name" >&2; exit 1; }
        i_del "$name"
        exit 0 ;;
      inspect)
        i_has "$name" || { printf 'Error: %s: not found\n' "$name" >&2; exit 1; }
        case "$*" in
          *Image.Target*) printf 'application/vnd.oci.image.manifest.v1+json %s 1234\n' "$DIGEST" ;;
          *.Id*) printf '%s\n' "$DIGEST" ;;
        esac
        exit 0 ;;
    esac
    printf 'stub nerdctl: image %s is not modelled\n' "$2" >&2; exit 1 ;;
  build)
    # BuildKit's image exporter (`-o type=image`): the result is an image of
    # the namespace its worker writes, whatever namespace nerdctl was given.
    tag="" out="" prev=""
    for a in "$@"; do
      [ "$prev" = -t ] && tag=$a
      [ "$prev" = -o ] && out=$a
      prev=$a
    done
    case "$out" in
      type=image*) ;;
      *) printf 'stub nerdctl: build -o %s is not modelled\n' "$out" >&2; exit 1 ;;
    esac
    ns="${STUB_WORKER_NS:-default}"
    i_put "$tag" 2.4GB
    exit 0 ;;
  pull)
    i_put "${!#}" 2.4GB
    exit 0 ;;
  tag)
    i_has "$2" || { printf 'Error: %s: not found\n' "$2" >&2; exit 1; }
    i_put "$3" "$IMG_SIZE"
    exit 0 ;;
  run)
    pub "$w/run.ns" '%s\n' "$ns"
    # A bare `-e NAME` takes its value from the client's environment.
    pub "$w/run.log-name" '%s' "${LEERIE_LOG_NAME-}"
    # Last of the run's record: a run.argv found means all of it is there.
    pub "$w/run.argv" '%s\n' "$@"
    cid="" prev="" name="" label="" image="" crm="" img_next=""
    for a in "$@"; do
      [ -z "$img_next" ] || { image=$a; img_next=""; }
      [ "$prev" = "--cidfile" ] && cid=$a
      [ "$prev" = "--name" ] && name=$a
      [ "$prev" = "-w" ] && img_next=1
      if [ "$prev" = "--label" ]; then
        case "$a" in leerie.launcher_pid=*) label=${a#*=} ;; esac
      fi
      [ "$a" = "--rm" ] && crm=1
      prev=$a
    done
    if [ -n "${STUB_CREATED_SECONDS:-}" ]; then
      # nerdctl writes the cidfile at create, before the task starts; a
      # created container cannot be killed.
      [ -z "$cid" ] || printf '__CID__\n' > "$cid"
      c_put "$name" __CID__ created "$label" "$image"
      pub "$w/container.state" 'created\n'
      "__SLEEP__" "$STUB_CREATED_SECONDS"
    fi
    c_put "$name" __CID__ running "$label" "$image"
    pub "$w/container.state" 'running\n'
    # The run the orchestrator names in its run-id file (STUB_RUN_ID), at
    # the host path the state root's bind mount gives it.
    if [ -n "${STUB_RUN_ID:-}" ]; then
      sroot="" ridf=""
      for a in "$@"; do
        case "$a" in
          *:/leerie-state) sroot=${a%:/leerie-state} ;;
          LEERIE_RUN_ID_FILE=/leerie-state/*) ridf=${a#LEERIE_RUN_ID_FILE=/leerie-state/} ;;
        esac
      done
      # Published, as the orchestrator's own (`_record_run_id_for_launcher`).
      pub "$sroot/$ridf" '%s\n' "$STUB_RUN_ID"
    fi
    # What the container prints, for a test of the launcher's relay.
    [ -z "${STUB_RUN_PRINT:-}" ] || printf '%s\n' "$STUB_RUN_PRINT"
    if [ -n "${STUB_SHIM:-}" ]; then
      # The runtime's shim, the parent of the container's init, and what
      # the client waits on (`_SHIM`).
      [ -z "$cid" ] || printf '__CID__\n' > "$cid"
      "$w/shim/containerd-shim-runc-v2" -I -S "$w/shim/shim.py" \
        -namespace "$ns" -id __CID__ -address /stub &
      wait "$!"
      rc=$?
    else
      "__SLEEP__" "${STUB_RUN_SECONDS:-0}" &
      pub "$w/container.pid" '%s\n' "$!"
      [ -z "$cid" ] || printf '__CID__\n' > "$cid"
      wait "$!"
      rc=$?
    fi
    # The orchestrator's exit status, for a run that ends (STUB_RUN_RC).
    [ -z "${STUB_RUN_RC:-}" ] || rc=$STUB_RUN_RC
    # `--rm` is the client's: done only by a client alive after the
    # container exits (STUB_RM_LAG: how long it takes to get there), and
    # never with STUB_CLIENT_RM=0. A client killed first leaves it.
    # A TERM there ends the client (and its lag) without the `--rm`. The
    # trap is set before the lag starts and names it as `$!`: a TERM between
    # the fork and an assignment would otherwise leave the lag running.
    if [ -n "${STUB_RM_LAG:-}" ]; then
      trap 'kill -KILL "$!" 2>/dev/null; exit 143' TERM
      "__SLEEP__" "$STUB_RM_LAG" &
      wait "$!"
      trap - TERM
    fi
    if c_get "$name"; then
      if [ -n "$crm" ] && [ "${STUB_CLIENT_RM:-1}" = 1 ]; then
        c_del "$name"
      else
        c_put "$name" __CID__ exited "$label" "$image"
      fi
    fi
    exit $rc ;;
  kill)
    if [ -f "$w/container.state" ] && [ "$(< "$w/container.state")" = created ]; then
      printf 'container not running\n' >&2; exit 1
    fi
    [ ! -f "$w/container.pid" ] || kill -KILL "$(< "$w/container.pid")" 2>/dev/null
    if c_get "${!#}"; then c_put "$C_NAME" "$C_ID" exited "$C_LB" "$C_IM"; fi
    # A runtime that ends the container and never answers (STUB_KILL_HANG=1).
    [ "${STUB_KILL_HANG:-}" != 1 ] || exec "__SLEEP__" 3600
    exit 0 ;;
  ps)
    [ "$ns" = leerie ] && [ -f "$cstore" ] || exit 0
    while IFS='|' read -r n i s l m; do
      [ -n "$n" ] || continue
      case "$s" in
        created) s=Created ;;
        running) s=Up ;;
        exited) s="Exited (0) 2 minutes ago" ;;
        paused) s=Paused ;;
      esac
      printf '%s|%s\n' "$n" "$s"
    done < "$cstore"
    exit 0 ;;
  inspect)
    fmt="" prev=""
    for a in "$@"; do [ "$prev" = -f ] && fmt=$a; prev=$a; done
    { [ "$ns" = leerie ] && c_get "${!#}"; } || exit 0
    case "$fmt" in
      *leerie.launcher_pid*) printf '%s\n' "$C_LB" ;;
      *State.Status*) printf '%s\n' "$C_ST" ;;
    esac
    exit 0 ;;
  rm)
    [ "$ns" = leerie ] || exit 0
    # A runtime that does not answer (STUB_RM_HANG=1).
    [ "${STUB_RM_HANG:-}" != 1 ] || exec "__SLEEP__" 3600
    c_get "${!#}" || { printf 'Error: no such container: %s\n' "${!#}" >&2; exit 1; }
    if [ "$C_ST" = running ] || [ "$C_ST" = paused ]; then
      if [ "$2" != -f ]; then
        printf 'Error: cannot remove a %s container\n' "$C_ST" >&2; exit 1
      fi
      if [ "$C_ID" = __CID__ ] && [ -f "$w/container.pid" ]; then
        kill -KILL "$(< "$w/container.pid")" 2>/dev/null
      fi
    fi
    c_del "$C_NAME"
    exit 0 ;;
  info|version) printf 'Version: 2.0.0\n'; exit 0 ;;
  *) exit 0 ;;
esac
"""


# The runtime's shim, for `STUB_SHIM=1`: python by its absolute path, run
# through a link named as containerd's runc shim is, so its comm reads
# `containerd-shim` and its argv carries `-id <the world's container ID>`, as
# the real one's do.
# It forks the container's init, which sleeps STUB_RUN_SECONDS, records the
# run's end (STUB_END_CODE into STUB_END_FILE, a line written whole, as the
# orchestrator's `orchestrator.exit_code`), lives STUB_LINGER more (the
# container's processes still running after the run recorded its end) and
# exits STUB_INIT_RC. A shim that answers exits with the init's code once it
# has reaped it. One that does not (STUB_SHIM_HANG=1) never exits, so the
# client waiting on it never returns, as a client waiting on a shim that
# stopped answering does; it reaps the init first unless
# STUB_SHIM_REAP=0, which leaves the init a zombie.
_SHIM = r"""import os, sys, time
e = os.environ
init = os.fork()
if init == 0:
    time.sleep(float(e.get("STUB_RUN_SECONDS", "0")))
    if e.get("STUB_END_CODE") and e.get("STUB_END_FILE"):
        tmp = e["STUB_END_FILE"] + ".tmp"
        with open(tmp, "w") as f:
            f.write(e["STUB_END_CODE"] + "\n")
        os.replace(tmp, e["STUB_END_FILE"])
    time.sleep(float(e.get("STUB_LINGER", "0")))
    os._exit(int(e.get("STUB_INIT_RC", "0")))
with open("__WORLD__/container.pid.tmp", "w") as f:
    f.write(f"{init}\n")
os.replace("__WORLD__/container.pid.tmp", "__WORLD__/container.pid")
if e.get("STUB_SHIM_HANG") == "1":
    if e.get("STUB_SHIM_REAP", "1") == "1":
        os.waitpid(init, 0)
    while True:
        time.sleep(3600)
_, status = os.waitpid(init, 0)
sys.exit(os.waitstatus_to_exitcode(status))
"""


def _shim(world: Path) -> None:
    shim = world / "shim"
    shim.mkdir()
    (shim / "shim.py").write_text(_SHIM.replace("__WORLD__", str(world)))
    (shim / "containerd-shim-runc-v2").symlink_to(sys.executable)


def _kernel(world: Path, bindir: Path, apparmor: str) -> None:
    """The world's answers to the launcher's AppArmor probes."""
    if apparmor not in APPARMOR_STATES:
        raise ValueError(f"apparmor={apparmor!r}: one of {APPARMOR_STATES}")
    paths = _probe_paths()
    kernel = world / "kernel"
    kernel.mkdir()
    lsm = "lockdown,capability,landlock,yama"
    if apparmor != "none":
        lsm += ",apparmor"
        (kernel / "names").write_text(
            f"unconfined\n{paths['LEERIE_APPARMOR_PROFILE']}\n")
        (kernel / "installed").write_text(
            PROFILE.read_text() if apparmor == "current"
            else "# an older leerie-container\n")
    (kernel / "lsm").write_text(lsm + "\n")
    stub = bindir / "cat"
    stub.write_text(_CAT_STUB.replace("__WORLD__", str(world))
                    .replace("__LSM__", paths["_RUNTIME_LSM_FILE"])
                    .replace("__NAMES__", paths["_RUNTIME_AA_PROFILES_DIR"])
                    .replace("__DEST__", paths["LEERIE_APPARMOR_DEST"])
                    .replace("__CAT__", CAT))
    stub.chmod(0o755)


def make_world(tmp_path: Path, *, apparmor: str = "current",
               images: Iterable[str] = (BASE,),
               inuse: Iterable[str] = ()) -> dict:
    """A git repository with a `sub/` directory, a HOME with the Claude
    config the launcher stages, a state root, a stub `nerdctl` whose leerie
    namespace holds `images` (those in `inuse` used by a container), a
    `buildctl` whose daemon answers, and the kernel's AppArmor answers
    (`apparmor`: one of `APPARMOR_STATES`)."""
    world = tmp_path / "world"
    # The world's own container ID, as containerd's is the container's own: the
    # launcher finds the container's shim by it in the host's /proc, where
    # every other world's shim, a concurrent test's or a leaked one, also is
    # (#1420).
    cid = uuid.uuid4().hex + uuid.uuid4().hex
    repo, home, bindir = world / "repo", world / "home", world / "bin"
    for d in (repo / "sub", home / ".claude", bindir):
        d.mkdir(parents=True)
    (home / ".claude.json").write_text("{}\n")
    (home / ".gitconfig").write_text(
        "[user]\n\temail = ci@leerie.invalid\n\tname = Leerie CI\n")
    (repo / "README.md").write_text("r\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid"]
    subprocess.run([*git, "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "-C", str(repo), "add", "."], check=True)
    subprocess.run([*git, "-C", str(repo), "commit", "-qm", "init"],
                   check=True)
    stub = bindir / "nerdctl"
    stub.write_text(_STUB.replace("__WORLD__", str(world))
                    .replace("__SLEEP__", SLEEP)
                    .replace("__MV__", MV)
                    .replace("__CID__", cid))
    stub.chmod(0o755)
    (bindir / "buildctl").write_text(
        "#!/bin/bash\n" + BUILDCTL_STUB + 'buildctl "$@"\n')
    (bindir / "buildctl").chmod(0o755)
    (world / "images.leerie").write_text(
        "".join(f"{n}|{i + 1}.5GB\n" for i, n in enumerate(images)))
    (world / "inuse").write_text("".join(f"{n}\n" for n in inuse))
    _kernel(world, bindir, apparmor)
    _shim(world)
    return {"world": world, "repo": repo, "home": home, "bin": bindir,
            "state": world / "state", "mark": child_marker(), "cid": cid}


def launch_env(w: dict, **extra: str) -> dict:
    env = dict(os.environ)
    for k in [k for k in env if k.startswith("LEERIE_")]:
        del env[k]
    env.pop("BUILDKIT_HOST", None)
    env.update({
        "XDG_RUNTIME_DIR": str(w["world"] / "run"),
        "PATH": f"{w['bin']}{os.pathsep}{env['PATH']}",
        "HOME": str(w["home"]),
        "LEERIE_STATE_DIR": str(w["state"]),
        TEST_PROCESS_ENV: w["mark"],
    })
    env.update(extra)
    return env


def launch(w: dict, args: list[str], *, cwd: Path | None = None,
           **popen) -> subprocess.Popen:
    """Start the launcher in its own session (a signal to it reaches it
    alone, as `kill <pid>` does)."""
    env = launch_env(w, **popen.pop("env_extra", {}))
    return subprocess.Popen([str(LAUNCHER), *args], cwd=cwd or w["repo"],
                            env=env, start_new_session=True, **popen)


def run_to_end(w: dict, args: list[str], *, cwd: Path | None = None,
               env_extra: dict | None = None) -> tuple[int, str]:
    """Run the launcher to its exit, its output to a file (not a pipe, so a
    process that outlives it cannot hold the caller), and end whatever it
    left, so the world's next launch starts alone. Returns (exit code,
    output)."""
    log = w["world"] / f"launch-{uuid.uuid4().hex}.log"
    with open(log, "wb") as f:
        p = launch(w, args, cwd=cwd, env_extra=env_extra or {},
                   stdout=f, stderr=subprocess.STDOUT,
                   stdin=subprocess.DEVNULL)
        rc = p.wait(timeout=120)
    kill_marked(w["mark"])
    return rc, log.read_text(errors="replace")


def run_argv(w: dict) -> list[str]:
    """The argv the launcher gave `nerdctl run` (empty: it never ran)."""
    f = w["world"] / "run.argv"
    return f.read_text().splitlines() if f.exists() else []


def containers(w: dict) -> dict[str, str]:
    """The stub's container store, leerie's namespace's: name -> status
    (`created`, `running`, `exited`, `paused`)."""
    f = w["world"] / "containers"
    if not f.exists():
        return {}
    return {l.split("|")[0]: l.split("|")[2]
            for l in f.read_text().splitlines() if l}


def seed_container(w: dict, name: str, status: str, launcher_pid: str = "",
                   image: str = "", cid: str = "") -> None:
    """Put a container in the stub's store, as a launch or the operator
    left it."""
    with open(w["world"] / "containers", "a") as f:
        f.write(f"{name}|{cid or name + '-id'}|{status}|{launcher_pid}|"
                f"{image}\n")


def describe_marked(mark: str) -> str:
    """Every live process carrying the mark, one line each: PID, parent,
    state, kernel wait channel and argv. For a test's failure message: which
    process a launcher still running is waiting on (its `sleep 2` poll, its
    `_stop_run` loop's `sleep 0.1`, the client) says where it is."""
    lines = []
    for pid in sorted(processes_marked(mark)):
        d = Path("/proc") / str(pid)
        try:
            stat = (d / "stat").read_text()
            fields = stat[stat.rindex(")") + 2:].split()
            wchan = (d / "wchan").read_text().strip() or "-"
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except (OSError, ValueError):
            continue
        cmd = " ".join(a.decode(errors="replace") for a in argv if a)
        lines.append(f"pid={pid} ppid={fields[1]} state={fields[0]} "
                     f"wchan={wchan} {cmd[:200]}")
    return "\n".join(lines) or "(no marked process left)"


def images(w: dict, ns: str = "leerie") -> list[str]:
    """The names in the stub's image store for `ns`."""
    f = w["world"] / f"images.{ns}"
    if not f.exists():
        return []
    return [l.split("|")[0] for l in f.read_text().splitlines() if l]
