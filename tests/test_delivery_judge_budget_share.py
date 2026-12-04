"""The delivery judge gate cannot spend the budget the fixing rounds need
(#631; DESIGN §13 *Judging cannot spend the budget the fixing rounds need*).

Every call `_delivery_judge_unmet` makes is charged to
`delivery_judge_budget_share` of `max_total_workers`
(`_bump_delivery_judge_workers`), checked before any counter moves. Driven
through the real gate over a real git tree, with only `claude_p` stubbed:
a judge whose per-entry sampling answers one hunk a round asks every
pending hunk again each round, so its calls grow with the square of the
hunk count (95 calls for 12 hunks). Before the rule, that gate took the
whole pool and the next fixing call failed on budget.
"""
from __future__ import annotations

import asyncio
import functools
import re

import pytest

from tests.conftest import per_repo, run_git_out

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {"delivery_judge": "medium", "delivery_enumerator": "medium",
           "delivery_break_check": "medium"}
ITEM = {"item": "Fix the root cause with no band-aids or defensive guards."}
N_HUNKS = 12
_git = functools.partial(run_git_out,
                         config=("user.email=t@t", "user.name=t"))


def _gate(leerie, tmp_path, monkeypatch, caps: dict,
          seed: dict | None = None):
    """Run the real pre-judge over a tree whose diff adds N_HUNKS separate
    hunks, with a judge that answers one hunk per round (and only when it
    is the call's sole entry). Returns (state, calls_made, outcome)."""
    tree = tmp_path / "t"
    tree.mkdir()
    _git(tree, "init", "-q")
    base_lines = [f"base_{k} = {k}" for k in range(3 * N_HUNKS)]
    (tree / "n.py").write_text("\n".join(base_lines) + "\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    final: list[str] = []
    added: dict[int, tuple[int, str]] = {}
    for k, ln in enumerate(base_lines):
        final.append(ln)
        if k % 3 == 0:
            q = f"added_{k} = {k}"
            final.append(q)
            added[len(added) + 1] = (len(final), q)
    (tree / "n.py").write_text("\n".join(final) + "\n")
    _git(tree, "commit", "-qam", "final")
    st = leerie.State(tmp_path / ".leerie", "t")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM],
               **per_repo(base_sha=base), **(seed or {})}
    st.save()
    answered_in: set[str] = set()
    calls: list[str] = []

    async def fake(**kw):
        calls.append(kw["schema_key"])
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "s",
                              "members": [], "searches": []}]}
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        rnd = re.search(r"-s\d+(?:-r\d+)?", kw["sid"]).group(0)
        parts = []
        if 0 in asked:
            parts.append({"requirement": "item", "kind": "static",
                          "status": "met", "checklist_index": 0,
                          "cites": [{"path": "n.py", "line_start": 1,
                                     "line_end": 1, "quote": "base_0 = 0"}]})
        hunks = [j for j in asked if j in added]
        if len(hunks) == 1 and 0 not in asked and rnd not in answered_in:
            answered_in.add(rnd)
            ln, q = added[hunks[0]]
            parts.append({"requirement": "h", "kind": "static",
                          "status": "met", "checklist_index": hunks[0],
                          "cites": [{"path": "n.py", "line_start": ln,
                                     "line_end": ln, "quote": q}],
                          "decisions": []})
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    try:
        out = asyncio.run(leerie._delivery_judge_unmet(
            "t", [ITEM], tree, st, caps, MODELS, EFFORTS, "pre"))
    except leerie.WorkerError as e:
        out = e
    return st, calls, out


def test_the_judge_stops_at_its_share_and_the_fixing_rounds_keep_the_rest(
        leerie, tmp_path, monkeypatch):
    """A 50-call run: the gate is charged exactly its 40% (20 calls), the
    21st judge call is refused without being charged, and the next fixing
    call is the run's 21st — the 30 the gate did not take are still there.
    Before the rule the gate alone ran the counter to 60 and the fixing
    call raised."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": 0.40}
    st, calls, out = _gate(leerie, tmp_path, monkeypatch, caps)
    assert len(calls) == 20
    assert st.data["worker_count"] == 20
    assert st.data["delivery_judge_worker_count"] == 20
    # The refusal reached the gate as a failed judge call, never a verdict.
    assert isinstance(out, leerie.DeliveryJudgeBudgetExceeded)
    st.bump_workers(caps)          # a fixing round's implementer
    assert st.data["worker_count"] == 21


def test_a_healthy_gate_is_not_touched_by_its_share(
        leerie, tmp_path, monkeypatch):
    """At the default cap the same gate finishes with every hunk answered
    and pays the same 95 calls it always did: the share is a backstop."""
    caps = dict(leerie.DEFAULT_CAPS)
    st, calls, out = _gate(leerie, tmp_path, monkeypatch, caps)
    assert out == ([], 1, None)
    assert len(calls) == 95
    assert st.data["worker_count"] == 95
    assert st.data["delivery_judge_worker_count"] == 95


def test_a_spent_share_refuses_before_any_counter_moves(
        leerie, tmp_path, monkeypatch):
    """A run whose judging already spent its share: the gate's first call is
    refused, nothing is spawned and neither counter moves."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": 0.40}
    st, calls, out = _gate(leerie, tmp_path, monkeypatch, caps,
                           seed={"worker_count": 33,
                                 "delivery_judge_worker_count": 20})
    assert calls == []
    assert isinstance(out, leerie.DeliveryJudgeBudgetExceeded)
    assert st.data["worker_count"] == 33
    assert st.data["delivery_judge_worker_count"] == 20


def test_the_default_share(leerie):
    assert leerie.DEFAULT_CAPS["delivery_judge_budget_share"] == 0.40


@pytest.mark.parametrize("share,spent,refused", [
    (0.40, 19, False), (0.40, 20, True), (0.10, 5, True), (0.10, 4, False)])
def test_the_share_bound_is_the_cap_times_the_share(
        leerie, tmp_path, share, spent, refused):
    st = leerie.State(tmp_path / ".leerie", "b")
    st.data = {"worker_count": spent,
               "delivery_judge_worker_count": spent}
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": share}
    if refused:
        with pytest.raises(leerie.DeliveryJudgeBudgetExceeded):
            leerie._bump_delivery_judge_workers(st, caps)
        assert st.data["worker_count"] == spent
        assert st.data["delivery_judge_worker_count"] == spent
    else:
        leerie._bump_delivery_judge_workers(st, caps)
        assert st.data["worker_count"] == spent + 1
        assert st.data["delivery_judge_worker_count"] == spent + 1
