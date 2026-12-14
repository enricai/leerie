"""Which defects the re-drive turns into the run-test intent question, and
how (DESIGN §8 *Delivery re-drive*, *A defect located in a test the run
wrote is a question about that test*; #1108, #1196).

`_redrive_run_test_defect_decisions` reads the latest judgment's residual
defects; each one whose typed location is in a test file the run added
(absent at the base, present at the head) — or, failing that, whose fixer
answered `in_run_test` naming such lines — becomes one intent question,
identified by the defect and a digest of exactly the lines it names. Only
the fallback arm had a test. These run the real function on real git (the
`world` fixture of tests/test_redrive_hand_back_answers.py), with the intent
resolver and the stop for open questions stubbed, and assert every arm:
the typed site, the closed and repeated rows skipped, a row with no site
left out, an open question re-read after the stop, and no rows at all.
"""
from __future__ import annotations

import asyncio
import hashlib

from tests.test_redrive_hand_back_answers import (CODE_REL,  # noqa: F401
                                                  TEST_REL, world)

# Line 3 of the run's own test, as `world` commits it.
LINE_3 = '  expect(match({ code: "X" }, "code")).toBe(true);'


def _row(case: str, file: str, line: int) -> dict:
    return {"kind": "finding_unanswered", "where": f"{file}:{line}",
            "file": file, "line": line, "concrete_case": case,
            "why_ships_a_defect": "the task forbids it"}


def _qid(key: str, file: str, lo: int, hi: int, text: str) -> str:
    digest = hashlib.sha256("\0".join(
        (key, file, str(lo), str(hi), text)).encode()).hexdigest()[:8]
    return f"intent-run-test-defect-{key.removeprefix('solution-defect-')}-" \
        f"{digest}"


def _decide(leerie, w):
    return asyncio.run(leerie._redrive_run_test_defect_decisions(
        w.st, {}, {}, {}, w.rec, w.head))


def test_every_row_arm(leerie, world, monkeypatch):  # noqa: F811
    w = world
    K = leerie._solution_defect_key
    typed = _row("typed in the run's test", TEST_REL, 3)
    closed = _row("already driven", TEST_REL, 2)
    nosite = _row("in the code, no answer", CODE_REL, 2)
    opened = _row("its question stays open", TEST_REL, 4)
    # `typed` twice: one question per defect, not per row.
    rows = [typed, typed, closed, nosite, opened]
    monkeypatch.setattr(leerie, "_final_defects_record",
                        lambda _st: ({"residual_defects": rows}, "tree"))
    w.rec["defects_driven"] = [K(closed)]
    asked: list[tuple[str, dict]] = []

    async def resolve(_st, qid, question, ctx, *_a, **_k):
        asked.append((qid, ctx))
        return None if ctx["defect"] == K(opened) else "no"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)

    # The stop for open questions is where a person answers: the decision
    # is read again after it.
    def stop(st):
        st.data.setdefault("answers", {}).update(
            {q: "yes" for q, ctx in asked if ctx["defect"] == K(opened)})
    monkeypatch.setattr(leerie, "_stop_for_intent_questions", stop)
    out = _decide(leerie, w)
    typed_qid = _qid(K(typed), TEST_REL, 3, 3, LINE_3)
    assert [q for q, _ctx in asked][0] == typed_qid
    assert [ctx for _q, ctx in asked] == [
        {"defect": K(typed), "file": TEST_REL, "start_line": 3,
         "end_line": 3, "form": "run"},
        {"defect": K(opened), "file": TEST_REL, "start_line": 4,
         "end_line": 4, "form": "run"}]
    assert out == {
        K(typed): {"file": TEST_REL, "start_line": 3, "end_line": 3,
                   "intent_qid": typed_qid, "intent_decision": "no"},
        K(opened): {"file": TEST_REL, "start_line": 4, "end_line": 4,
                    "intent_qid": asked[1][0], "intent_decision": "yes"}}
    assert w.rec["run_test_defects"] == out


def test_no_residual_defects_clears_the_record(leerie, world, monkeypatch):  # noqa: F811
    w = world
    w.rec["run_test_defects"] = {"stale": {}}
    monkeypatch.setattr(leerie, "_final_defects_record",
                        lambda _st: ({"residual_defects": []}, "tree"))

    async def resolve(*_a, **_k):
        raise AssertionError("nothing to ask")
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    assert _decide(leerie, w) == {}
    assert w.rec["run_test_defects"] == {}
