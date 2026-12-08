"""A delivery re-drive group leerie's own account pause cut off mid-drive is
continued on resume, never redone (#884; DESIGN §6 *A delivery re-drive
group leerie's own account pause cut off is continued, never redone*).

The issue's run: three of fourteen group verdicts were the same group, cut
off by a rate-limit or login pause after its implementer had committed.
Each resume rolled staging back to the group's start, discarded the commits
and drove a new implementer from the same start.

These drive the real `_run_delivery_redrive` and the real
`_resolve_in_flight_redrive` on a real staging tree (the `World` of
tests/test_delivery_redrive.py): only workers (`claude_p`) and the held-out
evaluation are stubbed. The pause is the real `RateLimitedExit` raised from
inside the worker, the marks are `main()`'s own (`_pause_like_main`), and
the state is read back from disk at the resume. Synthetic text.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_round_charge_pause import _pause_like_main
from tests.test_round_charge_refund import _delivery, _reload_world

LABEL = "delivery-redrive-r1-g0"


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
                     "start": _head(w),
                     "resume_session": kw.get("resume_session")})
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", worker)
    return seen


def _paused_after_commit(leerie, w, tmp_path, reason: str = "rate_limit"
                         ) -> tuple[str, str]:
    """Drive the group until leerie's own pause cuts its implementer off
    after one commit, as `main()` stops the run; reloaded and taken over as
    `_run_phases`' resume does. Returns (pre_sha, the cut-off commit)."""
    pre = _head(w)

    def paused(w_):
        w_.write("export const a = 1; // half done\n", "half")
        raise leerie.RateLimitedExit(None, "rate limited")
    w.edits = [paused]
    with pytest.raises(leerie.RateLimitedExit):
        w.run()
    half = _head(w)
    assert half != pre
    _pause_like_main(leerie, w, reason)
    _reload_world(leerie, w, tmp_path)
    leerie._close_interrupted_rounds(w.st)
    return pre, half


def _ends(w, rid: str = "delivery re-drive r1g0") -> list[dict]:
    path = Path(w.st.run_dir) / "rounds.ndjson"
    return [e for e in (json.loads(ln) for ln in path.read_text()
                        .splitlines())
            if e.get("event") == "end" and e.get("round") == rid]


def _group(w) -> dict:
    (g,) = [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"]]
    return g


def test_a_group_a_pause_cut_off_is_continued_on_its_commits(
        leerie, tmp_path, monkeypatch):
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    seen = _calls(leerie, w, monkeypatch)
    pre, half = _paused_after_commit(leerie, w, tmp_path)
    # The pause left the drive on record, and its round open to continue.
    flight = w.st.data["delivery_redrive"]["in_flight"]
    assert flight["paused"] == "rate_limit"
    assert flight["drive"]["pre_sha"] == pre
    assert flight["drive"]["label"] == LABEL and "verdict" not in flight
    note = flight["drive"]["note"]
    assert note

    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()

    # One continuation, on the group's commit, never on its start; the
    # group's whole prompt and note, then the pause note naming the start.
    assert [c["sid"] for c in seen] == [LABEL, f"{LABEL}-cont1"]
    assert [c["start"] for c in seen] == [pre, half]
    assert seen[1]["resume_session"] is None
    assert seen[1]["prompt"].startswith("Execute subtask `s1`.")
    assert f"NOTE FROM ORCHESTRATOR: {note}" in seen[1]["prompt"]
    assert seen[1]["prompt"].endswith(
        "NOTE FROM ORCHESTRATOR: "
        + leerie._redrive_pause_note("rate_limit", pre))
    assert "own account pause (rate_limit)" in seen[1]["prompt"]
    assert f"git log {pre[:12]}..HEAD" in seen[1]["prompt"]
    # The cut-off commit is kept: the fix stands on it, it on the start.
    assert _head(w, "HEAD~1") == half
    assert _head(w, "HEAD~2") == pre
    assert "FIXED" in w.a_text("HEAD")
    rec = w.st.data["delivery_redrive"]
    assert "in_flight" not in rec and rec["done"]
    g = _group(w)
    assert g["continued_after_pause"] == ["rate_limit"]
    assert g["post_sha"] == _head(w) and not g.get("rolled_back")
    assert g["fixed"] == ["1:src/a.test.ts"]
    assert not [x for x in w.st.data.get("round_rollbacks") or []
                if x.get("reason") == "interrupted before it reached a "
                                      "verdict"]
    # The pause cost no count: the continuation drew the same one again.
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert not w.st.data.get("round_charges")
    # One attempt in the ledger, ending kept — never `interrupted`.
    ends = _ends(w)
    assert [e["outcome"] for e in ends] == ["kept"]
    assert ends[0]["start_sha"] == pre and ends[0]["end_sha"] == _head(w)
    w.st.release_lock()


def test_a_continuation_cut_off_by_another_pause_is_continued_again(
        leerie, tmp_path, monkeypatch):
    """A pause is never the group's doing, however often: each resume
    continues from the commits the last session left (login, then a rate
    limit), and the count is drawn once."""
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    seen = _calls(leerie, w, monkeypatch)
    pre, half = _paused_after_commit(leerie, w, tmp_path, reason="login")

    def paused_again(w_):
        w_.write("export const a = 1; // nearly\n", "nearly")
        raise leerie.RateLimitedExit(None, "rate limited")
    w.edits = [paused_again]
    with pytest.raises(leerie.RateLimitedExit):
        w.run()
    nearly = _head(w)
    _pause_like_main(leerie, w, "rate_limit")
    _reload_world(leerie, w, tmp_path)
    leerie._close_interrupted_rounds(w.st)
    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()

    assert [c["sid"] for c in seen] == [LABEL, f"{LABEL}-cont1",
                                        f"{LABEL}-cont2"]
    assert [c["start"] for c in seen] == [pre, half, nearly]
    assert "own account pause (login)" in seen[1]["prompt"]
    assert "own account pause (rate_limit)" in seen[2]["prompt"]
    assert [_head(w, f"HEAD~{k}") for k in (1, 2, 3)] == [nearly, half, pre]
    assert _group(w)["continued_after_pause"] == ["login", "rate_limit"]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert [e["outcome"] for e in _ends(w)] == ["kept"]
    w.st.release_lock()


def test_a_paused_group_whose_staging_left_its_start_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """Staging that no longer descends from the group's start cannot be
    continued: the group is rolled back as before, and its ledger attempt
    ends `interrupted` on the commit it stopped on — ended by the resolver,
    since the pause marked it continued and the load left it open."""
    w, _log, _k = _delivery(leerie, tmp_path, monkeypatch)
    seen = _calls(leerie, w, monkeypatch)
    pre, _half = _paused_after_commit(leerie, w, tmp_path)
    subprocess.run(["git", "reset", "-q", "--hard", f"{pre}~1"],
                   cwd=w.staging, check=True)
    w.write("export const a = 1; // elsewhere\n", "elsewhere")
    stray = _head(w)

    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()

    # Driven again from the group's start, not continued.
    assert len(seen) == 2 and not seen[1]["sid"].endswith("-cont1")
    assert seen[1]["start"] == pre
    assert "account pause" not in seen[1]["prompt"]
    rb = [x for x in w.st.data.get("round_rollbacks") or []
          if x.get("reason") == "interrupted before it reached a verdict"]
    assert len(rb) == 1 and rb[0]["pre_sha"] == pre
    assert _head(w, "HEAD~1") == pre
    interrupted = [e for e in _ends(w) if e["outcome"] == "interrupted"]
    assert len(interrupted) == 1
    assert interrupted[0]["reason"] == "paused: rate_limit"
    assert interrupted[0]["end_sha"] == stray
    w.st.release_lock()
