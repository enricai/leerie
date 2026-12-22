"""The delivery ratchet's judge reads are reads of the item too (DESIGN §8
*Reads that split on unchanged lines are a reading of the task, asked once*;
#876).

A round added a two-line path rule; the ratchet's judge read a whole-change
constraint item met on exactly those lines, 3 of 3, so the round was kept.
Only the end-of-re-drive re-read, after the budget was spent, read it unmet,
quoting the same lines byte for byte. The ratchet's reads were never kept in
`item_reads`, so nothing split: the later draw replaced the earlier one and
the run ended `unconverged`.

These drive the real `_ratchet_judge` and `_delivery_judge_unmet` over a real
run tree, each in its own checkout of the judged commit; only the worker calls
(`claude_p`) and the resolver's checkout are stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools

from tests.conftest import run_git_out
from tests.stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,
                                _delivery_tree)

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

ITEM = "The change names no provider from the report."
RULE = "PROVIDER_PATH = '/collect/v1'"
def LINES(sha: str) -> list[dict]:
    """The cited line as a read keeps it: a place at the commit read."""
    return [{"path": DELIVERY_CITED_FILE, "text": DELIVERY_CITED_LINE,
             "sha": sha, "first": 1, "last": 1}]


def _vote(met: bool, quote: str = DELIVERY_CITED_LINE, line: int = 1) -> dict:
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": "names no provider", "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0,
                       "cites": [{"path": DELIVERY_CITED_FILE,
                                  "line_start": line, "line_end": line,
                                  "quote": quote}]}]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, answer: str,
                 carried: str | None = None):
        self.leerie = leerie
        self.st = leerie.State(tmp_path / "state", "r876")
        self.tree = _delivery_tree(leerie._staging_path(self.st.run_dir))
        self.st.data = {"task": "t", "worker_count": 0,
                        "required_items": [{"item": ITEM}]}
        self.draws: list[dict] = []
        self.resolver: list[str] = []

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                self.resolver.append(kw["user_prompt"])
                # A ruling carried to the code in its lines' place (#1404)
                # is a question about that code, answered on its own.
                said = (carried or answer
                        if "still do what the ruling forbade"
                        in kw["user_prompt"] else answer)
                return {"decision": f"{said}: the report proposes it",
                        "answer": said, "task_asks": "all",
                        "base_has_it": False, "status": "settled",
                        "evidence": [{"source": "task", "quote": "t",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def commit(self, name: str, text: str) -> str:
        (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
        (self.tree / name).write_text(text)
        _git(self.tree, "add", "-A")
        _git(self.tree, "commit", "-qm", name)
        return _git(self.tree, "rev-parse", "HEAD")

    def ratchet(self, votes: list[dict], pre: str, post: str) -> dict:
        """The ratchet's judge on `pre..post`, its samples drawn in order;
        each vote names the cited file, which the round's diff touches when
        it changed it."""
        self.draws[:] = [{"verdicts": [{**v, "evidence_files": [
            DELIVERY_CITED_FILE]}]} for v in votes]
        out = asyncio.run(self.leerie._ratchet_judge(
            self.st, dict(self.leerie.DEFAULT_CAPS), {}, {}, self.tree, pre,
            post, {0: "prior"}, [0], typed_evidence=[], label="g1"))
        assert self.draws == []
        return out

    def judge(self, votes: list[dict]) -> list[int]:
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            "t", [{"item": ITEM}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details={}))
        assert self.draws == []
        return [u["item_index"] for u in unmet]

    def splits(self) -> dict:
        return {q: v for q, v in
                (self.st.data.get("intent_questions") or {}).items()
                if v.get("source") == "split"}


def test_a_ratchet_met_then_a_judge_unmet_on_the_same_lines_is_asked_once(
        leerie, tmp_path, monkeypatch):
    """The issue's order: the ratchet keeps the round on a met read, and a
    later delivery-judge read draws unmet on the unchanged lines. Before the
    fix the ratchet's read was never kept, so the later draw stood: unmet,
    nobody asked."""
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    pre = _git(w.tree, "rev-parse", "HEAD")
    post = w.commit("other.txt", "1\n")
    out = w.ratchet([_vote(True)], pre, post)
    assert out["confirmed"] == []
    kept = w.st.data["item_reads"]["0"]["met"]
    assert (kept["sha"], kept["phase"], kept["lines"]) == (
        post, "ratchet-g1", LINES(post))
    w.commit("later.txt", "2\n")
    assert w.judge([_vote(False)] * 3) == []
    (qid, q), = w.splits().items()
    assert len(w.resolver) == 1
    assert [(r["verdict"], r["phase"]) for r in q["context"]["reads"]] == [
        ("met", "ratchet-g1"), ("unmet", "final")]
    assert q["context"]["lines"] == LINES(q["context"]["reads"][1]["sha"])


def test_a_judge_unmet_then_a_ratchet_met_is_asked_at_the_ratchet(
        leerie, tmp_path, monkeypatch):
    """The other order: the question is asked when the ratchet reads, not
    after the budget. `yes` on lines that already stood at the round's start
    is no regression of this round: nothing to roll back, but its met
    evidence is not carried forward."""
    w = World(leerie, tmp_path, monkeypatch, answer="yes")
    assert w.judge([_vote(False)] * 3) == [0]
    pre = _git(w.tree, "rev-parse", "HEAD")
    post = w.commit("other.txt", "1\n")
    out = w.ratchet([_vote(True)], pre, post)
    (qid, _q), = w.splits().items()
    assert len(w.resolver) == 1
    assert out["confirmed"] == []
    assert out["met_evidence"] == {}
    assert out["reading_split"]["0"]["qid"] == qid
    assert (out["reading_split"]["0"]["drawn"],
            out["reading_split"]["0"]["verdict"]) == ("met", "unmet")


def test_yes_confirms_a_regression_when_the_round_brought_the_lines_in(
        leerie, tmp_path, monkeypatch):
    """A settled `yes` on lines the round added makes the round the culprit:
    confirmed, its reading the settled unmet parts. The round's start has
    other code where the rule's line was read; asked of it, the carried
    ruling does not hold there (#1404)."""
    w = World(leerie, tmp_path, monkeypatch, answer="yes", carried="no")
    pre = _git(w.tree, "rev-parse", "HEAD")
    # Read unmet on the rule's line at a commit off the run's line: the
    # round below brings the same line in.
    w.commit(DELIVERY_CITED_FILE, f"{DELIVERY_CITED_LINE}\n{RULE}\n")
    assert w.judge([_vote(False, RULE, 2)] * 3) == [0]
    _git(w.tree, "reset", "-q", "--hard", pre)
    post = w.commit(DELIVERY_CITED_FILE,
                    f"{DELIVERY_CITED_LINE}\n{RULE}\n    return value\n")
    out = w.ratchet([_vote(True, RULE, 2)] * 3, pre, post)
    assert out["confirmed"] == [0]
    assert [c["quote"] for p in out["unmet"]["0"]["parts"]
            for c in p["cites"]] == [RULE]
    assert out["unmet"]["0"]["evidence"].startswith("intent ruling ")
    assert out["met_evidence"] == {}


def test_no_keeps_an_unmet_ratchet_draw_from_rolling_the_round_back(
        leerie, tmp_path, monkeypatch):
    """An earlier met read on the same lines, and a ratchet that draws 2 of
    3 unmet on them: `no` settles it met, so the round is not regressed."""
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    assert w.judge([_vote(True)]) == []
    pre = _git(w.tree, "rev-parse", "HEAD")
    post = w.commit("other.txt", "1\n")
    out = w.ratchet([_vote(False), _vote(False), _vote(True)], pre, post)
    assert out["candidates"] == [0]
    assert out["confirmed"] == []
    assert out["unmet"] == {}
    assert out["reading_split"]["0"]["verdict"] == "met"
    assert len(w.resolver) == 1
