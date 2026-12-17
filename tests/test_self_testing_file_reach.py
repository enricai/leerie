"""A file the runner reports results for is a test case, whatever its name
(DESIGN §8, #1322).

A source file can hold its own tests (here a doctest, run by pytest's
`--doctest-modules`); the runner then reports results under that file's own
path. Every test here runs the real `_measure_axes` over a real git repository
and a real pytest, as `tests/test_one_measurement_per_change.py` does; only the
worker is ever stubbed. Before the rule, a change breaking such a file's own
test re-ran only the test files importing it and carried the file's pass from
the earlier tree, so the round read green.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout  # noqa: E402
from tests.test_one_measurement_per_change import CMD, Run, _test_file  # noqa: E402

WHOLE = CMD.replace(" tests", " --doctest-modules leaf.py mid.py tests")
SCOPED = "python3 -m pytest -q -p no:cacheprovider --doctest-modules {test_files}"


def _leaf(doc_result: str, value: str = "1") -> str:
    return f'"""\n>>> 1 + 1\n{doc_result}\n"""\nL = {value}\n'


# mid.py's own doctest reads leaf.L: a change to leaf.py can break it.
MID = '"""\n>>> import leaf; leaf.L\n1\n"""\nimport leaf\nM = 1\n'


class DocRun(Run):
    """`Run`'s repository plus `leaf.py` and `mid.py` holding doctests, the
    whole and the scoped command both collecting them."""

    def __init__(self, leerie, tmp_path, monkeypatch):
        super().__init__(leerie, tmp_path, monkeypatch)
        cfg = self.st.repo_root / ".leerie" / "config.toml"
        cfg.write_text(f'test = "{WHOLE}"\ntest_scoped = "{SCOPED}"\n')
        self.commit(leaf_DOT_py=_leaf("2"), mid_DOT_py=MID,
                    tests__test_mid_DOT_py=_test_file("mid", "mid"))

    def cmd(self) -> str:
        return WHOLE

    def named(self) -> set[str]:
        """Every file the last command named, test-shaped or not."""
        return {w for w in self.runs[-1].replace("'", " ").split()
                if w.endswith(".py")}


@pytest.fixture
def doc(leerie, tmp_path, monkeypatch):
    return DocRun(leerie, tmp_path, monkeypatch)


def test_the_ledger_holds_a_self_testing_file_by_its_own_path(doc):
    first = doc.measure()
    assert first["passed"] is True
    (results,) = doc.ledger().values()
    assert results["leaf.py"] is True and results["mid.py"] is True


def test_a_change_breaking_a_files_own_test_runs_that_file(doc):
    """The issue's reproduction: `leaf.py`'s doctest broken, the test file
    importing it still green. It used to run `tests/test_leaf.py` alone,
    carry `leaf.py`'s pass and read green. `leaf.py` is now reached; a
    scoped `{test_files}` command cannot name a file that is not
    test-shaped (`_acceptance_cmd`), so the whole command runs and reads
    red."""
    doc.measure()
    doc.commit(leaf_DOT_py=_leaf("3"))
    res = doc.measure()
    assert doc.runs[-1].endswith(WHOLE)
    assert "carried" not in res
    assert res["passed"] is False
    assert set(res["failing_id_files"].values()) == {"leaf.py"}
    assert list(doc.ledger().values())[-1]["leaf.py"] is False


def test_a_self_testing_importer_of_a_changed_file_is_reached(doc):
    """`mid.py`'s own doctest reads `leaf.L`: a change to `leaf.L` reaches
    it through the import; its failure is in the verdict."""
    doc.measure()
    doc.commit(leaf_DOT_py=_leaf("2", value="2"))
    res = doc.measure()
    assert res["passed"] is False
    assert set(res["failing_id_files"].values()) == {"mid.py",
                                                     "tests/test_leaf.py"}


def test_a_self_testing_file_nothing_changed_reaches_is_carried(doc):
    """The rule widens reach to what the change reaches, never past it."""
    doc.measure()
    doc.commit(other_DOT_py="O = 1\n# touched\n")
    res = doc.measure()
    assert doc.named() == {"tests/test_other.py"}
    assert res["passed"] is True
    assert res["carried"]["files"] == 6


def test_reach_and_near_read_the_report_not_the_name(leerie, doc):
    """The two readers, called on the same tree with and without the
    reported files: the name alone never makes `leaf.py` or `mid.py` a test
    case; the report does."""
    tree = str(doc.staging)
    head = run_git_cwd_first_stdout(doc.staging, "rev-parse", "HEAD")
    reported = {"leaf.py", "mid.py", "tests/test_leaf.py", "tests/test_mid.py"}
    blind, unknown = leerie._change_reach(tree, head, ["leaf.py"])
    assert unknown == []
    assert blind == {"tests/test_leaf.py", "tests/test_mid.py"}
    seen, unknown = leerie._change_reach(tree, head, ["leaf.py"],
                                         reported=reported)
    assert unknown == []
    assert seen == {"leaf.py", "mid.py", "tests/test_leaf.py",
                    "tests/test_mid.py"}
    assert leerie._near_test_files(tree, head, ["leaf.py"]) == {
        "tests/test_leaf.py"}
    assert leerie._near_test_files(tree, head, ["leaf.py"],
                                   reported=reported) == {
        "leaf.py", "mid.py", "tests/test_leaf.py"}


def test_a_near_stage_never_leaves_out_a_changed_self_testing_file(doc):
    """A round's near stage, over the diff from the round's start, may not
    run `tests/test_leaf.py` alone and leave `leaf.py`'s own test for a
    closure: `leaf.py` is near, no scoped command names it, so the closure
    is measured at once (None) and reads red."""
    doc.measure()
    pre = run_git_cwd_first_stdout(doc.staging, "rev-parse", "HEAD")
    doc.commit(leaf_DOT_py=_leaf("3"))
    tree_sha = run_git_cwd_first_stdout(doc.staging, "rev-parse",
                                        "HEAD^{tree}")
    sel = asyncio.run(doc.leerie._near_selection(
        doc.st, str(doc.staging), tree_sha, pre, WHOLE, None, [], (),
        log_prefix="t"))
    assert sel is None
    assert doc.measure()["passed"] is False


def test_a_whole_run_for_an_unnameable_file_says_so(doc):
    """The fallback names its fact (DESIGN §8 *A test run that falls back to
    a wider or blinder form says which fact made it*): the repository has a
    scoped runner; it cannot name the reached `leaf.py`."""
    doc.measure()
    doc.commit(leaf_DOT_py=_leaf("3"))
    tree_sha = run_git_cwd_first_stdout(doc.staging, "rev-parse",
                                        "HEAD^{tree}")
    why: dict = {}
    sel = asyncio.run(doc.leerie._carried_selection(
        doc.st, str(doc.staging), tree_sha, WHOLE, None, [],
        log_prefix="t", why=why))
    assert sel is None
    assert why == {"reason": "the scoped test command cannot name every "
                             "file to run"}
