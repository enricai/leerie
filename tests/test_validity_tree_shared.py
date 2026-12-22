"""Every held-out set validated at one commit runs in ONE validity tree,
installed once and kept for the run (DESIGN §8 *The validity tree is kept,
one per commit*; issue #889), a tree of the run's measurement pool taken for
shared reading (*Leerie's measurement trees are keyed by what they hold, not
by who asks*): five sets used to build five trees of the same
commit, each installing from a cold store, for no concurrency — validation
is serialized on the execution lock and only reads the tree through its
sandbox.

Real git, real pytest, the real `_acceptance_write_indices`,
`_write_acceptance_set`, `_validity_tree` and kept-tree path; the writer
(`claude_p`) is stubbed, the install and the runner are wrapped by
pass-through spies, and the third test fails one install on purpose.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (CONTROL_TEST, DEFECT_TEST, EFFORTS,
                                        MODELS, _caps, _repo, _st,
                                        _writer_stub)

SET = {"acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"]),
       "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}


@pytest.fixture(autouse=True)
def _clear_deps_memo(leerie, monkeypatch):
    leerie._DEPS_INSTALLED.clear()
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield
    leerie._DEPS_INSTALLED.clear()


def _spies(leerie, monkeypatch):
    """Every install's tree (each held a moment, so concurrent writers
    overlap there) and every validation run's tree."""
    installs, runs = [], []
    real_deps = leerie._ensure_worktree_deps
    real_run = leerie._run_acceptance_file

    async def deps(path, *a, **k):
        installs.append(str(path))
        await asyncio.sleep(0.2)
        return await real_deps(path, *a, **k)

    async def run(st_, caps, tree, rel, *a, **kw):
        runs.append(tree)
        return await real_run(st_, caps, tree, rel, *a, **kw)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    return installs, runs


def _validity(leerie, st):
    """The validity tree: the run's measurement pool's first tree, which
    every set validated at one commit shares (DESIGN §8 *Leerie's
    measurement trees are keyed by what they hold, not by who asks*)."""
    return leerie._helper_worktree_path(st, "measure-1")


def _lessees(leerie, view):
    """How many takers still hold the pool tree at `view`."""
    (e,) = [e for pool in leerie._MEASURE_POOLS.values() for e in pool
            if str(e["path"]) == view]
    return e["lessees"]


def _writers(leerie, st):
    """The writers' own checkouts: one per set, as the design intends."""
    return {str(leerie._helper_worktree_path(st, f"acceptance-{k}"))
            for k in range(1, 6)}


def test_concurrent_sets_validate_in_one_tree_installed_once(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: SET, 2: SET, 3: SET})
    installs, runs = _spies(leerie, monkeypatch)
    caps = {**_caps(leerie, 3), "max_parallel": 3}
    sets, unmeasured, discarded = asyncio.run(
        leerie._acceptance_write_indices(st.data["task"], st, caps, MODELS,
                                         EFFORTS, head, [1, 2, 3]))
    assert [s["index"] for s in sets] == [1, 2, 3], (unmeasured, discarded)
    view = str(_validity(leerie, st))
    # One install of the validity tree, beside the three writers' own.
    assert sorted(p for p in installs if p not in _writers(leerie, st)) == [
        view]
    assert sum(p in _writers(leerie, st) for p in installs) == 3
    # Every validation run, of every set, ran in that one tree.
    assert len(runs) == 6 and set(runs) == {view}
    # Kept for the run, not torn down with a set, and given back to the
    # pool once every set is done with it.
    assert Path(view).is_dir()
    assert os.path.realpath(view) in leerie._DEPS_INSTALLED
    assert _lessees(leerie, view) == 0


def test_a_later_set_at_the_same_commit_installs_nothing_more(
        leerie, tmp_path, monkeypatch):
    """A set validated after the others (a rewrite, a resumed unmeasured
    set) reuses the kept tree in this process: no install at all."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: SET})
    installs, runs = _spies(leerie, monkeypatch)
    caps = _caps(leerie, 1)
    first = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, caps, MODELS, EFFORTS, head))
    assert first["valid"] is True, first
    view = str(_validity(leerie, st))
    assert installs.count(view) == 1
    installs.clear()
    runs.clear()
    _writer_stub(leerie, monkeypatch, {2: SET})
    second = asyncio.run(leerie._write_acceptance_set(
        2, st.data["task"], st, caps, MODELS, EFFORTS, head))
    assert second["valid"] is True, second
    assert installs == [str(leerie._helper_worktree_path(st, "acceptance-2"))]
    assert runs == [view, view]


def test_a_failed_build_is_retried_and_never_memoised(
        leerie, tmp_path, monkeypatch):
    """The shared tree's first install fails: the kept path tears it down
    and adds it again; the set is valid, and the failure was not kept."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: SET})
    view = str(_validity(leerie, st))
    adds, tries = [], []
    real_add = leerie._worktree_add_detached_async
    real_deps = leerie._ensure_worktree_deps

    async def add(st_, wt, rev, **kw):
        adds.append(str(wt))
        return await real_add(st_, wt, rev, **kw)

    async def deps(path, *a, **k):
        if str(path) == view:
            tries.append(path)
            if len(tries) == 1:
                return False
        return await real_deps(path, *a, **k)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    caps = {**_caps(leerie, 1), "deps_install_retries": 1}
    s = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, caps, MODELS, EFFORTS, head))
    assert s["valid"] is True, s
    assert adds.count(view) == 2 and len(tries) == 2
