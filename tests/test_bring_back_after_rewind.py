"""A rewind leerie makes after a mid-run bring-back never strands the run's
result (#574; DESIGN §6 *Only a settled tip is brought back*).

The issue's two runs (leerie 0.104.3) were resumes. The container exit before
each resume had brought back the run branch's tip while a delivery re-drive
round was in flight. The resume rolled that round back ("interrupted before it
reached a verdict"), the run finished on a tip that did not descend from the
brought-back commit, and the final bring-back refused it: "the run's branch at
... does not descend from leerie/runs/<id> in your repository — leaving it".
The run's work never reached the user.

The real `_run_phases` delivery stage, with the real `_run_delivery_redrive`,
`_resolve_in_flight_redrive` and `host_bring_back_run_branch` (bash, `jq` as
on the host); only workers (`claude_p`) and the stage's other steps are
stubbed. The process is killed at a save picked by what that save recorded,
never by its index, then the run is brought back, resumed to its end, and
brought back again. Synthetic text.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.test_met_items_refalsified_after_kept_rounds import (
    Replay, _fix_mul, _fix_mul_undo_add)
from tests.test_settled_bring_back import (
    _Args, _bring_back, _resume, needs_jq)


class _Kill(BaseException):
    """A process death: no advisory `except Exception` on the way stops it."""


_STUBBED_STEPS = (
    "phase_execute", "_extract_contract_literals", "_run_pr_review",
    "_run_final_conformance", "_run_delivery_recheck", "_run_acceptance_gate",
    "_refresh_shipping_test_id_diff", "_run_delivery_detection",
    "_acceptance_item_flips", "_run_ci_parity_final",
    "_check_existing_behaviour", "_settle_delivery_verdict",
    "_redecide_final_defects", "_run_shipping_pr_review",
    "_run_delivery_prejudge", "phase_finalize", "_select_active_oauth_token",
    "_apply_set_aside_answers")


def _run_stage(leerie, monkeypatch, st, staging: Path, kill_when=None, *,
               before: bool = False) -> None:
    """The real `_run_phases` from the waves on: the delivery re-drive and its
    resume are real, the stage's other steps return nothing. With
    `kill_when(registry, head)`, the process dies right after the first save
    for which it is true (`registry` read back from disk, `head` staging's);
    with `before`, right before it (`registry` the one that save would
    write), so that save never reaches the disk."""
    def step(name):
        async def f(*a, **k):
            return [] if name == "_run_delivery_prejudge" else None
        return f
    for name in _STUBBED_STEPS:
        monkeypatch.setattr(leerie, name, step(name))
    for name in ("_enforce_and_record_cgroup_containment",
                 "_stop_for_intent_questions", "_warn_site_token_leaks"):
        monkeypatch.setattr(leerie, name, lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_delivery_recheck_due", lambda *a: False)
    real_save = type(st).save

    def save(self):
        if kill_when is not None and before and kill_when(
                dict(self.data.get("unsettled") or {}),
                _git(staging, "rev-parse", "HEAD")):
            raise _Kill
        real_save(self)
        if kill_when is None or before:
            return
        reg = json.loads(Path(self.path).read_text()).get("unsettled") or {}
        if kill_when(reg, _git(staging, "rev-parse", "HEAD")):
            raise _Kill
    monkeypatch.setattr(type(st), "save", save)
    try:
        asyncio.run(leerie._run_phases(_Args(), dict(leerie.DEFAULT_CAPS),
                                       st.run_dir, st, "codebase", "normal",
                                       {}, {}))
    finally:
        monkeypatch.setattr(type(st), "save", real_save)


def _setup(leerie, tmp_path, monkeypatch) -> Replay:
    """The waves are done; the delivery re-drive's first round commits a fix
    that turns a met item's confirmed probe failing, so it is rolled back
    (the run ends unconverged on that round); a later call commits a fix
    that keeps."""
    calls = {"n": 0}

    def edit(staging: Path) -> None:
        calls["n"] += 1
        (_fix_mul_undo_add if calls["n"] == 1 else _fix_mul)(staging)
    r = Replay(leerie, tmp_path, monkeypatch, edit=edit)
    r.st.data.update({"waves": [["s1"]], "completed_waves": 1,
                      "current_phase": "phase 5: conformance",
                      "worker_count": 1})
    r.st.save()
    return r


def _is_ancestor(repo: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b],
                          cwd=repo).returncode == 0


def _round_in_flight(reg: dict, head: str) -> bool:
    """A re-drive round has committed and has no verdict yet."""
    return bool(reg.get("redrive")) and head != reg["redrive"]


def _after_the_rollback():
    """The first save after a round was in flight whose registry no longer
    holds it, while the delivery stage is still open."""
    seen = {"flight": False}

    def when(reg: dict, head: str) -> bool:
        if _round_in_flight(reg, head):
            seen["flight"] = True
            return False
        return seen["flight"] and "redrive" not in reg and "delivery" in reg
    return when


@needs_jq
def test_a_round_in_flight_at_the_exit_is_rewound_and_the_result_delivered(
        leerie, tmp_path, monkeypatch):
    """The issue's sequence. The exit comes while a re-drive round is in
    flight, after its implementer committed and before the save that would
    record that commit (#703). The round is already a continuation a stop
    cut off again (`resumes`, #1174), so the resume rolls it back rather
    than continue it: the run branch is rewritten below the tip the
    container left. The mid-run
    bring-back published the round's start, not the round, and the final
    bring-back delivers the run's final tip: rc 0, no "does not descend"."""
    r = _setup(leerie, tmp_path, monkeypatch)
    st, staging, user = r.st, r.staging, Path(r.st.repo_root)
    integrated = _git(staging, "rev-parse", "HEAD")
    with pytest.raises(_Kill):
        _run_stage(leerie, monkeypatch, st, staging,
                   kill_when=_round_in_flight, before=True)
    assert "verdict" not in json.loads(Path(st.path).read_text())[
        "delivery_redrive"]["in_flight"]
    left = _git(staging, "rev-parse", "HEAD")
    assert left != integrated
    reg = json.loads(Path(st.path).read_text())["unsettled"]
    assert reg == {"delivery": integrated, "redrive": integrated}
    left_state = json.loads(Path(st.path).read_text())
    left_state["delivery_redrive"]["in_flight"]["resumes"] = 1
    Path(st.path).write_text(json.dumps(left_state))

    # The container exits: the mid-run bring-back.
    mid_rc, published, mid_err = _bring_back(st.run_dir, user)

    # The resume rolls the round back and the run finishes.
    st2 = _resume(leerie, st)
    _run_stage(leerie, monkeypatch, st2, staging)
    final = _git(staging, "rev-parse", "HEAD")
    assert "unsettled" not in json.loads(Path(st2.path).read_text())
    # The rewrite happened: the tip the container left is gone from the run.
    assert not _is_ancestor(staging, left, final)

    # The issue's symptom first: the final bring-back delivers.
    rc, ref, err = _bring_back(st2.run_dir, user)
    assert "does not descend" not in err, err
    assert (rc, ref) == (0, final), err
    assert json.loads((st2.run_dir / "run.json").read_text())[
        "brought_back_sha"] == final
    # Because the mid-run bring-back published the round's start, never the
    # round: rc 2, its commit held back.
    assert (mid_rc, published) == (2, integrated), mid_err
    assert "no verdict yet" in mid_err
    assert _is_ancestor(staging, published, final)
    st2.release_lock()


@needs_jq
def test_a_round_on_record_at_the_exit_is_finished_and_the_result_delivered(
        leerie, tmp_path, monkeypatch):
    """The exit comes once the round's commit is on record: the resume
    finishes that round from its record rather than rewinding it (#703), so
    the tip the container left stays in the run. The mid-run bring-back
    still published the round's start, and the final bring-back delivers
    the run's final tip."""
    r = _setup(leerie, tmp_path, monkeypatch)
    st, staging, user = r.st, r.staging, Path(r.st.repo_root)
    integrated = _git(staging, "rev-parse", "HEAD")
    with pytest.raises(_Kill):
        _run_stage(leerie, monkeypatch, st, staging,
                   kill_when=_round_in_flight)
    left = _git(staging, "rev-parse", "HEAD")
    assert left != integrated
    flight = json.loads(Path(st.path).read_text())["delivery_redrive"][
        "in_flight"]
    assert flight["verdict"]["drive_sha"] == left
    mid_rc, published, mid_err = _bring_back(st.run_dir, user)

    st2 = _resume(leerie, st)
    _run_stage(leerie, monkeypatch, st2, staging)
    final = _git(staging, "rev-parse", "HEAD")
    assert "unsettled" not in json.loads(Path(st2.path).read_text())
    rec = st2.data["delivery_redrive"]
    g = next(g for x in rec["rounds"] for g in x["groups"]
             if g.get("pre_sha") == flight["pre_sha"]
             and g.get("post_sha") == left)
    assert "worse" in g      # its verdict ran, on the commit on record
    assert not [x for x in st2.data.get("round_rollbacks") or []
                if x.get("reason") == "interrupted before it reached a verdict"]

    rc, ref, err = _bring_back(st2.run_dir, user)
    assert "does not descend" not in err, err
    assert (rc, ref) == (0, final), err
    assert (mid_rc, published) == (2, integrated), mid_err
    assert _is_ancestor(staging, published, final)
    st2.release_lock()


@needs_jq
def test_an_exit_after_the_rollback_still_delivers(leerie, tmp_path,
                                                   monkeypatch):
    """The exit comes after the round was rolled back, with the delivery
    stage still open: what is published is the stage's start, kept by the
    resumed run, and the final bring-back delivers its tip."""
    r = _setup(leerie, tmp_path, monkeypatch)
    st, staging, user = r.st, r.staging, Path(r.st.repo_root)
    integrated = _git(staging, "rev-parse", "HEAD")
    with pytest.raises(_Kill):
        _run_stage(leerie, monkeypatch, st, staging,
                   kill_when=_after_the_rollback())
    assert json.loads(Path(st.path).read_text())["unsettled"] == {
        "delivery": integrated}
    _mid_rc, published, mid_err = _bring_back(st.run_dir, user)

    st2 = _resume(leerie, st)
    _run_stage(leerie, monkeypatch, st2, staging)
    final = _git(staging, "rev-parse", "HEAD")
    rc, ref, err = _bring_back(st2.run_dir, user)
    assert "does not descend" not in err, err
    assert (rc, ref) == (0, final), err
    assert published == integrated, mid_err
    assert _is_ancestor(staging, published, final)
    st2.release_lock()


@needs_jq
def test_an_uninterrupted_run_delivers_its_tip(leerie, tmp_path, monkeypatch):
    """Control: no exit mid-run. The round is rolled back in the same
    process, and the one bring-back delivers the final tip."""
    r = _setup(leerie, tmp_path, monkeypatch)
    _run_stage(leerie, monkeypatch, r.st, r.staging)
    final = _git(r.staging, "rev-parse", "HEAD")
    assert "unsettled" not in json.loads(Path(r.st.path).read_text())
    rc, ref, err = _bring_back(r.st.run_dir, Path(r.st.repo_root))
    assert (rc, ref) == (0, final), err
    r.st.release_lock()
