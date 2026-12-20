"""DESIGN §9 *The repository's own merge checks run too*, item 2 (#1363): a
merge check that reads what another job made (an artifact, an attached
workspace, a cache only another job saves, another job's outputs) is never
run, its job not being whole in one tree; each producing job it names must
be in its file and not its own; and the PR lists it under "Not verified by
this run" with what it reads and who makes it — as it does a check refused
for a runner fact leerie does not supply (`needs_ci_runner`).
"""
from __future__ import annotations

import pytest

from tests.test_axis_ci_env import CHECKS, _check, _phase4, env  # noqa: F401
from tests.conftest import run_git_out

WORKFLOW = """\
name: ci
on: [pull_request]
jobs:
  shard:
    runs-on: ubuntu-latest
    steps:
      - run: python3 make_report.py
      - uses: actions/upload-artifact@v4
        with: {name: reports, path: reports/}
  merge:
    needs: shard
    runs-on: ubuntu-latest
    steps:
      - uses: actions/download-artifact@v4
        with: {name: reports, path: reports/}
      - run: python3 merge_reports.py reports
"""
# Green only when the other job's reports are there: run alone, red.
MERGE = """\
import os, sys
d = sys.argv[1]
sys.exit(0 if os.path.isdir(d) and os.listdir(d) else 1)
"""


def _merge_check(inputs=(("shard", "the reports artifact"),), cid="merge"):
    c = _check(cid, ["python3", "merge_reports.py", "reports"], "lint",
               env=())
    c.update({"command": "python3 merge_reports.py reports",
              "shell": ["bash", "-e", "{0}"],
              "source": {"file": ".github/workflows/ci.yml", "job": "merge",
                         "step": "python3 merge_reports.py reports"},
              "other_job_inputs": [{"job": j, "what": w} for j, w in inputs]})
    return c


def _tree(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (tmp_path / "merge_reports.py").write_text(MERGE)
    return tmp_path


def test_a_check_reading_another_jobs_artifact_is_not_selected(
        leerie, tmp_path):
    [rec] = leerie._ci_select([_merge_check()], _tree(tmp_path))
    assert rec["selected"] is False
    assert rec["reason"] == "other_job_inputs"
    assert rec["other_job_inputs"] == [
        {"job": "shard", "what": "the reports artifact"}]


def test_a_check_whose_job_makes_all_it_reads_is_selected(leerie, tmp_path):
    # The converse, and a record from before the field: both run as before.
    old = _merge_check(inputs=())
    del old["other_job_inputs"]
    recs = leerie._ci_select([_merge_check(inputs=()), dict(old, id="old")],
                             _tree(tmp_path))
    assert [(r["selected"], r.get("reason")) for r in recs] == [
        (True, None), (False, "duplicate")]


@pytest.mark.parametrize("job,problem", [
    ("builder", "other job input names job 'builder', which does not "
                "appear in ci.yml"),
    ("merge", "other job input names job 'merge', the check's own"),
])
def test_a_producing_job_is_held_to_its_file(leerie, tmp_path, job, problem):
    c = _merge_check(inputs=((job, "reports"),))
    assert problem in leerie._ci_check_problems(c, _tree(tmp_path))
    [rec] = leerie._ci_select([c], tmp_path)
    # Never run either way; only a job its file holds reaches the PR's list.
    assert (rec["selected"], rec["reason"]) == (False, "provenance")
    assert problem in rec["problems"]
    assert leerie._ci_unrun_lines({"ci_parity": {"checks": [rec]}}) == []


def test_the_pr_lists_a_check_never_run_for_another_jobs_input(
        leerie, tmp_path):
    recs = leerie._ci_select([_merge_check(
        inputs=(("shard", "the reports artifact"),
                ("worker", "the worker's coverage blob")))], _tree(tmp_path))
    # `worker` is not in the file: provenance, not listed.
    assert recs[0]["reason"] == "provenance"
    recs = leerie._ci_select([_merge_check()], tmp_path)
    groups = leerie._pr_not_verified({"ci_parity": {"checks": recs}},
                                     lambda _sid: True)
    assert groups["Regression checks the run could not settle"] == [
        "- [ ] `merge` (`.github/workflows/ci.yml` job `merge`) was not run: "
        "it reads what another job makes — the reports artifact (job "
        "`shard`), so this merge check was not measured here"]


def test_the_pr_lists_a_check_never_run_for_a_runner_fact(leerie):
    rec = {"id": "sha", "selected": False, "reason": "needs_ci_runner",
           "source": {"file": ".github/workflows/ci.yml", "job": "lint"},
           "runner_inputs": [{"name": "RUNNER_TEMP", "meaning": "temp_dir"},
                             {"name": "GITHUB_SHA", "meaning": "other"}],
           "prerequisites": [{"runner_inputs": [
               {"name": "GITHUB_REF", "meaning": "other"},
               {"name": "GITHUB_SHA", "meaning": "other"}]}]}
    gated = {"id": "lint", "selected": True, "gate": "plain"}
    assert leerie._ci_unrun_lines({"ci_parity": {"checks": [rec, gated]}}) == [
        "- [ ] `sha` (`.github/workflows/ci.yml` job `lint`) was not run: it "
        "reads what its CI runner supplies and leerie does not — "
        "`GITHUB_SHA`, `GITHUB_REF`, so this merge check was not measured "
        "here"]


def test_the_baseline_never_runs_it(env):  # noqa: F811
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (staging / "merge_reports.py").write_text(MERGE)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "two jobs")
    env["checks"][:] = [dict(c) for c in CHECKS] + [_merge_check()]
    _phase4(env)
    rec = {r["id"]: r for r in env["st"].data["ci_parity"]["checks"]}["merge"]
    assert (rec["selected"], rec["reason"]) == (False, "other_job_inputs")
    assert "base" not in rec, rec
    assert "gate" not in rec, rec
