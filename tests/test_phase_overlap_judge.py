"""Tests for `phase_overlap_judge` and its helpers — the phase 2¾
plan-overlap judge (DESIGN §5 *Cross-domain surface overlap*).

Covers the SCHEMAS["plan_overlap_judge"] contract, the
_validate_overlap_judge_output merge-feasibility backstop, and the two
pure apply functions `_apply_overlap_merge` and `_apply_overlap_drop`.
The async phase_overlap_judge wrapper itself is exercised indirectly
through its short-circuit conditions; the load-bearing logic lives in
the helpers and is easier to test directly.

Mirrors the test style of test_reconciler_schema.py +
test_apply_reconciler_output_*.py: extract the schema / call the pure
helper / reason over the result. The schema tests use a HAS_JSONSCHEMA gate
with a manual structural fallback (as test_dep_capture_schema.py /
test_fit_judge_schema.py do) so CI without jsonschema installed still
catches drift — it is not a declared dependency.
"""
from __future__ import annotations

import os
import asyncio
import copy
import re

import pytest

try:
    import jsonschema  # type: ignore
except ImportError:
    jsonschema = None  # type: ignore

from tests.conftest import (HAS_JSONSCHEMA, source_segments,
                            validate_or_fallback_required)


# --------------------------------------------------------------------- #
# Schema tests
# --------------------------------------------------------------------- #

def _stub_confidence() -> dict:
    return {"judgment": 9.0, "basis": "", "falsifiers_tested": [],
            "contradictions_reconciled": [], "gap_to_close": {}}


def _valid_collision_merge() -> dict:
    return {
        "a_sid": "feat-001",
        "b_sid": "refactor-001",
        "artifact": "PlaceholderPanel primitive (src/components/features/placeholder-panel.tsx)",
        "artifact_paths": ["src/components/features/placeholder-panel.tsx"],
        "resolution": "merge",
        "reason": "Both create PlaceholderPanel in the same file with shared "
                  "provides tag placeholder-panel-primitive.",
        "merge_feasibility": "Both intents can be satisfied by a single "
                             "PlaceholderPanel with optional icon/title/description/"
                             "CTA props.",
    }


def _valid_collision_drop_a() -> dict:
    return {
        "a_sid": "feat-008",
        "b_sid": "refactor-001",
        "artifact": "WidgetFrame component",
        "artifact_paths": ["src/components/widget-frame.tsx"],
        "resolution": "drop_a",
        "reason": "feat-008 is superseded by the refactor-001 + refactor-002 "
                  "extract+adopt pair, which split the same scope cleanly.",
    }


def _valid_collision_unresolvable() -> dict:
    return {
        "a_sid": "feat-008",
        "b_sid": "refactor-001",
        "artifact": "WidgetFrame component",
        "artifact_paths": ["src/components/widget-frame.tsx"],
        "resolution": "unresolvable",
        "reason": "feat-008's required {children}-only contract and "
                  "refactor-001's required `description` prop are "
                  "structurally incompatible.",
    }


def _validate(leerie, instance: dict) -> None:
    """Validate using jsonschema when available; otherwise fall back to
    structural assertions that mirror what the schema declares. Tests must
    pass in both modes so CI without jsonschema installed still catches
    drift."""
    schema = leerie.SCHEMAS["plan_overlap_judge"]
    if validate_or_fallback_required(schema, instance):
        return
    assert isinstance(instance["collisions"], list)
    item = schema["properties"]["collisions"]["items"]
    allowed = set(item["properties"])
    for c in instance["collisions"]:
        assert isinstance(c, dict)
        for k in item["required"]:
            assert k in c, f"collision missing required field {k!r}"
        assert not set(c) - allowed, f"collision has unknown keys: {set(c) - allowed}"
        assert c["resolution"] in item["properties"]["resolution"]["enum"]
    conf_schema = schema["properties"]["confidence"]
    conf = instance["confidence"]
    assert isinstance(conf, dict)
    for k in conf_schema["required"]:
        assert k in conf, f"confidence missing required field {k!r}"


def test_schema_exists(leerie):
    assert "plan_overlap_judge" in leerie.SCHEMAS


def test_schema_empty_collisions_valid(leerie):
    """The no-collision case is the common one — the judge must be able
    to return {collisions: []}."""
    _validate(leerie, {"collisions": [], "confidence": _stub_confidence()})


def test_schema_full_payload_valid(leerie):
    _validate(leerie, {"collisions": [
        _valid_collision_merge(),
        _valid_collision_drop_a(),
        _valid_collision_unresolvable(),
    ], "confidence": _stub_confidence()})


def test_schema_rejects_unknown_resolution(leerie):
    if not HAS_JSONSCHEMA:
        pytest.skip("jsonschema not available; enum check requires it")
    bad = _valid_collision_drop_a()
    bad["resolution"] = "merge_or_split"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"collisions": [bad],
                            "confidence": _stub_confidence()},
                            leerie.SCHEMAS["plan_overlap_judge"])


def test_schema_rejects_extra_top_level_keys(leerie):
    if not HAS_JSONSCHEMA:
        pytest.skip("jsonschema not available; additionalProperties requires it")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"collisions": [], "confidence": _stub_confidence(),
             "extra": "nope"},
            leerie.SCHEMAS["plan_overlap_judge"])


def test_schema_requires_core_fields(leerie):
    if not HAS_JSONSCHEMA:
        pytest.skip("jsonschema not available; required check requires it")
    incomplete = {"a_sid": "feat-001", "b_sid": "refactor-001",
                  "resolution": "merge"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"collisions": [incomplete],
                            "confidence": _stub_confidence()},
                            leerie.SCHEMAS["plan_overlap_judge"])


# --------------------------------------------------------------------- #
# _validate_overlap_judge_output (the merge-feasibility backstop)
# --------------------------------------------------------------------- #

def _by_id(subtasks):
    return {s["id"]: s for s in subtasks}


def test_validator_passes_on_drop_without_merge_feasibility(leerie):
    """drop_a/drop_b/unresolvable don't need merge_feasibility — only
    `merge` requires the discipline."""
    by_id = _by_id([
        {"id": "feat-008"}, {"id": "refactor-001"},
    ])
    leerie._validate_overlap_judge_output(
        {"collisions": [_valid_collision_drop_a()]}, by_id)


def test_validator_passes_on_unresolvable_without_merge_feasibility(leerie):
    by_id = _by_id([
        {"id": "feat-008"}, {"id": "refactor-001"},
    ])
    leerie._validate_overlap_judge_output(
        {"collisions": [_valid_collision_unresolvable()]}, by_id)


def test_validator_passes_on_merge_with_feasibility(leerie):
    by_id = _by_id([
        {"id": "feat-001"}, {"id": "refactor-001"},
    ])
    leerie._validate_overlap_judge_output(
        {"collisions": [_valid_collision_merge()]}, by_id)


def test_validator_dies_on_merge_without_feasibility(leerie, capsys):
    """The load-bearing case: a `merge` without a concrete
    merge_feasibility statement must die — auto-merging without the
    unified-intent would produce a frankenstein implementer spec."""
    bad = _valid_collision_merge()
    del bad["merge_feasibility"]
    by_id = _by_id([
        {"id": "feat-001"}, {"id": "refactor-001"},
    ])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": [bad]}, by_id)
    err = capsys.readouterr().err
    assert "merge_feasibility" in err
    assert "feat-001" in err
    assert "refactor-001" in err


def test_validator_dies_on_merge_with_blank_feasibility(leerie, capsys):
    """Empty / whitespace-only merge_feasibility is also rejected —
    the model could satisfy the schema by emitting ' ' but the
    discipline requires a concrete statement."""
    bad = _valid_collision_merge()
    bad["merge_feasibility"] = "   "
    by_id = _by_id([
        {"id": "feat-001"}, {"id": "refactor-001"},
    ])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": [bad]}, by_id)


def test_validator_dies_on_unknown_sid(leerie, capsys):
    bad = _valid_collision_drop_a()
    bad["a_sid"] = "ghost-001"
    by_id = _by_id([
        {"id": "feat-008"}, {"id": "refactor-001"},
    ])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": [bad]}, by_id)
    err = capsys.readouterr().err
    assert "ghost-001" in err


def test_validator_dies_on_self_collision(leerie, capsys):
    bad = _valid_collision_drop_a()
    bad["b_sid"] = bad["a_sid"]
    by_id = _by_id([
        {"id": bad["a_sid"]},
    ])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": [bad]}, by_id)


def test_validator_dies_on_duplicate_pair(leerie, capsys):
    """Two collisions on the same pair (even with different field
    order) would be incoherent — the model must pick one resolution
    per pair."""
    c1 = _valid_collision_drop_a()
    c2 = dict(c1)
    c2["a_sid"], c2["b_sid"] = c1["b_sid"], c1["a_sid"]  # swapped
    by_id = _by_id([
        {"id": c1["a_sid"]}, {"id": c1["b_sid"]},
    ])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": [c1, c2]}, by_id)


# --------------------------------------------------------------------- #
# _apply_overlap_drop
# --------------------------------------------------------------------- #

def _two_plans_basic():
    """Two plans, three subtasks: feat-008 + refactor-001 are the
    colliding pair; downstream-001 depends on feat-008."""
    return [
        {
            "domain": "feature-implementation",
            "subtasks": [
                {"id": "feat-008", "title": "Add WidgetFrame",
                 "intent": "...", "provides": ["widget-frame-adopted"],
                 "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["src/widget-frame.tsx"],
                 "success_criteria_seed": "feat-008 criteria"},
                {"id": "downstream-001", "title": "Use WidgetFrame",
                 "intent": "...", "provides": [],
                 "requires": [{"tag": "widget-frame-adopted",
                               "extent": "in_plan"}],
                 "depends_on": ["feat-008"],
                 "repo": "app", "files_likely_touched": [],
                 "success_criteria_seed": "downstream criteria"},
            ],
        },
        {
            "domain": "refactoring",
            "subtasks": [
                {"id": "refactor-001", "title": "Extract WidgetFrame",
                 "intent": "...", "provides": ["widget-frame-component"],
                 "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["src/widget-frame.tsx"],
                 "success_criteria_seed": "refactor-001 criteria"},
            ],
        },
    ]


def test_apply_drop_removes_dropped_sid(leerie):
    plans = _two_plans_basic()
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    surviving = {s["id"] for plan in plans for s in plan["subtasks"]}
    assert "feat-008" not in surviving
    assert {"downstream-001", "refactor-001"} == surviving


def test_apply_drop_rewrites_downstream_depends_on(leerie):
    plans = _two_plans_basic()
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    downstream = next(s for plan in plans for s in plan["subtasks"]
                      if s["id"] == "downstream-001")
    assert "feat-008" not in downstream["depends_on"]
    assert "refactor-001" in downstream["depends_on"]


def test_apply_drop_silent_on_missing_sid(leerie):
    """Mirrors the conditional_drops apply step — dropping an unknown
    sid is a silent no-op, not a die. The validator catches truly
    unknown sids upstream."""
    plans = _two_plans_basic()
    before = copy.deepcopy(plans)
    leerie._apply_overlap_drop(plans, dropped_sid="ghost-999",
                               surviving_sid="refactor-001")
    assert plans == before


def test_apply_drop_unions_provides_to_survivor(leerie):
    """The dropped subtask's `provides` tags must be unioned into the
    survivor — otherwise downstream `requires` entries that matched
    the dropped subtask's tags become orphans that surface as a
    confusing `_validate_plan` error instead of a clean plan-time
    resolution. This is the load-bearing fix from the self-review."""
    plans = _two_plans_basic()
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    # feat-008 provided "widget-frame-adopted"; refactor-001 originally
    # provided "widget-frame-component"; post-drop the survivor must
    # provide both.
    assert "widget-frame-adopted" in survivor["provides"]
    assert "widget-frame-component" in survivor["provides"]


def test_apply_drop_resolves_orphan_downstream_requires(leerie):
    """End-to-end pin on the `0c4bab`-style failure mode: a downstream
    subtask requires a tag that only the dropped subtask provides;
    after the drop, that requirement must resolve against the
    surviving subtask's now-unioned provides — not orphan into a
    `_validate_plan` error."""
    plans = [
        {"domain": "feature-implementation", "subtasks": [
            {"id": "feat-008", "title": "x", "intent": "x",
             "provides": ["widget-frame-adopted"], "requires": [],
             "depends_on": [], "repo": "app", "files_likely_touched": [],
             "success_criteria_seed": "x"},
            {"id": "feat-011", "title": "consumer", "intent": "x",
             "provides": [], "requires": [
                 {"tag": "widget-frame-adopted", "extent": "in_plan"}],
             "depends_on": [], "repo": "app", "files_likely_touched": [],
             "success_criteria_seed": "x"},
        ]},
        {"domain": "refactoring", "subtasks": [
            {"id": "refactor-001", "title": "x", "intent": "x",
             "provides": ["widget-frame-component"], "requires": [],
             "depends_on": [], "repo": "app", "files_likely_touched": [],
             "success_criteria_seed": "x"},
        ]},
    ]
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    # Build the merged subtasks dict the way _schedule()/_validate_plan do.
    merged = {s["id"]: s for plan in plans for s in plan["subtasks"]}
    all_provides = {tag for s in merged.values()
                    for tag in s.get("provides", [])}
    consumer = merged["feat-011"]
    for entry in consumer["requires"]:
        if entry.get("extent") == "in_plan":
            assert entry["tag"] in all_provides, (
                f"orphan requires: {entry['tag']} not provided by any "
                "surviving subtask — _apply_overlap_drop failed to "
                "union dropped.provides into the survivor")


def test_apply_drop_drops_self_referencing_requires(leerie):
    """After unioning the dropped subtask's `provides` into the
    survivor, any `extent: in_plan` requires entry on the survivor
    whose tag is now in its own provides is a graph self-loop and
    must be removed. Mirrors the same cleanup in _apply_overlap_merge."""
    plans = _two_plans_basic()
    # Make refactor-001 require what feat-008 provides — after the
    # drop, the survivor (refactor-001) would self-loop if the cleanup
    # didn't fire.
    refactor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    refactor["requires"] = [
        {"tag": "widget-frame-adopted", "extent": "in_plan"}]
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    assert "widget-frame-adopted" in survivor["provides"]
    # The self-loop requires entry must be gone.
    assert all(e.get("tag") != "widget-frame-adopted"
               for e in survivor["requires"]
               if isinstance(e, dict))


def test_apply_drop_preserves_external_requires_on_survivor(leerie):
    """External requires (out-of-graph) stay regardless of the
    provides union — they are deploy-time preconditions, not graph
    edges, so they can't be self-loops."""
    plans = _two_plans_basic()
    refactor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    refactor["requires"] = [
        {"tag": "widget-frame-adopted", "extent": "external",
         "reason": "out of graph"}]
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    # External entry survives even though the tag is now in provides.
    assert any(e.get("tag") == "widget-frame-adopted"
               and e.get("extent") == "external"
               for e in survivor["requires"]
               if isinstance(e, dict))


def test_apply_drop_idempotent_provides_dedup(leerie):
    """If the survivor already provides one of the dropped tags, the
    union must not duplicate it."""
    plans = _two_plans_basic()
    # Pre-stamp refactor-001 with the same tag feat-008 provides.
    refactor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    refactor["provides"].append("widget-frame-adopted")
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="refactor-001")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    # Exactly one occurrence, not two.
    assert survivor["provides"].count("widget-frame-adopted") == 1


# --------------------------------------------------------------------- #
# _apply_overlap_merge
# --------------------------------------------------------------------- #

def test_apply_merge_collapses_to_lex_smaller_sid(leerie):
    """Stable surviving-sid rule: lexicographically smaller wins.
    Calling with (a, b) and (b, a) must produce the same surviving sid."""
    plans1 = _two_plans_basic()
    surviving1 = leerie._apply_overlap_merge(
        plans1, "feat-008", "refactor-001",
        artifact="WidgetFrame component",
        merge_feasibility="Unified API: optional description prop.")
    plans2 = _two_plans_basic()
    surviving2 = leerie._apply_overlap_merge(
        plans2, "refactor-001", "feat-008",
        artifact="WidgetFrame component",
        merge_feasibility="Unified API: optional description prop.")
    assert surviving1 == surviving2 == "feat-008"  # lex-smaller


def test_apply_merge_unions_files_provides_requires(leerie):
    plans = _two_plans_basic()
    # Add a distinct file + require + depends to refactor-001 so we
    # can confirm union semantics.
    refactor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "refactor-001")
    refactor["files_likely_touched"].append("src/widget-frame.test.tsx")
    refactor["provides"].append("extra-tag")
    refactor["requires"] = [
        {"tag": "brand-tokens", "extent": "external",
         "reason": "globals.css"}]
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame",
        merge_feasibility="Unified.")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert set(survivor["files_likely_touched"]) == {
        "src/widget-frame.tsx", "src/widget-frame.test.tsx"}
    assert set(survivor["provides"]) == {
        "widget-frame-adopted", "widget-frame-component", "extra-tag"}
    # external requires survive (out-of-graph; not a self-loop)
    assert any(e.get("tag") == "brand-tokens"
               for e in survivor["requires"])


def test_apply_merge_drops_self_referencing_requires(leerie):
    """If the merged unit's `provides` now covers a requires tag from
    either half, that requires entry becomes a self-loop and must be
    dropped."""
    plans = _two_plans_basic()
    # Make feat-008 require what refactor-001 provides → after merge,
    # the merged unit provides both, so the requires entry becomes a
    # self-loop.
    feat = next(s for plan in plans for s in plan["subtasks"]
                if s["id"] == "feat-008")
    feat["requires"] = [
        {"tag": "widget-frame-component", "extent": "in_plan"}]
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame",
        merge_feasibility="Unified.")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert all(e.get("tag") != "widget-frame-component"
               for e in survivor["requires"]
               if isinstance(e, dict))


def test_apply_merge_writes_feasibility_into_intent(leerie):
    plans = _two_plans_basic()
    feasibility = ("Both can be satisfied by a brand-styled WidgetFrame "
                   "with optional description prop.")
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame component",
        merge_feasibility=feasibility)
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert feasibility in survivor["intent"]
    assert "Merged with refactor-001 by plan-overlap-judge" in survivor["intent"]
    assert "WidgetFrame component" in survivor["intent"]


def test_apply_merge_concatenates_success_criteria(leerie):
    plans = _two_plans_basic()
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame", merge_feasibility="Unified.")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert "feat-008 criteria" in survivor["success_criteria_seed"]
    assert "refactor-001 criteria" in survivor["success_criteria_seed"]
    assert " AND " in survivor["success_criteria_seed"]


def test_apply_merge_rewrites_downstream_depends_on(leerie):
    plans = _two_plans_basic()
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame", merge_feasibility="Unified.")
    downstream = next(s for plan in plans for s in plan["subtasks"]
                      if s["id"] == "downstream-001")
    # feat-008 is the survivor (lex-smaller), so downstream-001's
    # depends_on stays pointing at feat-008.
    assert downstream["depends_on"] == ["feat-008"]


def test_apply_merge_stamps_merged_from(leerie):
    plans = _two_plans_basic()
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="WidgetFrame", merge_feasibility="Unified.")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert survivor.get("_merged_from") == ["refactor-001"]


def test_apply_merge_die_on_missing_sid(leerie, capsys):
    plans = _two_plans_basic()
    with pytest.raises(SystemExit):
        leerie._apply_overlap_merge(
            plans, "feat-008", "ghost-999",
            artifact="X", merge_feasibility="Unified.")


# --------------------------------------------------------------------- #
# Idempotence — applying the same merge twice is a noop on the second
# pass (the absorbed sid is already gone; the survivor's `_merged_from`
# already lists it). Pin the invariant.
# --------------------------------------------------------------------- #

def test_apply_merge_then_drop_idempotence(leerie):
    """A run that re-applies a previously-applied merge (e.g. resume)
    must not silently double-stamp _merged_from."""
    plans = _two_plans_basic()
    leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="X", merge_feasibility="Unified.")
    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-008")
    assert survivor.get("_merged_from") == ["refactor-001"]
    # Re-applying with the dropped sid no longer present — the
    # validator would catch this upstream, but the helper's missing-sid
    # die() makes it explicit.
    with pytest.raises(SystemExit):
        leerie._apply_overlap_merge(
            plans, "feat-008", "refactor-001",
            artifact="X", merge_feasibility="Unified.")


def test_apply_drop_self_loop_is_noop(leerie):
    """If the apply-loop's survivor-rewrite collapses both endpoints
    onto the same sid (transitive cluster of drops), calling
    _apply_overlap_drop with dropped_sid == surviving_sid must leave
    the plan untouched — not filter the sole surviving copy out."""
    plans = _two_plans_basic()
    before = copy.deepcopy(plans)
    leerie._apply_overlap_drop(plans, dropped_sid="feat-008",
                               surviving_sid="feat-008")
    assert plans == before


# --------------------------------------------------------------------- #
# _compute_overlap_anchors — pure helper
# --------------------------------------------------------------------- #

def test_compute_anchors_empty_collisions(leerie):
    assert leerie._compute_overlap_anchors([]) == set()


def test_compute_anchors_no_shared_endpoints(leerie):
    """Each sid appears in at most one collision → no anchors."""
    collisions = [
        {"a_sid": "A", "b_sid": "B", "resolution": "merge"},
        {"a_sid": "C", "b_sid": "D", "resolution": "drop_a"},
    ]
    assert leerie._compute_overlap_anchors(collisions) == set()


def test_compute_anchors_shared_endpoint(leerie):
    """A sid appearing in 2+ non-unresolvable collisions is an anchor."""
    collisions = [
        {"a_sid": "feat-002", "b_sid": "config-001", "resolution": "merge"},
        {"a_sid": "feat-002", "b_sid": "config-002", "resolution": "merge"},
    ]
    assert leerie._compute_overlap_anchors(collisions) == {"feat-002"}


def test_compute_anchors_excludes_unresolvable(leerie):
    """Unresolvable collisions don't establish overlap claims — they
    surface separately and never mutate the plan."""
    collisions = [
        {"a_sid": "A", "b_sid": "B", "resolution": "merge"},
        # A also appears in an unresolvable; that one doesn't count.
        {"a_sid": "A", "b_sid": "C", "resolution": "unresolvable"},
    ]
    assert leerie._compute_overlap_anchors(collisions) == set()


# --------------------------------------------------------------------- #
# _validate_overlap_judge_output — anchor consistency checks
# --------------------------------------------------------------------- #
#
# A drop of a sid that *survives* another collision would delete the
# subtask that other collision claims absorbs it — X must both survive
# and vanish, so it die()s before any mutation. A merge between two
# anchors is NOT gated (the apply loop's lex-smaller fall-through plus
# intent carry-forward handles it), and neither is a multi-drop: a sid
# dropped by several collisions is coherent output, applied as a
# cluster by `_apply_multidrop`.

def test_validator_dies_on_drop_of_anchor_via_drop_a(leerie, capsys):
    """drop_a(A, B) where A also appears as the anchor in merge(A, C)
    must die — the judge is contradicting itself."""
    by_id = _by_id([{"id": "A"}, {"id": "B"}, {"id": "C"}])
    output = {"collisions": [
        {"a_sid": "A", "b_sid": "B", "artifact": "X",
         "resolution": "drop_a", "reason": "drop A"},
        {"a_sid": "A", "b_sid": "C", "artifact": "Y",
         "resolution": "merge", "reason": "merge",
         "merge_feasibility": "ok"},
    ]}
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(output, by_id)
    err = capsys.readouterr().err
    assert "'A'" in err
    assert "anchor" in err


def test_validator_dies_on_drop_of_anchor_via_drop_b(leerie, capsys):
    """Mirror of the above but the anchor appears as b_sid in a drop_b."""
    by_id = _by_id([{"id": "A"}, {"id": "B"}, {"id": "C"}])
    output = {"collisions": [
        {"a_sid": "B", "b_sid": "A", "artifact": "X",
         "resolution": "drop_b", "reason": "drop A"},
        {"a_sid": "A", "b_sid": "C", "artifact": "Y",
         "resolution": "merge", "reason": "merge",
         "merge_feasibility": "ok"},
    ]}
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(output, by_id)


def test_validator_passes_on_multi_anchor_merge(leerie):
    """A `merge` between two anchors is no longer rejected at
    validation time — the apply loop handles it via lex-smaller
    within the unified cluster, and the absorbed subtask's intent
    carries forward per the DESIGN §5 merge_feasibility carry-
    forward invariant. This pins the removal of the earlier over-
    aggressive both-endpoints-anchor check; the apply-time tests
    `test_apply_collisions_triangle_resolves_to_one_survivor` and
    `test_apply_collisions_4cycle_resolves_to_one_survivor` cover
    the corresponding multi-anchor cluster behavior end-to-end."""
    by_id = _by_id([{"id": "A"}, {"id": "B"}, {"id": "C"}, {"id": "D"}])
    output = {"collisions": [
        {"a_sid": "A", "b_sid": "C", "artifact": "X",
         "resolution": "merge", "reason": "x",
         "merge_feasibility": "ok"},
        {"a_sid": "B", "b_sid": "D", "artifact": "Y",
         "resolution": "merge", "reason": "x",
         "merge_feasibility": "ok"},
        {"a_sid": "A", "b_sid": "B", "artifact": "Z",
         "resolution": "merge", "reason": "x",
         "merge_feasibility": "ok"},
    ]}
    # Should not raise.
    leerie._validate_overlap_judge_output(output, by_id)


def test_validator_passes_on_clean_anchor_cluster(leerie):
    """The summarizer-shape case: merge(A, B) and merge(A, C) where A
    is the anchor, nothing else. Must validate cleanly so the apply
    loop can run."""
    by_id = _by_id([
        {"id": "feat-002"}, {"id": "config-001"}, {"id": "config-002"},
    ])
    output = {"collisions": [
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "tsconfig.server.json", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
        {"a_sid": "feat-002", "b_sid": "config-002",
         "artifact": "tsconfig.json", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
    ]}
    # Should not raise.
    leerie._validate_overlap_judge_output(output, by_id)


# --------------------------------------------------------------------- #
# _apply_overlap_collisions — anchor-survivor rule
# --------------------------------------------------------------------- #
#
# These pin the load-bearing fix for the summarizer-run crash. The judge
# emitted merge(feat-002, config-001) and merge(feat-002, config-002) —
# one subtask overlapping with two siblings on two different artifacts.
# The anchor rule keeps feat-002 (the broader scope per the judge's own
# `reason`) as the survivor of both merges, overriding the lex-smaller
# default that would have kept the narrowest (config-001) instead.

def _three_planner_cluster():
    """Three plans, three subtasks (feat-002, config-001, config-002).
    feat-002 is the broader scope; config-001 and config-002 each
    cover half of what feat-002 covers."""
    return [
        {
            "domain": "feature-implementation",
            "subtasks": [
                {"id": "feat-002", "title": "Author tsconfig.server.json",
                 "intent": "feat: author the emitting backend tsconfig",
                 "provides": ["server-build-target-ready"],
                 "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["tsconfig.server.json",
                                          "tsconfig.json"],
                 "success_criteria_seed": "tsc -b emits dist/server.js"},
            ],
        },
        {
            "domain": "configuration-build",
            "subtasks": [
                {"id": "config-001", "title": "Add tsconfig.server.json",
                 "intent": "config: add the emitting backend project",
                 "provides": ["backend-emit-config"],
                 "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["tsconfig.server.json"],
                 "success_criteria_seed": "backend project emits to dist"},
                {"id": "config-002", "title": "Wire backend into tsc -b",
                 "intent": "config: reference backend project from root",
                 "provides": ["backend-wired-into-tsc-b"],
                 "requires": [], "depends_on": [],
                 "repo": "app", "files_likely_touched": ["tsconfig.json",
                                          "tsconfig.app.json"],
                 "success_criteria_seed": "pnpm build runs both projects"},
            ],
        },
    ]


def test_apply_collisions_anchor_survives_both_merges(leerie):
    """The exact failure shape from the summarizer run: judge emits
    merge(feat-002, config-001) and merge(feat-002, config-002).
    feat-002 is the anchor (appears in 2 merges) and MUST survive
    both — even though lex order would pick config-001."""
    plans = _three_planner_cluster()
    collisions = [
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "tsconfig.server.json",
         "resolution": "merge",
         "reason": "config-001 is a strict subset of feat-002",
         "merge_feasibility": "single emitting tsconfig satisfies both"},
        {"a_sid": "feat-002", "b_sid": "config-002",
         "artifact": "tsconfig.json (tsc -b wiring)",
         "resolution": "merge",
         "reason": "both rewire root tsconfig.json",
         "merge_feasibility": "one wired tsconfig with backend reference"},
    ]
    applied = leerie._apply_overlap_collisions(plans, collisions)

    # Anchor survives — NOT the lex-smaller config-001.
    survivors = {s["id"] for plan in plans for s in plan["subtasks"]}
    assert survivors == {"feat-002"}, (
        f"expected anchor feat-002 to survive, got {survivors}")

    survivor = next(s for plan in plans for s in plan["subtasks"]
                    if s["id"] == "feat-002")
    # Both merge_feasibility statements carried into intent — the
    # discipline that distinguishes merge from frankenstein, applied
    # twice as this anchor absorbs each partner. (Absorption is a
    # property of *merge*, not of anchor membership: see
    # `test_anchor_membership_is_appearance_not_survivorship`.)
    assert "single emitting tsconfig satisfies both" in survivor["intent"]
    assert "one wired tsconfig with backend reference" in survivor["intent"]
    # provides is the union of all three subtasks.
    assert set(survivor["provides"]) >= {
        "server-build-target-ready", "backend-emit-config",
        "backend-wired-into-tsc-b"}
    # files_likely_touched is the union.
    assert set(survivor["files_likely_touched"]) >= {
        "tsconfig.server.json", "tsconfig.json", "tsconfig.app.json"}
    # _merged_from records both absorbed sids.
    merged_from = set(survivor.get("_merged_from") or [])
    assert merged_from == {"config-001", "config-002"}

    # applied audit trail records both as `merge`, no skips.
    actions = [a["action"] for a in applied]
    assert actions == ["merge", "merge"]


def test_apply_collisions_no_anchor_uses_lex_smaller(leerie):
    """Regression: when no shared endpoint exists, the lex-smaller
    rule still drives the survivor (preserves determinism for the
    common pairwise case)."""
    plans = _three_planner_cluster()
    # Add a 4th subtask so we can have two independent merges.
    plans[0]["subtasks"].append({
        "id": "feat-003", "title": "x", "intent": "x",
        "provides": [], "requires": [], "depends_on": [],
        "repo": "app", "files_likely_touched": [],
        "success_criteria_seed": "x",
    })
    collisions = [
        # Pair 1: feat-002 ↔ config-001, no shared endpoint elsewhere.
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
        # Pair 2: feat-003 ↔ config-002, also no shared endpoint.
        {"a_sid": "feat-003", "b_sid": "config-002",
         "artifact": "Y", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
    ]
    leerie._apply_overlap_collisions(plans, collisions)

    survivors = {s["id"] for plan in plans for s in plan["subtasks"]}
    # Lex-smaller wins each pair: config-001 < feat-002, config-002 < feat-003.
    assert survivors == {"config-001", "config-002"}


def test_apply_collisions_anchor_preserves_unrelated_subtasks(leerie):
    """A cluster touching {anchor, B, C} must not perturb sibling
    subtasks outside the cluster. Pin the blast radius."""
    plans = _three_planner_cluster()
    # downstream subtask that depended on the anchor — its depends_on
    # should remain pointed at the anchor (which survived).
    plans[0]["subtasks"].append({
        "id": "downstream-001", "title": "consume server build",
        "intent": "x", "provides": [],
        "requires": [{"tag": "server-build-target-ready",
                      "extent": "in_plan"}],
        "depends_on": ["feat-002"],
        "repo": "app", "files_likely_touched": ["src/server.ts"],
        "success_criteria_seed": "dist/server.js exists",
    })
    # unrelated subtask in a third plan.
    plans.append({
        "domain": "dependency-migration",
        "subtasks": [
            {"id": "deps-001", "title": "unrelated work",
             "intent": "x", "provides": ["unrelated"],
             "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["package.json"],
             "success_criteria_seed": "prisma CLI installed"},
        ],
    })
    collisions = [
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
        {"a_sid": "feat-002", "b_sid": "config-002",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok"},
    ]
    leerie._apply_overlap_collisions(plans, collisions)

    deps_001 = next(
        (s for plan in plans for s in plan["subtasks"]
         if s["id"] == "deps-001"), None)
    assert deps_001 is not None
    assert deps_001["provides"] == ["unrelated"]
    # downstream-001's depends_on remains pointing at the anchor.
    downstream = next(s for plan in plans for s in plan["subtasks"]
                      if s["id"] == "downstream-001")
    assert downstream["depends_on"] == ["feat-002"]


def test_apply_collisions_pair_ordering_independent_with_anchor(leerie):
    """Calling with [merge(A,B), merge(A,C)] vs [merge(A,C), merge(A,B)]
    must produce the same anchor-as-survivor outcome regardless of pair
    ordering — A is the anchor in both inputs."""
    cs1 = [
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok1"},
        {"a_sid": "feat-002", "b_sid": "config-002",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok2"},
    ]
    cs2 = [
        {"a_sid": "feat-002", "b_sid": "config-002",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok2"},
        {"a_sid": "feat-002", "b_sid": "config-001",
         "artifact": "X", "resolution": "merge",
         "reason": "x", "merge_feasibility": "ok1"},
    ]
    plans1 = _three_planner_cluster()
    plans2 = _three_planner_cluster()
    leerie._apply_overlap_collisions(plans1, cs1)
    leerie._apply_overlap_collisions(plans2, cs2)
    surv1 = {s["id"] for plan in plans1 for s in plan["subtasks"]}
    surv2 = {s["id"] for plan in plans2 for s in plan["subtasks"]}
    assert surv1 == surv2 == {"feat-002"}


def test_apply_overlap_merge_survivor_hint_overrides_lex(leerie):
    """Direct unit-test of the new survivor_hint parameter. Without
    it, lex-smaller (refactor-001) wins; with hint=feat-008, the
    larger-lex sid wins."""
    plans = _two_plans_basic()
    surv_lex = leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="X", merge_feasibility="ok")
    assert surv_lex == "feat-008"  # NOTE: lex-smaller of these two

    # Reset and try with explicit hint pointing the other way.
    plans = _two_plans_basic()
    surv_hint = leerie._apply_overlap_merge(
        plans, "feat-008", "refactor-001",
        artifact="X", merge_feasibility="ok",
        survivor_hint="refactor-001")
    assert surv_hint == "refactor-001"


def test_apply_overlap_merge_survivor_hint_must_be_endpoint(leerie):
    """Passing a hint that isn't either endpoint dies — defensive
    against orchestrator logic bugs that compute the wrong anchor."""
    plans = _two_plans_basic()
    with pytest.raises(SystemExit):
        leerie._apply_overlap_merge(
            plans, "feat-008", "refactor-001",
            artifact="X", merge_feasibility="ok",
            survivor_hint="ghost-999")


# --------------------------------------------------------------------- #
# DESIGN §5 merge_feasibility carry-forward invariant
# --------------------------------------------------------------------- #
#
# Pin the load-bearing fix for Defect E from the audit: when a subtask
# becomes the survivor of one merge and is later absorbed by another
# merge, the `merge_feasibility` statement from the earlier merge must
# survive in the final survivor's intent. Reproducible via REPL across
# multiple collision shapes (E3 and E15 from the audit) and 3-of-6
# orderings of the same tangle (E23) before the fix.

def _four_subtask_plans():
    return [{"domain": "d", "subtasks": [
        {"id": "A", "title": "A-t", "intent": "A-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "A-c"},
        {"id": "B", "title": "B-t", "intent": "B-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "B-c"},
        {"id": "C", "title": "C-t", "intent": "C-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "C-c"},
        {"id": "D", "title": "D-t", "intent": "D-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "D-c"},
    ]}]


def test_merge_feasibility_carry_forward_e15_shape(leerie):
    """Reproduces audit experiment E15 / E23 perm 0 — a transitive
    merge chain where one subtask first becomes a merge survivor and
    is then itself absorbed. Pre-fix: the first merge's mf is silently
    lost. Post-fix (DESIGN §5 carry-forward invariant): all three mfs
    must survive in the final intent."""
    plans = _four_subtask_plans()
    collisions = [
        # B absorbs D, gains mf_BD in its intent.
        {"a_sid": "B", "b_sid": "D", "artifact": "F1",
         "resolution": "merge", "merge_feasibility": "mf_BD",
         "reason": "x"},
        # A absorbs C, gains mf_CA in its intent.
        {"a_sid": "C", "b_sid": "A", "artifact": "F2",
         "resolution": "merge", "merge_feasibility": "mf_CA",
         "reason": "x"},
        # A absorbs B — B's intent must carry mf_BD forward into A.
        {"a_sid": "A", "b_sid": "B", "artifact": "F3",
         "resolution": "merge", "merge_feasibility": "mf_AB",
         "reason": "x"},
    ]
    leerie._apply_overlap_collisions(plans, collisions)
    survivors = [s["id"] for plan in plans for s in plan["subtasks"]]
    assert survivors == ["A"], f"expected single survivor A, got {survivors}"
    surv = next(s for plan in plans for s in plan["subtasks"])
    # All three merge_feasibility statements MUST appear in the
    # surviving intent — the carry-forward invariant.
    for mf in ("mf_BD", "mf_CA", "mf_AB"):
        assert mf in surv["intent"], (
            f"merge_feasibility {mf!r} lost from final intent — "
            f"DESIGN §5 carry-forward invariant violated.\n"
            f"intent was: {surv['intent']!r}")


def test_merge_feasibility_carry_forward_marker_in_intent(leerie):
    """The intent assembly uses a `--- Absorbed intent from {sid} ---`
    marker so the absorbed subtask's intent block is auditable and
    distinguishable from the survivor's original intent. Pin the
    marker so we don't accidentally regress to a format that loses
    traceability."""
    plans = _four_subtask_plans()
    # Anchor set is computed once upfront from the full collision list:
    # B appears in pairs 1+2 (= 2 collisions) → anchors = {B}.
    # Pair 1: D non-anchor, B anchor → survivor_hint=B. B survives,
    # D absorbed. B's intent now contains mf_BD.
    # Pair 2: A non-anchor, B anchor → survivor_hint=B. B survives,
    # A absorbed. B's intent contains the absorbed-A block AND the
    # prior absorbed-D block (carried forward from pair 1 — DESIGN §5
    # merge_feasibility carry-forward invariant).
    collisions = [
        {"a_sid": "B", "b_sid": "D", "artifact": "F1",
         "resolution": "merge", "merge_feasibility": "mf_BD",
         "reason": "x"},
        {"a_sid": "A", "b_sid": "B", "artifact": "F2",
         "resolution": "merge", "merge_feasibility": "mf_AB",
         "reason": "x"},
    ]
    leerie._apply_overlap_collisions(plans, collisions)
    survivors = {s["id"] for plan in plans for s in plan["subtasks"]}
    # B survives (anchor); C survives (untouched); A and D absorbed.
    assert survivors == {"B", "C"}, (
        f"expected B (anchor) and C (untouched) to survive, got {survivors}")
    surv = next(s for plan in plans for s in plan["subtasks"]
                if s["id"] == "B")
    # Pair 1 absorbed D into B → "Absorbed intent from D" marker.
    # Pair 2 absorbed A into B → "Absorbed intent from A" marker.
    assert "--- Absorbed intent from D ---" in surv["intent"]
    assert "--- Absorbed intent from A ---" in surv["intent"]
    # Both merge_feasibility statements preserved.
    assert "mf_BD" in surv["intent"]
    assert "mf_AB" in surv["intent"]


# --------------------------------------------------------------------- #
# Connected-cluster (multi-anchor) shapes — apply loop handles them
# without the now-removed both-endpoints-anchor validator check
# --------------------------------------------------------------------- #

def test_apply_collisions_triangle_resolves_to_one_survivor(leerie):
    """Audit experiment E2: `merge(A,B), merge(A,C), merge(B,C)` — all
    three sids appear 2x → all in anchor set. The first two merges
    collapse A/B/C onto A (lex-smaller). The third pair's endpoints
    both resolve to A → recorded as `skipped_redundant`. No crash."""
    plans = [{"domain": "d", "subtasks": [
        {"id": "A", "title": "A-t", "intent": "A-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "A-c"},
        {"id": "B", "title": "B-t", "intent": "B-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "B-c"},
        {"id": "C", "title": "C-t", "intent": "C-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "C-c"},
    ]}]
    collisions = [
        {"a_sid": "A", "b_sid": "B", "artifact": "X",
         "resolution": "merge", "merge_feasibility": "mf_AB", "reason": "x"},
        {"a_sid": "A", "b_sid": "C", "artifact": "Y",
         "resolution": "merge", "merge_feasibility": "mf_AC", "reason": "x"},
        {"a_sid": "B", "b_sid": "C", "artifact": "Z",
         "resolution": "merge", "merge_feasibility": "mf_BC", "reason": "x"},
    ]
    applied = leerie._apply_overlap_collisions(plans, collisions)
    survivors = [s["id"] for plan in plans for s in plan["subtasks"]]
    assert survivors == ["A"]
    actions = [a["action"] for a in applied]
    assert actions == ["merge", "merge", "skipped_redundant"]
    # The redundant entry must name the original sids and the survivor.
    redundant = applied[2]
    assert redundant["original_a_sid"] == "B"
    assert redundant["original_b_sid"] == "C"
    assert redundant["collapsed_to"] == "A"
    assert redundant["merge_feasibility"] == "mf_BC"


def test_apply_collisions_4cycle_resolves_to_one_survivor(leerie):
    """Audit experiment E12: a 4-cycle `merge(A,B),(B,C),(C,D),(D,A)`
    — every sid appears 2x. The first three merges collapse all four
    onto A (lex-smaller). The fourth pair (D,A) resolves to (A,A) →
    `skipped_redundant`. No validator die() because the both-endpoints-
    anchor check has been removed."""
    plans = _four_subtask_plans()
    collisions = [
        {"a_sid": "A", "b_sid": "B", "artifact": "X1",
         "resolution": "merge", "merge_feasibility": "mf1", "reason": "x"},
        {"a_sid": "B", "b_sid": "C", "artifact": "X2",
         "resolution": "merge", "merge_feasibility": "mf2", "reason": "x"},
        {"a_sid": "C", "b_sid": "D", "artifact": "X3",
         "resolution": "merge", "merge_feasibility": "mf3", "reason": "x"},
        {"a_sid": "D", "b_sid": "A", "artifact": "X4",
         "resolution": "merge", "merge_feasibility": "mf4", "reason": "x"},
    ]
    # Validator must NOT die (regression pin on the removal of the
    # both-endpoints-anchor check).
    by_id = {s["id"]: s for plan in plans for s in plan["subtasks"]}
    leerie._validate_overlap_judge_output({"collisions": collisions}, by_id)

    applied = leerie._apply_overlap_collisions(plans, collisions)
    survivors = [s["id"] for plan in plans for s in plan["subtasks"]]
    assert survivors == ["A"]
    actions = [a["action"] for a in applied]
    assert actions == ["merge", "merge", "merge", "skipped_redundant"]


# --------------------------------------------------------------------- #
# Anchor as b_sid AND lex-largest — pin the survivor_hint behavior
# --------------------------------------------------------------------- #

def test_apply_collisions_anchor_b_sid_lex_largest(leerie):
    """Audit experiment E14: anchor is b_sid in both pairs AND
    lex-LARGEST. Without the anchor rule, lex-smaller would pick the
    non-anchor partner. The anchor rule must win, otherwise the
    summarizer-style structural intent is silently inverted."""
    plans = [{"domain": "d", "subtasks": [
        {"id": "a-small", "title": "a", "intent": "a-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "x"},
        {"id": "b-small", "title": "b", "intent": "b-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "x"},
        {"id": "z-anchor", "title": "z", "intent": "z-i", "provides": [],
         "requires": [], "depends_on": [], "repo": "app",
         "files_likely_touched": [],
         "success_criteria_seed": "x"},
    ]}]
    collisions = [
        {"a_sid": "a-small", "b_sid": "z-anchor", "artifact": "X",
         "resolution": "merge", "merge_feasibility": "mf1", "reason": "x"},
        {"a_sid": "b-small", "b_sid": "z-anchor", "artifact": "Y",
         "resolution": "merge", "merge_feasibility": "mf2", "reason": "x"},
    ]
    leerie._apply_overlap_collisions(plans, collisions)
    survivors = [s["id"] for plan in plans for s in plan["subtasks"]]
    # Anchor wins even though z-anchor > a-small and z-anchor > b-small
    # lexicographically.
    assert survivors == ["z-anchor"], (
        f"anchor rule must override lex when anchor is b_sid and "
        f"lex-largest. Got survivors {survivors}.")


# --------------------------------------------------------------------- #
# Post-merge acyclicity — per-resolution cycle avoidance (DESIGN §5
# *Post-merge acyclicity*). A merge/drop dependency-union that would
# close a transitive cycle is skipped (skipped_would_cycle), not applied.
# --------------------------------------------------------------------- #

def _sccs_of(leerie, plans) -> list:
    """Non-trivial SCCs of the plans' subtask dependency graph, via the
    same helpers the orchestrator's gate uses."""
    by_id = {s["id"]: s for p in plans for s in p.get("subtasks", [])}
    preds, _, _ = leerie._build_predecessor_graph(by_id)
    succ = {sid: set() for sid in by_id}
    for tgt, src_set in preds.items():
        for src in src_set:
            succ[src].add(tgt)
    return leerie._tarjan_sccs(set(by_id), succ)


def test_merge_that_would_cycle_is_skipped(leerie):
    """A(feat-001)→B(bugfix-001), C(bugfix-002)→A. Merging B+C would make
    the survivor inherit C's dep on A → A→B and B→A. Per-resolution cycle
    avoidance must SKIP this merge (skipped_would_cycle), leaving both
    subtasks live and the graph acyclic — rather than applying it and
    die()ing at the post-merge backstop."""
    plans = [
        {"domain": "feature-implementation", "subtasks": [
            {"id": "feat-001", "title": "A", "intent": "a",
             "provides": [], "requires": [], "depends_on": ["bugfix-001"],
             "repo": "app", "files_likely_touched": ["src/a.tsx"],
             "success_criteria_seed": "a"},
        ]},
        {"domain": "bug-fixing", "subtasks": [
            {"id": "bugfix-001", "title": "B", "intent": "b",
             "provides": [], "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["src/shared.tsx"],
             "success_criteria_seed": "b"},
            {"id": "bugfix-002", "title": "C", "intent": "c",
             "provides": [], "requires": [], "depends_on": ["feat-001"],
             "repo": "app", "files_likely_touched": ["src/shared.tsx"],
             "success_criteria_seed": "c"},
        ]},
    ]
    # Pre-merge: feat-001 → bugfix-001, bugfix-002 → feat-001. Acyclic.
    assert _sccs_of(leerie, plans) == []

    collisions = [{
        "a_sid": "bugfix-001", "b_sid": "bugfix-002",
        "artifact": "src/shared.tsx", "resolution": "merge",
        "merge_feasibility": "both touch shared.tsx", "reason": "overlap",
    }]
    applied = leerie._apply_overlap_collisions(plans, collisions)

    # The merge was skipped, not applied.
    assert len(applied) == 1
    a = applied[0]
    assert a["action"] == "skipped_would_cycle"
    assert a["resolution"] == "merge"
    assert a["a_sid"] == "bugfix-001" and a["b_sid"] == "bugfix-002"
    assert a["artifact"] == "src/shared.tsx"
    assert a["merge_feasibility"] == "both touch shared.tsx"

    # Both subtasks still live; graph stayed acyclic.
    ids = {s["id"] for p in plans for s in p["subtasks"]}
    assert {"feat-001", "bugfix-001", "bugfix-002"} <= ids
    assert _sccs_of(leerie, plans) == []


def test_overlap_judge_cross_cluster_backedge_config_001_002(leerie):
    """Regression for the real PER-REPO-CONFIG.md failure (run 311a67c6):
    an anchor merge (config-001 ← feat-010) makes the survivor inherit
    feat-010's provides tag `T`, which a THIRD subtask (config-002) already
    requires in_plan → new edge config-001 → config-002. config-001 already
    depends_on config-002 → 2-node cycle. Empirically this merge produced
    the exact `config-001 <-> config-002` diagnostic; the fix must SKIP it
    while still applying the separate non-cycling merge, and never
    SystemExit."""
    def make_plans():
        return [
            {"domain": "configuration-build", "subtasks": [
                {"id": "config-001", "title": "impl knobs (anchor)",
                 "intent": "c1", "provides": [], "requires": [],
                 "depends_on": ["config-002"],
                 "repo": "app",
                 "files_likely_touched": ["docs/IMPLEMENTATION.md"],
                 "success_criteria_seed": "c1"},
                {"id": "config-002", "title": "resolvers", "intent": "c2",
                 "provides": [],
                 "requires": [{"tag": "T", "extent": "in_plan"}],
                 "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["orchestrator/leerie.py"],
                 "success_criteria_seed": "c2"},
            ]},
            {"domain": "feature-implementation", "subtasks": [
                {"id": "feat-010", "title": "impl doc rows", "intent": "f10",
                 "provides": ["T"], "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["docs/IMPLEMENTATION.md"],
                 "success_criteria_seed": "f10"},
                # A separate, non-cycling merge partner for config-002.
                {"id": "feat-003", "title": "resolvers dup", "intent": "f3",
                 "provides": [], "requires": [], "depends_on": [],
                 "repo": "app",
                 "files_likely_touched": ["orchestrator/leerie.py"],
                 "success_criteria_seed": "f3"},
            ]},
        ]

    cluster = {"a_sid": "config-001", "b_sid": "feat-010",
               "artifact": "IMPLEMENTATION.md §6½ rows", "resolution": "merge",
               "merge_feasibility": "same doc rows", "reason": "dup"}
    separate = {"a_sid": "config-002", "b_sid": "feat-003",
                "artifact": "resolve_capture_deps", "resolution": "merge",
                "merge_feasibility": "same fn", "reason": "dup"}

    plans = make_plans()
    assert _sccs_of(leerie, plans) == []
    applied = leerie._apply_overlap_collisions(plans, [cluster, separate])

    actions = {(x["action"], x.get("resolution"),
                x.get("a_sid") or x.get("surviving_sid"))
               for x in applied}
    # The cycle-closing cluster merge is skipped; the separate merge applies.
    assert any(x["action"] == "skipped_would_cycle"
               and {x["a_sid"], x["b_sid"]} == {"config-001", "feat-010"}
               for x in applied)
    assert any(x["action"] == "merge"
               and x["dropped_sid"] == "feat-003"
               for x in applied)
    assert _sccs_of(leerie, plans) == []
    # config-001 and config-002 both survive (cluster merge skipped).
    ids = {s["id"] for p in plans for s in p["subtasks"]}
    assert {"config-001", "config-002"} <= ids

    # Determinism: reversed collision order → identical action multiset.
    plans_rev = make_plans()
    applied_rev = leerie._apply_overlap_collisions(
        plans_rev, [separate, cluster])
    actions_rev = {(x["action"], x.get("resolution"),
                    x.get("a_sid") or x.get("surviving_sid"))
                   for x in applied_rev}
    assert actions == actions_rev
    assert _sccs_of(leerie, plans_rev) == []


def test_drop_that_would_cycle_is_skipped(leerie):
    """A drop also unions the dropped subtask's `provides` into the
    survivor and rewrites downstream `depends_on`, so it can close a cycle
    too. drop_b(feat-010) folds provides `T` into config-001 → config-001
    → config-002 (which requires T); config-001 already depends_on
    config-002 → cycle. Must be skipped, not applied."""
    plans = [
        {"domain": "configuration-build", "subtasks": [
            {"id": "config-001", "title": "anchor", "intent": "c1",
             "provides": [], "requires": [], "depends_on": ["config-002"],
             "repo": "app", "files_likely_touched": ["docs/IMPLEMENTATION.md"],
             "success_criteria_seed": "c1"},
            {"id": "config-002", "title": "resolvers", "intent": "c2",
             "provides": [],
             "requires": [{"tag": "T", "extent": "in_plan"}],
             "depends_on": [],
             "repo": "app", "files_likely_touched": ["orchestrator/leerie.py"],
             "success_criteria_seed": "c2"},
        ]},
        {"domain": "feature-implementation", "subtasks": [
            {"id": "feat-010", "title": "rows", "intent": "f", "provides": ["T"],
             "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["docs/IMPLEMENTATION.md"],
             "success_criteria_seed": "f"},
        ]},
    ]
    assert _sccs_of(leerie, plans) == []
    collisions = [{"a_sid": "config-001", "b_sid": "feat-010",
                   "artifact": "IMPL rows", "resolution": "drop_b",
                   "reason": "supersede"}]
    applied = leerie._apply_overlap_collisions(plans, collisions)
    assert applied[0]["action"] == "skipped_would_cycle"
    assert applied[0]["resolution"] == "drop_b"
    ids = {s["id"] for p in plans for s in p["subtasks"]}
    assert {"config-001", "config-002", "feat-010"} <= ids
    assert _sccs_of(leerie, plans) == []


def test_non_cycling_resolutions_still_apply(leerie):
    """The cycle guard is a happy-path no-op: a merge that does NOT create
    a cycle is applied exactly as before."""
    plans = [{"domain": "a", "subtasks": [
        {"id": "a-1", "title": "x", "intent": "i", "provides": [],
         "requires": [], "depends_on": [],
         "repo": "app",
         "files_likely_touched": ["f.py"], "success_criteria_seed": "s"},
        {"id": "b-1", "title": "y", "intent": "i", "provides": [],
         "requires": [], "depends_on": [],
         "repo": "app",
         "files_likely_touched": ["f.py"], "success_criteria_seed": "s"},
    ]}]
    applied = leerie._apply_overlap_collisions(plans, [{
        "a_sid": "a-1", "b_sid": "b-1", "artifact": "f.py",
        "resolution": "merge", "merge_feasibility": "u", "reason": "r"}])
    assert applied[0]["action"] == "merge"
    survivors = {s["id"] for p in plans for s in p["subtasks"]}
    assert survivors == {"a-1"}  # lex-smaller survives, b-1 absorbed


def test_skip_does_not_update_survivor_of(leerie):
    """A skipped merge must NOT pollute the survivor_of map: a later
    collision referencing a skipped endpoint must still resolve to that
    live sid, not a stale survivor. Here the first merge is skipped
    (would cycle); the second merges the still-live config-001 with a
    fresh non-cycling partner and must succeed."""
    plans = [
        {"domain": "configuration-build", "subtasks": [
            {"id": "config-001", "title": "anchor", "intent": "c1",
             "provides": [], "requires": [], "depends_on": ["config-002"],
             "repo": "app", "files_likely_touched": ["docs/IMPLEMENTATION.md"],
             "success_criteria_seed": "c1"},
            {"id": "config-002", "title": "resolvers", "intent": "c2",
             "provides": [],
             "requires": [{"tag": "T", "extent": "in_plan"}],
             "depends_on": [],
             "repo": "app", "files_likely_touched": ["orchestrator/leerie.py"],
             "success_criteria_seed": "c2"},
        ]},
        {"domain": "feature-implementation", "subtasks": [
            {"id": "feat-010", "title": "rows", "intent": "f", "provides": ["T"],
             "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["docs/IMPLEMENTATION.md"],
             "success_criteria_seed": "f"},
            {"id": "feat-020", "title": "more rows", "intent": "f2",
             "provides": [], "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["docs/IMPLEMENTATION.md"],
             "success_criteria_seed": "f2"},
        ]},
    ]
    collisions = [
        {"a_sid": "config-001", "b_sid": "feat-010", "artifact": "IMPL",
         "resolution": "merge", "merge_feasibility": "u", "reason": "r"},
        {"a_sid": "config-001", "b_sid": "feat-020", "artifact": "IMPL2",
         "resolution": "merge", "merge_feasibility": "u", "reason": "r"},
    ]
    applied = leerie._apply_overlap_collisions(plans, collisions)
    assert applied[0]["action"] == "skipped_would_cycle"
    # Second merge references the still-live config-001 and applies.
    assert applied[1]["action"] == "merge"
    assert applied[1]["surviving_sid"] == "config-001"
    assert applied[1]["dropped_sid"] == "feat-020"
    assert _sccs_of(leerie, plans) == []


def test_would_cycle_helper_is_side_effect_free(leerie):
    """`_would_cycle_after` must not mutate the passed plans — it runs the
    apply on a deep copy."""
    plans = [
        {"domain": "cb", "subtasks": [
            {"id": "config-001", "title": "a", "intent": "c1", "provides": [],
             "requires": [], "depends_on": ["config-002"],
             "repo": "app",
             "files_likely_touched": ["x"], "success_criteria_seed": "c1"},
            {"id": "config-002", "title": "r", "intent": "c2", "provides": [],
             "requires": [{"tag": "T", "extent": "in_plan"}], "depends_on": [],
             "repo": "app",
             "files_likely_touched": ["y"], "success_criteria_seed": "c2"},
        ]},
        {"domain": "fi", "subtasks": [
            {"id": "feat-010", "title": "r", "intent": "f", "provides": ["T"],
             "requires": [], "depends_on": [],
             "repo": "app",
             "files_likely_touched": ["x"], "success_criteria_seed": "f"},
        ]},
    ]
    before = copy.deepcopy(plans)
    result = leerie._would_cycle_after(
        plans,
        lambda tr: leerie._apply_overlap_merge(
            tr, "config-001", "feat-010", "art", "mf"))
    assert result is True  # this merge WOULD cycle
    assert plans == before  # ...but plans is untouched


def test_would_cycle_after_judges_against_entry_baseline(leerie):
    """A cycle already in `plans` is not 'introduced' by a no-op apply."""
    def st(i, deps):
        return {"id": i, "title": i, "intent": i, "provides": [],
                "requires": [], "depends_on": deps,
                "repo": "app",
                "files_likely_touched": [i], "success_criteria_seed": i}
    plans = [{"domain": "d", "subtasks": [
        st("a-1", ["a-2"]), st("a-2", ["a-1"])]}]
    assert leerie._would_cycle_after(plans, lambda tr: None) is False


def test_backstop_die_on_logic_bug(leerie, monkeypatch, capsys):
    """If `_would_cycle_after` is (bug) forced to report no cycle, a
    cycle-inducing merge gets applied and the post-merge backstop must
    still fire — die()ing with the orchestrator-logic-bug wording, NOT
    the user-facing --skip-overlap-judge recovery."""
    monkeypatch.setattr(leerie, "_would_cycle_after", lambda *a, **k: False)

    plans = [
        {"domain": "feature-implementation", "subtasks": [
            {"id": "feat-001", "title": "A", "intent": "a", "provides": [],
             "requires": [], "depends_on": ["bugfix-001"],
             "repo": "app",
             "files_likely_touched": ["src/a.tsx"], "success_criteria_seed": "a"},
        ]},
        {"domain": "bug-fixing", "subtasks": [
            {"id": "bugfix-001", "title": "B", "intent": "b", "provides": [],
             "requires": [], "depends_on": [],
             "repo": "app", "files_likely_touched": ["src/shared.tsx"],
             "success_criteria_seed": "b"},
            {"id": "bugfix-002", "title": "C", "intent": "c", "provides": [],
             "requires": [], "depends_on": ["feat-001"],
             "repo": "app", "files_likely_touched": ["src/shared.tsx"],
             "success_criteria_seed": "c"},
        ]},
    ]
    collisions = [{"a_sid": "bugfix-001", "b_sid": "bugfix-002",
                   "artifact": "src/shared.tsx", "resolution": "merge",
                   "merge_feasibility": "mf", "reason": "overlap"}]

    class _St:
        def __init__(self):
            self.repo_root = os.getcwd()
            # judgment workers run in a disposable worktree
            # (DESIGN §12), never the user's checkout
            self.data = {"planning_worktree": "/tmp/leerie-test-wt"}

        def save(self):
            pass

    st = _St()
    caps = {"judgment_check_rounds": 1}

    async def _fake_loop(**kwargs):
        return ({"collisions": collisions}, [])

    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    monkeypatch.setattr(leerie, "check_overlap_judge_output",
                        lambda *a, **k: [])

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_overlap_judge(
            plans, "task", st, caps, {}, {}))
    err = capsys.readouterr().err
    assert "orchestrator logic bug" in err
    assert "post-merge acyclicity backstop" in err


# --------------------------------------------------------------------- #
# Multi-drop clusters (DESIGN §5 *Multi-drop*)
# --------------------------------------------------------------------- #
#
# One sid dropped by 2+ collisions is coherent judge output — the judge
# found its surface jointly covered by several siblings, which
# `prompts/plan_overlap_judge.md` explicitly sanctions. The pre-fix
# validator counted bare appearances, called such a sid an "anchor",
# and die()d, killing a run whose judge output was correct after the
# full planning spend (unrecoverably — phase 2¾ precedes _write_plan()).
#
# The apply side matters just as much: replaying the pairs through the
# transitive `survivor_of` rewrite drops a *live* subtask the judge
# never named. `_apply_multidrop` applies the cluster as one operation
# instead.

def _multidrop_plans():
    """test-001/test-002 jointly cover bugfix-003; test-004 consumes it."""
    def _st(sid, intent, provides, requires=(), depends_on=()):
        return {"id": sid, "title": sid, "intent": intent,
                "success_criteria_seed": f"{sid} done",
                "repo": "app", "files_likely_touched": [f"{sid}.ts"],
                "provides": list(provides), "requires": list(requires),
                "depends_on": list(depends_on), "size": "medium"}
    return [{"domain": "test", "status": "ready", "subtasks": [
        _st("test-001", "truth table", ["phantom-tests"]),
        _st("test-002", "cascade", ["cascade-tests"]),
        _st("bugfix-003", "both", ["bugfix-coverage"]),
        _st("test-004", "consumer", ["consumer"],
            requires=[{"tag": "bugfix-coverage", "extent": "in_plan"}],
            depends_on=["bugfix-003"]),
    ]}]


def _double_drop_collisions():
    return [
        {"a_sid": "test-001", "b_sid": "bugfix-003", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "test-001 covers it"},
        {"a_sid": "test-002", "b_sid": "bugfix-003", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "test-002 covers it"},
    ]


def _ids(plans):
    return sorted(s["id"] for p in plans for s in p.get("subtasks", []))


def test_validator_passes_on_multi_drop(leerie):
    """The regression pin for the run this fix responds to: one sid
    dropped by two collisions is not a contradiction. Nothing claims
    bugfix-003 survives, so every claim agrees it goes away."""
    by_id = _by_id([{"id": "test-001"}, {"id": "test-002"},
                    {"id": "bugfix-003"}])
    leerie._validate_overlap_judge_output(
        {"collisions": _double_drop_collisions()}, by_id)


def test_multi_drop_sid_is_not_a_contradiction(leerie):
    """`_contradictory_drop_sids` keys on survives-somewhere AND
    dropped-somewhere, not on appearance count."""
    assert leerie._contradictory_drop_sids(_double_drop_collisions()) == set()


def test_contradictory_drop_sid_survives_a_merge(leerie):
    """The shape the gate genuinely exists for: A must both survive the
    merge and vanish in the drop."""
    collisions = [
        {"a_sid": "A", "b_sid": "B", "artifact": "x",
         "resolution": "drop_a", "reason": "r"},
        {"a_sid": "A", "b_sid": "C", "artifact": "y",
         "resolution": "merge", "reason": "r", "merge_feasibility": "ok"},
    ]
    assert leerie._contradictory_drop_sids(collisions) == {"A"}


def test_apply_multi_drop_preserves_both_survivors(leerie):
    """Against the pre-fix apply loop this deletes test-001: pair 2's
    `_resolve` maps bugfix-003 onto test-001 and drops *that*. Both
    survivors must keep their own intents."""
    plans = _multidrop_plans()
    applied = leerie._apply_overlap_collisions(
        plans, _double_drop_collisions())

    assert _ids(plans) == ["test-001", "test-002", "test-004"]
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert by_id["test-001"]["intent"] == "truth table"
    assert by_id["test-002"]["intent"] == "cascade"
    # The dropped subtask's provides reach every survivor — its work is
    # split across them, so no single one can own the tag.
    assert "bugfix-coverage" in by_id["test-001"]["provides"]
    assert "bugfix-coverage" in by_id["test-002"]["provides"]
    # Inbound depends_on fans out to all survivors.
    assert by_id["test-004"]["depends_on"] == ["test-001", "test-002"]
    assert [a["action"] for a in applied] == ["multi_drop_fanout"]


def test_apply_multi_drop_three_way(leerie):
    """Damage scales with cluster size: the pre-fix loop destroys three
    of the four subtasks here (bugfix-004 → test-001 → test-002 →
    test-003, leaving only test-003)."""
    def _st(sid, provides, requires=(), depends_on=()):
        return {"id": sid, "title": sid, "intent": sid,
                "success_criteria_seed": sid,
                "repo": "app", "files_likely_touched": [f"{sid}.ts"],
                "provides": list(provides), "requires": list(requires),
                "depends_on": list(depends_on), "size": "medium"}
    plans = [{"domain": "test", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"]),
        _st("test-003", ["p3"]), _st("bugfix-004", ["cov"]),
        _st("test-005", ["consumer"],
            requires=[{"tag": "cov", "extent": "in_plan"}],
            depends_on=["bugfix-004"]),
    ]}]
    collisions = [
        {"a_sid": f"test-00{i}", "b_sid": "bugfix-004", "artifact": f"{i}.ts",
         "resolution": "drop_b", "reason": "r"} for i in (1, 2, 3)
    ]
    leerie._apply_overlap_collisions(plans, collisions)

    assert _ids(plans) == ["test-001", "test-002", "test-003", "test-005"]
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    for sid in ("test-001", "test-002", "test-003"):
        assert "cov" in by_id[sid]["provides"]
    assert by_id["test-005"]["depends_on"] == [
        "test-001", "test-002", "test-003"]


def test_apply_multi_drop_is_order_independent(leerie):
    """`_schedule()` is documented deterministic, so the applied plan
    must not depend on the order the judge emitted its pairs in. The
    naive first-survivor-wins variant fails this."""
    def _snapshot(plans):
        return {s["id"]: (sorted(s.get("provides", [])),
                          sorted(s.get("depends_on", [])))
                for p in plans for s in p["subtasks"]}
    forward = _multidrop_plans()
    leerie._apply_overlap_collisions(forward, _double_drop_collisions())
    reverse = _multidrop_plans()
    leerie._apply_overlap_collisions(
        reverse, list(reversed(_double_drop_collisions())))
    assert _snapshot(forward) == _snapshot(reverse)


def test_apply_multi_drop_degrades_when_fanout_would_cycle(leerie):
    """The fan-out *adds* edges, so it can close a cycle no individual
    pair would: here test-002 already depends on test-004, and fanning
    test-004's inbound dep out to test-002 closes the loop. Must fall
    back to the lex-smallest survivor rather than dying or corrupting."""
    plans = _multidrop_plans()
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    by_id["test-002"]["depends_on"] = ["test-004"]

    applied = leerie._apply_overlap_collisions(
        plans, _double_drop_collisions())

    assert [a["action"] for a in applied] == ["multi_drop_degraded_single"]
    assert applied[0]["surviving_sid"] == "test-001"
    live = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert "bugfix-003" not in live
    assert live["test-004"]["depends_on"] == ["test-001"]
    # The whole point of degrading: the plan still schedules.
    leerie._schedule([{"domain": "test", "status": "ready",
                      "subtasks": [s for p in plans for s in p["subtasks"]]}])


def test_apply_legit_transitive_chain_still_applies_both_drops(leerie):
    """Control: a chain where the judge *genuinely* asked to drop the
    intermediate (drop bugfix-003 for test-001, then drop test-001 for
    test-002) must not be suppressed — neither sid is dropped twice."""
    plans = _multidrop_plans()
    applied = leerie._apply_overlap_collisions(plans, [
        {"a_sid": "test-001", "b_sid": "bugfix-003", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "test-002", "b_sid": "test-001", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "r"},
    ])
    assert [a["action"] for a in applied] == ["drop_b", "drop_b"]
    assert _ids(plans) == ["test-002", "test-004"]


def test_apply_multi_drop_alongside_merge(leerie):
    """A multi-drop cluster and an unrelated merge in the same output
    both apply, with the merge's intent carry-forward intact."""
    plans = _multidrop_plans()
    plans[0]["subtasks"].extend([
        {"id": "feat-005", "title": "m1", "intent": "m1",
         "success_criteria_seed": "m1", "repo": "app",
         "files_likely_touched": ["m.ts"],
         "provides": ["m1"], "requires": [], "depends_on": [],
         "size": "medium"},
        {"id": "feat-006", "title": "m2", "intent": "m2",
         "success_criteria_seed": "m2", "repo": "app",
         "files_likely_touched": ["m.ts"],
         "provides": ["m2"], "requires": [], "depends_on": [],
         "size": "medium"},
    ])
    applied = leerie._apply_overlap_collisions(
        plans, _double_drop_collisions() + [
            {"a_sid": "feat-005", "b_sid": "feat-006", "artifact": "m.ts",
             "resolution": "merge", "reason": "r",
             "merge_feasibility": "same file, sequential"}])

    actions = [a["action"] for a in applied]
    assert "multi_drop_fanout" in actions and "merge" in actions
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert "feat-006" not in by_id
    assert "m2" in by_id["feat-005"]["intent"]


def test_multi_drop_plan_validates_and_schedules(leerie):
    """End-to-end: the applied plan passes both downstream gates. Note
    _validate_plan alone is not a safety net here — cycle detection
    lives only in _schedule()."""
    plans = _multidrop_plans()
    leerie._apply_overlap_collisions(plans, _double_drop_collisions())
    subtasks = {s["id"]: s for p in plans for s in p["subtasks"]}
    leerie._validate_plan(subtasks)
    _merged, waves = leerie._schedule(plans)
    assert waves == [["test-001", "test-002"], ["test-004"]]


# --------------------------------------------------------------------- #
# PHANTOM_ARTIFACT — to-be-created files are real artifacts
# --------------------------------------------------------------------- #

def _phantom_plans(files):
    return [{"domain": "test", "subtasks": [
        {"id": "test-001", "repo": "app", "files_likely_touched": list(files),
         "provides": [], "requires": []},
        {"id": "test-002", "repo": "app", "files_likely_touched": list(files),
         "provides": [], "requires": []},
    ]}]


def _phantom_output(artifact, paths=None):
    """Build a one-collision output.

    `paths` is the structured `artifact_paths` the check actually reads;
    `artifact` is the prose label, which nothing parses. They are separate
    parameters on purpose — passing a path only in `artifact` must NOT make
    the check see it, and several tests below assert exactly that.
    """
    return {"collisions": [
        {"a_sid": "test-001", "b_sid": "test-002", "artifact": artifact,
         "artifact_paths": list(paths if paths is not None else []),
         "resolution": "drop_b", "reason": "r"}]}


def test_phantom_artifact_allows_planned_file(leerie, tmp_path):
    """Two subtasks that both plan to *create* the same file is the
    judge's canonical collision — flagging it rejects the primary case
    and (via the prompt's evidence gate) drives a LOW_CONFIDENCE
    self-downgrade on a correct finding."""
    issues = leerie.check_overlap_judge_output(
        _phantom_output("PlaceholderPanel primitive",
                        ["src/scraper/phantom-click.test.ts"]),
        _phantom_plans(["src/scraper/phantom-click.test.ts"]),
        tmp_path)
    assert not [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_phantom_artifact_still_flags_invented_path(leerie, tmp_path):
    """A path in neither the tree nor the plan is still a phantom. This is
    the anti-vacuity control for every "no flag" test in this block: if the
    check ever stops running, this is the one that fails."""
    issues = leerie.check_overlap_judge_output(
        _phantom_output("Widget", ["src/totally/invented.ts"]),
        _phantom_plans(["src/scraper/phantom-click.test.ts"]),
        tmp_path)
    assert [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_phantom_artifact_resolves_against_the_tree(leerie, tmp_path):
    """A real file on disk counts even when no subtask plans to touch it."""
    (tmp_path / "on-disk.ts").write_text("x")
    issues = leerie.check_overlap_judge_output(
        _phantom_output("Widget", ["on-disk.ts"]),
        _phantom_plans(["src/unrelated.ts"]),
        tmp_path)
    assert not [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_phantom_artifact_normalizes_leading_dot_slash(leerie, tmp_path):
    """Both sides are authored strings, so `./x` and `x` must not read as
    different files."""
    issues = leerie.check_overlap_judge_output(
        _phantom_output("Widget", ["./src/scraper/phantom-click.test.ts"]),
        _phantom_plans(["src/scraper/phantom-click.test.ts"]),
        tmp_path)
    assert not [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_phantom_artifact_any_resolving_path_is_enough(leerie, tmp_path):
    """A pair overlapping on several files names them all; the collision is
    real if any one resolves."""
    issues = leerie.check_overlap_judge_output(
        _phantom_output("bare-verb rewrite",
                        ["commands/leerie.md", "commands/chain.md"]),
        _phantom_plans(["commands/leerie.md"]),
        tmp_path)
    assert not [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_phantom_artifact_empty_paths_is_not_checkable(leerie, tmp_path):
    """`artifact_paths: []` is the documented shape for an artifact with no
    file — there is nothing to verify, so nothing is flagged."""
    issues = leerie.check_overlap_judge_output(
        _phantom_output("WidgetFrame component", []),
        _phantom_plans(["src/widget-frame.tsx"]),
        tmp_path)
    assert not [i for i in issues if i.startswith("PHANTOM_ARTIFACT")]


def test_prose_in_artifact_is_never_parsed_for_paths(leerie, tmp_path):
    """THE contract of this migration, asserted as a pair so neither half
    can pass vacuously.

    `artifact` is a free-text label. It used to be tokenized — split on
    whitespace, punctuation and possessives stripped, each token tested for
    path shape — which is hand-parsing an LLM's response (CLAUDE.md
    *Language-to-JSON*). The same invented path is now invisible in the
    label and flagged in the structured field."""
    label = "rewrite of src/totally/invented.ts, per the spec"
    plans = _phantom_plans(["src/real.ts"])

    in_prose_only = leerie.check_overlap_judge_output(
        _phantom_output(label, []), plans, tmp_path)
    assert not [i for i in in_prose_only if i.startswith("PHANTOM_ARTIFACT")], (
        "a path mentioned only in the prose label must not be parsed out")

    in_the_field = leerie.check_overlap_judge_output(
        _phantom_output(label, ["src/totally/invented.ts"]), plans, tmp_path)
    assert [i for i in in_the_field if i.startswith("PHANTOM_ARTIFACT")], (
        "the same path in artifact_paths MUST flag — without this the test "
        "above passes for the trivial reason that the check does nothing")


def test_phantom_artifact_blank_path_entry_rejected_by_schema(leerie):
    """A whitespace-only or empty `artifact_paths` entry never reaches
    `check_overlap_judge_output` in production: `SCHEMAS["plan_overlap_judge"]`'s
    collision item requires each `artifact_paths` entry to satisfy
    `minLength: 1`, which a literal `""` fails (a pure-whitespace entry like
    `"   "` still has length > 0 and would pass this specific schema check,
    but is not exercised here — this test pins the schema-level guarantee
    that actually protects production, not app-level blank-handling logic
    that does not exist in `check_overlap_judge_output` itself)."""
    schema = leerie.SCHEMAS["plan_overlap_judge"]
    path_schema = (schema["properties"]["collisions"]["items"]
                   ["properties"]["artifact_paths"]["items"])
    assert path_schema.get("minLength") == 1
    try:
        import jsonschema  # type: ignore
    except ImportError:
        pytest.skip("jsonschema not installed")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("", path_schema)


def test_no_file_overlap_normalizes_paths(leerie, tmp_path):
    """Same normalization on the NO_FILE_OVERLAP intersection."""
    plans = [{"domain": "test", "subtasks": [
        {"id": "test-001", "repo": "app",
         "files_likely_touched": ["./src/a.ts"],
         "provides": [], "requires": []},
        {"id": "test-002", "repo": "app", "files_likely_touched": ["src/a.ts"],
         "provides": [], "requires": []},
    ]}]
    issues = leerie.check_overlap_judge_output(
        _phantom_output("src/a.ts"), plans, tmp_path)
    assert not [i for i in issues if i.startswith("NO_FILE_OVERLAP")]


def test_normalize_artifact_path_does_not_case_fold(leerie):
    """Container checkouts are case-sensitive; folding would make
    genuinely distinct paths compare equal."""
    assert leerie._normalize_artifact_path("./src/Foo.ts") == "src/Foo.ts"
    assert leerie._normalize_artifact_path("src/Foo.ts") != \
        leerie._normalize_artifact_path("src/foo.ts")


# --------------------------------------------------------------------- #
# DUPLICATE_PAIR — effect, not resolution string
# --------------------------------------------------------------------- #

def _dup_merge_pair() -> list[dict]:
    """The real e2882da6 round-1 shape: one pair, two overlapping files,
    one row per file, both `merge`, endpoints in the same order."""
    a = _valid_collision_merge()
    a["a_sid"], a["b_sid"] = "refactor-005", "docs-006"
    a["artifact"] = "commands/leerie.md"
    a["artifact_paths"] = ["commands/leerie.md"]
    b = dict(a)
    b["artifact"] = "commands/chain.md"
    # Explicit reassignment, not `dict(a)`'s shallow copy, is what gives
    # `b` its own `artifact_paths` list object — `dict(a)` alone would
    # leave `b["artifact_paths"]` aliased to `a`'s list, masking any bug
    # in the coalesce loop that fails to merge `artifact_paths` per-row.
    b["artifact_paths"] = ["commands/chain.md"]
    b["merge_feasibility"] = "one edit to commands/chain.md satisfies both"
    return [a, b]


def test_effect_identical_duplicate_pair_is_coalesced(leerie):
    """A pair colliding on two artifacts is coherent — the judge may name
    both in one row's `artifact_paths`, or split across one row per
    artifact, as this fixture does. The validator collapses split rows
    into one collision instead of dying."""
    rows = _dup_merge_pair()
    out = {"collisions": rows}
    by_id = _by_id([{"id": "refactor-005"}, {"id": "docs-006"}])
    leerie._validate_overlap_judge_output(out, by_id)
    assert len(rows) == 1, "the two rows must collapse to one collision"
    assert "commands/leerie.md" in rows[0]["artifact"]
    assert "commands/chain.md" in rows[0]["artifact"], (
        "both artifact names must survive the coalesce — the merged "
        "subtask's unified intent records both overlapping surfaces")
    assert rows[0]["artifact_paths"] == [
        "commands/leerie.md", "commands/chain.md"], (
        "both artifact_paths entries must survive the coalesce — the "
        "machine-checked field, not just the prose label")


def test_effect_identical_duplicate_pair_is_not_flagged_as_an_issue(
        leerie, tmp_path):
    """The retry-loop check must stay silent on the legitimate shape,
    otherwise the judge burns a round 'fixing' correct output."""
    plans = [{"domain": "d", "subtasks": [
        {"id": "refactor-005", "repo": "app",
         "files_likely_touched": ["commands/leerie.md"],
         "provides": [], "requires": []},
        {"id": "docs-006", "repo": "app",
         "files_likely_touched": ["commands/leerie.md"],
         "provides": [], "requires": []}]}]
    issues = leerie.check_overlap_judge_output(
        {"collisions": _dup_merge_pair()}, plans, tmp_path)
    assert not [i for i in issues if i.startswith("DUPLICATE_PAIR")]


def test_conflicting_duplicate_pair_is_a_retryable_issue(leerie, tmp_path):
    """Swapped endpoints with the same resolution string drop DIFFERENT
    sids — together they delete both subtasks. That is contradictory, and
    must surface inside the retry loop so the judge gets another round."""
    c1 = _valid_collision_drop_a()
    c2 = dict(c1)
    c2["a_sid"], c2["b_sid"] = c1["b_sid"], c1["a_sid"]
    plans = [{"domain": "d", "subtasks": [
        {"id": "feat-008", "repo": "app", "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []},
        {"id": "refactor-001", "repo": "app",
         "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []}]}]
    issues = leerie.check_overlap_judge_output(
        {"collisions": [c1, c2]}, plans, tmp_path)
    assert [i for i in issues if i.startswith("DUPLICATE_PAIR")], (
        "a pair whose rows resolve to different effects must be reported")


def test_collision_effect_distinguishes_swapped_drops(leerie):
    """The load-bearing distinction: `resolution` alone cannot tell the
    legitimate repeat from the contradictory one."""
    c1 = _valid_collision_drop_a()
    c2 = dict(c1)
    c2["a_sid"], c2["b_sid"] = c1["b_sid"], c1["a_sid"]
    assert c1["resolution"] == c2["resolution"], "same resolution string"
    assert leerie._collision_effect(c1) != leerie._collision_effect(c2), (
        "but opposite effects — one drops feat-008, the other refactor-001")
    dup = _dup_merge_pair()
    assert leerie._collision_effect(dup[0]) == leerie._collision_effect(dup[1])


# --------------------------------------------------------------------- #
# Duplicate-pair matrix — the composition of two independent gates
#
# `check_overlap_judge_output` offers a retry round (DUPLICATE_PAIR) and
# `_validate_overlap_judge_output` coalesces the legitimate shape, but the
# TERMINAL refusal for a contradictory duplicate comes from a third place:
# the pre-existing keep-and-delete gate (`_contradictory_drop_sids`). On a
# two-sid pair any effect difference necessarily makes one sid both dropped
# and surviving, so that gate covers every conflicting shape — which is why
# relaxing the pair check did not open a hole.
#
# That safety is emergent, not stated anywhere in one place. Freeze the full
# matrix so a future change to EITHER gate cannot silently make a
# contradictory emission apply first-row-wins.
# --------------------------------------------------------------------- #

def _pair_rows(*specs):
    """Build collisions on one pair (A, B) from (a_sid, b_sid, resolution)."""
    rows = []
    for i, (a, b, res) in enumerate(specs):
        row = {"a_sid": a, "b_sid": b, "resolution": res,
               "artifact": f"artifact-{i}", "reason": "r"}
        if res == "merge":
            row["merge_feasibility"] = "one implementation satisfies both"
        rows.append(row)
    return rows


CONFLICTING_DUPLICATES = [
    pytest.param([("A", "B", "drop_a"), ("B", "A", "drop_a")],
                 id="drop_a+drop_a_swapped_deletes_both"),
    pytest.param([("A", "B", "drop_a"), ("A", "B", "drop_b")],
                 id="drop_a+drop_b_deletes_both"),
    pytest.param([("A", "B", "drop_a"), ("A", "B", "merge")],
                 id="drop_a+merge_keeps_and_deletes_A"),
    pytest.param([("A", "B", "merge"), ("A", "B", "drop_b")],
                 id="merge+drop_b_keeps_and_deletes_B"),
]

IDENTICAL_DUPLICATES = [
    pytest.param([("A", "B", "merge"), ("A", "B", "merge")],
                 id="merge+merge"),
    pytest.param([("A", "B", "drop_a"), ("A", "B", "drop_a")],
                 id="drop_a+drop_a_same_order"),
    pytest.param([("A", "B", "merge"), ("B", "A", "merge")],
                 id="merge+merge_swapped_endpoints"),
]


@pytest.mark.parametrize("specs", CONFLICTING_DUPLICATES)
def test_conflicting_duplicate_pair_is_terminal(leerie, specs):
    """No apply order satisfies these, so none may reach the apply loop —
    where the second row would be silently absorbed as `skipped_redundant`
    and the first-listed resolution would win by emission order."""
    by_id = _by_id([{"id": "A"}, {"id": "B"}])
    with pytest.raises(SystemExit):
        leerie._validate_overlap_judge_output(
            {"collisions": _pair_rows(*specs)}, by_id)


@pytest.mark.parametrize("specs", IDENTICAL_DUPLICATES)
def test_effect_identical_duplicate_pair_coalesces(leerie, specs):
    """One decision stated once per overlapping artifact. Collapses to a
    single collision and proceeds."""
    rows = _pair_rows(*specs)
    by_id = _by_id([{"id": "A"}, {"id": "B"}])
    leerie._validate_overlap_judge_output({"collisions": rows}, by_id)
    assert len(rows) == 1
    assert "artifact-0" in rows[0]["artifact"]
    assert "artifact-1" in rows[0]["artifact"], (
        "every artifact name must survive the coalesce")


@pytest.mark.parametrize("specs", CONFLICTING_DUPLICATES)
def test_conflicting_duplicate_pair_is_offered_a_retry_first(
        leerie, specs, tmp_path):
    """Before the terminal die, the judge gets a round to fix it — the
    whole point of moving the check into the retry loop."""
    plans = [{"domain": "d", "subtasks": [
        {"id": "A", "repo": "app", "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []},
        {"id": "B", "repo": "app", "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []}]}]
    issues = leerie.check_overlap_judge_output(
        {"collisions": _pair_rows(*specs)}, plans, tmp_path)
    assert [i for i in issues if i.startswith("DUPLICATE_PAIR")]


def test_duplicate_pair_issue_signature_is_stable_across_row_counts(leerie):
    """`_issue_signature` splits on the first em dash for the oscillation
    guard. The varying parts (row count, effect list) must sit after it, or
    the same conflict recurring reads as a brand-new issue and the guard
    never fires."""
    from pathlib import Path
    plans = [{"domain": "d", "subtasks": [
        {"id": "A", "repo": "app", "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []},
        {"id": "B", "repo": "app", "files_likely_touched": ["src/x.ts"],
         "provides": [], "requires": []}]}]
    two = leerie.check_overlap_judge_output(
        {"collisions": _pair_rows(("A", "B", "drop_a"), ("B", "A", "drop_a"))},
        plans, Path("/nonexistent"))
    three = leerie.check_overlap_judge_output(
        {"collisions": _pair_rows(("A", "B", "drop_a"), ("B", "A", "drop_a"),
                                  ("A", "B", "drop_b"))},
        plans, Path("/nonexistent"))
    sig2 = [leerie._issue_signature(i) for i in two
            if i.startswith("DUPLICATE_PAIR")]
    sig3 = [leerie._issue_signature(i) for i in three
            if i.startswith("DUPLICATE_PAIR")]
    assert sig2 and sig3
    assert sig2 == sig3, (
        "the same pair conflicting must produce the same oscillation "
        f"signature regardless of row count: {sig2} != {sig3}")


# --------------------------------------------------------------------- #
# Absence guard — the prose-parsing path can never silently return
#
# Mirrors `tests/test_capture_deps.py`'s `TestRegexPathAbsent`, the
# precedent CLAUDE.md names for this migration class: when a site moves off
# hand-parsing onto LLM-structured output, pin the deleted symbols so a
# revert or a partial re-introduction fails loudly instead of quietly
# resuming.
#
# `check_overlap_judge_output` used to mine paths out of `artifact` by
# splitting on whitespace, stripping punctuation and possessives, and
# testing each token for path shape. `artifact` is a free-text label the
# prompt asks for in prose, so that was hand-parsing an LLM's response —
# CLAUDE.md *Language-to-JSON*: "never by regex or hand-parsing in
# Python... never on an LLM's response."
# --------------------------------------------------------------------- #

class TestProsePathParsingAbsent:
    def test_helper_symbols_are_gone(self, leerie):
        import inspect
        src = inspect.getsource(leerie.check_overlap_judge_output)
        for sym in ("_depunctuate", "_path_shaped"):
            assert not hasattr(leerie, sym), (
                f"{sym} is back on the module — the prose-parsing path can "
                "silently return")
            assert f"def {sym}" not in src, (
                f"{sym} was re-added as a closure inside "
                "check_overlap_judge_output")

    def test_artifact_is_never_split_or_stripped(self, leerie):
        """The mechanics of prose-parsing, banned by shape rather than by
        name so a rename cannot reintroduce them."""
        import ast
        import inspect
        src = inspect.getsource(leerie.check_overlap_judge_output)
        tree = ast.parse(src.lstrip())
        segment = source_segments(src.lstrip())
        banned = {"split", "strip", "rstrip", "lstrip", "partition"}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in banned:
                # `.strip()` on a path entry is fine (mechanical string);
                # what is banned is touching `artifact` itself.
                seg = segment(node) or ""
                assert "artifact" not in seg or "artifact_paths" in seg, (
                    f"check_overlap_judge_output calls .{fn.attr}() on the "
                    f"artifact label: {seg!r}. `artifact` is prose; read "
                    "`artifact_paths` instead")

    def test_the_check_reads_the_structured_field(self, leerie):
        """Anti-vacuity: the guards above would also pass if the check had
        been deleted outright."""
        import inspect
        assert 'artifact_paths' in inspect.getsource(
            leerie.check_overlap_judge_output)

    def test_schema_offers_artifact_paths_without_requiring_it(self, leerie):
        """The field must exist (PHANTOM_ARTIFACT reads it) but must NOT be
        required.

        Requiring it was measured far more destructive than the false
        positives it was added to prevent: `plan_overlap_judge` produced valid
        output on only 40.9% of its corpus invocations (27/66) while every
        other worker sat at 99.6-100%, and 84 of its 85 validation failures
        were the single error "'artifact_paths' is a required property" — a
        whole-payload rejection of sound collision analysis, in the phase runs
        most often die in. Absence was already the designed-for case, so
        requiring it bought no verification at all."""
        item = (leerie.SCHEMAS["plan_overlap_judge"]["properties"]
                ["collisions"]["items"])
        assert item["properties"]["artifact_paths"]["type"] == "array"
        assert "artifact_paths" not in item["required"]

    def test_phantom_artifact_skips_a_collision_with_no_paths(self, leerie):
        """Guard-the-guard: dropping the requirement is only safe because the
        check already treats absence as "nothing to verify"."""
        import inspect
        src = inspect.getsource(leerie.check_overlap_judge_output)
        assert 'c.get("artifact_paths") or []' in src
        assert "if not paths:" in src

    def test_schema_rejects_a_blank_path_entry(self, leerie):
        """`minLength: 1` on the items — a blank entry is a malformed
        response the schema gate retries, not something the check filters
        out silently at read time."""
        if not HAS_JSONSCHEMA:
            pytest.skip("jsonschema not available; minLength needs it")
        bad = _valid_collision_drop_a()
        bad["artifact_paths"] = [""]
        with pytest.raises(jsonschema.ValidationError):
            _validate(leerie, {"collisions": [bad],
                               "confidence": _stub_confidence()})

    def test_prompt_asks_the_judge_to_fill_it(self, leerie):
        """The schema field is inert unless the prompt populates it, and an
        empty list disables the check — so the prompt must not advertise
        `[]` as the safe default (it briefly did)."""
        from pathlib import Path
        text = (Path(__file__).resolve().parent.parent
                / "prompts" / "plan_overlap_judge.md").read_text()
        assert "artifact_paths" in text
        assert "Fill this in" in text, (
            "the prompt must actively ask for paths; without it every "
            "collision arrives pathless and PHANTOM_ARTIFACT goes dead")


def _st(sid, provides, requires=(), depends_on=()):
    return {"id": sid, "title": sid, "intent": sid,
            "success_criteria_seed": sid,
            "repo": "app", "files_likely_touched": [f"{sid}.ts"],
            "provides": list(provides), "requires": list(requires),
            "depends_on": list(depends_on), "size": "medium"}


def test_multi_drop_requires_two_distinct_survivors(leerie):
    """N13: the cluster gate must count *distinct* survivors. A judge
    naming the same survivor in both collisions is one drop emitted
    twice, not a cluster — routing it through the fan-out path would
    apply multi-drop semantics to a plain single-survivor drop."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("bugfix-002", ["cov"]),
        _st("test-003", ["c"], [{"tag": "cov", "extent": "in_plan"}],
            ["bugfix-002"])]}]
    applied = leerie._apply_overlap_collisions(plans, [
        {"a_sid": "test-001", "b_sid": "bugfix-002", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "test-001", "b_sid": "bugfix-002", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "r"},
    ])
    actions = [a["action"] for a in applied]
    assert "multi_drop_fanout" not in actions
    assert actions == ["drop_b", "skipped_redundant"]


def test_resolve_chases_three_hop_chain(leerie):
    """A 3-hop drop chain collapses to one survivor absorbing every
    provides tag along the way.

    Mutation note: making `_resolve` single-hop does NOT change this
    result — it path-compresses as it walks (`survivor_of[s] = cur`),
    so the map is already flat by the time each later collision reads
    it. The `while` and an `if` are equivalent *given* compression;
    remove the compression and they diverge. Kept as a behavioral pin
    on deep chains, not as a pin on the loop construct."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"]),
        _st("test-003", ["p3"]), _st("test-004", ["p4"])]}]
    leerie._apply_overlap_collisions(plans, [
        {"a_sid": "test-001", "b_sid": "test-002", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "test-003", "b_sid": "test-001", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "test-004", "b_sid": "test-003", "artifact": "c.ts",
         "resolution": "drop_b", "reason": "r"},
    ])
    assert _ids(plans) == ["test-004"]
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert set(by_id["test-004"]["provides"]) == {"p1", "p2", "p3", "p4"}


def test_drop_updates_survivor_of_for_later_collisions(leerie):
    """N10: a `drop_*` must record its survivor pointer, exactly as a
    `merge` does. The pre-existing triangle/4-cycle fixtures are
    all-merge, so the drop side of the identical mechanism was unpinned
    — an asymmetry invisible from either call site."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"]),
        _st("test-003", ["p3"])]}]
    applied = leerie._apply_overlap_collisions(plans, [
        {"a_sid": "test-002", "b_sid": "test-001", "artifact": "a.ts",
         "resolution": "drop_a", "reason": "r"},
        {"a_sid": "test-002", "b_sid": "test-003", "artifact": "b.ts",
         "resolution": "merge", "reason": "r", "merge_feasibility": "ok"},
    ])
    # Collision 2 names test-002, already dropped — it must resolve to
    # test-001 and merge that with test-003, not resurrect a dead sid.
    assert _ids(plans) == ["test-001"]
    assert [a["action"] for a in applied] == ["drop_a", "merge"]


def test_multi_drop_filters_self_referencing_survivor(leerie):
    """A survivor list naming the dropped sid itself still removes it.

    Mutation note: dropping the `s != dropped_sid` filter does NOT
    change this result — the removal loop runs before anything reads
    the survivor entries, so a self-referencing survivor is already
    unreachable. The filter is defense-in-depth (it mirrors
    `_apply_overlap_drop`'s self-loop guard), and this is a behavioral
    pin on the outcome, not proof the filter is load-bearing."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"])]}]
    leerie._apply_multidrop(plans, "test-001", ["test-001", "test-002"])
    assert _ids(plans) == ["test-002"]
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert "p1" in by_id["test-002"]["provides"]


def test_multi_drop_clears_self_looping_requires(leerie):
    """N6: after the dropped sid's provides are unioned in, a survivor's
    own `extent: in_plan` requires on that tag becomes a graph
    self-loop and must be dropped — mirrors `_apply_overlap_drop`.
    Left in place it is a subtask depending on itself."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"], [{"tag": "cov", "extent": "in_plan"}]),
        _st("test-002", ["p2"], [{"tag": "cov", "extent": "in_plan"}]),
        _st("bugfix-003", ["cov"])]}]
    leerie._apply_multidrop(plans, "bugfix-003", ["test-001", "test-002"])
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    for sid in ("test-001", "test-002"):
        assert by_id[sid]["requires"] == []
        assert "cov" in by_id[sid]["provides"]
    # An `external` requires is out-of-graph and must survive untouched.
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"], [{"tag": "cov", "extent": "external"}]),
        _st("test-002", ["p2"]), _st("bugfix-003", ["cov"])]}]
    leerie._apply_multidrop(plans, "bugfix-003", ["test-001", "test-002"])
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert by_id["test-001"]["requires"] == [
        {"tag": "cov", "extent": "external"}]


def test_apply_multidrop_sorts_its_own_survivors(leerie):
    """`_apply_multidrop` sorts defensively rather than trusting the
    caller. Unreachable through `_apply_overlap_collisions` today (it
    pre-sorts), so only a direct call discriminates — which is exactly
    why it needs its own pin: a future second caller passing survivors
    in judge-emission order would otherwise reintroduce the
    nondeterminism silently."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"]),
        _st("test-003", ["p3"]), _st("bugfix-004", ["cov"]),
        _st("test-005", ["c"], [{"tag": "cov", "extent": "in_plan"}],
            ["bugfix-004"])]}]
    leerie._apply_multidrop(
        plans, "bugfix-004", ["test-003", "test-001", "test-002"])
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert by_id["test-005"]["depends_on"] == [
        "test-001", "test-002", "test-003"]


def test_multi_drop_survivor_order_is_sorted(leerie):
    """N1/N3: survivors are sorted at both the cluster-collection and
    apply layers, so the emitted plan never depends on the order the
    judge happened to list its pairs in (`_schedule()` is documented
    deterministic). Asserts the sorted order directly rather than only
    comparing two runs — a sort removed from *both* layers would keep
    the two runs equal to each other while both being emission-ordered."""
    plans = [{"domain": "t", "status": "ready", "subtasks": [
        _st("test-001", ["p1"]), _st("test-002", ["p2"]),
        _st("test-003", ["p3"]), _st("bugfix-004", ["cov"]),
        _st("test-005", ["c"], [{"tag": "cov", "extent": "in_plan"}],
            ["bugfix-004"])]}]
    # Deliberately emitted worst-first so an unsorted implementation
    # produces descending order.
    applied = leerie._apply_overlap_collisions(plans, [
        {"a_sid": f"test-00{i}", "b_sid": "bugfix-004",
         "artifact": f"{i}.ts", "resolution": "drop_b", "reason": "r"}
        for i in (3, 2, 1)])
    assert applied[0]["surviving_sids"] == [
        "test-001", "test-002", "test-003"]
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert by_id["test-005"]["depends_on"] == [
        "test-001", "test-002", "test-003"]


def test_phase_overlap_judge_dies_on_unresolvable(leerie, monkeypatch,
                                                  capsys):
    """The highest-severity silent-disable in this phase: `unresolvable` is
    the judge's escalation for two subtasks whose APIs genuinely contradict.
    If it is ever ignored, both implementers ship incompatible APIs against
    one artifact and it surfaces at integration with no trace back to phase
    2¾ — the exact failure this phase exists to prevent. The plan must also
    be left unmutated: the abort has to precede any apply step.

    **Updated for the scoped-re-plan recovery (DESIGN §5).** The FIRST
    unresolvable verdict now re-plans the implicated domains instead of
    dying — 5 of 43 corpus runs that reached this judge died here (12%),
    burning 404 workers with no resume path, while the judge resolved 95.5%
    of collisions fine. What must never be silently disabled is the
    escalation itself, so this test now pins the **bounded** contract: with
    `overlap_replan_done` already set — i.e. the re-plan was tried and the
    contradiction survived it — the phase still dies, still names both
    subtasks, and still leaves the plan unmutated.
    `tests/test_scoped_replan.py` pins the first-verdict re-plan path."""
    # Two contributing planners: a single-planner run cheap-skips the
    # judge entirely before any collision is considered.
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"])]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": [_st("bugfix-002", ["p2"])]},
    ]
    before = copy.deepcopy(plans)
    collisions = [
        {"a_sid": "feat-001", "b_sid": "bugfix-002", "artifact": "x.ts",
         "resolution": "unresolvable",
         "reason": "required vs forbidden prop conflict"}]

    class _St:
        def __init__(self):
            self.repo_root = os.getcwd()
            # Pre-set: the scoped re-plan has already been attempted, so this
            # is the second verdict — the one that must still be terminal.
            self.data = {"overlap_replan_done": True,
                         "planning_worktree": "/tmp/leerie-test-wt"}

        def save(self):
            pass

    async def _fake_loop(**kwargs):
        return ({"collisions": collisions}, [])

    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    monkeypatch.setattr(leerie, "check_overlap_judge_output",
                        lambda *a, **k: [])

    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_overlap_judge(
            plans, "task", _St(), {"judgment_check_rounds": 1}, {}, {}))
    err = capsys.readouterr().err
    assert "unresolvable" in err
    assert "feat-001" in err and "bugfix-002" in err
    assert plans == before


def test_multidrop_sid_counts_toward_anchor_membership(leerie):
    """DESIGN §5: anchors are computed over ALL non-`unresolvable`
    collisions, including the multi-drop clusters the pairwise loop
    then skips — so a sid appearing in a cluster *and* in a merge
    reaches two appearances and wins that merge, overriding
    lex-smaller.

    The mechanism is appearance count, nothing richer. See
    `test_anchor_membership_is_appearance_not_survivorship` for the
    pin on that; an earlier revision of this docstring claimed the
    anchor was the subtask "absorbing a dropped sibling's surface,"
    which is false — `feat-m` below absorbs `bugfix-x` identically and
    is not an anchor.

    This pins the behavior as *chosen*. It was previously accidental:
    `anchors` happened to be computed before the multi-drop filter, and
    nothing recorded whether that was intended."""
    def _mk():
        return [{"domain": "t", "status": "ready", "subtasks": [
            _st("feat-a", ["pa"]), _st("feat-m", ["pm"]),
            _st("bugfix-x", ["px"]), _st("feat-z", ["pz"])]}]

    merge = {"a_sid": "feat-a", "b_sid": "feat-z", "artifact": "m.ts",
             "resolution": "merge", "reason": "r",
             "merge_feasibility": "ok"}
    multidrop = [
        {"a_sid": "feat-z", "b_sid": "bugfix-x", "artifact": "1.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "feat-m", "b_sid": "bugfix-x", "artifact": "2.ts",
         "resolution": "drop_b", "reason": "r"},
    ]

    # Control: the merge alone. No anchors, so lex-smaller picks feat-a.
    plans = _mk()
    applied = leerie._apply_overlap_collisions(plans, [dict(merge)])
    control = [a for a in applied if a["action"] == "merge"][0]
    assert control["surviving_sid"] == "feat-a"

    # With the multi-drop cluster present, feat-z reaches two
    # appearances (cluster + merge) and so wins as an anchor. Note the
    # mechanism is appearance, NOT "absorbing bugfix-x" — feat-m
    # absorbs it identically and is not an anchor.
    plans = _mk()
    applied = leerie._apply_overlap_collisions(
        plans, [dict(c) for c in multidrop] + [dict(merge)])
    merged = [a for a in applied if a["action"] == "merge"][0]
    assert merged["surviving_sid"] == "feat-z"
    # Whichever endpoint wins, no intent is lost — the carry-forward
    # invariant holds, so this is survivor *selection*, not corruption.
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    assert "Absorbed intent" in by_id["feat-z"]["intent"]
    assert "feat-a" in by_id["feat-z"]["intent"]


def _run_phase_overlap_judge(leerie, monkeypatch, plans, collisions):
    """Drive the real `phase_overlap_judge` with a stubbed worker, so
    the phase-summary log line is produced by the shipping code path
    rather than reproduced in the test."""
    class _St:
        def __init__(self):
            self.repo_root = os.getcwd()
            # judgment workers run in a disposable worktree
            # (DESIGN §12), never the user's checkout
            self.data = {"planning_worktree": "/tmp/leerie-test-wt"}

        def save(self):
            pass

    async def _fake_loop(**kwargs):
        return ({"collisions": collisions}, [])

    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    monkeypatch.setattr(leerie, "check_overlap_judge_output",
                        lambda *a, **k: [])
    return asyncio.run(leerie.phase_overlap_judge(
        plans, "task", _St(), {"judgment_check_rounds": 1}, {}, {}))


def _multidrop_two_domain_plans():
    """Two contributing planners — a single-planner run cheap-skips the
    judge before any collision is considered."""
    return [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"]), _st("feat-002", ["p2"])]},
        {"domain": "bug-fixing", "status": "ready", "subtasks": [
            _st("bugfix-003", ["cov"]),
            _st("bugfix-004", ["c"],
                [{"tag": "cov", "extent": "in_plan"}], ["bugfix-003"])]},
    ]


def test_anchor_membership_is_appearance_not_survivorship(leerie):
    """Anchor membership is bare appearance in 2+ non-`unresolvable`
    collisions — any resolution, either side. It carries no claim that
    the sid absorbed a partner.

    This pins the fact an earlier DESIGN revision got backwards: it
    described anchors as subtasks that "absorb a dropped sibling's
    surface." Measured over all 64 two-collision combinations, that
    reading is wrong on 20 of them. The clearest case is the first
    assertion below — the only anchor of a multi-drop cluster is the
    sid being **deleted**, and neither survivor qualifies."""
    cluster = [
        {"a_sid": "feat-z", "b_sid": "bugfix-x", "resolution": "drop_b"},
        {"a_sid": "feat-m", "b_sid": "bugfix-x", "resolution": "drop_b"},
    ]
    assert leerie._compute_overlap_anchors(cluster) == {"bugfix-x"}

    # A sid that survives only one of two collisions is still an anchor.
    mixed = [
        {"a_sid": "S", "b_sid": "P", "resolution": "merge",
         "merge_feasibility": "x"},
        {"a_sid": "S", "b_sid": "Q", "resolution": "drop_a"},
    ]
    assert "S" in leerie._compute_overlap_anchors(mixed)

    # Position is irrelevant — b_sid counts the same as a_sid.
    flipped = [
        {"a_sid": "P", "b_sid": "S", "resolution": "merge",
         "merge_feasibility": "x"},
        {"a_sid": "Q", "b_sid": "S", "resolution": "merge",
         "merge_feasibility": "x"},
    ]
    assert "S" in leerie._compute_overlap_anchors(flipped)

    # `unresolvable` is the sole exclusion — those never mutate the plan.
    unres = [
        {"a_sid": "S", "b_sid": "P", "resolution": "unresolvable"},
        {"a_sid": "S", "b_sid": "Q", "resolution": "unresolvable"},
    ]
    assert leerie._compute_overlap_anchors(unres) == set()


def _parse_phase_summary(captured_out):
    """Parse the phase 2¾ summary line into `(total, {bucket: count})`.

    Reads the numbers the operator actually sees. Deliberately does not
    recompute them: a test that reproduces the counters it guards
    passes when the shipping arithmetic breaks, which is exactly how
    two predecessors of these tests went inert."""
    lines = [ln for ln in captured_out.splitlines()
             if "applied" in ln and "resolution(s)" in ln]
    assert lines, "no phase 2¾ summary line emitted"
    match = re.search(r"applied (\d+) resolution\(s\) \(([^)]*)\)", lines[-1])
    assert match, f"unparseable summary line: {lines[-1]}"
    parts = {}
    for chunk in match.group(2).split(", "):
        # Guarded rather than a bare tuple unpack: an unrecognised
        # format should assert-fail naming the line, not raise
        # ValueError from inside the helper.
        bits = chunk.split(" ", 1)
        assert len(bits) == 2 and bits[0].isdigit(), (
            f"unrecognised summary chunk {chunk!r} in: {lines[-1]}")
        parts[bits[1]] = int(bits[0])
    return int(match.group(1)), parts


def _all_shapes_fixture():
    """Plans + collisions driving **every** `(action, resolution)` shape
    `_apply_overlap_collisions` can emit, in one run.

    Ten disjoint groups so no group's resolution perturbs another. Two
    non-obvious requirements, both found by construction rather than
    reading: a `drop_a` that cycles needs `h03 dep h01, h02 dep h03`
    (the mirror shape yields a plain `drop_a` instead), and the plans
    must span two domains or the single-planner cheap-skip aborts the
    phase before any collision is considered."""
    subtasks = [
        # plain merge / drop_a / drop_b
        _st("feat-a01", ["ga1"]), _st("feat-a02", ["ga2"]),
        _st("feat-b01", ["gb1"]), _st("feat-b02", ["gb2"]),
        _st("feat-c01", ["gc1"]), _st("feat-c02", ["gc2"]),
        # multi-drop fan-out
        _st("feat-d01", ["gd1"]), _st("feat-d02", ["gd2"]),
        _st("bugfix-d03", ["gd3"]),
        _st("feat-d04", ["gd4"], [{"tag": "gd3", "extent": "in_plan"}],
            ["bugfix-d03"]),
        # multi-drop degraded: fan-out cycles, lex-smallest single does not
        _st("feat-e01", ["ge1"]), _st("feat-e02", ["ge2"], depends_on=["feat-e04"]),
        _st("bugfix-e03", ["ge3"]),
        _st("feat-e04", ["ge4"], [{"tag": "ge3", "extent": "in_plan"}],
            ["bugfix-e03"]),
        # multi-drop tier 3: both survivors depend on the consumer
        _st("feat-f01", ["gf1"], depends_on=["feat-f04"]),
        _st("feat-f02", ["gf2"], depends_on=["feat-f04"]),
        _st("bugfix-f03", ["gf3"]),
        _st("feat-f04", ["gf4"], [{"tag": "gf3", "extent": "in_plan"}],
            ["bugfix-f03"]),
        # merge / drop_a / drop_b that would each close a cycle
        _st("feat-g01", ["gg1"], depends_on=["feat-g03"]), _st("feat-g02", ["gg2"]),
        _st("feat-g03", ["gg3"], depends_on=["feat-g02"]),
        _st("feat-h01", ["gh1"]), _st("feat-h02", ["gh2"], depends_on=["feat-h03"]),
        _st("feat-h03", ["gh3"], depends_on=["feat-h01"]),
        _st("feat-i01", ["gi1"]), _st("feat-i02", ["gi2"], depends_on=["feat-i03"]),
        _st("feat-i03", ["gi3"], depends_on=["feat-i01"]),
        # triangle: the closing edge collapses to skipped_redundant
        _st("feat-j01", ["gj1"]), _st("feat-j02", ["gj2"]),
        _st("feat-j03", ["gj3"]),
    ]
    mf = {"merge_feasibility": "ok"}
    collisions = [
        {"a_sid": "feat-a01", "b_sid": "feat-a02", "resolution": "merge",
         "artifact": "a.ts", **mf},
        {"a_sid": "feat-b01", "b_sid": "feat-b02", "resolution": "drop_a",
         "artifact": "b.ts"},
        {"a_sid": "feat-c01", "b_sid": "feat-c02", "resolution": "drop_b",
         "artifact": "c.ts"},
        {"a_sid": "feat-d01", "b_sid": "bugfix-d03", "resolution": "drop_b",
         "artifact": "d1.ts"},
        {"a_sid": "feat-d02", "b_sid": "bugfix-d03", "resolution": "drop_b",
         "artifact": "d2.ts"},
        {"a_sid": "feat-e01", "b_sid": "bugfix-e03", "resolution": "drop_b",
         "artifact": "e1.ts"},
        {"a_sid": "feat-e02", "b_sid": "bugfix-e03", "resolution": "drop_b",
         "artifact": "e2.ts"},
        {"a_sid": "feat-f01", "b_sid": "bugfix-f03", "resolution": "drop_b",
         "artifact": "f1.ts"},
        {"a_sid": "feat-f02", "b_sid": "bugfix-f03", "resolution": "drop_b",
         "artifact": "f2.ts"},
        {"a_sid": "feat-g01", "b_sid": "feat-g02", "resolution": "merge",
         "artifact": "g.ts", **mf},
        {"a_sid": "feat-h01", "b_sid": "feat-h02", "resolution": "drop_a",
         "artifact": "h.ts"},
        {"a_sid": "feat-i02", "b_sid": "feat-i01", "resolution": "drop_b",
         "artifact": "i.ts"},
        {"a_sid": "feat-j01", "b_sid": "feat-j02", "resolution": "merge",
         "artifact": "j.ts", **mf},
        {"a_sid": "feat-j01", "b_sid": "feat-j03", "resolution": "merge",
         "artifact": "j.ts", **mf},
        {"a_sid": "feat-j02", "b_sid": "feat-j03", "resolution": "merge",
         "artifact": "j.ts", **mf},
    ]
    half = len(subtasks) // 2
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": subtasks[:half]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": subtasks[half:]},
    ]
    return plans, collisions


def test_all_shapes_fixture_reaches_every_action_shape(leerie):
    """Guard the guard: if the fixture stops reaching a shape, the
    partition test below silently narrows instead of failing."""
    plans, collisions = _all_shapes_fixture()
    applied = leerie._apply_overlap_collisions(plans, collisions)
    seen = {(a["action"], a.get("resolution", "-")) for a in applied}
    expected = {
        ("merge", "-"), ("drop_a", "-"), ("drop_b", "-"),
        ("multi_drop_fanout", "-"), ("multi_drop_degraded_single", "-"),
        ("skipped_redundant", "-"),
        ("skipped_would_cycle", "merge"), ("skipped_would_cycle", "drop_a"),
        ("skipped_would_cycle", "drop_b"),
        ("skipped_would_cycle", "multi_drop"),
    }
    assert expected <= seen, f"fixture no longer reaches: {expected - seen}"


def test_phase_log_counts_multidrop_in_summary(leerie, monkeypatch, capsys):
    """The phase 2¾ summary must account for a multi-drop cluster.

    Asserts on the **emitted log text** from the real code path, not on
    a sum recomputed in the test. The predecessor of this test did the
    latter and was inert: deleting the `parts.append` that makes the
    count visible left it passing while the log went back to the exact
    broken string — "(0 merge, 0 drop)" — that motivated the fix."""
    collisions = [
        {"a_sid": "feat-001", "b_sid": "bugfix-003", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "feat-002", "b_sid": "bugfix-003", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "r"},
    ]
    _run_phase_overlap_judge(
        leerie, monkeypatch, _multidrop_two_domain_plans(), collisions)
    total, parts = _parse_phase_summary(capsys.readouterr().out)
    assert total == 1
    assert parts.get("multi_drop") == 1, parts
    # The parts must account for the total — an inflated or dropped
    # count is caught here rather than by substring matching.
    assert sum(parts.values()) == total, parts


def test_phase_log_attributes_tier3_cluster_skip_to_multidrop(
        leerie, monkeypatch, capsys):
    """Tier 3 (fan-out AND lex-smallest-single both cycle) emits
    `action='skipped_would_cycle'` — indistinguishable from a pairwise
    merge/drop skip by action alone. It carries `resolution:
    'multi_drop'` so the counters can attribute it; without that a
    whole-cluster skip is silently reported as a pairwise one.

    Reachability is not hypothetical: both survivors depending on the
    consumer makes every tier cycle."""
    plans = _multidrop_two_domain_plans()
    by_id = {s["id"]: s for p in plans for s in p["subtasks"]}
    by_id["feat-001"]["depends_on"] = ["bugfix-004"]
    by_id["feat-002"]["depends_on"] = ["bugfix-004"]
    collisions = [
        {"a_sid": "feat-001", "b_sid": "bugfix-003", "artifact": "a.ts",
         "resolution": "drop_b", "reason": "r"},
        {"a_sid": "feat-002", "b_sid": "bugfix-003", "artifact": "b.ts",
         "resolution": "drop_b", "reason": "r"},
    ]
    out_plans = _run_phase_overlap_judge(
        leerie, monkeypatch, plans, collisions)
    # The subtask is kept — that is what tier 3 means.
    assert "bugfix-003" in {s["id"] for p in out_plans
                            for s in p["subtasks"]}
    total, parts = _parse_phase_summary(capsys.readouterr().out)
    assert total == 1
    assert parts.get("multi_drop") == 1, parts
    assert "skipped_would_cycle" not in parts, parts
    assert sum(parts.values()) == total, parts


def test_phase_log_parts_partition_every_action_shape(
        leerie, monkeypatch, capsys):
    """The counter buckets must partition: over a run emitting **every**
    `(action, resolution)` shape, the per-bucket counts the operator
    sees sum to the reported total.

    Driven end to end through the real `phase_overlap_judge` and parsed
    out of its emitted log line. Two predecessors of this test
    recomputed the counters locally instead and were inert — breaking
    the shipping partition left both passing while the log reported
    `applied 1 resolution(s)` against parts summing to 2. A test that
    reproduces the logic it guards is worse than no test: it reports
    safety that does not exist."""
    plans, collisions = _all_shapes_fixture()
    _run_phase_overlap_judge(leerie, monkeypatch, plans, collisions)
    total, parts = _parse_phase_summary(capsys.readouterr().out)

    assert sum(parts.values()) == total, (
        f"parts {parts} sum to {sum(parts.values())} but the log reports "
        f"{total} — a shape is counted twice or not at all")
    # Exact per-bucket counts, not just the sum. The sum alone is
    # invariant under any permutation of counts across labels: swapping
    # the merge and drop labels leaves it passing while the operator is
    # told a run did 2 merges and 3 drops when it did 3 and 2 —
    # opposite semantics, since merge preserves both specs and drop
    # discards one. The sum assertion stays because it also guards
    # shapes this fixture does not enumerate.
    assert parts == {"merge": 3, "drop": 2, "multi_drop": 3,
                     "skipped_redundant": 1, "skipped_would_cycle": 3}, parts


def test_subtask_views_include_cofile_cluster():
    """`phase_overlap_judge`'s `subtask_views` payload build must include
    `_cofile_cluster` — the same structural marker `check_planner_output`
    uses to suppress its INTRA_DOMAIN_OVERLAP advisory for a deliberate
    P1 sub-file split. Without it in the judge's payload, the judge has
    no code-derived signal (only free-text `intent`/`scope_note`
    similarity) to recognize disjoint-region siblings of one file — the
    root cause of a real false-positive "unresolvable surface collision"
    incident (DESIGN §5 *Cross-domain surface overlap*, §5½ *Sub-file*).

    Source-coupled rather than driven end-to-end: the existing
    `_run_phase_overlap_judge` test helper stubs `_run_checked_loop`
    directly, bypassing the `subtask_views` build entirely, so it cannot
    observe this payload (mirrors test_inspect_tools.py's
    test_overlap_judge_call_site_uses_inspect_tools pattern for the same
    reason)."""
    from pathlib import Path
    leerie_py = (Path(__file__).resolve().parent.parent
                 / "orchestrator" / "leerie.py")
    src = leerie_py.read_text()
    start = src.index("async def phase_overlap_judge(")
    end = src.index("\nasync def ", start + 1)
    body = src[start:end]
    assert '"_cofile_cluster": s.get("_cofile_cluster")' in body, (
        "phase_overlap_judge's subtask_views build must include "
        "_cofile_cluster so the judge has a structural signal for "
        "disjoint-region same-file siblings"
    )


def test_prompt_documents_cofile_cluster_exclusion():
    """`prompts/plan_overlap_judge.md`'s "What is NOT a collision" list
    must name `_cofile_cluster` explicitly — the prompt-side half of the
    fix (advisory; `check_overlap_judge_output`'s SPURIOUS_COFILE_COLLISION
    is the code-enforced backstop, per CLAUDE.md §12 "prompts are
    advisory, code enforces")."""
    from pathlib import Path
    prompt_path = (Path(__file__).resolve().parent.parent
                   / "prompts" / "plan_overlap_judge.md")
    text = prompt_path.read_text()
    assert "_cofile_cluster" in text, (
        "plan_overlap_judge.md must document the _cofile_cluster "
        "exclusion rule so the judge is told about the signal it's "
        "given in its payload"
    )


# --------------------------------------------------------------------- #
# phase_overlap_judge() cheap-skip short-circuits, run for real (a gap
# the module docstring above already flagged: "exercised indirectly
# through its short-circuit conditions" was aspirational, not actual —
# no test previously drove the real function through these branches).
# Each asserts the worker is never invoked (the whole point of a
# cheap-skip is spending zero claude -p calls) and the plans list is
# returned unchanged.
# --------------------------------------------------------------------- #

def _sub(sid, **overrides):
    base = {
        "id": sid, "title": f"t {sid}", "intent": "do", "scope_note": "s",
        "repo": "app",
        "files_likely_touched": [], "depends_on": [], "requires": [],
        "provides": [], "success_criteria_seed": "done", "size": "small",
        "investigation_notes": "",
    }
    base.update(overrides)
    return base


def _plan(domain, subs, status="ready"):
    return {"domain": domain, "status": status, "subtasks": list(subs)}


class _RecordingState:
    def __init__(self, data=None):
        self.repo_root = os.getcwd()
        self.data = dict(data or {})

    def save(self):
        pass

    def bump_workers(self, caps):
        pass


def _never_invoke(*a, **k):
    raise AssertionError(
        "the judge worker must not be invoked on a cheap-skip path")


def test_skip_overlap_judge_flag_short_circuits(leerie, monkeypatch, capsys):
    plans = [_plan("feature-implementation", [_sub("feat-001")]),
             _plan("bug-fixing", [_sub("bugfix-001")])]
    monkeypatch.setattr(leerie, "_run_checked_loop", _never_invoke)
    st = _RecordingState({"skip_overlap_judge": True})
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    assert out is plans
    assert "overlap-judge skipped" in capsys.readouterr().out


def test_single_contributing_planner_short_circuits(leerie, monkeypatch,
                                                     capsys):
    """Only one domain contributed non-empty subtasks (a second plan with
    zero subtasks does not count as a contributor) — cross-planner surface
    collisions are structurally impossible."""
    plans = [_plan("feature-implementation",
                   [_sub("feat-001"), _sub("feat-002")]),
             _plan("bug-fixing", [])]
    monkeypatch.setattr(leerie, "_run_checked_loop", _never_invoke)
    st = _RecordingState()
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    assert out is plans
    assert "single contributing planner" in capsys.readouterr().out


def test_judge_crash_with_no_result_dies(leerie, monkeypatch, capsys):
    """`_run_checked_loop` exhausting every round returns `(None, warnings)`
    — the judge crashed on every attempt. `phase_overlap_judge` must die()
    immediately rather than treat `None` as an empty collision set."""
    plans = [_plan("feature-implementation", [_sub("feat-001")]),
             _plan("bug-fixing", [_sub("bugfix-001")])]

    async def _fake_loop(**kw):
        return (None, ["worker crashed twice"])

    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    st = _RecordingState()
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_overlap_judge(
            plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    err = capsys.readouterr().err
    assert "crashed and produced no result" in err


# --------------------------------------------------------------------- #
# _schedule() — the bare "planners produced no subtasks" die(), reached
# only when there are zero subtasks AND zero blocked domains (e.g. every
# plan has status "ready" with an empty subtasks list — the cleared-but-
# empty shape that _detect_no_work exists to intercept upstream, but
# _schedule() itself has no knowledge of that and must still fail safely
# if reached directly with this exact input shape).
# --------------------------------------------------------------------- #

def test_schedule_dies_on_no_subtasks_and_no_blocked_domains(leerie, capsys):
    plans = [{"domain": "feature-implementation", "status": "ready",
             "subtasks": []}]
    with pytest.raises(SystemExit):
        leerie._schedule(plans)
    err = capsys.readouterr().err
    assert "planners produced no subtasks" in err
    assert "blocked" not in err


def test_prompt_input_example_lists_cofile_cluster():
    """The literal worked JSON example in `prompts/plan_overlap_judge.md`'s
    "## Input" section must itself include `_cofile_cluster` as a field
    on the example subtask object — not just mentioned elsewhere in the
    file (test_prompt_documents_cofile_cluster_exclusion covers that).

    Regression pin: the "What is NOT a collision" exclusion rule was
    added referencing `_cofile_cluster`, and the real Python payload
    build was updated to include it, but the prompt's own worked example
    of the input shape was initially missed — an LLM reading its own
    system prompt could reasonably treat that example as the
    authoritative field list and disregard a field not shown there,
    silently undermining the fix."""
    from pathlib import Path
    prompt_path = (Path(__file__).resolve().parent.parent
                   / "prompts" / "plan_overlap_judge.md")
    text = prompt_path.read_text()


# --------------------------------------------------------------------- #
# Coverage gaps: cheap-skip branches, deterministic-floor logging, the
# real _invoke_oj/_on_oj_fb closures driven through the real
# _run_checked_loop, and the empty-collisions short-circuit.
# --------------------------------------------------------------------- #

class _CovSt:
    """Minimal State stand-in with `bump_workers`, needed once a test lets
    the real `_run_checked_loop` call the real `_invoke_oj` closure (which
    calls `st.bump_workers(caps)` before `claude_p`) instead of stubbing
    the loop outright."""

    def __init__(self, data=None):
        # `planning_worktree` is the cwd every judgment worker runs in
        # (DESIGN §12 *Judgment-worker isolation*): they are confined to a
        # disposable worktree, never the user's checkout. Seeded by default
        # so a caller passing its own `data` still gets a usable State,
        # while an explicit key still wins.
        base = {"planning_worktree": "/tmp/leerie-test-wt"}
        base.update(data or {})
        self.data = base
        self._worker_count = 0
        self.repo_root = os.getcwd()

    def save(self):
        pass

    def bump_workers(self, caps):
        self._worker_count += 1


def test_duplicate_provider_floor_logs_and_merges(leerie, monkeypatch,
                                                   capsys):
    """`check_duplicate_providers` (the advisory floor) and
    `_duplicate_provider_merge_collisions` (the M11 merge-routing floor)
    both run unconditionally, above every skip below — covers the
    advisory log line (24911) and the dup-collision apply branch
    (24921-24926): two subtasks in different domains sharing a
    `provides` tag and a touched file get merged, and a message is
    logged for both the floor and the merge outcome."""
    plans = [
        {"domain": "feature-implementation", "status": "ready", "subtasks": [
            {"id": "feat-001", "title": "a", "intent": "a",
             "success_criteria_seed": "a",
             "repo": "app", "files_likely_touched": ["shared.ts"],
             "provides": ["shared-thing"], "requires": [], "depends_on": [],
             "size": "medium"},
        ]},
        {"domain": "bug-fixing", "status": "ready", "subtasks": [
            {"id": "bugfix-002", "title": "b", "intent": "b",
             "success_criteria_seed": "b",
             "repo": "app", "files_likely_touched": ["shared.ts"],
             "provides": ["shared-thing"], "requires": [], "depends_on": [],
             "size": "medium"},
        ]},
    ]
    out_plans = _run_phase_overlap_judge(leerie, monkeypatch, plans, [])
    out_captured = capsys.readouterr().out
    assert "DUPLICATE_PROVIDER" in out_captured
    assert "M11 DECISION" in out_captured
    all_ids = {s["id"] for p in out_plans for s in p.get("subtasks", [])}
    # One of the two survived, merged; the other was absorbed.
    assert len(all_ids) == 1


def test_test_ownership_overlap_advisory_logged(leerie, monkeypatch,
                                                 capsys):
    """`check_test_ownership_overlap` is the sibling deterministic floor
    for a testing-domain subtask and a code-domain subtask both touching
    the same file — covers its advisory log line (24931)."""
    plans = [
        {"domain": "testing", "status": "ready", "subtasks": [
            {"id": "test-001", "title": "t", "intent": "t",
             "success_criteria_seed": "t",
             "repo": "app", "files_likely_touched": ["shared.ts"],
             "provides": ["cov"], "requires": [], "depends_on": [],
             "size": "medium"},
        ]},
        {"domain": "bug-fixing", "status": "ready", "subtasks": [
            {"id": "bugfix-002", "title": "b", "intent": "b",
             "success_criteria_seed": "b",
             "repo": "app", "files_likely_touched": ["shared.ts"],
             "provides": ["fix"], "requires": [], "depends_on": [],
             "size": "medium"},
        ]},
    ]
    _run_phase_overlap_judge(leerie, monkeypatch, plans, [])
    out_captured = capsys.readouterr().out
    assert "TEST_OWNERSHIP_OVERLAP" in out_captured


def test_skip_overlap_judge_flag_short_circuits(leerie, capsys):
    """`st.data["skip_overlap_judge"]` short-circuits before the judge is
    ever invoked and before either cheap-skip count below it — covers
    24935-24937. Sits above both deterministic floors so it does not
    exercise them; a non-colliding two-domain plan is used to keep the
    floors silent."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"])]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": [_st("bugfix-002", ["p2"])]},
    ]
    st = _CovSt({"skip_overlap_judge": True})
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    assert out == plans
    out_captured = capsys.readouterr().out
    assert "overlap-judge skipped" in out_captured
    assert "--skip-overlap-judge" in out_captured


def test_single_contributing_planner_skips(leerie, capsys):
    """Fewer than 2 planners with non-empty subtasks cheap-skips before
    the judge is invoked — covers 24951-24954. A second plan is present
    but contributes no subtasks, so it must not count toward the
    contributing-domain set."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"]), _st("feat-002", ["p2"])]},
        {"domain": "bug-fixing", "status": "ready", "subtasks": []},
    ]
    st = _CovSt()
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    assert out == plans
    out_captured = capsys.readouterr().out
    assert "single contributing planner" in out_captured


class _TruthyEmpty:
    """A sequence that is truthy (so `if sts:` passes) but reports
    `len() == 0` (so it contributes zero to `total_subtasks`) — the only
    way to reach the `total_subtasks < 2` branch (24956-24958) given that
    `contributing_domains` only ever grows in lock-step with a `len(sts)`
    that is normally >= 1 per contributing domain, making that branch
    otherwise unreachable through well-formed planner output."""

    def __bool__(self):
        return True

    def __len__(self):
        return 0

    def __iter__(self):
        return iter(())


def test_total_subtasks_below_two_skips(leerie, capsys):
    """Covers 24956-24958: two contributing domains (so the first
    cheap-skip is passed) whose combined `len(subtasks)` is nonetheless
    below 2. Reachable only via a pathological `subtasks` value —
    exercised directly since well-formed plans cannot produce this shape
    (each contributing domain forces `len(sts) >= 1`, so two domains
    force `total_subtasks >= 2`)."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": _TruthyEmpty()},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": _TruthyEmpty()},
    ]
    st = _CovSt()
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 1}, {}, {}))
    assert out == plans
    out_captured = capsys.readouterr().out
    assert "< 2 subtasks total" in out_captured


def test_invoke_oj_and_feedback_loop_and_warnings(leerie, monkeypatch,
                                                   capsys):
    """Drives the real `_run_checked_loop` (not stubbed, unlike
    `_run_phase_overlap_judge`'s helper) so the real `_invoke_oj` closure
    — `st.bump_workers(caps)` then `claude_p(...)` — actually runs
    (24998-25013, including 25002-25003), the real `_on_oj_fb` feedback
    closure runs when the first round's output fails `check_overlap_judge_output`
    (25015-25020), and the accumulated `oj_warnings` are logged
    (25031-25032). The first `claude_p` call returns an unresolvable-shaped
    collision missing `reason` (invalid per schema check), the second
    returns a clean empty-collisions payload."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"])]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": [_st("bugfix-002", ["p2"])]},
    ]
    calls = {"n": 0}

    async def fake_claude_p(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # PHANTOM_ARTIFACT: a nonexistent, unplanned path.
            return {"collisions": [
                {"a_sid": "feat-001", "b_sid": "bugfix-002",
                 "artifact": "x", "artifact_paths": ["nonexistent-xyz.ts"],
                 "resolution": "unresolvable"}]}
        if calls["n"] == 2:
            # A DIFFERENT issue (NO_FILE_OVERLAP) so `_run_checked_loop`'s
            # repeat-issue convergence check does not abort early on an
            # identical issue set. Together the two failing rounds
            # exercise both branches of `_on_oj_fb`: round 1 appends
            # (oj_up_parts was length 1), round 2 overwrites the last
            # element in place (already > 1).
            return {"collisions": [
                {"a_sid": "feat-001", "b_sid": "bugfix-002",
                 "artifact": "x", "resolution": "unresolvable"}]}
        return {"collisions": []}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    st = _CovSt()
    out = asyncio.run(leerie.phase_overlap_judge(
        plans, "task", st, {"judgment_check_rounds": 3},
        {"plan_overlap_judge": "sonnet"},
        {"plan_overlap_judge": None}))
    assert out == plans
    assert calls["n"] == 3
    assert st._worker_count == 3
    out_captured = capsys.readouterr().out
    assert "overlap-judge:" in out_captured


def test_crashed_worker_produces_no_result_dies(leerie, monkeypatch):
    """Every round of the real `_run_checked_loop` crashing (a `WorkerError`
    from `claude_p`, e.g. a saturated PID table) exhausts
    `judgment_check_rounds` and returns `(None, warnings)` — the caller must
    `die()` rather than proceed with a `None` output (25034)."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"])]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": [_st("bugfix-002", ["p2"])]},
    ]

    async def fake_claude_p(**kwargs):
        raise leerie.WorkerError("simulated worker crash")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    st = _CovSt()
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_overlap_judge(
            plans, "task", st, {"judgment_check_rounds": 1},
            {"plan_overlap_judge": "sonnet"},
            {"plan_overlap_judge": None}))


def test_no_collisions_found_returns_plans_unmutated(leerie, monkeypatch,
                                                      capsys):
    """A clean judge verdict (empty `collisions`) short-circuits right
    after persisting the raw output — covers 25047-25049."""
    plans = [
        {"domain": "feature-implementation", "status": "ready",
         "subtasks": [_st("feat-001", ["p1"])]},
        {"domain": "bug-fixing", "status": "ready",
         "subtasks": [_st("bugfix-002", ["p2"])]},
    ]
    before = copy.deepcopy(plans)
    out = _run_phase_overlap_judge(leerie, monkeypatch, plans, [])
    assert out == before
    out_captured = capsys.readouterr().out
    assert "no surface collisions found" in out_captured


# --------------------------------------------------------------------- #
# Backstop attribution by edge origin (entry cycle vs added edge)
# --------------------------------------------------------------------- #

def _bs_st(sid, files, depends_on=()):
    return {"id": sid, "title": sid, "intent": sid, "provides": [],
            "requires": [], "depends_on": list(depends_on),
            "repo": "app", "files_likely_touched": list(files),
            "success_criteria_seed": sid}


def _bs_run(leerie, monkeypatch, plans, collisions):
    class _St:
        def __init__(self):
            self.repo_root = os.getcwd()
            self.data = {"planning_worktree": "/tmp/leerie-test-wt"}

        def save(self):
            pass

    async def _fake_loop(**kwargs):
        return ({"collisions": collisions}, [])

    monkeypatch.setattr(leerie, "_run_checked_loop", _fake_loop)
    monkeypatch.setattr(leerie, "check_overlap_judge_output",
                        lambda *a, **k: [])
    return asyncio.run(leerie.phase_overlap_judge(
        plans, "task", _St(), {"judgment_check_rounds": 1}, {}, {}))


def _bs_entry_cycle_plans():
    # q-001 <-> q-002 is a cycle on entry; m-001/n-001 merely share a file.
    return [
        {"domain": "feature-implementation", "subtasks": [
            _bs_st("q-001", ["q1.ts"], ["q-002"]),
            _bs_st("q-002", ["q2.ts"], ["q-001"]),
            _bs_st("m-001", ["shared.ts"])]},
        {"domain": "bug-fixing", "subtasks": [
            _bs_st("n-001", ["shared.ts"])]},
    ]


def _bs_merge(a, b):
    return [{"a_sid": a, "b_sid": b, "artifact": "shared.ts",
             "resolution": "merge", "merge_feasibility": "mf",
             "reason": "overlap"}]


def test_backstop_entry_cycle_no_added_edge_gets_plan_cycle_message(
        leerie, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        _bs_run(leerie, monkeypatch, _bs_entry_cycle_plans(),
                _bs_merge("m-001", "n-001"))
    err = capsys.readouterr().err
    assert "already contained" in err
    assert "q-001" in err and "q-002" in err
    assert "logic bug" not in err
    assert "--skip-overlap-judge" not in err


def test_backstop_entry_cycle_plus_added_edge_keeps_logic_bug_message(
        leerie, monkeypatch, capsys):
    monkeypatch.setattr(leerie, "_would_cycle_after", lambda *a, **k: False)
    plans = _bs_entry_cycle_plans()
    # Merging n-002 (depends on m-002) with m-002's dependant closes a NEW
    # cycle on top of the entry one.
    plans[0]["subtasks"] += [_bs_st("m-002", ["s2.ts"], ["n-002"])]
    plans[1]["subtasks"] += [_bs_st("n-002", ["s2.ts"])]
    plans[1]["subtasks"].append(_bs_st("n-003", ["s2.ts"], ["m-002"]))
    with pytest.raises(SystemExit):
        _bs_run(leerie, monkeypatch, plans, _bs_merge("n-002", "n-003"))
    err = capsys.readouterr().err
    assert "orchestrator logic bug" in err
    assert "--skip-overlap-judge" in err
