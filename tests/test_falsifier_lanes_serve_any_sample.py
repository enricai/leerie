"""A free falsifier lane takes any item's next sample (DESIGN §8 *A free
lane takes any item's next sample*, #831).

Each item's samples used to run one after another on one lane, and the pool
held one lane per item: with fewer items than `max_parallel` (or once the
last items were left) the other lanes idled while those items' sample chains
ran. Measured on a finished run: the phase's last ~38 min on at most 2 of 5
lanes.

The real `_falsify_items` schedules here; only the worker (it answers when
the test says), the gates (a fixed verdict) and the checkouts around them are
stand-ins. Each test names, turn by turn, the samples that must be running
together and which of them ends: timed by sleeps, two samples drawn in order
could start in the other one on a loaded host.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import types
from pathlib import Path

Sample = tuple[int, int]  # (item, sample number)


class _Stage:
    """The samples running now, each until `play` ends it."""

    def __init__(self) -> None:
        self.started: list[Sample] = []
        self._running: dict[Sample, asyncio.Event] = {}
        self._over = False
        self._recorded = 0

    @contextlib.contextmanager
    def recording(self, real):
        """`_calls_collected`, which closes around a sample in the same step
        of the loop that records its verdict and empties the queue of it."""
        with real() as ids:
            yield ids
        self._recorded += 1

    async def run(self, s: Sample) -> None:
        self.started.append(s)
        ends = self._running[s] = asyncio.Event()
        if not self._over:
            await ends.wait()
        del self._running[s]

    async def play(self, turns: list[tuple[set[Sample], set[Sample]]]
                   ) -> None:
        """For each `(running, ending)`: wait until that many samples run,
        assert they are those, end `ending` and wait until their verdicts are
        recorded. A sample started after the last turn ends at once."""
        async def until(reached) -> None:
            for _ in range(6000):
                if reached():
                    return
                await asyncio.sleep(0.01)

        try:
            for running, ending in turns:
                await until(lambda: len(self._running) == len(running))
                assert set(self._running) == running
                recorded = self._recorded + len(ending)
                for s in ending:
                    self._running[s].set()
                await until(lambda: self._recorded == recorded)
                assert self._recorded == recorded
        finally:
            self._over = True
            for ends in self._running.values():
                ends.set()


def _schedule_stubs(leerie, tmp_path, monkeypatch, *, lanes: int, k: int,
                    confirms):
    """Stub everything around the schedule. `confirms(i, n)` is the verdict
    of sample n of item i. Returns (st, caps, stage, prepared)."""
    stage = _Stage()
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
        await stage.run(ids(kw["sid"]))
        return {"verdict": "unmet_demonstrated", "item_span_quote": "q"}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    real_collected = leerie._calls_collected
    monkeypatch.setattr(leerie, "_calls_collected",
                        lambda: stage.recording(real_collected))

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
    return st, caps, stage, prepared


def _drive(leerie, st, caps, stage: _Stage, items: int,
           turns: list[tuple[set[Sample], set[Sample]]]) -> dict:
    normalized = [{"item": f"item {i} holds"} for i in range(items)]
    progress: dict = {}

    async def go() -> None:
        phase = asyncio.ensure_future(leerie._falsify_items(
            st, caps, {}, {}, sha="0" * 40, normalized=normalized,
            indices=list(range(items)), parts_by_idx={}, progress=progress,
            persist=None))
        try:
            await stage.play(turns)
        finally:
            await phase
    asyncio.run(go())
    # Every measurement-pool tree the call took is given back, kept.
    pool = leerie._MEASURE_POOLS.get((os.path.realpath(
        leerie._run_worktrees(st.run_dir)), True), [])
    assert all(e["lessees"] == 0 for e in pool), pool
    return progress["items"]


def test_two_items_three_samples_on_five_lanes_take_one_sample_length(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: 2 items x 3 samples, 5 lanes, nothing confirms.
    Five lanes are prepared and serve five samples at once, then the sixth:
    two sample lengths, not the three a chain per item took (2 lanes, 3 in a
    row)."""
    st, caps, stage, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=5, k=3,
        confirms=lambda i, n: False)
    five = {(0, 0), (1, 0), (0, 1), (1, 1), (0, 2)}
    items = _drive(leerie, st, caps, stage, 2, [
        (five, five), ({(1, 2)}, {(1, 2)})])
    assert len(prepared) == 5
    for i in ("0", "1"):
        assert items[i]["confirmed"] is False
        assert [s["sample"] for s in items[i]["samples"]] == [0, 1, 2]
        assert all(s["confirmed"] is False for s in items[i]["samples"])


def test_one_item_alone_draws_its_samples_on_free_lanes_at_once(
        leerie, tmp_path, monkeypatch):
    """1 item x 3 samples, 5 lanes: three lanes, all three samples at
    once, the phase one sample's length."""
    st, caps, stage, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=5, k=3,
        confirms=lambda i, n: False)
    three = {(0, 0), (0, 1), (0, 2)}
    items = _drive(leerie, st, caps, stage, 1, [(three, three)])
    assert len(prepared) == 3
    assert [s["sample"] for s in items["0"]["samples"]] == [0, 1, 2]


def test_no_sample_starts_after_its_item_confirmed(leerie, tmp_path,
                                                   monkeypatch):
    """1 item x 3 samples, 2 lanes: s0 confirms while s1 runs. s2
    never starts; s1 runs to its end and is recorded; the item is
    confirmed."""
    st, caps, stage, _p = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=2, k=3,
        confirms=lambda i, n: n == 0)
    items = _drive(leerie, st, caps, stage, 1, [
        ({(0, 0), (0, 1)}, {(0, 0)}), ({(0, 1)}, {(0, 1)})])
    assert sorted(stage.started) == [(0, 0), (0, 1)]
    rec = items["0"]
    assert rec["confirmed"] is True
    assert [(s["sample"], s["confirmed"]) for s in rec["samples"]] == [
        (0, True), (1, False)]


def test_every_items_first_sample_goes_before_any_second(
        leerie, tmp_path, monkeypatch):
    """3 items x 2 samples, 2 lanes: item 2's first sample takes the first
    lane that frees, ahead of items 0 and 1's second samples, so the
    early stop still saves work where it can."""
    st, caps, stage, _p = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=2, k=2,
        confirms=lambda i, n: False)
    _drive(leerie, st, caps, stage, 3, [
        ({(0, 0), (1, 0)}, {(0, 0)}),
        ({(1, 0), (2, 0)}, {(1, 0)}),
        ({(2, 0), (0, 1)}, {(2, 0)}),
        ({(0, 1), (1, 1)}, {(0, 1)}),
        ({(1, 1), (2, 1)}, {(1, 1), (2, 1)})])
    assert len(stage.started) == 6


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
        leerie, tmp_path, monkeypatch):
    """Item 0's replayed sample is answered yes (confirmed), item 1's no:
    only item 1's samples 1 and 2 are left, so two lanes are prepared, not
    one per sample of every item, and item 0 draws nothing."""
    st, caps, stage, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=5, k=3,
        confirms=lambda i, n: False)
    _replayed(leerie, monkeypatch, {0: "yes", 1: "no"})
    two = {(1, 1), (1, 2)}
    items = _drive(leerie, st, caps, stage, 2, [(two, two)])
    assert len(prepared) == 2
    assert sorted(stage.started) == [(1, 1), (1, 2)]
    assert items["0"]["confirmed"] is True
    assert [s["sample"] for s in items["0"]["samples"]] == [0]
    assert items["1"]["confirmed"] is False
    assert [s["sample"] for s in items["1"]["samples"]] == [0, 1, 2]


def test_a_resume_with_every_item_settled_prepares_no_lane(
        leerie, tmp_path, monkeypatch):
    st, caps, stage, prepared = _schedule_stubs(
        leerie, tmp_path, monkeypatch, lanes=5, k=3,
        confirms=lambda i, n: False)
    _replayed(leerie, monkeypatch, {0: "yes", 1: "yes"})
    items = _drive(leerie, st, caps, stage, 2, [])
    assert prepared == [] and stage.started == []
    assert all(items[i]["confirmed"] is True for i in ("0", "1"))
