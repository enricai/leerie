"""Leerie's base is written into BuildKit's namespace once, by its own build
(DESIGN §6 *The base a repository's build reads is where BuildKit reads it,
with the base's id, or the launch stops*; #874).

BuildKit's image exporter records the base where its worker writes
(`default` on the standard rootless setup). The base build used to remove
that record with its export name, so the first repository build then copied
the base back there through a 2.4 GB archive (`nerdctl save` from `leerie`,
`nerdctl load` into `default`): 7.4 minutes of a new version's first launch
on a loaded host. The base build now keeps the record under the base's tag
(`leerie_export_keep`), and `ensure_base_in_worker_ns` finds it there.

The `nerdctl` stub is the process boundary, an image store per namespace
(`$STORE`: one `<ns> <name> <id>` line per image name): a build leaves its
export in the worker's namespace with the base's id, `save` writes the id
into the archive, `load` records it in the namespace loaded into, `tag`
names an image again with its id, `image rm` removes one name. Above it,
everything is the launcher's real code: the base-build block, then
`ensure_base_in_worker_ns`, as a launch that builds the base and then a
repository image runs them.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tests.conftest import BUILDCTL_STUB, FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import (BASE_IMAGE_GIVEN, extract_block,
                                            repo_build_functions)

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_ID = "sha256:" + "b" * 64

# Builtins and absolute paths only.
_STORE_NERDCTL = r'''
nerdctl() {
  echo "$*" >> "$NERDCTL_LOG"
  local ns="" cmd _a _last="" _o="" _t="" _prev="" _id
  if [ "${1:-}" = --namespace ]; then ns="$2"; shift 2; fi
  cmd="${1:-}"; shift || true
  for _a in "$@"; do _last="$_a"; done
  case "$cmd" in
    --hosts-dir)
      # `--hosts-dir <dir> pull -q <host:port>/leerie-move@<digest>`: the
      # store already holds the image whose manifest is <digest> (its id
      # here), so the pull names it in <ns> and fetches nothing.
      [ "${2:-}" = pull ] || return 1
      echo "$ns $_last ${_last#*@}" >> "$STORE"
      return 0 ;;
    build)
      for _a in "$@"; do
        [ "$_prev" = -o ] && _o="$_a"
        [ "$_prev" = -t ] && _t="$_a"
        _prev="$_a"
      done
      case "$_o" in type=image*) ;; *) return 1 ;; esac
      echo "default $_t $BASE_ID" >> "$STORE"
      return 0 ;;
    image)
      case "${1:-}" in
        rm)
          /usr/bin/grep -vxF -- "$ns $_last $(_stub_id "$ns" "$_last")" \
            "$STORE" > "$STORE.n" || true
          /usr/bin/mv -f "$STORE.n" "$STORE"
          return 0 ;;
        inspect)
          _id="$(_stub_id "$ns" "$_last")"
          [ -n "$_id" ] || return 1
          case "$*" in
            *Image.Target*) echo "application/vnd.oci.image.manifest.v1+json $_id 1234" ;;
            *--mode*) echo "1000 2000 300" ;;
            *) echo "$_id" ;;
          esac
          return 0 ;;
      esac
      return 1 ;;
    save)
      _id="$(_stub_id "$ns" "$_last")"
      [ -n "$_id" ] || return 1
      printf '%s %s\n' "$_last" "$_id" > "$2"
      return 0 ;;
    load)
      read -r _a _id < "$2" || return 1
      echo "$ns $_a $_id" >> "$STORE"
      return 0 ;;
    tag)
      _id="$(_stub_id "$ns" "$1")"
      [ -n "$_id" ] || return 1
      /usr/bin/grep -v -- "^$ns $2 " "$STORE" > "$STORE.n" || true
      /usr/bin/mv -f "$STORE.n" "$STORE"
      echo "$ns $2 $_id" >> "$STORE"
      return 0 ;;
    pull) return 0 ;;
  esac
  return 0
}
_stub_id() {
  local _n _m _i
  [ -f "$STORE" ] || return 0
  while read -r _n _m _i; do
    if [ "$_n" = "$1" ] && [ "$_m" = "$2" ]; then echo "$_i"; return 0; fi
  done < "$STORE"
}
'''


def _launcher() -> str:
    return (REPO_ROOT / "leerie").read_text()


def _launcher_fn(text: str, name: str) -> str:
    fn = text[text.index(f"\n{name}() {{") + 1:]
    return fn[:fn.index("\n}\n") + 3]


def _run(tmp_path: Path) -> tuple[subprocess.CompletedProcess, list[str],
                                  list[str]]:
    """The base-build block, then `ensure_base_in_worker_ns`, against a host
    whose BuildKit worker reads `default` and holds the frontend there.
    Returns the result, the nerdctl calls and the image store."""
    text = _launcher()
    host = tmp_path / "host"
    host.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    store = tmp_path / "store"
    (tmp_path / "tmp").mkdir()
    script = (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        + LOG_SH_SOURCE + FRONTEND_SH_SOURCE + BUILDCTL_STUB
        + 'remote_log() { echo "[leerie] $*" >&2; }\n'
        + _STORE_NERDCTL
        + f'NERDCTL_LOG="{tmp_path}/nerdctl.log"\n'
        + f'STORE="{store}"\n'
        + f'_leerie_host_dir="{host}"\n'
        + f'_leerie_image_lock="{host}/image.lock"\n'
        + f'_leerie_image_build_lock="{host}/image-build.lock"\n'
        + f'_leerie_image_copy_lock="{host}/image-copy.lock"\n'
        + 'echo "default $LEERIE_DOCKERFILE_FRONTEND sha256:frontend" '
          '>> "$STORE"\n'
        + "_code_snapshot_done() { :; }\n"
        + BASE_IMAGE_GIVEN
        + extract_block(text, "# --- build image if not present",
                        "# --- a repository image's build directory")
        + repo_build_functions(text)
        + _launcher_fn(text, "ensure_base_in_worker_ns")
        + "\nensure_base_in_worker_ns\n_repo_build_done\necho DONE\n")
    r = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "TMPDIR": str(tmp_path / "tmp"), "LEERIE_VERSION": "1.2.3",
             "IMAGE_TAG": "leerie:1.2.3", "BASE_ID": BASE_ID,
             # No rootless containerd here, whatever the host runs.
             "XDG_RUNTIME_DIR": str(tmp_path),
             "LEERIE_REPO": str(tmp_path), "LEERIE_STATE_HOST_DIR": str(state)})
    calls = (tmp_path / "nerdctl.log").read_text().splitlines()
    return r, calls, store.read_text().splitlines()


def test_a_launch_that_built_the_base_copies_none_into_buildkits_namespace(
        tmp_path):
    """The base is in `default` under its tag, with the base's id, from
    its own build: the export record kept, not copied back. The base's one
    move, into `leerie`, is a pull of its digest that writes no archive
    (#928); nothing is loaded into `default`, and no copy is announced. On
    the code before #874 the record was removed and the base saved again and
    loaded into `default` (two saves, a load into `default`); before #928 the
    move into `leerie` was a save and a load."""
    r, calls, store = _run(tmp_path)
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().endswith("DONE")
    # The base, with the base's id, in both namespaces; no export name left.
    assert sorted(line for line in store if "leerie:1.2.3" in line) == [
        f"default leerie:1.2.3 {BASE_ID}", f"leerie leerie:1.2.3 {BASE_ID}"]
    assert not [line for line in store if "leerie-export/" in line], store
    assert not [c for c in calls if " save " in f" {c} "], calls
    assert not [c for c in calls if " load " in f" {c} "], calls
    pulls = [c for c in calls if " pull " in f" {c} "]
    assert len(pulls) == 1 and pulls[0].startswith("--namespace leerie "), pulls
    assert pulls[0].endswith(f"/leerie-move@{BASE_ID}"), pulls
    assert "copying base image" not in r.stderr, r.stderr[-3000:]
