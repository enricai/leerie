"""An own defect first reported by the judgment after the hand-back, on
lines the round's drive wrote, is given back — never a conflict no worker
saw (DESIGN §8 *A defect the group's own lines introduce is judged, and
given back, in the round*: *Written anew means written by the repair*;
#1534) — and written is judged on the repair's net change, so a repair
that reformats a file and puts it back wrote none of its other lines
(rule 1 *A commit range wrote what its net change wrote*; #1565).

Measured (a target repository, TypeScript, leerie 0.113.463): a round's
first commit wrote lines the first in-round judgment missed; that judgment
handed back a different defect; the second judgment reported the earlier
lines for the first time, though the re-ask's one commit never touched
them. The settle took "no hand-back named it" for "the repair wrote it":
a conflict for a person, a defect no worker was ever shown, never handed
again, and the run ended unconverged on exactly that defect.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` with the real re-decision, verdict,
hand-back, continuation and resume inside it, then the finalize tail and
`_decide_outcome`. Real git, State and run repository; only `claude_p` is
stubbed (`tests/test_redrive_own_defect_in_round.py`'s harness), with one
more scripted defect, SLIP, on a line of its own. Synthetic text.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_defect_standing_from_shipped_tree import _finalize_tail, _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)
from tests.test_redrive_verdict_hands_back import _resume
from tests.test_round_worker_fixes_its_merge_checks import _resumable

# A second slip on b.ts's second line, the line FILLER holds when fixed.
SLIP = {"item_id": None, "kind": "bug", "path": "src/b.ts", "line_start": 2,
        "line_end": 2, "quote": "export const e = 1; // SECOND_SLIP",
        "item_span_quote": None, "explanation": "an empty list is counted"}


def _with_slip(leerie, monkeypatch, fixes: dict) -> None:
    """The scripted workers, plus SLIP: the conformer reports it when shown
    it and the checkout holds its code; a re-drive worker whose prompt
    names it runs `fixes["slip"]` (when given) and answers it by key."""
    inner = leerie.claude_p

    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        prompt = kw.get("user_prompt", "")
        named = SLIP["explanation"] in prompt
        if sid.startswith("delivery-redrive") and named and "slip" in fixes:
            fixes["slip"]()
        out = await inner(**kw)
        if sk == "conformer" and named and SLIP["quote"] in (
                Path(kw["cwd"]) / "src/b.ts").read_text():
            out["solution_defects"] = [*out["solution_defects"],
                                       _reported(SLIP)]
        if sid.startswith("delivery-redrive") and named:
            out["defect_answers"] = [*(out.get("defect_answers") or []), {
                "defect_key": leerie._solution_defect_key(_reported(SLIP)),
                "answer": "fixed" if "slip" in fixes else "not_attempted"}]
        return out
    monkeypatch.setattr(leerie, "claude_p", fake)


def _put(w, n: int, text: str, msg: str) -> None:
    lines = (w.staging / "src/b.ts").read_text().splitlines()
    lines[n] = text
    _commit(w, "src/b.ts", "\n".join(lines) + "\n", msg)


def _run(leerie, tmp_path, monkeypatch, *, repair_writes_slip: bool,
         cut_second_judgment: bool = False, repair_churns: bool = False):
    """s2 owns b.ts with ONE re-drive round. The round is handed LATE.

    Without `repair_writes_slip` (#1534's shape): LATE's fix — the round's
    one drive commit — writes NEW (line 3) and SLIP (line 2). The first
    in-round judgment reports NEW only (it misses SLIP); NEW is handed back
    and the repair fixes line 3 alone. The second judgment reports SLIP for
    the first time. When handed SLIP, the worker fixes it.

    With it: LATE's fix writes NEW only; the repair of NEW writes SLIP — a
    defect the repair's own commit wrote anew.

    With `repair_churns` (#1565's shape): the repair is two commits, the
    first reformatting every line of b.ts (a trailing blank each) along
    with its fix, the second restoring the format — a formatter's churn.
    Each commit of the pair wrote every line; on net the repair wrote only
    its fix (and SLIP, with `repair_writes_slip`)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.st.data["redrive_rounds"] = {"s2": 0}
    w.st.save()
    second = FILLER if repair_writes_slip else SLIP["quote"]

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts", "\n".join([GOOD_B, second, NEW["quote"]])
                    + "\n", "s2: late fixed")

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        if repair_writes_slip:
            lines[1] = SLIP["quote"]
        if repair_churns:
            _commit(w, "src/b.ts", "\n".join(f"{x}  " for x in lines)
                    + "\n", "s2: n, reformatted")
        _commit(w, "src/b.ts", "\n".join(lines) + "\n",
                "s2: format restored" if repair_churns else "s2: n")
    wk.fixes[LATE["explanation"]] = late_fix
    wk.fixes[NEW["explanation"]] = new_fix
    fixes = ({} if repair_writes_slip
             else {"slip": lambda: _put(w, 1, FILLER, "s2: slip")})
    _with_slip(leerie, monkeypatch, fixes)
    wk.reviews += [[dict(NEW)], [dict(SLIP)]] + [[] for _ in range(8)]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    if cut_second_judgment:
        real, n = leerie._redecide_every_repository, {"n": 0}

        async def cut(*a, **kw):
            got = await real(*a, **kw)
            if (w.st.data["delivery_redrive"] or {}).get("in_flight"):
                n["n"] += 1
                if n["n"] == 2:
                    raise leerie.RateLimitedExit(None, "rate limited")
            return got
        monkeypatch.setattr(leerie, "_redecide_every_repository", cut)
        with pytest.raises(leerie.RateLimitedExit):
            _pass_and_redrive(leerie, w, m, e)
        _resume(leerie, w, m, e, tmp_path)
    else:
        _pass_and_redrive(leerie, w, m, e)
    return w, wk, m, e, seen


def _group(w) -> dict:
    [g] = [g for r in w.st.data["delivery_redrive"]["rounds"]
           for g in r["groups"]]
    return g


def _keys(leerie) -> tuple[str, str, str]:
    return tuple(leerie._solution_defect_key(_reported(f))
                 for f in (LATE, NEW, SLIP))


def test_a_defect_the_drive_wrote_found_after_the_hand_back_is_handed_back(
        leerie, tmp_path, monkeypatch):
    """#1534: SLIP, on a line the round's drive commit wrote, is missed by
    the first judgment and reported by the second. Its worker was never
    shown it and the repair never touched its line: it is handed back — a
    second own-defect hand-back, to the same session — never a conflict;
    the worker fixes it, the round is kept on that commit, and the run ends
    `done` with nothing standing."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch,
                             repair_writes_slip=False)
    rec = w.st.data["delivery_redrive"]
    late_key, new_key, slip_key = _keys(leerie)
    g = _group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert not rec.get("conflicts"), rec.get("conflicts")
    assert slip_key not in leerie._redrive_conflicted(rec)
    first, second = g["own_defect_reasks"]
    assert first["defects"] == [new_key]
    assert first["answers"] == {new_key: {"answer": "fixed"}}
    assert second["defects"] == [slip_key]
    assert second["answers"] == {slip_key: {"answer": "fixed"}}
    # Judged on the repair's commit, where SLIP's line is still the drive's.
    assert second["post_sha"] == _git(
        w.staging, "rev-list", "--reverse",
        f"{first['post_sha']}..HEAD").split()[0]
    assert [o["keys"] for o in g["own_defects"]] == [[new_key], [slip_key]]
    assert slip_key in rec["defects_handed"]
    # The same worker, its latest session resumed each time, with SLIP
    # typed in the second hand-back only.
    backs = [c for c in seen
             if c["sid"].startswith("delivery-redrive-r1-g0-defect")]
    assert [c["resume"] for c in backs] == [
        "S-delivery-redrive-r1-g0", f"S-{backs[0]['sid']}"]
    assert SLIP["explanation"] in backs[1]["prompt"]
    assert slip_key in backs[1]["prompt"]
    assert SLIP["explanation"] not in backs[0]["prompt"]
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"
    assert g["post_sha"] == _git(w.staging, "rev-parse", "HEAD")
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_defect_the_repair_itself_wrote_is_still_a_conflict(
        leerie, tmp_path, monkeypatch):
    """The other side of the rule: the repair of NEW writes SLIP on a line
    the drive left clean. That is a defect the repair's own commit wrote
    anew, after its hand-back: a conflict with what the round fixed, for a
    person, never handed — the round's one own-defect hand-back stays
    one."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch,
                             repair_writes_slip=True)
    rec = w.st.data["delivery_redrive"]
    late_key, new_key, slip_key = _keys(leerie)
    g = _group(w)
    [reask] = g["own_defect_reasks"]
    assert reask["defects"] == [new_key]
    [c] = rec["conflicts"]
    assert c["own_defect"] is True
    assert c["pairs"] == [[slip_key, late_key]]
    assert slip_key in leerie._redrive_conflicted(rec)
    assert slip_key not in rec["defects_handed"]
    assert not any(SLIP["explanation"] in x["prompt"] for x in seen
                   if x["sid"].startswith("delivery-redrive"))
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    assert c["reason"] in reasons


def test_a_resume_after_the_second_judgment_hands_it_back_once(
        leerie, tmp_path, monkeypatch):
    """Stopped right after the judgment that first reports SLIP: the
    resumed verdict decides from git and the recorded hand-back alone, so
    SLIP is handed back once — to a fresh session, the old one gone with
    its process — never a conflict, and the run ends `done`."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch,
                             repair_writes_slip=False,
                             cut_second_judgment=True)
    rec = w.st.data["delivery_redrive"]
    _late, new_key, slip_key = _keys(leerie)
    g = _group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert not rec.get("conflicts"), rec.get("conflicts")
    assert [r["defects"] for r in g["own_defect_reasks"]] == [
        [new_key], [slip_key]]
    assert g["own_defect_reasks"][1]["answers"] == {
        slip_key: {"answer": "fixed"}}
    slips = [c for c in seen if c["sid"].startswith("delivery-redrive")
             and SLIP["explanation"] in c["prompt"]]
    assert len(slips) == 1 and slips[0]["resume"] is None
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"
    # The judgment of the commit the round is kept on reports nothing: the
    # handed-back SLIP was fixed there. (The outcome after a resume is not
    # read here: this harness's resume re-runs no final detection, so
    # `_finalize_tail` reads a stale delivery verdict on main alike.)
    shipped = w.st.data["conformance"]["_shipped"]
    assert shipped["sha"] == g["post_sha"]
    assert shipped["residual_defects"] == []


def _handed_back_after_churn(leerie, w, g, rec) -> None:
    """SLIP, the drive's line the reformatting repair put back, was handed
    back — the round's second own-defect hand-back — and fixed: no
    conflict, and the repair's pair of commits sits between the two
    hand-backs' judged commits."""
    _late, new_key, slip_key = _keys(leerie)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert not rec.get("conflicts"), rec.get("conflicts")
    assert slip_key not in leerie._redrive_conflicted(rec)
    first, second = g["own_defect_reasks"]
    assert first["defects"] == [new_key]
    assert second["defects"] == [slip_key]
    assert second["answers"] == {slip_key: {"answer": "fixed"}}
    assert _git(w.staging, "log", "--format=%s",
                f"{first['post_sha']}..{second['post_sha']}").split("\n") == [
        "s2: format restored", "s2: n, reformatted"]
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"


def test_a_repair_that_reformats_and_restores_leaves_the_drives_defect_owed(
        leerie, tmp_path, monkeypatch):
    """#1565: the repair of NEW reformats every line of b.ts and then puts
    the format back. SLIP's line — the drive's, missed by the first
    judgment — is on net untouched by the repair, though each of its two
    commits rewrote it. Written anew is judged on the repair's net change:
    SLIP was shown to no worker and written by no repair, so it is handed
    back, never a conflict, and the run ends `done`. Per-commit blame named
    the restoring commit and declared it the repair's own conflict."""
    w, wk, m, e, _seen = _run(leerie, tmp_path, monkeypatch,
                              repair_writes_slip=False, repair_churns=True)
    rec = w.st.data["delivery_redrive"]
    g = _group(w)
    _handed_back_after_churn(leerie, w, g, rec)
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_reformatting_repair_that_really_writes_the_defect_is_a_conflict(
        leerie, tmp_path, monkeypatch):
    """The other side with the same churn: the repair's net change writes
    SLIP on a line the drive left clean. It is the repair's own, written
    anew: a conflict with what the round fixed, never handed."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch,
                             repair_writes_slip=True, repair_churns=True)
    rec = w.st.data["delivery_redrive"]
    late_key, new_key, slip_key = _keys(leerie)
    g = _group(w)
    [reask] = g["own_defect_reasks"]
    assert reask["defects"] == [new_key]
    [c] = rec["conflicts"]
    assert c["own_defect"] is True
    assert c["pairs"] == [[slip_key, late_key]]
    assert slip_key not in rec["defects_handed"]
    assert not any(SLIP["explanation"] in x["prompt"] for x in seen
                   if x["sid"].startswith("delivery-redrive"))
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    assert c["reason"] in reasons


def test_a_resume_after_a_reformatting_repair_hands_it_back_once(
        leerie, tmp_path, monkeypatch):
    """Stopped right after the judgment that first reports SLIP, with the
    reformat-and-restore pair between the hand-back and it: the resumed
    verdict reads the same net change from git (its synthetic commits are
    the same commits), so SLIP is handed back once, to a fresh session."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch,
                             repair_writes_slip=False, repair_churns=True,
                             cut_second_judgment=True)
    rec = w.st.data["delivery_redrive"]
    g = _group(w)
    _handed_back_after_churn(leerie, w, g, rec)
    slips = [c for c in seen if c["sid"].startswith("delivery-redrive")
             and SLIP["explanation"] in c["prompt"]]
    assert len(slips) == 1 and slips[0]["resume"] is None
    shipped = w.st.data["conformance"]["_shipped"]
    assert shipped["sha"] == g["post_sha"]
    assert shipped["residual_defects"] == []


# The same slip, worded afresh by each judgment that reports it: one
# defect, one line, a new key each time (DESIGN §8 *Already handed back is a
# location, not a wording*; #1534's review).
REWORDED = [dict(SLIP, explanation=f"an empty list is counted (wording {i})")
            for i in range(6)]


def _run_reworded(leerie, tmp_path, monkeypatch, *, cap: int):
    """#1534's shape, with every judgment that reports SLIP wording it
    afresh. LATE's fix — the round's drive — writes NEW (line 3) and SLIP
    (line 2); the first in-round judgment reports NEW only, and NEW is
    handed back and fixed. Each later judgment reports SLIP in its next
    wording. A worker handed SLIP answers it `not_attempted` and commits on
    line 1 only, so SLIP's line stays the drive's. `cap` is
    `caps["own_defect_reasks"]`."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.caps["own_defect_reasks"] = cap
    w.st.data["redrive_rounds"] = {"s2": 0}
    w.st.save()

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts", "\n".join(
                [GOOD_B, SLIP["quote"], NEW["quote"]]) + "\n", "s2: late")

    wk.fixes[LATE["explanation"]] = late_fix
    wk.fixes[NEW["explanation"]] = lambda: _put(w, 2, GOOD_N, "s2: n")
    inner, seen = leerie.claude_p, {"judged": 0, "shown": []}

    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        prompt = kw.get("user_prompt", "")
        named = [v for v in REWORDED if v["explanation"] in prompt]
        if sid.startswith("delivery-redrive") and named:
            seen["shown"].append(sid)
            _put(w, 0, f"{GOOD_B} // pass {len(seen['shown'])}",
                 "s2: another line")
        out = await inner(**kw)
        if (sk == "conformer" and named
                and SLIP["quote"] in (Path(kw["cwd"]) / "src/b.ts")
                .read_text()):
            word = REWORDED[min(seen["judged"], len(REWORDED) - 1)]
            seen["judged"] += 1
            out["solution_defects"] = [*out["solution_defects"],
                                       _reported(word)]
        if sid.startswith("delivery-redrive") and named:
            out["defect_answers"] = [
                *(out.get("defect_answers") or []),
                *({"defect_key": leerie._solution_defect_key(_reported(v)),
                   "answer": "not_attempted"} for v in named)]
        return out
    monkeypatch.setattr(leerie, "claude_p", fake)
    wk.reviews += [[dict(NEW)], [dict(REWORDED[0])]] + [[] for _ in range(12)]
    _resumable(leerie, monkeypatch, w.st.run_dir)
    _pass_and_redrive(leerie, w, m, e)
    return w, wk, m, e, seen


def _round_one(w) -> dict:
    """The group of round 1, the round handed LATE (a later round may drive
    what it left open)."""
    [g] = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    return g


def _reworded_keys(leerie) -> list[str]:
    return [leerie._solution_defect_key(_reported(v)) for v in REWORDED]


def test_a_defect_re_worded_by_each_judgment_goes_back_once(
        leerie, tmp_path, monkeypatch):
    """#1534's review: by key alone, SLIP in new words after each hand-back
    was never "named", so it was owed again every pass — six hand-backs in
    one group, stopping only when the wordings ran out. Its lines are the
    handed SLIP's on the commit that hand-back was judged on, so it is that
    defect: handed back once, then open (answered `not_attempted`), never a
    conflict and never handed again, however many hand-backs the cap would
    still allow."""
    w, wk, m, e, seen = _run_reworded(leerie, tmp_path, monkeypatch, cap=99)
    rec = w.st.data["delivery_redrive"]
    _late, new_key, _slip = _keys(leerie)
    words = _reworded_keys(leerie)
    g = _round_one(w)
    assert [r["defects"] for r in g["own_defect_reasks"]] == [
        [new_key], [words[0]]]
    assert g["own_defect_reasks"][1]["rows"][0]["line"] == 2
    # The worker was shown SLIP once; the judgment after it reworded SLIP
    # (a new key, same line) and nothing went back.
    assert len(seen["shown"]) == 1
    assert seen["judged"] >= 2
    assert not rec.get("conflicts"), rec.get("conflicts")
    assert "own_defects_unhanded" not in g
    assert not g.get("rolled_back"), g.get("rollback_reason")
    # Open, never dropped: the commit the round is kept on still reports it.
    shipped = w.st.data["conformance"]["_shipped"]
    assert shipped["sha"] == g["post_sha"]
    assert [(d["file"], d["line"]) for d in shipped["residual_defects"]
            ] == [("src/b.ts", 2)]


@pytest.mark.covers("cap:own_defect_reasks")
def test_the_own_defect_hand_backs_are_counted(leerie, tmp_path,
                                               monkeypatch):
    """The hand-backs are a counter (`DEFAULT_CAPS["own_defect_reasks"]`,
    2). Spent after the first (`cap=1`), SLIP — owed, its lines the
    drive's, its worker never shown it — is handed to no one: it stays
    open, recorded as not handed, never a conflict and never dropped."""
    assert leerie.DEFAULT_CAPS["own_defect_reasks"] == 2
    w, wk, m, e, seen = _run_reworded(leerie, tmp_path, monkeypatch, cap=1)
    rec = w.st.data["delivery_redrive"]
    _late, new_key, _slip = _keys(leerie)
    words = _reworded_keys(leerie)
    g = _round_one(w)
    assert [r["defects"] for r in g["own_defect_reasks"]] == [[new_key]]
    assert g["own_defects_unhanded"] == [words[0]]
    assert seen["shown"] == []
    assert not rec.get("conflicts"), rec.get("conflicts")
    assert words[0] not in rec.get("defects_handed", [])
    assert not g.get("rolled_back"), g.get("rollback_reason")
    shipped = w.st.data["conformance"]["_shipped"]
    assert shipped["sha"] == g["post_sha"]
    assert [leerie._solution_defect_key(d)
            for d in shipped["residual_defects"]] == [words[0]]
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged" and reasons, (out, reasons)
