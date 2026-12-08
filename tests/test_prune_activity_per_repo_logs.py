"""`leerie prune` reads a run over several repositories as active by its
per-repository logs too (`_last_activity` in the launcher's prune script:
`logs/` and each `logs.<alias>/`, and their `transcripts/`).

An idle resumable run loses its worktrees (DESIGN §6 *Idle runs' worktrees
are reaped at preflight*); a run whose only recent write is a log or a
transcript under `logs.<alias>/` is not idle, and keeps them."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_unchecked as _git
from tests.test_prune_verb import OLD, _prune, _repo, _run_dir


def _idle_run(root: Path, repo: Path, rid: str, recent: str | None) -> Path:
    """A resumable run of layout 5 with one worktree under
    `worktrees.api/` and `logs.api/transcripts/`, every entry dated 60 days
    back; then `recent` (a path relative to the run dir), if any, dated now."""
    d = _run_dir(root, rid, old=False)
    wt = d / "worktrees.api" / f"{rid}-feat-001"
    wt.parent.mkdir()
    assert _git(repo, "worktree", "add", "-q", "-b",
                f"leerie/subtasks/{rid}/feat-001", str(wt),
                "HEAD").returncode == 0
    (d / "logs.api" / "transcripts").mkdir(parents=True)
    (d / "logs.api" / "feat-001.log").write_text("x\n")
    (d / "logs.api" / "transcripts" / "feat-001.json").write_text("{}\n")
    for dirpath, dirnames, filenames in os.walk(d, topdown=False):
        for n in filenames + dirnames:
            os.utime(os.path.join(dirpath, n), (OLD, OLD),
                     follow_symlinks=False)
    os.utime(d, (OLD, OLD))
    if recent is not None:
        now = time.time()
        os.utime(d / recent, (now, now))
    return d


@pytest.mark.parametrize("recent", [
    "logs.api/feat-001.log",
    "logs.api/transcripts/feat-001.json",
])
def test_recent_per_repository_log_keeps_the_worktrees(tmp_path, recent):
    root = tmp_path / "state"
    repo = _repo(tmp_path)
    d = _idle_run(root, repo, "busy-run", recent)
    r = _prune(root, repo, "--apply")
    assert r.returncode == 0, r.stderr
    assert "removed the worktrees of 0 idle resumable run(s)" in r.stdout, \
        r.stdout
    assert (d / "worktrees.api" / "busy-run-feat-001").is_dir()


def test_without_recent_activity_the_worktrees_go(tmp_path):
    """The control: the same run with nothing recent is idle."""
    root = tmp_path / "state"
    repo = _repo(tmp_path)
    d = _idle_run(root, repo, "idle-run", None)
    r = _prune(root, repo, "--apply")
    assert r.returncode == 0, r.stderr
    assert "removed the worktrees of 1 idle resumable run(s)" in r.stdout
    assert not (d / "worktrees.api").exists()
