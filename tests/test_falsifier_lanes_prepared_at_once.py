"""The falsifier's checkouts are prepared at once, and each lane serves
samples as soon as it is ready (DESIGN §8 *A pool's checkouts are prepared
at once, and each serves as soon as it is ready*).

Issue #822: `_falsify_items` prepared `falsifier-confirm`, then each
`falsifier-lane<n>` one after another — every lane's install and browser
prerequisites awaited before the next lane was even made — and only then
handed the lanes to the samples. On a real run that was 32 minutes before
the first sample. The real `_falsify_items` drives the schedule here; the
checkout, its install and the worker are stand-ins that record when they
ran.
"""
from __future__ import annotations

import asyncio
import os
import types
from pathlib import Path

from tests.model_time import HANG_SEC


def _stub_falsifier(leerie, tmp_path, monkeypatch, model_time, *, lanes: int,
                    install_sec, failing=()):
    """Stub everything around the preparation and the samples; return
    (st, caps, events). `install_sec` maps a checkout name to how long its
    install takes; a name in `failing` fails its install. An event is
    (instant from the call's start, what, which checkout)."""
    t0 = model_time.now
    events: list[tuple] = []

    def ev(kind, who):
        events.append((model_time.now - t0, kind, who))

    async def kept_checkout(st, name, sha, *, writer):
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        return d
    monkeypatch.setattr(leerie, "_falsifier_kept_checkout", kept_checkout)

    # The confirm checkout is a clone of the run's measurement pool
    # (`_probe_checkout`): the pool itself is real, only its move is stubbed.
    async def pool_move(st, repo, wt, sha, **kw):
        Path(wt).mkdir(parents=True, exist_ok=True)
        return None
    monkeypatch.setattr(leerie, "_reuse_or_rebuild_kept_tree", pool_move)

    async def deps(tree, st, caps, **kw):
        # Named by the caller (`falsifier-confirm`, `falsifier-lane<n>`):
        # the confirm's pool tree is named for what it holds, not for it.
        name = kw["label_prefix"]
        ev("install-start", name)
        await asyncio.sleep(install_sec[name])
        ev("install-end", name)
        return name not in failing
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)

    async def restore(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_restore_tree", restore)
    monkeypatch.setattr(leerie, "_ts_resolvable", lambda *a, **k: True)
    monkeypatch.setattr(leerie, "_measurement_grants",
                        lambda *a, **k: leerie.WorkerGrants((), ()))
    monkeypatch.setattr(leerie, "resolve_test_files_scoped",
                        lambda root: "vitest run {files}")
    monkeypatch.setattr(leerie, "_acceptance_own_start", lambda st: None)
    monkeypatch.setattr(leerie, "_falsifier_place_leads",
                        lambda *a, **k: ("", []))
    monkeypatch.setattr(leerie, "_falsifier_user_prompt",
                        lambda *a, **k: "u")
    monkeypatch.setattr(leerie, "_falsifier_probe_activity",
                        lambda *a, **k: {})
    monkeypatch.setattr(leerie, "_falsifier_reask_reasons",
                        lambda *a, **k: [])
    monkeypatch.setattr(leerie, "_run_repo", lambda st: tmp_path)

    async def gates(st, caps, **kw):
        return {"confirmed": False, "gates": {}}
    monkeypatch.setattr(leerie, "_falsifier_gates", gates)

    async def claude_p(**kw):
        ev("sample", Path(kw["cwd"]).name)
        await asyncio.sleep(0.05)
        return {"verdict": "could_not_demonstrate", "reason": "r"}
    monkeypatch.setattr(leerie, "claude_p", claude_p)

    st = types.SimpleNamespace(
        state_root=tmp_path / "state",
        run_dir=tmp_path / "state" / "runs" / "r", repo_root=tmp_path,
        run_id="r", data={"task": "t", "acceptance": {"sets": []}},
        save=lambda: None, bump_workers=lambda caps: None)
    (st.run_dir / "logs").mkdir(parents=True)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(max_parallel=lanes, falsifier_samples=1)
    return st, caps, events


def _drive(leerie, st, caps, items: int) -> tuple[dict, dict]:
    normalized = [{"item": f"item {i} holds"} for i in range(items)]
    progress: dict = {}

    async def go():
        return await asyncio.wait_for(leerie._falsify_items(
            st, caps, {}, {}, sha="0" * 40, normalized=normalized,
            indices=list(range(items)), parts_by_idx={}, reading={},
            progress=progress), timeout=HANG_SEC)
    meta = asyncio.run(go())
    # The confirm's pool clone is given back, kept, on every exit.
    pool = leerie._MEASURE_POOLS[(os.path.realpath(
        leerie._run_worktrees(st.run_dir)), True)]
    assert [(e["path"].name, e["lessees"]) for e in pool] == [
        (leerie._helper_worktree_path(st, "measure-clone-1").name, 0)]
    return meta, progress


def _at(events, kind, who) -> float:
    return next(t for t, k, w in events if k == kind and w == who)


def test_every_checkout_is_prepared_at_once(leerie, tmp_path, monkeypatch,
                                            model_time):
    """Four lanes and the confirm checkout, each install 4 s: every install
    starts at once, so the preparation takes the slowest install, not the
    sum of the five (20 s)."""
    names = ["falsifier-confirm"] + [f"falsifier-lane{n}" for n in range(4)]
    st, caps, events = _stub_falsifier(
        leerie, tmp_path, monkeypatch, model_time, lanes=4,
        install_sec={n: 4 for n in names})
    meta, progress = _drive(leerie, st, caps, 4)
    assert meta == {"enabled": True, "lanes": 4}
    assert {_at(events, "install-start", n) for n in names} == {0}, events
    assert {_at(events, "install-end", n) for n in names} == {4}, events
    assert sorted(progress["items"]) == ["0", "1", "2", "3"]


def test_a_sample_starts_before_the_slowest_lane_is_ready(
        leerie, tmp_path, monkeypatch, model_time):
    """One lane's install takes 2 s, the others' 0.05 s: the samples run on
    the ready lanes meanwhile — every one of the six items is sampled
    before the slow lane is ready, none on it."""
    sec = {"falsifier-confirm": 0.05, "falsifier-lane0": 0.05,
           "falsifier-lane1": 0.05, "falsifier-lane2": 2.0}
    st, caps, events = _stub_falsifier(
        leerie, tmp_path, monkeypatch, model_time, lanes=3,
        install_sec=sec)
    meta, progress = _drive(leerie, st, caps, 6)
    slow_ready = _at(events, "install-end", "falsifier-lane2")
    samples = [(t, w) for t, k, w in events if k == "sample"]
    assert len(samples) == 6
    assert all(t < slow_ready for t, _ in samples), events
    assert {w for _, w in samples} <= {"falsifier-lane0", "falsifier-lane1"}
    assert meta == {"enabled": True, "lanes": 3}


def test_a_lane_that_fails_leaves_the_others_serving(
        leerie, tmp_path, monkeypatch, model_time):
    sec = {"falsifier-confirm": 0.05, "falsifier-lane0": 0.05,
           "falsifier-lane1": 0.05}
    st, caps, events = _stub_falsifier(
        leerie, tmp_path, monkeypatch, model_time, lanes=2,
        install_sec=sec, failing={"falsifier-lane0"})
    meta, progress = _drive(leerie, st, caps, 3)
    assert {w for _, k, w in events if k == "sample"} == {"falsifier-lane1"}
    assert sorted(progress["items"]) == ["0", "1", "2"]


def test_no_lane_ready_is_a_skip_not_a_hang(leerie, tmp_path, monkeypatch,
                                            model_time):
    sec = {"falsifier-confirm": 0.05, "falsifier-lane0": 0.1,
           "falsifier-lane1": 0.2}
    st, caps, events = _stub_falsifier(
        leerie, tmp_path, monkeypatch, model_time, lanes=2,
        install_sec=sec,
        failing={"falsifier-lane0", "falsifier-lane1"})
    meta, progress = _drive(leerie, st, caps, 2)
    assert meta == {"enabled": False,
                    "skipped": "no falsifier checkout could be prepared"}
    assert not [e for e in events if e[1] == "sample"]


def test_a_confirm_checkout_that_fails_waits_for_the_lanes(
        leerie, tmp_path, monkeypatch, model_time):
    """The confirm checkout's install fails: the call is skipped as before,
    and every lane already being prepared finishes its install first (a
    kept checkout's install is the next call's)."""
    sec = {"falsifier-confirm": 0.05, "falsifier-lane0": 0.3,
           "falsifier-lane1": 0.3}
    st, caps, events = _stub_falsifier(
        leerie, tmp_path, monkeypatch, model_time, lanes=2,
        install_sec=sec, failing={"falsifier-confirm"})
    meta, progress = _drive(leerie, st, caps, 2)
    assert meta == {"enabled": False, "skipped": "dependency install failed"}
    assert not [e for e in events if e[1] == "sample"]
    ended = {w for _, k, w in events if k == "install-end"}
    assert ended == {"falsifier-confirm", "falsifier-lane0",
                     "falsifier-lane1"}
