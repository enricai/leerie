"""Tests for build_repo_image() invocation, error handling, and hash update.

Focuses on three checkable conditions not fully covered by
test_launcher_per_repo_image.py:
  (a) exact nerdctl argv on success: build, --build-arg BASE_IMAGE=<base>,
      -f <repo>/.leerie/Dockerfile, -t <repo-tag>, and <repo> as context.
  (b) the image's host record written with <version>:<sha256> <digest> on success; NOT
      updated when nerdctl build fails.
  (c) Coupling: base-image build error guard (Fix 1) sentinel present in
      launcher (the live behaviour is covered by test_launcher_base_image_build_error.py).

Uses an argv-recording nerdctl stub (writes "$@" to a log file) rather than
the exit-code-only stub in test_launcher_per_repo_image.py.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

from tests.committed_tree import commit_tree
from tests.conftest import BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import (BUILT_DOCKERFILE,
                                            EMPTY_CONTEXT_SHA,
                                            NERDCTL_IMAGE_INSPECT_STUB,
                                            REPO_DIGEST)
from tests.repo_image_block_extract import extract_block as _extract_block

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Launcher source helpers
# ---------------------------------------------------------------------------

def _launcher_text() -> str:
    return (REPO_ROOT / "leerie").read_text()


# ---------------------------------------------------------------------------
# Harness preamble: argv-recording nerdctl stub + minimal env setup.
# The nerdctl stub writes all arguments to $NERDCTL_LOG (one line per call).
# ---------------------------------------------------------------------------

def _harness_prefix(tmp_path: Path) -> str:
    nerdctl_log = tmp_path / "nerdctl.log"
    return rf"""
#!/usr/bin/env bash
set -euo pipefail

NERDCTL_LOG="{nerdctl_log}"
{LOG_SH_SOURCE}
{FRONTEND_SH_SOURCE}
{BUILDCTL_STUB}
remote_log() {{ echo "[leerie] $*" >&2; }}

# argv-recording nerdctl stub.  `return` (not `exit`) so set -e does not
# kill the shell on a deliberately non-zero exit.
nerdctl() {{
  # Record the full argv for later inspection.
  echo "$*" >> "$NERDCTL_LOG"
  # Skip a leading `--namespace <ns>` so the real subcommand is inspected
  # (leerie's images are in `--namespace leerie`; ensure_base_in_worker_ns
  # also inspects the worker's, `$STUB_WORKER_NS`, default `default`).
  local ns=""
  if [ "${{1:-}}" = "--namespace" ]; then ns="${{2:-}}"; shift 2 || true; fi
  local cmd="${{1:-}}"; shift || true
  # A build export (`_stub_export`, tests/repo_image_block_extract.py).
  _stub_export "$ns" "$cmd" "$@" && return "$_STUB_RC"
  case "$cmd" in
    image)
      # In the worker's namespace: NERDCTL_WORKER_INSPECT_RC (if set) answers
      # every id query about the base (the base absent there),
      # STUB_WORKER_BASE_ID (if set) is the id of the base copy there. The
      # worker-root base, and the layers and configuration a layout check
      # reads, are _stub_image_inspect's.
      if [ "$ns" = "${{STUB_WORKER_NS:-default}}" ] \
         && [ "${{1:-}}" = inspect ] && [[ "$*" == *.Id* ]] \
         && [[ "$*" != *leerie-worker-root* ]]; then
        # A base `load` put there: the id it loaded.
        if [ -f "$NERDCTL_LOG.worker-base" ]; then
          echo "$(< "$NERDCTL_LOG.worker-base")"; return 0
        fi
        if [ -n "${{NERDCTL_WORKER_INSPECT_RC:-}}" ]; then
          return "$NERDCTL_WORKER_INSPECT_RC"
        fi
        if [ -n "${{STUB_WORKER_BASE_ID:-}}" ]; then
          echo "$STUB_WORKER_BASE_ID"; return 0
        fi
      fi
      # STUB_NO_BASE_ID: leerie's namespace has no base to give an id for.
      if [ "$ns" = leerie ] && [ -n "${{STUB_NO_BASE_ID:-}}" ]; then
        case "$*" in *.Id*) return 1 ;; esac
      fi
      # `image rm <name>`: fails for a name a container still uses.
      if [ "${{1:-}}" = rm ]; then
        case " ${{STUB_IN_USE:-}} " in *" $2 "*) return 1 ;; esac
        return 0
      fi
      _stub_image_inspect "$@" && return 0
      return "${{NERDCTL_INSPECT_RC:-0}}"
      ;;
    images)
      # The worker's namespace's images: $STUB_WORKER_IMAGES, less those
      # an `image rm` removed (all but $STUB_IN_USE).
      if [ "$ns" = "${{STUB_WORKER_NS:-default}}" ]; then
        local _i
        for _i in ${{STUB_WORKER_IMAGES:-}}; do
          case "$(/usr/bin/cat "$NERDCTL_LOG")" in
            *"image rm $_i"*)
              case " ${{STUB_IN_USE:-}} " in *" $_i "*) echo "$_i" ;; esac ;;
            *) echo "$_i" ;;
          esac
        done
      fi
      return 0
      ;;
    build)
      # What the build's Docker credentials are: the config's path, its
      # mode, the names it holds and config.json's text, and
      # DOCKER_AUTH_CONFIG (builtins and absolute paths only).
      {{
        printf 'DOCKER_CONFIG=%s' "${{DOCKER_CONFIG-unset}}"
        if [ -n "${{DOCKER_CONFIG:-}}" ] && [ -d "$DOCKER_CONFIG" ]; then
          printf ' mode=%s files=' "$(/usr/bin/stat -c %a "$DOCKER_CONFIG")"
          local _e
          for _e in "$DOCKER_CONFIG"/* "$DOCKER_CONFIG"/.[!.]*; do
            [ -e "$_e" ] && printf '%s,' "${{_e##*/}}"
          done
          [ -f "$DOCKER_CONFIG/config.json" ] \
            && printf ' config.json=%s' "$(< "$DOCKER_CONFIG/config.json")"
        fi
        printf ' DOCKER_AUTH_CONFIG=%s' "${{DOCKER_AUTH_CONFIG-unset}}"
        echo
      }} >> "$NERDCTL_LOG.env"
      # A base archive still on disk while a build runs.
      local _bt
      for _bt in "$LEERIE_STATE_HOST_DIR"/.image-build/*/base.tar; do
        [ -e "$_bt" ] && echo "$_bt" >> "$NERDCTL_LOG.tar-at-build"
      done
      _stub_build_done "$@"
      return "${{NERDCTL_BUILD_RC:-0}}"
      ;;
    save)
      # `save -o <file> <tag>`: writes the archive to <file>, or fails with
      # STUB_SAVE_ERR on stderr (builtins only).
      if [ -n "${{STUB_SAVE_ERR:-}}" ]; then echo "$STUB_SAVE_ERR" >&2; return 1; fi
      [ "${{1:-}}" = -o ] || {{ echo "save without -o" >&2; return 1; }}
      echo image-bytes > "$2"
      return 0
      ;;
    load)
      # `load -i <file>`: records what the file held and its directory's
      # mode, then fails with STUB_LOAD_ERR, or puts STUB_LOADED_ID (the
      # base's id by default) in the worker's namespace.
      [ "${{1:-}}" = -i ] || {{ echo "load without -i" >&2; return 1; }}
      echo "$(< "$2") dirmode=$(/usr/bin/stat -c %a "${{2%/*}}")" >> "$NERDCTL_LOG.loaded"
      if [ -n "${{STUB_LOAD_ERR:-}}" ]; then echo "$STUB_LOAD_ERR" >&2; return 1; fi
      echo "${{STUB_LOADED_ID:-sha256:base-id}}" > "$NERDCTL_LOG.worker-base"
      return 0
      ;;
    *)
      return 0
      ;;
  esac
}}

# Stub git for repo-id derivation.
git() {{
  if [ "${{1:-}}" = "-C" ]; then shift 2; fi
  if [ "${{1:-}}" = "remote" ] && [ "${{2:-}}" = "get-url" ]; then
    echo "${{FAKE_GIT_REMOTE:-}}"
    return 0
  fi
  command git "$@"
}}

LEERIE_VERSION="${{LEERIE_VERSION:-0.99.test}}"
IMAGE_TAG="${{IMAGE_TAG:-leerie:${{LEERIE_VERSION}}}}"
USER_REPO="${{USER_REPO:-/tmp/test-user-repo}}"
_REPO_DF_ROOT="$USER_REPO"
LEERIE_STATE_HOST_DIR="${{LEERIE_STATE_HOST_DIR:-/tmp/leerie-state-test}}"
# The host-wide directory (the launcher's `$HOME/.leerie/.host`) holds the
# per-image reuse records and locks, beside the state dir under tmp_path.
_leerie_host_dir="{tmp_path}/host"
_leerie_image_lock="$_leerie_host_dir/image.lock"

"""


def _records(tmp_path: Path) -> list[Path]:
    """Every per-image reuse record a launch wrote anywhere under the test's
    tree (`image-records/<input digest>`, under the harness's host dir or
    anywhere else it might have landed)."""
    return sorted(p for p in tmp_path.rglob("*")
                  if p.parent.name == "image-records" and p.is_file())


def _record(tmp_path: Path) -> Path:
    """The one per-image reuse record a launch wrote, under the host dir."""
    found = _records(tmp_path)
    assert len(found) == 1, found
    assert found[0].parent == tmp_path / "host" / "image-records", found
    return found[0]


def _run_harness(
    tmp_path: Path,
    body: str,
    env: dict | None = None,
) -> subprocess.CompletedProcess:
    """Run the per-repo image block from the real launcher + `body` in a bash subprocess."""
    launcher = _launcher_text()
    marker_start = "# --- per-repo derived image (local nerdctl) "
    marker_end = "\n# --- assemble auth/config mounts"
    block = _extract_block(launcher, marker_start, marker_end)

    if env and env.get("USER_REPO"):
        commit_tree(env["USER_REPO"])
    script = (_harness_prefix(tmp_path) + NERDCTL_IMAGE_INSPECT_STUB + block
              + "\n" + body)

    base_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": "/tmp",
        "LEERIE_VERSION": "0.99.test",
        "IMAGE_TAG": "leerie:0.99.test",
    }
    if env:
        base_env.update(env)

    return subprocess.run(
        ["bash", "-c", script],
        env=base_env,
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# (a) nerdctl argv on successful build
# ---------------------------------------------------------------------------

def test_build_repo_image_argv_contains_required_flags(tmp_path):
    """build_repo_image() passes the mandatory flags to nerdctl build."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    df = leerie_dir / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    operator_cfg = tmp_path / "operator-docker"
    operator_cfg.mkdir()
    (operator_cfg / "config.json").write_text('{"auths":{"r.example":{"auth":"eDp5"}}}')

    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",   # image absent → build fires
            "NERDCTL_BUILD_RC": "0",
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
            # The operator's Docker config and DOCKER_AUTH_CONFIG, which no
            # repository build reads.
            "DOCKER_CONFIG": str(operator_cfg),
            "DOCKER_AUTH_CONFIG": '{"auths":{"r.example":{"auth":"eDp5"}}}',
        },
    )
    assert result.returncode == 0, result.stderr

    nerdctl_log = tmp_path / "nerdctl.log"
    assert nerdctl_log.exists(), "nerdctl was never called"
    log_content = nerdctl_log.read_text()

    # Two `nerdctl build`s (not just inspect): the repository's file, then
    # leerie's (DESIGN §6 *One image, two roots*).
    build_lines = [l for l in log_content.splitlines() if l.startswith("--namespace leerie build ")]
    assert len(build_lines) == 2, f"not two `build` calls:\n{log_content}"
    first, second = build_lines

    # BASE_IMAGE build-arg must use the base IMAGE_TAG.
    assert "--build-arg BASE_IMAGE=leerie:1.2.3" in first, first

    # The first build's -f is the repository's Dockerfile, copied into a
    # build directory of the launcher's own under the state root; no
    # target, so BuildKit builds the file's own default target.
    import re
    m = re.search(r"-f (\S+/\.image-build/b\.\d+\.\w+)/repo/Dockerfile ", first)
    assert m and m.group(1).startswith(str(state_dir)), first
    d = m.group(1)
    assert "--target" not in first and "--target" not in second
    # Each build's result is an image under an export name of its own,
    # never a stream (DESIGN §6 *A build's result is an image the moment
    # BuildKit writes it, so its export outlives BuildKit's hour*).
    exports = []
    for b in (first, second):
        m_t = re.search(r" -o type=image,unpack=false -t "
                        r"(docker\.io/leerie-export/[0-9a-f]{32}:build) ", b)
        assert m_t, b
        exports.append(m_t.group(1))
        assert "type=oci" not in b and "type=docker" not in b, b
    assert exports[0] != exports[1]

    # The build context is the committed tree exported there, never the
    # checkout (last positional arg).
    assert first.endswith(f"{d}/context"), first
    assert str(user_repo) not in first + second

    # The second is leerie's own file, its worker stage the first's export
    # read where BuildKit wrote it, pinned to the digest of the one manifest
    # that name holds there (DESIGN §6 *An image the store holds is read
    # where it is*), and its result alone is tagged, in leerie's namespace:
    # the per-repo leerie-repo/<id>:<version> form, pulled into leerie's by
    # its digest (DESIGN §6 *Moving an image between namespaces costs the
    # layers that namespace lacks*). Neither export is saved or loaded: no
    # archive and no layout is written; both export names are removed from
    # there, the first only after the second build read it.
    assert (f"--build-context leerie-worker=docker-image://{exports[0]}@sha256:"
            + "c" * 64 + " ") in second, second
    assert f"-f {d}/wrap/Dockerfile {d}/wrap" in second, second
    calls = log_content.splitlines()
    assert not [c for c in calls if re.search(r" (save|load) ", f" {c} ")], calls
    assert (calls.index(f"--namespace default image rm {exports[0]}")
            > calls.index(second)), calls
    moved = [c for c in calls if c.startswith("--namespace leerie --hosts-dir ")]
    assert len(moved) == 1 and re.fullmatch(
        rf"--namespace leerie --hosts-dir {re.escape(str(d))}"
        r"/move\.\w{6}/hosts pull -q \S+", moved[0]), moved
    pulled = moved[0].split()[-1]
    assert re.fullmatch(r"127\.0\.0\.1:\d+/leerie-move@sha256:c{64}", pulled)
    tags = [c for c in calls if c.startswith("--namespace leerie tag ")]
    assert len(tags) == 1 and tags[0].startswith(
        f"--namespace leerie tag {pulled} leerie-repo/"), tags
    assert tags[0].endswith(":1.2.3"), tags
    for e in exports:
        assert f"--namespace default image rm {e}" in calls, calls
    # Both run on the daemon leerie_buildkit_check vetted (DESIGN §6 *No
    # build consumes what another build left in BuildKit*)...
    for b in (first, second):
        assert b.startswith("--namespace leerie build --buildkit-host unix://"), b
    # ...and with a 0700 Docker config of leerie's own in the build
    # directory, never the operator's, whose one file names one auth entry
    # with no credential (so buildctl looks for no default credential helper
    # on PATH), and DOCKER_AUTH_CONFIG empty, though the operator's is set
    # (DESIGN §6 *A repository's build carries no operator credential*).
    envs = (tmp_path / "nerdctl.log.env").read_text().splitlines()
    assert envs == [f"DOCKER_CONFIG={d}/registry-auth mode=700 "
                    'files=config.json, config.json={"auths":'
                    '{"leerie.invalid":{}}} DOCKER_AUTH_CONFIG='] * 2, envs
    # And the build directory is gone afterwards.
    assert not list((state_dir / ".image-build").glob("b.*"))


def test_the_worker_root_base_is_built_once_and_kept_where_buildkit_reads(
        tmp_path):
    """A host with no worker-root base builds it once, before the
    repository's build, so its own export ends before the repository's
    first export begins, from leerie's own file, under every
    rule a build of leerie's follows (the daemon vetted, --no-cache, the
    pinned frontend, a cache-mount namespace of its own, the build's own
    Docker config), and keeps it, tagged for this version, in the namespace
    BuildKit wrote it to, where leerie's final stage reads it (DESIGN §6 *A
    repository image costs its own additions, not another copy of leerie's
    base*). It is never loaded into leerie's namespace; only the repository
    image is."""
    import re
    user_repo = tmp_path / "repo"
    (user_repo / ".leerie").mkdir(parents=True)
    (user_repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = _run_harness(tmp_path, 'echo "done"', env={
        "USER_REPO": str(user_repo),
        "LEERIE_STATE_HOST_DIR": str(state_dir),
        "NERDCTL_INSPECT_RC": "1",
        "NERDCTL_BUILD_RC": "0",
        "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
        "LEERIE_VERSION": "1.2.3",
        "IMAGE_TAG": "leerie:1.2.3",
        "STUB_NO_WORKER_ROOT_BASE": "1",
    })
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "nerdctl.log").read_text().splitlines()
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    assert len(builds) == 3, builds
    rootbase, repo, wrap = builds
    m = re.search(r"-f (\S+/\.image-build/b\.\d+\.\w+)/repo/Dockerfile ", repo)
    assert m, repo
    d = m.group(1)
    assert rootbase.endswith(f"-f {d}/rootbase/Dockerfile {d}/rootbase"), rootbase
    assert wrap.endswith(f"-f {d}/wrap/Dockerfile {d}/wrap"), wrap
    assert rootbase.startswith("--namespace leerie build --buildkit-host unix://")
    assert " --no-cache " in rootbase
    assert re.search(r" --build-arg BUILDKIT_SYNTAX=docker/dockerfile:1@sha256:"
                     r"[0-9a-f]{64} ", rootbase), rootbase
    ns = [re.search(r"BUILDKIT_CACHE_MOUNT_NS=(\S+)", b).group(1)
          for b in builds]
    assert len(set(ns)) == 3, ns
    export = re.search(r" -t (docker\.io/leerie-export/[0-9a-f]{32}:build) ",
                       rootbase).group(1)
    assert f"--namespace default tag {export} leerie-worker-root:1.2.3" in calls
    assert f"--namespace default image rm {export}" in calls
    assert not any(c.startswith(f"--namespace default save -o {d}/export.tar "
                                f"{export}") for c in calls), calls
    envs = (tmp_path / "nerdctl.log.env").read_text().splitlines()
    assert envs == [f"DOCKER_CONFIG={d}/registry-auth mode=700 "
                    'files=config.json, config.json={"auths":'
                    '{"leerie.invalid":{}}} DOCKER_AUTH_CONFIG='] * 3, envs


# ---------------------------------------------------------------------------
# (a) the base copied into the worker's namespace before the derived build (Bug B)
# ---------------------------------------------------------------------------

def test_base_copied_into_the_workers_namespace_before_build(tmp_path):
    """Before the derived build, the base is copied into the namespace
    BuildKit's worker reads.

    The base lives in leerie's namespace, which no worker reads (DESIGN §6
    *No build consumes what another build left in BuildKit*); without this
    copy `FROM $BASE_IMAGE` 401s against the registry. Assert the launcher
    probes the worker's namespace (`default` here, from `buildctl debug
    workers`) and (when absent) runs `nerdctl --namespace leerie save -o
    <file>` and `nerdctl --namespace default load -i <file>`, before the
    `nerdctl build`."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",            # derived image absent → build fires
            "NERDCTL_WORKER_INSPECT_RC": "1",     # base absent in the worker's ns → copy fires
            "NERDCTL_BUILD_RC": "0",
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
        },
    )
    assert result.returncode == 0, result.stderr

    log_content = (tmp_path / "nerdctl.log").read_text()
    lines = log_content.splitlines()
    # The copy path, through a file (DESIGN §6 *The base a repository's
    # build reads is where BuildKit reads it, with the base's id, or the
    # launch stops*).
    assert any(re.fullmatch(r"--namespace leerie save -o \S+/base\.tar leerie:1\.2\.3", l)
               for l in lines), log_content
    assert any(re.fullmatch(r"--namespace default load -i \S+/base\.tar", l)
               for l in lines), log_content
    # The probe is `--namespace default image inspect -f {{.Id}} leerie:1.2.3`.
    assert any(l.startswith("--namespace default image inspect ")
               and l.endswith(" leerie:1.2.3") for l in lines), log_content
    # Copy must precede the derived build.
    save_idx = next(i for i, l in enumerate(lines) if l.startswith("--namespace leerie save "))
    build_idx = next(i for i, l in enumerate(lines) if l.startswith("--namespace leerie build "))
    assert save_idx < build_idx, f"copy did not precede build:\n{log_content}"


def test_base_not_recopied_when_present_in_the_workers_namespace(tmp_path):
    """Idempotency: when the base, by id, is already in the worker's ns,
    skip save|load."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",            # derived image absent → build fires
            # base already in the worker's ns, same id → no copy
            "NERDCTL_BUILD_RC": "0",
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
        },
    )
    assert result.returncode == 0, result.stderr
    log_content = (tmp_path / "nerdctl.log").read_text()
    # Base present in the worker's ns → no save|load copy.
    assert not any(l.startswith("--namespace leerie save ") for l in log_content.splitlines()), log_content
    # (The build exports' own save and load, from the worker's namespace
    # into leerie's, are not the base's copy.)
    assert not any(l.startswith("--namespace default load ") for l in log_content.splitlines()), log_content
    # But the build still happens.
    assert any(l.startswith("--namespace leerie build ") for l in log_content.splitlines()), log_content


def test_base_copied_again_when_the_workers_copy_is_another_image(tmp_path):
    """The copy in the worker's namespace is the base only when its id is
    the base's: a base rebuilt under the same tag is copied again, or the
    repository image would be built on another base than the one
    `_check_repo_image` compares it with. Falsified (2026-11-03): the
    probe reduced to presence (`image inspect` succeeding) skips the copy."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",
            "STUB_WORKER_BASE_ID": "sha256:an-older-base",
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
        },
    )
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "nerdctl.log").read_text().splitlines()
    assert any(l.startswith("--namespace leerie save -o ") for l in lines), lines
    assert any(l.startswith("--namespace default load -i ") for l in lines), lines


@pytest.mark.parametrize("in_use", ["", "leerie-repo/enricai-barnacle:0.43.0"])
def test_old_repository_images_are_swept_before_a_build(tmp_path, in_use):
    """Before a repository build, the launcher removes the images an earlier
    leerie tagged where BuildKit's worker reads (`leerie-repo/…`), and runs
    no build while one a container uses is left (DESIGN §6 *No build
    consumes what another build left in BuildKit*). Falsified (2026-11-03):
    the sweep's call dropped from the build decision (no `image rm`, and the
    in-use case builds)."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    old = "leerie-repo/enricai-barnacle:0.43.0 leerie-repo/repo-d07714eaab33:0.43.0"
    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",
            "STUB_WORKER_IMAGES": old + " leerie:1.2.3 company/app:1",
            "STUB_IN_USE": in_use,
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
        },
    )
    lines = (tmp_path / "nerdctl.log").read_text().splitlines()
    # The sweep's removals; a build's own export name, removed after its
    # move (`leerie_export_end`), is not one of them.
    rms = sorted(l for l in lines if l.startswith("--namespace default image rm ")
                 and "leerie-export/" not in l)
    assert rms == [f"--namespace default image rm {n}" for n in sorted(old.split())], lines
    builds = [l for l in lines if l.startswith("--namespace leerie build ")]
    if in_use:
        assert result.returncode == 1, result.stderr
        assert in_use in result.stderr and "still holds an image" in result.stderr, result.stderr
        assert builds == [], lines
    else:
        assert result.returncode == 0, result.stderr
        assert len(builds) == 2, lines


# ---------------------------------------------------------------------------
# (a) .dockerfile-hash written with <version>:<sha256> <digest> on success
# ---------------------------------------------------------------------------

def test_hash_file_written_on_success(tmp_path):
    """After a successful build, the image's record holds its inputs, with no
    version of leerie's (#1258), and the digest of the image built."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    df = leerie_dir / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _run_harness(
        tmp_path,
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",
            "NERDCTL_BUILD_RC": "0",
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": "1.2.3",
        },
    )
    assert result.returncode == 0, result.stderr

    hash_file = _record(tmp_path)
    assert hash_file.exists(), "the image's host record was not created"
    assert not (state_dir / ".dockerfile-hash").exists()

    stored = hash_file.read_text().strip()
    expected_sha = hashlib.sha256(df.read_bytes()).hexdigest()
    # <layout>:<base image id>:<sha256>:<context sha256> (the
    # stub's base id; this Dockerfile reads nothing from the tree), then
    # the digest of the image built.
    expected = (f"worker-root-3:sha256:base-id:{expected_sha}:"
                f"{EMPTY_CONTEXT_SHA} "
                f"{REPO_DIGEST}")
    assert stored == expected, f"stored={stored!r}, expected={expected!r}"


# ---------------------------------------------------------------------------
# (b) hash file NOT updated on nerdctl build failure
# ---------------------------------------------------------------------------

def test_hash_file_not_written_on_failure(tmp_path):
    """When nerdctl build fails, the hash file must not be created or modified."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    df = leerie_dir / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    # Pre-existing stale record (must stay unchanged): a first launch
    # writes the image's record, which is then made stale.
    ok = _run_harness(tmp_path, "", env={
        "USER_REPO": str(user_repo),
        "LEERIE_STATE_HOST_DIR": str(state_dir),
        "NERDCTL_INSPECT_RC": "1", "NERDCTL_BUILD_RC": "0",
        "FAKE_GIT_REMOTE": "", "LEERIE_VERSION": "1.2.3"})
    assert ok.returncode == 0, ok.stderr
    hash_file = _record(tmp_path)
    original_content = "0.98.old:stale\n"
    hash_file.write_text(original_content)

    result = _run_harness(
        tmp_path,
        # set -e + build_repo_image calling exit 1 ends the script; body
        # won't run and that's fine — we just care about the hash file state.
        "",
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",   # image absent → build fires
            "NERDCTL_BUILD_RC": "1",     # build fails
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": "1.2.3",
        },
    )
    assert result.returncode == 1, "expected exit 1 on build failure"
    assert "error: per-repo container image build failed" in result.stderr

    # Hash file must still contain the original stale content.
    assert hash_file.read_text() == original_content, (
        "hash file was modified despite build failure"
    )


def test_hash_file_absent_when_build_fails_from_scratch(tmp_path):
    """When build fails and no prior hash file exists, none should be created."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _run_harness(
        tmp_path,
        "",
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",
            "NERDCTL_BUILD_RC": "1",
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": "1.2.3",
        },
    )
    assert result.returncode == 1
    assert _records(tmp_path) == [], (
        "hash file must not exist when build failed"
    )


# ---------------------------------------------------------------------------
# (b) error message sentinel coupling
# ---------------------------------------------------------------------------

def test_per_repo_build_error_sentinel_in_launcher():
    """The per-repo build error message literal must be present in the launcher."""
    launcher_text = _launcher_text()
    assert '_repo_build_fail "per-repo container image build failed"' in launcher_text, (
        "Per-repo build error sentinel changed in launcher — update this test to match."
    )


# ---------------------------------------------------------------------------
# (c) base-image build error guard (Fix 1) — coupling test
# ---------------------------------------------------------------------------

def test_base_image_build_error_sentinel_in_launcher():
    """Fix 1: the base image build must have error handling in the launcher.

    The live behaviour (exit 1 on failure) is exercised by
    test_launcher_base_image_build_error.py; this coupling test guards that
    the sentinel stays present in the launcher source.
    """
    launcher_text = _launcher_text()
    assert 'remote_log "error: container image build failed"' in launcher_text, (
        "Base-image build error sentinel changed in launcher — "
        "update test_launcher_base_image_build_error.py and this test to match."
    )


# ---------------------------------------------------------------------------
# The repository image holds no dependency (DESIGN §6½, IMPLEMENTATION.md
# §0.5): the generated file is an apt layer when `.leerie/config.toml`
# declares setup_packages, and nothing else; no lockfile and no manager
# triggers a build. Runs the FULL Dockerfile-generation block (not just
# build_repo_image) via the same _run_harness pattern — `.leerie/config.toml`
# and dependency-manifest fixtures under USER_REPO drive the real
# auto-generation path, and the Dockerfile the launch builds (`_built`,
# from `$_REPO_DF_GEN`) is asserted directly.
# ---------------------------------------------------------------------------

def _write_config_toml(leerie_dir: Path, setup_packages: str = "") -> None:
    lines = []
    if setup_packages:
        lines.append(f'setup_packages = "{setup_packages}"')
    (leerie_dir / "config.toml").write_text("\n".join(lines) + "\n")


def _generate_dockerfile(tmp_path, user_repo: Path, state_dir: Path,
                          extra_env: dict | None = None):
    env = {
        "USER_REPO": str(user_repo),
        "LEERIE_STATE_HOST_DIR": str(state_dir),
        "NERDCTL_INSPECT_RC": "1",
        "NERDCTL_BUILD_RC": "0",
        "FAKE_GIT_REMOTE": "https://github.com/owner/repo.git",
        "LEERIE_VERSION": "1.2.3",
        "IMAGE_TAG": "leerie:1.2.3",
    }
    if extra_env:
        env.update(extra_env)
    out = _built(tmp_path)
    result = _run_harness(
        tmp_path, f'{{ {BUILT_DOCKERFILE}; }} > "{out}"; '
        f'[ -s "{out}" ] || rm -f "{out}"', env=env)
    return result


def _built(tmp_path: Path) -> Path:
    """Where `_generate_dockerfile` leaves the Dockerfile the launch's
    image builds; absent when it builds none."""
    return tmp_path / "built.Dockerfile"


# Every lockfile 0.65.0's generator keyed a dependency layer on: Ruby, Rust,
# Go and Node (pnpm).
_LOCKFILES = {
    "Gemfile": 'source "https://rubygems.org"\ngem "rack"\n',
    "Gemfile.lock": "GEM\n  specs:\n    rack (3.1.8)\n",
    "Cargo.toml": '[package]\nname = "x"\nversion = "0.1.0"\n',
    "Cargo.lock": "version = 3\n",
    "go.mod": "module example.com/x\n\ngo 1.23\n",
    "go.sum": "",
    "package.json": "{}",
    "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
}


def _lockfile_repo(tmp_path: Path, setup_packages: str) -> tuple[Path, Path]:
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    _write_config_toml(leerie_dir, setup_packages=setup_packages)
    for name, text in _LOCKFILES.items():
        (user_repo / name).write_text(text)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    return user_repo, state_dir


def test_lockfiles_and_setup_packages_generate_only_the_apt_layer(tmp_path):
    """The repository image holds no dependency (DESIGN §6½ *The repository
    image holds no dependency*): a tree holding Gemfile.lock, Cargo.lock,
    go.mod/go.sum and pnpm-lock.yaml, with setup_packages, generates the
    sentinel, `ARG`/`FROM`/`USER root` and one apt `RUN`, nothing else —
    no `COPY`, `WORKDIR`, `ENV` or other `RUN`. The launch runs the
    repository image's two builds once (no fallback build), and the record
    is `<key> <digest>`. Falsified against 0.65.0's launcher: its file held
    a `# copy-input-shas:` comment, `COPY package.json pnpm-lock.yaml ./`
    and `RUN pnpm install --frozen-lockfile` (with no pnpm lockfile, its
    next pick was `RUN go mod download`, then `cargo fetch`, then `bundle
    install` — none of whose runtimes the base holds)."""
    user_repo, state_dir = _lockfile_repo(tmp_path, "jq")
    r = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert r.returncode == 0, r.stderr
    df = _built(tmp_path).read_text()
    assert df == (
        "# leerie-generated: do not edit (regenerated from .leerie/config.toml)\n"
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\nUSER root\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends \\\n"
        "    jq \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n"), df
    assert len(_take_builds(tmp_path)) == 2, r.stderr
    key = _record(tmp_path).read_text()
    assert re.fullmatch(r"\S+ sha256:\S+\n", key), key


def test_lockfiles_without_setup_packages_build_no_image(tmp_path):
    """No lockfile triggers a repository image: with the same lockfiles and
    no setup_packages, nothing is generated and nothing is built (the base
    image runs). Falsified against 0.65.0's launcher: it generated a
    `RUN pnpm install --frozen-lockfile` layer and built it."""
    user_repo, state_dir = _lockfile_repo(tmp_path, "")
    r = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert r.returncode == 0, r.stderr
    assert not _built(tmp_path).exists()
    assert _take_builds(tmp_path) == []
    assert _records(tmp_path) == []


def test_a_lockfile_change_rebuilds_nothing(tmp_path):
    """The image reads no lockfile, so a lockfile bump leaves its key, and
    the image, as they were: the next launch runs no build. Falsified
    against 0.65.0's launcher: the bump changed the generated file's
    `# copy-input-shas:` line, the key, and rebuilt."""
    user_repo, state_dir = _lockfile_repo(tmp_path, "jq")
    r = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert r.returncode == 0, r.stderr
    key = _record(tmp_path).read_text()
    _take_builds(tmp_path)
    for name in ("Gemfile.lock", "Cargo.lock", "go.sum", "pnpm-lock.yaml"):
        (user_repo / name).write_text(_LOCKFILES[name] + "# bumped\n")
    r = _generate_dockerfile(tmp_path, user_repo, state_dir,
                             {"NERDCTL_INSPECT_RC": "0"})
    assert r.returncode == 0, r.stderr
    assert _take_builds(tmp_path) == [], r.stderr
    assert _record(tmp_path).read_text() == key


def test_a_generated_image_that_does_not_build_stops_the_launch(tmp_path):
    """A generated file whose build fails stops the launch with the build's
    error, after one build and with nothing recorded: there is no fallback
    file to build. Falsified against 0.65.0's launcher: it built a second
    file (the apt-only fallback) after the first failed."""
    user_repo, state_dir = _lockfile_repo(tmp_path, "jq")
    r = _generate_dockerfile(tmp_path, user_repo, state_dir,
                             {"NERDCTL_BUILD_RC": "1"})
    assert r.returncode != 0, r.stderr
    assert "per-repo container image build failed" in r.stderr, r.stderr
    assert "apt-only" not in r.stderr, r.stderr
    assert len(_take_builds(tmp_path)) == 1, r.stderr
    assert _records(tmp_path) == []


def test_gating_fix_bare_requirements_txt_does_not_trigger(tmp_path):
    """Negative control: bare requirements.txt (no lockfile) is deliberately
    excluded from the deterministic table (mirrors _lockfile_table_entries
    in orchestrator/leerie.py) — must NOT trigger generation on its own."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    _write_config_toml(leerie_dir, setup_packages="")
    (user_repo / "requirements.txt").write_text("requests==2.31.0\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert result.returncode == 0, result.stderr
    assert not _built(tmp_path).exists(), (
        "bare requirements.txt must not trigger Dockerfile auto-generation"
    )


def test_gating_fix_setup_packages_alone_still_works(tmp_path):
    """Regression control: setup_packages alone (no lockfile) must still
    generate a Dockerfile with the apt layer, as before this fix."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    _write_config_toml(leerie_dir, setup_packages="curl,git")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert result.returncode == 0, result.stderr

    df = _built(tmp_path).read_text()
    assert "apt-get install" in df, df
    assert "curl" in df and "git" in df, df


def test_gating_fix_neither_setup_packages_nor_lockfile_no_generation(tmp_path):
    """Negative control: a repo with neither setup_packages nor a lockfile
    must not generate a Dockerfile at all (no bake needed)."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    _write_config_toml(leerie_dir, setup_packages="")
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    result = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert result.returncode == 0, result.stderr
    assert not _built(tmp_path).exists()


# ---------------------------------------------------------------------------
# Review round 35, execution R35E-1: leerie's generated Dockerfile is tested
# only by its own build. A separate probe build ran on every launch, before
# the rebuild check; under `--no-cache` it reinstalled every language
# dependency each launch and threw it away. ensure_base_in_worker_ns keeps
# its save+load-through-files rule (N1).
# ---------------------------------------------------------------------------

def _lang_repo(tmp_path: Path) -> tuple[Path, Path]:
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    _write_config_toml(leerie_dir, setup_packages="jq")
    (user_repo / "uv.lock").write_text("")
    (user_repo / "pyproject.toml").write_text('[project]\nname = "x"\n')
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    return user_repo, state_dir


def _take_builds(tmp_path: Path) -> list[str]:
    log = tmp_path / "nerdctl.log"
    builds = [line for line in log.read_text().splitlines()
              if line.startswith("--namespace leerie build ")] if log.exists() else []
    log.unlink(missing_ok=True)
    return builds


def test_an_up_to_date_generated_image_runs_no_build(tmp_path):
    """A launch whose generated file, context, version and base match the
    recorded image runs no build at all; the one that builds runs the
    repository image's two builds and nothing else, and its record is
    `<key> <digest>`. Falsified: the probe restored (the first launch runs 3
    builds, the second 1)."""
    user_repo, state_dir = _lang_repo(tmp_path)
    r = _generate_dockerfile(tmp_path, user_repo, state_dir)
    assert r.returncode == 0, r.stderr
    assert "apt-get install" in _built(tmp_path).read_text()
    assert len(_take_builds(tmp_path)) == 2, r.stderr
    key = _record(tmp_path).read_text()
    assert re.fullmatch(r"\S+ sha256:\S+\n", key), key
    r = _generate_dockerfile(tmp_path, user_repo, state_dir,
                             {"NERDCTL_INSPECT_RC": "0"})
    assert r.returncode == 0, r.stderr
    assert "up-to-date (" in r.stderr and "skipping build" in r.stderr, \
        r.stderr
    assert _take_builds(tmp_path) == []


def _copy_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    return user_repo, state_dir, tmpdir


def _copy_env(user_repo: Path, state_dir: Path, tmpdir: Path,
              **extra: str) -> dict[str, str]:
    return {"USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "NERDCTL_INSPECT_RC": "1",           # repository image absent
            "NERDCTL_WORKER_INSPECT_RC": "1",    # base absent where BuildKit reads
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
            "IMAGE_TAG": "leerie:1.2.3",
            "TMPDIR": str(tmpdir),
            **extra}


def test_the_base_is_copied_through_a_private_file_and_checked_by_id(tmp_path):
    """The base goes into BuildKit's namespace through a file in the
    launch's own build directory under the state root, mode 0700, never
    `save | load` and never in TMPDIR: nerdctl 2.3.5's `save` exits before a
    slow reader has the archive's tail (DESIGN §6 *The base a repository's
    build reads is where BuildKit reads it, with the base's id, or the launch
    stops*; the operator's 0.55.2 launches). The file is removed once loaded,
    the id there is read again after the load, and only then the build runs.
    Falsified live (2026-11-09), each restored: the streamed form restored
    (`save` without `-o`); the file's `rm` after the load dropped (left in
    the build directory)."""
    user_repo, state_dir, tmpdir = _copy_repo(tmp_path)
    result = _run_harness(
        tmp_path, 'echo "done"',
        env=_copy_env(user_repo, state_dir, tmpdir))
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "nerdctl.log").read_text().splitlines()
    # The base's copy: leerie's namespace into the worker's (the builds'
    # exports go the other way, `leerie_export_take`).
    save = [l for l in lines if l.startswith("--namespace leerie save ")]
    load = [l for l in lines if l.startswith("--namespace default load ")]
    assert len(save) == 1 and len(load) == 1, lines
    f = save[0].split()[4]
    assert save[0] == f"--namespace leerie save -o {f} leerie:1.2.3", save
    assert load[0] == f"--namespace default load -i {f}", load
    assert re.fullmatch(re.escape(str(state_dir))
                        + r"/\.image-build/b\.\d+\.\w+/base\.tar", f), f
    # The file held the export while `load` read it, in a 0700 directory.
    assert (tmp_path / "nerdctl.log.loaded").read_text() \
        == "image-bytes dirmode=700\n"
    assert not (tmp_path / "nerdctl.log.tar-at-build").exists()
    assert not list(tmpdir.iterdir())
    i_load = lines.index(load[0])
    after = lines[i_load + 1:]
    i_check = next(i for i, l in enumerate(after)
                   if l == "--namespace default image inspect -f {{.Id}} leerie:1.2.3")
    assert any(l.startswith("--namespace leerie build ")
               for l in after[i_check:]), lines


@pytest.mark.parametrize("case", ["save", "load", "id", "disk", "size", "no-base"])
def test_a_base_copy_that_fails_stops_the_launch_with_its_error(tmp_path, case):
    """Every way the copy can fail stops the launch, before any build, with
    what failed: nerdctl's own message for a failed export or load, the two
    ids when the worker's copy is not the base, the bytes needed and free
    when the disk is too small. It never warns and goes on into a build that
    can only fail, naming the registry ("pull access denied"; the operator's
    0.55.2 launches). No file is left. Falsified live (2026-11-09), each
    restored: the warn-and-continue form (`save` and `load` build anyway);
    the id check after the load dropped (`id` builds); the free-space
    comparison dropped (`disk` builds); the size's digit check dropped
    (`size` copies, `1+1` evaluated as arithmetic); the base-id check
    dropped (`no-base` builds, the two empty ids matching)."""
    user_repo, state_dir, tmpdir = _copy_repo(tmp_path)
    extra, want = {
        "save": ({"STUB_SAVE_ERR": "nerdctl-save-failure: disk quota exceeded"},
                 "could not export the base image leerie:1.2.3 to copy it into"
                 " default: nerdctl-save-failure: disk quota exceeded"),
        "load": ({"STUB_LOAD_ERR": 'failed to ingest "blobs/sha256/e60af5": short read'},
                 "could not load the base image leerie:1.2.3 into default, the"
                 " namespace BuildKit's worker reads: failed to ingest"
                 ' "blobs/sha256/e60af5": short read'),
        "id": ({"STUB_LOADED_ID": "sha256:another"},
               "the base image leerie:1.2.3 in default has id sha256:another"
               " after its copy, not the base's sha256:base-id"),
        "disk": ({"STUB_BASE_BLOB_SIZES": "999999999999999999"},
                 "copying the base image into default needs"
                 " 1000000000001048575 bytes in "),
        # Text that bash arithmetic would evaluate (`1+1`), never a size.
        "size": ({"STUB_BASE_BLOB_SIZES": "12 1+1"},
                 "could not read the size of the base image leerie:1.2.3 to"
                 " copy it into default"),
        "no-base": ({"STUB_NO_BASE_ID": "1"},
                    "the base image leerie:1.2.3 has no id in the leerie"
                    " namespace"),
    }[case]
    result = _run_harness(tmp_path, 'echo "reached-after-copy"',
                          env=_copy_env(user_repo, state_dir, tmpdir, **extra))
    assert result.returncode == 1, result.stderr
    assert "reached-after-copy" not in result.stdout
    assert f"error: {want}" in result.stderr, result.stderr
    lines = (tmp_path / "nerdctl.log").read_text().splitlines()
    assert not any(l.startswith("--namespace leerie build ") for l in lines), lines
    assert not list(state_dir.glob(".image-build/*/base.tar"))
    assert not list(tmpdir.iterdir())
    if case in ("disk", "size", "no-base"):
        assert not any(" save " in l for l in lines), lines

