"""A round's commit is measured under the one record of its tree, by the
rule the final pass reads it with (`_ci_kept_split`; DESIGN §8 *A kept
repair keeps the repository's merge checks green*, *One record per check and
tree*; #1339). A check the record holds green on the commit's tree is read,
not run again; a check that must run runs after every check recorded before
it, in one tree (its set-up); a red gate always runs, and B* gets the tree
that found it red.

Executed on the real `_ci_round_regressions` and its real readers and
writers (`_ci_kept_split`, `_ci_remembered`, `_ci_remember`, `State`); only
the process boundary is stubbed: the pool tree (`_ci_worktree`), the install
(`_ci_prepare`), the checks' runs (`_ci_measure`), B*'s reruns
(`_ci_confirm_red`), `git diff --name-only` (`_ci_touched`) and
`git rev-parse <commit>^{tree}` (`_ci_tree`).
"""
from __future__ import annotations

import asyncio

PRE, POST = "1" * 40, "2" * 40
TREE = {PRE: "a" * 40, POST: "b" * 40}
BUILD = {"id": "build", "kind": "build", "selected": True, "gate": "plain",
         "argv": ["make", "build"], "cwd": "."}
SMOKE = {"id": "smoke", "kind": "test", "selected": True, "gate": "plain",
         "argv": ["make", "smoke"], "cwd": "."}
LINT = {"id": "lint", "kind": "lint", "selected": True, "gate": "plain",
        "argv": ["make", "lint"], "cwd": "."}


def _st(leerie, tmp_path, held: dict[str, bool]):
    """`held`: each check the record of the commit's tree holds, and
    whether it passed there (written by an earlier round)."""
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data["ci_parity"] = {"base_sha": "0" * 40,
                            "checks": [dict(BUILD), dict(SMOKE), dict(LINT)]}
    # The round's start, read from its record as the round before kept it
    # (DESIGN §8 *A kept repair never narrows what a merge check examines*
    # measures a start no record holds).
    leerie._ci_remember(st, TREE[PRE], {
        i: {"rc": 0, "passed": True, "dirty": False, "duration_sec": 2.0}
        for i in ("build", "smoke", "lint")}, "repair r1g0")
    if held:
        leerie._ci_remember(st, TREE[POST], {
            i: {"rc": 0 if ok else 1, "passed": ok, "dirty": False,
                "duration_sec": 2.0} for i, ok in held.items()},
            "repair r1g1")
    return st


def _boundary(leerie, monkeypatch, tmp_path, passes: dict[str, bool]):
    seen: dict = {"leased": [], "released": [], "measured": [],
                  "confirmed": []}

    async def worktree(_st, name, sha):
        seen["leased"].append((name, sha))
        return {"path": tmp_path / name, "name": name}

    async def prepare(_wt, recs, *_a, **_k):
        seen["measured"].append(("prepare", [r["id"] for r in recs]))
        return 3.0

    async def measure(_st, _caps, wt, recs, *, label):
        seen["measured"].append((label, [r["id"] for r in recs]))
        return {r["id"]: {"rc": 0 if passes[r["id"]] else 1,
                          "passed": passes[r["id"]], "dirty": False,
                          "duration_sec": 1.0} for r in recs}

    async def confirm(_st, _caps, base_sha, wt, recs, **_k):
        seen["confirmed"].append((base_sha, wt.name, [r["id"] for r in recs]))
        return {"new": [], "pre_existing": [r["id"] for r in recs]}

    async def touched(*_a):
        return []

    async def tree_of(_st, sha, where=None):
        return TREE[sha]
    monkeypatch.setattr(leerie, "_ci_worktree", worktree)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    monkeypatch.setattr(leerie, "_ci_measure", measure)
    monkeypatch.setattr(leerie, "_ci_confirm_red", confirm)
    monkeypatch.setattr(leerie, "_ci_touched", touched)
    monkeypatch.setattr(leerie, "_ci_tree", tree_of)
    monkeypatch.setattr(leerie, "_release_measurement_tree",
                        lambda e: seen["released"].append(e["name"]))
    return seen


def _round(leerie, st, tmp_path):
    return asyncio.run(leerie._ci_round_regressions(
        st, dict(leerie.DEFAULT_CAPS), tmp_path, PRE, POST, label="r2g1"))


def _kept(st):
    res = st.data["ci_parity"]["measured"][TREE[POST]]["results"]
    return {i: (r["passed"], r["by"]) for i, r in res.items()}


def test_a_commit_whose_tree_holds_every_check_green_runs_nothing(
        leerie, tmp_path, monkeypatch):
    """A re-drive group that reproduces a tree an earlier round measured:
    every check is read from its record, no checkout is made, nothing is
    installed or run, and the record keeps the writer that measured it."""
    st = _st(leerie, tmp_path, {"build": True, "smoke": True, "lint": True})
    seen = _boundary(leerie, monkeypatch, tmp_path,
                     {"build": False, "smoke": False, "lint": False})
    out = _round(leerie, st, tmp_path)
    assert (seen["leased"], seen["measured"], seen["confirmed"]) == (
        [], [], [])
    assert out["read"] == {"build": "repair r1g1", "smoke": "repair r1g1",
                           "lint": "repair r1g1"}
    assert out["broke"] == [] and "unmeasured" not in out
    assert _kept(st) == {"build": (True, "repair r1g1"),
                         "smoke": (True, "repair r1g1"),
                         "lint": (True, "repair r1g1")}


def test_a_check_that_must_run_runs_after_every_check_before_it(
        leerie, tmp_path, monkeypatch):
    """`smoke` is not held, so it runs — after `build`, which is held green
    but is its set-up (a check may read what an earlier one built); `lint`,
    after it and held, is read. Only what ran is written, by this round."""
    st = _st(leerie, tmp_path, {"build": True, "lint": True})
    seen = _boundary(leerie, monkeypatch, tmp_path,
                     {"build": True, "smoke": True, "lint": False})
    out = _round(leerie, st, tmp_path)
    assert seen["leased"] == [("ci-round", POST)]
    assert seen["measured"] == [("prepare", ["build", "smoke"]),
                                ("r2g1-post", ["build", "smoke"])]
    assert out["read"] == {"lint": "repair r1g1"}
    assert out["broke"] == []
    assert _kept(st) == {"build": (True, "repair r2g1"),
                         "smoke": (True, "repair r2g1"),
                         "lint": (True, "repair r1g1")}
    assert seen["released"] == ["ci-round"]


def test_a_held_red_gate_runs_and_b_star_gets_its_tree(
        leerie, tmp_path, monkeypatch):
    """A gate the record holds red is never read: it runs, with the check
    before it, and B* reruns it in the tree that found it red; the green
    gate after it is read."""
    st = _st(leerie, tmp_path, {"build": True, "smoke": False, "lint": True})
    seen = _boundary(leerie, monkeypatch, tmp_path,
                     {"build": True, "smoke": False, "lint": False})
    out = _round(leerie, st, tmp_path)
    assert seen["measured"] == [("prepare", ["build", "smoke"]),
                                ("r2g1-post", ["build", "smoke"])]
    assert seen["confirmed"] == [(PRE, "ci-round", ["smoke"])]
    assert out["read"] == {"lint": "repair r1g1"}
    assert out["pre_existing"] == ["smoke"]
