"""Tests for required_items injection into phase_plan context (DESIGN §8
sibling to the instruction-adherence gate's prescribed_procedure injection).

The deterministic floor this injection was originally built to satisfy,
`check_required_items_coverage`, was deleted on 2026-08-04 (it passed 0 of
102 items and token-matched prose, violating *Language-to-JSON*). The
injection itself remains load-bearing for the reason that outlived the
floor: without it the planner never sees the classifier's required_items
checklist, so it cannot plan the work those items name — and the advisory
`task_coverage_judge` downstream has a real gap to report rather than an
avoidable one.

The injection was originally added by an independent re-verification pass
after the floor landed: the floor and its test suite were both correct in
isolation, but nothing fed the planner the checklist the floor measured it
against. The floor is gone; the missing-input defect it exposed is not,
which is why these tests outlived it.

Verifies:
- When st.data["required_items"] is non-empty, the ctx JSON blob carries
  "required_items", each item with its code-assigned `item_index` (DESIGN §5
  *Required items are claimed too, and the plan accounts for every one*):
  planners handed a bare list counted positions and miscounted.
- When st.data has no "required_items" key at all, ctx omits it.
- When st.data["required_items"] is an empty list, ctx omits the key —
  the common case (most tasks have no enumerable requirements) carries
  no false framing.
- Baseline ctx keys are unaffected in every branch.
- The ctx dict remains JSON-serializable with the key present.

Mirrors tests/test_phase_plan_prescribed_procedure_ctx.py's pattern
exactly (same PRIMARY-floor-needs-planner-visibility shape).
"""
from __future__ import annotations

import inspect
import json

from tests.source_calls import assigned_to


def _build_ctx(task: str, sot: str, answers: dict, confidence_rounds: int,
               st_data: dict, index=lambda items: items) -> dict:
    """Reproduce the phase_plan ctx-building logic under test (the
    required_items slice), without spawning planners or touching
    repo_map."""
    ctx_dict: dict = {
        "task": task,
        "source_of_truth": sot,
        "clarification_answers": answers,
        "confidence_rounds": confidence_rounds,
    }
    required_items = st_data.get("required_items") or []
    if required_items:
        ctx_dict["required_items"] = index(required_items)
    return ctx_dict


# ---------------------------------------------------------------------------
# Branch 1: non-empty required_items → ctx carries it verbatim
# ---------------------------------------------------------------------------

class TestRequiredItemsPresent:
    def test_ctx_contains_required_items(self, leerie):
        items = [{"item": "add rate limiting to the API",
                  "source_ref": "item 3 of spec"},
                 {"item": "add pagination", "span": "R2"}]
        ctx = _build_ctx(
            task="build the API per the spec",
            sot="codebase",
            answers={},
            confidence_rounds=8,
            st_data={"required_items": items},
            index=leerie._planner_required_items,
        )
        assert ctx["required_items"] == [
            {"item_index": 0, "item": "add rate limiting to the API",
             "source_ref": "item 3 of spec"},
            {"item_index": 1, "item": "add pagination", "span": "R2"}]

    def test_baseline_keys_present_when_required_items_set(self):
        ctx = _build_ctx(
            task="build the API per the spec",
            sot="both",
            answers={"source_of_truth": "both"},
            confidence_rounds=4,
            st_data={"required_items": [{"item": "add pagination"}]},
        )
        for key in ("task", "source_of_truth", "clarification_answers",
                    "confidence_rounds"):
            assert key in ctx, f"Baseline key '{key}' missing from ctx"

    def test_ctx_serializable_to_json(self, leerie):
        items = [{"item": "add rate limiting"}, {"item": "add pagination"}]
        ctx = _build_ctx(
            task="build the API per the spec",
            sot="codebase",
            answers={},
            confidence_rounds=8,
            st_data={"required_items": items},
            index=leerie._planner_required_items,
        )
        serialized = json.dumps(ctx, indent=2)
        parsed = json.loads(serialized)
        assert [r["item_index"] for r in parsed["required_items"]] == [0, 1]


# ---------------------------------------------------------------------------
# Branch 2: absent from st.data entirely → ctx omits the key
# ---------------------------------------------------------------------------

class TestRequiredItemsAbsent:
    def test_ctx_omits_key_when_absent_from_state(self):
        ctx = _build_ctx(
            task="add a field to the User model",
            sot="codebase",
            answers={},
            confidence_rounds=8,
            st_data={},
        )
        assert "required_items" not in ctx

    def test_baseline_keys_present_when_absent(self):
        ctx = _build_ctx(
            task="add a field to the User model",
            sot="research",
            answers={"q": "a"},
            confidence_rounds=6,
            st_data={},
        )
        for key in ("task", "source_of_truth", "clarification_answers",
                    "confidence_rounds"):
            assert key in ctx, f"Baseline key '{key}' missing when absent"


# ---------------------------------------------------------------------------
# Branch 3: present but empty list → ctx omits the key (the common case
# carries no false framing)
# ---------------------------------------------------------------------------

class TestRequiredItemsEmpty:
    def test_ctx_omits_key_when_empty_list(self):
        ctx = _build_ctx(
            task="add a field to the User model",
            sot="codebase",
            answers={},
            confidence_rounds=8,
            st_data={"required_items": []},
        )
        assert "required_items" not in ctx


# ---------------------------------------------------------------------------
# Source-coupling: the real phase_plan must actually do this, not just
# this file's reproduction of it.
# ---------------------------------------------------------------------------

class TestWiredIntoRealPhasePlan:
    def test_phase_plan_source_injects_required_items(self, leerie):
        src = inspect.getsource(leerie.phase_plan)
        assert 'st.data.get("required_items")' in src
        assert "ctx_dict['required_items']" in assigned_to(
            src, "_planner_required_items", "required_items")
