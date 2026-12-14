"""run.json carries the run's identity before the first worker runs.

`_finish_no_work_run` writes only `{finished_at, no_push, no_verify}` to
run.json (merged on top of what is there — `tests/test_no_work_finish.py`),
and a run can end that way from `phase_classify` or
`phase_classification_gate` (DESIGN §8 *Reaching the cleared-but-empty state
from classification*). So the identity — `run_id`, each repository's run
`branch`, `working_branch`, `pr_base_branch`, `started_at`, `task`,
`task_sha256` — must already be on disk when the first worker is called, or
the launcher's auto-finalize scan reads a finished no-work run as one that
died before classifying.

Pinned by running the fresh branch of `_run_phases` to that first worker and
reading run.json there, not by reading `_run_phases`' source: the source pins
this file used to hold went red when the run-start wiring moved per
repository (#735) while the behaviour stood, and would have stayed green had
the call moved after `phase_classify` under the same text.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import init_git_repo, per_repo, run_git_repo_first
from tests.test_resume_planning_reentry import (
    _args, _caps, _stub_common, _StopAtExecute)

RUN_ID = "identity-001"
CHECKOUT_BRANCH = "feature-x"   # not a default name: a fallback can't match it


class _FirstWorker(Exception):
    """Raised by the stubbed `phase_classify`, the run's first worker."""


def _checkout(tmp_path: Path) -> Path:
    repo = init_git_repo(tmp_path / "repo")
    run_git_repo_first(repo, "checkout", "-q", "-b", CHECKOUT_BRANCH)
    return repo


def drive_fresh_run_to_first_worker(leerie, monkeypatch, tmp_path: Path, *,
                                    task: str = "a task",
                                    **arg_overrides) -> SimpleNamespace:
    """Run the fresh branch of `_run_phases` over a checkout on
    `CHECKOUT_BRANCH` until `phase_classify` is called. Returns the state and
    run.json as they stood at that call."""
    repo = _checkout(tmp_path)
    leerie_root = repo / ".leerie"
    (leerie_root / "runs" / RUN_ID / "subtasks").mkdir(parents=True)
    st = leerie.State(leerie_root, RUN_ID, repo_root=repo)
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    # preflight's CLI version check shells out to a `claude` CI lacks.
    monkeypatch.setattr(leerie, "_check_claude_cli_version",
                        lambda *a, **k: None)
    seen: dict = {}

    async def _first_worker(*_a, **_k):
        sidecar = st.run_dir / "run.json"
        seen["run_json"] = (json.loads(sidecar.read_text())
                            if sidecar.exists() else None)
        seen["started_at"] = st.data.get("started_at")
        raise _FirstWorker()

    monkeypatch.setattr(leerie, "phase_classify", _first_worker)
    models = {w: leerie.MODEL_DEFAULT for w in leerie.WORKER_TYPES}
    try:
        with pytest.raises(_FirstWorker):
            asyncio.run(leerie._run_phases(
                _args(resume=False, task=task, **arg_overrides),
                _caps(leerie), leerie_root, st, "both", "quiet", models, {}))
    finally:
        st.release_lock()
    return SimpleNamespace(st=st, run_json=seen["run_json"],
                           started_at=seen["started_at"])


def test_run_json_carries_the_whole_identity_at_the_first_worker(
        leerie, monkeypatch, tmp_path):
    run = drive_fresh_run_to_first_worker(
        leerie, monkeypatch, tmp_path, task="fix the timeout")
    alias = os.environ["LEERIE_REPO_ALIAS"]
    rj = run.run_json
    assert rj is not None, "no run.json when the first worker was called"
    assert rj["run_id"] == RUN_ID
    assert rj["repos"][alias]["branch"] == f"leerie/runs/{RUN_ID}"
    assert rj["working_branch"] == CHECKOUT_BRANCH
    assert rj["pr_base_branch"] == CHECKOUT_BRANCH
    assert rj["started_at"] == run.started_at and rj["started_at"]
    assert rj["task"] == "fix the timeout"
    assert rj["task_sha256"] == leerie._task_fingerprint("fix the timeout")
    # Nothing delivered yet, and no terminal field written early.
    assert rj["repos"][alias]["pushed_at"] is None
    assert "finished_at" not in rj


def test_a_resume_that_re_enters_classification_keeps_its_run_json(
        leerie, monkeypatch, tmp_path):
    """A resumed run already has run.json from its first invocation: it is not
    rewritten, and working_branch is not re-derived from the checkout as it is
    now."""
    leerie_root = tmp_path / ".leerie"
    run_dir = leerie_root / "runs" / RUN_ID
    (run_dir / "subtasks").mkdir(parents=True)
    calls: dict = {}
    _stub_common(leerie, monkeypatch, calls)
    st = leerie.State(leerie_root, RUN_ID)
    st.data = {"task": "a task", "worker_count": 1,
               "current_phase": "phase 1: classify",
               "started_at": "2026-11-01T00:00:00Z",
               **per_repo(working_branch="first-branch",
                          pr_base_branch="first-branch")}
    st.save()
    (run_dir / "run.json").write_text(json.dumps(
        {"run_id": RUN_ID, "working_branch": "first-branch",
         "started_at": "2026-11-01T00:00:00Z", "task": "a task"}))
    before = (run_dir / "run.json").read_text()
    try:
        with pytest.raises(_StopAtExecute):
            asyncio.run(leerie._run_phases(
                _args(), _caps(leerie), run_dir, st, "codebase", "normal",
                {w: "sonnet" for w in leerie.WORKER_TYPES}, {}))
    finally:
        st.release_lock()
    # Anti-vacuity: the resume did pass through classification.
    assert calls.get("phase_classify") == 1
    assert (run_dir / "run.json").read_text() == before
    assert st.repo_get("working_branch") == "first-branch"
