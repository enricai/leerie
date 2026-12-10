"""Tests for _run_final_conformance() — the whole-tree conformer pass on
the integrated staging worktree (DESIGN §6 *Worktree and integration
model*, final-tree pass paragraph).

This is the §9 conformer pointed at the merged tree with `DIFF_BASE`
set to the user's working branch instead of the run branch. Same
prompt, same schema, same advisory framing as the per-subtask phase.

The tests stub `leerie.claude_p` with a queue of canned results and
use a real on-disk staging worktree so the protected-path rollback
and the dirty-worktree observability exercise the real code paths.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import register_worker_transcript, relocate_into_run_repo
from tests.conftest import per_repo


@pytest.fixture(autouse=True)
def _restore_claude_p(leerie):
    """Snapshot leerie.claude_p before each test; restore after.

    The tests below rebind leerie.claude_p = _stub directly. Without
    this autouse fixture, the stub would leak into the shared
    session-scoped `leerie` fixture and break any later test that
    introspects the real claude_p."""
    original = leerie.claude_p
    yield
    leerie.claude_p = original


def _run(cmd, cwd, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, f"{cmd} failed in {cwd}: {r.stderr}"
    return r


@pytest.fixture
def env(leerie, tmp_path):
    """A real git repo with a .leerie run dir and a staging worktree
    branched off the run branch (which itself branched off `main`)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _run(["git", "init", "-q", "-b", "main"], cwd=repo)
    _run(["git", "config", "user.email", "t@t"], cwd=repo)
    _run(["git", "config", "user.name", "t"], cwd=repo)
    (repo / "README.md").write_text("# repo\n")
    _run(["git", "add", "-A"], cwd=repo)
    _run(["git", "commit", "-q", "-m", "initial"], cwd=repo)

    run_id = "fix-001-abcdef"
    run_branch = f"leerie/runs/{run_id}"
    _run(["git", "checkout", "-q", "-b", run_branch], cwd=repo)
    # Simulate the wave-integrated state: one commit on the run branch.
    (repo / "src.py").write_text("def f():\n    pass\n")
    _run(["git", "add", "-A"], cwd=repo)
    _run(["git", "commit", "-q", "-m", "wave-1: add f"], cwd=repo)

    # Move the primary checkout off the run branch before creating the
    # staging worktree on it — git refuses to check the same branch out
    # of two worktrees. This mirrors what the real orchestrator does:
    # `setup-run.sh` creates the staging worktree from a fresh process
    # that has not pre-checked-out the run branch.
    _run(["git", "checkout", "-q", "main"], cwd=repo)

    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "subtasks").mkdir(parents=True)
    (run_dir / "logs").mkdir()
    (leerie._run_worktrees(run_dir)).mkdir()
    staging = leerie._staging_path(run_dir)
    _run(["git", "worktree", "add", "-q", str(staging), run_branch],
         cwd=repo)

    State = leerie.State
    st = State(leerie_root, run_id)
    st.data = {
        "task": "x",
        "answers": {"source_of_truth": "codebase"},
        **per_repo(working_branch="main"),
    }
    st.save()
    # The run's own repository (DESIGN §6 *The run's own repository*):
    # the run branch and staging move there, and `base_sha` (the
    # conformer's DIFF_BASE) is recorded as the cut point.
    relocate_into_run_repo(leerie, st)

    caps = dict(leerie.DEFAULT_CAPS)
    models = {w: "sonnet" for w in leerie.WORKER_TYPES}
    efforts: dict[str, str | None] = {w: None for w in leerie.WORKER_TYPES}

    return {
        "leerie": leerie, "repo": repo, "staging": staging,
        "run_dir": run_dir, "st": st, "caps": caps, "models": models,
        "efforts": efforts, "run_branch": run_branch,
    }


def _clean_result(**overrides):
    """A conformer result that is well-formed and clean."""
    base = {
        "subtask_id": "_final",
        "rules_files_read": [],
        "rule_violations_fixed": [],
        "rule_violations_residual": [],
        "docs_updates": [],
        "tests_updates": [],
        "build": {"ran": False, "passed": False, "command": "(none)",
                  "summary": ""},
        "lint": {"ran": False, "passed": False, "command": "(none)",
                 "summary": ""},
        "tests": {"ran": False, "passed": False, "command": "(none)",
                  "summary": ""},
        "summary": "nothing to do",
        # DESIGN §9 *Evidence must be production-grounded*: the whole-tree
        # pass runs `check_production_evidence` on its result, so a
        # well-formed conformer result now carries this. Without it the
        # "clean" result below is not clean — it warns, which is the
        # behaviour `test_clean_result_without_evidence_warns` pins.
        "production_evidence": {
            "exercised": True,
            "how": "pytest -q",
            "observed": "6252 passed",
        },
    }
    base.update(overrides)
    return base


def _stub_claude_p(leerie_mod, queue, *, commits=None):
    """Patch leerie.claude_p to return queued results. `commits[i]` is
    an optional callable that mutates the staging worktree on the i-th
    call (before the stub returns) so protected-path / dirty-worktree
    paths can be exercised."""
    commits = commits or {}
    state = {"i": 0}

    async def _stub(**kwargs):
        i = state["i"]
        state["i"] += 1
        if i in commits:
            commits[i](Path(kwargs["cwd"]))
        if i < len(queue):
            return queue[i]
        # Out of canned responses — return a clean result so a runaway
        # loop bound by conformance_rounds exits cleanly rather than
        # hanging.
        return _clean_result()

    leerie_mod.claude_p = _stub
    return state


# --- skip conditions ------------------------------------------------------

@pytest.fixture(autouse=True)
def _restore_measure_axes(leerie):
    """Snapshot `leerie._measure_axes` before each test and restore after.

    Same hazard, same fix as `_restore_run_conformer` above: `_stub_measure_axes`
    rebinds the module attribute directly rather than via monkeypatch, so
    without this the stub leaks into the session-scoped `leerie` fixture and
    every later test in the run measures whatever the last stub returned.
    Caught by `test_clean_result_exits_after_one_round` passing in isolation
    and failing under batch collection — the classic tell.
    """
    original = leerie._measure_axes
    yield
    leerie._measure_axes = original

def test_skipped_when_staging_worktree_absent(env):
    c = env["leerie"]
    # Remove the staging worktree to trigger the skip branch.
    subprocess.run(["git", "worktree", "remove", "-f", str(env["staging"])],
                   cwd=env["st"].run_repo, capture_output=True, text=True,
                   check=True)
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    # No conformance block was written.
    assert "_final" not in (env["st"].data.get("conformance") or {})


def test_skipped_when_base_sha_absent(env):
    c = env["leerie"]
    env["st"].repo_set("base_sha", "")
    env["st"].save()
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert "_final" not in (env["st"].data.get("conformance") or {})


def test_skipped_on_resume_when_already_complete(env):
    """Resume idempotence: when `st.data["conformance"]["_final"]` is
    already populated, the pass short-circuits without spawning a
    worker. Without this guard, `resume` after the final pass
    completed would burn worker budget re-running the conformer and
    potentially overwrite a previously clean result with a different
    one. Mirrors the `completed_waves` gate in `phase_execute`."""
    c = env["leerie"]
    env["st"].data["conformance"] = {
        "_final": {"result": _clean_result(), "warnings": []},
    }
    env["st"].save()
    state = _stub_claude_p(c, [_clean_result()])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    # claude_p must not have been called.
    assert state["i"] == 0
    # The pre-existing block was not overwritten.
    block = env["st"].data["conformance"]["_final"]
    assert block["warnings"] == []


# --- happy path: clean result, single round, state written ----------------

def test_clean_result_writes_final_block(env):
    c = env["leerie"]
    state = _stub_claude_p(c, [_clean_result()])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    assert state["i"] == 1
    block = env["st"].data["conformance"]["_final"]
    assert block["result"] is not None
    assert block["result"]["subtask_id"] == "_final"
    assert block["warnings"] == []


def test_clean_result_without_evidence_warns(env):
    """Anti-vacuity partner to the test above, and the only BEHAVIOURAL
    coverage of the final pass's production-evidence check.

    Adding `production_evidence` to `_clean_result()` fixes CI; on its own it
    would merely silence the signal. Stripping the field from an otherwise
    identical result must produce the warning — that is what proves the
    fixture change reflects the check rather than hiding it.

    The whole-tree pass is where this matters most: on run `fa979580` it
    certified four inert fixes with `solution_defects: []` at confidence 8.5.
    Until now it was pinned only by source inspection
    (`test_final_conformance_checks_production_evidence`).
    """
    c = env["leerie"]
    result = _clean_result()
    del result["production_evidence"]
    _stub_claude_p(c, [result])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    warnings = env["st"].data["conformance"]["_final"]["warnings"]
    assert any("NO_PRODUCTION_EVIDENCE" in w for w in warnings), warnings


def test_baseline_and_recipe_sections_injected_into_prompt_when_present(env):
    """When a base-health baseline and a non-empty provision recipe are
    already recorded in state, both get formatted and appended to the
    final-conformer prompt (the `up.append(...)` branches guarded on
    `is not None`)."""
    c = env["leerie"]
    env["st"].data["conformance"] = {
        "_baseline": {"axes": {
            "build": {"ran": True, "measured": True, "passed": True},
            "lint": {"ran": True, "measured": True, "passed": True},
            "tests": {"ran": True, "measured": True, "passed": True},
        }, "red_axes": []},
    }
    env["st"].data["provision"] = {"recipe": [
        {"kind": "install", "command": ["npm", "ci"]}]}
    env["st"].save()

    prompts = []

    async def _stub(**kwargs):
        prompts.append(kwargs["user_prompt"])
        return _clean_result()
    c.claude_p = _stub

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    assert len(prompts) == 1
    assert "BASELINE:" in prompts[0]
    # `_format_provision_recipe_section` renders each recipe entry with a
    # `cwd:`/`timeout:` suffix; presence of that shape is the section.
    assert "cwd:" in prompts[0] and "timeout:" in prompts[0]
    # Advisory, not blocking: the result is still recorded.
    assert env["st"].data["conformance"]["_final"]["result"] is not None


# --- malformed output: surfaced as warning, loop breaks -------------------

def test_malformed_result_surfaces_warning(env):
    c = env["leerie"]
    # residual without files_read — cross-field invariant violation.
    # Uses the wire (pre-expansion) field name since this flows through
    # the real claude_p stub -> _expand_conformer_output path.
    bad = _clean_result(
        rule_violations=[{"status": "residual", "rule": "x",
                          "why_not_fixed": "y"}],
    )
    state = _stub_claude_p(c, [bad])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    assert state["i"] == 1
    block = env["st"].data["conformance"]["_final"]
    assert any("malformed" in w for w in block["warnings"])


# --- WorkerError (a crashed worker): recorded as warning, never raised -----

def test_worker_error_does_not_raise(env):
    c = env["leerie"]

    async def _stub(**kwargs):
        raise c.WorkerError("worker crashed")
    c.claude_p = _stub

    # Must not raise — advisory framing.
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("WorkerError" in w for w in block["warnings"])


def test_an_exhausted_worker_budget_stops_the_run(env):
    """#621: the budget is the operator's ceiling, not a crashed round. The
    real `bump_workers`, past the cap, stops the pass before any conformer
    runs — never a round warning the run continues from (DESIGN §13 *An
    exhausted budget stops the run*)."""
    c = env["leerie"]
    state = _stub_claude_p(c, [_clean_result()])
    caps = {**env["caps"], "max_total_workers": 0}

    with pytest.raises(c.WorkerBudgetExhausted,
                       match=r"worker budget exhausted \(0\)\. State saved; "
                             r"re-run with resume after raising "
                             r"--max-workers\."):
        asyncio.run(c._run_final_conformance(
            env["run_dir"], env["st"], caps, env["models"],
            env["efforts"]))

    assert state["i"] == 0
    assert env["st"].data["worker_count"] == 1
    assert "_final" not in (env["st"].data.get("conformance") or {})


# --- protected-path commit gets rolled back -------------------------------

def test_protected_path_commit_is_rolled_back(env):
    c = env["leerie"]

    def _bad_commit(wt: Path):
        (wt / ".leerie-marker").write_text("bad\n")
        # write to the actual .leerie/ via a relative-from-staging path.
        # The staging worktree is at repo/.leerie/runs/<id>/worktrees/staging,
        # so writing to wt/".leerie" creates a *new* nested .leerie which is
        # the protected-path the check guards. Easier: write top-level
        # .claude/settings.json which is protected at any level.
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "settings.json").write_text("{}\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m",
              "conformer: BAD touched protected path"], cwd=wt)

    state = _stub_claude_p(c, [_clean_result()], commits={0: _bad_commit})
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["staging"],
        capture_output=True, text=True).stdout.strip()

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["staging"],
        capture_output=True, text=True).stdout.strip()
    assert head_after == head_before, "rollback did not reset HEAD"
    block = env["st"].data["conformance"]["_final"]
    assert any("protected-path" in w for w in block["warnings"])
    assert state["i"] == 1  # loop broke after rollback


def test_round_regression_between_pre_and_post_is_warned(env):
    """A build that was passing at the top of the round (`pre`) and fails
    by the bottom (`post`) — introduced by the conformer's own edits
    during the round — is surfaced via `_round_axis_regressions`."""
    c = env["leerie"]
    env["caps"] = dict(env["caps"])
    env["caps"]["conformance_rounds"] = 1
    _stub_claude_p(c, [_clean_result()])
    _stub_measure_axes(c, [
        _passing_axis("build"),  # pre: green
        _failing_axis("build"),  # post: now red — a regression
    ])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("passed before your changes this round and fails after them"
               in w for w in block["warnings"]), block["warnings"]


# --- BLT-repetition feedback threading (mirrors the per-subtask phase) ----

def _bash_event(tid, cmd):
    return {"message": {"content": [
        {"type": "tool_use", "id": tid, "name": "Bash",
         "input": {"command": cmd}}]}}


def _result_event(tid, text):
    return {"message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def _write_log(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    register_worker_transcript(path)


def _stub_measure_axes(leerie_mod, seq):
    """Drive the orchestrator's own BLT measurement, which since the handover
    (DESIGN §9) OVERWRITES whatever the conformer self-reported. A test that
    needs a failing axis must fail it here — setting it on the worker's result
    no longer reaches any consumer. Call order is pre0, post0, pre1, post1...
    """
    calls = {"n": 0}

    async def _stub(tree, axes_map, st, caps, **kw):
        i = min(calls["n"], len(seq) - 1)
        calls["n"] += 1
        return dict(seq[i])
    leerie_mod._measure_axes = _stub
    return calls


def _failing_axis(axis="build", command="npm run build", summary="fail"):
    return {axis: {"ran": True, "measured": True, "passed": False,
                   "command": command, "summary": summary}}


def _passing_axis(axis="build", command="npm run build"):
    return {axis: {"ran": True, "measured": True, "passed": True,
                   "command": command, "summary": ""}}


def test_retry_after_background_injects_feedback_into_next_round(env):
    """When _emit_bash_axis_warnings detects an auto-backgrounded command
    followed by a retry (Pattern B) at the final, whole-tree conformer call
    site, that warning must be threaded into the next round's prompt."""
    c = env["leerie"]
    dirty = _clean_result(
        build={"ran": True, "passed": False, "command": "npm run build",
               "summary": "fail"})

    prompts: list[str] = []

    async def _stub(**kwargs):
        i = len(prompts)
        prompts.append(kwargs["user_prompt"])
        if i == 0:
            # Round 0's own transcript, discovered by
            # _emit_bash_axis_warnings after this round completes.
            _write_log(
                env["leerie"]._worker_log_path(
                    env["run_dir"], "final-conformer-r0", "conformer"),
                [_bash_event("a1", "npm test"),
                 _result_event("a1",
                               "Command running in background with ID: "
                               "bg42. Output is being written to: "
                               "/tmp/bg42.output"),
                 _bash_event("a2", "npm test"),
                 _result_event("a2", "42 tests passed")])
            return dirty
        return _clean_result()

    c.claude_p = _stub
    # Round 0 must be non-clean for a round 1 to happen at all, and since the
    # handover that has to come from the ORCHESTRATOR's measurement — the
    # worker's own `dirty` build above is overwritten before any consumer
    # reads it. Order is pre0, post0, pre1, post1.
    _stub_measure_axes(c, [_failing_axis(), _failing_axis(), {}, {}])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    assert len(prompts) >= 2, "expected at least 2 final-conformer rounds"
    assert not any("auto-backgrounded" in p for p in prompts[:1]), \
        "round 0's own prompt should carry no prior-round feedback"
    assert any("TEST_CMD auto-backgrounded (bash_id=bg42)" in p
               for p in prompts[1:]), \
        f"round 1's prompt should carry the retry feedback; " \
        f"prompts={prompts!r}"


# --- timeout: caught, recorded as warning, loop breaks --------------------

def test_timeout_expired_breaks_with_warning(env):
    c = env["leerie"]

    async def _stub(**kwargs):
        raise subprocess.TimeoutExpired(cmd="claude -p", timeout=5400)
    c.claude_p = _stub

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("timed out" in w for w in block["warnings"]), block["warnings"]


# --- unprefixed commit subject: warned, not rolled back --------------------

def test_unprefixed_commit_subject_warns(env):
    c = env["leerie"]

    def _bad_subject_commit(wt: Path):
        (wt / "notes.md").write_text("notes\n")
        _run(["git", "add", "-A"], cwd=wt)
        # deliberately missing the mandatory `conformer:` prefix
        _run(["git", "commit", "-q", "-m", "fix a thing"], cwd=wt)

    state = _stub_claude_p(
        c, [_clean_result()], commits={0: _bad_subject_commit})

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("missing `conformer:` prefix" in w for w in block["warnings"]), \
        block["warnings"]
    assert any("fix a thing" in w for w in block["warnings"])
    # An unprefixed subject is advisory only — the loop does not break here,
    # and a well-formed clean result still terminates the round.
    assert state["i"] == 1


# --- I1: the final conformer leaves staging clean (DESIGN §8 *A worker
# leaves its tree clean*). Rewritten from the advisory "left N uncommitted
# change(s)" warning, which left the edit in the tree that ships. ----------

def test_final_conformer_reasked_commits_and_round_completes(env,
                                                             monkeypatch):
    c = env["leerie"]
    monkeypatch.setattr(c, "_log_session_id", lambda p: "sess-final")
    seen: list[dict] = []

    def _leave(wt: Path):
        (wt / "README.md").write_text("# repo, documented\n")

    def _commit(wt: Path):
        _run(["git", "commit", "-q", "-am", "conformer: docs"], cwd=wt)
    state = _stub_claude_p(c, [_clean_result(), _clean_result()],
                           commits={0: _leave, 1: _commit})
    real = c.claude_p

    async def spy(**kw):
        seen.append(kw)
        return await real(**kw)
    c.claude_p = spy
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert state["i"] == 2
    assert seen[1]["resume_session"] == "sess-final"
    assert seen[1]["sid"] == "final-conformer-r0-clean1"
    assert "     M README.md" in seen[1]["user_prompt"]
    assert (env["staging"] / "README.md").read_text() == \
        "# repo, documented\n"
    assert _run(["git", "status", "--porcelain"],
                cwd=env["staging"]).stdout == ""
    assert "unclean_trees" not in env["st"].data


def test_final_conformer_left_dirty_is_rolled_back_and_unconverged(
        env, monkeypatch):
    c = env["leerie"]
    monkeypatch.setattr(c, "_log_session_id", lambda p: "sess-final")
    before = _run(["git", "rev-parse", "HEAD"],
                  cwd=env["staging"]).stdout.strip()

    def _commit_and_leave(wt: Path):
        (wt / "src.py").write_text("def f():\n    return 1\n")
        _run(["git", "commit", "-q", "-am", "conformer: fix f"], cwd=wt)
        (wt / "helper.py").write_text("H = 1\n")
    state = _stub_claude_p(c, [_clean_result()],
                           commits={0: _commit_and_leave})
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert state["i"] == 3                      # the worker + 2 re-asks
    assert _run(["git", "rev-parse", "HEAD"],
                cwd=env["staging"]).stdout.strip() == before
    assert not (env["staging"] / "helper.py").exists()
    block = env["st"].data["conformance"]["_final"]
    assert any("left its tree unclean" in w and "?? helper.py" in w
               for w in block["warnings"]), block["warnings"]
    assert env["st"].data["unclean_trees"][
        "final conformer:round 0"]["lines"] == ["?? helper.py"]
    (row,) = env["st"].data["round_rollbacks"]
    assert (row["worker"], row["label"]) == ("final conformer", "round 0")
    assert row["pre_sha"] == before and "?? helper.py" in row["reason"]
    assert row["post_sha"] not in ("", before)
    assert c._decide_outcome(env["st"], any_commits=True) == "unconverged"


# --- clobbered owned files: strict mode rolls back and blocks --------------

def test_clobbered_owned_file_strict_mode_rolls_back_and_blocks(env):
    c = env["leerie"]
    env["caps"] = dict(env["caps"])
    env["caps"]["strict_conformer"] = True

    def _clobber(wt: Path):
        # src.py was added by the implementer's wave-1 commit (owned set is
        # working_branch..staging_before, i.e. main..run_branch). Deleting
        # it here is the data-loss signature the guard exists to catch.
        (wt / "src.py").unlink()
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: oops"], cwd=wt)

    state = _stub_claude_p(c, [_clean_result()], commits={0: _clobber})
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["staging"],
        capture_output=True, text=True).stdout.strip()

    with pytest.raises(SystemExit):
        asyncio.run(c._run_final_conformance(
            env["run_dir"], env["st"], env["caps"], env["models"],
            env["efforts"]))

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["staging"],
        capture_output=True, text=True).stdout.strip()
    assert head_after == head_before, "strict rollback did not reset HEAD"
    assert (env["staging"] / "src.py").exists(), (
        "the clobbered implementer file must be restored")
    (row,) = env["st"].data["round_rollbacks"]
    assert "strict mode" in row["reason"] and "src.py" in row["reason"]

    block = env["st"].data["conformance"]["_final"]
    assert block["blocked"] is True
    assert any("reverted/deleted" in w for w in block["warnings"])
    assert any("rolled conformer commits back" in w for w in block["warnings"])
    assert state["i"] == 1  # loop broke after strict rollback


def test_clobbered_owned_file_advisory_when_not_strict(env):
    """Same clobber, but without --strict-conformer: surfaced as a warning
    and left in place (no rollback, no die())."""
    c = env["leerie"]
    assert not env["caps"].get("strict_conformer")

    def _clobber(wt: Path):
        (wt / "src.py").unlink()
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: oops"], cwd=wt)

    state = _stub_claude_p(c, [_clean_result()], commits={0: _clobber})

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("reverted/deleted" in w for w in block["warnings"])
    assert not (env["staging"] / "src.py").exists(), (
        "advisory mode must not restore the clobbered file")


# --- final_blocked: strict-conformer residuals die() ------------------------

def test_strict_conformer_residuals_die(env):
    c = env["leerie"]
    env["caps"] = dict(env["caps"])
    env["caps"]["strict_conformer"] = True
    env["caps"]["conformance_rounds"] = 1

    dirty_result = _clean_result(
        rule_violations=[
            {"status": "residual", "rule": "no-console", "file": "a.py",
             "line": 1, "why_not_fixed": "pre-existing"}],
        rules_files_read=["README.md"],
    )
    _stub_claude_p(c, [dirty_result] * 2)

    with pytest.raises(SystemExit):
        asyncio.run(c._run_final_conformance(
            env["run_dir"], env["st"], env["caps"], env["models"],
            env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert block["blocked"] is True


# --- completeness gate: an unfixed actionable defect is residual, no die() --

def test_completeness_gate_actionable_defect_is_residual_not_a_stop(env):
    """DESIGN §9, final-tree pass: a defect still unfixed after the last
    round is recorded for the delivery re-drive and the outcome; the pass
    returns instead of die()ing, and does not mark itself blocked."""
    c = env["leerie"]

    defective = _clean_result(solution_defects=[
        {"kind": "unhandled_case", "where": "src.py:10",
         "concrete_case": "empty input list", "actionable": True},
    ])
    _stub_claude_p(c, [defective] * env["caps"]["conformance_rounds"])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert block["blocked"] is False
    assert [d["concrete_case"] for d in block["residual_defects"]] == [
        "empty input list"]


def test_completeness_gate_advisory_when_skip_flag_set(env):
    """--skip-completeness-check demotes an actionable defect to advisory:
    surfaced as a warning, run not blocked, no die()."""
    c = env["leerie"]
    env["st"].data["skip_completeness_check"] = True
    env["st"].save()

    defective = _clean_result(solution_defects=[
        {"kind": "unhandled_case", "where": "src.py:10",
         "concrete_case": "empty input list", "actionable": True},
    ])
    _stub_claude_p(c, [defective])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert block["blocked"] is False
    assert any("skip-completeness-check" in w for w in block["warnings"])


# --- residuals get summarized into warnings -------------------------------

def test_failing_axis_summarized_into_warnings(env):
    c = env["leerie"]
    failing = _clean_result(
        rules_files_read=["README.md"],
        build={"ran": True, "passed": False, "command": "make",
               "summary": "compile error in src.py"},
    )
    _stub_claude_p(c, [failing] * env["caps"]["conformance_rounds"])
    _stub_measure_axes(c, [_failing_axis(command="make", summary=
                                         "compile error in src.py")])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    block = env["st"].data["conformance"]["_final"]
    assert any("build-failed" in w for w in block["warnings"]), \
        f"warnings = {block['warnings']}"


# ---------------------------------------------------------------------------
# _final_conformance_payload — the PR-writer payload surfacing helper
# ---------------------------------------------------------------------------

# The tree the stub records were measured on, passed as the shipping tree:
# the payload states a record only of the tree that ships.
_TREE = "d53e7b829860763f0a7621e3c64af79966e71cfe"


class _StatePayload:
    """Minimal stand-in for State for _final_conformance_payload, which
    only reads `data`."""

    def __init__(self, data: dict):
        self.data = data


def test_payload_none_when_block_absent(leerie):
    st = _StatePayload({})
    assert leerie._final_conformance_payload(st, _TREE) is None


def test_payload_none_when_clean(leerie):
    st = _StatePayload({"conformance": {"_final": {
        "result": _clean_result(), "warnings": [],
    }}})
    assert leerie._final_conformance_payload(st, _TREE) is None


def test_payload_surfaces_residuals(leerie):
    res = _clean_result(
        rules_files_read=["README.md"],
        rule_violations_residual=[
            {"rule": "no print statements", "why_not_fixed": "user-facing UI"},
        ],
    )
    st = _StatePayload({"conformance": {"_final": {
        "result": res, "warnings": [], "tree_sha": _TREE,
    }}})
    out = leerie._final_conformance_payload(st, _TREE)
    assert out is not None
    assert out["residuals"] == [{"rule": "no print statements",
                                 "why_not_fixed": "user-facing UI"}]
    assert out["failed_axes"] == []


def test_payload_surfaces_failed_axes(leerie):
    res = _clean_result(
        lint={"ran": True, "passed": False, "command": "ruff check .",
              "summary": "src.py:5: E501 line too long"},
    )
    st = _StatePayload({"conformance": {"_final": {
        "result": res, "warnings": [], "tree_sha": _TREE,
    }}})
    out = leerie._final_conformance_payload(st, _TREE)
    assert out is not None
    assert out["failed_axes"] == [{
        "axis": "lint",
        "command": "ruff check .",
        "summary": "src.py:5: E501 line too long",
    }]


def test_payload_surfaces_warnings(leerie):
    st = _StatePayload({"conformance": {"_final": {
        "result": None, "tree_sha": _TREE,
        "warnings": ["final conformer round 0: WorkerError: budget"],
    }}})
    out = leerie._final_conformance_payload(st, _TREE)
    assert out is not None
    assert out["warnings"] == [
        "final conformer round 0: WorkerError: budget"]


def test_payload_truncates_when_over_cap(leerie):
    """`_final_conformance_payload` keeps the JSON-serialized field
    under `PR_WRITER_FINAL_CONFORMANCE_MAX_BYTES` by dropping warnings
    (and then residuals) from the tail. At least one of each is kept
    so the worker still sees that drift was present, and a
    `truncated: True` marker is added so the prompt can mention the
    cut-off honestly."""
    big_warning = "x" * 600  # ~600 bytes per warning, 50 of them = 30 KB
    res = _clean_result(
        rules_files_read=["README.md"],
        rule_violations_residual=[
            {"rule": f"rule-{i}", "why_not_fixed": "y" * 200}
            for i in range(20)
        ],
    )
    st = _StatePayload({"conformance": {"_final": {
        "result": res, "tree_sha": _TREE,
        "warnings": [f"{big_warning} ({i})" for i in range(50)],
    }}})
    out = leerie._final_conformance_payload(st, _TREE)
    assert out is not None
    import json as _json
    serialized = _json.dumps(out, separators=(",", ":")).encode("utf-8")
    assert len(serialized) <= leerie.PR_WRITER_FINAL_CONFORMANCE_MAX_BYTES
    assert out.get("truncated") is True
    # At least one of each kept so the worker still sees there was drift.
    assert len(out["residuals"]) >= 1
    assert len(out["warnings"]) >= 1


# ---------------------------------------------------------------------------
# Wiring: the call site lives between phase_execute and phase_finalize
# ---------------------------------------------------------------------------

def test_run_final_conformance_called_between_execute_and_finalize(leerie):
    """Coupling test: `_run_phases` must call `_run_final_conformance`
    *after* `phase_execute` and *before* `phase_finalize`. If anyone
    moves the call, this test surfaces it as a real change."""
    import inspect
    src = inspect.getsource(leerie._run_phases)
    exec_idx = src.find("await phase_execute(")
    final_idx = src.find("await _run_final_conformance(")
    # The delivering path's finalize, the last: a run of several
    # repositories finalizes earlier, on a path that runs no conformance.
    finalize_idx = src.rfind("await phase_finalize(")
    assert exec_idx != -1, "phase_execute call missing"
    assert final_idx != -1, "_run_final_conformance call missing"
    assert finalize_idx != -1, "phase_finalize call missing"
    assert exec_idx < final_idx < finalize_idx, (
        "ordering broken: final conformance must run between execute "
        "and finalize")


def test_rerun_on_resume_when_the_recorded_pass_was_blocked(env):
    """B3: `_final` is the resume sentinel only for a pass that cleared. A
    `blocked: true` record (the run stopped with "fix and resume") must not
    short-circuit the resumed run — the pass runs again and its new result
    replaces the blocked one."""
    c = env["leerie"]
    env["st"].data["conformance"] = {
        "_final": {"result": None, "warnings": ["old"], "blocked": True},
    }
    env["st"].save()
    state = _stub_claude_p(c, [_clean_result()])

    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))

    assert state["i"] == 1, "a blocked final pass must run again on resume"
    block = env["st"].data["conformance"]["_final"]
    assert block["blocked"] is False
    assert block["warnings"] != ["old"]


def test_cleared_record_with_blocked_false_still_skips(env):
    """The other side of the same rule, with the key present and false."""
    c = env["leerie"]
    env["st"].data["conformance"] = {
        "_final": {"result": _clean_result(), "warnings": [],
                   "blocked": False},
    }
    env["st"].save()
    state = _stub_claude_p(c, [_clean_result()])
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert state["i"] == 0


def test_axes_are_measured_beside_the_rounds_transcript_never_in_it(env):
    """DESIGN §8 *What a worker ran is read from its own transcript*."""
    c = env["leerie"]
    env["caps"] = dict(env["caps"])
    env["caps"]["conformance_rounds"] = 1
    _stub_claude_p(c, [_clean_result()])
    paths = []

    async def _rec(tree, axes_map, st, caps, **kw):
        paths.append(kw.get("log_path"))
        return dict(_passing_axis("build"))
    c._measure_axes = _rec
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert paths, "the phase measured nothing"
    assert set(paths) == {env["run_dir"] / "logs"
                          / "final-conformer-r0-axes.log"}
    assert c._worker_log_path(env["run_dir"], "final-conformer-r0",
                              "conformer") not in paths


def test_a_round_that_deletes_a_test_file_it_reports_is_not_malformed(env):
    """#1044: the final conformer deletes a test file on staging, commits,
    and reports the deletion (wire `file_updates`). The path is missing
    because the round removed it, read from git through the run
    repository: the result is the pass's, with no malformed-result
    warning."""
    c = env["leerie"]
    staging = env["staging"]
    (staging / "tests").mkdir()
    (staging / "tests" / "test_old.py").write_text("def test_x(): pass\n")
    _run(["git", "add", "-A"], cwd=staging)
    _run(["git", "commit", "-q", "-m", "wave-1: add test"], cwd=staging)

    def deletes(wt: Path):
        _run(["git", "rm", "-q", "tests/test_old.py"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: drop test"], cwd=wt)
    entry = {"kind": "tests", "path": "tests/test_old.py",
             "reason": "Deleted: it tested the reverted change."}
    state = _stub_claude_p(c, [_clean_result(file_updates=[entry])],
                           commits={0: deletes})
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert state["i"] >= 1
    assert not (staging / "tests" / "test_old.py").exists()
    block = env["st"].data["conformance"]["_final"]
    assert [w for w in block["warnings"] if "malformed" in w] == [], \
        block["warnings"]
    assert block["result"]["tests_updates"] == [
        {"path": entry["path"], "reason": entry["reason"]}]
