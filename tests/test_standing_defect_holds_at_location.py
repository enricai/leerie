"""A standing defect's `holds` answer is checked where the defect is (DESIGN
§9 *One claim, one decision*; #1063).

#1063: since #979 a `holds` answer counted as verified when its quote,
whitespace-normalised, was anywhere in the defect's file. In practice the
quote was a function's signature about 3000 lines from the defect, or a bare
name, and a verified `holds` vetoes the code exits — so defects a kept round
had fixed stayed on the fixer's word and the run ended unconverged. The rule:
the quote must stand on the defect's location on the tree that ships — its
typed lines, carried from the tree of the judgment that holds it through the
diff, or the lines its review quotes stand on there.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
and `_redecide_final_defects` on real git, State and run repository; only
`claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness).
"""
from __future__ import annotations

from pathlib import Path

import pytest

import tests.test_defect_standing_from_shipped_tree as shipped
from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _commit, _finalize_tail, _restamp, _run)
from tests.test_delivery_redrive import _git
from tests.test_run_final_conformance import _clean_result

# A definition in the same file, away from the defect's line (line 2): its
# signature is in the file, so on main a `holds` quoting it was verified.
HELPER = ["export function leadOf(xs) {", "  return xs[0];", "}"]
SIGNATURE = "export function leadOf("
# EMPTY's line rewritten so its review quote is gone, but the defect holds.
REWRITTEN = "export const e = [][0].x; // reads the first of an empty list"


def _answers(*entries: tuple[str, str, str]):
    def r(cwd: Path, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": fid, "reason_kind": kind, "quote": quote}
            for fid, kind, quote in entries])
    return r


def _empty_key(leerie, w) -> str:
    [d] = [d for d in w.st.data["conformance"]["_final"]["residual_defects"]
           if d["line"] == 2]
    return leerie._solution_defect_key(d)


def _carried(leerie, w, base, rev, path, lo, hi):
    """`_lines_carried` in the run's own repository."""
    return leerie._lines_carried(leerie._git_at(leerie._run_repo(w.st)), base,
                                 rev, path, lo, hi)


def test_a_holds_quoting_a_signature_elsewhere_is_no_answer(
        leerie, tmp_path, monkeypatch, capsys):
    """#1063's shape: the defect's line was fixed, and the round answers it
    `holds` quoting a signature that is in the file, lines away from it. That
    is no evidence: the defect is unanswered, its review quote is gone from
    the shipped file, and it leaves. On main it stayed, and the run ended
    unconverged. The re-drive claims only LATE: EMPTY's leaving is the
    round's answer's to decide (#1088)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[*FIXED_BOTH, *HELPER], shipped_review=[],
                       claims=(shipped.LATE,))
    assert SIGNATURE in (w.staging / "src/b.ts").read_text()
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           SIGNATURE))
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and reasons == []
    cap = capsys.readouterr()
    log = cap.out + cap.err
    assert "the round answers it still holds" not in log
    assert ("every review quote at src/b.ts it was found on is gone from "
            "the shipped file") in log


def test_a_holds_quoting_the_defects_own_line_keeps_it(
        leerie, tmp_path, monkeypatch):
    """The control: the same file, the defect's line still wrong, and the
    round quoting that line — the code at the defect's location. It stays."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN, *HELPER],
                       shipped_review=[])
    key = _empty_key(leerie, w)
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           REWRITTEN))
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [leerie._solution_defect_key(r) for r in rows] == [key]
    assert out == "unconverged"
    [why] = reasons
    assert "an empty list crashes" in why


def test_the_defects_lines_are_carried_to_the_tree_that_ships(
        leerie, tmp_path, monkeypatch):
    """After the pass, a commit adds two lines above the defect: its line 2
    is line 4 of the tree that ships. A `holds` quoting the code now on line
    4 is the code at its location, and keeps it; the line now at 2 is not
    the defect's."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN, *HELPER],
                       shipped_review=[])
    key = _empty_key(leerie, w)
    pass_tree = w.st.data["conformance"]["_final"]["tree_sha"]
    _commit(w, "src/b.ts", "\n".join(
        ["// added one", "// added two", FIXED_BOTH[0], REWRITTEN,
         *HELPER]) + "\n", "later: two lines above")
    _restamp(w)
    commit = leerie._shipping_commit(w.st)
    assert commit == _git(w.staging, "rev-parse", "HEAD")
    assert _carried(leerie, w, pass_tree, commit, "src/b.ts", 2, 2) == (4, 4)
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           REWRITTEN))
    out, _, _ = _finalize_tail(leerie, w, wk, m, e)
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [leerie._solution_defect_key(r) for r in rows] == [key]
    assert out == "unconverged"


@pytest.mark.parametrize("diff_marker", [False, True])
def test_a_holds_on_the_line_its_review_quote_stands_on_is_an_answer(
        leerie, tmp_path, monkeypatch, capsys, diff_marker):
    """The defect's typed line (2, the review's) is stale on the tree its
    judgment read: the review's quoted line stands on line 4 there. A
    `holds` quoting that line is the code where the defect was found, and
    is an answer — the review quote's lines are its location too, in either
    form the review quote is checked in (as written, or with a leading diff
    marker)."""
    if diff_marker:
        monkeypatch.setattr(shipped, "EMPTY",
                            dict(EMPTY, quote="+" + EMPTY["quote"]))
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], "// one", "// two",
                              EMPTY["quote"]], shipped_review=[])
    [d] = [d for d in w.st.data["conformance"]["_final"]["residual_defects"]
           if d["line"] == 2]
    assert (w.staging / "src/b.ts").read_text().split("\n")[1] == "// one"
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           EMPTY["quote"]))
    capsys.readouterr()
    out, _, _ = _finalize_tail(leerie, w, wk, m, e)
    cap = capsys.readouterr()
    log = cap.out + cap.err
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [leerie._solution_defect_key(r) for r in rows] == [
        leerie._solution_defect_key(d)]
    assert out == "unconverged"
    assert "stays — the round answers it still holds" in log
    assert "but its quote is not where it is checked" not in log


def test_lines_carried_through_changed_and_deleted_runs(
        leerie, tmp_path, monkeypatch):
    """A line inside a changed run becomes that run's new lines; a line
    after a deleted run shifts up, and one inside it is the line after
    where it stood; a line before every change keeps its number."""
    w, _, _, _ = _run(leerie, tmp_path, monkeypatch,
                      lines=[FIXED_BOTH[0], REWRITTEN, *HELPER],
                      shipped_review=[])
    base = w.st.data["conformance"]["_final"]["tree_sha"]
    # Lines 2-3 (REWRITTEN, HELPER[0]) replaced by two other lines.
    _commit(w, "src/b.ts", "\n".join(
        [FIXED_BOTH[0], "const a = 1;", "const b = 2;", *HELPER[1:]]) + "\n",
        "later: rewrite")
    rev = _git(w.staging, "rev-parse", "HEAD")
    assert _carried(leerie, w, base, rev, "src/b.ts", 1, 1) == (1, 1)
    assert _carried(leerie, w, base, rev, "src/b.ts", 2, 2) == (2, 3)
    assert _carried(leerie, w, base, rev, "src/b.ts", 4, 5) == (4, 5)
    assert _carried(leerie, w, base, base, "src/b.ts", 7, 9) == (7, 9)
    # Line 1 deleted: everything after it moves up one.
    _commit(w, "src/b.ts", "\n".join(
        ["const a = 1;", "const b = 2;", *HELPER[1:]]) + "\n",
        "later: delete the first line")
    rev2 = _git(w.staging, "rev-parse", "HEAD")
    assert _carried(leerie, w, rev, rev2, "src/b.ts", 4, 5) == (3, 4)
    assert _carried(leerie, w, rev, rev2, "src/b.ts", 1, 1) == (1, 1)


def test_quote_at_lines_tries_every_occurrence(leerie):
    """The quote counts when any of its occurrences stands on a located line,
    across lines and blank lines alike, and never when it occurs only away
    from them."""
    text = "f(x);\n\nconst a = f(x);\n  return a;\n"
    assert leerie._quote_at_lines(text, "f(x);", [(3, 3)]) is True
    assert leerie._quote_at_lines(text, "f(x);", [(4, 4)]) is False
    assert leerie._quote_at_lines(text, "f(x);  const a", [(3, 3)]) is True
    assert leerie._quote_at_lines(text, "a = f(x);\nreturn", [(4, 4)]) is True
    assert leerie._quote_at_lines(text, "const a", []) is False
    assert leerie._quote_at_lines(text, "   ", [(1, 4)]) is False


def test_review_quotes_are_the_bound_repositorys_own(leerie, monkeypatch):
    """At several repositories, a defect is located by the review findings of
    the repository it is judged for: another repository's finding at the
    same path and lines is no location of it (`_own_repo_finding`, #820).
    At one repository every finding there counts."""
    def finding(repo: str) -> dict:
        return {"verified": True, "repo": repo, "path": "./src/b.ts",
                "line_start": 2, "line_end": 2, "quote": f"read({repo})"}

    class St:
        data = {"pr_review": {"findings": [finding("a"), finding("b")]},
                "pr_review_shipped": {"error": "crashed",
                                      "findings": [finding("a")]}}

    d = {"file": "src/b.ts", "line": 2}
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "a,b")
    with leerie._bound_repo("a"):
        got_a = leerie._standing_defect_review_quotes(St, d)
    with leerie._bound_repo("b"):
        got_b = leerie._standing_defect_review_quotes(St, d)
    assert [f["quote"] for f in got_a] == ["read(a)"]
    assert [f["quote"] for f in got_b] == ["read(b)"]
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "a")
    assert [f["quote"] for f in leerie._standing_defect_review_quotes(
        St, d)] == ["read(a)", "read(b)"]


def test_the_note_asks_for_the_code_on_the_defects_lines(leerie):
    """The note the round is shown asks, as the still-holds answer, for the
    code on the defect's own lines, and says a name or a signature found
    elsewhere in the file is no answer — the check
    `_standing_defect_holds_verified` makes."""
    d = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts", "line": 2,
         "concrete_case": "an empty list crashes",
         "why_ships_a_defect": "reported"}
    head = leerie._format_standing_defects_note([d]).split("\n[", 1)[0]
    held = head.index(f"`reason_kind` `{leerie.STANDING_DEFECT_HOLDS}`")
    # The lines are where its code is on this tree, already placed by
    # `_rows_on`, so the note no longer says "or where they moved to" (#1483).
    lines = head.index("on its lines (`line`..`line_end`) in the file")
    elsewhere = head.index("such as a name or a signature found elsewhere "
                           "in the file, is no answer")
    assert held < lines < elsewhere < head.index("One that does not hold")
