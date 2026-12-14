"""A finished step is run state from the save after it ends (DESIGN §6;
#1175).

In #1175 the shipping-tree re-decision's conformer round finished (35 min,
its change already committed), then the account's rate limit stopped the
run while one of its set-aside questions was being asked. The round's result
lived only in memory until the whole record was written, so the resume ran a
second round from nothing on the same tree, and the run's residual defects
came from that second sample.

Real path: the real final conformance, a later commit (a re-drive group),
then the real `_redecide_final_defects` on real git, a real run repository
and a real `State` re-opened from disk between the invocations. Stubbed:
`claude_p` only, and, for the stop inside the set-aside step, the step's
own entry point raising the real `RateLimitedExit` once.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_defect_standing_from_shipped_tree import restatement_reply
from tests.test_final_defects_of_the_shipping_tree import (  # noqa: F401
    _commit, _final_pass, _redecide, _redrive_fixes)
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401

NEW = {"kind": "unhandled_case", "where": "src.py:2", "file": "src.py",
       "line": 2, "concrete_case": "f(2) raises", "actionable": True,
       "fixed": False, "why_ships_a_defect": "callers pass 2"}
SECOND = {**NEW, "concrete_case": "f(3) raises",
          "why_ships_a_defect": "a second sample's row"}


def _resume(env) -> None:  # noqa: F811
    """What a resume starts from: the run's state as it is on disk, and no
    in-memory checkout or install memo."""
    leerie, st = env["leerie"], env["st"]
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()
    st.release_lock()
    again = leerie.State(st.leerie_root, st.run_id)
    assert again.load()
    env["st"] = again


def _stub(env, monkeypatch, *, stop_judge: bool):  # noqa: F811
    """Every conformer round reports a row of its own sample (the first
    `NEW`, any later one `SECOND`); the first restatement-judge call raises
    the account's pause when `stop_judge`."""
    leerie = env["leerie"]
    calls = {"conformer": 0, "judge": 0}

    async def fake(**kw):
        if kw["schema_key"] == "restatement_judge":
            calls["judge"] += 1
            if stop_judge and calls["judge"] == 1:
                raise leerie.RateLimitedExit(None, "rate limited")
            return restatement_reply(kw["user_prompt"])
        assert kw["schema_key"] == "conformer", kw["schema_key"]
        calls["conformer"] += 1
        row = NEW if calls["conformer"] == 1 else SECOND
        return _clean_result(solution_defects=[dict(row)])
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _cases(rec: dict) -> list[str]:
    return sorted(d["concrete_case"] for d in rec["residual_defects"])


def test_a_round_that_finished_before_a_stop_is_continued_not_redrawn(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _final_pass(env, monkeypatch)
    shipping = _redrive_fixes(env)
    calls = _stub(env, monkeypatch, stop_judge=True)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(env)
    assert calls["conformer"] == 1
    pending = env["st"].data["conformance"]["_shipped_pending"]
    assert pending["sha"] == shipping
    assert sorted(pending["steps"]) == [f"round@{shipping}"]

    _resume(env)
    rec = _redecide(env)
    # The resume reads the finished round: no second conformer call, and
    # the verdict is the first sample's, never a new one's.
    assert calls["conformer"] == 1
    assert calls["judge"] == 2
    assert _cases(rec) == [NEW["concrete_case"]]
    assert [d["concrete_case"] for d in rec["result"]["solution_defects"]
            ] == [NEW["concrete_case"]]
    conf = env["st"].data["conformance"]
    assert "_shipped_pending" not in conf
    [entry] = [x for x in conf["_redecisions"] if x["sha"] == shipping]
    assert entry["continued"] is True
    assert entry["residual"] == [leerie._solution_defect_key(d)
                                 for d in rec["residual_defects"]]


def test_a_stop_in_the_set_aside_step_reasks_nothing_already_answered(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _final_pass(env, monkeypatch)
    shipping = _redrive_fixes(env)
    calls = _stub(env, monkeypatch, stop_judge=False)
    real = leerie._adjudicate_set_asides
    stops = [1]

    async def stopping(*a, **k):
        if stops:
            stops.pop()
            raise leerie.RateLimitedExit(None, "rate limited")
        return await real(*a, **k)
    monkeypatch.setattr(leerie, "_adjudicate_set_asides", stopping)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(env)
    steps = env["st"].data["conformance"]["_shipped_pending"]["steps"]
    assert sorted(steps) == [f"restatements@{shipping}", f"round@{shipping}"]
    asked = dict(calls)

    _resume(env)
    rec = _redecide(env)
    # Neither the round nor the restatement judge runs again.
    assert calls == asked
    assert _cases(rec) == [NEW["concrete_case"]]


def test_a_stop_inside_the_round_runs_the_round_again(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _final_pass(env, monkeypatch)
    shipping = _redrive_fixes(env)
    calls = {"conformer": 0}

    async def fake(**kw):
        if kw["schema_key"] == "restatement_judge":
            return restatement_reply(kw["user_prompt"])
        calls["conformer"] += 1
        if calls["conformer"] == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        return _clean_result(solution_defects=[dict(SECOND)])
    monkeypatch.setattr(leerie, "claude_p", fake)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(env)
    assert env["st"].data["conformance"]["_shipped_pending"]["steps"] == {}

    _resume(env)
    rec = _redecide(env)
    # The round never finished: it is run, and nothing claims a
    # continuation.
    assert calls["conformer"] == 2
    assert SECOND["concrete_case"] in _cases(rec)
    [entry] = [x for x in env["st"].data["conformance"]["_redecisions"]
               if x["sha"] == shipping]
    assert "continued" not in entry


def test_a_finished_round_of_a_commit_no_longer_shipping_is_logged_discarded(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _final_pass(env, monkeypatch)
    first = _redrive_fixes(env)
    calls = _stub(env, monkeypatch, stop_judge=True)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(env)
    _resume(env)
    # Another re-drive group moves the run branch before the resume's
    # re-decision.
    _commit(env["staging"], "other.py", "x = 2\n", "re-drive: another")
    moved = leerie._shipping_commit(env["st"])
    assert moved != first
    rec = _redecide(env)
    # The old commit's round judged a tree that no longer ships: a new
    # round runs, and the discarded one is on record.
    assert calls["conformer"] == 2
    assert rec["sha"] == moved
    assert SECOND["concrete_case"] in _cases(rec)
    reds = env["st"].data["conformance"]["_redecisions"]
    [gone] = [x for x in reds if x.get("discarded")]
    assert gone["sha"] == first
    assert gone["discarded"] == ("the tree that ships moved before its "
                                 "record was written")
    assert "_shipped_pending" not in env["st"].data["conformance"]


def test_a_replaced_record_with_no_finished_round_discards_nothing(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    _final_pass(env, monkeypatch)
    first = _redrive_fixes(env)
    calls = {"conformer": 0}

    async def fake(**kw):
        if kw["schema_key"] == "restatement_judge":
            return restatement_reply(kw["user_prompt"])
        calls["conformer"] += 1
        if calls["conformer"] == 1:
            raise leerie.RateLimitedExit(None, "rate limited")
        return _clean_result(solution_defects=[dict(SECOND)])
    monkeypatch.setattr(leerie, "claude_p", fake)
    with pytest.raises(leerie.RateLimitedExit):
        _redecide(env)
    assert env["st"].data["conformance"]["_shipped_pending"]["sha"] == first
    _resume(env)
    _commit(env["staging"], "other.py", "x = 2\n", "re-drive: another")
    moved = leerie._shipping_commit(env["st"])
    rec = _redecide(env)
    # The stopped round never finished: replacing its record threw nothing
    # away, so the history records no discarded round.
    assert rec["sha"] == moved
    reds = env["st"].data["conformance"]["_redecisions"]
    assert [x for x in reds if "discarded" in x] == []
    assert [x["sha"] for x in reds] == [moved]


def test_recorded_step_reads_a_recorded_step_and_records_no_raise(
        env):  # noqa: F811
    leerie, st = env["leerie"], env["st"]
    steps: dict = {}
    st.data["probe"] = steps
    ran: list[str] = []

    async def step() -> tuple:
        ran.append("x")
        return (1, 2)

    async def boom() -> object:
        raise leerie.WorkerError("no")

    async def go() -> list:
        got = [await leerie._recorded_step(st, steps, "k", step,
                                           decode=tuple)]
        got.append(await leerie._recorded_step(st, steps, "k", step,
                                               decode=tuple))
        with pytest.raises(leerie.WorkerError):
            await leerie._recorded_step(st, steps, "b", boom)
        got.append(await leerie._recorded_step(st, None, "k", step))
        return got
    got = asyncio.run(go())
    assert got == [(1, 2), (1, 2), (1, 2)]
    # The second call read the record; the unrecorded one ran.
    assert ran == ["x", "x"]
    assert steps == {"k": [1, 2]}
    _resume(env)
    assert env["st"].data["probe"] == {"k": [1, 2]}
