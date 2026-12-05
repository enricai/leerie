"""Only a settled tip is brought back (DESIGN §6 *Only a settled tip is
brought back*; #507).

The bring-back after a container exit used to publish the run branch's tip
as the container left it. A re-drive round that had committed and not yet
reached a verdict was published; the resume rolled it back, the run finished
on a tip that does not descend from it, and the fast-forward rule refused the
real result (rc 2), leaving the user's ref on the rejected round.

Real git, the real `host_bring_back_run_branch` (bash, `jq` as on the host),
the real orchestrator steps; only workers (`claude_p`) and what the existing
harnesses stub are stubbed. Synthetic text.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import ast
import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, REPO_ROOT
from tests.conftest import run_git_out as _git

HOST_FINALIZE_SH = REPO_ROOT / "scripts" / "host-finalize.sh"
ORCH = REPO_ROOT / "orchestrator" / "leerie.py"

needs_jq = pytest.mark.skipif(
    not HAS_JQ, reason="host-only script: needs real `jq`, which the launcher "
    "guarantees on the host and the leerie image deliberately omits")


class _Crash(BaseException):
    """A process death: no advisory `except Exception` on the way stops it."""


def _branch(run_id: str) -> str:
    return f"leerie/runs/{run_id}"


def _write_run_json(run_dir: Path, run_id: str) -> None:
    p = run_dir / "run.json"
    if not p.exists():
        p.write_text(json.dumps({"run_id": run_id,
                                 "branch": _branch(run_id)}))


def _bring_back(run_dir: Path, user: Path) -> tuple[int, str, str]:
    """The real bring-back of `run_dir` into `user`: (rc, the user's ref
    after it, stderr)."""
    run_id = run_dir.name
    _write_run_json(run_dir, run_id)
    r = subprocess.run(
        ["bash", "-c",
         'set -euo pipefail; . "$1"; host_bring_back_run_branch "$2"',
         "_", str(HOST_FINALIZE_SH), str(run_dir)],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(run_dir),
             "USER_REPO": str(user)},
        capture_output=True, text=True)
    ref = _git(user, "rev-parse", "--verify", "-q",
               f"refs/heads/{_branch(run_id)}", check=False)
    return r.returncode, ref, r.stderr


def _write_state(run_dir: Path, data: "dict | str") -> None:
    """A run's state.json as a run that made its repository leaves it: it
    records the repository's name (`run_repo`), by which the host finds it
    (DESIGN §6 *The workspace*). A string is written as it is."""
    if isinstance(data, dict):
        data = json.dumps({**data,
                           "run_repo": leerie._run_repo_path(run_dir).name})
    (run_dir / "state.json").write_text(data)


def _settled(run_dir: Path, tip: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", '. "$1"; _host_settled_tip "$2" "$3" "$4"', "_",
         str(HOST_FINALIZE_SH), str(leerie._run_repo_path(run_dir)),
         str(run_dir / "state.json"), tip],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin"},
        capture_output=True, text=True)


def _disk(st) -> dict:
    return json.loads(Path(st.path).read_text())


def _resume(leerie, st):
    """A new process: the state read back from disk under a fresh lock."""
    st.release_lock()
    st2 = leerie.State(Path(st.run_dir).parent.parent, st.run_id,
                       repo_root=st.repo_root)
    assert st2.load()
    return st2


# --- 1, 4: the interrupted re-drive round, both recorded shapes -------------

def _replay(leerie, tmp_path, monkeypatch, edits):
    from tests.test_met_items_refalsified_after_kept_rounds import Replay
    return Replay(leerie, tmp_path, monkeypatch, edit=edits)


def _commit_then_die(staging: Path) -> None:
    """The implementer commits, and the host stops before the round's
    verdict (a reboot, a full disk)."""
    (staging / "half.txt").write_text("half-done\n")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "re-drive: half-done")
    raise _Crash("the host stopped mid-round")


@needs_jq
@pytest.mark.parametrize("shape", ["descendant", "sibling"])
def test_an_interrupted_redrive_round_is_never_the_users_ref(
        leerie, tmp_path, monkeypatch, shape):
    """(a) descendant: the run's real result is the round's start, and the
    rolled-back commit descends from it. (b) sibling: a later round commits
    the result on that start. Either way the user's ref is never the
    rolled-back commit and ends at the run's final tip, rc 0; the delivery
    gate's `final_sha` is never the discarded commit."""
    from tests.test_met_items_refalsified_after_kept_rounds import (
        EFFORTS, MODELS, _fix_mul)
    edits = [_commit_then_die] + ([_fix_mul] if shape == "sibling" else [])
    r = _replay(leerie, tmp_path, monkeypatch, edits)
    st, staging, user = r.st, r.staging, Path(r.st.repo_root)
    head = _git(staging, "rev-parse", "HEAD")
    with pytest.raises(_Crash):
        r.run()
    rolled = _git(staging, "rev-parse", "HEAD")
    assert rolled != head
    assert _disk(st)["delivery_redrive"]["in_flight"]["pre_sha"] == head
    assert _disk(st)["unsettled"] == {"redrive": head}

    # The container exits: the bring-back.
    rc, ref, err = _bring_back(st.run_dir, user)
    assert ref == head, err
    assert ref != rolled
    assert rc == 2, err          # the round's commit is in no ref of yours
    assert "no verdict yet" in err

    # Resume: the round is rolled back, and the run finishes.
    st2 = _resume(leerie, st)
    assert asyncio.run(leerie._resolve_in_flight_redrive(
        st2.run_dir, st2, {}, {}, {}, staging))
    assert _git(staging, "rev-parse", "HEAD") == head
    assert "unsettled" not in _disk(st2)
    if shape == "sibling":
        asyncio.run(leerie._run_delivery_redrive(
            st2.run_dir, st2, r.caps, MODELS, EFFORTS))
    final = _git(staging, "rev-parse", "HEAD")
    if shape == "sibling":
        assert final != head
        assert subprocess.run(
            ["git", "merge-base", "--is-ancestor", rolled, final],
            cwd=staging).returncode == 1          # a sibling, not a parent
    else:
        assert final == head
    # The delivery gate's recorded verdict is never of the discarded commit.
    assert (st2.data.get("delivery_gate") or {}).get("final_sha") != rolled
    assert "unsettled" not in _disk(st2)

    rc, ref, err = _bring_back(st2.run_dir, user)
    assert (rc, ref) == (0, final), err
    assert json.loads((st2.run_dir / "run.json").read_text())[
        "brought_back_sha"] == final
    st2.release_lock()


@needs_jq
def test_an_uninterrupted_redrive_brings_back_its_tip(leerie, tmp_path,
                                                      monkeypatch):
    """2: no interruption, nothing recorded at the end: the tip, rc 0."""
    from tests.test_met_items_refalsified_after_kept_rounds import _fix_mul
    r = _replay(leerie, tmp_path, monkeypatch, [_fix_mul])
    r.run()
    tip = _git(r.staging, "rev-parse", "HEAD")
    assert tip != r.head
    assert "unsettled" not in _disk(r.st)
    rc, ref, err = _bring_back(r.st.run_dir, Path(r.st.repo_root))
    assert (rc, ref) == (0, tip), err
    assert json.loads((r.st.run_dir / "run.json").read_text())[
        "brought_back_sha"] == tip
    r.st.release_lock()


# --- 3, 1: the waves: a sweep of kills inside the real integrate_wave --------

def _wave_setup(leerie, tmp_path, monkeypatch):
    from tests.test_resume_unintegrated_complete import _patch, _setup
    repo, root, st = _setup(leerie, tmp_path, monkeypatch)
    _patch(leerie, monkeypatch, repo, st.run_dir)
    return repo, root, st


def _wave_run(leerie, st, crash_at: int | None) -> int:
    """One `phase_execute`; the saves inside `integrate_wave` are counted
    and, with `crash_at`, the process dies right after that one. Returns
    how many such saves there were."""
    real_save = type(st).save
    real_integrate = leerie.integrate_wave
    seen = {"n": 0, "on": False}

    def save(self):
        real_save(self)
        if not seen["on"]:
            return
        seen["n"] += 1
        if crash_at is not None and seen["n"] == crash_at:
            raise _Crash(f"killed after save {crash_at}")

    async def integrate(*a, **k):
        seen["on"] = True
        try:
            return await real_integrate(*a, **k)
        finally:
            seen["on"] = False

    st.save = save.__get__(st)
    try:
        leerie.integrate_wave = integrate
        asyncio.run(leerie.phase_execute(
            st.run_dir, st, dict(leerie.DEFAULT_CAPS), {}, {}))
    finally:
        leerie.integrate_wave = real_integrate
        st.save = real_save.__get__(st)
    return seen["n"]


@needs_jq
def test_a_kill_anywhere_in_a_wave_publishes_only_what_stays(
        leerie, tmp_path, monkeypatch):
    """A kill after every save the real `integrate_wave` makes: what the
    bring-back publishes is always kept by the resumed run (the final tip
    descends from it, and the last bring-back is a fast-forward, rc 0); and
    a kill with no merge in flight publishes the tip itself (3)."""
    repo, root, st = _wave_setup(leerie, tmp_path / "probe", monkeypatch)
    total = _wave_run(leerie, st, None)
    st.release_lock()
    assert total >= 4, total
    tips_published = 0
    for k in range(1, total + 1):
        repo, root, st = _wave_setup(leerie, tmp_path / f"k{k}", monkeypatch)
        user = root.parent
        with pytest.raises(_Crash):
            _wave_run(leerie, st, k)
        raw = _git(repo, "rev-parse", f"refs/heads/{_branch(st.run_id)}")
        pending = _disk(st).get("unsettled") or {}
        rc, ref, err = _bring_back(st.run_dir, user)
        if not pending:
            # Nothing in flight: the tip itself, as before.
            assert (rc, ref) == (0, raw), (k, err)
            tips_published += 1
        else:
            assert ref == _git(repo, "merge-base", "--octopus", raw,
                               *pending.values()), (k, pending, err)
        st2 = _resume(leerie, st)
        _wave_run(leerie, st2, None)
        assert st2.data["completed_waves"] == 1
        assert "unsettled" not in _disk(st2), k
        final = _git(repo, "rev-parse", f"refs/heads/{_branch(st.run_id)}")
        assert subprocess.run(["git", "merge-base", "--is-ancestor", ref,
                               final], cwd=repo).returncode == 0, k
        rc, ref, err = _bring_back(st2.run_dir, user)
        assert (rc, ref) == (0, final), (k, err)
        st2.release_lock()
    # The sweep reaches kills with nothing in flight, not only held ones.
    assert 0 < tips_published < total


# --- the integration gate: a kill after every save ---------------------------

def _gate_drive(leerie, tmp_path, monkeypatch, verdicts, caps_over, crash_at):
    from tests import test_integration_repair_loop as loop
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    saves: list[dict] = []
    real_save = type(st).save

    def save(self):
        real_save(self)
        saves.append(json.loads(Path(self.path).read_text()))
        if crash_at is not None and len(saves) == crash_at:
            raise _Crash(f"killed after save {crash_at}")
    monkeypatch.setattr(type(st), "save", save)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(caps_over)
    try:
        res = loop._run(leerie, st, staging, monkeypatch,
                        loop._Workers(staging, verdicts), caps=caps)
    except _Crash:
        res = "crashed"
    finally:
        monkeypatch.setattr(type(st), "save", real_save)
    return st, staging, p1, merge, saves, res


def _host_copy(st, staging: Path, user: Path) -> Path:
    """The run directory as the host sees it: its state and a run
    repository holding staging's branch (a `repo/` inside the live run
    directory would become the repository the gate itself reads)."""
    run_dir = user.parent / "host" / st.run_id
    if run_dir.exists():
        subprocess.run(["rm", "-rf", "--", str(run_dir)], check=True)
    run_dir.mkdir(parents=True)
    _write_state(run_dir, json.loads(Path(st.path).read_text()))
    subprocess.run(["git", "clone", "-q", "--bare", str(staging),
                    str(leerie._run_repo_path(run_dir))], check=True, capture_output=True)
    return run_dir


def _user(tmp_path: Path) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    return user


def _gate_scenarios():
    from tests import test_integration_repair_loop as loop
    conflict = dict(loop.DEFECT, kind="intent_conflict")
    return {
        "intent_conflict": ([[conflict]], {}),
        "no_round_left": ([[loop.DEFECT]], {"integration_repair_rounds": 0}),
        "repair_then_back_out": ([[loop.DEFECT], [loop.DEFECT]],
                                 {"integration_repair_rounds": 1}),
    }


@needs_jq
@pytest.mark.parametrize("name", ["intent_conflict", "no_round_left",
                                  "repair_then_back_out"])
def test_a_rejected_merge_is_never_published(leerie, tmp_path_factory,
                                             monkeypatch, name):
    """Every rejection shape ends backed out. A kill after any of the
    gate's saves, then the real bring-back: the user's ref is never the
    merge (or a repair on it), only its first parent."""
    verdicts, caps = _gate_scenarios()[name]
    *_, saves, res = _gate_drive(leerie, tmp_path_factory.mktemp("n"),
                                 monkeypatch, verdicts, caps, None)
    assert res is False
    assert len(saves) >= 2
    for k in range(1, len(saves) + 1):
        tp = tmp_path_factory.mktemp(f"k{k}")
        st, staging, p1, merge, _s, _r = _gate_drive(
            leerie, tp, monkeypatch, verdicts, caps, k)
        user = _user(tp)
        rc, ref, err = _bring_back(_host_copy(st, staging, user), user)
        assert ref == p1, (name, k, err, _disk(st).get("unsettled"))


@needs_jq
def test_an_accepted_merge_is_published(leerie, tmp_path, monkeypatch):
    st, staging, p1, merge, saves, res = _gate_drive(
        leerie, tmp_path, monkeypatch, [[]], {}, None)
    assert res is True
    assert "unsettled" not in _disk(st)
    user = _user(tmp_path)
    rc, ref, err = _bring_back(_host_copy(st, staging, user), user)
    assert (rc, ref) == (0, merge), err


def test_a_certain_back_out_is_saved_with_the_rejection(
        leerie, tmp_path_factory, monkeypatch):
    """No saved state reads "rejected" while the back-out is already
    certain but not yet recorded."""
    for name in ("intent_conflict", "no_round_left"):
        verdicts, caps = _gate_scenarios()[name]
        *_, saves, _res = _gate_drive(leerie, tmp_path_factory.mktemp(name),
                                      monkeypatch, verdicts, caps, None)
        rejected = [s["integration_gate"]["feat-002"] for s in saves
                    if (s.get("integration_gate") or {}).get(
                        "feat-002", {}).get("accepted") is False]
        assert rejected, name
        for rec in rejected:
            assert rec.get("backing_out") or rec.get("outcome"), (name, rec)


# --- every marker of a pending rollback is saved with its entry -------------

def _pending_markers(data: dict) -> dict[str, str]:
    """The test's own reading of the markers that make commits on the run
    branch pending, and the commit each may go back to."""
    out: dict[str, str] = {}
    dr = data.get("delivery_redrive") or {}
    if isinstance(dr.get("in_flight"), dict):
        out["redrive"] = dr["in_flight"].get("pre_sha") or ""
    gate = (data.get("acceptance") or {}).get("gate") or {}
    if gate.get("before_sha") and gate.get("final") is None:
        out["acceptance"] = gate["before_sha"]
    flip = gate.get("conformer_flip")
    if isinstance(flip, dict) and flip.get("rollback_to") \
            and flip.get("rolled_back") is None:
        out["conformer_flip"] = flip["rollback_to"]
    flips = gate.get("item_flips") or []
    if flips and isinstance(flips[-1], dict) \
            and flips[-1].get("landed") is None:
        out["item_flip"] = flips[-1]["rollback_to"]
    return out


def _watch(leerie, monkeypatch) -> list[tuple[dict, dict]]:
    """Every save's (markers, registry), read back from disk."""
    seen: list[tuple[dict, dict]] = []
    real = leerie.State.save

    def save(self):
        real(self)
        d = json.loads(Path(self.path).read_text())
        seen.append((_pending_markers(d), d.get("unsettled") or {}))
    monkeypatch.setattr(leerie.State, "save", save)
    return seen


def _assert_every_marker_has_its_entry(seen, kinds: set[str]) -> None:
    hit: set[str] = set()
    for markers, reg in seen:
        for k, sha in markers.items():
            assert reg.get(k) == sha, (k, markers, reg)
            hit.add(k)
    assert kinds <= hit, (kinds, hit)


def test_acceptance_round_item_flip_and_redrive_write_ahead(
        leerie, tmp_path, monkeypatch):
    """The held-out repair round kept, then flipped back by the item-flip
    check, then the re-drive: every save holding the gate's start, the
    flip's decision or the re-drive round carries its entry, and nothing is
    left once each has its outcome."""
    from tests.test_acceptance_round_item_flip import (
        Run, repair_breaking_add, repair_keeping_add)
    r = Run(leerie, tmp_path, monkeypatch, repair=repair_breaking_add,
            redrive=repair_keeping_add)
    seen = _watch(leerie, monkeypatch)
    r.finalize(redrive=True)
    assert r.st.data["acceptance"]["gate"]["item_flips"][-1]["landed"]
    _assert_every_marker_has_its_entry(
        seen, {"acceptance", "item_flip", "redrive"})
    assert "unsettled" not in _disk(r.st)


@needs_jq
def test_a_kill_after_the_item_flip_decision_publishes_its_target(
        leerie, tmp_path, monkeypatch):
    """The window #507's third verdict found: the flip's decision is saved
    (`landed: None`) and the process dies before the reset. The bring-back
    publishes the flip's target, and the resumed run, which finishes the
    rollback, fast-forwards the ref from there."""
    from tests.test_acceptance_round_item_flip import (
        EFFORTS, MODELS, Run, repair_breaking_add)
    r = Run(leerie, tmp_path, monkeypatch, repair=repair_breaking_add)
    real_roll = leerie._roll_back_round

    async def die(st, tree, rev, **kw):
        if kw.get("worker") == "acceptance repair":
            raise _Crash("killed after the flip's decision")
        return await real_roll(st, tree, rev, **kw)
    monkeypatch.setattr(leerie, "_roll_back_round", die)
    with pytest.raises(_Crash):
        r.finalize()
    st, staging = r.st, r.staging
    flip = _disk(st)["acceptance"]["gate"]["item_flips"][-1]
    assert flip["landed"] is None
    raw = _git(staging, "rev-parse", "HEAD")
    assert raw != flip["rollback_to"]
    rc, ref, err = _bring_back(st.run_dir, Path(st.repo_root))
    assert ref == flip["rollback_to"], err
    assert rc == 2, err
    monkeypatch.setattr(leerie, "_roll_back_round", real_roll)
    st2 = _resume(leerie, st)
    asyncio.run(leerie._acceptance_item_flips(st2.run_dir, st2, r.caps,
                                              MODELS, EFFORTS))
    assert st2.data["acceptance"]["gate"]["item_flips"][-1]["landed"] is True
    assert "unsettled" not in _disk(st2)
    final = _git(staging, "rev-parse", "HEAD")
    assert final == flip["rollback_to"]
    rc, ref, err = _bring_back(st2.run_dir, Path(st2.repo_root))
    assert (rc, ref) == (0, final), err
    st2.release_lock()


def test_the_conformer_flip_writes_ahead(leerie, tmp_path, monkeypatch):
    """The final conformer's breaking round, rolled back by the gate's
    conformer-flip check (tests/test_final_conformer_held_out_flip.py's
    replay): the decision is saved with its target."""
    from tests import test_final_conformer_held_out_flip as fc
    from tests.test_acceptance_gate import _caps, _repo, _st, _staging
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             base_sha=head)
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(fc.FIXED)
    _git(staging, "commit", "-qam", "wave-1: integrate")
    st.data["acceptance"] = {"sets": fc._sets(st)}
    st.save()
    real = leerie._measure_axes

    async def green(tree, axes, st_, caps, **kw):
        if kw.get("log_prefix") == "delivery ratchet":
            return await real(tree, axes, st_, caps, **kw)
        return {a: {"ran": True, "measured": True, "passed": True,
                    "command": c, "summary": ""} for a, c in axes.items()}
    monkeypatch.setattr(leerie, "_measure_axes", green)
    run = {"leerie": leerie, "st": st, "staging": staging,
           "caps": _caps(leerie, 5), "monkeypatch": monkeypatch}
    seen = _watch(leerie, monkeypatch)
    fc._final_conformer(run, [fc._break_add, fc._add_doc("NOTES.md")])
    fc._gate(run, repair=fc._add_sub)
    assert st.data["acceptance"]["gate"]["conformer_flip"][
        "rolled_back"] is True
    _assert_every_marker_has_its_entry(seen, {"conformer_flip",
                                              "acceptance"})
    assert "unsettled" not in _disk(st)


# --- a failed rollback pins nothing ------------------------------------------

def test_a_rollback_that_does_not_land_leaves_no_entry(leerie, tmp_path,
                                                       monkeypatch):
    """Its commits stay and ship (flagged in the PR): the tip is the
    shipped tip, never the rollback's target."""
    from tests import test_integration_repair_loop as loop
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    seen: list[dict] = []

    async def no_land(tree, rev, *, where, branch):
        seen.append(_disk(st).get("unsettled") or {})
        return False
    monkeypatch.setattr(leerie, "_restore_tree", no_land)
    ok = asyncio.run(leerie._roll_back_round(
        st, staging, p1, worker="final conformer", label="round 1",
        reason="r", causes=["unclean_tree"], where="w",
        branch=_branch(st.run_id)))
    assert ok is False
    assert seen == [{"rewind": p1}]       # written ahead, on disk
    assert "unsettled" not in _disk(st)   # and gone: nothing pinned
    st.release_lock()


# --- the delivery stage is one span ------------------------------------------

class _Args:
    resume = True
    task = None
    answers = None

    def __getattr__(self, name):
        return False


class _Stop(BaseException):
    pass


def _run_phases_stubbed(leerie, monkeypatch, st, staging, *, commit_in,
                        stop_in=None):
    """The real `_run_phases` from the waves on, every step stubbed but the
    span: `commit_in` commits on staging, `stop_in` kills the process."""
    async def noop(*a, **k):
        return None

    def step(name):
        async def f(*a, **k):
            if name == commit_in:
                (staging / "kept.txt").write_text("kept by its own rule\n")
                _git(staging, "add", "-A")
                _git(staging, "commit", "-qm", "conformer: kept")
            if name == stop_in:
                raise _Stop
            return [] if name == "_run_delivery_prejudge" else None
        return f
    for name in ("phase_execute", "_extract_contract_literals",
                 "_run_pr_review", "_run_final_conformance",
                 "_run_delivery_recheck", "_run_acceptance_gate",
                 "_refresh_shipping_test_id_diff", "_run_delivery_detection",
                 "_acceptance_item_flips", "_run_ci_parity_final",
                 "_check_existing_behaviour", "_run_delivery_redrive",
                 "_settle_delivery_verdict", "_redecide_final_defects",
                 "_run_shipping_pr_review", "_run_delivery_prejudge",
                 "_resolve_in_flight_redrive", "phase_finalize",
                 "_select_active_oauth_token"):
        monkeypatch.setattr(leerie, name, step(name))
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_apply_set_aside_answers",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_delivery_recheck_due", lambda *a: False)
    monkeypatch.setattr(leerie, "_warn_site_token_leaks", lambda *a: None)
    asyncio.run(leerie._run_phases(_Args(), dict(leerie.DEFAULT_CAPS),
                                   st.run_dir, st, "codebase", "normal",
                                   {}, {}))


@needs_jq
def test_a_kept_delivery_commit_waits_for_the_stage(leerie, tmp_path,
                                                    monkeypatch):
    """A commit a delivery step kept can still be taken back by a later
    step (a conformer flip, an item flip): a kill mid-stage brings back the
    integrated tip; the finished stage brings back its tip."""
    from tests.test_met_items_refalsified_after_kept_rounds import Replay
    from tests.test_met_items_refalsified_after_kept_rounds import _fix_mul
    r = Replay(leerie, tmp_path, monkeypatch, edit=_fix_mul)
    st, staging = r.st, r.staging
    st.data.update({"waves": [["s1"]], "completed_waves": 1,
                    "current_phase": "phase 5: conformance",
                    "worker_count": 1})
    st.save()
    integrated = _git(staging, "rev-parse", "HEAD")
    with pytest.raises(_Stop):
        _run_phases_stubbed(leerie, monkeypatch, st, staging,
                            commit_in="_run_final_conformance",
                            stop_in="_run_delivery_detection")
    assert _disk(st)["unsettled"] == {"delivery": integrated}
    user = Path(st.repo_root)
    rc, ref, err = _bring_back(st.run_dir, user)
    assert (rc, ref) == (2, integrated), err
    st2 = _resume(leerie, st)
    _run_phases_stubbed(leerie, monkeypatch, st2, staging, commit_in=None)
    assert "unsettled" not in _disk(st2)
    tip = _git(staging, "rev-parse", "HEAD")
    assert tip != integrated
    rc, ref, err = _bring_back(st2.run_dir, user)
    assert (rc, ref) == (0, tip), err
    st2.release_lock()


# --- the host seam fails closed ----------------------------------------------

@pytest.fixture()
def host_run(tmp_path):
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    _git(user, "config", "user.email", "t@x")
    _git(user, "config", "user.name", "t")
    (user / "a.txt").write_text("a\n")
    _git(user, "add", "-A")
    _git(user, "commit", "-qm", "base")
    run_id = "c0ffee507507"
    run_dir = tmp_path / "state" / "runs" / run_id
    run_dir.mkdir(parents=True)
    repo = leerie._run_repo_path(run_dir)
    _git(tmp_path, "init", "-q", "--bare", str(repo))
    _git(repo, "fetch", "-q", str(user), "+refs/heads/main:refs/heads/main")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", _branch(run_id), str(wt),
         "main")
    shas = []
    for n in range(2):
        (wt / f"f{n}.txt").write_text(f"{n}\n")
        _git(wt, "add", "-A")
        _git(wt, "-c", "user.email=t@x", "-c", "user.name=t", "commit",
             "-qm", f"c{n}")
        shas.append(_git(wt, "rev-parse", "HEAD"))
    return user, run_dir, shas


@needs_jq
@pytest.mark.parametrize("state", [
    "not json",
    {"unsettled": ["x"]},
    {"unsettled": {"redrive": ""}},
    {"unsettled": {"redrive": 7}},
    {"unsettled": {"redrive": "nothex!"}},
    {"unsettled": {"redrive": "f" * 40}},   # no such commit
])
def test_an_unreadable_registry_publishes_nothing(host_run, state):
    user, run_dir, (c0, c1) = host_run
    _write_state(run_dir, state)
    assert _settled(run_dir, c1).returncode != 0
    rc, ref, err = _bring_back(run_dir, user)
    assert rc == 1 and ref == "", err
    assert "nothing brought back" in err


@needs_jq
def test_the_settled_tip_is_the_merge_base_of_the_tip_and_every_entry(
        host_run):
    user, run_dir, (c0, c1) = host_run
    base = _git(user, "rev-parse", "HEAD")
    for reg, want in [({}, c1), ({"redrive": c1}, c1),
                      ({"redrive": c0}, c0),
                      ({"redrive": c0, "delivery": base}, base)]:
        _write_state(run_dir, {"unsettled": reg})
        out = _settled(run_dir, c1)
        assert (out.returncode, out.stdout.strip()) == (0, want), reg
    _write_state(run_dir, {"task": "t"})
    assert _settled(run_dir, c1).stdout.strip() == c1
    (run_dir / "state.json").unlink()
    assert _settled(run_dir, c1).stdout.strip() == c1


@needs_jq
def test_held_back_then_released(host_run):
    """rc 2 while commits are held back (prune keeps the run); the same
    compare-and-swap and fast-forward once they settle."""
    user, run_dir, (c0, c1) = host_run
    _write_state(run_dir, {"unsettled": {"redrive": c0}})
    rc, ref, err = _bring_back(run_dir, user)
    assert (rc, ref) == (2, c0), err
    assert json.loads((run_dir / "run.json").read_text())[
        "brought_back_sha"] == c0
    rc, ref, err = _bring_back(run_dir, user)
    assert (rc, ref) == (2, c0), err
    _write_state(run_dir, {})
    rc, ref, err = _bring_back(run_dir, user)
    assert (rc, ref) == (0, c1), err
    assert json.loads((run_dir / "run.json").read_text())[
        "brought_back_sha"] == c1


# --- the guard: every rewind of the run branch writes ahead ------------------


# Every function whose argv writes a ref with `update-ref`, and why that ref
# is not the run branch. A new one must be classified here.
_UPDATE_REF_WRITERS = {
    "_refresh_run_repo_base": "the run repository's HEAD",
    "_ref_less_clone": "a ref-less clone's own HEAD",
    "_undo_interrupted_redrives": "a subtask branch",
    "_rescue_integrator_work": "a create-only rescue ref",
    "_reintegrate_settled_head": "the subtask branch, forward only",
    "_cases_base_commit": "refs/leerie/cases-base, the run's test files "
                          "laid over its base",
}


def _functions() -> list[ast.AST]:
    tree = ast.parse(ORCH.read_text())
    return [n for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _owned(fn: ast.AST):
    """The nodes of `fn` that no function nested in it owns."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.Lambda)):
            stack.extend(ast.iter_child_nodes(n))


def _names_run_branch(expr: ast.AST) -> bool:
    for n in ast.walk(expr):
        if isinstance(n, ast.Name) and n.id == "run_branch":
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) \
                and n.func.id == "_compute_run_branch":
            return True
    return False


def _is_call(stmt: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == name for n in ast.walk(stmt))


def _calls_restore_on_run_branch(stmt: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "_restore_tree"
               and any(kw.arg == "branch" and _names_run_branch(kw.value)
                       for kw in n.keywords)
               for n in ast.walk(stmt))


def test_no_restore_of_the_run_branch_skips_the_write_ahead():
    """Outside `_roll_back_round` (tested by behaviour below), every
    statement that restores staging on the run branch is the one between
    `_rewind_ahead` and `_rewind_done`."""
    bad, found = [], 0
    for fn in _functions():
        if fn.name == "_roll_back_round":
            continue
        for node in (fn, *_owned(fn)):      # its own body, then nested ones
            if node is not fn and isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue                    # walked as its own `fn`
            for field in ("body", "orelse", "finalbody"):
                body = getattr(node, field, None)
                if not isinstance(body, list):
                    continue
                for i, stmt in enumerate(body):
                    if isinstance(stmt, (ast.FunctionDef,
                                         ast.AsyncFunctionDef)):
                        continue
                    before = body[i - 1] if i else None
                    after = body[i + 1] if i + 1 < len(body) else None
                    ahead = (before is not None
                             and _is_call(before, "_rewind_ahead"))
                    if isinstance(stmt, ast.If):
                        # `if not await _restore_tree(...)`: the reset is in
                        # the condition, so both ways out of it settle.
                        if not _calls_restore_on_run_branch(stmt.test):
                            continue    # its own body is walked
                        found += 1
                        if not (ahead and stmt.body
                                and _is_call(stmt.body[0], "_rewind_done")
                                and ((stmt.orelse and _is_call(
                                    stmt.orelse[0], "_rewind_done"))
                                     or (after is not None and _is_call(
                                         after, "_rewind_done")))):
                            bad.append(f"{fn.name}:{stmt.lineno}")
                        continue
                    if isinstance(stmt, (ast.For, ast.While,
                                         ast.Try, ast.With,
                                         ast.AsyncWith, ast.AsyncFor)):
                        # Its body is walked; a reset in its header is a
                        # shape this guard does not know, so it fails.
                        header = [getattr(stmt, f) for f in
                                  ("test", "iter", "items")
                                  if getattr(stmt, f, None) is not None]
                        if any(_calls_restore_on_run_branch(h)
                               for hs in header
                               for h in (hs if isinstance(hs, list)
                                         else [hs])):
                            found += 1
                            bad.append(f"{fn.name}:{stmt.lineno}")
                        continue
                    if not _calls_restore_on_run_branch(stmt):
                        continue
                    found += 1
                    if not (ahead and after is not None
                            and _is_call(after, "_rewind_done")):
                        bad.append(f"{fn.name}:{stmt.lineno}")
    assert found >= 6, found
    assert not bad, ("restores of the run branch without the write-ahead "
                     f"around them: {sorted(set(bad))}")


def _argv_lists(fn: ast.AST):
    for node in _owned(fn):
        if isinstance(node, (ast.List, ast.Tuple)):
            yield [e.value for e in node.elts if isinstance(e, ast.Constant)]
        elif isinstance(node, ast.Call):
            yield [e.value for e in node.args if isinstance(e, ast.Constant)]


def test_every_reset_and_ref_write_is_classified():
    resets, writers = set(), set()
    for fn in _functions():
        for consts in _argv_lists(fn):
            if "reset" in consts and "--hard" in consts:
                resets.add(fn.name)
            if "update-ref" in consts:
                writers.add(fn.name)
    assert resets == {"_restore_tree"}, resets
    assert writers <= set(_UPDATE_REF_WRITERS), \
        writers - set(_UPDATE_REF_WRITERS)
    assert set(_UPDATE_REF_WRITERS) <= writers, \
        set(_UPDATE_REF_WRITERS) - writers


def test_the_primitives_write_ahead_on_disk(leerie, tmp_path, monkeypatch):
    """Behavioural: when `_restore_tree` runs on the run branch, its target
    is already in state.json."""
    from tests import test_integration_repair_loop as loop
    st, staging, p1, merge = loop._setup(leerie, tmp_path)
    seen: list[dict] = []
    real = leerie._restore_tree

    async def spy(tree, rev, *, where, branch):
        seen.append(_disk(st).get("unsettled") or {})
        return await real(tree, rev, where=where, branch=branch)
    monkeypatch.setattr(leerie, "_restore_tree", spy)
    leerie._rewind_ahead(st, p1)
    assert asyncio.run(leerie._restore_tree(staging, p1, where="t",
                                            branch=_branch(st.run_id)))
    leerie._rewind_done(st)
    assert asyncio.run(leerie._roll_back_round(
        st, staging, p1, worker="w", label="l", reason="r",
        causes=["unclean_tree"], where="t", branch=_branch(st.run_id)))
    assert seen == [{"rewind": p1}, {"rewind": p1}]
    assert "unsettled" not in _disk(st)
    st.release_lock()
