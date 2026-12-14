"""Failure mode 3, false no-work (see `test_false_no_work.py`): the falsifier
is the executed check on a no-work claim, at the run's start and at the
satisfied probe's drop (#1056). Its inverses are the `confirmed` run of
`test_false_no_work.py` and the `dropped` run of
`test_false_no_work_empty_implementer.py`.

Until #1205 a probe written in Python was never confirmed, and this was a
strict xfail.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.test_false_no_work import (asked, claim_run, drop_run,
                                                no_work_of, probe_fails)

pytestmark = harness.MARKS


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
        assert record.unanswered == [], name
        assert asked(record, "falsifier"), name
        # The work the claim would have skipped is done.
        harness.assert_done(name, record)
    claim, dropped = records["claim"], records["drop"]
    # The confirmed claim is refuted by the probe, and the run is planned.
    assert no_work_of(claim)["task:no_work_falsifier"] == "falsified"
    assert no_work_of(claim)["task:no_work_judge"] == "disputed"
    assert asked(claim, "planner")
    # The satisfied probe's drop is refuted: the subtask runs.
    assert dropped.report["no_work"]["satisfied:bugfix-001"]["evidence"][
        "falsifier_confirmed"] is True
    assert asked(dropped, "implementer")
