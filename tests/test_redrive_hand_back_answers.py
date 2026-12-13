"""Every re-ask of a re-drive group's worker answers into the group's one
record, and only an attempt repeats (DESIGN §8 *Delivery re-drive* rule 1,
*A fixer answers every defect it is handed, typed*; *A defect the group's
own lines introduce is judged, and given back, in the round*: *A repeat is a
conflict, not another round — and only an attempt repeats*; #1144).

A target repository's run (TypeScript, leerie 0.113.282): a round's fix
broke the call form a test the run itself wrote used, the merge checks'
re-ask reverted the fix, and the own-defect hand-back's worker answered the
defect that came back `in_run_test`, naming the test's lines, and committed
nothing. Its answer was kept on the hand-back's own entry only; the settle
judged the same commit a second time and declared a conflict for a person,
so the run-written-test question (#1108) was never asked and the fix every
worker agreed on could never be kept.

Real git (the run's own repository, git blame of the round's commits), the
real `_redrive_answering_reasker`, `_own_defect_settle`,
`_redrive_own_defects` and `_redrive_run_test_defect_decisions`. Stubbed:
the worker's re-ask, the judge (`_own_defect_judge`), the latest judgment's
record (`_final_defects_record`) and the intent resolver. Synthetic text.
"""
from __future__ import annotations

import asyncio
import os
import types
from pathlib import Path

import pytest

from tests.conftest import (PerRepoFields, fake_run_state, init_git_repo,
                            run_git_repo_first)

TEST_REL = "src/flag.test.ts"
CODE_REL = "src/flag.ts"
DEFECT = {"kind": "finding_unanswered", "where": f"{CODE_REL}:2",
          "file": CODE_REL, "line": 2,
          "concrete_case": "a mode flag selects the match form",
          "why_ships_a_defect": "the task forbids flags that force a match"}
NEW = {"kind": "finding_unanswered", "where": f"{CODE_REL}:3",
       "file": CODE_REL, "line": 3,
       "concrete_case": "the repair's own second flag",
       "why_ships_a_defect": "the task forbids flags that force a match"}


class _St(PerRepoFields, types.SimpleNamespace):
    def save(self) -> None:
        pass


def _commit(repo: Path, rel: str, text: str, msg: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)
    run_git_repo_first(repo, "add", rel)
    run_git_repo_first(repo, "commit", "-q", "-m", msg)
    return run_git_repo_first(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """The run's repository: the base, the run's own commit adding a test
    (absent at the base) and code, then the round's commit writing the
    defect's line. The latest judgment of the round's commit reports it."""
    root = tmp_path / "state"
    fake = fake_run_state(root)
    alias = os.environ["LEERIE_REPO_ALIAS"]
    repo = init_git_repo(fake.run_dir / f"repo.{alias}")
    base = run_git_repo_first(repo, "rev-parse", "HEAD").stdout.strip()
    _commit(repo, TEST_REL,
            'import { match } from "./flag";\n'
            'it("matches by code", () => {\n'
            '  expect(match({ code: "X" }, "code")).toBe(true);\n'
            '});\n', "run: test")
    pre = _commit(repo, CODE_REL,
                  "export function match(v, by) {\n  return v;\n}\n",
                  "run: code")
    head = _commit(repo, CODE_REL,
                   "export function match(v, by) {\n"
                   "  return by === 'code' ? v.code : v;\n}\n", "round")
    key = leerie._solution_defect_key(DEFECT)
    rec: dict = {"rounds": [], "defects_handed": [key]}
    st = _St(run_dir=fake.run_dir, state_root=root, run_id="r1",
             repo_root=repo,
             data={"repos": {alias: {"base_sha": base}},
                   "conformance": {"_shipped": {
                       "sha": head, "residual_defects": [dict(DEFECT)]}},
                   "delivery_redrive": rec})
    ge = {"group": 0, "own_defects": [{"sha": head, "keys": [key]}],
          "own_defect_reasks": [{"post_sha": head, "defects": [key]}]}
    rec["rounds"].append({"round": 1, "groups": [ge]})
    drive = {"round": 1, "group": 0, "pre_sha": pre,
             "live": [{"kind": "unmet_item", "key": "item-0"}]}
    monkeypatch.setattr(leerie, "_final_defects_record", lambda _st: (
        {"residual_defects": list(st.data["conformance"]["_shipped"]
                                  ["residual_defects"])}, "tree"))
    judged: list[str] = []

    async def judge(*_a, **_k):
        judged.append("judge")
        raise AssertionError("judged a commit its hand-back did not move")
    monkeypatch.setattr(leerie, "_own_defect_judge", judge)
    return types.SimpleNamespace(st=st, rec=rec, ge=ge, drive=drive,
                                 repo=repo, key=key, head=head, pre=pre,
                                 judged=judged)


def _answer(w, leerie, answer: dict, kind: str = "defect") -> None:
    """The hand-back's worker returns `answer` for the own defect, through
    the group's reasker."""
    async def reask(_note: str, _kind: str = "clean") -> dict:
        return {"status": "complete",
                "defect_answers": [{"defect_key": w.key, **answer},
                                   {"defect_key": "solution-defect-foreign",
                                    "answer": "fixed"}]}
    asked = leerie._redrive_answering_reasker(reask, w.ge, w.drive["live"])
    asyncio.run(asked("note", kind))


def _settle(w, leerie) -> None:
    asyncio.run(leerie._own_defect_settle(
        None, w.st, {}, {}, {}, w.repo, w.rec, w.ge, w.drive, set()))


def test_an_in_run_test_hand_back_is_the_run_test_question_not_a_conflict(
        leerie, world, monkeypatch):
    """The issue's sequence on the settle: the hand-back answered
    `in_run_test` with the test's lines and committed nothing. Its answer is
    the group's; the unmoved commit is not judged again; no conflict is
    recorded; and the run-test question is asked of exactly those lines."""
    w = world
    _answer(w, leerie, {"answer": "in_run_test", "test_file": TEST_REL,
                        "start_line": 2, "end_line": 4,
                        "ran": "tsc: expected 1 argument, got 2"})
    assert w.ge["defect_answers"] == {w.key: {
        "answer": "in_run_test", "ran": "tsc: expected 1 argument, got 2",
        "test_file": TEST_REL, "start_line": 2, "end_line": 4}}
    _settle(w, leerie)
    assert w.judged == []
    assert w.rec.get("conflicts") is None
    assert w.key not in leerie._redrive_conflicted(w.rec)
    assert [o["keys"] for o in w.ge["own_defects"]] == [[w.key]]
    asked: list[dict] = []

    async def resolve(_st, qid, question, ctx, *_a, **_k):
        asked.append({"qid": qid, "ctx": ctx, "question": question})
        return "yes"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    out = asyncio.run(leerie._redrive_run_test_defect_decisions(
        w.st, {}, {}, {}, w.rec, w.head))
    [q] = asked
    suffix = w.key.removeprefix("solution-defect-")
    assert q["qid"].startswith(f"intent-run-test-defect-{suffix}-")
    assert (q["ctx"]["defect"], q["ctx"]["file"], q["ctx"]["start_line"],
            q["ctx"]["end_line"]) == (w.key, TEST_REL, 2, 4)
    assert 'expect(match({ code: "X" }, "code"))' in q["question"]
    assert out == {w.key: {"file": TEST_REL, "start_line": 2,
                           "end_line": 4, "intent_qid": q["qid"],
                           "intent_decision": "yes"}}
    assert w.rec["run_test_defects"] == out


@pytest.mark.parametrize("answer", ["not_attempted", "already_fixed"])
def test_an_answer_other_than_fixed_on_an_unmoved_commit_is_no_conflict(
        leerie, world, answer):
    """Neither `not_attempted` nor a claim is an attempt: nothing repeats,
    no conflict, the commit not judged again."""
    w = world
    _answer(w, leerie, {"answer": answer})
    _settle(w, leerie)
    assert w.judged == []
    assert w.rec.get("conflicts") is None


def test_a_fixed_answer_on_the_judged_commit_is_a_conflict(
        leerie, world):
    """`fixed`, and the commit already judged still carries it: a repeat,
    recorded as a conflict paired with each note the round was handed — from
    the gate's judgment, never a second one."""
    w = world
    _answer(w, leerie, {"answer": "fixed"})
    _settle(w, leerie)
    assert w.judged == []
    [c] = w.rec["conflicts"]
    assert c["own_defect"] is True
    assert c["pairs"] == [[w.key, "item-0"]]
    assert (c["round"], c["group"]) == (1, 0)
    assert [o["keys"] for o in w.ge["own_defects"]] == [[w.key]]


@pytest.mark.parametrize("answer,conflicted", [
    ("fixed", "both"), ("in_run_test", "new"), ("not_attempted", "new")])
def test_a_moved_commit_is_judged_and_only_attempts_and_new_defects_repeat(
        leerie, world, monkeypatch, answer, conflicted):
    """A hand-back that committed is judged again. The handed defect is a
    conflict only when answered `fixed`; a defect the repair's own commit
    wrote anew, which no one was shown, is one whatever the answer."""
    w = world
    extra = ({"test_file": TEST_REL, "start_line": 2, "end_line": 4}
             if answer == "in_run_test" else {})
    _answer(w, leerie, {"answer": answer, **extra})
    moved = _commit(w.repo, CODE_REL,
                    "export function match(v, by) {\n"
                    "  return by === 'code' ? v.code : v;\n"
                    "  // by2\n}\n", "repair")
    new_key = leerie._solution_defect_key(NEW)

    async def judge(*_a, **_k):
        w.judged.append("judge")
        return moved, [dict(DEFECT), dict(NEW)], {w.key, new_key}
    monkeypatch.setattr(leerie, "_own_defect_judge", judge)
    _settle(w, leerie)
    assert w.judged == ["judge"]
    assert [o["keys"] for o in w.ge["own_defects"]] == [
        [w.key], [w.key, new_key]]
    [c] = w.rec["conflicts"]
    want = [w.key, new_key] if conflicted == "both" else [new_key]
    assert c["pairs"] == [[k, "item-0"] for k in want]


def test_every_re_ask_answers_into_the_group_record(leerie, world):
    """Any gate's re-ask — the merge checks' here — is the same worker: its
    answer to a key the group was shown (a handed note or its own defect)
    replaces that key's; a key it was never shown is dropped."""
    w = world
    handed = leerie._solution_defect_key(NEW)
    w.drive["live"].append({"kind": "solution_defect", "key": handed})
    w.ge["defect_answers"] = {handed: {"answer": "not_attempted"}}

    async def reask(_note: str, _kind: str = "clean") -> dict:
        return {"defect_answers": [
            {"defect_key": handed, "answer": "fixed"},
            {"defect_key": w.key, "answer": "not_reproduced",
             "ran": "ran it"},
            {"defect_key": "solution-defect-foreign", "answer": "fixed"}]}
    asked = leerie._redrive_answering_reasker(reask, w.ge, w.drive["live"])
    res = asyncio.run(asked("note", "checks"))
    assert res["defect_answers"][0]["answer"] == "fixed"
    assert w.ge["defect_answers"] == {
        handed: {"answer": "fixed"},
        w.key: {"answer": "not_reproduced", "ran": "ran it"}}
