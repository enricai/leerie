"""The held-out acceptance gate at several repositories (IMPLEMENTATION §0.5
*Stage 3*, *Held-out sets*): each repository's sets are evaluated bound, in
the evaluation tree of that repository's own run repository at its staging's
commit, and a repair round's commit lands in that repository's staging.

Two real repositories, each with its run repository and staging on the run
branch (`tests/test_post_wave_per_repo.py`'s `ws`). The real gate, the real
evaluation tree; stubbed only the conformer worker, the leaf that runs a
set's files (`_acceptance_run_placed`), and the test-axis and ratchet
measurements the round's checks make."""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout
from tests.test_acceptance_gate import _no_set_audit  # noqa: F401
from tests.test_post_wave_per_repo import ALIASES, ws  # noqa: F401


def _sets(leerie, st, alias: str) -> list[dict]:
    with leerie._bound_repo(alias):
        d = leerie._acceptance_dir(st) / "set-1"
    return [{"index": 1, "repo": alias, "dir": str(d), "valid": True,
             "defect_files": ["t/test_x.py"], "control_files": [],
             "support_files": [],
             "cases": {"t/test_x.py": ["test_x"]}}]


def test_each_repositorys_sets_are_gated_and_repaired_in_it(
        leerie, ws, monkeypatch):
    st = ws
    for a in ALIASES:
        st.data["repos"][a]["acceptance"] = {"sets": _sets(leerie, st, a)}
    st.save()
    evaluated: list[dict] = []
    repaired: list[dict] = []

    async def run_placed(st_, caps, wt, sets, label, *, confirm=True):
        bound = leerie._repo_alias()
        evaluated.append({
            "bound": bound, "tree_of": leerie._tree_alias(Path(wt)),
            "sets_of": [s_["repo"] for s_ in sets],
            "head": run_git_cwd_first_stdout(Path(wt), "rev-parse", "HEAD"),
            "fixed": (Path(wt) / f"fix-{bound}.txt").is_file()})
        # A set passes once its repository's own fix is in the tree it is
        # evaluated in: an evaluation of another repository's tree cannot
        # see it.
        return [{"index": s_["index"],
                 "passed": (Path(wt) / f"fix-{s_['repo']}.txt").is_file(),
                 "failing_files": [] if (Path(wt) / f"fix-{s_['repo']}.txt")
                 .is_file() else ["t/test_x.py"]} for s_ in sets]

    async def conformer(**kw):
        assert kw["schema_key"] == "conformer"
        bound = leerie._repo_alias()
        cwd = Path(kw["cwd"])
        repaired.append({"bound": bound, "cwd": cwd})
        (cwd / f"fix-{bound}.txt").write_text("fixed\n")
        run_git_cwd_first_stdout(cwd, "add", "-A")
        run_git_cwd_first_stdout(cwd, "-c", "user.email=t@t", "-c",
                                 "user.name=t", "commit", "-qm",
                                 f"conformer: fix {bound}")
        return {}

    async def nothing(*a, **k):
        return None

    async def empty(*a, **k):
        return {}

    async def no_merge_checks(*a, **k):
        return {}, []

    async def green_axis(tree, axes, *a, **k):
        return {ax: {"passed": True, "measured": True} for ax in axes}

    monkeypatch.setattr(leerie, "_acceptance_run_placed", run_placed)
    monkeypatch.setattr(leerie, "claude_p", conformer)
    monkeypatch.setattr(leerie, "_conformer_flip_check", nothing)
    monkeypatch.setattr(leerie, "_measure_axes", green_axis)
    monkeypatch.setattr(leerie, "_merge_check_gate", no_merge_checks)
    monkeypatch.setattr(leerie, "_ratchet_test_ids", nothing)
    monkeypatch.setattr(leerie, "_near_rejection", nothing)
    monkeypatch.setattr(leerie, "_ratchet_exec", empty)
    monkeypatch.setattr(leerie, "_delivery_ratchet", empty)
    starts = {a: run_git_cwd_first_stdout(
        leerie._staging_path(st.run_dir, a), "rev-parse", "HEAD")
        for a in ALIASES}

    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), {}, {}))

    # One repair round per repository, in that repository's staging.
    assert [(r["bound"], r["cwd"]) for r in repaired] == [
        (a, leerie._staging_path(st.run_dir, a).resolve()) for a in ALIASES]
    for a in ALIASES:
        staging = leerie._staging_path(st.run_dir, a)
        assert run_git_cwd_first_stdout(
            staging, "log", "-1", "--format=%s") == f"conformer: fix {a}"
        assert run_git_cwd_first_stdout(
            staging, "rev-parse", "HEAD^") == starts[a]
        others = [o for o in ALIASES if o != a]
        assert not any((staging / f"fix-{o}.txt").exists() for o in others)
    # Every evaluation ran bound to the set's repository, in that
    # repository's evaluation tree: before the repair at its start, after
    # it at the repair's commit.
    assert evaluated and all(
        e["tree_of"] == e["bound"] and e["sets_of"] == [e["bound"]]
        for e in evaluated)
    for a in ALIASES:
        mine = [e for e in evaluated if e["bound"] == a]
        head = run_git_cwd_first_stdout(
            leerie._staging_path(st.run_dir, a), "rev-parse", "HEAD")
        assert [(e["head"], e["fixed"]) for e in mine] == [
            (starts[a], False), (head, True)]
        gate = st.data["repos"][a]["acceptance"]["gate"]
        assert [r["passed"] for r in gate["initial"]] == [False]
        assert [r["passed"] for r in gate["final"]] == [True]
        assert gate["final_sha"] == head
    assert "acceptance" not in st.data
