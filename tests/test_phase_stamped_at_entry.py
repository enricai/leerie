"""A phase stamps `current_phase` once, at its entry, before any path through
it does work — a resume path included (DESIGN §6 *Resumable planning*, "Why
the resume cursor is the presence of an output key"; #923).

Before the fix, three phase-5 functions stamped part-way through: the
held-out acceptance gate's resume re-measure (a final verdict of another
commit) returned before its stamp, delivery detection re-read items on its
guard paths before its stamp, and the delivery re-drive resolved an
interrupted round before its stamp. Each test drives the real phase function
on a real git staging tree, with the run left at phase 4's stamp, and reads
`state.json` — what `status`, `list` and dashboards read — at the moment the
phase's first work runs.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_acceptance_gate import (  # noqa: F401  (fixtures by name)
    EFFORTS, MODELS, _caps, _clear_deps_memo, _git, _make_sets, _repo,
    _script_axes, _st, _staging)

PHASE_4 = "phase 4-5: implementing"


class _Stop(BaseException):
    """Ends the phase once its first work has been observed."""


def _on_disk_phase(st) -> str | None:
    return json.loads((st.run_dir / "state.json").read_text()).get(
        "current_phase")


def _setup(leerie, tmp_path, **data):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, **data)
    staging = _staging(st, repo)
    st.data["current_phase"] = PHASE_4
    st.save()
    return st, staging


def test_the_acceptance_gate_resume_remeasure_is_stamped_as_the_gate(
        leerie, tmp_path, monkeypatch):
    """A finished gate whose verdict is of another commit measures its sets
    on staging's HEAD (`_acceptance_final_cover`, "gate-final-resume"): the
    run reads as in the acceptance gate while it does."""
    st, staging = _setup(leerie, tmp_path, working_branch="main")
    sets = _make_sets(leerie, st, 2)
    st.data["acceptance"] = {
        "sets": sets,
        "gate": {"rounds": [], "final_sha": "0" * 40,
                 "final": [{"index": s["index"], "passed": True}
                           for s in sets]}}
    st.save()

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)

    seen: list[tuple[str, str | None, str | None]] = []
    real = leerie._evaluate_acceptance_sets

    async def evaluate(st_, caps, tree, sets_, label, **kw):
        seen.append((label, st_.data.get("current_phase"),
                     _on_disk_phase(st_)))
        return await real(st_, caps, tree, sets_, label, **kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)

    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))

    assert [label for label, _, _ in seen] == ["gate-final-resume"]
    assert seen[0][1:] == ("phase 5: acceptance gate",
                           "phase 5: acceptance gate")
    # The re-measure did run on HEAD: the verdict now names it.
    head = _git(staging, "rev-parse", "HEAD")
    assert st.data["acceptance"]["gate"]["final_sha"] == head


def test_delivery_detection_rereading_items_on_a_guard_path_is_stamped(
        leerie, tmp_path, monkeypatch):
    """Detection with no base to diff against still re-reads the verdict's
    items on staging's HEAD (`_restamp_verdict_on_head` →
    `_redrive_recheck_items`, the judge): stamped as detection."""
    st, staging = _setup(leerie, tmp_path)
    st.data["required_items"] = [{"item": "add adds", "parts": ["add adds"]}]
    st.data["delivery_gate"] = {
        "unmet_final": [{"item_index": 0, "by": ["judge"]}],
        "final_sha": "0" * 40}
    st.save()
    assert not leerie._diff_base(st)

    seen: list[tuple[str | None, str | None]] = []

    async def recheck(leerie_dir, st_, caps, models, efforts, tree, idx):
        seen.append((st_.data.get("current_phase"), _on_disk_phase(st_)))
        raise _Stop()
    monkeypatch.setattr(leerie, "_redrive_recheck_items", recheck)

    with pytest.raises(_Stop):
        asyncio.run(leerie._run_delivery_detection(
            st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))

    assert seen == [("phase 5: delivery detection",
                     "phase 5: delivery detection")]


def test_the_redrive_resolving_an_interrupted_round_is_stamped(
        leerie, tmp_path, monkeypatch):
    """The re-drive's first work is settling a round a crash interrupted
    (`_resolve_in_flight_redrive`): stamped as the re-drive."""
    st, staging = _setup(leerie, tmp_path, working_branch="main")

    seen: list[tuple[str | None, str | None]] = []

    async def resolve(leerie_dir, st_, caps, models, efforts, staging_):
        seen.append((st_.data.get("current_phase"), _on_disk_phase(st_)))
        raise _Stop()
    monkeypatch.setattr(leerie, "_resolve_in_flight_redrive", resolve)

    with pytest.raises(_Stop):
        asyncio.run(leerie._run_delivery_redrive(
            st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))

    assert seen == [("phase 5: delivery re-drive",
                     "phase 5: delivery re-drive")]
