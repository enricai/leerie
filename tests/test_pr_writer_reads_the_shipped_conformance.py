"""#676: the PR's conformance notes are the judgment the outcome reads.

Once a later step moved the run branch, the final conformance is decided
again on the tree that ships (`conformance._shipped`). The outcome reads that
record (`_final_defects_record`); the PR writer read only `_final`, found it of
another tree and left every note out. DESIGN §9 *Every test outcome the PR
states was measured on the tree that ships*.
"""
from __future__ import annotations

import types

PASS_TREE = "a" * 40      # the tree the pass measured
SHIP_TREE = "b" * 40      # the tree the run branch ships
EARLIER_TREE = "c" * 40   # a tree between them


def _axis(passed: bool = True, **kw) -> dict:
    return {"ran": True, "passed": passed, "command": kw.get("command", ""),
            "summary": kw.get("summary", "")}


def _result(residual_rule: str, lint_ok: bool = True) -> dict:
    return {
        "build": _axis(),
        "lint": _axis(lint_ok, command="ruff check .",
                      summary="" if lint_ok else "src.py:5: E501"),
        "tests": _axis(),
        "rule_violations_residual": [
            {"rule": residual_rule, "why_not_fixed": f"why {residual_rule}"}],
    }


def _final() -> dict:
    return {"result": _result("pass-rule"), "tree_sha": PASS_TREE,
            "warnings": ["unfixed after the last round — handed to the "
                         "delivery re-drive: [x] src.py:1: old case"]}


def _shipped(tree: str, **extra) -> dict:
    return {"sha": "d" * 40, "tree": tree,
            "result": _result("shipped-rule", lint_ok=False),
            "residual_defects": [], **extra}


def _st(conformance: dict) -> types.SimpleNamespace:
    # A State always has its run's id and directory; none here, so no run
    # repository is read (`_run_repo_rev` -> "").
    return types.SimpleNamespace(data={"conformance": conformance},
                                 run_id="r", run_dir=None)


def test_moved_tree_shows_the_redecision_of_the_shipping_tree(leerie):
    st = _st({"_final": _final(), "_shipped": _shipped(SHIP_TREE)})
    out = leerie._final_conformance_payload(st, SHIP_TREE)
    assert out == {
        "residuals": [{"rule": "shipped-rule",
                       "why_not_fixed": "why shipped-rule"}],
        "failed_axes": [{"axis": "lint", "command": "ruff check .",
                         "summary": "src.py:5: E501"}],
        # The pass's warnings are of the pass's tree and never shown beside
        # the re-decision's result.
        "warnings": [],
    }
    # One source of truth: the payload's record is the one the outcome reads.
    rec, tree = leerie._final_defects_record(st)
    assert rec is st.data["conformance"]["_shipped"] and tree == SHIP_TREE


def test_crashed_redecision_falls_back_to_the_pass_of_the_shipping_tree(leerie):
    st = _st({"_final": {**_final(), "tree_sha": SHIP_TREE},
              "_shipped": {"sha": "d" * 40, "tree": SHIP_TREE,
                           "error": "WorkerError: boom"}})
    out = leerie._final_conformance_payload(st, SHIP_TREE)
    assert out["residuals"] == [{"rule": "pass-rule",
                                 "why_not_fixed": "why pass-rule"}]
    assert out["failed_axes"] == []
    assert out["warnings"] == _final()["warnings"]


def test_crashed_redecision_and_pass_of_another_tree_is_left_out(leerie):
    st = _st({"_final": _final(),
              "_shipped": {"sha": "d" * 40, "tree": SHIP_TREE,
                           "error": "WorkerError: boom"}})
    assert leerie._final_conformance_payload(st, SHIP_TREE) is None


def test_redecision_of_an_earlier_tree_is_left_out(leerie):
    st = _st({"_final": _final(), "_shipped": _shipped(EARLIER_TREE)})
    assert leerie._final_conformance_payload(st, SHIP_TREE) is None


def test_clean_redecision_says_nothing_even_when_the_pass_had_residuals(leerie):
    clean = _shipped(SHIP_TREE)
    clean["result"] = {"build": _axis(), "lint": _axis(), "tests": _axis(),
                       "rule_violations_residual": []}
    st = _st({"_final": {**_final(), "tree_sha": SHIP_TREE},
              "_shipped": clean})
    assert leerie._final_conformance_payload(st, SHIP_TREE) is None
