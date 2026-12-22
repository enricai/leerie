"""A set-aside's ruling on an item's unmet reading is the same ruling as a
split's (DESIGN §8 *Reads that split on unchanged lines are a reading of the
task, asked once*, rule 6; §11 source (b); #1413).

The final conformer set an item's unmet verdict aside, and the resolver
settled `no`: the task does not require it. The ruling was recorded, but no
later read of the same lines applied it. The item still vetoed `done`, and
the delivery re-drive was handed it for rounds. An earlier run of the same
task reached the same `no` through the split path, and there the ruling
settled the item met.

These tests drive the real `_set_aside_findings`, `_adjudicate_set_asides`,
`_delivery_judge_unmet` (through `_settle_reading_splits`) and
`_apply_set_aside_answers` over a real git tree. Only the worker calls
(`claude_p`) and the resolver's checkout are stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import subprocess

from tests.stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,
                                _delivery_tree)

TASK = "Fix the beacon. Keep explicit names."
ITEM = "names no provider"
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


def _cite(line, quote):
    return {"path": DELIVERY_CITED_FILE, "line_start": line,
            "line_end": line, "quote": quote}


def _vote(met, cites=None):
    cites = cites or [_cite(1, DELIVERY_CITED_LINE)]
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": ITEM, "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0, "cites": cites}]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, answer):
        self.leerie = leerie
        self.tree = _delivery_tree(tmp_path / "t")
        self.st = leerie.State(tmp_path / "s", "r")
        self.st.data = {"task": TASK, "worker_count": 0,
                        "required_items": [{"item": ITEM}]}
        self.draws: list[dict] = []
        self.resolver_calls: list[str] = []
        self.n = 0

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                self.resolver_calls.append(kw["user_prompt"])
                return {"decision": f"{answer}: the repository's practice",
                        "answer": answer, "task_asks": "part",
                        "base_has_it": True, "status": "settled",
                        "evidence": [{"source": "task",
                                      "quote": "Keep explicit names",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def read(self, votes):
        """One judge read on a new commit (an unrelated file), the samples
        drawn in order. Returns (unmet item indices, unmet list, detail)."""
        self.n += 1
        _commit(self.tree, f"other{self.n}.txt", f"{self.n}\n")
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        details: dict = {}
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            TASK, [{"item": ITEM}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details=details))
        assert self.draws == []
        return [u["item_index"] for u in unmet], unmet, details.get(0) or {}

    def set_aside(self, unmet, reason="deliberate"):
        """The final conformer's set-aside of `unmet-0`, adjudicated as a
        pass round adjudicates it. Returns the result it left."""
        leerie = self.leerie
        head = subprocess.run(["git", "-C", str(self.tree), "rev-parse",
                               "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        findings = leerie._set_aside_findings(
            self.st, unmet, None,
            lambda p: (self.tree / p).read_text()
            if (self.tree / p).is_file() else None)
        assert list(findings) == ["unmet-0"]
        res = {"set_aside": [{"finding_id": "unmet-0", "reason_kind": reason,
                              "quote": "matches the repository's practice"}]}
        asyncio.run(leerie._adjudicate_set_asides(
            self.st, res, findings, dict(leerie.DEFAULT_CAPS), {}, {},
            commit=head))
        return res


U = lambda: _vote(False)  # noqa: E731
WIDER = lambda: _vote(False, [_cite(1, DELIVERY_CITED_LINE),  # noqa: E731
                              _cite(2, OTHER_LINE)])


def test_a_set_aside_no_settles_a_later_read_of_the_same_lines(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    idx, unmet, _d = w.read([U(), U(), U()])
    assert idx == [0]
    w.set_aside(unmet)
    (qid, q), = w.st.data["intent_questions"].items()
    assert q["source"] == "set_aside"
    assert q["context"]["item_index"] == 0
    assert q["context"]["lines"] == [{
        "path": DELIVERY_CITED_FILE, "text": DELIVERY_CITED_LINE,
        "sha": q["context"]["reads"][0]["sha"], "first": 1, "last": 1}]
    assert [r["verdict"] for r in q["context"]["reads"]] == ["unmet"]
    # The ruling is asked of those lines.
    assert (f"{DELIVERY_CITED_FILE}: {DELIVERY_CITED_LINE}"
            in w.resolver_calls[0])
    # A later read that quotes only the ruled line is decided by the ruling.
    idx, _unmet, d = w.read([U(), U(), U()])
    assert idx == []
    assert d["reading_split"] == {
        "qid": qid, "decision": "no", "reads": q["context"]["reads"],
        "drawn": "unmet", "verdict": "met"}
    assert len(w.resolver_calls) == 1
    # No split question was asked beside it: one question, one answer.
    assert [v["source"] for v in w.st.data["intent_questions"].values()] == [
        "set_aside"]


def test_a_read_quoting_a_line_the_ruling_did_not_cover_stays_unmet(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _idx, unmet, _d = w.read([U(), U(), U()])
    w.set_aside(unmet)
    idx, _unmet, d = w.read([WIDER(), WIDER(), WIDER()])
    assert idx == [0]
    assert "reading_split" not in d


def test_a_set_aside_yes_still_adds_its_row_and_binds_no_read(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="yes")
    _idx, unmet, _d = w.read([U(), U(), U()])
    res = w.set_aside(unmet)
    rows = res["solution_defects"]
    assert [r["kind"] for r in rows] == ["set_aside_refused"]
    # A met read stays the read's: a set-aside's `yes` is its row's. (The
    # met read quotes another line, so it is no split of its own: only a
    # bound `yes` could make it unmet while the ruled line stands.)
    idx, _unmet, d = w.read([_vote(True, [_cite(2, OTHER_LINE)])])
    assert idx == [] and "reading_split" not in d


def test_an_incorrect_set_aside_keeps_no_reading(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _idx, unmet, _d = w.read([U(), U(), U()])
    w.set_aside(unmet, reason="incorrect")
    (q,) = w.st.data["intent_questions"].values()
    assert "lines" not in q["context"]
    assert "item_index" not in q["context"]
    idx, _unmet, d = w.read([U(), U(), U()])
    assert idx == [0] and "reading_split" not in d


def test_a_set_aside_no_drops_the_items_kept_reads_once(
        leerie, tmp_path, monkeypatch):
    """The ruling is decided after the read it was asked of, so a kept read
    of that commit would carry the unmet past it: it is dropped once."""
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _idx, unmet, _d = w.read([U(), U(), U()])
    w.set_aside(unmet)
    kept = {"row": {"item_index": 0, "verdict": "unmet"}, "unmet": None}
    w.st.data["delivery_item_reads"] = {"a" * 40: {"0": dict(kept)},
                                        "b" * 40: {"0": dict(kept),
                                                   "1": dict(kept)}}
    asyncio.run(leerie._apply_set_aside_answers(
        w.st, dict(leerie.DEFAULT_CAPS), {}, {}))
    assert w.st.data["delivery_item_reads"] == {"b" * 40: {"1": kept}}
    (q,) = w.st.data["intent_questions"].values()
    assert q["reads_dropped"] is True
    # Run again (a resume): a read kept since is not dropped again.
    w.st.data["delivery_item_reads"]["c" * 40] = {"0": dict(kept)}
    asyncio.run(leerie._apply_set_aside_answers(
        w.st, dict(leerie.DEFAULT_CAPS), {}, {}))
    assert "c" * 40 in w.st.data["delivery_item_reads"]


def test_a_ruling_one_repository_asked_settles_only_its_reads(
        leerie, tmp_path, monkeypatch):
    """A pass's set-aside question names the repository whose pass asked it
    (`context.repo`); its lines are that repository's, so a read bound to
    another repository, or to none, is decided without it."""
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _idx, unmet, _d = w.read([U(), U(), U()])
    w.set_aside(unmet)
    (q,) = w.st.data["intent_questions"].values()
    alias = leerie._repo_alias()
    q["context"]["repo"] = alias + "-other"
    idx, _unmet, d = w.read([U(), U(), U()])
    assert idx == [0] and "reading_split" not in d
    q["context"]["repo"] = alias
    with leerie._bound_repo(alias):
        idx, _unmet, d = w.read([U(), U(), U()])
    assert idx == [] and d["reading_split"]["verdict"] == "met"


def test_a_set_aside_no_is_not_carried_past_a_changed_ruled_line(
        leerie, tmp_path, monkeypatch):
    """A `no` holds only while every line it ruled on stands (DESIGN §8
    rules 5-6): once one of them changes, a read quoting only the ones left
    is judged on its own, not settled by a ruling on code that is gone."""
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _idx, unmet, _d = w.read([WIDER(), WIDER(), WIDER()])
    w.set_aside(unmet)
    (q,) = w.st.data["intent_questions"].values()
    assert [x["text"] for x in q["context"]["lines"]] == [
        DELIVERY_CITED_LINE, OTHER_LINE]
    _commit(w.tree, DELIVERY_CITED_FILE,
            DELIVERY_CITED_LINE + "\n    return value + 1\n")
    idx, _unmet, d = w.read([U(), U(), U()])
    assert idx == [0] and "reading_split" not in d
