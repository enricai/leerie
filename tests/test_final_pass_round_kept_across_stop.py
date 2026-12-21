"""The final conformance pass's rounds are run state from the save after each
step ends (DESIGN §6 *A finished step is run state from the save after it
ends*, *A round that commits to a shared tree is one such judgment*; #1179).

Before, the pass kept only `conformance._final`, written once after its last
round: a stop anywhere inside it (the account's pause during a round's
measurement, restatement or set-aside questions) made the resume run the pass
again from round 0, sampling the finished round's conformer again and taking
the round's start from the tree that round had already committed to.

Real git staging, real State reloaded from disk between the two invocations
(as a resume reads it); only the worker (`claude_p`) and the axis measurement
are stubbed, and the stop is the real `RateLimitedExit`.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.test_run_final_conformance import (  # noqa: F401
    _clean_result, _failing_axis, _passing_axis, _run, env)


def _pass(env) -> None:
    leerie = env["leerie"]
    asyncio.run(leerie._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))


def _stop_then_reload(env) -> dict:
    leerie = env["leerie"]
    with pytest.raises(leerie.RateLimitedExit):
        _pass(env)
    env["st"].data = json.loads(
        (env["st"].run_dir / "state.json").read_text())
    return env["st"].data["conformance"]


def _head(env) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=env["staging"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _commit(wt: Path, name: str, text: str) -> None:
    (wt / name).write_text(text)
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", f"conformer: {name}"], cwd=wt)


def _workers(env, monkeypatch, *, commit_on: dict | None = None,
             stop_on: str | None = None) -> list[str]:
    """`claude_p` stubbed: each call's sid recorded; `commit_on[sid]` commits
    in staging first; `stop_on` (a sid) raises the account's pause the first
    time it is called."""
    leerie = env["leerie"]
    calls: list[str] = []

    async def fake(**kw):
        sid = kw.get("sid")
        calls.append(sid)
        if sid == stop_on and calls.count(sid) == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        if commit_on and sid in commit_on:
            commit_on[sid](Path(kw["cwd"]))
        return _clean_result()
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _measure(env, monkeypatch, *, stop_at: int | None = None) -> list[str]:
    """The first measurement reads a passing build, every later one a failing
    build: round 0 breaks it (a regression warning), and every round needs
    another. The `stop_at`-th one (1-based) raises the account's pause
    once."""
    leerie = env["leerie"]
    seen: list[str] = []
    state = {"stopped": False}

    async def meas(tree, axes_map, st, caps, **kw):
        seen.append(kw.get("label_prefix"))
        if (stop_at is not None and len(seen) == stop_at
                and not state["stopped"]):
            state["stopped"] = True
            raise leerie.RateLimitedExit(None, "rate limited")
        return dict(_passing_axis() if len(seen) == 1 else _failing_axis())
    monkeypatch.setattr(leerie, "_measure_axes", meas)
    return seen


def test_a_stop_in_a_rounds_measurement_does_not_ask_its_worker_again(
        env, monkeypatch):
    calls = _workers(env, monkeypatch, commit_on={
        "final-conformer-r0": lambda wt: _commit(wt, "a.py", "a = 1\n")})
    seen = _measure(env, monkeypatch, stop_at=2)        # round 0's post
    start = _head(env)
    conf = _stop_then_reload(env)
    r0_commit = _head(env)
    rec = conf["_final_pass"]
    # The round's start and its worker's end are on disk.
    assert rec["start"] == start
    assert rec["round"]["round"] == 0 and rec["round"]["sha"] == start
    assert rec["round"]["worker"]["sha"] == r0_commit != start
    assert calls == ["final-conformer-r0"]

    _pass(env)
    # Round 0's worker is not asked again; the rounds after it run.
    assert calls == ["final-conformer-r0", "final-conformer-r1",
                     "final-conformer-r2"]
    # Its start measurement was read from the record, not taken again.
    assert seen.count("final-pre") == 1 + 2      # r0 once, r1, r2
    conf = env["st"].data["conformance"]
    assert "_final_pass" not in conf
    assert conf["_final"]["result"]["subtask_id"] == "_final"
    # Round 0's commit is kept under the later rounds; nothing redid it.
    log = subprocess.run(["git", "log", "--format=%s", f"{start}..HEAD"],
                         cwd=env["staging"], capture_output=True, text=True,
                         check=True).stdout.splitlines()
    assert log == ["conformer: a.py"]


def test_a_stop_after_a_round_ended_continues_at_the_next_round(
        env, monkeypatch):
    calls = _workers(env, monkeypatch, stop_on="final-conformer-r1")
    _measure(env, monkeypatch)
    conf = _stop_then_reload(env)
    rec = conf["_final_pass"]
    assert rec["next"] == 1
    r0_warnings = list(rec["carry"]["warnings"])
    assert any(w.startswith("final conformer round 0:") for w in r0_warnings)
    assert calls == ["final-conformer-r0", "final-conformer-r1"]

    _pass(env)
    assert calls == ["final-conformer-r0", "final-conformer-r1",
                     "final-conformer-r1", "final-conformer-r2"]
    warnings = env["st"].data["conformance"]["_final"]["warnings"]
    # Round 0's warnings are carried once, not redrawn.
    for w in r0_warnings:
        assert warnings.count(w) == 1, w


def test_a_stop_in_the_restatement_step_reuses_the_round(env, monkeypatch):
    leerie = env["leerie"]
    calls = _workers(env, monkeypatch)
    seen = _measure(env, monkeypatch)
    real = leerie._pass_round_restatements
    asked: list[int] = []

    async def restate(st, res, findings, caps, models, efforts, c_round):
        asked.append(c_round)
        if len(asked) == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        return await real(st, res, findings, caps, models, efforts, c_round)
    monkeypatch.setattr(leerie, "_pass_round_restatements", restate)
    conf = _stop_then_reload(env)
    assert set(conf["_final_pass"]["round"]) >= {"pre", "worker", "post"}
    assert (calls, seen) == (["final-conformer-r0"],
                             ["final-pre", "final-post"])

    _pass(env)
    # The worker and both measurements of round 0 are read, not run again.
    assert calls[:2] == ["final-conformer-r0", "final-conformer-r1"]
    assert seen[:3] == ["final-pre", "final-post", "final-pre"]
    assert asked[:2] == [0, 0]


def test_a_rollback_recorded_before_a_stop_is_taken_again(env, monkeypatch):
    """A protected-path commit rolls round 0 back; the account's pause lands
    after the decision is on disk. The resume takes the same reset again and
    ends the pass the same way: no new conformer round, no re-judging of the
    restored tree as round 0's."""
    leerie = env["leerie"]

    def bad(wt: Path) -> None:
        (wt / ".claude").mkdir(exist_ok=True)
        _commit(wt, ".claude/settings.json", "{}\n")
    calls = _workers(env, monkeypatch,
                     commit_on={"final-conformer-r0": bad})
    _measure(env, monkeypatch)
    start = _head(env)
    real = leerie._roll_back_round
    resets: list[str] = []

    async def roll_back(st, tree, rev, **kw):
        resets.append(rev)
        if len(resets) == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        return await real(st, tree, rev, **kw)
    monkeypatch.setattr(leerie, "_roll_back_round", roll_back)
    conf = _stop_then_reload(env)
    rb = conf["_final_pass"]["round"]["rollback"]
    # Every rollback of the pass ends it (#1403): the record carries no
    # `stop` choice.
    assert (rb["rev"], rb["causes"], "stop" in rb) == (
        start, ["protected_path"], False)
    assert _head(env) != start                   # the reset never ran

    _pass(env)
    assert calls == ["final-conformer-r0"]
    assert resets == [start, start]
    assert _head(env) == start
    warnings = env["st"].data["conformance"]["_final"]["warnings"]
    assert sum("protected-path violation reverted" in w
               for w in warnings) == 1


def test_a_round_record_of_another_tree_keeps_only_its_start(env,
                                                             monkeypatch):
    leerie = env["leerie"]
    start = _head(env)
    holder = {"round": {"round": 0, "sha": start, "pre": {"x": 1},
                        "worker": {"sha": "0" * 40, "error": None}}}
    saves: list[int] = []
    rec = asyncio.run(leerie._round_record(
        env["st"], holder, "round", 0, env["staging"],
        save=lambda: saves.append(1), what="final conformer"))
    assert rec == {"round": 0, "sha": start} and saves == [1]
    # The worker's own commit, clean: every step is kept.
    holder = {"round": {"round": 0, "sha": start, "pre": {"x": 1},
                        "worker": {"sha": start, "error": None}}}
    rec = asyncio.run(leerie._round_record(
        env["st"], holder, "round", 0, env["staging"],
        save=lambda: saves.append(1), what="final conformer"))
    assert rec["pre"] == {"x": 1} and saves == [1]
    # Another round's record: replaced by this round's start.
    rec = asyncio.run(leerie._round_record(
        env["st"], holder, "round", 1, env["staging"],
        save=lambda: saves.append(1), what="final conformer"))
    assert rec == {"round": 1, "sha": start}


def test_an_unclean_worker_s_rollback_is_decided_with_its_end(env,
                                                               monkeypatch):
    """The worker commits and leaves an untracked file through its re-asks;
    the account's pause lands before the reset. The rollback was decided in
    the worker's own save, so the resume takes the reset on the dirty tree
    and asks no conformer again."""
    leerie = env["leerie"]
    monkeypatch.setattr(leerie, "_log_session_id", lambda p: "sess-final")
    calls: list[str] = []

    async def fake(**kw):
        calls.append(kw.get("sid"))
        if len(calls) == 1:
            wt = Path(kw["cwd"])
            _commit(wt, "a.py", "a = 1\n")
            (wt / "helper.py").write_text("H = 1\n")
        return _clean_result()
    monkeypatch.setattr(leerie, "claude_p", fake)
    _measure(env, monkeypatch)
    start = _head(env)
    real = leerie._roll_back_round
    resets: list[str] = []

    async def roll_back(st, tree, rev, **kw):
        resets.append(rev)
        if len(resets) == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        return await real(st, tree, rev, **kw)
    monkeypatch.setattr(leerie, "_roll_back_round", roll_back)
    conf = _stop_then_reload(env)
    rec = conf["_final_pass"]["round"]
    assert rec["worker"]["unclean"] == ["?? helper.py"]
    assert (rec["rollback"]["rev"], rec["rollback"]["causes"]) == (
        start, ["unclean_tree"])
    assert (env["staging"] / "helper.py").exists()   # the reset never ran
    asked = len(calls)                                # worker + its re-asks

    _pass(env)
    assert len(calls) == asked                        # nothing asked again
    assert resets == [start, start]
    assert _head(env) == start
    assert not (env["staging"] / "helper.py").exists()
    warnings = env["st"].data["conformance"]["_final"]["warnings"]
    assert sum("left its tree unclean" in w for w in warnings) == 1
    assert env["st"].data["unclean_trees"][
        "final conformer:round 0"]["lines"] == ["?? helper.py"]
