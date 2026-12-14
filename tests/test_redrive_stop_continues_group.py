"""A delivery re-drive group whose drive is on record is continued on
resume whatever stopped the run, never redone (#1174; DESIGN §6 *A delivery
re-drive group whose drive is on record is continued, never redone*).

The issue's runs: an operator stopped them for a host reboot while a group's
implementer had committed (in one, four commits across thirty files, after
the merge checks held). Its drive was on record and its commits descended
from its start, but only leerie's own account pause continued a group:
every other stop rolled it back to its start and drove it again.

These drive the real `_run_delivery_redrive` and the real
`_resolve_in_flight_redrive` on a real staging tree (the `World` of
tests/test_delivery_redrive.py): only workers (`claude_p`) and the held-out
evaluation are stubbed. The stops are the real `InterruptedBySignal` a
SIGTERM raises (an operator's `systemctl stop`), and a real SIGKILL of a
forked child (a host that goes down). The state is read back from disk at
the resume, which takes over as `_run_phases`' does. Synthetic text.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.test_round_charge_refund import (_delivery, _die, _disk, _forked,
                                            _reload_world)

LABEL = "delivery-redrive-r1-g0"
INTERRUPTED = "interrupted before it reached a verdict"


def _head(w, rev: str = "HEAD") -> str:
    return subprocess.run(["git", "rev-parse", rev], cwd=w.staging,
                          capture_output=True, text=True).stdout.strip()


def _calls(leerie, w, monkeypatch) -> list[dict]:
    """Wrap the World's worker to record each call's `{sid, prompt, start}`
    (`start`: staging's HEAD when the worker began)."""
    seen: list[dict] = []
    inner = leerie.claude_p

    async def worker(**kw):
        seen.append({"sid": kw["sid"], "prompt": kw["user_prompt"],
                     "start": _head(w)})
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", worker)
    return seen


def _stopped_after_commit(leerie, w, tmp_path, how: str,
                          text: str = "half done") -> str:
    """Drive the group until a stop that is not leerie's own pause cuts its
    implementer off after one commit; reloaded and taken over as
    `_run_phases`' resume does. Returns the cut-off commit."""
    def committed_then_stopped(w_):
        w_.write(f"export const a = 1; // {text}\n", text)
        if how == "signal":
            raise leerie.InterruptedBySignal("SIGTERM")
        _die()
    w.edits = [committed_then_stopped]
    if how == "signal":
        with pytest.raises(leerie.InterruptedBySignal):
            w.run()
    else:
        assert _forked(w.run) == "killed"
    _reload_world(leerie, w, tmp_path)
    leerie._close_interrupted_rounds(w.st)
    return _head(w)


def _ends(w, rid: str = "delivery re-drive r1g0") -> list[dict]:
    path = Path(w.st.run_dir) / "rounds.ndjson"
    return [e for e in (json.loads(ln) for ln in path.read_text()
                        .splitlines())
            if e.get("event") == "end" and e.get("round") == rid]


def _groups(w) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"]]


def _interrupted_rollbacks(w) -> list[dict]:
    return [x for x in w.st.data.get("round_rollbacks") or []
            if x.get("reason") == INTERRUPTED]


@pytest.mark.parametrize("how", ["signal", "kill"])
def test_a_group_a_stop_cut_off_is_continued_on_its_commits(
        leerie, tmp_path, monkeypatch, how):
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    seen = _calls(leerie, w, monkeypatch)
    pre = _head(w)
    half = _stopped_after_commit(leerie, w, tmp_path, how)
    assert half != pre
    # The stop left the drive on record, no pause mark, and the group's
    # ledger round open: the resume's sweep did not end it.
    flight = w.st.data["delivery_redrive"]["in_flight"]
    assert flight["drive"]["pre_sha"] == pre and "verdict" not in flight
    assert "paused" not in flight
    assert _ends(w) == []
    note = flight["drive"]["note"]

    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()

    sids = [c["sid"] for c in seen]
    assert sids[-1] == f"{LABEL}-cont1"
    assert seen[-1]["start"] == half
    assert seen[-1]["prompt"].startswith("Execute subtask `s1`.")
    assert f"NOTE FROM ORCHESTRATOR: {note}" in seen[-1]["prompt"]
    assert seen[-1]["prompt"].endswith(
        "NOTE FROM ORCHESTRATOR: " + leerie._redrive_continue_note(pre))
    assert f"git log {pre[:12]}..HEAD" in seen[-1]["prompt"]
    # The cut-off commit is kept: the fix stands on it, it on the start.
    assert [_head(w, "HEAD~1"), _head(w, "HEAD~2")] == [half, pre]
    assert "FIXED" in w.a_text("HEAD")
    rec = w.st.data["delivery_redrive"]
    assert "in_flight" not in rec and rec["done"]
    (g,) = _groups(w)
    assert g["continued"] == ["process_ended"]
    assert g["post_sha"] == _head(w) and not g.get("rolled_back")
    assert g["fixed"] == ["1:src/a.test.ts"]
    assert _interrupted_rollbacks(w) == []
    # One count, drawn again by the continuation and closed by its verdict.
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert not w.st.data.get("round_charges")
    # One attempt in the ledger, ending kept — never `interrupted`.
    ends = _ends(w)
    assert [e["outcome"] for e in ends] == ["kept"]
    assert ends[0]["start_sha"] == pre and ends[0]["end_sha"] == _head(w)
    w.st.release_lock()


def test_a_continuation_cut_off_again_is_rolled_back_and_its_count_spent(
        leerie, tmp_path, monkeypatch):
    """A stop the group may cause every time is bounded as §13 bounds any
    round: the continuation is the count's second session, standing in for
    the redo; cut off again, the group is rolled back to its start and its
    count stays spent — the next round draws the next count."""
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    seen = _calls(leerie, w, monkeypatch)
    pre = _head(w)
    half = _stopped_after_commit(leerie, w, tmp_path, "signal")
    nearly = _stopped_after_commit(leerie, w, tmp_path, "signal", "nearly")
    assert _head(w, "HEAD~1") == half
    left = _disk(w.st)["delivery_redrive"]["in_flight"]
    assert left["resumes"] == 1
    assert w.st.data["redrive_rounds"] == {"s1": 1}   # its once is used

    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()

    assert [c["sid"] for c in seen] == [LABEL, f"{LABEL}-cont1",
                                        "delivery-redrive-r2-g0"]
    assert [c["start"] for c in seen] == [pre, half, pre]
    (rb,) = _interrupted_rollbacks(w)
    assert rb["pre_sha"] == pre and rb["post_sha"] == nearly
    assert _head(w, "HEAD~1") == pre and "FIXED" in w.a_text("HEAD")
    # The count it spent stays spent; the redo drew the next one.
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    g1, g2 = _groups(w)
    assert g1["continued"] == ["process_ended"]
    assert g1["interrupted"] == {"refunded": False}
    assert "continued" not in g2 and not g2.get("rolled_back")
    w.st.release_lock()


def test_a_group_whose_tree_is_not_clean_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """The record matches only a clean tree: what stands beside the commits
    (a settle in the same process after a step raised, which no resume
    reset) is unknown, so the group is undone, not continued."""
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    pre = _head(w)
    half = _stopped_after_commit(leerie, w, tmp_path, "signal")
    (w.staging / "src" / "a.ts").write_text("export const a = 1; // stray\n")

    assert asyncio.run(leerie._resolve_in_flight_redrive(
        w.dir, w.st, w.caps, {}, {}, w.staging))

    assert _head(w) == pre
    (rb,) = _interrupted_rollbacks(w)
    assert rb["pre_sha"] == pre and rb["post_sha"] == half
    assert "continued" not in _groups(w)[0]
    assert [e["outcome"] for e in _ends(w)] == ["interrupted"]
    w.st.release_lock()
