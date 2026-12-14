"""The conflicted area's tests run on each side of a merge and on the home
side's overlay, each in a tree of the run's measurement pool at that side's
commit (DESIGN §6 *Conflict resolution is behavioral*; §8 *Leerie's
measurement trees are keyed by what they hold, not by who asks*; #1200).

Real git, the run's own repository and measurement pool, the real
`_integration_test_failures`, `_integration_tree`, `_measurement_tree_at`
and `_overlay_other_side`. Only the test run itself is stood in for: it
reads the tree it is handed, so what a side "fails" is what that side's
files hold, and every tree it ran in is recorded.

The merge: the integrated side adds `tests/test_new.py`; the incoming side
changes `mod.py` (marker INCOMING), which the new test cannot live with; the
repair on HEAD breaks `mod.py` (marker BROKEN), which `tests/test_m.py`
catches. So `t_stale` is the other side's deliberate change (update the
test) and `t_code` the merge's own breakage (fix the code)."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from test_committed_view import _pool  # noqa: E402
from test_shipping_tree_is_committed import _git, _repo  # noqa: E402

SID = "s1"
STALE = "tests/test_new.py::t_stale"
CODE = "tests/test_m.py::t_code"
NEW_TEST = "import mod\n\ndef t_stale():\n    assert not hasattr(mod, 'INCOMING')\n"


def _merge(leerie, tmp_path, monkeypatch) -> dict:
    run = _repo(leerie, tmp_path, monkeypatch)
    st, staging = run["st"], run["staging"]
    branch = f"leerie/runs/{st.run_id}"
    _git(staging, "checkout", "-qb", "incoming")
    (staging / "mod.py").write_text("X = 2\nINCOMING = 1\n")
    _git(staging, "commit", "-qam", "incoming")
    p2 = _git(staging, "rev-parse", "HEAD")
    _git(staging, "checkout", "-q", branch)
    (staging / "tests" / "test_new.py").write_text(NEW_TEST)
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "integrated")
    p1 = _git(staging, "rev-parse", "HEAD")
    _git(staging, "merge", "-q", "--no-ff", "-m", "leerie: integrate s1",
         "incoming")
    merge = _git(staging, "rev-parse", "HEAD")
    (staging / "mod.py").write_text("X = 2\nINCOMING = 1\nBROKEN = 1\n")
    _git(staging, "commit", "-qam", "repair")
    return {**run, "p1": p1, "p2": p2, "merge": merge}


def _stub_runner(leerie, monkeypatch) -> list[dict]:
    """The test run, reading the tree it is handed: `t_stale` fails where
    `mod.py` is the incoming side's and `tests/test_new.py` is there,
    `t_code` where `mod.py` is broken. Records each run's tree."""
    runs: list[dict] = []

    async def capture(tree, cmd, st, caps, *, label, log_path, timeout,
                      serial=False, files=None, **_):
        t = Path(tree)
        mod = (t / "mod.py").read_text()
        test_new = t / "tests" / "test_new.py"
        runs.append({"label": label, "tree": str(t),
                     "head": _git(t, "rev-parse", "HEAD"), "mod": mod,
                     "test_new": test_new.read_text()
                     if test_new.is_file() else None,
                     "files": sorted(files or [])})
        ids = set()
        if "INCOMING" in mod and test_new.is_file():
            ids.add(STALE)
        if "BROKEN" in mod:
            ids.add(CODE)
        ids &= {i for i in (STALE, CODE)
                if i.split("::")[0] in (files or [])}
        return {"ids": sorted(ids),
                "files": {i: i.split("::")[0] for i in ids}, "kind": "junit"}

    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    monkeypatch.setattr(leerie, "resolve_blt",
                        lambda root: {"test": "pytest"})
    monkeypatch.setattr(leerie, "_acceptance_cmd",
                        lambda st_, files, tree=None, placed=None:
                        "pytest " + " ".join(files))
    return runs


def _failures(leerie, m, cache=None) -> dict:
    caps = dict(m["caps"], confirm_pairs=1)
    return asyncio.run(leerie._integration_test_failures(
        m["st"], SID, m["staging"], m["p1"], m["p2"], m["merge"], caps,
        log_path=m["run_dir"] / "logs" / "integ.log",
        parent_cache={} if cache is None else cache))


def test_each_side_and_the_overlay_are_measured_at_their_own_commit(
        leerie, tmp_path, monkeypatch):
    m = _merge(leerie, tmp_path, monkeypatch)
    runs = _stub_runner(leerie, monkeypatch)
    out = _failures(leerie, m)

    assert out["scope"] == ["tests/test_m.py", "tests/test_new.py"]
    # Routing follows the files: the incoming side's deliberate change broke
    # the integrated side's new test (stale: update the test); the repair's
    # own breakage is the code's.
    assert out["stale_by_other_side"] == [
        {"test_id": STALE, "home_side": "integrated",
         "other_side": "incoming"}]
    assert out["test_failure"] == [CODE]

    staging = str(m["staging"])
    by = {}
    for r in runs:
        by.setdefault(r["label"], []).append(r)
    # Each parent ran in a pool tree (never staging) at its own commit.
    for side, sha in (("integrated", m["p1"]), ("incoming", m["p2"])):
        got = by[f"integ-{SID}-{side}"]
        assert len(got) == 1
        assert got[0]["tree"] != staging and got[0]["head"] == sha, got
    assert by[f"integ-{SID}-integrated"][0]["mod"] == "X = 2\n"
    assert by[f"integ-{SID}-incoming"][0]["mod"] == "X = 2\nINCOMING = 1\n"
    assert by[f"integ-{SID}-incoming"][0]["test_new"] is None
    # The overlay: the home side (integrated, at p1) with the other side's
    # production file applied and its own test file as the home side has it.
    ov = by[f"integ-{SID}-overlay"]
    assert ov and all(r["head"] == m["p1"] for r in ov), ov
    assert all(r["tree"] != staging for r in ov)
    assert all(r["mod"] == "X = 2\nINCOMING = 1\n" for r in ov), ov
    assert all(r["test_new"] == NEW_TEST for r in ov), ov
    # HEAD's runs read staging itself.
    assert all(r["tree"] == staging
               for r in by[f"integ-{SID}-head"]
               + by[f"integ-{SID}-confirm-head"])
    # Every pool tree taken is given back.
    pool = [(e["path"], e["lessees"]) for e in _pool(leerie, m["st"])]
    assert pool and all(n == 0 for _p, n in pool), pool


def test_a_side_whose_tree_cannot_be_made_is_given_back_and_no_verdict(
        leerie, tmp_path, monkeypatch):
    m = _merge(leerie, tmp_path, monkeypatch)
    _stub_runner(leerie, monkeypatch)
    real = leerie._measurement_tree_at
    taken: list[dict] = []

    async def fail_once(st, sha, *, clone=False):
        e, add = await real(st, sha, clone=clone)
        if not taken:
            taken.append(e)
            return e, subprocess.CompletedProcess(
                ["git"], 128, "", "fatal: worktree add refused")
        return e, add
    monkeypatch.setattr(leerie, "_measurement_tree_at", fail_once)
    held: list[dict] = []
    got = asyncio.run(leerie._integration_tree(
        m["st"], SID, "integrated", m["p1"], m["caps"],
        m["run_dir"] / "logs" / "integ.log", held))
    assert got is None
    assert held == []
    assert taken and taken[0]["lessees"] == 0

    # Through the gate: the parent with no tree is recorded as no verdict
    # and no file, so nothing it ran rules a candidate out.
    taken.clear()
    cache: dict = {}
    out = _failures(leerie, m, cache)
    key = (m["p1"], ("tests/test_m.py", "tests/test_new.py"))
    assert cache[key] == (None, set())
    assert out["scope"] == ["tests/test_m.py", "tests/test_new.py"]
    pool = [(e["path"], e["lessees"]) for e in _pool(leerie, m["st"])]
    assert all(n == 0 for _p, n in pool), pool
