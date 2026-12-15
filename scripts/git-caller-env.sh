# shellcheck shell=sh
# git-caller-env.sh — the repository a caller's git was working in stops here
# (DESIGN §6 *Never the caller's either*).
#
# git started by another git command (a hook, an alias, `git bisect run`,
# `git rebase --exec`) is told through the environment which repository, and
# which part of one, that command works on. Leerie names its repositories
# itself, so a process of leerie's drops all of it where it starts. Sourced by
# the launcher and build-push.sh before their first git, by worktree-lib.sh for
# a worktree script run by hand, and by tests/conftest.py for the test session;
# scripts/install.sh, which runs before any checkout exists, carries the same
# line.
#
# The names are `git rev-parse --local-env-vars`, less GIT_CONFIG_PARAMETERS
# and GIT_CONFIG_COUNT (`git -c`'s settings: the operator's, not a repository,
# and git hands them on when it enters a submodule), plus the four git's list
# lacks: the quarantine of a push being received, the ref namespace, the tree
# attributes are read from, and a superproject's prefix (git before 2.40).
unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_ATTR_SOURCE GIT_COMMON_DIR GIT_CONFIG GIT_DIR GIT_GRAFT_FILE GIT_IMPLICIT_WORK_TREE GIT_INDEX_FILE GIT_INTERNAL_SUPER_PREFIX GIT_NAMESPACE GIT_NO_REPLACE_OBJECTS GIT_OBJECT_DIRECTORY GIT_PREFIX GIT_QUARANTINE_PATH GIT_REPLACE_REF_BASE GIT_SHALLOW_FILE GIT_WORK_TREE
