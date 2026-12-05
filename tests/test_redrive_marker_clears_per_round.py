"""A wave-end re-drive round's in-flight marker ends with THAT round's
verdict, not with its slowest sibling's (DESIGN §6 *A re-drive interrupted
mid-round is undone, never integrated*; issue #707).

Driven for real, like tests/test_resume_interrupted_redrive.py: a git repo,
the real scripts, the real `phase_execute`, both wave-end re-drives and the
real resume (`State.load`, `_undo_interrupted_redrives`). Only the
implementer (`_settle_subtask`) and the coverage measurement are scripted.
Wave `[a, b]`, both re-driven in one round: `a`'s round reaches its verdict
and returns; then `b`'s session dies. The resume must keep `a`'s verdict —
its status, its commits, its spent charge — and undo only `b`'s round."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.test_resume_interrupted_redrive import (_commit, _resume,
                                                   _run_branch_file)
from tests.test_resume_unintegrated_complete import _Crash, _setup


def _patch(leerie: ModuleType, monkeypatch: pytest.MonkeyPatch, repo: Path,
           *, kind: str, calls: list, crash: dict) -> None:
    """`kind` "blocked": both subtasks end blocked and are re-driven; `a`'s
    re-drive settles `unconverged`. `kind` "coverage": both complete, and
    each one's coverage fires until its re-drive commits; `a`'s coverage
    re-drive completes. In both, `b`'s re-drive session dies (once, while
    `crash["b"]`) only after `a`'s settle has returned and the loop has had
    its turn to record it."""
    monkeypatch.setattr(leerie, "_warn_scoped_degraded_once",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_disk_free_ratio", lambda *a: 1.0)

    async def _noop(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(leerie, "_assert_repo_unchanged", _noop)
    state = {"ev": None}
    redone: set[str] = set()

    def ev() -> asyncio.Event:
        # One event per event loop: each `phase_execute` runs its own.
        loop = asyncio.get_running_loop()
        if state["ev"] is None or state["ev"][0] is not loop:
            state["ev"] = (loop, asyncio.Event())
        return state["ev"][1]

    async def settle(sid: str, leerie_dir: Path, caps: dict, st: Any,
                     models: dict, efforts: dict,
                     redrive_note: str | None = None) -> dict:
        calls.append((sid, redrive_note is not None))
        if redrive_note is None:
            _commit(repo, sid, f"{sid}.txt", f"{sid} work\n")
            status = "blocked" if kind == "blocked" else "complete"
            st.data["subtask_status"][sid] = status
            st.save()
            if status == "blocked":
                return {"subtask_id": sid, "status": "blocked",
                        "blocker": "x", "blocker_kind": "other"}
            return {"subtask_id": sid, "status": "complete", "summary": "ok"}
        if sid == "b" and crash.get("b"):
            await ev().wait()
            # `a`'s settle still releases its trees after the implementer
            # returns. Wait (bounded) for the loop to have recorded `a`'s
            # round; the session dies either way — on a loop that keeps the
            # marker until the gather ends, after the bound.
            for _ in range(500):
                if "a" not in (st.data.get("redrive_in_flight") or {}):
                    break
                await asyncio.sleep(0.01)
            crash["b"] = False
            raise _Crash("killed mid b re-drive, after a's round settled")
        _commit(repo, sid, f"{sid}-redrive.txt", "done\n")
        redone.add(sid)
        status = "unconverged" if kind == "blocked" else "complete"
        st.data["subtask_status"][sid] = status
        if status == "unconverged":
            st.data.setdefault("unconverged_subtasks", {})[sid] = {
                "reason": "still refuted"}
        st.save()
        if sid == "a":
            ev().set()
        return {"subtask_id": sid, "status": status, "summary": "ok",
                **({"blocker": "still refuted", "blocker_kind": "other"}
                   if status == "unconverged" else {})}
    monkeypatch.setattr(leerie, "_settle_subtask", settle)

    async def measure(sid: str, tree: Path, *a: Any, **k: Any) -> dict:
        # Fires until the subtask's re-drive has committed its tests: `b`,
        # whose session died, fires again on the resume.
        fire = kind == "coverage" and sid not in redone
        return {"measured": True, "share": 1.0 if fire else 0.0,
                "uncovered": {f"{sid}.txt": [1]} if fire else {}}

    async def gaps(*a: Any, **k: Any) -> list:
        return []
    monkeypatch.setattr(leerie, "_measure_subtask_coverage", measure)
    monkeypatch.setattr(leerie, "_settle_typed_gaps", gaps)


def _execute(leerie: ModuleType, st: Any) -> None:
    asyncio.run(leerie.phase_execute(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), {}, {}))


def _crash_then_resume(leerie: ModuleType, tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch,
                       kind: str) -> tuple[Path, Any, list]:
    repo, root, st = _setup(leerie, tmp_path, monkeypatch)
    calls: list = []
    _patch(leerie, monkeypatch, repo, kind=kind, calls=calls,
           crash={"b": True})
    try:
        _execute(leerie, st)
        raise AssertionError("b's re-drive session was meant to die")
    except _Crash:
        pass
    st.release_lock()
    st2 = _resume(leerie, root, repo)
    return repo, st2, calls


def test_a_settled_blocked_round_survives_a_siblings_crash(
        leerie: ModuleType, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    repo, st2, calls = _crash_then_resume(leerie, tmp_path, monkeypatch,
                                          "blocked")
    # On disk at the stop: `a`'s round is decided, so its marker is gone
    # and its charge closed (the load hands back only open ones); `b`'s
    # round is still in flight.
    assert sorted(st2.data.get("redrive_in_flight") or {}) == ["b"]
    assert st2.data["redrive_rounds"]["a"] == 1
    assert st2.data["redrive_rounds"]["b"] == 0       # handed back at load
    assert st2.data["subtask_status"]["a"] == "unconverged"
    del calls[:]
    _execute(leerie, st2)
    # The resume re-drives `b` only; `a`'s verdict stands.
    assert ("a", True) not in calls
    assert ("b", True) in calls
    assert st2.data["subtask_status"]["a"] == "unconverged"
    assert st2.data["redrive_rounds"]["a"] == 1
    assert not any(r.get("label", "").startswith("a ")
                   for r in st2.data.get("round_rollbacks") or [])
    assert not st2.data.get("redrive_in_flight")


def test_a_settled_coverage_round_survives_a_siblings_crash(
        leerie: ModuleType, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    repo, st2, calls = _crash_then_resume(leerie, tmp_path, monkeypatch,
                                          "coverage")
    assert sorted(st2.data.get("redrive_in_flight") or {}) == ["b"]
    rec_a = st2.data["coverage_redrive"]["a"]
    assert rec_a["drawn"] == 1
    assert st2.data["coverage_redrive"]["b"]["drawn"] == 0
    del calls[:]
    _execute(leerie, st2)
    assert ("a", True) not in calls
    assert ("b", True) in calls
    rec_a = st2.data["coverage_redrive"]["a"]
    # `a`'s round stands: not marked interrupted, its count spent, and its
    # re-drive commit is what integration merged.
    assert rec_a["drawn"] == 1
    assert not rec_a["rounds"][-1].get("interrupted")
    assert rec_a["final"] == "covered"
    assert _run_branch_file(repo, "a-redrive.txt") == "done\n"
    assert not st2.data.get("redrive_in_flight")
