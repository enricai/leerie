"""The review of the tree that ships is never scoped out by a met item (DESIGN
§9 *The final conformance's verdict is of the tree that ships*; #495).

The met-item scope exists for the FIRST review's findings (`pr-<k>`): made on
an earlier tree, one on an item the re-drive has since met is a stale veto
(bench F2). A finding the review of the tree that ships makes (`prs-<k>`) is
of that very tree, so it is always shown; and the re-decision, which may ask
no new question, counts a set-aside of it that no settled verdict answers as
an unresolved defect, never as `done`.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(its own judgment of the defects held off, `H._redrive_judged_after`),
`_stop_for_intent_questions`, `_redecide_final_defects`,
`_run_shipping_pr_review`, `_decide_outcome` on the real `World` (real git,
State, run repository); only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio

import tests.test_defect_standing_from_shipped_tree as H
from tests.test_delivery_redrive import World
from tests.test_run_final_conformance import _clean_result

ITEMS = ["b handles late results", "b handles an empty list"]
NEW_ON_0 = {**H.NEW, "item_id": "0"}


def _met_world(leerie, tmp_path, monkeypatch, shipped: list[dict]):
    """The first review flags LATE and EMPTY; a later step fixes both and
    adds NEW's line; the pass and the re-drive run; an unrelated commit moves
    the tree; final detection calls every item met there. The review of the
    tree that ships returns `shipped`."""
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS)
    w.st.data["task"] = "make b handle late and empty results"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = H.Workers(leerie, monkeypatch)
    m = {t: "sonnet" for t in leerie.WORKER_TYPES}
    e = {t: None for t in leerie.WORKER_TYPES}
    H._commit(w, "src/b.ts", H.LATE["quote"] + "\n" + H.EMPTY["quote"] + "\n",
              "s2: b")
    wk.reviews.append([{**H.LATE, "item_id": "0"}, dict(H.EMPTY)])
    asyncio.run(leerie._run_pr_review(w.dir, w.st, w.caps, m, e))
    H._commit(w, "src/b.ts", "\n".join(H.FIXED_BOTH + [H.NEW["quote"]]) + "\n",
              "later step")
    H._restamp(w)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e))
    H._redrive_judged_after(leerie, monkeypatch, w, m, e)
    H._commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    H._restamp(w)
    w.st.data["delivery_gate"]["unmet_final"] = []
    w.st.save()
    wk.reviews.append(shipped)
    return w, wk, m, e


def _shown(call) -> list[str]:
    return [s["finding_id"]
            for s in H._section(call["prompt"], "ADVISORY WHOLE-PR REVIEW")]


def _shown_only(cwd, prompt):
    """A re-judge that reports each review finding it is shown whose code is
    in the checkout, and nothing else."""
    text = (cwd / "src/b.ts").read_text()
    return _clean_result(solution_defects=[
        H._reported(f) for f in H._section(prompt, "ADVISORY WHOLE-PR REVIEW")
        if f["quote"] in text])


def test_a_shipped_only_finding_on_a_met_item_is_shown_and_counted(
        leerie, tmp_path, monkeypatch):
    """Bar 3 on a met item (judge 535 P1b): the shipped review's finding on
    item 0, which final detection calls met, is shown and counted, while the
    first review's finding on that same met item stays scoped out (bench
    F2) in the very same round."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _shown_only
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    assert [c["schema_key"] for c in new] == ["pr_reviewer", "conformer"]
    [(fid, f)] = leerie._shipped_review_new_findings(w.st)
    assert fid == "prs-0" and f["item_known"] and f["item_id_norm"] == "0"
    # pr-0 (LATE, item 0, an earlier tree's finding) is scoped out; pr-1
    # (EMPTY, item-less) and prs-0 (the shipped tree's, item 0) are shown.
    assert _shown(new[1]) == ["pr-1", "prs-0"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    assert "found on the shipped tree" in why
    assert "late results" not in why and "empty list" not in why


def test_an_unsettled_set_aside_of_a_shipped_only_finding_is_a_defect(
        leerie, tmp_path, monkeypatch):
    """The re-decision may ask nothing; a set-aside of the shipped review's
    finding on a met item that no settled verdict answers is unresolved: an
    unfixed `set_aside_unsettled` defect, never `done`, and no question."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])

    def aside(cwd, prompt):
        return _clean_result(solution_defects=[], set_aside=[
            {"finding_id": "prs-0", "reason_kind": "larger_change",
             "quote": "found on the shipped tree"}])
    wk.rejudge = aside
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    assert [c["schema_key"] for c in new] == ["pr_reviewer", "conformer"]
    assert not any(k.endswith("prs-0")
                   for k in w.st.data.get("intent_questions") or {})
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [(r["kind"], r["where"]) for r in rows] == [
        (leerie.SET_ASIDE_UNSETTLED_KIND, "src/b.ts:3-3")]
    assert rows[0]["concrete_case"] == "[prs-0] found on the shipped tree"
    assert "larger_change" in rows[0]["why_ships_a_defect"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    assert why.startswith("1 solution defect(s) on the tree that ships")
    assert "[set_aside_unsettled] src/b.ts:3-3" in why


def test_the_note_says_what_happens_to_an_unanswered_defect(
        leerie, tmp_path, monkeypatch):
    """The note the round is shown matches the code: an unanswered defect
    whose code is gone from the tree leaves (here, both handed defects of
    #495, a silent re-judge), and the note says so and asks for an answer to
    every one, instead of promising that an unanswered one always stays."""
    w, wk, m, e = H._run(leerie, tmp_path, monkeypatch, lines=H.FIXED_BOTH)
    wk.rejudge = H._silent
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    [call] = [c for c in new if c["schema_key"] == "conformer"]
    note = call["prompt"][call["prompt"].index("UNFIXED SOLUTION DEFECTS"):]
    note = note[:note.index("\n[")]
    assert "Answer every one explicitly." in note
    assert "once that code has changed, an unanswered one leaves" in note
    assert "One you leave unanswered stays a defect." not in note
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_scoped_out_findings_take_no_place_from_the_shipped_reviews(
        leerie, tmp_path, monkeypatch):
    """The scope is applied before the bound on shown findings: the first
    review leaves `_PR_REVIEW_SHOWN` verified findings on item 0, which
    final detection calls met. Scoped out, they take no place, so the
    shipped review's finding on that item is still shown and counted
    rather than dropped unseen."""
    n = leerie._PR_REVIEW_SHOWN
    bugs = [f"export const x{i} = {i}; // BUG_{i}" for i in range(n)]
    first = [{"item_id": "0", "kind": "bug", "path": "src/b.ts",
              "line_start": i + 1, "line_end": i + 1, "quote": q,
              "item_span_quote": None, "explanation": f"bug number {i}"}
             for i, q in enumerate(bugs)]
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS)
    w.st.data["task"] = "make b handle late and empty results"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = H.Workers(leerie, monkeypatch)
    m = {t: "sonnet" for t in leerie.WORKER_TYPES}
    e = {t: None for t in leerie.WORKER_TYPES}
    H._commit(w, "src/b.ts", "\n".join(bugs) + "\n", "s2: b")
    wk.reviews.append([dict(f) for f in first])
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, m, e))["n_verified"] == n
    H._commit(w, "src/b.ts",
              "\n".join([f"export const x{i} = {i};" for i in range(n)]
                        + [H.NEW["quote"]]) + "\n", "later step")
    H._restamp(w)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e))
    H._redrive_judged_after(leerie, monkeypatch, w, m, e)
    H._commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    H._restamp(w)
    w.st.data["delivery_gate"]["unmet_final"] = []
    w.st.save()
    wk.reviews.append([{**H.NEW, "item_id": "0",
                        "line_start": n + 1, "line_end": n + 1}])
    wk.rejudge = _shown_only
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    assert [c["schema_key"] for c in new] == ["pr_reviewer", "conformer"]
    assert _shown(new[1]) == ["prs-0"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    assert "found on the shipped tree" in why and "bug number" not in why
