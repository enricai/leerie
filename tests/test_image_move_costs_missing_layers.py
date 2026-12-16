"""Moving an image between namespaces costs the layers that namespace lacks
(DESIGN §6 *Moving an image between namespaces costs the layers that
namespace lacks*; #928).

A repository image's result was moved out of BuildKit's worker namespace
into `leerie` whole: `nerdctl save` of the image to a 2,118,440,960-byte
archive, then `nerdctl load` of it, about 14 minutes at host load 56 for a
worker stage that added 3 MB. containerd keeps one content store for every
namespace, and a pull opens, for every blob it walks, a writer that commits a
blob the store already holds (in a namespace whose content is shareable)
without reading a byte. So `leerie_image_move` labels the source namespace
shareable and pulls the image by its digest from a stand-in registry that
answers only the HEAD of that one manifest.

The nerdctl stub is the process boundary, modelling containerd's pull when
the store holds every blob: one HEAD, sent for real to the launcher's
stand-in (`_stub_pull`, tests/repo_image_block_extract.py). Everything above
it is the launcher's real code. Each test of the move fails on the code
before the fix, which saved and loaded an archive.
"""
from __future__ import annotations

import re
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from tests.conftest import FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.model_time import HANG_SEC
from tests.repo_image_block_extract import NERDCTL_IMAGE_INSPECT_STUB

DIGEST = "sha256:" + "c" * 64
MEDIA = "application/vnd.oci.image.manifest.v1+json"

_NERDCTL = r'''
nerdctl() {
  echo "$*" >> "$NERDCTL_LOG"
  local ns="" cmd
  if [ "${1:-}" = --namespace ]; then ns="$2"; shift 2; fi
  cmd="${1:-}"; shift || true
  _stub_export "$ns" "$cmd" "$@" && return "$_STUB_RC"
  return 0
}
'''


def _run(tmp_path: Path, body: str, env: dict[str, str] | None = None,
         wait: bool = True):
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "dir").mkdir(exist_ok=True)
    script = ("#!/usr/bin/env bash\nset -euo pipefail\n"
              + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + 'remote_log() { echo "[leerie] $*" >&2; }\n'
              + _NERDCTL + NERDCTL_IMAGE_INSPECT_STUB
              + f'NERDCTL_LOG="{tmp_path}/nerdctl.log"\n'
              + "LEERIE_BUILDKIT_WORKER_NS=default\n"
              + 'LEERIE_EXPORT_NAME="docker.io/leerie-export/'
                + "0" * 32 + ':build"\n'
              + 'echo "default $LEERIE_EXPORT_NAME" >> "$_STUB_EXPORTS"\n'
              + body)
    full_env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                "TMPDIR": str(tmp_path / "tmp"),
                # No rootless containerd here, whatever the host runs.
                "XDG_RUNTIME_DIR": str(tmp_path), **(env or {})}
    if not wait:
        return subprocess.Popen(["bash", "-c", script], env=full_env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)
    return subprocess.run(["bash", "-c", script], capture_output=True,
                          text=True, timeout=120, env=full_env)


def _calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "nerdctl.log").read_text().splitlines()


_TAKE = ('if leerie_export_take "$PWD_DIR" leerie-repo/x:1.2.3; then '
         'echo TOOK; else echo "ERR=$LEERIE_EXPORT_ERROR"; fi\n'
         'echo "PULLS=$(/usr/bin/cat "$_STUB_EXPORTS.pulls" 2>/dev/null)"\n')


def _take(tmp_path: Path, env: dict[str, str] | None = None):
    return _run(tmp_path, f'PWD_DIR="{tmp_path}/dir"\n' + _TAKE, env)


def test_a_builds_result_moves_into_leerie_by_a_pull_of_its_digest(tmp_path):
    """The result is tagged in `leerie` from a pull of its digest: the
    worker's namespace is labeled shareable first, the stand-in answers the
    manifest's HEAD with the descriptor read from the worker's namespace
    (200, that digest, that media type, that size), the pulled name is
    tagged and removed, and nothing is saved, loaded or written to disk.
    On the code before #928: `save -o <dir>/export.tar` and `load -i`."""
    r = _take(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "TOOK" in r.stdout, r.stdout + r.stderr
    calls = _calls(tmp_path)
    assert not [c for c in calls if re.search(r" (save|load) ", f" {c} ")], calls
    label = ("namespace update --label containerd.io/namespace.shareable=true "
             "default")
    pulls = [c for c in calls if " pull " in f" {c} "]
    assert len(pulls) == 1, calls
    m = re.fullmatch(r"--namespace leerie --hosts-dir (\S+) pull -q "
                     r"(127\.0\.0\.1:(\d+)/leerie-move@(sha256:[0-9a-f]{64}))",
                     pulls[0])
    assert m, pulls
    # In a directory of the move's own, made in <dir> (`mktemp -d`).
    assert re.fullmatch(rf"{re.escape(str(tmp_path))}/dir/move\.\w{{6}}/hosts",
                        m.group(1)), m.group(1)
    assert m.group(4) == DIGEST
    assert calls.index(label) < calls.index(pulls[0]), calls
    inspect = [c for c in calls if "Image.Target" in c]
    assert inspect == ["--namespace default image inspect --mode native -f "
                       "{{.Image.Target.MediaType}} {{.Image.Target.Digest}} "
                       "{{.Image.Target.Size}} docker.io/leerie-export/"
                       + "0" * 32 + ":build"], calls
    # The stand-in's own answer to containerd's HEAD, as the stub heard it.
    assert f"PULLS=leerie {m.group(2)} 200 {DIGEST} {MEDIA} 1234" in r.stdout
    assert f"--namespace leerie tag {m.group(2)} leerie-repo/x:1.2.3" in calls
    assert calls[-1] == f"--namespace leerie image rm {m.group(2)}", calls
    # Nothing is left in the directory: no archive, no port file, no hosts.
    assert not list((tmp_path / "dir").iterdir())


def test_a_move_that_does_not_fit_the_disk_still_moves(tmp_path):
    """A pull writes no archive, so the disk is never sized for one: a
    result whose blobs are larger than any disk moves. On the code before
    #928 the take refused ("needs … bytes … its disk has … free")."""
    r = _take(tmp_path, {"STUB_EXPORT_SIZES": str(1 << 61)})
    assert r.returncode == 0, r.stderr
    assert "TOOK" in r.stdout, r.stdout


def test_a_failed_pull_stops_with_nerdctls_message_and_leaves_nothing(
        tmp_path):
    """A pull containerd cannot complete (a blob the store lacks or does not
    lend: it asks the stand-in, which serves none) fails the take with
    nerdctl's own message; no tag is made, the pulled name is removed and
    the directory is empty."""
    r = _take(tmp_path, {"STUB_PULL_ERR": "failed to copy: not found"})
    assert r.returncode == 0, r.stderr
    assert "TOOK" not in r.stdout
    m = re.search(r"ERR=could not move the build's result into leerie: could "
                  r"not pull docker\.io/leerie-export/0{32}:build \(" + DIGEST
                  + r"\) from default's content into leerie: failed to copy: "
                  r"not found", r.stdout)
    assert m, r.stdout
    calls = _calls(tmp_path)
    assert not [c for c in calls if " tag " in f" {c} "], calls
    assert re.fullmatch(r"--namespace leerie image rm 127\.0\.0\.1:\d+/"
                        r"leerie-move@" + DIGEST, calls[-1]), calls
    assert not list((tmp_path / "dir").iterdir())


def test_leeries_namespace_is_never_lent(tmp_path):
    """`leerie` is never labeled shareable (DESIGN §6 *The content store*):
    a move out of it is refused before any nerdctl call, so no repository's
    build can take a blob of another repository's image from it."""
    r = _run(tmp_path,
             f'if leerie_image_move leerie leerie:1.2.3 default leerie:1.2.3 '
             f'"{tmp_path}/dir"; then echo MOVED; '
             'else echo "ERR=$LEERIE_MOVE_ERROR"; fi\n')
    assert r.returncode == 0, r.stderr
    assert ("ERR=leerie:1.2.3 cannot be moved out of leerie by its digest: "
            "that namespace is never made shareable") in r.stdout, r.stdout
    assert not (tmp_path / "nerdctl.log").exists()


def test_on_rootless_containerd_the_stand_in_listens_where_containerd_does(
        tmp_path):
    """On rootless containerd the request comes from the daemon, inside
    RootlessKit's namespaces: the stand-in is started through
    `containerd-rootless-setuptool.sh nsenter --`, which enters RootlessKit's
    network namespace exactly when containerd is in it. Without RootlessKit
    (rootful) it is started directly."""
    rl = tmp_path / "rl"
    (rl / "containerd-rootless").mkdir(parents=True)
    (rl / "containerd-rootless" / "child_pid").write_text("1\n")
    record = ('containerd-rootless-setuptool.sh() { '
              'echo "$1 $2 $3 $4 $5" >> "$NERDCTL_LOG.setuptool"; '
              'shift 2; exec "$@"; }\n')
    r = _run(tmp_path, record + f'PWD_DIR="{tmp_path}/dir"\n' + _TAKE,
             {"XDG_RUNTIME_DIR": str(rl)})
    assert "TOOK" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "nerdctl.log.setuptool").read_text() \
        == "nsenter -- python3 -I -c\n"
    # Rootful: no RootlessKit state, so no second entry.
    r = _run(tmp_path, record + f'PWD_DIR="{tmp_path}/dir"\n' + _TAKE)
    assert "TOOK" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "nerdctl.log.setuptool").read_text() \
        == "nsenter -- python3 -I -c\n"


def test_a_stand_in_that_cannot_start_stops_the_move_with_its_error(tmp_path):
    """A stand-in that ends before it listens (here: rootless containerd,
    and no `containerd-rootless-setuptool.sh` to start it with) stops the
    take with what it printed, before any pull, leaving nothing behind."""
    rl = tmp_path / "rl"
    (rl / "containerd-rootless").mkdir(parents=True)
    (rl / "containerd-rootless" / "child_pid").write_text("1\n")
    missing = ('containerd-rootless-setuptool.sh() { '
               'echo "containerd-rootless-setuptool.sh: command not found" >&2; '
               'return 127; }\n')
    r = _run(tmp_path, missing + f'PWD_DIR="{tmp_path}/dir"\n' + _TAKE,
             {"XDG_RUNTIME_DIR": str(rl)})
    assert r.returncode == 0, r.stderr
    assert ("ERR=could not move the build's result into leerie: the stand-in "
            "registry for moving docker.io/leerie-export/" + "0" * 32
            + ":build into leerie ended before it listened: "
            "containerd-rootless-setuptool.sh: command not found") in r.stdout, \
        r.stdout
    assert not [c for c in _calls(tmp_path) if " pull " in f" {c} "]
    assert not list((tmp_path / "dir").iterdir())


def _head(url: str, method: str = "HEAD") -> tuple[int, dict[str, str]]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method),
                                    timeout=HANG_SEC) as resp:
            return resp.status, dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


def test_the_stand_in_answers_only_the_manifests_head(tmp_path):
    """The stand-in serves no content: the manifest's HEAD gets the
    descriptor; its GET, a blob, another digest and anything else get 404,
    so a blob the store lacks fails the pull instead of coming from it."""
    port_file = tmp_path / "port"
    p = _run(tmp_path,
             f'python3 -I -c "$_LEERIE_MOVE_STANDIN" "{port_file}" "{DIGEST}" '
             f'"{MEDIA}" 777 &\n/usr/bin/sleep 600\n', wait=False)
    try:
        deadline = time.monotonic() + HANG_SEC
        while not (port_file.exists() and port_file.read_text()):
            assert time.monotonic() < deadline, p.stderr
            time.sleep(0.1)
        base = f"http://127.0.0.1:{port_file.read_text()}"
        status, headers = _head(f"{base}/v2/leerie-move/manifests/{DIGEST}")
        assert status == 200
        assert headers["Docker-Content-Digest"] == DIGEST
        assert headers["Content-Type"] == MEDIA
        assert headers["Content-Length"] == "777"
        for url, method in [
                (f"{base}/v2/leerie-move/manifests/{DIGEST}", "GET"),
                (f"{base}/v2/leerie-move/blobs/{DIGEST}", "GET"),
                (f"{base}/v2/leerie-move/manifests/sha256:{'d' * 64}", "HEAD"),
                (f"{base}/v2/", "GET")]:
            assert _head(url, method)[0] == 404, (url, method)
    finally:
        p.kill()
        p.wait()


def test_the_stand_in_ends_when_its_launch_does(tmp_path):
    """A launch killed mid-move (SIGKILL: no trap runs) leaves no stand-in:
    it ends when its parent does."""
    hold = ('_stub_pull() { : > "$NERDCTL_LOG.pulling"; /usr/bin/sleep 600; }\n')
    p = _run(tmp_path, hold + f'PWD_DIR="{tmp_path}/dir"\n' + _TAKE,
             wait=False)
    try:
        deadline = time.monotonic() + HANG_SEC
        while not (tmp_path / "nerdctl.log.pulling").exists():
            assert time.monotonic() < deadline
            time.sleep(0.1)
        port = int(next((tmp_path / "dir").glob("move.*/port")).read_text())
        with socket.create_connection(("127.0.0.1", port), timeout=HANG_SEC):
            pass
    finally:
        p.send_signal(signal.SIGKILL)
        p.wait()
    deadline = time.monotonic() + HANG_SEC
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            break
        assert time.monotonic() < deadline, "the stand-in outlived its launch"
        time.sleep(0.2)
