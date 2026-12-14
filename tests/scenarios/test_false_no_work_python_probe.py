"""Failure mode 3, false no-work (see `test_false_no_work.py`): the falsifier
is the executed check on a no-work claim, at the run's start and at the
satisfied probe's drop (#1056). Its inverses are the `confirmed` run of
`test_false_no_work.py` and the `dropped` run of
`test_false_no_work_empty_implementer.py`.

A strict xfail: a probe written in Python is never confirmed (DESIGN §8: the
coupling check is JS/TS-only; docs/TESTING.md).
"""
from __future__ import annotations

import pytest

from tests.scenarios import harness
from tests.scenarios.test_false_no_work import (asked, claim_run, drop_run,
                                                no_work_of, probe_fails)

pytestmark = harness.MARKS


class _ProbeIgnored(Exception):
    """The known defect, and nothing else: a run that did not finish must not
    pass as the expected failure."""


@pytest.mark.xfail(strict=True, raises=_ProbeIgnored, reason=(
    "defect: a falsifier probe written in Python is never confirmed, because "
    "its case is read only by the TypeScript AST script "
    "(scripts/test-case-facts.cjs: case_not_found), so a false no-work claim "
    "on a Python repository stands over a probe that fails under B* (#1205). "
    "See docs/TESTING.md."))
def test_a_failing_python_probe_refutes_no_work(leerie, tmp_path):
    runs = {}
    runs["claim"], claimed = claim_run(tmp_path, "claim", "python",
                                       fixed=False, confirmed=True)
    runs["drop"], drop = drop_run(tmp_path, "drop", fixed=False)
    for name, script in (("claim", claimed), ("drop", drop)):
        script["falsifier"] = ([probe_fails(runs[name]["repo"])]
                               + script["falsifier"])

    records = harness.run_together(leerie, tmp_path, runs)
    for name, record in records.items():
        # Not an `assert`: a broken script must not pass for the defect.
        if record.unanswered or not asked(record, "falsifier"):
            pytest.fail(f"{name}: the falsifier was not reached: "
                        f"{record.unanswered}")
    ignored = {name: no_work_of(record) for name, record in records.items()
               if record.outcome == "no_work"}
    if ignored:
        raise _ProbeIgnored(ignored)
