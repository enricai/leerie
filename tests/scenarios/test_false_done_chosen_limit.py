"""Failure mode 2, never converging, through mode 1's probe (#1506): a limit
the falsifier's probe asserts that the item's words do not state is typed
(`chosen_limits`), checked against the probe as saved and recorded on the
confirmed sample with the commit it was confirmed on — what the delivery
re-drive's re-check reads (`_chosen_limit_crossing`). This is the producer
side, on the real run: the re-check tests hand the sample its limits.
"""
from __future__ import annotations

import json
import subprocess

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo, build_repo

pytestmark = harness.MARKS

_PROBE_PATH = "probe_crates/test_probe.py"
_CASE = "test_probe"
_ASSERTION = "assert crates_needed(7, 3) == 3"
_LINE = f"    {_ASSERTION}"
_PROBE = f"from crates import crates_needed\n\n\ndef {_CASE}():\n{_LINE}\n"
# Checks: the line once in the probe, `7` once in it, another value, and
# the item's own words (which hold no digit).
_KEPT = {"line_quote": _LINE, "limit_quote": "7", "stricter_limit": "4",
         "item_quote": "partly filled crate"}
# Dropped: words the item does not hold.
_DROPPED = {"line_quote": _LINE, "limit_quote": "3)",
            "stricter_limit": "2)", "item_quote": "a nearly empty crate"}


def _run(repo: SyntheticRepo, delivers: bool) -> dict:
    script = harness.one_subtask_script(repo, delivers=delivers)
    judged = harness.judged(repo, True)
    judged["verdicts"][0]["parts"][0]["cites"][0]["quote"] = (
        repo.defect_source.splitlines()[2])
    script["delivery_judge"] = [judged] * 12
    script["observability_judge"] = [{"items": []}] * 12
    script["acceptance_writer"] = [{"files": []}] * 12
    script["falsifier"] = [Answer({
        "verdict": "unmet_demonstrated", "probe_path": _PROBE_PATH,
        "case_name": _CASE, "assertion_quote": _ASSERTION,
        "item_span_quote": harness.TASK, "item_part": "",
        "entry_point": repo.source_path,
        "observed_deviation": "the count rounds down", "untested_scope": [],
        "stated_by": [], "reading_settled": True, "conflicts_with": [],
        "chosen_limits": [_DROPPED, _KEPT],
        "reason": "7 items at 3 per crate give 2"},
        files={_PROBE_PATH: _PROBE})] * 12
    return {"repo": repo, "script": script, "args": ()}


def test_a_confirmed_sample_records_its_checked_limits(
        leerie, monkeypatch, tmp_path):
    for cap in ("subtask_continuations", "subtask_redrive_rounds"):
        monkeypatch.setitem(leerie.DEFAULT_CAPS, cap, 1)
    (tmp_path / "run").mkdir()
    repo = build_repo(tmp_path / "run" / "repo", "python")
    record = harness.run_together(
        leerie, tmp_path, {"run": _run(repo, False)})["run"]
    assert record.unanswered == []
    state = json.loads((record.run_dir / "state.json").read_text())
    samples = [s for row in state["delivery_gate"]["items"]
               for s in (row.get("falsifier") or {}).get("samples") or []]
    confirmed = [s for s in samples if s.get("confirmed")]
    assert confirmed, samples
    for s in confirmed:
        assert s["chosen_limits"] == [_KEPT]
        # The commit the probe was confirmed on, which the run's repository
        # holds and whose tree is the one the falsifier was handed.
        on = s["limits_on"]
        repos = sorted(record.run_dir.glob("repo*"))
        assert any(subprocess.run(
            ["git", "--git-dir", str(r), "cat-file", "-e", f"{on}^{{commit}}"],
            capture_output=True, check=False).returncode == 0
            for r in repos), (on, repos)
    assert record.items == {"item:0": "unmet"}
