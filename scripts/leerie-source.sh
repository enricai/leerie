# shellcheck shell=bash
# What leerie's image is built from, one snapshot of it, and the digest an
# image of leerie's own is found by (DESIGN §6 *What leerie keeps is keyed on
# what it was made from*). A machine on Fly or EC2 runs the code baked into
# its image, so there the code is an input like the Dockerfile (§6½ *A remote
# image is found by what it is built from*). Sourced by the launcher,
# scripts/remote/build-push.sh and scripts/remote/ec2-ami.sh, which all key an
# image through here; it runs nothing. The sourcing script supplies
# remote_log.

# Every path the Dockerfile copies from its build context, and the Dockerfile.
# A remote build's context holds these and nothing else, so a file it copies
# that this list lacks fails the build instead of going stale.
LEERIE_SOURCE_PATHS=(Dockerfile requirements.txt orchestrator scripts prompts .claude-plugin)

# _snapshot_leerie_code SRC DEST — takes LEERIE_SOURCE_PATHS from the install
# SRC into DEST once: the leerie code a launch runs, and what its images are
# named by and built from (DESIGN §6 *A launch runs only the leerie code it
# started with*). Sets LEERIE_COMMIT to what DEST holds. One snapshot of one
# state of the install, by the install's shape:
# - a git checkout (SRC/.git exists) with nothing changed in those paths: `git
#   archive` of the commit HEAD names, read once; LEERIE_COMMIT is that commit. A
#   checkout an update rewrites meanwhile cannot tear it: the commit's
#   objects never change. Measured (review round 39, E3): `cp -pR` of the
#   working tree while `git checkout` flipped it gave 147 of 300 copies a
#   partial leerie.py, every one accepted.
# - a git checkout with edits there (a contributor's): the edits run, as they
#   always did on the next launch. They are hashed into a tree object through
#   a private index, twice; the two must agree, no git command may hold the
#   checkout's index lock before or after, and HEAD and the index's entries,
#   with the file status each records, must be the same before and after (a
#   checkout or pull rewrites them, even one that flips back), or
#   the checkout changed while it was read and the launch stops. That tree is archived, and
#   LEERIE_COMMIT is `<HEAD>-dirty.<tree>`: the record names exactly the code
#   that ran, and `git archive <tree>` in that checkout gives it back for as
#   long as git keeps the tree (no ref holds it, so `git gc` prunes it once
#   older than gc.pruneExpire, two weeks by default). The private indexes
#   live in DEST/.idx.*, removed with DEST by every exit and by the sweep.
# - not a git checkout (a plugin directory installed without git), or a
#   checkout git cannot read (git's safe.directory refusal of another user's
#   install; no commit): copied, then compared with the install as it stands
#   after the copy (`diff -r`); a difference means the install changed under
#   the copy, and the launch stops. LEERIE_COMMIT stays empty: there is no
#   commit. The copy-and-compare needs nothing of git, so it holds the same
#   one-state guarantee whatever git can read.
# shellcheck disable=SC2034  # LEERIE_COMMIT is read by the launcher
_snapshot_leerie_code() {
  local _src=$1 _dst=$2 _head="" _ref _short _tree _tree2 _idx _lock _git_state
  local _d _gerr
  LEERIE_COMMIT=""
  if [ -e "$_src/.git" ]; then
    # A checkout git cannot read (another user's, which git's safe.directory
    # check refuses; a damaged one; one with no commit) is not a moving
    # checkout: it is taken as a copy, below, with git's own reason.
    _head="$(git -C "$_src" rev-parse --verify -q 'HEAD^{commit}' \
               2>"$_dst/.git-err")" || _head=""
    if [ -z "$_head" ]; then
      _gerr=""
      IFS= read -r _gerr <"$_dst/.git-err" || true
      remote_log "git cannot read the leerie checkout at $_src (${_gerr:-HEAD names no commit}); taking it as a copy, with no commit recorded"
    fi
    rm -f "$_dst/.git-err"
  fi
  if [ -n "$_head" ]; then
    _ref=$_head
    _short="$(git -C "$_src" rev-parse --short "$_head")" || return 1
    if [ -n "$(git -C "$_src" --no-optional-locks status --porcelain \
                 --untracked-files=all -- "${LEERIE_SOURCE_PATHS[@]}")" ]; then
      _lock="$(git -C "$_src" rev-parse --path-format=absolute \
                 --git-path index.lock)" || return 1
      # Inside DEST, so whatever removes the snapshot (the EXIT traps, the
      # sweep of a SIGKILLed launch's cfg-<pid>-code-*) removes it too.
      _idx="$(mktemp -d "$_dst/.idx.XXXXXX")" || return 1
      _tree=""
      _tree2=""
      _git_state="$(_leerie_checkout_state "$_src" "${LEERIE_SOURCE_PATHS[@]}")" || _git_state=""
      if [ -n "$_git_state" ] && [ ! -e "$_lock" ]; then
        if ! _tree="$(_leerie_worktree_tree "$_src" "$_head" "$_idx/1" "${LEERIE_SOURCE_PATHS[@]}")" \
            || ! _tree2="$(_leerie_worktree_tree "$_src" "$_head" "$_idx/2" "${LEERIE_SOURCE_PATHS[@]}")"; then
          _tree=""
        fi
        if [ -e "$_lock" ] || [ "$_git_state" != \
             "$(_leerie_checkout_state "$_src" "${LEERIE_SOURCE_PATHS[@]}")" ]; then
          _tree=""
        fi
      fi
      rm -rf "$_idx"
      if [ -z "$_tree" ] || [ "$_tree" != "$_tree2" ]; then
        remote_log "the leerie checkout at $_src changed while this launch read it; launch again"
        return 1
      fi
      _ref=$_tree
      LEERIE_COMMIT="$_short-dirty.${_tree:0:12}"
    else
      LEERIE_COMMIT=$_short
    fi
    git -C "$_src" archive --format=tar "$_ref" -- "${LEERIE_SOURCE_PATHS[@]}" \
      | tar -xf - -C "$_dst" || return 1
  else
    for _d in "${LEERIE_SOURCE_PATHS[@]}"; do
      cp -pR "$_src/$_d" "$_dst/$_d" || return 1
    done
    for _d in "${LEERIE_SOURCE_PATHS[@]}"; do
      diff -r -q "$_src/$_d" "$_dst/$_d" >/dev/null 2>&1 || {
        remote_log "the leerie install at $_src changed while this launch copied it; launch again"
        return 1
      }
    done
  fi
  return 0
}
# _leerie_checkout_state SRC DIR... — HEAD and the index's entries for DIR...,
# with the file status each entry records (`--debug`: times, inode, size): a
# git command that changed the checkout while it was read (a checkout, a
# pull) changes one of them by the time it releases the index lock. The
# status is what shows a flip to another commit and back (A to B to A): the
# same HEAD and blob ids, but every file it wrote is a new one.
_leerie_checkout_state() {
  local _src=$1
  shift
  git -C "$_src" rev-parse --verify -q HEAD \
    && git -C "$_src" ls-files -s --debug -- "$@"
}
# _leerie_worktree_tree SRC HEAD INDEX DIR... — the tree object of HEAD with
# DIR... as they stand in SRC's working tree, built through the private index
# INDEX, never SRC's own; prints its id.
_leerie_worktree_tree() {
  local _src=$1 _head=$2 _index=$3
  shift 3
  GIT_INDEX_FILE="$_index" git -C "$_src" read-tree "$_head" \
    && GIT_INDEX_FILE="$_index" git -C "$_src" add -A -- "$@" \
    && GIT_INDEX_FILE="$_index" git -C "$_src" write-tree
}

# leerie_files_digest DIR [VALUE...] -- PATH... — the sha256, in hex, of what
# one of leerie's own images is built from: each VALUE the build is given,
# then every file of DIR's PATHs, sorted by path: its path, whether it is
# executable (COPY keeps that), its length and its bytes. Bytecode in a
# directory is left out: it is made from the rest. Returns 1 when a PATH is
# missing. The local images' names are of this form (the launcher's
# _base_image_digest), so another form builds every host's again.
leerie_files_digest() {
  python3 -I -S - "$@" <<'PY'
import hashlib, os, sys
top, *rest = sys.argv[1:]
cut = rest.index("--")
values, paths = rest[:cut], rest[cut + 1:]
files = []
for p in paths:
    full = os.path.join(top, p)
    if not os.path.isdir(full):
        files.append(p)
    for d, dirs, names in os.walk(full):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        files += [os.path.relpath(os.path.join(d, n), top)
                  for n in names if not n.endswith(".pyc")]
h = hashlib.sha256("\0".join(values).encode())
for rel in sorted(files):
    path = os.path.join(top, rel)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        sys.exit(f"leerie: cannot read {path}, which leerie's image is built from: {e.strerror}")
    h.update(f"\0{rel}\0{int(os.access(path, os.X_OK))}\0{len(data)}\0".encode() + data)
print(h.hexdigest())
PY
}

# leerie_source_key DIR — the source key: the digest of every file of DIR's
# LEERIE_SOURCE_PATHS, what a remote image is built from. DIR is a snapshot,
# never the checkout, where a file git ignores would change the key.
leerie_source_key() {
  leerie_files_digest "$1" -- "${LEERIE_SOURCE_PATHS[@]}"
}

# leerie_image_label DIR — the tag's label of leerie's own image built from
# the snapshot DIR: `<version>-<first 12 hex of its source key>`. The version
# is for a reader of the registry; the key decides.
leerie_image_label() {
  local _key _version
  _key="$(leerie_source_key "$1")" || return 1
  _version="$(awk -F'"' '/"version"/ {print $4; exit}' \
                "$1/.claude-plugin/plugin.json" 2>/dev/null || echo dev)"
  printf '%s-%s\n' "$_version" "${_key:0:12}"
}
