# shellcheck shell=bash
# The Dockerfile frontend every build leerie runs is given, as
# `--build-arg BUILDKIT_SYNTAX=$LEERIE_DOCKERFILE_FRONTEND` (DESIGN §6 *A
# repository's parser directives are its own build's; its frontend is
# leerie's*). BuildKit's Dockerfile frontend reads that argument before the
# file's `# syntax=` line, so a repository's file is built byte for byte by
# this frontend and never by one it names. `--no-cache` reaches BuildKit only
# as an option this frontend reads, so it holds only because leerie chose it.
# Also the containerd namespace leerie keeps its images in, and the checks
# that no BuildKit worker reads it (LEERIE_IMAGE_NS, leerie_buildkit_check).
# Sourced by the launcher and by scripts/remote/build-push.sh; it runs nothing.
#
# The digest is the multi-platform image index `docker/dockerfile:1` resolved
# to on 2026-11-03 (`nerdctl pull docker/dockerfile:1`, then
# `nerdctl image ls --digests`). To bump it, resolve the tag again the same
# way and replace the digest; keep `:1`, the release line whose grammar the
# launcher's context reading (_repo_image_dockerfile) follows. A bump
# changes the frontend of every build, leerie's base included, so it ships
# in a leerie release.
# shellcheck disable=SC2034  # read by the files that source this one
LEERIE_DOCKERFILE_FRONTEND="docker/dockerfile:1@sha256:4edf897a3ffa55b89f906fc8cc78afdb3f1834cc9c7083565e611a8a7d5fe99e"

# LEERIE_IMAGE_NS — the containerd namespace leerie keeps its images in and
# runs its containers in, which no BuildKit worker may read (DESIGN §6 *No
# build consumes what another build left in BuildKit*): a build resolves a
# name the registry refuses from the namespace its worker reads, so an image
# there is one any repository's Dockerfile reads by naming it. Every nerdctl
# command leerie runs on its own images and containers names it.
LEERIE_IMAGE_NS="leerie"

# LEERIE_REGISTRY_AUTH_CONFIG — the config.json of a repository build's
# Docker config (DESIGN §6 *A repository's build carries no operator
# credential*), which build_repo_image writes. buildctl reads its
# config with docker/cli's LoadDefaultConfigFile, which, for a config with
# no auth entry, credential store or helper (an empty directory, `{}`,
# `{"credsStore":""}`, `{"auths":{}}`), takes the platform's default
# credential helper when it is on PATH (docker-credential-secretservice or
# -pass, holding the operator's `docker login`): the build then pulled with
# the operator's credential (review round 38, isolation X1; measured). One
# entry with no credential, for a name no registry can have, does not.
LEERIE_REGISTRY_AUTH_CONFIG='{"auths":{"leerie.invalid":{}}}'

# The BuildKit daemon leerie's builds run on and the containerd namespaces
# its workers read (space-separated), set by leerie_buildkit_resolve; and
# why leerie_buildkit_check or leerie_sweep_worker_images refused.
LEERIE_BUILDKIT_HOST=""
LEERIE_BUILDKIT_WORKER_NS=""
LEERIE_BUILDKIT_REFUSAL=""
# Why leerie_buildkit_resolve failed: the daemons it asked and buildctl's
# last error, or what the daemon that answered lacked.
LEERIE_BUILDKIT_RESOLVE_ERROR=""

# _leerie_on_buildkit_side <cmd> [args...] — runs <cmd> where nerdctl runs
# buildctl: on this host, or as root in Colima's VM on macOS, whose nerdctl
# is a shim into the VM. On Darwin the args MUST be forwarded as separate
# words, not as one `printf '%q'` string: `colima ssh --` passes what follows
# straight to `limactl shell <id> <argv...>` as an argv slice (no shell join),
# so a single reconstructed string becomes the name of one program to exec and
# dies "command not found" (exit 127) — observed resolving every buildkitd
# socket. This mirrors runtime-install.sh's `colima ssh -- sudo …`.
_leerie_on_buildkit_side() {
  if [ "$(uname -s)" = "Darwin" ]; then
    colima ssh -- sudo "$@"
  else
    "$@"
  fi
}

# (image.lock, the file the launcher passes for the sweep and the frontend
# pull, is the worker-namespace lock; per-step locks are keyed to their subject.)
# leerie_lock <file> <what> [mode] — takes an exclusive lock on <file> for this
# launch and returns once it holds it, with the holder's PID in
# LEERIE_LOCK_HOLDER for leerie_unlock (DESIGN §6 *A host-wide image step
# runs once, under a lock of its step and subject*); <what> names, in the one line logged while
# it waits, what another launch is doing. An empty <file> takes no lock
# (LEERIE_LOCK_HOLDER empty): the launcher always names one, a harness that
# runs a block of its text may not. The lock is held by a python3 process,
# not by a descriptor of this shell's: every program the shell starts would
# inherit that descriptor, and one that outlives the step (Colima's SSH
# ControlMaster keeps what it inherited) would hold the lock for good. The
# holder lets go when it is killed (leerie_unlock) or within half a second
# of this launch's end, however it ends. Returns 1 when the holder cannot
# start or dies before it holds the lock. [mode]: empty, an exclusive lock;
# `shared`, a shared one (a launch's hold on its version's images, DESIGN
# §6 *An image no launch can use any more is removed by leerie*); `try`, an
# exclusive one taken without waiting, returning 1 at once (and logging
# nothing) when another holds the file.
LEERIE_LOCK_HOLDER=""
_LEERIE_LOCK_PY='
import fcntl, os, signal, sys, time
path, ready, owner = sys.argv[1], sys.argv[2], int(sys.argv[3])
mode = sys.argv[4] if len(sys.argv) > 4 else ""
signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
def alive():
    try:
        os.kill(owner, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True
fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
while True:
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if mode == "shared" else fcntl.LOCK_EX)
                    | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if mode == "try" or not alive():
            sys.exit(0)
        time.sleep(0.2)
with open(ready, "w") as f:
    f.write("held\n")
while alive():
    time.sleep(0.5)
'
leerie_lock() {
  local _f="${1:-}" _what="${2:-another launch}" _mode="${3:-}" _r _n=0
  LEERIE_LOCK_HOLDER=""
  [ -n "$_f" ] || return 0
  mkdir -p "${_f%/*}" || return 1
  _r="$_f.ready.$$.$RANDOM"
  rm -f "$_r"
  python3 -I -S -c "$_LEERIE_LOCK_PY" "$_f" "$_r" "$$" "$_mode" \
    </dev/null >/dev/null 2>&1 &
  LEERIE_LOCK_HOLDER=$!
  while [ ! -e "$_r" ]; do
    if ! kill -0 "$LEERIE_LOCK_HOLDER" 2>/dev/null; then
      LEERIE_LOCK_HOLDER=""
      rm -f "$_r"
      return 1
    fi
    _n=$((_n + 1))
    if [ "$_n" -eq 20 ] && [ "$_mode" != "try" ]; then
      if command -v remote_log >/dev/null 2>&1; then
        remote_log "waiting for $_what..."
      else
        echo "waiting for $_what..." >&2
      fi
    fi
    sleep 0.1
  done
  rm -f "$_r"
  return 0
}

# leerie_unlock <holder> — lets go of the lock leerie_lock took (its
# LEERIE_LOCK_HOLDER); nothing for an empty one.
leerie_unlock() {
  [ -n "${1:-}" ] || return 0
  kill "$1" 2>/dev/null || true
  wait "$1" 2>/dev/null || true
  return 0
}

# leerie_containerd_config — prints the config file the containerd nerdctl
# talks to reads on this host: $XDG_CONFIG_HOME/containerd/config.toml
# for rootless containerd (containerd-rootless.sh binds that directory
# over /etc/containerd), /etc/containerd/config.toml as root. Prints
# nothing on macOS, where containerd runs in Colima's VM (not measured).
leerie_containerd_config() {
  [ "$(uname -s)" = "Darwin" ] && return 0
  if [ "$(id -u)" = "0" ]; then
    printf '%s\n' /etc/containerd/config.toml
  else
    printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/containerd/config.toml"
  fi
}

# leerie_content_sharing_check — returns 0 when the file
# leerie_containerd_config names sets content_sharing_policy = "isolated"
# (or no file is named); else 1, with what to do in
# LEERIE_CONTENT_SHARING_HINT (DESIGN §6 *No build consumes what another
# build left in BuildKit*, *The content store*). It reads the file, not the
# daemon: a daemon not restarted since the file changed passes. Never
# edits the file or restarts containerd, whose restart stops every running
# container.
LEERIE_CONTENT_SHARING_HINT=""
leerie_content_sharing_check() {
  local _cfg _l _re='^[[:space:]]*content_sharing_policy[[:space:]]*=[[:space:]]*["'"'"']isolated["'"'"']'
  local _restart='systemctl --user restart containerd'
  LEERIE_CONTENT_SHARING_HINT=""
  _cfg="$(leerie_containerd_config)"
  [ -n "$_cfg" ] || return 0
  if [ -f "$_cfg" ]; then
    while IFS= read -r _l || [ -n "$_l" ]; do
      [[ "$_l" =~ $_re ]] && return 0
    done < "$_cfg"
  fi
  [ "$(id -u)" = "0" ] && _restart='systemctl restart containerd'
  LEERIE_CONTENT_SHARING_HINT="containerd shares stored content across its namespaces (no content_sharing_policy = \"isolated\" in $_cfg), so a repository's build that names an image of leerie's by its digest can read it (DESIGN §6 *No build consumes what another build left in BuildKit*). To close it, add to $_cfg (into its [plugins.\"io.containerd.metadata.v1.bolt\"] table if it has one): [plugins.\"io.containerd.metadata.v1.bolt\"] content_sharing_policy = \"isolated\" -- then, when no leerie run or other container is running, $_restart (it stops every running container)"
  return 1
}

# leerie_buildkit_resolve — finds the BuildKit daemon that `nerdctl
# --namespace $LEERIE_IMAGE_NS build` uses, as nerdctl 2.3.5 finds it:
# $BUILDKIT_HOST, else the first of buildkit-<namespace>, buildkit-default
# and buildkit under the runtime directory ($XDG_RUNTIME_DIR rootless, /run
# as root and in Colima's VM) whose `buildctl debug workers` succeeds. Sets
# LEERIE_BUILDKIT_HOST to it and LEERIE_BUILDKIT_WORKER_NS to the
# namespaces its containerd workers read, from each worker's
# org.mobyproject.buildkit.worker.containerd.namespace label. Returns 1 when
# no daemon answers, or the one that does has no containerd worker or a
# label that is not a containerd namespace name. Asks once per process.
leerie_buildkit_resolve() {
  [ -n "$LEERIE_BUILDKIT_HOST" ] && return 0
  local _d _a _out _w _c=() _err=""
  LEERIE_BUILDKIT_RESOLVE_ERROR=""
  if [ -n "${BUILDKIT_HOST:-}" ]; then
    _c=("$BUILDKIT_HOST")
  else
    if [ "$(uname -s)" = "Darwin" ] || [ "$(id -u)" = "0" ]; then
      _d=/run
    else
      _d="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
    fi
    _c=("unix://$_d/buildkit-$LEERIE_IMAGE_NS/buildkitd.sock"
        "unix://$_d/buildkit-default/buildkitd.sock"
        "unix://$_d/buildkit/buildkitd.sock")
  fi
  for _a in "${_c[@]}"; do
    # Its error kept for the refusal: the last line buildctl wrote.
    if ! _out="$(_leerie_on_buildkit_side buildctl --addr "$_a" debug workers \
                   --format '{{json .}}' 2>&1)"; then
      _err="${_out##*$'\n'}"
      continue
    fi
    # The first daemon that answers is nerdctl's, whatever its workers.
    _w="$(printf '%s' "$_out" | python3 -I -S -c '
import json, re, sys
# The one JSON line the json format prints; a warning buildctl wrote
# to stderr with it is passed over.
ws = None
for line in sys.stdin.read().splitlines():
    try:
        ws = json.loads(line)
        break
    except ValueError:
        continue
if not isinstance(ws, list):
    sys.exit(1)
out = []
for w in ws:
    labels = w.get("labels") if isinstance(w, dict) else None
    if not isinstance(labels, dict):
        continue
    ns = labels.get("org.mobyproject.buildkit.worker.containerd.namespace")
    if ns is None:
        continue
    if not isinstance(ns, str) or not re.fullmatch(
            r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", ns):
        sys.exit(1)
    if ns not in out:
        out.append(ns)
print(" ".join(out))
')" || { LEERIE_BUILDKIT_RESOLVE_ERROR="the BuildKit daemon at $_a answered, but its workers are not containerd workers with a readable namespace"; return 1; }
    [ -n "$_w" ] || { LEERIE_BUILDKIT_RESOLVE_ERROR="the BuildKit daemon at $_a has no containerd worker"; return 1; }
    LEERIE_BUILDKIT_HOST="$_a"
    LEERIE_BUILDKIT_WORKER_NS="$_w"
    return 0
  done
  LEERIE_BUILDKIT_RESOLVE_ERROR="no BuildKit daemon answered at ${_c[*]}${_err:+ (buildctl: $_err)}; start buildkitd (rootless: containerd-rootless-setuptool.sh install-buildkit-containerd, then systemctl --user start buildkit), or set BUILDKIT_HOST to its address"
  return 1
}

# leerie_buildkit_check — returns 0 when leerie_buildkit_resolve found the
# daemon and none of its workers reads $LEERIE_IMAGE_NS; else 1, with the
# reason in LEERIE_BUILDKIT_REFUSAL. Every build of a repository image is
# preceded by it and runs on $LEERIE_BUILDKIT_HOST: leerie does not build
# one where it cannot tell which images the build can name.
leerie_buildkit_check() {
  local _w
  LEERIE_BUILDKIT_REFUSAL=""
  if ! leerie_buildkit_resolve; then
    LEERIE_BUILDKIT_REFUSAL="could not ask BuildKit which containerd namespace its worker reads (buildctl debug workers): $LEERIE_BUILDKIT_RESOLVE_ERROR. Leerie builds a repository's image only where it can tell which images the build can name (DESIGN §6 *No build consumes what another build left in BuildKit*)"
    return 1
  fi
  for _w in $LEERIE_BUILDKIT_WORKER_NS; do
    if [ "$_w" = "$LEERIE_IMAGE_NS" ]; then
      LEERIE_BUILDKIT_REFUSAL="BuildKit's worker at $LEERIE_BUILDKIT_HOST reads the containerd namespace $LEERIE_IMAGE_NS, where leerie keeps its images, so a repository's build could read any of them by name; give buildkitd another --containerd-worker-namespace (DESIGN §6 *No build consumes what another build left in BuildKit*)"
      return 1
    fi
  done
  return 0
}

# leerie_sweep_worker_images [<host dir>] — with <host dir>, first removes
# from every namespace in LEERIE_BUILDKIT_WORKER_NS each build export a dead
# launch left (_leerie_sweep_exports; never one whose lock a live launch
# holds). Then removes, from every such namespace, each image named leerie-repo/… (leerie's name
# for a repository image, and nothing else; an earlier leerie tagged them
# in nerdctl's namespace) that no container uses: `nerdctl image rm`, never
# forced. Returns 1, with the reason in LEERIE_BUILDKIT_REFUSAL, when one is
# left, or when a namespace's images cannot be listed. The reason names
# each container that holds a left image (`nerdctl ps -a`), its state, and
# what ends it: a running one's run (`leerie stop <run-id>`, or its end),
# and a container that is no longer running is removed with `nerdctl rm`:
# nerdctl's `--rm` is its client's, so a container whose client died stays
# (review round 38, execution X1). Needs leerie_buildkit_resolve first.
leerie_sweep_worker_images() {
  local _w _n _out _left="" _ps _id _img _st _holders _c
  LEERIE_BUILDKIT_REFUSAL=""
  for _w in $LEERIE_BUILDKIT_WORKER_NS; do
    _leerie_sweep_exports "${1:-}" "$_w"
    _out="$(nerdctl --namespace "$_w" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null)" \
      || { LEERIE_BUILDKIT_REFUSAL="could not list the images in $_w, the containerd namespace BuildKit's worker reads"; return 1; }
    while IFS= read -r _n; do
      case "$_n" in
        leerie-repo/*|docker.io/leerie-repo/*)
          nerdctl --namespace "$_w" image rm "$_n" >/dev/null 2>&1 || true ;;
      esac
    done <<EOF_IMAGES
$_out
EOF_IMAGES
    _out="$(nerdctl --namespace "$_w" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null)" \
      || { LEERIE_BUILDKIT_REFUSAL="could not list the images in $_w, the containerd namespace BuildKit's worker reads"; return 1; }
    while IFS= read -r _n; do
      case "$_n" in
        leerie-repo/*|docker.io/leerie-repo/*) _left="$_left $_n" ;;
      esac
    done <<EOF_IMAGES
$_out
EOF_IMAGES
    if [ -n "$_left" ]; then
      _ps="$(nerdctl --namespace "$_w" ps -a --format '{{.ID}}|{{.Image}}|{{.Status}}' 2>/dev/null)" || _ps=""
      _holders=""
      while IFS='|' read -r _id _img _st; do
        [ -n "$_id" ] || continue
        for _c in $_left; do
          case "$_img" in
            "$_c"|"docker.io/$_c"|"${_c#docker.io/}") ;;
            *) continue ;;
          esac
          case "$_st" in
            Up*) _holders="$_holders; container $_id ($_st) runs $_c: end its run (leerie stop <run-id>) or let it end" ;;
            *) _holders="$_holders; container $_id ($_st) holds $_c: remove it with: nerdctl --namespace $_w rm $_id" ;;
          esac
        done
      done <<EOF_PS
$_ps
EOF_PS
      [ -n "$_holders" ] || _holders="; no container in $_w names it (nerdctl --namespace $_w ps -a)"
      LEERIE_BUILDKIT_REFUSAL="the containerd namespace BuildKit's worker reads ($_w) still holds an image an earlier leerie built for a repository:$_left. A repository's build could read it by name, and nerdctl removes it only when no container holds it$_holders. Then launch again (DESIGN §6 *No build consumes what another build left in BuildKit*)"
      return 1
    fi
  done
  return 0
}

# _leerie_version_older <a> <b> — returns 0 when <a> and <b> are both
# versions of dot-separated numbers (each 1-9 digits) and <a> is the older;
# else 1, so a tag that is not such a version is never older than anything.
# A missing part counts as 0.
_leerie_version_older() {
  local _a="${1:-}" _b="${2:-}" _x _y _re='^[0-9]{1,9}([.][0-9]{1,9})*$'
  [[ "$_a" =~ $_re ]] && [[ "$_b" =~ $_re ]] || return 1
  while [ -n "$_a" ] || [ -n "$_b" ]; do
    _x="${_a%%.*}" _y="${_b%%.*}"
    _x=$((10#${_x:-0})) _y=$((10#${_y:-0}))
    [ "$_x" -lt "$_y" ] && return 0
    [ "$_x" -gt "$_y" ] && return 1
    case "$_a" in *.*) _a="${_a#*.}" ;; *) _a="" ;; esac
    case "$_b" in *.*) _b="${_b#*.}" ;; *) _b="" ;; esac
  done
  return 1
}

# _leerie_base_named <name> <repository> — returns 0 when <name>
# (`<repository>:<tag>`, as `nerdctl images` lists it) is a base of leerie's
# under <repository>: `<repository>/<input digest>:<v>`, the digest exactly the
# 12 hex characters the launcher names it by (_base_image_digest), or
# `<repository>:<v>` from a leerie before #1258; with or without the
# `docker.io/` (`docker.io/library/` for the second) nerdctl may show. Any
# other name under `<repository>/` is the operator's, never leerie's.
_leerie_base_named() {
  local _h='[0-9a-f]'
  _h="$_h$_h$_h$_h"
  _h="$_h$_h$_h"
  # shellcheck disable=SC2254  # the digest is matched as the pattern it is
  case "${1%:*}" in
    "$2"|"docker.io/library/$2") return 0 ;;
    "$2"/$_h|"docker.io/$2"/$_h) return 0 ;;
  esac
  return 1
}

# _leerie_own_image <name> — returns 0 when <name> (`<repository>:<tag>`,
# as `nerdctl images` lists it) is one leerie makes in $LEERIE_IMAGE_NS: its
# base (_leerie_base_named) or a repository image `leerie-repo/…:<v>`, with or
# without the `docker.io/` nerdctl may show.
_leerie_own_image() {
  case "${1%:*}" in
    leerie-repo/?*|docker.io/leerie-repo/?*) return 0 ;;
  esac
  _leerie_base_named "$1" leerie
}

# _leerie_own_base <name> — returns 0 when <name> (`<repository>:<tag>`) is
# leerie's base or its worker-root base (`leerie-worker-root`), as
# _leerie_base_named reads a name: the only names leerie puts in a namespace
# BuildKit's workers read (ensure_base_in_worker_ns, ensure_worker_root_base),
# which the operator's own images share.
_leerie_own_base() {
  _leerie_base_named "$1" leerie || _leerie_base_named "$1" leerie-worker-root
}

# leerie_reap_old_images <hold dir> [worker] — removes every image of
# leerie's own whose tag is a version older than that of the base this launch
# runs on, $IMAGE_TAG's (_leerie_version_older), and nothing else (DESIGN §6
# *An image no launch can use any more is removed by leerie*). Without
# `worker`, from $LEERIE_IMAGE_NS, the names _leerie_own_image accepts; with
# it, from each namespace in $LEERIE_BUILDKIT_WORKER_NS (set by
# leerie_buildkit_resolve, which this never calls) but $LEERIE_IMAGE_NS, the
# base's copies and its worker-root bases only (_leerie_own_base). A
# version's images are removed only while this launch holds <hold
# dir>/<version>.lock exclusively, taken without waiting (leerie_lock … try):
# a launch of that version holds it shared from before its first image check
# to its end, and its images are then left alone. Under the hold each name
# listed is looked up again (`nerdctl image inspect`): one another launch's
# reaper removed since the listing is neither removed nor kept. `nerdctl
# image rm`, never forced: containerd refuses an image a container uses, and
# a refusal keeps the image. Logs each name removed with the size `nerdctl
# images` lists, each kept, and each version a launch holds. Returns 0
# always: a listing that fails leaves that namespace's images for a later
# launch. Needs remote_log.
leerie_reap_old_images() {
  local _dir="${1:-}" _where="${2:-}" _nss _ns _out _n _size _t _e
  local _tags="" _cands="" _removed="" _kept=""
  [ -n "$_dir" ] || return 0
  _nss="$LEERIE_IMAGE_NS"
  [ "$_where" != worker ] || _nss="$LEERIE_BUILDKIT_WORKER_NS"
  for _ns in $_nss; do
    [ "$_where" != worker ] || [ "$_ns" != "$LEERIE_IMAGE_NS" ] || continue
    _out="$(nerdctl --namespace "$_ns" images \
              --format '{{.Repository}}:{{.Tag}}|{{.Size}}' 2>/dev/null)" || {
      remote_log "warning: could not list the images in $_ns; older leerie versions' images there stay until a later launch"
      continue
    }
    while IFS='|' read -r _n _size; do
      if [ "$_where" = worker ]; then
        _leerie_own_base "$_n" || continue
      else
        _leerie_own_image "$_n" || continue
      fi
      _leerie_version_older "${_n##*:}" "${IMAGE_TAG##*:}" || continue
      _cands="$_cands$_ns|$_n|$_size
"
      case " $_tags " in *" ${_n##*:} "*) ;; *) _tags="$_tags ${_n##*:}" ;; esac
    done <<EOF_IMAGES
$_out
EOF_IMAGES
  done
  for _t in $_tags; do
    if ! leerie_lock "$_dir/$_t.lock" "" try; then
      remote_log "kept leerie $_t's images: a launch of leerie $_t is using them"
      continue
    fi
    while IFS='|' read -r _ns _n _size; do
      if [ -z "$_n" ] || [ "${_n##*:}" != "$_t" ]; then continue; fi
      # Listed before the hold: another launch's reaper, holding it first,
      # may have removed it since. Under the hold none can, so a name gone
      # now is neither removed here nor kept.
      nerdctl --namespace "$_ns" image inspect "$_n" >/dev/null 2>&1 || continue
      _e="$_n"
      [ "$_ns" = "$LEERIE_IMAGE_NS" ] || _e="$_n in $_ns"
      if nerdctl --namespace "$_ns" image rm "$_n" >/dev/null 2>&1; then
        _removed="$_removed, $_e (${_size:-size unknown})"
      else
        _kept="$_kept, $_e"
      fi
    done <<EOF_CANDS
$_cands
EOF_CANDS
    leerie_unlock "$LEERIE_LOCK_HOLDER"
  done
  [ -z "$_removed" ] || remote_log "removed images of older leerie versions: ${_removed#, }"
  [ -z "$_kept" ] || remote_log "kept images of older leerie versions a container still uses: ${_kept#, }"
  return 0
}

# leerie_frontend_in_worker_ns — returns 0 when BuildKit's worker namespaces
# are known and every one already holds $LEERIE_DOCKERFILE_FRONTEND, else 1.
# Read without a lock, so a launch whose frontend is present takes no lock to
# learn it; ensure_frontend_in_worker_ns, called under image.lock, checks
# each namespace again before it pulls (DESIGN §6 *A host-wide image step
# runs once, under a lock of its step and subject*).
leerie_frontend_in_worker_ns() {
  local _w
  leerie_buildkit_resolve || return 1
  for _w in $LEERIE_BUILDKIT_WORKER_NS; do
    nerdctl --namespace "$_w" image inspect "$LEERIE_DOCKERFILE_FRONTEND" \
      >/dev/null 2>&1 || return 1
  done
  return 0
}

# ensure_frontend_in_worker_ns — pulls the pinned frontend into each
# containerd namespace BuildKit's workers read (leerie_buildkit_resolve),
# where an image outlives a prune of BuildKit's cache: a later build then
# needs no network for its frontend, while a frontend BuildKit pulled itself
# is gone after a prune (measured; DESIGN §6 *Residuals*). With the
# operator's Docker config: the frontend is leerie's choice, not a
# repository's. Best-effort: without it BuildKit resolves the frontend
# itself, as it did a `# syntax=` line's. Needs remote_log.
ensure_frontend_in_worker_ns() {
  local _w
  if ! leerie_buildkit_resolve; then
    remote_log "warning: could not ask BuildKit which containerd namespace its worker reads; BuildKit will fetch the Dockerfile frontend itself"
    return 0
  fi
  for _w in $LEERIE_BUILDKIT_WORKER_NS; do
    if nerdctl --namespace "$_w" image inspect "$LEERIE_DOCKERFILE_FRONTEND" \
         >/dev/null 2>&1; then
      continue
    fi
    if ! nerdctl --namespace "$_w" pull -q "$LEERIE_DOCKERFILE_FRONTEND" \
         >/dev/null 2>&1; then
      remote_log "warning: could not pull the Dockerfile frontend into $_w, the namespace BuildKit's worker reads; BuildKit will fetch it itself"
    fi
  done
  return 0
}

# leerie_prune_cache_mounts <ns> — removes from the daemon at
# $LEERIE_BUILDKIT_HOST the cache-mount records a build given
# BUILDKIT_CACHE_MOUNT_NS=<ns> left: their description names the mount's id,
# which the pinned frontend prefixes with `<ns>/` (`buildctl prune --filter
# 'type==exec.cachemount,description~="<ns>/"'`; measured 2026-11-03,
# BuildKit 0.31.2: it removed that build's record and no other). No later
# build can name <ns>, so the records are dead once the build ends, and
# BuildKit's own collection did not reclaim them (review round 37,
# execution E4: 13 builds left 838 MB). Returns 1 when the daemon is not
# known or the prune fails; the records are then left to BuildKit's
# collection.
leerie_prune_cache_mounts() {
  [ -n "$LEERIE_BUILDKIT_HOST" ] && [ -n "${1:-}" ] || return 1
  _leerie_on_buildkit_side buildctl --addr "$LEERIE_BUILDKIT_HOST" prune \
    --filter "type==exec.cachemount,description~=\"$1/\"" >/dev/null 2>&1
}

# leerie_cache_mount_ns — prints a fresh cache-mount namespace,
# `leerie-<32 hex>` from 16 bytes of /dev/urandom, for one build's
# `--build-arg BUILDKIT_CACHE_MOUNT_NS=` (DESIGN §6 *No build consumes what
# another build left in BuildKit*). The pinned frontend puts it in front of
# every cache mount's id, so no two builds share a mount even while both run:
# `--no-cache` empties a mount only when its build's steps are loaded, and a
# build running alongside is handed the live one. Returns 1, printing
# nothing, unless it read all 16 bytes: an empty value would be one namespace
# shared by every build, so a caller assigns it first and fails the build.
leerie_cache_mount_ns() {
  local _r
  _r="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')" || return 1
  case "$_r" in
    *[!0-9a-f]*) return 1 ;;
  esac
  [ "${#_r}" -eq 32 ] || return 1
  printf 'leerie-%s\n' "$_r"
}

# A build's result is an image the moment BuildKit writes it (DESIGN §6 *A
# build's result is an image the moment BuildKit writes it, so its export
# outlives BuildKit's hour*). BuildKit holds an export's manifest only under
# a lease that expires an hour after the export starts; an exporter that
# streams the image (docker, oci) reads that manifest again during the
# stream, so an export past the hour lost it to containerd's garbage
# collection ("failed to get reader: content digest …: not found", #728).
# The image exporter records the result as an image — a root that never
# expires — in the call that writes the manifest, and leerie moves it out
# afterwards, with no time limit.
#
# One build's export: LEERIE_EXPORT_NAME, docker.io/leerie-export/<32 hex
# from a CSPRNG>:build (fully qualified: BuildKit's exporter stores a name as
# given, nerdctl's save and rmi add docker.io/), the last one this shell
# began. Every export the shell holds is a line of LEERIE_EXPORTS_HELD,
# "<lock holder> <name> <lock file>" ("-" for no lock; the file last, as a
# host directory may hold a space): the lock, <host dir>/image-exports/<hex>.lock,
# is held from before the build until the name is removed
# (leerie_export_end), so the sweep (leerie_sweep_worker_images) removes a
# name only when its launch is gone. A repository image's first export is
# held through its second build, which reads it in place (DESIGN §6 *An
# image the store holds is read where it is*).
LEERIE_EXPORT_NAME=""
LEERIE_EXPORT_REF=""
LEERIE_EXPORTS_HELD=""
LEERIE_EXPORT_ERROR=""
# The bytes an archive holds besides its blobs: its headers, index and
# manifests.
IMAGE_ARCHIVE_SLACK_BYTES=1048576

# leerie_export_begin [<host dir>] — draws the export name and, given a host
# directory, takes its lock, adding it to the exports this shell holds.
# Returns 1, with the reason in LEERIE_EXPORT_ERROR, when either fails. With
# no host directory it takes no lock, as the per-repo block takes no build
# lock and keeps no record then: a caller that defines none runs no export
# sweep either.
leerie_export_begin() {
  local _r
  LEERIE_EXPORT_ERROR=""
  _r="$(leerie_cache_mount_ns)" \
    || { LEERIE_EXPORT_ERROR="could not draw a name for the build's export"; return 1; }
  _r="${_r#leerie-}"
  if [ -z "${1:-}" ]; then
    LEERIE_EXPORT_NAME="docker.io/leerie-export/$_r:build"
    LEERIE_EXPORTS_HELD="$LEERIE_EXPORTS_HELD- $LEERIE_EXPORT_NAME -
"
    return 0
  fi
  leerie_lock "$1/image-exports/$_r.lock" "" \
    || { LEERIE_EXPORT_ERROR="could not take the build's export lock ($1/image-exports/$_r.lock)"; return 1; }
  LEERIE_EXPORT_NAME="docker.io/leerie-export/$_r:build"
  LEERIE_EXPORTS_HELD="$LEERIE_EXPORTS_HELD$LEERIE_LOCK_HOLDER $LEERIE_EXPORT_NAME $1/image-exports/$_r.lock
"
}

# _leerie_export_ns <name> — the namespace in LEERIE_BUILDKIT_WORKER_NS that
# holds the image <name>; returns 1 when none does.
_leerie_export_ns() {
  local _w
  for _w in $LEERIE_BUILDKIT_WORKER_NS; do
    if nerdctl --namespace "$_w" image inspect -f '{{.Id}}' "$1" >/dev/null 2>&1; then
      printf '%s\n' "$_w"
      return 0
    fi
  done
  return 1
}

# leerie_image_archive_bytes <ns> <ref> — the bytes `nerdctl save` writes for
# <ref> in <ns>, near enough: its manifest's layers and configuration, plus
# IMAGE_ARCHIVE_SLACK_BYTES. Prints nothing and returns 1 when the sizes
# cannot be read.
leerie_image_archive_bytes() {
  local _ns="$1" _sizes _n _sum=0
  _sizes="$(nerdctl --namespace "$_ns" image inspect --mode native \
              -f '{{range .Manifest.Layers}}{{.Size}} {{end}}{{.Manifest.Config.Size}}' \
              "$2" 2>/dev/null)" || return 1
  [ -n "$_sizes" ] || return 1
  for _n in $_sizes; do
    # Digits only: bash arithmetic evaluates what it is given (`1+1`,
    # `a[$(…)]`), and this is nerdctl's output.
    case "$_n" in ''|*[!0-9]*) return 1 ;; esac
    _sum=$((_sum + _n))
  done
  echo "$((_sum + IMAGE_ARCHIVE_SLACK_BYTES))"
}

# leerie_free_bytes <dir> — the bytes free to the launcher on <dir>'s disk, as
# `df -Pk` reports them; prints nothing and returns 1 when it cannot say.
leerie_free_bytes() {
  local _kb
  _kb="$(df -Pk "$1" 2>/dev/null | awk 'NR == 2 { print $4 }')" || return 1
  case "$_kb" in ''|*[!0-9]*) return 1 ;; esac
  echo "$((_kb * 1024))"
}

# Moving an image between two of the host's namespaces costs the layers the
# namespace moved into lacks (DESIGN §6 *Moving an image between namespaces
# costs the layers that namespace lacks*). containerd keeps one content store
# for every namespace, and a writer opened in a namespace for a digest the
# store already holds in a namespace whose content is shareable (every one
# under containerd's default `shared` policy; under `isolated`, one labeled
# containerd.io/namespace.shareable=true) commits it there without reading a
# byte. A pull opens such a writer for every blob it walks
# and fetches none that exists; `save`/`load` copy every blob through an
# archive whatever the store holds. So a move is a pull by digest, from a
# stand-in registry that answers only the HEAD of that one manifest: it can
# serve no content, so a blob missing from the store fails the pull.
LEERIE_MOVE_ERROR=""
# The stand-in: <port file> <digest> <media type> <size>. Listens on a
# loopback port the kernel picks and writes it to <port file> (atomically);
# answers HEAD /v2/leerie-move/manifests/<digest> with the descriptor and
# 404 to everything else; ends when its parent does.
_LEERIE_MOVE_STANDIN='
import http.server, os, sys, threading, time
port_file, digest, media_type, size = sys.argv[1:5]
manifest = "/v2/leerie-move/manifests/" + digest
parent = os.getppid()
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def answer(self):
        if self.command == "HEAD" and self.path == manifest:
            self.send_response(200)
            self.send_header("Content-Type", media_type)
            self.send_header("Docker-Content-Digest", digest)
            self.send_header("Content-Length", size)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
        self.end_headers()
    do_HEAD = answer
    do_GET = answer
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
def orphaned():
    while os.getppid() == parent:
        time.sleep(0.5)
    os._exit(0)
threading.Thread(target=orphaned, daemon=True).start()
with open(port_file + ".tmp", "w") as f:
    f.write(str(server.server_address[1]))
os.replace(port_file + ".tmp", port_file)
server.serve_forever()
'

# _leerie_move_rootless — 0 when containerd is the user's rootless one (its
# RootlessKit's child_pid file exists), on Linux.
_leerie_move_rootless() {
  [ "$(uname -s)" != Darwin ] \
    && [ -f "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/containerd-rootless/child_pid" ]
}

# _leerie_image_descriptor <ns> <ref> — sets LEERIE_DESC_MEDIA,
# LEERIE_DESC_DIGEST and LEERIE_DESC_SIZE to the descriptor of the one
# manifest <ref> names in <ns> (`nerdctl image inspect --mode native`,
# stdout only: nerdctl warns on stderr about an image it never unpacked,
# BuildKit's export being `unpack=false`; one line per name the image has,
# and the same descriptor repeated is the same image). Returns 1, with the
# reason in LEERIE_DESC_ERROR, when it cannot be read or is not exactly one
# manifest with a sha256 digest, a size in digits and a media type of a
# media type's characters: this is nerdctl's output, and it goes into a URL,
# an HTTP header and a build's context.
LEERIE_DESC_ERROR=""
LEERIE_DESC_MEDIA=""
LEERIE_DESC_DIGEST=""
LEERIE_DESC_SIZE=""
_leerie_image_descriptor() {
  local _ns="$1" _ref="$2" _desc _media _digest _size _rest
  LEERIE_DESC_ERROR="" LEERIE_DESC_MEDIA="" LEERIE_DESC_DIGEST="" LEERIE_DESC_SIZE=""
  _desc="$(nerdctl --namespace "$_ns" image inspect --mode native \
             -f '{{.Image.Target.MediaType}} {{.Image.Target.Digest}} {{.Image.Target.Size}}' \
             "$_ref" 2>/dev/null)" \
    || { LEERIE_DESC_ERROR="could not read $_ref's descriptor in $_ns"; return 1; }
  _desc="$(printf '%s\n' "$_desc" | sort -u)"
  read -r _media _digest _size _rest <<EOF_DESC
$_desc
EOF_DESC
  if [ "$(printf '%s\n' "$_desc" | wc -l)" -ne 1 ] || [ -n "$_rest" ] \
     || ! [[ "$_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || ! [[ "$_size" =~ ^[0-9]+$ ]] \
     || ! [[ "$_media" =~ ^[A-Za-z0-9][A-Za-z0-9.+_/-]*$ ]]; then
    LEERIE_DESC_ERROR="$_ref in $_ns is not one image with one manifest (nerdctl said: $_desc)"
    return 1
  fi
  LEERIE_DESC_MEDIA="$_media" LEERIE_DESC_DIGEST="$_digest" LEERIE_DESC_SIZE="$_size"
}

# leerie_image_move <from ns> <ref> <to ns> <tag> <dir> — makes <ref> in
# <from ns>, a namespace BuildKit's workers write (labeled shareable here;
# never $LEERIE_IMAGE_NS), the image <tag> in <to ns>, by a pull of its digest
# (`nerdctl --namespace <to ns> --hosts-dir … pull <address>/leerie-move@<digest>`)
# from the stand-in, which listens where containerd's daemon makes the
# request: on rootless containerd it is started through
# `containerd-rootless-setuptool.sh nsenter --` (RootlessKit's network
# namespace exactly when containerd is in it); on macOS containerd is in
# Colima's VM, which reaches the host's loopback as host.lima.internal. The
# port file and hosts.toml live in a directory of the move's own, made in
# <dir> by mktemp and removed with the stand-in when the pull returns. The
# name the pull gave is removed once <tag> is made.
# Returns 1, with the reason in LEERIE_MOVE_ERROR, when any step fails.
leerie_image_move() {
  local _from="$1" _ref="$2" _to="$3" _tag="$4" _dir="$5" _media _digest _size
  local _addr=127.0.0.1 _mv _port_file _hosts _pid _port _pulled _err _rc=0
  LEERIE_MOVE_ERROR=""
  # The source's content must be shareable to <to ns>: under containerd's
  # `isolated` policy (the one scripts/runtime-install.sh writes) only a
  # namespace labeled shareable lends its blobs. Only a namespace BuildKit's
  # workers write is ever labeled; leerie's never is, or a repository's
  # build could take a blob of another repository's image from it by its
  # digest (DESIGN §6 *The content store*).
  if [ "$_from" = "$LEERIE_IMAGE_NS" ]; then
    LEERIE_MOVE_ERROR="$_ref cannot be moved out of $LEERIE_IMAGE_NS by its digest: that namespace is never made shareable"
    return 1
  fi
  if ! _err="$(nerdctl namespace update --label containerd.io/namespace.shareable=true "$_from" 2>&1 >/dev/null)"; then
    LEERIE_MOVE_ERROR="could not label $_from shareable to move $_ref out of it: $_err"
    return 1
  fi
  _leerie_image_descriptor "$_from" "$_ref" \
    || { LEERIE_MOVE_ERROR="$LEERIE_DESC_ERROR"; return 1; }
  _media="$LEERIE_DESC_MEDIA" _digest="$LEERIE_DESC_DIGEST" _size="$LEERIE_DESC_SIZE"
  [ "$(uname -s)" != Darwin ] || _addr=host.lima.internal
  _mv="$(mktemp -d "$_dir/move.XXXXXX")" \
    || { LEERIE_MOVE_ERROR="could not make a directory in $_dir to move $_ref"; return 1; }
  _port_file="$_mv/port"
  _hosts="$_mv/hosts"
  if _leerie_move_rootless; then
    containerd-rootless-setuptool.sh nsenter -- python3 -I -c "$_LEERIE_MOVE_STANDIN" \
      "$_port_file" "$_digest" "$_media" "$_size" </dev/null >/dev/null 2>"$_port_file.err" &
  else
    python3 -I -c "$_LEERIE_MOVE_STANDIN" \
      "$_port_file" "$_digest" "$_media" "$_size" </dev/null >/dev/null 2>"$_port_file.err" &
  fi
  _pid=$!
  until [ -s "$_port_file" ]; do
    if ! kill -0 "$_pid" 2>/dev/null; then
      wait "$_pid" 2>/dev/null || true
      _err="$(cat "$_port_file.err" 2>/dev/null)" || true
      rm -rf "$_mv"
      LEERIE_MOVE_ERROR="the stand-in registry for moving $_ref into $_to ended before it listened: $_err"
      return 1
    fi
    sleep 0.1
  done
  _port="$(cat "$_port_file")"
  _pulled="$_addr:$_port/leerie-move@$_digest"
  if mkdir -p "$_hosts/$_addr:$_port" \
     && printf 'server = "http://%s:%s"\n\n[host."http://%s:%s"]\n  capabilities = ["pull", "resolve"]\n' \
          "$_addr" "$_port" "$_addr" "$_port" > "$_hosts/$_addr:$_port/hosts.toml"; then
    _err="$(nerdctl --namespace "$_to" --hosts-dir "$_hosts" pull -q "$_pulled" 2>&1 >/dev/null)" || _rc=$?
  else
    _rc=1 _err="could not write $_hosts"
  fi
  kill "$_pid" 2>/dev/null || true
  wait "$_pid" 2>/dev/null || true
  rm -rf "$_mv"
  if [ "$_rc" -ne 0 ]; then
    nerdctl --namespace "$_to" image rm "$_pulled" >/dev/null 2>&1 || true
    LEERIE_MOVE_ERROR="could not pull $_ref ($_digest) from $_from's content into $_to: $_err"
    return 1
  fi
  if ! _err="$(nerdctl --namespace "$_to" tag "$_pulled" "$_tag" 2>&1 >/dev/null)"; then
    nerdctl --namespace "$_to" image rm "$_pulled" >/dev/null 2>&1 || true
    LEERIE_MOVE_ERROR="could not tag $_tag in $_to: $_err"
    return 1
  fi
  nerdctl --namespace "$_to" image rm "$_pulled" >/dev/null 2>&1 || true
}

# leerie_export_take <dir> <tag> — moves the build's result
# (LEERIE_EXPORT_NAME, in whichever worker namespace holds it) out, after the
# build returned: makes it <tag> in $LEERIE_IMAGE_NS with leerie_image_move
# (its stand-in's files in <dir>), which writes no archive. Returns 1, with
# the reason in LEERIE_EXPORT_ERROR, when any step fails. The export name
# itself stays where BuildKit wrote it until leerie_export_end.
leerie_export_take() {
  local _w
  LEERIE_EXPORT_ERROR=""
  [ -n "$LEERIE_EXPORT_NAME" ] || { LEERIE_EXPORT_ERROR="no build export to take"; return 1; }
  _w="$(_leerie_export_ns "$LEERIE_EXPORT_NAME")" \
    || { LEERIE_EXPORT_ERROR="the build's result ($LEERIE_EXPORT_NAME) is in none of the namespaces BuildKit's workers write ($LEERIE_BUILDKIT_WORKER_NS)"; return 1; }
  leerie_image_move "$_w" "$LEERIE_EXPORT_NAME" "$LEERIE_IMAGE_NS" "$2" "$1" \
    || { LEERIE_EXPORT_ERROR="could not move the build's result into $LEERIE_IMAGE_NS: $LEERIE_MOVE_ERROR"; return 1; }
}

# leerie_export_ref — sets LEERIE_EXPORT_REF to <export name>@<digest>, the build's result
# (LEERIE_EXPORT_NAME) pinned to the one manifest it names where BuildKit
# wrote it: what a later build reads it by, in place (DESIGN §6 *An image the
# store holds is read where it is*), so that build reads that image or fails,
# never another under the name. Returns 1, with the reason in
# LEERIE_EXPORT_ERROR, when no worker namespace holds it or it is not one
# image with one manifest.
leerie_export_ref() {
  local _w
  LEERIE_EXPORT_ERROR=""
  [ -n "$LEERIE_EXPORT_NAME" ] || { LEERIE_EXPORT_ERROR="no build export to read"; return 1; }
  _w="$(_leerie_export_ns "$LEERIE_EXPORT_NAME")" \
    || { LEERIE_EXPORT_ERROR="the build's result ($LEERIE_EXPORT_NAME) is in none of the namespaces BuildKit's workers write ($LEERIE_BUILDKIT_WORKER_NS)"; return 1; }
  _leerie_image_descriptor "$_w" "$LEERIE_EXPORT_NAME" \
    || { LEERIE_EXPORT_ERROR="the build's result: $LEERIE_DESC_ERROR"; return 1; }
  LEERIE_EXPORT_REF="$LEERIE_EXPORT_NAME@$LEERIE_DESC_DIGEST"
}

# leerie_export_keep <tag> — tags the build's result <tag> where BuildKit
# wrote it (the worker namespace holding LEERIE_EXPORT_NAME), so it stays
# there once leerie_export_end removes the export name. Leerie's base and
# its worker-root base only: that record is the base, with the base's id,
# in the namespace a repository's build reads it from, so
# ensure_base_in_worker_ns copies nothing there (DESIGN §6 *The base a
# repository's build reads is where BuildKit reads it…*), and the
# worker-root base, which holds only the base, is read there by every
# repository image's final stage (ensure_worker_root_base). Never a
# repository image, which another
# repository's build could read there by name (*The image store*). Returns
# 1, with the reason in LEERIE_EXPORT_ERROR, when no worker namespace holds
# the export or the tag fails.
leerie_export_keep() {
  local _w _err
  LEERIE_EXPORT_ERROR=""
  [ -n "$LEERIE_EXPORT_NAME" ] || { LEERIE_EXPORT_ERROR="no build export to keep"; return 1; }
  _w="$(_leerie_export_ns "$LEERIE_EXPORT_NAME")" \
    || { LEERIE_EXPORT_ERROR="the build's result ($LEERIE_EXPORT_NAME) is in none of the namespaces BuildKit's workers write ($LEERIE_BUILDKIT_WORKER_NS)"; return 1; }
  _err="$(nerdctl --namespace "$_w" tag "$LEERIE_EXPORT_NAME" "$1" 2>&1 >/dev/null)" \
    || { LEERIE_EXPORT_ERROR="could not tag the build's result $1 in $_w, where BuildKit wrote it: $_err"; return 1; }
}

# leerie_export_end — removes every export name this shell holds
# (LEERIE_EXPORTS_HELD) from every worker namespace (`nerdctl image rm`, an
# absent one passed over), then lets each one's lock go and removes the
# lock's file. Idempotent; called after the last move and on every exit the
# launcher traps.
leerie_export_end() {
  local _h _n _l _w
  while read -r _h _n _l; do
    [ -n "$_n" ] || continue
    for _w in $LEERIE_BUILDKIT_WORKER_NS; do
      nerdctl --namespace "$_w" image rm "$_n" >/dev/null 2>&1 || true
    done
    [ "$_h" = - ] || leerie_unlock "$_h"
    [ "$_l" = - ] || rm -f "$_l"
  done <<EOF_HELD
$LEERIE_EXPORTS_HELD
EOF_HELD
  LEERIE_EXPORT_NAME="" LEERIE_EXPORTS_HELD=""
}

# _leerie_sweep_exports <host dir> <ns> — removes from <ns> each
# leerie-export/<hex> image whose lock (<host dir>/image-exports/<hex>.lock)
# this launch can take without waiting: its launch is gone, since a live one
# holds it from before its build until the name is removed. One whose lock is
# held is another launch's export in flight and is left alone.
_leerie_sweep_exports() {
  local _w="$2" _n _h _out
  [ -n "${1:-}" ] || return 0
  _out="$(nerdctl --namespace "$_w" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null)" || return 0
  while IFS= read -r _n; do
    case "$_n" in
      leerie-export/*|docker.io/leerie-export/*) ;;
      *) continue ;;
    esac
    _h="${_n#*leerie-export/}"
    _h="${_h%%:*}"
    [[ "$_h" =~ ^[0-9a-f]{32}$ ]] || continue
    leerie_lock "$1/image-exports/$_h.lock" "" try || continue
    nerdctl --namespace "$_w" image rm "$_n" >/dev/null 2>&1 || true
    rm -f "$1/image-exports/$_h.lock"
    leerie_unlock "$LEERIE_LOCK_HOLDER"
  done <<EOF_EXPORTS
$_out
EOF_EXPORTS
  return 0
}
