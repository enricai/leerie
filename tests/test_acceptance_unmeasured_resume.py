"""A held-out set left unmeasured is measured again on resume (DESIGN §8 *An
unmeasured held-out set is unfinished work, and resume measures it*; #499).

A set whose tree could not be built is recorded `acceptance.unmeasured` and
keeps the run from `done`. The record used to be a checkpoint by presence, so
no later resume measured the set again: a run that finalized `unconverged`
for it stayed so on every resume, the build long since fixed. And the build
was retried back to back, so one host-wide event shorter than a minute spent
every attempt.

Real paths throughout: a real pytest repository, the real run repository and
run branch, real `State`, the real `phase_acceptance_write` for the first
run, the real `_run_phases` resume of the finished (or interrupted) run, the
real tree builds (`_validity_tree`, the writer's checkout) with their real
retry and backoff, the real evaluation on the commit the run ships, and the
real `_decide_outcome` and end-state section; every held-out file runs in
the real runner (pytest) under the real confinement, through the suite's
stand-in for the held-out sandbox, which a host outside the container cannot
build (`tests/conftest.py::_emulated_heldout_sandbox`). Stubbed: the
`acceptance_writer` worker (`claude_p`), the cgroup containment probe, and a
tree build's failure (`git worktree add` failing at the process boundary,
as a host-wide event makes it; for one set of two, the shared validity tree
— a tree of the run's measurement pool — is also removed when that set asks
for it, so it is the one building it).
Synthetic names only.
"""
from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import time
from pathlib import Path

import pytest

from tests.conftest import relocate_into_run_repo
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (CONTROL_TEST, DEFECT_TEST,
                                        EFFORTS, FIXED, MODELS,
                                        NONDISCRIMINATING, _repo, _st)
from tests.test_resume_planning_reentry import _args

DEFECT = "acc/test_defect_sum.py"
CONTROL = "acc/test_control_zero.py"
RUN = "run-a"
TASK = "fix the bug in report.md"


@pytest.fixture(autouse=True)
def _clear_memos(leerie, monkeypatch):
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()
    yield
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()


def _caps(leerie, **over) -> dict:
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update({"acceptance_sets": 2, "worker_timeout_sec": 120,
                 "max_parallel": 1, **over})
    return caps


def _writer(leerie, monkeypatch, files_by_set: dict) -> list[int]:
    """The acceptance_writer: writes its set's files into its checkout and
    declares them. Returns the indices it was called for, in order."""
    called: list[int] = []

    async def claude_p(**kw):
        assert kw["schema_key"] == "acceptance_writer", kw["schema_key"]
        k = int(kw["sid"].split("-")[1])
        called.append(k)
        decl = []
        for rel, (kind, text, cases) in files_by_set[k].items():
            p = Path(kw["cwd"]) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            decl.append({"path": rel, "kind": kind, "cases": cases,
                         "failure_mode": "assertion"})
        return {"files": decl}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    return called


_SET = {DEFECT: ("defect", DEFECT_TEST, ["sums"]),
        CONTROL: ("control", CONTROL_TEST, ["zero"])}
# Set 2 is its own set, as every set a writer writes is: its bytes are not
# set 1's. A held-out result is a fact about what a set holds, not its index
# (DESIGN §8 *A finished verdict is reused only on the commit it was measured
# on*), so a byte-identical twin would take set 1's record and never run.
_SET_2 = {rel: (kind, text + "\n# set 2\n", cases)
          for rel, (kind, text, cases) in _SET.items()}


def _verdict(leerie, monkeypatch) -> list[tuple[str, str, str]]:
    """Record every held-out file run — (tree, file, the source it was
    placed from) — and run it for real: the real runner (pytest) under the
    real confinement, in the suite's held-out sandbox stand-in
    (`tests/conftest.py::_emulated_heldout_sandbox`)."""
    runs: list[tuple[str, str, str]] = []
    real = leerie._run_acceptance_file

    async def run(st_, caps, tree, rel, *a, **kw):
        held = {r: src for src, r in kw.get("place") or ()}
        runs.append((str(tree), rel, str(held.get(rel, ""))))
        return await real(st_, caps, tree, rel, *a, **kw)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    return runs


def _validity_takes(leerie, monkeypatch) -> set:
    """The (tree, commit) pairs the measurement pool hands out for shared
    reading — the validity tree (`_validity_tree`; DESIGN §8 *Leerie's
    measurement trees are keyed by what they hold, not by who asks*), told
    apart from the same pool tree taken by an evaluation, which is
    exclusive. Filled as the run takes them."""
    real = leerie._take_measurement_tree
    taken: set = set()

    def take(st_, sha, **k):
        e = real(st_, sha, **k)
        if k.get("shared"):
            taken.add((str(e["path"]), sha))
        return e
    monkeypatch.setattr(leerie, "_take_measurement_tree", take)
    return taken


def _failing_add(leerie, monkeypatch, *, until: float = float("inf"),
                 stderr: str = "fatal: synthetic-host-event") -> list:
    """`git worktree add` failing, for the validity tree at the commit it
    was taken for (`_validity_takes`), until `until` (a `time.monotonic()`
    instant): a host-wide event at the process boundary. Returns the
    instant of each failed add."""
    real = leerie._worktree_add_detached_async
    validity = _validity_takes(leerie, monkeypatch)
    failed: list = []

    async def add(st_, wt, rev, *a, **kw):
        if (str(wt), rev) in validity and time.monotonic() < until:
            failed.append(time.monotonic())
            return subprocess.CompletedProcess(["git"], 128, "", stderr)
        return await real(st_, wt, rev, *a, **kw)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    return failed


def _validity_tree_lost_for_the_second_set(leerie, monkeypatch) -> None:
    """Every set shares the one validity tree, a tree of the run's
    measurement pool (DESIGN §8 *The validity tree is kept, one per commit*;
    *Leerie's measurement trees are keyed by what they hold, not by who
    asks*), so a host event can leave only one set unmeasured when that set
    is the one building it: set 1 builds the tree, which is then gone
    (`_kept_teardown`) when set 2 asks for it — gone though the pool still
    holds it as prepared, so it must be built again, not read where it no
    longer is — and every `git worktree add` of it fails from then on
    (`_failing_add`)."""
    real = leerie._validity_tree
    calls: list = []

    async def tree(st_, caps, rev):
        calls.append(rev)
        if len(calls) == 2:
            await leerie._kept_teardown(leerie._run_repo(st_),
                                        leerie._helper_worktree_path(
                                            st_, "measure-1"))
            _failing_add(leerie, monkeypatch)
        return await real(st_, caps, rev)
    monkeypatch.setattr(leerie, "_validity_tree", tree)


def _finished_run(leerie, tmp_path, monkeypatch, *, set2=None):
    """A run that wrote two held-out sets with the real
    `phase_acceptance_write` — set 1 valid, set 2 unmeasured because its
    validity tree could not be built — then shipped the fix and finalized
    `unconverged` for set 2 alone, its PR open."""
    repo, head = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", f"leerie/runs/{RUN}")
    (repo / "calc.py").write_text(FIXED)
    _git(repo, "commit", "-q", "-am", "fix add")
    _git(repo, "checkout", "-q", "main")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    relocate_into_run_repo(leerie, st)
    _writer(leerie, monkeypatch, {1: _SET, 2: set2 or _SET_2})
    _verdict(leerie, monkeypatch)
    with monkeypatch.context() as m:
        _validity_tree_lost_for_the_second_set(leerie, m)
        acc = asyncio.run(leerie.phase_acceptance_write(
            TASK, st, _caps(leerie, deps_install_retries=0), MODELS,
            EFFORTS))
    assert [s_["index"] for s_ in acc["sets"]] == [1]
    assert [u["index"] for u in acc["unmeasured"]] == [1 + 1]
    assert "synthetic-host-event" in acc["unmeasured"][0]["error"]
    st.data["acceptance"] = acc
    ship = leerie._shipping_commit(st)
    assert ship
    # The gate's verdict of the commit that ships, for the one valid set.
    assert asyncio.run(leerie._acceptance_final_cover(
        st, _caps(leerie), str(leerie._run_repo(st)), ship, "gate-final"))
    assert [(r["index"], r["passed"]) for r in
            st.data["acceptance"]["gate"]["final"]] == [(1, True)]
    st.data.update({
        "waves": [["bugfix-001"]], "completed_waves": 1,
        "subtask_status": {"bugfix-001": "complete"},
        "delivery_gate": {"unmet_final": [],
                          "final_tree": leerie._shipping_tree(st)},
        "test_id_diff": {"tree_sha": leerie._shipping_tree(st), "new": [],
                         "no_verdict": []},
        "finished_at": "2026-11-12T10:00:00Z",
        "current_phase": "phase 6: finalize"})
    st.save()
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 held-out acceptance check(s) gave no verdict on the tree that "
        "ships"]
    leerie._record_unmet_evidence(st)
    end = leerie._format_pr_end_state_section(st.data)
    assert "synthetic-host-event" in end
    leerie._write_run_json(
        st.run_dir, finished_at=st.data["finished_at"], no_push=False,
        working_branch="main",
        repos={"app": {"branch": f"leerie/runs/{RUN}",
                       "pushed_at": "2026-11-12T10:01:00Z",
                       "pr_url": "https://example.invalid/7"}},
        pr_title="Fix add", pr_body="## Summary\nFixed.\n\n" + end,
        pr_end_state=end)
    st.release_lock()
    return st, repo, end


def _resume(leerie, st, monkeypatch, caps=None, **args):
    """The real `_run_phases` resume of the run, in a fresh `State`. No phase
    may run again: each one raises."""
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    for name in ("phase_classify", "phase_plan", "phase_execute",
                 "phase_finalize", "_run_acceptance_gate"):
        async def phase(*a, _n=name, **k):
            raise AssertionError(f"{_n} ran on the resume of a finished run")
        monkeypatch.setattr(leerie, name, phase)
    again = leerie.State(st.leerie_root, RUN, repo_root=st.repo_root)
    try:
        asyncio.run(leerie._run_phases(
            _args(**args), caps or _caps(leerie), st.run_dir, again,
            "codebase", "normal", MODELS, EFFORTS))
    finally:
        again.release_lock()
    return again


def _run_json(st) -> dict:
    return json.loads((st.run_dir / "run.json").read_text())


# --- Bar 1 and 2: the finished run's unmeasured set is measured -------------

def test_a_finished_run_measures_its_unmeasured_set_and_ends_done(
        leerie, tmp_path, monkeypatch):
    st, _repo_, end_was = _finished_run(leerie, tmp_path, monkeypatch)
    kept = copy.deepcopy(st.data["acceptance"]["sets"][0])
    kept_bytes = json.dumps(kept, sort_keys=True)
    kept_final = copy.deepcopy(st.data["acceptance"]["gate"]["final"][0])
    called = _writer(leerie, monkeypatch, {1: _SET, 2: _SET_2})
    runs = _verdict(leerie, monkeypatch)
    validity = _validity_takes(leerie, monkeypatch)

    again = _resume(leerie, st, monkeypatch)

    acc = again.data["acceptance"]
    # The unmeasured set alone was written and validated again: one writer,
    # for index 2, and no file run in set 1's trees.
    assert called == [2]
    assert not any("acceptance-1" in t or "/set-1/" in src
                   for t, _r, src in runs), runs
    # Set 2 was validated in the validity tree (the pool tree taken for
    # shared reading), from its own directory.
    trees = {t for t, _c in validity}
    assert any(t in trees and "/set-2/" in src for t, _r, src in runs), runs
    # It is measured — valid — and nothing is left unmeasured.
    assert [s_["index"] for s_ in acc["sets"]] == [1, 2]
    assert "unmeasured" not in acc
    assert acc["discarded"] == []
    new = acc["sets"][1]
    assert new["defect_files"] == [DEFECT] and new["control_files"] == [
        CONTROL]
    # Bar 2: the measured set is byte-identical, its final result too.
    assert json.dumps(acc["sets"][0], sort_keys=True) == kept_bytes
    assert acc["gate"]["final"][0] == kept_final
    # Measured on the commit the run ships, where the defect is fixed.
    ship = leerie._shipping_commit(again)
    assert acc["gate"]["final_sha"] == ship
    assert [(r["index"], r["passed"], r["unmeasured"]) for r in
            acc["gate"]["final"]] == [(1, True, False), (2, True, False)]
    # The outcome is decided again: `done`, and the PR follows.
    assert again.data["outcome"] == "done"
    assert again.data["outcome_reasons"] == []
    rj = _run_json(again)
    assert rj["outcome"] == "done"
    assert "synthetic-host-event" not in rj["pr_end_state"]
    assert rj["repos"]["app"]["pr_refresh"] == {
        "end_state_was": end_was, "outcome": "done"}
    # Still a finished run: nothing re-executed, nothing re-stamped.
    assert again.data["current_phase"] == "phase 6: finalize"
    assert again.data["finished_at"] == "2026-11-12T10:00:00Z"
    assert leerie._run_has_nothing_left(again.data)


def test_a_set_discarded_by_its_own_verdict_lets_the_run_end_done(
        leerie, tmp_path, monkeypatch):
    """Measured means a verdict either way: a set that does not
    discriminate at the own start is discarded, not left unmeasured."""
    st, _repo_, _end = _finished_run(leerie, tmp_path, monkeypatch)
    called = _writer(leerie, monkeypatch, {2: {
        DEFECT: ("defect", NONDISCRIMINATING, ["callable"]),
        CONTROL: ("control", CONTROL_TEST, ["zero"])}})
    _verdict(leerie, monkeypatch)

    again = _resume(leerie, st, monkeypatch)

    acc = again.data["acceptance"]
    assert called[0] == 2 and set(called) == {2}
    assert [s_["index"] for s_ in acc["sets"]] == [1]
    assert [d["index"] for d in acc["discarded"]] == [2]
    assert "unmeasured" not in acc
    assert again.data["outcome"] == "done", again.data["outcome_reasons"]


def test_a_measured_set_that_fails_on_the_shipping_tree_keeps_it_unconverged(
        leerie, tmp_path, monkeypatch):
    """The new set's verdict counts: failing on the commit that ships, it is
    a held-out set that still fails, not a pass by default."""
    st, _repo_, _end = _finished_run(leerie, tmp_path, monkeypatch)
    # On resume the defect file asks for more than the shipped fix does:
    # it fails at the own start and on the commit that ships alike.
    harder = DEFECT_TEST + ("\ndef test_add_sums_twice():\n"
                            "    assert add(2, 3) == 10\n")
    _writer(leerie, monkeypatch, {2: {
        DEFECT: ("defect", harder, ["sums", "sums twice"]),
        CONTROL: ("control", CONTROL_TEST, ["zero"])}})
    _verdict(leerie, monkeypatch)

    again = _resume(leerie, st, monkeypatch)

    acc = again.data["acceptance"]
    assert [s_["index"] for s_ in acc["sets"]] == [1, 2]
    final = {r["index"]: r for r in acc["gate"]["final"]}
    assert final[2]["passed"] is False and final[2]["unmeasured"] is False
    assert again.data["outcome"] == "unconverged"
    assert again.data["outcome_reasons"] == [
        "1 held-out acceptance set(s) still fail"]
    assert acc["gate"]["residual"]["sets"] == [2]


# --- Bar 3: still unbuildable ------------------------------------------------

def test_a_set_still_unbuildable_stays_unmeasured_with_its_new_error(
        leerie, tmp_path, monkeypatch):
    st, _repo_, _end = _finished_run(leerie, tmp_path, monkeypatch)
    kept = json.dumps(st.data["acceptance"]["sets"], sort_keys=True)
    called = _writer(leerie, monkeypatch, {2: _SET_2})
    _verdict(leerie, monkeypatch)
    _failing_add(leerie, monkeypatch, stderr="fatal: synthetic-second-event")

    again = _resume(leerie, st, monkeypatch,
                    caps=_caps(leerie, deps_install_retries=0))

    acc = again.data["acceptance"]
    assert called == [2]
    (u,) = acc["unmeasured"]
    assert u["index"] == 2
    assert "synthetic-second-event" in u["error"]
    assert "synthetic-host-event" not in u["error"]
    assert json.dumps(acc["sets"], sort_keys=True) == kept
    assert again.data["outcome"] == "unconverged"
    assert again.data["outcome_reasons"] == [
        "1 held-out acceptance check(s) gave no verdict on the tree that "
        "ships"]
    rj = _run_json(again)
    assert rj["outcome"] == "unconverged"
    assert "synthetic-second-event" in rj["pr_end_state"]


@pytest.mark.parametrize("args", [{"skip_acceptance_check": True}])
def test_a_resume_that_skips_the_check_keeps_the_record(
        leerie, tmp_path, monkeypatch, args):
    """No early return replaces a record that exists: with the check off on
    resume, nothing is measured and the unmeasured set still vetoes."""
    st, _repo_, _end = _finished_run(leerie, tmp_path, monkeypatch)
    before = json.dumps(st.data["acceptance"], sort_keys=True)
    called = _writer(leerie, monkeypatch, {2: _SET_2})

    again = _resume(leerie, st, monkeypatch, **args)

    assert called == []
    assert json.dumps(again.data["acceptance"], sort_keys=True) == before
    assert again.data["outcome"] == "unconverged"


def test_no_scoped_test_command_keeps_the_record(leerie, tmp_path,
                                                 monkeypatch):
    st, repo, _end = _finished_run(leerie, tmp_path, monkeypatch)
    before = json.dumps(st.data["acceptance"], sort_keys=True)
    called = _writer(leerie, monkeypatch, {2: _SET_2})
    monkeypatch.setattr(leerie, "resolve_test_files_scoped", lambda *a: "")

    again = _resume(leerie, st, monkeypatch)

    assert called == []
    assert json.dumps(again.data["acceptance"], sort_keys=True) == before
    assert again.data["outcome"] == "unconverged"


# --- An interrupted run past planning ---------------------------------------

@pytest.mark.parametrize("where", ["planning", "execution"])
def test_a_resume_past_planning_measures_it_and_the_gate_covers_it(
        leerie, tmp_path, monkeypatch, where):
    """No later checkpoint hides the set — the plan's, or the schedule's:
    the resume measures it, and a gate whose verdict of HEAD lacks it
    measures it there with no repair round."""
    st, repo, _end = _finished_run(leerie, tmp_path, monkeypatch)
    # Interrupted after planning, before finalize: not a finished run.
    data = json.loads((st.run_dir / "state.json").read_text())
    for k in ("finished_at", "outcome", "outcome_reasons"):
        data.pop(k, None)
    # Interrupted between the plan and the reconcile checkpoints: every
    # earlier checkpoint is there, the acceptance record among them.
    if where == "planning":
        data.pop("waves")
    data["current_phase"] = ("phase 2: planning" if where == "planning"
                             else "phase 4-5: implementing")
    data.update({"plans_after_classify": [], "plans_after_plan": [],
                 "provision": {"recipe": [], "gate": "skipped"},
                 "artifact_registry": [], "scope_reading": {}})
    (st.run_dir / "state.json").write_text(json.dumps(data))
    called = _writer(leerie, monkeypatch, {2: _SET_2})
    _verdict(leerie, monkeypatch)

    class _Stop(Exception):
        pass

    async def stop(*a, **k):
        raise _Stop()
    monkeypatch.setattr(leerie, "_settle_blocked_domains", lambda *a: None)
    monkeypatch.setattr(leerie, "phase_reconcile", stop)
    monkeypatch.setattr(leerie, "phase_execute", stop)
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_ensure_planning_worktree",
                        lambda *a, **k: asyncio.sleep(0))
    again = leerie.State(st.leerie_root, RUN, repo_root=st.repo_root)
    try:
        with pytest.raises(_Stop):
            asyncio.run(leerie._run_phases(
                _args(), _caps(leerie), st.run_dir, again, "codebase",
                "normal", MODELS, EFFORTS))
    finally:
        again.release_lock()
    acc = again.data["acceptance"]
    assert called == [2]
    assert [s_["index"] for s_ in acc["sets"]] == [1, 2]
    assert "unmeasured" not in acc
    # The gate's verdict is of the commit the run ships and lacks set 2.
    ship = leerie._shipping_commit(again)
    assert [r["index"] for r in acc["gate"]["final"]] == [1]
    assert leerie._acceptance_final_missing(acc) == [acc["sets"][1]]
    lines = leerie._acceptance_unmeasured_lines(again.data)
    assert any("measured after the acceptance gate's verdict" in x
               for x in lines), lines
    # The real gate, reached with its verdict of staging's HEAD on disk,
    # measures set 2 alone there and adds its result: no repair round, so
    # no worker.
    staging = leerie._staging_path(st.run_dir)
    subprocess.run(["git", "--git-dir", str(leerie._run_repo(again)),
                    "worktree", "add", "-q", "--detach", str(staging),
                    ship], check=True, capture_output=True)
    runs = _verdict(leerie, monkeypatch)
    workers: list = []

    async def no_worker(**kw):
        workers.append(kw.get("schema_key"))
        return {}
    monkeypatch.setattr(leerie, "claude_p", no_worker)
    gate = leerie.State(st.leerie_root, RUN, repo_root=st.repo_root)
    try:
        assert gate.load()
        asyncio.run(leerie._run_acceptance_gate(
            st.run_dir, gate, _caps(leerie), MODELS, EFFORTS))
    finally:
        gate.release_lock()
    assert workers == []
    again = gate
    acc = again.data["acceptance"]
    assert acc["gate"]["final_sha"] == ship
    assert "rounds" not in acc["gate"] or acc["gate"]["rounds"] == []
    assert [(r["index"], r["passed"]) for r in acc["gate"]["final"]] == [
        (1, True), (2, True)]
    # Set 2's files alone, each from set 2's own directory.
    assert {rel for _t, rel, _s in runs} == {DEFECT, CONTROL}
    assert all("/set-2/" in src for _t, _r, src in runs), runs
    assert leerie._acceptance_unmeasured_lines(again.data) == []


# --- Bar 4: retries are spread over a window --------------------------------

def _one_set(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer(leerie, monkeypatch, {1: _SET})
    _verdict(leerie, monkeypatch)
    return st, head


@pytest.mark.real_tree_build_backoff
@pytest.mark.parametrize("path_part", ["validity", "acceptance-1"])
def test_a_build_failing_for_its_first_50_seconds_is_retried_to_a_valid_set(
        leerie, tmp_path, monkeypatch, path_part):
    """A host event of the same minute does not exhaust the retries, for the
    validity tree and for the writer's checkout alike: with the default caps
    the third attempt comes 90 s after the first. Real time, no clock stub."""
    st, head = _one_set(leerie, tmp_path, monkeypatch)
    if path_part == "acceptance-1":
        # The writer's checkout: its ref-less clone is refused, so it falls
        # back to a worktree add, which the host event fails.
        monkeypatch.setattr(leerie, "_ref_less_clone",
                            lambda *a, **k: "synthetic-no-clone")

        real_sync = leerie._worktree_add_detached
        t_end = time.monotonic() + 50
        failed: list = []

        def add_sync(st_, wt, rev, *a, **kw):
            if str(wt).endswith("acceptance-1") and time.monotonic() < t_end:
                failed.append(time.monotonic())
                return subprocess.CompletedProcess(["git"], 128, "",
                                                   "fatal: synthetic")
            return real_sync(st_, wt, rev, *a, **kw)
        monkeypatch.setattr(leerie, "_worktree_add_detached", add_sync)
    else:
        failed = _failing_add(leerie, monkeypatch,
                              until=time.monotonic() + 50)
    t0 = time.monotonic()
    acc = asyncio.run(leerie.phase_acceptance_write(
        TASK, st, _caps(leerie, acceptance_sets=1), MODELS, EFFORTS))
    took = time.monotonic() - t0
    assert [s_["index"] for s_ in acc["sets"]] == [1], acc
    assert "unmeasured" not in acc
    # Two failed attempts, 30 s apart; the third, 60 s later, built it.
    assert len(failed) == 2, failed
    assert failed[1] - failed[0] >= 29
    assert took >= 89


@pytest.mark.real_tree_build_backoff
def test_back_to_back_retries_would_spend_every_attempt_inside_the_event(
        leerie, tmp_path, monkeypatch):
    """Control for the test above: the same 50 s event with no backoff
    exhausts all three attempts and leaves the set unmeasured."""
    st, head = _one_set(leerie, tmp_path, monkeypatch)
    failed = _failing_add(leerie, monkeypatch, until=time.monotonic() + 50)
    acc = asyncio.run(leerie.phase_acceptance_write(
        TASK, st, _caps(leerie, acceptance_sets=1, tree_build_backoff_sec=0),
        MODELS, EFFORTS))
    assert acc["sets"] == []
    assert [u["index"] for u in acc["unmeasured"]] == [1]
    assert len(failed) == 3        # every one inside the event


@pytest.mark.covers("cap:tree_build_backoff_sec")
@pytest.mark.real_tree_build_backoff
def test_the_backoff_doubles_between_attempts(leerie, monkeypatch):
    waits: list = []

    async def sleep(s):
        waits.append(s)
    monkeypatch.setattr(leerie.asyncio, "sleep", sleep)
    errors = iter(["e1", "e2", "e3", "e4"])

    async def build():
        return next(errors)
    error, n = asyncio.run(leerie._tree_build_with_backoff(
        {"deps_install_retries": 3, "tree_build_backoff_sec": 5}, "t",
        build))
    assert (error, n) == ("e4", 4)
    assert waits == [5, 10, 20]
