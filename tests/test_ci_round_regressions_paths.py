"""What a repair round's merge-check measurement reports (`_ci_round_regressions`,
DESIGN §8 *A kept repair keeps the repository's merge checks green*, §9 CI
parity; #1195): a coverage ratchet the round broke, the round's start
measured in its own pristine tree when no kept measurement of it holds the
ratchets, and no verdict when the round's commit has no tree.

Executed on the real function and its real readers (`_ci_coverage_fired`,
`_ci_remembered`, `_ci_remember`, `State`); only the process boundary is
stubbed — the pool tree (`_ci_worktree`), the install (`_ci_prepare`), the
checks' runs (`_ci_measure`), `git diff --name-only` (`_ci_touched`) and
`git rev-parse <commit>^{tree}` (`_ci_tree`: each commit names a tree of its
own, `TREE`, which is what the record is keyed by, DESIGN §8 *One record per
check and tree*).
"""
from __future__ import annotations

import asyncio

import pytest

PRE, POST, BASE = "1" * 40, "2" * 40, "0" * 40
TREE = {PRE: "a" * 40, POST: "b" * 40, BASE: "c" * 40}
GLOB = "src/billing/**"
COV = {"id": "cov", "kind": "test", "selected": True, "ratchet": "coverage",
       "argv": ["run-coverage"], "cwd": ".",
       "coverage": {"thresholds": [{"glob": GLOB, "metric": "lines",
                                    "min": 90}]},
       "base": {"coverage": {f"{GLOB}|lines": 89.0}}}


def _st(leerie, tmp_path, remembered: dict | None = None):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data["ci_parity"] = {"base_sha": BASE, "checks": [dict(COV)]}
    if remembered is not None:
        leerie._ci_remember(st, TREE[PRE], remembered, "earlier round")
    return st


def _boundary(leerie, monkeypatch, tmp_path, pcts: dict[str, float],
              no_tree: tuple[str, ...] = ()):
    """`pcts`: the coverage each tree measures, by the name it was leased
    as. Records every lease, release and measurement."""
    seen: dict = {"leased": [], "released": [], "measured": []}

    async def worktree(_st, name, sha):
        seen["leased"].append((name, sha))
        if name in no_tree:
            return None
        return {"path": tmp_path / name, "lessees": 1, "name": name}

    async def prepare(*_a, **_k):
        return 0.0

    async def measure(_st, _caps, wt, recs, *, label):
        seen["measured"].append((wt.name, label))
        return {r["id"]: {"rc": 0, "coverage": {f"{GLOB}|lines":
                                                pcts[wt.name]}}
                for r in recs}

    async def touched(_staging, a, b):
        return ["src/billing/charge.py"]

    def release(e):
        seen["released"].append(e["name"])

    async def tree_of(_st, sha, where=None):
        return TREE[sha]
    monkeypatch.setattr(leerie, "_ci_worktree", worktree)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    monkeypatch.setattr(leerie, "_ci_measure", measure)
    monkeypatch.setattr(leerie, "_ci_touched", touched)
    monkeypatch.setattr(leerie, "_release_measurement_tree", release)
    monkeypatch.setattr(leerie, "_ci_tree", tree_of)
    return seen


def _round(leerie, st, tmp_path):
    return asyncio.run(leerie._ci_round_regressions(
        st, dict(leerie.DEFAULT_CAPS), tmp_path, PRE, POST, label="r1g1"))


@pytest.mark.parametrize("pre,post,broke", [
    # Under the minimum and below the base on the commit, not on the start.
    (89.5, 80.0, True),
    # Fired on the start already: not the round's.
    (80.0, 79.0, False),
    # Holds on the commit.
    (89.5, 95.0, False),
])
def test_a_coverage_threshold_the_round_fired_is_broke(
        leerie, tmp_path, monkeypatch, pre, post, broke):
    st = _st(leerie, tmp_path)
    seen = _boundary(leerie, monkeypatch, tmp_path,
                     {"ci-round": post, "ci-round-pre": pre})
    out = _round(leerie, st, tmp_path)
    want = [{"id": "cov", "kind": "coverage", "why": "coverage_ratchet",
             "argv": ["run-coverage"], "cwd": ".",
             "thresholds": [{"glob": GLOB, "metric": "lines", "min": 90.0,
                             "base": 89.0, "final": post}],
             "lines": [f"{GLOB} lines: {post}% (min 90.0%, 89.0% at the "
                       "base)"]}] if broke else []
    assert out["broke"] == want
    assert "ratchets_unmeasured" not in out
    # Both trees given back.
    assert sorted(seen["released"]) == ["ci-round", "ci-round-pre"]


def test_an_unremembered_start_is_measured_in_its_own_tree(
        leerie, tmp_path, monkeypatch):
    """No kept measurement of the start: it is measured in `ci-round-pre`
    at the start's commit, and that reading is what the round's commit is
    compared with."""
    st = _st(leerie, tmp_path)
    seen = _boundary(leerie, monkeypatch, tmp_path,
                     {"ci-round": 80.0, "ci-round-pre": 89.5})
    out = _round(leerie, st, tmp_path)
    assert seen["leased"] == [("ci-round", POST), ("ci-round-pre", PRE)]
    assert seen["measured"] == [("ci-round", "r1g1-post"),
                                ("ci-round-pre", "r1g1-pre")]
    assert [b["id"] for b in out["broke"]] == ["cov"]
    # The commit's measurement is kept for the next round.
    kept = st.data["ci_parity"]["measured"][TREE[POST]]["results"]["cov"]
    assert kept["coverage"] == {f"{GLOB}|lines": 80.0}


def test_a_remembered_start_is_not_measured_again(leerie, tmp_path,
                                                  monkeypatch):
    st = _st(leerie, tmp_path, remembered={
        "cov": {"rc": 0, "coverage": {f"{GLOB}|lines": 80.0}}})
    seen = _boundary(leerie, monkeypatch, tmp_path, {"ci-round": 79.0})
    out = _round(leerie, st, tmp_path)
    assert seen["leased"] == [("ci-round", POST)]
    # The start had fired already: nothing is the round's.
    assert out["broke"] == []


def test_a_start_with_no_tree_leaves_the_ratchets_unmeasured(
        leerie, tmp_path, monkeypatch):
    st = _st(leerie, tmp_path)
    _boundary(leerie, monkeypatch, tmp_path, {"ci-round": 80.0},
              no_tree=("ci-round-pre",))
    out = _round(leerie, st, tmp_path)
    assert out["ratchets_unmeasured"] == ["cov"]
    assert out["broke"] == []


def test_no_tree_of_the_rounds_commit_is_no_verdict(leerie, tmp_path,
                                                    monkeypatch):
    st = _st(leerie, tmp_path)
    seen = _boundary(leerie, monkeypatch, tmp_path, {},
                     no_tree=("ci-round",))
    out = _round(leerie, st, tmp_path)
    assert out == {"pre_sha": PRE, "post_sha": POST, "checks": ["cov"],
                   "read": {}, "broke": [], "pre_existing": [], "resource_affected": [],
                   "no_verdict": [], "budget_short_unsettled": [],
                   "unmeasured": "no worktree of the round's commit"}
    assert seen["measured"] == []
    assert "measured" not in st.data["ci_parity"]
