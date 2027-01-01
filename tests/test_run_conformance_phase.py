"""Tests for the orchestrator-level conformance phase loop —
_run_conformance_phase() in leerie.py (DESIGN §9 *Post-work
conformance*).

The phase is advisory: it never raises and never returns a status that
fails the subtask. All failure modes (malformed conformer output,
WorkerError, protected-path violations on conformer commits,
criteria-lock mismatch, exhausted rounds) surface as `warnings` entries.

The tests stub `_run_conformer` with a queue of canned results and use a
real git worktree on disk so the criteria-lock and check_diff_scope
re-runs against the conformer's commits exercise the real code paths.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path


def _stub_measure_axes(leerie_mod, axes):
    """Make the orchestrator's own BLT measurement return `axes`.

    Since the handover (DESIGN §9) the orchestrator measures build/lint/test
    itself and OVERWRITES whatever the conformer self-reported, so a test that
    wants a failing axis has to fail it here — setting it on the worker's
    result no longer reaches any consumer, which is the point of the change.
    """
    seq = axes if isinstance(axes, list) else None
    calls = {"n": 0}

    async def _stub(tree, axes_map, st, caps, **kw):
        if seq is None:
            return dict(axes)
        i = min(calls["n"], len(seq) - 1)
        calls["n"] += 1
        return dict(seq[i])
    leerie_mod._measure_axes = _stub
    return calls


def _failing_axis(axis="build", command="make", summary="oops"):
    return {axis: {"ran": True, "measured": True, "passed": False,
                   "command": command, "summary": summary}}


def _write_log(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    register_worker_transcript(path)


def _bash_event(tid, cmd):
    return {"message": {"content": [
        {"type": "tool_use", "id": tid, "name": "Bash",
         "input": {"command": cmd}}]}}


def _result_event(tid, text):
    return {"message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text}]}}

import pytest

from tests.conftest import register_worker_transcript, relocate_into_run_repo


# --- shared fixtures -------------------------------------------------------

def _run(cmd, cwd, check=True):
    """Run a git command, asserting success unless check=False."""
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, f"{cmd} failed in {cwd}: {r.stderr}"
    return r


@pytest.fixture
def env(leerie, tmp_path):
    """A real git repo with a .leerie run dir, one subtask worktree
    branched off a 'run branch', and the criteria locked.

    Returns a dict of every path / object the phase needs to run."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _run(["git", "init", "-q", "-b", "main"], cwd=repo)
    _run(["git", "config", "user.email", "t@t"], cwd=repo)
    _run(["git", "config", "user.name", "t"], cwd=repo)
    (repo / "README.md").write_text("# repo\n")
    _run(["git", "add", "-A"], cwd=repo)
    _run(["git", "commit", "-q", "-m", "initial"], cwd=repo)

    # The "run branch" the implementer branched off of.
    run_id = "fix-001-abcdef"
    run_branch = f"leerie/runs/{run_id}"
    _run(["git", "checkout", "-q", "-b", run_branch], cwd=repo)

    # Set up .leerie coordination state first so the subtask worktree
    # can live where _settle_subtask looks for it
    # (`_subtask_worktree_path(leerie_dir, sid)`).
    sid = "t1"
    subtask_branch = f"leerie/subtasks/{run_id}/{sid}"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "subtasks").mkdir(parents=True)
    (run_dir / "criteria").mkdir()
    (run_dir / "logs").mkdir()
    (leerie._run_worktrees(run_dir)).mkdir()
    worktree = leerie._subtask_worktree_path(run_dir, sid)
    _run(["git", "worktree", "add", "-q", "-b", subtask_branch,
          str(worktree), run_branch], cwd=repo)

    # Simulate an implementer commit on the subtask branch.
    (worktree / "src.py").write_text("def f():\n    pass\n")
    _run(["git", "add", "-A"], cwd=worktree)
    _run(["git", "commit", "-q", "-m", "implementer: add f()"], cwd=worktree)

    (run_dir / "criteria" / f"{sid}.md").write_text(
        "# Criteria\n- f() returns None\n")
    subtask = {"id": sid, "files_likely_touched": ["src.py"]}
    (run_dir / "subtasks" / f"{sid}.json").write_text(json.dumps(subtask))

    State = leerie.State
    st = State(leerie_root, run_id)
    st.data = {"task": "x", "answers": {"source_of_truth": "codebase"}}
    st.save()
    # A measurement checks the subtask's tip out in a tree of the run's
    # measurement pool, from the run's own repository.
    relocate_into_run_repo(leerie, st)

    caps = dict(leerie.DEFAULT_CAPS)
    models = {w: "sonnet" for w in leerie.WORKER_TYPES}
    # No --effort pinned for these tests — predates the effort selector
    # and exercises the "inherit Claude default" branch.
    efforts: dict[str, str | None] = {}

    return {
        "leerie": leerie, "repo": repo, "worktree": worktree,
        "sid": sid, "subtask": subtask, "run_dir": run_dir, "st": st,
        "caps": caps, "models": models, "efforts": efforts,
        "run_branch": run_branch,
    }


def _stub_run_conformer(leerie_mod, results_queue, *, commits=None):
    """Patch leerie._run_conformer to return queued results in order. If
    `commits` is provided, the matching index's stub also writes a file
    and commits it to the worktree before returning."""
    commits = commits or {}
    state = {"i": 0, "feedbacks": []}

    async def _stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                    *, rules_files, diff_base,
                    extra_feedback=None, **_kw):
        i = state["i"]
        state["i"] += 1
        state["feedbacks"].append(extra_feedback)
        action = commits.get(i)
        if action is not None:
            action(Path(worktree))
        return results_queue[i] if i < len(results_queue) else None

    leerie_mod._run_conformer = _stub
    return state


def _clean_result(sid="t1", **overrides):
    """A conformer result that is well-formed and clean (no residuals,
    no failing build/lint/tests)."""
    base = {
        "subtask_id": sid,
        "rules_files_read": [],
        "rule_violations_fixed": [],
        "rule_violations_residual": [],
        "docs_updates": [],
        "tests_updates": [],
        "build": {"ran": False, "passed": False, "command": "", "summary": ""},
        "lint": {"ran": False, "passed": False, "command": "", "summary": ""},
        "tests": {"ran": False, "passed": False, "command": "", "summary": ""},
        "summary": "nothing to do",
    }
    base.update(overrides)
    return base


# --- happy path: clean result, no warnings, single round -------------------

def test_clean_result_exits_after_one_round(env, monkeypatch):
    c = env["leerie"]
    state = _stub_run_conformer(c, [_clean_result()])

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == 1
    assert res is not None
    assert warnings == []


def test_a_test_file_the_implementer_deleted_is_not_handed_to_the_tests_axis(
        env, monkeypatch):
    """#1501: the implementer deletes a test file the run branch held and
    adds another. The scoped tests command and the subtask's own tests name
    only the file the tree holds — a deleted file handed to the runner
    (`pytest tests/test_gone.py` exits 4) reads red on every round."""
    c = env["leerie"]
    wt, rb = env["worktree"], env["run_branch"]
    # The run branch holds a test file (the fixture's branches already live
    # in the run's repository, which the subtask tree shares).
    (wt / "tests").mkdir()
    (wt / "tests" / "test_gone.py").write_text("def test_x():\n    pass\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "run branch: a test"], cwd=wt)
    _run(["git", "update-ref", f"refs/heads/{rb}", "HEAD"], cwd=wt)
    (wt / "tests" / "test_new.py").write_text("def test_y():\n    pass\n")
    _run(["git", "rm", "-q", "tests/test_gone.py"], cwd=wt)
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "implementer: replace the test"],
         cwd=wt)
    monkeypatch.setattr(c, "resolve_blt", lambda *a, **k: {
        "build": "", "lint": "", "test": "pytest"})
    monkeypatch.setattr(c, "resolve_blt_scoped", lambda *a, **k: {
        "test": "pytest {test_files}"})
    seen: list[tuple[dict, list]] = []

    async def _capture(tree, axes_map, st, caps, **kw):
        seen.append((dict(axes_map), list(kw.get("own_tests") or [])))
        return {}
    monkeypatch.setattr(c, "_measure_axes", _capture)
    _stub_run_conformer(c, [_clean_result()])

    asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert seen, "the phase measured nothing"
    for axes_map, own in seen:
        assert axes_map.get("tests") == "pytest tests/test_new.py"
        assert own == ["tests/test_new.py"]


# --- malformed output: surfaced as warning, loop breaks --------------------

def test_malformed_result_breaks_loop_with_warning(env):
    c = env["leerie"]
    # residual without files_read — cross-field invariant violation.
    bad = _clean_result(rule_violations_residual=[{"rule": "x",
                                                   "why_not_fixed": "y"}])
    state = _stub_run_conformer(c, [bad])

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == 1  # loop did not retry on malformed output
    assert any("malformed" in w for w in warnings)
    # Everything except the orchestrator-added keys is the worker's
    # payload verbatim — the malformed result is still what gets
    # surfaced. The orchestrator additions are the measured BLT axes
    # and `conformer_repair_rolled_back` (a result that failed the
    # honesty validator has no trustworthy repair records; see
    # test_malformed_result_neutralizes_repair_records).
    _orch_keys = ("build", "lint", "tests", "conformer_repair_rolled_back")
    assert {k: v for k, v in res.items() if k not in _orch_keys} \
        == {k: v for k, v in bad.items() if k not in _orch_keys}
    assert res.get("conformer_repair_rolled_back") is True
    # The axes, however, are the ORCHESTRATOR's measurement, not the worker's
    # claim — this path `break`s before the tail apply, so it used to carry
    # self-reported axes into _summarize_residuals, the persisted entry, and
    # strict-mode _conformance_clean.
    for axis in ("build", "lint", "tests"):
        assert "measured" in res[axis], (
            f"{axis} still carries the worker's self-report on the "
            "malformed-result break path")


# --- crash (None): surfaced as warning, loop breaks -----------------------

def test_worker_crash_surfaces_as_warning(env):
    c = env["leerie"]
    state = _stub_run_conformer(c, [None])

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == 1
    assert res is None
    assert any("crashed" in w for w in warnings)


# --- PID cgroup exhaustion (N22): the diagnostic must survive into the
# recorded warnings, not collapse into the generic "worker crashed" text ---

def test_pid_exhaustion_attaches_pids_stat_to_warnings(env):
    c = env["leerie"]

    async def _stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                    *, rules_files, diff_base,
                    extra_feedback=None, **_kw):
        raise c.PidExhaustedError(
            "worker t1-conformer exhausted its PID cgroup "
            "(pids.current=2048/2048, fork denials=7); every "
            "shell-spawning tool call fails with EAGAIN")

    c._run_conformer = _stub

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert res is None
    assert any("pids.current=2048/2048" in w for w in warnings)
    assert any("PID cgroup" in w for w in warnings)
    # Not swallowed as a generic crash — the diagnostic must be visible.
    assert not any(w == "conformer round 0: worker crashed; phase "
                        "surfaced as advisory" for w in warnings)


def test_run_conformer_reraises_pid_exhausted_error(env, monkeypatch):
    """`_run_conformer` itself must re-raise `PidExhaustedError` — not
    swallow it under the generic `except WorkerError` (of which it is a
    subclass) the way an ordinary crashed worker is swallowed."""
    c = env["leerie"]

    async def _fake_claude_p(*args, **kwargs):
        raise c.PidExhaustedError(
            "worker t1-conformer exhausted its PID cgroup "
            "(pids.current=2048/2048, fork denials=7); every "
            "shell-spawning tool call fails with EAGAIN")

    monkeypatch.setattr(c, "claude_p", _fake_claude_p)

    with pytest.raises(c.PidExhaustedError, match="pids.current=2048/2048"):
        asyncio.run(c._run_conformer(
            env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
            env["st"], env["models"], {"conformer": None}, rules_files=[],
            blt_results={}, blt_scope="off",
            diff_base=env["run_branch"]))


# --- protected path: conformer commits get rolled back --------------------

def test_protected_path_commit_is_rolled_back(env):
    c = env["leerie"]

    def _bad_commit(wt: Path):
        """Simulate a conformer that wrote to .claude/ — a protected path."""
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "x").write_text("bad\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m",
              "conformer: BAD touched protected path"], cwd=wt)

    state = _stub_run_conformer(c, [_clean_result()], commits={0: _bad_commit})
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["worktree"],
        capture_output=True, text=True).stdout.strip()

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    # The protected-path commit must be gone from HEAD after rollback.
    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["worktree"],
        capture_output=True, text=True).stdout.strip()
    assert head_after == head_before, "rollback didn't reset HEAD"
    assert any("protected-path" in w for w in warnings)
    assert state["i"] == 1  # loop broke after rollback


# --- clobber-survival guard (DESIGN §9) -----------------------------------

def _clobber_impl_file(wt: Path):
    """Simulate a conformer that reverted an implementer-owned file to the
    base version (deletes the implementer's content) and commits it — the
    data-loss signature."""
    (wt / "src.py").unlink()  # implementer added src.py; base didn't have it
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "conformer: revert src.py"], cwd=wt)


def test_strict_mode_clobber_blocks_even_when_blt_clean(env):
    """A clobber under --strict-conformer must block the subtask even
    though the conformer's own result is BLT-clean with no residuals —
    it is the severest residual, so it blocks like any other strict one."""
    c = env["leerie"]
    env["caps"]["strict_conformer"] = True
    state = _stub_run_conformer(
        c, [_clean_result()], commits={0: _clobber_impl_file})

    res, warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    # Blocked despite a clean conformer result.
    assert blocked is not None
    assert "clobber" in blocked.lower() or "reverted/deleted" in blocked
    assert "src.py" in blocked
    assert any("reverted/deleted" in w for w in warnings)
    # And the clobber was rolled back (implementer's src.py restored).
    assert (env["worktree"] / "src.py").exists()


def test_advisory_mode_clobber_warns_but_does_not_block(env):
    """In advisory (default) mode a clobber only warns — no block, no
    auto-rollback (a legit revert-to-base is indistinguishable from a
    clobber, and the phase is advisory by design)."""
    c = env["leerie"]
    assert env["caps"].get("strict_conformer") in (None, False)
    state = _stub_run_conformer(
        c, [_clean_result()], commits={0: _clobber_impl_file})

    res, warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert blocked is None  # advisory: never blocks
    assert any("reverted/deleted" in w for w in warnings)


# --- rounds cap is respected ----------------------------------------------

@pytest.mark.covers("cap:conformance_rounds")
def test_rounds_cap_respected_with_residuals(env):
    """If the conformer keeps returning a clean-looking result that the
    orchestrator considers non-clean (e.g. build failed), the loop runs
    up to `caps[conformance_rounds]` times. Residuals are surfaced as
    warnings; nothing escalates to failed/blocked."""
    c = env["leerie"]
    failing = _clean_result(
        rules_files_read=["README.md"],
        rule_violations_residual=[{"rule": "r", "why_not_fixed": "still bad"}],
        build={"ran": True, "passed": False, "command": "make",
               "summary": "oops"},
    )
    state = _stub_run_conformer(c, [failing, failing, failing, failing])
    # The failing axis must come from the ORCHESTRATOR now — a self-reported
    # one is overwritten before any consumer sees it.
    _stub_measure_axes(c, _failing_axis())

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == env["caps"]["conformance_rounds"]
    assert any("rule-residual" in w for w in warnings)
    assert any("build-failed" in w for w in warnings)
    assert _blocked is None      # exhaustion is advisory (DESIGN §9)


# --- the phase never returns failure --------------------------------------

def test_phase_never_returns_failed_status(env):
    """No matter what the conformer does, _run_conformance_phase returns
    (result_or_none, warnings_list) — never a status that could escalate
    the subtask to failed/blocked."""
    c = env["leerie"]
    # Mix of crash, malformed, bad commits, residuals — none of these are
    # supposed to fail the subtask.
    state = _stub_run_conformer(c, [None])
    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    # Returned shape: 2-tuple, second element is a list.
    assert isinstance(warnings, list)
    # res may be None on crash; that's the intended advisory signal.
    assert res is None or isinstance(res, dict)


# --- commit-prefix observability ------------------------------------------

def test_unprefixed_conformer_commits_surface_as_warnings(env):
    """A conformer that commits with a subject NOT prefixed `conformer:`
    must surface a warning, but must NOT trigger rollback. The commit
    content is still valid; only the discipline is lapsed."""
    c = env["leerie"]

    def _unprefixed_commit(wt: Path):
        (wt / "docs.txt").write_text("doc\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "docs: update without prefix"],
             cwd=wt)

    state = _stub_run_conformer(c, [_clean_result()],
                                commits={0: _unprefixed_commit})
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["worktree"],
        capture_output=True, text=True).stdout.strip()

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=env["worktree"],
        capture_output=True, text=True).stdout.strip()
    assert head_after != head_before, \
        "unprefixed commits must NOT be rolled back — they're still valid work"
    assert any("missing `conformer:` prefix" in w for w in warnings)
    # The commit subject should appear in the warning text for traceability.
    assert any("docs: update without prefix" in w for w in warnings)


def test_prefixed_conformer_commits_do_not_warn(env):
    """A conformer that follows the discipline produces no prefix
    warning."""
    c = env["leerie"]

    def _good_commit(wt: Path):
        (wt / "notes.txt").write_text("notes\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: add release notes"],
             cwd=wt)

    state = _stub_run_conformer(c, [_clean_result()],
                                commits={0: _good_commit})

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert not any("missing `conformer:` prefix" in w for w in warnings)


# --- worker budget exhaustion is advisory, not fatal ----------------------

def test_bump_workers_exhaustion_stops_the_run(env, monkeypatch):
    """When `max_total_workers` is exhausted at conformer-spawn time,
    `bump_workers` raises `WorkerBudgetExhausted`, the operator's ceiling,
    and it stops the run: neither `_run_conformer` nor the phase loop reads
    it as a crashed conformer (DESIGN §13 *An exhausted budget stops the
    run*; #621, where the final conformer's same reading let the run go on
    to a held-out evaluation)."""
    c = env["leerie"]
    # Force the cap to a value already exceeded by st.data["worker_count"].
    env["st"].data["worker_count"] = 100
    env["st"].save()
    env["caps"]["max_total_workers"] = 1  # any positive value < worker_count

    # Make claude_p obviously detectable in case we incorrectly fall
    # through to it (we shouldn't — bump_workers should raise first).
    async def _should_not_be_called(*args, **kwargs):
        raise AssertionError("claude_p was called despite budget exhaustion")
    monkeypatch.setattr(c, "claude_p", _should_not_be_called)

    with pytest.raises(c.WorkerBudgetExhausted,
                       match=r"^worker budget exhausted \(1\)\. State saved"):
        asyncio.run(c._run_conformer(
            env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
            env["st"], env["models"], env["efforts"],
            rules_files=[], blt_results={}, blt_scope="off",
            diff_base="dummy"))
    assert env["st"].data["worker_count"] == 101

    # The full phase loop lets it through as well, no warning in its place.
    env["st"].data["worker_count"] = 100
    env["st"].save()
    with pytest.raises(c.WorkerBudgetExhausted,
                       match=r"^worker budget exhausted \(1\)\. State saved"):
        asyncio.run(c._run_conformance_phase(
            env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
            env["caps"], env["st"], env["models"], env["efforts"]))
    assert env["st"].data["worker_count"] == 101


# --- _run_conformer directly: success path, timeout, optional sections ----

def test_run_conformer_success_path_returns_expanded_output(env, monkeypatch):
    """A clean claude_p call returns `_expand_conformer_output(raw)` — the
    success return, distinct from every crash/timeout arm covered above."""
    c = env["leerie"]
    captured = {}

    async def _fake_claude_p(*, user_prompt, **kwargs):
        captured["user_prompt"] = user_prompt
        return {"subtask_id": env["sid"], "rule_violations": [],
                "file_updates": [], "solution_defects": [],
                "summary": "clean"}

    monkeypatch.setattr(c, "claude_p", _fake_claude_p)

    result = asyncio.run(c._run_conformer(
        env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
        env["st"], env["models"], {"conformer": None}, rules_files=[],
        blt_results={}, blt_scope="off", diff_base=env["run_branch"]))

    assert result is not None
    assert result["summary"] == "clean"
    # _expand_conformer_output fans the flattened wire arrays back out.
    assert result["rule_violations_fixed"] == []
    assert result["rule_violations_residual"] == []


def test_run_conformer_timeout_returns_none(env, monkeypatch):
    """A worker that hits its wall-clock ceiling is swallowed as an
    advisory None, not left to propagate the TimeoutExpired traceback."""
    c = env["leerie"]

    async def _fake_claude_p(*args, **kwargs):
        raise __import__("subprocess").TimeoutExpired(cmd="claude", timeout=1)

    monkeypatch.setattr(c, "claude_p", _fake_claude_p)

    result = asyncio.run(c._run_conformer(
        env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
        env["st"], env["models"], {"conformer": None}, rules_files=[],
        blt_results={}, blt_scope="off", diff_base=env["run_branch"]))
    assert result is None


def test_run_conformer_appends_optional_prompt_sections(env, monkeypatch):
    """baseline_section / recipe_section / extra_feedback are each appended
    to the user prompt when present — the three optional-append branches."""
    c = env["leerie"]
    captured = {}

    async def _fake_claude_p(*, user_prompt, **kwargs):
        captured["user_prompt"] = user_prompt
        return {"subtask_id": env["sid"]}

    monkeypatch.setattr(c, "claude_p", _fake_claude_p)

    env["st"].data["conformance"] = {"_baseline": {
        "build": {"passed": True, "measured": True, "ran": True,
                  "command": "make build", "summary": "ok"},
    }}
    env["st"].data["provision"] = {"recipe": [
        {"kind": "install", "command": ["npm", "install"], "language": "node"},
    ]}

    result = asyncio.run(c._run_conformer(
        env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
        env["st"], env["models"], {"conformer": None}, rules_files=[],
        blt_results={}, blt_scope="off", diff_base=env["run_branch"],
        extra_feedback="ORCHESTRATOR MECHANICAL CHECK: fix the thing"))

    assert result is not None
    assert "npm install" in captured["user_prompt"]
    assert "ORCHESTRATOR MECHANICAL CHECK: fix the thing" in \
        captured["user_prompt"]


# --- outer contract: _settle_subtask never escalates conformance failures --

def test_settle_subtask_never_escalates_on_conformer_crash(env, monkeypatch):
    """The outer contract — _settle_subtask must NEVER return a result
    with status `failed` or `blocked` due to a conformance failure. This
    tightens the contract verification beyond the inner-helper tests:
    those verify _run_conformance_phase returns advisory warnings; this
    verifies the caller actually honors that and doesn't re-escalate."""
    c = env["leerie"]

    # Stub _run_implementer to return a clean `complete` result without
    # actually spawning a worker. The worktree already has the implementer's
    # commit from the env fixture, so the per-subtask gates will pass.
    async def _stub_implementer(sid, leerie_dir, caps, st, models, efforts,
                                continuation=False, note=""):
        return {
            "subtask_id": sid,
            "status": "complete",
            "criteria_results": [
                {"criterion": "f() exists", "met": True, "evidence": "src.py"},
            ],
        }
    monkeypatch.setattr(c, "_run_implementer", _stub_implementer)

    # Conformer crashes (returns None). _run_conformance_phase surfaces
    # this as a warning; _settle_subtask must still return `complete`.
    _stub_run_conformer(c, [None])

    res = asyncio.run(c._settle_subtask(
        env["sid"], env["run_dir"], env["caps"], env["st"], env["models"], env["efforts"]))

    assert res["status"] == "complete", \
        f"conformer crash escalated subtask to {res['status']!r}"
    assert res["status"] not in ("failed", "blocked")
    # The conformance failure should still be surfaced — just not fatally.
    assert res.get("conformance_warnings"), \
        "conformer crash must produce conformance_warnings on the result"


def test_settle_subtask_never_escalates_on_conformer_residuals(env, monkeypatch):
    """Same outer contract under a different failure mode: the conformer
    reports residuals and failing build/lint/tests round after round
    until the cap is hit. The subtask still returns `complete`."""
    c = env["leerie"]

    async def _stub_implementer(sid, leerie_dir, caps, st, models, efforts,
                                continuation=False, note=""):
        return {
            "subtask_id": sid,
            "status": "complete",
            "criteria_results": [
                {"criterion": "f() exists", "met": True, "evidence": "src.py"},
            ],
        }
    monkeypatch.setattr(c, "_run_implementer", _stub_implementer)

    failing = _clean_result(
        rules_files_read=["README.md"],
        rule_violations_residual=[{"rule": "r", "why_not_fixed": "still bad"}],
        tests={"ran": True, "passed": False, "command": "pytest",
               "summary": "1 failed"},
    )
    _stub_run_conformer(c, [failing] * 10)

    res = asyncio.run(c._settle_subtask(
        env["sid"], env["run_dir"], env["caps"], env["st"], env["models"], env["efforts"]))

    assert res["status"] == "complete"
    assert res.get("conformance_warnings"), \
        "residuals must surface as warnings on the subtask result"


# --- the phase survives unexpected exceptions (fourth-pass audit follow-up) -

def test_settle_subtask_survives_unexpected_exception_in_conformance(env, monkeypatch):
    """The conformance phase is documented as 'never raises a workflow
    error.' But underlying `_run_proc` calls `asyncio.create_subprocess_exec`,
    which raises FileNotFoundError when cwd is missing. The _settle_subtask
    splice has a broad try/except specifically to honor the advisory
    contract for any unexpected exception — including this one. Verify the
    subtask still returns `complete` with a warning."""
    c = env["leerie"]

    # Stub _run_implementer to short-circuit to a clean complete result.
    async def _stub_implementer(sid, leerie_dir, caps, st, models, efforts,
                                continuation=False, note=""):
        return {
            "subtask_id": sid,
            "status": "complete",
            "criteria_results": [
                {"criterion": "f() exists", "met": True, "evidence": "src.py"},
            ],
        }
    monkeypatch.setattr(c, "_run_implementer", _stub_implementer)

    # Stub _run_conformance_phase to raise a synthetic unexpected exception
    # that mimics the realistic FileNotFoundError-from-missing-worktree case.
    async def _explode(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory",
                                "/nonexistent/worktree")
    monkeypatch.setattr(c, "_run_conformance_phase", _explode)

    res = asyncio.run(c._settle_subtask(
        env["sid"], env["run_dir"], env["caps"], env["st"], env["models"], env["efforts"]))

    assert res["status"] == "complete", \
        f"unexpected exception in conformance escalated subtask to {res['status']!r}"
    warnings = res.get("conformance_warnings") or []
    assert warnings, "the exception must surface as a conformance_warnings entry"
    assert any("FileNotFoundError" in w for w in warnings)


# --- Pattern B feedback injection ----------------------------------------- #

def test_pattern_b_bg_retry_injects_feedback_into_next_round(env):
    """When _emit_bash_axis_warnings detects an auto-backgrounded retry
    (Pattern B) in round 0, the orchestrator should inject structured
    feedback into round 1's extra_feedback parameter."""
    c = env["leerie"]
    # Two rounds: round 0 has residuals (not clean), round 1 is clean.
    dirty = _clean_result(
        build={"ran": True, "passed": False, "command": "npm run build",
               "summary": "fail"})
    state = _stub_run_conformer(c, [dirty, _clean_result()])
    # Round 0 must stay non-clean so a round 1 happens at all; since
    # the handover that has to be a measured failure, not a claimed one.
    # measurement order is pre0, post0, pre1, post1 — fail the first two so
    # round 0 is non-clean, then go green so round 1 exits.
    _stub_measure_axes(c, [_failing_axis(command="npm run build"),
                           _failing_axis(command="npm run build"),
                           {}, {}])

    # Write a log that triggers the Pattern B warning: a Bash command
    # auto-backgrounded, then immediately retried with a fresh Bash.
    _write_log(env["leerie"]._worker_log_path(
        env["run_dir"], f"{env['sid']}-conformer", "conformer"), [
        _bash_event("a1", "npm run build"),
        _result_event("a1",
                      "Command running in background with ID: bg42. "
                      "Output is being written to: /tmp/bg42.output"),
        _bash_event("a2", "npm run build"),
        _result_event("a2", "build passed"),
    ])

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == 2, "expected 2 conformer rounds"
    assert state["feedbacks"][0] is None, \
        "round 0 should have no prior feedback"
    assert state["feedbacks"][1] is not None, \
        "round 1 should receive Pattern B feedback"
    assert "auto-backgrounded" in state["feedbacks"][1]


# --- strict-conformer mode -------------------------------------------------

def test_strict_conformer_blocks_on_residuals(env):
    """When caps["strict_conformer"] is True and residuals remain,
    blocked_reason must be a non-None string."""
    c = env["leerie"]
    failing = _clean_result(
        rule_violations_residual=[{"rule": "r", "why_not_fixed": "bad"}],
    )
    _stub_run_conformer(c, [failing, failing, failing])
    caps = dict(env["caps"])
    caps["strict_conformer"] = True

    _res, _warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        caps, env["st"], env["models"], env["efforts"]))

    assert blocked is not None
    assert "strict-conformer" in blocked


def test_strict_conformer_none_when_clean(env):
    """When strict mode is on but the result is clean, blocked_reason
    must be None."""
    c = env["leerie"]
    _stub_run_conformer(c, [_clean_result()])
    caps = dict(env["caps"])
    caps["strict_conformer"] = True

    _res, _warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        caps, env["st"], env["models"], env["efforts"]))

    assert blocked is None


def test_advisory_mode_never_blocks(env):
    """When strict_conformer is off (default), blocked_reason is always
    None regardless of residuals."""
    c = env["leerie"]
    failing = _clean_result(
        rule_violations_residual=[{"rule": "r", "why_not_fixed": "bad"}],
    )
    _stub_run_conformer(c, [failing, failing, failing])

    _res, _warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert blocked is None


# --------------------------------------------------------------------------
# The measurement overwrite survives every early exit (regression: D1)
#
# `_apply_measured_axes` used to run only at the TAIL of the round loop, so
# three gates — malformed result, protected-path violation, strict-mode
# clobber — `break` past it and carried the conformer's SELF-REPORTED
# build/lint/tests into `_summarize_residuals`, the persisted `conformance`
# entry, and (strict mode) the post-loop `_conformance_clean`. That last one
# is the sharp end: it meant strict mode could gate on a worker's claim about
# a suite the orchestrator had actually measured itself.
#
# The guard that was supposed to cover this compared source INDEXES, which a
# `break` jumps straight over. These drive the paths instead.
# --------------------------------------------------------------------------

_CLAIMED_GREEN = {"ran": True, "measured": True, "passed": True,
                  "command": "npm test", "summary": "worker says green"}
_MEASURED_RED = {"tests": {"ran": True, "measured": True, "passed": False,
                           "command": "npm test", "summary": "2 failed"}}


def test_malformed_result_path_still_reports_measured_axes(env):
    c = env["leerie"]
    bad = _clean_result(rule_violations_residual=[{"rule": "x",
                                                   "why_not_fixed": "y"}],
                        tests=dict(_CLAIMED_GREEN))
    _stub_run_conformer(c, [bad])
    _stub_measure_axes(c, _MEASURED_RED)

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert res["tests"]["passed"] is False, (
        "the malformed-result break carried the worker's claimed axes out")
    assert any("tests-failed" in w for w in warnings), (
        "the residual summary must describe what was measured")


def test_protected_path_break_still_reports_measured_axes(env):
    c = env["leerie"]

    def _bad_commit(wt: Path):
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "x").write_text("bad\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: BAD"], cwd=wt)

    _stub_run_conformer(c, [_clean_result(tests=dict(_CLAIMED_GREEN))],
                        commits={0: _bad_commit})
    _stub_measure_axes(c, _MEASURED_RED)

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert any("protected-path" in w for w in warnings)
    assert res["tests"]["passed"] is False, (
        "the protected-path break carried the worker's claimed axes out")


def test_strict_clobber_break_still_reports_measured_axes(env):
    """The sharp case: under --strict-conformer the post-loop
    `_conformance_clean` decides whether the subtask blocks, so a claimed
    axis here would gate the run on a self-report."""
    c = env["leerie"]
    caps = dict(env["caps"]); caps["strict_conformer"] = True

    def _clobber(wt: Path):
        # Delete an implementer-owned file. A deletion is what
        # `_clobbered_owned_files` flags; merely emptying it is not a
        # revert-to-base, since the base tree had no src.py at all.
        (wt / "src.py").unlink()
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: clobber"], cwd=wt)

    _stub_run_conformer(c, [_clean_result(tests=dict(_CLAIMED_GREEN))],
                        commits={0: _clobber})
    _stub_measure_axes(c, _MEASURED_RED)

    res, _warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        caps, env["st"], env["models"], env["efforts"]))

    assert res["tests"]["passed"] is False, (
        "a strict-mode break carried the worker's claimed axes into the "
        "blocking decision")


def test_unclean_tree_break_still_reports_measured_axes(env, monkeypatch):
    """The I1 clean-tree exit is one more `break` out of the round: a
    conformer that left its tree dirty past the re-asks is rolled back to
    the round's start, which `pre` describes, so the result it carries out
    must hold the measured axes, not the worker's claim."""
    c = env["leerie"]

    def _scribble(wt: Path):
        (wt / "notes.txt").write_text("scratch\n")

    _stub_run_conformer(c, [_clean_result(tests=dict(_CLAIMED_GREEN))],
                        commits={0: _scribble})
    _stub_measure_axes(c, _MEASURED_RED)
    _reask_stub(c, monkeypatch)

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert any("left its tree unclean" in w for w in warnings), warnings
    assert res["conformer_repair_rolled_back"] is True
    assert res["tests"]["passed"] is False, (
        "the clean-tree break carried the worker's claimed axes out")
    assert res["tests"]["summary"] == "2 failed"


# --- subtask_tests="off": _measure short-circuits with no axes -----------

def test_axes_off_short_circuits_measure(env, monkeypatch):
    """When `subtask_tests` resolves to `off`, `_select_subtask_axes`
    returns an empty axes dict and the inner `_measure` closure must
    short-circuit to `{}` without ever calling `_measure_axes` — a
    docs-only subtask pays nothing for measurement it has no axes for."""
    c = env["leerie"]
    env["st"].data["subtask_tests"] = "off"
    _stub_run_conformer(c, [_clean_result()])

    called = {"n": 0}
    original = c._measure_axes

    async def _spy(*args, **kwargs):
        called["n"] += 1
        return await original(*args, **kwargs)
    c._measure_axes = _spy

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert called["n"] == 0, (
        "_measure_axes must not be called when the axes dict is empty")
    assert res is not None


# --- a within-round regression continues the loop and is surfaced --------

def test_within_round_regression_surfaces_and_continues(env):
    """An axis measured green BEFORE a round and red AFTER it, on the same
    command, is the one build/lint/test signal that keeps the loop going
    even when the conformer's own result otherwise looks clean — and it
    must be named in the warnings."""
    c = env["leerie"]
    same_cmd = {"command": "npm test"}
    pre_green = {"tests": {"ran": True, "measured": True, "passed": True,
                           "summary": "", **same_cmd}}
    post_red = {"tests": {"ran": True, "measured": True, "passed": False,
                          "summary": "broke it", **same_cmd}}
    clean_pre = {"tests": {"ran": True, "measured": True, "passed": True,
                           "summary": "", **same_cmd}}
    _stub_measure_axes(c, [pre_green, post_red, clean_pre, clean_pre])
    state = _stub_run_conformer(c, [_clean_result(), _clean_result()])

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert state["i"] == 2, (
        "a within-round regression must trigger a second round even "
        "though round 0's conformer result was clean")
    assert any(
        "passed before your changes this round and fails after them" in w
        for w in warnings), warnings


def test_a_completed_round_reports_the_post_measurement(env):
    """CONTROL. The tail apply must still win on rounds that run to
    completion — otherwise the fix above could be 'apply pre and never
    refresh', which would report a stale verdict for every clean round."""
    c = env["leerie"]
    _stub_run_conformer(c, [_clean_result(tests=dict(_CLAIMED_GREEN))])
    # pre is red, post is green: only the tail apply can produce green.
    _stub_measure_axes(c, [_MEASURED_RED,
                           {"tests": {"ran": True, "measured": True,
                                      "passed": True, "command": "npm test",
                                      "summary": ""}}])

    res, _warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert res["tests"]["passed"] is True, (
        "the tail apply no longer refreshes the axes after the round")


# --- self-reported risk challenge threading (DESIGN §9 *Self-reported ---
# risk is routed, not read*) ------------------------------------------------

def test_impl_risks_thread_into_the_conformer_call(env):
    """Behavioral probe on the consumer, not its source: drive
    _run_conformance_phase with an implementer result carrying risks and
    assert the challenge TEXT (the detail values, not just a key) reaches
    the `_run_conformer` call."""
    c = env["leerie"]
    captured = {}

    async def _stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                    **kw):
        captured.update(kw)
        return _clean_result()

    c._run_conformer = _stub
    _stub_measure_axes(c, {})
    impl_res = {
        "subtask_id": env["sid"], "status": "complete",
        "production_evidence": {"exercised": False,
                                "unexercisable_reason":
                                    "needs a live provider API"},
        "self_reported_risks": [
            {"kind": "untested_change",
             "detail": "no test exercises the new branch"}],
    }
    asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"],
        impl_res=impl_res))

    block = captured.get("risk_challenge")
    assert block, "no risk_challenge kwarg reached _run_conformer"
    assert "needs a live provider API" in block
    assert "no test exercises the new branch" in block


def test_no_risks_means_no_challenge_block(env):
    """CONTROL: a clean implementer result threads None — no empty block
    cluttering every conformer prompt."""
    c = env["leerie"]
    captured = {}

    async def _stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                    **kw):
        captured.update(kw)
        return _clean_result()

    c._run_conformer = _stub
    _stub_measure_axes(c, {})
    impl_res = {"subtask_id": env["sid"], "status": "complete",
                "production_evidence": {"exercised": True, "how": "ran",
                                        "observed": "ok"}}
    asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"],
        impl_res=impl_res))
    assert captured.get("risk_challenge") is None


def test_earlier_open_risks_are_put_to_the_conformer(env):
    """DESIGN §9 *A subtask's risks outlive the pass that disclosed them*:
    a later pass's conformer is asked about every earlier entry still open
    — ahead of this pass's own disclosures — but not about an addressed
    one, nor an earlier `exercised: false` entry (its source's next report
    answers it). On main the block came from the implementer result alone:
    a pass that disclosed nothing put nothing to its conformer."""
    c = env["leerie"]
    captured = {}

    async def _stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                    **kw):
        captured.update(kw)
        return _clean_result()

    c._run_conformer = _stub
    _stub_measure_axes(c, {})
    env["st"].data["risk_register"] = {env["sid"]: [
        {"kind": "external_contract_assumption", "source": "implementer",
         "detail": "earlier accepted risk", "gap": "test_weak",
         "where_paths": [], "disposition": "accepted", "addressed": False},
        {"kind": "untested_change", "source": "implementer",
         "detail": "earlier mitigated risk", "gap": "none",
         "where_paths": [], "disposition": "mitigated", "addressed": True},
        {"kind": "unexercised_behavior", "source": "conformer",
         "detail": "earlier unexercised note", "gap": "test_missing",
         "where_paths": [], "evidence": True, "addressed": False}]}
    impl_res = {"subtask_id": env["sid"], "status": "complete",
                "self_reported_risks": [
                    {"kind": "untested_change", "detail": "this pass's risk",
                     "gap": "none", "where_paths": []}]}
    asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"],
        impl_res=impl_res))
    block = captured.get("risk_challenge") or ""
    assert "  0. [external_contract_assumption] earlier accepted risk" \
        in block
    assert "  1. [untested_change] this pass's risk" in block
    assert "earlier mitigated risk" not in block
    assert "earlier unexercised note" not in block


def test_risk_challenge_lands_in_the_conformer_user_prompt(env, monkeypatch):
    """The second consumer: the REAL _run_conformer must render the block
    into the worker's user prompt (execute the consumer, don't read its
    source)."""
    c = env["leerie"]
    seen = {}

    async def _fake_claude_p(*args, **kwargs):
        seen.update(kwargs)
        return _clean_result()

    monkeypatch.setattr(c, "claude_p", _fake_claude_p)
    asyncio.run(c._run_conformer(
        env["sid"], env["run_dir"], str(env["worktree"]), env["caps"],
        env["st"], env["models"], {"conformer": None}, rules_files=[],
        blt_results={}, blt_scope="off", diff_base=env["run_branch"],
        risk_challenge="SELF_REPORTED_RISKS\n  0. [untested_change] "
                       "no test exercises the new branch"))
    assert "no test exercises the new branch" in seen["user_prompt"]


def test_protected_path_rollback_neutralizes_repair_records(env):
    """Round-3 pin (executed as the finding was): a round whose commits
    the protected-path arm reverted must carry
    `conformer_repair_rolled_back`, so its fixed:true/tests records
    never count as a mitigation act for `_collect_subtask_risks`."""
    c = env["leerie"]

    def _commit_protected_and_tests(wt: Path):
        (wt / "test_f.py").write_text("def test_f():\n    pass\n")
        leerie_dir = wt / ".leerie"
        leerie_dir.mkdir(exist_ok=True)
        (leerie_dir / "scribble").write_text("x\n")
        _run(["git", "add", "-A", "-f"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: tests + scribble"],
             cwd=wt)

    result = _clean_result(
        file_updates=None,  # placeholder; replaced below
    )
    result.pop("file_updates", None)
    result["tests_updates"] = [{"path": "test_f.py",
                                "reason": "covers f()"}]
    _stub_run_conformer(c, [result],
                        commits={0: _commit_protected_and_tests})
    _stub_measure_axes(c, {})

    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))

    assert any("protected-path" in w for w in warnings), warnings
    assert res.get("conformer_repair_rolled_back") is True, res
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"],
             file_updates=[{"kind": "tests", "path": "test_f.py",
                            "reason": "covers f()"}]))
    assert risks[0]["addressed"] is False


def test_malformed_result_neutralizes_repair_records(env):
    """A result the honesty validator rejected (here: a tests_updates
    path that does not exist) has no trustworthy repair records — the
    validator caught the lie; the risk pipeline must not reward it."""
    c = env["leerie"]
    result = _clean_result()
    result["tests_updates"] = [{"path": "test_phantom.py",
                                "reason": "covers nothing"}]
    result["file_updates"] = [{"kind": "tests", "path": "test_phantom.py",
                               "reason": "covers nothing"}]
    _stub_run_conformer(c, [result])
    _stub_measure_axes(c, {})
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert any("malformed result" in w for w in warnings), warnings
    assert res.get("conformer_repair_rolled_back") is True, res
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"]))
    assert risks[0]["addressed"] is False


def test_strict_clobber_rollback_neutralizes_repair_records(env):
    """The fourth producer arm, previously pinned only consumer-side
    (hand-setting the flag — structurally blind to the producer):
    strict mode rolls a clobbering round back to implementer HEAD and
    must mark the result so its repair records never count."""
    c = env["leerie"]
    env["caps"]["strict_conformer"] = True

    def _clobber_and_record_tests(wt: Path):
        (wt / "test_h.py").write_text("def test_h(): pass\n")
        # Revert the implementer-owned file to base: the clobber.
        (wt / "src.py").write_text("")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: tests + clobber"],
             cwd=wt)
        _run(["git", "rm", "-q", "src.py"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: delete src"],
             cwd=wt)

    result = _clean_result()
    result["tests_updates"] = [{"path": "test_h.py", "reason": "covers h"}]
    result["file_updates"] = [{"kind": "tests", "path": "test_h.py",
                               "reason": "covers h"}]
    _stub_run_conformer(c, [result], commits={0: _clobber_and_record_tests})
    _stub_measure_axes(c, {})
    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert any("strict mode" in w for w in warnings), warnings
    assert res.get("conformer_repair_rolled_back") is True, (res, warnings)
    (row,) = env["st"].data["round_rollbacks"]
    assert row["worker"] == "conformer" and "strict mode" in row["reason"]
    assert "src.py" in row["reason"] and row["rolled_back"] is True
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"]))
    assert risks[0]["addressed"] is False



def test_zero_commit_pass_citing_committed_path_is_neutralized(env):
    """The repair must be committed BY THIS PASS: a conformer that
    commits nothing and cites the implementer's own pre-existing
    committed file passes the validator (exists, in-tree) and is
    invisible to porcelain (clean tree) — yet records no repair
    (executed: rendered 'addressed (mitigated)')."""
    c = env["leerie"]
    result = _clean_result()
    result["tests_updates"] = [{"path": "src.py", "reason": "claims it"}]
    result["file_updates"] = [{"kind": "tests", "path": "src.py",
                               "reason": "claims it"}]
    _stub_run_conformer(c, [result])  # no commits action
    _stub_measure_axes(c, {})
    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert res.get("conformer_repair_rolled_back") is True, (res, warnings)
    assert any("does not appear in this phase's own commits" in w
               for w in warnings), warnings


def test_zero_commit_fixed_claim_is_neutralized(env):
    """The twin hole: a fixed:true solution_defects entry has no path to
    check, so a pass that committed NOTHING cannot have fixed anything."""
    c = env["leerie"]
    result = _clean_result()
    result["solution_defects"] = [
        {"kind": "missing_guard", "concrete_case": "c", "where": "w",
         "why_ships_a_defect": "y", "fixed": True}]
    _stub_run_conformer(c, [result])
    _stub_measure_axes(c, {})
    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert res.get("conformer_repair_rolled_back") is True, (res, warnings)


def test_committed_cited_repair_is_not_neutralized(env):
    """POSITIVE CONTROL for the whole neutralization stack: a pass that
    really commits the cited tests file must keep its act — no flag,
    and the mitigation clears at the collector."""
    c = env["leerie"]

    def _commit_tests(wt: Path):
        (wt / "test_real.py").write_text("def test_r(): pass\n")
        _run(["git", "add", "test_real.py"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: add test_real"],
             cwd=wt)

    result = _clean_result()
    result["tests_updates"] = [{"path": "test_real.py", "reason": "r"}]
    result["file_updates"] = [{"kind": "tests", "path": "test_real.py",
                               "reason": "r"}]
    _stub_run_conformer(c, [result], commits={0: _commit_tests})
    _stub_measure_axes(c, {})
    res, warnings, _blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert res.get("conformer_repair_rolled_back") is None, (res, warnings)
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"]))
    assert risks[0]["addressed"] is True




# --- I1: the conformer leaves its tree clean (DESIGN §8 *A worker leaves
# its tree clean*). Replaces the advisory "left N uncommitted change(s)"
# warning and the `-z -uall` parse of a tests repair cited at an
# uncommitted path: a tree the gate passed has no uncommitted path. -------

def _reask_stub(c, monkeypatch, action=None):
    calls: list[dict] = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        if action is not None:
            action(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(c, "claude_p", fake_claude_p)
    monkeypatch.setattr(c, "_log_session_id", lambda p: "sess-conf")
    return calls


def _tests_result(path):
    result = _clean_result()
    result["tests_updates"] = [{"path": path, "reason": "covers g"}]
    result["file_updates"] = [{"kind": "tests", "path": path,
                               "reason": "covers g"}]
    return result


def test_conformer_reasked_commits_and_its_repair_counts(env, monkeypatch):
    c = env["leerie"]
    wt = env["worktree"]

    def leave_uncommitted(w: Path):
        (w / "test_g.py").write_text("def test_g():\n    pass\n")

    def commit_it(w: Path):
        _run(["git", "add", "test_g.py"], cwd=w)
        _run(["git", "commit", "-q", "-m", "conformer: test g"], cwd=w)
    _stub_run_conformer(c, [_tests_result("test_g.py")],
                        commits={0: leave_uncommitted})
    _stub_measure_axes(c, {})
    calls = _reask_stub(c, monkeypatch, commit_it)
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert len(calls) == 1
    assert calls[0]["resume_session"] == "sess-conf"
    assert calls[0]["sid"] == "t1-conformer-clean1"
    assert calls[0]["schema_key"] == "conformer"
    assert "    ?? test_g.py" in calls[0]["user_prompt"]
    assert res.get("conformer_repair_rolled_back") is None, (res, warnings)
    assert _run(["git", "status", "--porcelain", "--untracked-files=all"],
                cwd=wt).stdout == ""
    assert "unclean_trees" not in env["st"].data


def test_conformer_left_dirty_is_rolled_back_and_recorded(env, monkeypatch):
    """Rewritten (was `test_dirty_leftover_warns_without_rollback`, and the
    porcelain-arm pins of an uncommitted tests citation): a conformer that
    commits a repair and leaves an edit uncommitted is re-asked twice; still
    dirty, the round is rolled back to its start — its commit and its
    edit — its repair records neutralized, and the lines recorded."""
    c = env["leerie"]
    wt = env["worktree"]
    before = _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip()

    def commit_and_scribble(w: Path):
        (w / "test_g.py").write_text("def test_g():\n    pass\n")
        _run(["git", "add", "test_g.py"], cwd=w)
        _run(["git", "commit", "-q", "-m", "conformer: test g"], cwd=w)
        (w / "src.py").write_text("def f():\n    pass\n# scribble\n")
        (w / "notes.txt").write_text("scratch\n")
    _stub_run_conformer(c, [_tests_result("test_g.py")],
                        commits={0: commit_and_scribble})
    _stub_measure_axes(c, {})
    calls = _reask_stub(c, monkeypatch)
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert len(calls) == 2
    assert res["conformer_repair_rolled_back"] is True
    assert any("left its tree unclean" in w and " M src.py" in w
               for w in warnings), warnings
    assert _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip() == before
    assert "scribble" not in (wt / "src.py").read_text()
    assert not (wt / "notes.txt").exists()       # untracked files too
    rec = env["st"].data["unclean_trees"]["conformer:t1 round 0"]
    assert rec["lines"] == [" M src.py", "?? notes.txt"]
    (row,) = env["st"].data["round_rollbacks"]
    assert (row["worker"], row["label"]) == ("conformer", "t1 round 0")
    assert row["pre_sha"] == before and "?? notes.txt" in row["reason"]
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"]))
    assert risks[0]["addressed"] is False


def test_noncanonical_spelling_of_a_committed_repair_counts(env):
    """The cited path is canonicalized before it is matched against the
    phase's own diff: `./x.py`, the absolute spelling, a padded one and a
    `..` one all name the committed repair, so none is neutralized."""
    c = env["leerie"]
    wt = env["worktree"]
    for n, spell in enumerate(("./test_d{n}.py", str(wt / "test_d{n}.py"),
                               "test_d{n}.py ", "sub/../test_d{n}.py")):
        name = f"test_d{n}.py"
        claimed = spell.format(n=n)
        (wt / "sub").mkdir(exist_ok=True)

        def commit(w: Path, name=name):
            (w / name).write_text("def test_d(): pass\n")
            _run(["git", "add", name], cwd=w)
            _run(["git", "commit", "-q", "-m", f"conformer: {name}"], cwd=w)
        _stub_run_conformer(c, [_tests_result(claimed)], commits={0: commit})
        _stub_measure_axes(c, {})
        res, warnings, _ = asyncio.run(c._run_conformance_phase(
            env["sid"], env["run_dir"], str(wt), env["subtask"],
            env["caps"], env["st"], env["models"], env["efforts"]))
        assert res.get("conformer_repair_rolled_back") is None, \
            (claimed, warnings)


@pytest.mark.parametrize("crash", ["none", "pid"])
def test_a_crashed_conformer_is_gated_before_the_round_ends(env, monkeypatch,
                                                            crash):
    """Lane B's audit: the round broke on a crash (a None result, or
    `PidExhaustedError`) before its I1 gate, leaving the dead worker's edits
    in the subtask worktree. The gate now runs first: re-asked, still
    dirty, the round is rolled back and recorded."""
    c = env["leerie"]
    wt = env["worktree"]
    before = _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip()

    async def _stub(sid, leerie_dir, worktree, *a, **k):
        (Path(worktree) / "half.py").write_text("x = 1\n")
        if crash == "pid":
            raise c.PidExhaustedError("pids.max reached")
        return None
    c._run_conformer = _stub
    _stub_measure_axes(c, {})
    calls = _reask_stub(c, monkeypatch)
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert len(calls) == 2
    assert res is None
    assert not (wt / "half.py").exists()
    assert _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip() == before
    assert env["st"].data["unclean_trees"]["conformer:t1 round 0"][
        "lines"] == ["?? half.py"]
    assert any("left its tree unclean" in w for w in warnings), warnings


def test_a_conformer_that_commits_detached_is_rolled_back_onto_its_branch(
        env, monkeypatch):
    """Review round 15 H2: a conformer that commits on a detached HEAD
    leaves `git status` empty. The branch line re-asks it; never back on
    its branch, the round is rolled back — onto the branch, at its start —
    and recorded."""
    c = env["leerie"]
    wt = env["worktree"]
    branch = f"leerie/subtasks/{env['st'].run_id}/t1"
    before = _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip()

    def detach_and_commit(w: Path):
        _run(["git", "checkout", "-q", "--detach"], cwd=w)
        (w / "src.py").write_text("def f():\n    return 1\n")
        _run(["git", "commit", "-q", "-am", "conformer: fix"], cwd=w)
    _stub_run_conformer(c, [_clean_result()], commits={0: detach_and_commit})
    _stub_measure_axes(c, {})
    calls = _reask_stub(c, monkeypatch)
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert len(calls) == 2
    assert res["conformer_repair_rolled_back"] is True
    assert _run(["git", "symbolic-ref", "HEAD"], cwd=wt).stdout.strip() == \
        f"refs/heads/{branch}"
    assert _run(["git", "rev-parse", "HEAD"], cwd=wt).stdout.strip() == before
    assert env["st"].data["unclean_trees"]["conformer:t1 round 0"][
        "lines"] == [f"HEAD is not on {branch} (detached)"]


def test_axes_are_measured_beside_the_conformers_transcript_never_in_it(env):
    """DESIGN §8 *What a worker ran is read from its own transcript*: the
    repository's output, printed by the code under measurement, never lands
    in the file the record reads as the conformer's runs."""
    c = env["leerie"]
    _stub_run_conformer(c, [_clean_result()])
    paths = []

    async def _rec(tree, axes_map, st, caps, **kw):
        paths.append(kw.get("log_path"))
        return dict(_failing_axis())
    c._measure_axes = _rec
    asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    transcript = c._worker_log_path(env["run_dir"], f"{env['sid']}-conformer",
                                    "conformer")
    assert paths, "the phase measured nothing"
    assert set(paths) == {env["run_dir"] / "logs"
                          / f"{env['sid']}-conformer-axes.log"}
    assert transcript not in paths


def test_a_round_that_deletes_a_test_file_it_reports_is_not_malformed(env):
    """#1044: the conformer deletes a committed test file, commits, and
    reports the deletion in `file_updates`. The path is not on disk because
    the round removed it — a valid update, not a fabricated path — so the
    result is kept: no malformed-result warning, the entry as reported. A
    deleted test exercises nothing, so it is no mitigation repair: a
    `mitigated` answer resting on it stays unaddressed."""
    c = env["leerie"]
    wt = env["worktree"]
    (wt / "tests").mkdir()
    (wt / "tests" / "test_old.py").write_text("def test_x(): pass\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "implementer: add test"], cwd=wt)

    def deletes(w: Path):
        _run(["git", "rm", "-q", "tests/test_old.py"], cwd=w)
        _run(["git", "commit", "-q", "-m", "conformer: drop test"], cwd=w)
    entry = {"path": "tests/test_old.py",
             "reason": "Deleted: it tested the reverted change."}
    result = _clean_result(tests_updates=[entry],
                           file_updates=[{"kind": "tests", **entry}])
    state = _stub_run_conformer(c, [result], commits={0: deletes})
    _stub_measure_axes(c, {})
    res, warnings, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert state["i"] == 1
    assert not (wt / "tests" / "test_old.py").exists()
    assert [w for w in warnings if "malformed" in w] == []
    assert res["tests_updates"] == [entry]
    assert [w for w in warnings if "mitigation" in w] == [
        "conformer round 0: tests file_updates entry 'tests/test_old.py' "
        "was deleted by this phase — a deleted test is no mitigation "
        "repair"]
    assert res.get("conformer_repair_rolled_back") is True
    risks = c._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "r"}},
        dict(res, risk_dispositions=["mitigated"]))
    assert risks[0]["addressed"] is False
