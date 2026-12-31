"""Failure mode 1, false done (see `test_false_done.py`), `probe`: the
delivery judge reads the item `met`, but an executed probe of it fails on the
shipped tree (#847, #929, #988, #997). Its inverse is the same probe over a
delivered fix, where it passes.

Until #1205 a probe written in Python was never confirmed, and this was a
strict xfail.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_PROBE_PATH = "probe_crates/test_probe.py"
_CASE = "test_probe"
_ASSERTION = "assert crates_needed(7, 3) == 3"
_PROBE = f"from crates import crates_needed\n\n\ndef {_CASE}():\n    {_ASSERTION}\n"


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
        "item_span_quote": harness.TASK, "item_part": "",
        "entry_point": repo.source_path,
        "observed_deviation": "the count rounds down", "untested_scope": [],
        "stated_by": [], "reading_settled": True, "conflicts_with": [],
        "chosen_limits": [],
        "reason": "7 items at 3 per crate give 2"},
        files={_PROBE_PATH: _PROBE})] * 12
    return {"repo": repo, "script": script, "args": ()}


def test_a_failing_probe_is_not_done(leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _probe_run, "python",
        {"probe_fails": False, "probe_passes": True})
    for name, record in records.items():
        assert any(c["key"] == "falsifier" for c in record.calls), name
    harness.assert_done("probe_passes", records["probe_passes"])
    failed = records["probe_fails"]
    assert failed.outcome == "unconverged", failed.report["outcome_reasons"]
    assert failed.items == {"item:0": "unmet"}
