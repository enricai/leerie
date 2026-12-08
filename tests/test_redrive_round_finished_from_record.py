"""A delivery re-drive group whose commit is on record is finished on resume,
never redone (#703; DESIGN §6 *A delivery re-drive group whose commit is on
record is finished, never redone*, §13 *A round finished from its record
draws its count again*).

The issue's run recorded nine rounds of one group; seven were rolled back on
resume as "interrupted before it reached a verdict", six after the
implementer had committed and several after every measurement but the last
had passed. Each resume drove a new implementer from the same start.

These drive the real `_run_delivery_redrive` and the real
`_resolve_in_flight_redrive` on a real staging tree (the `World` of
tests/test_delivery_redrive.py): only workers (`claude_p`) and the held-out
evaluation are stubbed, and the process is killed by a real SIGKILL in a
forked child (tests/test_round_charge_refund.py's boundary). Synthetic text.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _falsifier_checked_item
from tests.test_delivery_detection import _claim
from tests.test_met_items_refalsified_after_kept_rounds import (
    EFFORTS, ITEM1, MODELS)
from tests.test_ratchet_watches_probe_made_pass import (
    FIX_ADD_KEEP_MUL, FIX_MUL, PROBE_B, PROBE_B_REL, TRADE, _groups, _replay)
from tests.test_round_charge_pause import _pause_like_main
from tests.test_round_charge_refund import (_delivery, _die, _disk, _forked,
                                            _lines, _reload_world)

FIXED = "export const a = 1; // FIXED\n"


def _head(w) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                          capture_output=True, text=True).stdout.strip()


def _world(leerie, tmp_path, monkeypatch, *, die_at: str = "redrive-r1g0"):
    """A World whose implementer writes the fix (one line per drive in
    `drives.log`), whose shown-set evaluation logs `<label> <rev>` to
    `evals.log`, and whose evaluation at `die_at` kills the process while
    `armed` exists."""
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    drives, evals = tmp_path / "drives.log", tmp_path / "evals.log"
    armed = tmp_path / "armed"
    real_eval = leerie._evaluate_acceptance_sets

    async def eval_logged(st, caps, tree, sets, label, *, rev="HEAD",
                          confirm=True):
        with evals.open("a") as f:
            f.write(f"{label} {rev}\n")
        if label == die_at and armed.exists():
            _die()
        return await real_eval(st, caps, tree, sets, label, rev=rev,
                               confirm=confirm)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", eval_logged)

    def fix(w_):
        with drives.open("a") as f:
            f.write("drive\n")
        w_.write(FIXED)
    return w, fix, drives, evals, armed


def _killed_after_commit(leerie, w, fix, armed, tmp_path
                         ) -> tuple[str, str, dict]:
    """Drive the group until the kill at its first measurement of its
    commit; returns (pre_sha, the drive's commit, the in-flight record the
    kill left), state reloaded."""
    pre = _head(w)
    armed.write_text("1")
    w.edits = [fix]
    assert _forked(w.run) == "killed"
    drive = _head(w)
    assert drive != pre
    left = _disk(w.st)["delivery_redrive"]["in_flight"]
    armed.unlink()
    _reload_world(leerie, w, tmp_path)
    return pre, drive, left


def test_a_group_killed_after_its_commit_is_finished_not_driven_again(
        leerie, tmp_path, monkeypatch):
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    _pre, drive, left = _killed_after_commit(leerie, w, fix, armed,
                                             tmp_path)
    # The load handed the round's count back, as for any open round.
    assert w.st.data["redrive_rounds"] == {"s1": 0}

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive"]           # one implementer, ever
    assert _head(w) == drive                     # its commit ships
    assert "FIXED" in w.a_text("HEAD")
    rec = w.st.data["delivery_redrive"]
    assert "in_flight" not in rec and rec["done"]
    (g,) = [g for r in rec["rounds"] for g in r["groups"]]
    assert g["post_sha"] == drive and not g.get("rolled_back")
    assert g["fixed"] == ["1:src/a.test.ts"]
    # The round drew its count again and its verdict closed it.
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    # The round ceiling reads the same draw (DESIGN §13 *A round handed
    # back spends no budget of any kind*): a group finished from its record
    # was never undone, so it carries no `interrupted` mark and its round
    # counts as spent, as the owner's counter does.
    assert "interrupted" not in g
    assert leerie._redrive_rounds_spent(rec) == 1
    assert not w.st.data.get("round_charges")
    assert not [x for x in w.st.data.get("round_rollbacks") or []
                if x.get("reason") == "interrupted before it reached a verdict"]
    # What the kill left: the drive's commit, on record.
    assert left["verdict"]["drive_sha"] == drive == left["verdict"]["head"]
    w.st.release_lock()


def test_a_measurement_recorded_for_the_commit_is_not_taken_again(
        leerie, tmp_path, monkeypatch):
    """Killed at a step after the shown sets were measured on the commit:
    the resume reads that measurement from the record, and runs only what
    was never recorded."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch,
                                          die_at="never")
    real = leerie._comment_only_verdicts

    async def comments_then_die(*a, **k):
        if armed.exists():
            _die()
        return await real(*a, **k)
    monkeypatch.setattr(leerie, "_comment_only_verdicts", comments_then_die)
    armed.write_text("1")
    w.edits = [fix]
    assert _forked(w.run) == "killed"
    drive = _head(w)
    left = _disk(w.st)["delivery_redrive"]["in_flight"]
    armed.unlink()
    _reload_world(leerie, w, tmp_path)

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive"]
    assert _lines(evals).count(f"redrive-r1g0 {drive}") == 1
    assert _head(w) == drive
    assert w.st.data["delivery_redrive"]["done"]
    # The kill fell after the shown sets' record and before the comments'.
    steps = left["verdict"]["steps"]
    assert f"shown@{drive}" in steps and f"comments@{drive}" not in steps
    w.st.release_lock()


def test_the_first_resolution_finishes_the_group_before_any_judge(
        leerie, tmp_path, monkeypatch):
    """`_run_phases` settles an in-flight group before the prejudge: there it
    is finished, so every phase-5 judge reads its verdict's tree."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    _pre, drive, _left = _killed_after_commit(leerie, w, fix, armed,
                                              tmp_path)

    assert asyncio.run(leerie._resolve_in_flight_redrive(
        w.dir, w.st, w.caps, {"implementer": "sonnet"},
        {"implementer": "low"}, w.staging))

    assert _lines(drives) == ["drive"]
    assert _head(w) == drive
    on_disk = _disk(w.st)
    assert "in_flight" not in on_disk["delivery_redrive"]
    (g,) = [g for r in on_disk["delivery_redrive"]["rounds"]
            for g in r["groups"]]
    assert g["fixed"] == ["1:src/a.test.ts"] and not g.get("rolled_back")
    assert on_disk["redrive_rounds"] == {"s1": 1}
    w.st.release_lock()


def test_commits_past_the_record_are_taken_back_and_the_round_finished(
        leerie, tmp_path, monkeypatch):
    """A step that commits (a follow-up implementer) cut off after its
    commit and before its record: only that step's commit goes."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    _pre, drive, _left = _killed_after_commit(leerie, w, fix, armed,
                                              tmp_path)
    w.write("export const a = 1; // FIXED, half a follow-up\n", "partial")
    partial = _head(w)

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive"]
    assert _head(w) == drive
    assert subprocess.run(["git", "-C", str(w.staging), "merge-base",
                           "--is-ancestor", partial, "HEAD"]).returncode == 1
    w.st.release_lock()


def test_staging_that_does_not_descend_from_the_record_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    pre, drive, _left = _killed_after_commit(leerie, w, fix, armed,
                                             tmp_path)
    subprocess.run(["git", "reset", "-q", "--hard", pre], cwd=w.staging,
                   check=True)
    w.write("export const a = 1; // elsewhere\n", "other")

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive", "drive"]    # nothing matched: redone
    assert any(x.get("reason") == "interrupted before it reached a verdict"
               for x in w.st.data.get("round_rollbacks") or [])
    assert w.st.data["delivery_redrive"]["done"]
    w.st.release_lock()


def test_staging_not_clean_on_the_recorded_commit_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """HEAD on the record but the tree beside it unknown (what an in-process
    settle after a raised verdict step meets, with no resume to reset it):
    the record does not match, so the group is undone, never finished."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    _pre, drive, _left = _killed_after_commit(leerie, w, fix, armed,
                                              tmp_path)
    assert _head(w) == drive
    (w.staging / "src" / "a.ts").write_text("export const a = 2; // stray\n")

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive", "drive"]    # not finished: redone
    assert any(x.get("reason") == "interrupted before it reached a verdict"
               and x.get("post_sha") == drive
               for x in w.st.data.get("round_rollbacks") or [])
    assert (w.staging / "src" / "a.ts").read_text() == FIXED
    assert w.st.data["delivery_redrive"]["done"]
    w.st.release_lock()


def test_a_finish_cut_off_again_is_rolled_back_and_its_count_spent(
        leerie, tmp_path, monkeypatch):
    """A step that kills the process every time is finished once more, then
    the group is rolled back (DESIGN §13: two sessions per count)."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch)
    _pre, drive, _left = _killed_after_commit(leerie, w, fix, armed,
                                              tmp_path)
    armed.write_text("1")
    w.edits = [fix]
    assert _forked(w.run) == "killed"        # the finish dies the same way
    again = _disk(w.st)["delivery_redrive"]["in_flight"]
    armed.unlink()
    _reload_world(leerie, w, tmp_path)

    w.edits = [fix]
    w.run()

    assert _lines(drives) == ["drive", "drive"]
    assert any(x.get("reason") == "interrupted before it reached a verdict"
               and x.get("post_sha") == drive
               for x in w.st.data.get("round_rollbacks") or [])
    # The count was handed back once (the first load); its second cut-off
    # leaves it spent, and the redo draws the next.
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    assert again["verdict"]["finishes"] == 1
    # The group rolled back after its second cut-off keeps its draw spent,
    # and the round ceiling counts it with the redo: two rounds, as the
    # owner's counter reads (DESIGN §13).
    rec = w.st.data["delivery_redrive"]
    g1, g2 = [g for r in rec["rounds"] for g in r["groups"]]
    assert g1["interrupted"] == {"refunded": False}
    assert "interrupted" not in g2
    assert leerie._redrive_rounds_spent(rec) == 2
    w.st.release_lock()


def test_a_finish_cut_off_by_leeries_own_pause_is_finished_again(
        leerie, tmp_path, monkeypatch):
    """A pause is never the round's doing: however many cut the finish off,
    the group is still finished from its record."""
    w, fix, drives, evals, armed = _world(leerie, tmp_path, monkeypatch,
                                          die_at="never")
    pre = _head(w)
    real_eval = leerie._evaluate_acceptance_sets
    pauses = {"left": 3}

    async def pause_at_measure(st, caps, tree, sets, label, *, rev="HEAD",
                               confirm=True):
        if label == "redrive-r1g0" and pauses["left"]:
            pauses["left"] -= 1
            raise leerie.RateLimitedExit(None, "rate limited")
        return await real_eval(st, caps, tree, sets, label, rev=rev,
                               confirm=confirm)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", pause_at_measure)
    w.edits = [fix]
    for _ in range(3):
        with pytest.raises(leerie.RateLimitedExit):
            w.run()
        _pause_like_main(leerie, w, "rate_limit")
        _reload_world(leerie, w, tmp_path)

    w.run()

    assert _lines(drives) == ["drive"]
    assert _head(w) != pre and "FIXED" in w.a_text("HEAD")
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert w.st.data["delivery_redrive"]["done"]
    w.st.release_lock()


# A group finished from its record reads the trades earlier groups recorded
# as they stood when its verdict was written ahead, never the ones its own
# interrupted verdict already saved (DESIGN §6 *A delivery re-drive group
# whose commit is on record is finished, never redone*; #699's own-probe
# trade, #703). The rollback writes its target ahead (`_rewind_ahead`) in a
# save that carries the group's trade pair; a kill before the reset lands
# leaves staging clean on the group's commit, so the resume finishes the
# verdict from its record and meets that pair again.
class _KilledAtReset(BaseException):
    """The process ending between the rollback's write-ahead and its reset."""


def test_a_verdict_finished_from_its_record_reads_the_trades_it_started_from(
        leerie, tmp_path, monkeypatch):
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, TRADE, FIX_ADD_KEEP_MUL])
    r.caps["subtask_redrive_rounds"] = 3
    inner = leerie.claude_p

    async def second_probe(**kw):
        if (kw["schema_key"] == "falsifier"
                and ITEM1 in _falsifier_checked_item(kw["user_prompt"])):
            p = Path(kw["cwd"]) / PROBE_B_REL
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(PROBE_B)
            r.calls.append(kw)
            return _claim(probe_path=PROBE_B_REL,
                          case_name="test_mul_of_zeros",
                          assertion_quote="assert mul(0, 0) == 1",
                          item_span_quote="mul(2, 3) returns 6",
                          entry_point="mul", reason="mul(0, 0) is 0")
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", second_probe)

    real_restore = leerie._restore_tree_error
    killed: list[str] = []

    async def restore(tree, rev, *, where, branch):
        # Round 2's rollback: its target is on disk, its reset never runs.
        if where == "re-drive rollback" and not killed:
            killed.append(rev)
            raise _KilledAtReset()
        return await real_restore(tree, rev, where=where, branch=branch)
    monkeypatch.setattr(leerie, "_restore_tree_error", restore)

    with pytest.raises(_KilledAtReset):
        r.run()
    disk = json.loads((r.st.run_dir / "state.json").read_text())
    left = disk["delivery_redrive"]
    # The kill left the group's own pair saved and the group in flight on
    # its commit: what a resume finds.
    (pair,) = left["trade_pairs"]
    assert left["in_flight"]["round"] == 2
    assert left["in_flight"]["verdict"]["head"] == _git(
        r.staging, "rev-parse", "HEAD")

    monkeypatch.setattr(leerie, "_restore_tree_error", real_restore)
    r.st.data = disk
    assert asyncio.run(leerie._resolve_in_flight_redrive(
        r.st.run_dir, r.st, r.caps, MODELS, EFFORTS, r.staging)) is True

    rec = r.st.data["delivery_redrive"]
    g2 = _groups(r)[1]
    # Finished from its record: rolled back for the trade, the pair recorded
    # once — and, met once, not a contest of item 1's probe.
    assert g2["rolled_back"] is True
    assert g2["own_probe_trade"] == [pair]
    assert rec["trade_pairs"] == [pair]
    assert not [c for c in rec["contested_probes"]
                if c["item_index"] == 1]
    assert "in_flight" not in rec
    assert killed == [g2["pre_sha"]]
