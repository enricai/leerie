"""A run of other content than its tree's sees the tree as its preparation
left it (DESIGN §8 *A run of other content than its tree's sees the tree as
its preparation left it*, #1593).

A held-out sandbox that replaces a file over a tree ran over whatever the
take's earlier runs of the tree's own content generated there — ignored
caches I2 leaves. A cache trusted by metadata then answered for the replaced
content: CPython's bytecode by its source's size and modification second, a
suite's own cache by its path alone. Before every held-out sandbox run
leerie now removes, from the tree, each untracked entry its preparation (the
recipe's install and build, a check prerequisite batch, the build axis) did
not leave.

Real git, a real validity tree of the run's measurement pool, a real
confined pytest through `_capture_failing_test_ids`; nothing is stubbed.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_existing_behaviour_base_form import BUGGY, FIXED, World

CASE = "from calc import add\n\ndef test_adds():\n    assert add(2, 2) == 4\n"
# A suite's own cache keyed by nothing but its path — the shape of every
# cache a content change under it does not update.
CACHED = ("import pathlib\nfrom calc import add\n"
          "C = pathlib.Path(__file__).resolve().parent.parent / '.cache'"
          " / 'add'\n"
          "def test_adds():\n"
          "    if C.exists():\n"
          "        got = int(C.read_text())\n"
          "    else:\n"
          "        got = add(2, 2)\n"
          "        C.parent.mkdir(exist_ok=True)\n"
          "        C.write_text(str(got))\n"
          "    assert got == 4\n")
IGNORE = "__pycache__/\n.leerie/\n.cache/\nbuilt/\n"
REL = "tests/test_calc.py"
ID = "tests/test_calc.py :: tests.test_calc.test_adds"
# The recipe's build: an ignored output the case may read.
BUILD = ("import pathlib; p = pathlib.Path('built'); p.mkdir(exist_ok=True); "
         "(p / 'marker').write_text('from the build')")


def _runs(leerie, w: World, sha: str, steps, before=None) -> tuple[dict, str]:
    """Run `steps` — `(label, replace)` pairs — one after another on the
    validity tree at `sha`, each `_capture_failing_test_ids` of `REL`;
    `before(tree, label)` runs just before each. Returns each label's case
    status and the tree."""
    st = w.st
    cmd = leerie.resolve_blt(st.repo_root)["test"]
    out: dict = {}

    async def go() -> str:
        lease = await leerie._validity_tree(st, w.caps, sha)
        try:
            tree = str(lease["path"])
            for label, rep in steps:
                if before is not None:
                    before(tree, label)
                got = await leerie._capture_failing_test_ids(
                    tree, cmd, st, w.caps, label=label,
                    log_path=st.run_dir / "logs" / "t.log", timeout=300,
                    serial=True, files=[REL], replace=rep)
                out[label] = ((got or {}).get("cases") or {}).get(ID)
            return tree
        finally:
            leerie._release_measurement_tree(lease)
    return out, asyncio.run(go())


def _broken(tmp_path: Path) -> tuple[tuple[str, str], ...]:
    src = tmp_path / "broken_calc.py"
    src.write_text(BUGGY)
    return ((str(src), "calc.py"),)


def test_real_bytecode_of_the_tree_never_answers_for_a_replaced_module(
        leerie, tmp_path):
    """The issue's shape, made deterministic: the tree's `calc.py` carries
    second T, the case runs unsandboxed (bytecode recording T and 32 bytes),
    then runs in a sandbox that replaces `calc.py` with the same-size broken
    form during second T. Before the fix the stale bytecode ran and the
    broken form passed (8 of 8); now the bytecode is gone and it fails.
    The collision needs the unsandboxed run to end within its 4 s lead: on a
    host slower than that the seconds differ and the stale bytecode is not
    trusted, so the test passes without telling the rule apart;
    `test_a_path_keyed_cache_never_answers_for_a_replaced_module` is the
    check no timing decides."""
    w = World(leerie, tmp_path)
    sha = w.commit({"calc.py": FIXED, REL: CASE}, "fix")
    assert len(FIXED) == len(BUGGY)
    target = int(time.time()) + 4

    def before(tree: str, label: str) -> None:
        if label == "own":
            os.utime(os.path.join(tree, "calc.py"), (target, target))
        else:
            assert (Path(tree) / "__pycache__").is_dir()
            while time.time() < target:
                time.sleep(0.01)
    got, tree = _runs(leerie, w, sha,
                      [("own", ()), ("replaced", _broken(tmp_path))], before)
    assert got == {"own": "passed", "replaced": "failed"}


def test_a_path_keyed_cache_never_answers_for_a_replaced_module(
        leerie, tmp_path):
    """Mode 1: the suite's cache, written by the unsandboxed run of the
    tree's fixed code, said 4 to the sandboxed run of the broken form, which
    passed. Mode 2 the other way: a cache of the broken code's answer made
    the fixed form fail. Each run now computes from what it runs."""
    w = World(leerie, tmp_path)
    fixed = w.commit({"calc.py": FIXED, REL: CACHED, ".gitignore": IGNORE},
                     "fix")
    got, _tree = _runs(leerie, w, fixed,
                       [("own", ()), ("replaced", _broken(tmp_path))])
    assert got == {"own": "passed", "replaced": "failed"}
    src = tmp_path / "fixed_calc.py"
    src.write_text(FIXED)
    broken = w.commit({"calc.py": BUGGY}, "break")
    got, _tree = _runs(leerie, w, broken,
                       [("own", ()), ("replaced", ((str(src), "calc.py"),))])
    assert got == {"own": "failed", "replaced": "passed"}


def test_what_the_preparation_left_stays_and_is_read(leerie, tmp_path):
    """The recipe's build output is the tree's: read inside the sandbox and
    on disk after it, while a run's leftover beside it is gone before the
    sandboxed run starts (the case itself looks). The suite's emulated
    sandbox writes through to the tree, so what a run finds is the evidence,
    not the tree afterwards."""
    w = World(leerie, tmp_path)
    w.st.data["provision"] = {"recipe": [
        {"kind": "build", "command": [sys.executable, "-c", BUILD],
         "working_dir": "."}]}
    reads = ("import pathlib\nfrom calc import add\n\n"
             "def test_adds():\n"
             "    here = pathlib.Path(__file__).resolve().parent.parent\n"
             "    assert (here / 'built' / 'marker').read_text()"
             " == 'from the build'\n"
             "    assert not (here / '.cache' / 'left').exists()\n"
             "    assert add(2, 2) == 4\n")
    sha = w.commit({"calc.py": FIXED, REL: reads, ".gitignore": IGNORE},
                   "fix")

    def before(tree: str, label: str) -> None:
        if label == "replaced":
            leftover = Path(tree) / ".cache" / "left"
            leftover.parent.mkdir(exist_ok=True)
            leftover.write_text("a run's")
    src = tmp_path / "same_calc.py"
    src.write_text(FIXED)
    got, tree = _runs(leerie, w, sha,
                      [("own", ()), ("replaced", ((str(src), "calc.py"),))],
                      before)
    assert got == {"own": "passed", "replaced": "passed"}
    assert (Path(tree) / "built" / "marker").read_text() == "from the build"
    rec = leerie._PREPARED_UNTRACKED[os.path.realpath(tree)]
    assert "built" in rec[0]
    assert "built/marker" in leerie._prepared_paths(rec)


def test_a_move_removes_what_runs_generated(leerie, tmp_path):
    """The issue's headline, pinned: a kept tree moved to another commit
    keeps none of what a run generated there."""
    w = World(leerie, tmp_path)
    a = w.commit({"calc.py": BUGGY, REL: CASE}, "case")
    b = w.commit({"calc.py": FIXED}, "fix")
    got_a, tree_a = _runs(leerie, w, a, [("own", ())])
    assert got_a == {"own": "failed"}
    assert (Path(tree_a) / "__pycache__").is_dir()
    got_b, tree_b = _runs(leerie, w, b, [("own", ())])
    assert tree_b == tree_a
    assert got_b == {"own": "passed"}


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "t"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@x"],
                 ["config", "user.name", "t"]):
        _git(repo, *args)
    (repo / "src").mkdir()
    (repo / "src" / "a.txt").write_text("a")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a")
    return repo


def test_the_clear_removes_only_what_the_record_lacks(leerie, tmp_path):
    """`_clear_run_leftovers` removes exactly the untracked paths the
    preparation record does not list: a new entry whole, and beneath a
    recorded one each path a run added. What the preparation left stays —
    its empty directories (at the top and inside a tracked directory), its
    files, one a run rewrote in place, a link it made (never followed)."""
    repo = _repo(tmp_path)
    (repo / "var" / "log").mkdir(parents=True)
    (repo / "src" / "empty").mkdir()
    (repo / "built" / "sub").mkdir(parents=True)
    (repo / "built" / "sub" / "m").write_text("prep")
    (repo / "src" / "gen.txt").write_text("prep")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k")
    (repo / "built" / "link").symlink_to(outside)
    rec = leerie._prepared_listing(repo)
    assert rec[0] == {"var", "src/empty", "built", "src/gen.txt"}
    assert leerie._prepared_paths(rec) == {
        "var", "var/log", "src/empty", "built", "built/sub", "built/sub/m",
        "built/link", "src/gen.txt"}
    (repo / "var" / "log" / "t.log").write_text("run")
    (repo / "src" / "empty" / "n").write_text("run")
    (repo / "built" / ".cache").mkdir()
    (repo / "built" / ".cache" / "add").write_text("4")
    (repo / "built" / "sub" / "m").write_text("rewritten")
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__" / "x.pyc").write_text("run")
    (repo / "src" / "new.txt").write_text("run")
    removed = leerie._clear_run_leftovers(repo, rec)
    assert removed == ["__pycache__", "built/.cache", "src/empty/n",
                       "src/new.txt", "var/log/t.log"]
    assert (repo / "var" / "log").is_dir()
    assert not any((repo / "var" / "log").iterdir())
    assert (repo / "src" / "empty").is_dir()
    assert (repo / "built" / "sub" / "m").read_text() == "rewritten"
    assert (repo / "built" / "link").is_symlink()
    assert (outside / "keep").read_text() == "k"
    assert (repo / "src" / "gen.txt").read_text() == "prep"
    assert leerie._clear_run_leftovers(repo, rec) == []


def test_a_tree_with_no_record_has_nothing_removed(leerie, tmp_path):
    """A tree leerie holds no preparation record of (one it never prepared,
    a tree a worker writes) has nothing removed: nothing tells a leftover
    there from the tree's own files. The suite's cache therefore still
    answers the sandboxed run, as before the rule."""
    w = World(leerie, tmp_path)
    fixed = w.commit({"calc.py": FIXED, REL: CACHED, ".gitignore": IGNORE},
                     "fix")

    def before(tree: str, label: str) -> None:
        if label == "replaced":
            assert (Path(tree) / ".cache" / "add").exists()
            del leerie._PREPARED_UNTRACKED[os.path.realpath(tree)]
    got, _tree = _runs(leerie, w, fixed,
                       [("own", ()), ("replaced", _broken(tmp_path))], before)
    assert got == {"own": "passed", "replaced": "passed"}


def test_setup_after_the_preparation_is_adopted_and_nothing_before_it(
        leerie, tmp_path):
    """A prerequisite batch or the build axis adds to the record what it
    made, entry by entry and path by path (the listing after it, less the
    one just before it) — a file it wrote inside a directory the
    preparation made included; a leftover already there before it is not
    adopted, and a tree with no record gets none."""
    rec = leerie._prepared_record
    key = os.path.realpath(tmp_path)
    leerie._PREPARED_UNTRACKED[key] = rec(
        {"node_modules"}, {"node_modules", "node_modules/a"})
    leerie._adopt_prepared(
        tmp_path,
        rec({"node_modules", "__pycache__"},
            {"node_modules", "node_modules/a", "node_modules/.cache",
             "__pycache__"}),
        rec({"node_modules", "__pycache__", "dist"},
            {"node_modules", "node_modules/a", "node_modules/.cache",
             "node_modules/b", "__pycache__", "dist", "dist/o"}))
    got = leerie._PREPARED_UNTRACKED[key]
    assert got[0] == {"node_modules", "dist"}
    assert leerie._prepared_paths(got) == {
        "node_modules", "node_modules/a", "node_modules/b", "dist", "dist/o"}
    leerie._adopt_prepared(tmp_path, None, rec({"later"}, {"later"}))
    assert "later" not in leerie._PREPARED_UNTRACKED[key][0]
    del leerie._PREPARED_UNTRACKED[key]
    leerie._adopt_prepared(tmp_path, rec((), ()), rec({"x"}, {"x"}))
    assert key not in leerie._PREPARED_UNTRACKED


def test_the_build_axis_output_is_preparation_and_a_test_axis_output_is_not(
        leerie, tmp_path, monkeypatch):
    """Through `_measure_axes` on a committed view: what the build axis
    writes is adopted into the view's record, what the test axis writes is
    not, and what the recipe's build wrote is there from the start."""
    from tests.test_committed_view import _measure, _provisioned
    run = _provisioned(leerie, tmp_path, monkeypatch)
    staging = run["staging"]
    (staging / ".gitignore").write_text(
        "node_modules/\nbuild/\naxis-out/\ntest-out/\n")
    _git(staging, "add", ".gitignore")
    _git(staging, "commit", "-qm", "ignore")
    mk = ("{0} -c \"import os; os.makedirs('{1}', exist_ok=True); "
          "open('{1}/f', 'w').write('x')\"")
    got = _measure(leerie, run, {
        "build": mk.format(sys.executable, "axis-out"),
        "test": mk.format(sys.executable, "test-out")})
    assert got["build"]["passed"] is True and got["test"]["passed"] is True
    view = leerie._helper_worktree_path(run["st"], "measure-1")
    rec = leerie._PREPARED_UNTRACKED[os.path.realpath(view)]
    assert {"node_modules", "build", "axis-out"} <= rec[0]
    assert "axis-out/f" in leerie._prepared_paths(rec)
    assert "test-out" not in rec[0]
    assert (view / "test-out").is_dir()


def test_a_preparation_run_again_in_one_take_adopts_no_leftover(
        leerie, tmp_path):
    """The recipe can run again in a tree that holds a record without a move
    (an install retry, a provider's branch moved): it adds what it makes, and
    what the take's runs left before it stays out of the record."""
    w = World(leerie, tmp_path)
    w.st.data["provision"] = {"recipe": [
        {"kind": "build", "command": [sys.executable, "-c", BUILD],
         "working_dir": "."}]}
    sha = w.commit({"calc.py": FIXED, REL: CASE, ".gitignore": IGNORE},
                   "fix")

    async def go() -> tuple[tuple, tuple]:
        lease = await leerie._validity_tree(w.st, w.caps, sha)
        try:
            tree = lease["path"]
            key = os.path.realpath(tree)
            first = leerie._PREPARED_UNTRACKED[key]
            (tree / ".cache").mkdir()
            (tree / ".cache" / "left").write_text("a run's")
            leerie._DEPS_INSTALLED.discard(key)
            assert await leerie._ensure_worktree_deps(
                str(tree), w.st, w.caps,
                log_path=w.st.run_dir / "logs" / "d.log", verbosity="quiet")
            return first, leerie._PREPARED_UNTRACKED[key]
        finally:
            leerie._release_measurement_tree(lease)
    first, again = asyncio.run(go())
    assert "built" in first[0] and "built" in again[0]
    assert ".cache" not in again[0]
    assert ".cache/left" not in leerie._prepared_paths(again)


def test_an_empty_directory_the_preparation_made_stays_for_a_held_out_run(
        leerie, tmp_path):
    """Mode 2 (the review's regression): the recipe's build makes an empty
    `var/log` and the case writes its log there. The ordinary run writes
    `var/log/t.log`; before the held-out run the clear removed the whole
    `var` as a leftover, since a record by whole entry held no empty
    directory, and the case failed there while passing on main. The record
    now lists the empty directory: only the run's log goes."""
    w = World(leerie, tmp_path)
    mk = "import pathlib; pathlib.Path('var/log').mkdir(parents=True)"
    w.st.data["provision"] = {"recipe": [
        {"kind": "build", "command": [sys.executable, "-c", mk],
         "working_dir": "."}]}
    logs = ("import pathlib\nfrom calc import add\n\n"
            "def test_adds():\n"
            "    d = pathlib.Path(__file__).resolve().parent.parent"
            " / 'var' / 'log'\n"
            "    assert not (d / 't.log').exists()\n"
            "    (d / 't.log').write_text('ran')\n"
            "    assert add(2, 2) == 4\n")
    sha = w.commit({"calc.py": FIXED, REL: logs,
                    ".gitignore": IGNORE + "var/\n"}, "fix")
    src = tmp_path / "same_calc.py"
    src.write_text(FIXED)

    def before(tree: str, label: str) -> None:
        if label == "replaced":
            # The ordinary run's log, as the emulated sandbox leaves it.
            assert (Path(tree) / "var" / "log" / "t.log").is_file()
    got, tree = _runs(leerie, w, sha,
                      [("own", ()), ("replaced", ((str(src), "calc.py"),))],
                      before)
    assert got == {"own": "passed", "replaced": "passed"}
    assert (Path(tree) / "var" / "log").is_dir()


def test_a_cache_written_inside_the_preparations_directory_never_answers(
        leerie, tmp_path):
    """Mode 1 inside a directory the preparation made: the build fills
    `built/`, and the suite keeps its path-keyed cache at `built/cache`.
    The ordinary run of the fixed code caches 4 there; a record by whole
    entry kept all of `built/`, so the held-out run of the broken form read
    4 and passed. Path by path, the cache is the run's and goes, while the
    build's own `built/marker` stays and is read."""
    w = World(leerie, tmp_path)
    w.st.data["provision"] = {"recipe": [
        {"kind": "build", "command": [sys.executable, "-c", BUILD],
         "working_dir": "."}]}
    cached = ("import pathlib\nfrom calc import add\n"
              "B = pathlib.Path(__file__).resolve().parent.parent / 'built'\n"
              "def test_adds():\n"
              "    assert (B / 'marker').read_text() == 'from the build'\n"
              "    C = B / 'cache'\n"
              "    if C.exists():\n"
              "        got = int(C.read_text())\n"
              "    else:\n"
              "        got = add(2, 2)\n"
              "        C.write_text(str(got))\n"
              "    assert got == 4\n")
    sha = w.commit({"calc.py": FIXED, REL: cached, ".gitignore": IGNORE},
                   "fix")

    def before(tree: str, label: str) -> None:
        if label == "replaced":
            assert (Path(tree) / "built" / "cache").read_text() == "4"
    got, tree = _runs(leerie, w, sha,
                      [("own", ()), ("replaced", _broken(tmp_path))], before)
    assert got == {"own": "passed", "replaced": "failed"}
    assert (Path(tree) / "built" / "marker").read_text() == "from the build"
