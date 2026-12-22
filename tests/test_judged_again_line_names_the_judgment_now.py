"""A line that announces a judgment made again names what it judges now, then
the judgment it replaces (DESIGN §9; #1447).

Measured on one run: the final conformance's re-decision logged "its verdict
is of tree <stale>, the run branch ships <now>" — the stale verdict's tree
first — and the review of the tree that ships logged "moved from <the first
review's head>" at every repeat, so a healthy, bounded sequence of
re-decisions read as one chase of a single tree.

Replay on real git and a real run repository: the first review, the final
pass, then two consecutive re-decisions (tree A, then tree B), each with its
review of the tree that ships. Stubbed: `claude_p` only. Then two consecutive
re-measures of the held-out gate, the measurement itself stubbed, and the
delivery detection's run on a moved HEAD, stopped right after its line.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.conftest import run_git_out as _git
from tests.test_judgment_kept_per_tree import _a_then_b_crashed
from tests.test_met_items_refalsified_after_kept_rounds import (  # noqa: F401
    EFFORTS, MODELS, Replay, _fix_mul, _quiet_host)
from tests.test_run_final_conformance import env  # noqa: F401


def _logged(leerie, monkeypatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda m, *a, **k: lines.append(m))
    return lines


def test_each_redecision_names_its_tree_first_and_the_one_it_replaces(
        env, monkeypatch):  # noqa: F811
    leerie, st = env["leerie"], env["st"]
    lines = _logged(leerie, monkeypatch)
    first_head = None
    orig = leerie._run_pr_review

    async def first_review(*a, **k):
        nonlocal first_head
        rec = await orig(*a, **k)
        first_head = rec["head"]
        return rec
    monkeypatch.setattr(leerie, "_run_pr_review", first_review)
    a, tree_a, *_ = _a_then_b_crashed(env, monkeypatch)
    b, tree_b = leerie._shipping_commit(st), leerie._shipping_tree(st)
    tree_final = st.data["conformance"]["_final"]["tree_sha"]
    assert len({first_head, a, b}) == 3
    assert len({tree_final, tree_a, tree_b}) == 3

    reviews = [m for m in lines if "whole-PR review made again" in m]
    decided = [m for m in lines
               if "final conformance of the tree that ships decided again"
               in m]
    # Each review line: the commit reviewed now, then the review it replaces
    # — the first review's for A, A's (never the first's again) for B.
    assert reviews == [
        f"phase 5: whole-PR review made again on {a[:12]} — replacing the "
        f"one of {first_head[:12]}: the run branch moved since that review "
        "(DESIGN §9)",
        f"phase 5: whole-PR review made again on {b[:12]} — replacing the "
        f"one of {a[:12]}: the run branch moved since that review "
        "(DESIGN §9)"]
    # Each re-decision line: the tree decided now first, the replaced
    # verdict's tree as context.
    assert decided == [
        "phase 5: final conformance of the tree that ships decided again on "
        f"{tree_a[:12]} — replacing the one of {tree_final[:12]}: the run "
        "branch moved (DESIGN §9)",
        "phase 5: final conformance of the tree that ships decided again on "
        f"{tree_b[:12]} — replacing the one of {tree_a[:12]}: the run "
        "branch moved (DESIGN §9)"]


def test_each_heldout_remeasure_names_its_commit_first(leerie, monkeypatch):
    lines = _logged(leerie, monkeypatch)
    w, x, y, z = "0" * 40, "1" * 40, "2" * 40, "3" * 40
    # No verdict recorded yet: the line says so, never "of another commit".
    st = SimpleNamespace(data={"acceptance": {
        "sets": [{"index": 1}], "gate": {}}})

    async def remeasure(st_, caps, tree, sets, sha, label, only=None):
        st_.data["acceptance"]["gate"]["final_sha"] = sha
    monkeypatch.setattr(leerie, "_acceptance_remeasure_final", remeasure)
    for sha in (x, y, z):
        assert asyncio.run(leerie._acceptance_final_cover(
            st, {}, "/nonexistent", sha, "redrive-final")) is True
        st.data["acceptance"]["gate"]["final"] = [{"index": 1, "passed": True}]
    assert lines == [
        f"phase 5: acceptance gate measured again on {x[:12]} — replacing "
        "the one of (none): no verdict is recorded (DESIGN §9)",
        f"phase 5: acceptance gate measured again on {y[:12]} — replacing "
        f"the one of {x[:12]}: the recorded verdict is of another commit "
        "(DESIGN §9)",
        f"phase 5: acceptance gate measured again on {z[:12]} — replacing "
        f"the one of {y[:12]}: the recorded verdict is of another commit "
        "(DESIGN §9)"]


class _Stop(Exception):
    pass


def test_detection_on_a_moved_head_names_the_head_first(
        leerie, tmp_path, monkeypatch):
    """The delivery verdict is of `head`; staging's HEAD moved: detection's
    line names the HEAD it judges now, then the dropped verdict's commit."""
    r = Replay(leerie, tmp_path, monkeypatch, edit=_fix_mul)
    (r.staging / "x.txt").write_text("x\n")
    _git(r.staging, "add", "-A")
    _git(r.staging, "commit", "-qm", "moved")
    now = _git(r.staging, "rev-parse", "HEAD")
    assert now != r.head
    lines = _logged(leerie, monkeypatch)

    def stop(*a, **k):
        raise _Stop
    # The first call after the line: the drive ends there.
    monkeypatch.setattr(leerie, "_delivery_norm_item", stop)
    with pytest.raises(_Stop):
        asyncio.run(leerie._run_delivery_detection(
            r.st.run_dir, r.st, r.caps, MODELS, EFFORTS))
    assert lines[-1] == (
        f"phase 5: delivery detection run again on staging's HEAD "
        f"{now[:12]} — replacing the one of {r.head[:12]}: the recorded "
        "verdict is of another commit and is dropped (DESIGN §9)")
