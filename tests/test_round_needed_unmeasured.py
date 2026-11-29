"""Unmeasured (timed-out) axes are never conformer work (DESIGN §8/§9)."""
from __future__ import annotations


def _to():
    return {"ran": True, "measured": False, "passed": False,
            "unmeasured_reason": "timed_out", "command": "pytest"}


def _green():
    return {"ran": True, "measured": True, "passed": True, "command": "x"}


def _red():
    return {"ran": True, "measured": True, "passed": False, "command": "x"}


def test_blt_section_timed_out_is_unmeasured(leerie):
    out = leerie._format_blt_results_section({"tests": _to()}, "full")
    assert "UNMEASURED" in out and "not yours to run" in out
    assert "attribute failures yourself" not in out


def test_blt_section_missing_runner_keeps_attribution(leerie):
    ax = {"ran": True, "measured": False, "command": "x"}
    out = leerie._format_blt_results_section({"tests": ax}, "full")
    assert "attribute failures yourself" in out


def test_round_needed_predicate(leerie):
    assert not leerie._conformance_round_needed(
        {"build": _green(), "tests": _to()})
    assert leerie._conformance_round_needed(
        {"build": _green(), "tests": _red()})
    assert leerie._conformance_round_needed(
        {"build": _green(), "tests": _green()})
    assert leerie._conformance_round_needed(None)
