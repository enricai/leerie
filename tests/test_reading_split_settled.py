"""Reads that split on unchanged lines are a reading of the task, asked once
(DESIGN §8; §11 source (f); #809).

A whole-change constraint item was read on seven trees. Its unmet votes
always quoted the same lines and its met votes quoted those lines too and
called them fine. Every read returned its own 2-of-3 majority and replaced
the verdict before it, so the verdict was whichever draw came last: the run
ended `unconverged` on lines four reads and one full vote had called met.

These drive the real `_delivery_judge_unmet` over a real git tree, with only
the worker calls (`claude_p`) and the resolver's checkout stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess

import pytest

from tests.stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,
                                _delivery_tree)

TASK = "Fix the beacon. Use made-up domains in every example."
OTHER_LINE = "    return value"


def _commit(tree, name, text):
    p = tree / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    subprocess.run(["git", "-C", str(tree), "add", name], check=True)
    subprocess.run(["git", "-C", str(tree), "-c", "user.email=t@t", "-c",
                    "user.name=t", "commit", "-q", "-m", name], check=True)
    return subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _vote(met, line=1, quote=DELIVERY_CITED_LINE):
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": "names no provider", "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0,
                       "cites": [{"path": DELIVERY_CITED_FILE,
                                  "line_start": line, "line_end": line,
                                  "quote": quote}]}]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, answer="no",
                 status="settled"):
        self.leerie = leerie
        self.tree = _delivery_tree(tmp_path / "t")
        self.st = leerie.State(tmp_path / "s", "r")
        self.st.data = {"task": TASK, "worker_count": 0}
        self.draws: list[dict] = []
        self.resolver_calls: list[str] = []
        self.n = 0

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                self.resolver_calls.append(kw["user_prompt"])
                return {"decision": f"{answer}: the task proposes it",
                        "answer": answer, "task_asks": "all",
                        "base_has_it": False, "status": status,
                        "evidence": [{"source": "task",
                                      "quote": "Use made-up domains",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def read(self, votes, change=None):
        """One judge read on a new commit (an unrelated file, or `change`
        to the cited file), the samples drawn in order."""
        self.n += 1
        if change is None:
            _commit(self.tree, f"other{self.n}.txt", f"{self.n}\n")
        else:
            _commit(self.tree, DELIVERY_CITED_FILE, change)
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        details: dict = {}
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            TASK, [{"item": "names no provider"}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details=details))
        assert self.draws == []
        return [u["item_index"] for u in unmet], details.get(0) or {}

    def splits(self):
        return {q: v for q, v in
                (self.st.data.get("intent_questions") or {}).items()
                if v.get("source") == "split"}


U, M = (lambda: _vote(False)), (lambda: _vote(True))


def test_a_split_on_unchanged_lines_is_asked_once_and_no_keeps_it_met(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    assert w.read([U(), U(), U()])[0] == [0]
    assert w.splits() == {}
    unmet, d = w.read([M()])
    assert unmet == []
    qs = w.splits()
    assert len(qs) == 1 and len(w.resolver_calls) == 1
    (qid, q), = qs.items()
    assert q["context"]["item_index"] == 0
    assert q["context"]["lines"] == [{
        "path": DELIVERY_CITED_FILE, "text": DELIVERY_CITED_LINE,
        "sha": q["context"]["reads"][0]["sha"], "first": 1, "last": 1}]
    assert [r["verdict"] for r in q["context"]["reads"]] == ["unmet", "met"]
    assert DELIVERY_CITED_LINE in q["question"]
    assert d["reading_split"]["qid"] == qid
    # The draw that decided the run before: 2 of 3 unmet on the same line.
    # The ruling decides it, and the resolver is not asked again.
    unmet, d = w.read([U(), U(), M()])
    assert unmet == []
    assert d["reading_split"] == {
        "qid": qid, "decision": "no",
        "reads": q["context"]["reads"], "drawn": "unmet", "verdict": "met"}
    assert len(w.resolver_calls) == 1
    kept = w.st.data["item_reads"]["0"]["unmet"]
    assert kept["lines"] == [
        {"path": DELIVERY_CITED_FILE, "text": DELIVERY_CITED_LINE,
         "sha": kept["sha"], "first": 1, "last": 1}]


def test_yes_makes_a_met_draw_unmet_with_the_settled_lines_as_target(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="yes")
    assert w.read([U(), U(), U()])[0] == [0]
    unmet, d = w.read([M()])
    assert unmet == [0]
    assert d["reading_split"]["verdict"] == "unmet"
    assert [c["quote"] for p in d["unmet_parts"] for c in p["cites"]] == [
        DELIVERY_CITED_LINE]
    unmet, d = w.read([M()])
    assert unmet == [0] and d["reading_split"]["drawn"] == "met"
    assert len(w.resolver_calls) == 1


def test_a_changed_cited_line_is_judged_afresh(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    assert w.read([U(), U(), U()])[0] == [0]
    new = "def delivered_feature(value, made_up_domain):"
    unmet, d = w.read([_vote(True, quote=new)],
                      change=new + "\n" + OTHER_LINE + "\n")
    assert unmet == [] and "reading_split" not in d
    assert w.splits() == {} and w.resolver_calls == []


def test_a_met_resting_only_on_other_lines_is_no_split(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    assert w.read([U(), U(), U()])[0] == [0]
    unmet, d = w.read([_vote(True, line=2, quote=OTHER_LINE)])
    assert unmet == [] and "reading_split" not in d
    assert w.splits() == {} and w.resolver_calls == []
    # And the next unmet draw on the original line is the draw: nothing
    # settled it.
    assert w.read([U(), U(), M()])[0] == [0]


def test_an_unsettled_split_stops_the_run_for_its_answer(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, status="unsettled")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    w.read([U(), U(), U()])
    with pytest.raises(SystemExit) as e:
        w.read([M()])
    assert e.value.code == leerie.EXIT_NEEDS_ANSWERS
    (qid, _q), = w.splits().items()
    pending = json.loads(
        (w.st.path.parent / "pending-questions.json").read_text())
    assert [q["id"] for q in pending["questions"]] == [qid]
    # The answer decides the same disagreement on the next read.
    w.st.data.setdefault("answers", {})[qid] = "no"
    unmet, d = w.read([U(), U(), M()])
    assert unmet == [] and d["reading_split"]["qid"] == qid


def test_the_verdict_ledger_records_the_settlement(leerie):
    split = {"qid": "intent-split-0-ab", "decision": "no",
             "reads": [{"sha": "a", "verdict": "unmet", "phase": "final"},
                       {"sha": "b", "verdict": "met", "phase": "redrive"}],
             "drawn": "unmet", "verdict": "met"}
    data = {"delivery_gate": {
        "final_sha": "c", "items": [
            {"item_index": 0, "verdict": "met", "by": [],
             "judge": {"samples": 3, "reading_split": split}},
            {"item_index": 1, "verdict": "met", "by": [],
             "redrive_recheck": {"sha": "c", "reading_split": split}},
            {"item_index": 2, "verdict": "met", "by": [],
             "judge": {"samples": 1}}],
        "judged_after": {"sha": "c", "unmet": [], "details": [
            {"item_index": 0, "samples": 3, "reading_split": split}]}}}
    proj = leerie._verdict_projection(data)
    for key in ("item:0", "item:1", "item:0:after"):
        assert proj[key]["evidence"]["reading_split"] == split
        assert "intent_resolver" in proj[key]["checks"]
    assert "reading_split" not in proj["item:2"]["evidence"]
    assert proj["item:2"]["checks"] == ["judge"]


def test_a_rechecks_settlement_reaches_its_row_and_the_ledger(
        leerie, tmp_path, monkeypatch):
    """The re-drive's re-check is a producer of its own: the settlement its
    judge recorded reaches `redrive_recheck`, and the ledger reads it there."""
    split = {"qid": "intent-split-0-ab", "decision": "no",
             "reads": [{"sha": "a", "verdict": "unmet", "phase": "final"},
                       {"sha": "b", "verdict": "met", "phase": "redrive"}],
             "drawn": "unmet", "verdict": "met"}
    st = leerie.State(tmp_path / "s", "r")
    st.data = {"task": "t", "required_items": ["i0"], "delivery_gate": {
        "final_sha": "a",
        "unmet_final": [{"item_index": 0, "item": "i0", "evidence": "old",
                         "by": ["judge"]}],
        "items": [{"item_index": 0, "item": "i0", "verdict": "unmet",
                   "by": ["judge"]}]}}

    async def fake_judge(*a, **kw):
        kw["item_details"][0] = {"item_index": 0, "samples": 3,
                                 "unmet_parts": [], "reading_split": split}
        return [], 3, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    out = asyncio.run(leerie._redrive_recheck_items(
        tmp_path, st, dict(leerie.DEFAULT_CAPS), {}, {}, tmp_path, [0]))
    assert out[0]["unmet"] is False and out[0]["reading_split"] == split
    leerie._redrive_apply_item_verdicts(st, out, "c")
    row = st.data["delivery_gate"]["items"][0]
    assert row["verdict"] == "met"
    assert row["redrive_recheck"]["reading_split"] == split
    entry = leerie._verdict_projection(st.data)["item:0"]
    assert entry["evidence"]["reading_split"] == split
    assert entry["checks"] == ["redrive_recheck", "intent_resolver"]
