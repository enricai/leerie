"""Caps driven to their limit, each asserting the stop (CLAUDE.md *Caps are
real Python counters in `DEFAULT_CAPS`*; #1196).

Each of these caps had a marked test, but one that a specific break left
green: a hardcoded `untried_target_reasks`, a loosened bound on
`applicability_samples`' crashed draws, the `overlap_extra_waves` read in
`_run_phases` (pinned only by a source read), the boundary of
`max_rate_limit_wait_sec`, and `clean_tree_reasks` / `tree_build_backoff_sec`
only at their default or one value. Each test sets the cap to values that
must disagree, drives the real code to the limit and counts what ran.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_clean_tree_gate import _repo
from tests.test_defect_scope_audit import (EFFORTS as AUDIT_EFFORTS,
                                           MODELS as AUDIT_MODELS,
                                           _state as _audit_state)
from tests.test_domain_blocked import _drive
from tests.test_main_exception_arms import _run_main, repo  # noqa: F401
from tests.test_resume_planning_reentry import (EFFORTS, MODELS,
                                                _StopAtExecute, _args, _caps,
                                                _plan, _subtask)


def _guarded(limit: int, calls: list):
    """Record a call; past `limit` calls end the test, as a loop the cap no
    longer stops would otherwise never return. `pytest.fail` raises a
    BaseException, which a gate's `except Exception` does not swallow."""
    calls.append(1)
    if len(calls) > limit:
        pytest.fail(f"called {len(calls)} times, past the cap's {limit}")


@pytest.mark.covers("cap:clean_tree_reasks")
@pytest.mark.parametrize("n", [1, 3])
def test_the_clean_tree_gate_reasks_exactly_the_cap(leerie, tmp_path, n):
    r = _repo(tmp_path)
    (r / "helpers.py").write_text("y = 1\n")
    asked: list = []

    async def reask(note):
        _guarded(n, asked)
    left = asyncio.run(leerie._clean_tree_gate(
        r, caps={**leerie.DEFAULT_CAPS, "clean_tree_reasks": n}, label="t",
        reask=reask, branch="main", base=None))
    assert left == ["?? helpers.py"]
    assert len(asked) == n


@pytest.mark.covers("cap:untried_target_reasks")
@pytest.mark.parametrize("cap", [0, 2, 3])
def test_the_untried_target_gate_reasks_exactly_the_cap(leerie, tmp_path,
                                                        monkeypatch, cap):
    live = [{"kind": "solution_defect", "key": "solution-defect-k"}]
    calls: list = []

    async def reask(note, kind):
        assert kind == "untried"
        _guarded(cap, calls)
        return {"defect_answers": [{"defect_key": "solution-defect-k",
                                    "answer": "not_attempted"}]}

    async def head(_tree):
        return "sha"
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    asked, untried = asyncio.run(leerie._untried_target_gate(
        tmp_path, live, [], {}, lambda: None, {},
        caps={**leerie.DEFAULT_CAPS, "untried_target_reasks": cap},
        label="t", reask=reask))
    assert len(calls) == len(asked) == cap
    assert untried == {"defects": ["solution-defect-k"], "probes": [],
                       "items": []}


@pytest.mark.covers("cap:untried_target_reasks")
def test_an_attempt_ends_the_reasks_before_the_cap(leerie, tmp_path,
                                                   monkeypatch):
    live = [{"kind": "solution_defect", "key": "solution-defect-k"}]
    answers = iter(["not_attempted", "fixed"])
    calls: list = []

    async def reask(note, kind):
        _guarded(3, calls)
        return {"defect_answers": [{"defect_key": "solution-defect-k",
                                    "answer": next(answers)}]}

    async def head(_tree):
        return "sha"
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    asked, untried = asyncio.run(leerie._untried_target_gate(
        tmp_path, live, [], {}, lambda: None, {},
        caps={**leerie.DEFAULT_CAPS, "untried_target_reasks": 3},
        label="t", reask=reask))
    assert len(calls) == len(asked) == 2
    assert untried["defects"] == []


@pytest.mark.covers("cap:applicability_samples")
@pytest.mark.parametrize("need", [1, 2, 3])
def test_crashed_applicability_samples_are_redrawn_twice_at_most(
        leerie, tmp_path, monkeypatch, need):
    """The first sample says not applicable; every later one crashes. A
    crashed sample is no vote and is drawn again, within two extra
    attempts: `need + 2` draws when `need` > 1 (the first vote, the
    `need - 1` still wanted and two more), none past the first when one
    vote is enough."""
    st = _audit_state(leerie, tmp_path)
    calls: list = []

    async def auditor(**_kw):
        _guarded(need + 3, calls)
        if len(calls) == 1:
            return {"applicable": False, "sites": []}
        raise leerie.WorkerError("sample crashed")
    monkeypatch.setattr(leerie, "claude_p", auditor)
    scope = asyncio.run(leerie.phase_defect_scope_audit(
        "fix the bug", st,
        {**leerie.DEFAULT_CAPS, "applicability_samples": need},
        AUDIT_MODELS, AUDIT_EFFORTS))
    assert scope == {"applicable": False}
    assert len(calls) == (1 if need == 1 else need + 2)


@pytest.mark.covers("cap:tree_build_backoff_sec")
@pytest.mark.real_tree_build_backoff
@pytest.mark.parametrize("backoff, waits", [(0, [0.0, 0.0]),
                                            (7, [7.0, 14.0])])
def test_the_tree_build_waits_follow_the_cap(leerie, monkeypatch, backoff,
                                            waits):
    slept: list = []

    async def sleep(s):
        slept.append(s)
    monkeypatch.setattr(leerie.asyncio, "sleep", sleep)
    errors = iter(["e1", "e2", "e3"])

    async def build():
        return next(errors)
    assert asyncio.run(leerie._tree_build_with_backoff(
        {"deps_install_retries": 2, "tree_build_backoff_sec": backoff}, "t",
        build)) == ("e3", 3)
    assert slept == waits


@pytest.mark.covers("cap:tree_build_backoff_sec")
@pytest.mark.real_tree_build_backoff
def test_a_tree_built_first_time_waits_for_nothing(leerie, monkeypatch):
    slept: list = []

    async def sleep(s):
        slept.append(s)
    monkeypatch.setattr(leerie.asyncio, "sleep", sleep)

    async def build():
        return ""
    assert asyncio.run(leerie._tree_build_with_backoff(
        {"deps_install_retries": 2, "tree_build_backoff_sec": 7}, "t",
        build)) == ("", 1)
    assert slept == []


@pytest.mark.covers("cap:overlap_extra_waves")
@pytest.mark.parametrize("cap, waves", [
    (0, [["bugfix-001", "bugfix-002"]]),
    (1, [["bugfix-001"], ["bugfix-002"]]),
])
def test_run_phases_schedules_overlap_within_the_cap(leerie, monkeypatch,
                                                     tmp_path, cap, waves):
    """Two subtasks planning the same file: serialized into a wave of its
    own when the run's `overlap_extra_waves` allows one, run together when
    it is 0. Drives the real `_run_phases` from a planned checkpoint to the
    execute phase (every phase stubbed, `_schedule` real)."""
    a, b = _subtask("bugfix-001"), _subtask("bugfix-002")
    a["files_likely_touched"] = b["files_likely_touched"] = ["src/x.py"]
    _calls, st, run_dir = _drive(leerie, monkeypatch, tmp_path,
                                 [_plan("bug-fixing", a, b)])
    with pytest.raises(_StopAtExecute):
        asyncio.run(leerie._run_phases(
            _args(), {**_caps(leerie), "overlap_extra_waves": cap}, run_dir,
            st, "codebase", "normal", MODELS, EFFORTS))
    assert st.data["plan_snapshot"]["waves"] == waves


@pytest.mark.covers("cap:max_rate_limit_wait_sec")
@pytest.mark.parametrize("over", [0, 1])
def test_a_wait_at_the_ceiling_sleeps_and_one_past_it_pauses(
        leerie, monkeypatch, repo, over):  # noqa: F811
    """A rate limit with no reset time waits exactly
    `RATE_LIMIT_RETRY_BACKOFF_SEC`. With the ceiling set to that wait it
    sleeps; one second lower, it pauses (`EXIT_LOCKED`) and never sleeps."""
    wait = leerie.RATE_LIMIT_RETRY_BACKOFF_SEC
    monkeypatch.setenv(leerie.MAX_RATE_LIMIT_WAIT_ENV, str(wait - over))
    slept: list = []

    def sleep_then_reexec(st, wait_seconds, reason):
        slept.append(wait_seconds)
        return 130
    monkeypatch.setattr(leerie, "_sleep_then_reexec", sleep_then_reexec)

    async def limited(*a, **kw):
        raise leerie.RateLimitedExit(None, "rate_limit_event",
                                     limit_type="five_hour")
    exit_code, _ = _run_main(leerie, monkeypatch, repo,
                             f"main-rl-ceiling-{over}",
                             orchestrate_stub=limited)
    if over:
        assert exit_code == leerie.EXIT_LOCKED
        assert slept == []
    else:
        assert exit_code == 130
        assert slept == [wait]
