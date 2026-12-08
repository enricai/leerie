"""A prerequisite's failure at a commit is decided once, not once per tree
(DESIGN §9 *A prerequisite's failure at a commit is decided once, not once
per tree*; #838).

The falsifier prepares its confirm checkout and every lane at one commit, and
each ran the browser suite's prerequisites. A seed failing on a missing
required variable ran in all six checkouts, on every call: `_ci_prepare`
remembered a prerequisite per tree, and a failure not at all.

Driven through the real `_ci_prepare` over real kept checkouts of the run
repository (`_falsifier_kept_checkout`) and real confined child processes,
with `tests/test_ci_parity.py`'s stubs only. A spy counts the prerequisite's
runs and calls through; where a run's outcome must be chosen (a transient
failure, a timeout) the spy returns it in `_ci_run`'s own shape.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import PY, _commit, _git, _run, env  # noqa: E402,F401

pytestmark = pytest.mark.real_planning_worktree

# A seed that needs a variable the environment does not have: fails the same
# way wherever it runs at this commit.
SEED = ("import os, sys\n"
        "if not os.environ.get('SEED_SECRET'):\n"
        "    print('seed: SEED_SECRET is required')\n"
        "    sys.exit(1)\n")


def _suite(env_vars: list | None = None) -> dict:
    return {"check_id": "e2e",
            "prerequisites": [{"argv": [PY, "seed.py"], "cwd": "."}],
            "env": env_vars or [], "requires": []}


@pytest.fixture
def lab(leerie, env, monkeypatch):
    _commit(env, {"seed.py": SEED, ".gitignore": ".leerie/\n"})
    runs: list[str] = []
    real = leerie._ci_run
    # The outcomes a test forces, in order; "real" calls through.
    forced: list[str] = []

    async def spy(argv, **kw):
        if kw.get("kind") != leerie.INSTALL_KIND:
            return await real(argv, **kw)
        runs.append(str(kw.get("label")))
        how = forced.pop(0) if forced else "real"
        if how == "real":
            return await real(argv, **kw)
        log = env["run_dir"] / "logs" / "ci" / f"{kw.get('label')}.log"
        out = {"rc": 1, "passed": False, "timed_out": False,
               "dirty": False, "log": str(log), "killed": None}
        if how == "timeout":
            out.update(rc=None, timed_out=True)
        elif how == "pass":
            out.update(rc=0, passed=True)
        return out
    monkeypatch.setattr(leerie, "_ci_run", spy)
    env["runs"], env["forced"] = runs, forced
    return env


def _sha(env) -> str:
    return _git(env["staging"], "rev-parse", "HEAD")


def _lane(leerie, env, n: int, sha: str | None = None):
    t = _run(leerie._falsifier_kept_checkout(
        env["st"], f"falsifier-lane{n}", sha or _sha(env), writer="falsifier"))
    assert t is not None
    return t


def _prepare(leerie, env, tree, suite: dict | None = None) -> None:
    _run(leerie._ci_prepare(tree, [leerie._browser_suite_rec(
        suite or _suite())], env["st"], env["caps"], tree.name))


def test_a_failure_in_two_trees_is_not_run_in_a_third(leerie, lab):
    """Two measured failures at one commit decide it: the third lane does
    not run it, nor does a later use of the first; each tree's own run
    really failed (the seed's message is in its log)."""
    trees = [_lane(leerie, lab, n) for n in range(3)]
    for t in trees:
        _prepare(leerie, lab, t)
    assert len(lab["runs"]) == 2, lab["runs"]
    assert [r.split("-browser")[0] for r in lab["runs"]] == [
        trees[0].name, trees[1].name]
    log = lab["run_dir"] / "logs" / "ci" / f"{lab['runs'][1]}.log"
    assert "SEED_SECRET is required" in log.read_text()
    _prepare(leerie, lab, trees[0])
    assert len(lab["runs"]) == 2
    key = next(k for k in leerie._PREREQ_OUTCOMES
               if k[0] == os.path.realpath(lab["st"].run_dir))
    assert key[1] == _sha(lab)
    assert leerie._PREREQ_OUTCOMES[key][0] == 2


def test_one_failure_then_a_pass_is_never_decided(leerie, lab):
    """A transient failure (the first run) then a pass: the prerequisite can
    pass at this commit, so every tree runs it, even after a later
    failure."""
    lab["forced"][:] = ["fail", "pass", "fail", "fail"]
    trees = [_lane(leerie, lab, n) for n in range(4)]
    for t in trees:
        _prepare(leerie, lab, t)
    assert len(lab["runs"]) == 4, lab["runs"]


def test_a_new_commit_decides_again(leerie, lab):
    trees = [_lane(leerie, lab, n) for n in range(2)]
    for t in trees:
        _prepare(leerie, lab, t)
    assert len(lab["runs"]) == 2
    _commit(lab, {"other.txt": "x\n"})
    moved = _lane(leerie, lab, 0)
    _prepare(leerie, lab, moved)
    assert len(lab["runs"]) == 3, lab["runs"]


def test_an_unmeasured_failure_counts_for_nothing(leerie, lab):
    """Timeouts are no measurement of the prerequisite: three trees, three
    runs."""
    lab["forced"][:] = ["timeout", "timeout", "timeout"]
    for n in range(3):
        _prepare(leerie, lab, _lane(leerie, lab, n))
    assert len(lab["runs"]) == 3, lab["runs"]


def test_a_failure_in_a_tree_whose_install_failed_counts_for_nothing(
        leerie, lab, monkeypatch):
    async def failed_install(*a, **k):
        return False
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", failed_install)
    for n in range(3):
        _prepare(leerie, lab, _lane(leerie, lab, n))
    assert len(lab["runs"]) == 3, lab["runs"]


def test_another_environment_or_a_tree_with_work_in_it_is_not_the_same(
        leerie, lab):
    """The same argv under another env is another prerequisite; a tree with
    an untracked file is no commit's tree, so it neither reads nor adds to
    the record."""
    trees = [_lane(leerie, lab, n) for n in range(4)]
    _prepare(leerie, lab, trees[0])
    _prepare(leerie, lab, trees[1])
    other = _suite([{"name": "MODE", "value": "ci"}])
    _prepare(leerie, lab, trees[2], other)
    assert len(lab["runs"]) == 3, lab["runs"]
    (trees[3] / "scratch.txt").write_text("work\n")
    _prepare(leerie, lab, trees[3])
    assert len(lab["runs"]) == 4, lab["runs"]


def test_trees_prepared_at_once_never_wait_on_each_other(leerie, lab):
    """Three lanes prepared concurrently each run it (no lane waits on
    another's run); a lane prepared after the decision does not."""
    trees = [_lane(leerie, lab, n) for n in range(4)]

    async def together():
        await asyncio.gather(*(leerie._ci_prepare(
            t, [leerie._browser_suite_rec(_suite())], lab["st"],
            lab["caps"], t.name) for t in trees[:3]))
    _run(together())
    assert len(lab["runs"]) == 3, lab["runs"]
    _prepare(leerie, lab, trees[3])
    assert len(lab["runs"]) == 3, lab["runs"]
