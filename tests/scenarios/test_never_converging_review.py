"""Failure mode 2, never converging (see `test_never_converging.py`), in the
review of the tree that ships: the final conformer commits, so the whole-PR
review is made again, and its new finding becomes an obligation that nothing
is left to fix (#1142, #1143, #1148, #1164).

A finding on a line that commit wrote is a fair new obligation. A finding on a
file the run never changed, which the first review already read, is the same
code judged twice, and opens nothing (DESIGN §9 *A review made again on a
later tree judges only code that changed*).
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_LABEL = "def label(n):\n    return f'{n} crates'\n"
_ADDED = "\n\ndef spare_items(items, per_crate):\n    return items % per_crate\n"


def _finding(path: str, line: int, quote: str) -> dict:
    return {"item_id": "0", "kind": "bug", "path": path, "line_start": line,
            "line_end": line, "quote": quote, "item_span_quote": harness.TASK,
            "explanation": "an empty crate is miscounted"}


def _review_run(repo: SyntheticRepo, on_new_code: bool) -> dict:
    harness.commit_files(repo, {"label.py": _LABEL})
    script = harness.one_subtask_script(repo)
    clean = script["conformer"][0]
    # The first call is the subtask's own, the second the final conformance's.
    script["conformer"] = [clean, Answer(
        clean, files={repo.source_path: repo.fixed_source + _ADDED},
        commit="conform")] + [clean] * 10
    found = (_finding(repo.source_path, 7, "return items % per_crate")
             if on_new_code else
             _finding("label.py", 2, "return f'{n} crates'"))
    script["pr_reviewer"] = [{"findings": []}, {"findings": [found]}] + [
        {"findings": []}] * 6
    # The re-decision's round leaves the finding unanswered; its silence is
    # asked whether the code that ships has it (#1381), and the lines that
    # commit wrote do.
    script["intent_resolver"] = [{
        "decision": "the code that ships still miscounts an empty crate",
        "answer": "yes", "task_asks": "all", "base_has_it": False,
        "status": "settled", "lines_required": [],
        "evidence": [{"source": "task", "locator": "task",
                      "quote": harness.TASK}]}] * 12
    return {"repo": repo, "script": script}


def _assert_reached(name: str, record) -> None:
    """The second review was made, and its finding read by a re-decision."""
    assert sum(c["key"] == "pr_reviewer" for c in record.calls) >= 2, name


def test_a_later_review_of_unchanged_code_opens_nothing(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _review_run, "python",
        {"new_code": True, "unchanged_code": False})
    for name, record in records.items():
        _assert_reached(name, record)
    new, unchanged = records["new_code"], records["unchanged_code"]
    assert new.outcome == "unconverged", new.report["outcome_reasons"]
    assert any("prs-0" in r for r in new.report["outcome_reasons"])
    assert unchanged.outcome == "done", unchanged.report["outcome_reasons"]
    assert unchanged.items == {"item:0": "met"}
