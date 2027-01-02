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
    assert leerie._range_wrote_defect(world.git, world.moved, world.quoted,
                                      world.found, world.moved) is False
    # Its writer is named when its range holds it.
    root = run_git_cwd_first_stdout(world.repo, "rev-list", "--max-parents=0",
                                    "HEAD")
    assert leerie._range_wrote_defect(world.git, world.moved, world.quoted,
                                      root, world.moved) is True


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
    lines on the commit it judges, without the code that located it."""
    [shown] = leerie._rows_on(world.st, [world.quoted], world.again)
    note = leerie._format_standing_defects_note([shown])
    assert '"line": 12' in note and '"line_end": 12' in note
    assert '"line": 2,' not in note
    # Its code and tree only locate it: the round is shown neither (DESIGN
    # §9 *A relocation field reaches no prompt*).
    assert FLAGGED.strip() not in note and world.found not in note
    assert '"quote"' not in note and '"lines_of"' not in note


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


# --- The diff decides first; the quote only narrows within the carried
# lines (the review of #1507: a quote-first search took a one-line quote's
# first match anywhere in the file).

A = "a.py"
OTHER = ["def other():", "    x = 1", "    return None", ""]
PAD = [f"# line {n}" for n in range(5, 46)]
FLAGGED_NONE = "        return None"
FOUND = [*OTHER, *PAD, FLAGGED_NONE, "# end"]
# C rewrites line 46 in place — still the defect — and adds two lines above.
STILL = "        return values or None  # still the defect"
CHANGED = [*OTHER, *PAD[:-1], "# added one", "# added two", PAD[-1], STILL,
           "# end"]


def _write(repo: Path, files: dict[str, str | None], msg: str,
           who: str = "t") -> str:
    for path, text in files.items():
        p = repo / path
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "-c", f"user.name={who}", "-c",
                             f"user.email={who}@t", "commit", "-qm", msg)
    return run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")


@pytest.fixture
def repeated(leerie, tmp_path, monkeypatch):
    """The reviewer's scenario: a row at a.py:46 `        return None` on
    the pass's tree T; C rewrites it (still defective) and adds two lines
    above, so its line is 48; line 3, in another function, is `    return
    None` — the same text, whitespace-normalised."""
    repo = init_git_repo(tmp_path / "repo")
    root = _write(repo, {"README": "r\n"}, "root")
    t = _write(repo, {A: "\n".join(FOUND) + "\n"}, "T", "author")
    c = _write(repo, {A: "\n".join(CHANGED) + "\n"}, "C", "fixer")
    monkeypatch.setattr(leerie, "_run_repo", lambda st: repo)
    st = SimpleNamespace(data={})
    row = {"kind": "bug", "where": f"{A}:46", "concrete_case": "None leaks",
           "why_ships_a_defect": "w", "file": A, "line": 46}
    [anchored] = leerie._rows_anchored(st, [row], t)
    assert (anchored["quote"], anchored["lines_of"]) == (FLAGGED_NONE, t)
    return SimpleNamespace(repo=repo, st=st, root=root, t=t, c=c,
                           row=anchored, git=leerie._git_at(repo))


def _holds(leerie, quote: str) -> dict:
    return {"set_aside": [{"finding_id": "defect-0", "quote": quote,
                           "reason_kind": leerie.STANDING_DEFECT_HOLDS}]}


def test_a_rewritten_one_line_row_is_carried_never_put_on_its_first_match(
        leerie, repeated):
    """Carry wins: the row is at 48 on C, where the line that replaced it
    is — never line 3, the first `return None` of the file."""
    [at] = leerie._rows_on(repeated.st, [repeated.row], repeated.c)
    assert (at["line"], at["line_end"], at["lines_of"]) == (
        48, 48, repeated.c)
    assert leerie._code_placed(repeated.git, A, FLAGGED_NONE, 46, 46,
                               repeated.t, repeated.c,
                               "\n".join(CHANGED) + "\n",
                               standing=False) == (48, 48)


def test_a_holds_quoting_the_carried_line_verifies_and_the_defect_stays(
        leerie, repeated):
    """A correct `holds` quotes line 48, the rewritten code that still has
    the defect: it is an answer, so no code exit reads the defect as
    unanswered — it stays, though its file changed since the pass. A
    `holds` quoting line 3 (the same text in another function) is none."""
    good = _holds(leerie, STILL.strip())
    assert leerie._standing_defect_holds_verified(
        repeated.st, repeated.row, good, 0, repeated.c)
    assert leerie._standing_defect_cleared(
        repeated.st, 0, repeated.row, good, {}, repeated.t, repeated.c,
        None) is None
    wrong = _holds(leerie, "return None")
    assert not leerie._standing_defect_holds_verified(
        repeated.st, repeated.row, wrong, 0, repeated.c)


def test_blame_of_a_rewritten_row_names_the_commit_that_wrote_it(
        leerie, repeated):
    """Who wrote the defect on C: the fixer's commit, which rewrote line 48
    — so its group owns it. Placed on line 3, blame named the author of
    another function, outside the range, and no group owned it."""
    assert leerie._range_wrote_defect(repeated.git, repeated.c, repeated.row,
                                      repeated.t, repeated.c) is True


def test_code_moved_to_another_file_is_unplaced_never_gone(
        leerie, repeated):
    """The function moves to b.py and a.py is deleted: the row is at no
    line (its file is not on that tree), never placed on other code; a
    `holds` quoting the moved code in b.py is an answer — the defect stays
    — and, at no line of a file the judged tree lacks, nothing says where it
    is: removing the file is no line the range wrote that the defect stands
    on, so the range is not its writer (a whole-file match is never enough;
    DESIGN §8 *A commit range wrote what its net change wrote*, #1598)."""
    moved = _write(repeated.repo, {A: None, "b.py": "\n".join(CHANGED)
                                   + "\n"}, "moves it", "mover")
    [at] = leerie._rows_on(repeated.st, [repeated.row], moved)
    assert "line" not in at and at["file"] == A
    good = _holds(leerie, STILL.strip())
    assert leerie._standing_defect_holds_verified(
        repeated.st, repeated.row, good, 0, moved)
    assert leerie._range_wrote_defect(repeated.git, moved, repeated.row,
                                      repeated.c, moved) is False


def test_deleted_lines_are_unplaced_never_put_on_identical_text(
        leerie, repeated):
    """C2 deletes line 48 outright; `    return None` still stands on line
    3. The row is unplaced (whole file), never at line 3 or at the line
    after the deletion."""
    lines = [ln for ln in CHANGED if ln != STILL]
    gone = _write(repeated.repo, {A: "\n".join(lines) + "\n"}, "deletes it")
    [placed] = leerie._rows_on(repeated.st, [repeated.row], repeated.c)
    assert leerie._code_placed(repeated.git, A, placed["quote"], 48, 48,
                               repeated.c, gone,
                               "\n".join(lines) + "\n", standing=False) is None
    [at] = leerie._rows_on(repeated.st, [placed], gone)
    assert "line" not in at


def test_with_no_carry_a_quote_in_several_places_is_unplaced(
        leerie, repeated):
    """No `lines_of` to carry from: the quote alone places a row only at its
    one place. `return None` stands at lines 3 and 46: unplaced, its whole
    file its location — and a review finding with that quote is kept, never
    set apart: ambiguity takes no evidence away."""
    text = "\n".join(FOUND) + "\n"
    assert leerie._quote_placed(text, "return None") == "several"
    assert leerie._quote_placed(text, "return None", 46, 46) == (46, 46)
    assert leerie._quote_placed(text, "# line 7") == (7, 7)
    assert leerie._quote_placed(text, "not here") is None
    bare = {k: v for k, v in repeated.row.items() if k != "lines_of"}
    [at] = leerie._rows_on(repeated.st, [bare], repeated.t)
    assert "line" not in at
    f = {"path": A, "line_start": 3, "line_end": 3, "verified": True,
         "quote": "return None", "kind": "bug", "explanation": "e"}
    repeated.st.data["pr_review"] = {"head": "", "findings": [f]}
    assert leerie._standing_defect_review_quotes(repeated.st,
                                                 repeated.row) == [f]
    # Placed at one place away from the row's lines, it is set apart.
    far = {**f, "quote": "x = 1"}
    repeated.st.data["pr_review"] = {"head": "", "findings": [far]}
    assert leerie._standing_defect_review_quotes(repeated.st,
                                                 repeated.row) == []


def test_line_numbers_are_gits_with_crlf_and_a_lone_cr(
        leerie, tmp_path, monkeypatch):
    """A file with CRLF endings and a lone `\\r` inside its first line: git
    counts lines by `\\n` alone. The row is placed, and blamed, at git's
    numbers — a newline-translating read made the lone `\\r` a line and put
    blame one line off, on the next commit's line."""
    repo = init_git_repo(tmp_path / "repo")
    root = _write(repo, {"c.py": "a\rb\r\nx\r\n"}, "root")
    found = _write(repo, {"c.py": "a\rb\r\nx\r\n    flagged()\r\n"},
                   "writes the defect", "author")
    later = _write(repo, {"c.py": "a\rb\r\nx\r\n    flagged()\r\ntail\r\n"},
                   "adds a line after it", "later")
    monkeypatch.setattr(leerie, "_run_repo", lambda st: repo)
    st = SimpleNamespace(data={})
    git = leerie._git_at(repo)
    row = {"kind": "bug", "where": "c.py:3", "concrete_case": "c",
           "why_ships_a_defect": "w", "file": "c.py", "line": 3}
    [anchored] = leerie._rows_anchored(st, [row], found)
    assert anchored["quote"].strip() == "flagged()"
    [at] = leerie._rows_on(st, [anchored], later)
    assert (at["line"], at["line_end"]) == (3, 3)
    assert leerie._range_wrote_defect(git, later, anchored, root,
                                      later) is True
    assert leerie._range_wrote_defect(git, later, anchored, found,
                                      later) is False
    # A span its quote narrows: lines 2-4 on `later`, the code on line 3.
    # Read as git counts lines, blame reads line 3 (the defect's writer);
    # a newline-translating read narrowed it to line 4, the next commit's.
    wide = {**anchored, "line": 2, "line_end": 4, "lines_of": later}
    assert leerie._range_wrote_defect(git, later, wide, root, later) is True
    assert leerie._range_wrote_defect(git, later, wide, found,
                                      later) is False


def test_a_review_finding_whose_code_was_rewritten_is_no_evidence_for_a_row(
        leerie, tmp_path, monkeypatch):
    """A review read R, where a.py:46 is `x = compute(1)` (a verified
    finding). The next commit T adds two lines above and rewrites that line
    to `y = other_thing()`; the pass finds an unrelated row at a.py:48 on T.
    A placement is evidence only where its quote still stands (DESIGN §9
    *Where a defect is, and whether its code stands, are two readings of
    that one rule*): the finding's code is not on T, so the row was not
    found on it, and its quote being gone from the shipped file (T) is no
    reason for the row to leave — its own code never changed. Read as where
    a defect is, the finding was carried onto line 48, joined the row, and
    the code exit took it out: a false done."""
    body = [f"v{i} = {i}" for i in range(1, 60)]
    found = list(body)
    found[45] = "x = compute(1)"
    repo = init_git_repo(tmp_path / "repo")
    r = _write(repo, {A: "\n".join(found) + "\n"}, "R", "author")
    rewritten = ["# one", "# two", *found]
    rewritten[47] = "y = other_thing()"
    t = _write(repo, {A: "\n".join(rewritten) + "\n"}, "T", "fixer")
    monkeypatch.setattr(leerie, "_run_repo", lambda st: repo)
    st = SimpleNamespace(data={})
    f = {"path": A, "line_start": 46, "line_end": 46, "verified": True,
         "quote": "x = compute(1)", "kind": "bug", "explanation": "e"}
    st.data["pr_review"] = {"head": r, "findings": [f]}
    row = {"kind": "bug", "where": f"{A}:48", "concrete_case": "c",
           "why_ships_a_defect": "w", "file": A, "line": 48}
    [d] = leerie._rows_anchored(st, [row], t)
    assert (d["quote"], d["lines_of"]) == ("y = other_thing()", t)
    # Carried, the finding's line is 48 — but its quote is not there.
    git = leerie._git_at(repo)
    text = "\n".join(rewritten) + "\n"
    assert leerie._code_placed(git, A, f["quote"], 46, 46, r, t, text,
                               standing=False) == (48, 48)
    assert leerie._code_placed(git, A, f["quote"], 46, 46, r, t, text,
                               standing=True) is None
    assert leerie._standing_defect_review_reads(st, d) == []
    assert leerie._standing_defect_review_quotes(st, d) == []
    # Not reported again, on the very tree the pass found it on: it stays.
    assert leerie._standing_defect_cleared(st, 0, d, {}, {}, t, t,
                                           None) is None
    # A finding whose quote does stand on the row's lines is still its.
    kept = {**f, "quote": "y = other_thing()", "line_start": 48,
            "line_end": 48}
    st.data["pr_review"] = {"head": t, "findings": [kept]}
    assert leerie._standing_defect_review_quotes(st, d) == [kept]
