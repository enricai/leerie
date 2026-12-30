"""Leerie's measurement trees are keyed by what they hold, not by who asks
(DESIGN §8 *Leerie's measurement trees are keyed by what they hold, not by
who asks*; #1107).

Each read-only measurement tree used to be named for its caller (`ci-base`,
`item-commands`, `ci-round`, `confirm-base`, `acceptance-eval`,
`falsifier-confirm`, ...), so a commit one caller had installed was checked
out and installed again by the next caller that wanted it. Every such tree
is now a tree of one pool for the run: a measurement takes a free tree
already at its commit, else moves the free tree taken longest ago, else
makes a new one, and gives it back when done.

Real path: `tests/test_ci_tree_reuse.py`'s harness — the real CI-parity
baseline, `_passing_command_run`, `_ci_round_regressions` and
`_confirm_against_base` over the real run repository, real git and real
child processes, with a real install that counts its runs under its own
output; the commands' own records (`commands.ndjson`) say where each
install ran and on which committed tree. Only the `ci_checks` worker, the
broker and the host-pressure gate are stubbed (`tests/test_ci_parity.py`).
The final test drives the real `_redecide_final_defects` in
`tests/test_defect_standing_from_shipped_tree.py`'s world (only `claude_p`
stubbed).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import PY, _check, _commit, _git, _run, env  # noqa: E402,F401
from test_ci_tree_reuse import CHECK, INSTALL  # noqa: E402
from tests.conftest import ci_parity_baseline_to_end  # noqa: E402

pytestmark = pytest.mark.real_planning_worktree


def _records(env) -> list[dict]:
    path = env["run_dir"] / "commands.ndjson"
    if not path.is_file():
        return []
    return [json.loads(ln) for ln in path.read_text().splitlines()]


def _installs(env) -> list[dict]:
    """The install commands that ran from nothing or over a kept install's
    outputs — every `install` record, with where it ran and on what."""
    return [r for r in _records(env) if r["purpose"] == "install"]


def _head(env) -> str:
    return _git(env["staging"], "rev-parse", "HEAD")


def _pool_trees(leerie, env) -> list[str]:
    """The run's measurement-pool trees on disk, by helper name."""
    root = leerie._run_worktrees(env["st"].run_dir)
    prefix = leerie._worktree_dirname(env["st"].run_dir.name, "")
    return sorted(p.name[len(prefix):] for p in root.iterdir()
                  if p.name.startswith(prefix + "measure"))


def _item(leerie, env, sha: str) -> dict:
    # A command the item quotes, run in no declared environment.
    return _run(leerie._passing_command_run(
        env["st"], env["caps"], sha, f"{PY} build.py", None, cwd=".",
        env={}, quoted=True, record_id=None))


@pytest.fixture
def pool(leerie, env, monkeypatch):
    """A repository whose one merge check gates (green at the baseline,
    green only with its install in place); the provision recipe's install is
    the counting one; every command records itself. Returns the env after
    the baseline, which measured the base in a pool tree."""
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", env["run_dir"])
    st = env["st"]
    _commit(env, {"build.py": CHECK, "package.json": '{"name": "x"}\n',
                  ".gitignore": ".leerie/\n.flaky_ran\nnode_modules/\n"
                                "stale/\n"})
    st.data["provision"] = {"recipe": [
        {"kind": "install", "command": [sys.executable, "-c", INSTALL],
         "working_dir": "."}]}
    st.save()
    env["checks"][:] = [_check("check", [PY, "build.py"], kind="build")]
    env["caps"]["confirm_pairs"] = 1
    env["caps"]["confirm_pairs_escalated"] = 1
    _run(ci_parity_baseline_to_end(
        leerie, env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
        {"ci_checks": "medium"}))
    recs = {c["id"]: c for c in st.data["ci_parity"]["checks"]}
    assert recs["check"].get("gate") == "plain", recs["check"]
    yield env
    for d in (leerie._KEPT_TREES,
              leerie._KEPT_INSTALLS, leerie._DEPS_KEPT, leerie._DEPS_REUSED,
              leerie._INSTALL_OUTPUTS, leerie._DEPS_FAILED):
        d.clear()


def test_another_caller_at_the_same_commit_takes_the_installed_tree(
        leerie, pool):
    """The baseline installed the base in a pool tree; a required item's
    command on the same commit runs in that tree, installing nothing — on
    the same verdict a fresh tree gives."""
    base = _head(pool)
    [first] = _installs(pool)
    assert first["tree"] == _git(pool["staging"], "rev-parse",
                                 "HEAD^{tree}")
    out = _item(leerie, pool, base)
    assert out["met"] is True, out                    # outcome-identity
    assert _installs(pool) == [first]                 # no second install
    item = [r for r in _records(pool)
            if r["purpose"] != "install" and r["label"].startswith(
                "ci item-command")]
    assert [r["cwd"] for r in item] == [first["cwd"]]  # the same tree
    assert _pool_trees(leerie, pool) == ["measure-1"]


def test_a_commit_is_installed_from_nothing_once_whoever_measures_it(
        leerie, pool):
    """The base measured by the baseline, then by an item's command; a
    round's commit measured by CI parity's round check, then by an item's
    command; the base once more by B*'s base-paired confirm, whose final
    side is staging's committed view at c1. Each committed tree is installed
    in full at most once, by whichever measurement asked first; every later
    one at that commit takes its tree — and c1, whose install inputs are the
    base's, is the base's tree moved there with its install kept. The
    confirm holds the base and c1 at once, so its view of staging takes a
    second tree of the pool and installs c1 there: still a pool tree, never
    a tree named for the worker tree (#1127), and the only other full
    install of the run."""
    base = _head(pool)
    base_tree = _git(pool["staging"], "rev-parse", "HEAD^{tree}")
    assert _item(leerie, pool, base)["met"] is True
    _commit(pool, {"src/b.txt": "fine\n"})
    c1 = _head(pool)
    c1_tree = _git(pool["staging"], "rev-parse", "HEAD^{tree}")
    # The round's start, its reading kept as a run's final CI-parity pass
    # keeps it before any round (a start no record holds is measured: DESIGN
    # §8 *A kept repair never narrows what a merge check examines*).
    rec, = pool["st"].data["ci_parity"]["checks"]
    leerie._ci_remember(pool["st"], base_tree, {leerie._ci_result_id(rec): {
        "rc": 0, "passed": True, "dirty": False, "timed_out": False,
        "duration_sec": 1.0}}, "the final pass")
    out = _run(leerie._ci_round_regressions(
        pool["st"], pool["caps"], pool["staging"], base, c1, label="r1"))
    assert out["broke"] == [], out
    assert _item(leerie, pool, c1)["met"] is True
    verdict = _run(leerie._confirm_against_base(
        pool["st"], pool["caps"], base_sha=base,
        final_tree=str(pool["staging"]), cmd=f"{PY} build.py",
        candidates=["c"], id_files={}, label="cb",
        log_path=pool["run_dir"] / "logs" / "cb.log", deps_label="cb-base",
        deps_log="confirm", run_prefix="cb", confirm_label="cb"))
    assert verdict.get("base_unavailable") is None, verdict
    full: dict[str, list[str]] = {}
    for r in _installs(pool):
        if not r["install_reused"]:            # the whole install ran there
            full.setdefault(r["tree"], []).append(r["cwd"])
    m1 = str(leerie._helper_worktree_path(pool["st"], "measure-1"))
    m2 = str(leerie._helper_worktree_path(pool["st"], "measure-2"))
    assert full == {base_tree: [m1], c1_tree: [m2]}, full
    # Every install ran in a tree of the pool, staging's view's included.
    assert {r["cwd"] for r in _installs(pool)} == {m1, m2}
    assert _pool_trees(leerie, pool) == ["measure-1", "measure-2"]


def _axes(leerie, env, label: str) -> dict:
    """The real `_measure_axes` of staging (a worker tree: measured in its
    committed view), its build axis the merge check's command."""
    return _run(leerie._measure_axes(
        str(env["staging"]), {"build": f"{PY} build.py"}, env["st"],
        env["caps"], log_path=env["run_dir"] / "logs" / f"{label}.log",
        verbosity="quiet", label_prefix=label, log_prefix=label,
        memo=False))


def _ran_in(env, label: str) -> set[str]:
    """Where the commands labelled `label…` that are no install ran."""
    return {r["cwd"] for r in _records(env)
            if r["purpose"] != "install"
            and (r["label"] or "").startswith(label)}


def test_a_view_takes_the_pool_tree_its_commit_was_installed_in(
        leerie, pool):
    """The baseline installed the base in a pool tree. Staging's committed
    view at the base is a measurement of that commit: it takes that tree,
    its install in place, and installs nothing in full (#1127) — where it
    used to be a tree of its own, `view-staging`, that installed the base
    again."""
    m1 = str(leerie._helper_worktree_path(pool["st"], "measure-1"))
    before = len(_installs(pool))
    res = _axes(leerie, pool, "viewaxes")
    assert res["build"].get("passed") is True, res
    assert _ran_in(pool, "viewaxes") == {m1}
    assert [r for r in _installs(pool)[before:]
            if not r["install_reused"]] == []
    assert _pool_trees(leerie, pool) == ["measure-1"]


def test_a_tree_a_view_installed_serves_the_next_measurement_of_its_commit(
        leerie, pool):
    """The reverse: staging's view at a new commit is the first to measure
    it, and its install there is the pool's. Given back when its
    measurement ends, the tree serves the next measurement of that commit —
    an item's command — with nothing installed in full (#1127)."""
    _commit(pool, {"package.json": '{"name": "y"}\n'})   # a new install key
    c1 = _head(pool)
    c1_tree = _git(pool["staging"], "rev-parse", "HEAD^{tree}")
    before = len(_installs(pool))
    res = _axes(leerie, pool, "viewaxes")
    assert res["build"].get("passed") is True, res
    (view,) = _ran_in(pool, "viewaxes")
    made = _installs(pool)[before:]
    assert [(r["tree"], r["cwd"]) for r in made
            if not r["install_reused"]] == [(c1_tree, view)]
    assert _item(leerie, pool, c1)["met"] is True
    item = [r for r in _records(pool) if r["purpose"] != "install"
            and (r["label"] or "").startswith("ci item-command")]
    assert {r["cwd"] for r in item} == {view}
    assert [r for r in _installs(pool)[before + len(made):]
            if not r["install_reused"]] == []
    assert _pool_trees(leerie, pool) == ["measure-1"]


def test_measurements_at_once_hold_different_trees(leerie, pool):
    """A tree is held by one measurement at a time: two that want the same
    commit at once take two trees, and neither waits; once one is given
    back, the next taker at that commit takes it. Shared readers (a set's
    validation) take one tree together, never one a writer holds."""
    base = _head(pool)
    st = pool["st"]
    a = leerie._take_measurement_tree(st, base)
    b = leerie._take_measurement_tree(st, base)
    assert a["path"] != b["path"]
    assert a["path"].name.endswith("measure-1")      # the baseline's tree
    leerie._release_measurement_tree(a)
    c = leerie._take_measurement_tree(st, base)
    assert c is a and c["lessees"] == 1
    r1 = leerie._take_measurement_tree(st, base, shared=True)
    r2 = leerie._take_measurement_tree(st, base, shared=True)
    assert r1 is r2 and r1["lessees"] == 2
    assert r1["path"] not in (b["path"], c["path"])
    for e in (b, c, r1, r2):
        leerie._release_measurement_tree(e)
    assert [e["lessees"] for e in leerie._measure_pool(st, False)] == [0] * 3


def test_a_resumed_process_finds_the_pool_trees_on_disk(leerie, pool):
    """A new process has no registry: the pool trees on disk join it free,
    at the commit their checkout is at, so the next measurement at the base
    takes the baseline's tree instead of making a new one."""
    base = _head(pool)
    leerie._MEASURE_POOLS.clear()
    e = leerie._take_measurement_tree(pool["st"], base)
    try:
        assert e["path"].name.endswith("measure-1")
        assert len(leerie._measure_pool(pool["st"], False)) == 1
    finally:
        leerie._release_measurement_tree(e)
    leerie._MEASURE_POOLS.clear()
    assert _item(leerie, pool, base)["met"] is True
    assert len(_installs(pool)) == 1                  # nothing installed


def test_the_shipping_tree_redecision_keeps_its_checkout(
        leerie, tmp_path, monkeypatch):
    """The re-decision's conformer checkout of the commit that ships is kept
    for the run, at that commit, as a falsifier lane is — never removed and
    cloned again on the next call."""
    from tests.test_defect_standing_from_shipped_tree import (
        EMPTY, FIXED_BOTH, _finalize_tail, _run as _world, _silent)
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         lines=[FIXED_BOTH[0], EMPTY["quote"]])
    wk.rejudge = _silent
    _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"]
    wt = leerie._helper_worktree_path(w.st, "final-shipped")
    assert wt.is_dir()
    assert leerie._KEPT_TREES[os.path.realpath(wt)] == (
        leerie._run_repo(w.st), leerie._shipping_commit(w.st))
    assert (wt / "src" / "b.ts").read_text().splitlines()[1] == \
        EMPTY["quote"]
