"""A host-wide image step runs once, under a lock of its step and subject
(DESIGN §6 *A host-wide image step runs once, under a lock of its step and
subject*).

The operator's live 0.44.0 launches: five launchers started within about two
minutes on one checkout each exported leerie's base to a tarball in /tmp and
loaded it into BuildKit's worker namespace at the same moment, about 2.4 GB
each. Nothing serialised them. Here N launches of the launcher's own text
run at once against one stub image store whose state is shared on disk, and
each step that should happen once per host (the base build, the base's copy,
the frontend's pull) or once per checkout (the repository image's build)
happens once; every launch still ends with the image.

`leerie_lock` itself: a second taker waits for the first, the lock is not
held by any descriptor the shell's children inherit, and it is let go when
the launch that took it dies."""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

from tests.committed_tree import commit_tree
from tests.conftest import BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import extract_block

REPO_ROOT = Path(__file__).resolve().parent.parent
N = 5
BASE_BLOCK = ("# --- build image if not present",
              "# --- per-repo derived image (local nerdctl)")
REPO_BLOCK = ("# --- per-repo derived image (local nerdctl) ",
              "\n# --- assemble auth/config mounts")


def _launcher() -> str:
    return (REPO_ROOT / "leerie").read_text()


# An image store shared by every launch, kept as files in $STUB_DIR:
# `base` (leerie's base in `leerie`), `worker-base` (its copy in the
# worker's namespace `default`), `frontend` (the pinned frontend there) and
# `repo` (the repository image). Each step that changes it logs one line to
# $STUB_DIR/steps and takes a moment, as the real one does, so launches
# that are not serialised overlap. Builtins and absolute paths only.
_STORE_NERDCTL = r'''
nerdctl() {
  local _ns="" _a _o="" _t="" _prev=""
  if [ "${1:-}" = "--namespace" ]; then _ns="$2"; shift 2; fi
  local _c="${1:-}"; shift || true
  case "$_c:$_ns" in
    image:leerie)
      case "$*" in
        *RepoDigests*) [ -e "$STUB_DIR/repo" ] || return 1
                       echo "leerie-repo/x@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ;;
        *Manifest.Layers*) echo 1000 2000 300 ;;
        *RootFS.Layers*) case "$*" in *"$IMAGE_TAG") echo '["sha256:b"]' ;;
                         *) echo '["sha256:b","sha256:r","sha256:w"]' ;; esac ;;
        *Config*) echo '{"Entrypoint":["/e"],"Image":"x"}' ;;
        *.Id*) [ -e "$STUB_DIR/base" ] || return 1; echo sha256:base-id ;;
        *) [ -e "$STUB_DIR/base" ] || return 1 ;;
      esac ;;
    image:default)
      case "$*" in
        # A build's export (DESIGN §6 *A build's result is an image the
        # moment BuildKit writes it…*): present while listed in `exports`.
        *leerie-export/*)
          for _a in "$@"; do :; done
          case "$*" in
            # Under the list's lock: a rewrite racing another launch's
            # append would drop that launch's export.
            "rm "*) ( /usr/bin/flock 9
                      /usr/bin/touch "$STUB_DIR/exports"
                      /usr/bin/grep -vxF "$_a" "$STUB_DIR/exports" > "$STUB_DIR/exports.$$" || true
                      /usr/bin/mv -f "$STUB_DIR/exports.$$" "$STUB_DIR/exports"
                    ) 9>>"$STUB_DIR/exports.lock"; return 0 ;;
          esac
          /usr/bin/grep -qxF "$_a" "$STUB_DIR/exports" 2>/dev/null || return 1
          # The export's manifest descriptor, as leerie_image_move reads it
          # to pull the export into leerie by digest.
          case "$*" in
            *Image.Target*) echo "application/vnd.oci.image.manifest.v1+json sha256:$(printf 'c%.0s' {1..64}) 1234" ;;
            *--mode*) echo 1000 2000 300 ;;
            *) echo sha256:export-id ;;
          esac ;;
        # The worker-root base, once leerie_export_keep tagged it here.
        *leerie-worker-root:*)
          [ -e "$STUB_DIR/worker-root-base" ] || return 1
          case "$*" in
            *RootFS.Layers*) echo '["sha256:b","sha256:r"]' ;;
            *Config*) echo '{"Entrypoint":["/e"],"Image":"x"}' ;;
            *.Id*) echo sha256:worker-root-base-id ;;
          esac ;;
        *.Id*) [ -e "$STUB_DIR/worker-base" ] || return 1; echo sha256:base-id ;;
        # The base's copy here, as a layout check reads it.
        *RootFS.Layers*) [ -e "$STUB_DIR/worker-base" ] || return 1
                         echo '["sha256:b"]' ;;
        *Config*) [ -e "$STUB_DIR/worker-base" ] || return 1
                  echo '{"Entrypoint":["/e"],"Image":"x"}' ;;
        *dockerfile*) [ -e "$STUB_DIR/frontend" ] || return 1 ;;
        *) return 1 ;;
      esac ;;
    images:*) return 0 ;;
    pull:default)
      echo pull >> "$STUB_DIR/steps"; /usr/bin/sleep 0.5
      : > "$STUB_DIR/frontend" ;;
    save:leerie) [ "${1:-}" = -o ] || return 1; echo image-bytes > "$2" ;;
    # A build's export, saved from the worker's namespace: an OCI layout of
    # one image, which names the export.
    save:default)
      [ "${1:-}" = -o ] || return 1
      /usr/bin/grep -qxF "$3" "$STUB_DIR/exports" 2>/dev/null || return 1
      /usr/bin/mkdir -p "$2.d"
      printf '{"manifests":[{"digest":"sha256:%s"}]}' \
        cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc \
        > "$2.d/index.json"
      printf '%s' "$3" > "$2.d/stub-export-name"
      /usr/bin/tar -c -f "$2" -C "$2.d" index.json stub-export-name
      /usr/bin/rm -rf "$2.d" ;;
    load:default)
      [ "${1:-}" = -i ] && [ -f "$2" ] || return 1
      echo load >> "$STUB_DIR/steps"; /usr/bin/sleep 0.5
      : > "$STUB_DIR/worker-base" ;;
    load:leerie)
      [ "${1:-}" = -i ] && [ -f "$2" ] || return 1
      /usr/bin/tar -xOf "$2" stub-export-name >/dev/null 2>&1 || return 1 ;;
    # The worker-root base's export kept where BuildKit wrote it.
    tag:default)
      case "${2:-}" in
        leerie-worker-root:*)
          echo worker-root-base-build >> "$STUB_DIR/steps"
          : > "$STUB_DIR/worker-root-base" ;;
      esac ;;
    # The export tagged in leerie's namespace is the built image.
    tag:leerie)
      /usr/bin/sleep 0.5
      if [ "${2:-}" = "$IMAGE_TAG" ]; then
        echo base-build >> "$STUB_DIR/steps"; : > "$STUB_DIR/base"
      else
        echo repo-build >> "$STUB_DIR/steps"; : > "$STUB_DIR/repo"
      fi ;;
    build:leerie)
      for _a in "$@"; do
        [ "$_prev" = -t ] && _t="$_a"
        _prev="$_a"
      done
      /usr/bin/sleep 0.5
      case "$_t" in
        docker.io/leerie-export/*)
          ( /usr/bin/flock 9; echo "$_t" >> "$STUB_DIR/exports"
          ) 9>>"$STUB_DIR/exports.lock" ;;
        *) return 1 ;;
      esac ;;
    *) return 0 ;;
  esac
}
'''


def _launch(tmp_path: Path, body: str, env: dict[str, str]) -> subprocess.Popen:
    script = ("set -euo pipefail\n" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + BUILDCTL_STUB + 'remote_log() { echo "$*" >&2; }\n'
              + _STORE_NERDCTL + body)
    return subprocess.Popen(
        ["bash", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"),
             "TMPDIR": str(tmp_path / "tmp"), "STUB_DIR": str(tmp_path / "store"),
             "IMAGE_TAG": "leerie:9.9.9", "LEERIE_VERSION": "9.9.9",
             # Not this host's rootless containerd: the move's stand-in
             # registry starts here, not through its setuptool.
             "XDG_RUNTIME_DIR": str(tmp_path / "run"), **env})


def _all(procs: list[subprocess.Popen]) -> list[str]:
    errs = []
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-3000:]
        errs.append(err)
    return errs


def _setup(tmp_path: Path) -> None:
    for d in ("home", "tmp", "store", "host"):
        (tmp_path / d).mkdir()


def _steps(tmp_path: Path) -> list[str]:
    f = tmp_path / "store" / "steps"
    return f.read_text().split() if f.exists() else []


def test_concurrent_launches_build_leeries_base_once(tmp_path):
    """N launches at once, no base on the host: one builds it and pulls the
    frontend, the others wait under the host's image lock and find it.
    Falsified live (2026-11-03): the lock dropped from the base block (5
    base builds)."""
    _setup(tmp_path)
    body = ("_repo_build_done() { :; }\n_code_snapshot_done() { :; }\n"
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_build_lock="{tmp_path}/host/image-build.lock"\n'
            f'_leerie_host_dir="{tmp_path}/host"\n'
            + extract_block(_launcher(), *BASE_BLOCK))
    procs = [_launch(tmp_path, body, {"LEERIE_REPO": str(tmp_path),
                                      "LEERIE_STATE_HOST_DIR": str(tmp_path)})
             for _ in range(N)]
    _all(procs)
    steps = _steps(tmp_path)
    assert steps.count("base-build") == 1, steps
    assert steps.count("pull") == 1, steps
    assert not list((tmp_path / "tmp").iterdir())


def test_concurrent_launches_on_one_checkout_copy_and_build_once(tmp_path):
    """N launches at once on one checkout whose repository image is not
    built, the base present only in leerie's namespace: the base is copied
    into the worker's namespace once, through the build directory's file
    and none in TMPDIR, the
    frontend pulled once, the repository image built once (its two builds),
    and every launch ends with the image recorded. Falsified live
    (2026-11-03): the checkout's lock dropped (several repository builds,
    loads and pulls). The host lock alone is falsified by the next test:
    here the checkout's lock already serialises."""
    _setup(tmp_path)
    (tmp_path / "store" / "base").touch()
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    commit_tree(repo)
    state = tmp_path / "state"
    state.mkdir()
    body = (f'_leerie_host_dir="{tmp_path}/host"\n'
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{tmp_path}/host/image-copy.lock"\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block(_launcher(), *REPO_BLOCK)
            + '\necho "REF=$REPO_IMAGE_REF"\n')
    procs = [_launch(tmp_path, body, {"STUB_REPO": str(repo),
                                      "LEERIE_STATE_HOST_DIR": str(state)})
             for _ in range(N)]
    outs = [p.communicate(timeout=120) for p in procs]
    for p, (out, err) in zip(procs, outs):
        assert p.returncode == 0, err[-3000:]
        assert out.strip().endswith("REF=sha256:" + "a" * 64), \
            (out, err[-2000:])
    steps = _steps(tmp_path)
    assert steps.count("load") == 1, steps
    assert steps.count("pull") == 1, steps
    assert steps.count("repo-build") == 1, steps
    # And the worker-root base, built once for all of them (DESIGN §6 *A
    # repository image costs its own additions*).
    assert steps.count("worker-root-base-build") == 1, steps
    assert not list((tmp_path / "tmp").iterdir())
    # No containerd config under this HOME: each launch that decided to
    # build warned that the content store is shared, and built on (review
    # round 38, isolation X2; DESIGN §6 *The content store*).
    warned = [err for _, err in outs
              if "warning: containerd shares stored content" in err]
    assert len(warned) == 1, [err[-800:] for _, err in outs]
    assert "systemctl --user restart containerd" in warned[0]
    waited = sum("waiting for another launch" in err for _, err in outs)
    assert waited >= 1, [err[-500:] for _, err in outs]


_LOCK = FRONTEND_SH_SOURCE + 'remote_log() { echo "$*" >&2; }\n'


def test_a_second_taker_waits_until_the_first_lets_go(tmp_path):
    """The first launch holds the lock for 3 s; a second, started while it
    does, gets it only after it lets go, and says once that it waits."""
    lock = tmp_path / "l" / "image.lock"
    first = subprocess.Popen(
        ["bash", "-c", _LOCK + f'leerie_lock "{lock}" x || exit 3\n'
         'echo HELD; /usr/bin/sleep 3\n'
         'echo "RELEASED $(/usr/bin/date +%s.%N)"\n'
         'leerie_unlock "$LEERIE_LOCK_HOLDER"\n'],
        stdout=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"})
    assert first.stdout.readline() == "HELD\n"
    second = subprocess.run(
        ["bash", "-c", _LOCK + f'leerie_lock "{lock}" "the first" || exit 3\n'
         'echo "GOT $(/usr/bin/date +%s.%N)"\n'
         'leerie_unlock "$LEERIE_LOCK_HOLDER"\n'],
        capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin"})
    rest, _ = first.communicate(timeout=30)
    released = float(rest.split()[1])
    got = float(second.stdout.split()[1])
    assert got >= released, (rest, second.stdout)
    assert second.stderr.count("waiting for the first...") == 1, second.stderr


def test_the_lock_is_let_go_when_its_launch_dies(tmp_path):
    """A launch that took the lock and started a child that outlives it is
    SIGKILLed: the lock is free within about a second, though the child is
    still running (it holds no descriptor of the lock), and no ready file
    is left. Falsified live (2026-11-03): the holder's liveness check of the
    launch removed (the second taker times out)."""
    lock = tmp_path / "l" / "image.lock"
    first = subprocess.Popen(
        ["bash", "-c", _LOCK + f'leerie_lock "{lock}" x || exit 3\n'
         '/usr/bin/sleep 30 </dev/null >/dev/null 2>&1 &\n'
         'echo "CHILD $!"; echo HELD; /usr/bin/sleep 30\n'],
        stdout=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"},
        start_new_session=True)
    child = int(first.stdout.readline().split()[1])
    assert first.stdout.readline() == "HELD\n"
    os.kill(first.pid, signal.SIGKILL)
    first.wait(timeout=10)
    try:
        t = time.monotonic()
        second = subprocess.run(
            ["bash", "-c", _LOCK + f'leerie_lock "{lock}" x || exit 3\n'
             'leerie_unlock "$LEERIE_LOCK_HOLDER"; echo GOT\n'],
            capture_output=True, text=True, timeout=10,
            env={"PATH": "/usr/bin:/bin"})
        assert second.stdout == "GOT\n", second.stderr
        assert time.monotonic() - t < 5
        os.kill(child, 0)  # the child still runs
    finally:
        os.killpg(first.pid, signal.SIGKILL)
    assert sorted(p.name for p in lock.parent.iterdir()) == ["image.lock"]


def test_concurrent_launches_on_different_checkouts_copy_the_base_once(
        tmp_path):
    """N launches at once on N checkouts (each its own state root), the base
    present only in leerie's namespace: the base is copied into the worker's
    namespace once and the frontend pulled once, under the host's image
    lock, while each checkout builds its own image. Falsified live
    (2026-11-03): the host lock dropped from the per-repo block (several
    loads and pulls)."""
    _setup(tmp_path)
    (tmp_path / "store" / "base").touch()
    body = (f'_leerie_host_dir="{tmp_path}/host"\n'
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{tmp_path}/host/image-copy.lock"\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block(_launcher(), *REPO_BLOCK))
    procs = []
    for i in range(N):
        repo = tmp_path / f"repo{i}"
        (repo / ".leerie").mkdir(parents=True)
        (repo / ".leerie" / "Dockerfile").write_text(
            f"ARG BASE_IMAGE\nFROM $BASE_IMAGE\n# {i}\n")
        commit_tree(repo)
        state = tmp_path / f"state{i}"
        state.mkdir()
        procs.append(_launch(tmp_path, body, {
            "STUB_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(state)}))
    _all(procs)
    steps = _steps(tmp_path)
    assert steps.count("load") == 1, steps
    assert steps.count("pull") == 1, steps
    assert steps.count("repo-build") >= 1, steps


# --- lock scoping: only steps on the same shared state wait on each other --

def _holder(lock: Path, seconds: float, after: str = "") -> subprocess.Popen:
    """A real launch's shell holding `lock` for `seconds`, then running
    `after` (shell text) before it lets go."""
    p = subprocess.Popen(
        ["bash", "-c", _LOCK + f'leerie_lock "{lock}" x || exit 3\n'
         f'echo HELD; /usr/bin/sleep {seconds}\n{after}\n'
         'leerie_unlock "$LEERIE_LOCK_HOLDER"\n'],
        stdout=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"})
    assert p.stdout.readline() == "HELD\n"
    return p


def _repo_body(tmp_path: Path) -> str:
    return (f'_leerie_host_dir="{tmp_path}/host"\n'
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{tmp_path}/host/image-copy.lock"\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block(_launcher(), *REPO_BLOCK))


def _repo_world(tmp_path: Path) -> dict[str, str]:
    _setup(tmp_path)
    (tmp_path / "store" / "base").touch()
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    commit_tree(repo)
    (tmp_path / "state").mkdir()
    return {"STUB_REPO": str(repo),
            "LEERIE_STATE_HOST_DIR": str(tmp_path / "state")}


def test_a_launch_with_its_base_present_does_not_wait_for_another_tags_build(
        tmp_path):
    """Launch A builds base A under A's build lock and holds its build until
    B has finished; launch B, on another tag whose base is present in both
    namespaces, reaches the end of the repository block (its image recorded)
    and never logs a wait. On the old code A held image.lock for the whole
    build, and B's sweep waited behind it, so B could not finish at all
    before A was released. Ordered by markers, not timed, so host load
    cannot make it pass or fail."""
    env = _repo_world(tmp_path)
    for d in ("storeA", "storeB"):
        (tmp_path / d).mkdir()
    for f in ("base", "worker-base", "frontend"):
        (tmp_path / "storeB" / f).touch()
    slow = _STORE_NERDCTL.replace(
        '      /usr/bin/sleep 0.5\n      case "$_t"',
        '      : > "$STUB_DIR/building"\n'
        '      while [ ! -e "$STUB_DIR/release" ]; do /usr/bin/sleep 0.1; done\n'
        '      case "$_t"')
    assert slow != _STORE_NERDCTL
    a_body = ("_repo_build_done() { :; }\n_code_snapshot_done() { :; }\n"
              f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
              f'_leerie_image_build_lock="{tmp_path}/host/image-build.A.lock"\n'
              f'_leerie_host_dir="{tmp_path}/host"\n'
              + extract_block(_launcher(), *BASE_BLOCK) + '\necho DONE\n')
    script = ("set -euo pipefail\n" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + BUILDCTL_STUB + 'remote_log() { echo "$*" >&2; }\n'
              + slow + a_body)
    a = subprocess.Popen(
        ["bash", "-c", script], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"),
             "TMPDIR": str(tmp_path / "tmp"), "LEERIE_VERSION": "9.9.9",
             "LEERIE_REPO": str(tmp_path),
             "LEERIE_STATE_HOST_DIR": str(tmp_path),
             "STUB_DIR": str(tmp_path / "storeA"), "IMAGE_TAG": "leerie:1.0.0",
             "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    building = tmp_path / "storeA" / "building"
    deadline = time.monotonic() + 120
    while not building.exists():  # A is past its pull and inside its build
        assert a.poll() is None, a.communicate()[1][-2000:]
        assert time.monotonic() < deadline, "A never reached its build"
        time.sleep(0.05)
    b = _launch(tmp_path, _repo_body(tmp_path),
                {**env, "STUB_DIR": str(tmp_path / "storeB"),
                 "IMAGE_TAG": "leerie:2.0.0"})
    try:
        _, err = b.communicate(timeout=120)
    finally:
        (tmp_path / "storeA" / "release").touch()
    assert b.returncode == 0, err[-2000:]
    assert a.poll() is None, "A's build ended before B finished"
    assert "waiting for another launch" not in err, err[-800:]
    a.communicate(timeout=120)
    assert a.returncode == 0


def test_two_sweeps_still_serialize_on_the_image_lock(tmp_path):
    """The worker-namespace sweep and pull wait for whoever holds
    image.lock: a launch started while it is held for 5 s gets to its
    copy only after it is let go."""
    env = _repo_world(tmp_path)
    holder = _holder(tmp_path / "host" / "image.lock", 5)
    t = time.monotonic()
    p = _launch(tmp_path, _repo_body(tmp_path), env)
    _, err = p.communicate(timeout=120)
    took = time.monotonic() - t
    holder.communicate(timeout=30)
    assert p.returncode == 0, err[-2000:]
    assert took >= 4, took
    assert "waiting for another launch" in err, err[-800:]


def test_a_launch_that_waited_for_the_copy_finds_it_and_loads_nothing(
        tmp_path):
    """Another launch holds the base's copy lock and finishes the copy (the
    worker's image appears whole, only at its end) before it lets go: the
    waiter's presence check under the lock finds it, so it neither
    exports nor loads the base."""
    env = _repo_world(tmp_path)
    holder = _holder(tmp_path / "host" / "image-copy.lock", 5,
                     f': > "{tmp_path}/store/worker-base"')
    p = _launch(tmp_path, _repo_body(tmp_path), env)
    _, err = p.communicate(timeout=120)
    holder.communicate(timeout=30)
    assert p.returncode == 0, err[-2000:]
    steps = _steps(tmp_path)
    assert "load" not in steps, steps
    assert "waiting for another launch" in err, err[-800:]
    assert not list((tmp_path / "tmp").iterdir())


def test_no_launch_sees_a_half_copied_base_and_the_rest_wait_not_rebuild(
        tmp_path):
    """N launches on one checkout: the worker's image exists only once its
    load has finished (the stub creates it last), so every launch that
    proceeded to build saw it whole; one load, one build."""
    env = _repo_world(tmp_path)
    procs = [_launch(tmp_path, _repo_body(tmp_path), env) for _ in range(N)]
    _all(procs)
    steps = _steps(tmp_path)
    assert steps.count("load") == 1, steps
    assert steps.count("repo-build") == 1, steps
    assert steps.index("load") < steps.index("repo-build"), steps


def _base_body(tmp_path: Path) -> str:
    return ("_repo_build_done() { :; }\n_code_snapshot_done() { :; }\n"
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_build_lock="{tmp_path}/host/image-build.lock"\n'
            f'_leerie_host_dir="{tmp_path}/host"\n'
            + extract_block(_launcher(), *BASE_BLOCK) + '\necho DONE\n')


def test_a_base_build_whose_frontend_is_present_never_waits_on_the_image_lock(
        tmp_path):
    """The frontend is already in the worker's namespace and the base is
    absent: while another launch holds image.lock (its sweep), the base
    build checks the frontend without the lock, pulls nothing and builds,
    and it never logs a wait. The holder is still holding when the build
    ends, so no timing decides it. On the code before the check, the build
    took image.lock for the pull it did not need (measured 2026-11-29:
    about 3.5 min behind another launch)."""
    _setup(tmp_path)
    (tmp_path / "store" / "frontend").touch()
    release = tmp_path / "release"
    holder = subprocess.Popen(
        ["bash", "-c", _LOCK
         + f'leerie_lock "{tmp_path}/host/image.lock" x || exit 3\n'
         + f'echo HELD; while [ ! -e "{release}" ]; do /usr/bin/sleep 0.1; done\n'
         + 'leerie_unlock "$LEERIE_LOCK_HOLDER"\n'],
        stdout=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"})
    assert holder.stdout.readline() == "HELD\n"
    try:
        p = _launch(tmp_path, _base_body(tmp_path),
                    {"LEERIE_REPO": str(tmp_path),
                     "LEERIE_STATE_HOST_DIR": str(tmp_path)})
        out, err = p.communicate(timeout=120)
        assert holder.poll() is None, "the holder let go before the build ended"
    finally:
        release.touch()
        holder.communicate(timeout=30)
    assert p.returncode == 0, err[-2000:]
    assert out.strip().endswith("DONE"), (out, err[-800:])
    steps = _steps(tmp_path)
    assert steps.count("base-build") == 1, steps
    assert "pull" not in steps, steps
    assert "waiting for another launch" not in err, err[-800:]


def test_a_base_build_whose_frontend_is_absent_still_pulls_under_the_image_lock(
        tmp_path):
    """The converse: the frontend is absent, so the pull changes the
    worker's namespace and waits for image.lock's holder, then pulls once."""
    _setup(tmp_path)
    holder = _holder(tmp_path / "host" / "image.lock", 3)
    p = _launch(tmp_path, _base_body(tmp_path),
                {"LEERIE_REPO": str(tmp_path),
                 "LEERIE_STATE_HOST_DIR": str(tmp_path)})
    _, err = p.communicate(timeout=120)
    holder.communicate(timeout=30)
    assert p.returncode == 0, err[-2000:]
    steps = _steps(tmp_path)
    assert steps.count("pull") == 1, steps
    assert steps.count("base-build") == 1, steps
    assert "waiting for another launch" in err, err[-800:]


def test_concurrent_launches_on_identical_checkouts_build_one_image(tmp_path):
    """N launches at once on N checkouts at different paths whose build
    inputs are identical: they serialise on the host lock, the first builds
    the image once and records it, and every other launch reuses it."""
    _setup(tmp_path)
    (tmp_path / "store" / "base").touch()
    body = (f'_leerie_host_dir="{tmp_path}/host"\n'
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{tmp_path}/host/image-copy.lock"\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block(_launcher(), *REPO_BLOCK)
            + '\necho "REF=$REPO_IMAGE_REF"\n')
    procs = []
    for i in range(N):
        repo = tmp_path / f"repo{i}"
        (repo / ".leerie").mkdir(parents=True)
        (repo / ".leerie" / "Dockerfile").write_text(
            "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
        commit_tree(repo)
        state = tmp_path / f"state{i}"
        state.mkdir()
        procs.append(_launch(tmp_path, body, {
            "STUB_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(state)}))
    outs = [p.communicate(timeout=120) for p in procs]
    for p, (out, err) in zip(procs, outs):
        assert p.returncode == 0, err[-3000:]
        assert out.strip().endswith("REF=sha256:" + "a" * 64), (out, err[-2000:])
    steps = _steps(tmp_path)
    assert steps.count("repo-build") == 1, steps
    assert len(list((tmp_path / "host" / "image-records").iterdir())) == 1
    assert sum("waiting for another launch" in e for _, e in outs) >= 1


def test_identical_inputs_build_once_under_host_locks_and_different_inputs_build_again(
        tmp_path):
    """Three checkouts at different paths on one host, real lock files and
    bash, only the image store stubbed. Two with identical inputs: one
    build, one record, the second reuses it. A third with a different
    Dockerfile builds its own image and record. Locks live in the host dir;
    no checkout gets an .image-build.lock or .dockerfile-hash."""
    _setup(tmp_path)
    (tmp_path / "store" / "base").touch()
    body = (f'_leerie_host_dir="{tmp_path}/host"\n'
            f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
            f'_leerie_image_copy_lock="{tmp_path}/host/image-copy.lock"\n'
            'USER_REPO="$STUB_REPO"\n'
            + extract_block(_launcher(), *REPO_BLOCK)
            + '\necho "REF=$REPO_IMAGE_REF"\n')
    repos = []
    for name, extra in (("a", ""), ("b/c", ""), ("d", "RUN true\n")):
        repo = tmp_path / name
        (repo / ".leerie").mkdir(parents=True)
        (repo / ".leerie" / "Dockerfile").write_text(
            "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n" + extra)
        commit_tree(repo)
        repos.append(repo)

    def run(repo: Path, i: int) -> str:
        state = tmp_path / f"state{i}"
        state.mkdir()
        p = _launch(tmp_path, body, {"STUB_REPO": str(repo),
                                     "LEERIE_STATE_HOST_DIR": str(state)})
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-3000:]
        return err

    run(repos[0], 0)
    assert _steps(tmp_path).count("repo-build") == 1
    run(repos[1], 1)
    assert _steps(tmp_path).count("repo-build") == 1, _steps(tmp_path)
    assert len(list((tmp_path / "host" / "image-records").iterdir())) == 1
    run(repos[2], 2)
    assert _steps(tmp_path).count("repo-build") == 2, _steps(tmp_path)
    host = tmp_path / "host"
    assert len(list((host / "image-records").iterdir())) == 2
    assert len(list((host / "image-builds").glob("*.lock"))) == 2
    for repo in repos:
        assert not list(repo.rglob(".image-build.lock"))
        assert not list(repo.rglob(".dockerfile-hash"))
    for st in tmp_path.glob("state*"):
        assert not list(st.rglob(".image-build.lock"))
        assert not list(st.rglob(".dockerfile-hash"))
