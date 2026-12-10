"""An existing test's base-form verdict reaches the final conformer (DESIGN §9,
issue #1078).

A wave changed what the code does and edited an existing test to match. Every
later test measurement ran the edited file, which passes; the base-form check
first ran after the final conformance, the acceptance gate and delivery
detection, so restoring the pinned case took a delivery re-drive round from
the subtasks' shared budget. Here the real `_run_final_conformance` runs the
real base-form check (`_check_existing_behaviour` -> `_base_form_regressions`,
real git, a real confined pytest, real B*) on `test_existing_behaviour_base_form`'s
`World`; only the axes measurement and the workers are stubbed.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_existing_behaviour_base_form import (CASES, LIB,  # noqa: F401
                                                     World, _quiet)

FILE = "tests/test_cases.py"
CASE = "tests/test_cases.py :: tests.test_cases.test_spends_the_whole_budget"
SPENT = LIB.replace("def spend():\n    return 5", "def spend():\n    return 2")
# The wave's edit of the existing test: its expected value follows the code.
EDITED = CASES.replace("assert spend() == 5", "assert spend() == 2")


def _conformer_result() -> dict:
    return {"subtask_id": "_final", "rules_files_read": [],
            "rule_violations_fixed": [], "rule_violations_residual": [],
            "docs_updates": [], "tests_updates": [], "summary": "x",
            "solution_defects": [],
            "production_evidence": {"exercised": True, "how": "x",
                                    "observed": "x"}}


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)

    async def axes(tree, axes_map, st_, caps, **kw):
        return {a: {"ran": True, "measured": True, "passed": True,
                    "command": "x", "summary": ""}
                for a in ("build", "lint", "tests")}
    monkeypatch.setattr(leerie, "_measure_axes", axes)
    return w


def _drive(leerie, w: World, monkeypatch, fixes: list[bool]) -> list[str]:
    """Run the final pass with a conformer whose round i restores the code
    the pinned case needs when `fixes[i]`; the prompts it was given, in
    order. The task-contradiction judge answers that both can hold."""
    prompts: list[str] = []

    async def worker(**kw):
        if kw.get("schema_key") == "task_contradiction_judge":
            return {"same_behaviour": True, "mutually_exclusive": False,
                    "task_quote": "", "term": "", "explanation": "x"}
        assert kw.get("schema_key") == "conformer", kw.get("schema_key")
        prompts.append(kw["user_prompt"])
        if fixes[len(prompts) - 1]:
            w.commit({"lib.py": LIB, FILE: CASES}, "conformer: restore")
        return _conformer_result()
    monkeypatch.setattr(leerie, "claude_p", worker)
    asyncio.run(leerie._run_final_conformance(
        w.st.run_dir, w.st, w.caps,
        {k: "sonnet" for k in leerie.WORKER_TYPES},
        {k: None for k in leerie.WORKER_TYPES}))
    return prompts


def _tree(leerie, w: World) -> str:
    return asyncio.run(leerie._view_tree_sha(w.st, w.staging))


def test_a_case_the_wave_broke_is_handed_to_the_first_round_and_fixed_there(
        leerie, world, monkeypatch):
    w = world
    w.commit({"lib.py": SPENT, FILE: EDITED}, "wave 1")
    prompts = _drive(leerie, w, monkeypatch, [True, True, True])
    # One round: it was told, it restored the case, the tree it left holds.
    assert len(prompts) == 1
    assert "EXISTING TESTS FAILING IN THEIR BASE FORM ON THIS TREE" in prompts[0]
    assert f"- {FILE} — original: `git show {w.base}:{FILE}`" in prompts[0]
    assert f"    {CASE}: assert 2 == 5" in prompts[0]
    rec = w.st.data["existing_behaviour"]
    assert rec["tree_sha"] == _tree(leerie, w)
    assert rec["changed"] == []
    assert rec["files"] == [FILE]

    # The post-detection check on the unmoved tree reads the record and
    # measures nothing.
    async def no_measure(*a, **k):
        raise AssertionError("base forms measured again on an unmoved tree")
    monkeypatch.setattr(leerie, "_base_form_regressions", no_measure)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    assert w.st.data["existing_behaviour"] is rec
    assert rec["changed"] == [] and not rec.get("error")


def test_a_case_still_broken_keeps_the_loop_going(leerie, world, monkeypatch):
    w = world
    w.commit({"lib.py": SPENT, FILE: EDITED}, "wave 1")
    prompts = _drive(leerie, w, monkeypatch, [False, True, True])
    # Round 0 left the case broken: the loop did not end, round 1 was told
    # again and restored it.
    assert len(prompts) == 2
    assert all(f"    {CASE}: assert 2 == 5" in p for p in prompts)
    rec = w.st.data["existing_behaviour"]
    assert rec["tree_sha"] == _tree(leerie, w)
    assert rec["changed"] == []


def test_no_broken_case_no_section(leerie, world, monkeypatch):
    w = world
    # An existing test only added to: its base cases still hold.
    w.commit({"tests/test_append.py": (w.staging / "tests" / "test_append.py")
              .read_text() + "\ndef test_b():\n    assert True\n"}, "wave 1")
    prompts = _drive(leerie, w, monkeypatch, [False, False, False])
    assert len(prompts) == 1
    assert "IN THEIR BASE FORM" not in prompts[0]
    rec = w.st.data["existing_behaviour"]
    assert rec["files"] == ["tests/test_append.py"]
    assert rec["changed"] == [] and rec["tree_sha"] == _tree(leerie, w)


def test_a_record_without_a_later_calls_unchanged_file_is_measured_again(
        leerie, world, monkeypatch):
    """The final pass's record of a commit ran no unchanged file (the
    test-ID diff it reads is not of that tree yet). Once the shipping tree's
    diff names a new failure in an unchanged existing test, the check on the
    same tree runs that file too; a call asking nothing more reuses it."""
    w = world
    w.commit({"lib.py": SPENT, FILE: EDITED}, "wave 1")
    _drive(leerie, w, monkeypatch, [True, True, True])
    rec = w.st.data["existing_behaviour"]
    assert rec["also"] == []
    tree = _tree(leerie, w)
    w.st.data["test_id_diff"] = {
        "tree_sha": tree, "new": ["tests/test_loose.py :: x"],
        "new_files": {"tests/test_loose.py :: x": "tests/test_loose.py"}}
    w.st.save()
    real = leerie._base_form_regressions
    seen: list[list[str]] = []

    async def spy(*a, **k):
        seen.append(sorted(k.get("also") or ()))
        return await real(*a, **k)
    monkeypatch.setattr(leerie, "_base_form_regressions", spy)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    assert seen == [["tests/test_loose.py"]]
    again = w.st.data["existing_behaviour"]
    assert again is not rec
    assert again["also"] == ["tests/test_loose.py"]
    assert "tests/test_loose.py" in again["files"]
    assert again["tree_sha"] == tree
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    assert seen == [["tests/test_loose.py"]]
    assert w.st.data["existing_behaviour"] is again
