"""The re-drive's flip checkouts are kept for the run and moved to the next
commit with their install kept, the way the falsifier's are (DESIGN §8 *The
falsifier's checkouts are kept too*; #805).

Real git, the run's own repository, the real `_redrive_probe_flips`,
`_probe_checkout` (the run's measurement pool) and `_ensure_worktree_deps`
with a counting recipe; only the probe's runner is stubbed.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.test_eval_tree_reuse import _commit, _count
from tests.test_falsifier_checkout_reuse import env  # noqa: F401

pytestmark = pytest.mark.real_planning_worktree

CID = "probe.test::case"


def _flips(leerie, st, caps, smp, pre: str, post: str, label: str) -> dict:
    return asyncio.run(leerie._redrive_probe_flips(st, caps, smp, pre, post,
                                                   label=label))


@pytest.fixture()
def flips(leerie, env, monkeypatch, tmp_path):
    st, staging, caps = env

    def smp(item: str) -> dict:
        # Each watched item its own probe: one probe's reading on a commit
        # is measured once (DESIGN §8 *A saved probe's result on a commit
        # is measured once*), so the same probe would not run again.
        probe = tmp_path / f"probe-{item}"
        probe.mkdir(exist_ok=True)
        (probe / "probe.test").write_text(f"probe {item}\n")
        return {"probe_saved": {"dir": str(probe), "file": "probe.test"},
                "case_id": CID}
    clones: list[tuple[str, str]] = []
    real = leerie._acceptance_writer_checkout

    def counted(st_, wt, sha, *, writer):
        clones.append((Path(wt).name, sha))
        return real(st_, wt, sha, writer=writer)
    monkeypatch.setattr(leerie, "_acceptance_writer_checkout", counted)
    seen: list[tuple[str, str]] = []

    async def capture(tree, cmd, st_, caps_, **k):
        seen.append((Path(tree).name, (Path(tree) / "src" / "a.txt")
                     .read_text()))
        return {"ids": [], "passed": [CID], "messages": {}}
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: ["x"])
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    return st, staging, caps, smp, clones, seen


def test_flip_trees_are_kept_across_items_and_groups(leerie, flips):
    """Two watched items on one kept group, then the next group whose start
    is this group's commit: each side is cloned and installed once, and
    moved with its install kept after. The sides' checkouts are clones of
    the run's measurement pool (`measure-clone-<n>`, named for what they
    hold, not for the side that asks), given back after every call."""
    st, staging, caps, smp, clones, seen = flips
    g0_pre = _commit(leerie, staging, {"src/a.txt": "2"})
    g0_post = _commit(leerie, staging, {"src/a.txt": "3"})
    g1_post = _commit(leerie, staging, {"src/a.txt": "4"})
    for label in ("r3g0-watch-i1", "r3g0-watch-i5"):
        out = _flips(leerie, st, caps, smp(label[-2:]), g0_pre, g0_post,
                     label)
        assert (out["pre"], out["post"], out["flip"]) == ("pass", "pass",
                                                          False)
    # The post side is prepared first, so it takes the first pool clone.
    post = leerie._helper_worktree_path(st, "measure-clone-1")
    pre = leerie._helper_worktree_path(st, "measure-clone-2")
    trees = (post, pre)
    pool = leerie._MEASURE_POOLS[(os.path.realpath(
        leerie._run_worktrees(st.run_dir)), True)]
    assert [(e["path"], e["lessees"]) for e in pool] == [(post, 0), (pre, 0)]
    # Kept after the call, at the side's commit, its install made once.
    assert leerie._KEPT_TREES[os.path.realpath(post)][1] == g0_post
    assert leerie._KEPT_TREES[os.path.realpath(pre)][1] == g0_pre
    assert (_count(post), _count(pre)) == (1, 1)
    # Its install is recorded, as every kept tree's is: what a later call's
    # install key is compared with.
    for tree in trees:
        assert os.path.realpath(tree) in leerie._KEPT_INSTALLS
    out = _flips(leerie, st, caps, smp("i7"), g0_post, g1_post,
                 "r3g1-watch-i7")
    assert out["pre"] == "pass"
    # The same two clones, now at the next group's two sides, neither
    # cloned nor installed again.
    at = {leerie._KEPT_TREES[os.path.realpath(t)][1]: t for t in trees}
    assert set(at) == {g1_post, g0_post}
    assert (_count(post), _count(pre)) == (1, 1)
    assert [(e["path"], e["lessees"]) for e in pool] == [(post, 0), (pre, 0)]
    assert clones == [(post.name, g0_post), (pre.name, g0_pre)]
    # Each run read the commit it was given, never a tree left elsewhere.
    assert seen == [(post.name, "3"), (pre.name, "2")] * 2 + [
        (at[g1_post].name, "4"), (at[g0_post].name, "3")]
