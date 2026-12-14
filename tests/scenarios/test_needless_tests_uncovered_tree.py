"""Mode 4, needless tests (see `test_needless_tests.py`): the inverse of
`test_a_gate_command_measured_on_a_tree_is_not_run_on_it_again`, on a tree no
record covers. The merge check's command is no
axis command here, so nothing but CI parity ever measures it, and it is run on
the delivered tree.
"""
from __future__ import annotations

from tests.conftest import run_git_cwd_first_stdout
from tests.scenarios import harness
from tests.scenarios import test_needless_tests as needless

pytestmark = harness.MARKS


def test_a_gate_command_no_record_covers_is_run(
        leerie, monkeypatch, tmp_path):
    repo, script = needless._kept_lockfile(tmp_path)
    config = repo.path / ".leerie" / "config.toml"
    config.write_text(config.read_text().replace(
        f'lint = "{needless._LINT}"\n', ""))
    run_git_cwd_first_stdout(repo.path, "commit", "-q", "-am", "no lint axis")
    record = harness.run_leerie(leerie, monkeypatch, tmp_path, repo, script,
                                args=needless._ARGS)
    assert record.outcome == "done", record.report["outcome_reasons"]
    final_tree = needless._tests(record)[-1]["tree"]
    runs = [c for c in record.commands if needless._text(c) == needless._LINT]
    assert [(c["purpose"], c["rc"]) for c in runs
            if c["tree"] == final_tree] == [("ci_parity", 0)]
    assert {c["purpose"] for c in runs} == {"ci_parity"}
