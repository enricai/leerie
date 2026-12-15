# leerie container image — see docs/IMPLEMENTATION.md §0.5 "Container shape".
#
# Two stages (DESIGN §6 *What leerie keeps is keyed on what it was made from*):
#
# `software` — everything but leerie's own code. LOCAL MODE builds this stage,
# once per its inputs (`leerie/<input digest>:<version that built it>`), and
# reuses it across leerie's releases and edits: the launcher mounts its
# launch's own copy of the install's code at /opt/leerie-image:ro (never the
# install itself: DESIGN §6 *A launch runs only the leerie code it started
# with*). Its build context holds only `_BASE_IMAGE_INPUTS` (leerie), the
# files that digest names, so a COPY here of any other file fails the local
# build: add the file there.
#
# The last stage, REGISTRY / FLY MODE — `software` with orchestrator/,
# scripts/, prompts/, and .claude-plugin/ baked into /opt/leerie-image/, so
# the image is self-contained without a bind-mount. An image rebuild IS
# required after source changes.
#
# Lives at /opt/leerie-image/ (NOT /work/.leerie-image/) so the remote-seed
# phase can `rm -rf /work` without clobbering the orchestrator code.

FROM debian:13-slim AS software

# Base tools leerie + claude -p + typical worker tasks need.
# build-essential + dev libraries cover native-extension compilation:
# node-gyp (sharp, bcrypt), Ruby C gems (nokogiri, pg, sqlite3, mysql2, ffi),
# and Python C extensions. The -dev packages provide headers that
# `bundle install` / `pip install` need for gems/wheels with C code.
# default-libmysqlclient-dev provides both the headers for mysql2 gem
# compilation and libmariadb.so.3 for runtime linking.
# procps provides `ps`, which the orchestrator's PPID-walk fast-cleanup path
# (leerie.py:925) calls between waves. Without it the walk silently degrades
# to no-op via the OSError catch — correctness is fine, but the documented
# fast-happy-path is gone. ~1MB image cost.
# rsync is the receiver for the dirty-delta phase of seed-repo.sh
# (`seed_repo_dirty` rsync's uncommitted edits + untracked files + the
# repo-local `.claude/` directory after the bundle clone completes).
# python-is-python3 gives the system a `python`. mise puts a `python` shim
# first on PATH, and with no version pinned a shim falls through to the
# system binary of the same name. Debian ships `python3` only, so without
# this every bare `python` (a planner's verify argv, a worker's command)
# died with "No version is set for shim: python" while `python3` worked.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git openssh-client \
      python3 python3-pip python-is-python3 \
      procps \
      build-essential \
      rsync \
      tzdata \
      zlib1g-dev libyaml-dev libreadline-dev libffi-dev libssl-dev \
      libpq-dev libsqlite3-dev libgdbm-dev \
      default-libmysqlclient-dev \
    && rm -rf /var/lib/apt/lists/*

# Python runtime deps. See docs/IMPLEMENTATION.md §0 "Python runtime"
# for the policy (stdlib-preferred; libs allowed when they earn it) and
# the current dep list. --break-system-packages is required on Debian
# 13 (PEP 668); the container's Python is owned by the orchestrator so
# system-wide install is correct here.
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --break-system-packages --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# GitHub CLI — the finalize phase pushes the run branch and opens a PR via
# `gh pr create` (leerie.py:5828). Without this, default-mode runs die at the
# preflight `shutil.which("gh")` check (leerie.py:1282). GitHub publishes a
# Debian apt repo with arch-aware packages; install from there.
RUN apt-get update && apt-get install -y --no-install-recommends \
      gnupg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
         | gpg --dearmor -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
         > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

# Chromium + matching chromedriver, baked at image build time so workers that
# need a real browser (system/integration tests, visual assertions, CSP checks,
# Selenium/Capybara/Playwright/Puppeteer scenarios, etc.) have one available
# without any runtime apt-get. Installing from Debian's own repos guarantees
# the browser and driver versions are always in sync — no Selenium Manager
# download needed at runtime. X11/GL/NSS/NSPR/GBM are pulled in automatically
# as Chromium deps. fonts-liberation prevents glyph-fallback rendering
# artifacts in screenshot-based assertions.
#
# libc6 is listed explicitly to force an upgrade if the debian:13-slim base
# image snapshot lags the current trixie repos. Without it, the chromium binary
# (compiled against the current trixie glibc) fails at load time with:
#   undefined symbol: localtime64_r (fatal)
# ld.so aborts before Chrome executes a single instruction, producing a
# SIGTRAP/core-dump that looks like a sandbox crash but is actually a glibc
# ABI mismatch. Listing libc6 here makes apt upgrade it in the same
# transaction as chromium, keeping the versions in sync.
#
# The required container flags (--no-sandbox, --disable-setuid-sandbox,
# --disable-dev-shm-usage) are baked into /etc/chromium.d/leerie-container-flags
# below so callers need no Chrome-specific configuration. See
# docs/IMPLEMENTATION.md §0.5 "Browser-based testing" for details.
RUN apt-get update && apt-get install -y --no-install-recommends \
      libc6 \
      chromium \
      chromium-driver \
      fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# Bake container-appropriate Chrome flags into /etc/chromium.d/ so every
# Chromium invocation from this image works correctly without callers needing
# to know about rootless-container specifics.
#
# --no-sandbox:              disable Chrome's user-namespace sandbox (not
#                            available in unprivileged containers).
# --disable-setuid-sandbox:  suppress the SUID sandbox-helper lookup.
# --disable-dev-shm-usage:   redirect shared-memory to /tmp; /dev/shm is
#                            typically 64 MB in containers and Chrome's
#                            renderer can exceed that under load.
RUN echo 'CHROMIUM_FLAGS="$CHROMIUM_FLAGS --no-sandbox --disable-setuid-sandbox --disable-dev-shm-usage"' \
    > /etc/chromium.d/leerie-container-flags

# PostgreSQL server binaries for scripts/sandbox-db.sh, leerie's stand-in for
# the database service a repository's CI starts (DESIGN §6½ *A database
# server in the base image*): every command leerie gives a database starts a
# private cluster from these, inside its own confinement. No cluster is
# created here (create_main_cluster = false) — nothing runs one but
# sandbox-db.sh, in a command's own /tmp — and nothing is chowned: initdb
# writes only the confined command's own directory.
RUN apt-get update && apt-get install -y --no-install-recommends \
      postgresql-common \
    && sed -ri 's/^#?[[:space:]]*create_main_cluster[[:space:]]*=.*/create_main_cluster = false/' \
         /etc/postgresql-common/createcluster.conf \
    && grep -qx 'create_main_cluster = false' /etc/postgresql-common/createcluster.conf \
    && apt-get install -y --no-install-recommends postgresql \
    && test -x "$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -1)/initdb" \
    && rm -rf /var/lib/apt/lists/*

# Replace the Debian chrome_crashpad_handler with a protocol-compatible stub.
#
# Root cause: in this container environment Chrome spawns the crashpad handler
# with --initial-client-fd=<fd> but WITHOUT --database (Debian's packaging
# changed the invocation flow). The real handler exits immediately with
# "database is required", Chrome detects the handler died before completing the
# IPC handshake, and calls __builtin_trap() → SIGTRAP → exit 133.
#
# The handshake protocol (discovered by instrumenting the socket):
#   1. Chrome sends a 40-byte hello through --initial-client-fd
#   2. Handler must respond with 8 bytes + a server-socket FD via SCM_RIGHTS
#   3. Chrome unblocks and continues startup; the server socket receives crash
#      notifications for the lifetime of the browser process
#
# The stub below implements this protocol, stays alive as a monitor, and
# silently discards crash reports (we have no crash database in-container).
RUN cat > /usr/lib/chromium/chrome_crashpad_handler << 'STUB'
#!/usr/bin/env python3
"""
Crashpad IPC stub for Debian Chromium in rootless containers.
Chrome expects: read 40-byte hello → reply 8 bytes + server socket FD via
SCM_RIGHTS. Without this handshake Chrome SIGTRAPs on startup.
"""
import sys, os, socket, struct, time

def main():
    fd = None
    for arg in sys.argv[1:]:
        if arg.startswith('--initial-client-fd='):
            fd = int(arg.split('=', 1)[1])
            break

    if fd is None:
        # Called as an exception handler (post-crash) without a client FD —
        # just sleep so we don't loop-crash Chrome's crash-reporting path.
        time.sleep(86400)
        return

    try:
        os.read(fd, 4096)   # consume Chrome's 40-byte hello
    except OSError:
        time.sleep(86400)
        return

    # Create the Unix-domain server socket that Chrome will send crashes to.
    sock_path = f'/tmp/.cpstub_{os.getpid()}.sock'
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        srv.bind(sock_path)
        srv.listen(10)

        # Send 8-byte ack + server FD back to Chrome via SCM_RIGHTS.
        client = socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            anc = [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                    struct.pack('i', srv.fileno()))]
            client.sendmsg([b'\x00' * 8], anc)
        finally:
            client.detach()

        # Stay alive as the crash monitor; discard crash reports.
        srv.settimeout(1.0)
        while True:
            try:
                conn, _ = srv.accept()
                conn.close()
            except socket.timeout:
                pass
            except Exception:
                break
            time.sleep(0.1)
    finally:
        try: srv.close()
        except: pass
        try: os.unlink(sock_path)
        except: pass

main()
STUB
RUN chmod +x /usr/lib/chromium/chrome_crashpad_handler

# mise — polyglot version manager (formerly rtx). Owns the per-repo
# runtime version selection (DESIGN §6½). Reads mise.toml / .tool-versions
# natively, and every idiomatic version file of every tool it ships via
# /etc/mise/config.toml (scripts/mise-system-config.sh, below; those files
# are opt-in per tool in current mise, silently ignored otherwise). A
# version a repository states where mise does not look (go.mod's `go` line)
# reaches mise through the run's tools file (DESIGN §6½ *The tools a
# repository needs are read from it*).
#
# The mise.run script reads $MISE_VERSION; pin for reproducibility.
ARG MISE_VERSION=v2026.5.4
RUN curl -fsSL https://mise.run | MISE_VERSION="${MISE_VERSION}" sh \
    && mv /root/.local/bin/mise /usr/local/bin/mise \
    && rm -rf /root/.local /root/.config /root/.cache

# mise env directives. ENV survives across RUNs and into the runtime
# container (a shell `export` inside a RUN would not).
#
# NODE_COREPACK=false: mise's own `corepack enable` after a Node install
# writes its shims next to the first `corepack` on PATH, whatever version
# mise installed — under the PATH this image had until 0.44.3, the baked LTS
# Node's bin, which a confined toolchain install may not write (EROFS) and,
# unconfined, overwrote the baked Node's pnpm. The baked Node is enabled into
# its own bin in the `lts-current` step; leerie enables each version mise
# installs at runtime into that version's bin (`_enable_corepack_shims`;
# DESIGN §6 *Each Node version's corepack shims go in its own `bin`*). corepack still honors
# package.json's `packageManager` — repo's pinned pnpm version wins.
#
# RUBY_COMPILE=false uses precompiled Ruby binaries instead of building
# from source. Avoids needing the full ruby-build toolchain (autoconf,
# bison, etc.) inside the container. Becomes the mise default in 2026.8.0.
#
# DATA_DIR is where mise installs per-repo runtime versions; the
# launcher bind-mounts ~/.cache/leerie/toolchains at /leerie-toolchains so
# installs survive across runs. It is outside the home: nothing is mounted
# beneath the home, which each confined process gets an overlay copy of
# (DESIGN §6 *Every confined process has its own home*). LEERIE_TOOLCHAIN_HOME
# is the toolchain home layer beside it: the toolchain install's HOME, and
# a lower layer of every other confined process's home. SYSTEM_DATA_DIR is where the LTS fallback
# lives (baked below). The resolver checks DATA_DIR first then falls
# through to SYSTEM_DATA_DIR (mise.jdx.dev/mise-cookbook/docker.html).
ENV MISE_NODE_COREPACK=false
ENV MISE_RUBY_COMPILE=false
ENV MISE_DATA_DIR=/leerie-toolchains/mise
ENV LEERIE_TOOLCHAIN_HOME=/leerie-toolchains/home
# The commands' pristine home, filled by the entry (DESIGN §6 *A repository
# command gets nothing the operator handed leerie for itself*).
ENV LEERIE_COMMAND_HOME=/leerie-command-home
ENV MISE_SYSTEM_DATA_DIR=/usr/local/share/mise
# Rootless containerd (Linux + nerdctl without setuid) runs the orchestrator
# inside `unshare --user --map-user=leerie_uid`, which maps outer UID 0 →
# inner UID leerie_uid but leaves outer UID leerie_uid unmapped (appears as
# overflow UID 65534/nobody). Image-layer dirs pre-created and chowned to
# leerie therefore appear unwritable to the process. /tmp is root-owned
# (outer 0 → inner leerie_uid) and always writable. Redirect tools that
# otherwise write to ~/ into /tmp so they don't fail with EACCES.
#
# XDG_CACHE_HOME: rubocop reads this for its cache root
#   (falls back to ~/.cache/rubocop_cache without it).
# MISE_STATE_DIR: mise reads this for tracked-configs and other state
#   (falls back to ~/.local/state/mise without it).
# mise-data, the one bind-mounted cache besides Bundler's, and the package
# stores the orchestrator sets in the state mount (pip, pnpm, Go, Cargo,
# corepack) all have their own env vars and are unaffected by
# XDG_CACHE_HOME.
ENV XDG_CACHE_HOME=/tmp/.cache
ENV MISE_STATE_DIR=/tmp/.mise-state

# Idiomatic version files are opt-in per tool in current mise: a repo with
# `.nvmrc: 20.11.0` would otherwise silently run on the baked LTS. Which
# tools is mise's own list, read from its registry here, never one of
# leerie's (DESIGN §6½ *A repository's runtimes are the ones mise
# discovers*).
COPY scripts/mise-system-config.sh /usr/local/lib/leerie/mise-system-config.sh
RUN /usr/local/lib/leerie/mise-system-config.sh

# Pre-install LTS Node via `mise install --system`: leerie's own, the Node
# the `claude` CLI is installed with below. Lands under
# /usr/local/share/mise/installs/node/<version>. At runtime mise's resolver
# falls through to it from the user dir if a repo declares no Node. No other
# runtime is baked: a repository's are the ones mise discovers from its
# files, installed by its run into the host's MISE_DATA_DIR.
RUN mise install --system node@lts

# Stable PATH symlink for the LTS Node bin. `mise install --system
# node@lts` resolves to a concrete version directory under
# /usr/local/share/mise/installs/node/<version>/ — we symlink it to a
# stable name so PATH and the claude global-install below don't have
# to know the concrete version. The wildcard expansion is safe
# because exactly one node version is installed in this layer.
# corepack is a `#!/usr/bin/env node` script and no node is on PATH yet
# at this layer, so it runs under its own version's node, named
# explicitly (DESIGN §6 *Each Node version's corepack shims go in its
# own `bin`*).
RUN set -eux; \
    node_dir="$(ls -d /usr/local/share/mise/installs/node/*/ | head -n1)"; \
    ln -s "${node_dir%/}" /usr/local/share/mise/installs/node/lts-current; \
    "${node_dir%/}/bin/node" "${node_dir%/}/bin/corepack" enable \
        --install-directory "${node_dir%/}/bin"; \
    test -L "${node_dir%/}/bin/pnpm"

# PATH order (DESIGN §6½ *A repository's pinned runtime is the one its
# commands run*):
#   1. /opt/leerie-vendor/bin — leerie's own CLI, `claude`, alone (linked
#      after its install below). The worker CLI is leerie's, not the
#      repository's: it must never resolve through a mise shim, which picks a
#      version from the caller's cwd and, for a pinned version not yet
#      installed, tries to install it first (measured: `claude --version` in
#      a tree whose `.nvmrc` named an uninstalled 22.19.0 exited 1 on that
#      install). Nothing else lives here, so it shadows no repository tool.
#   2. mise's user-dir shims (MISE_DATA_DIR/shims, populated by `mise
#      install`/`mise reshim`, which shim the image's baked tools too). A
#      shim resolves the version the caller's cwd pins — `.nvmrc`,
#      `.python-version`, `.tool-versions` — so a repository's builds, tests
#      and installs, and a worker's own ad-hoc Bash commands, run the
#      version the repository chose; with nothing pinned it falls through
#      to the next entry. Ahead of every concrete install's `bin`: when the
#      baked LTS Node's `bin` came first, bare `node`/`npm`/`pnpm` were Node
#      24 in a tree pinning 22.19.0 (measured, leerie 0.44.1).
#   3. LTS Node bin: the fallback when nothing is pinned, and the only
#      `node` before any `mise reshim` has run in a fresh MISE_DATA_DIR.
#   4. (then the pre-existing PATH; /usr/bin/python3 is the unpinned Python)
#   5. /home/leerie/.local/bin: where a setup hook puts a tool the workers
#      run (e.g. pre-commit, DESIGN §6½ step 1). Deliberately LAST:
#      image-baked tooling must win, so a user-installed tool can never
#      shadow a baked-in binary. Pinned by tests/test_dockerfile_path.py.
# There is no system shims directory: `mise install --system` makes none
# (measured, leerie 0.44.1: /usr/local/share/mise/shims does not exist).
ENV PATH=/opt/leerie-vendor/bin:/leerie-toolchains/mise/shims:/usr/local/share/mise/installs/node/lts-current/bin:$PATH:/home/leerie/.local/bin

# Claude Code CLI. Leerie enforces ≥ 2.1.22 at runtime (leerie.py:1245) for
# --json-schema. The install is pinned ≥ 2.1.219: that release fixed `claude
# -p` dropping already-produced text when a turn dies on a mid-stream API
# error ("Connection closed mid-response"), which is exactly the transport
# drop leerie's own backoff retry now recovers from (DESIGN §6 *Cleanup on
# abnormal exit*, IMPLEMENTATION §3 "Transient transport disconnect"). The
# image should carry the CLI-side in-session fix so leerie's fresh-session
# backoff is the second line of defense, not the only one. The runtime floor
# is deliberately NOT bumped to 219 — a resilience nicety must not hard-die a
# valid older host CLI the way the --json-schema hard requirement does.
# It was then raised to 2.1.289: on 2.1.280, --dangerously-force-strict-output
# let leaked tool-call markup be decoded into a worker's string field and
# emptied the rest of its answer (DESIGN §7 *Forcing constrained decoding*;
# enforced for that flag only by MIN_CLAUDE_CLI_STRICT_OUTPUT).
# This floor is also how leerie takes a newer CLI, and with it the model a
# worker's alias names (an older CLI resolves `sonnet` or `opus` to an older
# model): a local image is built again when its inputs change, never because
# leerie was released, so raise it to move every host (DESIGN §6 *What leerie
# keeps is keyed on what it was made from*). 2.1.346 is the CLI the local
# images held when that became the rule.
# Installs globally against the LTS Node — lands at
# /usr/local/share/mise/installs/node/lts-current/lib/node_modules
# with a bin link at .../bin/claude, linked into /opt/leerie-vendor/bin,
# first on PATH (above), so `claude` is this install whatever version a
# repository pins.
RUN npm install -g '@anthropic-ai/claude-code@>=2.1.346' \
    && mkdir -p /opt/leerie-vendor/bin \
    && ln -s /usr/local/share/mise/installs/node/lts-current/bin/claude /opt/leerie-vendor/bin/claude \
    && test -x /opt/leerie-vendor/bin/claude

# A pinned JS-API `typescript` for leerie's AST scripts
# (scripts/load-typescript.cjs falls back to it when the tree under test's
# own `typescript` has no compiler API — the TypeScript 7 native port
# exports a version string only; DESIGN §8 *Delivery detection*). The facts
# are syntax-only, so the version need not match the repository's. Exact
# version, verified against npm's dist.integrity (the same sha512, in hex)
# before extraction. Lives outside /opt/leerie-image, which local runs
# bind-mount over. Root-owned and world-readable: every runtime only reads
# it (rootless maps outer root to the running user; rootful runuser leerie
# and Fly/EC2 read via a+rX), so no chown.
ARG BUNDLED_TYPESCRIPT_VERSION=5.9.3
ARG BUNDLED_TYPESCRIPT_SHA512=8e5d6f6733c38a72ebf5e52ddc9feded5e8580d130f508ef04f772b33f4a7d00c3e357d0ac2d98e2f290762694a454f86d795bd511e12e9a7cc2d9ba3394e04b
RUN set -eu; \
    dst=/opt/leerie-vendor/node_modules/typescript; \
    curl -fsSL -o /tmp/typescript.tgz \
      "https://registry.npmjs.org/typescript/-/typescript-${BUNDLED_TYPESCRIPT_VERSION}.tgz"; \
    echo "${BUNDLED_TYPESCRIPT_SHA512}  /tmp/typescript.tgz" | sha512sum -c -; \
    mkdir -p "$dst"; \
    tar -xzf /tmp/typescript.tgz -C "$dst" --strip-components=1 --no-same-owner; \
    rm /tmp/typescript.tgz; \
    chmod -R a+rX /opt/leerie-vendor; \
    node -e "const ts=require('$dst'); if (ts.version!=='${BUNDLED_TYPESCRIPT_VERSION}' || typeof ts.createSourceFile!=='function') process.exit(1)"

# Non-root user matching the host UID/GID so bind-mounted files keep their
# host ownership. Defaults are macOS-typical; the launcher overrides them
# via --build-arg HOST_UID=$(id -u) --build-arg HOST_GID=$(id -g).
ARG HOST_UID=501
ARG HOST_GID=20
# The home is made first, root-owned and 0755, so `useradd -m` neither
# re-owns it nor copies the skeleton into it: rootless maps outer root onto
# the inner leerie, so a root-owned home is the one leerie can write, and a
# home owned by leerie's literal uid is nobody's there (CLAUDE.md's ownership
# trap); the rootful entry chowns it whole. It used to exist already
# because `MISE_DATA_DIR` lay beneath it; it no longer does (DESIGN §6 *Every
# confined process has its own home*).
RUN mkdir -p /home/leerie && chmod 0755 /home/leerie; \
    if ! getent group "${HOST_GID}" >/dev/null 2>&1; then \
      groupadd -g "${HOST_GID}" leerie; \
    fi; \
    useradd -u "${HOST_UID}" -g "${HOST_GID}" -m -s /bin/bash leerie

# Relax git's CVE-2022-24765 safe.directory check inside the container.
# Under Colima/virtiofs the /work bind-mount root reports a gid that
# does not match the leerie user (stat shows /work as 501:1000 vs the
# leerie user's 501:20), which trips the check when worker bash tools
# run `git -C <worktree-subdir> ...` against per-subtask worktree
# subdirs. The container is single-tenant (leerie user only) and /work
# is its only repo, so the system-wide /etc/gitconfig is the cleanest
# mitigation — it applies to every user inside the container with no
# HOME-handling risk (matches the posture of every major CI image).
RUN git config --system --add safe.directory '*'

# /inspect/ holds read-only bind mounts the launcher creates per
# --inspect-dir flag. Pre-created (and owned by leerie) so the mount targets
# exist when nerdctl creates them at runtime.
RUN mkdir -p /inspect && chown leerie:"${HOST_GID}" /inspect

# Pre-create the leerie user's MISE_DATA_DIR and the per-tool cache
# mount targets so the launcher's bind-mounts attach cleanly.
#
# Left root-owned (no chown to leerie here): rootless containerd's
# `unshare --user --map-user=$(id -u leerie)` maps only outer UID 0 ->
# inner leerie. A dir owned by leerie's literal UID has no entry in that
# map and appears as nobody/65534 to the remapped process — traversable,
# not writable. Root-owned dirs map correctly (outer 0 -> inner leerie),
# the same mechanism that already makes bind mounts like /work writable
# with no chown. container-entry.sh's rootful branch chowns these to
# leerie at runtime instead, since the rootful `runuser -u leerie` drop
# is a real uid switch with no remap to rely on.
RUN mkdir -p /leerie-toolchains/mise /leerie-toolchains/home \
             /home/leerie/.local/state/mise \
             /home/leerie/.cache/leerie/pnpm-store \
             /home/leerie/.cache/leerie/pip \
             /home/leerie/.cache/leerie/go-mod \
             /home/leerie/.cache/leerie/cargo \
             /home/leerie/.cache/leerie/corepack \
             /home/leerie/.cache/rubocop_cache \
             /home/leerie/.cache/selenium \
             /home/leerie/.gnupg \
    && chmod 700 /home/leerie/.gnupg
# mise install --system (above, before useradd) runs as root and creates
# /tmp/.cache/mise/ (via XDG_CACHE_HOME=/tmp/.cache) owned by root:root.
# On Fly Machines the rootfs preserves this ownership; the leerie user
# then gets EACCES when `mise install` tries to write its download cache.
#
# Chowning to leerie is not enough on its own, and is actively wrong under
# rootless containerd: container-entry.sh's privilege drop there is
# `unshare --user --map-user=$(id -u leerie) ...`, which remaps only
# outer UID 0 -> inner leerie. A directory explicitly chowned to leerie's
# own (non-zero) UID is NOT covered by that remap, so it appears owned by
# nobody/65534 to the remapped process — traversable via its mode-755
# "other" bits (read/execute), but not writable (no write bit for
# "other"). That silently breaks every OTHER tool that tries to create
# its own subdir under XDG_CACHE_HOME here (observed for corepack —
# see COREPACK_HOME below — and for tree-sitter-language-pack's
# download-cache lock). Chasing each offender down with its own
# dedicated, separately-mounted cache dir doesn't scale.
#
# Fix it once, generally: make /tmp/.cache itself world-writable with the
# sticky bit — the same posture /tmp itself already has (`drwxrwxrwt`) —
# so any UID, real or remapped, can create new entries under it
# regardless of who "owns" the directory. This container is single-tenant
# (leerie's own processes only), so there is no security cost to the
# permissive mode; the chown is kept alongside it for the plain
# rootful/Fly path where UIDs aren't remapped at all.
RUN chown -R leerie: /tmp/.cache \
    && chmod -R a+rwX /tmp/.cache \
    && chmod 1777 /tmp/.cache

# Where leerie's own code is: mounted there by a local launch, baked there by
# the last stage. Outside /work so the remote-seed phase can `rm -rf /work`
# without clobbering the orchestrator code.
RUN mkdir -p /opt/leerie-image

# The orchestrator's bytecode, for the scripts that import it: the hook runs
# before every Bash call of every acting worker, and none of them can write
# bytecode beside the read-only code (DESIGN §9 *A script that imports the
# orchestrator never compiles it*). Empty here: the orchestrator fills it at
# run time with its own interpreter (`_ensure_orchestrator_bytecode`). Beside
# /opt/leerie-image, not in it, since a local run mounts its code there.
# Root-owned, never chowned to leerie here: rootless maps outer root to the
# orchestrator's inner leerie, and leerie's image uid to nobody. The rootful
# guard in container-entry.sh chowns it to leerie at run time.
RUN mkdir -m 0755 /opt/leerie-bytecode
# /work must be writable by leerie for the orchestrator to create
# /work/.leerie on remote (Fly Machine) runs. Local runs bind-mount
# $(pwd):/work which masks the image's /work permission; remote runs
# use the image's /work directly, so it must be owned by leerie.
RUN mkdir -p /work && chown leerie:"${HOST_GID}" /work

# Intentionally NO `USER leerie` directive — ENTRYPOINT runs as root so
# scripts/container-entry.sh can create /sys/fs/cgroup/leerie.slice and
# launch the root cgroup broker (scripts/cgroup-broker.py) before dropping
# privilege via `runuser -u leerie -- ...`. The broker does per-worker
# cgroup enrollment/limit-setting, which non-root code cannot (DESIGN §6
# *Memory containment*): the kernel keeps controller limit files root-owned
# in delegated subtrees, and cross-scope task migration needs write on the
# common-ancestor cgroup the leerie user doesn't own. Without root at PID 1
# the broker can't run and per-worker memory/PID containment is off — the
# orchestrator's fail-closed gate then stops the run. The orchestrator
# itself runs as leerie via that runuser drop (local nerdctl) or via
# Popen(user="leerie") in the launcher's ssh-console wrapper (Fly).
WORKDIR /work

ENTRYPOINT ["/opt/leerie-image/scripts/container-entry.sh"]

# Bake the orchestrator source into the image at /opt/leerie-image/ so the
# image is self-contained on Fly.io Machines (no host bind mount available):
# the same path a local launch mounts its copy at, so
# /opt/leerie-image/orchestrator/leerie.py works identically in both modes.
# COPY runs as root; chown transfers ownership to leerie.
FROM software
ARG HOST_GID=20
COPY orchestrator/ /opt/leerie-image/orchestrator/
COPY scripts/ /opt/leerie-image/scripts/
COPY prompts/ /opt/leerie-image/prompts/
COPY .claude-plugin/ /opt/leerie-image/.claude-plugin/
RUN chown -R leerie:"${HOST_GID}" /opt/leerie-image
