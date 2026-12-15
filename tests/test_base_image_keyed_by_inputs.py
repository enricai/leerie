"""leerie's base image is named by what it is built from, so a release builds
none (DESIGN §6 *What leerie keeps is keyed on what it was made from*; #1258).

The launcher's own functions (`_base_image_digest`, `_base_image_context`,
`_base_image_choose`) and its base-build block run in real bash, with the real
`leerie_lock` and the real reaper, over a copy of what a leerie install holds.
Only `nerdctl` and `buildctl` are stubs: the image store is a file, one
`<namespace> <name>` per line, and each build's context is copied aside. The
real build of the Dockerfile's `software` stage is no unit test's; the last
tests read that stage's text, for what no build of it here can show.
"""
from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.conftest import (BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE,
                            SOURCE_SH_SOURCE)
from tests.repo_image_block_extract import base_image_functions, extract_block

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = (REPO_ROOT / "leerie").read_text()
DOCKERFILE = (REPO_ROOT / "Dockerfile").read_text()
INPUTS = re.search(r"^_BASE_IMAGE_INPUTS=\(([^)]*)\)$", LAUNCHER,
                   re.M).group(1).split()
BUILD_BLOCK = extract_block(LAUNCHER, "# --- build image if not present",
                            "# --- a repository image's build directory")

# Builtins and absolute paths only.
_NERDCTL = r'''
nerdctl() {
  local ns="$2" a prev="" tag="" ctx="" name="${!#}" n
  echo "$*" >> "$W/calls"
  case "$3 ${4:-}" in
    "images "*)
      while read -r n a; do [ "$n" != "$ns" ] || echo "$a"; done < "$W/images" ;;
    "image inspect")
      case "$name" in docker/dockerfile*) return 0 ;; esac
      /usr/bin/grep -qxF "$ns $name" "$W/images" ;;
    "image rm")
      /usr/bin/grep -vxF "$ns $name" "$W/images" > "$W/images.n" || true
      /usr/bin/mv -f "$W/images.n" "$W/images" ;;
    "build "*)
      echo b >> "$W/builds"
      /usr/bin/cp -rp "$name" "$W/context.$(/usr/bin/wc -l < "$W/builds")"
      [ -z "${SLOW_BUILD:-}" ] || while [ ! -e "$W/release" ]; do /usr/bin/sleep 0.05; done ;;
  esac
}
# The move out of BuildKit's namespace is other tests' subject.
leerie_frontend_in_worker_ns() { return 0; }
leerie_export_begin() { LEERIE_EXPORT_NAME=docker.io/leerie-export/x:build; }
leerie_export_take() { echo "leerie $2" >> "$W/images"; }
leerie_export_keep() { :; }
leerie_export_end() { :; }
_code_snapshot_done() { :; }
'''


# The launch's snapshot of the install, taken before the base is named.
_SNAPSHOT = '''
_code_snapshot="$(mktemp -d "$W/code.XXXXXX")"
_snapshot_leerie_code "$LEERIE_REPO" "$_code_snapshot" || exit 1
'''


def _install(root: Path) -> Path:
    """A leerie install's files, of which the base is built from some."""
    for rel in [*INPUTS, "orchestrator/leerie.py", "scripts/new-worktree.sh",
                "prompts/implementer.md", ".claude-plugin/plugin.json"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, root / rel)
    return root


def _world(tmp_path: Path, images: list[str] = ()) -> Path:
    w = tmp_path / "w"
    for d in ("host", "state", "tmp"):
        (w / d).mkdir(parents=True)
    (w / "images").write_text("".join(f"leerie {n}\n" for n in images))
    (w / "builds").touch()
    return w


def _argv(w: Path, install: Path, version: str, body: str, before: str = "",
          **env: str) -> tuple[list[str], dict]:
    script = ("set -euo pipefail\n" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + BUILDCTL_STUB + 'remote_log() { echo "$*" >&2; }\n' + _NERDCTL
              + SOURCE_SH_SOURCE + _SNAPSHOT + before
              + base_image_functions(LAUNCHER) + body)
    return ["bash", "-c", script], {
        "PATH": "/usr/bin:/bin", "HOME": str(w), "TMPDIR": str(w / "tmp"),
        "W": str(w), "LEERIE_REPO": str(install), "LEERIE_VERSION": version,
        "RUNTIME": "local", "_leerie_host_dir": str(w / "host"),
        "_leerie_image_lock": str(w / "host" / "image.lock"),
        "LEERIE_STATE_HOST_DIR": str(w / "state"), **env}


# What a launch does between its start and its container: choose and hold the
# base, build it when it is not there.
LAUNCH = ("\n_base_image_choose\n" + BUILD_BLOCK
          + '\necho "RUNS $IMAGE_TAG HOLDS $_image_hold_version"\n')


def _run(w: Path, install: Path, version: str = "1.0.0", body: str = LAUNCH,
         **kw: str) -> subprocess.CompletedProcess:
    argv, env = _argv(w, install, version, body, **kw)
    return subprocess.run(argv, env=env, capture_output=True, text=True,
                          timeout=120)


def _launch(w: Path, install: Path, version: str = "1.0.0", **kw: str) -> str:
    """The last line of a launch that must succeed."""
    r = _run(w, install, version, **kw)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout.splitlines()[-1]


def _key(w: Path, install: Path, **kw: str) -> str:
    r = _run(w, install, body='\necho "$_base_image_key"\n', **kw)
    assert r.returncode == 0, r.stderr[-3000:]
    assert re.fullmatch(r"[0-9a-f]{12}\n", r.stdout), r.stdout
    return r.stdout.strip()


def _builds(w: Path) -> int:
    return len((w / "builds").read_text().splitlines())


def test_two_releases_with_the_same_inputs_build_one_image(tmp_path):
    """A later release, its own code changed, runs on the image the release
    before built, and holds that image's version; it builds nothing.
    Falsified: LEERIE_VERSION in the image's name again (two builds)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    key = _key(w, inst)
    assert _launch(w, inst, "1.0.0") == f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
    with open(inst / "orchestrator" / "leerie.py", "a") as f:
        f.write("# another release\n")
    (inst / "prompts" / "implementer.md").write_text("x\n")
    assert _launch(w, inst, "1.0.1") == f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
    assert _builds(w) == 1


def _edit(install: Path, rel: str) -> None:
    with open(install / rel, "a") as f:
        f.write("# changed\n")


@pytest.mark.parametrize("rel", INPUTS)
def test_an_input_that_changes_is_another_image(tmp_path, rel):
    """Its bytes, or whether it is executable (COPY keeps that), each alone.
    Falsified: that file left out of the digest (the image of before is
    run)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    before = _key(w, inst)
    assert _launch(w, inst) == f"RUNS leerie/{before}:1.0.0 HOLDS 1.0.0"
    (inst / rel).chmod((inst / rel).stat().st_mode ^ 0o111)
    flipped = _key(w, inst)
    _edit(inst, rel)
    edited = _key(w, inst)
    assert len({before, flipped, edited}) == 3
    assert _launch(w, inst, "1.0.1") == \
        f"RUNS leerie/{edited}:1.0.1 HOLDS 1.0.1"
    assert _builds(w) == 2


@pytest.mark.parametrize("before", [
    'id() { case "$1" in -u) echo 4242 ;; *) command id "$@" ;; esac; }\n',
    'id() { case "$1" in -g) echo 4242 ;; *) command id "$@" ;; esac; }\n',
    'LEERIE_DOCKERFILE_FRONTEND="docker/dockerfile:0@sha256:0"\n',
], ids=["uid", "gid", "frontend"])
def test_what_the_build_is_given_is_an_input_too(tmp_path, before):
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    assert _key(w, inst, before=before) != _key(w, inst)


def test_the_build_reads_only_what_the_image_is_named_by(tmp_path):
    """The context holds the inputs, as the install has them, and nothing
    else, and the build is of the `software` stage: a file that stage reads
    and the digest does not name fails the build, instead of changing the
    image and not its name."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    _launch(w, inst)
    ctx = w / "context.1"
    got = {str(p.relative_to(ctx)): (p.read_bytes(), os.access(p, os.X_OK))
           for p in ctx.rglob("*") if p.is_file()}
    assert got == {rel: ((inst / rel).read_bytes(),
                         os.access(inst / rel, os.X_OK)) for rel in INPUTS}
    build = next(c for c in (w / "calls").read_text().splitlines()
                 if c.startswith("--namespace leerie build "))
    assert " --target software " in build, build
    # And the context goes with the launch.
    assert not list((w / "state" / ".image-build").iterdir())


def test_an_edit_after_the_snapshot_is_the_next_launchs_image(tmp_path):
    """The name says what the image is built from, so the build reads the
    snapshot the name was taken from, never the install: an edit made in
    between is in neither, and the next launch builds it under its own name.
    Falsified: the context copied from the install (the edit is built under
    the old name); the name taken from the install (the old files are built
    under the edit's name)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    key, before = _key(w, inst), (inst / "requirements.txt").read_text()
    edit = 'echo "# changed" >> "$LEERIE_REPO/requirements.txt"\n'
    assert _launch(w, inst, before=edit) == \
        f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
    assert (w / "context.1" / "requirements.txt").read_text() == before
    edited = _key(w, inst)
    assert _launch(w, inst) == f"RUNS leerie/{edited}:1.0.0 HOLDS 1.0.0"
    assert (w / "context.2" / "requirements.txt").read_text() == \
        before + "# changed\n"
    assert edited != key


def test_an_input_that_cannot_be_read_stops_the_launch(tmp_path):
    """Missing from the install, so from its snapshot; or from the snapshot
    the base is named by."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    r = _run(w, inst, before='rm "$_code_snapshot/requirements.txt"\n')
    assert r.returncode == 1, r.stdout
    assert "could not read what leerie's image is built from" in r.stderr
    (inst / "requirements.txt").unlink()
    r = _run(w, inst)
    assert r.returncode == 1, r.stdout
    assert "requirements.txt" in r.stderr
    assert not (w / "calls").exists()


def _flock(path: Path, mode: int) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, mode)
    return fd


def _held(path: Path) -> bool:
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        return False
    finally:
        os.close(fd)


def _wait_for(pred, what: str) -> None:
    end = time.monotonic() + 60
    while not pred():
        assert time.monotonic() < end, what
        time.sleep(0.05)


def test_a_release_that_waited_for_the_build_runs_on_it_and_holds_it(tmp_path):
    """Launches of two releases at once, no image yet: the second waits for
    the first's build, then runs on that image and holds the version it was
    built by, in place of its own. Falsified: the choice not made again under
    the build lock (a second build, of an image nothing needs)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    key = _key(w, inst)
    argv, env = _argv(w, inst, "1.0.0", LAUNCH, SLOW_BUILD="1")
    a = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    _wait_for(lambda: _builds(w) == 1 or a.poll() is not None, "no build")
    err = w / "b.err"
    wait = 'while [ ! -e "$W/end" ]; do /usr/bin/sleep 0.05; done\n'
    argv, env = _argv(w, inst, "1.0.1", LAUNCH + ': > "$W/runs"\n' + wait
                      + 'leerie_unlock "$_image_hold_holder"\n')
    with open(err, "w") as f:
        b = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=f,
                             text=True)
    try:
        _wait_for(lambda: "waiting for another launch's build" in
                  err.read_text() or b.poll() is not None, "B never waited")
        assert b.poll() is None, err.read_text()[-3000:]
        (w / "release").touch()
        out, aerr = a.communicate(timeout=60)
        assert a.returncode == 0, aerr[-3000:]
        assert out.splitlines()[-1] == f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
        _wait_for(lambda: (w / "runs").exists() or b.poll() is not None,
                  "B never ran")
        holds = w / "host" / "image-holds"
        assert (_held(holds / "1.0.0.lock"), _held(holds / "1.0.1.lock")) == \
            (True, False)
    finally:
        (w / "release").touch()
        (w / "end").touch()
        out, _ = b.communicate(timeout=60)
    assert b.returncode == 0, err.read_text()[-3000:]
    assert out.splitlines()[-1] == f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
    assert _builds(w) == 1


def test_an_image_removed_before_the_hold_is_not_relied_on(tmp_path):
    """The launch lists an image a newer launch's reaper is removing: it
    holds that version only after the reaper lets go, reads the names again
    under it, and builds. Falsified: the names read once (it runs on the
    removed image's name, held, and gone)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    key = _key(w, inst)
    (w / "images").write_text(f"leerie leerie/{key}:0.9.0\n")
    fd = _flock(w / "host" / "image-holds" / "0.9.0.lock", fcntl.LOCK_EX)
    err = w / "err"
    argv, env = _argv(w, inst, "1.0.0", LAUNCH)
    try:
        with open(err, "w") as f:
            p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,
                                 stderr=f, text=True)
        _wait_for(lambda: "removal of leerie 0.9.0's images" in
                  err.read_text() or p.poll() is not None, "never waited")
        assert p.poll() is None, err.read_text()[-3000:]
        (w / "images").write_text("")
    finally:
        os.close(fd)
    out, _ = p.communicate(timeout=60)
    assert p.returncode == 0, err.read_text()[-3000:]
    assert out.splitlines()[-1] == f"RUNS leerie/{key}:1.0.0 HOLDS 1.0.0"
    assert _builds(w) == 1


def test_the_reaper_keeps_the_image_a_later_release_runs_on(tmp_path):
    """The reaper compares with the version of the base this launch runs on:
    that base, that version's repository images and a base a leerie between
    the two built from other inputs stay, whatever version launches, and
    older ones go, whichever way they were named. Falsified: the comparison
    with LEERIE_VERSION again (the base between the two is removed)."""
    w, inst = _world(tmp_path), _install(tmp_path / "leerie")
    key = _key(w, inst)
    kept = [f"leerie/{key}:0.9.0", "leerie-repo/0123456789ab:0.9.0",
            "leerie/ba9876543210:0.9.5"]
    old = ["leerie:0.8.0", "docker.io/leerie/ba9876543210:0.8.1",
           "leerie-repo/0123456789ab:0.8.1"]
    (w / "images").write_text("".join(f"leerie {n}\n" for n in kept + old))
    r = _run(w, inst, "1.0.0", body="\n_base_image_choose\n"
             'leerie_reap_old_images "$_leerie_host_dir/image-holds"\n'
             'leerie_unlock "$_image_hold_holder"\n')
    assert r.returncode == 0, r.stderr[-3000:]
    assert (w / "images").read_text().splitlines() == [
        f"leerie {n}" for n in kept]


def _stage(name: str) -> str:
    """The Dockerfile's `name` stage, comments and continuations resolved."""
    text = re.sub(r"^\s*#.*\n", "", DOCKERFILE, flags=re.M)
    text = text.replace("\\\n", " ")
    stages = re.split(r"^(?=FROM )", text, flags=re.M)[1:]
    return next(s for s in stages
                if s.splitlines()[0].endswith(f" AS {name}")
                or (name == "" and " AS " not in s.splitlines()[0]))


def test_the_software_stage_reads_the_digested_files_and_no_others():
    copied = {src for line in _stage("software").splitlines()
              if re.match(r"(COPY|ADD) ", line)
              for src in line.split()[1:-1] if not src.startswith("--")}
    assert copied | {"Dockerfile"} == set(INPUTS)


def test_the_last_stage_is_software_with_leeries_code_and_nothing_else():
    """What Fly runs is the image a local launch builds, with the code a local
    launch mounts at the same place: the last stage installs nothing, so the
    two cannot differ in software. (EC2 runs no image: `ec2-bake.sh` bakes
    its AMI from what the Dockerfile says.)"""
    lines = [line.split() for line in _stage("").splitlines() if line.strip()]
    assert lines[0] == ["FROM", "software"]
    assert [x[1:] for x in lines if x[0] == "COPY"] == [
        [f"{d}/", f"/opt/leerie-image/{d}/"]
        for d in ("orchestrator", "scripts", "prompts", ".claude-plugin")]
    assert [x for x in lines[1:] if x[0] != "COPY"] == [
        ["ARG", "HOST_GID=20"],
        ["RUN", "chown", "-R", 'leerie:"${HOST_GID}"', "/opt/leerie-image"]]
