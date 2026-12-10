"""The PR body leerie sends always fits the forge, and nothing is lost to the
fit (DESIGN §6 *The PR body always fits the forge, and nothing is lost to the
fit*; *Only a failure that waiting can change is retried*).

enricai/leerie#796: a long unconverged run pushed its branch and ended with no
PR — GitHub refused the composed body (`Body is too long (maximum is 65536
characters)`), and the host retried that deterministic rejection four times
before giving up. These drive the real `host_finalize` (stub `gh`/`git`) and
the real `phase_finalize`, and assert the values sent and recorded.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, init_git_repo, run_git_repo_first
from tests.test_host_finalize_sh import (
    HOST_FINALIZE_SH,
    _make_run,
    _make_stub_bin,
)

LIMIT = 65536
RUN = "fits-forge-001"
CLOSING = "## Issues this PR fixes\n\nFixes #796\nFixes o/r#12"

host_only = pytest.mark.skipif(
    not HAS_JQ, reason="host-only script: needs real `jq`")


def _long_end_state(n: int = 2000) -> str:
    # Two-byte characters: the limit is in codepoints, not bytes.
    return "## Still failing when the run ended\n\n" + "\n".join(
        f"- item {i}: " + "é" * 40 for i in range(n))


def _run(tmp_path: Path, run_dir: Path, gh_body: str
         ) -> subprocess.CompletedProcess:
    _make_stub_bin(tmp_path, "git", "exit 0")
    _make_stub_bin(tmp_path, "gh", gh_body)
    _make_stub_bin(tmp_path, "sleep", "exit 0")
    return subprocess.run(
        ["bash", "-c",
         f"set -euo pipefail; . {HOST_FINALIZE_SH}; host_finalize {run_dir}"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin",
             "USER_REPO": str(run_dir.parent.parent.parent),
             "HOME": str(tmp_path)},
        capture_output=True, text=True, check=False)


_GH_SAVES_BODY = ('[ "$1 $2" = "pr create" ] && cat > "{d}/gh-body.txt"\n'
                  "echo https://github.com/o/r/pull/1")


def _writer_run(tmp_path: Path, body: str, closing: str = CLOSING) -> Path:
    return _make_run(tmp_path, RUN, run_json={
        "repos": {"app": {"branch": f"leerie/runs/{RUN}"}},
        "working_branch": "main",
        "finished_at": "2026-12-07T10:00:00Z",
        "pr_title": "fix the thing", "pr_body": body,
        "pr_closing": closing})


@host_only
def test_a_body_past_the_limit_is_cut_kept_whole_and_still_closes(tmp_path):
    head = "## Summary\n\nFixed the timeout.\n"
    composed = head + "\n" + _long_end_state() + "\n\n" + CLOSING
    assert len(composed) > LIMIT
    run_dir = _writer_run(tmp_path, composed)
    r = _run(tmp_path, run_dir, _GH_SAVES_BODY.format(d=tmp_path))
    assert r.returncode == 0, r.stderr
    sent = (tmp_path / "gh-body.txt").read_text()
    assert len(sent) <= LIMIT
    # The whole text is kept in the run's own record, exactly as it was to
    # be sent: the composed body and the create's final newline.
    whole = composed + "\n"
    assert (run_dir / "pr-body.md").read_text() == whole
    # The closing lines are whole and last, so merging still closes both.
    assert sent.endswith("\n\n" + CLOSING)
    assert sent.count("Fixes #796") == 1
    kept, _, rest = sent.partition("\n\n---\n\n")
    # The kept part is the composed text's leading whole lines, and as many
    # as fit: one more line would not.
    assert composed.startswith(kept + "\n")
    assert kept.startswith(head)
    note = rest[:-len("\n\n" + CLOSING)]
    assert note == (
        f"**This description was cut at {len(kept)} of {len(whole)} "
        f"characters**: GitHub accepts at most {LIMIT}. The whole text is "
        f"`pr-body.md` in run `{RUN}`'s directory (`leerie list` on the "
        "host that ran it finds it).")
    next_line = composed[len(kept) + 1:].split("\n", 1)[0]
    assert len(sent) + len(next_line) + 1 > LIMIT
    assert json.loads((run_dir / "run.json").read_text())[
        "repos"]["app"]["pr_url"] == \
        "https://github.com/o/r/pull/1"


@host_only
def test_a_body_that_fits_is_sent_as_it_is(tmp_path):
    composed = "## Summary\n\nok\n\n" + _long_end_state(10) + "\n\n" + CLOSING
    run_dir = _writer_run(tmp_path, composed)
    # A whole text kept for an earlier, longer body is stale now.
    (run_dir / "pr-body.md").write_text("stale")
    r = _run(tmp_path, run_dir, _GH_SAVES_BODY.format(d=tmp_path))
    assert r.returncode == 0, r.stderr
    # As composed, with the final newline the create has always sent.
    assert (tmp_path / "gh-body.txt").read_text() == composed + "\n"
    assert not (run_dir / "pr-body.md").exists()


@host_only
def test_a_body_with_no_closing_is_cut_with_nothing_after_the_note(tmp_path):
    composed = "## Summary\n\nok\n\n" + _long_end_state()
    run_dir = _writer_run(tmp_path, composed, closing="")
    r = _run(tmp_path, run_dir, _GH_SAVES_BODY.format(d=tmp_path))
    assert r.returncode == 0, r.stderr
    sent = (tmp_path / "gh-body.txt").read_text()
    assert len(sent) <= LIMIT
    assert sent.endswith("finds it).")
    assert (run_dir / "pr-body.md").read_text() == composed + "\n"


@host_only
@pytest.mark.parametrize("err,attempts", [
    # A rejection of the request itself: the same answer every time.
    ("pull request create failed: GraphQL: Body is too long (maximum is "
     "65536 characters) (createPullRequest)", 1),
    # The indexing race the retries are for.
    ("pull request create failed: GraphQL: Head sha can't be blank, Base "
     "sha can't be blank, No commits between main and leerie/runs/x "
     "(createPullRequest)", 5),
    # Not a GraphQL rejection (network): retried as before.
    ("error connecting to api.github.com\ncheck your internet connection", 5),
])
def test_only_a_failure_waiting_can_change_is_retried(tmp_path, err,
                                                      attempts):
    run_dir = _writer_run(tmp_path, "## Summary\n\nok")
    (tmp_path / "err.txt").write_text(err)
    r = _run(tmp_path, run_dir, f'cat >/dev/null\ncat "{tmp_path}/err.txt"\n'
                                "exit 1")
    assert r.returncode == 0, r.stderr
    log = (tmp_path / "gh.log").read_text().splitlines()
    assert sum(ln.startswith("pr create") for ln in log) == attempts
    assert r.stderr.count("retrying in") == attempts - 1
    rj = json.loads((run_dir / "run.json").read_text())
    assert rj["repos"]["app"]["pr_url"] is None
    assert rj["repos"]["app"]["pr_error"] == err


# --- the refresh of a PR whose body was cut ---------------------------------

_GH_EDIT = r"""#!/bin/bash
printf '%s\n' "$*" >> "$GH_LOG"
case "$1 $2" in
  "pr view") cat "$GH_VIEW_FILE" ;;
  "pr edit") [ ! -e "$GH_EDIT_FAILS" ] || exit 1; cat > "$GH_BODY" ;;
esac
"""


def _cut_pr(tmp_path: Path, new_is_long: bool) -> tuple[Path, str, dict]:
    """A pushed run whose open PR was opened with a cut body (its whole text
    in pr-body.md), asked to refresh its end state. Returns the run dir, the
    whole text with the end state swapped, and the env for host_finalize."""
    user = init_git_repo(tmp_path / "user")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    run_git_repo_first(user, "remote", "add", "origin", str(origin))
    run_git_repo_first(user, "branch", f"leerie/runs/{RUN}")
    run_git_repo_first(user, "push", "-q", "origin", f"leerie/runs/{RUN}")
    run_dir = tmp_path / "state" / "runs" / RUN
    run_dir.mkdir(parents=True)
    old = "\n" + _long_end_state() + "\n\n" + CLOSING
    new = ("\n" + _long_end_state(2500) if new_is_long
           else "\n## Held-out cases accepted by the operator\n\n- set 1"
           ) + "\n\n" + CLOSING
    (run_dir / "pr-body.md").write_text("## Summary\n\nok\n" + old)
    (run_dir / "run.json").write_text(json.dumps({
        "working_branch": "main",
        "finished_at": "2026-12-07T10:00:00Z",
        "repos": {"app": {
            "branch": f"leerie/runs/{RUN}",
            "pushed_at": "2026-12-07T10:01:00Z",
            "pr_url": "https://github.com/o/r/pull/7",
            "pr_refresh": {"end_state_was": old, "outcome": "unconverged"}}},
        "outcome": "unconverged",
        "pr_end_state": new, "pr_closing": CLOSING}))
    # The PR as it was opened: cut, so it does not hold `old` whole.
    view = tmp_path / "view.json"
    view.write_text(json.dumps({"body": "## Summary\n\nok\n\n## Still "
                                        "failing\n\n---\n\ncut\n\n" + CLOSING,
                                "isDraft": True}))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text(_GH_EDIT)
    (bindir / "gh").chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "USER_REPO": str(user),
           "HOME": str(tmp_path), "GH_LOG": str(tmp_path / "gh.log"),
           "GH_BODY": str(tmp_path / "body.md"),
           "GH_VIEW_FILE": str(view),
           "GH_EDIT_FAILS": str(tmp_path / "edit-fails")}
    return run_dir, "## Summary\n\nok\n" + new, env


def _finalize(run_dir: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; . {HOST_FINALIZE_SH}; "
                       f"host_finalize {run_dir}"],
        env=env, capture_output=True, text=True, check=False)


@host_only
@pytest.mark.parametrize("new_is_long", [False, True])
def test_refresh_of_a_cut_body_swaps_in_the_whole_text(tmp_path, new_is_long):
    run_dir, swapped, env = _cut_pr(tmp_path, new_is_long)
    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    sent = (tmp_path / "body.md").read_text()
    assert len(sent) <= LIMIT
    if new_is_long:
        assert (run_dir / "pr-body.md").read_text() == swapped
        assert sent.startswith("## Summary\n\nok\n\n## Still failing")
        assert sent.endswith("\n\n" + CLOSING)
        assert "cut at" in sent
    else:
        assert sent == swapped
        assert not (run_dir / "pr-body.md").exists()
    assert not (run_dir / "pr-body.md.next").exists()
    assert json.loads((run_dir / "run.json").read_text())["repos"]["app"]["pr_refresh"] \
        is None


@host_only
@pytest.mark.parametrize("new_is_long", [False, True])
def test_a_failed_edit_leaves_the_record_as_the_pr_holds_it(tmp_path,
                                                            new_is_long):
    run_dir, swapped, env = _cut_pr(tmp_path, new_is_long)
    was = (run_dir / "pr-body.md").read_text()
    (tmp_path / "edit-fails").write_text("")
    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    assert "could not update the end state" in r.stderr
    # The PR still holds what it was opened with, and so does the record.
    assert (run_dir / "pr-body.md").read_text() == was
    assert not (run_dir / "pr-body.md.next").exists()
    assert json.loads((run_dir / "run.json").read_text())["repos"]["app"]["pr_refresh"] \
        is not None
    # The next finalize swaps the end state once, in the text the PR holds.
    (tmp_path / "edit-fails").unlink()
    r = _finalize(run_dir, env)
    assert r.returncode == 0, r.stderr
    sent = (tmp_path / "body.md").read_text()
    if new_is_long:
        assert (run_dir / "pr-body.md").read_text() == swapped
    else:
        assert sent == swapped
        assert not (run_dir / "pr-body.md").exists()


# --- the closing text the host keeps comes from typed state -----------------

def test_the_closing_section_is_the_end_state_s_own_last_section(leerie):
    state = {"fixes_issues": [{"reference": "#796", "number": 796,
                               "repository": None},
                              {"reference": "o/r#12", "number": 12,
                               "repository": "o/r"}],
             "subtask_status": {"feat-001": "unconverged"}}
    closing = leerie._format_pr_closing_section(state)
    assert closing == CLOSING
    assert leerie._format_pr_end_state_section(state).endswith("\n\n" + closing)
    assert leerie._format_pr_closing_section({}) == ""


def test_phase_finalize_records_the_closing_in_run_json(leerie, monkeypatch,
                                                        tmp_path):
    async def _fake_run_script(name, *args, **_kw):
        return subprocess.CompletedProcess(["bash", name, *args], 0, "", "")

    async def _fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "3\n", "")

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    monkeypatch.setattr(leerie, "_run_proc", _fake_run_proc)
    monkeypatch.setattr(leerie, "capture_repo_deps", _noop)
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    s = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    s.data.update({"waves": [["feat-001"]], "completed_waves": 1,
                   "subtask_status": {"feat-001": "complete"},
                   "fixes_issues": [{"reference": "#796", "number": 796,
                                     "repository": None}],
                   "working_branch": "main"})
    try:
        asyncio.run(leerie.phase_finalize(
            s.leerie_root, s, no_push=True, no_verify=False,
            caps=dict(leerie.DEFAULT_CAPS), models={}, efforts={}))
    finally:
        s.release_lock()
    rj = json.loads((s.run_dir / "run.json").read_text())
    assert rj["pr_closing"] == "## Issues this PR fixes\n\nFixes #796"
    assert rj["pr_end_state"] == "\n" + rj["pr_closing"]


def test_a_redecided_run_records_the_closing_too(leerie, monkeypatch,
                                                  tmp_path):
    """A run finalized before `pr_closing` existed gets it when its outcome
    is decided again, so its closing lines survive a cut too."""
    monkeypatch.setattr(leerie, "_decide_outcome",
                        lambda st, any_commits: "done")
    monkeypatch.setattr(leerie, "_record_unmet_evidence", lambda st: None)
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    s = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    s.data.update({"fixes_issues": [{"reference": "o/r#12", "number": 12,
                                     "repository": "o/r"}]})
    (s.run_dir / "run.json").write_text(json.dumps({"pr_end_state": ""}))
    try:
        leerie._redecide_finished_run(s, "test")
    finally:
        s.release_lock()
    rj = json.loads((s.run_dir / "run.json").read_text())
    assert rj["pr_closing"] == "## Issues this PR fixes\n\nFixes o/r#12"
