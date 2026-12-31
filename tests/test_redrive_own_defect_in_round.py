"""A solution defect a re-drive round's own lines introduce is judged, and
given back to that round's worker, in the round (DESIGN §8 *A defect the
group's own lines introduce is judged, and given back, in the round*; #1121).

Two runs on target repositories ended `unconverged` on one defect each whose
lines the owners' LAST kept round had written: the commit was judged only
after the round was kept and its draw stood, so the defect was a continuation
(#1033) with no round left to drive it, and shipped with most of the re-drive
budget unspent.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` with the real re-decision inside it,
then the finalize tail and `_decide_outcome`. Real git, State and run
repository; only `claude_p` is stubbed (the harness of
`tests/test_redecided_defects_are_redriven.py`), wrapped so every worker
leaves a session a re-ask can resume.
"""
from __future__ import annotations

import subprocess

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_defect_standing_from_shipped_tree import _finalize_tail, _reported
from tests.test_final_defects_of_the_shipping_tree import (
    _commit as _commit_env, _final_pass, _outcome, _redecide, _stub)
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)
from tests.test_round_worker_fixes_its_merge_checks import _resumable
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401


def _run(leerie, tmp_path, monkeypatch, *, repairs: bool,
         answer: str | None = None):
    """s2 owns b.ts with a cap of ONE re-drive round (its last). Round 1 is
    handed LATE; its fix writes NEW in the same commit, which the review of
    that commit finds. With `repairs`, the worker fixes NEW when it is given
    it back; without, it leaves it, answering NEW `answer` (else the stub's
    `not_attempted` for a defect it ran no fix for)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.st.data["redrive_rounds"] = {"s2": 0}
    w.st.save()

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]])
                    + "\n", "s2: late fixed")
    wk.fixes[LATE["explanation"]] = late_fix
    if repairs:
        def new_fix() -> None:
            lines = (w.staging / "src/b.ts").read_text().splitlines()
            lines[2] = GOOD_N
            _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
        wk.fixes[NEW["explanation"]] = new_fix
    if answer:
        wk.answer[NEW["explanation"]] = answer
    wk.reviews += [[dict(NEW)]] + [[] for _ in range(6)]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    _pass_and_redrive(leerie, w, m, e)
    return w, wk, m, e, seen


def _groups(rec: dict) -> list[dict]:
    return [g for r in rec["rounds"] for g in r["groups"]]


def test_a_defect_the_last_round_wrote_is_given_back_in_that_round(
        leerie, tmp_path, monkeypatch):
    """#1121's shape: the owners' last round writes NEW while fixing LATE.
    The judgment of its commit, made in the round, blames NEW's line to it;
    the same session is resumed with NEW and fixes it; the round is kept on
    the repaired commit; no counter moved; the run ends `done`."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch, repairs=True)
    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    [r1] = _groups(rec)
    assert not r1.get("rolled_back") and not r1.get("extra_swing")
    assert r1["defects_driven"] == [late_key]
    assert [x["keys"] for x in r1["own_defects"]] == [[new_key]]
    [reask] = r1["own_defect_reasks"]
    assert reask["defects"] == [new_key]
    assert reask["answers"] == {new_key: {"answer": "fixed"}}
    # The same session, resumed, with NEW typed and LATE's fix to keep.
    first = next(c for c in seen if c["sid"] == "delivery-redrive-r1-g0")
    [back] = [c for c in seen if c["sid"].startswith("delivery-redrive-r1-g0-defect")]
    assert back["resume"] == "S-delivery-redrive-r1-g0" and first["resume"] is None
    assert NEW["explanation"] in back["prompt"]
    assert new_key in back["prompt"]
    assert LATE["explanation"] in back["prompt"].split("KEEP:", 1)[1]
    # The round's commit is the repaired one; no new round, no draw.
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"
    assert r1["post_sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert w.st.data["redrive_rounds"] == {"s2": 1}
    # the round and its one hand-back, which resumes the round's session
    # (`redrives()` lists each session's first call only: #1088).
    assert [x["resume"] for x in seen
            if x["sid"].startswith("delivery-redrive")] == [
        None, "S-delivery-redrive-r1-g0"]
    assert new_key in rec["defects_handed"]
    assert not rec.get("conflicts")
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    shipped = w.st.data["conformance"]["_shipped"]
    assert shipped["residual_defects"] == []
    assert not any(a.get("round") == 1 for by in
                   shipped.get("introduced_by", {}).values() for a in by)
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_defect_the_repair_leaves_is_a_conflict_not_another_round(
        leerie, tmp_path, monkeypatch):
    """Given NEW back once, the worker answers it `fixed` — the one answer
    that is an attempt — and leaves it: its commit, the one already judged,
    still carries NEW in the round's lines. That is a conflict between NEW
    and what the round fixed, for a person — not handed again, not a new
    round, and named in the outcome. The commit the hand-back did not move
    is not judged a second time (#1144)."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch, repairs=False,
                             answer="fixed")
    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    [r1] = _groups(rec)
    assert not r1.get("rolled_back")
    assert r1["defect_answers"][new_key] == {"answer": "fixed"}
    assert r1["own_defect_reasks"][0]["answers"] == {
        new_key: {"answer": "fixed"}}
    # one judgment of the round's one commit, never a second
    assert [x["keys"] for x in r1["own_defects"]] == [[new_key]]
    [c] = rec["conflicts"]
    assert c["own_defect"] is True and c["pairs"] == [[new_key, late_key]]
    assert (c["round"], c["group"]) == (1, 0)
    # Named where its code is on the round's commit, by the code at its
    # lines there (DESIGN §9 *A carried defect is reported where its code
    # is on the tree the report is of*; #1481) — not by its file alone.
    assert (f"own lines still carry solution defect(s) [bug] "
            f"{NEW['path']}:{NEW['line_start']} after") in c["reason"]
    assert new_key in leerie._redrive_conflicted(rec)
    assert w.st.data["redrive_rounds"] == {"s2": 1}
    # the round and its one hand-back, a resume of its session: never
    # handed a third time
    # (`redrives()` lists each session's first call only: #1088).
    assert [x["resume"] for x in seen
            if x["sid"].startswith("delivery-redrive")] == [
        None, "S-delivery-redrive-r1-g0"]
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    assert c["reason"] in reasons
    assert any(r.startswith("1 solution defect(s) on the tree that ships")
               and NEW["explanation"] in r for r in reasons), reasons


def test_a_judgment_of_a_rolled_back_commit_judges_nothing_that_ships(
        env, monkeypatch):  # noqa: F811
    """The pass leaves DEFECT; a re-drive commit fixes it and its judgment is
    clean; the commit is rolled back. That clean judgment is of no tree the
    run branch holds: the outcome reads the pass's record, which has DEFECT,
    never the rolled-back commit's (#1121; before, the run ended `done` with
    the defect in the tree)."""
    leerie, st = env["leerie"], env["st"]
    _final_pass(env, monkeypatch)
    a = leerie._shipping_commit(st)
    _commit_env(env["staging"], "src.py", "def f():\n    return 1\n", "group")
    _stub(leerie, monkeypatch, [_clean_result(solution_defects=[])])
    rec = _redecide(env)
    assert rec["residual_defects"] == []
    _git(env["staging"], "reset", "-q", "--hard", a)
    assert subprocess.run(
        ["git", "--git-dir", str(leerie._run_repo(st)), "merge-base",
         "--is-ancestor", rec["sha"], a]).returncode == 1
    got, tree = leerie._final_defects_record(st)
    assert got is st.data["conformance"]["_final"]
    assert tree == leerie._shipping_tree(st)
    _stub(leerie, monkeypatch, [])
    assert _redecide(env) is None          # nothing moved since `_final`
    out, reasons = _outcome(env)
    assert out == "unconverged"
    [why] = [r for r in reasons if "solution defect" in r]
    assert why.startswith("1 solution defect(s) the final conformance left "
                          "unfixed after its last round"), why
    # An ancestor's judgment is kept: the run branch moving on is no
    # rollback; the rolled-back commit stays off the branch.
    _commit_env(env["staging"], "src.py", "def f():\n    return 2\n", "on")
    b = leerie._shipping_commit(st)
    assert b != a
    assert not leerie._judged_commit_left(st, a, b)
    assert leerie._judged_commit_left(st, rec["sha"], b)


def test_a_hand_back_that_did_not_attempt_is_no_conflict(
        leerie, tmp_path, monkeypatch):
    """#1144's shape: given NEW back once, the worker answers it
    `not_attempted` and commits nothing. Handing a defect back is not
    attempting it, and the commit was already judged: no second judgment,
    no conflict. NEW stays open — offered to the next round, which the
    owners' spent cap skips, and a residual of the tree that ships — never a
    person's "cannot both hold"."""
    w, wk, m, e, seen = _run(leerie, tmp_path, monkeypatch, repairs=False)
    rec = w.st.data["delivery_redrive"]
    new_key = leerie._solution_defect_key(_reported(NEW))
    r1, r2 = _groups(rec)
    assert not r1.get("rolled_back")
    assert r2["skipped"] and r2["notes"] == ["solution_defect"]
    assert r1["defect_answers"][new_key] == {"answer": "not_attempted"}
    assert [x["keys"] for x in r1["own_defects"]] == [[new_key]]
    assert not rec.get("conflicts")
    assert new_key not in leerie._redrive_conflicted(rec)
    assert new_key in rec["defects_handed"]
    out, reasons, _after = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    assert not any("declared a conflict" in r for r in reasons), reasons
    assert any(r.startswith("1 solution defect(s) on the tree that ships")
               and NEW["explanation"] in r for r in reasons), reasons
