"""A resume continues an acceptance repair round from its record (DESIGN §8
*A repair round's progress is recorded step by step, and a resume continues
it*; #706).

Each test drives the real gate (`_run_acceptance_gate`: real git, the real
held-out evaluation, the real delivery ratchet) with only the worker
(`claude_p`) stubbed, stops the process at one step with a `_Killed` — not an
`Exception`, so nothing the gate catches can absorb it — reloads `state.json`
as a resume would, and runs the gate again. Before the fix the round reached
disk only when settled, so every one of these stops re-ran the finished
worker on top of its own commit.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (  # noqa: F401  (fixtures by name)
    EFFORTS, FIXED, MODELS, _caps, _clear_deps_memo, _confirm_at_once, _git,
    _Killed, _make_sets, _no_set_audit, _repo, _script_axes, _st, _staging)


def _setup(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)
    return st, staging, _git(staging, "rev-parse", "HEAD")


def _worker(leerie, monkeypatch, *, fail: bool = False) -> list[str]:
    """The repair worker: commits the fix (distinct content per call, so a
    re-run is a new commit); `fail` raises a WorkerError after committing."""
    calls: list[str] = []

    async def fixer(**kw):
        calls.append(kw["sid"])
        cwd = Path(kw["cwd"])
        (cwd / "calc.py").write_text(FIXED + f"\n# attempt {len(calls)}\n")
        _git(cwd, "commit", "-qam", f"conformer: fix add ({len(calls)})")
        if fail:
            raise leerie.WorkerError("schema miss after committing")
        return {}
    monkeypatch.setattr(leerie, "claude_p", fixer)
    return calls


def _count(leerie, monkeypatch, name: str, *, kill_once: bool = False,
           after: bool = False, only=None) -> list[str]:
    """Count calls to `leerie.<name>` (those `only(args, kwargs)` selects);
    `kill_once` stops the process at the first selected call — before it
    runs, or `after` it returned."""
    real = getattr(leerie, name)
    seen: list[str] = []

    async def wrapped(*a, **kw):
        sel = only is None or only(a, kw)
        if sel:
            seen.append(name)
            if kill_once and len(seen) == 1 and not after:
                raise _Killed(f"stopped in {name}")
        out = await real(*a, **kw)
        if sel and kill_once and len(seen) == 1 and after:
            raise _Killed(f"stopped after {name}")
        return out
    monkeypatch.setattr(leerie, name, wrapped)
    return seen


def _gate_r1(a, kw) -> bool:
    return (a[4] if len(a) > 4 else kw.get("label")) == "gate-r1"


def _run(leerie, st):
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))


def _stop_and_reload(leerie, st):
    with pytest.raises(_Killed):
        _run(leerie, st)
    st.data = json.loads((st.run_dir / "state.json").read_text())
    return st.data["acceptance"]["gate"]


def _log(staging, start) -> list[str]:
    return _git(staging, "log", "--format=%s", f"{start}..HEAD").splitlines()


def test_a_stop_in_the_rounds_evaluation_does_not_rerun_its_worker(
        leerie, tmp_path, monkeypatch):
    st, staging, start = _setup(leerie, tmp_path, monkeypatch)
    calls = _worker(leerie, monkeypatch)
    _count(leerie, monkeypatch, "_evaluate_acceptance_sets", kill_once=True,
           only=_gate_r1)
    gate = _stop_and_reload(leerie, st)
    commit = _git(staging, "rev-parse", "HEAD")
    assert calls == ["acceptance-repair-r1"]
    assert gate["rounds"] == []
    # The worker's end is on disk with the commit it left.
    assert gate["round_pre"] == {"round": 1, "sha": start,
                                 "worker": {"sha": commit, "error": None}}

    _run(leerie, st)
    gate = st.data["acceptance"]["gate"]
    assert calls == ["acceptance-repair-r1"]          # not run again
    assert _log(staging, start) == ["conformer: fix add (1)"]
    (r1,) = gate["rounds"]
    assert (r1["pre_sha"], r1["sha"]) == (start, commit)
    assert not r1.get("rollback_reason") and r1["fixed_cases"]
    assert all(r["passed"] for r in gate["final"])
    assert gate["final_sha"] == commit
    assert "round_pre" not in gate


def test_a_stop_after_the_merge_checks_reuses_every_recorded_step(
        leerie, tmp_path, monkeypatch):
    """Where the observed stops came: after the evaluation, the test-axis
    route and the merge checks, in the ratchet's later reads."""
    st, staging, start = _setup(leerie, tmp_path, monkeypatch)
    calls = _worker(leerie, monkeypatch)
    evals = _count(leerie, monkeypatch, "_evaluate_acceptance_sets",
                   only=_gate_r1)
    near = _count(leerie, monkeypatch, "_near_rejection")
    exe = _count(leerie, monkeypatch, "_ratchet_exec")
    mc = _count(leerie, monkeypatch, "_ci_round_regressions")
    _count(leerie, monkeypatch, "_delivery_ratchet", kill_once=True,
           after=True)
    gate = _stop_and_reload(leerie, st)
    commit = _git(staging, "rev-parse", "HEAD")
    flight = gate["round_pre"]
    assert (len(calls), len(evals), len(near), len(mc)) == (1, 1, 1, 1)
    assert flight["worker"] == {"sha": commit, "error": None}
    assert flight["results_sha"] == commit and flight["retried"] is False
    assert all(r["passed"] for r in flight["results"])
    assert isinstance(flight["exec"], dict) and "new" in flight["exec"]
    assert flight["merge_checks"] == {}       # no gating check here
    recorded_exec = flight["exec"]
    del calls[:], evals[:], near[:], exe[:], mc[:]

    _run(leerie, st)
    gate = st.data["acceptance"]["gate"]
    # Nothing the record holds is run again.
    assert (calls, evals, near, exe, mc) == ([], [], [], [], [])
    assert _log(staging, start) == ["conformer: fix add (1)"]
    (r1,) = gate["rounds"]
    assert (r1["pre_sha"], r1["sha"]) == (start, commit)
    assert r1["ratchet"]["new_failures"] == list(recorded_exec["new"])
    assert not r1.get("rollback_reason")
    assert all(r["passed"] for r in gate["final"])


def test_a_worker_that_committed_then_failed_is_not_rerun(
        leerie, tmp_path, monkeypatch):
    st, staging, start = _setup(leerie, tmp_path, monkeypatch)
    calls = _worker(leerie, monkeypatch, fail=True)
    _count(leerie, monkeypatch, "_evaluate_acceptance_sets", kill_once=True,
           only=_gate_r1)
    gate = _stop_and_reload(leerie, st)
    commit = _git(staging, "rev-parse", "HEAD")
    worker = gate["round_pre"]["worker"]
    assert worker["sha"] == commit and "schema miss" in worker["error"]

    _run(leerie, st)
    gate = st.data["acceptance"]["gate"]
    assert calls == ["acceptance-repair-r1"]
    (r1,) = gate["rounds"]
    assert "schema miss" in r1["error"]
    assert (r1["pre_sha"], r1["sha"]) == (start, commit)
    assert all(r["passed"] for r in r1["results"])
    assert _log(staging, start) == ["conformer: fix add (1)"]


def test_a_record_that_does_not_match_staging_redoes_the_round(
        leerie, tmp_path, monkeypatch):
    """HEAD is no longer the commit the record names: the record describes
    another tree, so the worker runs again and no recorded step is read."""
    st, staging, start = _setup(leerie, tmp_path, monkeypatch)
    calls = _worker(leerie, monkeypatch)
    _count(leerie, monkeypatch, "_evaluate_acceptance_sets", kill_once=True,
           only=_gate_r1)
    gate = _stop_and_reload(leerie, st)
    recorded = gate["round_pre"]["worker"]["sha"]
    (staging / "calc.py").write_text(FIXED + "\n# moved\n")
    _git(staging, "commit", "-qam", "conformer: moved past the record")

    _run(leerie, st)
    gate = st.data["acceptance"]["gate"]
    assert calls == ["acceptance-repair-r1", "acceptance-repair-r1"]
    (r1,) = gate["rounds"]
    head = _git(staging, "rev-parse", "HEAD")
    assert r1["sha"] == head != recorded
    assert _log(staging, start)[0] == "conformer: fix add (2)"
