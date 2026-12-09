"""A case once broken stays measured (DESIGN §8 *What an existing test pins
on the base holds on the tree that ships*, *A case once broken stays
measured*; issue #1000).

A live run (leerie 0.113.201): a re-drive round restored pinned case P of
test file T, leaving T byte-identical to the base. The run's diff then
touched only a private helper T reaches through its module's exports, so
the modified-file list dropped T and the scoped replacement never coupled
it. A later round deleted the clause P needs and was kept, and the tree that
ships read "0 existing test file(s) failing in their base form".

Real git, a real confined pytest and real B* through `_base_form_regressions`
and `_check_existing_behaviour`, on `test_existing_behaviour_base_form`'s
`World`. No worker runs.
"""
from __future__ import annotations

import asyncio

from tests.test_existing_behaviour_base_form import (EXPORT,  # noqa: F401
                                                     LIB, World, _quiet)

EXPORT_FILE = "tests/test_export.py"
CASE = "tests/test_export.py :: tests.test_export.test_helper"
BROKEN = LIB.replace("def helper():\n    return 1",
                     "def helper():\n    return 2")
# A production module that reaches `lib` only by loading it by name: no
# import graph holds that edge, so `_change_reach` of `lib.py` is known and
# leaves `tests/test_dyn.py` out.
OTHER = ("import importlib\n\n"
         "def f():\n    return importlib.import_module('li' + 'b').helper()\n")
DYN_FILE = "tests/test_dyn.py"
DYN = "from other import f\n\ndef test_dyn():\n    assert f() == 1\n"
DYN_CASE = "tests/test_dyn.py :: tests.test_dyn.test_dyn"


def _record_broken(w: World, file: str, case: str) -> None:
    """What the re-drive records when it finds a pinned case broken: a
    `base_form_case` note, and a kept attempt that fixed it."""
    w.st.data["delivery_redrive"] = {
        "base_form_open": [{
            "kind": "base_form_case", "key": f"base-form:{file}",
            "file": file, "base": w.base, "cases": [case],
            "messages": [""], "exercised": [file]}],
        "base_form_driven": {f"base-form:{file}": {
            "file": file, "cases": [case], "fixed": [case],
            "outcome": "kept",
            "attempts": [{"round": 2, "group": 0, "outcome": "kept",
                          "fixed": [case]}]}}}
    w.st.save()


def test_the_recorded_files_are_read_from_the_runs_record(leerie, tmp_path):
    w = World(leerie, tmp_path)
    w.st.data["delivery_redrive"] = {
        "base_form_open": [{"file": "a/test_a.py"}, {"file": ""}, "junk"],
        "base_form_driven": {"k": {"file": "b/test_b.py"}, "j": None}}
    w.st.data["existing_behaviour"] = {
        "changed": [{"id": "x", "file": "c/test_c.py"}],
        "task_required": [{"id": "y", "file": "d/test_d.py"}, {"id": "z"}],
        "unmeasured": ["e/test_e.py"]}
    assert leerie._base_form_recorded_files(w.st) == [
        "a/test_a.py", "b/test_b.py", "c/test_c.py", "d/test_d.py"]
    w.st.data.pop("delivery_redrive")
    w.st.data.pop("existing_behaviour")
    assert leerie._base_form_recorded_files(w.st) == []


def test_the_shipping_tree_check_runs_a_recorded_case_the_diff_no_longer_names(
        leerie, tmp_path):
    """The tree that ships breaks P again with T unchanged and no ID diff
    naming it: the existing-behaviour check still runs T and records P."""
    w = World(leerie, tmp_path)
    _record_broken(w, EXPORT_FILE, CASE)
    w.commit({"lib.py": BROKEN})
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    rec = w.st.data["existing_behaviour"]
    assert rec["files"] == [EXPORT_FILE]
    assert [r["id"] for r in rec["changed"]] == [CASE]
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    assert any("existing_behaviour_changed" in r and "test_helper" in r
               for r in w.st.data["outcome_reasons"])


def test_a_round_that_breaks_a_recorded_case_again_is_its_regression(
        leerie, tmp_path):
    """A round's own check (against its start, narrowed to its reach) runs
    the recorded file and confirms the break as the round's."""
    w = World(leerie, tmp_path)
    _record_broken(w, EXPORT_FILE, CASE)
    pre = w.commit({"calc.py": "x = 1\n"})
    w.commit({"lib.py": BROKEN})
    rec = w.check(before=pre, reach_of=pre)
    assert rec["files"] == [EXPORT_FILE]
    assert [r["id"] for r in rec["changed"]] == [CASE]


def test_a_recorded_case_no_import_graph_reaches_is_not_narrowed_away(
        leerie, tmp_path):
    """The round's reach is known and leaves T out; the run's own record of
    T's broken case keeps it measured."""
    w = World(leerie, tmp_path, extra={"other.py": OTHER, DYN_FILE: DYN})
    _record_broken(w, DYN_FILE, DYN_CASE)
    pre = w.commit({"calc.py": "x = 1\n"})
    after_lib = w.commit({"lib.py": BROKEN})
    reached, unknown = leerie._change_reach(
        leerie._run_repo(w.st), after_lib, ["lib.py"])
    assert unknown == [] and DYN_FILE not in reached
    rec = w.check(before=pre, reach_of=pre)
    assert rec["files"] == [DYN_FILE]
    assert [r["id"] for r in rec["changed"]] == [DYN_CASE]


def test_a_recorded_case_already_failing_at_the_rounds_start_is_not_its_change(
        leerie, tmp_path):
    """A round that did not break the recorded case again is never blamed for
    it: B* against its start reads it pre-existing."""
    w = World(leerie, tmp_path)
    _record_broken(w, EXPORT_FILE, CASE)
    pre = w.commit({"lib.py": BROKEN})
    w.commit({"calc.py": "x = 1\n"})
    rec = w.check(before=pre, reach_of=pre)
    assert rec["files"] == [EXPORT_FILE]
    assert rec["changed"] == []
    assert rec["verdict"]["pre_existing"] == [CASE]
