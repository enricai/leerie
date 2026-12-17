"""What the test command runs is known only from a run that exited clean over
all of it (DESIGN §8, #1317).

Real `_measure_axes` over a real git repository and a real confined pytest
(the harness of `test_one_measurement_per_change`). A red report may name only
part of what the command runs — here `pytest -x` stops at its first failure —
and a near stage runs part of it by design, so neither says which test files a
narrowing must cover.
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout  # noqa: E402
from tests.test_one_measurement_per_change import Run, _test_file  # noqa: E402

CMD_X = "python3 -m pytest -x -q -p no:cacheprovider tests"
ALL = ["tests/test_hub_a.py", "tests/test_hub_b.py", "tests/test_leaf.py",
       "tests/test_other.py"]


class RunX(Run):
    def cmd(self) -> str:
        return CMD_X

    def ran_whole(self, c: str | None = None) -> bool:
        return (self.runs[-1] if c is None else c).endswith(CMD_X)

    def near(self, pre: str) -> dict:
        return asyncio.run(self.leerie._measure_axes(
            str(self.staging), {"tests": self.cmd()}, self.st, self.caps,
            log_path=self.run_dir / "logs" / "m.log", verbosity="quiet",
            label_prefix="near", log_prefix="near",
            failing_ids_axes={"tests"}, carry=True, near_of=pre))["tests"]

    def head(self) -> str:
        return run_git_cwd_first_stdout(self.staging, "rev-parse", "HEAD")

    def tree(self) -> str:
        return run_git_cwd_first_stdout(self.staging, "rev-parse",
                                        "HEAD^{tree}")


def test_a_red_partial_first_run_lists_nothing_so_the_closure_runs_whole(
        leerie, tmp_path, monkeypatch):
    """Case 1 of #1317: `-x` stops at test_kk; test_leaf, test_other and the
    failing test_zz are never reported. Once test_kk is fixed and its near
    stage is clean, the closure must not carry from that red report."""
    run = RunX(leerie, tmp_path, monkeypatch)
    run.commit(tests__test_kk_DOT_py=_test_file("other", "kk", "False"),
               tests__test_zz_DOT_py=_test_file("other", "zz", "False"))
    first = run.measure()
    assert first["passed"] is False
    assert "test_command_files" not in run.st.data
    pre = run.head()
    run.commit(tests__test_kk_DOT_py=_test_file("other", "kk", "True"))
    near = run.near(pre)
    assert near["passed"] is True and near["near_stage"]["files"] == 1
    closure = run.measure()
    assert run.ran_whole()
    assert closure["passed"] is False
    assert any("test_zz" in i for i in closure["failing_ids"])


def test_a_file_new_since_the_listed_tree_runs_when_a_red_run_never_reached_it(
        leerie, tmp_path, monkeypatch):
    """Case 2 of #1317: a clean start lists the command's files. A commit adds
    a runner configuration (nobody can scope it) and two failing tests; `-x`
    stops at the first. With it fixed and its near stage clean, the closure
    still runs the second: it is new since the listed tree."""
    run = RunX(leerie, tmp_path, monkeypatch)
    assert run.measure()["passed"] is True
    start = run.tree()
    assert run.st.data["test_command_files"] == {"tree": start, "files": ALL}
    run.commit(pytest_DOT_ini="[pytest]\n",
               tests__test_aa_DOT_py=_test_file("other", "aa", "False"),
               tests__test_zz_DOT_py=_test_file("other", "zz", "False"))
    assert run.measure()["passed"] is False
    assert run.st.data["test_command_files"]["tree"] == start
    pre = run.head()
    run.commit(tests__test_aa_DOT_py=_test_file("other", "aa", "True"))
    assert run.near(pre)["passed"] is True
    closure = run.measure()
    assert "tests/test_zz.py" in run.ran_files()
    assert "tests/test_aa.py" not in run.ran_files()
    assert closure["passed"] is False
    assert any("test_zz" in i for i in closure["failing_ids"])


def test_a_clean_closure_lists_what_it_carried_and_ran_and_drops_the_rest(
        leerie, tmp_path, monkeypatch):
    """A test-named file holding no test is run once, with the rest, by the
    closure that first sees it; that clean closure's report does not name it,
    so the next narrowing does not run it again."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.measure()
    run.commit(tests__test_empty_DOT_py="X = 1\n",
               leaf_DOT_py="L = 1\n# touched\n")
    assert run.measure()["passed"] is True
    assert run.ran_files() == {"tests/test_leaf.py", "tests/test_empty.py"}
    tree = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    assert run.st.data["test_command_files"] == {"tree": tree, "files": ALL}
    run.commit(leaf_DOT_py="L = 1\n# again\n")
    assert run.measure()["passed"] is True
    assert run.ran_files() == {"tests/test_leaf.py"}


def test_only_a_clean_whole_run_or_closure_of_the_command_lists_it(leerie):
    class St:
        data: dict = {}
    st = St()
    st.data = {}
    ok = {"passed": True, "failing_ids": []}
    red = {"passed": False, "failing_ids": ["b :: t"]}

    def cases(failed=(), *files):
        return [{"id": f"{f} :: t", "file": f,
                 "status": "failed" if f in failed else "passed"}
                for f in files]

    # A red whole run: no list, however many files its report names.
    leerie._ledger_record(st, "t1", red, cases(("b",), "a", "b"), None,
                          listed=True)
    assert "test_command_files" not in st.data
    # A clean near stage (no `kept`): part of the command by design.
    leerie._ledger_record(st, "t1", ok, cases((), "b"), {"files": ["b"]},
                          listed=True)
    assert "test_command_files" not in st.data
    # A clean whole run of a scoped replacement: its own files, no list.
    leerie._ledger_record(st, "t1", ok, cases((), "a", "b"), None)
    assert "test_command_files" not in st.data
    # A clean whole run of the command: what its report names.
    leerie._ledger_record(st, "t1", ok, cases((), "a", "b"), None,
                          listed=True)
    assert st.data["test_command_files"] == {"tree": "t1", "files": ["a", "b"]}
    # A clean closure: what it ran and reported, and what it carried.
    leerie._ledger_record(st, "t2", ok, cases((), "c"),
                          {"files": ["c", "d"], "kept": {"a": "t1"}},
                          listed=True)
    assert st.data["test_command_files"] == {"tree": "t2", "files": ["a", "c"]}
    # A red closure leaves the newest list where it was.
    leerie._ledger_record(st, "t3", red, cases(("b",), "b"),
                          {"files": ["b"], "kept": {"a": "t1"}}, listed=True)
    assert st.data["test_command_files"] == {"tree": "t2", "files": ["a", "c"]}
