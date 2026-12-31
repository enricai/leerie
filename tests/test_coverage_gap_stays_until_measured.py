"""A measured coverage gap stays open until a measurement closes it (DESIGN
§9 *A measured gap stays open until a measurement closes it*; #1523).

A subtask's coverage measured in round 1 fires on `src/a.ts` lines 5, 6, 8.
When the re-measurement after the round comes back unmeasured — here the
task forbids `vitest run`, through the real gate — it closed nothing: the
record stays `unmeasured` with the lines last measured and the typed reason,
and the PR's "Untested after re-drive" lists it. Before #1523 the record
became `unmeasured` (or, with a scoped runner settling its typed gap,
`covered`) with no lines, and the PR listed it nowhere.

Driven for real on `tests/test_coverage_redrive.py`'s harness (real git, the
run's own repository, the stand-in vitest, the real forbidden-command gate);
only the re-drive's worker session (`settle`) is stubbed. The PR text is the
real `_format_pr_end_state_section` over the state the re-drive saved.
"""
from __future__ import annotations

import pytest

from tests import test_coverage_owner_settles as owners
from tests.test_coverage_redrive import (  # noqa: F401  (fixture)
    _FORBID_VITEST, A_NEW, _commit, _forbid_vitest, _gap, _redrive,
    _scoped_runner, env)

FORBIDDEN = "not run — the task forbids `vitest run`"
SECTION = "## Untested after re-drive"


def _section(env) -> str:
    return env["leerie"]._format_pr_end_state_section(env["st"].data)


def _forbidding_settle(env, calls: list[str]):
    """A round that completes, after which the task forbids `vitest run`:
    the re-measurement cannot run."""
    async def settle(sid, note):
        calls.append(sid)
        env["st"].data["process_constraints"] = dict(_FORBID_VITEST)
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    return settle


def test_an_unmeasured_remeasurement_keeps_the_gap_and_lists_it(env):
    _commit(env["tree"], {"src/a.ts": A_NEW})
    calls: list[str] = []
    _results, rec = _redrive(env, _forbidding_settle(env, calls))
    assert calls == ["feat-001"]
    assert rec["final"] == "unmeasured"
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["unmeasured_why"] == FORBIDDEN
    sec = _section(env)
    assert SECTION in sec
    assert (f"- **feat-001**: `src/a.ts` lines 5, 6, 8 — unmeasured: "
            f"{FORBIDDEN}\n") in sec + "\n"


def test_a_covered_remeasurement_is_not_listed(env):
    _commit(env["tree"], {"src/a.ts": A_NEW})

    async def settle(sid, note):
        _commit(env["tree"], {"src/a.test.ts": (
            'import { g } from "./a";\n// covers src/a.ts:5\n'
            "// covers src/a.ts:6\n// covers src/a.ts:8\n")})
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    _results, rec = _redrive(env, settle)
    assert rec["final"] == "covered"
    assert "unmeasured_why" not in rec
    assert SECTION not in _section(env)


def test_a_settled_typed_gap_does_not_close_unmeasured_lines(env, tmp_path):
    """A scoped runner settles the typed gap while the lines cannot be
    measured again: the lines are still open, never `covered`."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    _scoped_runner(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}

    async def settle(sid, note):
        _forbid_vitest(env, tmp_path)
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    _results, rec = _redrive(env, settle)
    assert [(g["checkable"], g["settled"]) for g in rec["last"]["gaps"]] == [
        (True, True)]
    assert rec["final"] == "unmeasured"
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["open_gaps"] == []
    assert (f"- **feat-001**: `src/a.ts` lines 5, 6, 8 — unmeasured: "
            f"{FORBIDDEN}") in _section(env)


def test_lines_unmeasured_again_stay_under_a_spent_budget(env, tmp_path):
    """The re-measurement measures no lines but still finds a typed gap
    open, and the budget is spent: the subtask is `untested`, and the lines
    measured before stay on the PR with why they were not measured again."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    _scoped_runner(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_weak", ["src/a.ts"])]}
    calls: list[str] = []

    async def settle(sid, note):
        calls.append(sid)
        _forbid_vitest(env, tmp_path)
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    _results, rec = _redrive(env, settle)
    assert calls == ["feat-001", "feat-001"]
    assert rec["last"]["measured"] is False
    assert rec["final"] == "untested"
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["unmeasured_why"] == FORBIDDEN
    assert [g["gap"] for g in rec["open_gaps"]] == ["test_weak"]
    sec = _section(env)
    assert (f"- **feat-001**: `src/a.ts` lines 5, 6, 8 — unmeasured: "
            f"{FORBIDDEN}\n") in sec + "\n"
    # The gap was measured open by that evaluation: no unmeasured note.
    line = next(ln for ln in sec.splitlines()
                if ln.startswith("- **feat-001**: [test_weak]"))
    assert "unmeasured" not in line


def test_a_failed_evaluation_keeps_the_open_typed_gap(env, monkeypatch):
    """An evaluation that fails before settling its gaps measured none of
    them again: the open gap fired the round and stays listed."""
    lr = env["leerie"]
    _commit(env["tree"], {"src/a.ts": A_NEW})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_weak", ["src/a.ts"])]}
    real = lr._settle_typed_gaps
    n = {"calls": 0}

    async def settle_gaps(*a, **kw):
        n["calls"] += 1
        if n["calls"] > 1:
            raise OSError("disk gone")
        return await real(*a, **kw)
    monkeypatch.setattr(lr, "_settle_typed_gaps", settle_gaps)
    calls: list[str] = []

    async def settle(sid, note):
        calls.append(sid)
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    _results, rec = _redrive(env, settle)
    assert calls == ["feat-001"]
    assert rec["rounds"][0]["gaps_open"] == 1
    assert rec["final"] == "unmeasured"
    assert [g["gap"] for g in rec["open_gaps"]] == ["test_weak"]
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["unmeasured_why"] == (
        "measurement error (OSError: disk gone)")
    line = next(ln for ln in _section(env).splitlines()
                if ln.startswith("- **feat-001**: [test_weak]"))
    assert line.endswith("— unmeasured: measurement error (OSError: disk "
                         "gone)")


class _Crash(Exception):
    pass


def test_the_listing_survives_a_resume(env):
    """The prior measurement is read from state: a run that dies in the
    round and resumes decides against the evaluation the round answered."""
    lr = env["leerie"]
    _commit(env["tree"], {"src/a.ts": A_NEW})

    async def crash(sid, note):
        env["st"].data["process_constraints"] = dict(_FORBID_VITEST)
        env["st"].save()
        raise _Crash
    with pytest.raises(_Crash):
        _redrive(env, crash)
    st = env["st"]
    st.release_lock()
    st2 = lr.State(st.leerie_root, st.run_id, repo_root=st.repo_root)
    assert st2.load()
    assert "final" not in st2.data["coverage_redrive"]["feat-001"]
    env["st"] = st2
    calls: list[str] = []
    _results, rec = _redrive(env, _forbidding_settle(env, calls))
    assert calls == []
    assert rec["final"] == "unmeasured"
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["unmeasured_why"] == FORBIDDEN
    assert (f"- **feat-001**: `src/a.ts` lines 5, 6, 8 — unmeasured: "
            f"{FORBIDDEN}") in _section(env)


def test_a_rolled_back_round_lists_its_gap(env):
    _commit(env["tree"], {"src/a.ts": A_NEW})

    async def settle(sid, note):
        return {"subtask_id": sid, "status": "blocked",
                "blocker": "gave up"}
    _results, rec = _redrive(env, settle)
    assert rec["final"] == "rolled_back"
    assert ("- **feat-001**: `src/a.ts` lines 5, 6, 8 — its re-drive round "
            "ended blocked and was rolled back: gave up") in _section(env)


def test_a_producer_its_owner_cannot_measure_keeps_its_gap(env):
    owners._defer(env, owners.OWNER)
    owners._owners_settle(env, owners.OWNER)
    env["st"].data["process_constraints"] = dict(_FORBID_VITEST)
    owners._redrive(env, owners._complete(owners.OWNER),
                    owners._recording([]))
    recs = env["st"].data["coverage_redrive"]
    prod = recs[owners.PRODUCER]
    assert prod["final"] == "unmeasured"
    assert prod["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert prod["unmeasured_why"] == FORBIDDEN
    assert prod["settled_by"] == owners.OWNER
    sec = _section(env)
    assert (f"- **{owners.PRODUCER}**: `src/a.ts` lines 5, 6, 8 — "
            f"unmeasured: {FORBIDDEN}") in sec
    assert f"- **{owners.OWNER}**" not in sec.split(SECTION)[-1]


def test_a_record_never_measured_lists_nothing(env, tmp_path):
    """A first measurement that is unmeasured holds no measured gap."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    _forbid_vitest(env, tmp_path)
    calls: list[str] = []
    _results, rec = _redrive(env, _forbidding_settle(env, calls))
    assert calls == []
    assert rec["final"] == "unmeasured"
    assert rec["uncovered"] == {}
    assert "unmeasured_why" not in rec
    assert SECTION not in _section(env)
