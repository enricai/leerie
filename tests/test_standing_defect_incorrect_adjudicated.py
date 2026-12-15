"""An `incorrect` answer to a standing defect is adjudicated, as the same
claim about a shown finding is (DESIGN §9 *One claim, one decision*; #885).

#885: the shipping-tree re-decision's round answered a standing defect
`incorrect`, quoting a line that is in the shipped file, and the defect left
on that alone — the final fixer's own word plus the presence of the line it
cited. The same claim about a shown review finding goes to the intent
resolver. A tree later, the same finding came back in scope as `pr-<k>`, the
resolver ruled the task requires it, and with no standing defect left to link
it to it became a new row (6 → 9). The rule: a verified `incorrect` answer to
a standing defect is the set-aside question, asked of the resolver; the
defect leaves only on its `no`, and the decision is recorded against the
defect's key and the code it is about.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(held off its own judgment), `_redecide_final_defects`,
`_apply_shipped_set_aside_answers`, `_decide_outcome`. Real git, State and
run repository; only `claude_p` is stubbed
(tests/test_defect_standing_from_shipped_tree.py's harness).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _commit, _restamp, _rewrite_empty_line, _run)
from tests.test_run_final_conformance import _clean_result

ITEM = "make b handle an empty list"
# A line that IS in the shipped file but does not answer the EMPTY defect —
# the shape of #885's quote: present, cited, and beside the point.
BESIDE = FIXED_BOTH[0]
# The review of the tree that ships reports EMPTY again, in other words, on
# required item 0: the same finding arriving as `prs-0`.
SHIPPED = {"item_id": "0", "kind": "bug", "path": "src/b.ts", "line_start": 2,
           "line_end": 2, "quote": EMPTY["quote"],
           "item_span_quote": "an empty list",
           "explanation": "the shipped review: an empty list still crashes"}


def _incorrect(quote: str = BESIDE, *also: dict):
    """A re-decision round that answers the EMPTY standing defect
    (`defect-1`) `incorrect`, quoting `quote`, and reports nothing new."""
    def r(cwd: Path, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": "defect-1", "reason_kind": "incorrect",
             "quote": quote}, *also])
    return r


def _world(leerie, tmp_path, monkeypatch, shipped_review=None):
    """The pass leaves LATE (fixed since: it leaves by its code exit) and
    EMPTY (still in the code: it stands, as `defect-1`)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[BESIDE, EMPTY["quote"]],
                       shipped_review=shipped_review or [])
    w.st.data["required_items"] = [ITEM]
    w.st.save()
    [standing] = [d for d in
                  w.st.data["conformance"]["_final"]["residual_defects"]
                  if d["line"] == 2]
    assert BESIDE in (w.staging / "src/b.ts").read_text()
    return w, wk, m, e, standing


def _redecide(leerie, w, m, e) -> dict:
    """`_run_phases`' order after the last step that commits: the existing
    tests' base forms on the tree that ships (the final pass took its own
    record of an earlier tree, #1083), then the re-decision."""
    asyncio.run(leerie._check_existing_behaviour(w.dir, w.st, w.caps, m, e))
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m, e))
    return w.st.data["conformance"]["_shipped"]


def _resolver_calls(wk) -> list[dict]:
    return [c for c in wk.calls if c["schema_key"] == "intent_resolver"]


def _outcome(leerie, w) -> tuple[str, list[str]]:
    out = leerie._decide_outcome(w.st, any_commits=True)
    return out, [r for r in w.st.data.get("outcome_reasons") or []
                 if "solution defect" in r]


def test_885_a_quote_present_in_the_file_does_not_clear_it_on_its_own(
        leerie, tmp_path, monkeypatch):
    """#885 itself: the fixer's quote is in the shipped file, and the
    resolver, asked, rules the task requires resolving the defect. It stays,
    its own row with its words and key, and the run is not `done`. On main it
    left on the quote alone and the resolver was never asked."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect()
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    calls = _resolver_calls(wk)
    # Three draws of one claim about the code (#1032).
    assert len(calls) == 3
    call = calls[0]
    # The resolver is asked the set-aside question of the defect's words and
    # the fixer's quote.
    q = call["prompt"]
    assert standing["concrete_case"] in q and BESIDE in q
    assert "setting this finding aside as `incorrect`" in q
    qid = leerie._standing_defect_qid(
        standing, leerie._standing_defect_incorrect_claim(
            w.st, 1, standing, rec["result"], {},
            leerie._shipping_commit(w.st))[1])
    assert sorted(c["sid"] for c in calls) == [
        f"intent-resolver-{qid}-s{n}" for n in range(3)]
    assert leerie._intent_decision(w.st, qid) == "yes"
    assert rec["open_set_asides"] == []
    out, reasons = _outcome(leerie, w)
    assert out != "done" and len(reasons) == 1, reasons


def test_the_resolvers_no_takes_it_out(leerie, tmp_path, monkeypatch):
    """The same answer, decided `no` (the task does not require resolving
    it): the defect leaves, and the run can end `done`."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect()
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []
    # Three draws of one claim about the code (#1032).
    assert len(_resolver_calls(wk)) == 3
    out, reasons = _outcome(leerie, w)
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_an_open_question_keeps_it_and_the_operators_answer_applies(
        leerie, tmp_path, monkeypatch):
    """The resolver leaves it open: the defect stays (never a `done` on an
    unadjudicated claim), its question is listed open so the stop asks it,
    and the operator's `no` takes exactly that row out."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    key = leerie._solution_defect_key(standing)
    wk.rejudge = _incorrect()
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    row = leerie._residual_defect_row(standing)
    assert rec["residual_defects"] == [row]
    [o] = rec["open_set_asides"]
    assert o["qid"].startswith("intent-defect-")
    # The defect is the row: the operator's `no` takes it out by its key, a
    # `yes` adds nothing beside it.
    assert o["row"] is None and o["restated"] == [key] and o["same_as"] == [key]
    # The stop asks it: it is not a stale shipping-tree question.
    assert [p["id"] for p in leerie._intent_open_questions(w.st)] == [o["qid"]]
    w.st.data.setdefault("answers", {})[o["qid"]] = "no"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == [] and rec["open_set_asides"] == []
    out, reasons = _outcome(leerie, w)
    assert reasons == [] and out == "done"


def test_the_operators_yes_keeps_it_as_its_one_row(
        leerie, tmp_path, monkeypatch):
    """Open, then answered `yes`: the standing defect stays as it was, and no
    refused set-aside row is added beside it."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect()
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    w.st.data.setdefault("answers", {})[o["qid"]] = "yes"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    assert rec["open_set_asides"] == []


def test_the_decision_is_reused_on_the_same_tree_and_asked_again_on_new(
        leerie, tmp_path, monkeypatch):
    """Recorded against the defect's key and the code it is about, the tree
    that ships (#972): the same tree reads the decision and asks nothing;
    once the tree changes in ANY file — the defect's own file untouched — it
    is asked again, since the fix may be in that other file, so a `yes`
    never pins a defect the code has since lost."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect()
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    # Three draws of one claim about the code (#1032).
    assert len(_resolver_calls(wk)) == 3
    claim = leerie._standing_defect_incorrect_claim(
        w.st, 1, standing, rec["result"], {}, leerie._shipping_commit(w.st))
    assert claim[1] == f"tree:{leerie._shipping_tree(w.st)}"
    first = leerie._standing_defect_qid(standing, claim[1])
    assert leerie._intent_decision(w.st, first) == "yes"
    # Another file changes, src/b.ts byte-identical: asked again.
    before = (w.staging / "src/b.ts").read_text()
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    assert (w.staging / "src/b.ts").read_text() == before
    wk.reviews.append([])
    # The standing set is now the last record's: EMPTY alone, `defect-0`.
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "defect-0", "reason_kind": "incorrect",
         "quote": "export const c = 1;"}])
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    # Two claims, three draws each (#1032).
    assert len(_resolver_calls(wk)) == 6
    assert rec["residual_defects"] == []


def test_885_shape_the_same_finding_later_is_one_row_not_a_new_one(
        leerie, tmp_path, monkeypatch):
    """#885's sequence: answered `incorrect` with a quote present, decided
    `yes`, so the defect stays standing; on the next tree the same finding
    comes back as `prs-0`, set aside `incorrect` too, decided `yes`. It is
    linked to the standing defect and adds no row: the count holds at one,
    where on main the defect left and the finding became a second row."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect()
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    # The line is rewritten, its defect kept, so the next review's finding
    # on it is read afresh, not the first one's re-read (#1148).
    _rewrite_empty_line(w)
    wk.reviews.append([dict(SHIPPED)])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "prs-0", "reason_kind": "incorrect",
         "quote": "export const e = 0;"},
        {"finding_id": "defect-0", "reason_kind": "incorrect",
         "quote": "export const e = 0;"}])
    wk.same = {"prs-0": "defect-0"}
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    assert rec["restatements"] == {"prs-0": "defect-0"}
