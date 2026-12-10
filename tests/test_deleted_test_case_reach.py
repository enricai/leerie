"""A deleted path's reach is read on the tree that still holds it (DESIGN §8;
#1024).

A deleted path is absent from the tree being measured, so its reach used to
be read nowhere: every ledger tree answered for nothing and the whole scoped
set ran again, for a deleted test case file nothing imported, named or
listed. The tree a result was measured on still holds that file, and its
graph says nothing else reached it there: deleting it takes away its own
results and keeps every other file's answer. A deleted test case something
reached, a deleted source, or a tree whose opens went unseen still runs
everything.

The measurement tests run the real `_measure_axes` over a real git
repository and a real pytest (`tests/test_one_measurement_per_change.py`'s
`Run`); only `_run_streaming` is spied on, calling through.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout as _git  # noqa: E402
from tests.test_one_measurement_per_change import (  # noqa: E402
    PREAMBLE, Run, _test_file)

OTHERS = ["tests/test_hub_a.py", "tests/test_hub_b.py", "tests/test_leaf.py",
          "tests/test_other.py"]


def _tree(run: Run) -> str:
    return _git(run.staging, "rev-parse", "HEAD^{tree}")


def _delete(run: Run, *names: str) -> None:
    for name in names:
        (run.staging / name).unlink()
    _git(run.staging, "add", "-A")
    _git(run.staging, "commit", "-qm", "gone")


def _measured_with(leerie, tmp_path, monkeypatch, **files: str
                   ) -> tuple[Run, str]:
    """A run whose first measured tree already holds `files`, so a later
    deletion is a change from a measured tree, never a return to one."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.commit(**files)
    first = run.measure()
    assert run.ran_whole() and first["passed"] is True
    return run, _tree(run)


# --- the issue's case, on the real path --------------------------------------

def test_a_deleted_test_case_nothing_reached_carries_every_other_result(
        leerie, tmp_path, monkeypatch):
    run, measured = _measured_with(
        leerie, tmp_path, monkeypatch,
        tests__test_gone_DOT_py=_test_file("other", "gone"))
    assert run.ledger()[measured] == dict.fromkeys(
        [*OTHERS, "tests/test_gone.py"], True)
    assert run.st.data["test_ledger_reads"][measured] == []
    n = len(run.runs)
    _delete(run, "tests/test_gone.py")
    res = run.measure()
    assert run.runs[n:] == []
    assert res["passed"] is True
    assert res["carried"] == {"files": 4, "ran": 0,
                              "from_trees": {measured: 4}}


def test_a_deleted_test_case_beside_a_source_edit_runs_only_the_source_reach(
        leerie, tmp_path, monkeypatch):
    run, measured = _measured_with(
        leerie, tmp_path, monkeypatch,
        tests__test_gone_DOT_py=_test_file("other", "gone"))
    (run.staging / "tests" / "test_gone.py").unlink()
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert res["passed"] is True
    assert res["carried"] == {"files": 3, "ran": 1,
                              "from_trees": {measured: 3}}


# --- a deletion something reached, or nobody saw, still runs everything ------

def test_a_deleted_test_case_another_test_names_runs_whole(
        leerie, tmp_path, monkeypatch):
    names_it = (PREAMBLE + "import other\n\n"
                "def test_names():\n"
                "    assert 'test_gone.py'\n")
    run, _ = _measured_with(
        leerie, tmp_path, monkeypatch,
        tests__test_gone_DOT_py=_test_file("other", "gone"),
        tests__test_names_DOT_py=names_it)
    _delete(run, "tests/test_gone.py")
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res


def test_a_deleted_test_case_on_a_tree_with_unseen_opens_runs_whole(
        leerie, tmp_path, monkeypatch):
    run, measured = _measured_with(
        leerie, tmp_path, monkeypatch,
        tests__test_gone_DOT_py=_test_file("other", "gone"))
    run.st.data["test_ledger_reads"].pop(measured)
    _delete(run, "tests/test_gone.py")
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res


def test_a_deleted_source_beside_a_deleted_case_runs_whole(
        leerie, tmp_path, monkeypatch):
    run, _ = _measured_with(
        leerie, tmp_path, monkeypatch,
        tests__test_gone_DOT_py=_test_file("other", "gone"))
    _delete(run, "tests/test_gone.py", "other.py")
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res


# --- the piece, over real git -------------------------------------------------

def test_lone_deleted_cases_keeps_only_a_case_nothing_reached(
        leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch)
    run.commit(
        tests__test_gone_DOT_py=_test_file("other", "gone"),
        tests__test_named_DOT_py=_test_file("other", "named"),
        tests__test_says_DOT_py=(PREAMBLE + "import other\n\n"
                                 "def test_says():\n"
                                 "    assert 'test_named.py'\n"),
        tests__test_imported_DOT_py=_test_file("other", "imported"),
        tests__test_imports_DOT_py=(PREAMBLE
                                    + "from tests import test_imported\n\n"
                                    "def test_imports():\n"
                                    "    assert test_imported\n"))
    base = _tree(run)
    leerie._SOURCE_GRAPHS.clear()
    deleted = ["tests/test_gone.py", "tests/test_named.py",
               "tests/test_imported.py", "other.py", "data.json",
               "tests/test_absent.py"]
    assert leerie._lone_deleted_cases(str(run.staging), base, deleted) == {
        "tests/test_gone.py"}
    # A self-reference is no reach by something else.
    run.commit(tests__test_gone_DOT_py=_test_file("other", "gone")
               + "# test_gone.py\n")
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._lone_deleted_cases(
        str(run.staging), _tree(run), ["tests/test_gone.py"]) == {
        "tests/test_gone.py"}
    # A test listing its directory whole reaches every case under it.
    run.commit(tests__test_lists_DOT_py=(PREAMBLE + "import other\n\n"
                                         "def test_lists():\n"
                                         "    assert 'tests/*.py'\n"))
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._lone_deleted_cases(
        str(run.staging), _tree(run), ["tests/test_gone.py"]) == set()
