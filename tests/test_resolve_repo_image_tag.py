"""Tests for resolve_repo_image_tag() and its rebuild-decision block in the
leerie launcher.

Verifies Phase-2 per-repo image identity and rebuild-trigger logic:
  - empty tag when no .leerie/Dockerfile and no setup_packages
  - tag format leerie-repo/<input digest>:<its base's version>
  - rebuild signals: image absent, Dockerfile hash mismatch, a base image that changed
  - no rebuild when image present and hash matches

Strategy: extract the real functions (`_repo_image_key`,
`_repo_image_digest`, `_repo_image_stale`,
`_leerie_should_generate_dockerfile`, `resolve_repo_image_tag`,
`ensure_base_in_worker_ns`, `build_repo_image`) and the top-level
rebuild-decision block verbatim out of the launcher (mirroring
`tests/test_resolve_ec2_vars.py`'s `_extract_resolve_ec2_knob`), rather than
hand-reproducing them. A hand-copied reproduction is body-blind by
construction — the tests would run a string literal defined in this file, so
no change to the launcher's actual rebuild logic could affect them. `git`
and `nerdctl` are stubbed via shell functions (real building/pushing is out
of scope; only the decision of whether to build is under test).

Verified live per N13's documented trap: an inert sabotage is not a valid
falsification. The discriminating falsification used here is flipping the
`_need_build` decision's boolean sense (build when the hash *matches*
instead of when it *differs*): with the extraction,
`test_rebuild_false_when_image_present_and_hash_matches` and
`test_rebuild_true_when_dockerfile_hash_differs` both fail; against the old
hand-copied harness they could not have, since that harness never read the
launcher's source at all.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from tests.conftest import BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import (EMPTY_CONTEXT_SHA,
                                            NERDCTL_IMAGE_INSPECT_STUB,
                                            REPO_DIGEST)

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"


def _extract_fn(name: str) -> str:
    """Extract a single `name() { ... }` function verbatim from the
    launcher (brace-matched via the first `\\n}\\n` after the opening
    line, mirroring `_extract_resolve_ec2_knob`'s technique)."""
    src = LAUNCHER.read_text()
    start = src.index(name)
    end = src.index("\n}\n", start) + len("\n}\n")
    return src[start:end]


def _extract_rebuild_decision_block() -> str:
    """The REAL top-level rebuild-decision block, lifted verbatim out of
    the launcher: resolves REPO_IMAGE_TAG, computes the current/stored
    Dockerfile hash, and decides `_need_build`."""
    src = LAUNCHER.read_text()
    start = src.index("# Only proceed when there is a Dockerfile to build")
    end_marker = "unset _leerie_dockerfile\n"
    end = src.index(end_marker, start) + len(end_marker)
    return src[start:end]


def _extract_line(prefix: str) -> str:
    src = LAUNCHER.read_text()
    start = src.index("\n" + prefix) + 1
    return src[start:src.index("\n", start) + 1]


def _extracted_block() -> str:
    return "\n".join([
        _extract_line("REPO_IMAGE_LAYOUT="),
        _extract_line('REPO_IMAGE_REF=""'),
        _extract_line('_REPO_BUILD_DIR=""'),
        _extract_line('_REPO_BUILD_CTX=""'),
        _extract_line('_REPO_DF_SHA=""'),
        _extract_line('_REPO_CTX_SHA=""'),
        _extract_fn("_repo_build_dir() {"),
        _extract_fn("_repo_build_prepare() {"),
        _extract_fn("_group_end() {"),
        _extract_line('_BUILD_JOB_PID=""'),
        _extract_fn("_build_job() {"),
        _extract_fn("_build_job_end() {"),
        _extract_fn("_repo_build_done() {"),
        _extract_fn("_repo_build_fail() {"),
        _extract_fn("_repo_context_retime() {"),
        _extract_fn("_repo_context_sha() {"),
        _extract_fn("_repo_image_dockerfile() {"),
        _extract_fn("_repo_image_wrap() {"),
        _extract_line('WORKER_ROOT_BASE_TAG=""'),
        _extract_line('_WORKER_ROOT_BASE_NS=""'),
        _extract_fn("_image_is_on() {"),
        _extract_fn("_check_repo_image() {"),
        _extract_fn("_worker_root_base_file() {"),
        _extract_fn("_worker_root_base_where() {"),
        _extract_fn("ensure_worker_root_base() {"),
        _extract_fn("_copy_image_into_ns() {"),
        _extract_fn("_repo_image_prepare() {"),
        _extract_fn("_repo_image_inputs() {"),
        _extract_fn("_repo_image_key() {"),
        _extract_fn("_repo_image_digest() {"),
        _extract_fn("_repo_image_stale() {"),
        _extract_fn("_leerie_should_generate_dockerfile() {"),
        _extract_fn("resolve_repo_image_tag() {"),
        _extract_fn("ensure_base_in_worker_ns() {"),
        _extract_fn("build_repo_image() {"),
    ])


# Harness preamble: shell stubs for git/nerdctl/remote_log/id, injected
# before the real, extracted launcher functions and rebuild-decision block.
# nerdctl image inspect exit code is controlled by $NERDCTL_INSPECT_RC.
# git remote get-url origin returns $FAKE_GIT_REMOTE (empty = no remote).
def _harness() -> str:
    return r"""
#!/usr/bin/env bash
set -euo pipefail
""" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE + BUILDCTL_STUB + r"""

remote_log() { echo "[leerie] $*" >&2; }

nerdctl() {
  # leerie names its namespace on every call (LEERIE_IMAGE_NS).
  local _sns=""
  if [ "${1:-}" = "--namespace" ]; then _sns="$2"; shift 2; fi
  local cmd="${1:-}"
  # A build export (`_stub_export`, tests/repo_image_block_extract.py).
  _stub_export "$_sns" "$@" && return "$_STUB_RC"
  if [ "$cmd" = "image" ]; then
    shift
    _stub_image_inspect "$@" && return 0
    return "${NERDCTL_INSPECT_RC:-0}"
  fi
  if [ "$cmd" = "build" ]; then
    _stub_build_done "$@"
    return "${NERDCTL_BUILD_RC:-0}"
  fi
  return 0
}

git() {
  if [ "${1:-}" = "-C" ]; then shift 2; fi
  if [ "${1:-}" = "remote" ] && [ "${2:-}" = "get-url" ]; then
    echo "${FAKE_GIT_REMOTE:-}"
    return 0
  fi
  command git "$@"
}

LEERIE_VERSION="${LEERIE_VERSION:-0.99.test}"
IMAGE_TAG="${IMAGE_TAG:-leerie/0123456789ab:${LEERIE_VERSION}}"
USER_REPO="${USER_REPO:-/tmp/test-repo}"
LEERIE_STATE_HOST_DIR="${LEERIE_STATE_HOST_DIR:-/tmp/leerie-state-test}"
# The host-wide directory: the per-image records and locks live under it.
_leerie_host_dir="$LEERIE_STATE_HOST_DIR"

""" + NERDCTL_IMAGE_INSPECT_STUB + _extracted_block() + r"""

_leerie_dockerfile="$USER_REPO/.leerie/Dockerfile"
_REPO_DF_ROOT="$USER_REPO"
# What the launcher's Dockerfile decision sets for a checkout whose
# .leerie/Dockerfile is the repository's own (no leerie mark, as every
# fixture here writes): the build reads it, and nothing was generated.
_REPO_DF_GEN=""
_REPO_GEN_FALLBACK=""
_REPO_DF_OWN=false
if [ -f "$_leerie_dockerfile" ]; then _REPO_DF_OWN=true; fi

"""


LAYOUT = re.search(r'^REPO_IMAGE_LAYOUT="([^"]+)"', LAUNCHER.read_text(),
                   re.M).group(1)
BASE_ID = "sha256:base-id"  # what the harness's nerdctl stub reports


def _record(state_dir: Path, df_sha: str) -> Path:
    """The per-image host record for a Dockerfile of this sha (empty
    context, the stub's base id)."""
    return (state_dir / "image-records"
            / _key(df_sha, EMPTY_CONTEXT_SHA, BASE_ID, LAYOUT))


def _write_record(state_dir: Path, df_sha: str, content: str) -> None:
    rec = _record(state_dir, df_sha)
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_text(content)


TAG_RE = r"leerie-repo/[0-9a-f]{12}:"


def _key(df_sha: str, ctx_sha: str, base_id: str, layout: str) -> str:
    """The input digest the tag carries: 12 hex characters of the sha256 of
    the record's input string, "<layout>:<base id>:<dockerfile
    sha>:<context sha>" (`_repo_image_inputs`, `_repo_image_key`); recomputed
    here from the documented form, so a change to it fails the tests."""
    s = f"{layout}:{base_id}:{df_sha}:{ctx_sha}"
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def _run(body: str, *, env: dict | None = None) -> subprocess.CompletedProcess:
    base_env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": "/tmp",
        "LEERIE_VERSION": "0.99.test",
    }
    if env:
        base_env.update(env)
    return subprocess.run(
        ["bash", "-c", _harness() + "\n" + body],
        env=base_env,
        capture_output=True,
        text=True,
    )


def _run_with_rebuild_decision(body: str, *, env: dict | None = None,
                                ) -> subprocess.CompletedProcess:
    """Like _run, but also runs the real rebuild-decision block before body."""
    return _run(_extract_rebuild_decision_block() + "\n" + body, env=env)


# ---------------------------------------------------------------------------
# (a) No .leerie/Dockerfile and no setup_packages → empty string
# ---------------------------------------------------------------------------

def test_no_dockerfile_no_setup_packages_returns_empty(tmp_path: Path):
    """resolve_repo_image_tag returns empty when no Dockerfile and no setup_packages."""
    user_repo = tmp_path / "myrepo"
    user_repo.mkdir()
    result = _run(
        'echo "tag=$(resolve_repo_image_tag)"',
        env={"USER_REPO": str(user_repo), "FAKE_GIT_REMOTE": ""},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "tag="


def test_no_dockerfile_no_setup_packages_repo_image_tag_empty(tmp_path: Path):
    """REPO_IMAGE_TAG stays empty (fallback to base IMAGE_TAG) when no Dockerfile."""
    user_repo = tmp_path / "myrepo"
    user_repo.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = _run_with_rebuild_decision(
        'echo "repo_tag=${REPO_IMAGE_TAG:-EMPTY}"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "NERDCTL_INSPECT_RC": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "repo_tag=EMPTY" in result.stdout


# ---------------------------------------------------------------------------
# Only setup_packages ask for a generated image: a lockfile does not.
# ---------------------------------------------------------------------------

def test_lockfiles_without_setup_packages_resolve_no_tag(tmp_path: Path):
    """No lockfile asks for a repository image (DESIGN §6½ *The repository
    image holds no dependency*): a tree holding Gemfile.lock, Cargo.lock,
    go.mod/go.sum, pnpm-lock.yaml and uv.lock, with no setup_packages and no
    Dockerfile, resolves the empty tag — the base image runs. Falsified
    against 0.65.0's launcher: it resolved `leerie-repo/…` for the
    lockfiles."""
    user_repo = tmp_path / "myrepo"
    (user_repo / ".leerie").mkdir(parents=True)
    (user_repo / ".leerie" / "config.toml").write_text("test = \"true\"\n")
    for name in ("Gemfile.lock", "Cargo.lock", "go.mod", "go.sum",
                 "pnpm-lock.yaml", "uv.lock"):
        (user_repo / name).write_text("")
    result = _run(
        'echo "tag=$(resolve_repo_image_tag)"',
        env={
            "USER_REPO": str(user_repo),
            "FAKE_GIT_REMOTE": "https://github.com/owner/myrepo.git",
            "LEERIE_VERSION": "1.2.3",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "tag=", result.stdout


def test_bare_requirements_txt_without_setup_packages_returns_empty(tmp_path: Path):
    """Negative control: bare requirements.txt without setup_packages
    resolves empty."""
    user_repo = tmp_path / "myrepo"
    user_repo.mkdir()
    (user_repo / "requirements.txt").write_text("requests==2.31.0\n")
    result = _run(
        'echo "tag=$(resolve_repo_image_tag)"',
        env={"USER_REPO": str(user_repo), "FAKE_GIT_REMOTE": ""},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "tag="


# ---------------------------------------------------------------------------
# (b) Tag format: leerie-repo/<input digest>:<its base's version>
# ---------------------------------------------------------------------------

def _tag(tmp_path: Path, name: str, remote: str, *args: str,
         version: str = "1.0.0") -> str:
    user_repo = tmp_path / name
    (user_repo / ".leerie").mkdir(parents=True)
    (user_repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    quoted = " ".join(f"'{a}'" for a in args)
    result = _run(f'echo "tag=$(resolve_repo_image_tag {quoted})"',
                  env={"USER_REPO": str(user_repo),
                       "FAKE_GIT_REMOTE": remote,
                       "LEERIE_VERSION": version})
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().removeprefix("tag=")


def test_tag_format_is_the_input_digest_and_its_bases_version(tmp_path: Path):
    """The tag is leerie-repo/<12 hex of the inputs' digest>:<the version of
    the base it is built from>."""
    layout = LAYOUT
    tag = _tag(tmp_path, "repo", "https://github.com/myorg/myrepo.git",
               "dfsha", "ctxsha", "sha256:base", version="1.2.3")
    assert tag == f"leerie-repo/{_key('dfsha', 'ctxsha', 'sha256:base', layout)}:1.2.3", tag


def test_tag_carries_no_remote_nor_path_nor_case(tmp_path: Path):
    """Neither the remote (HTTPS, SSH, uppercase, none) nor the checkout's
    path names the image: the same inputs give the same lowercase hex tag."""
    tags = {_tag(tmp_path, name, remote, "d", "c", "b")
            for name, remote in (
                ("a", "https://github.com/MyOrg/My-Repo.git"),
                ("b", "git@github.com:owner/repo.git"),
                ("my-project", ""))}
    assert len(tags) == 1, tags
    assert re.fullmatch(TAG_RE + "1.0.0", tags.pop())


def test_an_input_that_differs_gives_another_tag(tmp_path: Path):
    tags = {_tag(tmp_path, f"r{i}", "", *args) for i, args in enumerate(
        (("d", "c", "b"), ("d2", "c", "b"), ("d", "c2", "b"),
         ("d", "c", "b2")))}
    assert len(tags) == 4, tags


# ---------------------------------------------------------------------------
# (c) Rebuild decision matrix
# ---------------------------------------------------------------------------

def test_rebuild_true_when_image_absent(tmp_path: Path):
    """Rebuild fires when nerdctl image inspect exits non-zero (image absent)."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    result = _run_with_rebuild_decision(
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "NERDCTL_INSPECT_RC": "1",  # image absent
        },
    )
    assert result.returncode == 0, result.stderr
    assert "building per-repo container image" in result.stderr


def test_rebuild_true_when_dockerfile_hash_differs(tmp_path: Path):
    """Rebuild fires when the per-image record's sha256 differs from current."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    (leerie_dir / "Dockerfile").write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    # Store a hash with a wrong sha256 (but correct layout and base).
    _write_record(state_dir, hashlib.sha256(
        (leerie_dir / "Dockerfile").read_bytes()).hexdigest(),
        f"{LAYOUT}:{BASE_ID}:{'a' * 64}:{EMPTY_CONTEXT_SHA} {REPO_DIGEST}\n")
    result = _run_with_rebuild_decision(
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "NERDCTL_INSPECT_RC": "0",  # image present — hash decides
        },
    )
    assert result.returncode == 0, result.stderr
    assert "building per-repo container image" in result.stderr


def _recorded_build(tmp_path: Path, base_id: str, version: str,
                    ) -> subprocess.CompletedProcess:
    """A launch of `version` on a base built by 0.99.test, the repository
    image present and recorded as built from `base_id`."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    df = leerie_dir / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sha = hashlib.sha256(df.read_bytes()).hexdigest()
    _write_record(
        state_dir, sha,
        f"{LAYOUT}:{base_id}:{sha}:{EMPTY_CONTEXT_SHA} {REPO_DIGEST}\n")
    result = _run_with_rebuild_decision(
        'echo "TAG=$REPO_IMAGE_TAG"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": version,
            "IMAGE_TAG": "leerie/0123456789ab:0.99.test",
            "NERDCTL_INSPECT_RC": "0",
        },
    )
    assert result.returncode == 0, result.stderr
    return result


def test_rebuild_true_when_the_base_image_changed(tmp_path: Path):
    """Rebuild fires when the record names another base image."""
    result = _recorded_build(tmp_path, "sha256:another-base", "0.99.test")
    assert "building per-repo container image" in result.stderr


def test_another_leerie_version_rebuilds_nothing(tmp_path: Path):
    """#1258: a launch of another version, on the same base image, reuses the
    image: its name and its record hold no version of the leerie that asks.
    On the code before, the name and the record began with the version, so
    every release built it again."""
    result = _recorded_build(tmp_path, BASE_ID, "1.2.3")
    assert "per-repo image up-to-date" in result.stderr
    assert "building per-repo container image" not in result.stderr
    tag = [l for l in result.stdout.splitlines() if l.startswith("TAG=")][-1]
    assert re.fullmatch("TAG=" + TAG_RE + r"0\.99\.test", tag), tag


def test_rebuild_false_when_image_present_and_hash_matches(tmp_path: Path):
    """No rebuild when image is present and stored hash matches current Dockerfile + base."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    df = leerie_dir / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    version = "0.99.test"
    sha = hashlib.sha256(df.read_bytes()).hexdigest()
    _write_record(
        state_dir, sha,
        f"{LAYOUT}:{BASE_ID}:{sha}:{EMPTY_CONTEXT_SHA} {REPO_DIGEST}\n")
    result = _run_with_rebuild_decision(
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": version,
            "NERDCTL_INSPECT_RC": "0",  # image present
        },
    )
    assert result.returncode == 0, result.stderr
    assert "per-repo image up-to-date" in result.stderr
    assert "building per-repo container image" not in result.stderr


def test_a_linked_dockerfile_is_never_read_nor_reused(tmp_path: Path):
    """A committed `.leerie/Dockerfile` that is a link to a file outside the
    checkout: the launcher keys the image on the bytes leerie's Dockerfile
    was made from, read beneath the checkout without following a link, so
    the link is refused before any reuse decision — even when the stored
    hash is the digest of the file the link names and the image is present
    (DESIGN §6 *Leerie never reads through a link a repository holds*)."""
    user_repo = tmp_path / "repo"
    leerie_dir = user_repo / ".leerie"
    leerie_dir.mkdir(parents=True)
    outside = tmp_path / "operator-file"
    outside.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    (leerie_dir / "Dockerfile").symlink_to(outside)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    version = "0.99.test"
    sha = hashlib.sha256(outside.read_bytes()).hexdigest()
    _write_record(
        state_dir, sha,
        f"{LAYOUT}:{BASE_ID}:{sha}:{EMPTY_CONTEXT_SHA} {REPO_DIGEST}\n")
    result = _run_with_rebuild_decision(
        'echo "done"',
        env={
            "USER_REPO": str(user_repo),
            "LEERIE_STATE_HOST_DIR": str(state_dir),
            "FAKE_GIT_REMOTE": "",
            "LEERIE_VERSION": version,
            "NERDCTL_INSPECT_RC": "0",  # image present
        },
    )
    assert result.returncode == 1, result.stderr
    assert "per-repo image up-to-date" not in result.stderr
    assert "cannot be read as a regular file beneath the checkout" in \
        result.stderr
    assert "done" not in result.stdout


# ---------------------------------------------------------------------------
# (d) The image's reuse record is per image on the host
# ---------------------------------------------------------------------------

def _up_to_date_world(tmp_path: Path, stored: str) -> tuple[Path, Path]:
    user_repo = tmp_path / "repo"
    (user_repo / ".leerie").mkdir(parents=True)
    df = user_repo / ".leerie" / "Dockerfile"
    df.write_text("ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sha = hashlib.sha256(df.read_bytes()).hexdigest()
    _write_record(
        state_dir, sha,
        f"{LAYOUT}:{BASE_ID}:{sha}:{EMPTY_CONTEXT_SHA}{stored}\n")
    return user_repo, state_dir


def test_an_image_built_here_is_run_by_its_digest(tmp_path: Path):
    """Reused, the image runs by the digest recorded when this checkout built
    it, never by a tag that can be moved between the check and the run."""
    user_repo, state_dir = _up_to_date_world(tmp_path, f" {REPO_DIGEST}")
    result = _run_with_rebuild_decision(
        'echo "ref=$REPO_IMAGE_REF"',
        env={"USER_REPO": str(user_repo),
             "LEERIE_STATE_HOST_DIR": str(state_dir),
             "FAKE_GIT_REMOTE": "", "NERDCTL_INSPECT_RC": "0"})
    assert result.returncode == 0, result.stderr
    assert "per-repo image up-to-date" in result.stderr
    assert f"ref={REPO_DIGEST}" in result.stdout


def test_a_tag_naming_another_image_is_rebuilt_not_reused(tmp_path: Path):
    """The inputs match, but the tag now names an image other than the one
    this checkout built: it is rebuilt, and the new build's digest runs."""
    user_repo, state_dir = _up_to_date_world(tmp_path, f" {REPO_DIGEST}")
    other = "sha256:" + "b" * 64
    result = _run_with_rebuild_decision(
        'echo "ref=$REPO_IMAGE_REF"',
        env={"USER_REPO": str(user_repo),
             "LEERIE_STATE_HOST_DIR": str(state_dir),
             "FAKE_GIT_REMOTE": "", "NERDCTL_INSPECT_RC": "0",
             "STUB_REPO_DIGEST": other})
    assert result.returncode == 0, result.stderr
    assert "per-repo image up-to-date" not in result.stderr
    assert "building per-repo container image" in result.stderr
    assert f"ref={other}" in result.stdout
    recs = list((state_dir / "image-records").iterdir())
    assert len(recs) == 1 and recs[0].read_text().endswith(
        f" {other}\n")


def test_an_image_with_no_recorded_digest_is_rebuilt(tmp_path: Path):
    """A hash file that records no image (one written before images were
    recorded, or by another checkout's state dir) reuses nothing, even when
    the tag exists and every input matches."""
    user_repo, state_dir = _up_to_date_world(tmp_path, "")
    result = _run_with_rebuild_decision(
        'echo "ref=$REPO_IMAGE_REF"',
        env={"USER_REPO": str(user_repo),
             "LEERIE_STATE_HOST_DIR": str(state_dir),
             "FAKE_GIT_REMOTE": "", "NERDCTL_INSPECT_RC": "0"})
    assert result.returncode == 0, result.stderr
    assert "per-repo image up-to-date" not in result.stderr
    assert "building per-repo container image" in result.stderr


# ---------------------------------------------------------------------------
# (e) The name is a pure function of the build inputs
# ---------------------------------------------------------------------------

def _tag_with(tmp_path: Path, name: str, *, args=("d", "c", "b"),
              version: str = "1.0.0", base_version: str = "1.0.0",
              layout: str | None = None) -> str:
    user_repo = tmp_path / name
    (user_repo / ".leerie").mkdir(parents=True)
    (user_repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n")
    quoted = " ".join(f"'{a}'" for a in args)
    set_layout = f'REPO_IMAGE_LAYOUT="{layout}"\n' if layout else ""
    result = _run(set_layout + f'echo "tag=$(resolve_repo_image_tag {quoted})"',
                  env={"USER_REPO": str(user_repo), "FAKE_GIT_REMOTE": "",
                       "IMAGE_TAG": f"leerie/0123456789ab:{base_version}",
                       "LEERIE_VERSION": version})
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().removeprefix("tag=")


def test_checkouts_at_different_paths_with_identical_inputs_share_a_tag(
        tmp_path: Path):
    a = _tag_with(tmp_path, "one/deep/checkout")
    b = _tag_with(tmp_path, "two")
    assert a == b
    assert "checkout" not in a and "deep" not in a and "one" not in a.split(":")[0]
    assert re.fullmatch(TAG_RE + "1.0.0", a)


def test_each_build_input_changed_alone_gives_a_distinct_tag(tmp_path: Path):
    """Dockerfile, context, base id and layout, each varied on its own, name
    a different image."""
    variants = {
        "base": {},
        "dockerfile": {"args": ("d2", "c", "b")},
        "context": {"args": ("d", "c2", "b")},
        "base_id": {"args": ("d", "c", "b2")},
        "layout": {"layout": "worker-root-other"},
    }
    tags = {k: _tag_with(tmp_path, f"r-{k}", **v) for k, v in variants.items()}
    assert len({t.split(":")[0] for t in tags.values()}) == len(variants), tags
    assert tags["layout"].split(":")[1] == tags["base"].split(":")[1]


def test_leeries_version_is_no_input_of_the_tag(tmp_path: Path):
    """#1258: the launch's own version changes nothing of the name; the
    version of its base is the tag, which the hold and the reaper read, and
    no part of the digest."""
    one = _tag_with(tmp_path, "r-one")
    assert _tag_with(tmp_path, "r-two", version="2.0.0") == one
    later = _tag_with(tmp_path, "r-three", base_version="3.0.0")
    assert later.split(":") == [one.split(":")[0], "3.0.0"]
