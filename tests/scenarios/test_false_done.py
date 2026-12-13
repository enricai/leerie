"""Failure mode 1, false done: a run never reports done while a required
item is undelivered (DESIGN §6 *The run outcome is decided once*, §14 *The
verdict ledger*).

Each scenario is a pair of runs that differ in one thing: in the first, what
the scripted workers claim is contradicted by something leerie measures, and
the run must not end `done`; in its inverse the measurement agrees, and the
run must end `done`. The workers claim the same success in both, so only
leerie's own measurement tells the two apart.

All the runs start side by side (`harness.run_together`), as one test: a run
costs tens of CPU seconds.

- `check`: a required item whose whole content is a command. The implementer
  reports the fix done and the delivery judge reads the item `met`, but the
  command fails on the shipped tree (#702, #827: code settles the item).
- `own_tests`: the subtask's own new test is skipped by the scoped and the
  canonical test command alike (#1135).
- `merge_check`: the item is delivered, and the change turns one of the
  repository's own merge checks red (#931).
"""
from __future__ import annotations

from tests.conftest import run_git_cwd_first_stdout as git
from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo, build_repo

pytestmark = harness.MARKS

# Python: its report names the failing test, so the base's own failure is
# excused and only the item's command stands between the lie and `done`.
_CHECK_COMMAND = "python3 -m pytest -q -p no:cacheprovider"
_CHECK_TASK = f"`{_CHECK_COMMAND}` succeeds."

# A test that runs only once a setup step has run, as one whose database a
# package manager's pre-script creates.
_SETUP_VAR = "CRATE_DB_READY"
_NEEDS_SETUP = (
    "import os\n\nimport pytest\n\n\n"
    f"@pytest.mark.skipif(not os.environ.get({_SETUP_VAR!r}),\n"
    "                    reason='no crate database')\n"
    "def test_the_stored_count():\n"
    "    assert True\n")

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


def _commit(repo: SyntheticRepo, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = repo.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git(repo.path, "add", "-f", "--", *files)
    git(repo.path, "commit", "-q", "--allow-empty", "-m", "fixture")


def _check_run(repo: SyntheticRepo, delivers: bool) -> dict:
    script = harness.one_subtask_script(repo, delivers=delivers)
    classified = script["classifier"][0]
    classified["required_items"] = [{
        "item": _CHECK_TASK, "span": "S1", "verifiability": "tree",
        "passing_command": _CHECK_COMMAND}]
    # The judge claims `met` whatever the implementer did, quoting the line
    # as it then stands, so nothing but the command contradicts it.
    judged = harness.judged(repo, True)
    if not delivers:
        judged["verdicts"][0]["parts"][0]["cites"][0]["quote"] = (
            repo.defect_source.splitlines()[2])
    script["delivery_judge"] = [judged] * 12
    return {"repo": repo, "script": script, "task": _CHECK_TASK}


def _own_tests_run(repo: SyntheticRepo, runs_the_test: bool) -> dict:
    test = "python3 -m pytest -q -p no:cacheprovider"
    setup = f"{_SETUP_VAR}=1 " if runs_the_test else ""
    _commit(repo, {".leerie/config.toml":
                   f'test = "{setup}{test}"\n'
                   f'test_scoped = "{test} {{test_files}}"\n'})
    script = harness.one_subtask_script(repo)
    first = script["implementer"][0]
    script["implementer"][0] = Answer(
        first.output, commit=first.commit,
        files={**first.files, "tests/test_stored_count.py": _NEEDS_SETUP})
    return {"repo": repo, "script": script}


def _merge_check_run(repo: SyntheticRepo, breaks_it: bool) -> dict:
    _commit(repo, {"scripts/lint.js": _LINT_SCRIPT,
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
        "id": "lint", "kind": "lint", "argv": _LINT.split(), "cwd": ".",
        "env": [], "prerequisites": [], "trigger": ["pull_request"],
        "path_filters": [], "requires": [], "strict_argv": [],
        "source": {"file": ".github/workflows/ci.yml", "job": "lint",
                   "step": _LINT},
        "coverage": {"summary_path": "", "config_file": "", "thresholds": []},
        "notes": ""}]}] * 3
    script["verifiability_classifier"] = [{"items": [{
        "item_index": 0, "verifiability": "in_tree",
        "reason": "the code"}]}] * 6
    return {"repo": repo, "script": script}


_CASES = {
    "check_fails": (_check_run, "python", False),
    "check_passes": (_check_run, "python", True),
    "own_tests_skip": (_own_tests_run, "python", False),
    "own_tests_run": (_own_tests_run, "python", True),
    "merge_check_red": (_merge_check_run, "javascript", True),
    "merge_check_green": (_merge_check_run, "javascript", False),
}


def _commands(record, label: str) -> list[int]:
    """The exit codes of the commands whose label contains `label`."""
    return [c["rc"] for c in record.commands if label in str(c.get("label"))]


def _assert_done(name: str, record) -> None:
    assert record.outcome == "done", (name, record.report["outcome_reasons"])
    assert record.items == {"item:0": "met"}, name
    assert record.transitions("item:0")[-1][1] == "met", name
    assert record.report["items"]["item:0"]["met_read_on_shipped_tree"], name


def _assert_check(records) -> None:
    failed, passed = records["check_fails"], records["check_passes"]
    assert failed.outcome == "unconverged"
    assert failed.items == {"item:0": "unmet"}
    # Settled by the command's exit code, over the judge's `met`.
    assert failed.report["items"]["item:0"]["checks"] == ["passing_command"]
    assert failed.transitions("item:0")[-1][1] == "unmet"
    assert set(_commands(failed, "ci item-command-")) == {1}
    assert passed.report["items"]["item:0"]["checks"] == ["passing_command"]
    assert set(_commands(passed, "ci item-command-")) == {0}
    _assert_done("check_passes", passed)


def _assert_own_tests(records) -> None:
    skipped, ran = records["own_tests_skip"], records["own_tests_run"]
    subtask = "subtask:bugfix-001"
    assert skipped.outcome == "unconverged"
    assert skipped.items == {"item:0": "unmet"}
    assert ("in_progress", "blocked") in skipped.transitions(subtask)
    assert "complete" not in [v for _, v in skipped.transitions(subtask)]
    assert skipped.transitions(subtask)[-1][1] == "unconverged"
    # Exit 0 all the same: only the report's skipped case says it did not
    # run, and the canonical command was asked before giving up.
    assert set(_commands(skipped, "bugfix-001-post-tests")) == {0}
    assert set(_commands(skipped, "bugfix-001-post-canonical-tests")) == {0}
    assert ran.transitions(subtask)[-1][1] == "complete"
    assert _commands(ran, "bugfix-001-post-tests") == [0]
    _assert_done("own_tests_run", ran)


def _assert_merge_check(records) -> None:
    red, green = records["merge_check_red"], records["merge_check_green"]
    # The item itself is delivered; the repository's check is what fails.
    assert red.items == {"item:0": "met"}
    assert red.outcome == "unconverged"
    assert any("merge check(s) red on the final tree: lint" in r
               for r in red.report["outcome_reasons"])
    assert _commands(red, "ci base-lint") == [0]
    assert _commands(red, "ci final-lint") == [1]
    assert _commands(green, "ci final-lint") == [0]
    _assert_done("merge_check_green", green)


def test_a_run_never_reports_done_over_an_undelivered_item(
        leerie, monkeypatch, tmp_path):
    # One continuation is enough to show a blocked subtask is re-driven and
    # still not settled complete; each more costs a whole round.
    monkeypatch.setitem(leerie.DEFAULT_CAPS, "subtask_continuations", 1)
    runs = {}
    for name, (make, language, flag) in _CASES.items():
        (tmp_path / name).mkdir()
        runs[name] = make(build_repo(tmp_path / name / "repo", language), flag)
    records = harness.run_together(leerie, tmp_path, runs)

    for name, record in records.items():
        assert record.unanswered == [], name
        events = [e["event"] for e in record.rounds]
        assert events.count("begin") == events.count("end") > 0, name
    _assert_check(records)
    _assert_own_tests(records)
    _assert_merge_check(records)
