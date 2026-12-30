"""A change's new tests have one planned owner (DESIGN §9, #1482).

When the plan gives a change's tests to a later `change_kind: "test"`
subtask, every worker that may add tests in the change's own tree is told
that owner as data, and a conformer round that adds a test file there is
rolled back (`owned_tests`). With no owner, the conformer's test is kept.

The conformance-phase tests drive the real `_run_conformance_phase` over a
real git worktree (the `env` fixture of `test_run_conformance_phase`), with
only the conformer worker and the measurement stubbed.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from tests.test_run_conformance_phase import (  # noqa: F401  (fixture)
    _clean_result, _run, _stub_measure_axes, _stub_run_conformer, env)


def _write_plan(run_dir: Path, subtasks: dict) -> None:
    (run_dir / "plan.json").write_text(json.dumps(
        {"task": "x", "waves": [], "subtasks": subtasks}))


_FIX = {"change_kind": "fix", "title": "Fix f", "depends_on": [],
        "requires": [], "provides": ["f-fixed"]}
_OWNER = {"change_kind": "test", "title": "Test f end to end",
          "success_criteria_seed": "f returns None for every caller",
          "files_likely_touched": ["test_src.py"],
          "depends_on": ["t1"], "requires": [], "provides": []}


def _head(tree: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree,
                          capture_output=True, text=True).stdout.strip()


def _tree_files(tree: Path) -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=tree, capture_output=True,
                          text=True).stdout.split()


def _add_test(wt: Path) -> None:
    (wt / "test_src_extra.py").write_text(
        "from src import f\n\ndef test_f():\n    assert f() is None\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "conformer: test f"], cwd=wt)


def _add_doc(wt: Path) -> None:
    (wt / "README.md").write_text("# repo\n\nf() returns None.\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "conformer: document f"], cwd=wt)


def _tests_result(path: str = "test_src_extra.py") -> dict:
    return _clean_result(file_updates=[
        {"kind": "tests", "path": path, "reason": "covers f"}])


# --- who owns a change's tests ---------------------------------------------

def test_owners_are_direct_test_successors_by_either_edge(env):
    c, run_dir, st = env["leerie"], env["run_dir"], env["st"]
    _write_plan(run_dir, {
        "t1": _FIX,
        # depends_on edge
        "t2": _OWNER,
        # requires -> provides edge
        "t3": {"change_kind": "test", "title": "Test via tag",
               "depends_on": [], "provides": [],
               "requires": [{"tag": "f-fixed", "extent": "in_plan"}]},
        # a dependent that is not a test subtask
        "t4": {"change_kind": "fix", "title": "Use f", "depends_on": ["t1"],
               "requires": [], "provides": ["g"]},
        # a test subtask downstream only through t4: not a direct owner
        "t5": {"change_kind": "test", "title": "Test g", "depends_on": ["t4"],
               "requires": [], "provides": []},
        # a test subtask with no edge to t1
        "t6": {"change_kind": "test", "title": "Unrelated", "depends_on": [],
               "requires": [], "provides": []},
    })
    owners = c._planned_test_owners(run_dir, "t1", st)
    assert [o["id"] for o in owners] == ["t2", "t3"]
    assert owners[0] == {"id": "t2", "title": "Test f end to end",
                         "success_criteria_seed":
                             "f returns None for every caller",
                         "files_likely_touched": ["test_src.py"]}
    assert [o["id"] for o in c._planned_test_owners(run_dir, "t4", st)] \
        == ["t5"]
    assert c._planned_test_owners(run_dir, "t2", st) == []


def test_an_owner_that_settled_without_delivering_owns_nothing(env):
    c, run_dir, st = env["leerie"], env["run_dir"], env["st"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    for status, owned in (("failed", False), ("blocked", False),
                          ("unconverged", False),
                          ("accepted_external", False),
                          ("in_progress", True), ("complete", True)):
        st.data["subtask_status"] = {"t2": status}
        assert bool(c._planned_test_owners(run_dir, "t1", st)) is owned, \
            status


# --- the workers that may add tests are told -------------------------------

def test_conformer_prompt_names_the_owner(env, monkeypatch):
    c, run_dir = env["leerie"], env["run_dir"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    prompts: list[str] = []

    async def _claude_p(*, user_prompt, **_kw):
        prompts.append(user_prompt)
        raise c.WorkerError("stop here")

    async def _no_views(*_a, **_kw):
        return None
    monkeypatch.setattr(c, "claude_p", _claude_p)
    monkeypatch.setattr(c, "_make_peer_views", _no_views)
    asyncio.run(c._run_conformer(
        "t1", run_dir, str(env["worktree"]), env["caps"], env["st"],
        env["models"], {"conformer": None}, rules_files=[], blt_results={},
        blt_scope="scoped", diff_base=env["run_branch"]))
    assert len(prompts) == 1
    block = prompts[0].split("PLANNED_TEST_OWNERS:", 1)[1]
    owner = json.loads(block.splitlines()[1])
    assert owner["id"] == "t2"
    assert owner["title"] == "Test f end to end"
    assert owner["success_criteria_seed"] == "f returns None for every caller"


def test_implementer_prompt_names_the_owner_and_only_when_there_is_one(env):
    c, run_dir, st, caps = env["leerie"], env["run_dir"], env["st"], \
        env["caps"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    up = "\n".join(c._implementer_base_prompt("t1", run_dir, caps, st,
                                              cwd_line="cwd"))
    owner = json.loads(up.split("PLANNED_TEST_OWNERS:", 1)[1].splitlines()[1])
    assert owner["id"] == "t2"
    # The owner itself has no test owner downstream: no block.
    up2 = "\n".join(c._implementer_base_prompt("t2", run_dir, caps, st,
                                               cwd_line="cwd"))
    assert "PLANNED_TEST_OWNERS" not in up2


# --- code enforces: a conformer's added test where an owner is planned ------

def test_conformer_test_file_is_rolled_back_when_an_owner_is_planned(env):
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    _stub_measure_axes(c, {})
    head_before = _head(wt)
    state = _stub_run_conformer(
        c, [_tests_result(), _clean_result()], commits={0: _add_test})

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], env["caps"], st,
        env["models"], env["efforts"]))

    assert _head(wt) == head_before
    assert "test_src_extra.py" not in _tree_files(wt)
    owned = [w for w in warnings if "planned test owner" in w]
    assert owned == [
        "conformer round 0: added test file(s) ['test_src_extra.py'] — "
        "planned test owner(s) ['t2'] own this change's tests; round "
        "rolled back"]
    rollbacks = st.data.get("round_rollbacks") or []
    assert [r["causes"] for r in rollbacks] == [["owned_tests"]]
    # The next round is told why, and runs.
    assert state["i"] == 2
    assert state["feedbacks"][0] is None
    assert "PLANNED_TEST_OWNERS" in state["feedbacks"][1]
    assert "test_src_extra.py" in state["feedbacks"][1]


def test_the_rounds_other_fixes_are_made_again_and_kept(env):
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    _stub_measure_axes(c, {})

    def _doc_and_test(tree: Path) -> None:
        _add_doc(tree)
        _add_test(tree)

    _stub_run_conformer(c, [_tests_result(), _clean_result()],
                        commits={0: _doc_and_test, 1: _add_doc})
    _res, _warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], env["caps"], st,
        env["models"], env["efforts"]))
    assert "test_src_extra.py" not in _tree_files(wt)
    assert (wt / "README.md").read_text() == "# repo\n\nf() returns None.\n"


def test_with_no_planned_owner_the_conformers_test_is_kept(env):
    """No regression: a change no other subtask is planned to test still
    gets the test its conformer adds."""
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    # A dependent exists, but it is not a test subtask: no owner.
    _write_plan(run_dir, {"t1": _FIX, "t2": {
        "change_kind": "fix", "title": "Use f", "depends_on": ["t1"],
        "requires": [], "provides": []}})
    _stub_measure_axes(c, {})
    state = _stub_run_conformer(c, [_tests_result()], commits={0: _add_test})

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], env["caps"], st,
        env["models"], env["efforts"]))

    assert "test_src_extra.py" in _tree_files(wt)
    assert (wt / "test_src_extra.py").read_text().endswith(
        "assert f() is None\n")
    assert not [w for w in warnings if "planned test owner" in w]
    assert not st.data.get("round_rollbacks")
    assert not res.get("conformer_repair_rolled_back")
    assert state["i"] == 1


def test_an_owner_that_failed_leaves_the_test_to_the_conformer(env):
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    st.data["subtask_status"] = {"t2": "failed"}
    _stub_measure_axes(c, {})
    _stub_run_conformer(c, [_tests_result()], commits={0: _add_test})
    asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], env["caps"], st,
        env["models"], env["efforts"]))
    assert "test_src_extra.py" in _tree_files(wt)


def test_an_existing_test_updated_is_not_an_added_test(env):
    """Only a new test file is the owner's: an existing test the change
    broke is still the conformer's to update."""
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    (wt / "test_src.py").write_text("def test_f():\n    pass\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "implementer: test f"], cwd=wt)
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    _stub_measure_axes(c, {})

    def _tighten(tree: Path) -> None:
        (tree / "test_src.py").write_text(
            "from src import f\n\ndef test_f():\n    assert f() is None\n")
        _run(["git", "add", "-A"], cwd=tree)
        _run(["git", "commit", "-q", "-m", "conformer: tighten"], cwd=tree)

    _stub_run_conformer(c, [_tests_result("test_src.py")],
                        commits={0: _tighten})
    _res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], env["caps"], st,
        env["models"], env["efforts"]))
    assert "assert f() is None" in (wt / "test_src.py").read_text()
    assert not [w for w in warnings if "planned test owner" in w]


def test_on_the_last_round_the_warning_says_its_other_fixes_are_lost(env):
    c, run_dir, st, wt = env["leerie"], env["run_dir"], env["st"], \
        env["worktree"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    _stub_measure_axes(c, {})

    def _doc_and_test(tree: Path) -> None:
        _add_doc(tree)
        _add_test(tree)

    caps = {**env["caps"], "conformance_rounds": 1}
    state = _stub_run_conformer(c, [_tests_result()],
                                commits={0: _doc_and_test})
    _res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], run_dir, str(wt), env["subtask"], caps, st,
        env["models"], env["efforts"]))
    assert state["i"] == 1
    assert "test_src_extra.py" not in _tree_files(wt)
    assert (wt / "README.md").read_text() == "# repo\n"
    assert [w for w in warnings if "planned test owner" in w] == [
        "conformer round 0: added test file(s) ['test_src_extra.py'] — "
        "planned test owner(s) ['t2'] own this change's tests; round "
        "rolled back; no round left to make its other fixes again"]


def test_the_block_is_data_and_names_no_exception(env):
    """The block carries the owners only: what a worker may still add is
    its own prompt's rule, so the conformer is never told an exception its
    code check would roll back."""
    c = env["leerie"]
    block = c._format_planned_test_owners_section([
        {"id": "t2", "title": "T", "success_criteria_seed": "S",
         "files_likely_touched": []}])
    assert block.splitlines() == [
        "PLANNED_TEST_OWNERS: the plan gives this change's new tests to the "
        "subtask(s) below, which run after this one.",
        '{"files_likely_touched": [], "id": "t2", '
        '"success_criteria_seed": "S", "title": "T"}']
    assert c._format_planned_test_owners_section([]) is None
