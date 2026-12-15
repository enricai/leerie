"""Behavioral tests for scripts/host-finalize.sh.

Companion to tests/test_finalize_sh_behavior.py (which covers
scripts/finalize.sh, the in-container verifier). This file covers
scripts/host-finalize.sh, the host-side push+PR block extracted from
the leerie launcher to make `leerie finalize <run-id>` actually finalize
(Audit Drift 7).

The tests source host-finalize.sh in a bash subprocess with stubbed
`git` and `gh` (writes-to-log instead of touching real remotes) and
assert on:
  - early-exit invariants (no_push, already-pushed, missing branch)
  - run.json sidecar updates (pushed_at, push_error, pr_url, pr_error)

Push/PR end-to-end with a real local git repo is covered separately by
test_finalize_sh_behavior.py's harness pattern; this file focuses on the
extracted function's contract.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ

# host-finalize.sh is host-owned by design (DESIGN §6 *Finalization*: gh auth,
# ssh-agent, and Keychain are host-side, so the container cannot push). It
# parses run.json with real `jq`, which this harness stubs neither — unlike
# `git`/`gh`, jq is inherited from whatever machine runs pytest. A dev host and
# CI both ship it; the leerie image deliberately does not. See
# `tests/conftest.py`'s HAS_JQ for why installing jq into the image is the
# wrong fix.
pytestmark = pytest.mark.skipif(
    not HAS_JQ,
    reason="host-only script: needs real `jq`, which the launcher guarantees "
           "on the host and the leerie image deliberately omits",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HOST_FINALIZE_SH = REPO_ROOT / "scripts" / "host-finalize.sh"


def _make_stub_bin(tmp_path: Path, name: str, body: str) -> None:
    """Write a stub `name` binary that logs to ${name}.log and runs `body`."""
    p = tmp_path / name
    p.write_text(f"#!/usr/bin/env bash\necho \"$@\" >> {tmp_path}/{name}.log\n{body}\n")
    p.chmod(0o755)


def _make_run(tmp_path: Path, run_id: str, run_json: dict,
              state_json: dict | None = None) -> Path:
    user_repo = tmp_path / "user-repo"
    run_dir = user_repo / ".leerie" / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps(run_json))
    if state_json is not None:
        (run_dir / "state.json").write_text(json.dumps(state_json))
    return run_dir


def _run_host_finalize(tmp_path: Path, run_dir: Path,
                       git_body: str = "exit 0",
                       gh_body: str = "echo https://github.com/o/r/pull/1",
                       python3_body: str | None = None,
                       extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Source host-finalize.sh in bash with stubbed git/gh and call
    host_finalize <run_dir>. Returns the CompletedProcess.

    `python3_body`, if given, stubs `python3` (the rebaser seam) with a
    controlled payload instead of letting the real interpreter attempt (and
    fail) to import orchestrator/leerie.py. `extra_env` merges into the
    subprocess environment (e.g. LEERIE_REPO/LEERIE_STATE_HOST_DIR, which
    the rebaser seam reads and which are otherwise left unset — under
    `set -u` an unset reference there already routes into the seam-failure
    branch, which is what every other test in this file implicitly relies
    on; tests that need a deterministic, non-empty rebaser payload should
    set these explicitly via python3_body + extra_env instead)."""
    _make_stub_bin(tmp_path, "git", git_body)
    _make_stub_bin(tmp_path, "gh", gh_body)
    # No-op `sleep` so the gh-pr-create retry loop's backoff
    # (0/5/10/20/30s) is exercised WITHOUT real wall-clock delay — a
    # PR-failure test would otherwise spend ~68s sleeping. The retry
    # logic is still verified (the loop iterates and re-invokes `gh`,
    # visible in gh.log); only the delay is removed.
    _make_stub_bin(tmp_path, "sleep", "exit 0")
    if python3_body is not None:
        # The stub stands in for the rebaser seam only: the terminal filter
        # (`_terminal_relay`, `python3 -I -S <scripts>/terminal-text.py`) is
        # the real interpreter, by absolute path.
        _make_stub_bin(tmp_path, "python3",
                       'case "${3:-}" in */terminal-text.py) '
                       'exec /usr/bin/python3 "$@" ;; esac\n' + python3_body)
    user_repo = run_dir.parent.parent.parent  # .leerie/runs/<id>/.. → .leerie → repo
    # Run under `set -euo pipefail` to match production faithfully:
    # host-finalize.sh is always sourced INTO the launcher, which sets
    # `set -euo pipefail` (leerie:17). Without this, a failing command
    # substitution inside host_finalize (e.g. `ls-remote` on an absent
    # origin → pipefail rc 128) would be silently swallowed by the test
    # but abort finalize in production. Matching shell options here is
    # what makes those `|| true` guards actually verified.
    script = f"set -euo pipefail; . {HOST_FINALIZE_SH}; host_finalize {run_dir}"
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "USER_REPO": str(user_repo),
        "HOME": str(tmp_path),
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", "-c", script],
        env=env,
        # `errors="replace"` because the code under test can legitimately
        # emit a byte-truncated multibyte payload: the push-output bounds
        # are `tail -c`, which cuts by bytes and so can land mid-character
        # in a UTF-8 hook report. Strict decoding makes the harness raise
        # UnicodeDecodeError before a single assertion runs — testing the
        # harness rather than the code. (jq is unbothered: it substitutes
        # U+FFFD and still writes valid JSON at rc 0, verified.)
        capture_output=True, text=True, errors="replace", check=False,
    )


# --- early-exit invariants ------------------------------------------------

def test_skips_when_no_push_true(tmp_path):
    """run.json has no_push=true → skip with the "no_push=true" message,
    return 0 without touching git or gh."""
    run_dir = _make_run(tmp_path, "feat-x-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-x-aaaaaa"}},
        "working_branch": "main",
        "no_push": True,
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    assert "no_push=true" in r.stderr
    # No git or gh invocations.
    assert not (tmp_path / "git.log").exists() or (tmp_path / "git.log").read_text() == ""


def test_skips_when_already_pushed_and_origin_up_to_date(tmp_path):
    """run.json has pushed_at set AND origin already matches the local
    run-branch tip → idempotent re-invocation; return 0 without a second
    push. The idempotency gate is tip-aware (DESIGN §6 *Finalization*):
    pushed_at alone is not enough — origin must match."""
    run_dir = _make_run(tmp_path, "feat-y-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-y-aaaaaa", "pushed_at": "2026-05-29T16:00:00+00:00"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T15:00:00+00:00",
    })
    # git stub: rev-parse (local tip) and ls-remote (origin tip) both
    # return the SAME sha → tips equal → no-op.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/heads/x\n'; exit 0
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "already pushed" in r.stderr
    assert "origin up to date" in r.stderr
    # No `git push` was invoked (only rev-parse / ls-remote). Match the
    # push subcommand token, not the substring — the tmp path contains
    # "pushed".
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any(
        "push" in line.split() for line in git_log.splitlines()
    )
    assert not push_invoked, git_log


def test_repushes_when_local_ahead_of_origin(tmp_path):
    """run.json has pushed_at set but the local run-branch tip is AHEAD of
    origin (a prior finalize pushed a PARTIAL branch — the PR-#22 wedge).
    The run is complete (completed_waves == len(waves)), so host_finalize
    falls through to a fast-forward re-push + PR instead of no-op'ing."""
    run_dir = _make_run(
        tmp_path, "feat-ahead-aaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/feat-ahead-aaaa", "pushed_at": "2026-05-29T16:00:00+00:00"}},
            "working_branch": "main",
            "finished_at": "2026-05-29T17:00:00+00:00",
        },
        state_json={"task": "x", "started_at": "2026-05-29T15:00:00+00:00",
                    "categories": ["feature"], "waves": [[]],
                    "completed_waves": 1},
    )
    # git stub: local tip 'bbbb…' != origin tip 'aaaa…', and origin IS a
    # strict ancestor (merge-base --is-ancestor exits 0) → fast-forward
    # re-push. Track that `push` is invoked.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/heads/x\n'; exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "merge-base" ]; then
  exit 0   # origin is an ancestor of local → fast-forward
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "re-pushing" in r.stderr
    # A `git push` DID happen (match the subcommand token, not the tmp
    # path substring), and a PR was opened.
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any(
        "push" in line.split() for line in git_log.splitlines()
    )
    assert push_invoked, git_log
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pr_url") is not None
    assert after["repos"]["repo"].get("pr_error") is None


def test_diverged_origin_does_not_repush(tmp_path):
    """When pushed_at is set and the local tip differs from origin but
    origin has DIVERGED (not a strict ancestor of local — `merge-base
    --is-ancestor` fails), host_finalize must NOT re-push: a plain push
    could not fast-forward. It keeps the idempotent short-circuit instead
    (DESIGN §6 *Finalization*)."""
    run_dir = _make_run(
        tmp_path, "feat-diverged-aa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/feat-diverged-aa", "pushed_at": "2026-05-29T16:00:00+00:00"}},
            "working_branch": "main",
            "finished_at": "2026-05-29T17:00:00+00:00",
        },
        state_json={"task": "x", "started_at": "2026-05-29T15:00:00+00:00",
                    "categories": ["feature"], "waves": [[]],
                    "completed_waves": 1},
    )
    # git stub: local 'bbbb…' != origin 'aaaa…', but merge-base
    # --is-ancestor FAILS (exit 1) → diverged → must not re-push.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/heads/x\n'; exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "merge-base" ]; then
  exit 1   # origin is NOT an ancestor → diverged
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "diverged" in r.stderr
    # No push — a diverged origin is left for manual resolution.
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any(
        "push" in line.split() for line in git_log.splitlines()
    )
    assert not push_invoked, git_log


def test_already_pushed_up_to_date_noops_even_with_incomplete_waves(tmp_path):
    """Regression guard: an already-pushed run whose origin matches the
    local tip must no-op (return 0) EVEN IF state.json shows
    completed_waves < len(waves) — a resume artifact, or a run pushed under
    old semantics then re-finalized. The tip-aware idempotency short-circuit
    runs BEFORE the completion gate, so a genuinely-pushed run is never
    refused with 'refusing to finalize' (DESIGN §6 *Finalization*: only the
    re-push is gated on completeness, not the equal-tips no-op)."""
    run_dir = _make_run(
        tmp_path, "feat-done-aaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/feat-done-aaaa", "pushed_at": "2026-05-29T16:00:00+00:00"}},
            "working_branch": "main",
            "finished_at": "2026-05-29T15:00:00+00:00",
        },
        # Incomplete waves — would trip the completion gate if it ran first.
        state_json={"task": "x", "started_at": "2026-05-29T15:00:00+00:00",
                    "categories": ["feature"],
                    "waves": [[1], [2], [3]], "completed_waves": 1},
    )
    # git stub: local tip == origin tip → already pushed, up to date.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "cccccccccccccccccccccccccccccccccccccccc"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  printf 'cccccccccccccccccccccccccccccccccccccccc\trefs/heads/x\n'; exit 0
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "origin up to date" in r.stderr
    assert "refusing to finalize" not in r.stderr
    # No push happened.
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any(
        "push" in line.split() for line in git_log.splitlines()
    )
    assert not push_invoked, git_log


def test_fails_when_branch_missing(tmp_path):
    """run.json missing the `branch` field → error and return 1."""
    run_dir = _make_run(tmp_path, "feat-z-aaaaaa", run_json={
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 1, r.stderr
    assert "missing branch info" in r.stderr


def test_records_push_error_on_git_push_failure(tmp_path):
    """git push fails → push_error set on sidecar, pushed_at stays null,
    function returns 1."""
    run_dir = _make_run(tmp_path, "feat-q-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-q-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    # git stub: emit a fake error to stderr and exit 1 on `push`.
    git_body = '''
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  echo "fatal: simulated push failure" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 1, r.stderr
    assert "git push failed" in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("push_error") is not None
    assert "simulated push failure" in after["repos"]["repo"]["push_error"]
    assert after["repos"]["repo"].get("pushed_at") is None


def test_diagnoses_husky_pre_push_hook_failure(tmp_path):
    """git push fails with a husky pre-push hook failure buried under an
    unrelated cosmetic warning, AND a real executable pre-push hook is
    present (the mechanical N24 probe) → the diagnostic names the hook
    and points at --no-verify, alongside (not instead of) the raw
    stderr. The husky-text stub here is only exercised as the
    supplementary "which hook" naming signal; classification itself
    comes from the stubbed rev-parse --git-path pointing at a real,
    executable hooks/pre-push file."""
    run_dir = _make_run(tmp_path, "feat-h-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-h-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    user_repo = tmp_path / "user-repo"
    hooks_dir = user_repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True)
    hook = hooks_dir / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    git_body = f'''
if [ "$1" = "-C" ] && [ "$3" = "config" ]; then
  exit 1
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "{hooks_dir}"
  exit 0
fi
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  echo "npm warn config production Use --omit=dev instead." >&2
  echo "husky - pre-push script failed (code 254)" >&2
  echo "error: failed to push some refs to origin" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 1, r.stderr
    assert "pre-push" in r.stderr
    assert "--no-verify" in r.stderr
    assert "husky - pre-push script failed (code 254)" in r.stderr


def test_does_not_diagnose_ordinary_push_failure(tmp_path):
    """An ordinary network/auth push failure gets no hook-failure hint."""
    run_dir = _make_run(tmp_path, "feat-n-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-n-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    git_body = '''
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  echo "fatal: Authentication failed for '"'"'https://github.com/o/r.git/'"'"'" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 1, r.stderr
    assert "--no-verify" not in r.stderr
    # Assert the absence of the DIAGNOSTIC, not of the string "pre-push".
    # The push-output label now names the stream it is showing
    # ("plus any pre-push hook stdout"), so a bare substring test reports a
    # hook diagnosis that did not happen — co-occurrence is not connection.
    # Together with the `--no-verify` line above this covers both halves of
    # the hint block, which is what these tests were really asserting.
    assert "This looks like a failing git hook" not in r.stderr


def test_diagnoses_non_branded_hook_failure_via_mechanical_probe(tmp_path):
    """N24: a push failure whose stderr contains NONE of the vendor-specific
    strings the old grep-only detector required ('husky', 'pre-push script
    failed', 'exit code 254') is still classified as a hook failure, because
    classification is now driven by the mechanical probe -- an executable
    hooks/pre-push resolved via core.hooksPath (honoring a non-standard
    location like .husky/_, the real husky v8+ layout) -- not by grepping
    push stderr text. Falsifies the pre-fix grep-only detector: this exact
    stderr does not match 'husky|pre-push script failed|exit code 254'."""
    run_dir = _make_run(tmp_path, "feat-m-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-m-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    user_repo = tmp_path / "user-repo"
    hooks_dir = user_repo / ".husky" / "_"
    hooks_dir.mkdir(parents=True)
    hook = hooks_dir / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "config" ]; then
  echo ".husky/_"
  exit 0
fi
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  echo "> project@1.0.0 preflight" >&2
  echo "> pnpm exec lint-staged" >&2
  echo "eslint found 3 errors" >&2
  echo "error: failed to push some refs to origin" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 1, r.stderr
    assert "pre-push" in r.stderr
    assert "--no-verify" in r.stderr
    # None of the old grep-only detector's vendor strings appear anywhere
    # in the stub's stderr, so a grep-only classifier would have stayed
    # silent here.
    for banned in ("husky", "pre-push script failed", "exit code 254"):
        assert banned not in r.stderr.lower()


def test_unreachable_remote_not_diagnosed_as_hook_failure(tmp_path):
    """N24: git's own fixed 'could not resolve host' failure text, with NO
    pre-push hook configured at all, must not be classified as a hook
    failure -- the mechanical probe correctly reports no executable
    hooks/pre-push, so the auth/network exclusion list never even needs to
    fire here (it's the hook-presence check itself that stays negative)."""
    run_dir = _make_run(tmp_path, "feat-u-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-u-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "config" ]; then
  exit 1
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  exit 0
fi
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  echo "fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 1, r.stderr
    assert "--no-verify" not in r.stderr
    # Assert the absence of the DIAGNOSTIC, not of the string "pre-push".
    # The push-output label now names the stream it is showing
    # ("plus any pre-push hook stdout"), so a bare substring test reports a
    # hook diagnosis that did not happen — co-occurrence is not connection.
    # Together with the `--no-verify` line above this covers both halves of
    # the hint block, which is what these tests were really asserting.
    assert "This looks like a failing git hook" not in r.stderr


def test_records_pushed_at_on_success(tmp_path):
    """Successful push writes pushed_at and clears push_error."""
    run_dir = _make_run(
        tmp_path, "feat-s-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/feat-s-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-05-29T16:00:00+00:00",
            "pr_title": "feat: do thing",
            "pr_body": "## Summary\n\nthis is the body",
        },
        state_json={
            "task": "do thing",
            "started_at": "2026-05-29T15:00:00+00:00",
            "categories": ["feature"],
        },
    )
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is not None
    assert after["repos"]["repo"].get("push_error") is None
    assert after["repos"]["repo"].get("pr_url") is not None
    assert after["repos"]["repo"].get("pr_error") is None


def test_skips_when_run_branch_absent_locally(tmp_path):
    """Defense-in-depth: when run.json names a branch that does NOT
    exist locally (the cleared-but-empty terminal-state case from
    DESIGN §8 — no setup-run.sh ran), host_finalize logs "absent
    locally" and returns 0 without attempting git push.

    Without this guard, the launcher would try to push a non-existent
    branch and fail with `src refspec ... does not match any`. The
    record arrives unchanged (no stripper since 7de505e2); this guard
    is what keeps a branchless run from being pushed."""
    run_dir = _make_run(tmp_path, "noop-run-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/noop-run-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    # git stub: `rev-parse --verify` returns 1 (branch absent); any
    # other invocation passes. This is the shape `git -C <repo>
    # rev-parse --verify refs/heads/<branch>` sees on a local repo
    # that never had the branch checked out.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "absent locally" in r.stderr
    assert "treating as no-op" in r.stderr
    # Sidecar untouched: no push_error, no pushed_at, no pr_*.
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is None
    assert after["repos"]["repo"].get("push_error") is None
    assert after["repos"]["repo"].get("pr_url") is None
    assert after["repos"]["repo"].get("pr_error") is None


def test_pr_failure_is_non_fatal(tmp_path):
    """gh pr create fails → pr_error set, return 0 (push already succeeded)."""
    run_dir = _make_run(
        tmp_path, "feat-p-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/feat-p-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-05-29T16:00:00+00:00",
        },
        state_json={"task": "x", "started_at": "2026-05-29T15:00:00+00:00",
                    "categories": ["feature"], "waves": [[]],
                    # A genuinely finalized run has completed_waves ==
                    # len(waves); required so the completion gate treats
                    # this as complete (not a mid-wave crash).
                    "completed_waves": 1},
    )
    r = _run_host_finalize(tmp_path, run_dir,
                           gh_body='echo "fatal: simulated gh failure" >&2; exit 1')
    # PR failure is non-fatal — push succeeded.
    assert r.returncode == 0, r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is not None
    assert after["repos"]["repo"].get("pr_url") is None
    assert after["repos"]["repo"].get("pr_error") is not None
    assert "simulated gh failure" in after["repos"]["repo"]["pr_error"]


# --- pr_base_branch as the PR base (PR base branch override) --------------

def test_gh_pr_create_uses_pr_base_branch_when_set(tmp_path):
    """run.json carries pr_base_branch → `gh pr create` is invoked with
    `--base <pr_base_branch>`, not `--base <working_branch>`."""
    run_dir = _make_run(tmp_path, "feat-ovr-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-ovr-aaaaaa"}},
        "working_branch": "main",
        "pr_base_branch": "release/1.0",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    gh_log = (tmp_path / "gh.log").read_text()
    assert "--base release/1.0" in gh_log, gh_log
    assert "--base main" not in gh_log, gh_log
    assert "opening PR against release/1.0" in r.stderr


def test_gh_pr_create_falls_back_to_working_branch_when_pr_base_branch_absent(tmp_path):
    """run.json has no pr_base_branch field (older run, pre-override) →
    `gh pr create` falls back to `--base <working_branch>` — no behavior
    change for existing runs."""
    run_dir = _make_run(tmp_path, "feat-old-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-old-aaaaaa"}},
        "working_branch": "main",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    gh_log = (tmp_path / "gh.log").read_text()
    assert "--base main" in gh_log, gh_log
    assert "opening PR against main" in r.stderr


def test_gh_pr_create_falls_back_to_working_branch_when_pr_base_branch_empty(tmp_path):
    """run.json has pr_base_branch set to an empty string (defensive: the
    same treat-as-absent handling as working_branch/branch elsewhere in
    this script) → falls back to working_branch."""
    run_dir = _make_run(tmp_path, "feat-emp-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-emp-aaaaaa"}},
        "working_branch": "main",
        "pr_base_branch": "",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    gh_log = (tmp_path / "gh.log").read_text()
    assert "--base main" in gh_log, gh_log


def test_origin_nonexistence_fallback_applies_to_pr_base_branch(tmp_path):
    """The default-branch fallback (when the resolved base no longer
    exists on origin) still fires, and it operates on the resolved
    pr_base_branch override, not the raw working_branch."""
    run_dir = _make_run(tmp_path, "feat-gone-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-gone-aaaaaa"}},
        "working_branch": "main",
        "pr_base_branch": "release/1.0",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    # git stub: `ls-remote --exit-code --heads origin release/1.0` fails
    # (branch deleted from origin); `remote show origin` reports `main`
    # as the default branch.
    git_body = '''
if [ "$3" = "ls-remote" ]; then
  exit 1
fi
if [ "$3" = "remote" ] && [ "$4" = "show" ]; then
  echo "  HEAD branch: main"
  exit 0
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    assert "base branch release/1.0 no longer exists on origin; falling back to main" in r.stderr
    gh_log = (tmp_path / "gh.log").read_text()
    assert "--base main" in gh_log, gh_log
    assert "opening PR against main" in r.stderr


# --- deploy-ordering note in the LLM-less fallback (DESIGN §5) ------------

def _run_host_finalize_capturing_body(
    tmp_path: Path, run_dir: Path
) -> tuple[subprocess.CompletedProcess, str]:
    """Run host_finalize with a `gh` stub that saves the piped `--body-file -`
    stdin to gh-body.txt, so tests can assert on the composed PR body.

    Returns ``(completed_process, pr_body_text)``.
    """
    _make_stub_bin(tmp_path, "git", "exit 0")
    # gh reads the body from stdin (`--body-file -`); tee it out.
    (tmp_path / "gh").write_text(
        "#!/usr/bin/env bash\n"
        f'cat > "{tmp_path}/gh-body.txt"\n'
        "echo https://github.com/o/r/pull/1\n"
    )
    (tmp_path / "gh").chmod(0o755)
    _make_stub_bin(tmp_path, "sleep", "exit 0")
    user_repo = run_dir.parent.parent.parent
    script = f"set -euo pipefail; . {HOST_FINALIZE_SH}; host_finalize {run_dir}"
    proc = subprocess.run(
        ["bash", "-c", script],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "USER_REPO": str(user_repo),
            "HOME": str(tmp_path),
        },
        capture_output=True, text=True, check=False,
    )
    body_file = tmp_path / "gh-body.txt"
    return proc, (body_file.read_text() if body_file.exists() else "")


def _finalizable_run(tmp_path: Path, run_id: str, extra_state: dict) -> Path:
    """A complete run (passes the completion gate) with NO pr_body in
    run.json, so host_finalize composes the deterministic bash fallback."""
    state = {
        "task": "add storage volumes",
        "started_at": "2026-07-06T15:00:00+00:00",
        "categories": ["feature"],
        "waves": [[]],
        "completed_waves": 1,
    }
    state.update(extra_state)
    return _make_run(
        tmp_path, run_id,
        run_json={
            "repos": {"repo": {"branch": f"leerie/runs/{run_id}"}},
            "working_branch": "main",
            "finished_at": "2026-07-06T16:00:00+00:00",
        },
        state_json=state,
    )


def test_fallback_renders_deploy_note_from_state(tmp_path):
    """external_preconditions in state.json → the LLM-less bash fallback
    body carries the ⚠ Deploy-ordering section, mirroring the Python
    compose_pr_body renderer (DESIGN §5)."""
    run_dir = _finalizable_run(
        tmp_path, "grp-web-aaaaaa",
        extra_state={"external_preconditions": [
            {"tag": "storage-volumes-api",
             "reasons": [{"sid": "feat-001",
                          "reason": "adds /volumes endpoint consumed here"}],
             "originating_subtasks": ["feat-001"]},
        ]},
    )
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert "⚠ Deploy-ordering" in body, body
    assert "storage-volumes-api" in body, body
    assert "adds /volumes endpoint consumed here" in body, body


def test_fallback_deploy_note_joins_multiple_reasons(tmp_path):
    """Multiple reasons for one tag are joined with '; ', matching the
    Python renderer."""
    run_dir = _finalizable_run(
        tmp_path, "grp-multi-aaaa",
        extra_state={"external_preconditions": [
            {"tag": "auth-svc",
             "reasons": [{"sid": "a", "reason": "needs new scope"},
                         {"sid": "b", "reason": "token refresh"}]},
        ]},
    )
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert "- **auth-svc** — needs new scope; token refresh" in body, body


def test_fallback_deploy_note_byte_matches_python_renderer(tmp_path):
    """The bash (jq) deploy-ordering section must be byte-for-byte identical
    to the Python compose_pr_body renderer (DESIGN §5). Guards against
    drift — e.g. a stray trailing newline (jq -r already appends one, so the
    jq expression must NOT add its own `+ "\\n"`)."""
    preconditions = [
        {"tag": "storage-api",
         "reasons": [{"sid": "a", "reason": "adds /volumes"},
                     {"sid": "b", "reason": "token scope"}]},
        {"tag": "bare-one"},
    ]
    run_dir = _finalizable_run(
        tmp_path, "grp-parity-aaa",
        extra_state={"external_preconditions": preconditions},
    )
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr

    # Reproduce the exact Python compose_pr_body deploy-section shape.
    expected = "\n## ⚠ Deploy-ordering\n\n"
    expected += ("One or more cross-repo prerequisites were declared by the "
                 "planner. Merge and deploy the following before merging "
                 "this PR:\n\n")
    for entry in preconditions:
        tag = entry.get("tag") or "(unknown)"
        reason_texts = [r.get("reason", "")
                        for r in (entry.get("reasons") or []) if r.get("reason")]
        if reason_texts:
            expected += f"- **{tag}** — {'; '.join(reason_texts)}\n"
        else:
            expected += f"- **{tag}**\n"

    # The section must appear verbatim in the composed body, and the body
    # must not end with a doubled trailing blank line (the drift we fixed).
    assert expected in body, f"section not byte-identical.\n---got---\n{body!r}\n---want---\n{expected!r}"
    assert not body.endswith("\n\n"), f"doubled trailing newline: {body[-8:]!r}"


def test_fallback_no_deploy_note_when_preconditions_absent(tmp_path):
    """No external_preconditions → no Deploy-ordering section (the common
    single-repo / no-cross-repo case)."""
    run_dir = _finalizable_run(tmp_path, "grp-none-aaaaa", extra_state={})
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert "Deploy-ordering" not in body, body


def test_fallback_no_deploy_note_when_preconditions_empty(tmp_path):
    """An empty external_preconditions list renders no section (guards the
    `select(length > 0)` in the jq expression)."""
    run_dir = _finalizable_run(
        tmp_path, "grp-empty-aaaa",
        extra_state={"external_preconditions": []},
    )
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert "Deploy-ordering" not in body, body


# --- completion gate (DESIGN §6, the PR-#22 fix) --------------------------

def test_gate_blocks_mid_wave_crashed_run(tmp_path):
    """A run with finished_at (die-path discovery stamp) but
    completed_waves < len(waves) is refused: no push, no PR, return 1 with
    an actionable resume hint. This is the single chokepoint that prevents
    the launcher / finalize verb / Fly teardown from pushing a partial
    run branch and opening a premature PR (the PR-#22 incident)."""
    run_dir = _make_run(
        tmp_path, "crash-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/crash-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-05T23:25:46+00:00",
        },
        state_json={"completed_waves": 1, "waves": [[1], [2], [3], [4], [5]]},
    )
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 1, r.stderr
    assert "refusing to finalize" in r.stderr
    assert "1 of 5 waves" in r.stderr
    # No push, no PR, and no pushed_at written.
    assert not (tmp_path / "git.log").exists() or \
        "push" not in (tmp_path / "git.log").read_text()
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is None


def test_gate_allows_fully_integrated_run(tmp_path):
    """completed_waves == len(waves) → the gate lets the run through to
    the normal push path."""
    run_dir = _make_run(
        tmp_path, "done-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/done-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-05T23:25:46+00:00",
        },
        state_json={"task": "x", "started_at": "2026-07-05T21:00:00+00:00",
                    "categories": ["feature"],
                    "completed_waves": 3, "waves": [[1], [2], [3]]},
    )
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    assert "refusing to finalize" not in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is not None


def test_gate_allows_no_work_run(tmp_path):
    """The cleared-but-empty terminal state (no_work_required, waves==[])
    is not blocked. (It normally short-circuits on no_push=true earlier;
    this pins the gate's own no-work exemption directly.)"""
    run_dir = _make_run(
        tmp_path, "nowork-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/nowork-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-05T23:25:46+00:00",
        },
        state_json={"no_work_required": True, "completed_waves": 0, "waves": []},
    )
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    assert "refusing to finalize" not in r.stderr


def test_gate_fails_open_on_an_unreadable_state_json(tmp_path):
    """A state.json that does not parse gives no wave counts: no refusal."""
    run_dir = _make_run(
        tmp_path, "badstate-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/badstate-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-05T23:25:46+00:00",
        },
    )
    (run_dir / "state.json").write_text("{ cut off")
    r = _run_host_finalize(tmp_path, run_dir)
    assert "refusing to finalize" not in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is not None


def test_gate_fails_open_without_state_json(tmp_path):
    """No state.json (state_json=None) → fail-open: the gate does not fire,
    so a legitimately complete run is never blocked over a missing file."""
    run_dir = _make_run(
        tmp_path, "nostate-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/nostate-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-05T23:25:46+00:00",
        },
        # no state_json
    )
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    assert "refusing to finalize" not in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("pushed_at") is not None


# --- empty-run-branch guard (defense-in-depth for the un-integrated-branch
#     class: a died in-container finalize.sh that the resume completion guard
#     mistook for success handed the host push path an empty run branch, which
#     then failed at `gh pr create` with "No commits between …") -------------

def _empty_branch_git_body(ahead_count: str) -> str:
    """git stub: rev-parse --verify succeeds (both branches exist), and
    `rev-list --count <base>..<run>` echoes `ahead_count`. Everything else
    (ls-remote absent origin, push) succeeds so a non-empty branch reaches
    the push path."""
    return f'''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-list" ]; then
  echo "{ahead_count}"; exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  exit 2   # origin absent → treated as behind → push path
fi
exit 0
'''


def test_refuses_empty_run_branch(tmp_path):
    """Run branch exists locally but has ZERO commits beyond working_branch
    (integration never ran). host_finalize must REFUSE to push (return 1),
    record a push_error, and NOT invoke `git push` — converting the
    downstream `gh pr create` "No commits between …" failure into an
    actionable message at the cheapest moment."""
    run_dir = _make_run(
        tmp_path, "empty-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/empty-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-22T15:06:17+00:00",
        },
    )
    r = _run_host_finalize(
        tmp_path, run_dir, git_body=_empty_branch_git_body("0"))
    assert r.returncode == 1, r.stderr
    assert "no commits beyond" in r.stderr
    # No `git push` fired.
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any("push" in line.split() for line in git_log.splitlines())
    assert not push_invoked, git_log
    # A push_error was recorded for the operator.
    after = json.loads((run_dir / "run.json").read_text())
    assert after["repos"]["repo"].get("push_error"), after
    assert "no commits beyond" in after["repos"]["repo"]["push_error"]


def test_non_empty_run_branch_still_pushes(tmp_path):
    """Control: a run branch WITH commits beyond working_branch (rev-list
    count 3) passes the empty-branch guard and reaches the push path. Proves
    the guard does not over-block a legitimate run."""
    run_dir = _make_run(
        tmp_path, "full-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/full-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-22T15:06:17+00:00",
        },
    )
    r = _run_host_finalize(
        tmp_path, run_dir, git_body=_empty_branch_git_body("3"))
    assert r.returncode == 0, r.stderr
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any("push" in line.split() for line in git_log.splitlines())
    assert push_invoked, git_log


def test_empty_branch_guard_skipped_when_base_ref_missing_locally(tmp_path):
    """When the working branch ref is not present locally, the guard is
    SKIPPED (not blocking) — it must never block a push over an
    unresolvable base, mirroring finalize.sh's fail-open posture. Here the
    run-branch `rev-parse --verify` succeeds but the working-branch one
    fails, so the rev-list guard is bypassed and the push path runs."""
    run_dir = _make_run(
        tmp_path, "nobase-run-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/nobase-run-aaaaaa"}},
            "working_branch": "main",
            "finished_at": "2026-07-22T15:06:17+00:00",
        },
    )
    # rev-parse --verify succeeds for the run branch but FAILS for the
    # working branch (only the run-branch ref resolves); rev-list would say
    # 0 if reached, but the guard is gated on the working-branch ref
    # resolving and must not run.
    git_body = '''
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ] && [ "$4" = "--verify" ]; then
  case "$5" in
    *"refs/heads/main") exit 1 ;;      # base ref missing locally
    *) exit 0 ;;                        # run branch resolves
  esac
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-list" ]; then
  echo "0"; exit 0
fi
if [ "$1" = "-C" ] && [ "$3" = "rev-parse" ]; then
  echo "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"; exit 0
fi
if [ "$3" = "ls-remote" ]; then
  exit 2
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body)
    assert r.returncode == 0, r.stderr
    git_log = (tmp_path / "git.log").read_text()
    push_invoked = any("push" in line.split() for line in git_log.splitlines())
    assert push_invoked, git_log


# --- rebase case statement `*` fallback arm (N24: persist the disposition
#     instead of discarding $_rebaser_json) -------------------------------

def test_rebase_fallback_arm_logs_and_persists_disposition(tmp_path):
    """A malformed (non-JSON, rc=0) rebaser payload takes the case
    statement's `*` fallback arm. It must print the truncated raw payload
    and the jq parse exit code to stderr, and persist both — plus a
    rebase_disposition_status marker — onto run.json, rather than
    discarding $_rebaser_json entirely.

    The payload is written to the seam's VERDICT FILE (argv[9]), not stdout:
    stdout belongs to the worker's log stream, and the two sharing a channel is
    exactly what made this arm fire on 9 of 9 real runs. See
    tests/test_host_finalize_rebaser_channel.py.

    Falsify by reverting the log/persist additions in the `*)` arm: the
    stderr assertions and the run.json field assertions below then fail."""
    run_dir = _make_run(
        tmp_path, "rebase-fallback-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/rebase-fallback-aaaaaa"}},
            "working_branch": "main",
            "pr_base_branch": "main",
            "finished_at": "2026-08-07T00:00:00+00:00",
        },
    )
    r = _run_host_finalize(
        tmp_path, run_dir,
        # The verdict file is the seam's LAST argument; a fixed index is not
        # safe, since the stub stands in for `python3` and sees its flags
        # (`-I`) and the seam script ahead of the seam's own argv. The `echo`
        # to stdout is deliberate and load-bearing — it stands in for the
        # worker log stream, and the assertions below prove the log text is
        # NOT what gets persisted.
        python3_body='echo "log noise from the worker"; '
                     'for _out; do :; done; '
                     'printf "not json at all" > "$_out"; exit 0',
        extra_env={
            # host-finalize.sh no longer reads LEERIE_REPO: the orchestrator
            # argument is "$_HOST_FINALIZE_CODE/orchestrator/leerie.py", the
            # tree the file was sourced from, here this checkout. So a stub
            # that miscounts its argv has a live path to the orchestrator
            # source: an earlier revision of the stub below wrote to "${9}",
            # which is that argument rather than the verdict file, and
            # truncated the real orchestrator/leerie.py to 15 bytes. The stub
            # writes only its LAST argument for that reason.
            "LEERIE_REPO": str(tmp_path / "not-a-real-leerie-checkout"),
            "LEERIE_STATE_HOST_DIR": str(tmp_path / "state"),
        },
    )
    assert r.returncode == 0, r.stderr
    assert "rebaser returned no usable status" in r.stderr
    assert "not json at all" in r.stderr
    assert "jq_rc=" in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after.get("rebase_disposition_status") == "unusable"
    assert after.get("rebase_disposition_jq_rc") not in (None, "0")
    assert after.get("rebase_disposition_raw_json") == "not json at all"
    # The persisted payload is the verdict file, never the log stream — the
    # distinction the channel split exists to make.
    assert "log noise from the worker" not in (
        after.get("rebase_disposition_raw_json") or ""
    )
    # The rebase failure is best-effort and must never block finalize.
    assert after["repos"]["repo"].get("pushed_at") is not None


def test_rebase_fallback_arm_persists_null_raw_json_when_payload_empty(tmp_path):
    """A seam-failure shape (rc != 0, empty stdout) also lands in the `*`
    fallback arm. The empty raw payload persists as JSON null (via
    _host_finalize_update_run_json's empty-value-becomes-null convention),
    still distinguishable from "the rebase never ran" (field absent)."""
    run_dir = _make_run(
        tmp_path, "rebase-fallback-empty-aaaaaa",
        run_json={
            "repos": {"repo": {"branch": "leerie/runs/rebase-fallback-empty-aaaaaa"}},
            "working_branch": "main",
            "pr_base_branch": "main",
            "finished_at": "2026-08-07T00:00:00+00:00",
        },
    )
    r = _run_host_finalize(
        tmp_path, run_dir,
        python3_body="exit 1",
        extra_env={
            # host-finalize.sh no longer reads LEERIE_REPO: the orchestrator
            # argument is "$_HOST_FINALIZE_CODE/orchestrator/leerie.py", the
            # tree the file was sourced from, here this checkout. So a stub
            # that miscounts its argv has a live path to the orchestrator
            # source: an earlier revision of the stub below wrote to "${9}",
            # which is that argument rather than the verdict file, and
            # truncated the real orchestrator/leerie.py to 15 bytes. The stub
            # writes only its LAST argument for that reason.
            "LEERIE_REPO": str(tmp_path / "not-a-real-leerie-checkout"),
            "LEERIE_STATE_HOST_DIR": str(tmp_path / "state"),
        },
    )
    assert r.returncode == 0, r.stderr
    assert "rebaser python seam failed" in r.stderr
    assert "rebaser returned no usable status" in r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    assert after.get("rebase_disposition_status") == "unusable"
    assert after.get("rebase_disposition_raw_json") is None


# --- residual-risk note in the LLM-less fallback (DESIGN §9 *Self- --------
# reported risk is routed, not read*; §6 *appended by code on every --------
# composition path*) --------------------------------------------------------

# DESIGN §6 *The PR's end-state section is rendered by code, from typed
# state*: the orchestrator renders it once into run.json's `pr_end_state`,
# and the LLM-less fallback appends that text as-is — the jq re-renderer of
# the retired risk dump is gone, so there is no second renderer to drift.

_END_STATE = ("\n## Unconverged\n\nThis PR is a draft: the run did not "
              "finish its work.\n\n- 1 subtask(s) unconverged: feat-002"
              "\n- **feat-002**: re-drive budget spent")


def _with_end_state(run_dir: Path, text: str) -> None:
    rj = run_dir / "run.json"
    data = json.loads(rj.read_text())
    data["pr_end_state"] = text
    rj.write_text(json.dumps(data))


def test_fallback_appends_the_rendered_end_state(tmp_path):
    run_dir = _finalizable_run(tmp_path, "end-state-aaaa", extra_state={})
    _with_end_state(run_dir, _END_STATE)
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert body.rstrip("\n").endswith(_END_STATE), body
    assert body.count("## Unconverged") == 1, body


def test_fallback_does_not_rerender_state_itself(tmp_path, leerie):
    """A state whose register renders in `_format_pr_end_state_section`
    adds nothing to the fallback body when run.json carries no
    `pr_end_state`: the launcher only appends what the orchestrator
    rendered."""
    state = {"risk_register": {"feat-001": [
        {"kind": "external_contract_assumption",
         "detail": "matches the provider's error-message wording",
         "source": "implementer", "gap": "unverified_external",
         "where_paths": [], "resource": "the provider's sandbox",
         "addressed": False}]},
        "subtask_status": {"feat-001": "complete"}}
    assert leerie._format_pr_end_state_section(state)
    run_dir = _finalizable_run(tmp_path, "end-state-bbbb", extra_state=state)
    proc, body = _run_host_finalize_capturing_body(tmp_path, run_dir)
    assert proc.returncode == 0, proc.stderr
    assert "error-message wording" not in body, body
    assert "Residual risks" not in body, body


def test_fallback_no_end_state_when_absent_or_empty(tmp_path):
    for rid, text in (("end-none-aaaa", None), ("end-empty-aaa", "")):
        run_dir = _finalizable_run(tmp_path / rid, rid, extra_state={})
        if text is not None:
            _with_end_state(run_dir, text)
        proc, body = _run_host_finalize_capturing_body(tmp_path / rid,
                                                       run_dir)
        assert proc.returncode == 0, proc.stderr
        assert body.rstrip().endswith("for full run state."), body


# --- outcome: an unconverged run opens a draft PR (DESIGN §6) --------------

@pytest.mark.parametrize("outcome,draft", [("unconverged", True),
                                           ("done", False), (None, False)])
def test_gh_pr_create_is_draft_only_when_unconverged(tmp_path, outcome,
                                                     draft):
    run_json = {"repos": {"repo": {
                    "branch": "leerie/runs/feat-out-aaaaaa"}},
                "working_branch": "main",
                "finished_at": "2026-05-29T16:00:00+00:00"}
    if outcome is not None:
        run_json["outcome"] = outcome
    run_dir = _make_run(tmp_path, "feat-out-aaaaaa", run_json=run_json)
    r = _run_host_finalize(tmp_path, run_dir)
    assert r.returncode == 0, r.stderr
    gh_log = (tmp_path / "gh.log").read_text()
    assert ("--draft" in gh_log) is draft, gh_log
    assert ("opening draft PR against main" in r.stderr) is draft, r.stderr


# --- review round 31: a hook's and a worker's text reaches the terminal as
# text (DESIGN §6 *No text leerie did not write reaches the operator's
# terminal as a control sequence*) -----------------------------------------

_OSC52 = "\x1b]52;c;cHduZWQ=\x07"


def test_a_failed_pushs_hook_output_reaches_the_terminal_as_text(tmp_path):
    run_dir = _make_run(tmp_path, "feat-esc-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/feat-esc-aaaaaa"}},
        "working_branch": "main",
        "pr_base_branch": "ma‮in",
        "finished_at": "2026-05-29T16:00:00+00:00",
    })
    git_body = '''
if [ "$5" = "push" ] || [ "$3" = "push" ] || [ "$1" = "push" ]; then
  printf 'hook says %s\\n' "$H" >&2
  exit 1
fi
exit 0
'''
    r = _run_host_finalize(tmp_path, run_dir, git_body=git_body,
                           extra_env={"H": _OSC52})
    assert r.returncode == 1, r.stderr
    assert "hook says \\x1b]52;c;" in r.stderr, r.stderr
    assert "PR base branch: ma\\u202ein" in r.stderr, r.stderr
    assert "\x1b" not in r.stderr and "‮" not in r.stderr


def test_an_unusable_rebaser_payload_reaches_the_terminal_as_text(tmp_path):
    run_dir = _make_run(tmp_path, "rebase-esc-aaaaaa", run_json={
        "repos": {"repo": {"branch": "leerie/runs/rebase-esc-aaaaaa"}},
        "working_branch": "main",
        "pr_base_branch": "main",
        "finished_at": "2026-08-07T00:00:00+00:00",
    })
    r = _run_host_finalize(
        tmp_path, run_dir,
        python3_body='for _out; do :; done; '
                     'printf "worker %s" "$H" > "$_out"; exit 0',
        extra_env={"H": _OSC52,
                   "LEERIE_REPO": str(tmp_path / "not-a-real-leerie-checkout"),
                   "LEERIE_STATE_HOST_DIR": str(tmp_path / "state")})
    assert r.returncode == 0, r.stderr
    assert "rebaser raw payload" in r.stderr
    assert "worker \\x1b]52;c;" in r.stderr, r.stderr
    assert "\x1b" not in r.stderr
