"""The delivery judge gate cannot spend the budget the fixing rounds need
(#631, #832; DESIGN §13 *Judging cannot spend the budget the fixing rounds
need*).

Every call one read (one `_delivery_judge_unmet` call) makes is charged to
that read's bound, `delivery_judge_budget_share` of the calls left in the
run's pool when it starts (`_delivery_judge_read`,
`_bump_delivery_judge_workers`), checked before any counter moves. Earlier
reads are never charged against it. Driven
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
    is the call's sole entry). Returns (state, calls_made, outcome, again):
    `again(label)` runs one more read of the same tree on the same state,
    from a clean judge and call list, and returns its outcome."""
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

    def again(label: str):
        answered_in.clear()
        calls.clear()
        try:
            return asyncio.run(leerie._delivery_judge_unmet(
                "t", [ITEM], tree, st, caps, MODELS, EFFORTS, label))
        except leerie.WorkerError as e:
            return e
    return st, calls, again("pre"), again


@pytest.mark.covers("cap:delivery_judge_budget_share")
def test_the_judge_stops_at_its_share_and_the_fixing_rounds_keep_the_rest(
        leerie, tmp_path, monkeypatch):
    """A 50-call run: the gate is charged exactly its 40% (20 calls), the
    21st judge call is refused without being charged, and the next fixing
    call is the run's 21st — the 30 the gate did not take are still there.
    Before the rule the gate alone ran the counter to 60 and the fixing
    call raised."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": 0.40}
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps)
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
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps)
    assert out == ([], 1, None)
    assert len(calls) == 95
    assert st.data["worker_count"] == 95
    assert st.data["delivery_judge_worker_count"] == 95


def test_a_read_bound_is_a_share_of_what_is_left_when_it_starts(
        leerie, tmp_path, monkeypatch):
    """A run that has already made 33 of its 50 calls: the read's bound is
    40% of the 17 left (6.8), so it makes 7 calls and the 8th is refused
    without being charged. Earlier judge calls (the seeded 20) are not held
    against it; the pool it found is."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": 0.40}
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps,
                           seed={"worker_count": 33,
                                 "delivery_judge_worker_count": 20})
    assert len(calls) == 7
    assert isinstance(out, leerie.DeliveryJudgeBudgetExceeded)
    assert (out.calls, out.bound) == (7, pytest.approx(6.8))
    assert st.data["worker_count"] == 40
    assert st.data["delivery_judge_worker_count"] == 27


def test_earlier_reads_never_refuse_a_read_that_finishes_within_its_bound(
        leerie, tmp_path, monkeypatch):
    """#832: reads add up, a read does not run away. Two healthy reads of
    95 calls each in a 400-call run: each read's bound is 40% of what is
    left as it starts (160, then 122), and each finishes with every hunk
    answered. A share of the whole run (160) refused the second read on
    its 66th call."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 400,
            "delivery_judge_budget_share": 0.40}
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps)
    assert out == ([], 1, None) and len(calls) == 95
    # The second read is of a tree every hunk of which a round changed: no
    # answer is carried to it (#1115; DESIGN §8 *An entry's answer is
    # carried to a read whose lines it rests on did not change*), so it
    # costs the first read's 95 again. Of the same tree it would cost 1.
    # A changed tree is a new commit, whose members no read kept (DESIGN §8
    # *An item's members are fixed once per commit*).
    st.data.pop("delivery_entry_answers")
    st.data.pop("delivery_enumerations")
    assert again("final") == ([], 1, None)
    assert len(calls) == 95
    assert st.data["worker_count"] == 190
    # The run's total is telemetry: past 40% of the cap, it refused nothing.
    assert st.data["delivery_judge_worker_count"] == 190


def test_a_second_read_of_the_same_tree_carries_every_hunks_answer(
        leerie, tmp_path, monkeypatch):
    """#1115: a re-read of a tree no round changed asks only the declared
    part — one judge call, not the first read's 95 — so a run that keeps
    re-reading is not charged the item's size each time. Nor is the
    enumerator asked again: the item's members on this commit were kept
    (#1141; DESIGN §8 *An item's members are fixed once per commit*)."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 400,
            "delivery_judge_budget_share": 0.40}
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps)
    assert out == ([], 1, None) and len(calls) == 95
    assert again("final") == ([], 1, None)
    assert calls == ["delivery_judge"]
    assert st.data["worker_count"] == 96


def test_the_issue_832_numbers_the_read_of_the_tree_that_ships_runs(
        leerie, tmp_path, monkeypatch):
    """The issue's final detection: 800 judge calls already spent of a
    2,000-call run (the issue gives only the judge's 800; the run's total of
    1,000 calls is assumed). The share of the whole run refused this read on
    its first call; its own bound is 400."""
    caps = dict(leerie.DEFAULT_CAPS)
    assert caps["max_total_workers"] == 2000
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps,
                           seed={"worker_count": 1000,
                                 "delivery_judge_worker_count": 800})
    assert out == ([], 1, None)
    assert len(calls) == 95
    assert st.data["worker_count"] == 1095
    assert st.data["delivery_judge_worker_count"] == 895


def test_runaway_reads_always_leave_the_fixing_rounds_most_of_the_pool(
        leerie, tmp_path, monkeypatch):
    """#631's guarantee, per read: three reads that run away in a row each
    stop at 40% of what is left, so most of the pool is still there after
    them. A fixed share of the cap per read (20 each) would have spent the
    50-call pool by the third."""
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": 0.40}
    st, calls, out, again = _gate(leerie, tmp_path, monkeypatch, caps)
    assert isinstance(out, leerie.DeliveryJudgeBudgetExceeded)
    spent = [len(calls)]
    for _ in range(2):
        assert isinstance(again("redrive"),
                          leerie.DeliveryJudgeBudgetExceeded)
        spent.append(len(calls))
    assert spent == [20, 12, 8]       # ceil(0.4*50), ceil(0.4*30), ceil(0.4*18)
    assert st.data["worker_count"] == 40
    st.bump_workers(caps)             # a fixing round still has calls
    assert st.data["worker_count"] == 41


def test_the_default_share(leerie):
    assert leerie.DEFAULT_CAPS["delivery_judge_budget_share"] == 0.40


@pytest.mark.parametrize("share,used,calls,refused", [
    (0.40, 0, 19, False), (0.40, 0, 20, True), (0.10, 0, 5, True),
    (0.10, 0, 4, False), (0.40, 25, 9, False), (0.40, 25, 10, True)])
def test_the_read_bound_is_the_share_of_the_calls_left(
        leerie, tmp_path, share, used, calls, refused):
    """The bound is `share * (max_total_workers - worker_count)` at the
    read's start; the run's judge total plays no part (seeded at the
    whole-run share's limit), and a refusal moves no counter."""
    st = leerie.State(tmp_path / ".leerie", "b")
    st.data = {"worker_count": used,
               "delivery_judge_worker_count": 50}
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 50,
            "delivery_judge_budget_share": share}
    read = leerie._delivery_judge_read(st, caps)
    assert read == {"calls": 0, "bound": pytest.approx(share * (50 - used))}
    read["calls"] = calls
    if refused:
        with pytest.raises(leerie.DeliveryJudgeBudgetExceeded):
            leerie._bump_delivery_judge_workers(st, caps, read)
        assert st.data["worker_count"] == used
        assert st.data["delivery_judge_worker_count"] == 50
        assert read["calls"] == calls
    else:
        leerie._bump_delivery_judge_workers(st, caps, read)
        assert st.data["worker_count"] == used + 1
        assert st.data["delivery_judge_worker_count"] == 51
        assert read["calls"] == calls + 1
