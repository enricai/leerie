"""Failure mode 1, false done (see `test_false_done.py`), `merge_check`: the
item is delivered, and the change turns one of the repository's own merge
checks red (#931).
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_LINT = "node scripts/lint.js"
_LINT_SCRIPT = (
    "const fs = require('node:fs');\n"
    "if (fs.readFileSync('src/crates.js', 'utf8').includes('console.')) {\n"
    "  console.log('src/crates.js:3:3: error no console');\n"
    "  process.exit(1);\n"
    "}\n")
_WORKFLOW = (
    "name: ci\non: [pull_request]\njobs:\n  lint:\n"
    "    runs-on: ubuntu-latest\n    steps:\n"
    f"      - run: {_LINT}\n")


def _merge_check_run(repo: SyntheticRepo, breaks_it: bool) -> dict:
    harness.commit_files(repo, {"scripts/lint.js": _LINT_SCRIPT,
                   ".github/workflows/ci.yml": _WORKFLOW})
    script = harness.one_subtask_script(repo)
    if breaks_it:
        first = script["implementer"][0]
        noisy = repo.fixed_source.replace(
            "  return", "  console.log(items);\n  return")
        script["implementer"][0] = Answer(
            first.output, commit=first.commit,
            files={repo.source_path: noisy})
        judged = harness.judged(repo, True)
        cite = judged["verdicts"][0]["parts"][0]["cites"][0]
        cite.update({"line_start": 4, "line_end": 4})
        script["delivery_judge"] = [judged] * 12
    script["ci_checks"] = [{"excluded": [], "checks": [{
        "id": "lint", "kind": "lint", "command": _LINT,
        "argv": _LINT.split(), "shell": ["bash", "-e", "{0}"], "cwd": ".",
        "env": [], "runner_inputs": [], "other_job_inputs": [], "prerequisites": [], "trigger": ["pull_request"],
        "path_filters": [], "requires": [], "strict_argv": [],
        "strict_command": "",
        "source": {"file": ".github/workflows/ci.yml", "job": "lint",
                   "step": _LINT},
        "coverage": {"summary_path": "", "config_file": "", "thresholds": []},
        "notes": "", "toolchain": []}]}] * 3
    # Every measured tree's diff is read for a change that narrows a
    # merge check (DESIGN §8 *A merge check's coverage on the shipped
    # tree is never narrower than on the base*); this run narrows none.
    script["check_narrowing"] = [{"narrowing": []}] * 8
    # The gate's first measured red run is read for a "not shown" line
    # (DESIGN §9 *A check's diagnostics are compared only from a whole
    # reading*); this lint prints none.
    script["ci_reading"] = [{"omitted_line": "", "strict_argv": []}] * 3
    script["verifiability_classifier"] = [{"items": [{
        "item_index": 0, "verifiability": "in_tree",
        "reason": "the code"}]}] * 6
    return {"repo": repo, "script": script}


def _assert_merge_check(records) -> None:
    red, green = records["merge_check_red"], records["merge_check_green"]
    # The item itself is delivered; the repository's check is what fails.
    assert red.items == {"item:0": "met"}
    assert red.outcome == "unconverged"
    assert any("merge check(s) red on the final tree: lint" in r
               for r in red.report["outcome_reasons"])
    assert harness.command_exits(red, "ci base-lint") == [0]
    assert harness.command_exits(red, "ci final-lint") == [1]
    assert harness.command_exits(green, "ci final-lint") == [0]
    harness.assert_done("merge_check_green", green)


def test_a_red_merge_check_is_not_done(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _merge_check_run, "javascript",
        {"merge_check_red": True, "merge_check_green": False})
    _assert_merge_check(records)
