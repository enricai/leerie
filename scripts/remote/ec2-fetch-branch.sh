#!/usr/bin/env bash
# scripts/remote/ec2-fetch-branch.sh — EC2 counterpart to fetch-branch.sh:
# stream a completed leerie run branch and its state back from an EC2
# instance to the host repository.
#
# Same four steps as fetch-branch.sh (run discovery, git-bundle
# stream-back, run-state tar stream-back, naming a recorded capture),
# transport substituted per DESIGN §6
# "Transport substitution for `flyctl ssh console`":
#
#   - Small text commands (run discovery, branch-existence probe,
#     subtask-ref listing) go over `ec2_remote_exec` (SSH,
#     ec2-lib.sh). Its callers here capture that stdout via bash command
#     substitution, which is fine for short text output but is NOT
#     binary-safe (it drops trailing newlines/NUL bytes) — it must never
#     be used to carry bundle/tar bytes.
#   - Bulk binary data (the git bundle, the run-state tar) goes over
#     plain `ssh` directly — the same
#     "closer textual analog to `flyctl ssh console`" transport
#     ec2_tar_pipe uses for the upload direction (DESIGN §6). ec2_tar_pipe
#     itself is upload-only (host stdin -> instance tar -x), so this file
#     defines a small local download counterpart (_ec2_fetch_ssh) that
#     runs a remote command over ssh and streams its raw stdout straight
#     to a host-side file descriptor, preserving binary safety exactly
#     like fetch-branch.sh's `_fetch_machine_exec ... > host_bundle`.
#
# Called from ec2-provision.sh's _try_fetch_state_for_ec2_teardown hook
# (see that function's docstring): sources this file and calls
# fetch_state_ec2(), the EC2 analog of fetch-branch.sh's fetch_branch().
#
# Usage:
#
#   source scripts/remote/ec2-lib.sh
#   source scripts/remote/ec2-fetch-branch.sh
#   fetch_state_ec2        # blocks until fetch is complete
#
# Environment variables consumed:
#
#   LEERIE_EC2_INSTANCE_ID — id of the running EC2 instance
#   LEERIE_EC2_SSH_TARGET  — ssh(1) destination for the instance (e.g.
#                            "ec2-user@<public-ip>" or an ssh_config Host
#                            alias) — resolving an instance id to a
#                            reachable address is provisioning's job, same
#                            as ec2_tar_pipe's own <ssh-target> argument.
#   USER_REPO               — absolute path to the local git repo
#   LEERIE_STATE_HOST_DIR   — optional override for the host state root
#                            (default: USER_REPO/.leerie)
#   LEERIE_SEED_TIMEOUT_S   — stall timeout for the ssh bulk transfers
#                            (default 600s, via _seed_timeout_prefix)
#
# Exports (set by fetch_state_ec2 on success):
#   LEERIE_REMOTE_RUN_ID  — the run-id of the completed run on the instance

set -euo pipefail

_EC2_FETCH_BRANCH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
. "$_EC2_FETCH_BRANCH_DIR/_log.sh"
# host_publish_fetched_run_branch: the run branch the user receives is the
# settled tip, as on every bring-back (DESIGN §6 *A remote run's fetch
# publishes the same tip*).
# shellcheck source=scripts/host-finalize.sh
. "$_EC2_FETCH_BRANCH_DIR/../host-finalize.sh"
# ec2_remote_exec / ec2_tar_pipe / require_aws / _seed_timeout_prefix.
# Guard against double-sourcing clobbering an already-loaded ec2-lib.sh
# (mirrors ec2-seed-repo.sh's independent-sourceability requirement).
if ! command -v ec2_remote_exec >/dev/null 2>&1; then
  # shellcheck disable=SC1091
  . "$_EC2_FETCH_BRANCH_DIR/ec2-lib.sh"
fi

# ---------------------------------------------------------------------------
# _ec2_fetch_ssh <remote-cmd>
#
# Run <remote-cmd> on the instance over plain ssh and stream its raw
# stdout to this function's own stdout, unmangled — the download-
# direction counterpart to ec2_tar_pipe's upload-only pipe. Binary-safe
# (no bash command substitution in the data path), so callers redirect
# this function's stdout straight to a host-side file, exactly like
# fetch-branch.sh's `_fetch_machine_exec ... > host_bundle`.
#
# Wrapped in $(_seed_timeout_prefix) so a stalled session yields rc
# 124/137 instead of hanging. Returns the remote command's exit code
# (ssh forwards it natively).
#
# Runs under `sudo -n`: the login is ec2-user, and the run state and repo it
# reads were written by leerie (DESIGN §6 "Neither transport lands as root").
# ---------------------------------------------------------------------------
_ec2_fetch_ssh() {
  local remote_cmd="$1"
  local _to=""
  _to="$(_seed_timeout_prefix)"
  local _id=() _a
  while IFS= read -r _a; do _id+=("$_a"); done < <(ec2_ssh_identity_args; ec2_ssh_known_hosts_args)
  $_to ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new \
    ${_id[@]+"${_id[@]}"} \
    "$LEERIE_EC2_SSH_TARGET" "sudo -n $remote_cmd"
}

# ---------------------------------------------------------------------------
# fetch_state_ec2
#
# Find the completed run on the instance, stream its git branch and
# state directory back to the host repo. EC2 analog of fetch-branch.sh's
# fetch_branch().
# ---------------------------------------------------------------------------
fetch_state_ec2() {
  local instance_id="${LEERIE_EC2_INSTANCE_ID:-}"
  if [ -z "$instance_id" ]; then
    remote_log "fetch_state_ec2: LEERIE_EC2_INSTANCE_ID is not set"
    return 1
  fi
  if [ -z "${LEERIE_EC2_SSH_TARGET:-}" ]; then
    remote_log "fetch_state_ec2: LEERIE_EC2_SSH_TARGET is not set"
    return 1
  fi
  if [ -z "${USER_REPO:-}" ]; then
    remote_log "fetch_state_ec2: USER_REPO is not set"
    return 1
  fi
  if command -v require_aws >/dev/null 2>&1; then
    require_aws || return 1
  elif ! command -v aws >/dev/null 2>&1; then
    remote_log "fetch_state_ec2: aws CLI not found on PATH"
    return 1
  fi

  remote_log "remote: fetching completed run from instance $instance_id (ec2) ..."

  # --- Step 1: discover the completed run-id on the instance ---------------
  # Identical discovery script to fetch-branch.sh's Step 1 (finished_at
  # set, pushed_at absent, newest-mtime wins), run over ec2_remote_exec
  # (text-only output — safe for command substitution).
  local run_id run_branch working_branch run_no_push
  local discover_output
  discover_output="$(ec2_remote_exec "$instance_id" 'python3 -I -c "
import os, json, sys

runs_dir = \"/work/.leerie/runs\"
if not os.path.isdir(runs_dir):
    sys.exit(1)

best = None
best_mtime = 0
for name in os.listdir(runs_dir):
    rj = os.path.join(runs_dir, name, \"run.json\")
    if not os.path.isfile(rj):
        continue
    try:
        d = json.load(open(rj))
    except Exception:
        continue
    if not d.get(\"finished_at\"):
        continue
    # A run.json written before the repos map holds the fields flat.
    repos = d.get(\"repos\") or {\"\": d}
    entries = [r for r in repos.values() if isinstance(r, dict)]
    if entries and all(r.get(\"pushed_at\") for r in entries):
        continue
    mtime = os.stat(rj).st_mtime
    if mtime > best_mtime:
        best_mtime = mtime
        best = (name, (entries[0].get(\"branch\") if entries else \"\") or \"\", d.get(\"working_branch\", \"\"),
                \"true\" if d.get(\"no_push\") else \"false\")

if best is None:
    print(\"ERROR: no completed unpushed run found on machine\")
    sys.exit(1)

print(best[0])
print(best[1])
print(best[2])
print(best[3])
"')" || {
    remote_log "fetch_state_ec2: failed to discover completed run on instance $instance_id"
    echo "  Output: $(_terminal_safe "$discover_output")" >&2
    return 1
  }

  if grep -q "^ERROR:" < <(printf '%s\n' "$discover_output"); then
    remote_log "fetch_state_ec2: $(_terminal_safe "$discover_output")"
    return 1
  fi

  run_id="$(printf '%s' "$discover_output" | sed -n '1p')"
  run_branch="$(printf '%s' "$discover_output" | sed -n '2p')"
  # shellcheck disable=SC2034  # parsed to keep the field
  # indices aligned with the python emitter above; not read here
  working_branch="$(printf '%s' "$discover_output" | sed -n '3p')"
  # shellcheck disable=SC2034  # deliberately NOT consumed — see
  # the 'run.json.no_push is no proxy' note below
  run_no_push="$(printf '%s' "$discover_output" | sed -n '4p')"

  if [ -z "$run_id" ] || [ -z "$run_branch" ]; then
    remote_log "fetch_state_ec2: could not parse run-id or branch from instance output"
    echo "  Output was: $(_terminal_safe "$discover_output")" >&2
    return 1
  fi

  remote_log "remote: discovered run $run_id (branch: $run_branch)"
  export LEERIE_REMOTE_RUN_ID="$run_id"

  # --- Step 2: stream the run branch via git bundle -------------------------
  # Same two skip scenarios as fetch-branch.sh's Step 2 (cleared-but-empty
  # terminal-state run; other early-failure). run.json.no_push is no
  # proxy: a --no-push run has a branch too.
  local _branch_present="false"
  # Every branch of the run lives in the run's own repository on the
  # instance (DESIGN §6 *The run's own repository*), never in /work's.
  # `repo.<alias>`: the alias the launcher resolved and gave the instance
  # (DESIGN §6 *The workspace*).
  local _run_repo="/work/.leerie/runs/$run_id/repo.${REPO_ALIAS:?the launcher sets REPO_ALIAS}"
  if ec2_remote_exec "$instance_id" \
       "git --git-dir=$_run_repo rev-parse --verify refs/heads/$run_branch" >/dev/null 2>&1; then
    _branch_present="true"
  fi

  local _subtask_refs=""
  local _subtask_prefix="leerie/subtasks/${run_id}/"
  _subtask_refs="$(ec2_remote_exec "$instance_id" \
    "git --git-dir=$_run_repo for-each-ref --format='%(refname:short)' refs/heads/${_subtask_prefix}" \
    2>/dev/null || true)"

  if [ "$_branch_present" = "false" ] && [ -z "$_subtask_refs" ]; then
    remote_log "remote: run branch $run_branch not present on instance; skipping bundle"
  else
    local _bundle_refs=""
    if [ "$_branch_present" = "true" ]; then
      _bundle_refs="$run_branch"
    fi
    local _ref
    for _ref in $_subtask_refs; do
      [ -n "$_ref" ] || continue
      _bundle_refs="$_bundle_refs $_ref"
    done
    _bundle_refs="${_bundle_refs# }"

    local host_bundle
    host_bundle="$(mktemp "${TMPDIR:-/tmp}/leerie-ec2-bundle-XXXXXX.bundle")"
    # shellcheck disable=SC2064
    trap "rm -f '$host_bundle'" RETURN

    local _subtask_count=0
    for _ref in $_subtask_refs; do
      [ -n "$_ref" ] || continue
      _subtask_count=$((_subtask_count + 1))
    done
    if [ "$_branch_present" = "true" ] && [ "$_subtask_count" -gt 0 ]; then
      remote_log "remote: streaming git bundle for $run_branch (+ $_subtask_count subtask branch(es)) ..."
    elif [ "$_branch_present" = "true" ]; then
      remote_log "remote: streaming git bundle for $run_branch ..."
    else
      remote_log "remote: streaming git bundle for $_subtask_count subtask branch(es) (run branch absent) ..."
    fi

    if ! _ec2_fetch_ssh "git --git-dir=$_run_repo bundle create - $_bundle_refs" \
         > "$host_bundle" 2>/dev/null; then
      if [ "$_branch_present" = "true" ] && [ "$_subtask_count" -gt 0 ]; then
        remote_log "fetch_state_ec2: full bundle failed; retrying with run branch only"
        if ! _ec2_fetch_ssh "git --git-dir=$_run_repo bundle create - $run_branch" \
             > "$host_bundle" 2>/dev/null; then
          remote_log "fetch_state_ec2: failed to create git bundle on instance $instance_id"
          rm -f "$host_bundle"
          return 1
        fi
        _subtask_refs=""
      else
        remote_log "fetch_state_ec2: failed to create git bundle on instance $instance_id"
        rm -f "$host_bundle"
        return 1
      fi
    fi

    if [ ! -s "$host_bundle" ]; then
      remote_log "fetch_state_ec2: git bundle is empty — run branch may not exist on instance"
      rm -f "$host_bundle"
      return 1
    fi

    if ! git -C "$USER_REPO" bundle verify "$host_bundle" >/dev/null 2>&1; then
      remote_log "fetch_state_ec2: bundle verification failed — possible transfer corruption"
      rm -f "$host_bundle"
      return 1
    fi

    local _fetch_refspecs=""
    if [ "$_branch_present" = "true" ]; then
      # Under a ref of its own: the user's branch is set from it only once
      # the run's state is home (Step 3).
      _fetch_refspecs="+$run_branch:refs/leerie/incoming/$run_id"
    fi
    for _ref in $_subtask_refs; do
      [ -n "$_ref" ] || continue
      _fetch_refspecs="$_fetch_refspecs +$_ref:$_ref"
    done

    # shellcheck disable=SC2086
    if ! git -C "$USER_REPO" fetch --no-recurse-submodules "$host_bundle" \
           $_fetch_refspecs 2>/dev/null; then
      remote_log "fetch_state_ec2: git fetch from bundle failed"
      rm -f "$host_bundle"
      return 1
    fi
    rm -f "$host_bundle"
    if [ "$_branch_present" = "true" ]; then
      remote_log "remote: run branch $run_branch fetched to host under refs/leerie/incoming/$run_id"
    else
      remote_log "remote: subtask branches fetched to host"
    fi
  fi

  # --- Step 3: stream the .leerie run state directory back -------------------
  local host_leerie_runs
  if [ -n "${LEERIE_STATE_HOST_DIR:-}" ]; then
    host_leerie_runs="$LEERIE_STATE_HOST_DIR/runs"
  else
    host_leerie_runs="$USER_REPO/.leerie/runs"
  fi
  mkdir -p "$host_leerie_runs"

  remote_log "remote: streaming .leerie/runs/$run_id state directory ..."
  if ! _ec2_fetch_ssh "tar -cC /work/.leerie/runs --exclude=$run_id/repo.$REPO_ALIAS --exclude=$run_id/tree-repos.$REPO_ALIAS $run_id" \
       | tar -xC "$host_leerie_runs" 2>/dev/null; then
    remote_log "fetch_state_ec2: failed to stream run state directory from instance $instance_id"
    return 1
  fi

  remote_log "remote: run state directory fetched to $host_leerie_runs/$run_id"

  # Only a settled tip is brought back (DESIGN §6 *A remote run's fetch
  # publishes the same tip*): a run stopped mid-step reaches this fetch too.
  if [ "$_branch_present" = "true" ] && ! host_publish_fetched_run_branch \
       "$run_branch" "$host_leerie_runs/$run_id/state.json"; then
    remote_log "fetch_state_ec2: $run_branch not brought back (no settled tip could be told)"
    return 1
  fi

  # run.json arrives unchanged: its no_push is the run's one push choice,
  # recorded by the orchestrator at the run's start, and host_finalize reads
  # it as written (DESIGN §6 *One push choice per run, on every runtime*).

  # --- Step 4: name the captured deps ------------------------------------
  # The dependency captures the run recorded came home with its state
  # directory above. Nothing applies them but the operator's own
  # `leerie config --apply-capture <run-id>`: a run never chooses what the
  # next run's image runs (DESIGN §6½ *The operator applies a capture*). No
  # file the machine wrote becomes a build input either: the machine's
  # /work/.leerie/Dockerfile is not streamed back.
  local host_runs_root
  if [ -n "${LEERIE_STATE_HOST_DIR:-}" ]; then
    host_runs_root="$LEERIE_STATE_HOST_DIR/runs"
  else
    host_runs_root="$USER_REPO/.leerie/runs"
  fi
  if [ -f "$host_runs_root/$run_id/captured-deps.json" ]; then
    remote_log "remote: run $run_id recorded dependencies for .leerie/config.toml; review and apply them with: leerie config --apply-capture $run_id"
  fi

  remote_log "remote: fetch complete — run $run_id ready for host-side finalize"
  return 0
}
