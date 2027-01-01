"""A pinned-case judge record is made again only when what decides it
changed, and only a judge call spends a group's batch (DESIGN §8 *A record
says whether a judge answered*, *A pinned case no verdict reads is no
evidence either way*; §6 *What leerie keeps is keyed on what it was made
from*; issue #1558, following #1543 and #1383).

After #1543 a record no judge call was made for (a side's source or a case's
facts unreadable) was made anew by every group and counted as newly
adjudicated, so ten such cases first in order spent the whole batch
(`_REDRIVE_CONTEST_TESTS_MAX`) of every group with no call, and a readable
case after them was never judged.

Real paths: `_redrive_task_required` → `_contradiction_verdict` over a real
git repository and a real installed view (the `Judged` world of
`test_redrive_judge_every_broken_case`). Stubbed: `claude_p`, and the facts
script's process boundary (`_probe_case_facts_placed`) for the cases it
cannot read.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from tests.conftest import run_git_repo_first
from tests.test_contradiction_judge import EXCLUSIVE
from tests.test_delivery_detection import _facts_for
from tests.test_redrive_judge_every_broken_case import _answer, _direct
# Its autouse isolation (B*'s host PSI pinned quiet, `_DEPS_INSTALLED`
# cleared) applies to every `World` here too.
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401

PROBE_CASE = "test_add_returns_the_sum"


def _world(leerie, tmp_path, monkeypatch):
    """The reviewer's world: eleven broken cases, in the order they are
    judged, whose first ten the facts script cannot read; a `claude_p`
    answering the judge `exclusive` and the resolver `no`; the facts reads
    and judge calls each recorded."""
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, m + 1)
    rows = sorted(rows, key=lambda r: r["id"])
    readable = rows[-1]["id"].split(" :: ", 1)[-1]
    reads: list[str] = []

    async def facts(st, tree, src, rel, case):
        reads.append(case)
        if case not in (readable, PROBE_CASE):
            return {"error": "facts_failed: no parser reads this file"}
        return {**_facts_for(Path(src).read_text()), "title": case}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", facts)

    async def claude_p(**kw):
        if kw["schema_key"] == "intent_resolver":
            return {"decision": "no.", "answer": "no", "status": "settled",
                    "evidence": [{"source": "task",
                                  "quote": "make add return the sum",
                                  "locator": "task.md"}]}
        assert kw["schema_key"] == "contradiction_judge", kw["schema_key"]
        [k] = {int(x) for x in re.findall(r"test_equal_(\d+)_is_zero",
                                          kw["user_prompt"])}
        calls.append(k)
        return _answer(EXCLUSIVE, k)
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    return w, calls, rows, probe, reads


def _group(leerie, w, rec, rows, probe, rnd):
    return asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {0: probe},
        rnd=rnd, gi=0))


def test_unreadable_cases_first_never_keep_a_readable_case_from_its_verdict(
        leerie, tmp_path, monkeypatch):
    """Ten unreadable cases first, one readable: the readable case is
    judged in the first group; the ten are read once and, their inputs and
    tree unchanged, never again in the three groups after; nothing is
    dropped — each stays a break no judge answered, pending."""
    w, calls, rows, probe, reads = _world(leerie, tmp_path, monkeypatch)
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    unreadable = {r["id"] for r in rows[:m]}
    readable = rows[-1]["id"]
    rec: dict = {}
    got = _group(leerie, w, rec, rows, probe, 1)
    # Judged in the first group, and the task contradicts it.
    assert list(got) == [readable]
    assert got[readable]["status"] == "exclusive"
    assert len(calls) == 1
    assert leerie._redrive_newly_judged(rec, 1, 0) == {readable}
    # Each side of each case read once: ten unreadable pinned cases, the
    # readable one, and the probe beside each.
    assert len(reads) == 2 * (m + 1)
    for rnd in (2, 3, 4):
        assert _group(leerie, w, rec, rows, probe, rnd) == {readable: got[
            readable]}
        assert leerie._redrive_newly_judged(rec, rnd, 0) == set()
    assert len(calls) == 1
    assert len(reads) == 2 * (m + 1)
    vs = rec["contradiction_verdicts"]
    # One record per case: the later groups read the first group's.
    assert sorted(str(v["case"]) for v in vs) == sorted(
        r["id"] for r in rows)
    assert {str(v["case"]) for v in vs
            if v.get("unjudged") == "facts_unreadable"
            and "status" not in v} == unreadable
    # Pending: no judge answered any of the ten.
    assert {str(v["case"]) for v in vs
            if leerie._contradiction_answered(v)} == {readable}


def test_an_unreadable_case_is_read_again_when_the_tree_changes(
        leerie, tmp_path, monkeypatch):
    """The facts script runs in the tree's view: a new commit there is a
    new input, so each unreadable case is read again — with no call, so
    still no batch spent."""
    w, calls, rows, probe, reads = _world(leerie, tmp_path, monkeypatch)
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    rec: dict = {}
    _group(leerie, w, rec, rows, probe, 1)
    assert len(reads) == 2 * (m + 1)
    first = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    (w.staging / "notes.txt").write_text("a later group's commit\n")
    run_git_repo_first(w.staging, "add", "notes.txt")
    run_git_repo_first(w.staging, "commit", "-qm", "later")
    second = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    assert first and second and first != second
    _group(leerie, w, rec, rows, probe, 2)
    # The ten read again, the answered readable case not.
    assert len(reads) == 2 * (m + 1) + 2 * m
    assert len(calls) == 1
    assert leerie._redrive_newly_judged(rec, 2, 0) == set()
    assert {v.get("tree") for v in rec["contradiction_verdicts"]
            if v.get("round") == 2} == {second}


def test_an_unreadable_probe_is_read_again_once_it_can_be_read(
        leerie, tmp_path, monkeypatch):
    """A probe that cannot be read is an input too: while it stays so, each
    case's `source_unreadable` record is read again with nothing spent; once
    it can be read, the readable case is judged."""
    w, calls, rows, probe, reads = _world(leerie, tmp_path, monkeypatch)
    path = Path(probe["dir"]) / probe["file"]
    text = path.read_text()
    path.unlink()
    rec: dict = {}
    for rnd in (1, 2):
        assert _group(leerie, w, rec, rows, probe, rnd) == {}
        assert leerie._redrive_newly_judged(rec, rnd, 0) == set()
    vs = rec["contradiction_verdicts"]
    assert len(vs) == len(rows)
    assert {v.get("unjudged") for v in vs} == {"source_unreadable"}
    assert all(v.get("key") for v in vs)
    assert reads == [] and calls == []
    path.write_text(text)
    got = _group(leerie, w, rec, rows, probe, 3)
    assert list(got) == [rows[-1]["id"]]
    assert len(calls) == 1


def test_an_answer_is_read_before_a_no_call_record_of_the_same_inputs(
        leerie, tmp_path, monkeypatch):
    """Facts unreadable on tree T, then read and answered on a later tree;
    back on T both records hold for the case's inputs: the answer is read,
    with no call and no facts run."""
    w, calls, rows, probe = _direct(leerie, tmp_path, monkeypatch, 1)
    readable = {"now": False}
    reads: list[str] = []

    async def facts(st, tree, src, rel, case):
        reads.append(case)
        if not readable["now"]:
            return {"error": "facts_failed: no parser reads this file"}
        return {**_facts_for(Path(src).read_text()), "title": case}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", facts)

    async def claude_p(**kw):
        if kw["schema_key"] == "intent_resolver":
            return {"decision": "no.", "answer": "no", "status": "settled",
                    "evidence": [{"source": "task",
                                  "quote": "make add return the sum",
                                  "locator": "task.md"}]}
        calls.append(1)
        return _answer(EXCLUSIVE, 1)
    monkeypatch.setattr(leerie, "claude_p", claude_p)

    rec: dict = {}
    assert _group(leerie, w, rec, rows, probe, 1) == {}
    (w.staging / "notes.txt").write_text("a later group's commit\n")
    run_git_repo_first(w.staging, "add", "notes.txt")
    run_git_repo_first(w.staging, "commit", "-qm", "later")
    readable["now"] = True
    got = _group(leerie, w, rec, rows, probe, 2)
    assert got[rows[0]["id"]]["status"] == "exclusive"
    run_git_repo_first(w.staging, "reset", "-q", "--hard", "HEAD~1")
    vs = rec["contradiction_verdicts"]
    assert [v.get("unjudged") for v in vs] == ["facts_unreadable", None]
    assert vs[0]["tree"] == asyncio.run(leerie._view_tree_sha(w.st,
                                                             w.staging))
    before = len(reads)
    again = _group(leerie, w, rec, rows, probe, 3)
    assert again == got
    assert len(calls) == 1 and len(reads) == before
    assert leerie._redrive_newly_judged(rec, 3, 0) == set()
