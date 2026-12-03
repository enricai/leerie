#!/usr/bin/env bash
# planning-worktree.sh <run-id> [<working-branch>] — create/reset the
# disposable worktree that every judgment worker runs in (DESIGN §12
# *Judgment-worker isolation*).
#
# Judgment workers (classifier, planner, reconciler, the judges, the
# satisfied-probe) used to run with cwd = the user's real checkout. Combined
# with `--dangerously-skip-permissions` that left nothing between a worker and
# the operator's branch: measured live, a classifier implemented an entire task
# in the user's checkout on `main`. Removing the flag from those workers
# (orchestrator/leerie.py, `claude_p`) restores the CLI's working-directory
# boundary; this script is what makes that boundary land somewhere harmless.
#
# DETACHED, never a branch. Three reapers glob leerie's ref namespaces —
# cleanup.sh, _cleanup_on_abnormal_exit's branch_globs, and `leerie prune` —
# and all three know only `leerie/runs/<id>` and `leerie/subtasks/<id>/`. A
# fourth namespace would leak forever, which is the stale-branch problem
# `prune` exists to fix. Nothing downstream reads these commits: planning
# output is JSON in state.json, and setup-run.sh cuts the run branch from the
# real checkout's working branch, so a commit made here is unreachable by
# construction.
#
# PER-RUN, under <run-dir>/worktrees.<alias>/, so it inherits the cleanup that already
# sweeps that directory (cleanup.sh's clean_one_run, and
# _cleanup_on_abnormal_exit) with no new reaping code, and so two concurrent
# runs against one repo cannot reset each other's tree mid-phase.
#
# RESET ON RE-ENTRY, not merely reused. Two distinct reasons, both real:
#   1. The satisfied-probe judges "is this already done?" by inspecting its own
#      cwd — no diff is passed to it. A tree an earlier judgment worker wrote
#      into would make it answer yes and silently drop real work.
#   2. On resume the real checkout's HEAD may have moved (a sibling run merged
#      its PR). A worktree pinned at the old sha would plan against a tree that
#      no longer exists.
#
# FOLLOWS THE WORKING BRANCH when <working-branch> is given and names a local
# branch — its tip, not whatever is checked out. The checkout sentinel no
# longer halts on a mid-run change (DESIGN §12 L4), so an operator checking
# out another branch must not move later judges (the satisfied-probe, the
# acceptance-on-HEAD run) onto it; a pull of the same branch is still
# followed, which is reason 2. The first call, before the orchestrator has
# recorded the branch, passes none and mirrors HEAD.
#
# `clean -fd` and NOT `-fdx`: gitignored content (node_modules, .venv) must
# survive, or every resume re-pays the install. That is deliberate — do not
# "fix" it to -fdx.
set -euo pipefail

# shellcheck source=scripts/worktree-lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/worktree-lib.sh"
# No git command of leerie's own runs a repository hook (DESIGN §6½).
leerie_git_hooks_off

RUN_ID="${1:?usage: planning-worktree.sh <run-id> [<working-branch>]}"
REQUESTED_BRANCH="${2:-}"
LEERIE_ROOT="${LEERIE_STATE_DIR:-.leerie}"
RUN_DIR="${LEERIE_ROOT}/runs/${RUN_ID}"
# Checked here: a failure inside the first substitution below would be lost
# to the second's status, leaving a path outside the run directory.
leerie_require_alias
WT="$(leerie_run_worktrees "$RUN_DIR")/$(leerie_worktree_name "$RUN_ID" planning)"

# `git worktree list --porcelain` prints absolute, symlink-resolved paths, so
# $WT must be in that shape before the reuse grep. Same normalization as
# setup-run.sh — when LEERIE_STATE_DIR is unset (the Fly/EC2 runtimes, and
# direct python callers) $WT is repo-relative.
case "$WT" in
  /*) ;;
  *)  WT="$(pwd -P)/$WT" ;;
esac

if ! leerie_repo_git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "error: not inside a git repository" >&2
  exit 1
fi

# The tree to mirror: the working branch's tip when one was passed (see the
# header), else the real checkout's current HEAD. Read here, in the main
# checkout, rather than inside the worktree — a detached worktree reports its
# own (possibly stale) HEAD, which is the value this reset exists to correct.
# Same lookup as setup-run.sh, including the `heads/<name>` and
# `refs/heads/<name>` forms `--abbrev-ref` prints when a tag shares the
# branch's name.
TARGET_REF="HEAD"
if [ -n "$REQUESTED_BRANCH" ] && [ "$REQUESTED_BRANCH" != "HEAD" ]; then
  if leerie_repo_git show-ref --verify --quiet "refs/heads/${REQUESTED_BRANCH}"; then
    TARGET_REF="refs/heads/${REQUESTED_BRANCH}"
  elif [ "${REQUESTED_BRANCH#heads/}" != "$REQUESTED_BRANCH" ] \
     && leerie_repo_git show-ref --verify --quiet "refs/heads/${REQUESTED_BRANCH#heads/}"; then
    TARGET_REF="refs/heads/${REQUESTED_BRANCH#heads/}"
  elif [ "${REQUESTED_BRANCH#refs/heads/}" != "$REQUESTED_BRANCH" ] \
     && leerie_repo_git show-ref --verify --quiet "$REQUESTED_BRANCH"; then
    TARGET_REF="$REQUESTED_BRANCH"
  else
    echo "warning: working branch '${REQUESTED_BRANCH}' not found; using HEAD" >&2
  fi
fi
TARGET_SHA="$(leerie_repo_git rev-parse "$TARGET_REF")"

mkdir -p "$(leerie_run_worktrees "$RUN_DIR")"

# The same repository-wide lock as new-worktree.sh: this script runs while
# the run's own subtask worktrees are being added, and against other runs.
leerie_repo_lock

# Scoped prune (never a bare `git worktree prune`): the repo's .git is shared
# with the host and other containers, and a repository-global prune destroys
# registrations whose paths this namespace cannot see. THIS run only.
#
# ORDER IS LOAD-BEARING: prune BEFORE the orphan check, as new-worktree.sh
# does. A prune is itself what orphans a directory (it drops the admin entry
# and leaves the directory); pruning after the check let `worktree add` hit
# the directory the prune had just orphaned ("already exists").
prune_leerie_worktrees "${RUN_DIR}"

# Drop an orphaned directory git no longer knows about. Same failure mode
# setup-run.sh documents: a SIGKILLed container leaves the directory without
# its admin entry, and `worktree add` then refuses with "already exists" on
# every subsequent resume. Neither `prune` nor `--force` covers it.
# `git worktree list` is captured before grep reads it: piped into `grep -q`
# under `pipefail` it SIGPIPEs past 4 KiB and reads as "not registered"
# (new-worktree.sh).
if ! grep -qxF "worktree $WT" <<<"$(leerie_repo_git worktree list --porcelain)" \
    && [ -d "$WT" ]; then
  leerie_rm_owned "$WT"
fi

if grep -qxF "worktree $WT" <<<"$(leerie_repo_git worktree list --porcelain)"; then
  # Reuse: force the tree back to the target and drop anything a
  # previous judgment worker left behind. --force because the checkout is
  # detached and may carry commits; that is expected and discarded.
  leerie_reset_worktree "$WT" "" "$TARGET_SHA" >/dev/null
else
  leerie_repo_git worktree add --detach "$WT" "$TARGET_SHA" >/dev/null
fi

echo "planning-worktree: $(cd "$WT" && pwd)"
