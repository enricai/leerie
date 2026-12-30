"""An unmet item whose fix a test the run wrote blocks is the run-test
question, as a defect's is (DESIGN §8 *A note located in a test the run wrote
is a question about that test*; #1471, the class of #1108 and #1144).

A target repository's run (TypeScript, leerie 0.113.431): the intent
resolver had ruled that a constraint item requires removing a defensive
fallback; two cases of a test the run itself wrote asserted exactly those
lines. The item's answers were `fixed`, `not_attempted` and
`contested_reading` alone, so every fixer across six rounds reverted its fix
and answered `contested_reading`, which exempts nothing, and the item was
handed back every round until the budget ran out.

The rule: an item's fixer names those lines with `in_run_test`; the lines
go to the intent resolver before the item is handed again; `yes` licenses
exactly them (one round may close it), `no` hands it with the test as its
contract, and a fixer that still names them under that `no` settles it —
handed to no later group.

Real git (the run's own repository, the `world` fixture of
tests/test_redrive_hand_back_answers.py: a test file the run added, absent
at its base), the real `_redrive_item_answers`, `_redrive_run_test_decisions`,
`_redrive_run_test_decided_note`, `_redrive_located_test_licence`,
`_redrive_record_run_test_settled`, `_redrive_record_turn` and
`_redrive_note`. Stubbed: the intent resolver and the latest judgment's
record. Synthetic text.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess

import pytest

from tests.test_redrive_hand_back_answers import (CODE_REL,  # noqa: F401
                                                  TEST_REL, _commit, world)

# Line 3 of the run's own test, as `world` commits it.
LINE_3 = '  expect(match({ code: "X" }, "code")).toBe(true);'


def _item() -> dict:
    """A process item read unmet by the judge on a code line (not a test's),
    as `open_items()` hands it."""
    return {"kind": "unmet_item", "key": "item-5", "item_index": 5,
            "item": "No defensive fallbacks in the change",
            "evidence": "match() keeps a fallback the task removes",
            "by": ["judge"], "process": True, "evidence_keys": ["judge"],
            "locations": [{"path": CODE_REL, "start_line": 2,
                           "end_line": 2}],
            "location_owners": [["feat-001"]], "reading": "r0"}


def _answered(leerie, w, raw: list[dict]) -> dict:
    """The group's typed item answers, recorded as `_redrive_drive_and_gates`
    records them."""
    got = leerie._redrive_item_answers(raw, [_item()])
    w.ge["item_answers"] = got
    return got


def _in_run_test(lo: int = 3, hi: int = 3) -> list[dict]:
    return [{"item_key": "5:judge", "answer": "in_run_test",
             "reason": "a run-added test pins the fallback",
             "test_file": TEST_REL, "start_line": lo, "end_line": hi}]


def _decide(leerie, w, monkeypatch, decision: str | None) -> tuple[dict,
                                                                 list]:
    asked: list[tuple[str, dict, str]] = []

    async def resolve(_st, qid, question, ctx, *_a, **_k):
        asked.append((qid, ctx, question))
        return decision
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions",
                        lambda _st: None)
    out = asyncio.run(leerie._redrive_run_test_decisions(
        w.st, {}, {}, {}, w.rec, w.head, [_item()]))
    return out, asked


def test_an_item_answer_keeps_the_run_written_lines_it_names(leerie):
    """`in_run_test` is an item answer, kept with its lines; one naming no
    lines names nothing to decide and is dropped."""
    assert "in_run_test" in leerie.REDRIVE_ITEM_ANSWERS
    got = leerie._redrive_item_answers(
        _in_run_test(3, 1) + [{"item_key": "5:untouched_paths",
                               "answer": "in_run_test"}],
        [{**_item(), "evidence_keys": ["judge", "untouched_paths"]}])
    assert got == {"5:judge": {
        "answer": "in_run_test", "reason": "a run-added test pins the "
        "fallback", "test_file": TEST_REL, "start_line": 3, "end_line": 3}}
    schema = leerie.SCHEMAS["implementer"]["properties"]["item_answers"]
    assert set(schema["items"]["properties"]) >= {
        "test_file", "start_line", "end_line"}


def test_a_yes_hands_the_item_with_exactly_those_lines_licensed(
        leerie, world, monkeypatch):  # noqa: F811
    """The item's `in_run_test` answer is asked about by reading its lines;
    `yes` hands it with them, and a round changing only them keeps the run's
    test — the change the six rounds could never keep."""
    w = world
    _answered(leerie, w, _in_run_test())
    out, asked = _decide(leerie, w, monkeypatch, "yes")
    digest = hashlib.sha256("\0".join(
        ("item-5", TEST_REL, "3", "3", LINE_3)).encode()).hexdigest()[:8]
    qid = f"intent-run-test-item-5-{digest}"
    # The defect, located in the code with no answer of its own, is not
    # asked about; the item is, once.
    assert [(q, c) for q, c, _t in asked] == [
        (qid, {"note": "item-5", "file": TEST_REL, "start_line": 3,
               "end_line": 3, "form": "run"})]
    question = asked[0][2]
    assert "No defensive fallbacks in the change" in question
    assert LINE_3 in question
    assert out == {"item-5": {"file": TEST_REL, "start_line": 3,
                              "end_line": 3, "intent_qid": qid,
                              "intent_decision": "yes"}}
    assert w.rec["run_test_notes"] == out
    n = leerie._redrive_run_test_decided_note(_item(), w.rec)
    assert n["run_test"] == {"file": TEST_REL, "start_line": 3,
                             "end_line": 3, "intent_qid": qid,
                             "decision": "change_to_agree"}
    # The round's change to line 3 alone is licensed; without the decision
    # it is a breach, and a change past line 3 is one too.
    post = _commit(w.repo, TEST_REL,
                   'import { match } from "./flag";\n'
                   'it("matches by code", () => {\n'
                   '  expect(match({ code: "X" }, "code")).toBe("X");\n'
                   '});\n', "round 2: the test's line agrees")
    assert leerie._redrive_located_test_licence(
        w.repo, w.head, post, [n]) == [TEST_REL]
    assert leerie._redrive_located_test_licence(
        w.repo, w.head, post, [_item()]) == []
    past = _commit(w.repo, TEST_REL,
                   'import { match } from "./flag";\n'
                   'it("matches by any code", () => {\n'
                   '  expect(match({ code: "X" }, "code")).toBe("X");\n'
                   '});\n', "round 2: and a line it was not licensed")
    assert leerie._redrive_located_test_licence(
        w.repo, w.head, past, [n]) == []
    # And the worker is shown the decision on the item's own entry.
    text = leerie._redrive_note([n], rnd=2, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    arr, _ = json.JSONDecoder().raw_decode(text[text.index("\n[") + 1:])
    assert arr[0]["run_test"] == {"test_file": TEST_REL, "start_line": 3,
                                  "end_line": 3,
                                  "decision": "change_to_agree"}
    assert "RUN-WRITTEN TEST LINES: a solution_defect or unmet_item" in text
    assert "`in_run_test` — the change the evidence asks for" in text


def test_an_open_question_hands_the_item_to_no_group(
        leerie, world, monkeypatch):  # noqa: F811
    w = world
    _answered(leerie, w, _in_run_test())
    out, _asked = _decide(leerie, w, monkeypatch, None)
    assert out["item-5"]["intent_decision"] is None
    assert leerie._redrive_run_test_decided_note(_item(), w.rec) is None
    # An item no fixer named run-written lines for is handed as it was.
    w.ge["item_answers"] = {}
    out, asked = _decide(leerie, w, monkeypatch, "yes")
    assert out == {} and asked == []
    assert leerie._redrive_run_test_decided_note(_item(), w.rec) == _item()


def test_a_no_answered_in_run_test_again_is_settled_until_the_lines_change(
        leerie, world, monkeypatch):  # noqa: F811
    """Ruled to stand, the item is handed once with the test as its
    contract; its fixer naming the same lines again settles it, and only a
    change to those lines (a new question) hands it again."""
    w = world
    _answered(leerie, w, _in_run_test())
    _decide(leerie, w, monkeypatch, "no")
    n = leerie._redrive_run_test_decided_note(_item(), w.rec)
    assert n["run_test"]["decision"] == "keep_what_it_asserts"
    # A fixer that tried another way settles nothing.
    w.ge["item_answers"] = {"5:judge": {"answer": "fixed"}}
    assert leerie._redrive_record_run_test_settled(
        w.rec, w.ge, [n], 2, 0) == []
    assert leerie._redrive_run_test_decided_note(_item(), w.rec) is not None
    _answered(leerie, w, _in_run_test())
    assert leerie._redrive_record_run_test_settled(
        w.rec, w.ge, [n], 2, 0) == ["item-5"]
    assert w.rec["run_test_settled"]["item-5"] == {
        "reason": "run_test_keeps_what_it_asserts",
        "intent_qid": n["run_test"]["intent_qid"], "file": TEST_REL,
        "start_line": 3, "end_line": 3, "round": 2, "group": 0}
    assert leerie._redrive_run_test_decided_note(_item(), w.rec) is None
    # Once, not per group.
    assert leerie._redrive_record_run_test_settled(
        w.rec, w.ge, [n], 3, 0) == []
    # Those lines changed: a new question, read as it is.
    w.head = _commit(w.repo, TEST_REL,
                     'import { match } from "./flag";\n'
                     'it("matches by code", () => {\n'
                     '  expect(match({ code: "Y" }, "code")).toBe(true);\n'
                     '});\n', "a later round's change")
    _decide(leerie, w, monkeypatch, "no")
    assert leerie._redrive_run_test_decided_note(_item(), w.rec) is not None


def _question_keys(leerie, w, ge: dict) -> set[str]:
    """The group's `in_run_test` answers that are a question, as
    `_redrive_group_verdict` reads them at the group's head."""
    return leerie._redrive_run_test_answer_keys(
        w.repo, leerie._diff_base(w.st), w.head, ge)


def test_an_in_run_test_answer_closes_nothing_of_the_items_reading(
        leerie, world):  # noqa: F811
    """An item answered `in_run_test` is the question, not an answered
    reading: the next round still hands it (with its decision), where a
    `contested_reading` turn closes it at its reading."""
    n = _item()
    ge = {"item_answers": {"5:judge": {"answer": "in_run_test",
                                       "test_file": TEST_REL,
                                       "start_line": 3, "end_line": 3}}}
    assert _question_keys(leerie, world, ge) == {"5:judge"}
    leerie._redrive_record_turn(ge, [n], _question_keys(leerie, world, ge))
    assert "answered" not in ge and "unmoved" not in ge
    ge = {"item_answers": {"5:judge": {"answer": "contested_reading"}}}
    leerie._redrive_record_turn(ge, [n], _question_keys(leerie, world, ge))
    assert set(ge["answered"].values()) == {"r0"}
    # And `in_run_test` is no untried key: it is not asked again in-round.
    assert leerie._redrive_untried_item_keys(
        [n], {"5:judge": {"answer": "in_run_test"}}) == []


def test_an_in_run_test_answer_closes_its_note_for_its_round_alone(
        leerie, world):  # noqa: F811
    """A later group of the same round is not handed the note before its
    question is asked; the next round's start sees it open."""
    n = _item()
    ge = {"pre_sha": "c0", "item_answers": {"5:judge": {
        "answer": "in_run_test", "test_file": TEST_REL, "start_line": 3,
        "end_line": 3}}}
    leerie._redrive_record_turn(ge, [n], _question_keys(leerie, world, ge))
    rec = {"rounds": [{"round": 2, "groups": [ge]}]}
    assert ge["run_test_asked"] == leerie._redrive_asks(n)
    assert leerie._redrive_is_answered(
        n, leerie._redrive_answered(rec, "c1", 3, 2))
    assert not leerie._redrive_is_answered(
        n, leerie._redrive_answered(rec, "c1", 3, 3))
    assert not leerie._redrive_is_answered(
        n, leerie._redrive_answered(rec, "c1", 3))


# --- The real re-drive loop -------------------------------------------------

RUN_REL = "src/a.test.ts"
RUN_OLD = "expect(a(null)).toEqual([]);\n"
RUN_NEW = "expect(a([])).toEqual([]);\n"
ITEM = {"item": "a keeps no defensive fallback", "span": "S1",
        "verifiability": "tree"}


def test_the_re_drive_hands_the_decided_item_and_keeps_its_licensed_round(
        leerie, tmp_path, monkeypatch):
    """#1471's shape on the real `_run_delivery_redrive` (the `World` of
    tests/test_delivery_redrive.py: real git, State, run repository, group
    loop and added-test rule; `claude_p`, the held-out evaluation and the
    delivery judge's model call stubbed). Round 1's fixer finds that the
    fix the judge's reading asks for breaks a line of a test the run added
    and answers `in_run_test`; the line is asked about once, ruled `yes`;
    round 2's group is handed the item with that line licensed, changes it
    and the code, and is kept — the item reads met."""
    from pathlib import Path

    from tests.test_delivery_redrive import World, _git
    w = World(leerie, tmp_path, n_sets=0, items=[ITEM],
              unmet=[{"item_index": 0, "item": ITEM["item"],
                      "evidence": "a() coalesces null", "by": ["judge"]}],
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    (w.staging / RUN_REL).write_text(RUN_OLD)
    _git(w.staging, "add", RUN_REL)
    _git(w.staging, "commit", "-qm", "the run's own test")
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "item": ITEM["item"], "verdict": "unmet",
         "by": ["judge"]}]
    w.st.data["delivery_gate"]["final_sha"] = _git(w.staging, "rev-parse",
                                                   "HEAD")
    w.st.data["delivery_gate"]["final_tree"] = _git(
        w.staging, "rev-parse", "HEAD^{tree}")
    w.st.save()
    w.install(monkeypatch)
    w.caps["subtask_redrive_rounds"] = 5
    prompts: list[str] = []
    resolved: list[dict] = []

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "intent_resolver":
            resolved.append(kw)
            return {"task_asks": "none", "base_has_it": True,
                    "decision": "yes.", "answer": "yes",
                    "status": "settled",
                    "evidence": [{"source": "task", "quote": "fix it",
                                  "locator": "task.md"}]}
        assert kw["sid"].startswith("delivery-redrive"), kw["sid"]
        prompts.append(kw["user_prompt"])
        if len(prompts) == 1:
            return {"status": "complete", "summary": "blocked",
                    "item_answers": [{
                        "item_key": "0:judge", "answer": "in_run_test",
                        "test_file": RUN_REL, "start_line": 1,
                        "end_line": 1}]}
        (w.staging / RUN_REL).write_text(RUN_NEW)
        w.write("export const a = 1; // ITEM\n", "no fallback")
        return {"status": "complete", "summary": "done",
                "item_answers": [{"item_key": "0:judge",
                                  "answer": "fixed"}]}

    async def fake_judge(task, its, staging, st, caps, models, efforts,
                         phase_label, **kw):
        text = (Path(staging) / "src" / "a.ts").read_text()
        return ([] if "ITEM" in text else
                [{"item_index": 0, "item": ITEM["item"],
                  "evidence": "a() still coalesces null"}]), 1, None
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    w.run()
    rec = w.st.data["delivery_redrive"]
    groups = [g for r in rec["rounds"] for g in r["groups"]
              if "skipped" not in g]
    g1, g2 = groups
    assert g1["item_answers"] == {"0:judge": {
        "answer": "in_run_test", "test_file": RUN_REL, "start_line": 1,
        "end_line": 1}}
    # Asked once, about exactly that line, before round 2 was handed it.
    [q] = resolved
    assert "a keeps no defensive fallback" in q["user_prompt"]
    assert RUN_OLD.rstrip() in q["user_prompt"]
    [qid] = [k for k in w.st.data.get("intent_questions") or {}
             if k.startswith("intent-run-test-")]
    assert qid.startswith("intent-run-test-item-0-")
    # Met once round 2 is kept, the item is no open note: nothing is left
    # to decide.
    assert rec["run_test_notes"] == {}
    assert len(prompts) == 2
    assert '"decision": "change_to_agree"' not in prompts[0]
    assert '"decision": "change_to_agree"' in prompts[1]
    assert "RUN-WRITTEN TEST LINES:" in prompts[1]
    # Round 2's change to the licensed line is kept, and the item is met.
    assert not g2.get("added_test_breach")
    assert not g2.get("rolled_back"), g2.get("rollback_reason")
    assert _git(w.staging, "show", f"{g2['post_sha']}:{RUN_REL}") == \
        RUN_NEW.rstrip()
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert not rec.get("run_test_settled")


# --- A ruling covers only what its question showed --------------------------
#
# The reviewer's shape (PR #1477): a fixer names lines 1-100000 of a long
# test the run wrote; the question shows the lines' text up to its bound,
# and a `yes` licensed the whole named range — every assertion past what the
# resolver read, including one guarding another required item. Measured on
# the saved state of #1471's run: a 125-line run-written test, the question
# showed 68 lines, the licence was (1, 100000).

GUARD_LINE = 150
GUARD = '  expect(match({ code: "GUARD" }, "code")).toBe("item 7 holds");'


def _long_run_test(leerie, w) -> list[str]:
    """Commit a 200-line version of the run's own test (still absent at the
    base), its line 150 an assertion guarding another required item. Moves
    `w.head` to it."""
    lines = ['import { match } from "./flag";']
    for i in range(2, 201):
        lines.append(GUARD if i == GUARD_LINE else
                     f'  expect(match({{ code: "C{i:03d}" }}, "code"))'
                     '.toBe(true);')
    w.head = _commit(w.repo, TEST_REL, "\n".join(lines) + "\n",
                     "run: a long test")
    return lines


def _shown_end(lines: list[str], bound: int) -> int:
    """The last whole line from line 1 whose text fits `bound`."""
    end = 0
    while len("\n".join(lines[:end + 1])) <= bound:
        end += 1
    return end


def test_a_yes_licenses_only_the_lines_its_question_showed(
        leerie, world, monkeypatch):  # noqa: F811
    """An item's `in_run_test` answer naming lines 1-100000: the question
    shows the whole lines that fit its bound, and the ruling — recorded,
    handed and licensed — covers exactly those; the guarding assertion past
    them is in neither the question nor the licence, and a round changing it
    is a breach."""
    w = world
    lines = _long_run_test(leerie, w)
    end = _shown_end(lines, leerie.RUN_TEST_QUESTION_CHARS)
    assert 1 < end < GUARD_LINE
    _answered(leerie, w, _in_run_test(1, 100000))
    out, asked = _decide(leerie, w, monkeypatch, "yes")
    shown = "\n".join(lines[:end])
    digest = hashlib.sha256("\0".join(
        ("item-5", TEST_REL, "1", str(end), shown)).encode()).hexdigest()[:8]
    qid = f"intent-run-test-item-5-{digest}"
    assert out == {"item-5": {"file": TEST_REL, "start_line": 1,
                              "end_line": end, "intent_qid": qid,
                              "intent_decision": "yes"}}
    question = asked[0][2]
    assert f"lines 1-{end} of `{TEST_REL}`" in question
    assert (question.split("Those lines read:\n", 1)[1]
            .startswith(shown + "\n"))
    assert lines[end] not in question and GUARD not in question
    n = leerie._redrive_run_test_decided_note(_item(), w.rec)
    assert leerie._redrive_located_ranges([n])[TEST_REL] == [(1, end)]
    # From the long test, a round changing the guarding assertion is
    # outside the licence; one changing a shown line is inside it.
    pre = w.head
    guard_changed = lines[:GUARD_LINE - 1] + [
        GUARD.replace("item 7 holds", "loosened")] + lines[GUARD_LINE:]
    guard_post = _commit(w.repo, TEST_REL, "\n".join(guard_changed) + "\n",
                         "round: rewrites an assertion the resolver never "
                         "read")
    assert leerie._redrive_located_test_licence(
        w.repo, pre, guard_post, [n]) == []
    _commit(w.repo, TEST_REL, "\n".join(lines) + "\n", "back")
    shown_changed = [lines[0], lines[1].replace("true", "false")] + lines[2:]
    shown_post = _commit(w.repo, TEST_REL,
                         "\n".join(shown_changed) + "\n",
                         "round: changes a shown line")
    assert leerie._redrive_located_test_licence(
        w.repo, pre, shown_post, [n]) == [TEST_REL]


def test_a_defects_typed_location_is_asked_only_as_far_as_shown(
        leerie, world, monkeypatch):  # noqa: F811
    """The same rule on a solution defect's typed location (#1108): a
    defect located at lines 1-100000 of the run's long test is asked about,
    and licensed, only as far as its question shows."""
    w = world
    lines = _long_run_test(leerie, w)
    end = _shown_end(lines, leerie.RUN_TEST_QUESTION_CHARS)
    located = {**w.st.data["conformance"]["_shipped"]["residual_defects"][0],
               "where": f"{TEST_REL}:1", "file": TEST_REL, "line": 1,
               "line_end": 100000}
    w.st.data["conformance"]["_shipped"]["residual_defects"] = [located]
    key = leerie._solution_defect_key(located)
    asked: list[tuple[str, dict, str]] = []

    async def resolve(_st, qid, question, ctx, *_a, **_k):
        asked.append((qid, ctx, question))
        return "yes"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions",
                        lambda _st: None)
    out = asyncio.run(leerie._redrive_run_test_decisions(
        w.st, {}, {}, {}, w.rec, w.head, []))
    assert (out[key]["start_line"], out[key]["end_line"]) == (1, end)
    assert [(c["start_line"], c["end_line"]) for _q, c, _t in asked] == [
        (1, end)]
    assert GUARD not in asked[0][2]
    n = leerie._redrive_run_test_decided_note(
        {"kind": "solution_defect", "key": key}, w.rec)
    assert leerie._redrive_located_ranges([n])[TEST_REL] == [(1, end)]


def test_lines_past_the_files_end_are_no_licence(
        leerie, world, monkeypatch):  # noqa: F811
    """A range running past the file's end covers its last line; one
    starting past it names no line, so no question is asked."""
    w = world
    _answered(leerie, w, _in_run_test(3, 100000))
    out, _asked = _decide(leerie, w, monkeypatch, "yes")
    assert (out["item-5"]["start_line"], out["item-5"]["end_line"]) == (3, 4)
    _answered(leerie, w, _in_run_test(5, 100000))
    out, asked = _decide(leerie, w, monkeypatch, "yes")
    assert out == {} and asked == []


def test_an_in_run_test_answer_that_is_no_question_closes_like_any_answer(
        leerie, world):  # noqa: F811
    """An `in_run_test` answer naming a file that is no test the run added
    (here the run's code file) or lines past the test's end is no question: no ruling will ever come, so its
    turn closes the note as an unmoved turn does — it is not handed round
    after round until the budget runs out."""
    w = world
    n = _item()
    for site in ({"test_file": CODE_REL, "start_line": 1, "end_line": 1},
                 {"test_file": TEST_REL, "start_line": 9, "end_line": 9}):
        ge = {"pre_sha": "c0", "no_change": True, "item_answers": {
            "5:judge": {"answer": "in_run_test", **site}}}
        keys = _question_keys(leerie, w, ge)
        assert keys == set()
        leerie._redrive_record_turn(ge, [n], keys)
        assert "run_test_asked" not in ge
        assert ge["unmoved"] == leerie._redrive_asks(n)
        rec = {"rounds": [{"round": 2, "groups": [ge]}]}
        # Closed past its own round, on the tree it left as it was.
        assert leerie._redrive_is_answered(
            n, leerie._redrive_answered(rec, "c0", 1, 3))


# Characters `str.splitlines` (or a newline-translating read) cuts a line at
# that git does not: a form feed, a vertical tab, a lone carriage return,
# NEL and the Unicode line separator (DESIGN §12 *A line number is git's*).
NOT_GITS_LINE_BREAKS = ["\x0c", "\x0b", "\r", "\x85", " "]


@pytest.mark.parametrize("sep", NOT_GITS_LINE_BREAKS,
                         ids=["form-feed", "vtab", "lone-cr", "nel",
                              "u2028"])
def test_the_line_shown_is_the_line_licensed(leerie, world, monkeypatch,
                                             sep):  # noqa: F811
    """The run's test carries `sep` inside line 2 and a fixer names line 9:
    the question shows git's line 9 — the line its licence, read from git's
    hunks, covers — and a round changing line 9 is inside that licence while
    one changing line 8 is outside it (the reviewer's probe: a form feed on
    line 2, line 8 shown, line 9 licensed)."""
    w = world
    lines = ['import { match } from "./flag";',
             f'// section{sep}two']
    lines += [f'  expect(match({{ code: "L{i}" }}, "code")).toBe(true);'
              for i in range(3, 13)]
    w.head = _commit(w.repo, TEST_REL, "\n".join(lines) + "\n",
                     "run: a test with a separator git does not count")
    blob = subprocess.run(["git", "-C", str(w.repo), "show",
                           f"{w.head}:{TEST_REL}"], capture_output=True,
                          check=True).stdout.decode()
    git_line_9 = blob.split("\n")[8]
    assert git_line_9 == lines[8] and '"L9"' in git_line_9
    _answered(leerie, w, _in_run_test(9, 9))
    out, asked = _decide(leerie, w, monkeypatch, "yes")
    assert (out["item-5"]["start_line"], out["item-5"]["end_line"]) == (9, 9)
    question = asked[0][2]
    assert (question.split("Those lines read:\n", 1)[1]
            .startswith(git_line_9 + "\n"))
    assert lines[7] not in question
    n = leerie._redrive_run_test_decided_note(_item(), w.rec)
    assert leerie._redrive_located_ranges([n])[TEST_REL] == [(9, 9)]
    pre = w.head
    nine = _commit(w.repo, TEST_REL, "\n".join(
        lines[:8] + [lines[8].replace("true", "false")] + lines[9:]) + "\n",
        "round: changes the line shown")
    assert leerie._redrive_located_test_licence(
        w.repo, pre, nine, [n]) == [TEST_REL]
    _commit(w.repo, TEST_REL, "\n".join(lines) + "\n", "back")
    eight = _commit(w.repo, TEST_REL, "\n".join(
        lines[:7] + [lines[7].replace("true", "false")] + lines[8:]) + "\n",
        "round: changes a line the resolver was never shown")
    assert leerie._redrive_located_test_licence(
        w.repo, pre, eight, [n]) == []
