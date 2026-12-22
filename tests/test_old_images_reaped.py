"""An image no launch can use any more is removed by leerie (DESIGN §6 *An
image no launch can use any more is removed by leerie*).

The operator's host, 2026-11-04: the disk filled (191 of 193 GB), a
repository image build died with `no space left on device` and a run was
stopped by leerie's own disk check. The `leerie` namespace held every
version's images (`leerie:0.44.0` … `0.44.8` at 2.4 GB each, repository
images at 4.76 and 5.9 GB each) and nothing ever removed one.

The real launcher runs in `tests/launcher_stub_run.py`'s world, whose stub
`nerdctl` keeps an image store and whose `image rm` refuses each name listed
in `inuse`, as containerd refuses an image a container uses. Each launch takes
a shared hold on the file of the version its base was built by, under
`<host dir>/image-holds/`, before its first image check and keeps it to its
end; a reaper removes a version's images only while it holds that version's
file exclusively. Here the test itself plays the other launch,
taking the hold a launch of another version, or a newer launch's reaper,
would take, so each side of the window is exercised deterministically."""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.conftest import FRONTEND_SH_SOURCE
from tests.launcher_stub_run import VERSION as CUR
from tests.launcher_stub_run import BASE, images, launch, make_world, run_argv
from tests.process_marker import kill_marked

REPO_ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="reads /proc")

_FAIL_STUB = "#!/bin/bash\nexit 1\n"

OWN_OLD = [  # images of leerie's own, of versions older than any release
    # `leerie:<v>`: a base from before bases were named by their inputs.
    "leerie:0.0.1", "leerie/0123456789ab:0.0.2",
    "leerie-repo/acme-web-0123456789ab:0.0.1",
    "leerie-repo/acme-web-0123456789ab:0.0.2",
]
OWN_KEPT = [
    BASE, f"leerie:{CUR}", f"leerie-repo/acme-web-0123456789ab:{CUR}",
    "leerie:999.0.0",               # a newer version than this launch's
    "leerie:dev",                   # not a version: never older
]
FOREIGN = [
    "postgres:0.0.1", "registry.fly.io/acme:0.0.1", "leerie-other:0.0.1",
    "acme/leerie:0.0.1", "leerie-repo:0.0.1", "<none>:<none>",
    # An operator's, under a name of leerie's: no input digest follows it.
    "leerie/app:0.0.1", "docker.io/leerie/0123456789abc:0.0.1",
]


def _world(tmp_path: Path, stored: list[str], inuse: list[str] = ()) -> dict:
    w = make_world(tmp_path, images=stored, inuse=inuse)
    # A `--runtime fly` launch reaches no real flyctl or ssh-agent.
    for name in ("flyctl", "fly", "ssh-agent", "ssh-add"):
        (w["bin"] / name).write_text(_FAIL_STUB)
        (w["bin"] / name).chmod(0o755)
    return w


def _calls(w: dict) -> list[str]:
    f = w["world"] / "nerdctl.calls"
    return f.read_text().splitlines() if f.exists() else []


def _rms(w: dict) -> list[str]:
    return [c for c in _calls(w) if " image rm " in f" {c} "]


def _holds(w: dict) -> Path:
    """Where every launch on the host holds its version: the host-wide
    directory, which no launch repoints (DESIGN §6 *A guard on a host-wide
    resource lives at that resource's scope, which no launch repoints*)."""
    return w["home"] / ".leerie" / ".host" / "image-holds"


def _run(w: dict, args: list[str], env: dict | None = None,
         before=None) -> tuple[int, str]:
    log = w["world"] / f"launch-{uuid.uuid4().hex}.log"
    with open(log, "wb") as f:
        p = launch(w, args, env_extra=env or {}, stdout=f,
                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if before:
            before(p, log)
        rc = p.wait(timeout=120)
    # The world's next launch starts alone: no lock holder of this one's left.
    kill_marked(w["mark"])
    return rc, log.read_text(errors="replace")


def _hold(path: Path, mode: int) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, mode)
    return fd


def _wait_for(pred, timeout: float = 120) -> None:
    """`timeout` is `_run`'s own bound on a launch: every caller's `pred`
    also ends when the launcher does, so a shorter one could only judge how
    fast a loaded host starts it."""
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)


def test_older_versions_unused_images_are_removed_and_nothing_else(tmp_path):
    """Every image of leerie's own of an older version is removed, through
    `nerdctl --namespace leerie image rm <name>`, never forced; this
    version's, a newer version's, a tag that is no version, and every name
    leerie does not make stay, and are never even asked to go. The listing
    comes before this launch's first image check, so the disk is freed
    before its build. Falsified: the `leerie_reap_old_images` call removed
    from the launcher (no image removed)."""
    w = _world(tmp_path, OWN_OLD + OWN_KEPT + FOREIGN)
    rc, out = _run(w, ["--no-push", "a task"])
    assert rc == 0, out
    assert run_argv(w), out
    assert sorted(images(w)) == sorted(OWN_KEPT + FOREIGN)
    assert sorted(_rms(w)) == sorted(
        f"--namespace leerie image rm {n}" for n in OWN_OLD)
    assert "removed images of older leerie versions: " in out, out
    for i, n in enumerate(OWN_OLD):
        assert f"{n} ({i + 1}.5GB)" in out, out
    calls = _calls(w)
    first_inspect = next(i for i, c in enumerate(calls)
                         if c == f"--namespace leerie image inspect {BASE}")
    listing = calls.index(
        "--namespace leerie images --format {{.Repository}}:{{.Tag}}|{{.Size}}")
    assert listing < first_inspect, calls


def test_an_image_a_container_uses_is_kept_and_the_launch_runs(tmp_path):
    """containerd's refusal of an image a container uses is "in use": the
    image stays, is named as kept, the other old images still go, and the
    launch runs. Falsified: the refusal made fatal (the launch exited 1
    before its container)."""
    used = "leerie-repo/acme-web-0123456789ab:0.0.1"
    w = _world(tmp_path, OWN_OLD + [BASE], inuse=[used])
    rc, out = _run(w, ["--no-push", "a task"])
    assert rc == 0, out
    assert run_argv(w), out
    assert sorted(images(w)) == sorted([used, BASE])
    assert f"kept images of older leerie versions a container still uses: {used}" in out, out


def test_a_failing_image_rm_is_tolerated(tmp_path):
    """Any refusal, not only a container's: every image stays and the
    launch still runs."""
    w = _world(tmp_path, OWN_OLD + [BASE])
    rc, out = _run(w, ["--no-push", "a task"],
                   env={"STUB_RM_FAIL": "something else"})
    assert rc == 0, out
    assert run_argv(w), out
    assert sorted(images(w)) == sorted(OWN_OLD + [BASE])
    assert "removed images" not in out, out


def test_a_version_another_launch_holds_is_left_alone(tmp_path):
    """A launch of 0.0.1 holds its version's file shared (here, the test);
    this launch removes 0.0.2's images and none of 0.0.1's, not even asking.
    Falsified: the reaper's `try` lock's refusal ignored (0.0.1's images
    removed)."""
    w = _world(tmp_path, OWN_OLD + [BASE])
    fd = _hold(_holds(w) / "0.0.1.lock", fcntl.LOCK_SH)
    try:
        rc, out = _run(w, ["--no-push", "a task"])
    finally:
        os.close(fd)
    assert rc == 0, out
    held = [n for n in OWN_OLD if n.endswith(":0.0.1")]
    assert sorted(images(w)) == sorted(held + [BASE])
    assert not [c for c in _rms(w) if c.endswith(":0.0.1")], _rms(w)
    assert "kept leerie 0.0.1's images: a launch of leerie 0.0.1 is using them" in out, out


def test_a_launch_told_another_host_dir_removes_no_held_version(tmp_path):
    """The operator's host, 2026-11-17: launches of 0.70.2 held their
    version where the host's launches hold, and a 0.72.0 launch given
    another host-wide directory looked for holds only there, found none and
    removed `leerie:0.70.2`, which no container named. Here a launch of
    0.0.1 holds its version (the test) and this launch is given
    `LEERIE_HOST_DIR`: it stops before any image step, every image stays,
    and nothing is made under the directory it was given. Falsified: the
    launcher reading `LEERIE_HOST_DIR` again (it reaped from the given
    directory's empty `image-holds/` and removed 0.0.1's images)."""
    w = _world(tmp_path, OWN_OLD + [BASE])
    bench = w["world"] / "bench-host"
    fd = _hold(_holds(w) / "0.0.1.lock", fcntl.LOCK_SH)
    try:
        rc, out = _run(w, ["--no-push", "a task"],
                       env={"LEERIE_HOST_DIR": str(bench)})
    finally:
        os.close(fd)
    assert rc == 1, out
    assert "LEERIE_HOST_DIR is not a setting" in out, out
    assert sorted(images(w)) == sorted(OWN_OLD + [BASE])
    assert not _rms(w), _calls(w)
    assert not [c for c in _calls(w) if " image" in f" {c}"], _calls(w)
    assert not bench.exists()
    assert not run_argv(w)


def test_a_launch_waits_for_a_removal_of_its_versions_images(tmp_path):
    """The window, from the launch's side: a newer launch's reaper holds this
    version's file exclusively (the test) and removes this version's base
    while it does. This launch checks no image until the reaper lets go,
    then reads what there is again, finds the base gone and builds it, and runs on it: it never checked
    an image that was then removed under it. Falsified: the launch's shared
    hold removed (its image check ran while the reaper held the file, found
    the base, and its container would run on a removed image)."""
    w = _world(tmp_path, [BASE])
    fd = _hold(_holds(w) / f"{CUR}.lock", fcntl.LOCK_EX)
    marker = "--test-- the reaper lets go"

    def reaper(p, log):
        try:
            _wait_for(lambda: f"waiting for another launch's removal of leerie {CUR}'s images"
                      in log.read_text(errors="replace") or p.poll() is not None)
            assert p.poll() is None, log.read_text(errors="replace")
            assert not [c for c in _calls(w) if " image " in f" {c}"], _calls(w)
            (w["world"] / "images.leerie").write_text("")
            with open(w["world"] / "nerdctl.calls", "a") as f:
                f.write(marker + "\n")
        finally:
            os.close(fd)

    rc, out = _run(w, ["--no-push", "a task"], before=reaper)
    assert rc == 0, out
    calls = _calls(w)
    assert marker in calls, calls
    before = calls[:calls.index(marker)]
    assert not [c for c in before if " image " in f" {c}"], calls
    after = calls[calls.index(marker):]
    assert sum(c.startswith("--namespace leerie build ") for c in after) == 1, calls
    assert images(w) == [BASE], calls
    assert BASE in run_argv(w)


def test_a_release_with_the_same_inputs_runs_on_the_image_it_finds(tmp_path):
    """#1258: the host has this launch's base, built by an older leerie. The
    launch builds nothing, runs on that image, holds the version that built
    it until it ends (not its own), and removes only what is older than that
    version: the image it runs on and that version's repository images stay.
    Falsified: the base named by the launch's version (it builds); the hold
    taken on the launch's version (0.0.5 is free to remove while it runs)."""
    key = BASE.split("/")[1].split(":")[0]
    base, repo = f"leerie/{key}:0.0.5", "leerie-repo/0123456789ab:0.0.5"
    w = _world(tmp_path, OWN_OLD + [base, repo])
    seen = {}

    def probe(p, log):
        _wait_for(lambda: bool(run_argv(w)) or p.poll() is not None)
        assert p.poll() is None, log.read_text(errors="replace")
        for v in ("0.0.5", CUR):
            path = _holds(w) / f"{v}.lock"
            if not path.exists():
                seen[v] = False
                continue
            fd = os.open(path, os.O_RDWR)
            try:
                seen[v] = not _try_ex(fd)
            finally:
                os.close(fd)

    rc, out = _run(w, ["--no-push", "a task"],
                   env={"STUB_RUN_SECONDS": "3"}, before=probe)
    assert rc == 0, out
    assert base in run_argv(w)
    assert not [c for c in _calls(w) if " build " in f" {c} "], _calls(w)
    assert sorted(images(w)) == sorted([base, repo])
    assert seen == {"0.0.5": True, CUR: False}


def test_a_launch_holds_its_version_until_it_ends(tmp_path):
    """The window, from the reaper's side: while a launch's container runs,
    its version's file cannot be taken exclusively; it can the moment the
    launcher has exited (its EXIT trap lets the hold go, so no holder
    outlives the launch). Falsified: the shared hold removed (taken at
    once); the EXIT traps' release removed (still held after the exit)."""
    w = _world(tmp_path, [BASE])
    path = _holds(w) / f"{CUR}.lock"
    seen = {}

    def probe(p, log):
        _wait_for(lambda: bool(run_argv(w)) or p.poll() is not None)
        assert p.poll() is None, log.read_text(errors="replace")
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen["held"] = True
        finally:
            os.close(fd)

    rc, out = _run(w, ["--no-push", "a task"],
                   env={"STUB_RUN_SECONDS": "3"}, before=probe)
    assert rc == 0, out
    assert seen == {"held": True}
    fd = os.open(path, os.O_RDWR)
    try:
        assert _try_ex(fd)
    finally:
        os.close(fd)


def _try_ex(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    fcntl.flock(fd, fcntl.LOCK_UN)
    return True


def test_a_fly_launch_reaps_nothing_and_holds_nothing(tmp_path):
    """`--runtime fly`: the launch reaches the base image check (so it is
    past where a local launch reaps) and removes and holds nothing.
    Falsified: the block's `RUNTIME=local` guard removed (the old images
    were removed)."""
    w = _world(tmp_path, OWN_OLD + [BASE])
    _run(w, ["--runtime", "fly", "--no-push", "a task"],
         env={"LEERIE_FLY_APP": "acme"})
    calls = _calls(w)
    assert f"--namespace leerie image inspect {BASE}" in calls, calls
    assert not [c for c in calls if "{{.Size}}" in c], calls  # the reaper's
    assert not _rms(w), calls
    assert sorted(images(w)) == sorted(OWN_OLD + [BASE])
    assert not _holds(w).exists()


@pytest.mark.parametrize("a,b,older", [
    ("0.44.0", "0.44.8", True), ("0.44.8", "0.44.8", False),
    ("0.44.10", "0.44.9", False), ("0.9", "0.10", True),
    ("0.44", "0.44.0", False), ("0.44", "0.44.1", True),
    ("1.0.0", "0.99.99", False), ("010", "9", False),
    ("1.0.0-rc1", "2", False), ("<none>", "1", False), ("dev", "1", False),
    ("0.1", "dev", False), ("", "1", False), ("1..2", "3", False),
    ("1234567890", "1", False),
])
def test_version_order(a, b, older):
    r = subprocess.run(
        ["bash", "-c", FRONTEND_SH_SOURCE + '_leerie_version_older "$1" "$2"',
         "x", a, b], capture_output=True, text=True, timeout=HANG_SEC)
    assert (r.returncode == 0) is older, (a, b, r.stderr)


# --- the base's copies where BuildKit reads (DESIGN §6 *The base's copies
# where BuildKit reads*) ------------------------------------------------------
# The launcher's own repository block, run as test_image_steps_run_once runs
# it, against its file-backed store for every step, but with `images` and
# `image rm` answered per namespace from `images.<ns>` / `inuse.<ns>`: the
# worker's namespace (`default`, BUILDCTL_STUB's) and leerie's.

from tests.committed_tree import commit_tree  # noqa: E402
from tests.conftest import BUILDCTL_STUB, LOG_SH_SOURCE  # noqa: E402
from tests.model_time import HANG_SEC
from tests.repo_image_block_extract import extract_block  # noqa: E402
from tests.test_image_steps_run_once import (  # noqa: E402
    _STORE_NERDCTL, REPO_BLOCK)

W_CUR = "9.9.9"
_PER_NS = r'''
nerdctl() {
  printf '%s\n' "$*" >> "$STUB_DIR/calls"
  local ns="" a prev="" fmt="" n s o l name found="" keep=()
  [ "${1:-}" != --namespace ] || ns="$2"
  case "${3:-}:${4:-}" in
    images:*)
      for a in "$@"; do [ "$prev" = --format ] && fmt=$a; prev=$a; done
      [ -f "$STUB_DIR/images.$ns" ] || return 0
      while IFS='|' read -r n s; do
        [ -n "$n" ] || continue
        o="${fmt//\{\{.Repository\}\}/${n%:*}}"
        o="${o//\{\{.Tag\}\}/${n##*:}}"
        printf '%s\n' "${o//\{\{.Size\}\}/$s}"
      done < "$STUB_DIR/images.$ns"
      return 0 ;;
    image:rm)
      name="${!#}"
      # containerd's synchronous garbage collection, as slow as the test
      # makes it: the one name in $STUB_SLOW_RM waits for rm-release.
      if [ "$name" = "${STUB_SLOW_RM:-}" ]; then
        : > "$STUB_DIR/rm-started"
        while [ ! -e "$STUB_DIR/rm-release" ]; do /usr/bin/sleep 0.1; done
      fi
      if [ -f "$STUB_DIR/inuse.$ns" ]; then
        while IFS= read -r l; do
          [ "$l" != "$name" ] || { echo "Error: $name: in use" >&2; return 1; }
        done < "$STUB_DIR/inuse.$ns"
      fi
      [ -f "$STUB_DIR/images.$ns" ] || return 1
      while IFS= read -r l; do
        if [ "${l%%|*}" = "$name" ]; then found=1; else keep+=("$l"); fi
      done < "$STUB_DIR/images.$ns"
      [ -n "$found" ] || return 1
      printf '%s\n' ${keep[@]+"${keep[@]}"} > "$STUB_DIR/images.$ns"
      return 0 ;;
    image:inspect)
      # A bare presence probe of a name the namespace's file lists; any
      # other (a `-f` query, the base, the frontend) is the store's.
      if [ "$#" -eq 5 ] && [ -f "$STUB_DIR/images.$ns" ]; then
        while IFS='|' read -r n s; do
          [ "$n" != "$5" ] || return 0
        done < "$STUB_DIR/images.$ns"
      fi ;;
  esac
  _store_nerdctl "$@"
}
'''

WORKER_OLD = ["leerie:0.0.1", "docker.io/library/leerie:0.0.2",
              "leerie/0123456789ab:0.0.1",
              "docker.io/leerie-worker-root/0123456789ab:0.0.2"]
WORKER_KEPT = [f"leerie:{W_CUR}", "leerie:999.0.0", "leerie:dev",
               "docker/dockerfile:1", "postgres:0.0.1", "acme/leerie:0.0.1",
               "<none>:<none>", "leerie/app:0.0.1",
               "docker.io/leerie/app:0.0.1", "leerie-worker-root/app:0.0.1"]
LEERIE_NS = ["leerie:0.0.1", "leerie-repo/acme-web-0123456789ab:0.0.1"]


def _repo_block_world(tmp_path: Path, worker: list[str],
                      inuse: list[str] = ()) -> dict:
    for d in ("home", "tmp", "store", "host", "state"):
        (tmp_path / d).mkdir()
    (tmp_path / "store" / "base").touch()
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    commit_tree(repo)
    (tmp_path / "store" / "images.default").write_text(
        "".join(f"{n}|{i + 1}.4GB\n" for i, n in enumerate(worker)))
    (tmp_path / "store" / "images.leerie").write_text(
        "".join(f"{n}|1GB\n" for n in LEERIE_NS))
    (tmp_path / "store" / "inuse.default").write_text(
        "".join(f"{n}\n" for n in inuse))
    return {"tmp": tmp_path, "repo": repo, "store": tmp_path / "store"}


def _repo_block_argv(w: dict, runtime: str, tag: str = "",
                     slow_rm: str = "") -> tuple[list[str], dict]:
    store = _STORE_NERDCTL.replace("\nnerdctl() {", "\n_store_nerdctl() {", 1)
    assert store != _STORE_NERDCTL
    t = w["tmp"]
    body = (f'_leerie_image_lock="{t}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{t}/host/image-copy.lock"\n'
            f'_leerie_host_dir="{t}/host"\nRUNTIME={runtime}\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block((REPO_ROOT / "leerie").read_text(), *REPO_BLOCK)
            + '\necho "REF=$REPO_IMAGE_REF"\n')
    script = ("set -euo pipefail\n" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + BUILDCTL_STUB + 'remote_log() { echo "$*" >&2; }\n'
              + store + _PER_NS + body)
    for d in (f"tmp{tag}", f"state{tag}"):
        (t / d).mkdir(exist_ok=True)
    return (["bash", "-c", script],
            {"PATH": "/usr/bin:/bin", "HOME": str(t / "home"),
             "TMPDIR": str(t / f"tmp{tag}"), "STUB_DIR": str(w["store"]),
             "IMAGE_TAG": f"leerie:{W_CUR}", "LEERIE_VERSION": W_CUR,
             "LEERIE_STATE_HOST_DIR": str(t / f"state{tag}"),
             "STUB_REPO": str(w["repo"]), "STUB_SLOW_RM": slow_rm,
             # Not this host's rootless containerd: the move's stand-in
             # registry starts here, not through its setuptool.
             "XDG_RUNTIME_DIR": str(t / "run")})


def _run_repo_block(w: dict, runtime: str) -> subprocess.CompletedProcess:
    argv, env = _repo_block_argv(w, runtime)
    return subprocess.run(argv, capture_output=True, text=True, timeout=120,
                          env=env)


def _ns_store(w: dict, ns: str) -> list[str]:
    return [l.split("|")[0] for l in
            (w["store"] / f"images.{ns}").read_text().splitlines() if l]


def _ns_calls(w: dict) -> list[str]:
    f = w["store"] / "calls"
    return f.read_text().splitlines() if f.exists() else []


def _reaper_rms(calls: list[str]) -> list[str]:
    """The block's `image rm` calls but the build's own export's
    (`leerie-export/…`, which leerie_export_end removes once the build's
    result is in leerie's namespace) and the name its move pulled it under
    (`leerie-move@…`, which leerie_image_move removes once it is tagged):
    the reaper's."""
    return [c for c in calls
            if " image rm " in f" {c} " and "/leerie-export/" not in c
            and "/leerie-move@" not in c]


def test_older_base_copies_leave_the_worker_namespace_before_the_copy(
        tmp_path):
    """A launch that builds a repository image removes, from the namespace
    BuildKit's worker reads, each `leerie:<v>` of an older version, never
    forced, and before this version's base is copied there; the frontend,
    a newer version, a non-version tag, the operator's images and `<none>`
    are never asked to go, and leerie's own namespace is not touched here.
    Falsified: the call removed from the repository block (nothing
    removed); the reaper's name filter dropped in worker mode (the frontend
    and `postgres` removed)."""
    w = _repo_block_world(tmp_path, WORKER_OLD + WORKER_KEPT)
    r = _run_repo_block(w, "local")
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().endswith("REF=sha256:" + "a" * 64), r.stderr[-2000:]
    calls = _ns_calls(w)
    rms = _reaper_rms(calls)
    assert sorted(rms) == sorted(
        f"--namespace default image rm {n}" for n in WORKER_OLD), calls
    assert sorted(_ns_store(w, "default")) == sorted(WORKER_KEPT)
    assert sorted(_ns_store(w, "leerie")) == sorted(LEERIE_NS)
    assert "leerie:0.0.1 in default (1.4GB)" in r.stderr, r.stderr
    assert "docker.io/library/leerie:0.0.2 in default (2.4GB)" in r.stderr
    load = next(i for i, c in enumerate(calls)
                if c.startswith("--namespace default load -i "))
    assert max(calls.index(c) for c in rms) < load, calls


def test_a_held_versions_base_copy_stays(tmp_path):
    """A launch of 0.0.1 holds its version (here, the test): its base copy
    stays in the worker's namespace (it may be about to build `FROM` it);
    0.0.2's goes."""
    w = _repo_block_world(tmp_path, WORKER_OLD + WORKER_KEPT)
    fd = _hold(tmp_path / "host" / "image-holds" / "0.0.1.lock",
               fcntl.LOCK_SH)
    try:
        r = _run_repo_block(w, "local")
    finally:
        os.close(fd)
    assert r.returncode == 0, r.stderr[-3000:]
    held = [n for n in WORKER_OLD if n.endswith(":0.0.1")]
    assert sorted(_ns_store(w, "default")) == sorted(held + WORKER_KEPT)
    assert "kept leerie 0.0.1's images: a launch of leerie 0.0.1 is using them" in r.stderr


def test_a_base_copy_a_container_uses_is_kept(tmp_path):
    """containerd's refusal in the worker's namespace keeps the copy, names
    it, and the repository image is still built."""
    w = _repo_block_world(tmp_path, WORKER_OLD + WORKER_KEPT,
                          inuse=["leerie:0.0.1"])
    r = _run_repo_block(w, "local")
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().endswith("REF=sha256:" + "a" * 64)
    assert sorted(_ns_store(w, "default")) == sorted(
        ["leerie:0.0.1"] + WORKER_KEPT)
    assert ("kept images of older leerie versions a container still uses: "
            "leerie:0.0.1 in default") in r.stderr, r.stderr


def test_a_remote_launch_removes_no_base_copy(tmp_path):
    """`RUNTIME=fly`: the same block removes nothing from the worker's
    namespace. Falsified: the `RUNTIME=local` guard on the call removed."""
    w = _repo_block_world(tmp_path, WORKER_OLD + WORKER_KEPT)
    r = _run_repo_block(w, "fly")
    assert r.returncode == 0, r.stderr[-3000:]
    assert not _reaper_rms(_ns_calls(w))
    assert sorted(_ns_store(w, "default")) == sorted(WORKER_OLD + WORKER_KEPT)


def _lock_free(path: Path) -> bool:
    """Whether no process holds `path` (taken exclusively without waiting,
    then let go at once)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        return _try_ex(fd)
    finally:
        os.close(fd)


def test_a_slow_base_copy_removal_holds_no_lock_another_launch_waits_on(
        tmp_path):
    """#782: launch A's `nerdctl image rm` of an older base copy waits on
    containerd's garbage collection (here, until the test lets it go).
    While it waits, A holds neither `image.lock` nor the repository image's
    lock, and launch B of the same repository, started then, runs its whole
    block to the image's digest without waiting on another launch: B keeps
    the version A is removing (A holds it) and removes the other itself.
    Once A's removal returns, A finishes too and every older copy is gone;
    A reports only what it removed, never B's removal of 0.0.2 as a copy it
    kept. Falsified: the reap back under `image.lock` or the image's lock
    (both held during the removal; B waits behind A and does not finish);
    the reaper's lookup under the hold dropped (A logs 0.0.2 as kept, "a
    container still uses")."""
    w = _repo_block_world(tmp_path, WORKER_OLD + WORKER_KEPT)
    argv, env = _repo_block_argv(w, "local", "A", slow_rm="leerie:0.0.1")
    a = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=env)
    host = tmp_path / "host"
    try:
        _wait_for(lambda: (w["store"] / "rm-started").exists()
                  or a.poll() is not None)
        assert a.poll() is None, a.communicate()[1][-3000:]
        builds = sorted((host / "image-builds").glob("*.lock"))
        held = [p.name for p in [host / "image.lock", *builds]
                if not _lock_free(p)]
        assert held == [], held
        argv, env = _repo_block_argv(w, "local", "B", slow_rm="leerie:0.0.1")
        b = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                           env=env)
        assert a.poll() is None, "A's removal returned before B finished"
        assert b.returncode == 0, b.stderr[-3000:]
        assert b.stdout.strip().endswith("REF=sha256:" + "a" * 64)
        assert "waiting for another launch" not in b.stderr, b.stderr[-2000:]
        assert ("kept leerie 0.0.1's images: a launch of leerie 0.0.1 is "
                "using them") in b.stderr, b.stderr[-2000:]
        assert "docker.io/library/leerie:0.0.2 in default (2.4GB)" in b.stderr
    finally:
        (w["store"] / "rm-release").touch()
        out, err = a.communicate(timeout=120)
    assert a.returncode == 0, err[-3000:]
    assert out.strip().endswith("REF=sha256:" + "a" * 64)
    removed = [l for l in err.splitlines()
               if l.startswith("removed images of older leerie versions: ")]
    assert removed == ["removed images of older leerie versions: "
                       "leerie:0.0.1 in default (1.4GB), "
                       "leerie/0123456789ab:0.0.1 in default (3.4GB)"], \
        err[-2000:]
    assert "a container still uses" not in err, err[-2000:]
    assert sorted(_ns_store(w, "default")) == sorted(WORKER_KEPT)
    assert sorted(_ns_store(w, "leerie")) == sorted(LEERIE_NS)
