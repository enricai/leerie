"""Failure mode 2, never converging (see `test_never_converging.py`), in the
review of the tree that ships: the final conformer commits, so the whole-PR
review is made again, and its new finding becomes an obligation that nothing
is left to fix (#1142, #1143, #1148, #1164).

A finding on a line that commit wrote is a fair new obligation. A finding on a
file the run never changed, which the first review already raised and the run
decided, is the same code judged twice, and opens nothing (DESIGN §9 *A review
made again on a later tree judges only code that changed*). One the first
review read without comment was never decided: a silence judges nothing, so it
is new once and gets its decision (#1441).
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


def _review_run(repo: SyntheticRepo, variant: str) -> dict:
    """`variant`: `new_code` (the second review raises a line the final
    conformer's commit wrote), `raised_before` (it raises again an unchanged
    line the first review raised, which the pass decided the code does not
    have), `silent_before` (it raises an unchanged line the first review
    read without comment)."""
    harness.commit_files(repo, {"label.py": _LABEL})
    script = harness.one_subtask_script(repo)
    clean = script["conformer"][0]
    # The first call is the subtask's own, the second the final conformance's.
    script["conformer"] = [clean, Answer(
        clean, files={repo.source_path: repo.fixed_source + _ADDED},
        commit="conform")] + [clean] * 10
    unchanged = _finding("label.py", 2, "return f'{n} crates'")
    found = (_finding(repo.source_path, 7, "return items % per_crate")
             if variant == "new_code" else unchanged)
    first = [unchanged] if variant == "raised_before" else []
    script["pr_reviewer"] = [{"findings": first}, {"findings": [found]}] + [
        {"findings": []}] * 6

    def resolved(answer: str) -> dict:
        return {"decision": f"the code that ships: {answer}",
                "answer": answer, "task_asks": "all", "base_has_it": False,
                "status": "settled", "lines_required": [],
                "lines_witness": [],
                "evidence": [{"source": "task", "locator": "task",
                              "quote": harness.TASK}]}
    # A round leaves the finding unanswered; its silence is asked whether the
    # code that ships has it (#1381), by a majority of draws
    # (`INTENT_CODE_CLAIM_SAMPLES`). The first review's finding is answered
    # `no`; any later question is answered `yes`. Its re-raise is filtered as
    # judged (`_shipped_review_new_findings`), and the pass's settled decision
    # would bind it besides (*A decision on a finding binds every later round
    # that reads the same code*): the filter itself is pinned by
    # `tests/test_review_rerun_judges_only_changed_code.py`.
    script["intent_resolver"] = (
        [resolved("no")] * 3 if variant == "raised_before" else []) + [
        resolved("yes")] * 12
    return {"repo": repo, "script": script}


def _assert_reached(name: str, record) -> None:
    """The second review was made, and its finding read by a re-decision."""
    assert sum(c["key"] == "pr_reviewer" for c in record.calls) >= 2, name


def test_a_later_review_of_unchanged_code_opens_nothing(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _review_run, "python",
        {"new_code": "new_code", "raised_before": "raised_before",
         "silent_before": "silent_before"})
    for name, record in records.items():
        _assert_reached(name, record)
    new, raised = records["new_code"], records["raised_before"]
    assert new.outcome == "unconverged", new.report["outcome_reasons"]
    assert any("prs-0" in r for r in new.report["outcome_reasons"])
    assert raised.outcome == "done", raised.report["outcome_reasons"]
    assert raised.items == {"item:0": "met"}
    # #1441: the first review's silence judged nothing, so the later
    # review's finding on those unchanged lines reached a decision.
    silent = records["silent_before"]
    assert silent.outcome == "unconverged", silent.report["outcome_reasons"]
    assert any("prs-0" in r for r in silent.report["outcome_reasons"])
