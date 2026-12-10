"""A round's base-form check is one of its cheapest-first checks (DESIGN §8
*The base-form check is one of these checks*; issue #999).

Two re-drive groups of one run were rolled back only for one pinned case
each, found by a base-form check of about two minutes, after 20 and 25
minutes of merge checks, held-out sets, near tests and closure that could
not change the verdict. Here the same shape runs for real: the real
re-drive and acceptance gate, a real slow pytest closure, real merge checks,
and the real base-form check (`_base_form_regressions`, a real existing test
of the run's base run in its base form, confirmed under B*). Only `claude_p`
(the workers), the broker cgroup, the host-pressure gate and the re-drive's
held-out evaluator are stubbed; the base-form check is observed through a
pass-through. Two cases stub `_base_form_regressions` itself, since what they
pin is placement or recording, not the measurement: the restored-regressions
case (`test_redrive_restored_regressions`'s base-form World) and the no-cost
unit test.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import tests.test_delivery_redrive as redrive_world
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (FIXED, _caps, _make_sets, _repo, _st,
                                        _staging)
from tests.test_delivery_ratchet import EFFORTS, MODELS
from tests.test_kept_rounds_keep_merge_checks_green import GREEN, _quiet_ci
from tests.test_merge_checks_run_first import (SLOW_TEST,
                                               _round_runs,
                                               _slow_redrive_world, _spy)

PIN = "pin.py"
PIN_TEST = "test_pin.py"
PINNED = "def limit():\n    return 5\n"
MOVED = "def limit():\n    return 7\n"
PIN_CASES = ("from pin import limit\n\n\ndef test_limit():\n"
             "    assert limit() == {}\n")
CASE = "test_pin.py :: test_pin.test_limit"
WHY = "the base-form check rejected the round first"


def _pinned_base(monkeypatch) -> None:
    """The re-drive World's base also holds `pin.py` and an existing test
    pinning `limit() == 5`: what the base-form check runs."""
    real_repo = redrive_world._repo

    def repo_with_pin(tp):
        repo, _ = real_repo(tp)
        (repo / PIN).write_text(PINNED)
        (repo / "conftest.py").write_text(
            "import sys, pathlib\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
        (repo / PIN_TEST).write_text(PIN_CASES.format(5))
        (repo / ".gitignore").write_text(".leerie/runs/\n__pycache__/\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base with a pinned limit")
        return repo, _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(redrive_world, "_repo", repo_with_pin)


def _base_form_calls(leerie, monkeypatch) -> list[dict]:
    """Every round-scoped base-form check, observed through the real one."""
    calls: list[dict] = []
    inner = leerie._base_form_regressions

    async def observed(*a, **kw):
        out = await inner(*a, **kw)
        if kw.get("reach_of"):
            calls.append({"label": kw.get("label"),
                          "changed": [r["id"] for r in out["changed"]]})
        return out
    monkeypatch.setattr(leerie, "_base_form_regressions", observed)
    return calls


def _redrive(leerie, tmp_path, monkeypatch, *, base_form_sec: float | None,
             moves_limit: bool):
    """A re-drive group over a slow real closure whose commit also edits the
    existing pinned test; it moves `limit()` (breaking the base's pinned
    case) when `moves_limit`, else only adds a case beside it.
    `base_form_sec`: what this run recorded a base-form check costing."""
    _pinned_base(monkeypatch)
    w = _slow_redrive_world(leerie, tmp_path, monkeypatch,
                            comment_only=False)
    if base_form_sec is not None:
        w.st.data["delivery_ratchet"] = {"base_form_sec": base_form_sec}
        w.st.save()

    def edit(w):
        if moves_limit:
            (w.staging / PIN).write_text(MOVED)
            (w.staging / PIN_TEST).write_text(PIN_CASES.format(7))
        else:
            (w.staging / PIN_TEST).write_text(
                PIN_CASES.format(5)
                + "\n\ndef test_limit_is_an_int():\n"
                "    assert isinstance(limit(), int)\n")
        w.write(GREEN, "fix: narrowed")
    w.edits = [edit]
    calls = _base_form_calls(leerie, monkeypatch)
    tests, checks = _spy(leerie, monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    return w, g1, tests, checks, calls


def test_a_cheap_base_form_check_finding_a_change_rejects_before_tests(
        leerie, tmp_path, monkeypatch):
    w, g1, tests, checks, calls = _redrive(
        leerie, tmp_path, monkeypatch, base_form_sec=0.01, moves_limit=True)
    assert g1["rolled_back"] is True
    assert g1["base_form_changed"] == [CASE]
    assert g1["rollback_reason"] == (
        "it changed what an existing test pinned on the base: 1 case(s) an "
        "existing test pinned on the base fail when the base's own test file "
        "is run against this tree (existing_behaviour_changed): " + CASE)
    # The slow closure never ran: the base-form check decided first.
    assert _round_runs(tests, "redrive-r1g0") == []
    assert g1["tests_not_run"] == WHY
    # One base-form check of the group's commit, and no merge-check run
    # after it: only the worker's own gate measured them.
    assert calls == [{"label": "redrive-r1g0", "changed": [CASE]}]
    assert checks == ["redrive-r1g0-post"]
    # The check recorded its own wall in place of the seeded one: that is
    # what places the next one.
    sec = leerie._base_form_recorded_sec(w.st)
    assert sec is not None and sec > 0.01


def test_a_base_form_check_that_costs_more_than_the_tests_keeps_its_place(
        leerie, tmp_path, monkeypatch):
    _w, g1, tests, _checks, calls = _redrive(
        leerie, tmp_path, monkeypatch, base_form_sec=10_000.0,
        moves_limit=True)
    # Rolled back for the same case, after its tests, as before.
    assert g1["rolled_back"] is True
    assert g1["base_form_changed"] == [CASE]
    assert _round_runs(tests, "redrive-r1g0") != []
    assert not g1.get("tests_not_run")
    assert calls == [{"label": "redrive-r1g0", "changed": [CASE]}]


def test_a_run_with_no_recorded_base_form_check_keeps_its_place(
        leerie, tmp_path, monkeypatch):
    w, g1, tests, _checks, calls = _redrive(
        leerie, tmp_path, monkeypatch, base_form_sec=None, moves_limit=True)
    assert g1["rolled_back"] is True
    assert g1["base_form_changed"] == [CASE]
    assert _round_runs(tests, "redrive-r1g0") != []
    assert not g1.get("tests_not_run")
    assert len(calls) == 1
    # This first check recorded what it cost.
    assert leerie._base_form_recorded_sec(w.st) is not None


def test_an_early_base_form_check_that_finds_nothing_is_the_rounds_own(
        leerie, tmp_path, monkeypatch):
    _w, g1, tests, _checks, calls = _redrive(
        leerie, tmp_path, monkeypatch, base_form_sec=0.01, moves_limit=False)
    # Nothing changed, so the group's tests ran ...
    assert _round_runs(tests, "redrive-r1g0") != []
    assert not g1.get("tests_not_run")
    assert not g1.get("base_form_changed")
    # ... and the ID diff's confirm took that check as its own: one base-form
    # run of the group's commit, never a second one after its tests.
    assert calls == [{"label": "redrive-r1g0", "changed": []}]


def test_a_group_its_restored_regressions_may_keep_is_not_rejected_first(
        leerie, tmp_path, monkeypatch):
    """A group that restored regressions may be kept with a base-form break
    (rule 4), so its base-form check decides nothing alone and never runs
    ahead of its tests, however cheap it was recorded."""
    from tests.test_redrive_restored_regressions import (CASE_C,
                                                         _breaking_c_world)
    w = _breaking_c_world(leerie, tmp_path, monkeypatch)
    w.st.data["delivery_ratchet"] = {"base_form_sec": 0.001}
    w.st.save()
    placed: list[bool] = []
    real_ahead = leerie._round_checks_ahead

    def ahead(*a, **kw):
        placed.append(kw["base_form"])
        return real_ahead(*a, **kw)
    monkeypatch.setattr(leerie, "_round_checks_ahead", ahead)
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_C\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert True not in placed
    assert g["base_form_changed"] == [CASE_C], g
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"]
    assert not g.get("tests_not_run")


def test_an_acceptance_round_a_cheap_base_form_check_rejects_runs_no_tests(
        leerie, tmp_path, monkeypatch):
    repo, _head = _repo(tmp_path)
    (repo / "test_slow.py").write_text(SLOW_TEST)
    (repo / PIN).write_text(PINNED)
    (repo / PIN_TEST).write_text(PIN_CASES.format(5))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a slow test and a pinned limit")
    head = _git(repo, "rev-parse", "HEAD")
    # The run's base holds the pinned test, as `phase_execute` records it.
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             base_sha=head)
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1)}
    st.data["delivery_ratchet"] = {"base_form_sec": 0.01}
    st.save()
    caps = _caps(leerie, 1)
    _quiet_ci(leerie, monkeypatch, caps)
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)

    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)

    # Round 1 fixes the case and moves the pinned limit, rewriting its test;
    # round 2 fixes the case alone.
    def moves(wt):
        (wt / "calc.py").write_text(FIXED)
        (wt / PIN).write_text(MOVED)
        (wt / PIN_TEST).write_text(PIN_CASES.format(7))
        _git(wt, "commit", "-qam", "conformer: fix add, move limit")

    def fixes(wt):
        (wt / "calc.py").write_text(FIXED)
        _git(wt, "commit", "-qam", "conformer: fix add")
    fixers = [moves, fixes]

    async def workers(**kw):
        assert kw["schema_key"] == "conformer", kw["schema_key"]
        fixers.pop(0)(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", workers)
    calls = _base_form_calls(leerie, monkeypatch)
    tests, _checks = _spy(leerie, monkeypatch)
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                            EFFORTS))
    r1, r2 = st.data["acceptance"]["gate"]["rounds"]
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"] == (
        "changed what an existing test pinned on the base: 1 case(s) an "
        "existing test pinned on the base fail when the base's own test file "
        "is run against this tree (existing_behaviour_changed): " + CASE)
    assert r1["ratchet"]["base_form_changed"] == [CASE]
    assert _round_runs(tests, "acceptance-r1") == []
    # Round 2's own check found nothing, and its tests ran.
    assert calls == [{"label": "acceptance-r1", "changed": [CASE]},
                     {"label": "acceptance-r2", "changed": []}]
    assert not r2.get("rollback_reason")
    assert _round_runs(tests, "acceptance-r2") != []
    assert (staging / PIN).read_text() == PINNED


def test_the_recorded_cost_is_the_newest_checks_wall(leerie, tmp_path):
    st = leerie.State(tmp_path / "state", "run-c", repo_root=tmp_path)
    assert leerie._base_form_recorded_sec(st) is None
    st.data["delivery_ratchet"] = {"read_sec": 3.0}
    assert leerie._base_form_recorded_sec(st) is None
    st.data["delivery_ratchet"]["base_form_sec"] = 42.5
    assert leerie._base_form_recorded_sec(st) == 42.5
    st.data["delivery_ratchet"]["base_form_sec"] = True
    assert leerie._base_form_recorded_sec(st) is None


def test_a_check_that_measured_no_file_records_no_cost(leerie, tmp_path,
                                                       monkeypatch):
    """A base-form record whose every file went unmeasured (here: no scoped
    command resolves) ran nothing, so it is no cost to place the next check
    by; one that measured a file is."""
    st = leerie.State(tmp_path / "state", "run-c", repo_root=tmp_path)
    got: dict = {}

    async def base_form(st, caps, staging, before, **kw):
        return dict(got)
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)

    def check() -> dict:
        return asyncio.run(leerie._round_base_form(
            st, {}, tmp_path, "pre", label="r",
            log_path=tmp_path / "r.log"))
    got.update(files=[PIN_TEST], unmeasured=[PIN_TEST], changed=[],
               unmeasured_reason="no scoped test command resolves")
    assert "sec" not in check()
    assert leerie._base_form_recorded_sec(st) is None
    got.update(unmeasured=[])
    rec = check()
    assert isinstance(rec["sec"], float)
    assert leerie._base_form_recorded_sec(st) == rec["sec"]
