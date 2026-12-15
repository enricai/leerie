# shellcheck shell=sh
# git-caller-env.sh — the environment leerie's git runs in, set where a process
# of leerie's starts: the repository a caller's git was working in stops here
# (DESIGN §6 *Never the caller's either*), and no git leaves a process of its
# own writing a repository after it has returned (*Done when it returns*).
#
# git started by another git command (a hook, an alias, `git bisect run`,
# `git rebase --exec`) is told through the environment which repository, and
# which part of one, that command works on. Leerie names its repositories
# itself, so a process of leerie's drops all of it where it starts. Sourced by
# the launcher and build-push.sh before their first git, by worktree-lib.sh for
# a worktree script run by hand, and by tests/conftest.py for the test session;
# scripts/install.sh, which runs before any checkout exists, carries the same
# two lines.
#
# The names are `git rev-parse --local-env-vars`, less GIT_CONFIG_PARAMETERS
# and GIT_CONFIG_COUNT (`git -c`'s settings: the operator's, not a repository,
# and git hands them on when it enters a submodule), plus the four git's list
# lacks: the quarantine of a push being received, the ref namespace, the tree
# attributes are read from, and a superproject's prefix (git before 2.40).
unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_ATTR_SOURCE GIT_COMMON_DIR GIT_CONFIG GIT_DIR GIT_GRAFT_FILE GIT_IMPLICIT_WORK_TREE GIT_INDEX_FILE GIT_INTERNAL_SUPER_PREFIX GIT_NAMESPACE GIT_NO_REPLACE_OBJECTS GIT_OBJECT_DIRECTORY GIT_PREFIX GIT_QUARANTINE_PATH GIT_REPLACE_REF_BASE GIT_SHALLOW_FILE GIT_WORK_TREE

# git's background maintenance off, after any setting the operator's
# environment already has. OWN_GIT_SETTING is the entry's index, for the one
# place that hands the operator's own environment on (a push's hook,
# scripts/host-finalize.sh); not a LEERIE_* name, so it never reaches the
# container, whose orchestrator makes the setting itself.
export "GIT_CONFIG_KEY_${GIT_CONFIG_COUNT:-0}=maintenance.auto" "GIT_CONFIG_VALUE_${GIT_CONFIG_COUNT:-0}=false" "OWN_GIT_SETTING=${GIT_CONFIG_COUNT:-0}" "GIT_CONFIG_COUNT=$((${GIT_CONFIG_COUNT:-0} + 1))"
