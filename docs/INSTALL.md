# Installing Leerie

Leerie runs entirely inside a container — the Ctrl-C cleanup guarantee
comes from the kernel tearing down the container's PID namespace, not
Python heuristics (`DESIGN.md` §6, `IMPLEMENTATION.md` §0.5). Below:
one-time container-runtime setup per OS, then installing leerie itself.

## Kernel requirement: Landlock

Leerie confines every worker with Landlock (DESIGN §6 *A worker writes only
where it is granted (I5)*) and never runs one unconfined. The kernel that
runs the container — the Colima VM on macOS, the host on Linux, the Fly or
EC2 machine — needs Landlock ABI 3 or later: Linux 6.2+ with `landlock`
among the active LSMs. Check with:

```bash
cat /sys/kernel/security/lsm     # must list landlock
```

Without it the run stops at the confinement check every entry runs
(`_require_confinement`: a fresh run, `resume` and `--phase`), naming the
kernel's ABI.

## Runtime requirement: user namespaces and the `leerie-container` profile

Every confined process also runs in namespaces of its own, and every
held-out acceptance run in a sandbox that dies with it (DESIGN §6 *A
held-out evaluation runs alone, in a world that dies with it (I3)*). The
confinement shim builds them in an unprivileged user namespace, so the
container must allow one:

- the launcher passes `--security-opt seccomp=unconfined` on every local
  run (the shim installs its own, stricter, seccomp filter per process);
- where the kernel runs AppArmor (Ubuntu, Debian; on macOS, Colima's VM),
  the container runs under the `leerie-container` profile
  (`scripts/apparmor/leerie-container`). The launcher loads it the first
  time, from a terminal (it asks for sudo); without a terminal it stops and
  prints the two commands:

```bash
sudo install -m 0644 scripts/apparmor/leerie-container /etc/apparmor.d/leerie-container
sudo apparmor_parser -r -W /etc/apparmor.d/leerie-container
# Colima: colima ssh -- sudo tee /etc/apparmor.d/leerie-container < scripts/apparmor/leerie-container
#         colima ssh -- sudo apparmor_parser -r -W /etc/apparmor.d/leerie-container
```

The confinement check every entry runs (`_require_confinement`: a fresh
run, `resume` and `--phase`) builds a sandbox before any worker or
repository command runs and stops the run, naming the missing flag or
profile, when it cannot. Measured on rootless and
rootful containerd on Linux; Colima, EC2 and Fly are not yet measured and
fail closed the same way (a Fly machine whose kernel offers no user
namespaces does not start a run).

## macOS

```bash
curl -fsSL https://raw.githubusercontent.com/enricai/leerie/main/scripts/install.sh | bash
```

Auto-installs and starts Colima, sized to half your host's CPU/RAM
(clamped 2–8 cores / 4–16 GB — Colima's 2-CPU/2-GB default OOMs under
leerie's parallel-worker load). For a pre-installed runtime (CI /
dotfiles), pass `--no-runtime-install` (`LEERIE_NO_RUNTIME_INSTALL=1`):

```bash
brew install colima
colima start --runtime containerd --mount-type virtiofs --cpu 4 --memory 8
curl -fsSL https://raw.githubusercontent.com/enricai/leerie/main/scripts/install.sh | bash -s -- --no-runtime-install
```

Don't `brew install nerdctl` (Colima provides it; the launcher runs
`colima nerdctl install`). Resize: `colima stop && colima start --cpu 6
--memory 12 --runtime containerd --mount-type virtiofs`.

### Memory pressure: swap configuration

Colima's default VM has **zero swap**, so parallel workers can exhaust RAM
before the kernel reacts — the OOM killer hits `nerdctl`/`lima-guestagent`
first (`FATA[NNNN] exit status 255`, no diagnostic). **Fix:** 4 GB of swap
plus `vm.swappiness=10` via Colima's `provision:` hook — written
automatically on a fresh install (an existing `colima.yaml` is never
mutated; the installer logs the block to paste in instead):

```yaml
# leerie:swap-provision-v1 BEGIN
provision:
  - mode: system
    script: |
      set -eu
      SWAPFILE=/var/swapfile
      SWAPSIZE_GB=4
      if [ ! -f "$SWAPFILE" ]; then
        fallocate -l "${SWAPSIZE_GB}G" "$SWAPFILE"
        chmod 600 "$SWAPFILE"
        mkswap "$SWAPFILE"
      fi
      if ! swapon --show=NAME --noheadings | grep -qx "$SWAPFILE"; then
        swapon "$SWAPFILE"
      fi
      sysctl -w vm.swappiness=10
# leerie:swap-provision-v1 END
```

Replace any `provision: null`/`provision: []` line in an existing
`colima.yaml` with the block above, then `colima stop && colima start`
(authoritative copy: `_runtime_colima_swap_yaml` in
`scripts/runtime-install.sh`). Verify: `colima ssh -- free -h` should show
`Swap: 4.0Gi 0B 4.0Gi`; only `colima delete` removes it.

**Bind-mount scope:** Colima auto-shares only `/Users/$USER` (leerie warns
at preflight if outside it). Widen via `mounts:` in `colima.yaml`, then
`colima restart`.

## Linux

Containerd runs natively — no VM, **rootless** (DESIGN §6): runtime,
workers, and cgroup containment live under your user's systemd slice, no
root daemon.

**Debian/Ubuntu** — the one-line installer auto-installs and verifies the
full rootless stack (containerd, RootlessKit, slirp4netns, uidmap, pinned
nerdctl v2.3.1, CNI plugins, BuildKit):

```bash
curl -fsSL https://raw.githubusercontent.com/enricai/leerie/main/scripts/install.sh | bash
```

**Fedora/RHEL and Arch** — auto-install isn't wired yet: install
prerequisites by hand, then do **Rootless mode (manual)** below and
re-run with `--no-runtime-install`.

- Fedora/RHEL: `sudo dnf install -y containerd rootlesskit slirp4netns shadow-utils`; Arch: `sudo pacman -S containerd nerdctl rootlesskit slirp4netns buildkit cni-plugins`

### Rootless mode (manual)

Exactly what the Debian/Ubuntu auto-install runs (versions pinned in
`scripts/runtime-install.sh`):

```bash
# 1. Runtime + rootless prerequisites
sudo apt-get update
sudo apt-get install -y containerd rootlesskit slirp4netns uidmap dbus-user-session

# 2. nerdctl (also ships containerd-rootless-setuptool.sh, used in step 6)
NERDCTL_VERSION=2.3.1
ARCH="$(dpkg --print-architecture 2>/dev/null || uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')"
curl -L "https://github.com/containerd/nerdctl/releases/download/v${NERDCTL_VERSION}/nerdctl-${NERDCTL_VERSION}-linux-${ARCH}.tar.gz" \
  | sudo tar -C /usr/local/bin -xz

# 3. CNI plugins -> /opt/cni/bin (nerdctl run needs these)
CNI_VERSION=v1.9.1
sudo mkdir -p /opt/cni/bin
curl -L "https://github.com/containernetworking/plugins/releases/download/${CNI_VERSION}/cni-plugins-linux-${ARCH}-${CNI_VERSION}.tgz" \
  | sudo tar -C /opt/cni/bin -xz

# 4. BuildKit -> ~/.local (must precede step 6's install-buildkit-containerd)
BUILDKIT_VERSION=v0.31.2
curl -L "https://github.com/moby/buildkit/releases/download/${BUILDKIT_VERSION}/buildkit-${BUILDKIT_VERSION}.linux-${ARCH}.tar.gz" \
  | tar -C "$HOME/.local" -xz
command -v buildkitd   # must print a path before continuing

# 5. Subuid/subgid (idempotent — skip if already in /etc/subuid)
sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "$(id -un)"

# 6a. containerd keeps each namespace's content its own (only when the file
#     does not exist yet; otherwise add the two lines to it). DESIGN §6
#     *The content store*.
mkdir -p ~/.config/containerd
[ -e ~/.config/containerd/config.toml ] || printf '%s\n' 'version = 2' '' \
  '[plugins."io.containerd.metadata.v1.bolt"]' \
  '  content_sharing_policy = "isolated"' > ~/.config/containerd/config.toml

# 6. Rootless containerd + BuildKit worker (as your user, NOT sudo);
#    install-buildkit-containerd is the containerd-worker variant leerie needs.
containerd-rootless-setuptool.sh install
CONTAINERD_NAMESPACE=default containerd-rootless-setuptool.sh install-buildkit-containerd
sudo loginctl enable-linger "$(id -un)"   # survive logout

# 7. Verify (both should succeed: "Hello from Docker!" and a worker row)
nerdctl run --rm hello-world
buildctl --addr unix:///run/user/$(id -u)/buildkit-default/buildkitd.sock debug workers
```

Then re-run the installer with `--no-runtime-install`.

**An install made before the installer wrote this file** has containerd's default
`content_sharing_policy = "shared"`, and leerie warns before each
repository build: a build that names one of leerie's images by its digest
can read it from another namespace. To close it, add to
`~/.config/containerd/config.toml` (into its
`[plugins."io.containerd.metadata.v1.bolt"]` table if it has one):

```toml
[plugins."io.containerd.metadata.v1.bolt"]
  content_sharing_policy = "isolated"
```

then, when no leerie run or other container is running, `systemctl --user
restart containerd` (it stops every running container). Leerie never edits
the file or restarts containerd itself.

**Optional: `gh`** enables automatic PR creation at the end of a run
(without it, leerie prints a `gh pr create` command to run manually).
Install from https://cli.github.com, then `gh auth login`.

## Fly.io runtime (optional)

`--runtime fly` (or `LEERIE_RUNTIME=fly`; never `leerie.toml`)
routes each worker through Fly.io Machines instead of local `nerdctl`.
Prerequisites: `flyctl` authenticated (`flyctl auth login` — auto-installed
on first use, or `brew install flyctl`) and a billed Fly.io account (no
free tier). First use handles the rest: creates the Fly app
(`LEERIE_FLY_APP`/`--fly-app`), builds+pushes the image, and provisions a
Machine per worker.

**Disk sizing:** default 8 GB volume at `/work`; on `ENOSPC`, raise via `--fly-disk-gb 50` (or `FLY_VM_DISK_GB`). **Orchestrator dies
mid-run:** `leerie finalize <run-id> --force` SSHes in and proceeds with
the normal push+PR flow (`IMPLEMENTATION.md` §7). **`--local-build`**
(rarely needed) builds locally instead — needs a host Docker daemon authed
to `registry.fly.io`; not nerdctl-in-Colima.

## EC2 runtime

`--runtime ec2` provisions an AWS EC2 instance, seeds it, runs the
orchestrator detached, auto-finalizes (push + PR, like Fly) and tears it
down on exit — the EC2 counterpart to `--runtime fly`.

**Zero-config.** With no `LEERIE_EC2_*` set, a fresh account needs only
credentials:

```bash
aws sso login --profile X
leerie "task" --runtime ec2 --aws-profile X     # add --aws-region R if the profile has none
```

On first use leerie bakes an AMI from the stock Debian 13 image so it
matches the container image (several minutes, once; DESIGN §6 *Image
delivery*), then reuses it until the leerie version or its baked-in
sources change. It also creates or reuses, each tagged
`leerie:managed=true`:

- a key pair `leerie-ssh`, whose private key is kept at
  `~/.leerie/.ec2-keys/<account>/<region>/leerie-ssh.pem` (mode 600) and
  shared by every repo;
- a security group `leerie-ssh` admitting tcp/22 only from your egress IP
  as a `/32` (rules are added per IP, never revoked; set
  `LEERIE_EC2_SSH_CIDR` to choose the CIDR yourself);
- an instance profile `leerie-ssm` with `AmazonSSMManagedInstanceCore`, so
  Session Manager works without Default Host Management Configuration;
- a public subnet of the default VPC.

`leerie prune` lists them (dry-run) and `leerie prune --apply` deletes
them: AMIs older than its `--older-than` cutoff (default 14 days; the AMI
built from the current leerie sources is always kept) with their snapshots, and the key pair,
security group and instance profile whenever no instance still uses them.
The next run recreates whatever it needs. It never touches a resource
without leerie's tag.

Prerequisites: AWS CLI v2 (`brew install awscli`; not auto-installed, it
commonly needs `sudo`) and credentials resolving via `aws sts
get-caller-identity` (preflight prints `aws sso login` if expired/missing)
— same precedence as the AWS CLI/SDKs: env vars > named profile > EC2
instance role; region: `AWS_REGION` > `AWS_DEFAULT_REGION` > profile
`region`. `LEERIE_AWS_REGION`/`LEERIE_AWS_PROFILE` are **leerie's own**
knobs for which region/profile it uses to provision machines. The account
needs a default VPC, else set `LEERIE_EC2_SUBNET_ID` (or run `aws ec2
create-default-vpc`). The identity needs the EC2/SSM/IAM actions listed in
DESIGN §6 *IAM actions required*.

Six `RunInstances` parameters are **optional overrides** of those defaults.
**CLI flag > env var > default** (never `leerie.toml`: the machine, its
network and its identity are yours, and a key there stops the launcher):

| Var | CLI flag | Default |
|---|---|---|
| `LEERIE_EC2_AMI` | `--ec2-ami` | baked/reused tagged AMI |
| `LEERIE_EC2_INSTANCE_TYPE` | `--ec2-instance-type` | `m5.xlarge` |
| `LEERIE_EC2_KEY_NAME` | `--ec2-key-name` | created/reused `leerie-ssh` |
| `LEERIE_EC2_SECURITY_GROUP` | `--ec2-security-group` | created/reused `leerie-ssh` group |
| `LEERIE_EC2_SUBNET_ID` | `--ec2-subnet-id` | default-VPC public subnet |
| `LEERIE_EC2_INSTANCE_PROFILE` | `--ec2-instance-profile` | created/reused `leerie-ssm` |

```bash
# Optional overrides:
export LEERIE_AWS_REGION=us-east-1
export LEERIE_EC2_INSTANCE_TYPE=t3.large
# Your own key pair: also say where its private half is.
export LEERIE_EC2_KEY_NAME=my-key LEERIE_EC2_SSH_KEY_FILE=~/.ssh/my-key.pem
leerie "task" --runtime ec2
```

An operator-built AMI (`LEERIE_EC2_AMI`) skips the bake. It must provide
what the baked image does: the container image's toolchain under
`/opt/leerie-image/`, a `leerie` user, an `ec2-user` login that receives
the instance's key pair and has passwordless sudo, `rsync`, and the SSM
agent.

## What leerie mounts into the container

| Host path | Container path | Mode | Purpose |
|---|---|---|---|
| Each workspace repository's top level (with no `--repo` or manifest, the repo you are in) | `/work/<alias>` | ro | One mount per repository; the container starts in `/work`. Worktrees live in the state dir. Fly and EC2 seed their one checkout at `/work` instead. |
| Resolved host state dir | `/leerie-state` | rw | Default `$HOME/.leerie/<name>/` (`LEERIE_STATE_DIR`), where `<name>` is the repo's basename unless a [workspace](USAGE.md#working-across-several-repositories) names it otherwise; outside the repo, no `.gitignore` needed. |
| A copy of the leerie install's code, taken at launch | `/opt/leerie-image` | ro | Edits picked up by the next launch without a rebuild; a running run keeps the code it started with, so upgrading never changes it. |
| Scratch `~/.claude.json`/`.claude/`/credential | `/home/leerie/.claude*` | rw | `projects[]`-stripped; avoids a shared-file corruption race. Credential: token > Keychain > disk. |
| Scratch git/SSH/GPG config | `/home/leerie/.<same>` | rw | Private copies vanish on exit. |
| Each `--inspect-dir` path | `/inspect/<basename>` | ro | Read-only context for inspect-bucket workers. |

Container-side writes are lost on exit; `/leerie-state` is the source of
truth for run cost and structure.

## Troubleshooting

- **Skip runtime/CLI auto-install** — `--no-runtime-install` /
  `--no-claude-install` (`LEERIE_NO_RUNTIME_INSTALL=1`/
  `LEERIE_NO_CLAUDE_INSTALL=1`); both print a manual hint and exit 1.
- **Linux rootless install errors** — `buildctl`/`buildkitd` not found:
  install BuildKit (step 4); CNI plugin "bridge" missing: step 3;
  `rootlesskit`/`RootlessKit failed`: step 1, else subuid/subgid (step 5).
- **"Colima VM is not running"** — `colima start --runtime containerd
  --mount-type virtiofs --cpu 4 --memory 8`.
- **"nerdctl cannot reach the container runtime"** — macOS: restart with
  `--runtime containerd` (not `docker`). Linux: check `systemctl --user
  status containerd` and PATH.
- **`FATA[NNNN] exit status 255`** — Colima's `nerdctl`/`lima-guestagent`
  was OOM-killed (`colima ssh -- sudo dmesg | grep oom-killer`); add swap
  (*Memory pressure* above).
- **"worker cgroup containment could not be enabled"** — on rootless
  Linux + systemd + cgroup v2, confirm
  `.../user@$(id -u).service/cgroup.subtree_control` has `pids`/`memory`,
  else `--dangerously-allow-uncapped` (DESIGN §6).
- **"$HOME/.claude not found"** — run `claude --version` once first.
- **Permission denied on `.leerie/`** — UID mismatch after copying the
  image elsewhere; `nerdctl --namespace leerie image rm` the `leerie/…`
  name that `nerdctl --namespace leerie images` lists, and re-run.
- **Slow `npm install`/`vitest` on macOS** — confirm `--mount-type
  virtiofs`; see *bind-mount scope* above if a path appears empty.
- **`gh: command not found` on push** — `~/.gitconfig`'s helper hard-codes
  a macOS Homebrew path; `gh auth setup-git` on the host fixes it.
- **Invoking leerie from a git worktree** — its `.git` points outside
  its `/work/<alias>` mount; invoke from (or name with `--repo`) the main
  checkout instead.

## Uninstalling

```bash
# leerie keeps its images in the containerd namespace `leerie`; up to 0.43.0
# they were in `default`
nerdctl --namespace leerie image rm $(nerdctl --namespace leerie images -q)
rm -rf ~/.leerie ~/.local/bin/leerie

# Optional: remove the runtime.
brew uninstall colima && rm -rf ~/.colima   # macOS
# Linux: use your distro's package manager to remove containerd + nerdctl.
```
