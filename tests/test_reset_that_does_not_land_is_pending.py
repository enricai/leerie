"""A reset of the run branch that does not land is pending, never an outcome
(DESIGN §6 *A reset that does not land is pending*; #825).

A delivery re-drive group that broke a case an existing test pins was to be
rolled back; the reset did not land, its write-ahead was dropped, git's
reason was discarded, and the run went on — and shipped — with the commits
leerie itself had judged harmful. The rule: git's own error is recorded, the
`rewind` entry stays (so the bring-back holds the commits back), the run
stops there, and the resume takes the same reset again before anything reads
staging.

Real git, the real `_roll_back_round` / `_rewind_run_branch` /
`_retake_pending_rewind` / `phase_execute` wiring; the reset is made to fail
the way it does in the field, with a stale `index.lock`. Synthetic text.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import json
from pathlib import Path

import pytest

from tests import test_integration_repair_loop as loop
from tests.conftest import run_git_out as _git


def _disk(st) -> dict:
    return json.loads(Path(st.path).read_text())


def _lock(staging: Path) -> Path:
    lock = Path(_git(staging, "rev-parse", "--absolute-git-dir")) / "index.lock"
    lock.write_text("")
    return lock


def _head(staging: Path) -> str:
    return _git(staging, "rev-parse", "HEAD")


def _roll_back(st, staging, rev):
    return asyncio.run(leerie._roll_back_round(
        st, staging, rev, worker="delivery re-drive", label="r6g0",
        reason="making the probe pass broke a case an existing test pins",
        causes=["broke_existing_test"], where="re-drive rollback",
        branch=leerie._compute_run_branch(st.run_id)))


def _ledger(st) -> list[dict]:
    p = st.run_dir / leerie.ROUNDS_STREAM
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln]


def test_a_rollback_that_does_not_land_stops_with_gits_error(tmp_path,
                                                              capsys):
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    _lock(staging)
    with pytest.raises(SystemExit) as e:
        _roll_back(st, staging, p1)
    assert e.value.code == 1
    err = capsys.readouterr().err
    # git's own words, with the step and the operator's way out.
    assert "re-drive rollback" in err
    assert "Unable to create" in err and "index.lock" in err
    assert "leerie resume" in err
    disk = _disk(st)
    # The write-ahead stays: the bring-back publishes at most p1.
    assert disk["unsettled"] == {"rewind": p1}
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False
    assert "index.lock" in row["error"] and row["pre_sha"] == p1
    ev = [x for x in _ledger(st) if x["event"] == "rollback"][-1]
    assert ev["landed"] is False and "index.lock" in ev["error"]
    # Nothing moved: the commits are still there, and nothing went on to
    # judge them.
    assert _head(staging) == merge
    st.release_lock()


def _stopped(tmp_path):
    """A run that stopped on a reset that did not land, read back by a new
    process with the lock still in place."""
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    lock = _lock(staging)
    with pytest.raises(SystemExit):
        _roll_back(st, staging, p1)
    st.release_lock()
    st2 = leerie.State(Path(st.run_dir).parent.parent, st.run_id)
    assert st2.load()
    return st2, staging, p1, merge, lock


def test_the_resume_takes_the_reset_again(tmp_path):
    st, staging, p1, merge, lock = _stopped(tmp_path)
    lock.unlink()
    asyncio.run(leerie._retake_pending_rewind(st))
    assert _head(staging) == p1
    assert _git(staging, "symbolic-ref", "HEAD") == \
        f"refs/heads/{leerie._compute_run_branch(st.run_id)}"
    disk = _disk(st)
    assert "unsettled" not in disk
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is True and row["retaken"] is True
    st.release_lock()


def test_a_resume_whose_reset_still_does_not_land_stops_again(tmp_path,
                                                              capsys):
    st, staging, p1, merge, lock = _stopped(tmp_path)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        asyncio.run(leerie._retake_pending_rewind(st))
    err = capsys.readouterr().err
    assert "resume of a reset that did not land" in err
    assert "index.lock" in err
    disk = _disk(st)
    assert disk["unsettled"] == {"rewind": p1}
    # Its row still says it did not land: only a landed retake rewrites it.
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False and "retaken" not in row
    assert _head(staging) == merge
    st.release_lock()


def test_nothing_pending_is_nothing_retaken(tmp_path):
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    asyncio.run(leerie._retake_pending_rewind(st))
    assert _head(staging) == merge
    st.release_lock()


def test_a_step_rewind_that_does_not_land_stops_with_gits_error(tmp_path,
                                                                capsys):
    """The rewinds that are no worker's round (a back-out, a restart) obey
    the same rule (`_rewind_run_branch`)."""
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    _lock(staging)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._rewind_run_branch(
            st, staging, p1, where="back-out of feat-002"))
    err = capsys.readouterr().err
    assert "back-out of feat-002" in err and "index.lock" in err
    assert _disk(st)["unsettled"] == {"rewind": p1}
    assert _head(staging) == merge
    st.release_lock()


def test_a_forward_move_that_does_not_land_is_the_steps_own_failure(
        tmp_path):
    """A move onto a commit the step made on top of the tree's takes nothing
    away: one that does not land returns git's error to the step (the
    comment restore is then unmade) and pins nothing."""
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    _git(staging, "commit", "-q", "--allow-empty", "-m", "comments back")
    ahead = _head(staging)
    _git(staging, "reset", "-q", "--hard", merge)
    _lock(staging)
    error = asyncio.run(leerie._rewind_run_branch(
        st, staging, ahead, where="re-drive comment restore", forward=True))
    assert error is not None and "index.lock" in error
    assert "unsettled" not in _disk(st)
    assert _head(staging) == merge
    st.release_lock()


def test_a_subtask_take_back_that_does_not_land_records_gits_error(
        tmp_path, monkeypatch, capsys):
    """The take-back of an interrupted subtask re-drive round records git's
    own error with the row that says it did not land."""
    from tests.test_settled_head_integration import _world
    repo, st, staging, wt = _world(leerie, tmp_path, monkeypatch)
    pre = _git(wt, "rev-parse", "HEAD")
    (wt / "g.txt").write_text("half\n")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", "half-done round")
    st.data["redrive_in_flight"] = {"t1": {
        "kind": "coverage", "pre_sha": pre, "round": 1,
        "status": "complete"}}
    st.save()
    _lock(wt)
    asyncio.run(leerie._undo_interrupted_redrives(st, st.run_dir, ["t1"]))
    row = st.data["round_rollbacks"][-1]
    assert row["rolled_back"] is False
    assert "index.lock" in row["error"]
    assert "git: None" not in capsys.readouterr().out
    assert st.data["subtask_status"]["t1"] == "in_progress"


class _Stop(BaseException):
    pass


def test_phase_execute_takes_the_pending_reset_before_any_wave(
        tmp_path, monkeypatch):
    """Wiring: on the resume, right after setup-run.sh has made staging and
    before anything else reads it, the pending reset lands."""
    st, staging, p1, merge, lock = _stopped(tmp_path)
    lock.unlink()
    st.repo_set("base_sha", p1)
    st.save()

    async def nothing(*a, **k):
        return None

    class _Proc:
        returncode = 0
        stdout = stderr = ""

    async def setup_run(*a, **k):
        return _Proc()
    seen: list[str] = []

    def stop_at_next_step(*a, **k):
        seen.append(_head(staging))
        raise _Stop()
    monkeypatch.setattr(leerie, "_ensure_run_repo_or_die", nothing)
    monkeypatch.setattr(leerie, "_refresh_run_repo_base_or_die", nothing)
    monkeypatch.setattr(leerie, "_run_script", setup_run)
    monkeypatch.setattr(leerie, "_prune_leerie_worktrees", stop_at_next_step)
    with pytest.raises(_Stop):
        asyncio.run(leerie.phase_execute(st.run_dir, st, {}, {}, {}))
    assert seen == [p1]
    assert "unsettled" not in _disk(st)
    st.release_lock()
