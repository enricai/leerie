"""What leerie's own setup wrote is a kept tree's setup state (DESIGN §9 *What
leerie's own setup wrote is the tree's setup state*; #829).

A check's prerequisite (a code generator) rewrites a file the install made,
under the install's output, and writes an ignored directory of its own beside
it. Before the rule, the kept tree's next move read the rewrite as damage and
remade the tree, installing afresh, even at the same commit, and every use
ran the prerequisite again.

Driven through the real `_passing_command_run` (`item-commands`, in a kept
tree of the run's measurement pool, `measure-1`)
over the real run repository and real confined child processes, with
`tests/test_ci_parity.py`'s stubs only (the broker, the host-pressure gate).
Spies count the install's and the prerequisite's runs and call through.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import PY, _commit, _git, _run, env  # noqa: E402,F401

pytestmark = pytest.mark.real_planning_worktree

# The install: counts its own runs and makes the generated client under its
# output, as a `postinstall` code generator does.
INSTALL = (
    "import pathlib\n"
    "c = pathlib.Path('node_modules/.count')\n"
    "c.parent.mkdir(exist_ok=True)\n"
    "c.write_text(str(int(c.read_text()) + 1 if c.exists() else 1))\n"
    "p = pathlib.Path('node_modules/gen/client.js')\n"
    "p.parent.mkdir(parents=True, exist_ok=True)\n"
    "p.write_text(open('schema.txt').read())\n")

# The check's prerequisite: rewrites the client the install made (same
# bytes, a new change time) and makes `generated/`, reporting whether an
# earlier run's `generated/` was there when it started.
GEN = (
    "import pathlib\n"
    "print('GENPRE', int(pathlib.Path('generated').exists()))\n"
    "p = pathlib.Path('node_modules/gen/client.js')\n"
    "p.write_text(open('schema.txt').read())\n"
    "pathlib.Path('generated').mkdir(exist_ok=True)\n"
    "pathlib.Path('generated/out.txt').write_text(\n"
    "    open('schema.txt').read())\n")

# Green only with both the install's client and the prerequisite's output in
# place, of this commit's schema. With a tracked `MUTATE`, the check itself
# rewrites the install's client, as a measurement that damages it would.
CHECK = (
    "import os, pathlib, sys\n"
    "s = open('schema.txt').read()\n"
    "g = pathlib.Path('generated/out.txt')\n"
    "c = pathlib.Path('node_modules/gen/client.js')\n"
    "ok = g.exists() and g.read_text() == s and c.read_text() == s\n"
    "if os.path.exists('MUTATE'):\n"
    "    c.write_text(s)\n"
    "sys.exit(0 if ok else 1)\n")

REC = {"id": "typecheck", "argv": [PY, "check.py"],
       "prerequisites": [{"argv": [PY, "gen.py"], "cwd": "."}]}


@pytest.fixture
def tree(leerie, env, monkeypatch):
    st = env["st"]
    _commit(env, {"gen.py": GEN, "check.py": CHECK, "schema.txt": "s1\n",
                  ".gitignore": ".leerie/\nnode_modules/\ngenerated/\n"})
    st.data["provision"] = {"recipe": [
        {"kind": "install", "command": [sys.executable, "-c", INSTALL],
         "working_dir": "."}]}
    st.save()
    runs: list[str] = []
    real_ci_run, real_streaming = leerie._ci_run, leerie._run_streaming

    async def ci_run(argv, **kw):
        runs.append(str(kw.get("label")))
        return await real_ci_run(argv, **kw)

    async def streaming(cmd, **kw):
        runs.append(str(kw.get("label")))
        return await real_streaming(cmd, **kw)
    monkeypatch.setattr(leerie, "_ci_run", ci_run)
    monkeypatch.setattr(leerie, "_run_streaming", streaming)
    env["runs"] = runs
    # The item command's tree: the run's measurement pool's first tree
    # (DESIGN §8 *Leerie's measurement trees are keyed by what they hold,
    # not by who asks*); `item-commands` names only the use, in its labels.
    env["wt"] = leerie._helper_worktree_path(st, "measure-1")
    yield env
    for d in (leerie._KEPT_TREES,
              leerie._KEPT_INSTALLS, leerie._DEPS_KEPT, leerie._DEPS_REUSED,
              leerie._INSTALL_OUTPUTS, leerie._DEPS_FAILED,
              leerie._KEPT_PREREQS, leerie._KEPT_REBUILT):
        d.clear()


def _use(leerie, env) -> dict:
    head = _git(env["staging"], "rev-parse", "HEAD")
    return _run(leerie._passing_command_run(
        env["st"], env["caps"], head, "python3 check.py", REC, cwd=".",
        env={}, quoted=True, record_id=None))


def _installs(env) -> int:
    return sum(r.startswith("ci-item-commands-install") for r in env["runs"])


def _prereqs(env) -> int:
    return env["runs"].count("item-commands-typecheck-pre0")


def _genpre(env) -> str:
    log = env["run_dir"] / "logs" / "ci" / "item-commands-typecheck-pre0.log"
    return [ln.strip() for ln in log.read_text().splitlines()
            if ln.startswith("GENPRE")][-1]


def _ino(env) -> int:
    return os.stat(Path(env["wt"]) / "node_modules" / "gen"
                   / "client.js").st_ino


def test_one_install_per_install_key_and_one_prerequisite_per_commit(
        leerie, tree):
    """Two uses at one commit, then one at a commit whose install inputs and
    tracked listing are unchanged: the install runs once and the tree is
    never remade (its client is the same file throughout); the prerequisite
    runs once per commit, its output kept for the second use and gone at the
    new commit before it runs there; every use is green."""
    first = _use(leerie, tree)
    ino = _ino(tree)
    assert (first["met"], _installs(tree), _prereqs(tree)) == (True, 1, 1)

    second = _use(leerie, tree)
    assert second["met"] is True
    assert _installs(tree) == 1           # not installed again
    assert _prereqs(tree) == 1            # not run again at this commit
    assert _ino(tree) == ino              # the same tree, never remade

    _commit(tree, {"check.py": CHECK + "# another commit\n"})
    third = _use(leerie, tree)
    assert third["met"] is True
    assert _installs(tree) == 1           # same install key: kept
    assert _prereqs(tree) == 2            # once at the new commit
    assert _genpre(tree) == "GENPRE 0"    # nothing of the old commit's
    assert _ino(tree) == ino
    assert (Path(tree["wt"]) / "node_modules" / ".count").read_text() == "1"


def test_a_measurement_that_rewrites_the_install_still_remakes_the_tree(
        leerie, tree):
    """Only leerie's own setup is adopted: the checked command itself
    rewriting the install's client is damage, so the next use remakes the
    tree and installs afresh, and its prerequisite runs again there."""
    _commit(tree, {"MUTATE": "1\n"})
    assert _use(leerie, tree)["met"] is True
    assert _use(leerie, tree)["met"] is True
    assert _installs(tree) == 2
    assert _prereqs(tree) == 2
    # Installed afresh, not over the old install: its count starts again.
    assert (Path(tree["wt"]) / "node_modules" / ".count").read_text() == "1"
    assert leerie._KEPT_PREREQS[os.path.realpath(tree["wt"])][2] is not None


def test_a_prerequisite_output_changed_since_runs_it_again_not_the_install(
        leerie, tree):
    """What the prerequisite alone made, changed since by something else,
    is no damage to the install: the move keeps the install, drops that
    output and runs the prerequisite again."""
    assert _use(leerie, tree)["met"] is True
    ino = _ino(tree)
    (Path(tree["wt"]) / "generated" / "out.txt").write_text("damaged\n")
    assert _use(leerie, tree)["met"] is True
    assert (_installs(tree), _prereqs(tree)) == (1, 2)
    assert _genpre(tree) == "GENPRE 0"
    assert _ino(tree) == ino


def test_a_prerequisite_that_failed_runs_again_at_the_next_use(
        leerie, tree, monkeypatch):
    """A prerequisite that failed set nothing up: the next use at the same
    commit runs it again, and goes green, on the install kept."""
    spy = leerie._ci_run
    failed: list[str] = []

    async def fail_first_prerequisite(argv, **kw):
        if kw.get("kind") == leerie.INSTALL_KIND and not failed:
            failed.append(str(kw.get("label")))
            tree["runs"].append(str(kw.get("label")))
            return {"rc": 1, "passed": False, "timed_out": False,
                    "dirty": False, "log": ""}
        return await spy(argv, **kw)
    monkeypatch.setattr(leerie, "_ci_run", fail_first_prerequisite)
    assert _use(leerie, tree)["met"] is False
    ino = _ino(tree)
    assert _use(leerie, tree)["met"] is True
    assert (_installs(tree), _prereqs(tree)) == (1, 2)
    assert _ino(tree) == ino


def test_a_prerequisite_output_is_the_trees_preparation(leerie, tree):
    """A prerequisite batch's output is adopted into the kept tree's
    preparation record (DESIGN §8 *A run of other content than its tree's
    sees the tree as its preparation left it*), so a held-out run there
    keeps it; the install's output is there from the recipe."""
    assert _use(leerie, tree)["met"] is True
    rec = leerie._PREPARED_UNTRACKED[os.path.realpath(tree["wt"])]
    assert {"node_modules", "generated"} <= rec[0]
    assert "generated/out.txt" in leerie._prepared_paths(rec)
    assert leerie._clear_run_leftovers(tree["wt"], rec) == []
    assert (Path(tree["wt"]) / "generated" / "out.txt").is_file()
