#!/usr/bin/env bash
# scripts/host-finalize.sh — host-side finalize block (push + PR creation).
#
# Sourced by the `leerie` launcher's normal post-run path and by the
# `leerie finalize <run-id>` fast-path. Both code paths share the same
# push/PR mechanics — the discovery of *which* run to finalize differs.
#
# Exports: host_finalize <run-dir>, host_prepush_preflight <repo> <branch>,
#          host_base_freshness_check <repo>, host_bring_back_run_branch <run-dir>,
#          host_publish_fetched_run_branch <run-branch> <state.json>
#
# Inputs (env or args):
#   $1                — absolute path to .leerie/runs/<run-id>/
#   USER_REPO         — git repo root (set by launcher)
#   WORKSPACE_REPOS   — only for a run over more than one repository: one
#                       `<alias>=<top level>` line per repository (see
#                       host_bring_back_run_branch)
#   NO_VERIFY_PUSH    — "true" to pass --no-verify to git push (optional)
#
# Side effects:
#   - git push -u origin <run-branch>
#   - gh pr create
#   - update_run_json on the sidecar to record pushed_at / pr_url / errors
#   - <run-dir>/pr-body.md: the whole text of the PR body sent, when it was cut
#     to fit the forge (staged as pr-body.md.next until the send succeeds)
#
# Exit code semantics:
#   0 — success (push OK; PR may have failed non-fatally)
#   1 — push failed (no PR attempted)
#
# DESIGN §6 *Finalization*. The host owns this step because gh auth,
# ssh-agent, and Keychain are host-side; the Fly Machine cannot push.

# What this file prints that a repository, a hook or a worker chose — a
# hook's output, the rebaser's payload, the push's and gh's output, a PR
# base branch a repository's leerie.toml named — goes through the terminal
# filter (`_terminal_relay`, `_terminal_safe`; DESIGN §6 *No text leerie did
# not write reaches the operator's terminal as a control sequence*), which
# lives with the launcher's logging helper.
# shellcheck source=scripts/remote/_log.sh
. "${BASH_SOURCE[0]%/*}/remote/_log.sh"

# update_run_json (local jq-based helper). Kept here rather than in
# scripts/remote/lib.sh because that one uses python3, and the launcher
# already imports jq via the preflight; using jq keeps this file
# python-free and matches the in-place semantics of the original block.
#
# Every value reaches jq through a file (`--rawfile`), never through argv. A
# value can be a hook's output, which has no size: one recorded push_error is
# 104,520 bytes, and a single argv string past MAX_ARG_STRLEN (131,072 bytes)
# makes the exec of jq itself fail with E2BIG ("Argument list too long"),
# which under `set -e` aborts finalize before its diagnostic prints. Bounding
# the value first did not hold: the bound was `tail -c`, which uutils
# coreutils does not keep (`_host_finalize_tail_bytes`), and that is how CI
# hit E2BIG at this jq. A file has no such ceiling, whatever produced the
# value. The files live next to the sidecar, never in /tmp
# (the full-/tmp case, N30), and are removed whether jq succeeds or not.
# The run.json fields of one repository live under `repos.<alias>`; every other
# key is run-level and stays flat. The flat `branch`, `pushed_at`, `pr_url`,
# `push_error`, `pr_error` and `pr_refresh` are retired: a sidecar written
# with them is carried forward (`_host_finalize_upgrade_run_json`).
_HOST_FINALIZE_REPO_KEYS=" branch pushed_at pr_url push_error pr_error pr_refresh "

# _host_finalize_alias <run.json> — the alias this single-repository run's
# `repos` map is keyed by: its one entry in run.json, else in state.json, else
# the launcher's LEERIE_REPO_ALIAS. With none of them it says so and returns 1:
# a made-up alias would be a repository's entry in run.json (DESIGN §6 *The
# workspace*).
_host_finalize_alias() {
  # A run of more than one repository names the entry it works on.
  if [ -n "${_HOST_FINALIZE_ALIAS:-}" ]; then
    printf '%s' "$_HOST_FINALIZE_ALIAS"
    return 0
  fi
  local f a=""
  for f in "$1" "${1%/*}/state.json"; do
    [ -f "$f" ] || continue
    a="$(jq -r '.repos | if type == "object" and length == 1 then keys[0] else "" end' "$f" 2>/dev/null || true)"
    [ -n "$a" ] && break
  done
  [ -n "$a" ] || a="${LEERIE_REPO_ALIAS:-}"
  if [ -z "$a" ]; then
    echo "⚠  $1 names no repository and LEERIE_REPO_ALIAS is not set, so the run's repository is unknown" >&2
    return 1
  fi
  printf '%s' "$a"
}

# _host_finalize_upgrade_run_json <run-dir> — carry a run.json written before
# the flat per-repository fields were retired forward: a run.json with no
# `repos` map and one of the old flat `branch`, `pushed_at`, `pr_url`,
# `push_error`, `pr_error`, `pr_refresh` has them moved under
# `repos.<alias>` (the alias of the run's state.json). Idempotent; a failure
# leaves run.json as it was and is said.
_host_finalize_upgrade_run_json() {
  local rd="$1" rj="$1/run.json" alias
  [ -f "$rj" ] || return 0
  # A run of several repositories wrote at most one run-level flat `branch`,
  # which is no repository's entry: there is no alias to move it under.
  _host_run_is_workspace "$rd/state.json" && return 0
  # `|` binds loosest in jq, so the whole test is parenthesised: `has` must
  # run on the run.json object, not on the boolean of the `repos` test. jq's
  # exit 1 (false/null) is "no upgrade needed"; any other status (an
  # unparseable run.json) is a failure, said and returned.
  local _need=0
  jq -e '((.repos | type == "object" and length > 0) | not)
         and (has("branch") or has("pushed_at") or has("pr_url") or has("push_error") or has("pr_error") or has("pr_refresh"))' \
    "$rj" >/dev/null || _need=$?
  case "$_need" in
    0) ;;
    1) return 0 ;;
    *) echo "⚠  could not read $rj to carry it forward to the per-repository fields" >&2; return 1 ;;
  esac
  alias="$(_host_finalize_alias "$rj")" || return 1
  if jq --arg a "$alias" '
      ["branch","pushed_at","pr_url","push_error","pr_error","pr_refresh"] as $k
      | .repos = {($a): (. as $o | reduce $k[] as $f ({}; if ($o | has($f)) then .[$f] = $o[$f] else . end))}
      | del(.branch, .pushed_at, .pr_url, .push_error, .pr_error, .pr_refresh)' \
      "$rj" > "$rj.tmp"; then
    mv "$rj.tmp" "$rj"
  else
    rm -f "$rj.tmp"
    echo "⚠  could not carry $rj forward to the per-repository fields" >&2
    return 1
  fi
}

_host_finalize_update_run_json() {
  local sidecar="$1"
  shift
  local tmp="$sidecar.tmp" vals alias="" kv key
  for kv in "$@"; do
    case "$_HOST_FINALIZE_REPO_KEYS" in
      *" ${kv%%=*} "*) alias="$(_host_finalize_alias "$sidecar")" || return 1; break ;;
    esac
  done
  vals="$(mktemp -d "$sidecar.vals.XXXXXX")"
  local jq_filter='.' args=(--arg __alias "$alias") n=0 val rc=0 path
  for kv in "$@"; do
    key="${kv%%=*}"
    val="${kv#*=}"
    case "$_HOST_FINALIZE_REPO_KEYS" in
      *" $key "*) path=".repos[\$__alias].${key}" ;;
      *) path=".${key}" ;;
    esac
    if [ -z "$val" ]; then
      jq_filter="${jq_filter} | ${path} = null"
    else
      jq_filter="${jq_filter} | ${path} = \$${key}"
      printf '%s' "$val" > "$vals/$n"
      args+=(--rawfile "$key" "$vals/$n")
      n=$((n + 1))
    fi
  done
  jq "${args[@]}" "$jq_filter" "$sidecar" > "$tmp" || rc=$?
  rm -rf "$vals"
  [ "$rc" -eq 0 ] || return "$rc"
  mv "$tmp" "$sidecar"
}

# _host_finalize_tail_bytes <n> <text> — the last <n> bytes of <text>, cut by
# bash itself: under `LC_ALL=C`, `${#s}` and `${s: -n}` count bytes. Every
# byte bound in this file goes through here, never `tail -c`. GNU `tail -c`
# is exact, but uutils coreutils' (`tail` on Ubuntu 26.04, CI's runner image)
# reading a pipe sometimes returns most of its input: 30 runs of
# `tail -c 32768` over a 200,000-byte bash `printf` pipe gave 32768 bytes 12
# times and up to 187,193 otherwise. A shorter text comes back whole. A cut
# can land mid-character in a UTF-8 report; jq and the terminal filter
# substitute U+FFFD, so the worst case is one replacement character.
_host_finalize_tail_bytes() {
  local LC_ALL=C n="$1" s="$2"
  if [ "${#s}" -gt "$n" ]; then
    printf '%s' "${s: -$n}"
  else
    printf '%s' "$s"
  fi
}

# Leerie's own hooks directory for a push (`_repo_git_push`): its hooks run
# the operator's from the top of the work tree.
_HOST_FINALIZE_PUSH_HOOKS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/push-hooks"

# The leerie code this file belongs to: the orchestrator the rebaser and the
# capture seam load (and, through it, their prompts) come from the tree this
# file was sourced from, never from $LEERIE_REPO. The launcher sources it from
# its launch's snapshot, so a finalize runs the code the run started with
# even after the install was upgraded or edited (DESIGN §6 *A launch runs
# only the leerie code it started with*); `leerie finalize <run-id>` and
# `leerie config --apply-capture` source it from the install, and run that.
_HOST_FINALIZE_CODE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"

# _host_finalize_hooks_dir <repo> — the hooks directory git itself would run
# <repo>'s hooks from, printed absolute: `core.hooksPath` when set (a relative
# one is relative to the top of the work tree, where git runs hooks), else
# git's own git-dir-relative default via `rev-parse --git-path hooks`, so
# worktrees and non-standard `.git` layouts resolve correctly too. Prints
# nothing when git cannot say.
_host_finalize_hooks_dir() {
  local repo="$1" hooks_dir top
  top="$(git -C "$repo" rev-parse --show-toplevel 2>/dev/null || true)"
  [ -n "$top" ] || top="$repo"
  hooks_dir="$(git -C "$repo" config --get core.hooksPath 2>/dev/null || true)"
  if [ -n "$hooks_dir" ]; then
    case "$hooks_dir" in
      /*) : ;;                              # already absolute
      *) hooks_dir="$top/$hooks_dir" ;;     # relative to the worktree top
    esac
  else
    hooks_dir="$(git -C "$repo" rev-parse --git-path hooks 2>/dev/null || true)"
    # --git-path is always relative to the directory `-C` pointed at, not
    # to our own cwd (the launcher/repo may differ), so anchor it there.
    case "$hooks_dir" in
      /*|"") : ;;
      *) hooks_dir="$repo/$hooks_dir" ;;
    esac
  fi
  printf '%s' "$hooks_dir"
}

# _host_finalize_pre_push_hook_present <repo> — mechanical hook-classification
# probe (N24): an executable `pre-push` in the hooks directory git would run
# (`_host_finalize_hooks_dir`). Returns 0 when one exists, 1 otherwise;
# prints nothing. This is structural — it never inspects push stderr text,
# unlike vendor-specific prose (husky's banner, "exit code 254") which is
# arbitrary and misses non-husky or newer-husky hook failures entirely.
_host_finalize_pre_push_hook_present() {
  local hooks_dir
  hooks_dir="$(_host_finalize_hooks_dir "$1")"
  [ -n "$hooks_dir" ] && [ -x "$hooks_dir/pre-push" ]
}

# _repo_git_from_root <repo> <git args...> — a git command that reaches a
# remote (`fetch`, `ls-remote`, `remote show`, `push` by `_repo_git_push`), run from
# `/` with the repository named by its git directory and work tree. Such a
# command starts the transport (`ssh`) and the credential helper (`gh auth
# git-credential`) in git's own working directory, and `git -C` makes that
# the work tree: a version manager's shim on PATH would then choose them
# from the checkout's version files, which a merged run may have committed
# (DESIGN §6 *The host never runs a program the checkout chose*). git does
# not change into a work tree it is outside of unless the command needs
# one, and none of these does. Variables set before the call reach git.
_repo_git_from_root() {
  local _rg_repo="$1" _rg_gd
  shift
  _rg_gd="$(git -C "$_rg_repo" rev-parse --absolute-git-dir 2>/dev/null)" \
    || return 128
  ( cd / && exec git --git-dir="$_rg_gd" --work-tree="$_rg_repo" "$@" )
}

# _repo_git_push <repo> <push args...> — `git push`, from `/` like any other
# command that reaches a remote, so git starts the transport and the
# credential helper there, never in the checkout. git runs the push's hooks
# from leerie's own hooks directory (`core.hooksPath`); each of those changes
# into the top of the work tree and execs the operator's hook of the same
# name, if any, with git's arguments, stdin and environment — where and how
# git itself would have started it — so only the operator's hook starts in
# the checkout (DESIGN §6 *The host never runs a program the checkout chose*,
# part 2). `--no-verify` still skips them: git then runs no pre-push hook.
# That environment is the operator's, so leerie's own setting (the launcher's
# git-caller-env.sh) is taken out for the push, which needs none: it starts
# no maintenance in the repository it pushes from. Hence the subshell.
_repo_git_push() (
  if [ -n "${OWN_GIT_SETTING:-}" ]; then
    unset "GIT_CONFIG_KEY_$OWN_GIT_SETTING" "GIT_CONFIG_VALUE_$OWN_GIT_SETTING"
    GIT_CONFIG_COUNT="$OWN_GIT_SETTING"
    [ "$GIT_CONFIG_COUNT" != 0 ] || unset GIT_CONFIG_COUNT
    unset OWN_GIT_SETTING
  fi
  local _rp_repo="$1" _rp_top
  shift
  _rp_top="$(git -C "$_rp_repo" rev-parse --show-toplevel 2>/dev/null)" \
    || _rp_top="$_rp_repo"
  LEERIE_HOOKS_DIR="$(_host_finalize_hooks_dir "$_rp_repo")" \
    LEERIE_HOOK_WORK_TREE="$_rp_top" \
    LEERIE_HOOK_GCP_SET="${GIT_CONFIG_PARAMETERS+1}" \
    LEERIE_HOOK_GCP="${GIT_CONFIG_PARAMETERS-}" \
    _repo_git_from_root "$_rp_repo" \
      -c "core.hooksPath=$_HOST_FINALIZE_PUSH_HOOKS" push "$@"
)

# _host_finalize_is_auth_or_network_push_error <stderr> — is this push
# failure git's own auth/network problem, rather than a hook that failed?
#
# Anchored to how git FRAMES its failures, not to bare English phrases. The
# previous list matched fragments like `connection refused` and
# `authentication failed` anywhere in stderr, which any tool emits: measured,
# a pre-push hook that runs integration tests against Postgres, curls a
# registry, or hits a dev server tripped it and lost the `--no-verify` hint
# this function gates. Scored against a 23-case corpus (9 real `git push`
# failures reproduced against real git, 14 realistic hook outputs): the bare
# list classified 5/14 hook cases correctly, this one 14/14, both 9/9 on git.
#
# ONE arm: a phrase on a line git itself prefixes (`fatal:` / `remote:`).
# `error:` is deliberately NOT a prefix here — git uses it for `error: failed
# to push some refs`, which is present on EVERY failed push including hook
# failures, and Java emits `Error: Unable to access jarfile`.
#
# An earlier revision had a second arm matching an `ssh:` / `git@host:` line
# "only when git also reports it could not read the remote". That arm was
# PROVABLY DEAD and is gone: its companion condition is
# `^fatal: could not read from remote repository`, and the arm above already
# matches that exact line via `^fatal:` + `could not read from remote
# repository`. Every input satisfying arm 2 satisfied arm 1, which ran first
# — verified by running both over the ssh-family corpus cases. The companion
# line alone was doing the discriminating; the `ssh:` prefix contributed
# nothing. An ssh-transport push failure is still classified, by that same
# companion line (see the `connection-refused` / `publickey-denied` /
# `ssh-timeout` corpus cases, which pass on arm 1).
#
# Three alternatives carry a deliberate qualifier, because `-i` makes git's
# `fatal:` indistinguishable from a third-party `FATAL:`:
#   - `authentication failed for '` keeps the quote: git writes `Authentication
#     failed for '<url>'`, Postgres writes `FATAL: password authentication
#     failed for user "..."`.
#   - `permission denied \(publickey` keeps the paren for the same reason —
#     a bare `permission denied` matches Postgres's `FATAL: permission denied
#     for database "..."`, which is a hook failure, not a push failure.
#   - `unable to access '` keeps the quote: git always quotes the URL
#     (`fatal: unable to access 'https://…/': …`), while a hook can emit
#     `fatal: unable to access node: EACCES`.
#
# The bare transport phrases — `could not resolve host`, `connection
# refused|timed out`, `operation timed out`, `no route to host` — are
# deliberately NOT here. Behind the `^(fatal|remote):` anchor they are
# unreachable for real git, which emits them either on an `ssh:` line (no
# git prefix, so the anchor rejects it) or as the tail of an
# `unable to access '<url>':` line that this list already matches. Measured
# by ablating each alternative against the corpus: dropping all four keeps
# 9/9 on real git — including https connect-refused and DNS-failure, both
# still caught via `unable to access '` — while removing the false
# positives on a hook that emits `FATAL: could not resolve host: db.internal`
# or `FATAL: connection refused`. Ablating each surviving alternative in
# turn, FOUR are load-bearing for the corpus: `authentication failed for '`,
# `could not read from remote repository`, `unable to access '` (the sole
# matcher for the DNS-failure case, since dropping the bare transport phrases
# is what left it carrying that shape alone) and `repository .*not found`.
# The rest are kept as git's exact wording for shapes the corpus does not
# contain, and each is qualified enough that it cannot match third-party
# prose. `tests/test_host_finalize_hook_probe.py` re-derives that count from
# this regex and fails if this comment and the measurement disagree — the
# claim said "three" for one release because it was written from an ablation
# run against the PREVIOUS, wider alternative list and never re-run.
#
# PROCESS SUBSTITUTION, and both of the things it is not are deliberate.
#
# Not `printf … | grep -q`: `grep -q` exits at its first match and closes the
# pipe, so with more than a pipe buffer (64 KiB) still unread the writer dies
# of SIGPIPE and — under the `set -o pipefail` every caller of this file sets
# — the pipeline reports 141 even though grep MATCHED. Measured: a 1.19 MB
# stderr whose first line is a real credential failure classified as a hook
# failure, and the operator told to retry with `--no-verify`, which cannot fix
# credentials. A pre-push hook running a test suite reaches that size easily.
#
# Not a herestring either, which is what replaced the pipe first and moved the
# failure rather than removing it: bash backs a herestring larger than a pipe
# buffer with a temp file (measured — 32 KiB is a pipe, 64 KiB is
# sh-thd.XXXXXX, i.e. the SAME input range). It honours $TMPDIR and falls
# back to /tmp when that is unusable, so the dependency is on *some* writable
# temp dir. When the file cannot be created the redirection fails and the
# command returns 1, indistinguishable here from "grep did not match".
# Reproduced with /tmp as a full 256 KiB tmpfs: identical misclassification.
# That matters because on macOS /tmp shares the APFS container with $HOME, so
# the disk-full case N30 exists for IMPLIES a full /tmp.
#
# Process substitution needs no temp file, and `pipefail` never sees the
# writer because it is not part of a pipeline — so neither failure mode is
# reachable. Verified in the same full-/tmp container: large auth -> AUTH,
# small auth -> AUTH, large hook -> HOOK.
_host_finalize_git_framed_auth_or_network() {
  grep -qiE \
    "^(fatal|remote):.*(authentication failed for '|permission denied \(publickey|could not read (username|password) for|could not read from remote repository|terminal prompts disabled|unable to access '|repository .*not found)" \
    < <(printf '%s\n' "$1")
}

# Kept as a named wrapper even though it is now a pure pass-through: it is the
# name `host_finalize` calls, the name both docs describe, and the seam a
# second classification arm would return to. Collapsing it would rename a
# documented function to save one line.
_host_finalize_is_auth_or_network_push_error() {
  _host_finalize_git_framed_auth_or_network "$1"
}

# host_prepush_preflight <repo> <branch> — would this host's pre-push hook
# reject the push this run is going to end with?
#
# Everything above turns a hook rejection into a legible message. This turns
# it into one the operator gets BEFORE the run spends. The prediction is
# sound by construction rather than by luck: the hook measures the host
# checkout's working tree, and leerie never modifies that tree during a run
# (workers run in the container; the finalize rebase uses a disposable
# worktree), so a probe at t=0 and the real push at t=end see the same
# inputs. Measured on the run that motivated this: the host's manifests were
# rewritten at 18:46:10 and the run started at 18:48:14, so the defect that
# rejected the push 2h19m later was already present — and the same is true
# of all four earlier `pnpm: not found` rejections.
#
# `--dry-run` is what makes this safe AND representative:
#   - it runs the pre-push hook (verified against real git), and
#   - it creates no ref, locally or on the remote (verified: the remote's
#     ref list is unchanged after a dry-run to a brand-new branch name).
#
# The refspec is a NEW ref under leerie's own namespace, not the working
# branch, and that choice is load-bearing. Pushing an already-up-to-date
# branch still runs the hook but hands it an EMPTY stdin (verified), so a
# hook that iterates the refs git feeds it does nothing and exits 0 — a
# false pass. A new ref reproduces exactly the ref line finalize will
# produce: `<local> <sha> refs/heads/leerie/runs/... 0000…` (all-zero old
# sha = "new branch").
#
# Silent (rc 0) when: no pre-push hook, the dry-run passes, or the failure
# is git's own auth/network problem — the last of those is not what this
# probe is for, and the real push reports it properly. Returns 1 and prints
# a warning when a hook is present and rejected the dry-run. The caller
# decides whether that is fatal; the launcher treats it as a warning,
# because a hook can legitimately fail on a tree the run is about to fix.
host_prepush_preflight() {
  local repo="$1" branch="$2"
  [ -n "$repo" ] && [ -n "$branch" ] || return 0
  _host_finalize_pre_push_hook_present "$repo" || return 0

  local _o _e rc=0 out err
  _o="$(mktemp 2>/dev/null || true)"
  _e="$(mktemp 2>/dev/null || true)"
  if [ -z "$_o" ] || [ -z "$_e" ]; then
    rm -f "$_o" "$_e" 2>/dev/null || true
    return 0   # no temp dir: skip the probe rather than lose its output
  fi
  # GIT_TERMINAL_PROMPT=0 so an HTTPS remote with no cached credential fails
  # fast instead of blocking run start on a username prompt — a check meant
  # to save the operator time must never be the thing that hangs. It needs no
  # new branch below: git then emits `fatal: could not read Username for
  # '…': terminal prompts disabled`, and the classifier already carries both
  # of those alternatives on a `^fatal:` line, so this lands in the
  # auth/network arm and returns 0 silently. Deliberately not also forcing
  # ssh's BatchMode: an ssh passphrase prompt moved earlier is arguably an
  # improvement, and BatchMode would break agent-less setups that work today.
  GIT_TERMINAL_PROMPT=0 _repo_git_push "$repo" --dry-run origin \
      "$branch:refs/heads/leerie/runs/preflight-probe" \
      >"$_o" 2>"$_e" || rc=$?
  out="$(cat "$_o")"; err="$(cat "$_e")"
  rm -f "$_o" "$_e" 2>/dev/null || true
  [ "$rc" -eq 0 ] && return 0
  # Same split as the push path: classify on stderr only.
  if _host_finalize_is_auth_or_network_push_error "$err"; then
    return 0
  fi

  local combined="$err"
  [ -n "$out" ] && combined="$err
--- pre-push hook output (stdout) ---
$out"
  echo "leerie: warning: this repository's \`pre-push\` hook already fails on your" >&2
  echo "  checked-out tree (\`$(_terminal_safe "$branch")\`), before this run has changed anything." >&2
  echo "  git runs pre-push against the WORKING TREE, not against the commits being" >&2
  echo "  pushed, and leerie never checks out the run branch — so unless you fix this," >&2
  echo "  finalize will reject the push after the run has already been paid for." >&2
  echo "  Probed with: git push --dry-run (no ref was created, nothing was pushed)." >&2
  # Say so when the tail is a tail. The push path prints a marker for the
  # same reason; there is no run.json to point at here, but silently cutting
  # output and presenting it as complete is the part worth avoiding.
  local shown
  shown="$(_host_finalize_tail_bytes 1500 "$combined")"
  if [ "$shown" != "$combined" ]; then
    echo "  Hook output (last 1500 bytes):" >&2
  else
    echo "  Hook output:" >&2
  fi
  printf '%s\n' "$shown" | sed 's/^/    /' | _terminal_relay >&2
  echo "  Fix the hook's complaint, or run with --no-verify to bypass hooks at push time." >&2
  echo "  Set LEERIE_SKIP_PREPUSH_PREFLIGHT=1 to skip this probe." >&2
  return 1
}

# host_base_freshness_check <repo> — refuse to start a fresh run on a
# checkout that is strictly BEHIND its upstream.
#
# A run-START check, not a finalize step — it lives here because this file
# is the launcher's home for host-side git helpers (the host has the ssh /
# gh credentials a `git fetch` needs; the container does not — DESIGN §6
# *Finalization*).
#
# Why it exists (measured, 2026-09-26): an operator merged a run's PR on
# the forge and re-ran the same task ONE MINUTE later, before the merge
# reached the local checkout. The new run planned against the pre-merge
# tree, re-solved the same findings from scratch, and its finalize rebase
# landed a WEAKER variant over the just-merged fix — a regression the
# following run had to re-fix. `repo_state_before_planning.head` for the
# two runs was identical; the whole wasted cycle hinged on HEAD being
# behind origin at t=0, which this probe detects mechanically.
#
# Returns 0 (silently) when: HEAD equals its upstream, HEAD is ahead,
# HEAD and upstream have diverged (local commits exist — the operator is
# doing something deliberate, and "behind" is not the signature), the
# upstream is LOCAL (branch.<name>.remote = "." — being behind a local
# base is not the merge→re-run race signature, slashed branch names
# included), the branch has no upstream (or an unresolvable one — the
# configured-but-gone case) and origin has no same-named branch, the
# repo has no origin, or HEAD is detached. Returns 1 — the
# launcher dies — only on the one measured signature: HEAD is a strict
# ancestor of its REMOTE upstream (or, when the upstream is absent or
# unresolvable, of the same-named origin branch). DESIGN §6 *A fresh run refuses a stale
# base* is the canonical statement of both sets.
#
# The fetch is best-effort: offline or credential-less must never block
# run start (GIT_TERMINAL_PROMPT=0 keeps HTTPS from prompting; a warning
# notes the comparison then runs against the last-fetched state, which
# still catches fetched-but-not-pulled). `timeout 30` bounds a hung
# network when GNU timeout exists (absent on stock macOS — the prompt
# suppression covers the common hang there).
host_base_freshness_check() {
  local repo="$1"
  [ -n "$repo" ] || return 0
  git -C "$repo" remote get-url origin >/dev/null 2>&1 || return 0
  local branch
  branch="$(git -C "$repo" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  if [ -z "$branch" ] || [ "$branch" = "HEAD" ]; then
    return 0
  fi
  # Resolve the upstream as a FULL ref, never an abbreviated name: only
  # refs/remotes/<remote>/<branch> is a remote upstream. A LOCAL
  # upstream (branch.<name>.remote = ".", e.g. `git branch
  # --set-upstream-to=<local-branch>`) resolves under refs/heads/ —
  # slashed or not — and is out of this guard's remit: being behind a
  # local base is not the merge→re-run race signature. The predicate
  # must be "local vs remote", not "has a slash": the round-1 fix
  # guarded the abbreviated name against slashlessness, and a local
  # upstream NAMED with a slash (`team/base` — this repo's own branch
  # convention) sailed through it, "fetching" a branch name as a remote
  # and refusing run start against a local base (round-2 review).
  # Known residual (fail-open, exotic): a REMOTE whose own name contains
  # a slash (`git remote add a/b <url>` is legal) makes the
  # remote/branch split below wrong — the fetch fails and the check
  # degrades to the last-fetched state with a spurious offline warning.
  local upstream_ref upstream
  upstream_ref="$(git -C "$repo" rev-parse --symbolic-full-name \
                  "@{u}" 2>/dev/null || true)"
  case "$upstream_ref" in
    refs/remotes/*/*)
      upstream="${upstream_ref#refs/remotes/}" ;;
    refs/heads/*)
      # A local upstream (branch.<name>.remote = "."), slashed or not:
      # being behind a local base is not the race signature.
      return 0 ;;
    *)
      # No upstream, or an unresolvable one — a configured-but-gone
      # tracking ref makes rev-parse echo the literal `@{u}` on stdout
      # at rc 128 (round 4), so this arm must not require an empty
      # string. Fall back to a same-named origin branch.
      if git -C "$repo" show-ref --verify --quiet \
          "refs/remotes/origin/$branch"; then
        upstream="origin/$branch"
      else
        return 0
      fi ;;
  esac
  local remote_name="${upstream%%/*}"
  local remote_branch="${upstream#*/}"
  local _fetch_rc=0
  if command -v timeout >/dev/null 2>&1; then
    # `timeout` cannot run a shell function: the same command
    # `_repo_git_from_root` runs, spelled out.
    local _fetch_gd
    _fetch_gd="$(git -C "$repo" rev-parse --absolute-git-dir 2>/dev/null)" \
      || _fetch_rc=128
    [ "$_fetch_rc" -ne 0 ] || ( cd / && GIT_TERMINAL_PROMPT=0 exec timeout 30 \
        git --git-dir="$_fetch_gd" --work-tree="$repo" fetch --quiet \
        --no-recurse-submodules "$remote_name" "$remote_branch" \
        >/dev/null 2>&1 ) || _fetch_rc=$?
  else
    GIT_TERMINAL_PROMPT=0 _repo_git_from_root "$repo" fetch --quiet \
        --no-recurse-submodules "$remote_name" "$remote_branch" \
        >/dev/null 2>&1 || _fetch_rc=$?
  fi
  if [ "$_fetch_rc" -ne 0 ]; then
    echo "leerie: warning: could not refresh $(_terminal_safe "$upstream") (offline, or no" >&2
    echo "  credentials for a non-interactive fetch); the freshness check" >&2
    echo "  runs against the last-fetched state." >&2
  fi
  local head_sha up_sha
  head_sha="$(git -C "$repo" rev-parse HEAD 2>/dev/null || true)"
  up_sha="$(git -C "$repo" rev-parse "$upstream" 2>/dev/null || true)"
  if [ -z "$head_sha" ] || [ -z "$up_sha" ] \
     || [ "$head_sha" = "$up_sha" ]; then
    return 0
  fi
  if git -C "$repo" merge-base --is-ancestor "$head_sha" "$up_sha" \
      2>/dev/null; then
    local behind
    behind="$(git -C "$repo" rev-list --count \
              "${head_sha}..${up_sha}" 2>/dev/null || echo '?')"
    echo "leerie: error: your checkout ($(_terminal_safe "$branch")) is $behind commit(s) BEHIND $(_terminal_safe "$upstream")." >&2
    echo "  A fresh run plans against the tree it sees. Started on a stale base, it" >&2
    echo "  re-solves work that already merged — and its finalize rebase can land the" >&2
    echo "  older solution OVER the newer one (measured: a re-run started one minute" >&2
    echo "  after its predecessor's PR merged, before the local pull, and regressed" >&2
    echo "  that PR's fix). Pull first:" >&2
    # Name remote and branch explicitly: on the no-upstream fallback arm
    # a bare `git pull --ff-only` fails with "There is no tracking
    # information for the current branch" — a refusal whose only printed
    # working exit would otherwise be the skip env var (round 8).
    echo "    git -C $repo pull --ff-only $(_terminal_safe "$remote_name") $(_terminal_safe "$remote_branch")" >&2
    echo "  Or, to deliberately run on this older base:" >&2
    echo "    LEERIE_SKIP_FRESHNESS_CHECK=1 ./leerie ..." >&2
    return 1
  fi
  return 0
}

# _host_settled_tip <repo> <state.json> <tip> [<alias>] — the commit of the
# run branch the bring-back may publish (DESIGN §6 *Only a settled tip is brought back*):
# the merge base of <tip> and every commit the run's write-ahead registry
# (`unsettled` in state.json; with <alias>, that repository's
# `repos[<alias>].unsettled`) names, which no pending step can take back.
# <tip> itself when nothing is recorded, or when there is no state.json.
# Fails closed: an unreadable state.json, an entry that is not a commit name
# (an empty one is a step that could not read its start), or a merge base
# git cannot compute, prints nothing and returns 1.
_host_settled_tip() {
  local repo="$1" state="$2" tip="$3" alias="${4:-}" shas s
  if [ ! -e "$state" ]; then
    printf '%s\n' "$tip"
    return 0
  fi
  shas="$(jq -r --arg a "$alias" '
    ((if $a == "" then .unsettled else .repos[$a].unsettled end) // {}) as $u
    | if ($u | type) != "object" then error("unsettled is not an object")
      else $u | to_entries[] | .value
        | if type == "string" and test("^([0-9a-f]{40}|[0-9a-f]{64})$")
          then . else error("not a commit name") end
      end' "$state")" || return 1
  if [ -z "$shas" ]; then
    printf '%s\n' "$tip"
    return 0
  fi
  local -a commits=()
  while IFS= read -r s; do
    case "$s" in
      *[!0-9a-f]*|'') return 1 ;;
    esac
    [ "${#s}" -eq 40 ] || [ "${#s}" -eq 64 ] || return 1
    commits+=("$s")
  done <<<"$shas"
  git --git-dir="$repo" merge-base --octopus "$tip" "${commits[@]}" \
    2>/dev/null || return 1
}

# host_bring_back_run_branch <run-dir> — bring `leerie/runs/<id>` back from
# the run's own repository (the `run_repo` its state.json records,
# `<run-dir>/repo.<alias>` from run layout 5, DESIGN §6 *The run's own
# repository*) into $USER_REPO: the one ref of the run the user receives.
# leerie's own git, so hooks off and no FETCH_HEAD in the user's repository.
# A compare-and-swap: the user's ref is moved only when it is absent and
# nothing was ever brought back, or when it is still where leerie last left
# it: the commit leerie last brought back (`run.json`
# `brought_back_sha`), or finalize's rebase of that commit (`rebased_sha`,
# rebased from `rebased_from_sha`; with nothing new it stays) — so the
# user's own change to the ref is never undone — and only as a
# fast-forward: the run's tip must descend from the run commit the user's
# ref holds the work of (review round 17 H1). The run's tip is recorded as
# `brought_back_sha`. A run with no repository of its own (made before
# per-run repositories, or a remote run whose branch `fetch_branch` brings)
# is a no-op. Returns 1 when its state.json cannot be read or records a name
# that is not a run directory's, or when the fetch or the update fails, 2 when the swap
# was refused while the run's tip is not what was last brought back (its
# newest commits are then in no ref of the user's), else 0.
#
# A run over more than one repository (state.json `repos` holds more than one
# alias) has every `repos[<alias>].run_repo` (`repo.<alias>`) brought back
# into that alias's host checkout, taken from WORKSPACE_REPOS: one
# `<alias>=<top level>` line per repository, absolute, set by the caller (the
# launcher, `prune`); USER_REPO is not read. Each repository has its own
# `repos[<alias>].unsettled` commits and its own compare-and-swap record,
# run.json `brought_back[<alias>]`. Every repository is attempted. Returns 1
# when any fails or has no known host path, else 2 when any is refused or
# holds commits back, else 0.
host_bring_back_run_branch() {
  local run_dir="$1" name repo
  # The run's repository by the name its state.json records (`run_repo`:
  # `repo`, or `repo.<alias>` from run layout 5), so a run of any layout is
  # served (DESIGN §6 *A run directory is continued only by a leerie of its
  # layout*). No state.json, or none recorded: a run that made no
  # repository. A state.json that cannot be read names no repository
  # either way, so nothing is brought back, and the run says so.
  [ -f "$run_dir/state.json" ] || return 0
  if _host_run_is_workspace "$run_dir/state.json"; then
    _host_bring_back_workspace "$run_dir"
    return
  fi
  if ! name="$(jq -r '.run_repo // ""' "$run_dir/state.json" 2>/dev/null)"; then
    echo "[leerie] bring-back: the run's state.json could not be read, so which repository holds its branch cannot be told — nothing brought back" >&2
    return 1
  fi
  [ -n "$name" ] || return 0
  # Only a name of the layout (`repo`, or `repo.<alias>` with the launcher's
  # alias rule) names an entry of the run directory; anything else would point
  # the host's git outside it.
  case "$name" in
    repo) ;;
    repo.[a-z0-9]*)
      case "${name#repo.}" in
        *[!a-z0-9-]*) name="" ;;
      esac ;;
    *) name="" ;;
  esac
  if [ -z "$name" ]; then
    echo "[leerie] bring-back: the run's state.json records a repository name that is not one of a run directory's — nothing brought back" >&2
    return 1
  fi
  _host_bring_back_repo "$run_dir" "$run_dir/$name" "$USER_REPO" ""
}

# _host_run_is_workspace <state.json> — whether the run it records spans more
# than one repository. False for a state.json that is absent or unreadable:
# the bring-back reports an unreadable one itself.
_host_run_is_workspace() {
  [ -f "$1" ] \
    && [ "$(jq -r '.repos | type == "object" and length > 1' "$1" 2>/dev/null)" = "true" ]
}

# _host_workspace_entries <state.json> — one `<alias><TAB><run_repo>` line per
# `repos` entry of the run (<run_repo> empty when the entry records none).
# Fails when state.json or an entry cannot be read.
_host_workspace_entries() {
  jq -r '.repos | to_entries[] | [.key, (.value.run_repo // "")] | @tsv' \
    "$1" 2>/dev/null
}

# _host_workspace_names_ok <alias> <run_repo> — whether a `repos` entry's
# names are a run directory's: the launcher's alias rule, and <run_repo>
# empty or `repo.<alias>`. Nothing else is ever read as a run repository.
_host_workspace_names_ok() {
  case "$1" in
    ''|-*|*[!a-z0-9-]*) return 1 ;;
  esac
  [ -z "$2" ] || [ "$2" = "repo.$1" ]
}

# _host_workspace_checkout <alias> — the host checkout WORKSPACE_REPOS names
# for <alias>. Fails when it names none, or not by an absolute path.
_host_workspace_checkout() {
  local line
  while IFS= read -r line; do
    case "$line" in
      "$1="/*) printf '%s\n' "${line#*=}"; return 0 ;;
    esac
  done <<<"${WORKSPACE_REPOS:-}"
  return 1
}

# _host_bring_back_workspace <run-dir> — host_bring_back_run_branch for a run
# over more than one repository; the contract is in its header.
_host_bring_back_workspace() {
  local run_dir="$1" entries alias name checkout rc worst=0
  if ! entries="$(_host_workspace_entries "$run_dir/state.json")"; then
    echo "[leerie] bring-back: the run's repositories could not be read from its state.json — nothing brought back" >&2
    return 1
  fi
  while IFS=$'\t' read -r alias name <&3; do
    rc=0
    if ! _host_workspace_names_ok "$alias" "$name"; then
      echo "[leerie] bring-back: the run's state.json records a repository ($(_terminal_safe "$alias")) whose names are not those of a run directory — nothing brought back for it" >&2
      worst=1
      continue
    fi
    # No repository recorded: the run made none for this alias.
    [ -n "$name" ] || continue
    if ! checkout="$(_host_workspace_checkout "$alias")" \
        || ! git -C "$checkout" rev-parse --git-dir >/dev/null 2>&1; then
      echo "[leerie] bring-back: no checkout of repository $alias is known on this host (WORKSPACE_REPOS) — its run branch stays in $run_dir/$name" >&2
      worst=1
      continue
    fi
    _host_bring_back_repo "$run_dir" "$run_dir/$name" "$checkout" "$alias" || rc=$?
    if [ "$rc" -eq 2 ]; then
      [ "$worst" -ne 0 ] || worst=2
    elif [ "$rc" -ne 0 ]; then
      worst=1
    fi
  done 3<<<"$entries"
  return "$worst"
}

# _host_record_brought_back <run.json> <alias> <sha> — the compare-and-swap's
# record: `brought_back_sha`, or `brought_back[<alias>]` when <alias> is given
# (a run over more than one repository).
_host_record_brought_back() {
  local run_json="$1" alias="$2" sha="$3"
  if [ -z "$alias" ]; then
    _host_finalize_update_run_json "$run_json" "brought_back_sha=$sha"
    return
  fi
  if ! jq --arg a "$alias" --arg s "$sha" '.brought_back[$a] = $s' \
      "$run_json" > "$run_json.tmp"; then
    rm -f "$run_json.tmp"
    return 1
  fi
  mv "$run_json.tmp" "$run_json"
}

# _host_ref_is_rebased_copy <run.json> <alias> <current> <recorded> — whether
# the user's run-branch ref, at <current>, is finalize's rebase of the commit
# leerie last brought back (<recorded>): run.json records it as `rebased_sha`,
# rebased from `rebased_from_sha` == <recorded> (DESIGN §6 *Where leerie last
# left the ref*). For a run of more than one repository (<alias> set) the
# record is that repository's, in `repos[<alias>]`.
_host_ref_is_rebased_copy() {
  local run_json="$1" alias="$2" current="$3" recorded="$4"
  [ -n "$current" ] && [ -n "$recorded" ] && [ -f "$run_json" ] || return 1
  [ "$(jq -r --arg a "$alias" --arg c "$current" --arg r "$recorded" \
    '(if $a == "" then . else (.repos[$a] // {}) end)
     | .rebased_sha == $c and .rebased_from_sha == $r' "$run_json" 2>/dev/null)" = "true" ]
}

# _host_bring_back_repo <run-dir> <run-repo> <checkout> <alias> — one run
# repository's bring-back into <checkout>, with host_bring_back_run_branch's
# rules and return codes. <alias> is empty for a run of one repository.
_host_bring_back_repo() {
  local run_dir="$1" repo="$2" user_repo="$3" alias="$4"
  local run_json="$run_dir/run.json"
  [ -f "$repo/HEAD" ] || return 0
  local run_id branch raw tip held recorded current
  run_id="$(basename "$run_dir")"
  branch="leerie/runs/$run_id"
  local where="your repository"
  [ -z "$alias" ] || where="your repository $alias ($(_terminal_safe "$user_repo"))"
  # Named, never discovered: git refuses to find a bare repository from a
  # path under safe.bareRepository=explicit (review round 17 M3).
  raw="$(git --git-dir="$repo" rev-parse --verify -q "refs/heads/$branch^{commit}" 2>/dev/null || true)"
  [ -n "$raw" ] || return 0
  # Only a settled tip, never a commit a pending step may still take back
  # (DESIGN §6 *Only a settled tip is brought back*); when that cannot be
  # told, nothing.
  if ! tip="$(_host_settled_tip "$repo" "$run_dir/state.json" "$raw" "$alias")" \
      || [ -z "$tip" ]; then
    echo "[leerie] bring-back: could not tell which commit of $(_terminal_safe "$branch") is settled (the run's state.json, or a commit it names, could not be read) — nothing brought back; the run's branch is at $raw in $repo" >&2
    return 1
  fi
  held=0
  if [ "$tip" != "$raw" ]; then
    held=2
    echo "[leerie] bring-back: $(_terminal_safe "$branch") is at $raw in $repo, but a step of the run has no verdict yet — bringing back only the settled $tip" >&2
  fi
  recorded=""
  if [ -f "$run_json" ]; then
    recorded="$(jq -r --arg a "$alias" '(if $a == "" then .brought_back_sha
      else .brought_back[$a] end) // ""' "$run_json")" || return 1
  fi
  current="$(git -C "$user_repo" rev-parse --verify -q "refs/heads/$branch" 2>/dev/null || true)"
  if [ "$current" = "$tip" ]; then
    if [ -f "$run_json" ] && [ "$recorded" != "$tip" ]; then
      _host_record_brought_back "$run_json" "$alias" "$tip" || return 1
    fi
    return "$held"
  fi
  # Where leerie last left the ref (DESIGN §6 *Where leerie last left the
  # ref*): the commit it brought back, or finalize's rebase of that commit.
  # The fast-forward below is checked against the run commit whose work the
  # ref holds: the ref itself, or for leerie's rebased copy the commit it was
  # rebased from, every commit of whose work a later tip carries.
  local ff_from="$current"
  if [ "$current" != "$recorded" ]; then
    if _host_ref_is_rebased_copy "$run_json" "$alias" "$current" "$recorded"; then
      # Nothing new: the rebased copy stays, and nothing moved to report.
      [ "$tip" = "$recorded" ] && return "$held"
      ff_from="$recorded"
    else
      echo "[leerie] bring-back: $(_terminal_safe "$branch") in $where is at ${current:-(absent)}, not the commit leerie last brought back ($(_terminal_safe "${recorded:-none}")) — leaving it as it is; the run's branch is at $raw in $repo" >&2
      # 2: the run has commits that are in no ref of yours — a caller about
      # to delete the run's repository must keep it.
      [ "$raw" = "$recorded" ] && return 0
      return 2
    fi
  fi
  local incoming="refs/leerie/incoming/$run_id"
  if ! git -C "$user_repo" -c core.hooksPath=/dev/null fetch --quiet --no-tags \
      --no-write-fetch-head --no-recurse-submodules \
      "$repo" "+refs/heads/$branch:$incoming"; then
    echo "[leerie] bring-back: could not fetch $(_terminal_safe "$branch") from $repo" >&2
    return 1
  fi
  # Only a fast-forward of what was brought back (review round 17 H1): the
  # user may have pushed or built on it, and a tip that does not descend
  # from it — a rebuilt run repository, a run rewound after a crash — must
  # not replace it. Its commits stay in the run's repository (rc 2: prune
  # keeps the run).
  if [ -n "$current" ] && ! git -C "$user_repo" merge-base --is-ancestor \
       "$ff_from" "$tip" 2>/dev/null; then
    git -C "$user_repo" -c core.hooksPath=/dev/null update-ref -d "$incoming" 2>/dev/null || true
    echo "[leerie] bring-back: the run's branch at $tip does not descend from $(_terminal_safe "$branch") in $where ($ff_from) — leaving it; the run's branch is in $repo" >&2
    return 2
  fi
  # `$current` is empty when the ref is absent: update-ref then insists it
  # still is.
  if ! git -C "$user_repo" -c core.hooksPath=/dev/null update-ref \
      -m "leerie: bring back $branch" "refs/heads/$branch" "$tip" "$current"; then
    git -C "$user_repo" -c core.hooksPath=/dev/null update-ref -d "$incoming" 2>/dev/null || true
    echo "[leerie] bring-back: $(_terminal_safe "$branch") moved while it was brought back — leaving it" >&2
    return 1
  fi
  git -C "$user_repo" -c core.hooksPath=/dev/null update-ref -d "$incoming" 2>/dev/null || true
  if [ -f "$run_json" ]; then
    _host_record_brought_back "$run_json" "$alias" "$tip" || return 1
  fi
  echo "[leerie] bring-back: $(_terminal_safe "$branch") is at $tip in $where" >&2
  # 2 when commits were held back: they are in no ref of yours yet.
  return "$held"
}

# host_publish_fetched_run_branch <run-branch> <state.json> — a remote run's
# bring-back (DESIGN §6 *A remote run's fetch publishes the same tip*). The
# remote fetcher has put the run branch's tip under
# `refs/leerie/incoming/<run-id>` in $USER_REPO and streamed the run's state
# home; this sets `refs/heads/<run-branch>` to the settled tip of that state,
# replacing it as the remote fetch always did. The incoming ref is deleted
# when nothing was held back and kept otherwise, so the held commits stay in
# a ref of the user's. Returns 1, leaving the branch as it was, when the
# settled tip cannot be told; else 0.
host_publish_fetched_run_branch() {
  local branch="$1" state="$2"
  local run_id="${branch##*/}"
  local incoming="refs/leerie/incoming/$run_id"
  local git_dir raw tip
  git_dir="$(git -C "$USER_REPO" rev-parse --absolute-git-dir 2>/dev/null)" \
    || return 1
  raw="$(git -C "$USER_REPO" rev-parse --verify -q "$incoming^{commit}" 2>/dev/null)" \
    || return 1
  if ! tip="$(_host_settled_tip "$git_dir" "$state" "$raw")" || [ -z "$tip" ]; then
    echo "[leerie] fetch: could not tell which commit of $(_terminal_safe "$branch") is settled (the run's state.json, or a commit it names, could not be read) — $(_terminal_safe "$branch") left as it is; the run's tip is at $raw under $(_terminal_safe "$incoming")" >&2
    return 1
  fi
  if ! git -C "$USER_REPO" -c core.hooksPath=/dev/null update-ref \
      -m "leerie: fetch $branch" "refs/heads/$branch" "$tip"; then
    echo "[leerie] fetch: could not set $(_terminal_safe "$branch") to $tip; the run's tip is under $(_terminal_safe "$incoming")" >&2
    return 1
  fi
  if [ "$tip" = "$raw" ]; then
    git -C "$USER_REPO" -c core.hooksPath=/dev/null update-ref -d "$incoming" 2>/dev/null || true
  else
    echo "[leerie] fetch: $(_terminal_safe "$branch") is at $raw on the machine, but a step of the run has no verdict yet — $(_terminal_safe "$branch") is at the settled $tip; the rest is under $(_terminal_safe "$incoming")" >&2
  fi
  return 0
}

# host_apply_captured_deps <run-dir> — write the dependency captures a run
# recorded (`<run-dir>/captured-deps.json`) into $USER_REPO/.leerie/config.toml
# and log the change as a diff: the operator's `leerie config --apply-capture
# <run-id>`, the only caller (DESIGN §6½ *The operator applies a capture*).
# The orchestrator's own merge (`apply_captured_deps`, which refuses a
# capture `_capture_problems` rejects), loaded by path in host python3 like
# the rebaser's seam, against the config as it is now. Applied entries move
# to captured-deps.applied.json, so a second call is a no-op. Fails when the
# capture is refused or cannot be applied.
host_apply_captured_deps() {
  local run_dir="$1"
  [ -f "$run_dir/captured-deps.json" ] || return 0
  python3 -I - "$run_dir" "$USER_REPO" "$_HOST_FINALIZE_CODE/orchestrator/leerie.py" \
      <<'PY' >&2 || { echo "[leerie] capture: could not apply $run_dir/captured-deps.json; it is kept" >&2; return 1; }
import importlib.util, pathlib, sys

run_dir, user_repo, orch_path = (pathlib.Path(a) for a in sys.argv[1:4])
spec = importlib.util.spec_from_file_location("leerie_orch", orch_path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.apply_captured_deps(run_dir, user_repo)
PY
  return 0
}

# _host_finalize_rebase_repo <dir> <run-branch> <pr-base-branch> — the
# rebaser's own bare repository at <dir>: a `--shared` single-branch clone
# of $USER_REPO holding the run branch, with no remote (the clone's would be
# $USER_REPO), and the user's local and remote-tracking PR base. The user's
# repository-local config — its `origin`, the user's real remote, among it —
# is carried in by `run_rebaser` (`_carry_repo_config`), in the one python
# seam this step already runs. Returns non-zero when it cannot be made; the
# caller then skips the rebase, as it always has for a worktree it could not
# create.
_host_finalize_rebase_repo() {
  local dir="$1" branch="$2" base="$3"
  git clone --quiet --bare --shared --no-tags --single-branch \
    --branch "$branch" "$USER_REPO" "$dir" >/dev/null 2>&1 || return 1
  git --git-dir="$dir" remote remove origin >/dev/null 2>&1 || return 1
  local ref
  for ref in "refs/heads/$base" "refs/remotes/origin/$base"; do
    if git -C "$USER_REPO" rev-parse --verify -q "$ref" >/dev/null 2>&1; then
      git --git-dir="$dir" -c core.hooksPath=/dev/null fetch --quiet --no-tags \
        --no-write-fetch-head --no-recurse-submodules "$USER_REPO" \
        "+$ref:$ref" >/dev/null 2>&1 \
        || return 1
    fi
  done
  return 0
}

# The most a PR description may hold on GitHub, in codepoints (jq `length`),
# and the run-directory file a longer body is kept whole in (DESIGN §6 *The PR
# body always fits the forge, and nothing is lost to the fit*).
HOST_FINALIZE_PR_BODY_LIMIT=65536
HOST_FINALIZE_PR_BODY_FILE=pr-body.md

# _host_finalize_pr_body_file — the name of that file: `pr-body.md`, or
# `pr-body.<alias>.md` while one repository of a multi-repository run is
# worked on (`_HOST_FINALIZE_ALIAS`), whose PRs each have their own body.
_host_finalize_pr_body_file() {
  if [ -n "${_HOST_FINALIZE_ALIAS:-}" ]; then
    printf 'pr-body.%s.md' "$_HOST_FINALIZE_ALIAS"
  else
    printf '%s' "$HOST_FINALIZE_PR_BODY_FILE"
  fi
}

# _host_finalize_pr_body_to_send <run-dir> — stdin: the PR body leerie
# composed; stdout: the body to send. A body that fits is sent as it is. A
# longer one is staged whole for <run-dir>/pr-body.md, and what is sent is its
# leading whole lines, a line saying where it was cut and where the whole text
# is, and run.json's `pr_closing` — the closing lines, taken out of the body by
# their exact text and put back after the cut so merging still closes the
# issues. The body and `pr_closing` reach jq through files, never argv (see
# `_host_finalize_update_run_json`). Nothing in the run's record changes until
# `_host_finalize_pr_body_sent` says the send succeeded.
_host_finalize_pr_body_to_send() {
  local run_dir="$1" file
  file="$(_host_finalize_pr_body_file)"
  local whole="$1/$file"
  local composed="$whole.next" n
  cat > "$composed"
  n="$(jq -Rs 'length' < "$composed")"
  if [ "$n" -le "$HOST_FINALIZE_PR_BODY_LIMIT" ]; then
    cat "$composed"
    rm -f "$composed"
    return 0
  fi
  jq -Rsj --argjson limit "$HOST_FINALIZE_PR_BODY_LIMIT" \
    --arg run_id "${run_dir##*/}" --arg file "$file" --slurpfile r "$run_dir/run.json" '
    . as $b
    | ($r[0].pr_closing // "" | strings) as $c
    | (if $c != "" then $b | split($c) | join("") else $b end
       | sub("\\s+\\z"; "")) as $rest
    | (if $c != "" then "\n\n" + $c else "" end) as $tail
    | def note($n): "\n\n---\n\n**This description was cut at \($n) of \($b | length) characters**: GitHub accepts at most \($limit). The whole text is `\($file)` in run `\($run_id)`'"'"'s directory (`leerie list` on the host that ran it finds it).";
      ($limit - (note($b | length) | length) - ($tail | length)) as $room
    | (reduce ($rest | split("\n"))[] as $l ({acc: "", n: 0, full: false};
         if .full then .
         else ((if .n == 0 then $l else "\n" + $l end)) as $add
           | if ((.acc + $add) | length) <= $room
             then .acc += $add | .n += 1
             else .full = true end
         end) | .acc) as $head
    | $head + note($head | length) + $tail' < "$composed"
}

# _host_finalize_pr_body_sent <run-dir> <sent: true|false> — after the send
# of a body `_host_finalize_pr_body_to_send` returned. Sent: pr-body.md
# becomes the whole text of the body the PR now holds — the staged text when
# that body was cut, none when it was sent whole. Not sent: the PR holds what
# it held, and so does the record (a retried refresh swaps the end state in
# the text the PR was really given).
_host_finalize_pr_body_sent() {
  local whole
  whole="$1/$(_host_finalize_pr_body_file)"
  if [ "$2" != "true" ]; then
    rm -f "$whole.next"
  elif [ -f "$whole.next" ]; then
    mv "$whole.next" "$whole"
  else
    rm -f "$whole"
  fi
}

# _host_finalize_pr_create_rejected <gh output> — did the forge reject the
# create request itself, so that every retry gets the same answer? gh frames
# an API rejection as `GraphQL: … (createPullRequest)`; the indexing race the
# create loop waits out is the one GraphQL rejection that can change by
# waiting (DESIGN §6 *Only a failure that waiting can change is retried*).
# Process substitution, not a pipe, for the reason
# `_host_finalize_git_framed_auth_or_network` gives.
_host_finalize_pr_create_rejected() {
  grep -qF 'GraphQL:' < <(printf '%s\n' "$1") \
    && ! grep -qiE "sha can't be blank|no commits between|must be a branch" \
      < <(printf '%s\n' "$1")
}

# _host_finalize_refresh_pr <run-json> — bring an open PR up to its run's
# re-decided outcome (DESIGN §6 *An open PR follows its run's re-decided
# outcome*). Acts only when `pr_refresh` is an object, which `resume` writes
# (`_redecide_finished_run`) after the operator accepted held-out cases of a
# finished, pushed run, or after it measured held-out sets the run had left
# unmeasured: the PR body's end-state section
# as the PR was opened (`end_state_was`) is replaced with run.json's
# `pr_end_state` (appended when the body no longer holds the old text), and
# a draft is marked ready when the outcome is no longer `unconverged`. The
# PR is edited, never re-created; nothing is pushed. A failure is said and
# keeps `pr_refresh`, so the next finalize tries again. Never fails the
# caller.
_host_finalize_refresh_pr() {
  local run_json="$1"
  local _ra _rt url outcome
  _ra="$(_host_finalize_alias "$run_json")"
  if ! _rt="$(jq -r --arg a "$_ra" '.repos[$a].pr_refresh | type' "$run_json")"; then
    echo "⚠  could not read $run_json to refresh the PR; it is left as it was" >&2
    return 0
  fi
  [ "$_rt" = "object" ] || return 0
  if ! url="$(jq -r --arg a "$_ra" '.repos[$a].pr_url // ""' "$run_json")" \
     || ! outcome="$(jq -r --arg a "$_ra" '.repos[$a].pr_refresh.outcome // ""' "$run_json")"; then
    echo "⚠  could not read the PR refresh of $run_json; it is left as it was" >&2
    return 0
  fi
  if [ -z "$url" ]; then
    echo "[leerie] finalize: the run's outcome changed, but run.json names no PR to update" >&2
    return 0
  fi
  local _gd view new_body
  _gd="$(git -C "$USER_REPO" rev-parse --absolute-git-dir 2>/dev/null || true)"
  # gh runs from `/` and finds the repository through GIT_DIR and
  # GIT_WORK_TREE (DESIGN §6 *The host never runs a program the checkout
  # chose*), as `gh pr create` does below.
  if ! view="$( ( cd / && GIT_DIR="$_gd" GIT_WORK_TREE="$USER_REPO" gh pr view "$url" --json body,isDraft ) 2>&1 )"; then
    echo "⚠  could not read PR $(_terminal_safe "$url") to update its end state; it is left as it was (finalize tries again):" >&2
    printf '%s\n' "$view" | sed 's/^/    /' | _terminal_relay >&2
    return 0
  fi
  # A literal substring swap, done by jq (split/join on the exact text): the
  # end-state section is leerie's own rendering, never interpreted. The PR
  # body and both renderings are read by jq from the gh output and run.json
  # themselves, never passed through argv (see `_host_finalize_update_run_json`).
  # Each text loses its trailing newlines, as the shell's `$( )` captures
  # that read them before did, so the swap matches what it matched then.
  # A body cut to fit the forge no longer holds the old section whole: the
  # replacement is made in the whole text the run kept (DESIGN §6 *An open PR
  # follows its run's re-decided outcome*), read by jq from that file.
  local whole
  whole="${run_json%/*}/$(_host_finalize_pr_body_file)"
  new_body="$( { if [ -f "$whole" ]; then jq -Rs '{body: .}' < "$whole";
                 else printf '%s' "$view"; fi; } \
    | jq -r --arg a "$(_host_finalize_alias "$run_json")" --slurpfile r "$run_json" '
    def text: (. // "") | tostring | sub("\n+\\z"; "");
    (.body | text) as $b
    | ($r[0].repos[$a].pr_refresh.end_state_was | text) as $w
    | ($r[0].pr_end_state | text) as $n
    | if ($w != "") and ($b | contains($w)) then ($b | split($w) | join($n))
      else $b + "\n\n" + $n end')"
  new_body="$(printf '%s' "$new_body" | _host_finalize_pr_body_to_send "${run_json%/*}")"
  if ! printf '%s' "$new_body" | ( cd / && GIT_DIR="$_gd" GIT_WORK_TREE="$USER_REPO" gh pr edit "$url" --body-file - ) >/dev/null 2>&1; then
    _host_finalize_pr_body_sent "${run_json%/*}" false
    echo "⚠  could not update the end state of PR $(_terminal_safe "$url"); it is left as it was (finalize tries again)" >&2
    return 0
  fi
  _host_finalize_pr_body_sent "${run_json%/*}" true
  echo "[leerie] finalize: updated the end state of PR $(_terminal_safe "$url") (outcome: $(_terminal_safe "$outcome"))" >&2
  if [ "$outcome" != "unconverged" ] \
     && [ "$(printf '%s' "$view" | jq -r '.isDraft // false')" = "true" ]; then
    if ! ( cd / && GIT_DIR="$_gd" GIT_WORK_TREE="$USER_REPO" gh pr ready "$url" ) >/dev/null 2>&1; then
      echo "⚠  could not mark PR $(_terminal_safe "$url") ready for review; it stays a draft (finalize tries again)" >&2
      return 0
    fi
    echo "[leerie] finalize: marked PR $(_terminal_safe "$url") ready for review" >&2
  fi
  _host_finalize_update_run_json "$run_json" "pr_refresh="
  return 0
}

# _host_record_repo_error <run.json> <alias> <field> <message> — set
# `repos[<alias>].<field>` (push_error) in a run of more than one repository.
# Quietly does nothing without a run.json.
_host_record_repo_error() {
  local run_json="$1" alias="$2" field="$3" msg="$4"
  [ -f "$run_json" ] || return 0
  # A push_error clears what only a successful push may hold: `pushed_at`,
  # and the PR fields (run.json's invariants).
  if jq --arg a "$alias" --arg f "$field" --arg m "$msg" \
      '.repos[$a][$f] = $m
       | if $f == "push_error" then .repos[$a] += {pushed_at: null, pr_url: null, pr_error: null} else . end' \
      "$run_json" > "$run_json.tmp"; then
    mv "$run_json.tmp" "$run_json"
  else
    rm -f "$run_json.tmp"
    echo "⚠  could not record $field of repository $alias in $run_json" >&2
    return 1
  fi
}

# _host_remote_host <repo> — the host name of <repo>'s `origin` URL (https,
# ssh:// and scp-like forms). Fails, printing nothing, for no origin or a
# URL with no host (a local path).
_host_remote_host() {
  local url h
  url="$(git -C "$1" remote get-url origin 2>/dev/null)" || return 1
  case "$url" in
    *://*) h="${url#*://}"; h="${h%%/*}"; h="${h##*@}"; h="${h%%:*}" ;;
    *@*:*) h="${url#*@}"; h="${h%%:*}" ;;
    *) return 1 ;;
  esac
  case "$h" in
    ''|-*|*[!A-Za-z0-9.-]*) return 1 ;;
  esac
  printf '%s' "$h"
}

# _host_record_repo_fields <run.json> <alias> <key=value...> — set each
# `repos[<alias>].<key>` (null for an empty value). Values reach jq through
# argv-free files, as in `_host_finalize_update_run_json`.
_host_record_repo_fields() {
  local run_json="$1" alias="$2" vals kv key n=0 rc=0
  shift 2
  [ -f "$run_json" ] || return 0
  vals="$(mktemp -d "$run_json.vals.XXXXXX")" || return 1
  local filter='.' args=(--arg __alias "$alias")
  for kv in "$@"; do
    key="${kv%%=*}"
    if [ -z "${kv#*=}" ]; then
      filter="$filter | .repos[\$__alias].$key = null"
    else
      filter="$filter | .repos[\$__alias].$key = \$$key"
      printf '%s' "${kv#*=}" > "$vals/$n"
      args+=(--rawfile "$key" "$vals/$n")
      n=$((n + 1))
    fi
  done
  jq "${args[@]}" "$filter" "$run_json" > "$run_json.tmp" || rc=$?
  rm -rf "$vals"
  if [ "$rc" -ne 0 ]; then
    rm -f "$run_json.tmp"
    echo "⚠  could not record the state of repository $alias in $run_json" >&2
    return "$rc"
  fi
  mv "$run_json.tmp" "$run_json"
}

# _host_finalize_deliver_repo <run-dir> <alias> <checkout> — rebase, push and
# open the pull request of one changed repository of a multi-repository run,
# from its host <checkout>. The outcome is recorded in run.json
# `repos[<alias>]` (`pushed_at`, `push_error`, `pr_url`, `pr_error`); a failed
# push returns 1 and touches no other repository. A failed PR is not fatal
# (the branch is pushed), as for a single repository.
_host_finalize_deliver_repo() {
  local run_dir="$1" alias="$2" USER_REPO="$3" title_prefix="${4:-}"
  local run_json="$run_dir/run.json" state_json="$run_dir/state.json"
  local run_id branch working_branch pr_base_branch tag
  local _HOST_FINALIZE_ALIAS="$alias"
  run_id="$(basename "$run_dir")"
  branch="leerie/runs/$run_id"
  tag="repository $(_terminal_safe "$alias")"
  working_branch="$(jq -r --arg a "$alias" '.repos[$a].working_branch // ""' "$state_json" 2>/dev/null || true)"
  pr_base_branch="$(jq -r --arg a "$alias" '.repos[$a].pr_base_branch // ""' "$state_json" 2>/dev/null || true)"
  [ -n "$pr_base_branch" ] || pr_base_branch="$working_branch"
  if [ -z "$pr_base_branch" ]; then
    _host_record_repo_error "$run_json" "$alias" push_error \
      "no base branch recorded for repository $alias" || true
    echo "leerie: error: $tag: no base branch recorded in state.json" >&2
    return 1
  fi
  if ! git -C "$USER_REPO" rev-parse --verify -q "refs/heads/$branch" >/dev/null 2>&1; then
    echo "[leerie] finalize: $tag: run branch absent locally; nothing to deliver" >&2
    return 0
  fi

  # What origin already holds (as host_finalize): at the local tip, nothing
  # is rebased or pushed, only the PR is still owed; at leerie's own pushed
  # rebase that the run has moved past, the push is leased on that commit; a
  # diverged origin after a push is left alone.
  local _lt _ot _rs _rf _pushed _lease="" published=false
  _lt="$(git -C "$USER_REPO" rev-parse --verify -q "refs/heads/$branch" 2>/dev/null || true)"
  _ot="$(_repo_git_from_root "$USER_REPO" ls-remote origin "refs/heads/$branch" 2>/dev/null | cut -f1 || true)"
  _pushed="$(jq -r --arg a "$alias" '.repos[$a].pushed_at // ""' "$run_json" 2>/dev/null || true)"
  if [ -n "$_ot" ] && [ "$_ot" = "$_lt" ]; then
    published=true
  elif [ -n "$_ot" ]; then
    _rs="$(jq -r --arg a "$alias" '.repos[$a].rebased_sha // ""' "$run_json" 2>/dev/null || true)"
    _rf="$(jq -r --arg a "$alias" '.repos[$a].rebased_from_sha // ""' "$run_json" 2>/dev/null || true)"
    if [ "$_ot" = "$_rs" ] && [ -n "$_rf" ] && [ "$_lt" != "$_rf" ] \
       && git -C "$USER_REPO" merge-base --is-ancestor "$_rf" "$_lt" 2>/dev/null; then
      _lease="$_ot"
    elif [ -n "$_pushed" ] \
       && ! git -C "$USER_REPO" merge-base --is-ancestor "$_ot" "$_lt" 2>/dev/null; then
      echo "[leerie] finalize: $tag: already pushed; origin has diverged from the local run branch — not re-pushing (resolve manually)" >&2
      return 0
    fi
  fi

  # --- best-effort rebase onto the latest base (as host_finalize) ---------
  local diag_note="" _status="" _json="" _rc=0
  if [ "$published" = "true" ]; then
    echo "[leerie] finalize: $tag: origin already holds the run branch; not rebasing or pushing again" >&2
    _host_record_repo_fields "$run_json" "$alias" \
      "branch=$branch" "pushed_at=${_pushed:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}" "push_error=" || true
  elif git -C "$USER_REPO" rev-parse --verify -q "refs/heads/$pr_base_branch" >/dev/null 2>&1 \
     || _repo_git_from_root "$USER_REPO" ls-remote --exit-code --heads origin \
          "$pr_base_branch" >/dev/null 2>&1; then
    local scratch wt rrepo pre py out scratch_ref
    pre="$(git -C "$USER_REPO" rev-parse --verify -q "refs/heads/$branch" 2>/dev/null || true)"
    scratch="$(mktemp -d)"
    wt="$scratch/rebase-${run_id}"
    rrepo="$scratch/rebase-${run_id}.git"
    scratch_ref="refs/leerie-rebase-scratch/${run_id}-${alias}"
    if _host_finalize_rebase_repo "$rrepo" "$branch" "$pr_base_branch" \
       && git --git-dir="$rrepo" -c core.hooksPath=/dev/null worktree add \
            "$wt" "$branch" >/dev/null 2>&1; then
      echo "[leerie] finalize: $tag: attempting rebase of $(_terminal_safe "$branch") onto $(_terminal_safe "$pr_base_branch")" >&2
      py="$scratch/rebaser.py"
      out="$scratch/rebaser.json"
      cat > "$py" <<'PY'
import json, sys, importlib.util, pathlib

leerie_root, repo_root, run_id, worktree, run_branch, working_branch, \
    pr_base_branch, orch_path, out_path = (
        pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3],
        pathlib.Path(sys.argv[4]), sys.argv[5], sys.argv[6], sys.argv[7],
        pathlib.Path(sys.argv[8]), pathlib.Path(sys.argv[9]),
    )
spec = importlib.util.spec_from_file_location("leerie_orch", orch_path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.admit_operator_import_paths([repo_root, worktree])
result = m.run_rebaser(leerie_root, repo_root, run_id, worktree,
                        run_branch, working_branch, pr_base_branch)
out_path.write_text(json.dumps(result))
PY
      # The verdict goes to its own file; stdout carries the worker's log.
      # The seam serves this one repository: named by LEERIE_REPO_ALIAS
      # alone, without the launcher's list, under which the orchestrator has
      # no repository bound and raises.
      ( unset LEERIE_REPO_ALIASES; export LEERIE_REPO_ALIAS="$alias"
        python3 -I "$py" "$LEERIE_STATE_HOST_DIR" "$USER_REPO" "$run_id" \
          "$wt" "$branch" "${working_branch:-$pr_base_branch}" "$pr_base_branch" \
          "$_HOST_FINALIZE_CODE/orchestrator/leerie.py" "$out" >&2 ) || _rc=$?
      [ -f "$out" ] && _json="$(cat "$out" 2>/dev/null || true)"
      if [ "$_rc" -eq 0 ] && [ -n "$_json" ]; then
        _status="$(printf '%s' "$_json" | jq -r '.status // ""' 2>/dev/null || true)"
      else
        echo "[leerie] finalize: $tag: rebaser python seam failed (rc=$_rc); skipping rebase" >&2
      fi
      git -C "$USER_REPO" -c core.hooksPath=/dev/null fetch \
        --no-write-fetch-head --no-recurse-submodules \
        "$wt" "HEAD:$scratch_ref" --force >/dev/null 2>&1 || true
      rm -rf "$scratch" 2>/dev/null || true
      case "$_status" in
        rebased)
          local _rebased
          if _rebased="$(git -C "$USER_REPO" rev-parse --verify -q "$scratch_ref^{commit}" 2>/dev/null)" \
             && git -C "$USER_REPO" update-ref "refs/heads/$branch" "$_rebased" "$pre"; then
            _host_record_repo_fields "$run_json" "$alias" \
              "rebased_from_sha=$pre" "rebased_sha=$_rebased" || true
            echo "[leerie] finalize: $tag: rebased $(_terminal_safe "$branch") onto $(_terminal_safe "$pr_base_branch")" >&2
          else
            echo "[leerie] finalize: $tag: rebaser reported 'rebased' but fetch-back failed; pushing original branch" >&2
          fi ;;
        irreconcilable|failed)
          local _d
          _d="$(printf '%s' "$_json" | jq -r '.diagnosis // ""' 2>/dev/null || true)"
          if [ -n "$_d" ] && [ "$_d" != "null" ]; then
            diag_note="

## ⚠ Rebase onto \`$pr_base_branch\` was not applied

$_d"
          fi
          echo "[leerie] finalize: $tag: rebase not applied ($_status); pushing as-is" >&2 ;;
        *)
          echo "[leerie] finalize: $tag: rebaser returned no usable status; pushing as-is" >&2 ;;
      esac
      git -C "$USER_REPO" update-ref -d "$scratch_ref" >/dev/null 2>&1 || true
    else
      rm -rf "$scratch" 2>/dev/null || true
      echo "[leerie] finalize: $tag: could not create rebase worktree; skipping rebase" >&2
    fi
  fi

  # --- push ---------------------------------------------------------------
  if [ "$published" != "true" ]; then
  local push_args=(_repo_git_push "$USER_REPO" -u origin "$branch")
  [ "${NO_VERIFY_PUSH:-false}" = "true" ] && push_args+=(--no-verify)
  [ -n "$_lease" ] && push_args+=("--force-with-lease=refs/heads/$branch:$_lease")
  local _po _pe _prc=0 push_all push_persist
  _po="$(mktemp)"; _pe="$(mktemp)"
  echo "[leerie] finalize: $tag: pushing $(_terminal_safe "$branch") to origin" >&2
  "${push_args[@]}" >"$_po" 2>"$_pe" || _prc=$?
  push_all="$(cat "$_pe")"
  if [ -s "$_po" ]; then
    push_all="$push_all
--- pre-push hook output (stdout) ---
$(cat "$_po")"
  fi
  rm -f "$_po" "$_pe" 2>/dev/null || true
  if [ "$_prc" -ne 0 ]; then
    push_persist="$(_host_finalize_tail_bytes 32768 "$push_all")"
    if [ "$push_persist" != "$push_all" ]; then
      push_persist="…(truncated to the last 32 KiB)…
$push_persist"
    fi
    _host_record_repo_fields "$run_json" "$alias" \
      "pushed_at=" "push_error=${push_persist:-git push failed}" \
      "pr_url=" "pr_error=" || true
    echo "leerie: error: $tag: git push failed for branch \`$(_terminal_safe "$branch")\`; other repositories are unaffected." >&2
    echo "  Retry manually: git -C $(_terminal_safe "$USER_REPO") push -u origin $(_terminal_safe "$branch")" >&2
    printf '%s\n' "$(_host_finalize_tail_bytes 4000 "$push_all")" | sed 's/^/    /' | _terminal_relay >&2
    return 1
  fi
  _host_record_repo_fields "$run_json" "$alias" \
    "branch=$branch" "pushed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)" "push_error=" || true
  echo "[leerie] finalize: $tag: pushed $(_terminal_safe "$branch")" >&2
  fi

  # --- pull request --------------------------------------------------------
  local gd open_url open_state=""
  gd="$(git -C "$USER_REPO" rev-parse --absolute-git-dir 2>/dev/null || true)"
  open_url="$(jq -r --arg a "$alias" '.repos[$a].pr_url // ""' "$run_json" 2>/dev/null || true)"
  if [ -n "$open_url" ]; then
    open_state="$( ( cd / && GIT_DIR="$gd" GIT_WORK_TREE="$USER_REPO" \
      gh pr view "$open_url" --json state --jq .state ) 2>/dev/null || true)"
    if [ "$open_state" = "OPEN" ]; then
      echo "[leerie] finalize: $tag: PR $(_terminal_safe "$open_url") follows the push" >&2
      return 0
    fi
  fi
  local title body task
  task="$(jq -r '.task // ""' "$state_json" 2>/dev/null || true)"
  title="$(jq -r --arg a "$alias" '.repos[$a].pr_title // ""' "$run_json" 2>/dev/null || true)"
  title="leerie: ${title_prefix}${title:-$run_id} ($alias)"
  body="$(jq -r --arg a "$alias" '.repos[$a].pr_body // ""' "$run_json" 2>/dev/null || true)"
  if [ -z "$body" ]; then
    body="## Task

$task

## Run summary

- Run ID: $run_id
- Repository: \`$alias\` (run over more than one repository)

See \`.leerie/runs/$run_id/state.json\` for full run state."
    # The code-rendered end state; a pr_writer body already carries it.
    local end_state
    end_state="$(jq -r '.pr_end_state // ""' "$run_json" 2>/dev/null || true)"
    [ -z "$end_state" ] || body="$body

$end_state"
  fi
  body="$body$diag_note"
  if ! _repo_git_from_root "$USER_REPO" ls-remote --exit-code --heads origin "$pr_base_branch" >/dev/null 2>&1; then
    local def
    def="$(_repo_git_from_root "$USER_REPO" remote show origin 2>/dev/null | sed -n 's/.*HEAD branch: //p')"
    if [ -n "$def" ]; then
      echo "[leerie] finalize: $tag: base $(_terminal_safe "$pr_base_branch") no longer exists on origin; falling back to $def" >&2
      pr_base_branch="$def"
    fi
  fi
  local draft=""
  [ "$(jq -r '.outcome // ""' "$run_json" 2>/dev/null)" = "unconverged" ] && draft="--draft"
  local pr_output="" pr_ok=false d
  for d in 0 5 10 20 30; do
    if [ "$d" -gt 0 ]; then
      _host_finalize_pr_create_rejected "$pr_output" && break
      echo "[leerie] finalize: $tag: gh pr create failed; retrying in ${d}s…" >&2
      sleep "$d"
    fi
    if pr_output="$(printf '%s\n' "$body" \
                    | _host_finalize_pr_body_to_send "$run_dir" \
                    | ( cd / && GIT_DIR="$gd" GIT_WORK_TREE="$USER_REPO" gh pr create \
                      ${draft:+"$draft"} --base "$pr_base_branch" --head "$branch" \
                      --title "$title" --body-file - 2>&1 ))"; then
      pr_ok=true
      break
    fi
  done
  _host_finalize_pr_body_sent "$run_dir" "$pr_ok"
  if [ "$pr_ok" != "true" ]; then
    _host_record_repo_fields "$run_json" "$alias" \
      "pr_url=" "pr_error=${pr_output:-gh pr create failed}" || true
    echo "⚠  $tag: \`gh pr create\` failed; branch was pushed successfully." >&2
    printf '%s\n' "$pr_output" | sed 's/^/    /' | _terminal_relay >&2
    return 0
  fi
  local url
  url="$(printf '%s' "$pr_output" | tail -n 1)"
  _host_record_repo_fields "$run_json" "$alias" "pr_url=$url" "pr_error=" || true
  echo "[leerie] finalize: $tag: opened PR $(_terminal_safe "$url")" >&2
  return 0
}

# _host_finalize_merge_order <state.json> — the aliases of repo_merge_order,
# one per line (empty when the run records none).
_host_finalize_merge_order() {
  [ -f "$1" ] || return 0
  jq -r '.repo_merge_order // [] | .[]' "$1"
}

# _host_finalize_linked_section <run.json> <state.json> <alias> — the sibling
# section of <alias>'s PR body (pass 2 of a run over more than one
# repository): a table of the sibling PRs, the `Depends-On:` line naming the
# PR merged just before this one, the merge and revert order, and the
# provider compatibility note. Delimited by markers so a re-run replaces it.
_host_finalize_linked_section() {
  local run_json="$1" state_json="$2" me="$3"
  local break_deps="" order all n=0 i=0 a url deps="" rows="" merge="" revert="" landed
  all="$(_host_finalize_merge_order "$state_json")" || return 1
  # Only the changed repositories (those delivered or attempted) are linked.
  order=""
  while IFS= read -r a; do
    [ -n "$a" ] || continue
    landed="$(jq -r --arg a "$a" '(.repos[$a].pr_url // "") + (.repos[$a].pushed_at // "") + (.repos[$a].push_error // "")' "$run_json" 2>/dev/null)" || return 1
    [ -z "$landed" ] || order="$order$a
"
  done <<<"$all"
  [ -n "$order" ] || return 1
  n="$(printf '%s' "$order" | grep -c .)"
  while IFS= read -r a; do
    [ -n "$a" ] || continue
    i=$((i + 1))
    url="$(jq -r --arg a "$a" '.repos[$a].pr_url // ""' "$run_json" 2>/dev/null)" || return 1
    rows="$rows| $i/$n | \`$a\` | ${url:-_(no PR)_} |
"
    merge="$merge${merge:+ → }\`$a\`"
    revert="\`$a\`${revert:+ → }$revert"
    # One Depends-On line per provider PR: every earlier repository in order.
    [ "$a" = "$me" ] && break_deps=1
    if [ -z "$break_deps" ] && [ -n "$url" ]; then
      deps="$deps$(printf 'Depends-On: %s\n' "$url")
"
    fi
  done <<<"$order"
  printf '%s\n' "<!-- leerie-linked-prs:begin -->" "## Linked pull requests" "" \
    "| Order | Repository | PR |" "|---|---|---|"
  printf '%s' "$rows"
  printf '\n'
  [ -z "$deps" ] || printf '%s\n' "$deps"
  printf '%s\n' "**Merge order:** $merge" "" "**Revert order:** $revert" "" \
    "**Compatibility note:** a provider repository must stay compatible with its consumers across the gap between merges, so a provider change is merged first as an expand step (additive, backward compatible) and its contract is tightened only after the consumers have merged. Revert in the opposite order." \
    "<!-- leerie-linked-prs:end -->"
}

# _host_finalize_link_prs <run-dir> — pass 2 of a run over more than one
# repository: once every PR exists, rewrite each body with its sibling
# section. A failure is said and leaves that body as it was.
_host_finalize_link_prs() {
  local run_dir="$1" run_json="$1/run.json" state_json="$1/state.json"
  local alias url checkout gd view section body
  local _link_order
  _link_order="$(_host_finalize_merge_order "$state_json")" || {
    echo "⚠  cannot read repo_merge_order of $state_json; PRs not linked" >&2
    return 0
  }
  [ "$(printf '%s\n' "$_link_order" | grep -c .)" -gt 1 ] || return 0
  while IFS= read -r alias; do
    [ -n "$alias" ] || continue
    url="$(jq -r --arg a "$alias" '.repos[$a].pr_url // ""' "$run_json" 2>/dev/null || true)"
    [ -n "$url" ] || continue
    checkout="$(_host_workspace_checkout "$alias")" || continue
    gd="$(git -C "$checkout" rev-parse --absolute-git-dir 2>/dev/null || true)"
    if ! view="$( ( cd / && GIT_DIR="$gd" GIT_WORK_TREE="$checkout" gh pr view "$url" --json body --jq .body ) 2>&1 )"; then
      echo "⚠  could not read PR $(_terminal_safe "$url") to link it; left as it was" >&2
      continue
    fi
    section="$(_host_finalize_linked_section "$run_json" "$state_json" "$alias")" || continue
    local _HOST_FINALIZE_ALIAS="$alias" whole
    # A body cut to fit the forge: link the whole text, not the cut one.
    whole="$run_dir/$(_host_finalize_pr_body_file)"
    [ ! -f "$whole" ] || view="$(cat "$whole")"
    body="$(printf '%s' "$view" | awk '/<!-- leerie-linked-prs:begin -->/{s=1} !s{print} /<!-- leerie-linked-prs:end -->/{s=0}')"
    body="$body

$section"
    if printf '%s\n' "$body" | _host_finalize_pr_body_to_send "$run_dir" \
        | ( cd / && GIT_DIR="$gd" GIT_WORK_TREE="$checkout" gh pr edit "$url" --body-file - ) >/dev/null 2>&1; then
      _host_finalize_pr_body_sent "$run_dir" true
      echo "[leerie] finalize: linked PR $(_terminal_safe "$url") to its sibling PRs" >&2
    else
      _host_finalize_pr_body_sent "$run_dir" false
      echo "⚠  could not link PR $(_terminal_safe "$url") to its siblings; left as it was" >&2
    fi
  done <<<"$_link_order"
  return 0
}

# _host_finalize_unfinished_waves <run-dir> — the completion gate (DESIGN §6
# *finished_at is a discovery sentinel, not a completion signal*): 0, with the
# refusal printed, when the run stopped before all its waves integrated; else
# 1. run.json's finished_at is stamped by the die-path SystemExit handler on
# ANY mid-wave abort (needed for run discovery), so it does NOT mean the
# run's waves all integrated, and pushing such a run opens a PR of only the
# waves that finished before the crash (the PR-#22 incident). Every host-side
# push (the auto-finalize block, the finalize verb, and Fly decide_teardown)
# goes through host_finalize, which asks this for one repository and for
# several. The signal lives in state.json (run.json never carries
# completed_waves/waves); this mirrors _derive_run_status case 6½. An absent
# state.json or non-numeric wave fields refuse nothing: a complete run must
# never be refused over an unreadable file. The cleared-but-empty terminal
# state (waves==[]) is `0 < 0`, so it is not refused.
_host_finalize_unfinished_waves() {
  local state_json="$1/state.json" run_id no_work completed total
  [ -f "$state_json" ] || return 1
  run_id="$(basename "$1")"
  no_work="$(jq -r '.no_work_required // false' "$state_json" 2>/dev/null)"
  completed="$(jq -r '.completed_waves // 0' "$state_json" 2>/dev/null)"
  total="$(jq -r '.waves | length' "$state_json" 2>/dev/null)"
  case "$completed:$total" in
    :*|*:|*[!0-9:]*) return 1 ;;
  esac
  if [ "$no_work" = "true" ] || [ "$completed" -ge "$total" ]; then
    return 1
  fi
  echo "leerie: error — refusing to finalize run $(_terminal_safe "$run_id"): only" \
       "$(_terminal_safe "$completed") of $(_terminal_safe "$total") waves" \
       "integrated (run crashed mid-wave). Resume to finish:" \
       "leerie resume $(_terminal_safe "$run_id")" >&2
}

# _host_finalize_workspace <run-dir> — host_finalize for a run over more than
# one repository, up to the bring-back: every run branch is brought back from
# its own run repository (`$run_dir/repo.<alias>`), a repository whose run
# branch holds no commit past its base is named unchanged, and each changed
# one is checked for a stale base and preflighted (`gh` auth once per remote
# host). A failure is recorded in run.json `repos[<alias>].push_error` and
# stops only that repository. Each changed repository is then rebased, pushed and given
# a pull request; one repository's failure leaves the others delivered. Returns 1 when anything failed.
_host_finalize_workspace() {
  local run_dir="$1" run_id rc=0 entries alias name base tip
  local run_json="$run_dir/run.json" checkout host msg
  local changed="" all_changed="" hosts_ok=" " hosts_bad=" " no_push=false landed_aliases="" _lt _ot
  run_id="$(basename "$run_dir")"
  host_bring_back_run_branch "$run_dir" || rc=$?
  if ! entries="$(_host_workspace_entries "$run_dir/state.json")"; then
    echo "leerie: error: cannot read the repositories of $run_dir/state.json" >&2
    return 1
  fi
  if [ -f "$run_json" ]; then
    if ! _np="$(jq -r '.no_push // false' "$run_json")"; then
      echo "leerie: error: cannot parse $run_json" >&2
      return 1
    fi
    [ "$_np" != "true" ] || no_push=true
  fi
  if [ "$no_push" != "true" ] && _host_finalize_unfinished_waves "$run_dir"; then
    return 1
  fi
  while IFS=$'\t' read -r alias name <&3; do
    if [ -z "$name" ] || ! _host_workspace_names_ok "$alias" "$name"; then
      continue
    fi
    if ! base="$(jq -r --arg a "$alias" '.repos[$a].base_sha // ""' \
      "$run_dir/state.json" 2>/dev/null)"; then
      echo "leerie: error: cannot read base_sha of repository $(_terminal_safe "$alias")" >&2
      rc=1
      continue
    fi
    tip="$(git --git-dir="$run_dir/$name" rev-parse --verify -q \
      "refs/heads/leerie/runs/$run_id^{commit}" 2>/dev/null || true)"
    if [ -z "$tip" ] || [ "$tip" = "$base" ]; then
      if [ -n "$tip" ]; then
        echo "[leerie] finalize: repository $(_terminal_safe "$alias"): unchanged" >&2
        # Recorded for the outcome line: an entry with no delivery fields
        # alone does not say the repository had nothing to deliver.
        _host_record_repo_fields "$run_json" "$alias" "unchanged=true" || rc=1
      fi
      continue
    fi
    # A resumed run may have changed a repository an earlier finalize
    # recorded as unchanged.
    if [ -f "$run_json" ] && [ -n "$(jq -r --arg a "$alias" \
        '.repos[$a].unchanged // ""' "$run_json")" ]; then
      _host_record_repo_fields "$run_json" "$alias" "unchanged=" || rc=1
    fi
    all_changed="$all_changed $alias"
    # A changed repository: its host checkout is where it is delivered from.
    if ! checkout="$(_host_workspace_checkout "$alias")" \
        || ! git -C "$checkout" rev-parse --git-dir >/dev/null 2>&1; then
      msg="no checkout of repository $alias is known on this host (WORKSPACE_REPOS)"
      echo "leerie: error: $(_terminal_safe "$msg")" >&2
      _host_record_repo_error "$run_json" "$alias" push_error "$msg" || true
      rc=1
      continue
    fi
    [ "$no_push" = "true" ] && continue
    # A retry touches only repos that did not land. One lands when it was
    # pushed with its PR recorded, no error is recorded, and origin holds the
    # run branch's current tip (`pushed_at` gates by branch position, not
    # presence: a resumed run's later commits are pushed again).
    if [ -f "$run_json" ] && [ -n "$(jq -r --arg a "$alias" \
        '.repos[$a] | if (.pushed_at // "") != "" and (.pr_url // "") != "" and (.push_error // "") == "" and (.pr_error // "") == "" then "landed" else "" end' \
        "$run_json" 2>/dev/null)" ]; then
      _lt="$(git -C "$checkout" rev-parse --verify -q "refs/heads/leerie/runs/$run_id^{commit}" 2>/dev/null || true)"
      _ot="$(_repo_git_from_root "$checkout" ls-remote origin "refs/heads/leerie/runs/$run_id" 2>/dev/null | cut -f1 || true)"
      if [ -n "$_lt" ] && [ "$_lt" = "$_ot" ]; then
        echo "[leerie] finalize: repository $(_terminal_safe "$alias"): already landed; skipping" >&2
        landed_aliases="$landed_aliases $alias"
        continue
      fi
      echo "[leerie] finalize: repository $(_terminal_safe "$alias"): run branch moved past its push; delivering again" >&2
    fi
    # `gh` auth: once per remote host; a repository without a remote host
    # (a local origin) has nothing to authenticate against.
    if host="$(_host_remote_host "$checkout")"; then
      case "$hosts_bad" in
        *" $host "*) msg="gh is not authenticated for $host" ;;
        *)
          msg=""
          case "$hosts_ok" in
            *" $host "*) ;;
            *)
              if command -v gh >/dev/null 2>&1 \
                  && gh auth status --hostname "$host" >/dev/null 2>&1; then
                hosts_ok="$hosts_ok$host "
              else
                hosts_bad="$hosts_bad$host "
                msg="gh is not authenticated for $host (or gh is not installed)"
              fi ;;
          esac ;;
      esac
      if [ -n "$msg" ]; then
        echo "leerie: error: repository $(_terminal_safe "$alias"): $(_terminal_safe "$msg") — run \`gh auth login --hostname $(_terminal_safe "$host")\`" >&2
        _host_record_repo_error "$run_json" "$alias" push_error "$msg" || true
        rc=1
        continue
      fi
    fi
    changed="$changed $alias"
  done 3<<<"$entries"
  local deliver_rc=0 _np
  local _ord _on _oi=0 _a _pfx _ordered=""
  if ! _ord="$(_host_finalize_merge_order "$run_dir/state.json")"; then
    # Delivering in an unknown order would mislabel every PR's place in it.
    echo "leerie: error: cannot read repo_merge_order of $run_dir/state.json; nothing delivered" >&2
    return 1
  fi
  # n and i count the changed repositories only, in the recorded merge order.
  # `[i/n]` is a place in that order, so a changed repository the order does
  # not name leaves no title numbered: a number the run did not decide would
  # read as a merge order.
  local _cord="" _unplaced=""
  while IFS= read -r _a; do
    [ -n "$_a" ] || continue
    case " $all_changed " in *" $_a "*) _cord="$_cord$_a
" ;; esac
  done <<<"$_ord"
  for _a in $all_changed; do
    # Whole lines: alias `web` is not `web-api`.
    case "
$_cord" in *"
$_a
"*) ;; *) _unplaced=1 ;; esac
  done
  # `grep -c` exits 1 on a count of 0 (no repository changed), which under
  # the launcher's `set -e` would end it here.
  _on="$(printf '%s' "$_cord" | grep -c . || true)"
  [ -z "$_unplaced" ] || _on=0
  # Deliver in merge order, then any changed repository the order omits.
  while IFS= read -r _a; do
    [ -n "$_a" ] || continue
    case " $changed " in *" $_a "*) _ordered="$_ordered $_a" ;; esac
  done <<<"$_ord"
  for _a in $changed; do
    case " $_ordered " in *" $_a "*) ;; *) _ordered="$_ordered $_a" ;; esac
  done
  for alias in $_ordered; do
    if ! checkout="$(_host_workspace_checkout "$alias")"; then
      echo "leerie: error: cannot find the checkout of repository $(_terminal_safe "$alias"); not delivered" >&2
      deliver_rc=1
      continue
    fi
    _pfx=""
    if [ "$_on" -gt 1 ]; then
      _oi="$(printf '%s' "$_cord" | grep -nxF -- "$alias" | cut -d: -f1 | sed -n 1p)"
      [ -z "$_oi" ] || _pfx="[$_oi/$_on] "
    fi
    _host_finalize_deliver_repo "$run_dir" "$alias" "$checkout" "$_pfx" || deliver_rc=1
  done
  [ "$no_push" = "true" ] || _host_finalize_link_prs "$run_dir"
  # An open PR follows its run's re-decided outcome (`pr_refresh`), per
  # repository: applied to each pushed repository's own PR.
  if [ "$no_push" != "true" ]; then
    for _a in $all_changed; do
      if ! checkout="$(_host_workspace_checkout "$_a")"; then
        echo "leerie: error: cannot find the checkout of repository $(_terminal_safe "$_a"); its PR was not refreshed" >&2
        deliver_rc=1
        continue
      fi
      if ! _pr="$(jq -r --arg a "$_a" 'if (.repos[$a].pushed_at // "") != "" and (.repos[$a].pr_url // "") != "" then "y" else "" end' "$run_json")"; then
        echo "leerie: error: cannot read $run_json to refresh the PR of $(_terminal_safe "$_a")" >&2
        deliver_rc=1
        continue
      fi
      [ -n "$_pr" ] || continue
      # Scoped to the call: bash restores both once the function returns.
      USER_REPO="$checkout" _HOST_FINALIZE_ALIAS="$_a" _host_finalize_refresh_pr "$run_json"
    done
  fi
  [ "$deliver_rc" -eq 0 ] || rc=1
  if [ "$no_push" = "true" ]; then
    echo "[leerie] finalize: run.json has no_push=true; skipping push + PR" >&2
  elif [ -z "$changed" ] && [ -n "$landed_aliases" ] && [ "$rc" -eq 0 ]; then
    echo "[leerie] finalize: every changed repository already landed; nothing to retry" >&2
  elif [ -z "$changed" ]; then
    echo "[leerie] finalize: run $(_terminal_safe "$run_id") spans more than one repository; no repository has changes to deliver" >&2
  fi
  if [ "$rc" -ne 0 ]; then
    echo "leerie: error: not every repository was delivered (see above); keep $run_dir" >&2
    return 1
  fi
  return 0
}

host_finalize() {
  local run_dir="$1"
  if [ -z "$run_dir" ] || [ ! -d "$run_dir" ]; then
    echo "host_finalize: missing or invalid <run-dir>: $run_dir" >&2
    return 1
  fi
  _host_finalize_upgrade_run_json "$run_dir" \
    || echo "[leerie] finalize: warning: could not upgrade $run_dir/run.json to the repos map" >&2
  # Before anything reads run.json: every caller of this function (the
  # post-run path, `finalize`, remote teardown) stops here for such a run.
  if _host_run_is_workspace "$run_dir/state.json"; then
    _host_finalize_workspace "$run_dir"
    return
  fi
  # The run branch lives in the run's own repository until it is brought
  # back; every finalize path reads it from the user's repository below.
  host_bring_back_run_branch "$run_dir" \
    || echo "[leerie] finalize: warning: could not bring back the run branch of $run_dir" >&2

  local run_json="$run_dir/run.json"
  local state_json="$run_dir/state.json"
  if [ ! -f "$run_json" ]; then
    echo "host_finalize: no run.json at $run_json" >&2
    return 1
  fi

  # Honor run.json.no_push (--no-push or no-work short-circuit).
  if [ "$(jq -r '.no_push // false' "$run_json")" = "true" ]; then
    echo "[leerie] finalize: run.json has no_push=true; skipping push + PR" >&2
    return 0
  fi

  # Early idempotency short-circuit (DESIGN §6 *Finalization*). `pushed_at`
  # records *that* a push happened, not *what* it pushed — a finalize that
  # fired mid-integration (a mid-wave die() stamped finished_at early) can
  # leave pushed_at set on a PARTIAL branch. So this is tip-aware: only
  # no-op when origin ALREADY matches the local run-branch tip (the
  # genuinely-pushed case). Doing this *before* the completion gate
  # preserves the invariant that re-finalizing an already-pushed run is
  # always a safe no-op — even if state.json shows a stale/incomplete
  # wave count (a resume artifact, or a run pushed under old semantics).
  # If pushed_at is set but origin is BEHIND local (a partial prior push),
  # we deliberately fall through to the completion gate below, so the
  # re-push is still gated on completed_waves == len(waves). We resolve the
  # branch here (duplicated with the block below) rather than reordering
  # the whole function, keeping the change surgical.
  #
  # `_lease` is set when origin is leerie's own pushed rebase that the run
  # has moved past: the push below then replaces exactly that commit.
  local _lease=""
  if [ -n "$(jq -r --arg a "$(_host_finalize_alias "$run_json")" '.repos[$a].pushed_at // ""' "$run_json")" ]; then
    # An open PR follows its run's re-decided outcome, whatever the branch
    # push below decides (DESIGN §6 *An open PR follows its run's
    # re-decided outcome*).
    _host_finalize_refresh_pr "$run_json"
    local _rb _lt _ot _rs _rf
    _rb="$(jq -r --arg a "$(_host_finalize_alias "$run_json")" '.repos[$a].branch // ""' "$run_json")"
    if [ -n "$_rb" ] && git -C "$USER_REPO" rev-parse --verify "refs/heads/$_rb" >/dev/null 2>&1; then
      # `|| true`: under the launcher's `set -euo pipefail`, a failing
      # `ls-remote` (no origin remote, or origin lacks the ref — the exact
      # partial-push shape) would otherwise abort finalize via pipefail.
      _lt="$(git -C "$USER_REPO" rev-parse "refs/heads/$_rb" 2>/dev/null || true)"
      _ot="$(_repo_git_from_root "$USER_REPO" ls-remote origin "refs/heads/$_rb" 2>/dev/null | cut -f1 || true)"
      if [ -n "$_ot" ] && [ "$_lt" = "$_ot" ]; then
        echo "[leerie] finalize: run already pushed (origin up to date); nothing to do" >&2
        return 0
      fi
      # Only fall through to re-push when the re-push would fast-forward —
      # i.e. origin's tip is a strict ancestor of the local tip. A DIVERGED
      # origin (has commits local lacks) is NOT a partial push we can
      # safely fast-forward; short-circuit it here rather than letting the
      # plain `git push` below reject it into the push_error path. Origin
      # absent (`_ot` empty) is treated as behind → re-push creates the ref.
      #
      # Except an origin at leerie's own pushed rebase (DESIGN §6
      # *Finalization*, #761): exactly the copy run.json records
      # (`rebased_sha`), while the local branch has commits past the commit
      # it was rebased from (`rebased_from_sha` — a run resumed after
      # finalize, whose bring-back moved the ref to its new tip). That copy
      # is superseded by a rebase of the current tip, published over it with
      # a push leased on the recorded commit.
      _rs="$(jq -r '.rebased_sha // ""' "$run_json")"
      _rf="$(jq -r '.rebased_from_sha // ""' "$run_json")"
      if [ -n "$_ot" ] && [ "$_ot" = "$_rs" ] && [ -n "$_rf" ] \
         && [ "$_lt" != "$_rf" ] \
         && git -C "$USER_REPO" merge-base --is-ancestor "$_rf" "$_lt" 2>/dev/null; then
        _lease="$_ot"
      elif [ -n "$_ot" ] && \
         ! git -C "$USER_REPO" merge-base --is-ancestor "$_ot" "$_lt" 2>/dev/null; then
        echo "[leerie] finalize: run already pushed; origin has diverged from the local run branch — not re-pushing (resolve manually)" >&2
        return 0
      fi
    fi
    # pushed_at set but origin strictly behind (or absent) → partial push
    # we can fast-forward. Fall through to the completion gate + re-push.
  fi

  if _host_finalize_unfinished_waves "$run_dir"; then
    return 1
  fi

  local run_id run_branch working_branch pr_base_branch
  run_id="$(basename "$run_dir")"
  run_branch="$(jq -r --arg a "$(_host_finalize_alias "$run_json")" '.repos[$a].branch // ""' "$run_json")"
  working_branch="$(jq -r '.working_branch // ""' "$run_json")"
  if [ -z "$run_branch" ] || [ -z "$working_branch" ]; then
    echo "leerie: error — run.json at $run_json is missing branch info." >&2
    echo "  Skipping push + PR. Push the run branch manually if it exists." >&2
    return 1
  fi

  # pr_base_branch (IMPLEMENTATION.md "PR base branch override") is the
  # actual PR base; working_branch stays the diff fork-point regardless.
  # Falls back to working_branch when absent — older runs finalized before
  # this field existed, or a run where no override was given (the
  # orchestrator itself defaults pr_base_branch to working_branch at run
  # start, so this fallback is mostly a defense-in-depth for pre-existing
  # run.json files rather than something a fresh run ever hits).
  pr_base_branch="$(jq -r '.pr_base_branch // ""' "$run_json")"
  [ -z "$pr_base_branch" ] && pr_base_branch="$working_branch"

  # Defense-in-depth: a run branch named in run.json that does not
  # exist locally cannot be pushed. This shape is legitimate for the
  # cleared-but-empty terminal state (DESIGN §8 — no setup-run.sh
  # ran, so no branch was created). Treat it as a no-op rather than
  # attempting a `git push` that will fail with `src refspec ... does
  # not match any`. Nothing upstream rewrites `run.json.no_push`
  # (DESIGN §6 *One push choice per run, on every runtime*); this guard is
  # what keeps a branchless run from being pushed.
  if ! git -C "$USER_REPO" rev-parse --verify "refs/heads/$run_branch" >/dev/null 2>&1; then
    echo "[leerie] finalize: run branch $(_terminal_safe "$run_branch") absent locally; treating as no-op" >&2
    return 0
  fi

  # Empty-run-branch guard (DESIGN §6 *Finalization*). Refuse to push a run
  # branch that has no commits beyond the working branch — pushing it and
  # then calling `gh pr create` fails with "No commits between <base> and
  # <branch>", the exact failure this guard exists to convert into an
  # actionable message. `finalize.sh` (the in-container finalize) already
  # has this check, but a run that reached the host push path with an
  # un-integrated branch (e.g. via a died in-container finalize that the
  # resume completion guard mistook for success) never re-ran it — so the
  # host push path needs its own copy as defense in depth. The base is the
  # working branch (the diff fork-point), matching finalize.sh; when the
  # working branch is unresolvable, skip the check rather than block a push.
  if [ -n "$working_branch" ] && \
     git -C "$USER_REPO" rev-parse --verify "refs/heads/$working_branch" >/dev/null 2>&1; then
    local _ahead
    _ahead="$(git -C "$USER_REPO" rev-list --count "$working_branch..$run_branch" 2>/dev/null || echo 0)"
    if [ "$_ahead" = "0" ]; then
      _host_finalize_update_run_json "$run_json" \
        "push_error=run branch $run_branch has no commits beyond $working_branch — nothing to push"
      echo "leerie: error: run branch \`$(_terminal_safe "$run_branch")\` has no commits beyond \`$(_terminal_safe "$working_branch")\` — refusing to push an empty branch." >&2
      echo "  This usually means the run's waves were never integrated into the run branch." >&2
      echo "  The per-subtask work (if any) is on the leerie/subtasks/<run-id>/* branches." >&2
      echo "  Inspect and recover:" >&2
      echo "    git -C $USER_REPO branch --list 'leerie/subtasks/*'" >&2
      echo "    git -C $USER_REPO log --oneline $(_terminal_safe "$working_branch")..$(_terminal_safe "$run_branch")" >&2
      return 1
    fi
  fi

  # --- best-effort rebase onto the latest base (DESIGN §6 *Finalization*
  # "Rebase-onto-base before push") ---------------------------------------
  # A run whose base advanced while it ran opens a PR that conflicts at
  # merge time or reviews against a stale diff. This is strictly
  # best-effort: every branch of this logic (worktree-add failure, a
  # successful rebase, a resolved conflict, an aborted rebase) falls
  # through to the push below unchanged — never blocks or pauses finalize.
  #
  # This is a scoped, fully-agentic exception to §12 ("prompts are
  # advisory, code enforces"): the `rebaser` worker (invoked via
  # `run_rebaser`, the same host-side python3 seam `./leerie
  # config --recapture` uses for `run_recapture_deps`) does the ENTIRE
  # rebase workflow itself — fetch, rebase, per-hunk conflict resolution,
  # and the abort-if-irreconcilable judgment call — rather than each
  # mechanical step being coded here with only conflict-resolution content
  # delegated to a worker. `run_rebaser` mechanically re-verifies the
  # worker's claimed outcome before returning (see
  # `check_rebaser_worktree_state` in orchestrator/leerie.py) — this shell
  # function trusts the returned `status` as-is.
  # rebase_diagnosis_note is folded into pr_body once it's composed in step 2
  # below (pr_body does not exist yet at this point in the function).
  local rebase_diagnosis_note=""
  if git -C "$USER_REPO" rev-parse --verify "refs/heads/$pr_base_branch" \
       >/dev/null 2>&1 || \
     _repo_git_from_root "$USER_REPO" ls-remote --exit-code --heads origin \
       "$pr_base_branch" >/dev/null 2>&1; then
    local _rebase_scratch _rebase_worktree _rebase_repo _pre_rebase
    # The commit the rebaser rebases: the ref as its clone takes it. The
    # move below is a swap against it, and records it (DESIGN §6 *Where
    # leerie last left the ref*), so a move made meanwhile is never taken.
    _pre_rebase="$(git -C "$USER_REPO" rev-parse --verify -q \
      "refs/heads/$run_branch" 2>/dev/null || true)"
    _rebase_scratch="$(mktemp -d)"
    _rebase_worktree="$_rebase_scratch/rebase-${run_id}"
    # The rebaser's own repository (DESIGN §6 *The run's own repository*):
    # a worker never gets a linked worktree of the user's repository, whose
    # refs, stash and config it would share. Host-side and gone with this
    # function, so it may borrow the user's objects (`--shared`). Its `origin`
    # is the user's, carried by the same config rule as the run's repository;
    # the user's last-fetched view of the PR base comes along.
    _rebase_repo="$_rebase_scratch/rebase-${run_id}.git"
    if _host_finalize_rebase_repo "$_rebase_repo" "$run_branch" \
         "$pr_base_branch" && \
       git --git-dir="$_rebase_repo" -c core.hooksPath=/dev/null worktree add \
         "$_rebase_worktree" "$run_branch" \
         >/dev/null 2>&1; then
      echo "[leerie] finalize: attempting rebase of $(_terminal_safe "$run_branch") onto $(_terminal_safe "$pr_base_branch")" >&2
      # Write the python3 seam to a script file rather than a heredoc so the
      # invocation below stays a plain command (no command substitution), which
      # keeps it parseable under bash 3.2 (macOS's /bin/bash; see CLAUDE.md
      # "must run on bash 3.2") regardless of how the redirections are laid out.
      #
      # THE VERDICT GETS ITS OWN CHANNEL — argv[9], a file — and is NEVER
      # printed to stdout. `run_rebaser` calls `claude_p`, whose `log()` writes
      # the worker's whole progress trace to **stdout** (orchestrator/leerie.py
      # `log()` is a bare `print(..., flush=True)`). Capturing stdout here and
      # feeding it to `jq` therefore fed `jq` a few hundred lines of log text
      # followed by the JSON, so `jq` returned rc 5 and every run fell into the
      # `*)` arm below: measured, `rebase_disposition_status` was `unusable` in
      # 9 of 9 runs that ever reached the rebaser, i.e. the `rebased` and
      # `irreconcilable|failed` arms had NEVER executed. A run whose rebaser
      # returned a perfectly valid `{"status":"failed", ...}` with a full
      # conflict diagnosis had that diagnosis silently dropped instead of folded
      # into the PR body. Keeping the two on separate channels is the fix; the
      # log stream now reaches the operator's terminal (via stderr) instead of
      # being swallowed by a command substitution.
      local _rebaser_py="$_rebase_scratch/rebaser.py"
      local _rebaser_out="$_rebase_scratch/rebaser.json"
      cat > "$_rebaser_py" <<'PY'
import json, sys, importlib.util, pathlib

leerie_root, repo_root, run_id, worktree, run_branch, working_branch, \
    pr_base_branch, orch_path, out_path = (
        pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3],
        pathlib.Path(sys.argv[4]), sys.argv[5], sys.argv[6], sys.argv[7],
        pathlib.Path(sys.argv[8]), pathlib.Path(sys.argv[9]),
    )

spec = importlib.util.spec_from_file_location("leerie_orch", orch_path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
# Isolated, so the operator's user site and PYTHONPATH (where tenacity, which
# claude_p imports on a backoff, may live) come back explicitly, less any
# entry in the checkout or the run branch's tree (an editable install's .pth,
# direnv's PYTHONPATH=$PWD/src).
m.admit_operator_import_paths([repo_root, worktree])

result = m.run_rebaser(leerie_root, repo_root, run_id, worktree,
                        run_branch, working_branch, pr_base_branch)
# The verdict goes to its own file, never stdout: stdout carries the worker's
# log stream (leerie's `log()` prints there), and mixing them is what made this
# unparseable for every run before this fix.
out_path.write_text(json.dumps(result))
PY
      local _rebaser_json="" _rebaser_rc=0
      # The worker's log stream goes to the operator's terminal (stderr) and the
      # verdict is read back from its own file — but the invocation stays inside
      # a SUBSHELL. That is load-bearing, not cosmetic: callers source this file
      # under `set -euo pipefail`, and the old `$( … )` capture happened to
      # contain any `set -u` abort (e.g. an unset LEERIE_STATE_HOST_DIR, which
      # is genuinely unset on some paths) inside the substitution's subshell,
      # where `|| _rebaser_rc=$?` absorbed it. Running the command directly in
      # the current shell instead makes that same abort kill `host_finalize`
      # outright — measured, it broke 20 of 32 tests in
      # tests/test_host_finalize_sh.py, none of them about the rebase. `( … )`
      # restores the containment without restoring the shared channel.
      ( python3 -I "$_rebaser_py" "$LEERIE_STATE_HOST_DIR" \
          "$USER_REPO" "$run_id" "$_rebase_worktree" "$run_branch" \
          "$working_branch" "$pr_base_branch" \
          "$_HOST_FINALIZE_CODE/orchestrator/leerie.py" "$_rebaser_out" \
          >&2 ) || _rebaser_rc=$?
      if [ -f "$_rebaser_out" ]; then
        _rebaser_json="$(cat "$_rebaser_out" 2>/dev/null || true)"
      fi

      local _rebaser_status=""
      if [ "$_rebaser_rc" -eq 0 ] && [ -n "$_rebaser_json" ]; then
        _rebaser_status="$(printf '%s' "$_rebaser_json" | jq -r '.status // ""' 2>/dev/null || true)"
      else
        echo "[leerie] finalize: rebaser python seam failed (rc=$_rebaser_rc); skipping rebase" >&2
        printf '%s\n' "$_rebaser_json" | _terminal_relay >&2
      fi

      # Fetch the worktree's HEAD into a scratch ref BEFORE removing the
      # worktree — git refuses to fetch into a branch checked out in a
      # worktree, and the run branch is exactly that inside
      # $_rebase_worktree, so the fetch must land somewhere else first and
      # only update the real branch ref once the worktree (which pins the
      # checkout) is gone. Done unconditionally (regardless of status) so a
      # "rebased" claim always has a scratch-ref snapshot available; unused
      # scratch refs are deleted below.
      local _rebase_scratch_ref="refs/leerie-rebase-scratch/${run_id}"
      git -C "$USER_REPO" -c core.hooksPath=/dev/null fetch \
        --no-write-fetch-head --no-recurse-submodules \
        "$_rebase_worktree" \
        "HEAD:$_rebase_scratch_ref" --force >/dev/null 2>&1 || true
      # The PR base as the rebaser fetched it: the one remote-tracking ref
      # finalize reads afterwards (`working_branch=origin/<base>` below).
      # It used to reach the user's repository through the shared worktree.
      if [ "$_rebaser_status" = "rebased" ] && git --git-dir="$_rebase_repo" \
           rev-parse --verify -q "refs/remotes/origin/$pr_base_branch" \
           >/dev/null 2>&1; then
        git -C "$USER_REPO" -c core.hooksPath=/dev/null fetch --quiet \
          --no-tags --no-write-fetch-head \
          --no-recurse-submodules \
          "$_rebase_repo" \
          "+refs/remotes/origin/$pr_base_branch:refs/remotes/origin/$pr_base_branch" \
          >/dev/null 2>&1 || true
      fi
      rm -rf "$_rebase_scratch" 2>/dev/null || true

      case "$_rebaser_status" in
        rebased)
          # Advance the run branch's local ref to the scratch-ref snapshot,
          # then advance working_branch to the fresh base — otherwise a
          # later working_branch..run_branch diff (rev_range / DIFF_BASE)
          # would silently pick up the base's own unrelated commits (the
          # PROVEN pitfall: git rebase --onto replays only the old range,
          # so the stale working_branch is no longer the merge-base of the
          # rebased branch).
          #
          # The move is leerie's own, and is recorded as such with the
          # commit it replaced (DESIGN §6 *Where leerie last left the ref*):
          # otherwise the next bring-back takes it for the user's move,
          # warns, and never brings a resumed run's commits back (#757).
          local _rebased
          if _rebased="$(git -C "$USER_REPO" rev-parse --verify -q \
               "$_rebase_scratch_ref^{commit}" 2>/dev/null)" && \
             git -C "$USER_REPO" update-ref \
               "refs/heads/$run_branch" "$_rebased" "$_pre_rebase"; then
            working_branch="origin/$pr_base_branch"
            _host_finalize_update_run_json "$run_json" \
              "working_branch=$working_branch" \
              "rebased_from_sha=$_pre_rebase" "rebased_sha=$_rebased"
            echo "[leerie] finalize: rebased $(_terminal_safe "$run_branch") onto $(_terminal_safe "$pr_base_branch"); working_branch now $(_terminal_safe "$working_branch")" >&2
          else
            echo "[leerie] finalize: rebaser reported 'rebased' but fetch-back failed; pushing original branch" >&2
          fi
          ;;
        irreconcilable|failed)
          local _diagnosis
          _diagnosis="$(printf '%s' "$_rebaser_json" | jq -r '.diagnosis // ""' 2>/dev/null || true)"
          if [ -n "$_diagnosis" ] && [ "$_diagnosis" != "null" ]; then
            rebase_diagnosis_note="

## ⚠ Rebase onto \`$pr_base_branch\` was not applied

$_diagnosis"
          fi
          echo "[leerie] finalize: rebase not applied ($_rebaser_status); pushing $(_terminal_safe "$run_branch") as-is" >&2
          ;;
        *)
          # The one artifact that would identify why the rebase degraded is
          # $_rebaser_json — don't discard it. Truncate to keep the sidecar
          # and stderr bounded (the payload can carry a full worker
          # transcript on a crash) and record the jq parse status alongside
          # it, since a non-zero jq rc here means the JSON itself was
          # unparseable rather than merely missing `.status`.
          #
          # `tail`, not `head`: a JSON object's discriminating fields sit at
          # its END as often as its start, and when this arm fires because the
          # payload is malformed the tail is where the truncation/corruption
          # shows. The previous `head -c 2000` preserved 2000 bytes of whatever
          # came first and dropped the rest — which, while the verdict shared a
          # channel with the log stream, meant it preserved 2000 bytes of pure
          # log noise and discarded the JSON entirely, in all 9 runs that ever
          # reached this arm.
          local _rebaser_json_trunc _rebaser_jq_rc=0
          printf '%s' "$_rebaser_json" | jq -e '.status // ""' >/dev/null 2>&1 || _rebaser_jq_rc=$?
          _rebaser_json_trunc="$(_host_finalize_tail_bytes 2000 "$_rebaser_json")"
          echo "[leerie] finalize: rebaser returned no usable status; pushing $(_terminal_safe "$run_branch") as-is" >&2
          echo "[leerie] finalize: rebaser raw payload (truncated, jq_rc=$_rebaser_jq_rc): $(_terminal_safe "$_rebaser_json_trunc")" >&2
          _host_finalize_update_run_json "$run_json" \
            "rebase_disposition_status=unusable" \
            "rebase_disposition_jq_rc=$_rebaser_jq_rc" \
            "rebase_disposition_raw_json=$_rebaser_json_trunc"
          ;;
      esac
      git -C "$USER_REPO" update-ref -d "$_rebase_scratch_ref" \
        >/dev/null 2>&1 || true
    else
      rm -rf "$_rebase_scratch" 2>/dev/null || true
      echo "[leerie] finalize: could not create rebase worktree; skipping rebase" >&2
    fi
  fi

  # Note the re-push (DESIGN §6 *Finalization*). If pushed_at is set and we
  # reached here, the early short-circuit above already ruled out both the
  # equal-tips no-op AND the diverged-origin case — so origin is either a
  # strict ancestor of (or absent vs) local, a prior finalize having pushed
  # a PARTIAL branch, and the push below fast-forwards; or it is leerie's
  # own pushed rebase the run has moved past (`_lease`), and the push below
  # replaces exactly that commit. We have now PASSED the completion gate, so
  # a re-push publishes a complete branch. pushed_at stays set, so the chain
  # wave-skip signal (which reads the field, not the tip) is unaffected.
  if [ -n "$_lease" ]; then
    echo "[leerie] finalize: origin holds the rebased copy finalize pushed ($(_terminal_safe "$_lease")), and the run has commits past it; publishing over it" >&2
  elif [ -n "$(jq -r --arg a "$(_host_finalize_alias "$run_json")" '.repos[$a].pushed_at // ""' "$run_json")" ]; then
    echo "[leerie] finalize: run marked pushed but origin is not up to date (partial prior push); re-pushing" >&2
  fi

  # --- step 1: push -----------------------------------------------------
  local push_args=(_repo_git_push "$USER_REPO" -u origin "$run_branch")
  [ "${NO_VERIFY_PUSH:-false}" = "true" ] && push_args+=(--no-verify)
  [ -n "$_lease" ] && push_args+=("--force-with-lease=refs/heads/$run_branch:$_lease")

  echo "[leerie] finalize: pushing $(_terminal_safe "$run_branch") to origin$([ "${NO_VERIFY_PUSH:-false}" = "true" ] && echo " (--no-verify)")" >&2
  # Capture the push's two streams SEPARATELY, because the two
  # consumers below want different things and merging them breaks one.
  #
  # The CLASSIFIER must keep seeing stderr alone. git forwards a pre-push
  # hook's stdout to git's own stdout, and a hook that refreshes submodules
  # or runs `git ls-remote` prints git's own `fatal:`/`remote:`-framed lines
  # there — folding stdout into the classified blob flips a hook failure to
  # "auth/network" and suppresses the `--no-verify` hint that would have
  # helped. Measured against this file's own classifier: 3 of 3 adversarial
  # hook shapes flip, while real `tsc`/`vitest` output does not. Keeping the
  # streams apart leaves the committed 23-case corpus score unchanged BY
  # CONSTRUCTION rather than by re-measurement.
  #
  # The OPERATOR needs stdout. `tsc` and `biome` write diagnostics there
  # (jest and vitest use stderr, which is why this went unnoticed), so
  # discarding it recorded a `push_error` of two pnpm deprecation warnings
  # for a push whose real cause was 13 lines of TS2307 — undiagnosable from
  # leerie's own output, three misdiagnoses, on a $57 run (barnacle,
  # 2026-08-17).
  #
  # `push_hook_out` holds the hook's stdout WITHOUT the section marker, and
  # exists for one reason: the marker text below contains the words
  # "pre-push" and "hook", so the `_hook_name` grep further down matches the
  # marker itself and reports the label as the hook's name (measured — the
  # hint read "(pre-push hook failed)" where husky's own banner further down
  # the same blob says "pre-push script failed"). Grepping a variable that
  # never contained leerie's own prose is what keeps a label from being read
  # as evidence.
  local push_stderr push_hook_out push_all _po _pe _prc=0
  push_hook_out=""
  _po="$(mktemp 2>/dev/null || true)"
  _pe="$(mktemp 2>/dev/null || true)"
  if [ -z "$_po" ] || [ -z "$_pe" ]; then
    # No writable temp dir — the full-`/tmp` case the classifier's own
    # comment documents (N30). Degrade to the historical stderr-only
    # capture rather than losing the push output entirely.
    rm -f "$_po" "$_pe" 2>/dev/null || true
    push_stderr="$("${push_args[@]}" 2>&1 >/dev/null)" || _prc=$?
    push_all="$push_stderr"
  else
    "${push_args[@]}" >"$_po" 2>"$_pe" || _prc=$?
    push_stderr="$(cat "$_pe")"
    push_all="$push_stderr"
    if [ -s "$_po" ]; then
      push_hook_out="$(cat "$_po")"
      push_all="$push_all
--- pre-push hook output (stdout) ---
$push_hook_out"
    fi
    rm -f "$_po" "$_pe" 2>/dev/null || true
  fi
  if [ "$_prc" -ne 0 ]; then
    # Bound what is PERSISTED, not just what is printed: a hook running a
    # test suite writes megabytes, and run.json is a small record the
    # launcher reads whole (its run and chain tables print `push_error`).
    # Tail-anchored, because the informative end of a compiler or
    # test-runner report is its tail. The bound is not what lets jq record
    # it: `_host_finalize_update_run_json` hands jq every value through a
    # file, so a value of any size is written.
    #
    # Counted in BYTES (`_host_finalize_tail_bytes`), never by a
    # `${#push_all}` test in the caller's locale: under UTF-8 that counts
    # CHARACTERS, and a 7-character Japanese string reports 7 and occupies
    # 21. A shorter text comes back whole, so the equality test below adds
    # the marker only when something was really cut. Both sides have been
    # through `$( )`, so trailing-newline stripping is symmetric and cannot
    # make a whole-input case look truncated.
    local push_persist
    push_persist="$(_host_finalize_tail_bytes 32768 "$push_all")"
    if [ "$push_persist" != "$push_all" ]; then
      push_persist="…(truncated to the last 32 KiB)…
$push_persist"
    fi
    _host_finalize_update_run_json "$run_json" \
      "pushed_at=" "push_error=${push_persist:-git push failed}" \
      "pr_url=" "pr_error="
    echo "leerie: error: git push failed for branch \`$(_terminal_safe "$run_branch")\`." >&2
    echo "  Local state is intact:" >&2
    echo "    - run branch:     $(_terminal_safe "$run_branch") (holds all wave merges)" >&2
    echo "    - working branch: $(_terminal_safe "$working_branch") (unchanged from run start)" >&2
    echo "    - PR base branch: $(_terminal_safe "$pr_base_branch") (intended PR base)" >&2
    echo "  Resolve and retry manually:" >&2
    echo "    git push -u origin $(_terminal_safe "$run_branch")$([ "${NO_VERIFY_PUSH:-false}" = "true" ] && echo " --no-verify")" >&2
    # The terminal gets a much tighter bound than run.json — a pre-push hook
    # running a test suite reaches megabytes easily, and the same tail-anchor
    # reasoning applies as above (and as the rebaser's `*)` arm applies to a
    # malformed JSON payload). `${#}` is fine here where it is not above:
    # this bound is cosmetic, so counting characters rather than bytes only
    # changes how much scrollback a multibyte payload occupies, never
    # whether a later command can be exec'd.
    local push_display="$push_all"
    if [ "${#push_all}" -gt 4000 ]; then
      push_display="…(truncated; more in run.json \`push_error\`)…
$(_host_finalize_tail_bytes 4000 "$push_all")"
    fi
    echo "  Push output was (stderr, plus any pre-push hook stdout):" >&2
    # `sed` rather than `printf '    %s\n'`: that form indents only the
    # FIRST line of a multi-line value, which ran the git error onto the
    # end of a hook's last line and read as one corrupted sentence.
    printf '%s\n' "$push_display" | sed 's/^/    /' | _terminal_relay >&2
    if _host_finalize_pre_push_hook_present "$USER_REPO" \
        && ! _host_finalize_is_auth_or_network_push_error "$push_stderr"; then
      local _hook_name _checked_out _blt_passed
      # Vendor-text grep kept only as a supplementary "which hook" naming
      # signal, per N24's scope note — never as the classification itself.
      # `|| true` guards against `set -o pipefail`: under the non-branded-
      # hook case this grep is EXPECTED to find nothing, and pipefail would
      # otherwise make that no-match propagate as the pipeline's exit status
      # (even though `head -1` itself succeeds), aborting the whole function
      # under `set -e` before the hint below ever prints.
      #
      # It reads the hook's stdout as well as stderr, and that is not
      # cosmetic: husky v9 prints its banner on STDOUT. Measured — a repo
      # with `core.hooksPath=.husky/_` runs `.husky/_/h`, whose line 20 is
      # `[ $c != 0 ] && echo "husky - $n script failed (code $c)"`, a bare
      # `echo` with no `>&2`. So under the historical stderr-only capture
      # this grep could never match the commonest hook runner in existence,
      # and the hint always fell back to its generic default. Safe because
      # this is the naming signal alone — classification stays on
      # `push_stderr` in the guard above, which is what keeps the corpus
      # score intact. It reads `push_hook_out` rather than `push_all` so the
      # section marker's own "pre-push hook" text cannot be matched first.
      _hook_name="$(printf '%s\n%s' "$push_stderr" "$push_hook_out" | grep -oE '(pre-push|pre-commit|commit-msg|pre-receive) (script|hook)' | sed -n 1p || true)"
      echo "  This looks like a failing git hook ($(_terminal_safe "${_hook_name:-pre-push}") failed) rather than a push/auth/network problem." >&2
      # WHICH TREE the hook measured is the fact that ends the confusion,
      # and nothing used to say it. git runs pre-push in the repo root
      # against whatever is CHECKED OUT; leerie never checks out the run
      # branch (the rebase uses a disposable worktree), so a hook that
      # lints or typechecks the working tree is reporting on the host's
      # state, not on the commits being pushed. Measured once: the hook
      # rejected a push over 13 TS2307 errors that existed on the checked-
      # out base branch because the host's node_modules was three weeks
      # stale, while the run's own two files were clean.
      _checked_out="$(git -C "$USER_REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
      echo "  Note the hook ran against your checkout's working tree ($(_terminal_safe "${_checked_out:-current branch}")), NOT the" >&2
      echo "  commits being pushed — leerie never checks out $(_terminal_safe "$run_branch"). A hook that lints or" >&2
      echo "  typechecks the working tree is measuring host state; check that your dependencies" >&2
      echo "  are installed and up to date before assuming this run is at fault." >&2
      # `[]?` tolerates an absent/!object blt_results; `|| true` keeps a
      # missing or unreadable state.json (the fail-open completion-gate
      # case reaches here) from aborting the hint under `set -e`.
      _blt_passed="$(jq -r '[.blt_results[]? | select(.passed == true) | .command]
                            | unique | join(", ")' "$state_json" 2>/dev/null || true)"
      if [ -n "$_blt_passed" ] && [ "$_blt_passed" != "null" ]; then
        echo "  leerie already verified the integrated tree in-container; these passed there:" >&2
        echo "    $(_terminal_safe "$(printf '%s' "$_blt_passed" | cut -c1-300)")" >&2
      fi
      echo "  If the hook failure is expected or unrelated to this run's changes, bypass it with:" >&2
      echo "    git push -u origin $(_terminal_safe "$run_branch") --no-verify" >&2
      echo "  (or set NO_VERIFY_PUSH=true before invoking finalize)." >&2
    fi
    return 1
  fi
  local pushed_at
  pushed_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  _host_finalize_update_run_json "$run_json" "pushed_at=$pushed_at" "push_error="
  echo "[leerie] finalize: pushed $(_terminal_safe "$run_branch")" >&2

  # --- step 2: PR creation ---------------------------------------------
  # A PR still open for the branch has followed the push; `gh pr create`
  # would fail on it and clear the `pr_url` it is recorded under (DESIGN §6
  # *Finalization*, #761). One merged or closed, or one gh cannot read, does
  # not hold the push's commits, so a PR is opened as for a first push. gh
  # runs from `/` (DESIGN §6 *The host never runs a program the checkout
  # chose*), as `gh pr create` does below.
  local _open_pr _open_pr_state=""
  _open_pr="$(jq -r --arg a "$(_host_finalize_alias "$run_json")" '.repos[$a].pr_url // ""' "$run_json")"
  if [ -n "$_open_pr" ]; then
    local _op_gd
    _op_gd="$(git -C "$USER_REPO" rev-parse --absolute-git-dir 2>/dev/null || true)"
    _open_pr_state="$( ( cd / && GIT_DIR="$_op_gd" GIT_WORK_TREE="$USER_REPO" \
      gh pr view "$_open_pr" --json state --jq .state ) 2>/dev/null || true)"
  fi
  if [ "$_open_pr_state" = "OPEN" ]; then
    echo "[leerie] finalize: PR $(_terminal_safe "$_open_pr") follows the push" >&2
    return 0
  fi

  # Primary path: the pr_writer worker (DESIGN §6 *Finalization*) wrote
  # pr_title + pr_body to run.json. Use them when present.
  # Fallback: compose a deterministic body from state.json.
  local pr_title pr_body pr_title_llm pr_body_llm
  pr_title_llm="$(jq -r '.pr_title // ""' "$run_json")"
  pr_body_llm="$(jq -r '.pr_body // ""' "$run_json")"

  if [ -n "$pr_title_llm" ] && [ -n "$pr_body_llm" ]; then
    pr_title="leerie: $pr_title_llm"
    pr_body="$pr_body_llm"
  else
    # Deterministic fallback. Every `jq` here reads $state_json, which may
    # be ABSENT (the fail-open completion-gate case reaches here when the
    # pr_writer worker didn't populate pr_title/pr_body). `2>/dev/null ||
    # true` keeps each read from aborting finalize under the launcher's
    # `set -euo pipefail` when the file is missing/unreadable; the empty
    # result then degrades to "n/a" (via or_na_helper) or an empty section.
    local task first_cat source_of_truth started_at finished_at
    local wave_count subtask_count worker_count working_branch_display
    or_na_helper() { [ -n "$1" ] && [ "$1" != "null" ] && printf '%s' "$1" || printf 'n/a'; }
    task="$(jq -r '.task // ""' "$state_json" 2>/dev/null || true)"
    first_cat="$(or_na_helper "$(jq -r '.categories[0] // ""' "$state_json" 2>/dev/null || true)")"
    source_of_truth="$(or_na_helper "$(jq -r '.answers.source_of_truth // ""' "$state_json" 2>/dev/null || true)")"
    started_at="$(or_na_helper "$(jq -r '.started_at // ""' "$state_json" 2>/dev/null || true)")"
    finished_at="$(or_na_helper "$(jq -r '.finished_at // ""' "$state_json" 2>/dev/null || true)")"
    wave_count="$(jq -r '.waves | length' "$state_json" 2>/dev/null || true)"
    subtask_count="$(jq -r '[.waves[] | length] | add // 0' "$state_json" 2>/dev/null || true)"
    worker_count="$(or_na_helper "$(jq -r '.worker_count // ""' "$state_json" 2>/dev/null || true)")"
    working_branch_display="$(or_na_helper "$working_branch")"

    # Cost line — mirror of compose_pr_body's cost_line (orchestrator/leerie.py).
    # jq emits the "- Cost: ..." line only when a telemetry block is present
    # (absent on pre-classify orphans), matching the Python guard; the leading
    # newline is trimmed by the heredoc when cost_line is empty. `group` and
    # `money` reproduce Python's `${x:,.2f}` (thousands separators + 2-decimal
    # cents) for both the dollar figure and the token counts, so this fallback
    # is format-identical to compose_pr_body — with ONE residual edge: an exact
    # half-cent (e.g. 2.675) rounds up here (`round` is half-up) but down in
    # Python (IEEE-754 repr of 2.675 is 2.67499…), a sub-cent difference that
    # never arises on a real summed cost. Under the launcher's `set -euo
    # pipefail`, `2>/dev/null || true` keeps a missing/malformed state.json from
    # aborting finalize (cost_line then degrades to empty).
    local cost_line
    cost_line="$(jq -r '
      def group:
        tostring | . as $s | ($s | explode | reverse) as $r
        | ([range(0; ($r|length))]
           | map( ([$r[.]] | implode)
                  + (if . > 0 and (. % 3 == 0) then "," else "" end) )
           | reverse | join(""));
      def money:
        (. * 100 | round) as $c
        | (($c / 100) | floor) as $dollars
        | ($c % 100) as $cents
        | "$" + ($dollars | group) + "."
          + (if $cents < 10 then "0" else "" end) + ($cents | tostring);
      (.telemetry // {})
      | select(. != {})
      | "- Cost: " + ((.cost_usd // 0) | money)
        + " (" + ((.calls // 0) | tostring) + " calls, "
        + ((.input_tokens // 0) | group) + " in / "
        + ((.output_tokens // 0) | group) + " out tokens)"
    ' "$state_json" 2>/dev/null || true)"

    pr_title="leerie: $run_id"
    pr_body="$(cat <<EOF
## Task

$task

## Classification

- Category: $first_cat
- Source of truth: $source_of_truth

## Run summary

- Run ID: $run_id
- Started: $started_at
- Finished: $finished_at
- Waves: $wave_count, subtasks: $subtask_count
- Workers: $worker_count
${cost_line:+$cost_line
}- Generated by [leerie](https://github.com/enricai/leerie) on \`$working_branch_display\`.

See \`.leerie/runs/$run_id/state.json\` for full run state.
EOF
)"
    # Deploy-ordering note (DESIGN §5, `requires` with `extent: external`).
    # Mirror the Python
    # compose_pr_body renderer (orchestrator/leerie.py) so a run that falls
    # all the way through to this LLM-less bash fallback still surfaces
    # cross-repo prerequisites. Read external_preconditions straight from
    # state.json — it lives in STATE_FIELDS, so no run.json persistence is
    # needed. jq emits nothing when the key is absent/empty; `2>/dev/null ||
    # true` keeps a missing/unreadable state.json from aborting finalize
    # under `set -euo pipefail`.
    local deploy_note
    deploy_note="$(jq -r '
      (.external_preconditions // [])
      | select(length > 0)
      | "\n## ⚠ Deploy-ordering\n\nOne or more cross-repo prerequisites were declared by the planner. Merge and deploy the following before merging this PR:\n\n"
        + ([.[]
            | "- **" + (.tag // "(unknown)") + "**"
              + ( (([.reasons // [] | .[] | .reason // "" | select(. != "")]) | join("; "))
                  | if . != "" then " — " + . else "" end )
           ] | join("\n"))
    ' "$state_json" 2>/dev/null || true)"
    if [ -n "$deploy_note" ]; then
      pr_body="$pr_body$deploy_note"
    fi

    # End-state section (DESIGN §6 *The PR's end-state section is rendered
    # by code, from typed state*). The orchestrator renders it once at
    # finalize (`_format_pr_end_state_section`) and writes it to run.json as
    # `pr_end_state`; this fallback appends that text as-is, so there is no
    # second renderer to keep in sync. INSIDE the fallback branch only: on
    # the pr_writer path the orchestrator already appended it to pr_body.
    # `2>/dev/null || true` keeps a missing or unreadable run.json from
    # aborting finalize under `set -euo pipefail`.
    local end_state
    end_state="$(jq -r '.pr_end_state // "" | strings' "$run_json" 2>/dev/null || true)"
    if [ -n "$end_state" ]; then
      pr_body="$pr_body
$end_state"
    fi
  fi

  # Fold in the rebaser's diagnosis (if the best-effort rebase above was
  # not applied) regardless of which pr_body composition path ran.
  if [ -n "$rebase_diagnosis_note" ]; then
    pr_body="$pr_body$rebase_diagnosis_note"
  fi

  # The resolved PR base (pr_base_branch, or working_branch when no
  # override) may no longer exist on origin — e.g. a stacked run whose
  # parent was squash-merged (and branch-deleted) while this run was in
  # flight, or an overridden base that was renamed/removed. Detect and
  # fall back to the repo's default branch so `gh pr create` doesn't 404.
  local original_pr_base_branch="$pr_base_branch"
  if ! _repo_git_from_root "$USER_REPO" ls-remote --exit-code --heads origin "$pr_base_branch" >/dev/null 2>&1; then
    local default_branch
    default_branch="$(_repo_git_from_root "$USER_REPO" remote show origin 2>/dev/null \
                       | sed -n 's/.*HEAD branch: //p')"
    if [ -n "$default_branch" ]; then
      echo "[leerie] finalize: base branch $(_terminal_safe "$pr_base_branch") no longer exists on origin; falling back to $default_branch" >&2
      pr_base_branch="$default_branch"
    fi
  fi

  # An `unconverged` run (DESIGN §6 *The run outcome is decided once*) still
  # opens its PR — it carries everything that did converge — but as a draft,
  # so it cannot be mistaken for finished work.
  # A plain string, not an array: an empty array under `set -u` is an
  # unbound variable on macOS's bash 3.2.
  local pr_draft=""
  if [ "$(jq -r '.outcome // ""' "$run_json")" = "unconverged" ]; then
    pr_draft="--draft"
  fi
  echo "[leerie] finalize: opening ${pr_draft:+draft }PR against $(_terminal_safe "$pr_base_branch")" >&2
  local pr_output pr_ok=false _pr_gd
  _pr_gd="$(git -C "$USER_REPO" rev-parse --absolute-git-dir 2>/dev/null || true)"
  # GitHub's API may not have indexed the freshly-pushed refs yet;
  # retry with backoff to ride out the race (symptom: "Head sha
  # can't be blank" / "No commits between" immediately after push).
  # Indexing lag has been observed to exceed the original 11 s window
  # (PR-#22 incident: a manual PR 8 min post-push was the first to
  # succeed); 0/5/10/20/30 gives ~68 s of coverage.
  # Only that race is waited out: a rejection of the request itself is the
  # same on every attempt (DESIGN §6 *Only a failure that waiting can change
  # is retried*).
  for _pr_delay in 0 5 10 20 30; do
    if [ "$_pr_delay" -gt 0 ]; then
      _host_finalize_pr_create_rejected "$pr_output" && break
      echo "[leerie] finalize: gh pr create failed; retrying in ${_pr_delay}s…" >&2
      sleep "$_pr_delay"
    fi
    # gh runs from `/` and finds the repository through GIT_DIR and
    # GIT_WORK_TREE, which it honours, so it starts no program in the
    # checkout (DESIGN §6 *The host never runs a program the checkout
    # chose*).
    # Whatever path composed it, the body sent fits the forge (DESIGN §6
    # *The PR body always fits the forge, and nothing is lost to the fit*):
    # the text measured is the text sent, its final newline included, so the
    # fitted body is piped straight to gh rather than captured.
    if pr_output="$(printf '%s\n' "$pr_body" \
                    | _host_finalize_pr_body_to_send "$run_dir" \
                    | ( cd / && GIT_DIR="$_pr_gd" GIT_WORK_TREE="$USER_REPO" gh pr create \
                      ${pr_draft:+"$pr_draft"} \
                      --base "$pr_base_branch" \
                      --head "$run_branch" \
                      --title "$pr_title" \
                      --body-file - 2>&1 ))"; then
      pr_ok=true
      break
    fi
  done
  _host_finalize_pr_body_sent "$run_dir" "$pr_ok"
  if [ "$pr_ok" != "true" ]; then
    # PR-creation failure is NON-fatal — push succeeded.
    _host_finalize_update_run_json "$run_json" \
      "pr_url=" "pr_error=${pr_output:-gh pr create failed}"
    echo "⚠  \`gh pr create\` failed; branch was pushed successfully." >&2
    echo "  Pushed branch: $(_terminal_safe "$run_branch") (on origin)" >&2
    if [ "$pr_base_branch" != "$original_pr_base_branch" ]; then
      echo "  (base branch $(_terminal_safe "$original_pr_base_branch") was already deleted from origin;" >&2
      echo "   tried fallback to $(_terminal_safe "$pr_base_branch"), which also failed)" >&2
    fi
    echo "  Open the PR manually:" >&2
    echo "    gh pr create --base $(_terminal_safe "$pr_base_branch") --head $(_terminal_safe "$run_branch")" >&2
    echo "  Or via the GitHub web UI for the repo." >&2
    echo "  gh stderr was:" >&2
    printf '%s\n' "$pr_output" | sed 's/^/    /' | _terminal_relay >&2
    return 0
  fi
  local pr_url
  pr_url="$(printf '%s' "$pr_output" | tail -n 1)"
  _host_finalize_update_run_json "$run_json" "pr_url=$pr_url" "pr_error="
  echo "[leerie] finalize: opened PR $(_terminal_safe "$pr_url")" >&2
  return 0
}
