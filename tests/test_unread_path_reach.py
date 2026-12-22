"""A file nothing opened changed no result (DESIGN §8 *A change's reach is
never guessed*; #792).

A changed path no import graph holds used to make every measured tree answer
for nothing, so an edited document no test reads re-ran the whole scoped set.
Its reach is now decided by what was observed: an edit to a path that nothing
leerie ran for a tree's results opened there (the install and build entries
in the view, the test run itself) carries those results; a path any of them
opened, or one added, deleted or changed in mode, still runs everything. No
name or extension decides it.

The measurement tests run the real `_measure_axes` over a real git repository
and a real pytest, confined and watched as a measurement is
(`tests/test_one_measurement_per_change.py`'s `Run`); only `_run_streaming`
is spied on, calling through.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout as _git  # noqa: E402
from tests.test_one_measurement_per_change import PREAMBLE, Run  # noqa: E402

READS_DATA = (PREAMBLE + "import leaf\n\n"
              "def test_reads():\n"
              "    root = os.path.dirname(os.path.dirname(__file__))\n"
              "    assert open(os.path.join(root, 'data.json')).read()\n")


def _tree(run: Run) -> str:
    return _git(run.staging, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    r = Run(leerie, tmp_path, monkeypatch)
    # The document and the runner's configuration exist before the first
    # measurement: their later change is an edit.
    r.commit(docs__guide_DOT_md="# guide\n", pytest_DOT_ini="[pytest]\n")
    return r


# --- the issue's case, on the real path --------------------------------------

def test_an_edited_document_nothing_opened_carries_every_result(run):
    first = run.measure()
    assert run.ran_whole() and first["passed"] is True
    n = len(run.runs)
    tree0 = _tree(run)
    opened = run.st.data["test_ledger_reads"][tree0]
    # The runner opened its configuration; nothing opened the document.
    assert "pytest.ini" in opened
    assert "docs/guide.md" not in opened
    run.commit(docs__guide_DOT_md="# guide, edited\n")
    res = run.measure()
    assert len(run.runs) == n, run.runs[n:]
    assert res["passed"] is True
    assert res["carried"] == {"files": 4, "ran": 0, "from_trees": {tree0: 4}}


def test_an_edited_document_beside_a_source_edit_runs_only_the_source_reach(
        run):
    run.measure()
    run.commit(docs__guide_DOT_md="# edited\n", leaf_DOT_py="L = 1\n# t\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert res["carried"]["files"] == 3


# --- what something opened, or what no watch can see, still runs whole -------

def test_an_edited_runner_configuration_runs_whole(run):
    run.measure()
    run.commit(pytest_DOT_ini="[pytest]\naddopts = -q\n")
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res


def test_an_edited_file_a_test_opens_runs_whole(leerie, tmp_path,
                                                monkeypatch):
    r = Run(leerie, tmp_path, monkeypatch)
    r.commit(tests__test_reads_DOT_py=READS_DATA)
    r.measure()
    assert "data.json" in r.st.data["test_ledger_reads"][_tree(r)]
    r.commit(data_DOT_json='{"a": 1}\n')
    res = r.measure()
    assert r.ran_whole(), r.runs[-1]
    assert "carried" not in res


def test_an_edited_file_the_install_opens_runs_whole(leerie, tmp_path,
                                                     monkeypatch):
    r = Run(leerie, tmp_path, monkeypatch)
    r.st.data["provision"] = {"recipe": [
        {"kind": "install", "working_dir": ".",
         "command": [sys.executable, "-c", "open('deps.txt').read()"]}]}
    r.commit(deps_DOT_txt="a==1\n")
    r.measure()
    assert "deps.txt" in r.st.data["test_ledger_reads"][_tree(r)]
    r.commit(deps_DOT_txt="a==2\n")
    r.measure()
    assert r.ran_whole(), r.runs[-1]


def test_an_edited_file_a_build_opens_runs_whole(leerie, tmp_path,
                                                 monkeypatch):
    r = Run(leerie, tmp_path, monkeypatch)
    r.st.data["provision"] = {"recipe": [
        {"kind": "build", "working_dir": ".",
         "command": [sys.executable, "-c", "open('gen.txt').read()"]}]}
    r.commit(gen_DOT_txt="1\n")
    r.measure()
    assert "gen.txt" in r.st.data["test_ledger_reads"][_tree(r)]
    r.commit(gen_DOT_txt="2\n")
    r.measure()
    assert r.ran_whole(), r.runs[-1]


def test_a_document_changed_in_mode_runs_whole(run):
    run.measure()
    os.chmod(run.staging / "docs" / "guide.md", 0o755)
    _git(run.staging, "add", "-A")
    _git(run.staging, "commit", "-qm", "mode")
    run.measure()
    assert run.ran_whole(), run.runs[-1]


def test_a_deleted_document_runs_whole(run):
    run.measure()
    (run.staging / "docs" / "guide.md").unlink()
    _git(run.staging, "add", "-A")
    _git(run.staging, "commit", "-qm", "gone")
    run.measure()
    assert run.ran_whole(), run.runs[-1]


def test_a_tree_whose_opens_went_unseen_answers_for_nothing(run):
    run.measure()
    run.st.data["test_ledger_reads"] = {}
    run.commit(docs__guide_DOT_md="# edited\n")
    run.measure()
    assert run.ran_whole(), run.runs[-1]


# --- the pieces, over real git -------------------------------------------------

def test_raw_diff_paths_keeps_only_content_edits(leerie, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for name in ("edit.md", "mode.md", "gone.md"):
        (repo / name).write_text("1\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "a")
    (repo / "edit.md").write_text("2\n")
    os.chmod(repo / "mode.md", 0o755)
    (repo / "gone.md").unlink()
    (repo / "new.md").write_text("1\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "b")
    out = subprocess.run(["git", "-C", str(repo), "diff", "--raw",
                          "--no-renames", "-z", "HEAD~1", "HEAD"],
                         capture_output=True, text=True, check=True).stdout
    paths, edited, deleted = leerie._raw_diff_paths(out)
    assert sorted(paths) == ["edit.md", "gone.md", "mode.md", "new.md"]
    assert edited == {"edit.md"}
    assert deleted == {"gone.md"}


def test_change_reach_takes_an_unread_path_out_of_unknown(leerie, run):
    head = _git(run.staging, "rev-parse", "HEAD")
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._change_reach(run.staging, head, ["docs/guide.md"]) == (
        set(), ["docs/guide.md"])
    assert leerie._change_reach(run.staging, head, ["docs/guide.md"],
                                unread={"docs/guide.md"}) == (set(), [])
    # Only the unread path leaves unknown, never another beside it.
    assert leerie._change_reach(
        run.staging, head, ["docs/guide.md", "pytest.ini"],
        unread={"docs/guide.md"}) == (set(), ["pytest.ini"])


def test_change_reach_keeps_a_runner_configuration_unknown_when_unread(
        leerie, tmp_path):
    root = tmp_path / "r"
    (root / "src").mkdir(parents=True)
    (root / "vitest.config.ts").write_text("export default {};\n")
    (root / "src" / "a.ts").write_text("export const a = 1;\n")
    (root / "src" / "a.test.ts").write_text('import { a } from "./a";\n')
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "a")
    head = _git(root, "rev-parse", "HEAD")
    leerie._SOURCE_GRAPHS.clear()
    _r, unknown = leerie._change_reach(root, head, ["vitest.config.ts"],
                                       unread={"vitest.config.ts"})
    assert unknown == ["vitest.config.ts"]


def test_an_unreadable_graph_makes_nothing_unread(leerie, run, monkeypatch):
    """The stored reads leave the graphs' files out: with a graph missing,
    an edited source of it would look unread and carry its tests."""
    head = _git(run.staging, "rev-parse", "HEAD")
    leerie._SOURCE_GRAPHS.clear()

    def unreadable(repo, rev):
        raise OSError("git cat-file failed")
    monkeypatch.setattr(leerie, "_py_source_graph", unreadable)
    assert leerie._change_reach(run.staging, head, ["leaf.py"],
                                unread={"leaf.py"}) == (set(), ["leaf.py"])
    assert leerie._change_reach(run.staging, head, ["docs/guide.md"],
                                unread={"docs/guide.md"}) == (
        set(), ["docs/guide.md"])


def test_ledger_reads_join_replace_and_go_unknown(leerie):
    class St:
        data: dict = {}
    st = St()
    st.data = {}
    ok = {"passed": True, "failing_ids": []}

    def cases(*files):
        return [{"file": f, "status": "passed"} for f in files]

    # A tree's first run: its reads are the tree's.
    leerie._ledger_record(st, "t1", ok, cases("a", "b"), None, ["x"])
    assert st.data["test_ledger_reads"] == {"t1": ["x"]}
    # A selection on the same tree with results standing: joined.
    leerie._ledger_record(st, "t1", ok, cases("a"), {"files": ["a"]}, ["y"])
    assert st.data["test_ledger_reads"] == {"t1": ["x", "y"]}
    # A whole run replaces them.
    leerie._ledger_record(st, "t1", ok, cases("a", "b"), None, ["z"])
    assert st.data["test_ledger_reads"] == {"t1": ["z"]}
    # A run whose opens went unseen leaves the tree none.
    leerie._ledger_record(st, "t1", ok, cases("a"), {"files": ["a"]}, None)
    assert st.data["test_ledger_reads"] == {}
    # And a later seen run cannot vouch for the results still standing.
    leerie._ledger_record(st, "t1", ok, cases("a"), {"files": ["a"]}, ["w"])
    assert st.data["test_ledger_reads"] == {}
    # A selection on a tree with no results yet: its reads are the tree's.
    leerie._ledger_record(st, "t2", ok, cases("a"), {"files": ["a"]}, ["v"])
    assert st.data["test_ledger_reads"] == {"t2": ["v"]}
    assert set(st.data["test_ledger"]) == {"t1", "t2"}
