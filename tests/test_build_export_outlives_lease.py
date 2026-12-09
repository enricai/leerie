"""A build's result is an image the moment BuildKit writes it, so its export
outlives BuildKit's hour (DESIGN §6; #728).

BuildKit holds an export's manifest only under a lease that expires an hour
after the export starts (BuildKit 0.31.2 `util/leaseutil`). An exporter that
streams the image to the client (docker via `-t`, oci via `dest=`) reads the
manifest again during the stream, so an export that ran past the hour died
at its very end: "failed to get reader: content digest sha256:…: not found".
The image exporter (`-o type=image`) records the result as an image, a root
that never expires, in the call that writes the manifest, and leerie moves it
out afterwards with no time limit.

The nerdctl stub here is the process boundary, modelling BuildKit's
exporters: an image export always succeeds and leaves its record in the
worker's namespace; a streamed export whose length passes the lease's hour
(`STUB_EXPORT_SECONDS`) fails with the #728 error. Everything above that
boundary is the launcher's real code: the per-repo block, `build_repo_image`,
the base-build block and the sweep. Each test fails on the code before the
fix, which streamed every build's result.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from tests.committed_tree import commit_tree
from tests.conftest import BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import (NERDCTL_IMAGE_INSPECT_STUB,
                                            extract_block)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPORT = re.compile(r"docker\.io/leerie-export/[0-9a-f]{32}:build")
LEASE_ERROR = "failed to get reader: content digest"


def _launcher() -> str:
    return (REPO_ROOT / "leerie").read_text()


# BuildKit at the process boundary. `$TAGS` lists `<ns> <name>` for each
# name `nerdctl tag` made; leerie's base is present in `leerie` once tagged
# there (or with STUB_BASE_PRESENT). Builtins and absolute paths only.
_BUILDKIT_NERDCTL = r'''
nerdctl() {
  echo "$*" >> "$NERDCTL_LOG"
  local ns="" cmd
  if [ "${1:-}" = --namespace ]; then ns="$2"; shift 2; fi
  cmd="${1:-}"; shift || true
  if [ "$cmd" = tag ]; then
    _stub_export "$ns" tag "$@" || return 9
    [ "$_STUB_RC" = 0 ] && echo "$ns $2" >> "$TAGS"
    return "$_STUB_RC"
  fi
  _stub_export "$ns" "$cmd" "$@" && return "$_STUB_RC"
  case "$cmd" in
    build) _stub_buildkit "$@"; return $? ;;
    image)
      if [ "${1:-}" = inspect ] && [ "$ns" = leerie ] && [ "${2:-}" = "$IMAGE_TAG" ]; then
        [ -n "${STUB_BASE_PRESENT:-}" ] && return 0
        /usr/bin/grep -qxF "leerie $IMAGE_TAG" "$TAGS" 2>/dev/null
        return $?
      fi
      _stub_image_inspect "$@" && return 0
      return "${NERDCTL_INSPECT_RC:-0}" ;;
  esac
  return 0
}
_stub_buildkit() {
  local _o="" _a _prev=""
  for _a in "$@"; do
    [ "$_prev" = -o ] && _o="$_a"
    _prev="$_a"
  done
  case "$_o" in
    # The image exporter: the record is made when the manifest is written.
    type=image*) _stub_build_done "$@"; return 0 ;;
  esac
  # Every other exporter streams the image, reading the manifest again
  # inside BuildKit's one-hour export lease.
  if [ "${STUB_EXPORT_SECONDS:-0}" -gt 3600 ]; then
    echo "#13 sending tarball 961.6s done" >&2
    echo "#13 ERROR: failed to get reader: content digest sha256:f7d651a2: not found" >&2
    return 1
  fi
  _stub_build_done "$@"
  return 0
}
'''


def _prefix(tmp_path: Path) -> str:
    return (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        + LOG_SH_SOURCE + FRONTEND_SH_SOURCE + BUILDCTL_STUB
        + 'remote_log() { echo "[leerie] $*" >&2; }\n'
        + _BUILDKIT_NERDCTL + NERDCTL_IMAGE_INSPECT_STUB
        + f'NERDCTL_LOG="{tmp_path}/nerdctl.log"\n'
        + f'TAGS="{tmp_path}/tags"\n'
        + f'_leerie_host_dir="{tmp_path}/host"\n'
        + f'_leerie_image_lock="{tmp_path}/host/image.lock"\n'
        + f'_leerie_image_build_lock="{tmp_path}/host/image-build.lock"\n')


def _run(tmp_path: Path, body: str, env: dict[str, str]
         ) -> subprocess.CompletedProcess:
    (tmp_path / "tmp").mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", "-c", _prefix(tmp_path) + body],
        capture_output=True, text=True, timeout=120,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "TMPDIR": str(tmp_path / "tmp"),
             "LEERIE_VERSION": "1.2.3", "IMAGE_TAG": "leerie:1.2.3", **env})


def _calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "nerdctl.log").read_text().splitlines()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    commit_tree(str(repo))
    return repo


def test_a_repository_image_whose_export_outlasts_the_lease_is_built(
        tmp_path):
    """Both builds' exports run past BuildKit's hour: the repository image
    is still built, tagged in leerie's namespace from the second build's
    export, recorded, and nothing of either export is left."""
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    block = extract_block(_launcher(),
                          "# --- per-repo derived image (local nerdctl) ",
                          "\n# --- assemble auth/config mounts")
    r = _run(tmp_path, block + '\necho "REF=$REPO_IMAGE_REF TAG=$REPO_IMAGE_TAG"\n',
             {"USER_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(state),
              "NERDCTL_INSPECT_RC": "1", "STUB_EXPORT_SECONDS": "3800"})
    assert r.returncode == 0, r.stderr[-3000:]
    assert LEASE_ERROR not in r.stderr
    m = re.search(r"REF=(sha256:[0-9a-f]{64}) TAG=(leerie-repo/\S+:1\.2\.3)",
                  r.stdout)
    assert m, r.stdout
    calls = _calls(tmp_path)
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    assert len(builds) == 2, calls
    names = [EXPORT.search(b).group(0) for b in builds]
    assert names[0] != names[1]
    for b, n in zip(builds, names):
        assert f" -o type=image,unpack=false -t {n} " in b, b
    # The first export became the second build's layout; the second is the
    # image, tagged with the repository image's name in leerie's namespace.
    assert (tmp_path / "tags").read_text().splitlines() == [
        f"leerie {m.group(2)}"]
    # Moved into leerie's namespace by a pull of its digest, not an archive
    # (DESIGN §6 *Moving an image between namespaces costs the layers that
    # namespace lacks*): the pulled name is tagged and removed.
    pulls = [c for c in calls if " pull " in f" {c} " and "leerie-move@" in c]
    assert len(pulls) == 1, calls
    pulled = re.fullmatch(r"--namespace leerie --hosts-dir \S+ pull -q "
                          r"(127\.0\.0\.1:\d+/leerie-move@sha256:c{64})",
                          pulls[0])
    assert pulled, pulls
    assert f"--namespace leerie tag {pulled.group(1)} {m.group(2)}" in calls
    assert f"--namespace leerie image rm {pulled.group(1)}" in calls
    assert not any(f"save -o" in c and names[1] in c for c in calls), calls
    assert not any(" load " in f" {c} " for c in calls), calls
    # The record names the built image's digest.
    records = list((tmp_path / "host" / "image-records").iterdir())
    assert len(records) == 1
    assert records[0].read_text().split()[1] == m.group(1)
    # No export is left anywhere, nor its lock, nor the build directory.
    for n in names:
        assert f"--namespace default image rm {n}" in calls, calls
    assert not list((tmp_path / "host" / "image-exports").iterdir())
    assert not list((state / ".image-build").glob("b.*"))


def test_leeries_base_whose_export_outlasts_the_lease_is_built(tmp_path):
    """The base build's export runs past BuildKit's hour: the base is still
    built, tagged `IMAGE_TAG` in leerie's namespace from its export and
    kept under that tag where BuildKit wrote it (#874), and the export, its
    lock and the build directory are gone."""
    state = tmp_path / "state"
    state.mkdir()
    block = extract_block(_launcher(), "# --- build image if not present",
                          "# --- a repository image's build directory")
    r = _run(tmp_path, "_code_snapshot_done() { :; }\n" + block
             + "\n_base_build_done 2>/dev/null || true\necho DONE\n",
             {"LEERIE_REPO": str(tmp_path), "LEERIE_STATE_HOST_DIR": str(state),
              "STUB_EXPORT_SECONDS": "3800"})
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().endswith("DONE")
    assert LEASE_ERROR not in r.stderr
    calls = _calls(tmp_path)
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    assert len(builds) == 1, calls
    name = EXPORT.search(builds[0]).group(0)
    assert f" -o type=image,unpack=false -t {name} " in builds[0]
    # Tagged the base in leerie's namespace from its export, and kept under
    # its tag where BuildKit wrote it (#874: `leerie_export_keep`).
    assert (tmp_path / "tags").read_text().splitlines() == [
        "leerie leerie:1.2.3", "default leerie:1.2.3"]
    assert f"--namespace default image rm {name}" in calls
    assert not list((tmp_path / "host" / "image-exports").iterdir())
    assert not list((state / ".image-build").glob("b.*"))


# The sweep (real flock): a dead launch's export is removed, a live one's is
# not. `$IMAGES` lists the worker namespace's images; `image rm` removes one.
_SWEEP_NERDCTL = r'''
nerdctl() {
  echo "$*" >> "$NERDCTL_LOG"
  [ "${1:-}" = --namespace ] && shift 2
  case "$1 ${2:-}" in
    "images --format") /usr/bin/cat "$IMAGES" ;;
    "image rm")
      /usr/bin/grep -vxF "$3" "$IMAGES" > "$IMAGES.n" || true
      /usr/bin/mv -f "$IMAGES.n" "$IMAGES" ;;
    "ps -a") ;;
  esac
  return 0
}
'''

_LIVE = "a" * 32
_DEAD = "b" * 32


def _sweep(tmp_path: Path, host_arg: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    host = tmp_path / "host"
    (host / "image-exports").mkdir(parents=True)
    images = tmp_path / "images"
    images.write_text(f"leerie-export/{_LIVE}:build\n"
                      f"leerie-export/{_DEAD}:build\n"
                      "leerie:1.2.3\n")
    (host / "image-exports" / f"{_DEAD}.lock").touch()
    release = tmp_path / "release"
    holder = subprocess.Popen(
        ["bash", "-c", LOG_SH_SOURCE + FRONTEND_SH_SOURCE
         + f'leerie_lock "{host}/image-exports/{_LIVE}.lock" x || exit 3\n'
         + f'echo HELD; while [ ! -e "{release}" ]; do /usr/bin/sleep 0.1; done\n'
         + 'leerie_unlock "$LEERIE_LOCK_HOLDER"\n'],
        stdout=subprocess.PIPE, text=True, env={"PATH": "/usr/bin:/bin"})
    try:
        assert holder.stdout.readline() == "HELD\n"
        r = subprocess.run(
            ["bash", "-c", "set -euo pipefail\n" + LOG_SH_SOURCE
             + FRONTEND_SH_SOURCE + _SWEEP_NERDCTL
             + 'remote_log() { echo "$*" >&2; }\n'
             + 'LEERIE_BUILDKIT_WORKER_NS=default\n'
             + f'leerie_sweep_worker_images {host_arg}\necho SWEPT\n'],
            capture_output=True, text=True, timeout=60,
            env={"PATH": "/usr/bin:/bin", "NERDCTL_LOG": str(tmp_path / "log"),
                 "IMAGES": str(images)})
    finally:
        release.touch()
        holder.communicate(timeout=30)
    return r, images.read_text().splitlines()


def test_the_sweep_removes_a_dead_launchs_export_and_keeps_a_live_ones(
        tmp_path):
    r, left = _sweep(tmp_path, f'"{tmp_path}/host"')
    assert r.returncode == 0 and "SWEPT" in r.stdout, r.stderr
    assert left == [f"leerie-export/{_LIVE}:build", "leerie:1.2.3"]
    assert not (tmp_path / "host" / "image-exports" / f"{_DEAD}.lock").exists()
    assert (tmp_path / "host" / "image-exports" / f"{_LIVE}.lock").exists()


def test_the_sweep_without_a_host_directory_removes_no_export(tmp_path):
    """No host directory, no way to tell a live export from a dead one: none
    is removed (build-push.sh's sweep)."""
    r, left = _sweep(tmp_path, "")
    assert r.returncode == 0 and "SWEPT" in r.stdout, r.stderr
    assert left == [f"leerie-export/{_LIVE}:build",
                    f"leerie-export/{_DEAD}:build", "leerie:1.2.3"]


def test_an_export_that_does_not_fit_the_disk_stops_with_its_sizes(tmp_path):
    """leerie_export_take checks the disk before saving a layout; a result
    larger than the free space stops with both numbers and writes no
    archive. (A `load` writes none at all: it is a pull, DESIGN §6 *Moving an
    image between namespaces costs the layers that namespace lacks*.)"""
    d = tmp_path / "dir"
    d.mkdir()
    r = _run(tmp_path,
             "LEERIE_BUILDKIT_WORKER_NS=default\n"
             f'leerie_export_begin "{tmp_path}/host"\n'
             'echo "default $LEERIE_EXPORT_NAME" >> "$_STUB_EXPORTS"\n'
             f'if leerie_export_take "{d}" layout "{d}/worker"; then echo TOOK; '
             'else echo "ERR=$LEERIE_EXPORT_ERROR"; fi\n'
             "leerie_export_end\n",
             {"STUB_EXPORT_SIZES": str(1 << 61)})
    assert r.returncode == 0, r.stderr
    assert "TOOK" not in r.stdout
    assert re.search(r"ERR=moving the build's result out needs \d+ bytes in "
                     + re.escape(str(d)) + r"; its disk has \d+ free", r.stdout)
    assert not list(d.iterdir())
    assert not list((tmp_path / "host" / "image-exports").iterdir())


def test_a_layout_needs_room_for_its_archive_and_itself(tmp_path):
    """A layout is unpacked beside its archive, on one disk: a result that
    fits once but not twice is loaded, yet not unpacked, and the layout's
    refusal names twice the archive's size. Falsified: the doubling dropped
    (the layout is taken)."""
    d = tmp_path / "dir"
    d.mkdir()
    st = os.statvfs(d)
    free = st.f_bavail * st.f_frsize
    # Three quarters of the free space: a margin of a quarter either way
    # for whatever else writes to the disk meanwhile.
    blobs = max(1, free * 3 // 4 - 1048576)

    def take(mode: str) -> subprocess.CompletedProcess:
        return _run(tmp_path,
                    "LEERIE_BUILDKIT_WORKER_NS=default\n"
                    f'leerie_export_begin "{tmp_path}/host"\n'
                    'echo "default $LEERIE_EXPORT_NAME" >> "$_STUB_EXPORTS"\n'
                    f'if leerie_export_take "{d}" {mode}; then echo TOOK; '
                    'else echo "ERR=$LEERIE_EXPORT_ERROR"; fi\n'
                    "leerie_export_end\n",
                    {"STUB_EXPORT_SIZES": str(blobs)})

    load = take("load x:1")
    assert load.returncode == 0 and "TOOK" in load.stdout, \
        load.stdout + load.stderr
    lay = take(f"layout {d}/worker")
    assert lay.returncode == 0, lay.stderr
    assert "TOOK" not in lay.stdout
    assert (f"ERR=moving the build's result out needs {2 * (blobs + 1048576)}"
            f" bytes in {d}; its disk has ") in lay.stdout, lay.stdout
    assert not list(d.iterdir())
