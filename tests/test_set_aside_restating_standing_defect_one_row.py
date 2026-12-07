"""One finding, one row: a set-aside the shipping-tree re-decision links to a
standing defect is decided on that defect and adds no row of its own (DESIGN
§9 *One finding, one decision*; #789).

#789: the round sets aside a finding of the review of the tree that ships
(`prs-<k>`) that restates a standing solution defect. Its question decided
`yes` (the task requires it) appended a `set_aside_refused` row in the
finding's own words — a new re-drive key — beside the standing defect, which
stayed too; an open question appended a `set_aside_unsettled` row beside it;
the operator's later `yes` appended a refused row beside it. One unattended
run's standing set went 8 -> 10 on one re-decision that way. A finding
restated at shifted lines churned instead: the standing defect left by the
code exit (its review quote gone from the old lines) and the refused row, in
new words, took its place under a new key. The rule: the round's typed link
(`set_aside` `defect-<j>`, `reason_kind` `restated`, `quote` the finding's
id; #785) makes the standing defect that finding's one row, whatever its
question's state short of `no`.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_adjudicate_set_asides`,
`_apply_shipped_set_aside_answers` on real git, State and run repository;
only `claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness, via tests/test_standing_defect_same_finding_settled.py).
"""
from __future__ import annotations

from tests.test_defect_standing_from_shipped_tree import (
    FIXED_BOTH, _commit, _restamp, _run)
from tests.test_standing_defect_same_finding_settled import (
    ITEM, SHIPPED, _kinds, _redecide, _round, _world)


def _linked(leerie, j: int):
    return _round((f"defect-{j}", leerie.STANDING_DEFECT_RESTATED, "prs-0"))


def _row(leerie, d: dict) -> dict:
    return leerie._residual_defect_row(d)


def test_a_resolvers_yes_adds_no_second_row(leerie, tmp_path, monkeypatch):
    """#789 itself: linked, the resolver decides yes — the standing defect is
    the one row, its key unchanged; the question is still recorded driven."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert ([leerie._solution_defect_key(r) for r in rec["residual_defects"]]
            == [leerie._solution_defect_key(standing)])
    [qid] = [q for q, v in w.st.data["intent_questions"].items()
             if (v.get("context") or {}).get("shipping_tree")]
    assert w.st.data["intent_questions"][qid].get("driven") is True
    assert rec["open_set_asides"] == []


def test_a_finding_restated_at_shifted_lines_keeps_the_standing_row(
        leerie, tmp_path, monkeypatch):
    """The churn: the shipped review reports the finding at other lines, and
    the standing defect's own review quote is gone from its lines. Linked and
    decided yes, the standing defect stays — never swapped for a refused row
    in new words, and never lost."""
    moved = "export const e = 0; // reworded, still crashes"
    w, wk, m, e = _run(
        leerie, tmp_path, monkeypatch,
        lines=[FIXED_BOTH[0], "// a", "// b", "// c", moved],
        shipped_review=[dict(SHIPPED, quote=moved, line_start=5,
                             line_end=5)])
    w.st.data["required_items"] = [ITEM]
    w.st.save()
    fin = w.st.data["conformance"]["_final"]["residual_defects"]
    [j] = [i for i, d in enumerate(fin) if d.get("line") == 2]
    wk.rejudge = _linked(leerie, j)
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, fin[j])]


def test_open_then_the_operators_yes_adds_no_row(
        leerie, tmp_path, monkeypatch):
    """Open: the standing defect holds the outcome alone (no unsettled row);
    the operator's yes at the stop adds nothing beside it."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    assert o["row"] is None
    assert o["restated"] == [leerie._solution_defect_key(standing)]
    assert rec["residual_defects"] == [_row(leerie, standing)]
    w.st.data.setdefault("answers", {})[o["qid"]] = "yes"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert rec["open_set_asides"] == []
    assert w.st.data["intent_questions"][o["qid"]].get("driven") is True
    out = leerie._decide_outcome(w.st, any_commits=True)
    assert out != "done"


def test_restated_again_on_a_later_tree_the_set_does_not_grow(
        leerie, tmp_path, monkeypatch):
    """Convergence: two re-decisions, each restating the same standing defect
    and decided yes — the standing set stays one row, the same key."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = "yes"
    first = _redecide(leerie, w, m, e)["residual_defects"]
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([dict(SHIPPED)])
    # The standing set is now the last record's: `defect-0`.
    wk.rejudge = _linked(leerie, 0)
    second = _redecide(leerie, w, m, e)["residual_defects"]
    assert first == second == [_row(leerie, standing)]


def test_unlinked_the_refused_set_aside_is_still_its_own_row(
        leerie, tmp_path, monkeypatch):
    """The control: the same finding and the same yes, but the round does not
    link the standing defect — the refused set-aside is a row of its own, as
    before (the note's to prevent, never a comparison of words)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round()
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert _kinds(rec["residual_defects"]) == [
        ("bug", "src/b.ts:2"), ("set_aside_refused", "src/b.ts:2-2")]
    assert _row(leerie, standing) in rec["residual_defects"]
