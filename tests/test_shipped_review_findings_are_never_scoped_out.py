"""The review of the tree that ships is never scoped out by a met item (DESIGN
§9 *The final conformance's verdict is of the tree that ships*; #495).

The met-item scope exists for the FIRST review's findings (`pr-<k>`): made on
an earlier tree, one on an item the re-drive has since met is a stale veto
(bench F2). A finding the review of the tree that ships makes (`prs-<k>`) is
of that very tree, so it is always shown. A set-aside of it can have no
settled verdict, so the re-decision asks the resolver, as the pass asks it
(#638); only a question the resolver leaves open waits for the operator, at
the stop after the re-decision, and is an unresolved defect until answered,
never `done`.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(its own judgment of the defects held off, `H._redrive_judged_after`),
`_stop_for_intent_questions`, `_redecide_final_defects` (its resolver through
the real `_settle_intent_question`), `_apply_shipped_set_aside_answers`,
`_run_shipping_pr_review`, `_decide_outcome` on the real `World` (real git,
State, run repository); only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import json

import pytest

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
    wk.pass_reports = [H.LATE, H.EMPTY]      # the pass reports both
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
    # The round reports the finding in its own words and leaves `prs-0`
    # unanswered by id: the judge finds them one defect, so the reported
    # row is its one row and the silence is asked nothing (#1381).
    wk.same = {"prs-0": "reported-0"}
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    # Its rows are asked whether they are a standing defect first
    # (DESIGN §9 *Every row a re-decision adds is asked first*).
    assert [c["schema_key"] for c in new] == [
        "pr_reviewer", "conformer", "restatement_judge"]
    [(fid, f)] = leerie._shipped_review_new_findings(w.st)
    assert fid == "prs-0" and f["item_known"] and f["item_id_norm"] == "0"
    # pr-0 (LATE, item 0, an earlier tree's finding) is scoped out; pr-1
    # (EMPTY, item-less), whose quote the later step removed, is not a
    # finding of the tree that ships (#1064); prs-0 (the shipped tree's,
    # item 0) is shown.
    assert _shown(new[1]) == ["prs-0"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    assert "found on the shipped tree" in why
    assert "late results" not in why and "empty list" not in why


def _aside_prs0(reason: str = "deliberate"):
    def aside(cwd, prompt):
        return _clean_result(solution_defects=[], set_aside=[
            {"finding_id": "prs-0", "reason_kind": reason,
             "quote": "found on the shipped tree"}])
    return aside


def _shipped_question(leerie, w) -> tuple[str, dict]:
    [(qid, q)] = [(k, v) for k, v in
                  (w.st.data.get("intent_questions") or {}).items()
                  if (v.get("context") or {}).get("shipping_tree")]
    return qid, q


def test_a_set_aside_of_a_shipped_only_finding_is_asked_of_the_resolver(
        leerie, tmp_path, monkeypatch):
    """#638: a set-aside of the shipped review's finding (`prs-0`, on a met
    item) has no settled verdict by construction, so the re-decision asks
    the resolver, as the pass asks it. Its `no` lets the set-aside stand:
    nothing is left on the tree that ships and the run is `done` — where it
    ended `unconverged` on `set_aside_unsettled` before."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _aside_prs0("deliberate")
    wk.resolve = "no"
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    # Its rows are asked whether they are a standing defect first
    # (DESIGN §9 *Every row a re-decision adds is asked first*).
    assert [c["schema_key"] for c in new] == [
        "pr_reviewer", "conformer", "restatement_judge", "intent_resolver"]
    qid, q = _shipped_question(leerie, w)
    assert qid.startswith("intent-finding-shipped-")
    assert q["source"] == "set_aside"
    assert q["context"]["finding"]["finding_id"] == "prs-0"
    assert q["context"]["reason_kind"] == "deliberate"
    # The resolver was asked THIS question, of the shipped review's finding.
    assert "found on the shipped tree" in new[3]["prompt"]
    assert "`deliberate`" in new[3]["prompt"]
    assert leerie._intent_decided_by(w.st, qid) == "resolver"
    assert leerie._intent_decision(w.st, qid) == "no"
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == []
    assert rec["open_set_asides"] == []
    assert reasons == []
    assert out == "done", w.st.data["outcome_reasons"]


def test_a_set_aside_the_resolver_says_the_task_requires_is_refused(
        leerie, tmp_path, monkeypatch):
    """The resolver's `yes` refuses the set-aside, as in the pass: an
    unfixed `set_aside_refused` defect of the tree that ships, `driven`."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _aside_prs0("larger_change")
    wk.resolve = "yes"
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    qid, q = _shipped_question(leerie, w)
    assert q.get("driven") is True
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [(r["kind"], r["where"]) for r in rows] == [
        (leerie.SET_ASIDE_REFUSED_KIND, "src/b.ts:3-3")]
    assert rows[0]["concrete_case"] == "[prs-0] found on the shipped tree"
    assert qid in rows[0]["why_ships_a_defect"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    # Named where its code is on the tree that ships, one line, with the
    # words it was found with (#1481).
    assert ("[set_aside_refused] src/b.ts:3 (where it was found: "
            "src/b.ts:3-3): [prs-0]") in why


def test_one_the_resolver_leaves_open_waits_for_the_operator(
        leerie, tmp_path, monkeypatch):
    """Only what the resolver leaves open is asked of the operator: at the
    stop after the re-decision (unattended, `EXIT_NEEDS_ANSWERS` with that
    question pending), with an unsettled defect standing meanwhile; the
    answer is applied to the re-decision's record — `no` lets the
    set-aside stand (`done`), and nothing is asked again."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _aside_prs0("deliberate")
    wk.resolve = None
    with pytest.raises(SystemExit) as ex:
        H._finalize_tail(leerie, w, wk, m, e)
    assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
    qid, _q = _shipped_question(leerie, w)
    pending = json.loads(
        (w.st.path.parent / "pending-questions.json").read_text())
    assert [p["id"] for p in pending["questions"]] == [qid]
    rec = w.st.data["conformance"]["_shipped"]
    assert [r["kind"] for r in rec["residual_defects"]] == [
        leerie.SET_ASIDE_UNSETTLED_KIND]
    assert [o["qid"] for o in rec["open_set_asides"]] == [qid]
    # `resume --answers`: the operator says the task does not require it.
    w.st.data.setdefault("answers", {})[qid] = "no"
    w.st.save()
    n = len(wk.calls)
    out, reasons, _ = H._finalize_tail(leerie, w, wk, m, e)
    assert "intent_resolver" not in [c["schema_key"] for c in wk.calls[n:]]
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == [] and rec["open_set_asides"] == []
    assert out == "done" and reasons == [], w.st.data["outcome_reasons"]


def test_a_question_a_later_redecision_no_longer_has_is_not_asked(
        leerie, tmp_path, monkeypatch):
    """A re-decision inside the re-drive leaves a question open; the re-drive
    then fixes that code, and the next re-decision no longer sets the
    finding aside. Its question is stale: the stop does not ask it (an
    unattended run does not exit over it), the outcome is `done`, and the PR
    lists it as not asked rather than open."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _aside_prs0("deliberate")
    with pytest.raises(SystemExit):
        H._finalize_tail(leerie, w, wk, m, e)
    qid, _q = _shipped_question(leerie, w)
    # The re-drive fixes the line; its next judgment of the defects runs on
    # that tree, whose review finds nothing, and the round is silent.
    H._commit(w, "src/b.ts", "\n".join(H.FIXED_BOTH) + "\n", "re-drive: fix")
    H._restamp(w)
    wk.reviews.append([])
    wk.rejudge = lambda cwd, prompt: _clean_result()
    rec = asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps,
                                                     m, e))
    assert rec["residual_defects"] == [] and rec["open_set_asides"] == []
    assert leerie._intent_decision(w.st, qid) is None
    assert leerie._intent_open_questions(w.st) == []
    out, reasons, _ = H._finalize_tail(leerie, w, wk, m, e)
    assert out == "done" and reasons == [], w.st.data["outcome_reasons"]
    [line] = [ln for ln in leerie._pr_intent_lines(w.st.data) if qid in ln]
    assert line.endswith("**not asked** — the tree that ships no longer has "
                         "that set-aside")


def test_an_operators_yes_refuses_it_on_the_record(leerie, tmp_path,
                                                    monkeypatch):
    """The operator's `yes` to a question the resolver left open replaces
    the unsettled defect with the refused set-aside, not both."""
    w, wk, m, e = _met_world(leerie, tmp_path, monkeypatch, [dict(NEW_ON_0)])
    wk.rejudge = _aside_prs0("deliberate")
    with pytest.raises(SystemExit):
        H._finalize_tail(leerie, w, wk, m, e)
    qid, _q = _shipped_question(leerie, w)
    w.st.data["answers"][qid] = "yes"
    w.st.save()
    # A resume passes the pass's own apply first: the re-decision's
    # question is that record's, so the pass's record is not handed it.
    fin_before = list(w.st.data["conformance"]["_final"].get(
        "residual_defects") or [])
    asyncio.run(leerie._apply_set_aside_answers(w.st, w.caps, m, e))
    assert (w.st.data["conformance"]["_final"].get("residual_defects")
            or []) == fin_before
    assert not w.st.data["intent_questions"][qid].get("driven")
    leerie._apply_shipped_set_aside_answers(w.st)
    leerie._apply_shipped_set_aside_answers(w.st)        # idempotent
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [(r["kind"], r["where"]) for r in rows] == [
        (leerie.SET_ASIDE_REFUSED_KIND, "src/b.ts:3-3")]
    assert "the user answered that the task requires it" in rows[0][
        "why_ships_a_defect"]
    assert w.st.data["intent_questions"][qid]["driven"] is True
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"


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
    # The round reports the finding in its own words and leaves `prs-0`
    # unanswered by id: the judge finds them one defect, so the reported
    # row is its one row and the silence is asked nothing (#1381).
    wk.same = {"prs-0": "reported-0"}
    out, reasons, new = H._finalize_tail(leerie, w, wk, m, e)
    # Its rows are asked whether they are a standing defect first
    # (DESIGN §9 *Every row a re-decision adds is asked first*).
    assert [c["schema_key"] for c in new] == [
        "pr_reviewer", "conformer", "restatement_judge"]
    assert _shown(new[1]) == ["prs-0"]
    assert out == "unconverged", w.st.data["outcome_reasons"]
    [why] = reasons
    assert "found on the shipped tree" in why and "bug number" not in why
