"""Failure mode 3, false no-work (see `test_false_no_work.py`): an
implementer that commits nothing, on a repository already fixed, is no work
(the inverse of the `disputed` run there, where the same empty delivery leaves
the item unmet); and the satisfied probe's correct drop never runs the
subtask.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.test_false_no_work import (
    check_empty_implementer_no_work, check_satisfied_drop, drop_run,
    empty_implementer_run, run_all)

pytestmark = harness.MARKS


def test_an_empty_delivery_or_a_drop_is_no_work_only_when_already_fixed(
        leerie, tmp_path):
    runs = {}
    runs["noop"], _ = empty_implementer_run(tmp_path, "noop", "javascript",
                                            fixed=True)
    runs["dropped"], _ = drop_run(tmp_path, "dropped", fixed=True)
    records = run_all(leerie, tmp_path, runs)
    check_empty_implementer_no_work(records["noop"], runs["noop"]["repo"])
    check_satisfied_drop(records["dropped"])
