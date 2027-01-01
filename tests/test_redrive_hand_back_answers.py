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
real `_redrive_answering_reasker`, `_own_defect_settle` and
`_redrive_run_test_decisions`. Stubbed: the worker's re-ask, the
latest judgment's record (`_final_defects_record`) and the intent resolver;
the settle is handed the own defects the verdict's recorded `own_defects`
step reports (a commit the hand-back left unmoved is that step's, read and
never judged again: `tests/test_redrive_verdict_hands_back.py`). Synthetic
text.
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


# The round's commit: the defect's line (2) and a second line of its own (3).
ROUND = ("export function match(v, by) {\n"
         "  return by === 'code' ? v.code : v;\n"
         "  // round: second branch\n}\n")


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
    defect's line (2) and a second line (3). The latest judgment of the
    round's commit reports the defect, which the round's one own-defect
    hand-back named — its record as the hand-back keeps it, with its row."""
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
    head = _commit(repo, CODE_REL, ROUND, "round")
    key = leerie._solution_defect_key(DEFECT)
    rec: dict = {"rounds": [], "defects_handed": [key]}
    st = _St(run_dir=fake.run_dir, state_root=root, run_id="r1",
             repo_root=repo,
             data={"repos": {alias: {"base_sha": base}},
                   "conformance": {"_shipped": {
                       "sha": head, "residual_defects": [dict(DEFECT)]}},
                   "delivery_redrive": rec})
    ge = {"group": 0, "own_defects": [{"sha": head, "keys": [key]}],
          "own_defect_reasks": [{
              "post_sha": head, "defects": [key],
              "rows": [leerie._residual_defect_row(DEFECT)]}]}
    rec["rounds"].append({"round": 1, "groups": [ge]})
    drive = {"round": 1, "group": 0, "pre_sha": pre,
             "live": [{"kind": "unmet_item", "key": "item-0"}]}
    monkeypatch.setattr(leerie, "_final_defects_record", lambda _st: (
        {"residual_defects": list(st.data["conformance"]["_shipped"]
                                  ["residual_defects"])}, "tree"))
    return types.SimpleNamespace(st=st, rec=rec, ge=ge, drive=drive,
                                 repo=repo, key=key, head=head, pre=pre)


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


def _settle(w, leerie, own: list[dict] | None = None) -> list[dict]:
    """The settle of the judgment of the repo's HEAD, which reports `own`
    (by default the handed defect, still there), with what the repair's
    own commits wrote and which handed defects its lines are read from git
    (`_own_defects_rewritten`, `_own_defects_located`); returns the rows owed
    a first hand-back."""
    own = [dict(DEFECT)] if own is None else own
    head = run_git_repo_first(w.repo, "rev-parse", "HEAD").stdout.strip()
    rewritten = leerie._own_defects_rewritten(w.st, w.ge, own, head)
    return leerie._own_defect_settle(
        w.rec, w.ge, w.drive, own, rewritten=rewritten,
        located=leerie._own_defects_located(w.st, w.ge, own, rewritten))


def test_an_in_run_test_hand_back_is_the_run_test_question_not_a_conflict(
        leerie, world, monkeypatch):
    """The issue's sequence on the settle: the hand-back answered
    `in_run_test` with the test's lines and committed nothing. Its answer is
    the group's; no conflict is recorded; and the run-test question is
    asked of exactly those lines."""
    w = world
    _answer(w, leerie, {"answer": "in_run_test", "test_file": TEST_REL,
                        "start_line": 2, "end_line": 4,
                        "ran": "tsc: expected 1 argument, got 2"})
    assert w.ge["defect_answers"] == {w.key: {
        "answer": "in_run_test", "ran": "tsc: expected 1 argument, got 2",
        "test_file": TEST_REL, "start_line": 2, "end_line": 4}}
    _settle(w, leerie)
    assert w.rec.get("conflicts") is None
    assert w.key not in leerie._redrive_conflicted(w.rec)
    assert [o["keys"] for o in w.ge["own_defects"]] == [[w.key]]
    asked: list[dict] = []

    async def resolve(_st, qid, question, ctx, *_a, **_k):
        asked.append({"qid": qid, "ctx": ctx, "question": question})
        return "yes"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    out = asyncio.run(leerie._redrive_run_test_decisions(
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
    assert w.rec["run_test_notes"] == out


@pytest.mark.parametrize("answer", ["not_attempted", "already_fixed"])
def test_an_answer_other_than_fixed_on_an_unmoved_commit_is_no_conflict(
        leerie, world, answer):
    """Neither `not_attempted` nor a claim is an attempt: nothing repeats,
    no conflict."""
    w = world
    _answer(w, leerie, {"answer": answer})
    _settle(w, leerie)
    assert w.rec.get("conflicts") is None


def test_a_fixed_answer_on_the_judged_commit_is_a_conflict(
        leerie, world):
    """`fixed`, and the commit already judged still carries it: a repeat,
    recorded as a conflict paired with each note the round was handed."""
    w = world
    _answer(w, leerie, {"answer": "fixed"})
    _settle(w, leerie)
    [c] = w.rec["conflicts"]
    assert c["own_defect"] is True
    assert c["pairs"] == [[w.key, "item-0"]]
    assert (c["round"], c["group"]) == (1, 0)


@pytest.mark.parametrize("answer,conflicted", [
    ("fixed", "both"), ("in_run_test", "new"), ("not_attempted", "new")])
def test_only_attempts_and_new_defects_repeat(leerie, world, answer,
                                              conflicted):
    """A hand-back that committed is judged again, and that judgment
    reports the handed defect and one the repair's own commit wrote anew
    (NEW's line, blamed to the commit after the hand-back's). The handed
    defect is a conflict only when answered `fixed`; the new one, which no
    one was shown, is one whatever the answer."""
    w = world
    extra = ({"test_file": TEST_REL, "start_line": 2, "end_line": 4}
             if answer == "in_run_test" else {})
    _answer(w, leerie, {"answer": answer, **extra})
    _commit(w.repo, CODE_REL,
            "export function match(v, by) {\n"
            "  return by === 'code' ? v.code : v;\n"
            "  if (by === 'flag2') return v;\n}\n", "repair")
    new_key = leerie._solution_defect_key(NEW)
    assert _settle(w, leerie, [dict(DEFECT), dict(NEW)]) == []
    [c] = w.rec["conflicts"]
    want = [w.key, new_key] if conflicted == "both" else [new_key]
    assert c["pairs"] == [[k, "item-0"] for k in want]


def test_a_defect_no_repair_wrote_and_no_worker_saw_is_given_back(
        leerie, world):
    """#1534: the judgment after the hand-back reports, for the first time,
    a defect on lines the ROUND's commit wrote (before the hand-back),
    which the repair's own commit never touched. Its worker never saw it
    and no repair wrote it: it is no conflict, and it is returned — owed its
    first hand-back — while the handed defect answered `fixed` still is."""
    w = world
    _answer(w, leerie, {"answer": "fixed"})
    # The repair commits, adding a line after the round's.
    _commit(w.repo, CODE_REL, ROUND.replace("}\n", "  // repaired\n}\n"),
            "repair")
    # On the round's second line, not the handed defect's (2).
    missed = {**NEW, "where": f"{CODE_REL}:3", "line": 3,
              "concrete_case": "the round's own second branch"}
    missed_key = leerie._solution_defect_key(missed)
    head = run_git_repo_first(w.repo, "rev-parse", "HEAD").stdout.strip()
    # Over the whole round its line is the round's own ...
    assert leerie._defect_writers(leerie._git_at(leerie._run_repo(w.st)),
                                  head, missed, f"{w.pre}..{head}")
    # ... but not the repair's.
    assert leerie._own_defects_rewritten(w.st, w.ge, [missed], head) == []
    # ... nor the handed defect's lines.
    assert leerie._own_defects_located(w.st, w.ge, [missed], []) == {}
    owed = _settle(w, leerie, [dict(DEFECT), missed])
    assert [leerie._solution_defect_key(d) for d in owed] == [missed_key]
    [c] = w.rec["conflicts"]
    assert c["pairs"] == [[w.key, "item-0"]]
    assert missed_key not in leerie._redrive_conflicted(w.rec)


@pytest.mark.parametrize("answer", ["not_attempted", "fixed"])
def test_the_handed_defect_in_new_words_is_the_handed_defect(
        leerie, world, answer):
    """DESIGN §8 *Already handed back is a location, not a wording* (#1534's
    review): the judgment after the hand-back reports the handed defect's
    own line (2) in new words — a new key no hand-back named, on a line no
    repair wrote. It is the handed defect, read from its lines on the
    commit the hand-back was judged on: never owed another hand-back; open
    when its answer was `not_attempted`, a conflict (under its new key)
    when `fixed`."""
    w = world
    _answer(w, leerie, {"answer": answer})
    _commit(w.repo, CODE_REL, ROUND.replace("}\n", "  // repaired\n}\n"),
            "repair")
    reworded = {**DEFECT, "concrete_case": "a flag forces the match form"}
    new_key = leerie._solution_defect_key(reworded)
    assert new_key != w.key
    assert leerie._own_defects_located(w.st, w.ge, [reworded], []) == {
        new_key: [w.key]}
    assert _settle(w, leerie, [reworded]) == []
    if answer == "fixed":
        [c] = w.rec["conflicts"]
        assert c["pairs"] == [[new_key, "item-0"]]
    else:
        assert w.rec.get("conflicts") is None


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
