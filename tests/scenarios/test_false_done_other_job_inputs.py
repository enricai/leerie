"""Failure mode 1, false done (see `test_false_done.py`), by visibility: one
of the repository's merge checks reads an artifact another job uploads, so
leerie cannot measure it in one tree (#1363). It is never run — run alone it
is red at the baseline for want of the artifact and never gates — and the PR
says the gate was not verified, naming the job that makes its input, rather
than shipping `done` with the gate silently gone.
"""
from __future__ import annotations

import json

from tests.scenarios import harness
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_MERGE = "node scripts/merge.js reports"
# Green only with the other job's reports in the tree.
_MERGE_SCRIPT = (
    "const fs = require('node:fs');\n"
    "process.exit(fs.existsSync(process.argv[2]) ? 0 : 1);\n")
_WORKFLOW = (
    "name: ci\non: [pull_request]\njobs:\n"
    "  shard:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - run: mkdir reports && echo ok > reports/a\n"
    "      - uses: actions/upload-artifact@v4\n"
    "        with: {name: reports, path: reports/}\n"
    "  merge:\n    needs: shard\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/download-artifact@v4\n"
    "        with: {name: reports, path: reports/}\n"
    f"      - run: {_MERGE}\n")


def _run(repo: SyntheticRepo, _flag: bool) -> dict:
    harness.commit_files(repo, {"scripts/merge.js": _MERGE_SCRIPT,
                                ".github/workflows/ci.yml": _WORKFLOW})
    script = harness.one_subtask_script(repo)
    script["ci_checks"] = [{"excluded": [], "checks": [{
        "id": "merge", "kind": "lint", "command": _MERGE,
        "argv": _MERGE.split(), "shell": ["bash", "-e", "{0}"], "cwd": ".",
        "env": [], "runner_inputs": [],
        "other_job_inputs": [{"job": "shard",
                              "what": "the reports artifact"}],
        "prerequisites": [], "trigger": ["pull_request"],
        "path_filters": [], "requires": [], "strict_argv": [],
        "strict_command": "",
        "source": {"file": ".github/workflows/ci.yml", "job": "merge",
                   "step": _MERGE},
        "coverage": {"summary_path": "", "config_file": "", "thresholds": []},
        "notes": "", "toolchain": []}]}] * 3
    script["verifiability_classifier"] = [{"items": [{
        "item_index": 0, "verifiability": "in_tree",
        "reason": "the code"}]}] * 6
    return {"repo": repo, "script": script}


def test_a_check_reading_another_jobs_artifact_is_listed_not_run(
        leerie, monkeypatch, tmp_path):
    record = harness.run_pair(leerie, monkeypatch, tmp_path, _run,
                              "javascript", {"other_job": True})["other_job"]
    state = json.loads((record.run_dir / "state.json").read_text())
    [rec] = state["ci_parity"]["checks"]
    assert (rec["selected"], rec["reason"]) == (False, "other_job_inputs")
    assert rec["other_job_inputs"] == [{"job": "shard",
                                        "what": "the reports artifact"}]
    # Never run, on any tree: run alone it could only be red at the base.
    assert harness.command_exits(record, "ci base-merge") == []
    assert harness.command_exits(record, "ci final-merge") == []
    harness.assert_done("other_job", record)
    end = leerie._format_pr_end_state_section(state)
    assert ("- [ ] `merge` (`.github/workflows/ci.yml` job `merge`) was not "
            "run: it reads what another job makes — the reports artifact "
            "(job `shard`), so this merge check was not measured here") in end
    assert "## Not verified by this run" in end
