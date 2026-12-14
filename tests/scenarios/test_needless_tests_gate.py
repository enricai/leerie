"""Mode 4, needless tests (see `test_needless_tests.py`): the inverse of its
gate-command xfail. A gate command on a tree no record covers is run.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios import test_needless_tests as needless

pytestmark = harness.MARKS


def test_a_gate_command_is_run_on_a_tree_no_record_covers(
        leerie, monkeypatch, tmp_path):
    repo, script = needless._kept_lockfile(tmp_path)
    record = harness.run_leerie(leerie, monkeypatch, tmp_path, repo, script,
                                args=needless._ARGS)
    assert record.outcome == "done", record.report["outcome_reasons"]
    base_tree, final_tree = (c["tree"] for c in needless._tests(record))
    assert base_tree != final_tree
    runs = [c for c in record.commands
            if c["tree"] == final_tree and needless._text(c) == needless._LINT]
    assert runs and {c["rc"] for c in runs} == {0}
