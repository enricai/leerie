"""A free falsifier lane takes any item's next sample (DESIGN §8 *A free
lane takes any item's next sample*, #831).

Each item's samples used to run one after another on one lane, and the pool
held one lane per item: with fewer items than `max_parallel` (or once the
last items were left) the other lanes idled while those items' sample chains
ran. Measured on a finished run: the phase's last ~38 min on at most 2 of 5
lanes.

The real `_falsify_items` schedules here, on the model clock
(`tests/model_time.py`); only the worker (a sleep of its sample's length),
the gates (a fixed verdict) and the checkouts around them are stand-ins.
Where an order is asserted no two samples end at one instant: two lanes freed
together draw in order, but the host decides whose worker starts first.
"""
from __future__ import annotations

import asyncio
import os
import types
from pathlib import Path


def _schedule_stubs(leerie, tmp_path, monkeypatch, model_time, *,
                    lanes: int, k: int, length, confirms):
    """Stub everything around the schedule. `length(i, n)` is how long sample
    n of item i runs, `confirms(i, n)` its verdict. Returns
    (st, caps, ran, prepared); `ran` maps a sample (i, n) to the instants,
    from the call's start, at which it started and ended."""
    t0 = model_time.now
    ran: dict[tuple[int, int], tuple[float, float]] = {}
    prepared: list[str] = []

    async def kept_checkout(st, label, sha, *, writer):
        d = tmp_path / label
        d.mkdir(parents=True, exist_ok=True)
        if label.startswith("falsifier-lane"):
            prepared.append(label)
        return d

    async def deps(*a, **kw):
        return True

    async def restore(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "_falsifier_kept_checkout", kept_checkout)

    # The confirm checkout is a clone of the run's measurement pool
    # (`_probe_checkout`): the pool itself is real, only its move is stubbed.
    async def pool_move(st, repo, wt, sha, **kw):
        Path(wt).mkdir(parents=True, exist_ok=True)
        return None
    monkeypatch.setattr(leerie, "_reuse_or_rebuild_kept_tree", pool_move)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    monkeypatch.setattr(leerie, "_restore_tree", restore)
    monkeypatch.setattr(leerie, "_ts_resolvable", lambda *a, **kw: True)
    monkeypatch.setattr(leerie, "_measurement_grants",
                        lambda *a, **kw: leerie.WorkerGrants((), ()))
    monkeypatch.setattr(leerie, "resolve_test_files_scoped",
                        lambda root: "vitest run {files}")
    monkeypatch.setattr(leerie, "_acceptance_own_start", lambda st: None)
    monkeypatch.setattr(leerie, "_falsifier_place_leads",
                        lambda *a, **kw: ("", []))
    monkeypatch.setattr(leerie, "_falsifier_user_prompt",
                        lambda *a, **kw: "u")
    monkeypatch.setattr(leerie, "_falsifier_probe_activity",
                        lambda *a, **kw: {})
    monkeypatch.setattr(leerie, "_falsifier_reask_reasons",
                        lambda *a, **kw: [])
    monkeypatch.setattr(leerie, "_falsifier_save_probe",
                        lambda *a, **kw: None)
    monkeypatch.setattr(leerie, "_falsifier_reading_contested",
                        lambda *a, **kw: None)

    def ids(sid: str) -> tuple[int, int]:
        i, n = sid.split("falsifier-i", 1)[1].split("-s")
        return int(i), int(n)

    async def claude_p(**kw):
        i, n = ids(kw["sid"])
        started = model_time.now - t0
        await asyncio.sleep(length(i, n))
        ran[i, n] = (started, model_time.now - t0)
        return {"verdict": "unmet_demonstrated", "item_span_quote": "q"}
    monkeypatch.setattr(leerie, "claude_p", claude_p)

    async def gates(st, caps, *, label, **kw):
        i, n = ids(f"falsifier-{label}")
        return {"confirmed": confirms(i, n), "gates": {}}
    monkeypatch.setattr(leerie, "_falsifier_gates", gates)

    st = types.SimpleNamespace(
        state_root=tmp_path / "state",
        run_dir=tmp_path / "state" / "runs" / "r", repo_root=tmp_path,
        run_id="r", data={"task": "t", "acceptance": {"sets": []}},
        save=lambda: None, bump_workers=lambda caps: None)
    (st.run_dir / "logs").mkdir(parents=True)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(max_parallel=lanes, falsifier_samples=k)
    return st, caps, ran, prepared


def _drive(leerie, st, caps, items: int) -> dict:
    normalized = [{"item": f"item {i} holds"} for i in range(items)]
    progress: dict = {}
    asyncio.run(leerie._falsify_items(
        st, caps, {}, {}, sha="0" * 40, normalized=normalized,
        indices=list(range(items)), parts_by_idx={}, reading={},
        progress=progress,
        persist=None))
    # Every measurement-pool tree the call took is given back, kept.
    pool = leerie._MEASURE_POOLS.get((os.path.realpath(
        leerie._run_worktrees(st.run_dir)), True), [])
    assert all(e["lessees"] == 0 for e in pool), pool
    return progress["items"]


def test_two_items_three_samples_on_five_lanes_take_one_sample_length(
        leerie, tmp_path, monkeypatch, model_time):
    """The issue's shape: 2 items x 3 samples, 5 lanes, nothing confirms.
    Five lanes are prepared and serve five samples at once, then the sixth:
    two sample lengths, not the three a chain per item took (2 lanes, 3 in a
    row)."""
    st, caps, ran, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=5, k=3,
        length=lambda i, n: 4, confirms=lambda i, n: False)
    items = _drive(leerie, st, caps, 2)
    assert ran == {**dict.fromkeys(
        [(0, 0), (1, 0), (0, 1), (1, 1), (0, 2)], (0, 4)), (1, 2): (4, 8)}
    assert len(prepared) == 5
    for i in ("0", "1"):
        assert items[i]["confirmed"] is False
        assert [s["sample"] for s in items[i]["samples"]] == [0, 1, 2]
        assert all(s["confirmed"] is False for s in items[i]["samples"])


def test_one_item_alone_draws_its_samples_on_free_lanes_at_once(
        leerie, tmp_path, monkeypatch, model_time):
    """1 item x 3 samples, 5 lanes: three lanes, all three samples at
    once, the phase one sample's length."""
    st, caps, ran, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=5, k=3,
        length=lambda i, n: 4, confirms=lambda i, n: False)
    items = _drive(leerie, st, caps, 1)
    assert ran == dict.fromkeys([(0, 0), (0, 1), (0, 2)], (0, 4))
    assert len(prepared) == 3
    assert [s["sample"] for s in items["0"]["samples"]] == [0, 1, 2]


def test_no_sample_starts_after_its_item_confirmed(
        leerie, tmp_path, monkeypatch, model_time):
    """1 item x 3 samples, 2 lanes: s0 confirms while s1 runs. s2
    never starts; s1 runs to its end and is recorded; the item is
    confirmed."""
    st, caps, ran, _p = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=2, k=3,
        length=lambda i, n: 1 if n == 0 else 4,
        confirms=lambda i, n: n == 0)
    items = _drive(leerie, st, caps, 1)
    assert ran == {(0, 0): (0, 1), (0, 1): (0, 4)}
    rec = items["0"]
    assert rec["confirmed"] is True
    assert [(s["sample"], s["confirmed"]) for s in rec["samples"]] == [
        (0, True), (1, False)]


def test_every_items_first_sample_goes_before_any_second(
        leerie, tmp_path, monkeypatch, model_time):
    """3 items x 2 samples, 2 lanes: item 2's first sample takes the first
    lane that frees, ahead of items 0 and 1's second samples, so the
    early stop still saves work where it can."""
    st, caps, ran, _p = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=2, k=2,
        length=lambda i, n: 2 + i, confirms=lambda i, n: False)
    _drive(leerie, st, caps, 3)
    assert ran == {(0, 0): (0, 2), (1, 0): (0, 3), (2, 0): (2, 6),
                   (0, 1): (3, 5), (1, 1): (5, 8), (2, 1): (6, 10)}


def _replayed(leerie, monkeypatch, decisions: dict[int, str]) -> None:
    """Item i had sample 0 asked as a reading question before an
    interruption; `decisions[i]` is its answer."""
    def questions(st, name, sha):
        i = int(name[1:])
        if i not in decisions:
            return []
        return [(f"q{i}", {"context": {"sample": {"sample": 0,
                                                   "confirmed": False}}})]

    async def settle(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "_falsifier_reading_questions", questions)
    monkeypatch.setattr(leerie, "_settle_intent_question", settle)
    monkeypatch.setattr(
        leerie, "_intent_decision",
        lambda st, qid: decisions[int(qid[1:])])


def test_a_resume_prepares_lanes_only_for_the_samples_left_to_draw(
        leerie, tmp_path, monkeypatch, model_time):
    """Item 0's replayed sample is answered yes (confirmed), item 1's no:
    only item 1's samples 1 and 2 are left, so two lanes are prepared, not
    one per sample of every item, and item 0 draws nothing."""
    st, caps, ran, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=5, k=3,
        length=lambda i, n: 4, confirms=lambda i, n: False)
    _replayed(leerie, monkeypatch, {0: "yes", 1: "no"})
    items = _drive(leerie, st, caps, 2)
    assert len(prepared) == 2
    assert ran == dict.fromkeys([(1, 1), (1, 2)], (0, 4))
    assert items["0"]["confirmed"] is True
    assert [s["sample"] for s in items["0"]["samples"]] == [0]
    assert items["1"]["confirmed"] is False
    assert [s["sample"] for s in items["1"]["samples"]] == [0, 1, 2]


def test_a_resume_with_every_item_settled_prepares_no_lane(
        leerie, tmp_path, monkeypatch, model_time):
    st, caps, ran, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, model_time, lanes=5, k=3,
        length=lambda i, n: 4, confirms=lambda i, n: False)
    _replayed(leerie, monkeypatch, {0: "yes", 1: "yes"})
    items = _drive(leerie, st, caps, 2)
    assert prepared == [] and ran == {}
    assert all(items[i]["confirmed"] is True for i in ("0", "1"))
