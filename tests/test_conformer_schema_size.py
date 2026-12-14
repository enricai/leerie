"""N29 follow-up — `SCHEMAS['conformer']`'s dumped (wire) size stays below
the pre-flatten shape's, and the shrunk schema still validates (and still
rejects) the payloads it did before the flatten.

Distinct from `tests/test_conformer_schema_shrink.py`, which pins the
*source*-byte size (`ast.get_source_segment` on the literal dict) against
`plan_overlap_judge`'s own source size. This file owns the plain
`len(json.dumps(...))` wire metric, the accept/reject validity contract,
and the run-summary "schema(s) fell back to post-hoc validation" line.

**Metric discipline — this file previously had none, and was vacuous.**
It asserted `len(json.dumps(conformer)) < 4844`, but 4,844 is
`plan_overlap_judge`'s *source*-byte size; its dumped size is 894. The
conformer dumps to 2,450 now and 2,722 pre-fix, so the assertion PASSED on
the exact schema N29 was written to fix. Its two "falsification" tests
compared 6,219 against 4,844 — constant against constant, with no schema
involved at all. Measured 2026-08-12:

    schema                       dumped   source
    conformer  (pre-fix)          2722     6219
    conformer  (current)          2450     4114
    plan_overlap_judge             894     4844

The rule now: **every assertion in this file measures a real schema, and
the bound is one a real regression crosses.** A source-byte threshold may
not be applied to a wire-byte measurement, in either direction.
"""
from __future__ import annotations

import copy
import inspect
import json

import pytest

# Bound for the WIRE metric, sitting between the current shape and the
# pre-flatten reconstruction so reverting the flatten crosses it.
# Re-measured 2026-10-01 when the risk-register change added two
# `solution_defects` kinds and `risk_dispositions` (DESIGN §9
# *Self-reported risk is routed, not read*): current 2,690, reconstruction
# 2,829 (displacing 2,544 / 2,683 measured at the pre-change HEAD with
# this file's own metrics; the real 7721a6e~1 pre-flatten literal dumps
# to 2,722, carrying descriptions the reconstruction drops). Deliberately
# NOT plan_overlap_judge's 894 — the conformer legitimately carries more
# fields, and the work order's ~4.8K bracket was a source-byte figure that
# belongs to the sibling file. Re-measured 2026-11-03, when the three BLT axes
# became one `$defs` shape and `production_evidence` gained
# `unexercisable_resource`: current 2,431, reconstruction (its `$ref`s
# inlined, as the pre-flatten literal had them) 2,875. Re-measured
# 2026-11-12, when `set_aside` was added (DESIGN §11 *Intent conflicts are
# settled with evidence, else asked*): current 2,658. Re-measured 2026-12-14,
# when `solution_defects` gained `cause_paths` and the `rule_violations`
# `status`/`axis` and `file_updates` `kind` enums left the wire (their values
# are `_expand_conformer_output`'s; DESIGN §9 *A defect's location is typed*;
# #1176): current 2,708, reconstruction 3,246.
_MAX_DUMPED_BYTES = 2750

# Same discipline for the hardened form the grammar compiler actually
# sees — except this bound IS the measured failure point, not a margin
# between shapes: the pre-N29 schema hardened to 3,178 bytes and the
# compiler rejected it ("The compiled grammar is too large"), so reaching
# this number is the measured regression itself. Current, re-measured
# 2026-10-01 with the risk-register fields: 3,143, displacing 2,991 /
# 3,217 (current / reconstruction at the pre-change HEAD, this file's
# own metrics) — every byte added to SCHEMAS["conformer"] now spends
# from a ~35-byte margin, and sizes inside (3,143, 3,178) are UNTESTED
# against the compiler: the bound only proves reaching 3,178 fails, not
# that 3,170 compiles. See _risk_dispositions_schema's docstring for
# the shapes rejected as unaffordable. Re-measured 2026-11-03 with the
# BLT `$defs` shape and `unexercisable_resource`: 2,826 (reconstruction
# 3,441) — the one shape alone takes 3,143 to 2,754, the new field adds
# 72 (on the old shape it reached 3,215, over the bound). Re-measured
# 2026-11-12 with `set_aside`: 3,097 — with an enum on its `reason_kind` and
# an `item_index` it would be 3,226, over the bound (`_set_aside_schema`).
# Re-measured 2026-12-14: 3,170 before #1176; `cause_paths` alone makes it
# 3,248, over the bound, so the three enums `_expand_conformer_output`
# already decides left the wire to pay for it: 3,154 (reconstruction 3,863).
_MAX_HARDENED_BYTES = 3178


def _unflattened_conformer(schema: dict) -> dict:
    """Reconstruct the PRE-N29 shape from the current schema.

    A real schema whose size is really measured, rather than a hard-coded
    byte count — so `test_flatten_is_what_keeps_it_under_the_bound` fails if
    someone reverts the flatten, which a constant-vs-constant comparison
    cannot do. Mirrors `_expand_conformer_output`'s mapping in reverse:
    `rule_violations` splits back into fixed/residual arrays and
    `file_updates` into docs/tests arrays.
    """
    node = copy.deepcopy(schema)
    props = node["properties"]
    # The pre-N29 literal had no `$defs`: each axis carried its shape inline.
    defs = node.pop("$defs", {})
    for k, v in list(props.items()):
        ref = v.get("$ref", "") if isinstance(v, dict) else ""
        if ref.startswith("#/$defs/"):
            props[k] = copy.deepcopy(defs[ref.rsplit("/", 1)[1]])
    rv_items = props.pop("rule_violations")["items"]
    fu_items = props.pop("file_updates")["items"]
    rv_p, fu_p = rv_items["properties"], fu_items["properties"]

    props["rule_violations_fixed"] = {
        "type": "array",
        "items": {"type": "object", "required": ["rule"], "properties": {
            "rule": rv_p["rule"], "fix": rv_p["fix"],
            "evidence": rv_p["evidence"]}}}
    props["rule_violations_residual"] = {
        "type": "array",
        "items": {"type": "object", "required": ["rule"], "properties": {
            "rule": rv_p["rule"], "why_not_fixed": rv_p["why_not_fixed"]}}}
    file_arr = {
        "type": "array",
        "items": {"type": "object", "required": ["path", "reason"],
                  "properties": {"path": fu_p["path"],
                                 "reason": fu_p["reason"]}}}
    props["docs_updates"] = file_arr
    props["tests_updates"] = copy.deepcopy(file_arr)

    node["required"] = [r for r in node["required"]
                        if r not in ("rule_violations", "file_updates")]
    node["required"] += ["rule_violations_fixed", "rule_violations_residual"]
    return node


def test_conformer_dumped_size_below_bound(leerie):
    size = len(json.dumps(leerie.SCHEMAS["conformer"]))
    assert size < _MAX_DUMPED_BYTES, (
        f"SCHEMAS['conformer'] dumps to {size} bytes, at or above the "
        f"{_MAX_DUMPED_BYTES}-byte bound. The conformer is the largest "
        "schema in the file and the one the strict-output grammar compiler "
        "has actually rejected (DESIGN §7); growth here is what N29 fixed.")


def test_flatten_is_what_keeps_it_under_the_bound(leerie):
    """Falsification, against a measured schema rather than a constant.

    Un-flattening the two discriminated arrays must push the wire size back
    over the bound — otherwise the bound is not measuring the thing N29
    changed, which is exactly how the previous version of this file passed
    on the pre-fix schema.
    """
    reverted = len(json.dumps(_unflattened_conformer(leerie.SCHEMAS["conformer"])))
    assert reverted > _MAX_DUMPED_BYTES, (
        f"the pre-flatten shape dumps to {reverted} bytes, still under the "
        f"{_MAX_DUMPED_BYTES}-byte bound — the bound no longer discriminates "
        "between the flattened and un-flattened schema, so it proves nothing")


def test_bound_is_not_a_source_byte_figure(leerie):
    """Guard against re-importing a source-byte threshold into this file.

    `plan_overlap_judge`'s source size (4,844) is ~5.4x its dumped size
    (894). Any bound here that is anywhere near a source figure is a sign
    the two metrics have been crossed again.
    """
    pojd = len(json.dumps(leerie.SCHEMAS["plan_overlap_judge"]))
    assert pojd < 1500, (
        "plan_overlap_judge's dumped size moved; re-derive the note above "
        "rather than assuming the old measurements still hold")
    assert _MAX_DUMPED_BYTES < 4844, (
        "the bound is at or above plan_overlap_judge's SOURCE size — the "
        "exact conflation this file was rewritten to remove")


def _valid_conformer_payload() -> dict:
    """A representative wire-shape conformer payload: BLT axes,
    solution_defects, rule_violations, file_updates, confidence."""
    return {
        "subtask_id": "feat-001",
        "rules_files_read": ["CLAUDE.md"],
        "rule_violations": [
            {"status": "fixed", "rule": "no bare except", "fix": "narrowed",
             "evidence": "src/x.py:10"},
            {"status": "residual", "rule": "no print statements",
             "why_not_fixed": "user-facing CLI output"},
        ],
        "file_updates": [
            {"kind": "docs", "path": "docs/API.md", "reason": "new flag"},
            {"kind": "tests", "path": "tests/test_x.py", "reason": "coverage"},
        ],
        "build": {"ran": True, "passed": True, "command": "make", "summary": ""},
        "lint": {"ran": True, "passed": True, "command": "ruff", "summary": ""},
        "tests": {"ran": True, "passed": True, "command": "pytest", "summary": ""},
        "summary": "clean",
        "solution_defects": [],
        "confidence": {
            "conformance": 9.5,
            "basis": "build/lint/tests all ran and passed",
        },
    }


def test_valid_payload_validates_against_shrunk_schema(leerie):
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(_valid_conformer_payload(), leerie.SCHEMAS["conformer"])


@pytest.mark.parametrize("missing_field", ["subtask_id", "solution_defects"])
def test_payload_missing_a_required_gating_field_is_rejected(leerie, missing_field):
    """Removing a required gating field (subtask_id or solution_defects,
    both consumed by check_conformer_output/_validate_conformance_result)
    must still raise ValidationError — proving the shrink came from
    restructuring/flattening rather than dropping fields the checks need."""
    jsonschema = pytest.importorskip("jsonschema")
    payload = _valid_conformer_payload()
    del payload[missing_field]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(payload, leerie.SCHEMAS["conformer"])


def test_hardened_wire_form_also_stays_small(leerie):
    """The strict-output proxy's `strict:true` rewrite is what actually
    reaches the grammar compiler, so it gets its own bound — measured on
    real shapes (current 2,826; this file's reconstruction hardens to
    3,441; the real 7721a6e~1 pre-flatten literal to exactly 3,178, the
    bound) rather than against the old 6,219 source-byte figure, which
    every hardened form trivially cleared."""
    node = copy.deepcopy(leerie.SCHEMAS["conformer"])
    leerie._strictify_schema(node)
    hardened_size = len(json.dumps(node))
    assert hardened_size < _MAX_HARDENED_BYTES, (
        f"hardened conformer schema is {hardened_size} bytes, at or above "
        f"the {_MAX_HARDENED_BYTES}-byte bound")

    reverted = _unflattened_conformer(leerie.SCHEMAS["conformer"])
    leerie._strictify_schema(reverted)
    assert len(json.dumps(reverted)) > _MAX_HARDENED_BYTES, (
        "the hardened bound does not discriminate the pre-flatten shape")


def test_run_summary_reports_fallback_count_via_source_inspection(leerie):
    """The 'N schema(s) fell back to post-hoc validation' run-summary line
    already exists (per the work order's own correction) — confirm it's
    still present rather than re-adding duplicate coverage for it."""
    src = inspect.getsource(leerie)
    assert "schema(s) fell back to post-hoc" in src
    assert "fell_back" in src
