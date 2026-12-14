"""Failure mode 1, false done (see `test_false_done.py`), `own_tests`: the
subtask's own new test is skipped by the scoped and the canonical test command
alike (#1135).
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

# A test that runs only once a setup step has run, as one whose database a
# package manager's pre-script creates.
_SETUP_VAR = "CRATE_DB_READY"
_NEEDS_SETUP = (
    "import os\n\nimport pytest\n\n\n"
    f"@pytest.mark.skipif(not os.environ.get({_SETUP_VAR!r}),\n"
    "                    reason='no crate database')\n"
    "def test_the_stored_count():\n"
    "    assert True\n")


def _own_tests_run(repo: SyntheticRepo, runs_the_test: bool) -> dict:
    test = "python3 -m pytest -q -p no:cacheprovider"
    setup = f"{_SETUP_VAR}=1 " if runs_the_test else ""
    harness.commit_files(repo, {".leerie/config.toml":
                   f'test = "{setup}{test}"\n'
                   f'test_scoped = "{test} {{test_files}}"\n'})
    script = harness.one_subtask_script(repo)
    first = script["implementer"][0]
    script["implementer"][0] = Answer(
        first.output, commit=first.commit,
        files={**first.files, "tests/test_stored_count.py": _NEEDS_SETUP})
    return {"repo": repo, "script": script}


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
    assert set(harness.command_exits(skipped, "bugfix-001-post-tests")) == {0}
    assert set(harness.command_exits(skipped, "bugfix-001-post-canonical-tests")) == {0}
    assert ran.transitions(subtask)[-1][1] == "complete"
    assert harness.command_exits(ran, "bugfix-001-post-tests") == [0]
    harness.assert_done("own_tests_run", ran)


def test_a_skipped_new_test_is_not_done(
        leerie, monkeypatch, tmp_path):
    # Nothing here reads a conformer round, and each further one measures the
    # unchanged subtask tree again.
    monkeypatch.setitem(leerie.DEFAULT_CAPS, "conformance_rounds", 1)
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _own_tests_run, "python",
        {"own_tests_skip": False, "own_tests_run": True})
    _assert_own_tests(records)
