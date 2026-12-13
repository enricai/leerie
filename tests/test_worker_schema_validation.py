"""Each worker schema, through the real `claude_p` and a CLI-contract stub
(tests/claude_cli_stub.py): a conforming output comes back by value, a
non-conforming one is refused after the one retry. Payloads are synthetic.
"""
from __future__ import annotations

import copy
import json

import pytest

from tests.claude_cli_stub import ClaudeCliStub, run_claude_p
from tests.conftest import HAS_JSONSCHEMA

pytestmark = pytest.mark.skipif(
    not HAS_JSONSCHEMA, reason="the CLI stub validates with jsonschema")


@pytest.fixture
def check_contract(leerie, monkeypatch, tmp_path):
    """Run one schema's three cases: `valid` is returned by value; `valid`
    without its `missing` field, and with `wrong`'s value in that field, are
    each refused after two invocations."""
    def check(key: str, valid: dict, *, missing: str,
              wrong: tuple[str, object]) -> None:
        stub = ClaudeCliStub(valid)
        result = run_claude_p(leerie, monkeypatch, tmp_path, key, stub)
        assert result == valid
        assert stub.invocations == 1
        assert stub.schemas[0] == leerie.SCHEMAS[key]

        without = copy.deepcopy(valid)
        del without[missing]
        field, value = wrong
        assert field in valid
        for invalid in (without, {**valid, field: value}):
            stub = ClaudeCliStub(invalid)
            with pytest.raises(leerie.WorkerError,
                               match="no structured_output"):
                run_claude_p(leerie, monkeypatch, tmp_path, key, stub)
            assert stub.invocations == 2
            assert "YOUR PREVIOUS ATTEMPT FAILED" in stub.prompts[1]
    return check


def test_stub_validates_against_the_argv_schema(leerie, monkeypatch, tmp_path):
    """Control: with the argv's schema swapped and `SCHEMAS` left alone, a
    payload `SCHEMAS` accepts is refused and one only the argv accepts comes
    back."""
    build = leerie._contained_claude_argv
    swapped = json.dumps({"type": "object", "required": ["only_in_argv"]})

    def build_with_swapped_schema(**kwargs):
        return build(**{**kwargs, "schema": swapped})

    monkeypatch.setattr(leerie, "_contained_claude_argv",
                        build_with_swapped_schema)

    stub = ClaudeCliStub({"score": 0.5})
    with pytest.raises(leerie.WorkerError):
        run_claude_p(leerie, monkeypatch, tmp_path, "fit_judge", stub)
    assert stub.invocations == 2
    assert stub.schemas[0] == json.loads(swapped)

    stub = ClaudeCliStub({"only_in_argv": 1})
    assert run_claude_p(leerie, monkeypatch, tmp_path, "fit_judge",
                        stub) == {"only_in_argv": 1}


@pytest.mark.covers("schema:forbidden_command_extractor")
def test_forbidden_command_extractor(check_contract):
    check_contract(
        "forbidden_command_extractor",
        {"forbidden_commands": [{"command": "make deploy",
                                 "evidence_quote": "never run make deploy",
                                 "scope": "any"}]},
        missing="forbidden_commands",
        wrong=("forbidden_commands", "make deploy"))


@pytest.mark.covers("schema:classifier")
def test_classifier(check_contract):
    check_contract(
        "classifier",
        {"categories": ["testing"],
         "span_dispositions": [{"span": "s1", "disposition": "items",
                                "reason": "asks for a test"}],
         "section_roles": [{"section": "Scope", "role": "requirement",
                            "reason": "states the work"}],
         "required_items": [{"item": "add a test", "span": "s1",
                             "verifiability": "tree"}]},
        missing="required_items",
        wrong=("categories", "testing"))


@pytest.mark.covers("schema:planner")
def test_planner(check_contract):
    check_contract(
        "planner",
        {"domain": "testing", "status": "ready", "blocker_kind": "none",
         "subtasks": [{"id": "test-001", "title": "Add a test",
                       "success_criteria_seed": "it runs",
                       "change_shape": "point", "independent_sites": False,
                       "change_kind": "test"}]},
        missing="subtasks",
        wrong=("status", "done"))


@pytest.mark.covers("schema:reconciler")
def test_reconciler(check_contract):
    check_contract(
        "reconciler",
        {"added_subtasks": [], "added_requires": [], "tag_ops": [],
         "renames": [{"sid": "test-001", "from": "a", "to": "b"}],
         "dependency_edges": [], "merged_subtasks": []},
        missing="dependency_edges",
        wrong=("renames", {}))


@pytest.mark.covers("schema:implementer")
def test_implementer(check_contract):
    check_contract(
        "implementer",
        {"subtask_id": "test-001", "status": "complete"},
        missing="status",
        wrong=("status", "finished"))


@pytest.mark.covers("schema:integrator")
def test_integrator(check_contract):
    check_contract(
        "integrator",
        {"incoming_subtask": "test-001", "status": "resolved"},
        missing="incoming_subtask",
        wrong=("status", "merged"))


@pytest.mark.covers("schema:rebaser")
def test_rebaser(check_contract):
    check_contract(
        "rebaser",
        {"status": "rebased", "final_branch_state": "clean on main"},
        missing="final_branch_state",
        wrong=("status", "done"))


@pytest.mark.covers("schema:conformer")
def test_conformer(check_contract):
    axis = {"ran": True, "passed": True, "command": "make check"}
    check_contract(
        "conformer",
        {"subtask_id": "test-001", "rules_files_read": ["CONTRIBUTING.md"],
         "rule_violations": [], "file_updates": [], "build": axis,
         "lint": axis, "tests": axis, "summary": "conforms",
         "solution_defects": []},
        missing="solution_defects",
        wrong=("tests", {**axis, "passed": "yes"}))


@pytest.mark.covers("schema:judge")
def test_judge(check_contract):
    check_contract(
        "judge",
        {"passed": True,
         "dimensions": {"schema_ok": True, "factual_ok": True,
                        "hallucination_ok": True},
         "rationale": "matches", "suggested_fixes": []},
        missing="dimensions",
        wrong=("passed", "true"))


@pytest.mark.covers("schema:patch_generator")
def test_patch_generator(check_contract):
    check_contract(
        "patch_generator",
        {"anchor": "old line", "replacement": "new line"},
        missing="anchor",
        wrong=("replacement", 7))


@pytest.mark.covers("schema:pr_writer")
def test_pr_writer(check_contract):
    check_contract(
        "pr_writer",
        {"title": "Add a test", "body": "Adds one test.",
         "used_template": None},
        missing="used_template",
        wrong=("title", ""))


@pytest.mark.covers("schema:dep_capture")
def test_dep_capture(check_contract):
    check_contract(
        "dep_capture",
        {"setup_packages": ["libpq-dev"]},
        missing="setup_packages",
        wrong=("setup_packages", "libpq-dev"))


@pytest.mark.covers("schema:provision")
def test_provision(check_contract):
    check_contract(
        "provision",
        {"recipe": [{"kind": "install", "command": ["make", "deps"],
                     "working_dir": "."}]},
        missing="recipe",
        wrong=("recipe", [{"kind": "install", "command": "make deps",
                           "working_dir": "."}]))


@pytest.mark.covers("schema:blt_discovery")
def test_blt_discovery(check_contract):
    axis = {"command": "make check", "evidence": "check:",
            "source_file": "Makefile", "source": "Makefile",
            "omitted_options": [], "install": [["make", "deps"]]}
    check_contract(
        "blt_discovery",
        {"build": axis, "lint": axis, "test": axis},
        missing="lint",
        wrong=("test", {**axis, "install": "make deps"}))


@pytest.mark.covers("schema:tool_discovery")
def test_tool_discovery(check_contract):
    check_contract(
        "tool_discovery",
        {"tools": [{"tool": "node", "version": "lts",
                    "evidence": "package.json"}]},
        missing="tools",
        wrong=("tools", [{"tool": "node", "version": "newest",
                          "evidence": "package.json"}]))


@pytest.mark.covers("schema:plan_overlap_judge")
def test_plan_overlap_judge(check_contract):
    check_contract(
        "plan_overlap_judge",
        {"collisions": [{"a_sid": "test-001", "b_sid": "test-002",
                         "artifact": "tests/test_x.py",
                         "resolution": "merge", "reason": "same file"}]},
        missing="collisions",
        wrong=("collisions", {}))


@pytest.mark.covers("schema:satisfied_probe")
def test_satisfied_probe(check_contract):
    check_contract(
        "satisfied_probe",
        {"satisfied": False, "evidence": "no such test"},
        missing="evidence",
        wrong=("satisfied", "no"))


@pytest.mark.covers("schema:artifact_registry")
def test_artifact_registry(check_contract):
    check_contract(
        "artifact_registry",
        {"artifacts": [{"description": "the helper", "tag": "helper",
                        "path": "src/helper.py"}]},
        missing="artifacts",
        wrong=("artifacts", [{"description": "", "tag": "helper",
                              "path": "src/helper.py"}]))


@pytest.mark.covers("schema:fit_judge")
def test_fit_judge(check_contract):
    check_contract(
        "fit_judge",
        {"score": 0.75},
        missing="score",
        wrong=("score", "high"))


@pytest.mark.covers("schema:splitter")
def test_splitter(check_contract):
    check_contract(
        "splitter",
        {"children": [{"id": "test-001a", "title": "First half",
                       "success_criteria_seed": "it runs"}]},
        missing="children",
        wrong=("children", [{"id": "test-001a"}]))


@pytest.mark.covers("schema:adherence_judge")
def test_adherence_judge(check_contract):
    check_contract(
        "adherence_judge",
        {"user_prescribed_a_procedure": False, "instruction_adherence": 9,
         "violations": [], "rationale": "nothing prescribed"},
        missing="violations",
        wrong=("instruction_adherence", 11))


@pytest.mark.covers("schema:classification_judge")
def test_classification_judge(check_contract):
    check_contract(
        "classification_judge",
        {"categories_reviewed": ["testing"], "miscategorizations": [],
         "rationale": "fits"},
        missing="rationale",
        wrong=("categories_reviewed", "testing"))


@pytest.mark.covers("schema:wiring_judge")
def test_wiring_judge(check_contract):
    check_contract(
        "wiring_judge",
        {"plan_reviewed": True, "wiring_defects": [], "rationale": "wired"},
        missing="plan_reviewed",
        wrong=("wiring_defects", "none"))


@pytest.mark.covers("schema:provision_judge")
def test_provision_judge(check_contract):
    check_contract(
        "provision_judge",
        {"recipe_reviewed": True, "recipe_failures": [],
         "rationale": "installs cleanly"},
        missing="recipe_failures",
        wrong=("recipe_reviewed", "yes"))
