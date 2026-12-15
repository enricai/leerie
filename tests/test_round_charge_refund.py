"""A round a crash interrupted hands its charge back, once (DESIGN §13 *A
round a crash interrupted hands its charge back, once*; issue #505).

Every round-charged repair loop draws its charge before its work. Each loop
is driven here for real — real git, the real loop and its real undo, the
real `State` written to and read back from disk — with only the workers
stubbed, and each interruption is a real SIGKILL: a forked child runs the
loop and kills itself mid-round after committing half-done work. Every
resume is a fresh `State` loaded from what the child left on disk.

For each loop:

- one kill: the counter reads its pre-round value after the resume's load,
  and the round runs again from the rolled-back tree;
- kills every time: the same round's second interruption counts it spent,
  so each count runs at most twice and the loop ends;
- a kill after the round's verdict keeps the charge.

The last part derives every round counter from the code's own cap checks
and fails on any draw of one that does not record its charge.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT
from tests.source_calls import callers

SRC = REPO_ROOT / "orchestrator" / "leerie.py"


# --- the process boundary -----------------------------------------------------

def _die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def _forked(fn) -> str | int:
    """Run `fn` in a forked child: "killed" when it died by SIGKILL, else
    its exit code (0: `fn` returned)."""
    pid = os.fork()
    if pid == 0:   # pragma: no cover - the child never returns to pytest
        code = 0
        try:
            fn()
        except BaseException:
            code = 4
        os._exit(code)
    _, status = os.waitpid(pid, 0)
    if os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL:
        return "killed"
    return os.WEXITSTATUS(status)


def _disk(st) -> dict:
    """The state as the killed process left it, before any load."""
    return json.loads(st.path.read_text())


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


# --- the mechanism ------------------------------------------------------------

def _state(leerie, tmp_path, data):
    st = leerie.State(tmp_path / "state", "run-charge")
    st.data = data
    st.save()
    return st


def _reload(leerie, st):
    # As the resumed process's `main()` makes it, with the run's repository:
    # without it no test template resolves and a held-out file is
    # unmeasurable.
    st.release_lock()
    st2 = leerie.State(st.state_root, st.run_id,
                       repo_root=st.repo_root)
    assert st2.load()
    return st2


def test_an_open_charge_is_handed_back_once_by_the_load(leerie, tmp_path):
    st = _state(leerie, tmp_path, {"acceptance": {"sets": [{"index": 3}]}})
    path = ["acceptance", "sets", {"index": 3}, "rewrite_rounds"]
    ident = leerie._charge_round(st, [path])
    assert _disk(st)["acceptance"]["sets"][0]["rewrite_rounds"] == 1
    assert ident in _disk(st)["round_charges"]
    st = _reload(leerie, st)
    assert st.data["acceptance"]["sets"][0]["rewrite_rounds"] == 0
    assert "round_charges" not in st.data
    # The redo draws the same count: the same round.
    assert leerie._charge_round(st, [path]) == ident
    assert leerie._round_draw_refunded(st, path, 1)
    st = _reload(leerie, st)
    assert st.data["acceptance"]["sets"][0]["rewrite_rounds"] == 1
    # The next count is a new round, handed back once in its turn.
    leerie._charge_round(st, [path])
    st = _reload(leerie, st)
    assert st.data["acceptance"]["sets"][0]["rewrite_rounds"] == 1
    st.release_lock()


def test_a_closed_charge_is_never_handed_back(leerie, tmp_path):
    st = _state(leerie, tmp_path, {})
    ident = leerie._charge_round(st, [["redrive_rounds", "a"]])
    leerie._close_round_charge(st, ident)
    st.save()
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 1}
    assert "round_refunds" not in st.data
    st.release_lock()


def test_two_groups_each_have_their_own_record_and_their_own_once(
        leerie, tmp_path):
    st = _state(leerie, tmp_path, {})
    g0 = leerie._charge_round(st, [["redrive_rounds", "a"],
                                   ["redrive_rounds", "b"]])
    g1 = leerie._charge_round(st, [["redrive_rounds", "c"]])
    assert g0 != g1 and set(st.data["round_charges"]) == {g0, g1}
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 0, "b": 0, "c": 0}
    # Group 1 is redone and cut off again; group 0 is redone and decided.
    g0b = leerie._charge_round(st, [["redrive_rounds", "a"],
                                    ["redrive_rounds", "b"]])
    g1b = leerie._charge_round(st, [["redrive_rounds", "c"]])
    assert (g0b, g1b) == (g0, g1)
    leerie._close_round_charge(st, g0b)
    st.save()
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 1, "b": 1, "c": 1}
    st.release_lock()


def test_a_counter_a_later_draw_moved_is_spent(leerie, tmp_path):
    st = _state(leerie, tmp_path, {})
    leerie._charge_round(st, [["redrive_rounds", "a"]])
    st.data["redrive_rounds"]["a"] = 2
    st.save()
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 2}
    st.release_lock()


def test_open_draws_on_one_counter_are_handed_back_newest_first(
        leerie, tmp_path):
    """Two draws on one counter both cut off: the nested one (above) goes
    back first, so the outer one finds the counter at its own count."""
    st = _state(leerie, tmp_path, {})
    outer = leerie._charge_round(st, [["redrive_rounds", "a"]])
    inner = leerie._charge_round(st, [["redrive_rounds", "a"]])
    assert _disk(st)["redrive_rounds"] == {"a": 2}
    assert list(_disk(st)["round_charges"]) == [outer, inner]
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 0}
    assert sorted(st.data["round_refunds"]) == sorted([outer, inner])
    # In-process, given in draw order, the same: newest first.
    o2 = leerie._charge_round(st, [["redrive_rounds", "b"]])
    i2 = leerie._charge_round(st, [["redrive_rounds", "b"]])
    assert leerie._refund_round_charges(st, [o2, i2]) == [i2, o2]
    assert st.data["redrive_rounds"]["b"] == 0
    st.release_lock()


def test_a_later_draw_that_reached_its_verdict_keeps_an_earlier_spent(
        leerie, tmp_path):
    st = _state(leerie, tmp_path, {})
    leerie._charge_round(st, [["redrive_rounds", "a"]])
    later = leerie._charge_round(st, [["redrive_rounds", "a"]])
    leerie._close_round_charge(st, later)
    st.save()
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 2}
    assert not st.data.get("round_refunds")
    st.release_lock()


def test_an_undecided_record_is_decided_by_its_state(leerie, tmp_path):
    st = _state(leerie, tmp_path, {"subtask_status": {"a": "in_progress"}})
    ident = leerie._charge_round(st, [["redrive_rounds", "a"]])
    st.data["round_charges"][ident]["undecided"] = {
        "path": ["subtask_status", "a"], "equals": "in_progress"}
    st.data["subtask_status"]["a"] = "complete"
    st.save()
    st = _reload(leerie, st)
    assert st.data["redrive_rounds"] == {"a": 1}
    assert "round_charges" not in st.data
    st.release_lock()


# --- the wave-end re-drives (blocked, coverage) -------------------------------

# The counter each wave-end round draws from: a blocked round the shared one,
# a coverage round its own (DESIGN §13 *One re-drive budget per subtask*).
_COUNTER = {"b": lambda sid: ["redrive_rounds", sid],
            "a": lambda sid: ["coverage_redrive", sid, "drawn"]}
_CAP = {"b": "subtask_redrive_rounds", "a": "coverage_redrive_rounds"}


def _drawn(leerie, data: dict, sid: str) -> int:
    got = leerie._round_counter_box(data, _COUNTER[sid](sid))
    return 0 if got is None else int(got[0].get(got[1]) or 0)


def _wave(leerie, tmp_path, monkeypatch, kill_sid):
    from tests import test_resume_interrupted_redrive as W
    repo, root, st = W._setup(leerie, tmp_path, monkeypatch)
    W._patch(leerie, monkeypatch, repo, st.run_dir)
    scripted = leerie._settle_subtask
    ctl = {"kill": True, "after": False}
    log = tmp_path / "sessions.log"

    async def settle(sid, leerie_dir, caps, st_, models, efforts,
                     redrive_note=None):
        if sid == kill_sid and redrive_note is not None:
            with log.open("a") as f:   # the count this session drew
                f.write(f"{_drawn(leerie, st_.data, sid)}\n")
            if ctl["kill"]:
                W._commit(repo, sid, f"{sid}-redrive.txt", W.HALF)
                st_.save()
                _die()
        return await scripted(sid, leerie_dir, caps, st_, models, efforts,
                              redrive_note)
    monkeypatch.setattr(leerie, "_settle_subtask", settle)
    return W, repo, root, st, ctl, log


@pytest.mark.parametrize("sid,kind", [("b", "blocked"), ("a", "coverage")])
def test_a_wave_end_round_killed_once_is_handed_back_and_rerun(
        leerie, tmp_path, monkeypatch, sid, kind):
    W, repo, root, st, ctl, log = _wave(leerie, tmp_path, monkeypatch, sid)
    assert _forked(lambda: W._run(leerie, st, None, [])) == "killed"
    st.release_lock()
    left = _disk(st)
    assert _drawn(leerie, left, sid) == 1
    mark = left["redrive_in_flight"][sid]
    assert mark["kind"] == kind
    assert mark["charges"] == [leerie._round_draw_id(_COUNTER[sid](sid), 1)]
    st2 = W._resume(leerie, root, repo)
    assert _drawn(leerie, st2.data, sid) == 0
    ctl["kill"] = False
    W._run(leerie, st2, None, [])
    # The redo is the same round, run from the rolled-back tree: one
    # half-done line, not the killed round's on top of it.
    assert _lines(log) == ["1", "1"]
    assert W._run_branch_file(repo, f"{sid}-redrive.txt") == W.HALF + W.DONE
    (row,) = [r for r in st2.data["round_rollbacks"]
              if r["worker"] == f"{kind} re-drive"]
    assert row["pre_sha"] == mark["pre_sha"] and row["rolled_back"] is True
    assert _drawn(leerie, st2.data, sid) == 1
    if kind == "coverage":
        # The kill, the refund and the redo left the gating counter alone.
        assert (st2.data.get("redrive_rounds") or {}).get(sid, 0) == 0
    assert st2.data["subtask_status"][sid] == "complete"
    assert not st2.data.get("round_charges")
    st2.release_lock()


@pytest.mark.parametrize("sid", ["b", "a"])
def test_a_wave_end_round_killed_every_time_ends(leerie, tmp_path,
                                                 monkeypatch, sid):
    W, repo, root, st, ctl, log = _wave(leerie, tmp_path, monkeypatch, sid)
    cap = int(leerie.DEFAULT_CAPS[_CAP[sid]])
    outcomes = []
    for _ in range(4 * cap):
        outcomes.append(_forked(lambda: W._run(leerie, st, None, [])))
        st.release_lock()
        st = W._resume(leerie, root, repo)
        if outcomes[-1] != "killed":
            break
    # Each count runs twice — the kill, then its one handed-back redo —
    # then the cap ends the loop.
    assert outcomes == ["killed"] * (2 * cap) + [0]
    assert _lines(log) == [str(n) for n in range(1, cap + 1)
                           for _twice in (1, 2)]
    assert _drawn(leerie, st.data, sid) == cap
    assert sorted(st.data["round_refunds"]) == [
        leerie._round_draw_id(_COUNTER[sid](sid), n)
        for n in range(1, cap + 1)]
    st.release_lock()


def test_a_kill_after_a_wave_end_round_is_decided_keeps_its_charge(
        leerie, tmp_path, monkeypatch):
    W, repo, root, st, ctl, log = _wave(leerie, tmp_path, monkeypatch, "b")
    ctl["kill"] = False
    real_save = type(st).save

    def save(self):
        real_save(self)
        if (self.data.get("redrive_rounds") or {}).get("b") == 1 and \
                "b" not in (self.data.get("redrive_in_flight") or {}) \
                and not self.data.get("round_charges"):
            _die()   # the save that recorded the round's outcome
    monkeypatch.setattr(type(st), "save", save)
    assert _forked(lambda: W._run(leerie, st, None, [])) == "killed"
    monkeypatch.setattr(type(st), "save", real_save)
    st.release_lock()
    st2 = W._resume(leerie, root, repo)
    assert st2.data["redrive_rounds"]["b"] == 1
    assert not st2.data.get("round_refunds")
    st2.release_lock()


# --- the completeness re-drive ------------------------------------------------

_DEFECT = {"kind": "unhandled_input", "concrete_case": "an empty list",
           "where": "src.py:1", "why_ships_a_defect": "it crashes"}


def _completeness(leerie, env, monkeypatch, tmp_path):
    """The real `_settle_subtask` with the implementer and the conformance
    phase stubbed: the conformer's first review in each process finds a
    defect, the next is clean. A re-drive (a continuation) commits half its
    work and, while `ctl["kill"]`, dies."""
    wt = env["worktree"]
    ctl = {"kill": True}
    log = tmp_path / "sessions.log"

    def commit(name: str) -> None:
        (wt / name).write_text(f"{uuid.uuid4()}\n")
        subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
        subprocess.run(["git", "commit", "-q", "-m", name], cwd=wt,
                       check=True)

    async def implementer(sid_, leerie_dir, caps, st, models, efforts,
                          continuation=False, note=""):
        if note and "an empty list" in note:
            with log.open("a") as f:
                f.write(f"{st.data['redrive_rounds'][sid_]}\n")
            commit("half.txt")
            if ctl["kill"]:
                _die()
        else:
            commit("work.txt")
        return {"subtask_id": sid_, "status": "complete", "summary": "ok",
                "criteria_results": [],
                "production_evidence": {"exercised": False,
                                        "unexercisable_reason": "stub"}}
    reviews = {"n": 0}

    async def conformance(sid_, leerie_dir, worktree, subtask, caps, st,
                          models, efforts, impl_res=None):
        reviews["n"] += 1
        return ({"subtask_id": sid_,
                 "solution_defects": [_DEFECT] if reviews["n"] == 1 else [],
                 "confidence": {"conformance": 9.0},
                 "production_evidence": {"exercised": False,
                                         "unexercisable_reason": "stub"}},
                [], None)
    monkeypatch.setattr(leerie, "_run_implementer", implementer)
    monkeypatch.setattr(leerie, "_run_conformance_phase", conformance)
    return ctl, log, reviews


def _settle(leerie, env, st, *, resume: bool, clear: bool = True):
    async def go():
        if resume:
            # What `phase_execute` does at the top of the wave.
            await leerie._undo_interrupted_redrives(st, env["run_dir"],
                                                    [env["sid"]])
        res = await leerie._settle_subtask(
            env["sid"], env["run_dir"], env["caps"], st, env["models"],
            env["efforts"])
        if clear:
            # What `phase_execute`'s `settle_one` does once the attempt
            # returns: its completeness re-drive is decided.
            await leerie._end_redrive_in_flight(st, env["sid"])
        return res
    return asyncio.run(go())


def _head(wt: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=wt,
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _has(wt: Path, sha: str, name: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{sha}:{name}"],
                          cwd=wt, capture_output=True).returncode == 0


from tests.test_oom_naming import env  # noqa: E402,F401  (pytest fixture)


def test_a_completeness_round_killed_once_is_handed_back_and_rerun(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    ctl, log, reviews = _completeness(leerie, env, monkeypatch, tmp_path)
    st, sid, wt = env["st"], env["sid"], env["worktree"]
    assert _forked(lambda: _settle(leerie, env, st, resume=False)) \
        == "killed"
    st.release_lock()
    left = _disk(st)
    assert left["redrive_rounds"][sid] == 1
    mark = left["redrive_in_flight"][sid]
    assert mark["kind"] == "completeness" and _has(wt, mark["pre_sha"],
                                                   "work.txt")
    assert _has(wt, _head(wt), "half.txt")
    st2 = leerie.State(st.state_root, st.run_id,
                       repo_root=st.repo_root)
    assert st2.load()
    assert st2.data["redrive_rounds"][sid] == 0
    ctl["kill"] = False
    res = _settle(leerie, env, st2, resume=True)
    assert res["status"] == "complete"
    # Rolled back to the commit the re-drive started from; the redo, the
    # same round, then committed its own half on it.
    assert _lines(log) == ["1", "1"]
    log_ = subprocess.run(["git", "log", "--format=%s", "-n", "4"], cwd=wt,
                          capture_output=True, text=True).stdout.split()
    assert log_.count("half.txt") == 1
    assert st2.data["redrive_rounds"][sid] == 1
    assert not st2.data.get("round_charges")
    st2.release_lock()


def test_what_a_completeness_redrive_runs_is_its_rounds(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    """The round opens in the coroutine whose work it is (`_ROUND`): opened
    off the loop, its scope stayed in the thread's context and its ledger
    `end` listed no command (DESIGN §14 *Nothing waits on the event loop's
    thread*, *The round ledger*)."""
    ctl, _log, _reviews = _completeness(leerie, env, monkeypatch, tmp_path)
    ctl["kill"] = False
    run = leerie._run_implementer

    async def implementer(*a, **k):
        leerie._round_note({"what": "ran", "label": "pytest -q", "rc": 0})
        return await run(*a, **k)
    monkeypatch.setattr(leerie, "_run_implementer", implementer)
    st, sid = env["st"], env["sid"]
    assert _settle(leerie, env, st, resume=False)["status"] == "complete"
    evs = [json.loads(ln) for ln in
           (st.run_dir / "rounds.ndjson").read_text().splitlines()]
    ends = [e for e in evs if e["event"] == "end"]
    assert [(e["round"], e["outcome"]) for e in ends] == [
        (f"completeness re-drive {sid} round 1", "kept")]
    # The first attempt's command is no round's; the re-drive's is this one's.
    assert [c["label"] for c in ends[0]["commands"]] == ["pytest -q"]
    st.release_lock()


def test_a_completeness_round_killed_every_time_ends(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    ctl, log, reviews = _completeness(leerie, env, monkeypatch, tmp_path)
    st, sid = env["st"], env["sid"]
    cap = int(leerie.DEFAULT_CAPS["subtask_redrive_rounds"])
    outcomes, resume = [], False
    for _ in range(4 * cap):
        outcomes.append(_forked(
            lambda: _settle(leerie, env, st, resume=resume)))
        resume = True
        st.release_lock()
        st = leerie.State(st.state_root, st.run_id,
                          repo_root=st.repo_root)
        assert st.load()
        if outcomes[-1] != "killed":
            break
    assert outcomes == ["killed"] * (2 * cap) + [0]
    # The draw each session made: every count twice, then the cap.
    assert _lines(log) == [str(n) for n in range(1, cap + 1)
                           for _twice in (1, 2)]
    assert st.data["redrive_rounds"][sid] == cap
    assert st.data["subtask_status"][sid] == "blocked"
    st.release_lock()


def test_a_completeness_round_whose_attempt_was_decided_keeps_its_charge(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    """The state a kill leaves between the attempt's terminal status and
    the marker's clear: nothing is handed back, nothing rolled back."""
    ctl, log, reviews = _completeness(leerie, env, monkeypatch, tmp_path)
    ctl["kill"] = False
    st, sid, wt = env["st"], env["sid"], env["worktree"]
    assert _settle(leerie, env, st, resume=False,
                   clear=False)["status"] == "complete"
    head = _head(wt)
    assert _disk(st)["redrive_in_flight"][sid]["kind"] == "completeness"
    st.release_lock()
    st2 = leerie.State(st.state_root, st.run_id,
                       repo_root=st.repo_root)
    assert st2.load()
    assert st2.data["redrive_rounds"][sid] == 1
    asyncio.run(leerie._undo_interrupted_redrives(st2, env["run_dir"], [sid]))
    assert _head(wt) == head
    assert st2.data["subtask_status"][sid] == "complete"
    assert not st2.data.get("redrive_in_flight")
    assert not st2.data.get("round_refunds")
    st2.release_lock()


# --- a completeness re-drive nested inside a wave-end round ------------------
#
# The real wave-end loop (`_redrive_blocked_subtasks`) drives the real
# `_settle_subtask`, whose completeness gate fires inside the round and
# draws again from the same counter. The process dies in that nested draw's
# session: two open draws on one counter.

def _blocked_wave_end(leerie, env, st):
    """What `phase_execute` does for a wave with `sid` blocked: undo a round
    a crash interrupted, then the wave-end blocked re-drive."""
    sid = env["sid"]

    async def go():
        await leerie._undo_interrupted_redrives(st, env["run_dir"], [sid])
        results = {sid: {"subtask_id": sid, "status": "blocked",
                         "blocker": "x", "blocker_kind": "other"}}

        async def settle(s, note):
            return await leerie._settle_subtask(
                s, env["run_dir"], env["caps"], st, env["models"],
                env["efforts"], redrive_note=note)
        await leerie._redrive_blocked_subtasks(results, settle, st,
                                               env["caps"], env["run_dir"])
        return results
    return asyncio.run(go())


def _blocked_env(leerie, env, monkeypatch, tmp_path):
    ctl, log, reviews = _completeness(leerie, env, monkeypatch, tmp_path)
    st, wt = env["st"], env["worktree"]
    st.data["subtask_status"] = {env["sid"]: "blocked"}
    st.save()
    return ctl, log, st, wt, _head(wt)


def _resumed(leerie, st):
    st.release_lock()
    st2 = leerie.State(st.state_root, st.run_id,
                       repo_root=st.repo_root)
    assert st2.load()
    return st2


class _CutOff(Exception):
    pass


def _raise_cut_off() -> None:
    raise _CutOff("cut off in-process")


def test_a_blocked_round_killed_in_its_nested_completeness_redrive(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    ctl, log, st, wt, pre = _blocked_env(leerie, env, monkeypatch, tmp_path)
    sid = env["sid"]
    assert _forked(lambda: _blocked_wave_end(leerie, env, st)) == "killed"
    left = _disk(st)
    assert left["redrive_rounds"][sid] == 2      # the round's and the nested
    assert left["redrive_in_flight"][sid]["charges"] == [
        leerie._redrive_draw_id(sid, 1), leerie._redrive_draw_id(sid, 2)]
    assert left["redrive_in_flight"][sid]["pre_sha"] == pre
    assert _lines(log) == ["2"]
    st2 = _resumed(leerie, st)
    # Every draw of the interrupted round is handed back: the counter reads
    # its pre-round value.
    assert st2.data["redrive_rounds"][sid] == 0
    assert sorted(st2.data["round_refunds"]) == [
        leerie._redrive_draw_id(sid, n) for n in (1, 2)]
    # The round is undone and re-runs from the rolled-back tree.
    asyncio.run(leerie._undo_interrupted_redrives(st2, env["run_dir"], [sid]))
    assert _head(wt) == pre
    assert st2.data["subtask_status"][sid] == "blocked"
    assert st2.data["redrive_rounds"][sid] == 0
    ctl["kill"] = False
    res = _blocked_wave_end(leerie, env, st2)
    assert res[sid]["status"] == "complete"
    # The redo is the same round: it drew the same counts again.
    assert _lines(log) == ["2", "2"]
    halves = subprocess.run(
        ["git", "log", "--format=%s", f"{pre}..HEAD"], cwd=wt,
        capture_output=True, text=True, check=True).stdout.split()
    assert halves.count("half.txt") == 1
    assert st2.data["redrive_rounds"][sid] == 2
    assert not st2.data.get("round_charges")
    assert not st2.data.get("redrive_in_flight")
    st2.release_lock()


def test_a_blocked_round_with_a_nested_redrive_killed_every_time_ends(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    ctl, log, st, wt, pre = _blocked_env(leerie, env, monkeypatch, tmp_path)
    sid = env["sid"]
    cap = int(env["caps"]["subtask_redrive_rounds"])
    outcomes = []
    for _ in range(4 * cap):
        outcomes.append(_forked(lambda: _blocked_wave_end(leerie, env, st)))
        st = _resumed(leerie, st)
        if outcomes[-1] != "killed":
            break
    # The round (two counts: its own and the nested one) runs twice — the
    # kill, then its one handed-back redo — then the cap ends the loop.
    assert outcomes == ["killed", "killed", 0]
    assert outcomes.count("killed") <= 2 * cap
    assert _lines(log) == ["2", "2"]
    assert st.data["redrive_rounds"][sid] == cap
    assert sorted(st.data["round_refunds"]) == [
        leerie._redrive_draw_id(sid, n) for n in (1, 2)]
    assert st.data["subtask_status"][sid] == "blocked"
    assert _head(wt) == pre
    st.release_lock()


def test_a_blocked_round_cut_off_in_process_is_handed_back_by_its_undo(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    """No reload: the round's own undo finds both draws still open and hands
    them back newest first."""
    ctl, log, st, wt, pre = _blocked_env(leerie, env, monkeypatch, tmp_path)
    sid = env["sid"]
    monkeypatch.setattr(sys.modules[__name__], "_die", _raise_cut_off)
    with pytest.raises(_CutOff):
        _blocked_wave_end(leerie, env, st)
    assert set(st.data["round_charges"]) == {
        leerie._redrive_draw_id(sid, n) for n in (1, 2)}
    assert st.data["redrive_rounds"][sid] == 2
    asyncio.run(leerie._undo_interrupted_redrives(st, env["run_dir"], [sid]))
    assert st.data["redrive_rounds"][sid] == 0
    assert _head(wt) == pre
    assert st.data["subtask_status"][sid] == "blocked"
    assert not st.data.get("round_charges")
    assert _disk(st)["redrive_rounds"][sid] == 0
    st.release_lock()


# --- the delivery re-drive ----------------------------------------------------

def _delivery(leerie, tmp_path, monkeypatch):
    from tests.test_delivery_redrive import World
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    log = tmp_path / "sessions.log"

    def killed(w_):
        with log.open("a") as f:
            f.write(f"{w_.st.data['redrive_rounds']['s1']}\n")
        # Each session's own text: a continuation commits on the last one's.
        w_.write(f"export const a = 1; // half done {len(_lines(log))}\n",
                 "half")
        _die()
    return w, log, killed


def _reload_world(leerie, w, tmp_path):
    w.st.release_lock()
    w.st = leerie.State(tmp_path / "state", "run-r", repo_root=w.repo)
    assert w.st.load()


def test_a_delivery_group_killed_once_is_continued_and_its_count_drawn_again(
        leerie, tmp_path, monkeypatch):
    """Its drive is on record and staging descends from its start, so the
    resume continues it on its commit (DESIGN §6 *A delivery re-drive group
    whose drive is on record is continued*; #1174): the load hands its
    count back, and the continuation draws the same count again."""
    w, log, killed = _delivery(leerie, tmp_path, monkeypatch)
    pre = subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                         capture_output=True, text=True).stdout.strip()
    w.edits = [killed]
    assert _forked(w.run) == "killed"
    left = _disk(w.st)
    assert left["redrive_rounds"] == {"s1": 1}
    assert left["delivery_redrive"]["in_flight"]["pre_sha"] == pre
    half = subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                          capture_output=True, text=True).stdout.strip()
    _reload_world(leerie, w, tmp_path)
    assert w.st.data["redrive_rounds"] == {"s1": 0}
    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert "in_flight" not in rec and rec["done"]
    assert [subprocess.run(["git", "rev-parse", f"HEAD~{k}"], cwd=w.staging,
                           capture_output=True, text=True).stdout.strip()
            for k in (1, 2)] == [half, pre]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0-cont1"]
    assert "FIXED" in w.a_text("HEAD")
    w.st.release_lock()


def test_two_interruptions_of_one_delivery_round_leave_one_round(
        leerie, tmp_path, monkeypatch):
    """The measured run's shape (issue #505): one group, the same member
    and starting commit, cut off twice with no verdict between — the same
    round. Its second interruption counts it spent: 1 round of 2 left,
    where keeping both charges left 0. The second session is the group's
    continuation on its own commit (#1174), so it is one group."""
    w, log, killed = _delivery(leerie, tmp_path, monkeypatch)
    cap = int(w.caps["subtask_redrive_rounds"])
    for _ in range(2):
        w.edits = [killed]
        assert _forked(w.run) == "killed"
        _reload_world(leerie, w, tmp_path)
    assert _lines(log) == ["1", "1"]   # both drew the same count
    rounds = w.st.data["delivery_redrive"]["rounds"]
    (g,) = [g for r in rounds for g in r["groups"]]
    assert g["members"] == ["s1"] and g["continued"] == ["process_ended"]
    assert cap - w.st.data["redrive_rounds"]["s1"] == 1
    w.st.release_lock()


def test_a_delivery_group_killed_every_time_ends(leerie, tmp_path,
                                                 monkeypatch):
    w, log, killed = _delivery(leerie, tmp_path, monkeypatch)
    cap = int(w.caps["subtask_redrive_rounds"])
    outcomes = []
    for _ in range(4 * cap):
        w.edits = [killed] * 8
        outcomes.append(_forked(w.run))
        _reload_world(leerie, w, tmp_path)
        if outcomes[-1] != "killed":
            break
    assert outcomes == ["killed"] * (2 * cap) + [0]
    assert _lines(log) == [str(n) for n in range(1, cap + 1)
                           for _twice in (1, 2)]
    assert w.st.data["redrive_rounds"] == {"s1": cap}
    assert w.st.data["delivery_redrive"]["done"]
    w.st.release_lock()


def test_a_kill_after_a_delivery_group_is_decided_keeps_its_charge(
        leerie, tmp_path, monkeypatch):
    w, log, killed = _delivery(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    real_save = type(w.st).save

    def save(self):
        real_save(self)
        rec = self.data.get("delivery_redrive") or {}
        if (self.data.get("redrive_rounds") or {}).get("s1") == 1 \
                and rec.get("rounds") and "in_flight" not in rec:
            _die()   # the save that recorded the group's verdict
    monkeypatch.setattr(type(w.st), "save", save)
    assert _forked(w.run) == "killed"
    monkeypatch.setattr(type(w.st), "save", real_save)
    _reload_world(leerie, w, tmp_path)
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert not w.st.data.get("round_refunds")
    w.st.release_lock()


def test_a_delivery_group_undone_in_process_hands_back_its_round_and_keys(
        leerie, tmp_path, monkeypatch):
    """A delivery group carries two charges in `in_flight`: its owners'
    round (`charge`, this issue) and its evidence keys (`handed`, #544).
    The real undo, `_resolve_in_flight_redrive`, hands back both, each once.
    No load runs between the draw and the undo — the in-process cut-off —
    so only the undo's own calls can hand them back: dropping either one
    from it turns this red."""
    w, _log, _killed = _delivery(leerie, tmp_path, monkeypatch)
    pre = subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                         capture_output=True, text=True).stdout.strip()
    rec = {"evidence_handed": ["1:other"]}
    handed = leerie._redrive_charge_handed(rec, [
        {"kind": "unmet_item", "item_index": 0, "evidence_keys": ["judge"]}])
    assert handed == [{"key": "0:judge", "n": 1}]
    rec["in_flight"] = {"pre_sha": pre, "round": 2, "group": 0,
                        "handed": handed}
    w.st.data["delivery_redrive"] = rec
    w.st.data["redrive_rounds"] = {"s1": 1}   # an earlier round, decided
    rec["in_flight"]["charge"] = leerie._charge_round(
        w.st, [["redrive_rounds", "s1"]])
    w.write("export const a = 1; // half done\n", "half")
    assert w.st.data["redrive_rounds"] == {"s1": 2}

    assert asyncio.run(leerie._resolve_in_flight_redrive(
        w.dir, w.st, w.caps, {}, {}, w.staging))

    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                          capture_output=True, text=True
                          ).stdout.strip() == pre
    for got in (w.st.data, _disk(w.st)):
        assert got["redrive_rounds"] == {"s1": 1}
        assert "round_charges" not in got
        assert list(got["round_refunds"]) == [
            leerie._round_draw_id(["redrive_rounds", "s1"], 2)]
        dr = got["delivery_redrive"]
        assert "in_flight" not in dr
        assert dr["evidence_handed"] == ["1:other"]
        assert dr["handed_draws"] == {"0:judge": 0}
        assert dr["handed_refunds"] == ["0:judge@1"]
    w.st.release_lock()


# --- the integration repair round ---------------------------------------------

def _integration(leerie, tmp_path):
    from tests import test_integration_repair_loop as I
    st, staging, p1, merge = I._setup(leerie, tmp_path)
    log = tmp_path / "sessions.log"

    class Killing(I._Workers):
        async def __call__(self, **kw):
            if kw["schema_key"] == "integration_judge":
                self.calls.append(kw)
                return {"merge_reviewed": True, "defects": [I.DEFECT],
                        "rationale": "r"}
            with log.open("a") as f:
                f.write(f"{kw['sid']}\n")
            (self.staging / "app.py").write_text("half-written\n")
            subprocess.run(["git", "commit", "-q", "-am", "half"],
                           cwd=self.staging, check=True)
            _die()
    return I, st, staging, p1, merge, log, Killing


def _gate(I, leerie, st, staging, monkeypatch, workers):
    with monkeypatch.context() as m:
        return I._run(leerie, st, staging, m, workers)


def test_an_integration_round_killed_once_is_handed_back_and_rerun(
        leerie, tmp_path, monkeypatch):
    I, st, staging, p1, merge, log, Killing = _integration(leerie, tmp_path)
    assert _forked(lambda: _gate(I, leerie, st, staging, monkeypatch,
                                 Killing(staging, []))) == "killed"
    left = _disk(st)["integration_gate"][I.SID]
    assert left["repair_rounds"] == 1 and left["in_round"]["pre"] == merge
    st = _reload(leerie, st)
    assert st.data["integration_gate"][I.SID]["repair_rounds"] == 0
    w = I._Workers(staging, [[I.DEFECT], []])
    assert _gate(I, leerie, st, staging, monkeypatch, w) is True
    rec = st.data["integration_gate"][I.SID]
    assert rec["outcome"] == "repaired" and rec["repair_rounds"] == 1
    assert rec["refunded_round"] == 1
    # The redo ran from the merge, not the killed round's half commit.
    assert subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=staging,
                          capture_output=True, text=True
                          ).stdout.strip() == merge
    st.release_lock()


def test_an_integration_round_killed_every_time_ends(leerie, tmp_path,
                                                     monkeypatch):
    I, st, staging, p1, merge, log, Killing = _integration(leerie, tmp_path)
    cap = int(leerie.DEFAULT_CAPS["integration_repair_rounds"])
    outcomes = []
    for _ in range(4 * cap):
        outcomes.append(_forked(lambda: _gate(
            I, leerie, st, staging, monkeypatch, Killing(staging, []))))
        st = _reload(leerie, st)
        if outcomes[-1] != "killed":
            break
    assert outcomes == ["killed"] * (2 * cap) + [0]
    assert len(_lines(log)) == 2 * cap
    rec = st.data["integration_gate"][I.SID]
    assert rec["outcome"] == "backed_out" and rec["repair_rounds"] == cap
    st.release_lock()


# --- the held-out set's rewrite -----------------------------------------------

def _rewrite(leerie, tmp_path, monkeypatch):
    from tests import test_acceptance_set_audit as A
    repo, head, st, staging, sha = A._setup(leerie, tmp_path, A.OVERSPECIFIED)
    log = tmp_path / "sessions.log"

    def killed(kw):
        with log.open("a") as f:
            f.write("rewrite\n")
        _die()
    return A, st, staging, sha, log, killed


def _rewrite_run(A, leerie, st, staging, sha, monkeypatch, rewrite):
    with monkeypatch.context() as m:
        return A._run(leerie, st, staging, sha,
                      A.Workers(audit=lambda kw, n: A._typed(kw),
                                rewrite=rewrite), m)


def test_a_rewrite_killed_once_is_handed_back_and_rerun(leerie, tmp_path,
                                                        monkeypatch):
    A, st, staging, sha, log, killed = _rewrite(leerie, tmp_path,
                                                monkeypatch)
    assert _forked(lambda: _rewrite_run(A, leerie, st, staging, sha,
                                        monkeypatch, killed)) == "killed"
    left = _disk(st)["acceptance"]["sets"][0]
    assert left["rewrite_rounds"] == 1 and "outcome" not in left["rewrite"]
    st = _reload(leerie, st)
    assert st.data["acceptance"]["sets"][0]["rewrite_rounds"] == 0
    _rewrite_run(A, leerie, st, staging, sha, monkeypatch, A._good_rewrite)
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["rewrite_rounds"] == 1
    assert not st.data.get("round_charges")
    st.release_lock()


def test_a_rewrite_killed_every_time_ends(leerie, tmp_path, monkeypatch):
    A, st, staging, sha, log, killed = _rewrite(leerie, tmp_path,
                                                monkeypatch)
    cap = int(leerie.DEFAULT_CAPS["acceptance_rewrite_rounds"])
    outcomes = []
    for _ in range(4 * cap):
        outcomes.append(_forked(lambda: _rewrite_run(
            A, leerie, st, staging, sha, monkeypatch, killed)))
        st = _reload(leerie, st)
        if outcomes[-1] != "killed":
            break
    assert outcomes == ["killed"] * (2 * cap) + [0]
    assert len(_lines(log)) == 2 * cap
    assert st.data["acceptance"]["sets"][0]["rewrite_rounds"] == cap
    st.release_lock()


# --- the guard: every round counter's draw records its charge -----------------
#
# A round counter is derived, never named: a count kept in the state and
# compared against a value read from `caps`, per owner (a subtask, a merge,
# a set — its path in the state goes through a key that is not a constant).
# A draw of one is a `+ 1` written to it — under its own key, in the run's
# state: a tally in a dict the call itself made, stored nowhere the state
# reaches, dies with its process, so no crash can spend it and it is no
# round (DESIGN §13: no state on disk has the counter raised without the
# record; #1238), and a sibling key of the dict a tally lives in names no
# counter. Each draw must sit in a function
# that records the draw in `round_charges`, the record the load and every
# loop's undo hand back; a loop that keeps a counter of its own and raises
# it any other way is a write-ahead charge no crash hands back.

def _funcs(tree):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield n


def _assigns(fn) -> dict[str, list[ast.expr]]:
    env: dict[str, list[ast.expr]] = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    env.setdefault(t.id, []).append(n.value)
        elif (isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
              and n.value is not None):
            env.setdefault(n.target.id, []).append(n.value)
    return env


def _consts(e, env, depth=2) -> set[str]:
    out: set[str] = set()
    for n in ast.walk(e):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                and n.value:
            out.add(n.value)
        elif isinstance(n, ast.Name) and depth and n.id in env:
            for v in env[n.id]:
                out |= _consts(v, env, depth - 1)
    return out


def _reads_caps(e, env, depth=2) -> bool:
    for n in ast.walk(e):
        if isinstance(n, ast.Name):
            if n.id in ("caps", "DEFAULT_CAPS"):
                return True
            if depth and any(_reads_caps(v, env, depth - 1)
                             for v in env.get(n.id, [])):
                return True
        if isinstance(n, ast.Attribute) and n.attr == "caps":
            return True
    return False


def _capped_keys(tree) -> set[str]:
    """Every state key a cap check compares."""
    keys: set[str] = set()
    for fn in _funcs(tree):
        env = _assigns(fn)
        for n in ast.walk(fn):
            if not (isinstance(n, ast.Compare) and len(n.ops) == 1
                    and isinstance(n.ops[0], (ast.Lt, ast.LtE, ast.Gt,
                                              ast.GtE))):
                continue
            for a, b in ((n.left, n.comparators[0]),
                         (n.comparators[0], n.left)):
                if _reads_caps(b, env) and not _reads_caps(a, env):
                    keys |= _consts(a, env)
    return keys


def _is_plus_one(v) -> bool:
    return any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add)
               and isinstance(n.right, ast.Constant) and n.right.value == 1
               for n in ast.walk(v))


def _stored(fn: ast.FunctionDef | ast.AsyncFunctionDef
            ) -> dict[str, list[ast.expr]]:
    """Each name the function stores whole into a subscript, with the
    targets it is stored at: where a value goes is on its path too."""
    out: dict[str, list[ast.expr]] = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name):
            for t in n.targets:
                if isinstance(t, ast.Subscript):
                    out.setdefault(n.value.id, []).append(t)
    return out


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    a = fn.args
    return {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs,
                            *(v for v in (a.vararg, a.kwarg) if v))}


def _access_path(e: ast.expr, scope: tuple[dict, dict, set],
                 seen: frozenset = frozenset()) -> tuple[set[str], bool,
                                                         bool]:
    """Walk the path `e` is reached by — subscripts, `.get`/`.setdefault`,
    and a name's assignments and the targets it is stored at — and return
    the constant keys on it, whether a key on it is not a constant (a
    per-owner count), and whether it reaches the run's state
    (`<state>.data`). The keys are the path's own, never a word elsewhere
    in the expression it came from (a sibling key of a dict literal, a
    string a test compares). A parameter not reassigned reaches the state:
    where it came from is the caller's, so the guard reads it as persisted
    rather than miss a draw. A name bound only to what the function built,
    and stored nowhere that reaches the state, does not."""
    env, stored, params = scope
    if isinstance(e, ast.Attribute):
        return set(), False, e.attr == "data"
    if isinstance(e, ast.Subscript):
        keys, owner, state = _access_path(e.value, scope, seen)
        if isinstance(e.slice, ast.Constant) and isinstance(e.slice.value,
                                                            str):
            return keys | {e.slice.value}, owner, state
        return keys, True, state
    if (isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute)
            and e.func.attr in ("get", "setdefault") and e.args):
        keys, owner, state = _access_path(e.func.value, scope, seen)
        k = e.args[0]
        if isinstance(k, ast.Constant) and isinstance(k.value, str):
            return keys | {k.value}, owner, state
        return keys, True, state
    if isinstance(e, ast.Name):
        if e.id in seen:
            return set(), False, False
        seen = seen | {e.id}
        sources = [*env.get(e.id, []), *stored.get(e.id, [])]
        keys, owner, state = set(), False, (e.id in params
                                            and e.id not in env)
    elif isinstance(e, ast.IfExp):
        sources, keys, owner, state = [e.body, e.orelse], set(), False, False
    elif isinstance(e, ast.BoolOp):
        sources, keys, owner, state = list(e.values), set(), False, False
    elif isinstance(e, (ast.Tuple, ast.List)):
        sources, keys, owner, state = list(e.elts), set(), False, False
    else:
        return set(), False, False
    for v in sources:
        k, o, p = _access_path(v, scope, seen)
        keys, owner, state = keys | k, owner or o, state or p
    return keys, owner, state


def _records_charge(fn) -> bool:
    return any(isinstance(n, ast.Constant) and n.value == "round_charges"
               for n in ast.walk(fn))


def _draws(tree) -> list[tuple[str, int, str, bool]]:
    """Every `+ 1` written to a round counter: (function, line, key,
    whether that function records the draw)."""
    counters = _capped_keys(tree)
    out = []
    for fn in _funcs(tree):
        scope = (_assigns(fn), _stored(fn), _params(fn))
        for n in ast.walk(fn):
            if (isinstance(n, ast.Assign) and len(n.targets) == 1
                    and isinstance(n.targets[0], ast.Subscript)
                    and _is_plus_one(n.value)):
                t = n.targets[0]
            elif (isinstance(n, ast.AugAssign) and isinstance(n.op, ast.Add)
                  and isinstance(n.target, ast.Subscript)
                  and isinstance(n.value, ast.Constant)
                  and n.value.value == 1):
                t = n.target
            else:
                continue
            keys, owner, state = _access_path(t, scope)
            if not (owner and state):
                continue
            for k in sorted(keys & counters):
                out.append((fn.name, n.lineno, k, _records_charge(fn)))
    return out


def _charged_counters(tree) -> set[str]:
    """The round counters drawn through a function that records the draw:
    a call of one whose arguments name the counter's key."""
    counters = _capped_keys(tree)
    recorders = {fn.name for fn in _funcs(tree) if _records_charge(fn)}
    out: set[str] = set()
    for fn in _funcs(tree):
        env = _assigns(fn)
        for n in ast.walk(fn):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id in recorders):
                for a in n.args:
                    out |= _consts(a, env) & counters
    return out


_TREE = ast.parse(SRC.read_text())


def test_every_round_counter_draw_records_its_charge():
    bad = [f"{fn}:{line} raises `{key}` (reached from "
           f"{', '.join(sorted(callers(_TREE, fn))) or 'nowhere'})"
           for fn, line, key, recorded in _draws(_TREE) if not recorded]
    assert not bad, (
        "a round counter drawn ahead of its round without a charge record "
        "— a crash would spend it for good (draw through `_charge_round`):\n"
        + "\n".join(bad))


def test_the_guard_finds_the_round_counters_it_guards():
    """Not vacuous: the counters are derived from the code, and each one
    a loop draws from is drawn through the charge record — the shared
    re-drive counter, the integration repair counter and the rewrite
    counter among them, which the derivation must find unnamed."""
    drawn = _charged_counters(_TREE)
    assert len(drawn) >= 3, drawn
    assert drawn <= _capped_keys(_TREE)
    assert {k for _f, _l, k, _r in _draws(_TREE)} <= drawn


_FAKE = '''
async def _fake_loop(st, caps, sid):
    rec = st.data.setdefault("fake", {}).setdefault(sid, {})
    done = int(rec.get("fake_rounds") or 0)
    if done >= caps["fake_cap"]:
        return
    rec["fake_rounds"] = done + 1
    _mark_redrive_in_flight(st, sid, "fake", "", done + 1, None)
    st.save()
    await work()
'''


def test_the_guard_catches_a_loop_it_was_never_told_about():
    """A new loop with its own counter, charged ahead of its work with a
    marker but no charge record, is found by its cap check alone."""
    tree = ast.parse(SRC.read_text() + _FAKE)
    bad = [(fn, key) for fn, _l, key, recorded in _draws(tree)
           if not recorded]
    assert {fn for fn, _k in bad} == {"_fake_loop"}
    assert "fake_rounds" in {k for _fn, k in bad}


_TALLIES = '''
def _fake_local(st, caps, sid):
    seen: dict = {"fake_tally": {}}
    if seen["fake_tally"].get(sid, 0) >= caps["fake_cap"]:
        return
    seen["fake_tally"][sid] = seen["fake_tally"].get(sid, 0) + 1


def _fake_state(st, caps, sid):
    rec = st.data.setdefault("fake_tally", {})
    if rec.get(sid, 0) >= caps["fake_cap"]:
        return
    rec[sid] = rec.get(sid, 0) + 1


def _fake_param(rec, caps, sid):
    if rec["fake_tally"].get(sid, 0) >= caps["fake_cap"]:
        return
    rec["fake_tally"][sid] = rec["fake_tally"].get(sid, 0) + 1


def _fake_copy(st, caps, sid):
    rec = dict(st.data["fake_box"].get(sid) or {})
    if rec.get("fake_tally", 0) >= caps["fake_cap"]:
        return
    rec["fake_tally"] = rec.get("fake_tally", 0) + 1
    st.data["fake_box"][sid] = rec


def _fake_capped(st, caps):
    return st.data["fake_sampled"] >= caps["fake_cap"]


def _fake_row(out, ids, sid):
    row = {"fake_sampled": 0, "fake_votes": 0, "fake_ids": ids.get(sid)}
    row["fake_votes"] += 1
    out[sid] = row
'''


def test_a_tally_the_process_holds_is_no_round_counter():
    """A capped per-owner `+ 1` in a dict the function made and stored
    nowhere (gone with the process) is no round; in the run's state, in a
    dict a caller handed in, or in a copy the function stores back into
    the state, it is one a crash would spend. A row whose capped key is a
    sibling of the key raised draws nothing (#1238)."""
    tree = ast.parse(SRC.read_text() + _TALLIES)
    bad: dict[str, set[str]] = {}
    for fn, _l, k, rec in _draws(tree):
        if not rec and fn.startswith("_fake"):
            bad.setdefault(fn, set()).add(k)
    assert sorted(bad) == ["_fake_copy", "_fake_param", "_fake_state"]
    assert all("fake_tally" in keys for keys in bad.values()), bad
