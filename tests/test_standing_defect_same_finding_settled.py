"""One finding, one decision: a standing defect the same as a set-aside
finding leaves with the decision that the task does not require resolving
that finding (DESIGN §9 *One finding, one decision*; #785).

#785: an earlier final-conformance pass recorded a standing solution defect;
the review of the tree that ships reported the same finding again (`prs-<k>`),
the round set it aside, and the shipping-tree re-decision asked whether the
task requires resolving it. The operator answered no. That answer settled
only the set-aside: the standing defect, a separate record with its own
re-drive key, stayed — "not answered, and nothing shows it does not hold" —
and was handed to the re-drive again, round after round. The rule: the round
links the standing defect to the finding by a typed answer (`set_aside`
`defect-<j>`, `reason_kind` `restated`, `quote` the finding's id), and a
decided `no` on that finding's set-aside takes the defect out too, never by
comparing the two records' words.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_apply_shipped_set_aside_answers` and
`_decide_outcome` on real git, State and run repository; only `claude_p` is
stubbed (tests/test_defect_standing_from_shipped_tree.py's harness).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _commit, _restamp, _run)
from tests.test_run_final_conformance import _clean_result

ITEM = "make b handle an empty list"
# The review of the tree that ships reports the standing EMPTY defect again,
# on required item 0, in other words — so it is a new finding (`prs-0`).
SHIPPED = {"item_id": "0", "kind": "bug", "path": "src/b.ts", "line_start": 2,
           "line_end": 2, "quote": EMPTY["quote"],
           "item_span_quote": "an empty list",
           "explanation": "the shipped review: an empty list still crashes"}


def _round(*extra: tuple[str, str, str]):
    """A re-decision round that sets `prs-0` aside as `incorrect` and answers
    standing defects by id: `(finding_id, reason_kind, quote)`."""
    def r(cwd: Path, prompt: str) -> dict:
        assert "prs-0" in prompt
        return _clean_result(set_aside=[
            {"finding_id": "prs-0", "reason_kind": "incorrect",
             "quote": "export const e = 0;"},
            *({"finding_id": f, "reason_kind": k, "quote": q}
              for f, k, q in extra)])
    return r


def _world(leerie, tmp_path, monkeypatch):
    """The pass leaves LATE (fixed since: it leaves) and EMPTY (still in the
    code: it stands, as `defect-1`); the review of the tree that ships
    reports EMPTY again on required item 0."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]],
                       shipped_review=[dict(SHIPPED)])
    w.st.data["required_items"] = [ITEM]
    w.st.save()
    [standing] = [d for d in
                  w.st.data["conformance"]["_final"]["residual_defects"]
                  if d["line"] == 2]
    return w, wk, m, e, standing


def _redecide(leerie, w, m, e) -> dict:
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m, e))
    return w.st.data["conformance"]["_shipped"]


def _asked(wk) -> int:
    return sum(c["schema_key"] == "intent_resolver" for c in wk.calls)


def _kinds(rows: list[dict]) -> list[tuple[str, str]]:
    return sorted((r["kind"], r["where"]) for r in rows)


def test_the_operators_no_takes_the_linked_standing_defect_out(
        leerie, tmp_path, monkeypatch):
    """#785 itself: the resolver leaves the set-aside's question open, the
    operator answers no at the stop, and the standing defect the round
    linked to that finding leaves with it — the run is no longer held, and
    nothing is handed to the re-drive again."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    key = leerie._solution_defect_key(standing)
    wk.rejudge = _round(("defect-1", leerie.STANDING_DEFECT_RESTATED,
                         "prs-0"))
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    # While open, the standing defect is that finding's one row (#789).
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    assert o["row"] is None
    w.st.data.setdefault("answers", {})[o["qid"]] = "no"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == []
    assert rec["open_set_asides"] == []
    # The open set-aside carried the standing defect's key to the stop.
    assert o.get("restated") == [key]
    out = leerie._decide_outcome(w.st, any_commits=True)
    reasons = [r for r in w.st.data.get("outcome_reasons") or []
               if "solution defect" in r]
    assert reasons == [] and out == "done"


def test_the_resolvers_no_takes_it_out_in_the_same_re_decision(
        leerie, tmp_path, monkeypatch):
    """Settled by the resolver in the round: the linked standing defect
    leaves in that same re-decision, whatever else the round answered it
    (`holds` too — a claim about the tree, not about the task)."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round(
        ("defect-1", leerie.STANDING_DEFECT_RESTATED, "prs-0"),
        ("defect-1", leerie.STANDING_DEFECT_HOLDS, ""))
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []
    assert rec["open_set_asides"] == []


def test_without_the_typed_link_the_same_decision_leaves_it_standing(
        leerie, tmp_path, monkeypatch):
    """The control: the same tree, the same finding, the same `no` — the round
    only does not link the defect. It stays, as on main: the link is the
    typed answer, never the records' words or location alone."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round()
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]


def test_a_yes_keeps_it_as_the_findings_one_row(
        leerie, tmp_path, monkeypatch):
    """Decided yes, the task requires it: the standing defect stays, and it
    is that finding's one row — no refused set-aside is added beside it
    (#789; tests/test_set_aside_restating_standing_defect_one_row.py)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round(("defect-1", leerie.STANDING_DEFECT_RESTATED,
                         "prs-0"))
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]


def test_a_later_reread_of_the_decided_finding_reopens_nothing(
        leerie, tmp_path, monkeypatch):
    """The operator answered no after a round that did not link the defect,
    so the defect stayed as its one row. A commit that leaves the finding's
    lines as they were moves the tree, and the next review reads those lines
    again: the review that raised them already judged them, so the re-read
    is no new finding (DESIGN §9 *A review made again on a later tree judges
    only code that changed*; #1148). It is not shown, nothing is asked
    again, and the defect set stays its one row. Before #1148 the re-read
    came back as a new `prs-0`, a fresh draw of a finding already decided."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round()
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    assert (o.get("restated") or []) == []
    w.st.data.setdefault("answers", {})[o["qid"]] = "no"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    assert (w.st.data["conformance"]["_shipped"]["residual_defects"]
            == [leerie._residual_defect_row(standing)])
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([dict(SHIPPED)])
    shown: list[str] = []

    def rejudge(cwd: Path, prompt: str) -> dict:
        shown.append(prompt)
        return _clean_result()
    wk.rejudge = rejudge
    n = _asked(wk)
    rec = _redecide(leerie, w, m, e)
    assert leerie._shipped_review_new_findings(w.st) == []
    [prompt] = shown
    assert "prs-0" not in prompt
    assert _asked(wk) == n
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]


def test_the_link_is_checked_on_typed_fields(leerie):
    """The restated answer links only a shown finding on a required item
    that the round set aside, at the defect's typed location: the same
    `file`, or for a defect with no file, the same item."""
    f = {"finding_id": "prs-0", "kind": "bug", "item": 0,
         "where": "src/b.ts:2-2", "file": "src/b.ts", "quote": "q",
         "text": "t"}
    aside = {"finding_id": "prs-0", "reason_kind": "incorrect", "quote": "q"}
    link = {"finding_id": "defect-0",
            "reason_kind": leerie.STANDING_DEFECT_RESTATED, "quote": "prs-0"}
    d = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts", "line": 2,
         "concrete_case": "c", "why_ships_a_defect": "w"}
    res = {"set_aside": [aside, link]}
    assert leerie._standing_defect_restates(res, 0, d, {"prs-0": f}) == [
        (f, aside)]
    # Another file: not the same finding.
    assert leerie._standing_defect_restates(
        res, 0, dict(d, file="src/a.ts"), {"prs-0": f}) == []
    # Not set aside in the round (fixed, or not answered): nothing decides.
    assert leerie._standing_defect_restates(
        {"set_aside": [link]}, 0, d, {"prs-0": f}) == []
    # A finding on no required item is no question.
    assert leerie._standing_defect_restates(
        res, 0, d, {"prs-0": dict(f, item=None)}) == []
    # Not a shown finding id.
    assert leerie._standing_defect_restates(
        {"set_aside": [aside, dict(link, quote="prs-9")]}, 0, d,
        {"prs-0": f}) == []
    # Another standing defect's answer.
    assert leerie._standing_defect_restates(res, 1, d, {"prs-0": f}) == []
    # Item-anchored defect: the item decides.
    di = {"kind": "unmet", "where": "required item 0", "item": 0,
          "concrete_case": "c", "why_ships_a_defect": "w"}
    assert leerie._standing_defect_restates(res, 0, di, {"prs-0": f}) == [
        (f, aside)]
    assert leerie._standing_defect_restates(
        res, 0, dict(di, item=1), {"prs-0": f}) == []


def test_the_note_asks_for_the_link_the_code_reads(leerie):
    """The note names, as the link, the value `_standing_defect_restates`
    reads, and the finding's id as its quote."""
    d = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts", "line": 2,
         "concrete_case": "an empty list crashes",
         "why_ships_a_defect": "reported"}
    head = leerie._format_standing_defects_note([d]).split("\n[", 1)[0]
    assert f"`reason_kind` `{leerie.STANDING_DEFECT_RESTATED}`" in head
    assert "that finding's `finding_id`" in head
