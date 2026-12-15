"""phase_finalize's scripts, by what it does rather than by its source text.

`cleanup.sh` takes `--run-id <st.run_id>`: its no-arg mode is the
operator-facing interactive path (IMPLEMENTATION.md §"cleanup.sh") — it
prompts y/N on stdin, reads EOF under the orchestrator, prints "cleanup:
aborted" and exits 0, leaving every worktree on disk. The finalize phase is
stamped only after `finalize.sh` succeeds, and a partial run never reaches a
script at all.

The finalize tests drive the real `phase_finalize`, with the script and
process calls stubbed and recorded with the state each one saw. Source-text
pins (`inspect.getsource(phase_finalize)`) went red whenever a call moved into
a helper or a message was reworded, while the behaviour stood (#1187). Beside
them: `_run_script`'s own timeout and working directory, and the resume
completion guard (`_run_has_nothing_left`) the stamp ordering relies on.
The real-git counterpart, real `cleanup.sh` included, is
`tests/test_run_repo.py::test_finalize_cleanup_removes_every_tree_and_deletes_no_branch`.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import inspect
import subprocess
import types
from pathlib import Path

import pytest

from tests.source_calls import call_offsets


def test_run_script_passes_a_bounded_timeout_to_run_proc(leerie, monkeypatch):
    """`_run_script` previously called `_run_proc` with no `timeout`
    (defaults to None / unbounded at leerie.py's _run_proc), so a hung
    cleanup.sh/finalize.sh could block the orchestrator forever. It must
    now pass an explicit bounded timeout."""
    captured = {}

    async def fake_run_proc(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie, "_run_proc", fake_run_proc)

    run_dir = Path("/state-root/runs/r1")
    st = types.SimpleNamespace(state_root=Path("/state-root"), run_dir=run_dir)
    asyncio.run(leerie._run_script("cleanup.sh", "--run-id", "r1", st=st))

    assert captured.get("timeout") is not None, (
        "_run_script must pass an explicit, non-None timeout to _run_proc"
    )
    assert captured["timeout"] > 0
    # In the run's own repository, with the state root passed absolute
    # (DESIGN §6 *The run's own repository*).
    assert captured["cwd"] == str(leerie._run_repo_path(run_dir))
    assert captured["env"]["LEERIE_STATE_DIR"] == str(
        run_dir.resolve().parent.parent)


def _finalize(leerie, monkeypatch, tmp_path: Path, *, finalize_rc: int = 0,
              waves: tuple[tuple[str, ...], ...] = (("feat-001",),),
              completed: int = 1
              ) -> tuple[list[tuple[str, tuple, dict]], "leerie.State",
                         SystemExit | None]:
    """Drive the real `phase_finalize` on a synthetic run. Every script
    call is recorded with a copy of the state it saw. Returns (calls, st,
    exit): `exit` is the SystemExit a `die()` raised, else None."""
    calls: list[tuple[str, tuple, dict]] = []

    async def _fake_run_script(name, *args, **_kw):
        calls.append((name, args, dict(st.data)))
        rc = finalize_rc if name == "finalize.sh" else 0
        return subprocess.CompletedProcess(["bash", name, *args], rc, "",
                                           "boom" if rc else "")

    async def _fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    monkeypatch.setattr(leerie, "_run_proc", _fake_run_proc)
    monkeypatch.setattr(leerie, "capture_repo_deps", _noop)

    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    st = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    st.data["current_phase"] = "phase 5: execute"
    st.data["waves"] = [list(w) for w in waves]
    st.data["completed_waves"] = completed
    st.data["worker_count"] = 2
    st.data["subtask_status"] = {"feat-001": "complete"}
    st.repo_set("working_branch", "main")
    caps = dict(leerie.DEFAULT_CAPS)
    caps["max_total_workers"] = 100
    exit_ = None
    try:
        asyncio.run(leerie.phase_finalize(
            st.leerie_root, st, no_push=True, no_verify=False,
            caps=caps, models={}, efforts={}))
    except SystemExit as e:
        exit_ = e
    finally:
        st.release_lock()
    return calls, st, exit_


def test_cleanup_runs_with_the_run_id_after_the_outcome_is_recorded(
        leerie, monkeypatch, tmp_path):
    """`cleanup.sh` runs once, with exactly `--run-id <run_id>` (never the
    interactive no-arg mode, never a branch flag), and only after the
    finalize phase and `finished_at` are recorded (DESIGN §6 *Removing a
    finished run's trees never holds back its outcome*)."""
    calls, st, exit_ = _finalize(leerie, monkeypatch, tmp_path)
    assert exit_ is None
    assert [(n, a) for n, a, _ in calls] == [
        ("finalize.sh", ("r1",)), ("cleanup.sh", ("--run-id", "r1"))]
    seen = calls[1][2]
    assert seen["current_phase"] == "phase 6: finalize"
    assert seen.get("finished_at")


def test_current_phase_is_stamped_only_after_finalize_sh_succeeds(
        leerie, monkeypatch, tmp_path):
    """Fix (empty-run-branch finalize): `die()` on a finalize.sh failure
    sets `finished_at` through main()'s SystemExit handler. Were
    current_phase stamped before finalize.sh, a died finalize would look
    like a finished one to the resume completion guard
    (`_run_has_nothing_left`), which would hand the launcher an empty run
    branch to push. So: finalize.sh runs under the earlier phase, and a
    failing one leaves the phase, `finished_at` and the run's trees as they
    were — no cleanup runs."""
    calls, st, exit_ = _finalize(leerie, monkeypatch, tmp_path)
    assert calls[0][0] == "finalize.sh"
    assert calls[0][2]["current_phase"] == "phase 5: execute"
    assert st.data["current_phase"] == "phase 6: finalize"

    calls, st, exit_ = _finalize(leerie, monkeypatch, tmp_path / "died",
                                 finalize_rc=1)
    assert exit_ is not None and exit_.code != 0
    assert [n for n, _a, _ in calls] == ["finalize.sh"]
    assert st.data["current_phase"] == "phase 5: execute"
    assert not st.data.get("finished_at")
    assert not leerie._run_has_nothing_left(
        {**st.data, "finished_at": "set by main()'s SystemExit handler"})


def test_a_partial_run_is_refused_before_any_script(leerie, monkeypatch,
                                                    tmp_path):
    """Fix I / DESIGN §6 *`finished_at` is a discovery sentinel, not a
    completion signal*: a run whose waves are not all integrated is refused
    before finalize.sh or cleanup.sh runs, so no partial run branch is
    pushed and no tree is removed."""
    calls, st, exit_ = _finalize(leerie, monkeypatch, tmp_path,
                                 waves=(("feat-001",), ("feat-002",)),
                                 completed=1)
    assert exit_ is not None and exit_.code != 0
    assert calls == []
    assert st.data["current_phase"] == "phase 5: execute"
    assert not st.data.get("finished_at")



def test_phase_finalize_survives_a_cleanup_sh_timeout(
        leerie, monkeypatch, tmp_path):
    """Execution-level pin: if cleanup.sh times out, phase_finalize must
    still reach its terminal state instead of letting TimeoutExpired
    propagate uncaught and crash the run."""
    async def _fake_run_script(name, *args, **_kw):
        if name == "cleanup.sh":
            raise subprocess.TimeoutExpired(["bash", name, *args], 600)
        return subprocess.CompletedProcess(["bash", name, *args], 0, "", "")

    async def _fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")

    async def _noop_capture(*a, **k):
        return None

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    monkeypatch.setattr(leerie, "_run_proc", _fake_run_proc)
    monkeypatch.setattr(leerie, "capture_repo_deps", _noop_capture)

    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    st = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    st.data["waves"] = [["feat-001"]]
    st.data["completed_waves"] = 1
    st.data["worker_count"] = 2
    st.data["subtask_status"] = {"feat-001": "complete"}
    st.repo_set("working_branch", "main")
    caps = dict(leerie.DEFAULT_CAPS)
    caps["max_total_workers"] = 100
    try:
        asyncio.run(leerie.phase_finalize(
            st.leerie_root, st, no_push=True, no_verify=False,
            caps=caps, models={}, efforts={}))
    finally:
        st.release_lock()

    assert st.data["current_phase"] == "phase 6: finalize", (
        "phase_finalize must reach its terminal state even when "
        "cleanup.sh times out"
    )
    assert st.data.get("finished_at"), (
        "a timed-out cleanup.sh must not prevent finished_at from being "
        "recorded"
    )


def test_resume_completion_guard_keys_on_current_phase(leerie):
    """The resume completion guard (in _run_phases) treats a run as
    terminal when finished_at is set AND current_phase == "phase 6:
    finalize" — `_run_has_nothing_left`, which `main()` also reads to leave
    a completed run's death record unarmed. This test pins that the guard
    goes through it and that it reads current_phase — the discriminator the
    Fix-1 ordering change relies on. If the guard stopped consulting
    current_phase, the ordering fix would be silently defeated."""
    src = inspect.getsource(leerie._run_phases)
    assert call_offsets(src, "_run_has_nothing_left", "st.data")
    done = {"finished_at": "t", "current_phase": "phase 6: finalize"}
    died_in_finalize = {"finished_at": "t",
                        "current_phase": "phase 5: execute"}
    assert leerie._run_has_nothing_left(done)
    assert not leerie._run_has_nothing_left(died_in_finalize), (
        "the resume completion guard must key on finished_at AND "
        'current_phase == "phase 6: finalize"; the Fix-1 ordering change '
        "depends on current_phase distinguishing a died finalize from a "
        "successful one."
    )
