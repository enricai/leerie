"""The plan-time cycle gate, the phase 2¾ backstop and the scheduler must all
obtain their edge graph from `_build_predecessor_graph`, and the Tarjan pass
must live only in the shared helpers. Behaviour tests live elsewhere; this
pins the single-definition-of-edge-graph invariant."""
from __future__ import annotations

import inspect
import itertools
import random
import re

import pytest

from tests.source_calls import call_offsets


def _st(sid, *, provides=(), requires=(), depends_on=(), ext=()):
    reqs = [{"tag": r, "extent": "in_plan"} for r in requires]
    reqs += [{"tag": r, "extent": "external"} for r in ext]
    return {"id": sid, "title": sid, "intent": sid,
            "provides": list(provides), "requires": reqs,
            "depends_on": list(depends_on), "files_likely_touched": [],
            "success_criteria_seed": "ok", "size": "small"}


def _plans(*sts):
    return [{"domain": "d", "status": "ready", "subtasks": list(sts)}]


def _mixed_plans():
    return _plans(
        _st("a-001", provides=["cap-a"], depends_on=["b-001"]),
        _st("b-001", requires=["cap-a"]),            # cycle a<->b
        _st("c-001", requires=["cap-a"], ext=["ext-x"]),  # downstream of cycle
        _st("d-001", provides=["cap-d"]),
        _st("e-001", requires=["cap-d"], depends_on=["d-001"]),  # acyclic
    )


@pytest.fixture
def spy(leerie, monkeypatch):
    calls = []
    real = leerie._build_predecessor_graph

    def wrapped(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(leerie, "_build_predecessor_graph", wrapped)
    return calls


def test_plan_gate_uses_shared_graph(leerie, spy):
    leerie._plan_cycle_sccs(_mixed_plans())
    assert len(spy) == 1


def test_backstop_helpers_use_shared_graph(leerie, spy):
    subs = leerie._flatten_plans_to_subtasks(_mixed_plans())
    leerie._cyclic_edges(subs)
    assert len(spy) == 1
    leerie._would_cycle_after(_mixed_plans(), lambda p: None)
    assert len(spy) == 3  # base + trial


def test_scheduler_uses_shared_graph(leerie, spy):
    leerie._schedule(_plans(_st("d-001", provides=["x"]),
                            _st("e-001", requires=["x"])))
    assert len(spy) >= 1


def test_no_inline_graph_sequence_in_gates(leerie):
    # Tarjan is only invoked by the graph helpers, never inline in a gate.
    allowed = {"_plan_cycle_sccs", "_cyclic_edges", "_tarjan_sccs"}
    for name, fn in inspect.getmembers(leerie, inspect.isfunction):
        if fn.__module__ != leerie.__name__ or name in allowed:
            continue
        src = inspect.getsource(fn)
        assert not call_offsets(src, "_tarjan_sccs"), (
            f"{name} runs its own Tarjan")
    for name in ("phase_reconcile", "_would_cycle_after", "_schedule"):
        src = inspect.getsource(getattr(leerie, name))
        assert not re.search(r"succ\[\w+\]\.add\(", src), \
            f"{name} builds succ inline"
    # The gates reach the graph through the shared entry points.
    assert call_offsets(inspect.getsource(leerie.phase_reconcile),
                        "_plan_cycle_sccs")
    assert call_offsets(inspect.getsource(leerie._would_cycle_after),
                        "_cyclic_edges")
    assert call_offsets(inspect.getsource(leerie._schedule),
                        "_build_predecessor_graph")


def _descendants(succ, seeds):
    seen, stack = set(seeds), list(seeds)
    while stack:
        for n in succ[stack.pop()]:
            if n not in seen:
                seen.add(n)
                stack.append(n)
    return seen


def _scheduler_blocked(leerie, monkeypatch, plans):
    class Died(Exception):
        pass

    def fake_die(msg, *a, **k):
        raise Died(msg)

    monkeypatch.setattr(leerie, "die", fake_die)
    try:
        leerie._schedule(plans)
    except Died as e:
        m = re.search(r"dependency cycle among subtasks: (.*)", str(e))
        return set(m.group(1).split(", ")) if m else None
    return set()


def _check(leerie, monkeypatch, plans):
    _, sccs, succ, _ = leerie._plan_cycle_sccs(plans)
    cyc = {s for comp in sccs for s in comp}
    blocked = _scheduler_blocked(leerie, monkeypatch, plans)
    assert blocked is not None
    # Scheduler blocks exactly the cyclic members and what depends on them.
    assert blocked == (_descendants(succ, cyc) if cyc else set())
    assert (not cyc) == (not blocked)


def test_gate_sccs_match_scheduler_blocked_set(leerie, monkeypatch):
    _check(leerie, monkeypatch, _mixed_plans())


def test_differential_random_plans(leerie, monkeypatch):
    rng = random.Random(7)
    ids = [f"s-{i:03d}" for i in range(6)]
    tags = ["t1", "t2", "t3"]
    for _ in range(40):
        sts = []
        for sid in ids:
            sts.append(_st(
                sid,
                provides=rng.sample(tags, rng.randint(0, 1)),
                requires=rng.sample(tags, rng.randint(0, 1)),
                depends_on=[d for d in ids if d != sid and rng.random() < .15],
                ext=["ext"] if rng.random() < .2 else ()))
        _check(leerie, monkeypatch, _plans(*sts))
