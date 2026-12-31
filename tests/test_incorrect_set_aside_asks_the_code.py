"""A set-aside as `incorrect` is a claim about the code, decided by the code
it is about, never by whether the task requires it (DESIGN §9 *One claim,
one decision*, §11 source (b); #962).

#962: a kept re-drive round fixed a standing defect. The next re-decision's
fixer answered it `incorrect`, quoting the fix, and the quote held in the
shipped file. The adjudication then asked the resolver whether the task
requires resolving what the defect reports, with a checkout of the commit
the run started from. A defect on what the task requires is answered `yes`
whatever the code that ships holds, so the fixed defect stayed, was counted
in the residual and was handed to the next re-drive round as open. The rule:
the reason's kind picks the question. `incorrect` asks whether the code
still has the defect, of the resolver reading the commit the claim is about,
and the decision is of that code; every other reason asks what the task
requires, at the base, as before.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(held off its own judgment), `_redecide_final_defects`, `_settle_intent_
question` with its real checkout and quote verification, `_decide_outcome`.
Real git, State and run repository; only `claude_p` is stubbed
(tests/test_defect_standing_from_shipped_tree.py's harness). The stubbed
resolver answers from the code it is handed, nothing else: `no` when its
working directory holds the fix, else `yes`.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import (
    _FIXER_CLAIM, EMPTY, _commit, _git, _restamp)
from tests.test_intent_resolver import (
    FINDING, _final, _review, _setup, _stub, _verdict)
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401
from tests.test_standing_defect_incorrect_adjudicated import (
    BESIDE, SHIPPED, _outcome, _redecide, _world)

# The fix a kept re-drive round commits for EMPTY (`defect-1`).
FIX = "export const e = list.length ? list[0] : 0; // EMPTY_FIXED"


def _truthful_resolver(leerie, monkeypatch) -> list[dict]:
    """The resolver, reading only its working directory: the defect is gone
    (`no`) where the fix is, still there (`yes`) where it is not, each on a
    quote of that code, which the run verifies at the commit it read."""
    seen: list[dict] = []
    real = leerie.claude_p

    async def fake(**kw):
        # The re-drive fixer's own claim about LATE (#1088) is the harness's
        # to answer; these are the set-aside's draws.
        if (kw.get("schema_key") != "intent_resolver"
                or _FIXER_CLAIM in kw["user_prompt"]):
            return await real(**kw)
        cwd = Path(kw["cwd"])
        text = (cwd / "src/b.ts").read_text() if (
            cwd / "src/b.ts").exists() else ""
        seen.append({"head": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True,
            text=True).stdout.strip(), "prompt": kw["user_prompt"],
            "sid": kw.get("sid")})
        if FIX in text:
            return {"decision": "The code no longer has it.",
                    "answer": "no", "task_asks": "all", "base_has_it": True,
                    "status": "settled", "evidence": [
                        {"source": "code", "locator": "src/b.ts",
                         "quote": FIX}]}
        task = kw["user_prompt"].split("THE TASK (verbatim):", 1)[1].strip()
        return {"decision": "The code still has it.", "answer": "yes",
                "task_asks": "all", "base_has_it": False,
                "status": "settled", "evidence": [
                    {"source": "task", "locator": "task.md",
                     "quote": task}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    return seen


def _one_question(seen: list[dict]) -> dict:
    """The draws of one claim about the code (`INTENT_CODE_CLAIM_SAMPLES`,
    #1032): every draw reads the same commit and is asked the same
    question; returns the first, its `qid` set."""
    assert len(seen) == 3
    assert len({a["head"] for a in seen}) == 1
    assert len({a["prompt"] for a in seen}) == 1
    qids = {a["sid"].removeprefix("intent-resolver-").rsplit("-s", 1)[0]
            for a in seen}
    assert sorted(a["sid"].rsplit("-s", 1)[1] for a in seen) == [
        "0", "1", "2"]
    [qid] = qids
    return {**seen[0], "qid": qid}


def test_962_a_defect_a_kept_round_fixed_leaves(
        leerie, tmp_path, monkeypatch, capsys):
    """#962 itself: the re-drive's commit fixes EMPTY; the round answers it
    `incorrect`, quoting the fix. The resolver reads the shipped commit,
    finds the defect gone, and the defect leaves: the run is `done`. On
    main it read the base, which still has the defect, was asked whether
    the task requires it, and kept it."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    _commit(w, "src/b.ts", BESIDE + "\n" + FIX + "\n", "redrive: empty")
    _restamp(w)
    wk.reviews.append([])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "defect-1", "reason_kind": "incorrect",
         "quote": FIX}])
    seen = _truthful_resolver(leerie, monkeypatch)
    rec = _redecide(leerie, w, m, e)
    ship = leerie._shipping_commit(w.st)
    assert ship != w.st.repo_get("base_sha")
    # Read on the commit the claim is about, never the base.
    ask = _one_question(seen)
    assert ask["head"] == ship
    # Asked whether the code still has it, of the defect's words and quote.
    assert standing["concrete_case"] in ask["prompt"] and FIX in ask["prompt"]
    assert "Does the code there still have the defect" in ask["prompt"]
    assert "Does the task require" not in ask["prompt"]
    qid = ask["qid"]
    q = w.st.data["intent_questions"][qid]
    assert q["context"]["at"] == ship
    # Its code quote was verified at that commit, so the verdict decides.
    assert [ev["ok"] for ev in q["verdict"]["evidence"]] == [True]
    assert leerie._intent_decision(w.st, qid) == "no"
    assert rec["residual_defects"] == []
    log = capsys.readouterr().out + capsys.readouterr().err
    assert (f"defect-1 [bug] src/b.ts:2 left — set aside as `incorrect`, "
            f"and the code that ships no longer has it ({qid})") in log
    out, reasons = _outcome(leerie, w)
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_962_a_fix_that_moved_the_code_is_logged_as_moved_or_gone(
        leerie, tmp_path, monkeypatch, capsys):
    """The kept round's fix moves the code: it puts the fix above BESIDE
    and deletes EMPTY's line. The defect leaves as in #962, and its log
    line names its file and that the code it was found at is not on the
    shipped tree — never line 2, which now holds BESIDE (DESIGN §9 *A
    carried defect is reported where its code is on the tree the report is
    of*; #1481). A line rewritten in place is named on the line that
    replaced it instead (`test_962_a_defect_a_kept_round_fixed_leaves`)."""
    w, wk, m, e, _standing = _world(leerie, tmp_path, monkeypatch)
    _commit(w, "src/b.ts", FIX + "\n" + BESIDE + "\n", "redrive: empty")
    _restamp(w)
    wk.reviews.append([])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "defect-1", "reason_kind": "incorrect",
         "quote": FIX}])
    seen = _truthful_resolver(leerie, monkeypatch)
    rec = _redecide(leerie, w, m, e)
    qid = _one_question(seen)["qid"]
    assert leerie._intent_decision(w.st, qid) == "no"
    assert rec["residual_defects"] == []
    log = capsys.readouterr().out + capsys.readouterr().err
    assert ("defect-1 [bug] src/b.ts (the code it was found at is not in it "
            "on this tree: moved or gone) (where it was found: src/b.ts:2) "
            "left — set aside as `incorrect`, and the code that ships no "
            f"longer has it ({qid})") in log
    assert "defect-1 [bug] src/b.ts:2 " not in log
    out, reasons = _outcome(leerie, w)
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_defect_still_in_the_shipped_code_stays(
        leerie, tmp_path, monkeypatch, capsys):
    """The converse: the shipped commit still has EMPTY (an unrelated file
    moved), the round answers it `incorrect` quoting a line beside it. The
    resolver, reading that commit, finds it still there: it stays, its own
    row, and the run is not `done`."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "defect-1", "reason_kind": "incorrect",
         "quote": BESIDE}])
    seen = _truthful_resolver(leerie, monkeypatch)
    rec = _redecide(leerie, w, m, e)
    ask = _one_question(seen)
    assert ask["head"] == leerie._shipping_commit(w.st)
    assert EMPTY["quote"] in _git(w.staging, "show", f"{ask['head']}:src/b.ts")
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    log = capsys.readouterr().out + capsys.readouterr().err
    assert "stays — answered `incorrect`, and the code that ships still " \
           "has it (intent-defect-" in log
    out, reasons = _outcome(leerie, w)
    assert out != "done" and len(reasons) == 1, reasons


def _shipped_aside(kind: str):
    """A round that sets aside the shipped review's finding (`prs-0`) for
    `kind`, and leaves the standing defect to its code exits."""
    return lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "prs-0", "reason_kind": kind, "quote": BESIDE}])


def test_a_shown_findings_incorrect_reads_the_shipped_code(
        leerie, tmp_path, monkeypatch):
    """The same rule for a shown finding: set aside as `incorrect`, its
    question asks the code and is read on the shipped commit; its decision
    is of that file, so a later tree whose file changed asks again."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _shipped_aside("incorrect")
    seen = _truthful_resolver(leerie, monkeypatch)
    _redecide(leerie, w, m, e)
    ship = leerie._shipping_commit(w.st)
    ask = _one_question(
        [a for a in seen if "intent-finding-shipped-" in a["sid"]])
    assert ask["head"] == ship != w.st.repo_get("base_sha")
    assert "Does the code there still have the defect" in ask["prompt"]
    qid = ask["qid"]
    ctx = w.st.data["intent_questions"][qid]["context"]
    # Of the code the finding names, its line on that commit (#1032).
    line = (_git(w.staging, "show", f"{ship}:src/b.ts") + "\n").split(
        "\n")[SHIPPED["line_start"] - 1]
    assert ctx["at"] == ship and ctx["about"] == (
        "code:" + hashlib.sha256(json.dumps(
            ["src/b.ts", line], ensure_ascii=False).encode()).hexdigest())
    # Decided on that code: the same finding on other code is not answered
    # by it.
    entry = {"reason_kind": "incorrect"}
    assert leerie._settled_set_aside_question(
        w.st, ctx["finding"], entry, ctx["about"]) == qid
    assert leerie._settled_set_aside_question(
        w.st, ctx["finding"], entry, "blob:other") is None


def test_a_scope_set_aside_still_asks_the_task_at_the_base(
        leerie, tmp_path, monkeypatch):
    """Every other reason is about scope: the same finding set aside as
    `larger_change` is asked whether the task requires it, on the base,
    and its question carries no code."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _shipped_aside("larger_change")
    seen = _truthful_resolver(leerie, monkeypatch)
    _redecide(leerie, w, m, e)
    [ask] = [a for a in seen if "intent-finding-shipped-" in a["sid"]]
    assert ask["head"] == w.st.repo_get("base_sha")
    assert "Does the task require the run to resolve" in ask["prompt"]
    assert "Does the code there still have" not in ask["prompt"]
    qid = ask["sid"].removeprefix("intent-resolver-")
    ctx = w.st.data["intent_questions"][qid]["context"]
    assert "at" not in ctx and "about" not in ctx


def test_the_pass_reads_the_rounds_own_commit(env, monkeypatch):  # noqa: F811
    """In the final conformance pass, an `incorrect` set-aside is asked of
    the commit the round leaves in staging, not of the base; its question
    is keyed by that code."""
    leerie = env["leerie"]
    st = _setup(env)
    staging = leerie._staging_path(env["run_dir"])
    (staging / "src.py").write_text("def f():\n    pass\n# 303 kept\n")
    subprocess.run(["git", "-C", str(staging), "-c", "user.email=t@t", "-c",
                    "user.name=t", "commit", "-qam", "a later step"],
                   check=True)
    head = subprocess.run(["git", "-C", str(staging), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    assert head != st.repo_get("base_sha")
    _review(leerie, env, monkeypatch, [FINDING])
    calls = _stub(leerie, monkeypatch, conformer=lambda: _clean_result(
        set_aside=[{"finding_id": "pr-0", "reason_kind": "incorrect",
                    "quote": "# 303 kept"}]),
        verdict=_verdict("no", code_quote="# 303 kept", code_path="src.py"))
    fin = _final(leerie, env)
    asks = [c for c in calls if c["schema_key"] == "intent_resolver"]
    assert len(asks) == 3 and {c["head"] for c in asks} == {head}
    res = asks[0]
    assert res["head"] == head
    assert "Does the code there still have the defect" in res["user_prompt"]
    [qid] = list(st.data["intent_questions"])
    assert qid.startswith("intent-finding-pr-0-")
    q = st.data["intent_questions"][qid]
    assert q["context"]["at"] == head
    # The code quote holds at the round's commit: trusted, decided `no`.
    assert q["verdict"]["trusted"] is True
    assert leerie._intent_decision(st, qid) == "no"
    assert not fin.get("residual_defects")


def test_a_resumed_run_never_reuses_a_decision_of_the_old_question(
        leerie, tmp_path, monkeypatch):
    """A run that resumes on this leerie may hold the decision an earlier
    leerie recorded for the same claim on the same code, of the question it
    asked then: whether the task requires resolving it, `yes`. That decision
    answers a different question and must not hold the fixed defect: the
    resolver is asked whether the code still has it, and it leaves."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    shipped = BESIDE + "\n" + FIX + "\n"
    _commit(w, "src/b.ts", shipped, "redrive: empty")
    _restamp(w)
    wk.reviews.append([])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "defect-1", "reason_kind": "incorrect",
         "quote": FIX}])
    key = leerie._solution_defect_key(standing)
    about = "blob:" + hashlib.sha256(shipped.encode()).hexdigest()
    old = "intent-defect-" + hashlib.sha256(json.dumps(
        [key, "incorrect", about], ensure_ascii=False).encode()
    ).hexdigest()[:16]
    w.st.data.setdefault("intent_questions", {})[old] = {
        "qid": old, "source": "set_aside",
        "question": "Does the task require the run to resolve what this "
                    "finding reports?",
        "context": {"reason_kind": "incorrect", "about": about,
                    "shipping_tree": True, "standing_defect": key},
        "verdict": {"status": "settled", "trusted": True, "answer": "yes",
                    "decision": "the task requires it", "evidence": []}}
    w.st.save()
    assert leerie._intent_decision(w.st, old) == "yes"
    seen = _truthful_resolver(leerie, monkeypatch)
    rec = _redecide(leerie, w, m, e)
    ask = _one_question(seen)
    assert ask["qid"] != old
    assert "Does the code there still have the defect" in ask["prompt"]
    assert rec["residual_defects"] == []
