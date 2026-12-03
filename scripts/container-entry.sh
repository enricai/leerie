#!/bin/sh
# container-entry.sh — PID 1 of the leerie container.
#
# Bind-mounted from $LEERIE_HOME/scripts/container-entry.sh on the host to
# /opt/leerie-image/scripts/container-entry.sh inside the container, and
# referenced by Dockerfile's ENTRYPOINT.
#
# Runs as root (rootful) or rootlesskit-mapped root (rootless — see below).
# The Dockerfile intentionally does NOT have USER leerie — PID 1 needs to
# be this identity so it can create the leerie.slice cgroup and launch the
# cgroup broker (which does per-worker cgroup enrollment/limit-setting
# that the orchestrator's own dropped-privilege identity cannot; see
# DESIGN §6 *Memory containment*) before privilege drop.
# The orchestrator itself runs as leerie via the `runuser` exec at
# the bottom (local nerdctl path) or via the launcher's Popen(user=
# "leerie") inside the Fly orchestrator-launch wrapper (the entrypoint
# on Fly just idles as PID 1 so the namespace stays alive).
#
# PID 1 in a container is what the kernel reaps the namespace under when
# it exits — see docs/DESIGN.md §6 and docs/IMPLEMENTATION.md §0.5.
set -e
# Suppress core dumps from OOM-killed workers — on large codebases
# (e.g. Next.js apps with heavy tsc + bundler memory use), `next build`
# or vitest can be OOM-killed inside Colima and otherwise leave
# multi-GB core files behind in each per-subtask worktree. Setting
# RLIMIT_CORE=0 at PID 1 is inherited by every worker subprocess.
# shellcheck disable=SC3045  # ulimit -c is non-POSIX but supported by dash (Debian's /bin/sh) and bash
ulimit -c 0

# Rootless containerd detection. rootlesskit maps host UID → container
# UID 0, so /proc/self/uid_map's first line has a non-zero host-start
# field (e.g. "0 1000 1"). In rootless mode, root inside the container
# IS the unprivileged host user — no privilege escalation. We must skip
# the privilege drop to leerie (whose mapped UID can't access bind-
# mounted host dirs) and the /work chown (which would reassign host
# ownership to the subuid range, breaking host-side access).
ROOTLESS=false
HOST_UID=""
if awk 'NR==1 && $2 != 0 { exit 0 } { exit 1 }' /proc/self/uid_map 2>/dev/null; then
  ROOTLESS=true
  HOST_UID="$(awk 'NR==1 {print $2}' /proc/self/uid_map 2>/dev/null)"
fi

# Cgroup slice root (cgroup v2). Rootful (Colima, Fly): the top-level
# /sys/fs/cgroup, matching real root's own delegation domain. Rootless:
# rootlesskit maps container "root" to the real host UID, which has no
# privilege over /sys/fs/cgroup itself — but systemd (pam_systemd/logind)
# already delegates a writable subtree per login session at
# /sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/, chowned
# to that UID (cgroup.procs, cgroup.subtree_control, cgroup.threads, and
# — critically — any cgroup the UID creates underneath it, whose
# interface files inherit the creator's ownership). Anchoring leerie.slice
# there instead of the top level lets the SAME identity that launches the
# broker below (mapped root == the real host UID) actually create/enroll/
# limit cgroups, without any host-side systemd or rootlesskit
# reconfiguration. Cross-scope worker migration still works from here:
# cgroup v2 only requires write access to the destination and the
# nearest common ancestor cgroup.procs (not the source), and that
# ancestor — user@<uid>.service — is exactly what's delegated. See
# DESIGN §6 *Memory containment* / *Rootless exception*.
if [ "$ROOTLESS" = "true" ] && [ -n "$HOST_UID" ]; then
  CGROUP_ROOT="/sys/fs/cgroup/user.slice/user-${HOST_UID}.slice/user@${HOST_UID}.service"
else
  CGROUP_ROOT="/sys/fs/cgroup"
fi
LEERIE_SLICE="$CGROUP_ROOT/leerie.slice"

# PID 1 creates the leerie.slice cgroup (at CGROUP_ROOT above) and enables
# the memory + pids controllers in its subtree_control so the per-worker
# child cgroups get the controller files. This is required for the
# aggregate memory.max cap written below, which runs before the broker
# launches. Per-worker enforcement itself is done by the root cgroup
# broker (launched further down), NOT by the orchestrator — non-root code
# cannot enroll workers or set controller limits in the rootful case
# (DESIGN §6 *Memory containment*); the broker's _detect() also
# creates/enables this slice idempotently, so this block is a
# belt-and-suspenders prerequisite for the aggregate cap. Best-effort:
# missing controllers, an older kernel without cgroup v2, a cgroup
# v1/hybrid host, or (in rootless mode) a host whose rootless init
# doesn't delegate this subtree (non-systemd, or systemd without
# pids/memory in the session delegate list) all cause these writes to
# fail silently — the broker probe then reports the hierarchy it can (or
# none), and the orchestrator's fail-closed gate decides whether to
# proceed. On Fly, Firecracker microVMs reboot the kernel fresh each
# machine start, so the slice never persists across boots. See DESIGN §6
# *Memory containment*.
if [ -d /sys/fs/cgroup ] && [ ! -d "$LEERIE_SLICE" ]; then
  mkdir -p "$LEERIE_SLICE" 2>/dev/null || true
fi
if [ -d "$LEERIE_SLICE" ]; then
  # Enable memory + pids controllers so child cgroups (per-worker) get
  # the controller files (memory.max, pids.max). Must happen as root
  # (rootful) or as the delegated UID (rootless).
  echo "+memory +pids" > "$LEERIE_SLICE/cgroup.subtree_control" 2>/dev/null || true

  # Aggregate memory cap on the slice itself (DESIGN §6 *container
  # boundary's hidden precondition*; IMPLEMENTATION §0.5). The per-worker
  # cgroups bound each worker; this bounds their SUM so the container as a
  # whole cannot drive the VM to a *global* OOM (which kills unprotected
  # host-session processes — the nerdctl client — orphaning the container
  # and wedging the flock). Capping leerie.slice/memory.max makes an
  # over-budget container trip a cgroup-scoped OOM (kills a worker inside
  # the slice) instead. Derived from VM MemTotal read here, so it is
  # portable across Colima and native Linux (the host launcher cannot read
  # the VM's MemTotal on macOS). Reserve headroom for PID 1 + the VM's own
  # daemons (sshd, lima-guestagent, containerd): cap = MemTotal - max(1GiB,
  # 12.5%). Overridable via LEERIE_CONTAINER_MEMORY_MAX_BYTES (e.g. from a
  # future launcher flag); "0"/"max" disables the cap. Best-effort: any
  # failure leaves the slice uncapped (prior behavior).
  # Sets memory.max (RAM) only, not memory.swap.max: a capped slice may
  # swap before the cgroup OOM fires, but that still contains the pressure
  # to the slice (no global OOM). Bounding total RAM+swap is a possible
  # future refinement, not needed to prevent the host-cascade wedge.
  _cap="${LEERIE_CONTAINER_MEMORY_MAX_BYTES:-}"
  if [ "$_cap" = "0" ] || [ "$_cap" = "max" ]; then
    _cap=""   # explicit opt-out
  elif [ -z "$_cap" ] && [ -r /proc/meminfo ]; then
    _memtotal_kb="$(awk '/^MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null)"
    if [ -n "$_memtotal_kb" ] && [ "$_memtotal_kb" -gt 0 ] 2>/dev/null; then
      _total_bytes=$((_memtotal_kb * 1024))
      _reserve=$((_total_bytes / 8))            # 12.5%
      _min_reserve=$((1024 * 1024 * 1024))      # 1 GiB floor
      [ "$_reserve" -lt "$_min_reserve" ] && _reserve="$_min_reserve"
      if [ "$_total_bytes" -gt "$_reserve" ]; then
        _cap=$((_total_bytes - _reserve))
      fi
    fi
  fi
  if [ -n "$_cap" ] && [ "$_cap" -gt 0 ] 2>/dev/null; then
    echo "$_cap" > "$LEERIE_SLICE/memory.max" 2>/dev/null || true
  fi
fi

# Cgroup broker (DESIGN §6 *Memory containment*). The orchestrator runs
# as non-root leerie, but cgroup enforcement — creating a worker cgroup,
# setting its pids.max/memory.max, and migrating the worker PID into it —
# cannot be done from the orchestrator's own (non-root, or rootless-mapped)
# identity: cross-scope task migration needs write on the common-ancestor
# cgroup leerie doesn't own, and (in the rootful case) the kernel keeps
# controller limit files root-owned in a subtree that was merely chowned
# rather than created by the delegatee (both reproduced). So a tiny broker
# runs at THIS identity — real root rootful, the rootlesskit-mapped host UID
# rootless, which is exactly the identity CGROUP_ROOT above is delegated to.
# It is started at the very end, by the exec that drops privilege
# (`cgroup-broker.py --spawn`): it makes a socket pair, forks the broker
# with one end, and execs the drop with the other end inherited — the
# orchestrator's only way to reach it. No pathname exists, so no confined
# process can connect to it (DESIGN §6 *No leerie service is reachable
# by a path from a process it does not serve*). Best-effort as before: a
# broker that cannot start leaves the
# orchestrator's probe failing, and its fail-closed gate fires (or
# --dangerously-allow-uncapped downgrades to a warning). On Fly/EC2 the
# orchestrator is launched out-of-band, so its launch wrapper starts the
# broker the same way (scripts/remote/seed-common.sh) and PID 1 starts none.
BROKER="/opt/leerie-image/scripts/cgroup-broker.py"

# The orchestrator works from the one repository's mount, which the launcher
# names (LEERIE_REPO_DIR). Unnamed it stays in /work: a local run over several
# repositories, none of them its working directory, and a remote run, whose
# repository is seeded at /work itself.
cd "${LEERIE_REPO_DIR:-/work}"

# -- The home: copy the staged host files into place. --
# The launcher mounts the whole per-run host scratch dir ($STAGE: the CLI's
# configuration and credentials, `.claude.json`, the git files, `.ssh`,
# `.gnupg`, `.aws`) read-only at /opt/leerie-home-src, and nothing beneath
# /home/leerie. They are copied here, as real files of the container's own
# filesystem, before privilege is dropped: the host's files reach the
# container as copies, and no write inside reaches the host (DESIGN §6
# *Every confined process has its own home*). Nothing may be mounted beneath
# the home: each confined process gets an overlay of it, and an overlay's
# lower layer cannot hold a mount. A copied `.claude.json` also keeps the
# CLI's atomic rename() working, which a bind-mounted single file breaks
# (EBUSY, then a non-atomic truncate under concurrent workers, N19).
# Only the dot-entries: $STAGE also holds the launcher's snapshot of
# leerie's own code (`leerie-code`), which is not the home's.
#
# Absent on the Fly/EC2 paths (they tar-copy $STAGE into the home
# directly, never a live mount), so this is a no-op there. Root-owned
# under rootless (correct there: outer root is inner leerie); the rootful
# guard below chowns the home to leerie.
#
# The launcher stages each file by its purpose (DESIGN §6 *A repository
# command gets nothing the operator handed leerie for itself*): `cli/`, the
# CLI's own login and settings, is the workers' alone; `home/`, what the
# repository's commands may use, is everyone's. The commands' pristine home
# ($LEERIE_COMMAND_HOME) is a copy of the image's home made first, then
# `home/`; the workers' home gets `home/` and `cli/`. A file the launcher
# stages later lands in whichever class it was staged in, so nothing here
# names one.
_copy_dots() {  # <src-dir> <dest-dir>
  for _e in "$1"/.[!.]* "$1"/..?*; do
    [ -e "$_e" ] || [ -L "$_e" ] || continue
    cp -a "$_e" "$2"/
  done
  unset _e
}
if [ -n "${LEERIE_COMMAND_HOME:-}" ]; then
  mkdir -p "$LEERIE_COMMAND_HOME"
  chmod 0755 "$LEERIE_COMMAND_HOME"
  _copy_dots /home/leerie "$LEERIE_COMMAND_HOME"
fi
if [ -d /opt/leerie-home-src ]; then
  if [ -d /opt/leerie-home-src/home ]; then
    _copy_dots /opt/leerie-home-src/home /home/leerie
    [ -n "${LEERIE_COMMAND_HOME:-}" ] \
      && _copy_dots /opt/leerie-home-src/home "$LEERIE_COMMAND_HOME"
  fi
  if [ -d /opt/leerie-home-src/cli ]; then
    _copy_dots /opt/leerie-home-src/cli /home/leerie
  fi
fi

# /work ownership fix. On the Fly path, when FLY_VM_DISK_GB is set in
# provision.sh a per-machine Fly volume is mounted at /work — and the
# mount masks the Dockerfile's baked `chown leerie:` layer (the volume
# root is owned by root:root on first attach). The orchestrator runs as
# leerie, so without this chown it would fail to write into its own
# working dir on the first volume-backed boot. Now that PID 1 runs as
# root, this chown actually succeeds rather than silently no-op'ing.
# Trailing-colon form (`chown leerie:`) matches seed-repo.sh and
# seed-auth.sh — it resolves to leerie's primary group by GID, which
# survives the Dockerfile's `groupadd -g $HOST_GID leerie` being
# skipped when the base image already has a group at that GID (so no
# group literally named "leerie" exists). On the no-volume and local
# nerdctl paths the chown is a no-op against an already-correct /work
# (rootfs /work is leerie-owned from image build).
# (DESIGN §6 *Remote disk policy*; IMPLEMENTATION §0.5 *Container shape*.)
#
# Never on a read-only mount: locally each is one of the user's checkouts,
# mounted read-only (DESIGN §6 *The explicit channel*). There the chown could
# only fail — and on a read-write mount, rootful, it re-owned the user's
# checkout directory to the image's leerie uid (measured: 1234 became 1000).
# Reading it needs no ownership: the image sets git's safe.directory '*'.
#
# The repository mounts, one per line: `/work/<alias>` for each alias the
# launcher names (DESIGN §6 *The workspace*, *Mounts*), else /work itself,
# where a remote run's repository is seeded. An alias is `[a-z0-9-]` only, so
# the list splits on words.
_repo_mounts() {
  if [ -z "${LEERIE_REPO_ALIASES:-}" ]; then
    echo /work
    return 0
  fi
  printf '%s\n' "$LEERIE_REPO_ALIASES" | tr ',' '\n' | sed 's|^|/work/|'
}
_mount_is_read_only() {  # <mount-point>
  # `/proc/self/mounts`: device, mount point, type, options (comma-separated).
  awk -v d="$1" '$2 == d { n = split($4, o, ","); for (i = 1; i <= n; i++)
         if (o[i] == "ro") ro = 1 } END { exit ro ? 0 : 1 }' \
    /proc/self/mounts 2>/dev/null
}
if [ "$ROOTLESS" != "true" ] && getent passwd leerie >/dev/null 2>&1; then
  for _m in $(_repo_mounts); do
    if ! _mount_is_read_only "$_m"; then
      chown leerie: "$_m" 2>/dev/null || true
    fi
  done
  unset _m
  # The Dockerfile leaves /home/leerie/.local, .cache, and .gnupg
  # root-owned (rootless needs that; see the Dockerfile comment there).
  # The rootful `runuser -u leerie` drop is a real uid switch, so it
  # needs literal leerie ownership — applied here instead.
  # The whole home, the staged copies above included: each confined
  # process's home is an overlay of it, and copying a file up needs to own
  # it (DESIGN §6 *Every confined process has its own home*).
  chown -R leerie: /home/leerie 2>/dev/null || true
  # The commands' pristine home, for the same reason: a repository
  # command's home is an overlay of it.
  if [ -n "${LEERIE_COMMAND_HOME:-}" ] && [ -d "$LEERIE_COMMAND_HOME" ]; then
    chown -R leerie: "$LEERIE_COMMAND_HOME" 2>/dev/null || true
  fi
  # The toolchain directories where they are the image's own (Fly, EC2):
  # never where the launcher mounted the host's cache there, which is the
  # host user's and keeps its owner.
  if ! awk '$2 == "/leerie-toolchains" { found = 1 } END { exit found ? 0 : 1 }' \
      /proc/self/mounts 2>/dev/null; then
    chown leerie: /leerie-toolchains /leerie-toolchains/mise \
      /leerie-toolchains/home 2>/dev/null || true
  fi
  # The Dockerfile's `mise install --system` creates /tmp/.cache/mise/
  # as root (XDG_CACHE_HOME=/tmp/.cache). On local nerdctl /tmp is an
  # ephemeral overlay so this is never seen; on Fly the rootfs preserves
  # root ownership and `mise install` fails with EACCES when a repo pins
  # a runtime version not pre-baked in the image. Re-applied here (not
  # just at image build time) as a runtime safety net for whatever state
  # a persisted Fly rootfs carries in. chmod 1777 mirrors /tmp's own
  # posture so any tool that creates a new XDG_CACHE_HOME subdir here
  # just works, without a one-off dedicated cache dir per tool (see the
  # Dockerfile's fuller explanation next to the matching build-time fix).
  chown -R leerie: /tmp/.cache 2>/dev/null || true
  chmod -R a+rwX /tmp/.cache 2>/dev/null || true
  chmod 1777 /tmp/.cache 2>/dev/null || true
  # The host-wide build-semaphore dir the launcher mounts (`~/.leerie/.host`;
  # DESIGN §6 *A host-wide build semaphore*). The orchestrator creates its
  # slot files there, and rootful's `runuser -u leerie` is a real uid
  # switch, so it needs literal leerie ownership. Rootless needs nothing:
  # the host user's dir is outer UID 0, which maps to inner leerie. The dir
  # only, never -R — slot files are opened read-only, whoever made them.
  if [ -d /leerie-host ]; then
    chown leerie: /leerie-host 2>/dev/null || true
  fi
  # The orchestrator's bytecode directory (DESIGN §9 *A script that imports
  # the orchestrator never compiles it*), root-owned in the image for
  # rootless: the orchestrator writes it, and runuser is a real uid switch.
  # The dir only, never -R: a file in it is replaced, never written in place.
  if [ -d /opt/leerie-bytecode ]; then
    chown leerie: /opt/leerie-bytecode 2>/dev/null || true
  fi
fi

# Fly path: idle as PID 1 so the machine stays up. The orchestrator is
# invoked out-of-band by the launcher's `flyctl ssh console -C
# "python3 -"` wrapper, which itself runs as root (ssh-console always
# lands as root regardless of the image's USER directive) and then
# drops to leerie via Popen(user="leerie") (see the bash leerie
# launcher around lines 2541-2611). We drop to leerie here too for
# hygiene — any in-container inspection (ps, /proc) sees the idle PID 1
# as leerie, not root. Local nerdctl always passes argv (the task +
# flags), so this branch never fires in local mode.
if [ "$#" -eq 0 ]; then
  if [ "$ROOTLESS" = "true" ]; then
    exec env HOME=/home/leerie USER=leerie LOGNAME=leerie \
      sleep infinity
  fi
  exec runuser -u leerie -- \
    env HOME=/home/leerie USER=leerie LOGNAME=leerie \
    sleep infinity
fi

# Local nerdctl path: inject the container ID as --run-id so the
# orchestrator uses it as its run_id. The launcher wrote a cidfile
# at /run/leerie-cidfile via nerdctl --cidfile; nerdctl writes it
# before PID 1 starts, so it's available here.
#
# NOT on resume: a resume container is a *new* container with a new id,
# but the run being resumed already has one (the id of the container that
# first ran it). Injecting here would hand the orchestrator an id matching
# no run on disk, and resolve_run_id fails closed on an unknown explicit
# id — so bare `resume` died instead of auto-picking. An explicit
# `resume <id>` survived only because the launcher rewrites it to
# `--run-id <id>` and argparse takes the last occurrence; skipping the
# injection entirely makes both forms correct by construction.
_is_resume=false
for _a in "$@"; do
  if [ "$_a" = "resume" ]; then
    _is_resume=true
    break
  fi
done
if [ -f /run/leerie-cidfile ] && [ "$_is_resume" = "false" ]; then
  _cid="$(cat /run/leerie-cidfile)"
  if [ -n "$_cid" ]; then
    set -- --run-id "$_cid" "$@"
  fi
fi
unset _is_resume _a

# Drop to leerie before the orchestrator. We pass HOME/USER/LOGNAME
# explicitly rather than using `runuser --login` — the login form would
# chdir to /home/leerie and override the `cd /work` invariant the
# orchestrator depends on (and would source the user's shell profile,
# which could mutate PATH unpredictably). HOME is load-bearing for
# claude (creds at ~/.claude/.credentials.json); USER/LOGNAME are read
# by tools that introspect identity.
# In rootless mode root IS the host user, so bind-mounted dirs (outer
# UID 0) are ours — but claude refuses --dangerously-skip-permissions
# when getuid()==0. We remap to the leerie user's UID/GID (baked in at
# image build time from HOST_UID/HOST_GID) in a nested user namespace
# via unshare: outer UID 0 → inner UID leerie (explicit), so all
# bind-mounts remain owned by us. Image dirs (outer UID leerie) are
# traversed via their mode-755 bits, not by ownership.
# The broker and the orchestrator are leerie's own Python, named by path:
# PATH holds mise's shims, and a shim picks its interpreter from the version
# files of its working directory, here /work, the repository (DESIGN §6
# *Leerie names its own Python by path*).
if [ "$ROOTLESS" = "true" ]; then
  _leerie_uid="$(id -u leerie)"
  _leerie_gid="$(id -g leerie)"
  LEERIE_CGROUP_V2_ROOT="$CGROUP_ROOT" exec /usr/bin/python3 "$BROKER" --spawn \
    --log /tmp/cgroup-broker.log -- \
    unshare --user --map-user="$_leerie_uid" --map-group="$_leerie_gid" \
    env HOME=/home/leerie USER=leerie LOGNAME=leerie \
    /usr/bin/python3 /opt/leerie-image/orchestrator/leerie.py "$@"
fi
LEERIE_CGROUP_V2_ROOT="$CGROUP_ROOT" exec /usr/bin/python3 "$BROKER" --spawn \
  --log /tmp/cgroup-broker.log -- \
  runuser -u leerie -- \
  env HOME=/home/leerie USER=leerie LOGNAME=leerie \
  /usr/bin/python3 /opt/leerie-image/orchestrator/leerie.py "$@"
