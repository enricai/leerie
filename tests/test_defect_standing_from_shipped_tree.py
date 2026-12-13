"""A defect's standing in the outcome comes from the tree that ships (DESIGN
§9 *The final conformance's verdict is of the tree that ships*; #495).

#495: the whole-PR review raised two defects, the final conformance left
them, the delivery re-drive's implementer reported both already fixed and
committed nothing, nothing judged them again, and the run ended
`unconverged` on two defects that were gone. The rule: a standing defect is
re-judged on the shipped tree whatever the round committed, together with
the shipped tree's own review findings, and leaves only on evidence about
that tree — never on a worker's report and never on silence alone.

Real path, in `_run_phases` order: `_run_pr_review` (an earlier tree), a
later commit, `_run_final_conformance`, `_run_delivery_redrive` (the
implementer reports "already fixed", commits nothing; its own judgment of
the defects held off, `_redrive_judged_after`), `_stop_for_intent_
questions`, `_redecide_final_defects`, `_run_shipping_pr_review`,
`_decide_outcome`. Real git, State and run repository; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_delivery_redrive import World, _git
from tests.test_run_final_conformance import _clean_result

LATE = {"item_id": None, "kind": "bug", "path": "src/b.ts", "line_start": 1,
        "line_end": 1, "quote": "export const b = 2; // LATE_DROPPED",
        "item_span_quote": None, "explanation": "late results are dropped"}
EMPTY = {"item_id": None, "kind": "bug", "path": "src/b.ts", "line_start": 2,
         "line_end": 2, "quote": "export const e = 0; // EMPTY_CRASH",
         "item_span_quote": None, "explanation": "an empty list crashes"}
# What the first review's draft of a line carries beyond the finding's quote.
DRAFT = "/* first draft */"
NEW = {"item_id": None, "kind": "bug", "path": "src/b.ts", "line_start": 3,
       "line_end": 3, "quote": "export const n = -1; // OFF_BY_ONE",
       "item_span_quote": None, "explanation": "found on the shipped tree"}


def _commit(w, rel: str, text: str, msg: str) -> None:
    p = w.staging / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    _git(w.staging, "add", "-A")
    _git(w.staging, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
         "-qm", msg)


def _section(prompt: str, head: str) -> list[dict]:
    if head not in prompt:
        return []
    rest = prompt[prompt.index(head):]
    arr, _ = json.JSONDecoder().raw_decode(rest[rest.index("\n[") + 1:])
    return arr


def restatement_reply(prompt: str,
                      same: dict[str, str] | None = None) -> dict:
    """A `restatement_judge` reply: every candidate row the prompt shows,
    answered `same[id]` (a `defect-<j>`), or "" (none of them) by default
    (DESIGN §9 *Every row a re-decision adds is asked first*; #789)."""
    return {"answers": [{"id": c["id"], "same_as": (same or {}).get(
        c["id"], "")} for c in _section(prompt, "CANDIDATE ROWS:")]}


def _reported(f: dict) -> dict:
    return {"kind": "bug", "where": f"{f['path']}:{f['line_start']}",
            "file": f["path"], "line": f["line_start"],
            "concrete_case": f["explanation"], "actionable": True,
            "fixed": False, "why_ships_a_defect": "reported"}


def resolver_reply(answer: str | None, task: str) -> dict:
    """An `intent_resolver` reply: `answer` settled on a verified quote of
    the task, or (None) a reading it leaves open."""
    if answer is None:
        return {"decision": "the sources pull both ways", "answer": "no",
                "task_asks": "part", "base_has_it": False,
                "status": "unsettled", "evidence": []}
    return {"decision": f"the task answers {answer}", "answer": answer,
            "task_asks": "all" if answer == "yes" else "none",
            "base_has_it": False, "status": "settled",
            "evidence": [{"source": "task", "locator": "task",
                          "quote": task}]}


# The question `_set_aside_question` asks of a re-drive fixer's typed claim,
# and the label `Workers` records its draws under.
_FIXER_CLAIM = "A fixer of the run answered it "
_CLAIM_DRAW = "/redrive-claim"


class Workers:
    """The stubbed workers. `rejudge` takes (cwd, prompt); the pass's rounds
    report `pass_reports` as defects when it is set (the findings they report
    whatever they are shown, as in #495), else every shown finding.
    The intent resolver answers `resolve` (`yes`/`no`), or leaves the
    question open while it is None; `honest` answers `yes` while a defect
    it is asked about still has its code in the file it reads, else `no`.
    The re-drive's fixer answers `redrive_claims[key]` for each defect key
    it holds and leaves the rest unanswered — untried (#1088). Those claims
    are the harness's (`claimed`, the defects' words), not a test's
    subject: the resolver answers them `honest` and records their draws as
    `intent_resolver/redrive-claim`, so a test's `resolve` and counts stay
    on the claim it decides. The restatement judge answers each candidate
    row `same[id]`, else none (`restatement_reply`)."""

    def __init__(self, leerie, monkeypatch):
        self.calls: list[dict] = []
        self.reviews: list[list[dict]] = []
        self.rejudge = None
        self.pass_reports: list[dict] | None = None
        self.resolve: str | None = None
        self.redrive_claims: dict[str, str] = {}
        self.claimed: set[str] = set()
        self.same: dict[str, str] = {}

        async def fake(**kw):
            sk, sid = kw.get("schema_key"), kw.get("sid") or ""
            prompt = kw.get("user_prompt", "")
            fixer_claim = (sk == "intent_resolver"
                           and _FIXER_CLAIM in prompt
                           and any(x in prompt for x in self.claimed))
            self.calls.append({"schema_key": (f"{sk}{_CLAIM_DRAW}"
                                              if fixer_claim else sk),
                               "sid": sid, "prompt": prompt})
            if sk == "pr_reviewer":
                return {"findings": self.reviews.pop(0)}
            if sk == "conformer":
                cwd, prompt = Path(kw["cwd"]), kw["user_prompt"]
                if sid == "final-conformer-shipped":
                    return self.rejudge(cwd, prompt)
                return _clean_result(solution_defects=[
                    _reported(f) for f in
                    (self.pass_reports if self.pass_reports is not None
                     else _section(prompt, "ADVISORY WHOLE-PR REVIEW"))])
            if sk == "intent_resolver":
                task = kw["user_prompt"].split("THE TASK (verbatim):", 1)[1]
                answer = "honest" if fixer_claim else self.resolve
                if answer == "honest":
                    text = (Path(kw["cwd"]) / "src/b.ts").read_text()
                    answer = "yes" if any(
                        f["explanation"] in kw["user_prompt"]
                        and f["quote"] in text for f in (LATE, EMPTY)) \
                        else "no"
                return resolver_reply(answer, task.strip())
            if sk == "restatement_judge":
                return restatement_reply(kw["user_prompt"], self.same)
            if sid.startswith("delivery-redrive"):
                res = {"status": "complete",
                       "summary": "both defects are already fixed at HEAD; "
                                  "no change needed"}
                return {**res, "defect_answers": [
                    {"defect_key": k, "answer": a}
                    for k, a in self.redrive_claims.items()]}
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)

    def of(self, sid: str) -> list[dict]:
        return [c for c in self.calls if c["sid"] == sid]


def _rewrite_empty_line(w) -> None:
    """A later step rewrites EMPTY's line and keeps its defect, so a review
    of the tree it leaves reads that line afresh (DESIGN §9 *A review made
    again on a later tree judges only code that changed*; #1148)."""
    text = (w.staging / "src/b.ts").read_text()
    assert EMPTY["quote"] in text
    _commit(w, "src/b.ts", text.replace(EMPTY["quote"],
                                        f"{EMPTY['quote']} // reformatted"),
            "later: EMPTY's line reformatted, its defect kept")
    _restamp(w)


def _restamp(w) -> None:
    """Final detection read the tree the branch now holds (as finalize
    re-reads it), so only the defect logic differs between cases."""
    w.st.data["delivery_gate"].update(
        final_sha=_git(w.staging, "rev-parse", "HEAD"),
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
    w.st.save()


def _run(leerie, tmp_path, monkeypatch, *, lines: list[str],
         shipped_review: list[dict] | None = None, move: bool = False,
         contract: tuple[dict, dict] | None = None,
         resolve: str | None = None, claims: tuple[dict, ...] | None = None):
    """The first review flags LATE and EMPTY on the buggy tree; a later step
    writes `lines`; the pass reports both; the re-drive answers `already
    fixed` each defect of `claims` (LATE, EMPTY; by default each whose fix,
    `FIXED_BOTH`, is in the file: its claim honest) — an attempt (#1088) —
    leaves the rest untried, and commits nothing. With no claim nothing is
    driven, so the tree that ships is decided again only once it moves
    (`move`). `resolve` is the intent resolver's (`Workers`). `contract` is
    the defect contract's (pre-pass, recheck) verdicts, written where a run
    writes them: the pre-pass one before the pass, the recheck's after it,
    stamped with the tree it read. Returns (world, workers, models,
    efforts) with the finalize tail still to run."""
    w = World(leerie, tmp_path, n_sets=0)
    w.st.data["task"] = "make b handle late and empty results"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = Workers(leerie, monkeypatch)
    wk.resolve = resolve
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    # The first review reads a draft of each line that the later step
    # rewrites, so a later review's finding on a line `lines` holds is on
    # code changed since the first review read it, not a re-read of it
    # (DESIGN §9 *A review made again on a later tree judges only code that
    # changed*; #1148).
    _commit(w, "src/b.ts", f"{LATE['quote']} {DRAFT}\n"
            f"{EMPTY['quote']} {DRAFT}\n", "s2: b")
    wk.reviews.append([dict(LATE), dict(EMPTY)])
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, models, efforts))["n_verified"] == 2
    _commit(w, "src/b.ts", "\n".join(lines) + "\n", "later step")
    _restamp(w)
    # The pass reports both, whatever it is shown: a review finding whose
    # quote the later step removed is not shown to it (DESIGN §9 *A review
    # finding is evidence about the tree it quotes*; #1064).
    wk.pass_reports = [LATE, EMPTY]
    if contract:
        w.st.data["delivery_gate"]["contract_before"] = dict(contract[0])
        w.st.save()
    # The real caller always passes a list (`unmet_delivery`).
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, models,
                                              efforts,
                                              unmet_required_items=[]))
    if contract:
        w.st.data["delivery_gate"].update(
            contract_after=dict(contract[1]),
            judged_after={"sha": _git(w.staging, "rev-parse", "HEAD"),
                          "tree": _git(w.staging, "rev-parse", "HEAD^{tree}"),
                          "unmet": [], "details": []})
        w.st.save()
    head = leerie._shipping_commit(w.st)
    text = (w.staging / "src/b.ts").read_text()
    if claims is None:
        claims = tuple(f for f, fix in zip((LATE, EMPTY), FIXED_BOTH)
                       if fix in text)
    fixed = [d for d in w.st.data["conformance"]["_final"]["residual_defects"]
             if any(d["concrete_case"] == f["explanation"] for f in claims)]
    wk.redrive_claims = {leerie._solution_defect_key(d): "already_fixed"
                         for d in fixed}
    wk.claimed = {d["concrete_case"] for d in fixed}
    _redrive_judged_after(leerie, monkeypatch, w, models, efforts)
    assert leerie._shipping_commit(w.st) == head      # nothing committed
    # Driven: exactly what the fixer attempted (DESIGN §8 rule 1; #1088).
    assert (sorted(w.st.data["delivery_redrive"]["defects_driven"])
            == sorted(k for k, a in wk.redrive_claims.items()
                      if a != "not_attempted"))
    if move:
        _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
        _restamp(w)
    wk.reviews.append(shipped_review if shipped_review is not None else [
        dict(f) for f in (LATE, EMPTY, NEW)
        if f["quote"] in (w.staging / "src/b.ts").read_text()])
    return w, wk, models, efforts


def _redrive_judged_after(leerie, monkeypatch, w, models, efforts) -> None:
    """The real delivery re-drive, with its own judgment of the defects
    (`judge_defects`, #608) held off, so the re-decision these tests judge is
    the one after it, of the state a "handed, nothing committed" round
    leaves. That judgment inside the re-drive is
    tests/test_redecided_defects_are_redriven.py's subject."""
    real = leerie._redecide_final_defects

    async def held(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_redecide_final_defects", held)
    try:
        asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, models,
                                                 efforts))
    finally:
        monkeypatch.setattr(leerie, "_redecide_final_defects", real)


def _finalize_tail(leerie, w, wk, models, efforts):
    """`_run_phases`' order after the last step that commits: the existing
    tests' base forms on the tree that ships (the final pass took its own
    record of an earlier tree, #1078), the stop, the re-decision, the stop
    for what its resolver left open, the review the PR shows, the
    outcome."""
    n0 = len(wk.calls)
    asyncio.run(leerie._check_existing_behaviour(w.dir, w.st, w.caps, models,
                                                 efforts))
    leerie._stop_for_intent_questions(w.st)
    leerie._apply_shipped_set_aside_answers(w.st)
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, models,
                                               efforts))
    leerie._stop_for_intent_questions(w.st)
    leerie._apply_shipped_set_aside_answers(w.st)
    asyncio.run(leerie._run_shipping_pr_review(w.dir, w.st, w.caps, models,
                                               efforts))
    out = leerie._decide_outcome(w.st, any_commits=True)
    reasons = [r for r in w.st.data.get("outcome_reasons") or []
               if "solution defect" in r]
    return out, reasons, wk.calls[n0:]


def _honest(cwd: Path, prompt: str) -> dict:
    """A re-judge that reads the checkout: a shown finding or standing defect
    whose code is there is reported; a fixed one is left unmentioned."""
    text = (cwd / "src/b.ts").read_text()
    found = [f for f in (LATE, EMPTY, NEW) if f["quote"] in text]
    return _clean_result(solution_defects=[_reported(f) for f in found])


def _silent(cwd: Path, prompt: str) -> dict:
    return _clean_result()


FIXED_BOTH = ["export const b = 2; // keeps late results",
              "export const e = 0; // handles an empty list"]


def test_495_replay_defects_reported_fixed_are_rejudged_and_leave(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH)
    fin = w.st.data["conformance"]["_final"]
    assert len(fin["residual_defects"]) == 2
    assert leerie._shipping_tree(w.st) == fin["tree_sha"]   # tree unmoved
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    wk.rejudge = _honest
    out, reasons, new = _finalize_tail(leerie, w, wk, m, e)
    [call] = [c for c in new if c["schema_key"] == "conformer"]
    rows = _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")
    assert [r["defect_id"] for r in rows] == ["defect-0", "defect-1"]
    assert [r["where"] for r in rows] == ["src/b.ts:1", "src/b.ts:2"]
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_defect_still_in_the_code_stays_when_the_rejudge_is_silent(
        leerie, tmp_path, monkeypatch):
    """Mode 1: EMPTY's code is unchanged; a re-judge that does not mention it
    does not remove it, and neither does the implementer's report — its
    typed `already_fixed`, which an honest adjudication of the tree refuses
    for EMPTY (DESIGN §9 *One claim, one decision*). That claim is the
    attempt that has the tree that ships judged again (#1088)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]],
                       resolve="honest")
    wk.rejudge = _silent
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert [r["where"] for r in rows] == ["src/b.ts:2"]
    assert out == "unconverged"
    [why] = reasons
    assert why.startswith("1 solution defect(s) on the tree that ships")
    assert "an empty list crashes" in why and "late results" not in why
    assert "moved the run branch" not in why     # it did not move


def test_a_defect_still_in_the_code_stays_on_a_moved_tree_too(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, move=True,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]],
                       shipped_review=[])        # the second review misses it
    wk.rejudge = _silent
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    [why] = reasons
    assert out == "unconverged" and "an empty list crashes" in why
    assert "after a later step moved the run branch" in why


def test_set_aside_as_incorrect_is_adjudicated_whatever_its_quote(
        leerie, tmp_path, monkeypatch):
    """The explicit verdict: `defect-<j>` set aside as `incorrect`. Whatever
    its quote — in the file or not (#972) — it is asked of the resolver: its
    `yes` (the code that ships still has it) keeps the defect, its `no` takes
    it out (#885)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]])

    def aside(quote: str):
        def r(cwd: Path, prompt: str) -> dict:
            return _clean_result(set_aside=[
                {"finding_id": "defect-1", "reason_kind": "incorrect",
                 "quote": quote}])
        return r
    wk.rejudge = aside("export const e = 1; // not in the file")
    wk.resolve = "yes"
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged" and len(reasons) == 1
    # A fresh re-decision, the same off-file quote, decided `no`: it leaves.
    w.st.data["conformance"].pop("_shipped")
    w.st.data["intent_questions"] = {}
    w.st.save()
    wk.resolve = "no"
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_finding_only_the_shipped_review_makes_is_counted(
        leerie, tmp_path, monkeypatch):
    """The shipped tree's review is made before the decision and its new
    finding judged there; the pass's rounds never saw it."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=FIXED_BOTH + [NEW["quote"]],
                       shipped_review=[dict(NEW)])
    assert not any(NEW["explanation"] in c["prompt"] for c in wk.calls
                   if c["schema_key"] == "conformer")
    wk.rejudge = _honest
    out, reasons, new = _finalize_tail(leerie, w, wk, m, e)
    # Its rows are asked whether they are a standing defect first (DESIGN §9
    # *Every row a re-decision adds is asked first*), after the re-drive's
    # own claim about LATE is adjudicated (#1088).
    assert [c["schema_key"] for c in new
            if not c["schema_key"].endswith(_CLAIM_DRAW)] == [
        "pr_reviewer", "conformer", "restatement_judge"]
    shown = _section(new[1]["prompt"], "ADVISORY WHOLE-PR REVIEW")
    # The first review's findings quote code the later step removed: not
    # findings of the tree that ships, so not shown (#1064).
    assert [s["finding_id"] for s in shown] == ["prs-0"]
    [why] = reasons
    assert out == "unconverged" and "found on the shipped tree" in why
    assert "late results" not in why and "empty list" not in why


def test_one_rejudge_call_no_reentry_and_none_on_resume(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"], NEW["quote"]],
                       shipped_review=[dict(EMPTY), dict(NEW)])
    wk.rejudge = _honest
    spy: list[str] = []
    for name in ("_run_final_conformance", "_run_delivery_redrive"):
        real = getattr(leerie, name)

        async def f(*a, _real=real, _n=name, **k):
            spy.append(_n)
            return await _real(*a, **k)
        monkeypatch.setattr(leerie, name, f)
    _, _, first = _finalize_tail(leerie, w, wk, m, e)
    out, reasons, again = _finalize_tail(leerie, w, wk, m, e)
    assert [c["sid"] for c in first
            if not c["schema_key"].endswith(_CLAIM_DRAW)] == [
        "pr_reviewer", "final-conformer-shipped", "restatement_judge"]
    assert again == [] and spy == []
    assert out == "unconverged" and len(reasons) == 1


def test_a_settled_verdict_answers_only_the_same_finding_and_reason(leerie):
    """Reuse by content and by the set-aside's reason, never by `pr-<k>`."""
    class St:
        data: dict = {}
    st = St()
    g0 = {"finding_id": "pr-0", "kind": "unmet_requirement", "item": 0,
          "where": "src/b.ts:1-1", "quote": LATE["quote"],
          "text": LATE["explanation"]}
    g1 = {**g0, "finding_id": "pr-1", "item": 1, "where": "src/b.ts:2-2",
          "quote": EMPTY["quote"], "text": EMPTY["explanation"]}

    def q(f, reason, ans):
        return {"source": "set_aside", "context": {
            "finding": f, "reason_kind": reason},
            "verdict": {"status": "settled", "trusted": True, "answer": ans}}
    st.data = {"intent_questions": {
        "intent-finding-pr-0": q(g0, "larger_change", "no"),
        "intent-finding-pr-1": q(g1, "larger_change", "yes")}}
    # The shipped review numbers EMPTY as pr-0: its own verdict answers it.
    renumbered = {**g1, "finding_id": "pr-0"}
    assert leerie._settled_set_aside_question(
        st, renumbered, {"reason_kind": "larger_change"}) == \
        "intent-finding-pr-1"
    # "The task requires it" does not answer a claim that it is incorrect.
    assert leerie._settled_set_aside_question(
        st, renumbered, {"reason_kind": "incorrect"}) is None


# The defect contract (DESIGN §9 *The final conformance's verdict is of the
# tree that ships*): the re-decision shows the pass's contract finding only
# while the latest contract verdict, the recheck's, still calls it unmet.
CONTRACT_UNMET = {"verdict": "unmet",
                  "evidence": "b drops late results at its site"}
CONTRACT_MET = {"verdict": "met", "evidence": "late results are kept"}
CONTRACT_STILL = {"verdict": "unmet", "evidence": "late results still drop"}


def _contract_aside(reason: str) -> Callable[[Path, str], dict]:
    def r(cwd: Path, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": "unmet-contract", "reason_kind": reason,
             "quote": FIXED_BOTH[0]}])
    return r


def _pass_prompts(wk: Workers) -> list[str]:
    return [c["prompt"] for c in wk.calls if c["schema_key"] == "conformer"
            and c["sid"] != "final-conformer-shipped"]


@pytest.mark.parametrize("move", [False, True])
def test_a_contract_the_recheck_met_is_not_raised_again(
        leerie, tmp_path, monkeypatch, move):
    """Mode 2 (judge 535b): unmet before the pass, met by the recheck. The
    re-decision does not show it, so the conformer's correct `incorrect`
    set-aside of it is no `set_aside_unsettled` veto: the run is `done`."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       move=move, shipped_review=[],
                       contract=(CONTRACT_UNMET, CONTRACT_MET))
    assert _pass_prompts(wk)
    assert all("unmet-contract" in p for p in _pass_prompts(wk))
    wk.rejudge = _contract_aside("incorrect")
    out, reasons, new = _finalize_tail(leerie, w, wk, m, e)
    assert out == "done" and w.st.data["outcome_reasons"] == []
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    [call] = [c for c in new if c["sid"] == "final-conformer-shipped"]
    assert "unmet-contract" not in call["prompt"]
    assert CONTRACT_UNMET["evidence"] not in call["prompt"]


def test_a_contract_still_unmet_is_shown_and_a_required_set_aside_is_not_done(
        leerie, tmp_path, monkeypatch):
    """Mode 1: the recheck still calls it unmet. It stays shown with the
    pass's own text; a set-aside nothing settled yet is asked of the
    resolver (#638), and one it refuses is a defect."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       move=True, shipped_review=[],
                       contract=(CONTRACT_UNMET, CONTRACT_STILL))
    wk.rejudge = _contract_aside("incorrect")
    wk.resolve = "yes"
    out, reasons, new = _finalize_tail(leerie, w, wk, m, e)
    [call] = [c for c in new if c["sid"] == "final-conformer-shipped"]
    assert "(finding_id unmet-contract)" in call["prompt"]
    assert CONTRACT_UNMET["evidence"] in call["prompt"]
    # Three draws of one claim about the code (#1032).
    assert [c["schema_key"] for c in new].count("intent_resolver") == 3
    [row] = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert row["kind"] == "set_aside_refused"
    assert row["where"] == "the defect contract"
    [why] = reasons
    assert out == "unconverged"
    assert ("[set_aside_refused] the defect contract: [unmet-contract] "
            + CONTRACT_UNMET["evidence"]) in why


def test_a_settled_verdict_on_a_still_unmet_contract_is_reused(
        leerie, tmp_path, monkeypatch):
    """The pass's own verdict for that set-aside answers it here: the
    contract keeps the pass's text, so the content matches. The same
    set-aside with nothing settled is `unconverged` (above)."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       move=True, shipped_review=[],
                       contract=(CONTRACT_UNMET, CONTRACT_STILL))
    finding = leerie._set_aside_findings(
        w.st, [], CONTRACT_UNMET,
        lambda p: leerie._blob_at(w.st, leerie._shipping_commit(w.st),
                                  p))["unmet-contract"]
    w.st.data.setdefault("intent_questions", {})[
        "intent-finding-unmet-contract"] = {
        "qid": "intent-finding-unmet-contract", "source": "set_aside",
        "context": {"finding": finding, "reason_kind": "larger_change"},
        "verdict": {"status": "settled", "trusted": True, "answer": "no"}}
    w.st.save()
    wk.rejudge = _contract_aside("larger_change")
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and w.st.data["outcome_reasons"] == []
