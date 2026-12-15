"""Shared _extract_block helper for the per-repo image test harnesses.

Used by test_launcher_per_repo_image.py, test_fly_per_repo_image.py, and
test_build_repo_image.py, whose own copies were verified byte-identical
(AST-diff, body minus docstring). test_no_verify_push_env_seed.py and
test_resolve_log_file.py define their own distinct _extract_block and are
deliberately not consolidated here.
"""
from __future__ import annotations

import hashlib
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def extract_block(text: str, start_marker: str, end_marker: str) -> str:
    """Return the text between start_marker and end_marker (exclusive)."""
    s = text.index(start_marker)
    e = text.index(end_marker, s)
    return text[s:e]


# `nerdctl image inspect -f <format> <tag>` in a harness's bash `nerdctl`
# stub: the base image's layers and configuration, and the repository
# image's as leerie builds it (DESIGN §6 *The orchestrator's root is
# leerie's; a repository's root is only a confined process's*) — the base's
# layers plus one and the base's configuration, which `_check_repo_image`
# requires. Builtins only. Returns 0 when it answered a `-f` query, 1 for a
# bare presence probe, which the stub's own exit code answers: call it as
# `_stub_image_inspect "$@" && return 0` from the stub's `image)` branch,
# after the subcommand word is shifted off. The repository image's digest
# (`{{index .RepoDigests 0}}`) is `$STUB_REPO_DIGEST` (default
# `REPO_DIGEST`), present when `$NERDCTL_INSPECT_RC` is 0 or once the
# harness's `build` branch has called `_stub_build_done "$@"` (in this
# harness shell, whose pid names the record).
REPO_DIGEST = "sha256:" + "a" * 64
# The digest of an empty build context (`_repo_context_sha` over nothing):
# a Dockerfile that reads nothing from the committed tree (DESIGN §6 *A
# repository image is the one built from what it reads*).
EMPTY_CONTEXT_SHA = hashlib.sha256(b"").hexdigest()


REPO_IMAGE_LAYOUT = re.search(
    r'^REPO_IMAGE_LAYOUT="([^"]+)"',
    (REPO_ROOT / "leerie").read_text(),
    re.M).group(1)


def fly_repo_hash(dockerfile: bytes, context_sha: str = EMPTY_CONTEXT_SHA,
                  layout: str = REPO_IMAGE_LAYOUT) -> str:
    """The 12 hex characters that end a per-repo Fly tag: the sha256 of
    `<layout>:<Dockerfile sha256>:<context sha256>`
    (`_set_fly_per_repo_image`)."""
    df = hashlib.sha256(dockerfile).hexdigest()
    return hashlib.sha256(
        f"{layout}:{df}:{context_sha}".encode()).hexdigest()[:12]


def _code_files(version: str) -> dict[str, bytes]:
    """The smallest snapshot of leerie's sources: a file for every path of
    LEERIE_SOURCE_PATHS (scripts/leerie-source.sh)."""
    return {
        "Dockerfile": b"FROM debian:13\n", "requirements.txt": b"x==1\n",
        "orchestrator/leerie.py": b"# code\n", "scripts/a.sh": b"# a\n",
        "prompts/planner.md": b"plan\n",
        ".claude-plugin/plugin.json":
            b'{\n  "version": "%s"\n}\n' % version.encode()}


def write_code_snapshot(dest: Path, version: str) -> Path:
    """Write `_code_files(version)` under `dest`, the `$_code_dir` of a
    launch; returns `dest`."""
    for rel, data in _code_files(version).items():
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        (dest / rel).write_bytes(data)
    return dest


def fly_base_label(version: str) -> str:
    """The label of leerie's own image built from `write_code_snapshot`'s
    files, computed here, not by the script: `<version>-<12 hex>`, the hex of
    the sha256 over each file's path, executable bit, length and bytes
    (`leerie_files_digest`)."""
    h = hashlib.sha256()
    for rel, data in sorted(_code_files(version).items()):
        h.update(f"\0{rel}\0{0}\0{len(data)}\0".encode() + data)
    return f"{version}-{h.hexdigest()[:12]}"


# For a harness that runs the launcher's base-build block on an $IMAGE_TAG of
# its own: what names that image and fills its build context, the launch's
# own functions being `tests/test_base_image_keyed_by_inputs.py`'s subject.
BASE_IMAGE_GIVEN = ('_base_image_choose() { :; }\n'
                    '_base_image_context() { mkdir -p "$1"; }\n')
NERDCTL_IMAGE_INSPECT_STUB = r'''
# The build is recorded in a file, as an image store would hold it: the
# launcher runs `nerdctl build` in a pipeline (its output through the
# terminal filter), so a shell variable the stub set there is gone.
_STUB_BUILT="${TMPDIR:-/tmp}/.leerie-stub-image-built.$$"
# The build exports BuildKit's image exporter recorded, one `<ns> <name>`
# per line (DESIGN §6 *A build's result is an image the moment BuildKit
# writes it, so its export outlives BuildKit's hour*).
_STUB_EXPORTS="$_STUB_BUILT.exports"
/usr/bin/rm -f "$_STUB_BUILT" "$_STUB_BUILT.rootbase" "$_STUB_EXPORTS" "$_STUB_EXPORTS.pulls"
trap '/usr/bin/rm -f "$_STUB_BUILT" "$_STUB_BUILT.rootbase" "$_STUB_EXPORTS" "$_STUB_EXPORTS.pulls"' EXIT
# Called with the build's arguments: a build given
# `-o type=image,… -t docker.io/leerie-export/<hex>:build` leaves that name
# as an image in the namespace BuildKit's worker writes (`$STUB_WORKER_NS`,
# default `default`), as the image exporter does.
_stub_build_done() {
  local _o="" _t="" _f=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -o) _o="${2:-}"; shift 2 || shift ;;
      -t) _t="${2:-}"; shift 2 || shift ;;
      -f) _f="${2:-}"; shift 2 || shift ;;
      *) shift ;;
    esac
  done
  # leerie's worker-root base is no repository image: building it leaves
  # the base's copy, not the image the repository's tag names.
  case "$_f" in
    */rootbase/Dockerfile) : > "$_STUB_BUILT.rootbase" ;;
    *) : > "$_STUB_BUILT" ;;
  esac
  case "$_o:$_t" in
    type=image*:docker.io/leerie-export/*)
      echo "${STUB_WORKER_NS:-default} $_t" >> "$_STUB_EXPORTS" ;;
  esac
}
# _stub_export <ns> <subcommand> <args...> — answers a nerdctl call about a
# build export or an image a move pulled (`<address>/leerie-move@<digest>`,
# DESIGN §6 *Moving an image between namespaces costs the layers that
# namespace lacks*): `image inspect` (its id; with --mode native its blob
# sizes, `$STUB_EXPORT_SIZES`, or its descriptor when the format asks for
# `.Image.Target`), `image rm`, `tag <name> <tag>` and `--hosts-dir <dir> pull -q <ref>` (`_stub_pull`).
# Returns 0 when it answered, with the call's status in `_STUB_RC`; 1 when
# the call is not about an export, for the harness's own branch to answer.
# Call it as `_stub_export "$ns" "$cmd" "$@" && return "$_STUB_RC"`.
_stub_export() {
  local _ns="$1" _c="$2" _a _last="" _f _n
  shift 2
  for _a in "$@"; do _last="$_a"; done
  _STUB_RC=0
  case "$_c" in
    --hosts-dir)
      _stub_pull "$_ns" "$@" || _STUB_RC=1
      return 0 ;;
    # `namespace update --label …` (a move labels its source shareable).
    namespace)
      [ "${1:-}" = update ] || return 1
      return 0 ;;
    image)
      case "$_last" in *leerie-export/*|*/leerie-move@*) ;; *) return 1 ;; esac
      if [ "${1:-}" = rm ]; then
        /usr/bin/touch "$_STUB_EXPORTS"
        /usr/bin/grep -vxF "$_ns $_last" "$_STUB_EXPORTS" > "$_STUB_EXPORTS.n" || true
        /usr/bin/mv -f "$_STUB_EXPORTS.n" "$_STUB_EXPORTS"
        return 0
      fi
      if ! /usr/bin/grep -qxF "$_ns $_last" "$_STUB_EXPORTS" 2>/dev/null; then
        _STUB_RC=1; return 0
      fi
      case "$*" in
        *Image.Target*) echo "$STUB_MANIFEST_DESC" ;;
        *--mode*) echo "${STUB_EXPORT_SIZES:-1000 2000 300}" ;;
        *) echo sha256:export-id ;;
      esac
      return 0 ;;
    tag)
      case "${1:-}" in *leerie-export/*|*/leerie-move@*) ;; *) return 1 ;; esac
      /usr/bin/grep -qxF "$_ns $1" "$_STUB_EXPORTS" 2>/dev/null || _STUB_RC=1
      return 0 ;;
  esac
  return 1
}
# The descriptor `image inspect --mode native -f '{{.Image.Target…}}'` prints
# for every image here: media type, digest, size.
STUB_MANIFEST_DESC="application/vnd.oci.image.manifest.v1+json sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc 1234"
# _stub_pull <ns> <hosts dir> pull -q <host:port>/leerie-move@<digest> — the
# pull as containerd makes it when its content store already holds every
# blob: one HEAD of the manifest, sent to the server the hosts.toml for
# <host:port> in <hosts dir> names (the launcher's real stand-in), which
# must answer 200 with the digest. Then the pulled name exists in <ns>.
# `$STUB_PULL_ERR` fails it with that message instead. Each request's
# answer is appended to `$_STUB_EXPORTS.pulls`.
_stub_pull() {
  local _ns="$1" _hd="$2" _ref="${5:-}" _host _ans
  [ "${3:-}" = pull ] && [ "${4:-}" = -q ] || { echo "pull without -q" >&2; return 1; }
  if [ -n "${STUB_PULL_ERR:-}" ]; then echo "$STUB_PULL_ERR" >&2; return 1; fi
  _host="${_ref%%/*}"
  _ans="$(''' + shlex.quote(sys.executable) + r''' -I -c '
import sys, tomli, urllib.request
hosts, host, ref = sys.argv[1:4]
with open(hosts + "/" + host + "/hosts.toml", "rb") as f:
    server = tomli.load(f)["server"]
digest = ref.split("@", 1)[1]
req = urllib.request.Request(server + "/v2/leerie-move/manifests/" + digest, method="HEAD")
with urllib.request.urlopen(req) as r:
    print(r.status, r.headers["Docker-Content-Digest"], r.headers["Content-Type"], r.headers["Content-Length"])
' "$_hd" "$_host" "$_ref" 2>&1)" || { echo "pull failed: $_ans" >&2; return 1; }
  echo "$_ns $_ref $_ans" >> "$_STUB_EXPORTS.pulls"
  case "$_ans" in "200 ${_ref#*@} "*) ;; *) echo "pull failed: $_ans" >&2; return 1 ;; esac
  echo "$_ns $_ref" >> "$_STUB_EXPORTS"
}
# containerd-rootless-setuptool.sh's `nsenter -- <cmd>` where RootlessKit
# runs (this host's own containerd, unrelated to the stub): runs <cmd> in
# place, as nsenter --no-fork does.
containerd-rootless-setuptool.sh() {
  [ "${1:-}" = nsenter ] && [ "${2:-}" = -- ] || return 1
  shift 2
  exec "$@"
}
# _stub_worker_root_base <tag> — 0 when <tag> is the worker-root base
# (`leerie-worker-root/<digest>:<v>`, DESIGN §6 *A repository image costs its own
# additions*). It is there from the start, as on a host that built it for an
# earlier repository image, unless `$STUB_NO_WORKER_ROOT_BASE` is 1: then
# only once a build of leerie's rootbase/Dockerfile ran (`_stub_build_done`);
# before, an inspect of it fails, as for an absent image.
_stub_worker_root_base() {
  case "$1" in
    leerie-worker-root:*|docker.io/library/leerie-worker-root:*) ;;
    leerie-worker-root/*|docker.io/leerie-worker-root/*) ;;
    *) return 1 ;;
  esac
  if [ "${STUB_NO_WORKER_ROOT_BASE:-0}" = 1 ] && [ ! -e "$_STUB_BUILT.rootbase" ]; then
    _STUB_WRB_ABSENT=1
  else
    _STUB_WRB_ABSENT=0
  fi
  return 0
}
_stub_image_inspect() {
  local _fmt="" _tag=""
  while [ $# -gt 0 ]; do
    case "$1" in
      -f) _fmt="${2:-}"; shift 2 || shift ;;
      inspect) shift ;;
      *) _tag="$1"; shift ;;
    esac
  done
  if _stub_worker_root_base "$_tag" && [ "$_STUB_WRB_ABSENT" = 1 ]; then
    return 2
  fi
  case "$_fmt" in
    *RepoDigests*)
      if [ "${NERDCTL_INSPECT_RC:-0}" = 0 ] || [ -e "$_STUB_BUILT" ]; then
        echo "${_tag%:*}@${STUB_REPO_DIGEST:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
      else
        return 1
      fi ;;
    # The base's blob sizes (`leerie_image_archive_bytes`), before *Config*, which
    # its template also names.
    *Manifest.Layers*) echo "${STUB_BASE_BLOB_SIZES:-1000 2000 300}" ;;
    *Image.Target*) echo "$STUB_MANIFEST_DESC" ;;
    *RootFS.Layers*)
      if [ "$_tag" = "${IMAGE_TAG:-}" ]; then echo '["sha256:b"]'
      elif _stub_worker_root_base "$_tag"; then echo '["sha256:b","sha256:r"]'
      else echo '["sha256:b","sha256:r","sha256:w"]'; fi ;;
    *Config*) echo '{"Entrypoint":["/e"],"Image":"'"$_tag"'"}' ;;
    *.Id*)
      if _stub_worker_root_base "$_tag"; then echo sha256:worker-root-base-id
      else echo "${STUB_BASE_ID:-sha256:base-id}"; fi ;;
    *) return 1 ;;
  esac
}
'''


def base_image_functions(launcher: str) -> str:
    """The launcher's base-image helpers, verbatim: `_BASE_IMAGE_INPUTS`,
    `_base_image_digest`, `_base_image_context`, `_base_image_choose`, and
    the key and locks it takes from them. They read the launch's snapshot
    (`$_code_snapshot`), scripts/leerie-source.sh and
    scripts/dockerfile-frontend.sh's constants."""
    return (extract_block(launcher, "# The base image's inputs:",
                          "# Resolve skip_repo_map preference.")
            + extract_block(launcher, "# The local base image's name, and",
                            "# --- choose and hold this launch's image"))


def base_image_key(checkout: Path = REPO_ROOT) -> str:
    """The input digest the launcher names its base image by, for the files
    of `checkout`, as this host's user."""
    r = subprocess.run(
        ["bash", "-c", 'set -euo pipefail\n_code_snapshot="$1"\n'
         '_leerie_host_dir=/nonexistent\n'
         + (REPO_ROOT / "scripts" / "dockerfile-frontend.sh").read_text()
         + (REPO_ROOT / "scripts" / "leerie-source.sh").read_text()
         + base_image_functions((REPO_ROOT / "leerie").read_text())
         + '\nprintf %s "$_base_image_key"', "x", str(checkout)],
        capture_output=True, text=True, timeout=60, check=True)
    return r.stdout


def repo_build_functions(launcher: str) -> str:
    """The launcher's repository-image build helpers, verbatim:
    `REPO_IMAGE_LAYOUT` and the helpers around it (`_repo_build_dir`,
    `_repo_image_digest`, `resolve_repo_image_tag`, `_repo_image_key`,
    `_check_repo_image`, `_repo_image_prepare`…): everything from the
    block's first comment up to `build_repo_image`. Before them, what the
    launcher's Dockerfile decision sets for one repository: the image's
    Dockerfile is USER_REPO's, so its context is that tree."""
    return ('_REPO_DF_ROOT="${USER_REPO:-}"\n'
            + extract_block(launcher, "# The repository image (DESIGN §6",
                            "# Build the repository image in its two builds"))


# A harness body that prints the Dockerfile the repository image builds
# after the launcher's per-repo block ran: the bytes this launch generated
# (`$_REPO_DF_GEN`, never written into the checkout — DESIGN §6½ *A
# generated Dockerfile is leerie's output, never the repository's*), else
# the repository's own `.leerie/Dockerfile`. Prints nothing when there is
# neither.
BUILT_DOCKERFILE = (
    'if [ -n "${_REPO_DF_GEN:-}" ]; then printf \'%s\\n\' "$_REPO_DF_GEN"; '
    'elif [ "${_REPO_DF_OWN:-false}" = true ]; then '
    'cat "$USER_REPO/.leerie/Dockerfile"; fi')
