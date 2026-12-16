"""A read costs what changed since the last read, not the item's size (#1115;
DESIGN §8 *An entry's answer is carried to a read whose lines it rests on did
not change*, §13 *Judging cannot spend the budget the fixing rounds need*).

A whole-change item is judged entry by entry, one entry per hunk the run
added. Every read asked every entry again from nothing and re-checked every
break its answers raised, so a run that kept fixing paid the item's whole size
on every read while each read's bound shrank: the issue's re-reads of the met
items cost 337 and 190 calls and were refused at their bounds, and the run
ended with 21 met items "not re-verified on the tree that ships". A refused
read also discarded the verdicts its other packs had reached.

Driven through the real gate (`_delivery_judge_unmet`) and the real re-drive
re-check (`_redrive_recheck_items`) over real git trees; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import json
import re

import pytest

from tests.conftest import per_repo, run_git_out

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {k: "medium" for k in MODELS}
ITEM = {"item": "Fix the root cause with no band-aids or defensive guards."}
OTHER = {"item": "the parser accepts an empty value", "verifiability": "tree"}
N = 30          # hunks the run added: entries 1..N, entry 0 the declared part
_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))


def _hunk_line(j: int) -> int:
    """The added line of hunk entry `j` (1-based) on the run's tree: every
    third base line is followed by one added line."""
    return 4 * (j - 1) + 2


def _tree(tmp_path):
    tree = tmp_path / "t"
    tree.mkdir()
    _git(tree, "init", "-q")
    base = [f"base_{k} = {k}" for k in range(3 * N)]
    (tree / "n.py").write_text("\n".join(base) + "\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    b = _git(tree, "rev-parse", "HEAD")
    final = []
    for k, ln in enumerate(base):
        final.append(ln)
        if k % 3 == 0:
            final.append(f"added_{k} = {k}")
    (tree / "n.py").write_text("\n".join(final) + "\n")
    _git(tree, "commit", "-qam", "final")
    return tree, b


def _edit(tree, line: int, text: str) -> None:
    """A kept round: rewrite one line in place (no line moves) and commit."""
    lines = (tree / "n.py").read_text().split("\n")
    lines[line - 1] = text
    (tree / "n.py").write_text("\n".join(lines))
    _git(tree, "commit", "-qam", "round")


def _state(leerie, tmp_path, base, items, **extra):
    st = leerie.State(tmp_path / ".leerie", "t")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"task": "t", "worker_count": 0, "required_items": items,
               **per_repo(base_sha=base), **extra}
    st.save()
    return st


class Judge:
    """The stub workers. The judge answers every entry it is shown: the
    declared part with base line 1, each hunk entry with its added line and,
    for an entry `context` maps, the added line of the hunk it names too. With `decisions` each hunk
    lists a guard that base line 1 rules out, so each answer raises one
    break; `confirm` names the hunks whose break the check confirms."""

    def __init__(self, tree, decisions=False, context=None,
                 confirm=frozenset()):
        self.tree, self.decisions = tree, decisions
        self.context = context or {}
        self.confirm = confirm
        self.asked: list[list[int]] = []
        self.checks: list[str] = []

    async def __call__(self, **kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": ("run_decisions" if self.decisions
                                       else "run_additions"), "set": "s",
                              "members": [], "searches": []}]}
        if kw["schema_key"] == "delivery_break_check":
            self.checks.append(kw["user_prompt"])
            return {"violates": any(f"added_{3 * (j - 1)} = "
                                    in kw["user_prompt"]
                                    for j in self.confirm),
                    "reason": "the guard's case is ruled out"}
        lines = (self.tree / "n.py").read_text().split("\n")
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        self.asked.append(asked)
        # Each hunk entry's line, as the prompt's checklist names it.
        at = {int(j): int(ln) for j, ln in re.findall(
            r'"checklist_index": (\d+),\s*"part": "n\.py:(\d+)',
            kw["user_prompt"])}

        def cite(ln):
            return {"path": "n.py", "line_start": ln, "line_end": ln,
                    "quote": lines[ln - 1]}
        parts = []
        for j in asked:
            if j == 0:
                parts.append({"requirement": "item", "kind": "static",
                              "status": "met", "checklist_index": 0,
                              "cites": [cite(1)]})
                continue
            ln = at[j]
            p = {"requirement": "h", "kind": "static", "status": "met",
                 "checklist_index": j,
                 "cites": [cite(ln)] + ([cite(at[self.context[j]])]
                                        if j in self.context else [])}
            if self.decisions:
                p["decisions"] = [{"at": cite(ln), "handles": "x",
                                   "excluded_by": [cite(1)],
                                   "failure": "none", "asked_by": []}]
            parts.append(p)
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}

    def reset(self):
        self.asked.clear()
        self.checks.clear()

    def entries_asked(self) -> list[int]:
        return sorted({j for a in self.asked for j in a})


def _read(leerie, st, tree, label, caps=None, details=None):
    return asyncio.run(leerie._delivery_judge_unmet(
        "t", st.data["required_items"], tree, st,
        caps or dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, label,
        item_details=details))


def test_a_read_after_a_round_asks_only_the_hunk_it_changed(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: a round rewrites one hunk of a whole-change item.
    The next read asks the declared part and that hunk only — 2 calls (the
    enumerator, one judge call), never the item's 31 entries again; the
    first read's verdict stands."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree)
    monkeypatch.setattr(leerie, "claude_p", judge)
    assert _read(leerie, st, tree, "pre") == ([], 1, None)
    assert judge.entries_asked() == list(range(N + 1))
    kept = st.data["delivery_entry_answers"]["0"]["samples"]["0"]
    assert len(kept) == N
    _edit(tree, _hunk_line(5), "added_12 = 'changed'")
    judge.reset()
    spent = st.data["worker_count"]
    assert _read(leerie, st, tree, "redrive") == ([], 1, None)
    assert judge.entries_asked() == [0, 5]
    assert st.data["worker_count"] - spent == 2


def test_a_carried_answer_brings_its_break_checks(
        leerie, tmp_path, monkeypatch):
    """With decisions every hunk raises a break, checked once on the first
    read (30 checks). After a round that changed one hunk, only that hunk's
    break is checked again: 3 calls, not the first read's 32."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree, decisions=True)
    monkeypatch.setattr(leerie, "claude_p", judge)
    assert _read(leerie, st, tree, "pre") == ([], 1, None)
    assert len(judge.checks) == N
    _edit(tree, _hunk_line(5), "added_12 = 'changed'")
    judge.reset()
    spent = st.data["worker_count"]
    assert _read(leerie, st, tree, "redrive") == ([], 1, None)
    assert judge.entries_asked() == [0, 5]
    assert len(judge.checks) == 1
    assert "added_12 = 'changed'" in judge.checks[0]
    assert st.data["worker_count"] - spent == 3


def test_an_unmet_on_a_confirmed_break_is_carried_with_its_failing_fact(
        leerie, tmp_path, monkeypatch):
    """A hunk unmet on a confirmed break stays unmet on a read of the same
    lines, in every sample, with the same failing fact — and no break is
    checked again (the first read checked 90: 30 per sample)."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree, decisions=True, confirm={3})
    monkeypatch.setattr(leerie, "claude_p", judge)
    d1: dict = {}
    u1, n1, _ = _read(leerie, st, tree, "pre", details=d1)
    assert [u["item_index"] for u in u1] == [0] and n1 == 3
    assert len(judge.checks) == 3 * N
    judge.reset()
    d2: dict = {}
    u2, n2, _ = _read(leerie, st, tree, "re", details=d2)
    assert [u["item_index"] for u in u2] == [0] and n2 == 3
    assert judge.checks == []
    assert d2[0]["unmet_votes"] == 3
    assert d2[0]["unmet_parts"] == d1[0]["unmet_parts"]
    fails = [f for p in d2[0]["unmet_parts"] for f in p.get("fails") or []]
    assert [(f["rule"], f["line_start"], f["reason"]) for f in fails] == [
        ("defensive", _hunk_line(3), "the guard's case is ruled out")]


def test_an_entry_whose_cited_line_changed_is_asked_again(
        leerie, tmp_path, monkeypatch):
    """An answer rests on every line it cites, not only its hunk's: hunk 3's
    answer also cites hunk 7's line, so a round that rewrites hunk 7 has
    hunk 3 asked again with it, and no other."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree, context={3: 7})
    monkeypatch.setattr(leerie, "claude_p", judge)
    assert _read(leerie, st, tree, "pre") == ([], 1, None)
    _edit(tree, _hunk_line(7), "added_18 = 'changed'")
    judge.reset()
    assert _read(leerie, st, tree, "redrive") == ([], 1, None)
    assert judge.entries_asked() == [0, 3, 7]


def test_a_hunk_whose_lines_moved_is_asked_again(
        leerie, tmp_path, monkeypatch):
    """A line added above every hunk moves them all: each is another entry,
    and all are asked again — a carry is never stale, only missed."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree)
    monkeypatch.setattr(leerie, "claude_p", judge)
    assert _read(leerie, st, tree, "pre") == ([], 1, None)
    lines = (tree / "n.py").read_text().split("\n")
    (tree / "n.py").write_text("\n".join(["top = 0"] + lines))
    _git(tree, "commit", "-qam", "round")
    judge.reset()
    assert _read(leerie, st, tree, "redrive") == ([], 1, None)
    # The new line is a hunk too (entry 1); the old 30 are entries 2..31.
    assert judge.entries_asked() == list(range(N + 2))


def test_a_refused_read_keeps_the_entries_it_answered(
        leerie, tmp_path, monkeypatch):
    """A read refused part-way through an item's entries keeps the answers
    its finished calls reached: the next read asks only the rest."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree)
    monkeypatch.setattr(leerie, "claude_p", judge)
    # 5 entries a call, one call at a time; bound 0.4 * 10 = 4: the
    # enumerator and three judge calls (entries 0..15), then refused.
    small = {**leerie.DEFAULT_CAPS, "max_total_workers": 10,
             "delivery_judge_budget_share": 0.4, "d1_pack_items": 5,
             "max_parallel": 1}
    try:
        _read(leerie, st, tree, "pre", caps=small)
    except leerie.DeliveryJudgeBudgetExceeded as e:
        assert e.refused == [0] and e.partial == ([], 0, None)
    else:
        raise AssertionError("the read was not refused")
    assert judge.entries_asked() == list(range(16))
    judge.reset()
    big = {**small, "max_total_workers": 2000}
    assert _read(leerie, st, tree, "re", caps=big) == ([], 1, None)
    assert judge.entries_asked() == [0] + list(range(16, N + 1))


def _gate_rows(items):
    return {"final_sha": "0" * 40,
            "unmet_final": [{"item_index": i, "item": it["item"],
                             "by": ["judge"], "evidence": "detection"}
                            for i, it in enumerate(items)],
            "items": [{"item_index": i, "item": it["item"],
                       "verdict": "unmet", "by": ["judge"],
                       "judge": {"unmet_parts": [], "samples": 3}}
                      for i, it in enumerate(items)]}


def test_a_refused_pack_keeps_the_verdicts_the_others_reached(
        leerie, tmp_path, monkeypatch):
    """The re-drive's re-check of two items, each in its own pack: the
    whole-change item's pack runs out the read's bound, the other's
    finishes. The other item's verdict is applied, read on the commit; only
    the refused item reads nothing and is listed unverified. Before, the
    refusal crashed both."""
    tree, base = _tree(tmp_path)
    items = [ITEM, OTHER]
    st = _state(leerie, tmp_path, base, items, delivery_gate=_gate_rows(items))
    head = _git(tree, "rev-parse", "HEAD")
    judge = Judge(tree)
    lines = (tree / "n.py").read_text().split("\n")

    async def two(**kw):
        if kw["schema_key"] == "delivery_judge":
            if '"item_index": 1' in kw["user_prompt"]:
                return {"verdicts": [{
                    "item_index": 1, "met": False,
                    "evidence": "no empty-value branch",
                    "parts": [{"requirement": "x", "kind": "static",
                               "status": "unmet", "checklist_index": 0,
                               "cites": [{"path": "n.py", "line_start": 1,
                                          "line_end": 1,
                                          "quote": lines[0]}]}]}]}
            # The whole-change item never answers its hunks: its pack asks
            # on until the read's bound refuses it.
            return {"verdicts": [{"item_index": 0, "met": True,
                                  "evidence": "e", "parts": []}]}
        return await judge(**kw)
    monkeypatch.setattr(leerie, "claude_p", two)
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 25,
            "delivery_judge_budget_share": 0.4, "max_parallel": 1}
    ver = asyncio.run(leerie._redrive_recheck_items(
        tmp_path / "leerie", st, caps, MODELS, EFFORTS, tree, [0, 1]))
    assert ver[0]["crashed"] is True and ver[0]["unmet"] is True
    assert ver[1]["unmet"] is True and "crashed" not in ver[1]
    assert ver[1]["by"] == ["judge"]
    leerie._redrive_apply_read(st, ver, head, None)
    rows = {r["item_index"]: r for r in st.data["delivery_gate"]["items"]}
    assert rows[1]["redrive_recheck"]["sha"] == head
    assert "redrive_recheck" not in rows[0]
    assert sorted((st.data["delivery_ratchet"].get("unverified")
                   or {}).keys()) == ["0"]


def test_a_refused_packs_items_keep_the_gaps_an_earlier_read_listed(
        leerie, tmp_path, monkeypatch):
    """A refused pack's items were not read, so the human-verification
    entries an earlier read listed for them stand: neither gap writer
    drops them as if this read had judged the item and found nothing to
    list. The finished pack's item is judged, so its stale entry goes."""
    tree, base = _tree(tmp_path)
    items = [ITEM, OTHER]
    st = _state(leerie, tmp_path, base, items, delivery_gate=_gate_rows(items))
    earlier = [{"source": src, "item_index": i, "detail": f"{src} {i}"}
               for src in (leerie.JUDGE_UNINSPECTED_GAP_SOURCE,
                           leerie.RECORD_WORKER_GAP_SOURCE)
               for i in (0, 1)]
    st.data["needs_human_verification"] = [dict(e) for e in earlier]
    st.save()
    judge = Judge(tree)
    lines = (tree / "n.py").read_text().split("\n")

    async def two(**kw):
        if kw["schema_key"] == "delivery_judge":
            if '"item_index": 1' in kw["user_prompt"]:
                return {"verdicts": [{
                    "item_index": 1, "met": False,
                    "evidence": "no empty-value branch",
                    "parts": [{"requirement": "x", "kind": "static",
                               "status": "unmet", "checklist_index": 0,
                               "cites": [{"path": "n.py", "line_start": 1,
                                          "line_end": 1,
                                          "quote": lines[0]}]}]}]}
            return {"verdicts": [{"item_index": 0, "met": True,
                                  "evidence": "e", "parts": []}]}
        return await judge(**kw)
    monkeypatch.setattr(leerie, "claude_p", two)
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 25,
            "delivery_judge_budget_share": 0.4, "max_parallel": 1}
    ver = asyncio.run(leerie._redrive_recheck_items(
        tmp_path / "leerie", st, caps, MODELS, EFFORTS, tree, [0, 1]))
    assert ver[0]["crashed"] is True and "crashed" not in ver[1]
    kept = sorted((e["source"], e["item_index"], e["detail"])
                  for e in st.data["needs_human_verification"]
                  if e.get("source") in (leerie.JUDGE_UNINSPECTED_GAP_SOURCE,
                                         leerie.RECORD_WORKER_GAP_SOURCE))
    assert kept == sorted((e["source"], 0, e["detail"]) for e in earlier
                          if e["item_index"] == 0)


def test_a_refused_follow_up_ends_its_pack_and_never_closes_the_vote(
        leerie, tmp_path, monkeypatch):
    """A three-sample vote (`full_vote`) whose last sample's re-ask is
    refused at the read's bound: the item is refused, never decided by the
    two samples that ran. Handled as a failed call, the refused re-ask left
    the third sample uninspected and the two met samples carried the item
    `met` on a read that never finished."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [OTHER])
    lines = (tree / "n.py").read_text().split("\n")
    sids: list[str] = []

    async def fake(**kw):
        sids.append(kw["sid"])
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        if "-s2" in kw["sid"]:
            return {"verdicts": []}          # sample 2 inspects nothing
        return {"verdicts": [{
            "item_index": 0, "met": True, "evidence": "handled",
            "parts": [{"requirement": "x", "kind": "static",
                       "status": "met", "checklist_index": 0,
                       "cites": [{"path": "n.py", "line_start": 1,
                                  "line_end": 1, "quote": lines[0]}]}]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    # Bound 0.4 * 10 = 4: the enumerator and the three samples' first
    # calls; sample 2's re-ask is the refused fifth.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 10,
            "delivery_judge_budget_share": 0.4}
    try:
        got = asyncio.run(leerie._delivery_judge_unmet(
            "t", [OTHER], tree, st, caps, MODELS, EFFORTS, "redrive",
            full_vote=[0]))
    except leerie.DeliveryJudgeBudgetExceeded as e:
        got = e
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded)
    assert got.refused == [0] and got.partial == ([], 0, None)
    assert (got.calls, got.bound) == (4, 4.0)
    assert len(sids) == 4 and st.data["worker_count"] == 4


def test_a_refused_entry_follow_up_ends_its_pack(
        leerie, tmp_path, monkeypatch):
    """The same for a whole-change item's per-entry follow-up: samples 0
    and 1 answer every hunk, sample 2's first round answers none and its
    follow-up is refused. The item is refused; handled as a failed call,
    the follow-up left sample 2 uninspected and the item read `met` on the
    two samples that ran."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree)

    async def fake(**kw):
        if kw["schema_key"] == "delivery_judge" and "-s2" in kw["sid"]:
            return {"verdicts": [{"item_index": 0, "met": True,
                                  "evidence": "e", "parts": []}]}
        return await judge(**kw)
    monkeypatch.setattr(leerie, "claude_p", fake)
    # 5 entries a call: the enumerator, then 7 calls a sample (entries
    # 0..30); bound 0.5 * 44 = 22 spends samples 0 and 1 (14 calls) and
    # sample 2's first round (7 calls); its follow-up is refused.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 44,
            "delivery_judge_budget_share": 0.5, "d1_pack_items": 5}
    try:
        got = asyncio.run(leerie._delivery_judge_unmet(
            "t", [ITEM], tree, st, caps, MODELS, EFFORTS, "redrive",
            full_vote=[0]))
    except leerie.DeliveryJudgeBudgetExceeded as e:
        got = e
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded)
    assert got.refused == [0] and got.partial == ([], 0, None)
    assert (got.calls, got.bound) == (22, 22.0)


def test_a_failed_call_ends_the_read_at_its_calls(leerie, tmp_path,
                                                  monkeypatch, model_time):
    """A read ends at its calls, never inside one (DESIGN §13; #1229): a
    chunk whose first call fails cancels none of its siblings. The chunk
    whose call returned while the failing one was in flight keeps its
    answers — cancelled, it lost them at an await before `_keep` — and the
    failure spends the read, so no sibling starts a call after it."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    judge = Judge(tree)
    calls: list[int] = []

    async def stub(**kw):
        if kw["schema_key"] != "delivery_judge":
            return await judge(**kw)
        n = len(calls)
        calls.append(n)
        if n == 1:
            await asyncio.sleep(0.05)
            raise leerie.WorkerError("the call failed")
        got = await judge(**kw)
        if n == 2:
            # Admitted before the read saw the failure; returns after it.
            await asyncio.sleep(0.2)
        return got

    monkeypatch.setattr(leerie, "claude_p", stub)
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 2000,
            "d1_pack_items": 5, "max_parallel": 1}
    with pytest.raises(leerie.WorkerError, match="the call failed"):
        _read(leerie, st, tree, "pre", caps=caps)
    # Three calls: the first chunk's, the failing one, and the one admitted
    # before the read saw the failure; none after.
    assert len(calls) == 3
    kept = st.data["delivery_entry_answers"]["0"]["samples"]["0"]
    assert sorted(int(json.loads(k)[2]) for k in kept) == sorted(
        _hunk_line(j) for j in [*range(1, 6), *range(11, 16)])
