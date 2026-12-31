"""The delivery and judging workers' schemas, through the real `claude_p`;
the rest of `SCHEMAS` is in tests/test_worker_schema_validation.py, whose
harness this reuses. Payloads are synthetic.
"""
from __future__ import annotations

import pytest

from tests.claude_cli_stub import ClaudeCliStub, run_claude_p
from tests.conftest import HAS_JSONSCHEMA
from tests.test_worker_schema_validation import (  # noqa: F401  (fixture)
    check_contract,
)

pytestmark = pytest.mark.skipif(
    not HAS_JSONSCHEMA, reason="the CLI stub validates with jsonschema")

_CITE = {"path": "src/helper.py", "line_start": 1, "line_end": 2,
         "quote": "def helper():"}


@pytest.mark.covers("schema:acceptance_writer")
def test_acceptance_writer(check_contract):
    case = {"path": "tests/test_x.py", "kind": "defect", "cases": ["test_a"],
            "failure_mode": "assertion"}
    check_contract(
        "acceptance_writer",
        {"files": [case]},
        missing="files",
        wrong=("files", [{**case, "kind": "smoke"}]))


@pytest.mark.covers("schema:set_auditor")
def test_set_auditor(check_contract):
    quote = {"file": "tests/test_x.py", "quote": "assert x"}
    case = {"case": "test_a", "verdict": "implementation_gap",
            "failure_origin": "case", "defect_kind": "none",
            "test_quote": quote, "prod_quote": quote,
            "task_quote": "do x", "failure_quote": "AssertionError",
            "reason": "x is not done"}
    check_contract(
        "set_auditor",
        {"cases": [case]},
        missing="cases",
        wrong=("cases", [{**case, "verdict": "unsure"}]))


@pytest.mark.covers("schema:scope_judge")
def test_scope_judge(check_contract):
    span = {"param": "delay", "min": 1, "max": 5, "unit": "s",
            "span_quote": "1 to 5 seconds"}
    case = {"case_index": 0, "origin": "report_example",
            "params": [{"range_ref": 0, "value": 2, "unit": "s"}],
            "span_quote": "2 seconds", "reason": "the report's example"}
    check_contract(
        "scope_judge",
        {"report_ranges": [span], "cases": [case]},
        missing="report_ranges",
        wrong=("cases", [{**case, "origin": "invented"}]))


@pytest.mark.covers("schema:surrogate_fixer")
def test_surrogate_fixer(check_contract):
    check_contract(
        "surrogate_fixer",
        {"summary": "renamed it", "files_changed": ["src/helper.py"]},
        missing="files_changed",
        wrong=("files_changed", "src/helper.py"))


@pytest.mark.covers("schema:ci_checks")
def test_ci_checks(check_contract):
    entry = {"id": "lint", "kind": "lint", "command": "make lint",
             "argv": ["make", "lint"], "shell": ["bash", "-e", "{0}"],
             "cwd": ".", "env": [], "runner_inputs": [], "other_job_inputs": [], "prerequisites": [],
             "trigger": ["pull_request"], "path_filters": [], "requires": [],
             "strict_argv": [], "strict_command": "", "notes": "",
             "source": {"file": "ci.yml", "job": "lint", "step": "lint"},
             "coverage": {"summary_path": "", "config_file": "",
                          "thresholds": []}, "toolchain": []}
    check_contract(
        "ci_checks",
        {"checks": [entry], "excluded": []},
        missing="excluded",
        wrong=("checks", [{**entry, "argv": []}]))


@pytest.mark.covers("schema:ci_reading")
def test_ci_reading(check_contract):
    check_contract(
        "ci_reading",
        {"omitted_line": "Diagnostics not shown: 5.",
         "strict_argv": ["make", "lint", "--max-diagnostics=none"]},
        missing="omitted_line",
        wrong=("strict_argv", "make lint --max-diagnostics=none"))


@pytest.mark.covers("schema:check_narrowing")
def test_check_narrowing(check_contract):
    check_contract(
        "check_narrowing",
        {"narrowing": [{"check": "fmt", "path": ".fmtignore",
                        "undo": "restore", "text": "", "from": "",
                        "how": "ignores the run's two test files",
                        "task_requires": True,
                        "task_quote": "Exclude the generated files from "
                                      "the format check.",
                        "task_scope": ["generated/"],
                        "task_rules": []}]},
        missing="narrowing",
        wrong=("narrowing", ".fmtignore"))


@pytest.mark.covers("schema:pr_reviewer")
def test_pr_reviewer(check_contract):
    finding = {"item_id": None, "kind": "bug", "path": "src/helper.py",
               "line_start": 1, "line_end": 1, "quote": "return x",
               "item_span_quote": None, "explanation": "x is unbound"}
    check_contract(
        "pr_reviewer",
        {"findings": [finding]},
        missing="findings",
        wrong=("findings", [{**finding, "kind": "style"}]))


@pytest.mark.covers("schema:intent_resolver")
def test_intent_resolver(check_contract):
    check_contract(
        "intent_resolver",
        {"task_asks": "all", "base_has_it": False, "decision": "add it",
         "answer": "yes",
         "evidence": [{"source": "task", "quote": "add it",
                       "locator": "line 1"}],
         "status": "settled", "lines_required": [],
         "lines_witness": []},
        missing="evidence",
        wrong=("evidence", []))


@pytest.mark.covers("schema:restatement_judge")
def test_restatement_judge(check_contract):
    check_contract(
        "restatement_judge",
        {"answers": [{"id": "a", "same_as": "b"}]},
        missing="answers",
        wrong=("answers", [{"id": "a"}]))


@pytest.mark.covers("schema:plan_item_checker")
def test_plan_item_checker(check_contract):
    conflict = {"item_index": 0, "item_quote": "keep x", "subtask_id":
                "test-001", "field": "intent", "plan_quote": "remove x",
                "kind": "preserve_vs_change", "test_file": ""}
    check_contract(
        "plan_item_checker",
        {"conflicts": [conflict]},
        missing="conflicts",
        wrong=("conflicts", [{**conflict, "item_index": -1}]))


@pytest.mark.covers("schema:contract_extractor")
def test_contract_extractor(check_contract):
    check_contract(
        "contract_extractor",
        {"counterpart_sid": None, "literal": "/v1/items",
         "literal_kind": "route_path", "symbol": None},
        missing="symbol",
        wrong=("literal_kind", "number"))


@pytest.mark.covers("schema:no_work_judge")
def test_no_work_judge(check_contract):
    check_contract(
        "no_work_judge",
        {"confirmed": True, "evidence": "already present"},
        missing="evidence",
        wrong=("confirmed", "yes"))


@pytest.mark.covers("schema:delivery_enumerator")
def test_delivery_enumerator(check_contract):
    entry = {"item_index": 0, "checklist_index": 0, "over": "places",
             "set": "call sites",
             "members": [{"path": "src/helper.py", "line": 1,
                          "place": "helper"}],
             "searches": [{"regex": "helper", "pathspec": "src"}]}
    check_contract(
        "delivery_enumerator",
        {"sets": [entry]},
        missing="sets",
        wrong=("sets", [{**entry, "over": "files"}]))


@pytest.mark.covers("schema:delivery_break_check")
def test_delivery_break_check(check_contract):
    check_contract(
        "delivery_break_check",
        {"violates": False, "reason": "holds"},
        missing="reason",
        wrong=("violates", "no"))


_PART = {"requirement": "add helper", "kind": "static", "status": "met",
         "cites": [_CITE]}
_VERDICT = {"item_index": 0, "met": True, "parts": [_PART],
            "evidence": "helper exists"}


@pytest.mark.covers("schema:delivery_judge")
def test_delivery_judge(check_contract):
    # The nested `$defs` part is what rejects the wrong value.
    check_contract(
        "delivery_judge",
        {"verdicts": [_VERDICT]},
        missing="verdicts",
        wrong=("verdicts", [{**_VERDICT,
                             "parts": [{**_PART, "status": "partly"}]}]))


@pytest.mark.covers("schema:delivery_ratchet")
def test_delivery_ratchet(check_contract, leerie, monkeypatch, tmp_path):
    check_contract(
        "delivery_ratchet",
        {"verdicts": [{**_VERDICT, "evidence_files": ["src/helper.py"]}]},
        missing="verdicts",
        wrong=("verdicts", [_VERDICT]))
    # The delivery judge accepts the same verdict without `evidence_files`,
    # so only the derived schema refused it above.
    stub = ClaudeCliStub({"verdicts": [_VERDICT]})
    assert run_claude_p(leerie, monkeypatch, tmp_path, "delivery_judge",
                        stub) == {"verdicts": [_VERDICT]}


@pytest.mark.covers("schema:falsifier")
def test_falsifier(check_contract):
    check_contract(
        "falsifier",
        {"verdict": "could_not_demonstrate", "probe_path": "",
         "case_name": "", "assertion_quote": "", "item_span_quote": "",
         "item_part": "",
         "entry_point": "helper", "observed_deviation": "",
         "untested_scope": [], "stated_by": [], "reading_settled": True,
         "conflicts_with": [], "chosen_limits": [], "reason": "holds"},
        missing="reason",
        wrong=("verdict", "met"))


@pytest.mark.covers("schema:defect_scope_auditor")
def test_defect_scope_auditor(check_contract):
    site = {"file": "src/helper.py", "symbol": "helper",
            "role": "decision_site", "disposition": "fix",
            "resolution_kind": "guard", "extent": "one_place"}
    check_contract(
        "defect_scope_auditor",
        {"applicable": True, "sites": [site],
         "reading": {"kind": "one_reading", "narrow": "", "broad": ""}},
        missing="reading",
        wrong=("sites", [{**site, "resolution_kind": "ignore"}]))


@pytest.mark.covers("schema:task_coverage_judge")
def test_task_coverage_judge(check_contract):
    gap = {"kind": "missing_work", "description": "no test",
           "concrete_evidence": "the task asks for one"}
    check_contract(
        "task_coverage_judge",
        {"task_covered": False, "coverage_gaps": [gap], "rationale": "gap"},
        missing="rationale",
        wrong=("coverage_gaps", [{**gap, "kind": "nitpick"}]))


@pytest.mark.covers("schema:integration_judge")
def test_integration_judge(check_contract):
    defect = {"kind": "dropped_change", "concrete_scenario": "x is lost",
              "location": "src/helper.py:1", "why_broken": "not merged"}
    check_contract(
        "integration_judge",
        {"merge_reviewed": True, "defects": [defect], "rationale": "one"},
        missing="merge_reviewed",
        wrong=("defects", [{**defect, "kind": "style"}]))


@pytest.mark.covers("schema:verifiability_classifier")
def test_verifiability_classifier(check_contract):
    item = {"item_index": 0, "verifiability": "in_tree", "reason": "a file"}
    check_contract(
        "verifiability_classifier",
        {"items": [item]},
        missing="items",
        wrong=("items", [{**item, "verifiability": "maybe"}]))


@pytest.mark.covers("schema:observability_judge")
def test_observability_judge(check_contract):
    part = {"part_index": 0, "observable": "reading", "needs": "",
            "reason": "in the source", "cites": [_CITE]}
    check_contract(
        "observability_judge",
        {"items": [{"item_index": 0, "parts": [part]}]},
        missing="items",
        wrong=("items", [{"item_index": 0,
                          "parts": [{**part, "needs": "a human"}]}]))


@pytest.mark.covers("schema:contradiction_judge")
def test_contradiction_judge(check_contract):
    check_contract(
        "contradiction_judge",
        {"same_entry_point": True, "same_input_by_meaning": True,
         "same_observable": True, "mutually_exclusive": False,
         "needs_new_distinction": False,
         "evidence": [{"test": "code", "quote": "return x"}],
         "explanation": "both hold"},
        missing="explanation",
        wrong=("evidence", []))


@pytest.mark.covers("schema:probe_tradeoff_judge")
def test_probe_tradeoff_judge(check_contract):
    pair = {"kept": 0, "same_entry_point": True, "opposite_outcomes": False,
            "separating_property": "", "line_stated": False,
            "line_side": "neither", "line_exact": False, "task_quote": "",
            "new_quote": "", "kept_quote": "", "same_line_as": "",
            "new_input_has_property": False,
            "kept_input_has_property": False, "new_input_quote": "",
            "kept_input_quote": ""}
    check_contract(
        "probe_tradeoff_judge",
        {"pairs": [pair], "explanation": "no tradeoff"},
        missing="pairs",
        wrong=("pairs", [{**pair, "line_side": "both"}]))


@pytest.mark.covers("schema:probe_objection_judge")
def test_probe_objection_judge(check_contract):
    check_contract(
        "probe_objection_judge",
        {"fails_on": "deviation", "failure_quote": "AssertionError",
         "item_quote": "do x", "explanation": "x is not done"},
        missing="fails_on",
        wrong=("explanation", ""))


@pytest.mark.covers("schema:task_contradiction_judge")
def test_task_contradiction_judge(check_contract):
    check_contract(
        "task_contradiction_judge",
        {"same_behaviour": True, "mutually_exclusive": False,
         "task_quote": "do x", "term": "x", "explanation": "both hold"},
        missing="term",
        wrong=("mutually_exclusive", "no"))
