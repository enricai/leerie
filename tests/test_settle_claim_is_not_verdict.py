"""A settle's claim is not its verdict (DESIGN §6, #878).

An implementer's `complete` is a claim; the settle decides it in the gates
after it — the commit check, the protected paths, the conformer's rounds and
the completeness gate. The status used to be written `complete` at the claim,
so a stop inside those gates (a conformer round cut off mid-way) left
`complete` on disk, the resume skipped the subtask as settled and integration
merged its undecided commits.

These drive the real `_settle_subtask` against a real git worktree (the
`env` fixture), stubbing only the implementer worker (it commits and claims
`complete`) and `_run_conformance_phase`, and read the status from the
state file on disk — what a resume reads — never from memory.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from tests.test_oom_naming import env  # noqa: F401  (pytest fixture)
from tests.test_unreviewed_subtasks import _stub_complete_implementer


class _Stop(BaseException):
    """A stop the settle cannot handle: a kill, an OOM, a `die()` elsewhere.
    A BaseException, so the conformance block's advisory `except Exception`
    does not turn it into a warning."""


def _disk_status(st, sid: str) -> str | None:
    return (json.loads(st.path.read_text()).get("subtask_status")
            or {}).get(sid)


def _head(worktree) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=worktree,
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _clean_conf(sid: str, defects: list | None = None) -> dict:
    return {"subtask_id": sid, "solution_defects": defects or [],
            "confidence": {"conformance": 9.0},
            "production_evidence": {"exercised": False,
                                    "unexercisable_reason": "test stub"}}


def _settle(env):
    return asyncio.run(env["leerie"]._settle_subtask(
        env["sid"], env["run_dir"], env["caps"], env["st"], env["models"],
        env["efforts"]))


def test_a_stop_inside_the_conformer_phase_leaves_the_subtask_unsettled(
        env, monkeypatch):  # noqa: F811
    """The #878 shape: the process stops while a conformer round works on
    the branch. On disk the subtask reads `in_progress` — not a status
    resume skips, so it is re-settled with every gate, never integrated."""
    c = env["leerie"]
    sid = env["sid"]
    _stub_complete_implementer(c, env["worktree"], monkeypatch, {"n": 0})
    seen: dict = {}

    async def _conformer_cut_off(sid_, leerie_dir, worktree, *a, **k):
        # The round commits, then the process stops before its verdict.
        (worktree_path := env["worktree"]).joinpath("half.txt").write_text(
            "half a conformer round\n")
        subprocess.run(["git", "add", "-A"], cwd=worktree_path, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "conformer: half"],
                       cwd=worktree_path, check=True)
        seen["status"] = _disk_status(env["st"], sid_)
        raise _Stop()

    monkeypatch.setattr(c, "_run_conformance_phase", _conformer_cut_off)
    with pytest.raises(_Stop):
        _settle(env)
    assert seen["status"] == "in_progress"
    assert _disk_status(env["st"], sid) == "in_progress"
    assert "in_progress" not in c._SETTLED_STATUSES


def test_the_settle_writes_complete_once_its_gates_pass(
        env, monkeypatch):  # noqa: F811
    """The verdict is written: a clean conformer phase settles `complete` on
    disk, and what only a completion settles is cleared with it."""
    c = env["leerie"]
    sid = env["sid"]
    st = env["st"]
    st.data["blocked"] = {sid: "an earlier attempt's blocker"}
    st.data["blocker_kinds"] = {sid: {"external_check": "an earlier one",
                                      "kept": 1}}
    st.save()
    _stub_complete_implementer(c, env["worktree"], monkeypatch, {"n": 0})

    async def _clean(sid_, *a, **k):
        return _clean_conf(sid_), [], None

    monkeypatch.setattr(c, "_run_conformance_phase", _clean)
    res = _settle(env)
    assert res["status"] == "complete"
    disk = json.loads(st.path.read_text())
    assert disk["subtask_status"][sid] == "complete"
    assert sid not in (disk.get("blocked") or {})
    assert disk["blocker_kinds"][sid] == {"kept": 1}


def test_a_strict_conformer_block_is_written_blocked(
        env, monkeypatch):  # noqa: F811
    """A `--strict-conformer` residual blocks the attempt; the disk says so.
    It used to keep the claim's `complete`, which a blocked re-drive's marker
    then copied as the status to restore."""
    c = env["leerie"]
    sid = env["sid"]
    _stub_complete_implementer(c, env["worktree"], monkeypatch, {"n": 0})

    async def _strict(sid_, *a, **k):
        return _clean_conf(sid_), [], "strict-conformer: lint residual"

    monkeypatch.setattr(c, "_run_conformance_phase", _strict)
    res = _settle(env)
    assert res["status"] == "blocked"
    assert _disk_status(env["st"], sid) == "blocked"


def test_a_stop_in_a_completeness_redrive_conformer_is_taken_back(
        env, monkeypatch):  # noqa: F811
    """The completeness re-drive's attempt is undecided while its subtask
    reads `in_progress`. A stop in the re-driven attempt's conformer phase
    used to find `complete`, read the marker as decided and keep the branch;
    now the wave's take-back resets it to the re-drive's start."""
    c = env["leerie"]
    sid = env["sid"]
    st = env["st"]
    _stub_complete_implementer(c, env["worktree"], monkeypatch, {"n": 0})
    calls = {"n": 0}
    heads: dict = {}

    async def _defect_then_stop(sid_, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            heads["redrive_start"] = _head(env["worktree"])
            return _clean_conf(sid_, [{
                "kind": "unhandled_case", "where": "src.py:f",
                "file": "src.py", "concrete_case": "f(None) raises",
            }]), [], None
        raise _Stop()

    monkeypatch.setattr(c, "_run_conformance_phase", _defect_then_stop)
    with pytest.raises(_Stop):
        _settle(env)
    assert calls["n"] == 2
    assert _disk_status(st, sid) == "in_progress"
    marker = st.data["redrive_in_flight"][sid]
    assert marker["kind"] == "completeness"
    assert marker["pre_sha"] == heads["redrive_start"]
    # The re-driven implementer committed past the re-drive's start.
    assert _head(env["worktree"]) != heads["redrive_start"]

    asyncio.run(c._undo_interrupted_redrives(st, env["run_dir"], [sid]))
    assert _head(env["worktree"]) == heads["redrive_start"]
    assert sid not in (st.data.get("redrive_in_flight") or {})
    assert _disk_status(st, sid) == "in_progress"
