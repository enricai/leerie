"""A carried defect's location is read on the tree a mechanism acts on, where
its code is (DESIGN §9 *A location is of one tree; on another it is where its
code is*; #1483).

#1483: a solution defect's typed `line`/`line_end` are of the tree it was
found on, and a defect is carried — a standing one is copied unchanged onto
every later re-decision's record. The mechanisms that read those lines on a
later tree read the old numbers: git blame of them named the commits that
wrote whatever code now sits there, the run-test question read that other
code, a `holds` answer was checked against it (its lines carried through
the diff from the latest judgment's tree, not the tree they are of), and
the code exit took the review findings whose lines overlapped, two trees'
numbers compared as one. Measured over 31 saved runs: of 51 standing rows
read on a later commit than the one they were found on, 28 read different
code at their old numbers.

The rule: a located row is recorded with its lines, its code (`quote`) and
the tree they are of (`lines_of`) — anchored on the tree it judged
(`_rows_anchored`) — and every reader reads its lines on the tree it acts
on where that code stands, else carried from `lines_of` through the diff
(`_defect_on`); a review finding a row was found on is compared with it on
that one tree (`_standing_defect_review_quotes`).

Real git and the real functions; the run's own repository is a real
repository the State's `_run_repo` names.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import tests.test_defect_standing_from_shipped_tree as shipped
from tests.conftest import init_git_repo, run_git_cwd_first_stdout
from tests.test_standing_defect_holds_at_location import (
    HELPER, REWRITTEN, _answers, _empty_key)

PATH = "src/m.py"
FLAGGED = "    return values[0]  # crashes on an empty list"
BEFORE = ["def first(values):", FLAGGED, "", "def other():", "    return 1"]
ABOVE = ["import os", "import sys", "", "# a helper the next change adds",
         "def helper():", "    return os.sep + sys.platform", ""]


def _commit(repo: Path, lines: list[str], msg: str, who: str = "t") -> str:
    p = repo / PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "-c", f"user.name={who}", "-c",
                             f"user.email={who}@t", "commit", "-qm", msg)
    return run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """A repository where the flagged code is found on `found` at line 2,
    then moves to line 9 on `moved` (a change that adds seven lines above
    it), and to line 12 on `again` (three more lines above)."""
    repo = init_git_repo(tmp_path / "repo")
    found = _commit(repo, BEFORE, "the defect's commit", "author")
    moved = _commit(repo, [*ABOVE, *BEFORE], "adds a helper above", "mover")
    again = _commit(repo, ["# one", "# two", "# three", *ABOVE, *BEFORE],
                    "three more lines above", "mover")
    monkeypatch.setattr(leerie, "_run_repo", lambda st: repo)
    st = SimpleNamespace(data={})
    row = {"kind": "edge_case_unhandled", "where": f"{PATH}:2",
           "concrete_case": "first([]) raises", "file": PATH, "line": 2,
           "why_ships_a_defect": "an empty list crashes"}
    [quoted] = leerie._rows_anchored(st, [row], found)
    return SimpleNamespace(repo=repo, st=st, found=found, moved=moved,
                           again=again, row=row, quoted=quoted,
                           git=leerie._git_at(repo))


def test_a_row_carries_the_code_at_its_line_on_the_tree_it_judged(
        leerie, world):
    """The capture: the conformer gives a line; the row is recorded with
    that line's text on the tree it judged, and the record keeps it."""
    assert world.quoted["quote"] == FLAGGED
    assert world.quoted["lines_of"] == world.found
    kept = leerie._residual_defect_row(world.quoted)
    assert (kept["quote"], kept["lines_of"]) == (FLAGGED, world.found)
    # Its identity is its words: the code it carries is no part of it.
    assert (leerie._solution_defect_key(world.quoted)
            == leerie._solution_defect_key(world.row))
    # A row built from a review finding keeps the finding's quote, and its
    # lines become where that quote stands on the tree it judged.
    [review] = leerie._rows_anchored(
        world.st, [{**world.row, "quote": FLAGGED.strip()}], world.moved)
    assert (review["line"], review["line_end"], review["lines_of"]) == (
        9, 9, world.moved)
    # A blank line carries no code; the row keeps its typed lines.
    [blank] = leerie._rows_anchored(world.st, [{**world.row, "line": 3}],
                                     world.found)
    assert "quote" not in blank and "lines_of" not in blank


def test_its_lines_on_a_later_tree_are_where_its_code_is(leerie, world):
    [at] = leerie._rows_on(world.st, [world.quoted], world.again)
    assert (at["line"], at["line_end"]) == (12, 12)
    # Placed, its lines are of the tree it was read on.
    assert at["lines_of"] == world.again
    text = (world.repo / PATH).read_text()
    assert text.split("\n")[11] == FLAGGED


def test_code_rewritten_in_place_is_carried_from_its_own_tree(
        leerie, world):
    """A fix attempt rewrote the flagged line in place: its quote is gone,
    and its lines are carried from the tree they are of (`lines_of`)
    through the diff — onto the rewritten line, where a `holds` quoting the
    new code is an answer. The tree carried from is the row's own, never
    the latest judgment's."""
    new = "    return values[0] if len(values) else values[0]"
    rewritten = _commit(world.repo, ["# one", "# two", "# three", *ABOVE,
                                     "def first(values):", new, "",
                                     "def other():", "    return 1"],
                        "rewrites it in place")
    [at] = leerie._rows_on(world.st, [world.quoted], rewritten)
    assert (at["line"], at["line_end"], at["lines_of"]) == (12, 12,
                                                           rewritten)
    res = {"set_aside": [{"finding_id": "defect-0", "quote": new.strip(),
                          "reason_kind": leerie.STANDING_DEFECT_HOLDS}]}
    assert leerie._standing_defect_holds_verified(
        world.st, world.quoted, res, 0, rewritten)
    # Without the tree its lines are of, nothing locates it there.
    bare = {k: v for k, v in world.quoted.items() if k != "lines_of"}
    [loose] = leerie._rows_on(world.st, [bare], rewritten)
    assert "line" not in loose and loose["file"] == PATH


def test_blame_reads_the_moved_code_not_the_old_numbers(leerie, world):
    """Who wrote the defect, on the commit a re-drive group left: the code
    at its old line 2 there was written by the change that moved it, which
    did not write the defect. Blame of the moved code names its own
    writer, outside the group's range, so the group did not write it."""
    # The old numbers on the later commit hold the mover's code.
    assert leerie._blamed_commits(world.git, world.moved, PATH, 2, 2) == {
        world.moved}
    assert leerie._defect_writers(world.git, world.moved, world.quoted,
                                  f"{world.found}..{world.moved}") == set()
    # Its writer is named when its range holds it.
    root = run_git_cwd_first_stdout(world.repo, "rev-list", "--max-parents=0",
                                    "HEAD")
    assert leerie._defect_writers(world.git, world.moved, world.quoted,
                                  f"{root}..{world.moved}") == {world.found}


def test_a_holds_is_checked_on_the_moved_code_after_two_carries(
        leerie, world):
    """The twice-carried row: found on `found`, standing through `moved`'s
    re-decision unchanged, judged on `again`. A `holds` quoting the flagged
    code where it now stands is an answer; one quoting what now sits at
    its old line is not."""
    def holds(quote: str) -> bool:
        res = {"set_aside": [{"finding_id": "defect-0", "quote": quote,
                              "reason_kind": leerie.STANDING_DEFECT_HOLDS}]}
        return leerie._standing_defect_holds_verified(
            world.st, world.quoted, res, 0, world.again)
    assert holds(FLAGGED.strip())
    assert not holds("import sys")


def test_a_row_its_code_places_nowhere_is_located_by_its_whole_file(
        leerie, world):
    """A row whose quote stands on no line of the shipped file and that has
    no tree to carry its lines from (`lines_of`) is at no line there: its
    whole file is its location, as for a row with no lines at all, so a
    `holds` quoting code anywhere in that file is an answer — never one
    held to the stale typed line, where other code now sits."""
    row = {**world.row, "line": 2, "quote": "return values[-1]"}
    assert leerie._defect_location(
        leerie._rows_on(world.st, [row], world.again)[0])[1] is None
    res = {"set_aside": [{"finding_id": "defect-0", "quote": "import sys",
                          "reason_kind": leerie.STANDING_DEFECT_HOLDS}]}
    assert leerie._standing_defect_holds_verified(
        world.st, row, res, 0, world.again)



def test_the_review_a_row_was_found_on_is_compared_on_one_tree(
        leerie, world):
    """A review read `found`, where the flagged code is line 2; the pass's
    row is of `moved`, where it is line 9. The review's lines carried to the
    row's tree overlap the row's: it was found on that review, and the code
    exit and a `holds` read its quote. Compared as two trees' numbers, 2
    and 9 never met, and the exit fell to the file having changed."""
    f = {"path": PATH, "line_start": 2, "line_end": 2, "verified": True,
         "quote": FLAGGED.strip(), "kind": "bug", "explanation": "e"}
    world.st.data["pr_review"] = {"head": world.found, "findings": [f]}
    [row] = leerie._rows_anchored(world.st, [{**world.row, "line": 9}],
                                  world.moved)
    assert row["lines_of"] == world.moved and row["quote"] == FLAGGED
    assert leerie._standing_defect_review_quotes(world.st, row) == [f]
    # The finding's quote is still in the shipped file: an unanswered row
    # stays, though the file changed since the pass.
    assert leerie._standing_defect_cleared(
        world.st, 0, row, {}, {}, world.moved, world.again, None) is None
    gone = _commit(world.repo, [*ABOVE, "def first(values):",
                                "    return values[0] if values else None"],
                   "fixes it")
    assert leerie._standing_defect_cleared(
        world.st, 0, row, {}, {}, world.moved, gone, None) == (
        f"not reported again, and every review quote at {PATH} it was "
        "found on is gone from the shipped file")
    # A finding elsewhere in the file, on that one tree, is not its.
    far = {**f, "line_start": 4, "line_end": 5, "quote": "def other():"}
    world.st.data["pr_review"] = {"head": world.found, "findings": [far]}
    assert leerie._standing_defect_review_quotes(world.st, row) == []
    # With the tree its review read unknown, a finding is still placed on
    # the row's tree, by where its quote stands there: the flagged code's
    # finding is its, the one four lines below is not.
    world.st.data["pr_review"] = {"head": "", "findings": [f, far]}
    assert leerie._standing_defect_review_quotes(world.st, row) == [f]


def test_the_round_is_shown_its_standing_rows_where_their_code_is(
        leerie, world):
    """The note the re-decision round reads shows each standing row's
    lines on the commit it judges, with its code."""
    [shown] = leerie._rows_on(world.st, [world.quoted], world.again)
    note = leerie._format_standing_defects_note([shown])
    assert '"line": 12' in note and '"line_end": 12' in note
    assert '"line": 2,' not in note
    assert FLAGGED.strip() in note


def test_a_row_recorded_without_its_tree_is_anchored_on_its_records(
        leerie, tmp_path, monkeypatch):
    """Real path (`_run_final_conformance`, `_redecide_final_defects`; only
    `claude_p` stubbed): a standing row recorded without the tree its lines
    are of — as an operator's answer adds one, or a run recorded before rows
    carried it — is anchored on the tree of the record that holds it. A fix
    attempt then rewrites its line in place, the defect still there, and the
    round answers `holds` quoting the rewritten line: its lines carried from
    that tree make the quote stand on its location, so it stays. Unanchored,
    nothing placed it, the `holds` was no answer, its review quote was gone,
    and it left — a defect the round said still holds."""
    w, wk, m, e = shipped._run(leerie, tmp_path, monkeypatch,
                               lines=[shipped.FIXED_BOTH[0], REWRITTEN,
                                      *HELPER], shipped_review=[])
    fin = w.st.data["conformance"]["_final"]
    key = _empty_key(leerie, w)
    [row] = [d for d in fin["residual_defects"] if d["line"] == 2]
    assert (row["quote"], row["lines_of"]) == (REWRITTEN, fin["tree_sha"])
    row.pop("lines_of")
    w.st.save()
    again = "export const e = [][0]?.x; // still reads the first of none"
    shipped._commit(w, "src/b.ts", "\n".join(
        [shipped.FIXED_BOTH[0], again, *HELPER]) + "\n",
        "rewrites the line in place")
    shipped._restamp(w)
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS, again))
    out, _, _ = shipped._finalize_tail(leerie, w, wk, m, e)
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [leerie._solution_defect_key(r) for r in rows] == [key]
    assert rows[0]["lines_of"] == fin["tree_sha"]
    assert out == "unconverged"
