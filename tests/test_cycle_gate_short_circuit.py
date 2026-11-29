"""phase 2½ short-circuit must stay acyclicity-aware: a planner-authored
cycle (depends_on + resolved requires->provides edges) with zero unresolved
requires must enter the cycle-resolution flow, not return unchecked."""
from __future__ import annotations

import asyncio

import pytest

_CONF = {"reconciliation": 9.5, "basis": "test", "falsifiers_tested": [],
         "contradictions_reconciled": [], "gap_to_close": {}}


def _empty_output(**over) -> dict:
    out = {"renames": [], "tag_ops": [], "added_requires": [],
           "confidence": _CONF, "added_subtasks": [],
           "dependency_edges": [], "merged_subtasks": []}
    out.update(over)
    return out


def _st(sid, *, provides=(), requires=(), depends_on=()):
    return {"id": sid, "title": sid, "intent": sid,
            "provides": list(provides),
            "requires": [{"tag": r, "extent": "in_plan"} for r in requires],
            "depends_on": list(depends_on),
            "files_likely_touched": [], "success_criteria_seed": "ok",
            "size": "small"}


def _plan(domain, *subtasks):
    return {"domain": domain, "status": "ready", "subtasks": list(subtasks)}


def _state(leerie, tmp_path):
    root = tmp_path / ".leerie"
    run_id = "test-shortcircuit-aaa111"
    (root / "runs" / run_id).mkdir(parents=True)
    st = leerie.State(root, run_id)
    st.data = {"task": "test", "worker_count": 0}
    st.save()
    return st


def _run(leerie, monkeypatch, tmp_path, plans, outputs):
    calls: list[dict] = []

    async def fake_claude_p(**kwargs):
        calls.append(kwargs)
        return outputs[min(len(calls), len(outputs)) - 1]

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    st = _state(leerie, tmp_path)
    caps = dict(leerie.DEFAULT_CAPS)
    res = asyncio.run(leerie.phase_reconcile(
        plans, "task", st, caps, {"reconciler": "opus"},
        {"reconciler": "high"}))
    return res, calls


def _cyclic_plans():
    # a-001 depends_on b-001; b-001 requires a tag a-001 provides: one cycle,
    # every requires resolved.
    return [
        _plan("feature-implementation",
              _st("feat-001", provides=["cap-a"], depends_on=["test-001"])),
        _plan("testing", _st("test-001", requires=["cap-a"])),
    ]


def test_cycle_without_unresolved_requires_enters_resolution(
        leerie, monkeypatch, tmp_path, capsys):
    plans = _cyclic_plans()
    assert leerie._compute_unresolved_requires(plans) == []
    # Reconciler never breaks the cycle -> retry, then die on exhaustion.
    with pytest.raises(SystemExit) as exc:
        _run(leerie, monkeypatch, tmp_path, plans, [_empty_output()])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "feat-001" in err and "test-001" in err


def test_cycle_without_unresolved_requires_reconciler_invoked_and_resolves(
        leerie, monkeypatch, tmp_path):
    plans = _cyclic_plans()
    breaker = _empty_output(merged_subtasks=[{
        "into": "feat-001", "from": "test-001", "reason": "break cycle"}])
    res, calls = _run(leerie, monkeypatch, tmp_path, plans,
                      [_empty_output(), breaker])
    assert len(calls) == 2
    cyc = leerie._plan_cycle_sccs(res)[1]
    assert not cyc


def test_acyclic_no_unresolved_returns_same_list_without_worker(
        leerie, monkeypatch, tmp_path):
    plans = [
        _plan("feature-implementation", _st("feat-001", provides=["cap-a"])),
        _plan("testing", _st("test-001", requires=["cap-a"],
                             depends_on=["feat-001"])),
    ]
    res, calls = _run(leerie, monkeypatch, tmp_path, plans, [_empty_output()])
    assert res is plans
    assert calls == []


def test_archived_shape_diamond_and_chain_not_rejected(
        leerie, monkeypatch, tmp_path):
    plans = [
        _plan("feature-implementation",
              _st("feat-001", provides=["a"]),
              _st("feat-002", provides=["b"], requires=["a"]),
              _st("feat-003", provides=["c"], requires=["a"],
                  depends_on=["feat-001"])),
        _plan("testing",
              _st("test-001", requires=["b", "c"],
                  depends_on=["feat-002", "feat-003"]),
              _st("test-002", requires=["a"], depends_on=["test-001"])),
        _plan("documentation",
              _st("docs-001", depends_on=["feat-001", "test-002"])),
    ]
    res, calls = _run(leerie, monkeypatch, tmp_path, plans, [_empty_output()])
    assert res is plans
    assert calls == []
