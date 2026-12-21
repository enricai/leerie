"""Two planners that run blind to each other plan the same work, and the plan
keeps it once (DESIGN §5 *Cross-domain surface overlap*).

A collision is two subtasks delivering the same work — the same artifact, the
same behaviour asserted, or the same commands run — in whatever files. It is
grounded by a file both name or by `same_work` quotes of both subtasks' own
words, and a drop never leaves a required item claimed by no subtask: the
dropped subtask's `process` claims move to its survivor, a `deliverable` claim
never does, and a drop that would uncover an item is refused, even when the
judge's retry loop runs out.

The plan below has the shape of the recorded run (#1410): the code planner adds
a case to an existing test file and plans the validation pass; the testing
planner plans the same assertions in a new file, and the same validation pass.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os

import pytest


def _sub(sid, title, intent, files, items, provides=()):
    return {"id": sid, "title": title, "intent": intent,
            "success_criteria_seed": intent, "repo": "app",
            "files_likely_touched": list(files), "provides": list(provides),
            "requires": [], "depends_on": [], "size": "small",
            "claims": {"sites": [], "items": [
                {"item_index": i, "kind": k} for i, k in items]}}


def _plans():
    return [
        {"domain": "bug-fixing", "status": "ready", "subtasks": [
            _sub("bugfix-001", "Raise EmptyHeaderError in the parser",
                 "Raise a typed EmptyHeaderError instead of a plain error "
                 "when the header is empty.", ["src/parser.py"],
                 [(0, "deliverable")], provides=["empty-header-error"]),
            _sub("bugfix-002", "Test: parser rejects an empty header",
                 "Add a case to the existing parser test asserting the "
                 "typed error on an empty header.", ["tests/test_parser.py"],
                 [(1, "deliverable")]),
            _sub("bugfix-003", "Run lint, typecheck and build",
                 "Run the prescribed validation commands and fix what they "
                 "report.", [], [(3, "process"), (4, "process")]),
        ]},
        {"domain": "testing", "status": "ready", "subtasks": [
            _sub("test-001", "Test the parser raises EmptyHeaderError",
                 "Add a parser unit test asserting EmptyHeaderError is "
                 "raised for an empty header.",
                 ["tests/unit/test_header_errors.py"],
                 [(1, "deliverable"), (2, "process")],
                 provides=["header-error-test"]),
            _sub("test-002", "Run lint, typecheck and build gates",
                 "Run lint, the type check and the build on the integrated "
                 "tree.", [], [(3, "process")]),
        ]},
    ]


def _drop(a, b, a_quote, b_quote, resolution="drop_b"):
    return {"a_sid": a, "b_sid": b, "artifact": "duplicate work",
            "artifact_paths": [], "resolution": resolution,
            "reason": "the same work, planned twice",
            "same_work": {"a_quote": a_quote, "b_quote": b_quote}}


def _verdict():
    return {"collisions": [
        _drop("bugfix-002", "test-001",
              "asserting the typed error on an empty header",
              "asserting EmptyHeaderError is raised for an empty header"),
        _drop("bugfix-003", "test-002", "Run lint, typecheck and build",
              "Run lint, typecheck and build gates"),
    ]}


class _St:
    def __init__(self):
        self.data = {"planning_worktree": "/nonexistent-planning-wt"}
        self.repo_root = os.getcwd()
        self.workers = 0

    def save(self):
        pass

    def bump_workers(self, caps):
        self.workers += 1


def _run_phase(leerie, monkeypatch, plans, answers, rounds=3):
    """The real `phase_overlap_judge`, real `_run_checked_loop` and real
    `check_overlap_judge_output`; only the worker is stubbed. Returns the
    phase's plans, the state and every payload the worker was sent."""
    sent: list[str] = []
    answers = list(answers)

    async def fake_claude_p(**kw):
        sent.append(kw["user_prompt"])
        return copy.deepcopy(answers.pop(0) if len(answers) > 1
                             else answers[0])

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    st = _St()
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": rounds},
        {"plan_overlap_judge": "sonnet"}, {"plan_overlap_judge": None}))
    return out, st, sent


def _ids(plans):
    return sorted(s["id"] for p in plans for s in p.get("subtasks") or [])


def _sub_of(plans, sid):
    return next(s for p in plans for s in p["subtasks"] if s["id"] == sid)


def test_same_assertions_in_two_files_are_grounded_by_their_words(
        leerie, tmp_path):
    """The duplicate pairs name no common file (and the validation pair names
    no file at all). Their quotes are each subtask's own words, so the
    judge's verdict raises nothing."""
    assert leerie.check_overlap_judge_output(
        _verdict(), _plans(), tmp_path) == []


def test_plan_reaches_waves_with_one_of_each_pair(leerie, monkeypatch):
    out, st, sent = _run_phase(leerie, monkeypatch, _plans(), [_verdict()])
    assert _ids(out) == ["bugfix-001", "bugfix-002", "bugfix-003"]
    # Accepted on the first round: no check fed anything back.
    assert len(sent) == 1
    # The kept subtasks carry the dropped ones' process claims, and only
    # those: test-001's deliverable item 1 was bugfix-002's already.
    assert _sub_of(out, "bugfix-002")["claims"]["items"] == [
        {"item_index": 1, "kind": "deliverable"},
        {"item_index": 2, "kind": "process"}]
    assert _sub_of(out, "bugfix-003")["claims"]["items"] == [
        {"item_index": 3, "kind": "process"},
        {"item_index": 4, "kind": "process"}]
    # The capability graph still resolves: the dropped tag is the survivor's.
    assert "header-error-test" in _sub_of(out, "bugfix-002")["provides"]
    assert [a["action"] for a in st.data["plan_overlap_applied"]] == [
        "drop_b", "drop_b"]


def test_the_judge_sees_each_subtasks_item_claims(leerie, monkeypatch):
    _, _, sent = _run_phase(leerie, monkeypatch, _plans(), [_verdict()])
    payload = sent[0].split("JUDGE INPUT:\n", 1)[1].rsplit("\n\nReturn", 1)[0]
    views = {v["id"]: v for v in json.loads(payload)["subtasks"]}
    assert views["test-001"]["item_claims"] == [
        {"item_index": 1, "kind": "deliverable"},
        {"item_index": 2, "kind": "process"}]
    assert views["bugfix-003"]["item_claims"] == [
        {"item_index": 3, "kind": "process"},
        {"item_index": 4, "kind": "process"}]


@pytest.mark.parametrize("quotes,why", [
    ({"a_quote": "asserting the typed error on an empty header",
      "b_quote": "asserting the typed error on an empty header"},
     "b_quote is a's words, not test-001's"),
    ({"a_quote": "typed error", "b_quote": "an empty"},
     "shorter than _AUDIT_QUOTE_MIN"),
    (None, "no quotes"),
])
def test_a_pair_sharing_no_file_without_its_own_words_is_ungrounded(
        leerie, tmp_path, quotes, why):
    c = _drop("bugfix-002", "test-001", "", "")
    if quotes is None:
        del c["same_work"]
    else:
        c["same_work"] = quotes
    issues = leerie.check_overlap_judge_output(
        {"collisions": [c]}, _plans(), tmp_path)
    assert [i.split(" — ")[0] for i in issues] == [
        "UNGROUNDED_COLLISION: collision bugfix-002 <-> test-001"], why


def test_subtasks_naming_no_file_are_grounded_only_by_quotes(
        leerie, tmp_path):
    c = _drop("bugfix-003", "test-002", "", "")
    del c["same_work"]
    issues = leerie.check_overlap_judge_output(
        {"collisions": [c]}, _plans(), tmp_path)
    assert [i.split(" — ")[0] for i in issues] == [
        "UNGROUNDED_COLLISION: collision bugfix-003 <-> test-002"]


def test_a_shared_file_grounds_without_quotes(leerie, tmp_path):
    plans = _plans()
    _sub_of(plans, "test-001")["files_likely_touched"] = [
        "./tests/test_parser.py"]
    c = _drop("bugfix-002", "test-001", "", "")
    del c["same_work"]
    assert leerie.check_overlap_judge_output(
        {"collisions": [c]}, plans, tmp_path) == []


def _uncovering_verdict():
    """Keeps test-001 and drops bugfix-002 — but bugfix-002 is the only
    subtask claiming deliverable item 5."""
    plans = _plans()
    _sub_of(plans, "bugfix-002")["claims"]["items"].append(
        {"item_index": 5, "kind": "deliverable"})
    return plans, {"collisions": [
        _drop("bugfix-002", "test-001",
              "asserting the typed error on an empty header",
              "asserting EmptyHeaderError is raised for an empty header",
              resolution="drop_a")]}


def test_a_drop_that_uncovers_an_item_is_fed_back(leerie, tmp_path):
    plans, verdict = _uncovering_verdict()
    issues = leerie.check_overlap_judge_output(verdict, plans, tmp_path)
    assert [i.split(" — ")[0] for i in issues] == [
        "DROP_UNCOVERS_ITEM: dropping bugfix-002"]
    assert "required item(s) [5]" in issues[0]


def test_a_drop_that_uncovers_an_item_is_refused_when_the_loop_runs_out(
        leerie, monkeypatch):
    """The judge repeats the drop every round; the loop returns its last
    output, and the phase must still not apply it."""
    plans, verdict = _uncovering_verdict()
    out, st, sent = _run_phase(leerie, monkeypatch, plans, [verdict])
    assert len(sent) >= 2  # the refusal was fed back first
    assert _ids(out) == ["bugfix-001", "bugfix-002", "bugfix-003",
                         "test-001", "test-002"]
    assert st.data["plan_overlap_applied"] == [
        {"action": "refused_uncovers_item", "dropped_sid": "bugfix-002",
         "items": [5]}]
    assert {"item_index": 5, "kind": "deliverable"} in _sub_of(
        out, "bugfix-002")["claims"]["items"]


def test_a_deliverable_claimed_only_by_a_subtask_that_writes_nothing_is_lost(
        leerie):
    """A `deliverable` claim counts only from a subtask that can change the
    tree (DESIGN §5 *A subtask that writes nothing delivers nothing*), so a
    `verification_only` survivor does not keep the item claimed."""
    plans = _plans()
    _sub_of(plans, "test-001")["verification_only"] = True
    verdict = {"collisions": [
        _drop("bugfix-002", "test-001", "x" * 20, "y" * 20,
              resolution="drop_a")]}
    assert leerie._drops_uncovering_items(plans, verdict["collisions"]) == {
        "bugfix-002": [1]}


def test_a_deliverable_left_with_only_process_claims_is_lost(leerie):
    """The survivor claims item 1 only as `process`. After the drop the item
    is still claimed, but no subtask delivers it, so the delivery re-drive
    would route it to nobody: the drop is refused."""
    plans = _plans()
    _sub_of(plans, "bugfix-002")["claims"]["items"] = [
        {"item_index": 1, "kind": "process"}]
    verdict = {"collisions": [
        _drop("bugfix-002", "test-001",
              "asserting the typed error on an empty header",
              "asserting EmptyHeaderError is raised for an empty header")]}
    assert leerie._drops_uncovering_items(plans, verdict["collisions"]) == {
        "test-001": [1]}


def test_a_multi_drop_gives_process_claims_to_every_survivor(leerie):
    plans = _plans()
    _sub_of(plans, "bugfix-003")["claims"]["items"].append(
        {"item_index": 7, "kind": "process"})
    plans[1]["subtasks"].append(_sub(
        "test-003", "Run the build", "Run the build on the tree.", [],
        [(3, "process")]))
    collisions = [
        {"a_sid": "test-002", "b_sid": "bugfix-003", "artifact": "a",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "test-003", "b_sid": "bugfix-003", "artifact": "b",
         "resolution": "drop_b", "reason": "r"},
    ]
    assert leerie._drops_uncovering_items(plans, collisions) == {}
    applied = leerie._apply_overlap_collisions(plans, collisions)
    assert [a["action"] for a in applied] == ["multi_drop_fanout"]
    for sid in ("test-002", "test-003"):
        got = {(c["item_index"], c["kind"])
               for c in _sub_of(plans, sid)["claims"]["items"]}
        assert got == {(3, "process"), (4, "process"), (7, "process")}, sid
