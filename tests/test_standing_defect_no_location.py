"""A standing defect with no location — no `file`, no `item` — leaves by a
verified `incorrect` answer, its quote checked against the tree that ships
(DESIGN §9 *A defect's location is typed*, *What the re-decision judges, and
how a defect leaves it*; #803).

#803: a run recorded its solution defects before #770 made `file` required
and was resumed under a version that requires it; the untyped rows came
through unchanged. Its re-drive fixed both, and the re-decision's round
answered both `incorrect` by id, quoting the fixing code. With no path,
`_standing_defect_cleared` checked only an integer `item`, found none and
kept both: the answer was discarded like silence, logged "not answered",
and the run ended unconverged on those two rows alone.

Real path: `_run_pr_review`, `_run_final_conformance`,
`_run_delivery_redrive` and `_redecide_final_defects` on real git, State
and run repository; only `claude_p` is stubbed
(tests/test_defect_standing_from_shipped_tree.py's harness). The pass's
standing rows are made location-less as an old record is: its `file`,
`line`, `line_end` and `item` absent.
"""
from __future__ import annotations

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _finalize_tail, _run, _section)
from tests.test_standing_defect_answered_by_id import _answers


def _untyped(leerie, tmp_path, monkeypatch) -> tuple:
    """A later step fixed both defects (`FIXED_BOTH` ships); the pass's two
    standing rows carry no location. The re-drive claims neither, so the
    round's answers are the only ones; an unrelated commit then moves the
    tree that ships, which is decided again (#1088)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       claims=(), move=True)
    standing = w.st.data["conformance"]["_final"]["residual_defects"]
    for d in standing:
        for k in ("file", "line", "line_end", "item"):
            d.pop(k, None)
    w.st.save()
    assert [leerie._defect_location(d) for d in standing] == [
        ("", None, None), ("", None, None)]
    return w, wk, m, e, [dict(d) for d in standing]


def _defect_log_lines(capsys) -> list[str]:
    out = capsys.readouterr()
    return [ln.split("(shipping tree): ", 1)[1]
            for ln in (out.out + out.err).splitlines()
            if "(shipping tree): defect-" in ln]


def test_803_incorrect_with_its_quote_in_the_shipped_tree_clears_it(
        leerie, tmp_path, monkeypatch, capsys):
    """The issue's run: both answered `incorrect`, each quoting code that is
    in the tree that ships, and the resolver, asked, decides the task does
    not require resolving either (#885). Both leave and the run is done."""
    w, wk, m, e, _ = _untyped(leerie, tmp_path, monkeypatch)
    wk.rejudge = _answers(("defect-0", "incorrect", FIXED_BOTH[0]),
                          ("defect-1", "incorrect", FIXED_BOTH[1]))
    wk.resolve = "no"
    out, reasons, calls = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and reasons == []
    lines = _defect_log_lines(capsys)
    assert len(lines) == 2
    assert all(" left — set aside as `incorrect`, and the code that ships "
               "no longer has it (intent-defect-" in ln for ln in lines), lines
    # Two claims, three draws each (#1032).
    assert sum(c["schema_key"] == "intent_resolver" for c in calls) == 6
    # The round was shown both as location-less rows.
    [call] = [c for c in calls if c["sid"] == "final-conformer-shipped"]
    rows = _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")
    assert [(r["defect_id"], r["file"]) for r in rows] == [
        ("defect-0", ""), ("defect-1", "")]


def test_803_a_verified_quote_is_still_adjudicated(
        leerie, tmp_path, monkeypatch, capsys):
    """A quote found in the tree proves only that the line exists (#885): the
    resolver, asked, decides the code that ships still has both (#962), and
    both stay, logged as answered and decided so."""
    w, wk, m, e, standing = _untyped(leerie, tmp_path, monkeypatch)
    wk.rejudge = _answers(("defect-0", "incorrect", FIXED_BOTH[0]),
                          ("defect-1", "incorrect", FIXED_BOTH[1]))
    wk.resolve = "yes"
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert (w.st.data["conformance"]["_shipped"]["residual_defects"]
            == [leerie._residual_defect_row(d) for d in standing])
    [why] = reasons
    assert out == "unconverged" and why.startswith("2 solution defect(s)")
    assert "late results are dropped" in why and "empty list" in why
    lines = _defect_log_lines(capsys)
    assert len(lines) == 2 and all(
        " stays — answered `incorrect`, and the code that ships still has it "
        "(intent-defect-" in ln for ln in lines), lines


def test_a_quote_absent_from_the_shipped_tree_is_still_adjudicated(
        leerie, tmp_path, monkeypatch, capsys):
    """An `incorrect` whose quote is in no file of the tree that ships is
    still the claim "the code does not have this defect", asked of the
    resolver reading that tree (#972): the quote is the fixer's pointer,
    never the gate in front of the question. Decided `yes`, it stays, logged
    as decided; until #972 it stayed unasked, logged "its quote is not in any
    file of this tree"."""
    w, wk, m, e, standing = _untyped(leerie, tmp_path, monkeypatch)
    wk.rejudge = _answers(("defect-0", "incorrect", "export const nowhere"))
    wk.resolve = "yes"
    out, reasons, calls = _finalize_tail(leerie, w, wk, m, e)
    assert (w.st.data["conformance"]["_shipped"]["residual_defects"]
            == [leerie._residual_defect_row(d) for d in standing])
    assert out == "unconverged"
    asks = [c for c in calls if c["schema_key"] == "intent_resolver"]
    # Three draws of one claim about the code (#1032).
    assert len(asks) == 3
    ask = asks[0]
    assert "export const nowhere" in ask["prompt"]
    assert [ln for ln in _defect_log_lines(capsys)
            if ln.startswith("defect-0")] == [
        "defect-0 [bug] src/b.ts:1 stays — answered `incorrect`, and the "
        "code that ships still has it (" + ask["sid"].removeprefix(
            "intent-resolver-").rsplit("-s", 1)[0] + ")"]


def test_silence_keeps_it_and_a_disagreeing_holds_is_adjudicated(
        leerie, tmp_path, monkeypatch, capsys):
    """Silence is no evidence (a location-less defect has no code exit), and
    `incorrect` beside `holds` for the same id is two answers that disagree:
    the independent adjudication decides them (#979) — here `yes`, the code
    that ships still has it — and each stays, logged for what it is."""
    w, wk, m, e, standing = _untyped(leerie, tmp_path, monkeypatch)
    wk.rejudge = _answers(("defect-1", "incorrect", FIXED_BOTH[1]),
                          ("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           FIXED_BOTH[1]))
    wk.resolve = "yes"
    out, _, _ = _finalize_tail(leerie, w, wk, m, e)
    assert (w.st.data["conformance"]["_shipped"]["residual_defects"]
            == [leerie._residual_defect_row(d) for d in standing])
    assert out == "unconverged"
    [l0, l1] = _defect_log_lines(capsys)
    assert l0 == ("defect-0 [bug] src/b.ts:1 stays — not answered, and "
                  "nothing shows it does not hold on this tree")
    assert l1.startswith(
        "defect-1 [bug] src/b.ts:2 stays — answered `incorrect`, and the "
        "code that ships still has it (intent-defect-")


def test_the_note_says_where_a_location_less_answer_is_checked(leerie):
    """The note asks for the quote where the code checks it, and does not
    promise a location-less defect leaves unanswered."""
    note = leerie._format_standing_defects_note(
        [{"kind": "bug", "where": "late results", "concrete_case": "c",
          "why_ships_a_defect": "w"}])
    head = note.split("\n[", 1)[0]
    assert ("as `quote` the exact code of this tree, in any file, that "
            "shows it does not hold") in head
    assert "One with neither has no location but this tree: unanswered, " \
           "it stays." in head


def test_a_typed_defect_answered_incorrect_off_its_file_is_adjudicated(
        leerie, tmp_path, monkeypatch, capsys):
    """Not only a location-less defect: a defect with a `file`, its code
    unchanged there, answered `incorrect` with a quote that is not in that
    file is asked of the resolver too (#972), and its `no` takes it out —
    the fix may be anywhere in the tree that ships."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]])
    wk.rejudge = _answers(("defect-1", "incorrect", "export const nowhere"))
    wk.resolve = "no"
    out, reasons, calls = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and reasons == []
    # Three draws of one claim about the code (#1032).
    assert sum(c["schema_key"] == "intent_resolver" for c in calls) == 3
    [line] = [ln for ln in _defect_log_lines(capsys)
              if ln.startswith("defect-1")]
    assert line.startswith(
        "defect-1 [bug] src/b.ts:2 left — set aside as `incorrect`, and the "
        "code that ships no longer has it (intent-defect-"), line
