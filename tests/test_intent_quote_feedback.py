"""A check that decides whether an output is used runs in its loop (DESIGN §8,
§11 *Intent conflicts are settled with evidence, else asked*; #747).

The `intent_resolver`'s quotes and the `plan_item_checker`'s conflict quotes
are checked by code, and the result decides whether the answer is used. A
quote that does not hold goes back to the worker through its checked loop,
naming the quote and its source, so a single mis-copied character is
corrected instead of turning a settled verdict into a user question that
stops an unattended run. Trust and the drop are still decided on the final
answer: a quote that keeps failing stays untrusted, or its conflict dropped.

Real path: the real `_plan_intent_check` → `_run_plan_item_check` /
`_settle_intent_question` → `_run_checked_loop`, a real git repository and a
real checkout of the base commit, the real quote verification. Only
`claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_intent_resolver import (
    CONFLICTS, QID, TASK, _efforts, _models, _no_tty, _setup, _subtasks)
from tests.test_run_final_conformance import env  # noqa: F401

# The task's own words, and the same words copied with a stray backtick
# that is not in the task — the shape of #747's failing quote.
GOOD = "fix the issues reported by docs/report.md"
BAD = "fix the issues reported by `docs/report.md`"


def _settled_no(task_quote: str, status: str = "settled") -> dict:
    return {"decision": "No. The task does not ask for it.", "answer": "no",
            "status": status, "task_asks": "none", "base_has_it": False,
            "evidence": [
                {"source": "task", "quote": task_quote, "locator": "task"},
                {"source": "code", "quote": "# repo",
                 "locator": "README.md:1"}]}


def _stub(leerie, monkeypatch, *, conflicts, verdicts):
    """`conflicts` / `verdicts`: the checker's and the resolver's answers,
    one per call; the last one repeats."""
    calls: list[dict] = []
    left = {"plan_item_checker": list(conflicts),
            "intent_resolver": list(verdicts)}

    async def fake(**kw):
        sk = kw["schema_key"]
        calls.append(dict(kw))
        seq = left[sk]
        got = seq.pop(0) if len(seq) > 1 else seq[0]
        return {"conflicts": got} if sk == "plan_item_checker" else got
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _of(calls, sk):
    return [c for c in calls if c["schema_key"] == sk]


def _plan(leerie, env):  # noqa: F811
    asyncio.run(leerie._plan_intent_check(
        env["st"], _subtasks(), env["caps"], _models(leerie),
        _efforts(leerie)))


GOOD_CONFLICTS = CONFLICTS[:2]


def test_a_misquoted_settled_verdict_is_sent_back_and_its_correction_decides(
        env, monkeypatch):  # noqa: F811
    """#747: one stray character in a task quote of a settled `no`. The
    resolver is told which quote failed and against which source; its
    corrected answer is trusted and decides, so nothing is asked and the
    unattended run does not stop."""
    leerie = env["leerie"]
    st = _setup(env)
    assert GOOD in TASK and BAD not in TASK
    calls = _stub(leerie, monkeypatch, conflicts=[GOOD_CONFLICTS],
                  verdicts=[_settled_no(BAD), _settled_no(GOOD)])
    _plan(leerie, env)

    first, second = _of(calls, "intent_resolver")
    assert "ORCHESTRATOR MECHANICAL CHECK" not in first["user_prompt"]
    fb = second["user_prompt"]
    assert ('UNVERIFIED_QUOTE: task quote "fix the issues reported by '
            '`docs/report.md`" at "task"') in fb
    # Only the failing quote is named: the code quote held.
    assert "# repo" not in fb.split("ORCHESTRATOR MECHANICAL CHECK", 1)[1]

    v = st.data["intent_questions"][QID]["verdict"]
    assert [(e["quote"], e["ok"]) for e in v["evidence"]] == [
        (GOOD, True), ("# repo", True)]
    assert v["trusted"] is True and v["status"] == "settled"
    assert leerie._intent_decision(st, QID) == "no"
    assert leerie._intent_decided_by(st, QID) == "resolver"
    assert leerie._intent_open_questions(st) == []
    _no_tty(monkeypatch)
    leerie._stop_for_intent_questions(st)        # decided: no stop


def test_a_quote_that_keeps_failing_stays_untrusted_and_is_asked(
        env, monkeypatch):  # noqa: F811
    """Nothing is loosened: a resolver that repeats the same failing quote is
    re-asked within `judgment_check_rounds` only, and the verdict stays
    untrusted, so the question is asked as before."""
    leerie = env["leerie"]
    st = _setup(env)
    calls = _stub(leerie, monkeypatch, conflicts=[GOOD_CONFLICTS],
                  verdicts=[_settled_no(BAD)])
    _plan(leerie, env)

    n = len(_of(calls, "intent_resolver"))
    # The repeat is the same finding, so the oscillation guard stops it at
    # the second call — never more than the round cap.
    assert n == 2 <= env["caps"]["judgment_check_rounds"]
    v = st.data["intent_questions"][QID]["verdict"]
    assert [e["ok"] for e in v["evidence"]] == [False, True]
    assert v["trusted"] is False
    assert leerie._intent_decision(st, QID) is None
    assert [q["id"] for q in leerie._intent_open_questions(st)] == [QID]


def test_an_unsettled_verdict_is_not_sent_back(env, monkeypatch):  # noqa: F811
    """Trust decides only a settled verdict, so an unsettled one with a
    failing quote is asked once and left open."""
    leerie = env["leerie"]
    st = _setup(env)
    calls = _stub(leerie, monkeypatch, conflicts=[GOOD_CONFLICTS],
                  verdicts=[_settled_no(BAD, status="unsettled")])
    _plan(leerie, env)
    assert len(_of(calls, "intent_resolver")) == 1
    assert leerie._intent_decision(st, QID) is None


def test_a_settled_verdict_with_no_checkable_quote_is_sent_back(
        env, monkeypatch):  # noqa: F811
    """A settled verdict quoting only the web is untrusted for the same
    reason a failing quote is: it is told, and its next answer decides."""
    leerie = env["leerie"]
    st = _setup(env)
    web_only = {**_settled_no(GOOD), "evidence": [
        {"source": "web", "quote": "x", "locator": "https://example.invalid"}]}
    calls = _stub(leerie, monkeypatch, conflicts=[GOOD_CONFLICTS],
                  verdicts=[web_only, _settled_no(GOOD)])
    _plan(leerie, env)
    first, second = _of(calls, "intent_resolver")
    assert "NO_CHECKABLE_QUOTE: evidence" in second["user_prompt"]
    assert leerie._intent_decision(st, QID) == "no"


MISQUOTED = {**CONFLICTS[0],
             "plan_quote": "Preserve all existing behavior (303->GET, hop "
                           "cookies, `5-hop` cap)."}


def test_a_misquoted_plan_conflict_is_sent_back_and_kept_once_corrected(
        env, monkeypatch):  # noqa: F811
    """A conflict whose plan quote carries a character the plan does not is
    sent back to the checker naming it; the corrected conflict is kept and
    asked, where it was silently dropped before."""
    leerie = env["leerie"]
    st = _setup(env)
    calls = _stub(leerie, monkeypatch,
                  conflicts=[[MISQUOTED], [CONFLICTS[0]]],
                  verdicts=[_settled_no(GOOD)])
    _plan(leerie, env)

    first, second = _of(calls, "plan_item_checker")
    assert "ORCHESTRATOR MECHANICAL CHECK" not in first["user_prompt"]
    assert ("UNVERIFIED_QUOTE: conflict on item 0, subtask 'bugfix-001', "
            "field 'investigation_notes', plan_quote \"Preserve all existing "
            "behavior (303->GET, hop cookies, `5-hop` cap).\"") \
        in second["user_prompt"]
    check = st.data["plan_item_check"]
    assert check["conflicts"] == [CONFLICTS[0]] and check["rejected"] == 0
    assert QID in st.data["intent_questions"]


def test_a_plan_conflict_that_keeps_failing_is_still_dropped(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    st = _setup(env)
    calls = _stub(leerie, monkeypatch, conflicts=[[MISQUOTED]],
                  verdicts=[_settled_no(GOOD)])
    _plan(leerie, env)
    assert len(_of(calls, "plan_item_checker")) == 2
    check = st.data["plan_item_check"]
    assert check["conflicts"] == [] and check["rejected"] == 1
    assert _of(calls, "intent_resolver") == []
    assert not st.data.get("intent_questions")


def test_the_issue_checks_are_the_trust_and_drop_rules(leerie):
    """The loop's findings and the post-loop decision are one rule: no
    finding exactly when the verdict is trusted / the conflict kept."""
    ok = {"source": "task", "quote": "q", "ok": True}
    bad = {"source": "report", "quote": "r", "locator": "a.md", "ok": False}
    web = {"source": "web", "quote": "w", "ok": None}
    for ev, trusted in (([ok], True), ([ok, web], True), ([web], False),
                        ([], False), ([ok, bad], False)):
        assert leerie._intent_verdict_trusted(ev) is trusted
        assert (leerie._intent_evidence_issues(ev) == []) is trusted
    assert leerie._intent_evidence_issues([ok, bad]) == [
        'UNVERIFIED_QUOTE: report quote "r" at "a.md" — not found verbatim '
        "(whitespace collapsed) in that source; copy it character for "
        "character from the source, or drop it"]
    items = ["keep the API"]
    subs = {"s": {"intent": "Change the API."}}
    good = {"item_index": 0, "item_quote": "keep the API", "subtask_id": "s",
            "field": "intent", "plan_quote": "Change the API."}
    assert leerie._plan_conflict_issues(good, items, subs) == []
    assert leerie._verify_plan_conflict(good, items, subs) is True
    for broken, label in (({**good, "item_index": 3}, "BAD_CONFLICT_REF"),
                          ({**good, "subtask_id": "x"}, "BAD_CONFLICT_REF"),
                          ({**good, "field": "title"}, "BAD_CONFLICT_REF"),
                          ({**good, "item_quote": "keep it"},
                           "UNVERIFIED_QUOTE"),
                          ({**good, "plan_quote": "Change it."},
                           "UNVERIFIED_QUOTE")):
        (issue,) = leerie._plan_conflict_issues(broken, items, subs)
        assert issue.startswith(label + ": ")
        assert leerie._verify_plan_conflict(broken, items, subs) is False
