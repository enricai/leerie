"""A standing defect is answered by its id, never matched by its words (DESIGN
§9 *What the re-decision judges, and how a defect leaves it*; #778).

#778: the re-decision on the tree that ships told its round to report a
standing defect that still holds in `solution_defects` again, and matched
that report to the standing defect by the equality of their kind/where/case
text. A report in other words was a second defect and the standing one
stayed too, so the standing set only grew (5 → 7 → 8 over three
re-decisions of one run), and each rewording was a new re-drive key, so one
more swing: 31 rounds without converging. The rule: the round answers each
standing defect `defect-<j>` in `set_aside` by that id —
`STANDING_DEFECT_HOLDS` when it still holds — and a defect answered so stays
as its own row, words and key unchanged.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
and `_redecide_final_defects` on real git, State and run repository; only
`claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _commit, _finalize_tail, _restamp, _run, _section)
from tests.test_run_final_conformance import _clean_result

# EMPTY's line rewritten: the defect still holds, but its review quote is gone
# from the file — on main that alone took it out of the outcome, whatever the
# round answered. (Not a superstring of EMPTY's quote: the quote check is a
# substring check.)
REWRITTEN = "export const e = [][0].x; // reads the first of an empty list"


def _answers(*entries: tuple[str, str, str]):
    """A re-decision round that reports no new defect and answers standing
    defects by id: `(defect_id, reason_kind, quote)`."""
    def r(cwd: Path, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": fid, "reason_kind": kind, "quote": quote}
            for fid, kind, quote in entries])
    return r


def _standing_empty(leerie, w) -> dict:
    [d] = [d for d in w.st.data["conformance"]["_final"]["residual_defects"]
           if d["line"] == 2]
    return d


def test_a_defect_answered_holds_stays_as_its_own_row(
        leerie, tmp_path, monkeypatch):
    """Its code at its location changed, so silence would let it leave; the
    round's typed answer that it still holds, quoting the code in the
    shipped file that still has it (#979), keeps it — the standing row
    itself, the same re-drive key."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN], shipped_review=[])
    standing = _standing_empty(leerie, w)
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           REWRITTEN))
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert rows == [leerie._residual_defect_row(standing)]
    assert ([leerie._solution_defect_key(r) for r in rows]
            == [leerie._solution_defect_key(standing)])
    assert out == "unconverged"
    [why] = reasons
    assert "an empty list crashes" in why and "late results" not in why


def test_the_same_round_silent_lets_it_leave(leerie, tmp_path, monkeypatch):
    """The control: the same tree, the round answering nothing — the code it
    was found on is gone, so it leaves (the documented gap). Only the typed
    answer differs between this and the case above."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN], shipped_review=[])
    wk.rejudge = _answers()
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and reasons == []


def test_repeated_re_decisions_keep_one_row_with_one_key(
        leerie, tmp_path, monkeypatch):
    """#778's growth: re-decision after re-decision, each on a moved tree,
    each answering `holds`. The standing set stays one row with the same key,
    so the re-drive sees one defect, not a new one per wording."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN], shipped_review=[])
    standing = _standing_empty(leerie, w)
    key = leerie._solution_defect_key(standing)
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           REWRITTEN))
    seen = []
    for k in range(3):
        if k:
            _commit(w, f"src/c{k}.ts", f"export const c = {k};\n",
                    f"later {k}")
            _restamp(w)
            wk.reviews.append([])
        asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m, e))
        shipped = w.st.data["conformance"]["_shipped"]
        assert shipped["tree"] == leerie._shipping_tree(w.st)
        seen.append([leerie._solution_defect_key(r)
                     for r in shipped["residual_defects"]])
        # The next re-decision's standing set is this one's (only defect-0).
        wk.rejudge = _answers(("defect-0", leerie.STANDING_DEFECT_HOLDS,
                               REWRITTEN))
    assert seen == [[key], [key], [key]]
    [call, *_] = [c for c in wk.calls if c["sid"] == "final-conformer-shipped"]
    assert [r["defect_id"] for r in
            _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")] == [
        "defect-0", "defect-1"]


@pytest.mark.parametrize("resolve", ["yes", "no"])
def test_holds_and_incorrect_together_are_adjudicated(leerie, tmp_path,
                                                     monkeypatch, resolve):
    """Two answers to one id that disagree are decided by the independent
    adjudication, never by the `holds` alone (DESIGN §9 *One claim, one
    decision*; #979): decided `yes`, the code that ships still has it, it
    stays; decided `no`, it leaves, the `holds` beside it notwithstanding."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]])
    standing = _standing_empty(leerie, w)
    wk.rejudge = _answers(("defect-1", "incorrect", EMPTY["quote"]),
                          ("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           EMPTY["quote"]))
    wk.resolve = resolve
    out, _, new = _finalize_tail(leerie, w, wk, m, e)
    # Three draws of one claim about the code (#1032).
    assert [c["schema_key"] for c in new].count("intent_resolver") == 3
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    if resolve == "yes":
        assert rows == [leerie._residual_defect_row(standing)]
        assert out == "unconverged"
    else:
        assert rows == []


def test_the_note_asks_for_the_typed_answer_the_code_reads(leerie):
    """The note the round is shown names, as the still-holds answer, the
    value `_standing_defect_cleared` reads, and keeps restatement out of
    `solution_defects`; the ids it gives are the ones the code matches."""
    d = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts", "line": 2,
         "concrete_case": "an empty list crashes",
         "why_ships_a_defect": "reported"}
    note = leerie._format_standing_defects_note([d, dict(d, line=3)])
    head = note.split("\n[", 1)[0]
    assert f"`reason_kind` `{leerie.STANDING_DEFECT_HOLDS}`" in head
    assert "do not report it again in solution_defects" in head
    assert "report it in solution_defects" not in head
    assert [r["defect_id"] for r in _section(note, "UNFIXED SOLUTION")] == [
        "defect-0", "defect-1"]
    res = {"set_aside": [{"finding_id": "defect-1",
                          "reason_kind": leerie.STANDING_DEFECT_HOLDS,
                          "quote": ""}]}
    assert leerie._standing_defect_answers(res, 1) == res["set_aside"]
    assert leerie._standing_defect_answers(res, 0) == []
