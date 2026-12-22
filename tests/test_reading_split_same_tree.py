"""Two reads of one tree that disagree are a reading of the task, and a part
resting only on the executed record does not stop the rest being compared
(DESIGN §8 *Reads that split on unchanged lines are a reading of the task,
asked once*, rules 1-2; #1094).

Live (#1094, a TypeScript run, leerie 0.113.253): the delivery ratchet read
a constraint item met on a commit, and the re-check after the re-drive budget
read the same commit unmet, so the run ended `unconverged`. No split question
was asked. The unmet read's file-line parts quoted lines byte-identical on
four commits, but its third part restated a held-out set's failure from the
record, so the read was never compared; and the met read quoted other lines
of the same function, which a split on one tree must not require.

These drive the real `_delivery_judge_unmet` over a real git tree, with only
the worker calls (`claude_p`) and the resolver's checkout stubbed.
"""
from __future__ import annotations

import asyncio

from tests.stub_helpers import DELIVERY_CITED_FILE, DELIVERY_CITED_LINE
from tests.test_reading_split_settled import (OTHER_LINE, TASK, World,
                                              _commit, _vote)

RECORD_LINE = ("[orchestrator held-out acceptance set 4] result on the final "
               "tree: failed")
def CITED_AT(sha: str) -> list[dict]:
    """The cited line as a read keeps it: a place at the commit read."""
    return [{"path": DELIVERY_CITED_FILE, "text": DELIVERY_CITED_LINE,
             "sha": sha, "first": 1, "last": 1}]


def _record_part() -> dict:
    return {"requirement": "every held-out acceptance set passes",
            "kind": "behavioral", "status": "unmet", "checklist_index": -1,
            "cites": [{"path": "RECORD", "line_start": 1, "line_end": 1,
                       "quote": RECORD_LINE}]}


def _unmet_with_record() -> dict:
    v = _vote(False)
    v["parts"].append(_record_part())
    return v


def _read(w: World, votes: list[dict], new_commit: bool = True,
          digest: str = RECORD_LINE) -> tuple[list[int], dict]:
    """One judge read: on a new commit of an unrelated file, or on the
    commit the last read was of."""
    if new_commit:
        w.n += 1
        _commit(w.tree, f"other{w.n}.txt", f"{w.n}\n")
    w.draws[:] = [{"verdicts": [v]} for v in votes]
    details: dict = {}
    unmet, _n, _c = asyncio.run(w.leerie._delivery_judge_unmet(
        TASK, [{"item": "names no provider"}], w.tree, w.st,
        dict(w.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
        exec_digest=digest, item_details=details))
    assert w.draws == []
    return [u["item_index"] for u in unmet], details.get(0) or {}


def test_a_met_and_an_unmet_read_of_one_commit_split_whatever_lines_they_quote(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    assert _read(w, [_vote(False) for _ in range(3)])[0] == [0]
    # The same commit, read met on another line of the same file.
    unmet, d = _read(w, [_vote(True, line=2, quote=OTHER_LINE)],
                     new_commit=False)
    reads = w.st.data["item_reads"]["0"]
    assert reads["unmet"]["sha"] == reads["met"]["sha"]
    assert unmet == []
    (qid, q), = w.splits().items()
    assert q["context"]["lines"] == CITED_AT(reads["unmet"]["sha"])
    assert [r["verdict"] for r in q["context"]["reads"]] == ["unmet", "met"]
    assert "Both reads are of the same code." in q["question"]
    assert d["reading_split"]["qid"] == qid
    # The draw that ended the run: 2 of 3 unmet on the same lines, after
    # the budget. The ruling decides it, and the resolver is not re-asked.
    unmet, d = _read(w, [_vote(False), _vote(False), _vote(True)],
                     new_commit=False)
    assert unmet == []
    assert d["reading_split"]["verdict"] == "met"
    assert len(w.resolver_calls) == 1


def test_different_trees_still_need_the_met_read_to_quote_an_unmet_line(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    assert _read(w, [_vote(False) for _ in range(3)])[0] == [0]
    unmet, d = _read(w, [_vote(True, line=2, quote=OTHER_LINE)])
    assert unmet == [] and "reading_split" not in d
    assert w.splits() == {} and w.resolver_calls == []


def test_a_record_only_part_is_left_out_and_the_file_lines_are_compared(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    unmet, d = _read(w, [_unmet_with_record() for _ in range(3)])
    assert unmet == [0]
    # The record part is a verdict of the detail (the outcome still counts
    # it), but not of the read the split compares.
    assert any(c["path"] == "RECORD" for p in d["unmet_parts"]
               for c in p["cites"])
    kept = w.st.data["item_reads"]["0"]["unmet"]
    assert kept["lines"] == CITED_AT(kept["sha"])
    assert [p["requirement"] for p in kept["parts"]] == ["names no provider"]
    unmet, d = _read(w, [_vote(True)])
    assert unmet == []
    (qid, q), = w.splits().items()
    assert q["context"]["lines"] == CITED_AT(kept["sha"])
    assert [c["path"] for p in q["context"]["unmet_parts"]
            for c in p["cites"]] == [DELIVERY_CITED_FILE]
    assert RECORD_LINE not in q["question"]
    # A later unmet draw carrying the record part again is settled by the
    # ruling on its file lines.
    unmet, d = _read(w, [_unmet_with_record(), _unmet_with_record(),
                         _vote(True)])
    assert unmet == [] and d["reading_split"]["qid"] == qid


def test_a_read_resting_only_on_the_record_compares_nothing(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    only = {"item_index": 0, "met": False, "evidence": "set 4 failed",
            "parts": [{**_record_part(), "checklist_index": 0}]}
    assert _read(w, [dict(only) for _ in range(3)])[0] == [0]
    assert w.st.data["item_reads"]["0"]["unmet"]["lines"] is None
    unmet, d = _read(w, [_vote(True)], new_commit=False)
    assert unmet == [] and "reading_split" not in d
    assert w.splits() == {} and w.resolver_calls == []
