"""A producer's measured coverage gap is settled by its planned test owner
(DESIGN §9 *A producer's measured gap is settled by its planned test owner*;
#1484).

The plan can give a change's tests to a later `change_kind: "test"`
subtask. The coverage re-drive measures the producer first, at its own
wave's end; re-driving the producer then wrote a test, and the owner wrote
its own. Here the producer is not re-driven while such an owner is still to
run: its record is deferred, and the owner's tree is measured for it once
the owner settles, the owner re-driven when it still fires.

Driven for real on `tests/test_coverage_redrive.py`'s harness: a git repo,
the run's own repository, subtask trees made by `scripts/new-worktree.sh`,
and a stand-in vitest (a production line holding `STMT` is a statement; a
test executes `<file>:<line>` for each `covers <file>:<line>` comment it
carries). Only the re-drive's worker session (`settle`) is stubbed: it
commits what a worker would.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.conftest import REPO_ROOT, _run
from tests.conftest import run_git_out as _git
from tests.test_coverage_redrive import (  # noqa: F401  (fixture)
    A_NEW, _commit, _install_fake, env)

PRODUCER = "feat-001"
OWNER = "test-002"
OTHER_OWNER = "test-003"


def _plan(env, subtasks: dict[str, dict]) -> None:
    (env["run_dir"] / "plan.json").write_text(json.dumps(
        {"subtasks": subtasks}))


def _spec(kind: str, depends_on: list[str] | None = None) -> dict:
    return {"title": f"{kind} work", "change_kind": kind,
            "depends_on": depends_on or [], "files_likely_touched": []}


def _owned_plan(env, *owners: str) -> None:
    _plan(env, {PRODUCER: _spec("fix"),
                **{o: _spec("test", [PRODUCER]) for o in owners}})


def _redrive(env, results: dict, settle) -> None:
    _run(env["leerie"]._redrive_uncovered_subtasks(
        results, settle, env["st"], env["caps"], env["run_dir"]))


def _complete(*sids: str) -> dict:
    return {s: {"subtask_id": s, "status": "complete", "summary": "done"}
            for s in sids}


def _recording(calls: list[tuple[str, str]], work=None):
    async def settle(sid, note):
        calls.append((sid, note))
        if work is not None:
            work(sid, len([c for c in calls if c[0] == sid]))
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}
    return settle


def _run_branch_sha(env) -> str:
    return _git(env["run_repo"], "rev-parse",
                f"refs/heads/{env['base']}").strip()


def _producer_settles_uncovered(env) -> None:
    """The producer changes `src/a.ts` (executable lines 5, 6, 8) and adds no
    test, then its wave ends."""
    _commit(env["tree"], {"src/a.ts": A_NEW})


def _integrate(env, sid: str) -> None:
    """The wave integrates `sid`: the run branch moves to its tip."""
    lr = env["leerie"]
    tip = _git(env["run_repo"], "rev-parse", "refs/heads/"
               + lr._compute_subtask_branch(env["st"].run_id, sid)).strip()
    _git(env["run_repo"], "update-ref", f"refs/heads/{env['base']}", tip)


def _owner_tree(env, sid: str) -> Path:
    """`sid`'s tree, cut from the run branch by the real script."""
    made = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "new-worktree.sh"), sid,
         env["st"].run_id], cwd=env["run_repo"], capture_output=True,
        text=True, check=True,
        env={**os.environ, "LEERIE_STATE_DIR": str(env["run_dir"].parent
                                                   .parent),
             "LEERIE_GIT_DIR": str(env["run_repo"])})
    tree = Path(made.stdout.strip().splitlines()[-1])
    _install_fake(tree)
    return tree


def _covering(*lines: int) -> str:
    return 'import { g } from "./a";\n' + "".join(
        f"// covers src/a.ts:{n}\n" for n in lines)


def _defer(env, *owners: str) -> dict:
    _owned_plan(env, *owners)
    _producer_settles_uncovered(env)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(PRODUCER), _recording(calls))
    assert calls == []
    return env["st"].data["coverage_redrive"][PRODUCER]


def _owners_settle(env, *owners: str) -> dict[str, Path]:
    """The producer integrates; each owner's tree is cut after it and the
    owner commits a test executing line 5 only."""
    _integrate(env, PRODUCER)
    trees = {}
    for o in owners:
        trees[o] = _owner_tree(env, o)
        _commit(trees[o], {f"src/{o}.test.ts": _covering(5)})
        env["st"].data["subtask_status"][o] = "complete"
    env["st"].save()
    return trees


# ---- the producer's side ---------------------------------------------------

def test_a_producer_with_a_planned_test_owner_is_deferred_not_redriven(env):
    base = _run_branch_sha(env)
    rec = _defer(env, OWNER)
    assert rec["final"] == "deferred"
    # The run-branch commit it was measured against, recorded now: once it
    # integrates, its branch's merge-base with the run branch is its tip.
    assert rec["deferred"] == {"owners": [OWNER], "base": base,
                               "prods": ["src/a.ts"]}
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec.get("drawn") is None and rec["rounds"] == []


def test_with_no_planned_test_owner_the_producer_is_redriven_as_before(env):
    # The successor is a fix, not a test owner: nothing changes.
    _plan(env, {PRODUCER: _spec("fix"), OWNER: _spec("fix", [PRODUCER])})
    _producer_settles_uncovered(env)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(PRODUCER), _recording(calls, work=lambda s, n: (
        _commit(env["tree"], {"src/a.test.ts": _covering(5, 6, 8)}))))
    rec = env["st"].data["coverage_redrive"][PRODUCER]
    assert [c[0] for c in calls] == [PRODUCER]
    assert "src/a.ts:5, src/a.ts:6, src/a.ts:8" in calls[0][1]
    assert rec["final"] == "covered" and "deferred" not in rec


def test_an_owner_that_already_settled_takes_no_deferral(env):
    _owned_plan(env, OWNER)
    env["st"].data["subtask_status"][OWNER] = "unconverged"
    _producer_settles_uncovered(env)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(PRODUCER), _recording(calls))
    rec = env["st"].data["coverage_redrive"][PRODUCER]
    assert [c[0] for c in calls] == [PRODUCER, PRODUCER]
    assert rec["final"] == "untested"


def test_a_producer_whose_lines_are_covered_is_covered_whatever_its_owners(
        env):
    _owned_plan(env, OWNER)
    _commit(env["tree"], {"src/a.ts": A_NEW,
                          "src/a.test.ts": _covering(5, 6, 8)})
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(PRODUCER), _recording(calls))
    rec = env["st"].data["coverage_redrive"][PRODUCER]
    assert calls == [] and rec["final"] == "covered"
    assert "deferred" not in rec


# ---- the owner's side -------------------------------------------------------

def test_the_owner_is_measured_for_the_producer_and_redriven_for_it(env):
    _defer(env, OWNER)
    trees = _owners_settle(env, OWNER)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(OWNER), _recording(calls, work=lambda s, n: (
        _commit(trees[OWNER], {"src/more.test.ts": _covering(6, 8)}))))
    recs = env["st"].data["coverage_redrive"]
    # The owner changed no production file: only the producer's lines,
    # measured on its tree against the producer's base, fire it.
    assert recs[OWNER]["rounds"][0]["uncovered"] == {}
    assert recs[OWNER]["rounds"][0]["owned"] == {PRODUCER: {
        "src/a.ts": [6, 8]}}
    assert [c[0] for c in calls] == [OWNER]
    note = calls[0][1]
    assert f"TESTS THE PLAN GIVES YOU for {PRODUCER}" in note
    assert (f"These lines {PRODUCER} changed are executed by no test: "
            "src/a.ts:6, src/a.ts:8") in note
    assert recs[OWNER]["final"] == "covered"
    assert recs[PRODUCER]["final"] == "covered"
    assert recs[PRODUCER]["settled_by"] == OWNER
    assert recs[PRODUCER]["uncovered"] == {}


def test_an_owner_whose_tests_cover_the_producer_settles_it_unredriven(env):
    _defer(env, OWNER)
    _integrate(env, PRODUCER)
    tree = _owner_tree(env, OWNER)
    _commit(tree, {"src/test-002.test.ts": _covering(5, 6, 8)})
    env["st"].data["subtask_status"][OWNER] = "complete"
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(OWNER), _recording(calls))
    recs = env["st"].data["coverage_redrive"]
    assert calls == []
    assert recs[PRODUCER]["final"] == "covered"
    assert recs[OWNER]["last"]["owned"][PRODUCER]["uncovered"] == {}


def test_an_owner_that_spends_its_rounds_leaves_the_producer_untested(env):
    _defer(env, OWNER)
    _owners_settle(env, OWNER)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(OWNER), _recording(calls))
    recs = env["st"].data["coverage_redrive"]
    assert [c[0] for c in calls] == [OWNER, OWNER]
    assert ("NOT ADDRESSED by round 1: lines it was asked to cover are "
            "still executed by no test: src/a.ts:6, src/a.ts:8") in calls[1][1]
    assert recs[OWNER]["final"] == "untested"
    assert recs[PRODUCER]["final"] == "untested"
    assert recs[PRODUCER]["uncovered"] == {"src/a.ts": [6, 8]}
    sec = env["leerie"]._format_pr_end_state_section(env["st"].data)
    assert f"- **{PRODUCER}**: `src/a.ts` lines 6, 8\n" in sec + "\n"


def test_an_owner_rolled_back_leaves_the_producer_untested(env):
    _defer(env, OWNER)
    trees = _owners_settle(env, OWNER)

    async def settle(sid, note):
        _commit(trees[OWNER], {"src/broken.test.ts": _covering(6, 8)})
        return {"subtask_id": sid, "status": "failed", "summary": "broke"}
    _redrive(env, _complete(OWNER), settle)
    recs = env["st"].data["coverage_redrive"]
    assert recs[OWNER]["final"] == "rolled_back"
    assert recs[PRODUCER]["final"] == "untested"
    assert recs[PRODUCER]["uncovered"] == {"src/a.ts": [6, 8]}


def test_two_owners_never_both_write_the_producers_test(env):
    rec = _defer(env, OWNER, OTHER_OWNER)
    assert rec["deferred"]["owners"] == [OWNER, OTHER_OWNER]
    trees = _owners_settle(env, OWNER, OTHER_OWNER)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(OWNER, OTHER_OWNER), _recording(
        calls, work=lambda s, n: _commit(
            trees[s], {f"src/{s}-more.test.ts": _covering(6, 8)})))
    recs = env["st"].data["coverage_redrive"]
    assert [c[0] for c in calls] == [OWNER]
    assert recs[OTHER_OWNER]["final"] == "covered"
    assert recs[PRODUCER]["final"] == "covered"
    assert recs[PRODUCER]["settled_by"] == OWNER


def test_a_second_owner_still_to_run_keeps_the_producer_deferred(env):
    _defer(env, OWNER, OTHER_OWNER)
    _owners_settle(env, OWNER)
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(OWNER), _recording(calls))
    recs = env["st"].data["coverage_redrive"]
    assert recs[OWNER]["final"] == "untested"
    assert recs[PRODUCER]["final"] == "deferred"


def test_a_deferral_no_owner_settled_is_listed_in_the_pr(env):
    _defer(env, OWNER)
    env["st"].data["subtask_status"][OWNER] = "unconverged"
    sec = env["leerie"]._format_pr_end_state_section(env["st"].data)
    assert (f"- **{PRODUCER}**: `src/a.ts` lines 5, 6, 8 — deferred to "
            f"{OWNER}, which did not settle it") in sec


def test_the_owners_measurement_for_the_producer_counts_its_files_only(env):
    _defer(env, OWNER)
    _integrate(env, PRODUCER)
    tree = _owner_tree(env, OWNER)
    # The owner also changes a production file of its own, and covers it:
    # it is changed since the producer's base, but it is not the producer's.
    _commit(tree, {"src/b.ts": "export const b = 1; // STMT\n",
                   "src/test-002.test.ts": _covering(5, 6, 8)
                   + "// covers src/b.ts:1\n"})
    env["st"].data["subtask_status"][OWNER] = "complete"
    _redrive(env, _complete(OWNER), _recording([]))
    owned = env["st"].data["coverage_redrive"][OWNER]["last"]["owned"]
    assert owned[PRODUCER]["prods"] == ["src/a.ts"]
    assert env["st"].data["coverage_redrive"][OWNER]["last"]["prods"] == [
        "src/b.ts"]


def test_an_open_typed_gap_is_deferred_and_settled_on_the_owners_tree(env):
    # The producer's lines are covered by its own test, but a `test_weak`
    # risk it reported is open: that fires too, and is deferred.
    _owned_plan(env, OWNER)
    _commit(env["tree"], {"src/a.ts": A_NEW,
                          "src/a.test.ts": _covering(5, 6, 8)})
    env["st"].data["risk_register"] = {PRODUCER: [{
        "kind": "untested_change", "detail": "the new branch is unasserted",
        "source": "implementer", "gap": "test_weak",
        "where_paths": ["src/a.ts"], "settle_by": "test",
        "addressed": False}]}
    calls: list[tuple[str, str]] = []
    _redrive(env, _complete(PRODUCER), _recording(calls))
    rec = env["st"].data["coverage_redrive"][PRODUCER]
    assert calls == []
    assert rec["final"] == "deferred" and rec["uncovered"] == {}
    assert [g["gap"] for g in rec["open_gaps"]] == ["test_weak"]
    # The owner writes a test importing the file, which passes: on its tree
    # the gap settles, so the owner is not re-driven and the producer is
    # covered.
    _owners_settle(env, OWNER)
    _redrive(env, _complete(OWNER), _recording(calls))
    recs = env["st"].data["coverage_redrive"]
    owned = recs[OWNER]["last"]["owned"][PRODUCER]
    assert [(g["gap"], g["settled"]) for g in owned["gaps"]] == [
        ("test_weak", True)]
    assert calls == []
    assert recs[PRODUCER]["final"] == "covered"
    assert recs[PRODUCER]["settled_by"] == OWNER


def test_an_owner_in_another_repository_takes_no_deferral(env, monkeypatch):
    # An owner's tree holds only its own repository's files.
    lr = env["leerie"]
    monkeypatch.setenv(lr.REPO_ALIASES_ENV, "app,docs")
    _plan(env, {PRODUCER: {**_spec("fix"), "repo": "app"},
                OWNER: {**_spec("test", [PRODUCER]), "repo": "app"},
                OTHER_OWNER: {**_spec("test", [PRODUCER]), "repo": "docs"}})
    assert lr._coverage_owners(env["run_dir"], env["st"], PRODUCER) == [
        OWNER]
    env["st"].data["subtask_status"][OWNER] = "complete"
    assert lr._coverage_owners(env["run_dir"], env["st"], PRODUCER) == []
