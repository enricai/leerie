"""A reset of the run branch that does not land is pending, never an outcome
(DESIGN §6 *A reset that does not land is pending*; #825).

A delivery re-drive group that broke a case an existing test pins was to be
rolled back; the reset did not land, its write-ahead was dropped, git's
reason was discarded, and the run went on — and shipped — with the commits
leerie itself had judged harmful. The rule: git's own error is recorded, the
`rewind` entry stays (so the bring-back holds the commits back), the run
stops there, and the resume takes the same reset again before anything reads
staging. The same holds for a subtask's branch, whose commits integration
merges into the run branch (#860): its target is written ahead in
`pending_subtask_resets`, a reset that does not land stops the run, and the
resume takes it again before any wave.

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
from tests.conftest import worker_exit


def _disk(st) -> dict:
    return json.loads(Path(st.path).read_text())


def _lock(staging: Path) -> Path:
    lock = Path(_git(staging, "rev-parse", "--absolute-git-dir")) / "index.lock"
    lock.write_text("")
    return lock


def _head(staging: Path) -> str:
    return _git(staging, "rev-parse", "HEAD")


def _gap(st) -> str:
    """The rollback's `Not verified by this run` entry, as saved."""
    (entry,) = [e for e in _disk(st).get("needs_human_verification") or []
                if e.get("source") == leerie.ROLLBACK_GAP_SOURCE]
    return entry["detail"]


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
    assert "STILL ON THE BRANCH" in _gap(st)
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
    # The PR no longer says the commits are on the branch.
    assert "STILL ON THE BRANCH" not in _gap(st)
    assert "commits are not in the PR" in _gap(st)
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


def test_a_subtask_take_back_that_does_not_land_stops_with_gits_error(
        tmp_path, monkeypatch, capsys):
    """The take-back of an interrupted subtask re-drive round that does not
    land records git's own error and stops the run, its marker kept for the
    resume to take it back again; it never re-runs the attempt on top of
    the commits it decided to take away (#860)."""
    from tests.test_settled_head_integration import _branch_tip, _world
    repo, st, staging, wt = _world(leerie, tmp_path, monkeypatch)
    pre = _git(wt, "rev-parse", "HEAD")
    (wt / "g.txt").write_text("half\n")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", "half-done round")
    worker_exit(wt)
    half = _git(wt, "rev-parse", "HEAD")
    marker = {"kind": "coverage", "pre_sha": pre, "round": 1,
              "status": "complete"}
    st.data["redrive_in_flight"] = {"t1": dict(marker)}
    st.save()
    lock = _lock(wt)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._undo_interrupted_redrives(st, st.run_dir,
                                                      ["t1"]))
    err = capsys.readouterr().err
    assert "re-drive rollback" in err and "t1" in err
    assert "index.lock" in err and "leerie resume" in err
    disk = _disk(st)
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False and "index.lock" in row["error"]
    assert row["pre_sha"] == pre
    # Nothing judged it finished or re-ran it: status and marker unchanged.
    assert disk["subtask_status"]["t1"] == "complete"
    assert disk["redrive_in_flight"]["t1"]["pre_sha"] == pre
    assert _branch_tip(repo) == half
    # The resume takes it back again once the cause is gone.
    lock.unlink()
    asyncio.run(leerie._undo_interrupted_redrives(st, st.run_dir, ["t1"]))
    assert _branch_tip(repo) == pre
    assert "redrive_in_flight" not in st.data or \
        "t1" not in st.data["redrive_in_flight"]
    assert st.data["round_rollbacks"][-1]["rolled_back"] is True


# --- a subtask branch (#860) -------------------------------------------------


def _subtask_world(tmp_path, monkeypatch):
    """A subtask tree with a conformer round's commit on top of `pre`."""
    from tests.test_settled_head_integration import _world
    repo, st, staging, wt = _world(leerie, tmp_path, monkeypatch)
    pre = _git(wt, "rev-parse", "HEAD")
    (wt / "g.txt").write_text("conformer\n")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", "conformer: round 1")
    worker_exit(wt)
    return repo, st, wt, pre, _git(wt, "rev-parse", "HEAD")


def _roll_back_subtask(st, wt, rev):
    return asyncio.run(leerie._roll_back_round(
        st, wt, rev, worker="conformer", label="t1 round 1",
        reason="protected-path violation (.leerie/x)",
        causes=("protected_path",), where="t1 conformer rollback",
        branch=leerie._compute_subtask_branch(st.run_id, "t1")))


def test_a_subtask_rollback_that_does_not_land_stops_with_gits_error(
        tmp_path, monkeypatch, capsys):
    """The conformer's and coverage re-drive's rollbacks of a subtask
    branch: one that does not land stops the run with git's error and keeps
    its target written ahead, so integration never merges the round's
    commits (#860)."""
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad = _subtask_world(tmp_path, monkeypatch)
    _lock(wt)
    with pytest.raises(SystemExit) as e:
        _roll_back_subtask(st, wt, pre)
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "t1 conformer rollback" in err and "subtask t1" in err
    assert "Unable to create" in err and "index.lock" in err
    assert "leerie resume" in err
    disk = _disk(st)
    assert disk["pending_subtask_resets"] == {
        "t1": {"rev": pre, "where": "t1 conformer rollback"}}
    # Not an `unsettled` entry: that registry pins the run branch's tip.
    assert "unsettled" not in disk
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False and "index.lock" in row["error"]
    assert row["pre_sha"] == pre and row["post_sha"] == bad
    assert "STILL ON THE BRANCH" in _gap(st)
    # The branch integration merges still holds the commits: the stop is
    # what keeps them out.
    assert _branch_tip(repo) == bad


def test_a_landed_subtask_rollback_leaves_nothing_pending(tmp_path,
                                                          monkeypatch):
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad = _subtask_world(tmp_path, monkeypatch)
    assert _roll_back_subtask(st, wt, pre) is True
    assert "pending_subtask_resets" not in _disk(st)
    assert _branch_tip(repo) == pre
    assert _disk(st)["round_rollbacks"][-1]["rolled_back"] is True


def _subtask_stopped(tmp_path, monkeypatch):
    repo, st, wt, pre, bad = _subtask_world(tmp_path, monkeypatch)
    lock = _lock(wt)
    with pytest.raises(SystemExit):
        _roll_back_subtask(st, wt, pre)
    st.release_lock()
    st2 = leerie.State(Path(st.run_dir).parent.parent, st.run_id)
    assert st2.load()
    st2.repo_root = st.repo_root
    return repo, st2, wt, pre, bad, lock


def test_the_resume_takes_the_subtask_reset_again(tmp_path, monkeypatch):
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad, lock = _subtask_stopped(tmp_path, monkeypatch)
    lock.unlink()
    asyncio.run(leerie._retake_pending_subtask_resets(st, st.run_dir))
    assert _branch_tip(repo) == pre
    assert _git(wt, "rev-parse", "HEAD") == pre
    disk = _disk(st)
    assert "pending_subtask_resets" not in disk
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is True and row["retaken"] is True
    assert "STILL ON THE BRANCH" not in _gap(st)
    assert "commits are not in the PR" in _gap(st)
    st.release_lock()


def test_a_resume_whose_subtask_reset_still_does_not_land_stops_again(
        tmp_path, monkeypatch, capsys):
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad, lock = _subtask_stopped(tmp_path, monkeypatch)
    capsys.readouterr()
    with pytest.raises(SystemExit):
        asyncio.run(leerie._retake_pending_subtask_resets(st, st.run_dir))
    err = capsys.readouterr().err
    assert "resume of a reset that did not land" in err
    assert "index.lock" in err
    disk = _disk(st)
    assert disk["pending_subtask_resets"]["t1"]["rev"] == pre
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False and "retaken" not in row
    assert "STILL ON THE BRANCH" in _gap(st)
    assert _branch_tip(repo) == bad
    st.release_lock()


def test_a_subtask_reset_with_no_tree_moves_the_ref(tmp_path, monkeypatch):
    """A tree gone by the resume: the ref in the run repository is put back."""
    import shutil
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad, lock = _subtask_stopped(tmp_path, monkeypatch)
    tree_repo = leerie._run_tree_repos(Path(st.run_dir)) / wt.name
    assert (tree_repo / "HEAD").is_file()
    shutil.rmtree(wt)
    asyncio.run(leerie._retake_pending_subtask_resets(st, st.run_dir))
    assert _branch_tip(repo) == pre
    # The tree repository the tree outlived goes untaken: it would hand the
    # round's commits back at the next take.
    assert not tree_repo.exists()
    assert "pending_subtask_resets" not in _disk(st)
    st.release_lock()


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


def test_phase_execute_takes_a_pending_subtask_reset_before_any_wave(
        tmp_path, monkeypatch):
    """Wiring: on the resume, before the baselines and the first wave (a
    subtask stopped inside its settle may already read `complete`), the
    pending subtask reset lands."""
    from tests.test_settled_head_integration import _branch_tip
    repo, st, wt, pre, bad, lock = _subtask_stopped(tmp_path, monkeypatch)
    lock.unlink()
    st.repo_set("base_sha", pre)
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
        seen.append(_branch_tip(repo))
        raise _Stop()
    monkeypatch.setattr(leerie, "_ensure_run_repo_or_die", nothing)
    monkeypatch.setattr(leerie, "_refresh_run_repo_base_or_die", nothing)
    monkeypatch.setattr(leerie, "_run_script", setup_run)
    # The first step after the take, ahead of every repository's baselines.
    monkeypatch.setattr(leerie, "_warn_scoped_degraded_once",
                        stop_at_next_step)
    with pytest.raises(_Stop):
        asyncio.run(leerie.phase_execute(st.run_dir, st, {}, {}, {}))
    assert seen == [pre]
    assert "pending_subtask_resets" not in _disk(st)
    st.release_lock()
