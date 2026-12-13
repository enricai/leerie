"""The coverage ratchet cap, driven at and past its boundary through the code
that reads it (DESIGN §9).

The measurement, B* confirm and install caps are covered by the tests that
already execute them; find them by their `covers("cap:<name>")` marks.
"""
from __future__ import annotations

import types

import pytest


@pytest.mark.covers("cap:ci_coverage_epsilon_pct")
@pytest.mark.parametrize("final,green", [
    (91.25, True),     # a drop of exactly epsilon is rounding
    (91.2499, False),  # any more is a regression
])
def test_the_coverage_ratchet_fires_only_past_epsilon(leerie, final, green):
    key = "src/**/*.ts|branches"
    rec = {"id": "cov", "selected": True, "ratchet": "coverage", "cwd": ".",
           "coverage": {"thresholds": [
               {"glob": "src/**/*.ts", "metric": "branches", "min": 95}]},
           "base": {"coverage": {key: 91.5}}}
    st = types.SimpleNamespace(data={"ci_parity": {
        "checks": [rec],
        "measured": {"head": {"results": {
            "cov": {"rc": 0, "coverage": {key: final}}}}}}})
    note = {"kind": "ci_check", "id": "cov", "why": "coverage_ratchet",
            "key": "n"}
    got = leerie._redrive_checks_read(
        st, {**leerie.DEFAULT_CAPS, "ci_coverage_epsilon_pct": 0.25}, [note], "head",
        ["src/lib/a.ts"])
    assert got == {"n": {"green": green, "diagnostics": []}}
