"""Shared _extract_block helper for the per-repo image test harnesses.

Used by test_launcher_per_repo_image.py, test_fly_per_repo_image.py, and
test_build_repo_image.py, whose own copies were verified byte-identical
(AST-diff, body minus docstring). test_no_verify_push_env_seed.py and
test_resolve_log_file.py define their own distinct _extract_block and are
deliberately not consolidated here.
"""
from __future__ import annotations

import hashlib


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


def fly_repo_hash(dockerfile: bytes, context_sha: str = EMPTY_CONTEXT_SHA
                  ) -> str:
    """The 12 hex characters of a per-repo Fly tag: the sha256 of
    `<Dockerfile sha256>:<context sha256>` (`_set_fly_per_repo_image`)."""
    df = hashlib.sha256(dockerfile).hexdigest()
    return hashlib.sha256(f"{df}:{context_sha}".encode()).hexdigest()[:12]
NERDCTL_IMAGE_INSPECT_STUB = r'''
# The build is recorded in a file, as an image store would hold it: the
# launcher runs `nerdctl build` in a pipeline (its output through the
# terminal filter), so a shell variable the stub set there is gone.
_STUB_BUILT="${TMPDIR:-/tmp}/.leerie-stub-image-built.$$"
/usr/bin/rm -f "$_STUB_BUILT"
trap '/usr/bin/rm -f "$_STUB_BUILT"' EXIT
# Called with the build's arguments: a build given `-o type=oci,"dest=<d>",…`
# (the repository's own stage, `build_repo_image`) leaves an OCI layout of
# one image at <d>, as BuildKit's export does.
_stub_build_done() {
  : > "$_STUB_BUILT"
  local _o=""
  while [ $# -gt 0 ]; do
    case "$1" in -o) _o="${2:-}"; shift 2 || shift ;; *) shift ;; esac
  done
  case "$_o" in
    *dest=*)
      _o="${_o#*dest=}"; _o="${_o%%\",tar=false}"
      /usr/bin/mkdir -p "$_o"
      printf '{"manifests":[{"digest":"sha256:%s"}]}' \
        "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc" \
        > "$_o/index.json" ;;
  esac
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
  case "$_fmt" in
    *RepoDigests*)
      if [ "${NERDCTL_INSPECT_RC:-0}" = 0 ] || [ -e "$_STUB_BUILT" ]; then
        echo "${_tag%:*}@${STUB_REPO_DIGEST:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
      else
        return 1
      fi ;;
    # The base's blob sizes (`_base_archive_bytes`), before *Config*, which
    # its template also names.
    *Manifest.Layers*) echo "${STUB_BASE_BLOB_SIZES:-1000 2000 300}" ;;
    *RootFS.Layers*)
      if [ "$_tag" = "${IMAGE_TAG:-}" ]; then echo '["sha256:b"]'
      else echo '["sha256:b","sha256:w"]'; fi ;;
    *Config*) echo '{"Entrypoint":["/e"],"Image":"'"$_tag"'"}' ;;
    *.Id*) echo "${STUB_BASE_ID:-sha256:base-id}" ;;
    *) return 1 ;;
  esac
}
'''


def repo_build_functions(launcher: str) -> str:
    """The launcher's repository-image build helpers, verbatim:
    `REPO_IMAGE_LAYOUT` and the helpers around it (`_repo_build_dir`,
    `_repo_image_digest`, `resolve_repo_image_tag`, `_repo_image_key`,
    `_check_repo_image`, `_repo_image_prepare`…): everything from the
    block's first comment up to `build_repo_image`."""
    return extract_block(launcher, "# The repository image (DESIGN §6",
                         "# Build the repository image in its two builds")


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
