"""A plan whose fixes are all already on HEAD ends as no work — from
execution too (DESIGN §8; issue #575).

A fix subtask's implementer reproduces the reported symptom on the base
before fixing it (`symptom_evidence`, DESIGN §9 *A stale finding is not a
bug*). One that settles reporting the symptom absent has found what the
satisfied probe finds at planning, later. A run whose every fix subtask did
so used to go on through every later wave and the delivery stage and end
`unconverged`, the finding a footnote in the summary. Now, once the base
falsifier shows none of those criteria unmet and the held-out sets show no
work on HEAD, the run ends as no work before the next wave.

Driven through the real `phase_execute` wave loop, the real
`_falsify_satisfied_drops` and the real `_finish_no_work_run` on a real
`State`; only the settle (whose state writes are reproduced as the real
settle makes them), integration, the falsifier's worker run and the scripts
are stubbed.
"""
from __future__ import annotations

import asyncio
from unittest import mock

import pytest
from tests.conftest import per_repo

from tests.test_resume_planning_reentry import (
    EFFORTS, MODELS, _args, _caps, _make_state, _stub_common,
    run_dirs,  # noqa: F401  — pytest fixture, imported for use
)
from tests.test_run_phases_finalize_tail import _seeded

_ABSENT = ("SYMPTOM_DID_NOT_REPRODUCE: the reported symptom could not be "
           "reproduced on the base tree — the finding may already be fixed, "
           "and this subtask may be re-fixing it")
_BASE = "b" * 40
_FIXED_BY_EXECUTION = {"sets": [], "written": 2, "discarded": [
    {"index": 1, "reason": "fixed_on_head_by_execution"},
    {"index": 2, "reason": "fixed_on_head_by_execution"}]}


def _st(leerie, tmp_path, waves, fix_ids, *, acceptance=None, **extra):
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    root = tmp_path / "state"
    (root / "runs" / "run-now").mkdir(parents=True)
    st = leerie.State(root, "run-now", repo_root=repo)
    subtasks = {
        sid: {"id": sid, "intent": f"{sid} intent",
              "success_criteria_seed": f"{sid} seed",
              **({"fixes_reported_symptom": True} if sid in fix_ids else {})}
        for wave in waves for sid in wave}
    st.data = {
        "task": "fix the reported symptom", "worker_count": 0,
        "waves": waves, "completed_waves": 0, "subtask_status": {},
        "integration_gate": {}, "skip_base_baseline": True,
        **per_repo(base_sha=_BASE), "plan_snapshot": {"subtasks": subtasks},
        "acceptance": dict(acceptance if acceptance is not None
                           else _FIXED_BY_EXECUTION),
        **extra}
    st.save()
    return st


@pytest.fixture
def harness(leerie, monkeypatch):
    """Stubs the process boundary of `phase_execute`; returns a record of
    what ran."""
    rec = {"settled": [], "scripts": [], "falsified": []}

    async def run_script(name, *args, **kw):
        rec["scripts"].append((name, *args))
        if name == "cleanup.sh" and kw.get("st") is not None:
            rec["at_cleanup"] = {k: kw["st"].data.get(k)
                                 for k in ("finished_at", "outcome")}
        return mock.Mock(returncode=0, stderr="", stdout="")
    monkeypatch.setattr(leerie, "_run_script", run_script)
    monkeypatch.setattr(leerie, "_prune_leerie_worktrees", mock.Mock())
    monkeypatch.setattr(leerie, "_disk_free_ratio", lambda p: 0.9)
    monkeypatch.setattr(leerie, "_degrade_max_parallel_for_wave",
                        lambda m, d: m)
    monkeypatch.setattr(leerie, "_scan_conflict_markers",
                        mock.AsyncMock(return_value=None))
    monkeypatch.setattr(leerie, "_prune_subtask_worktree", mock.AsyncMock())
    monkeypatch.setattr(leerie, "_ensure_run_repo_or_die", mock.AsyncMock())
    monkeypatch.setattr(leerie, "_refresh_run_repo_base_or_die",
                        mock.AsyncMock())

    async def integrate(wave, results, *a, **k):
        return [s for s in wave if results[s].get("status") == "complete"]
    monkeypatch.setattr(leerie, "integrate_wave", integrate)
    rec["confirm"] = set()

    async def falsify(st_, caps, models, efforts, **kw):
        # The falsifier's worker run: samples one probe per item on the base.
        rec["falsified"].append((kw["sha"], kw["base_claim"],
                                 dict(kw["names"])))
        for i, name in kw["names"].items():
            kw["progress"]["items"][str(i)] = {
                "confirmed": name.removeprefix("base-") in rec["confirm"],
                "samples": []}
        return {"enabled": True}
    monkeypatch.setattr(leerie, "_falsify_items", falsify)
    return rec


def _settle_with(rec, absent: set[str]):
    """The real settle's state writes for a `complete` subtask: its status,
    and `check_symptom_evidence`'s finding for a fix subtask whose
    implementer reported the symptom absent."""
    async def settle(sid, _ld, _caps, st, *a, **k):
        rec["settled"].append(sid)
        st.data["subtask_status"][sid] = "complete"
        if sid in absent:
            st.data.setdefault("symptom_findings", {})[sid] = [_ABSENT]
        st.save()
        return {"status": "complete", "intent": "x", "criteria_results": []}
    return settle


def _run(leerie, tmp_path, st):
    return asyncio.run(leerie.phase_execute(
        tmp_path, st, dict(leerie.DEFAULT_CAPS), {}, {}))


def test_every_fix_absent_ends_the_run_as_no_work_before_the_next_wave(
        leerie, tmp_path, monkeypatch, harness):
    st = _st(leerie, tmp_path, [["bugfix-001", "bugfix-002"], ["test-003"]],
             {"bugfix-001", "bugfix-002"})
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001", "bugfix-002"}))

    ended = _run(leerie, tmp_path, st)

    assert ended is True
    # The test subtask of the absent fix never ran.
    assert sorted(harness["settled"]) == ["bugfix-001", "bugfix-002"]
    assert st.data["completed_waves"] == 1
    assert st.data["outcome"] == "no_work"
    assert st.data["no_work_required"] is True
    assert st.data["outcome_reasons"] == []
    assert leerie._run_has_nothing_to_push(st.data)
    assert list(st.data["no_work_reasons"]) == [
        "<every fix found absent on the base>"]
    assert "bugfix-001, bugfix-002" in st.data["no_work_reasons"][
        "<every fix found absent on the base>"]
    # The plan record survives (post-execution shape).
    assert st.data["subtask_status"] == {"bugfix-001": "complete",
                                         "bugfix-002": "complete"}
    # The claims went through the base falsifier, on the run's base.
    assert harness["falsified"] == [
        (_BASE, True, {0: "base-bugfix-001", 1: "base-bugfix-002"})]
    assert st.data["symptom_absence"] == {
        "bugfix-001": {"falsifier": {"confirmed": False, "samples": []}},
        "bugfix-002": {"falsifier": {"confirmed": False, "samples": []}}}
    # Worktrees cleaned (no branch deleted), only after the terminal state
    # (DESIGN §6 *Removing a finished run's trees never holds back its
    # outcome*).
    assert ("cleanup.sh", "--run-id", "run-now") in harness["scripts"]
    assert harness["at_cleanup"] == {"finished_at": st.data["finished_at"],
                                     "outcome": "no_work"}
    assert "finalize.sh" not in [s[0] for s in harness["scripts"]]


def test_a_fix_the_falsifier_shows_unmet_on_the_base_keeps_the_run_going(
        leerie, tmp_path, monkeypatch, harness):
    st = _st(leerie, tmp_path, [["bugfix-001", "bugfix-002"], ["test-003"]],
             {"bugfix-001", "bugfix-002"})
    harness["confirm"] = {"bugfix-002"}
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001", "bugfix-002"}))

    assert _run(leerie, tmp_path, st) is False
    assert sorted(harness["settled"]) == ["bugfix-001", "bugfix-002",
                                          "test-003"]
    assert st.data["completed_waves"] == 2
    assert "outcome" not in st.data and "no_work_required" not in st.data
    # Decided once, cached: the wave-end check after the loop does not
    # sample again.
    assert len(harness["falsified"]) == 1
    assert st.data["symptom_absence"]["bugfix-002"]["falsifier"][
        "confirmed"] is True


def test_a_planning_falsifier_on_the_same_base_is_not_sampled_again(
        leerie, tmp_path, monkeypatch, harness):
    st = _st(leerie, tmp_path, [["bugfix-001"], ["test-003"]], {"bugfix-001"},
             satisfied_probe_cache={"bugfix-001": {
                 "satisfied": True, "base_sha": _BASE,
                 "falsifier": {"confirmed": True, "samples": ["s"]}}})
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001"}))

    assert _run(leerie, tmp_path, st) is False
    assert harness["falsified"] == []
    assert "test-003" in harness["settled"]
    assert "no_work_required" not in st.data


@pytest.mark.parametrize("acceptance", [
    # Valid sets that failed on the run's own start (validity base == HEAD):
    # executed evidence the symptom is there, whatever the implementer read.
    {"sets": [{"index": 1, "defect_files": ["t/defect.test"]}],
     "validity_base": "HEAD-SHA"},
    # Nothing written: no evidence either way.
    {},
])
def test_held_out_sets_without_no_work_evidence_keep_the_run_going(
        leerie, tmp_path, monkeypatch, harness, acceptance):
    st = _st(leerie, tmp_path, [["bugfix-001"], ["test-003"]], {"bugfix-001"},
             acceptance=acceptance, planning_worktree=str(tmp_path))
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001"}))
    monkeypatch.setattr(leerie, "_ensure_planning_worktree", mock.AsyncMock())
    monkeypatch.setattr(leerie, "_branch_head_sha",
                        mock.AsyncMock(return_value="HEAD-SHA"))

    assert _run(leerie, tmp_path, st) is False
    assert harness["settled"] == ["bugfix-001", "test-003"]
    assert "no_work_required" not in st.data


def test_an_unconverged_end_before_the_remaining_waves_is_finished_not_incomplete(
        leerie, tmp_path, monkeypatch, harness):
    """A non-fix subtask that settled `unconverged` keeps the outcome
    honest (`unconverged`, no `no_work_required`), and the run is still
    finished: `leerie list` reads it `done`, never the auto-resumable
    `incomplete` a death mid-wave reads as."""
    st = _st(leerie, tmp_path, [["bugfix-001", "test-002"], ["test-003"]],
             {"bugfix-001"})
    absent_settle = _settle_with(harness, {"bugfix-001"})

    async def settle(sid, ld, caps, st_, *a, **k):
        if sid != "test-002":
            return await absent_settle(sid, ld, caps, st_, *a, **k)
        harness["settled"].append(sid)
        st_.data["subtask_status"][sid] = "unconverged"
        st_.save()
        return {"status": "unconverged", "blocker": "x"}
    monkeypatch.setattr(leerie, "_settle_subtask", settle)

    assert _run(leerie, tmp_path, st) is True
    assert "test-003" not in harness["settled"]
    assert st.data["outcome"] == "unconverged"
    assert st.data["no_work_required"] is False
    assert st.data["completed_waves"] == 1 and len(st.data["waves"]) == 2
    assert leerie._run_has_nothing_to_push(st.data)
    run_json = leerie._read_run_json_sidecar(st.run_dir / "run.json")
    assert run_json and run_json.get("finished_at")
    assert leerie._derive_run_status(run_json, st.data) == "done"


def test_a_decision_to_go_on_is_made_once_across_the_remaining_waves(
        leerie, tmp_path, monkeypatch, harness):
    """Nothing the check reads changes between waves: the held-out sets
    and the falsifier run once, not again before every remaining wave."""
    st = _st(leerie, tmp_path,
             [["bugfix-001"], ["test-002"], ["test-003"], ["test-004"]],
             {"bugfix-001"}, acceptance={"sets": [{"index": 1}]})
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001"}))
    head_runs = []

    async def results_on_head(st_, caps):
        # Unmeasured: infrastructure, no verdict either way.
        head_runs.append(1)
        return [{"index": 1, "passed": False, "unmeasured": True}]
    monkeypatch.setattr(leerie, "_acceptance_results_on_head",
                        results_on_head)

    assert _run(leerie, tmp_path, st) is False
    assert harness["settled"] == ["bugfix-001", "test-002", "test-003",
                                  "test-004"]
    assert len(head_runs) == 1
    assert len(harness["falsified"]) == 1
    assert st.data["symptom_absence"]["bugfix-001"]["proceeded"] == (
        "the held-out sets do not show it gone on HEAD")
    assert "no_work_required" not in st.data


def test_one_fix_of_three_absent_is_not_every_fix(
        leerie, tmp_path, monkeypatch, harness):
    """The issue's own run: one of three fix subtasks reported the symptom
    absent (and the others did not), so the run is not decided by it."""
    waves = [["bugfix-001"], ["bugfix-002"], ["bugfix-003"], ["test-004"]]
    st = _st(leerie, tmp_path, waves,
             {"bugfix-001", "bugfix-002", "bugfix-003"})
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_with(harness, {"bugfix-001"}))

    assert _run(leerie, tmp_path, st) is False
    assert harness["settled"] == ["bugfix-001", "bugfix-002", "bugfix-003",
                                  "test-004"]
    assert harness["falsified"] == []
    assert "no_work_required" not in st.data


def test_a_plan_with_no_fix_subtask_is_never_decided_by_it(
        leerie, tmp_path, monkeypatch, harness):
    st = _st(leerie, tmp_path, [["feat-001"], ["test-002"]], set())
    monkeypatch.setattr(leerie, "_settle_subtask", _settle_with(harness, set()))

    assert _run(leerie, tmp_path, st) is False
    assert harness["settled"] == ["feat-001", "test-002"]


def test_a_resume_past_the_last_fix_wave_decides_before_the_next(
        leerie, tmp_path, monkeypatch, harness):
    st = _st(leerie, tmp_path, [["bugfix-001"], ["test-002"]], {"bugfix-001"},
             completed_waves=1, subtask_status={"bugfix-001": "complete"},
             symptom_findings={"bugfix-001": [_ABSENT]})
    monkeypatch.setattr(leerie, "_settle_subtask", _settle_with(harness, set()))

    assert _run(leerie, tmp_path, st) is True
    assert harness["settled"] == []
    assert st.data["outcome"] == "no_work"


@pytest.mark.parametrize("ended", [True, False])
def test_run_phases_stops_after_a_no_work_end_of_execution(
        leerie, monkeypatch, run_dirs, ended):  # noqa: F811
    """`_run_phases` driven past planning (every checkpoint seeded): when
    `phase_execute` reports the run ended as no work, neither the delivery
    stage nor finalize runs; when it does not, both do."""
    calls: dict = {}
    _stub_common(leerie, monkeypatch, calls)

    async def execute(*a, **kw):
        calls["phase_execute"] = calls.get("phase_execute", 0) + 1
        return ended
    monkeypatch.setattr(leerie, "phase_execute", execute)

    async def final_conformance(*a, **kw):
        calls["_run_final_conformance"] = calls.get(
            "_run_final_conformance", 0) + 1
    monkeypatch.setattr(leerie, "_run_final_conformance", final_conformance)

    async def finalize(*a, **kw):
        calls["phase_finalize"] = calls.get("phase_finalize", 0) + 1
    monkeypatch.setattr(leerie, "phase_finalize", finalize)

    st = _make_state(leerie, run_dirs, _seeded())
    _root, _run_id, run_dir = run_dirs
    asyncio.run(leerie._run_phases(
        _args(no_push=True, no_verify=True, pr_template=None),
        _caps(leerie), run_dir, st, "codebase", "normal", MODELS, EFFORTS))

    assert calls["phase_execute"] == 1
    want = 0 if ended else 1
    assert calls.get("_run_final_conformance", 0) == want
    assert calls.get("phase_finalize", 0) == want


# --- the shared held-out predicate, at planning time too ----------------------

def test_every_fix_dropped_and_every_set_fixed_by_execution_ends_planning(
        leerie, tmp_path, monkeypatch):
    """Before: `_acceptance_passes_on_head` is False when no set is valid,
    so a plan whose every fix the probe dropped went on to ship its test
    subtasks although the runner showed every defect case passing."""
    st = _st(leerie, tmp_path, [["test-002"]], set())
    finished = []
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st_, m, **k: finished.append(m))
    plans = [{"domain": "bug-fixing", "subtasks": [{"id": "test-002"}]}]
    got = asyncio.run(leerie._finish_if_every_fix_already_on_head(
        st, dict(leerie.DEFAULT_CAPS), {"bugfix-001"}, plans))
    assert got is True
    assert finished == [{"<every fix already on HEAD>": (
        "every subtask fixing the reported symptom was dropped as already "
        "satisfied, and the held-out acceptance sets show no work on HEAD")}]


@pytest.mark.parametrize("acceptance,passes,want", [
    (_FIXED_BY_EXECUTION, False, True),
    # One set discarded for another reason: not every set is fixed.
    ({"sets": [], "written": 2, "discarded": [
        {"index": 1, "reason": "fixed_on_head_by_execution"},
        {"index": 2, "reason": "no defect file fails on the validity base"}]},
     False, False),
    ({}, False, False),
    ({"sets": [{"index": 1}]}, True, True),
    ({"sets": [{"index": 1}]}, False, False),
])
def test_held_out_shows_no_work_on_head(leerie, tmp_path, monkeypatch,
                                        acceptance, passes, want):
    st = _st(leerie, tmp_path, [["x"]], set(), acceptance=acceptance)

    async def fake(st_, caps):
        return passes
    monkeypatch.setattr(leerie, "_acceptance_passes_on_head", fake)
    assert asyncio.run(leerie._held_out_shows_no_work_on_head(
        st, dict(leerie.DEFAULT_CAPS))) is want


def _settle_reporting(leerie, rec, outcome: str):
    """The real settle's `complete` path for a fix subtask: the implementer's
    `symptom_evidence` goes through the REAL `check_symptom_evidence`, and its
    findings are persisted the way `_settle_subtask` persists them (non-empty
    findings stored under the sid, otherwise the sid's entry cleared)."""
    async def settle(sid, _ld, _caps, st, *a, **k):
        rec["settled"].append(sid)
        st.data["subtask_status"][sid] = "complete"
        subtask = st.data["plan_snapshot"]["subtasks"][sid]
        res = {"status": "complete", "intent": "x", "criteria_results": [],
               "symptom_evidence": {
                   "outcome": outcome,
                   "how": "read the handler", "observed": "x",
                   "not_reproduced_reason": "y",
                   "not_attempted_reason": "confirmed by reading the code"}}
        findings = leerie.check_symptom_evidence(
            res, sid, bool(subtask.get("fixes_reported_symptom")))
        if findings:
            st.data.setdefault("symptom_findings", {})[sid] = findings
        else:
            st.data.get("symptom_findings", {}).pop(sid, None)
        st.save()
        return res
    return settle


@pytest.mark.parametrize("outcome, ends_as_no_work", [
    # #679: the implementer never ran the base — it confirmed the defect by
    # reading the code. Nothing is known about the symptom's absence, so the
    # run must go on through every wave, and the falsifier is never asked.
    ("not_attempted", False),
    # The control, on the same plan: it ran the base and the symptom did
    # not happen — the no-work exit's own evidence.
    ("did_not_reproduce", True),
])
def test_only_a_base_that_was_run_can_end_the_run_as_no_work(
        leerie, tmp_path, monkeypatch, harness, outcome, ends_as_no_work):
    st = _st(leerie, tmp_path, [["bugfix-001", "bugfix-002"], ["test-003"]],
             {"bugfix-001", "bugfix-002"})
    monkeypatch.setattr(leerie, "_settle_subtask",
                        _settle_reporting(leerie, harness, outcome))

    assert _run(leerie, tmp_path, st) is ends_as_no_work
    fix_ids, absent = leerie._symptom_absent_fix_ids(st)
    assert fix_ids == {"bugfix-001", "bugfix-002"}
    if ends_as_no_work:
        assert absent == fix_ids
        assert st.data["outcome"] == "no_work"
        assert sorted(harness["settled"]) == ["bugfix-001", "bugfix-002"]
        assert len(harness["falsified"]) == 1
    else:
        assert absent == set()
        assert "outcome" not in st.data and "no_work_required" not in st.data
        assert sorted(harness["settled"]) == ["bugfix-001", "bugfix-002",
                                              "test-003"]
        assert st.data["completed_waves"] == 2
        assert harness["falsified"] == []
        # Recorded as its own finding, not as a stale one.
        for sid in ("bugfix-001", "bugfix-002"):
            [finding] = st.data["symptom_findings"][sid]
            assert finding.startswith("SYMPTOM_NOT_ATTEMPTED:")
            assert finding.endswith(": confirmed by reading the code")
