"""Failure mode 2, never converging (see `test_never_converging.py`), in the
review of the tree that ships: the final conformer commits, so the whole-PR
review is made again, and its new finding becomes an obligation that nothing
is left to fix (#1142, #1143, #1148, #1164).

A finding on a line that commit wrote is a fair new obligation. A finding on a
file the run never changed, which the first review already read, is the same
code judged twice: a strict xfail (docs/TESTING.md).
"""
from __future__ import annotations

import pytest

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
    return {"repo": repo, "script": script}


def _assert_reached(name: str, record) -> None:
    """The second review was made, and its finding read by a re-decision."""
    if sum(c["key"] == "pr_reviewer" for c in record.calls) < 2:
        pytest.fail(f"{name}: the shipped tree was not reviewed again")


class _Rejudged(Exception):
    """The known defect, and nothing else: a run that failed some other way
    must not pass as the expected failure."""


@pytest.mark.xfail(strict=True, raises=_Rejudged, reason=(
    "defect: a later review's finding on code no commit changed since the "
    "first review becomes a new open obligation. See docs/TESTING.md."))
def test_a_later_review_of_unchanged_code_opens_nothing(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _review_run, "python",
        {"new_code": True, "unchanged_code": False})
    for name, record in records.items():
        _assert_reached(name, record)
    new, unchanged = records["new_code"], records["unchanged_code"]
    # Not `assert`s: a broken script must not pass for the defect.
    if new.outcome != "unconverged":
        pytest.fail(f"new_code: {new.outcome}")
    if unchanged.outcome != "done":
        raise _Rejudged(unchanged.report["outcome_reasons"])
    assert unchanged.items == {"item:0": "met"}
