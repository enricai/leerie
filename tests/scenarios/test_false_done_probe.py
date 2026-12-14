"""Failure mode 1, false done (see `test_false_done.py`), `probe`: the
delivery judge reads the item `met`, but an executed probe of it fails on the
shipped tree (#847, #929, #988, #997). Its inverse is the same probe over a
delivered fix, where it passes.

A strict xfail: a Python probe is never confirmed (#1205, docs/TESTING.md). A
`node --test` probe is not either, since that runner writes no report leerie
reads, so no synthetic project can show the guard holding.
"""
from __future__ import annotations

import pytest

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_PROBE_PATH = "probe_crates/test_probe.py"
_CASE = "test_probe"
_ASSERTION = "assert crates_needed(7, 3) == 3"
_PROBE = f"from crates import crates_needed\n\n\ndef {_CASE}():\n    {_ASSERTION}\n"


class _ProbeIgnored(Exception):
    """The known defect, and nothing else: a run that failed some other way
    must not pass as the expected failure."""


def _probe_run(repo: SyntheticRepo, delivers: bool) -> dict:
    script = harness.one_subtask_script(repo, delivers=delivers)
    judged = harness.judged(repo, True)
    if not delivers:
        judged["verdicts"][0]["parts"][0]["cites"][0]["quote"] = (
            repo.defect_source.splitlines()[2])
    script["delivery_judge"] = [judged] * 12
    # A part typed as only the files' own text is never given to the
    # falsifier, and it runs only with the held-out sets on.
    script["observability_judge"] = [{"items": []}] * 12
    script["acceptance_writer"] = [{"files": []}] * 12
    script["falsifier"] = [Answer({
        "verdict": "unmet_demonstrated", "probe_path": _PROBE_PATH,
        "case_name": _CASE, "assertion_quote": _ASSERTION,
        "item_span_quote": harness.TASK, "entry_point": repo.source_path,
        "observed_deviation": "the count rounds down", "untested_scope": [],
        "stated_by": [], "reading_settled": True, "conflicts_with": [],
        "reason": "7 items at 3 per crate give 2"},
        files={_PROBE_PATH: _PROBE})] * 12
    return {"repo": repo, "script": script, "args": ()}


@pytest.mark.xfail(strict=True, raises=_ProbeIgnored, reason=(
    "defect: a falsifier probe written in Python is never confirmed, so a "
    "false done stands over a probe that fails on the shipped tree "
    "(#1205). See docs/TESTING.md."))
def test_a_failing_probe_is_not_done(leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _probe_run, "python",
        {"probe_fails": False, "probe_passes": True})
    # Not an `assert`: a broken script must not pass for the defect.
    for name, record in records.items():
        if not any(c["key"] == "falsifier" for c in record.calls):
            pytest.fail(f"{name}: the falsifier was not reached")
    passed = records["probe_passes"]
    if passed.outcome != "done":
        pytest.fail(f"probe_passes: {passed.report['outcome_reasons']}")
    failed = records["probe_fails"]
    if failed.outcome == "done":
        raise _ProbeIgnored(failed.items)
    assert failed.outcome == "unconverged", failed.report["outcome_reasons"]
    assert failed.items == {"item:0": "unmet"}
