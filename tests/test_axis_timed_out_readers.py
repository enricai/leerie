"""Readers honour a typed `timed_out` unmeasured axis (clean / residual / wording)."""
from __future__ import annotations


def _ax(**kw):
    return {"ran": True, "passed": False, "measured": False,
            "unmeasured_reason": "timed_out", "timeout_sec": 30, **kw}


def test_timed_out_axis_detected(leerie):
    assert leerie._axis_timed_out(_ax())
    assert not leerie._axis_timed_out(_ax(deps_failed=True))
    assert not leerie._axis_timed_out(_ax(unmeasured_reason="no_runner"))


def test_reason_text(leerie):
    assert "timed out within the 30s" in leerie._unmeasured_reason_text(_ax())
    assert leerie._unmeasured_reason_text(
        {"ran": True, "measured": False}) == "runner not available"


def test_residual_wording(leerie):
    out = leerie._summarize_residuals({"tests": _ax()})
    assert any("tests: not measured (timed out" in s for s in out)
