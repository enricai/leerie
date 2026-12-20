"""Every point that reads `judgment_check_rounds` spends exactly that many
rounds (DESIGN §13: caps are real counters; enforcement issue #1198).

The cap is read at many points in `orchestrator/leerie.py`, and a point that
silently ignored it (a hard-coded count, a read of the default instead of the
run's value) would pass every test that drives it at the default of 3. So each
point is driven here at a NON-default value, `ROUNDS = 2`, through the real
consumer, and the test asserts the exact number of worker calls it makes and
what it does once the rounds are spent. Only the worker (`claude_p`, or the
narrowest seam the point calls) is stubbed.

Shape of a driver:

* a `_run_checked_loop` consumer: the worker raises `WorkerError` on every
  call. The loop spends one round per crash and keeps going, so the call
  count is the cap. (A worker repeating one wrong answer would not do: the
  loop's oscillation guard stops on the second identical issue set, whatever
  the cap.) Where a crash cannot spend a round (the integrator raises out of
  its loop on one), the check answers a new issue every round instead.
* a point with its own loop: the answer that loop re-asks on, on every round.

The rule is derived, not listed: `test_every_reader_of_the_cap_has_a_driver`
finds every function in `leerie.py` that subscripts the cap (read or written)
or `.get`s it from anything but `DEFAULT_CAPS`, and requires `DRIVERS` to hold
exactly those names. A read in a nested function counts against the
INNERMOST enclosing `def` (so `_respawn_reconciler`, not `phase_reconcile`;
`_draw`, not `_settle_intent_question`) — the innermost def is the unit that
owns the loop, and a new nested consumer cannot hide behind a parent that
already has a driver. A new consumer fails that test until it gets a driver.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.conftest import fake_claude_on_path, judge_checkout_in_place

ROUNDS = 2
CAP = "judgment_check_rounds"
LEERIE_PY = (Path(__file__).resolve().parent.parent / "orchestrator"
             / "leerie.py")


def _caps(leerie, **over: object) -> dict:
    assert leerie.DEFAULT_CAPS[CAP] != ROUNDS, (
        "the drivers must run at a value the default cannot pass by "
        "coincidence")
    return {**leerie.DEFAULT_CAPS, CAP: ROUNDS, **over}


def _crashing(leerie, monkeypatch, calls: list[str],
              answers: dict[str, Callable[[dict], object]] | None = None
              ) -> None:
    """`claude_p` raising `WorkerError` on every call, recording each call's
    `schema_key`; a key in `answers` is answered instead (not recorded)."""
    answers = answers or {}

    async def fake(*_a: object, **kw: object) -> object:
        key = str(kw.get("schema_key"))
        if key in answers:
            return answers[key](kw)
        calls.append(key)
        raise leerie.WorkerError("boom")

    monkeypatch.setattr(leerie, "claude_p", fake)


def _new_issue_every_call(leerie, monkeypatch, name: str) -> None:
    """`name` (a check the consumer looks up at call time) answering an
    issue never seen before on every call, so neither a clean round nor the
    oscillation guard can end the loop before its rounds are spent."""
    seen = [0]

    def check(*_a: object, **_k: object) -> list[str]:
        seen[0] += 1
        return [f"SYNTHETIC_ISSUE_{seen[0]}: subject {seen[0]}"]

    monkeypatch.setattr(leerie, name, check)


def _run(coro: object) -> object:
    return asyncio.run(coro)


# ===========================================================================
# Drivers, one per reader
# ===========================================================================

def _drive_resend_repo_mismatches(leerie, monkeypatch, tmp_path, request):
    sent: list[list[str]] = []

    async def once(feedback: list[str]) -> dict:
        sent.append(list(feedback))
        return {"repo_mismatches": [
            f"RESULT_REPO_MISMATCH: entry {len(sent)} names another repo"]}

    out = _run(leerie._resend_repo_mismatches(once, _caps(leerie), "x"))
    assert len(sent) == ROUNDS
    assert sent[0] == [] and all(sent[1:])
    assert out["repo_mismatches"][0].startswith(
        "RESULT_REPO_MISMATCH: entry 2")


def _drive_ci_toolchain_settle(leerie, monkeypatch, tmp_path, request):
    # Every answer read is held to the toolchain rule; a refused tool is
    # asked about again until `ROUNDS` answers were read in all.
    seen = [0]

    async def evidence(*_a: object, **_k: object) -> None:
        return None

    def problems(*_a: object, **_k: object) -> dict[str, str]:
        seen[0] += 1
        return {"toolx": f"refused {seen[0]}"}
    monkeypatch.setattr(leerie, "_ci_toolchain_evidence", evidence)
    monkeypatch.setattr(leerie, "_ci_toolchain_problems", problems)
    check = {"id": "c", "command": "toolx", "source": {"file": "f",
                                                       "job": "j"},
             "toolchain": [{"tool": "toolx", "version": "1",
                            "source": "setup_step"}]}
    sent: list[list[str]] = []

    async def once(feedback: list[str]) -> dict:
        sent.append(list(feedback))
        return {"checks": [dict(check)]}

    res = {"checks": [dict(check)]}
    _run(leerie._ci_toolchain_settle(object(), _caps(leerie), res, tmp_path,
                                     once))
    assert seen[0] == ROUNDS
    assert len(sent) == ROUNDS - 1 and all(sent)
    assert res["checks"][0]["toolchain_refused"] == [
        {"tool": "toolx", "why": f"refused {ROUNDS}"}]


def _drive_recursive_decompose(leerie, monkeypatch, tmp_path, request):
    from tests.test_subtask_repo_field import _SplitState, _sub
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    splits: list[str] = []

    async def fake(*_a: object, schema_key: str, sid: str = "",
                   user_prompt: str = "", **_kw: object) -> dict:
        if schema_key == "fit_judge":
            return {"score": 0.1}
        splits.append(user_prompt)
        # A child in the other repository, every round.
        return {"children": [_sub("c-1", "svc-a")]}

    monkeypatch.setattr(leerie, "claude_p", fake)
    parent = _sub("bugfix-001", "svc-b")
    leaves = _run(leerie._recursive_decompose(
        parent, 0, _SplitState(tmp_path), _caps(leerie), {}, {}, tmp_path))
    assert len(splits) == ROUNDS
    assert [leaf["id"] for leaf in leaves] == ["bugfix-001"]


def _blt_state(leerie, tmp_path: Path, repo: Path):
    from tests.test_blt_discovery import _state
    return _state(leerie, tmp_path, repo)


def _drive_discover_blt(leerie, monkeypatch, tmp_path, request):
    monkeypatch.setattr(leerie, "_DISCOVERED_BLTS", {})
    repo = tmp_path / "repo"
    repo.mkdir()
    st = _blt_state(leerie, tmp_path, repo)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    _run(leerie._discover_blt(st, _caps(leerie), {}, {}, repo, []))
    assert calls == ["blt_discovery"] * ROUNDS
    assert st.data["provision"]["blt"] == {"build": "", "lint": "",
                                           "test": ""}


def _drive_discover_tools(leerie, monkeypatch, tmp_path, request):
    from tests.test_tool_discovery import _make_state, _registry
    monkeypatch.setenv("MISE_GLOBAL_CONFIG_FILE", "x")
    monkeypatch.delenv("MISE_GLOBAL_CONFIG_FILE")
    st = _make_state(leerie, tmp_path)
    monkeypatch.setattr(leerie, "_mise_registry_names", _registry)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    _run(leerie._discover_tools(st, _caps(leerie), {}, {}))
    assert calls == ["tool_discovery"] * ROUNDS
    assert st.data["provision"]["tools"] == []


def _drive_phase_classify(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_classify_satisfied_or_preserve import (
        EFFORTS, MODELS, _minimal_state)
    st = _minimal_state(leerie, tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    with pytest.raises(SystemExit):
        _run(leerie.phase_classify(
            "task", st, _caps(leerie, forbidden_command_samples=0), False,
            MODELS, EFFORTS))
    assert calls == ["classifier"] * ROUNDS


def _drive_phase_classification_gate(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_classification_gate import (
        EFFORTS, MODELS, _minimal_state)
    st = _minimal_state(leerie, tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)

    async def no_reclassify(*_a: object, **_k: object) -> None:
        pytest.fail("a crashed judge round re-classifies nothing")

    monkeypatch.setattr(leerie, "phase_classify", no_reclassify)
    kept = _run(leerie.phase_classification_gate(
        "task", st, _caps(leerie), False, MODELS, EFFORTS))
    assert calls == ["classification_judge"] * ROUNDS
    assert kept is False
    assert st.data["categories"] == ["documentation"]


def _drive_detect_base_recipe(leerie, monkeypatch, tmp_path, request):
    repo = tmp_path / "repo"
    repo.mkdir()  # no lockfile: the table abstains, the worker is asked
    st = _blt_state(leerie, tmp_path, repo)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    with pytest.raises(SystemExit):
        _run(leerie._detect_base_recipe(repo, st, _caps(leerie), {}, {}))
    assert calls == ["provision"] * ROUNDS


def _drive_phase_provision_gate(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_provision_gate import (
        EFFORTS, MODELS, _PUSH, _push_failure, _table_state)
    st = _table_state(leerie, tmp_path, [_PUSH])
    judged: list[int] = []
    asks: list[str] = []

    async def judge(**_kw: object) -> dict:
        judged.append(1)
        # A new failure every round, so no early repeat stop.
        return {"recipe_reviewed": True, "recipe_failures": [{
            **_push_failure(1),
            "command": f"pnpm run db:push --try {len(judged)}"}],
            "rationale": "x"}

    async def rediscover(st_, caps, models, efforts, repo_root, recipe,
                         feedback=""):
        asks.append(feedback)
        st_.data["provision"]["blt_install"] = [_PUSH]
        return [_PUSH]

    monkeypatch.setattr(leerie, "claude_p", judge)
    monkeypatch.setattr(leerie, "_discover_blt", rediscover)
    with pytest.raises(SystemExit):
        _run(leerie.phase_provision_gate(
            tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert len(judged) == ROUNDS
    assert len(asks) == ROUNDS - 1
    assert "gate" not in st.data["provision"]


def _drive_phase_artifact_registry(leerie, monkeypatch, tmp_path, request):
    from tests.test_artifact_registry import _EFFORTS, _MODELS, _make_state
    st = _make_state(leerie, tmp_path / "run")
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    out = _run(leerie.phase_artifact_registry(
        "task", st, _caps(leerie, max_total_workers=999), _MODELS, _EFFORTS))
    assert calls == ["artifact_registry"] * ROUNDS
    assert out == []


def _drive_phase_defect_scope_audit(leerie, monkeypatch, tmp_path, request):
    from tests.test_defect_scope_audit import EFFORTS, MODELS, _state
    st = _state(leerie, tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    scope = _run(leerie.phase_defect_scope_audit(
        "fix the bug", st, _caps(leerie), MODELS, EFFORTS))
    assert calls == ["defect_scope_auditor"] * ROUNDS
    assert scope == {"applicable": False}


def _reconcile_state(leerie, tmp_path: Path):
    leerie_root = tmp_path / ".leerie"
    run_id = "test-judgment-rounds-reconcile"
    (leerie_root / "runs" / run_id).mkdir(parents=True)
    st = leerie.State(leerie_root, run_id, repo_root=tmp_path)
    st.data = {"task": "t", "worker_count": 0}
    st.save()
    return st


def _unresolved_plans() -> list[dict]:
    def sub(sid: str, provides: list[str], requires: list[str]) -> dict:
        return {"id": sid, "title": sid, "intent": sid,
                "success_criteria_seed": sid, "size": "small",
                "files_likely_touched": [f"{sid}.py"], "depends_on": [],
                "provides": provides,
                "requires": [{"tag": t, "extent": "in_plan"}
                             for t in requires]}
    return [{"domain": "feature-implementation", "status": "ready",
             "subtasks": [sub("feat-001", ["thing-ready"], [])]},
            {"domain": "testing", "status": "ready",
             "subtasks": [sub("test-001", [], ["thing-done"])]}]


def _recon_output(files: list[str], size: str) -> dict:
    return {"renames": [{"sid": "test-001", "from": "thing-done",
                         "to": "thing-ready"}],
            "tag_ops": [], "added_requires": [], "dependency_edges": [],
            "merged_subtasks": [],
            "added_subtasks": [{
                "id": "feat-100", "title": "added", "intent": "added",
                "success_criteria_seed": "works", "provides": ["extra"],
                "requires": [], "depends_on": [],
                "files_likely_touched": files, "size": size}]}


def _drive_respawn_reconciler(leerie, monkeypatch, tmp_path, request):
    st = _reconcile_state(leerie, tmp_path)
    calls: list[str] = []

    async def fake(**kw: object) -> dict:
        calls.append(str(kw["user_prompt"]))
        if len(calls) == 1:
            # Clean, but its added subtask is oversized: the size gate
            # respawns the reconciler (`_respawn_reconciler`).
            return _recon_output(["feat100.py"], "large")
        # Every retry names a path outside the repository.
        return _recon_output([f"../../outside{len(calls)}.py"], "small")

    monkeypatch.setattr(leerie, "claude_p", fake)
    with pytest.raises(SystemExit):
        _run(leerie.phase_reconcile(
            _unresolved_plans(), "task", st, _caps(leerie),
            {"reconciler": "sonnet"}, {"reconciler": "medium"}))
    assert len(calls) == 1 + ROUNDS
    assert "OFF_REPO_PATH" in calls[-1]


def _drive_phase_reconcile(leerie, monkeypatch, tmp_path, request):
    st = _reconcile_state(leerie, tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    with pytest.raises(SystemExit):
        _run(leerie.phase_reconcile(
            _unresolved_plans(), "task", st, _caps(leerie),
            {"reconciler": "sonnet"}, {"reconciler": "medium"}))
    assert calls == ["reconciler"] * ROUNDS


def _drive_phase_adherence_gate(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_adherence_gate import (
        EFFORTS, MODELS, _minimal_state, _plan, _prescribed, _subtask)
    st = _minimal_state(leerie, tmp_path)
    st.data["prescribed_procedure"] = _prescribed(["make synthetic"])
    plans = [_plan("feature-implementation",
                   _subtask("feat-001", runs_commands=["make synthetic"]))]
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)

    async def no_replan(*_a: object, **_k: object) -> None:
        pytest.fail("a crashed judge round re-plans nothing")

    monkeypatch.setattr(leerie, "phase_plan", no_replan)
    out = _run(leerie.phase_adherence_gate(
        plans, "task", st, _caps(leerie), MODELS, EFFORTS))
    assert calls == ["adherence_judge"] * ROUNDS
    assert out == plans


def _drive_phase_planning_coverage_gate(leerie, monkeypatch, tmp_path,
                                        request):
    from tests.test_defect_scope_audit import EFFORTS, MODELS, _state
    from tests.test_item_accounting import _plan, _sub
    items = [{"item": f"requirement {n}"} for n in range(5)]
    st = _state(leerie, tmp_path, required_items=items,
                categories=["bug-fixing", "testing"])

    def gap(k: int) -> list[dict]:
        """Both domains exclude item `k` as the other's; nobody claims it."""
        return [
            _plan(_sub("bugfix-001", *[(i, "deliverable")
                                       for i in range(5) if i != k]),
                  not_needed=[(k, "other_domain", "testing owns it")]),
            _plan(domain="testing",
                  not_needed=[(k, "other_domain", "bug-fixing owns it")])]

    replans: list[str] = []
    judged: list[str] = []

    async def replan(task, st_, caps, models, efforts,
                     domains=None):
        replans.append(task)
        # A different unclaimed item each re-plan: no repeat stop.
        return gap(1 + len(replans))

    async def passthrough(plans, *_a: object, **_k: object) -> list[dict]:
        return plans

    async def judge(**kw: object) -> dict:
        judged.append(str(kw["schema_key"]))
        return {"task_covered": True, "coverage_gaps": [], "rationale": "r"}

    monkeypatch.setattr(leerie, "claude_p", judge)
    monkeypatch.setattr(leerie, "phase_plan", replan)
    monkeypatch.setattr(leerie, "check_replan_affordable",
                        lambda *_a, **_k: None)
    for name in ("phase_reconcile", "phase_overlap_judge",
                 "phase_adherence_gate"):
        monkeypatch.setattr(leerie, name, passthrough)
    _run(leerie.phase_planning_coverage_gate(
        gap(1), "task", st, _caps(leerie), MODELS, EFFORTS))
    assert len(replans) == ROUNDS - 1
    assert judged == ["task_coverage_judge"]
    assert st.data["item_coverage"]["uncovered"] == [ROUNDS]


def _drive_phase_wiring_gate(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_wiring_gate import EFFORTS, MODELS, _PLANS, _state
    st = _state(leerie, tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    out = _run(leerie.phase_wiring_gate(
        _PLANS, "task", st, _caps(leerie), MODELS, EFFORTS))
    assert calls == ["wiring_judge"] * ROUNDS
    assert out == _PLANS


def _drive_phase_overlap_judge(leerie, monkeypatch, tmp_path, request):
    from tests.test_phase_overlap_judge import _CovSt, _st
    plans = [{"domain": "feature-implementation", "status": "ready",
              "subtasks": [_st("feat-001", ["p1"])]},
             {"domain": "bug-fixing", "status": "ready",
              "subtasks": [_st("bugfix-002", ["p2"])]}]
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    st = _CovSt()
    with pytest.raises(SystemExit):
        _run(leerie.phase_overlap_judge(
            plans, "task", st, _caps(leerie),
            {"plan_overlap_judge": "sonnet"}, {"plan_overlap_judge": None}))
    assert calls == ["plan_overlap_judge"] * ROUNDS
    assert st._worker_count == ROUNDS


class _PayloadState:
    """What a payload-only worker's caller reads of a run's state."""

    def __init__(self, run_dir: Path, data: dict) -> None:
        self.run_dir = run_dir
        self.data = data
        self.workers = 0

    def save(self) -> None:
        pass

    def bump_workers(self, _caps: dict) -> None:
        self.workers += 1


def _drive_run_plan_item_check(leerie, monkeypatch, tmp_path, request):
    from tests.test_intent_resolver import _subtasks
    st = _PayloadState(tmp_path, {"required_items": [
        {"item": "the synthetic behaviour holds"}]})
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    found = _run(leerie._run_plan_item_check(
        st, _subtasks(), _caps(leerie), {}, {}))
    assert calls == ["plan_item_checker"] * ROUNDS
    assert found == []
    assert "boom" in st.data["plan_item_check"]["error"]


def _drive_draw(leerie, monkeypatch, tmp_path, request):
    """`_draw` is `_settle_intent_question`'s one resolver draw."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    work = tmp_path / "work"
    for alias in ("alpha", "beta"):
        (work / alias).mkdir(parents=True)
    st = leerie.State(tmp_path / "state", "r1", repo_root=work)
    request.addfinalizer(st.release_lock)
    st.data = {
        "repos": {a: {"root": str(work / a), "base_sha": "",
                      "working_branch": "main"} for a in ("alpha", "beta")},
        "task": "t", "worker_count": 0, "inspect_dirs": [],
        "intent_questions": {"q": {"question": "is it asked?"}}}
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    q = _run(leerie._settle_intent_question(st, "q", _caps(leerie), {}, {}))
    assert calls == ["intent_resolver"] * ROUNDS
    assert "boom" in q["verdict"]["error"]


def _drive_restatement_links(leerie, monkeypatch, tmp_path, request):
    st = _PayloadState(tmp_path, {})
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls)
    with pytest.raises(leerie.WorkerError):
        _run(leerie._restatement_links(
            st, [], {"row-1": {"where": "a.py"}, "row-2": {"where": "b.py"}},
            _caps(leerie), {}, {}))
    assert calls == ["restatement_judge"] * ROUNDS
    assert st.workers == ROUNDS


# --- integration: one wave, one conflicting subtask ---------------------

def _integration_world(leerie, monkeypatch, tmp_path: Path):
    """A staging repository with one commit, `integrate.sh` reporting a
    conflict, git answered by a stub, and the merge checks passing — the
    harness of tests/test_integrate_wave_judge_gate.py's degrade test."""
    from tests.test_integrate_wave_judge_gate import STAGING_BRANCH, _state
    st = _state(leerie, tmp_path)
    leerie_dir = tmp_path / ".leerie"
    staging = leerie._staging_path(leerie_dir)
    staging.mkdir(parents=True)
    for argv in (["git", "init", "-q", "-b", STAGING_BRANCH],
                 ["git", "config", "user.email", "t@example.com"],
                 ["git", "config", "user.name", "t"]):
        subprocess.run(argv, cwd=str(staging), check=True,
                       capture_output=True)
    (staging / "file.txt").write_text("content\n")
    subprocess.run(["git", "add", "."], cwd=str(staging), check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(staging),
                   check=True, capture_output=True)

    async def conflicting_script(script, sid, run_id, **_kw):
        mock = AsyncMock()
        mock.returncode = 1
        mock.stderr = mock.stdout = ""
        return mock

    async def fake_run_proc(cmd, cwd=None, env=None):
        mock = AsyncMock()
        mock.returncode = 0
        mock.stderr = ""
        if "symbolic-ref" in cmd:
            mock.stdout = f"refs/heads/{STAGING_BRANCH}\n"
        elif "rev-parse" in cmd:
            mock.stdout = "abc123\n"
        elif "show" in cmd:
            mock.stdout = "Merge\n\ndiff\n"
        else:
            mock.stdout = ""
        return mock

    monkeypatch.setattr(leerie, "_run_script", conflicting_script)
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)
    judge_checkout_in_place(leerie, monkeypatch)
    monkeypatch.setattr(leerie, "check_merge_committed",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(leerie, "check_integrator_commit",
                        AsyncMock(return_value=None))
    results = {"feat-001": {"status": "complete", "intent": "add feature",
                            "criteria_results": []}}
    return st, leerie_dir, results


_INTEGRATED = {"status": "resolved", "resolution_summary": "merged",
               "confidence": {"resolution": 9.0, "basis": "clean"}}
_INT_MODELS = {"integrator": "sonnet", "integration_judge": "sonnet"}
_INT_EFFORTS = {"integrator": "low", "integration_judge": "medium"}


def _drive_integration_judge_verdict(leerie, monkeypatch, tmp_path, request):
    st, leerie_dir, results = _integration_world(leerie, monkeypatch,
                                                 tmp_path)
    calls: list[str] = []
    _crashing(leerie, monkeypatch, calls,
              answers={"integrator": lambda _kw: dict(_INTEGRATED)})
    out = _run(leerie.integrate_wave(
        ["feat-001"], results, leerie_dir, _caps(leerie), st, _INT_MODELS,
        _INT_EFFORTS))
    assert calls == ["integration_judge"] * ROUNDS
    assert out == ["feat-001"], "a judge crashed every round keeps the merge"


def _drive_integrate_wave(leerie, monkeypatch, tmp_path, request):
    """The integrator's own loop: a crash ends it at that round
    (`_IntegratorCrash`), so its check answers a new issue every round."""
    st, leerie_dir, results = _integration_world(leerie, monkeypatch,
                                                 tmp_path)
    asked: list[str] = []

    async def fake(**kw: object) -> dict:
        if kw["schema_key"] == "integration_judge":
            return {"merge_reviewed": True, "defects": [], "rationale": "ok"}
        asked.append(str(kw["sid"]))
        return dict(_INTEGRATED)

    monkeypatch.setattr(leerie, "claude_p", fake)
    _new_issue_every_call(leerie, monkeypatch, "check_integrator_output")
    out = _run(leerie.integrate_wave(
        ["feat-001"], results, leerie_dir, _caps(leerie), st, _INT_MODELS,
        _INT_EFFORTS))
    assert asked == ["integrator-feat-001"] * ROUNDS
    assert out == ["feat-001"]


def _drive_integration_repair_round(leerie, monkeypatch, tmp_path, request):
    """A concrete judge finding sends the merge to one repair round, whose
    integrator's check answers a new issue every round; its last answer
    reports a design conflict, so the subtask is backed out."""
    from tests.test_integrate_wave_judge_gate import (
        DROPPED, _no_conflict_tests, _real_merge_staging, _state)
    st = _state(leerie, tmp_path)
    leerie_dir = tmp_path / ".leerie"
    _real_merge_staging(leerie, leerie_dir)
    results = {"feat-001": {"status": "complete"}}
    repairs: list[str] = []

    async def fake(**kw: object) -> dict:
        sid = str(kw["sid"])
        if kw["schema_key"] == "integration_judge":
            return {"merge_reviewed": True, "defects": [DROPPED],
                    "rationale": "found breakage"}
        if sid.startswith("integrator-repair-"):
            repairs.append(sid)
            return {"incoming_subtask": "feat-001",
                    "status": "design-conflict",
                    "diagnosis": "both cannot hold"}
        return dict(_INTEGRATED)

    async def conflicting_script(script, sid, run_id, **_kw):
        mock = AsyncMock()
        mock.returncode = 1
        mock.stderr = mock.stdout = ""
        return mock

    monkeypatch.setattr(leerie, "claude_p", fake)
    monkeypatch.setattr(leerie, "_run_script", conflicting_script)
    monkeypatch.setattr(leerie, "check_merge_committed",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(leerie, "check_integrator_commit",
                        AsyncMock(return_value=None))
    _no_conflict_tests(leerie, monkeypatch)
    _new_issue_every_call(leerie, monkeypatch, "check_integrator_output")
    out = _run(leerie.integrate_wave(
        ["feat-001"], results, leerie_dir, _caps(leerie), st, _INT_MODELS,
        _INT_EFFORTS))
    assert repairs == ["integrator-repair-feat-001"] * ROUNDS
    assert out == []
    assert st.data["integration_gate"]["feat-001"]["outcome"] == "backed_out"


class _ReachedOrchestrate(Exception):
    pass


def _drive_main(leerie, monkeypatch, tmp_path, request):
    """`main()` resolves the cap into the run's caps: the value set in the
    environment is the one every consumer then spends."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", "init"],
                   cwd=repo, check=True)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("LEERIE_STATE_DIR", raising=False)
    fake_claude_on_path(tmp_path, monkeypatch)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    monkeypatch.setenv("LEERIE_JUDGMENT_CHECK_ROUNDS", str(ROUNDS))
    sent: list[int] = []

    async def orchestrate(args, caps, *_a: object, **_k: object) -> None:
        async def once(_feedback: list[str]) -> dict:
            sent.append(1)
            return {"repo_mismatches": [
                f"RESULT_REPO_MISMATCH: entry {len(sent)}"]}

        await leerie._resend_repo_mismatches(once, caps, "x")
        raise _ReachedOrchestrate()

    monkeypatch.setattr(leerie, "_orchestrate", orchestrate)
    monkeypatch.setattr(sys, "argv", ["leerie", "a trivial task",
                                      "--run-id", "judgment-rounds-main"])
    with pytest.raises((_ReachedOrchestrate, SystemExit)):
        leerie.main()
    assert len(sent) == ROUNDS


DRIVERS: dict[str, Callable[..., None]] = {
    "_resend_repo_mismatches": _drive_resend_repo_mismatches,
    "_ci_toolchain_settle": _drive_ci_toolchain_settle,
    "_recursive_decompose": _drive_recursive_decompose,
    "_discover_blt": _drive_discover_blt,
    "_discover_tools": _drive_discover_tools,
    "phase_classify": _drive_phase_classify,
    "phase_classification_gate": _drive_phase_classification_gate,
    "_detect_base_recipe": _drive_detect_base_recipe,
    "phase_provision_gate": _drive_phase_provision_gate,
    "phase_artifact_registry": _drive_phase_artifact_registry,
    "phase_defect_scope_audit": _drive_phase_defect_scope_audit,
    "_respawn_reconciler": _drive_respawn_reconciler,
    "phase_reconcile": _drive_phase_reconcile,
    "phase_adherence_gate": _drive_phase_adherence_gate,
    "phase_planning_coverage_gate": _drive_phase_planning_coverage_gate,
    "phase_wiring_gate": _drive_phase_wiring_gate,
    "phase_overlap_judge": _drive_phase_overlap_judge,
    "_run_plan_item_check": _drive_run_plan_item_check,
    "_draw": _drive_draw,
    "_restatement_links": _drive_restatement_links,
    "_integration_judge_verdict": _drive_integration_judge_verdict,
    "_integration_repair_round": _drive_integration_repair_round,
    "integrate_wave": _drive_integrate_wave,
    "main": _drive_main,
}


@pytest.mark.covers("cap:judgment_check_rounds")
@pytest.mark.parametrize("consumer", sorted(DRIVERS))
def test_the_point_spends_exactly_the_configured_rounds(
        leerie, monkeypatch, tmp_path, request, consumer):
    DRIVERS[consumer](leerie, monkeypatch, tmp_path, request)


# ===========================================================================
# The converse: every reader has a driver
# ===========================================================================

def _is_cap_key(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == CAP


def _is_default_caps(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "DEFAULT_CAPS"


def _reads_cap(node: ast.AST) -> bool:
    """`<x>["judgment_check_rounds"]` (read or written) or
    `<x>.get("judgment_check_rounds", ...)`, for any `<x>` but the module
    default `DEFAULT_CAPS`."""
    if isinstance(node, ast.Subscript):
        return _is_cap_key(node.slice) and not _is_default_caps(node.value)
    return (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get" and bool(node.args)
            and _is_cap_key(node.args[0])
            and not _is_default_caps(node.func.value))


def _cap_readers(tree: ast.AST) -> set[str]:
    """The innermost enclosing `def` of every read of the cap."""
    found: set[str] = set()

    def visit(node: ast.AST, owner: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if _reads_cap(node):
            assert owner is not None, (
                f"line {node.lineno}: the cap is read outside any function")
            found.add(owner)
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(tree, None)
    return found


def test_every_reader_of_the_cap_has_a_driver():
    readers = _cap_readers(ast.parse(LEERIE_PY.read_text()))
    assert len(readers) >= 20, readers  # the rule still finds the readers
    missing = readers - set(DRIVERS)
    stale = set(DRIVERS) - readers
    assert not missing, (
        f"{sorted(missing)} read `{CAP}` but have no driver in DRIVERS: add "
        "one that executes the point at ROUNDS and asserts its worker calls")
    assert not stale, (
        f"{sorted(stale)} no longer read `{CAP}`: drop their drivers")


def test_the_reader_rule_names_the_innermost_def():
    """The converse's own rule, on a synthetic module: a read in a nested
    def counts against the nested def, a default read counts nowhere, and a
    write counts."""
    src = (
        "def outer(caps):\n"
        "    def inner():\n"
        "        return caps['judgment_check_rounds']\n"
        "    return DEFAULT_CAPS['judgment_check_rounds']\n"
        "def getter(c):\n"
        "    return c.get('judgment_check_rounds', 3)\n"
        "def writer(caps):\n"
        "    caps['judgment_check_rounds'] = 2\n"
        "def unrelated(caps):\n"
        "    return DEFAULT_CAPS.get('judgment_check_rounds')\n")
    assert _cap_readers(ast.parse(src)) == {"inner", "getter", "writer"}
