"""Tests for OS-signal cleanup (DESIGN §6 / DESIGN §14).

Coverage:
- `_install_signal_handlers` registers handlers for SIGTERM (and SIGHUP
  on POSIX) without disturbing SIGINT (which keeps Python's default).
- The handler raises `InterruptedBySignal`.
- `_cleanup_on_abnormal_exit` removes worktrees; with `full_purge=True`
  it also removes the run dir.
- Source-text pins on main()'s try/except/finally structure ensure the
  per-exception `full_purge` flag selection is preserved across refactors.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import inspect
import os
import re
import signal as _signal
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"


# --- InterruptedBySignal --------------------------------------------------

def test_interrupted_by_signal_is_base_exception(leerie):
    """Must subclass BaseException (not Exception) so the broad
    `except Exception` handlers inside _orchestrate() don't swallow it."""
    assert issubclass(leerie.InterruptedBySignal, BaseException)
    assert not issubclass(leerie.InterruptedBySignal, Exception)


# --- _install_signal_handlers --------------------------------------------

def test_install_signal_handlers_registers_sigterm(leerie, monkeypatch):
    """SIGTERM gets a custom handler installed."""
    installed: dict = {}

    def fake_signal(signum, handler):
        installed[signum] = handler
    monkeypatch.setattr(leerie.signal, "signal", fake_signal)
    leerie._install_signal_handlers()
    assert _signal.SIGTERM in installed


def test_install_signal_handlers_registers_sighup_on_posix(leerie, monkeypatch):
    """SIGHUP gets a handler too, when available."""
    if not hasattr(_signal, "SIGHUP"):
        pytest.skip("SIGHUP not available on this platform")
    installed: dict = {}

    def fake_signal(signum, handler):
        installed[signum] = handler
    monkeypatch.setattr(leerie.signal, "signal", fake_signal)
    leerie._install_signal_handlers()
    assert _signal.SIGHUP in installed


def test_install_signal_handlers_does_not_touch_sigint(leerie, monkeypatch):
    """SIGINT must keep Python's default (KeyboardInterrupt) — not
    intercepted by InterruptedBySignal. main() handles KeyboardInterrupt
    separately for the full-purge path."""
    installed: dict = {}

    def fake_signal(signum, handler):
        installed[signum] = handler
    monkeypatch.setattr(leerie.signal, "signal", fake_signal)
    leerie._install_signal_handlers()
    assert _signal.SIGINT not in installed


def test_signal_handler_raises_interrupted_by_signal(leerie, monkeypatch):
    """When the installed SIGTERM handler is invoked, it raises
    InterruptedBySignal — that's what bubbles up to main()."""
    handlers: dict = {}

    def fake_signal(signum, handler):
        handlers[signum] = handler
    monkeypatch.setattr(leerie.signal, "signal", fake_signal)
    leerie._install_signal_handlers()
    handler = handlers[_signal.SIGTERM]
    with pytest.raises(leerie.InterruptedBySignal):
        handler(_signal.SIGTERM, None)


# --- _cleanup_on_abnormal_exit -------------------------------------------

class _FakeState:
    """Minimal State stand-in: only `run_id` and `run_dir` are read by
    `_cleanup_on_abnormal_exit`."""
    def __init__(self, run_id: str, run_dir: Path):
        self.run_id = run_id
        self.run_dir = run_dir


def test_cleanup_handles_none_state_gracefully(leerie):
    """Defensive: cleanup early-returns on a None state rather than
    raising. Used when main() bails before constructing State."""
    leerie._cleanup_on_abnormal_exit(None, full_purge=False)  # must not raise


def _fake_run_repo(leerie, run_dir) -> None:
    """A `<run-dir>/repo` that `_run_repo_of` accepts under the stubbed
    `subprocess.run` below (its `rev-parse` answers)."""
    (leerie._run_repo_path(run_dir) / "objects").mkdir(parents=True, exist_ok=True)
    (leerie._run_repo_path(run_dir) / "HEAD").write_text("ref: refs/heads/main\n")


def test_cleanup_removes_worktrees_dir(leerie, tmp_path, monkeypatch):
    """_cleanup_on_abnormal_exit calls `git worktree remove --force` for
    each subdir of run_dir/worktrees/. Test by stubbing subprocess.run
    and confirming the calls."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    (leerie._staging_path(run_dir)).mkdir(parents=True)
    (leerie._run_worktrees(run_dir) / "feat-001").mkdir(parents=True)
    # The run's own repository, where its worktrees are registered (DESIGN
    # §6 *The run's own repository*); without one nothing is pruned.
    _fake_run_repo(leerie, run_dir)
    # The git common dir the stub reports: the prune takes its repository
    # lock file there, so it must exist.
    (tmp_path / ".git").mkdir()
    st = _FakeState(run_id, run_dir)

    calls: list[list[str]] = []
    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        # The scoped prune's first step asks git where the common dir is; an
        # empty answer makes it (correctly) decline to attribute anything, so
        # the stub has to answer it for the rest of the path to run at all.
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, str(tmp_path / ".git") + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)

    # Two worktree-remove calls + a SCOPED prune.
    remove_calls = [c for c in calls if "worktree" in c and "remove" in c]
    assert len(remove_calls) == 2
    # `git worktree prune` here is repository-global against a `.git` that is
    # bind-mounted and shared with the host, so it dropped every host-side
    # `/tmp/tmp.*/rebase-*` registration (tests/test_worktree_prune_scoping.py).
    # `_prune_leerie_worktrees` asks git what it WOULD prune (`-n -v`) and
    # removes only entries under this run's own directory.
    assert not any(c[-2:] == ["worktree", "prune"] for c in calls), (
        "a bare repository-global prune must not be issued from inside the "
        f"container: {calls}")
    assert any(c[-4:] == ["worktree", "prune", "-n", "-v"]
               for c in calls), calls


def test_cleanup_full_purge_deletes_run_dir(leerie, tmp_path, monkeypatch):
    """With full_purge=True, the run_dir is removed via shutil.rmtree."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    (leerie._run_worktrees(run_dir)).mkdir(parents=True)
    (run_dir / "state.json").write_text("{}")
    st = _FakeState(run_id, run_dir)

    monkeypatch.setattr(leerie.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, "", ""))

    assert run_dir.exists()
    leerie._cleanup_on_abnormal_exit(st, full_purge=True)
    assert not run_dir.exists(), (
        "full_purge=True must remove the run_dir entirely"
    )


def test_cleanup_rm_rf_fallback_when_git_leaves_dir(leerie, tmp_path,
                                                    monkeypatch):
    """When `git worktree remove` returns nonzero (or zero) but does NOT
    actually delete the directory — e.g. git already pruned the worktree
    from its registry on a previous pass — the cleanup must fall back to
    rm -rf so the surviving directory doesn't block resume's
    new-worktree.sh from re-creating the worktree at the same path.

    Observed in finalmemoriam on 2026-05-28: an overnight run timed out
    on node_modules under the old 30s cap, cleanup logged a failure,
    git later pruned its registry, and the surviving worktree dir
    blocked resume the next morning with
    `fatal: '...' already exists`."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    wt_a = leerie._run_worktrees(run_dir) / "feat-001"
    wt_a.mkdir(parents=True)
    # Put something in the worktree (simulates leftover node_modules).
    (wt_a / "leftover.txt").write_text("stale")
    st = _FakeState(run_id, run_dir)

    # Simulate git's behavior in the failure scenario: subprocess.run
    # succeeds (no exception) but git does nothing on disk (returns
    # nonzero because the worktree isn't tracked).
    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "fatal: not a worktree")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    assert wt_a.exists()
    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    assert not wt_a.exists(), (
        "cleanup must rm -rf the worktree dir when git worktree remove "
        "leaves it behind, otherwise resume's new-worktree.sh will "
        "fail with 'already exists' when it tries to re-create the "
        "worktree at the same path."
    )


def test_cleanup_rm_rf_fallback_after_timeout(leerie, tmp_path, monkeypatch):
    """Mirror of the above for the timeout case: subprocess.TimeoutExpired
    is raised mid-removal, but the directory survives (with partial
    contents). Cleanup must still fall back to rm -rf so the surviving
    dir doesn't block resume."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    wt_a = leerie._run_worktrees(run_dir) / "feat-001"
    wt_a.mkdir(parents=True)
    (wt_a / "leftover.txt").write_text("stale")
    st = _FakeState(run_id, run_dir)

    def fake_run(cmd, **kwargs):
        # Only timeout for the worktree-remove call; let prune succeed.
        if cmd[:3] == ["git", "worktree", "remove"]:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    assert not wt_a.exists(), (
        "cleanup must rm -rf after a TimeoutExpired so the surviving "
        "dir doesn't persist across runs."
    )


def test_cleanup_worktree_removal_budget_is_shared_not_per_entry(
        leerie, tmp_path, monkeypatch):
    """The 240s worktree-removal ceiling must be a single budget shared
    across the whole loop, not re-applied to every entry. Worktrees under
    one run typically share the same underlying stall (they're all removed
    from the same bind-mounted `.git`), so a fixed per-entry timeout lets a
    real multi-subtask wave (15-20+ worktrees) spend up to
    240s * worktree_count on one abnormal exit.

    Simulates each `git worktree remove` call consuming 100s of simulated
    wall-clock time via a monkeypatched `time.monotonic`. With a shared
    240s budget, only the first 3 of 4 entries get a chance to call
    subprocess.run before the deadline passes; the 4th must skip straight
    to the rm -rf fallback. Every worktree must still end up removed."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    worktrees_dir = leerie._run_worktrees(run_dir)
    entries = []
    for i in range(4):
        wt = worktrees_dir / f"feat-{i:03d}"
        wt.mkdir(parents=True)
        (wt / "f.txt").write_text("x")
        entries.append(wt)
    st = _FakeState(run_id, run_dir)

    fake_now = [0.0]
    monkeypatch.setattr(leerie.time, "monotonic", lambda: fake_now[0])

    calls = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["git", "worktree", "remove"]:
            calls.append(kwargs.get("timeout"))
            fake_now[0] += 100  # simulate a 100s stall consumed by this call
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)

    assert len(calls) < len(entries), (
        "every entry made a git worktree remove call — the shared 240s "
        f"budget was not enforced against cumulative elapsed time; "
        f"per-call timeouts were: {calls!r}"
    )
    for wt in entries:
        assert not wt.exists(), (
            f"{wt} must be removed via the rm -rf fallback even when its "
            "git worktree remove call was skipped for budget exhaustion"
        )


def test_cleanup_rm_rf_skips_when_path_escapes_sandbox(leerie, tmp_path,
                                                      monkeypatch):
    """Belt-and-suspenders: the rm -rf fallback must verify the
    resolved path lies within the worktrees dir before deleting. If a
    refactor or symlink ever caused entry.resolve().parent to escape
    the sandbox, the rm would be a no-op rather than a destructive
    misfire."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    worktrees_dir = leerie._run_worktrees(run_dir)
    worktrees_dir.mkdir(parents=True)
    # Create a real file outside the sandbox.
    outside = tmp_path / "outside_target"
    outside.mkdir()
    (outside / "important.txt").write_text("do not delete")
    # Symlink from inside the worktrees dir to the outside path.
    sym = worktrees_dir / "feat-001"
    sym.symlink_to(outside)
    st = _FakeState(run_id, run_dir)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    # The symlink itself may or may not survive (resolve depends on
    # what counts as a directory iteration), but the OUTSIDE target
    # must survive — that's the load-bearing invariant.
    assert outside.exists()
    assert (outside / "important.txt").exists()
    assert (outside / "important.txt").read_text() == "do not delete"


def test_cleanup_no_purge_preserves_run_dir(leerie, tmp_path, monkeypatch):
    """full_purge=False leaves the run_dir intact (worktrees may be
    removed, but state.json and the dir itself survive)."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    (leerie._run_worktrees(run_dir)).mkdir(parents=True)
    (run_dir / "state.json").write_text("{}")
    st = _FakeState(run_id, run_dir)

    monkeypatch.setattr(leerie.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, "", ""))

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    assert run_dir.exists(), "full_purge=False must preserve the run_dir"
    assert (run_dir / "state.json").exists(), "state.json must survive non-purge cleanup"


def test_cleanup_full_purge_deletes_no_branch(leerie, tmp_path, monkeypatch):
    """full_purge=True removes the run directory — the run's own repository
    (`<run-dir>/repo`) with it, which holds every branch of the run (DESIGN
    §6 *The run's own repository*) — and runs no `git for-each-ref` or
    `git branch -D`: nothing of the run is in the user's repository to
    delete. It replaces the branch enumeration this test used to pin."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    leerie._run_repo_path(run_dir).mkdir(parents=True)
    st = _FakeState(run_id, run_dir)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=True)

    assert not run_dir.exists()
    assert [c for c in calls
            if c[:2] == ["git", "for-each-ref"] or "-D" in c] == []


# --- main() try/except/finally pinning -----------------------------------

def _main_body() -> str:
    """Extract main()'s body from leerie.py source."""
    src = LEERIE_PY.read_text()
    m = re.search(
        r"^def main\(\) -> int \| None:\n(.*?)(?=^(?:def |class |@|if __name__))",
        src, re.DOTALL | re.MULTILINE,
    )
    assert m
    return m.group(1)


def test_main_calls_install_signal_handlers():
    body = _main_body()
    assert "_install_signal_handlers()" in body


def test_main_keyboard_interrupt_no_full_purge():
    """SIGINT (KeyboardInterrupt) → full_purge=False. Pin the per-exception
    flag selection so a refactor can't silently regress Ctrl-C from
    'preserve and resume' back to the old 'throw it away' behavior
    (DESIGN §6 *Cleanup on abnormal exit*: every abnormal exit
    preserves state and branches; only worktrees are torn down).

    Anchor on outer-try indentation (4 spaces) so an inner
    `except KeyboardInterrupt` nested under a deeper indent — e.g.
    the RateLimitedExit arm's sleep-interrupt guard — doesn't shadow
    the outer clause."""
    body = _main_body()
    # Find the OUTER except KeyboardInterrupt block (4-space indent).
    m = re.search(
        r"\n    except KeyboardInterrupt:(.*?)(?=^\s*except |^\s*finally:)",
        body, re.DOTALL | re.MULTILINE,
    )
    assert m, ("could not locate outer except KeyboardInterrupt block "
               "in main() at the 4-space indent")
    block = m.group(1)
    assert "full_purge = False" in block
    assert "full_purge = True" not in block


def test_main_rate_limit_sleep_catches_keyboard_interrupt():
    """Ctrl-C during the auto-resume sleep must produce the friendly
    'state preserved' message and exit 130, not a silent exit. The
    cleanup→sleep→re-exec logic (and its local KeyboardInterrupt catch
    around `time.sleep`) now lives in the shared `_sleep_then_reexec`
    helper; the RateLimitedExit arm calls it and maps a True return to
    exit 130. Pin both halves: the helper has the local catch, and the
    arm routes through it. (The helper's Ctrl-C→return-True behavior is
    exercised behaviorally in test_session_limit_detector.py.)"""
    src = (Path(__file__).resolve().parent.parent
           / "orchestrator" / "leerie.py").read_text()
    # The helper owns the sleep + local KeyboardInterrupt catch.
    hm = re.search(
        r"\ndef _sleep_then_reexec\(.*?\):(.*?)(?=\n\ndef |\n\nasync def )",
        src, re.DOTALL,
    )
    assert hm, "could not locate _sleep_then_reexec in leerie.py"
    helper = hm.group(1)
    assert "time.sleep" in helper
    assert "except KeyboardInterrupt" in helper, (
        "_sleep_then_reexec must locally catch KeyboardInterrupt around "
        "time.sleep so Ctrl-C during the auto-resume wait produces the "
        "'state preserved' message rather than a silent exit.")
    assert "os.execv" in helper, "_sleep_then_reexec must re-exec resume"
    assert "InterruptedBySignal" in helper, (
        "_sleep_then_reexec must also catch InterruptedBySignal (SIGTERM/"
        "SIGHUP) around time.sleep so it maps to 128+signum rather than "
        "escaping as a bare traceback.")
    # The RateLimitedExit arm routes through the helper and adopts its returned
    # exit code (130 SIGINT / 143 SIGTERM / 75 execv-fail) via `exit_code = rc`.
    body = _main_body()
    m = re.search(
        r"\n    except RateLimitedExit[^:]*:(.*?)(?=\n    except |\n    finally:)",
        body, re.DOTALL,
    )
    assert m, "could not locate except RateLimitedExit block in main()"
    block = m.group(1)
    assert "_sleep_then_reexec(st, wait_seconds, reason)" in block
    assert "exit_code = rc" in block


def test_main_interrupted_by_signal_no_full_purge():
    """SIGTERM/SIGHUP → full_purge=False (preserve for resume)."""
    body = _main_body()
    m = re.search(
        r"except InterruptedBySignal[^:]*:(.*?)(?=^\s*except |^\s*finally:)",
        body, re.DOTALL | re.MULTILINE,
    )
    assert m, "could not locate except InterruptedBySignal block in main()"
    block = m.group(1)
    assert "full_purge = False" in block


def test_main_worker_error_no_full_purge():
    """WorkerError and an exhausted worker budget → preserve for resume
    (user can fix the issue, or raise --max-workers, and continue)."""
    body = _main_body()
    m = re.search(
        r"except (\(WorkerError, WorkerBudgetExhausted\)|WorkerError)"
        r"[^:]*:(.*?)(?=^\s*except |^\s*finally:)",
        body, re.DOTALL | re.MULTILINE,
    )
    assert m, "could not locate except WorkerError block in main()"
    assert m.group(1) == "(WorkerError, WorkerBudgetExhausted)"
    block = m.group(2)
    assert "full_purge = False" in block


def test_main_finally_calls_cleanup():
    body = _main_body()
    assert "_cleanup_on_abnormal_exit(st, full_purge=full_purge)" in body


def test_main_system_exit_not_treated_as_unhandled():
    """`die()` raises SystemExit. main() must catch it explicitly (before
    the catch-all `except BaseException`) and re-raise without logging
    'unhandled exception' — die() is the *clean* exit mechanism and the
    user already got the right error message."""
    body = _main_body()
    # Look for an `except SystemExit` block that appears before the
    # catch-all `except BaseException` block. Anchor on the outer
    # try-block indentation (4 spaces) so an inner `except BaseException`
    # nested under a deeper indent — e.g. the RateLimitedExit arm's
    # cleanup-failure guard — doesn't shadow the outer clause.
    sysexit_pos = body.find("\n    except SystemExit")
    base_pos = body.find("\n    except BaseException")
    assert sysexit_pos != -1, (
        "main() must explicitly catch SystemExit so die() calls aren't "
        "mistakenly logged as unhandled exceptions"
    )
    assert base_pos != -1, (
        "main() must have a catch-all except BaseException clause at "
        "the outer try-block indent"
    )
    assert sysexit_pos < base_pos, (
        "except SystemExit must appear BEFORE except BaseException — "
        "otherwise the catch-all matches first (BaseException is the "
        "superclass) and SystemExit gets the unhandled-exception path"
    )


# --- Subprocess-tree termination (DESIGN §6 "Worker subtree termination") -
#
# Pin the discipline that satisfies the design contract: every subprocess
# spawn passes start_new_session=True (isolating the worker into its own
# POSIX session); every exception-cleanup path routes through
# _terminate_proc_tree (which combines killpg with a PPID walk to reach
# detached descendants); and `_invoke` wires a _DescendantTracker that
# observes the worker's descendants throughout its lifetime so they can
# be reaped even on a clean exit (Claude Code's run_in_background
# subprocesses outlive the worker and reparent to PID 1).

def test_every_subprocess_spawn_uses_start_new_session():
    """Static: every `asyncio.create_subprocess_exec` in leerie.py must
    pass `start_new_session=True` so the worker is isolated into its own
    POSIX session. This is required so that on cleanup, `os.killpg(proc.pid)`
    does not accidentally signal the orchestrator's own process group."""
    src = LEERIE_PY.read_text()
    # Find every create_subprocess_exec(...) call. Match across lines
    # via DOTALL; bound on the closing `)` at the natural call indent.
    calls = re.findall(
        r"asyncio\.create_subprocess_exec\((.*?)\n    \)",
        src, re.DOTALL,
    )
    assert calls, ("expected at least one create_subprocess_exec call "
                   "in leerie.py")
    for i, body in enumerate(calls):
        assert "start_new_session=True" in body, (
            f"create_subprocess_exec call #{i + 1} is missing "
            f"start_new_session=True. Without session isolation, "
            f"`os.killpg(proc.pid, ...)` in the cleanup path could "
            f"signal the orchestrator's own process group. "
            f"DESIGN §6 'Worker subtree termination on every exit'. "
            f"Call body:\n{body}"
        )


def test_no_bare_proc_kill_outside_terminate_proc_tree(leerie):
    """Static: `proc.kill()` (which kills only the direct child PID)
    must not appear anywhere in leerie.py. Every subprocess-cleanup path
    must instead route through `_terminate_proc_tree`, which combines
    `killpg` on the leader's group with a PPID walk to reach detached
    descendants (Claude Code's Bash tool runs in its own POSIX session,
    so `killpg(claude_p_pgid)` alone does not reach it).

    A regression that puts `proc.kill()` back into `_run_proc` or
    `_invoke`'s exception handlers would silently re-leak the
    detached descendants. This test pins that against drift."""
    src = LEERIE_PY.read_text()
    # Locate _terminate_proc_tree's body so we can exclude it from
    # the scan (defensive — the current implementation doesn't call
    # proc.kill() either, but we don't want this test to lock the
    # helper's internal mechanism).
    helper_src = inspect.getsource(leerie._terminate_proc_tree)
    src_outside_helper = src.replace(helper_src, "")
    matches = re.findall(r"\bproc\.kill\(\)", src_outside_helper)
    assert not matches, (
        f"found {len(matches)} bare proc.kill() call(s) outside "
        f"_terminate_proc_tree. Every subprocess cleanup path must "
        f"route through _terminate_proc_tree to reach descendants in "
        f"detached POSIX sessions (Claude Code's Bash tool spawns its "
        f"command in its own session, so `killpg` on the worker's "
        f"group does not reach it)."
    )


def test_run_proc_and_invoke_exception_handlers_call_terminate_proc_tree():
    """Static: both subprocess wrappers' `except` blocks must invoke
    `_terminate_proc_tree`. Source-pin to catch the case where someone
    refactors and accidentally drops one of the four handlers."""
    src = LEERIE_PY.read_text()
    # `_run_proc`: from its def to the matching `return subprocess.CompletedProcess`
    m_run = re.search(
        r"async def _run_proc\(.*?\n    return subprocess\.CompletedProcess",
        src, re.DOTALL,
    )
    assert m_run, "could not locate _run_proc body in leerie.py"
    run_proc_body = m_run.group(0)
    # `_invoke` is a top-level `async def`. Bound on the next top-level
    # def (also flush-left) so we don't bleed into _capture_call or
    # claude_p downstream.
    m_inv = re.search(
        r"\nasync def _invoke\(.*?\n(?=async def |def )",
        src, re.DOTALL,
    )
    assert m_inv, "could not locate _invoke body in leerie.py"
    invoke_body = m_inv.group(0)

    for label, body in [("_run_proc", run_proc_body), ("_invoke", invoke_body)]:
        # Each function must terminate the proc tree on TimeoutError
        # and on the catch-all BaseException. Count occurrences rather
        # than slicing nested blocks (which is brittle to inner
        # try/except inside _invoke's coroutines like _read_stream).
        # Both regexes allow non-await statements (e.g. a synchronous
        # watchdog_task.cancel()) between the `except` line and the
        # _terminate_proc_tree call — the invariant being pinned is
        # "the handler calls _terminate_proc_tree", not "_terminate is
        # the literal next line."
        timeout_present = re.search(
            r"except asyncio\.TimeoutError:.*?\n\s*await _terminate_proc_tree\(proc\)",
            body, re.DOTALL,
        )
        base_present = re.search(
            r"except BaseException:.*?\n\s*await _terminate_proc_tree\(proc\)",
            body, re.DOTALL,
        )
        assert timeout_present, (
            f"{label}'s `except asyncio.TimeoutError` handler must "
            f"`await _terminate_proc_tree(proc)`."
        )
        assert base_present, (
            f"{label}'s `except BaseException` handler must call "
            f"`await _terminate_proc_tree(proc)` to terminate the "
            f"worker's whole process group before re-raising."
        )


@pytest.mark.skipif(
    os.name == "nt",
    reason="start_new_session is a no-op on Windows; the POSIX "
           "process-group semantics this test exercises don't apply.",
)
def test_terminate_proc_tree_reaps_grandchildren(leerie):
    """Behavioral: spawn a subprocess with start_new_session=True that
    itself launches a long-running grandchild, then call
    _terminate_proc_tree and assert the grandchild is gone.

    Static tests above pin the spelling (`start_new_session=True`,
    `_terminate_proc_tree` calls); this one pins the semantics — the
    actual property the DESIGN §6 contract promises."""
    import asyncio
    import time

    async def _run():
        # Parent shell: spawn a `sleep 60` in the background, print its
        # PID on stdout, then wait. When we kill the group, the sleep
        # must die too. `exec sleep` would replace the parent — we want
        # a *separate* grandchild PID to verify the group kill reaches
        # past the immediate child.
        script = (
            "sleep 60 & "
            "child=$!; "
            "echo $child; "
            # Hold the parent alive so the group exists when we signal
            # it; without this the parent exits after the background
            # spawn and the test races.
            "wait $child"
        )
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        # Read the grandchild PID off the parent's stdout.
        line = await proc.stdout.readline()
        grandchild_pid = int(line.strip())
        # Sanity: parent and grandchild are alive.
        assert _pid_alive(proc.pid), "parent died before test could run"
        assert _pid_alive(grandchild_pid), "grandchild never started"

        try:
            await leerie._terminate_proc_tree(proc)
        finally:
            # Safety net: if the helper somehow didn't reap the
            # grandchild, do it ourselves so a failing test doesn't
            # leak a 60-second sleeper.
            if _pid_alive(grandchild_pid):
                try:
                    os.kill(grandchild_pid, _signal.SIGKILL)
                except ProcessLookupError:
                    pass

        # The parent must be reaped.
        assert proc.returncode is not None, "parent was not reaped"
        # The grandchild must be gone within a small window. The
        # helper's grace is _PROC_TREE_GRACE_SEC (2s) plus the
        # SIGKILL pass — give 3s total for the kernel to flush.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _pid_alive(grandchild_pid):
                break
            await asyncio.sleep(0.05)
        assert not _pid_alive(grandchild_pid), (
            f"grandchild PID {grandchild_pid} survived "
            f"_terminate_proc_tree — the process-group kill is not "
            f"reaching past the immediate child. This is the DESIGN "
            f"§6 'Worker subtree termination' contract failing."
        )

    asyncio.run(_run())


def _pid_alive(pid: int) -> bool:
    """True if a process with the given PID exists and we can signal
    it. `os.kill(pid, 0)` is the POSIX idiom — no signal is delivered;
    it only does the permission/existence check."""
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # The PID exists but we don't own it — for our test's purposes
        # (it's a process we spawned ourselves) this should never
        # happen, but treat it as "alive" to avoid false negatives.
        return True


@pytest.mark.skipif(
    os.name == "nt",
    reason="start_new_session is a no-op on Windows; the POSIX "
           "process-group semantics this test exercises don't apply.",
)
def test_terminate_proc_tree_sigkills_after_sigterm_timeout(leerie):
    """Behavioral: a leader that TRAPS SIGTERM (ignores it) must still be
    reaped — _terminate_proc_tree waits _PROC_TREE_GRACE_SEC for a clean
    exit, then falls back to SIGKILL and reaps the leader itself via the
    `not exited_cleanly` branch (the `asyncio.TimeoutError` pass and the
    subsequent `asyncio.shield(proc.wait())` reap)."""
    import asyncio
    import time

    async def _run():
        script = (
            "trap '' TERM; "
            "sleep 60"
        )
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        # Give bash a moment to install the trap before we signal it.
        await asyncio.sleep(0.2)
        assert _pid_alive(proc.pid), "leader died before test could run"

        start = time.monotonic()
        await leerie._terminate_proc_tree(proc)
        elapsed = time.monotonic() - start

        # The leader ignored SIGTERM, so this must have taken at least
        # the grace window before the SIGKILL pass fired.
        assert elapsed >= leerie._PROC_TREE_GRACE_SEC, (
            f"_terminate_proc_tree returned in {elapsed:.2f}s — too fast "
            f"to have waited out the SIGTERM grace window against a "
            f"leader that traps SIGTERM."
        )
        # The leader must have been reaped (returncode set) despite
        # ignoring SIGTERM — this is the `not exited_cleanly` reap path.
        assert proc.returncode is not None, (
            "leader was not reaped after the SIGKILL fallback"
        )
        assert not _pid_alive(proc.pid), (
            f"leader PID {proc.pid} survived _terminate_proc_tree's "
            f"SIGKILL fallback"
        )

    asyncio.run(_run())


def test_cleanup_skips_non_directory_entries_in_worktrees_dir(leerie, tmp_path,
                                                               monkeypatch):
    """A stray non-directory file directly under worktrees/ (e.g. a
    leftover lockfile) must be skipped by the removal loop rather than
    passed to `git worktree remove`."""
    run_id = "feat-x-aaa111"
    run_dir = tmp_path / "runs" / run_id
    worktrees_dir = leerie._run_worktrees(run_dir)
    worktrees_dir.mkdir(parents=True)
    (worktrees_dir / "stray.lock").write_text("not a directory")
    # The run's own repository, where its worktrees are registered (DESIGN
    # §6 *The run's own repository*); without one nothing is pruned.
    _fake_run_repo(leerie, run_dir)
    st = _FakeState(run_id, run_dir)

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, str(tmp_path / ".git") + "\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._cleanup_on_abnormal_exit(st, full_purge=False)

    remove_calls = [c for c in calls if "worktree" in c and "remove" in c]
    assert not remove_calls, (
        f"a non-directory entry under worktrees/ must never be passed to "
        f"`git worktree remove`: {calls}"
    )
    # The file itself is untouched — the loop's `continue` skips it
    # entirely rather than attempting any removal.
    assert (worktrees_dir / "stray.lock").exists()


def test_prune_leerie_worktrees_removes_matching_stale_entry(leerie, tmp_path,
                                                              monkeypatch):
    """`_prune_leerie_worktrees` parses `git worktree prune -n -v`'s
    "Removing worktrees/<name>: ..." lines (which git emits on stderr),
    attributes each to a path via the entry's `gitdir` file, and removes
    only the git-common-dir registration whose resolved worktree path
    falls under the given root."""
    leerie_root = tmp_path / "runs" / "feat-x-aaa111"
    leerie_root.mkdir(parents=True)
    # The run's own repository, where its worktrees are registered (DESIGN
    # §6 *The run's own repository*); without one nothing is pruned.
    _fake_run_repo(leerie, leerie_root)
    worktree_path = leerie._run_worktrees(leerie_root) / "feat-001"
    worktree_path.mkdir(parents=True)

    git_common_dir = tmp_path / "shared-git" / ".git"
    entry_dir = git_common_dir / "worktrees" / "feat-001"
    entry_dir.mkdir(parents=True)
    (entry_dir / "gitdir").write_text(str(worktree_path / ".git") + "\n")

    def fake_run(cmd, **kwargs):
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, str(git_common_dir) + "\n", "")
        if "prune" in cmd:
            # Real git emits this line on stderr, not stdout.
            return subprocess.CompletedProcess(
                cmd, 0, "",
                f"Removing worktrees/feat-001: gitdir file points to "
                f"non-existent location\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    assert entry_dir.exists()
    leerie._prune_leerie_worktrees(leerie_root)
    assert not entry_dir.exists(), (
        "a stale worktree registration whose resolved path falls under "
        "leerie_root must be removed from the shared git-common-dir"
    )


def test_prune_leerie_worktrees_leaves_out_of_scope_entry(leerie, tmp_path,
                                                           monkeypatch):
    """A stale registration whose resolved path falls OUTSIDE the given
    root (e.g. it belongs to a sibling run, or the host) must be left
    alone — the scoped replacement for a bare `git worktree prune` exists
    specifically so leerie never touches registrations it doesn't own."""
    leerie_root = tmp_path / "runs" / "feat-x-aaa111"
    leerie_root.mkdir(parents=True)
    # The run's own repository, where its worktrees are registered (DESIGN
    # §6 *The run's own repository*); without one nothing is pruned.
    _fake_run_repo(leerie, leerie_root)

    other_worktree = tmp_path / "elsewhere" / "not-ours"
    other_worktree.mkdir(parents=True)

    git_common_dir = tmp_path / "shared-git" / ".git"
    entry_dir = git_common_dir / "worktrees" / "not-ours"
    entry_dir.mkdir(parents=True)
    (entry_dir / "gitdir").write_text(str(other_worktree / ".git") + "\n")

    def fake_run(cmd, **kwargs):
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, str(git_common_dir) + "\n", "")
        if "prune" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, "",
                "Removing worktrees/not-ours: gitdir file points to "
                "non-existent location\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._prune_leerie_worktrees(leerie_root)
    assert entry_dir.exists(), (
        "a registration outside leerie_root must not be removed"
    )


def test_prune_leerie_worktrees_swallows_rev_parse_failure(leerie, tmp_path,
                                                            monkeypatch):
    """A failing (or timing-out) `git rev-parse --git-common-dir` must
    make the function decline silently rather than raise — pruning is
    best-effort housekeeping and must never take down the caller."""
    # The run's own repository, where its worktrees are registered (DESIGN
    # §6 *The run's own repository*); without one nothing is pruned.
    _fake_run_repo(leerie, tmp_path)
    def fake_run(cmd, **kwargs):
        if "rev-parse" in cmd:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0))
        raise AssertionError(f"unexpected call: {cmd}")
    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    leerie._prune_leerie_worktrees(tmp_path)  # must not raise


# --- PPID-walk + detached-session reaping ----------------------------------

@pytest.mark.skipif(
    os.name == "nt",
    reason="PPID walk + start_new_session semantics are POSIX-only.",
)
def test_terminate_proc_tree_reaps_detached_session_grandchildren(leerie):
    """Leerie's worker (`claude -p`) spawns the Claude Code Bash tool via
    `spawn({detached: true})`, which puts the Bash tool subprocess into a
    NEW POSIX session — its PGID == its own PID, distinct from the
    worker's PGID. `os.killpg(worker_pgid)` does NOT reach it.

    The helper must instead walk the PPID chain (which stays intact while
    the parent lives) and signal every descendant by PID.

    This test exercises that exact shape: a "worker" Python process whose
    immediate child is in a *new session*, and the child has grandchildren.
    The helper must reach all the way down."""
    import asyncio
    import subprocess
    import time

    # Mimic Claude Code's spawn({detached: true}) by having the worker
    # spawn its child with start_new_session=True. Leerie wouldn't use
    # this pattern for its own subprocesses, but `claude -p` does, and
    # `_terminate_proc_tree` must handle it.
    WORKER_PYTHON = (
        "import subprocess, time\n"
        "child = subprocess.Popen(\n"
        "    ['bash', '-c', 'sleep 47474 & sleep 47474 & wait'],\n"
        "    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
        "    start_new_session=True,\n"
        ")\n"
        "time.sleep(300)\n"
    )

    async def _run():
        proc = await asyncio.create_subprocess_exec(
            "python3", "-c", WORKER_PYTHON,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        # Wait for the detached bash + its sleeps to appear
        for _ in range(40):
            await asyncio.sleep(0.1)
            descs = leerie._enumerate_descendants(proc.pid)
            if len(descs) >= 3:  # bash + 2 sleeps
                break
        else:
            try:
                proc.kill()
                await proc.wait()
            except BaseException:
                pass
            pytest.fail("worker never produced expected descendants")

        # Confirm the detached child has its own PGID
        detached_pids = [d for d in descs
                         if subprocess.run(
                             ["ps", "-p", str(d), "-o", "command="],
                             capture_output=True, text=True
                         ).stdout.strip().startswith("bash")]
        assert detached_pids, "no detached bash found among descendants"
        detached_pid = detached_pids[0]
        detached_pgid = int(subprocess.run(
            ["ps", "-p", str(detached_pid), "-o", "pgid="],
            capture_output=True, text=True
        ).stdout.strip())
        worker_pgid = proc.pid  # start_new_session=True ⇒ PGID == PID
        assert detached_pgid != worker_pgid, (
            "test setup invalid: detached child is in the same PGID as "
            "the worker. This test must exercise the detached-session "
            "case, which requires the child to be in a NEW session."
        )

        sleep_descs = [d for d in descs if subprocess.run(
            ["ps", "-p", str(d), "-o", "command="],
            capture_output=True, text=True
        ).stdout.strip().startswith("sleep 47474")]
        assert len(sleep_descs) == 2, f"expected 2 sleeps, got {len(sleep_descs)}"

        # Run the fix. All descendants must die — including the ones in
        # the detached session that killpg(worker_pgid) cannot reach.
        try:
            await leerie._terminate_proc_tree(proc)
        finally:
            # Safety net so a broken helper doesn't leak a 5-minute sleep
            for d in descs:
                try: os.kill(d, _signal.SIGKILL)
                except ProcessLookupError: pass

        # All sleeps must be gone
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            alive = [d for d in sleep_descs if _pid_alive(d)]
            if not alive:
                break
            await asyncio.sleep(0.05)
        survivors = [d for d in sleep_descs if _pid_alive(d)]
        assert not survivors, (
            f"detached-session sleeps survived _terminate_proc_tree: "
            f"{survivors}. The PPID-walk did not reach descendants whose "
            f"PGID differs from the worker's. Claude Code's Bash tool "
            f"runs in its own session, so `os.killpg(worker_pgid)` "
            f"alone cannot reach it — the cleanup helper must combine "
            f"killpg with a PPID-walk."
        )

    asyncio.run(_run())


def test_terminate_proc_tree_swallows_signal_and_wait_failures(leerie, monkeypatch):
    """`_terminate_proc_tree` must never raise, even when every OS call it
    makes fails: `os.killpg` raising (process/group already gone), the
    grace-window `proc.wait()` timing out, and the final reap's
    `asyncio.shield(proc.wait())` also raising. All three are documented as
    swallowed — this drives each branch directly rather than relying on a
    real process to happen to hit them."""
    import asyncio

    class _FakeProc:
        pid = 999999999  # never a real PID; killpg/wait must not find it
        def __init__(self):
            self.wait_calls = 0

        async def wait(self):
            self.wait_calls += 1
            if self.wait_calls == 1:
                # Never returns before the grace window elapses — forces
                # the asyncio.TimeoutError branch in the try/except.
                await asyncio.sleep(999)
            # Second call (the post-SIGKILL reap in `finally`) raises,
            # exercising the reap's own except-and-swallow branch.
            raise ProcessLookupError("already reaped")

    monkeypatch.setattr(leerie, "_PROC_TREE_GRACE_SEC", 0.05)
    monkeypatch.setattr(leerie, "_enumerate_descendants", lambda pid: set())

    def _raising_killpg(pgid, sig):
        raise ProcessLookupError("no such process group")

    monkeypatch.setattr(leerie.os, "killpg", _raising_killpg)

    fake = _FakeProc()
    # Must complete cleanly — every failure path is swallowed by design.
    asyncio.run(leerie._terminate_proc_tree(fake))
    assert fake.wait_calls == 2


# --- Success-path cleanup via _DescendantTracker ---------------------------

@pytest.mark.skipif(
    not _sys0.platform.startswith("linux"),
    reason="the tracker records a descendant by its /proc start time and "
           "signals it through a pidfd, both Linux-only",
)
def test_descendant_tracker_reaps_orphaned_backgrounded_subprocess(leerie):
    """Even on a clean leader exit, Claude Code's `run_in_background:
    true` Bash tool calls leak — the backgrounded subprocesses are spawned
    in detached POSIX sessions and reparent to PID 1 the moment their
    immediate parent exits.

    A naive post-exit PPID-walk finds nothing (the orphans are no longer
    descendants of the dead leader). `_DescendantTracker` solves this by
    polling `_enumerate_descendants` THROUGHOUT the leader's life and
    accumulating every PID it ever sees. At exit, the accumulated set
    is SIGKILLed — catching the now-orphaned children."""
    import asyncio
    import subprocess

    async def _run():
        # Leader backgrounds a sleep then waits briefly so the tracker has
        # at least one poll cycle to observe the sleep before the leader
        # exits.
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c",
            "sleep 38383 < /dev/null > /dev/null 2>&1 & "
            "echo $! ; "
            "sleep 1",  # keep parent alive 1s so tracker's 0.5s poll catches the sleep
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        tracker = leerie._DescendantTracker(proc.pid)
        tracker.start()
        # Read the sleep PID off stdout
        line = await proc.stdout.readline()
        sleep_pid = int(line.strip())
        # Let the leader exit cleanly
        await proc.wait()
        # At this point sleep_pid should be orphaned (PPID=1) but still
        # alive. The tracker should have observed it during its ~0.5s
        # poll while the parent was alive.
        await asyncio.sleep(0.1)  # let kernel reparent
        # stop_and_reap must kill the orphaned sleep
        leaked = await tracker.stop_and_reap()
        assert leaked >= 1, (
            f"tracker reaped {leaked} descendants — expected at least 1 "
            f"(the backgrounded sleep that became an orphan when its "
            f"parent exited). The tracker did not observe the sleep "
            f"during its polling window."
        )
        # Verify the sleep actually died
        await asyncio.sleep(0.2)
        assert not _pid_alive(sleep_pid), (
            f"sleep PID {sleep_pid} survived tracker.stop_and_reap. The "
            f"tracker recorded the PID but SIGKILL didn't deliver — "
            f"likely a permission or signal-delivery bug."
        )

    try:
        asyncio.run(_run())
    finally:
        # Safety net
        subprocess.run(["pkill", "-9", "-f", "sleep 38383"], capture_output=True)


# --- Module-level helper unit tests ----------------------------------------

@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX-only test.",
)
def test_enumerate_descendants_returns_indirect_children(leerie):
    """`_enumerate_descendants(root_pid)` must walk transitively, not just
    list direct children. Spawn a 3-deep chain and assert all 3 are
    found."""
    import subprocess
    # outer bash → (sub-bash backgrounded with &) → sleep
    # The outer bash MUST keep running (its trailing `wait` is what holds it
    # alive) so the PPID chain stays intact while we measure. Without the
    # `& wait` shape, outer bash would exec into the sub-bash via tail-call
    # optimization and the chain would only be 2-deep.
    leader = subprocess.Popen(
        ["bash", "-c", "bash -c 'sleep 28282 & wait' & wait"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    import time
    time.sleep(1.5)
    try:
        descs = leerie._enumerate_descendants(leader.pid)
        # Should find: inner bash (level 1), sleep (level 2)
        assert len(descs) >= 2, (
            f"_enumerate_descendants found only {len(descs)} descendants "
            f"(expected at least 2 — inner bash + sleep). Walk is not "
            f"transitive."
        )
    finally:
        leader.kill()
        subprocess.run(["pkill", "-9", "-f", "sleep 28282"], capture_output=True)
        leader.wait()


def test_enumerate_descendants_returns_empty_for_nonexistent_pid(leerie):
    """Sanity: a sentinel PID with no children returns empty set."""
    assert leerie._enumerate_descendants(999_999_999) == set()


def test_enumerate_descendants_empty_on_ps_failure(leerie, monkeypatch):
    """A failing `ps` (e.g. no permission, or missing binary) must return
    an empty set rather than raising — callers fall back to the
    leader-only kill path."""
    def fake_run(cmd, **kwargs):
        raise subprocess.SubprocessError("ps failed")

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    assert leerie._enumerate_descendants(123) == set()


def test_enumerate_descendants_skips_malformed_lines(leerie, monkeypatch):
    """A `ps` line with too few fields, or non-integer pid/ppid, must be
    skipped rather than raising — the parse loop tolerates a garbled
    snapshot."""
    fake_ps = (
        "  PID  PPID\n"
        "  10\n"                # too few fields -> skipped
        "  abc   def\n"         # non-integer -> skipped
        "  20    10\n"          # real child of 10, but 10 is unparsed
        "  30     1\n"          # child of root's non-existent parent
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    # root_pid=1: the only well-formed row naming ppid 1 is pid 30 (pid 20's
    # declared parent, 10, was itself a malformed row and so never entered
    # children_of). The point of this test is that no exception propagates
    # and the malformed rows contribute nothing beyond that.
    assert leerie._enumerate_descendants(1) == {30}


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX-only test.",
)
def test_descendant_tracker_is_safe_on_nonexistent_pid(leerie):
    """`_DescendantTracker(sentinel_pid).stop_and_reap()` must not raise —
    used in `_invoke`'s success path and must be idempotent even when the
    leader has no descendants at all."""
    import asyncio

    async def _run():
        tracker = leerie._DescendantTracker(999_999_999)
        tracker.start()
        await asyncio.sleep(0.1)  # one poll cycle
        leaked = await tracker.stop_and_reap()
        assert leaked == 0
        # Idempotent
        leaked2 = await tracker.stop_and_reap()
        assert leaked2 == 0

    asyncio.run(_run())


@pytest.mark.skipif(
    not _sys0.platform.startswith("linux"),
    reason="the tracker records a descendant by its /proc start time and "
           "signals it through a pidfd, both Linux-only",
)
def test_descendant_tracker_records_descendants_during_lifetime(leerie):
    """Verify the tracker actually accumulates PIDs across multiple poll
    cycles, not just at start or stop. This guards against a regression
    where the poll loop is broken (e.g. caught CancelledError too eagerly)
    and only sees the descendant set at one moment."""
    import asyncio
    import subprocess

    async def _run():
        leader = await asyncio.create_subprocess_exec(
            "bash", "-c", "sleep 18181 & wait",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        tracker = leerie._DescendantTracker(leader.pid)
        tracker.start()
        # Wait for at least 2 poll cycles to catch the sleep
        await asyncio.sleep(1.5)
        # Snapshot what tracker has accumulated
        accumulated = set(tracker._seen)
        # Clean up
        leader.kill()
        await leader.wait()
        leaked = await tracker.stop_and_reap()
        subprocess.run(["pkill", "-9", "-f", "sleep 18181"], capture_output=True)

        assert len(accumulated) >= 1, (
            f"tracker accumulated 0 descendants during its polling lifetime "
            f"(expected at least 1 — the sleep was alive for 1.5s and the "
            f"poll interval is 0.5s)"
        )

    asyncio.run(_run())


# --- A reaped descendant is the process that was observed (#712) -----------
# DESIGN §6 *A reaped descendant is the process that was observed, and the
# count is what was alive*. The tracker used to SIGKILL every PID it had ever
# seen and report that lifetime count as "survived `claude -p` exit": a worker
# that ran a handful of short commands and left one process behind reported
# them all, and a PID reissued to an unrelated process was killed.


def _kill_if_still(pid: int, start: int | None) -> None:
    """Test cleanup: kill `pid` only while it is still the process started
    by this test (never a PID the kernel has since reissued)."""
    if start is not None and leerie._proc_start_time(pid) == start:
        os.kill(pid, _signal.SIGKILL)


@pytest.mark.skipif(not _sys0.platform.startswith("linux"),
                    reason="/proc and pidfds are Linux-only")
def test_stop_and_reap_counts_only_the_survivor_not_every_command_run(leerie):
    """A worker that ran several short commands, all exited, and left one
    backgrounded process alive reaps exactly that one — and the count it
    returns (what `_invoke` logs as survivors) is 1, not every descendant
    the tracker ever observed."""
    import asyncio

    survivor: list[tuple[int, int | None]] = []

    async def _run() -> int:
        # Each short command outlives a 0.5 s poll, so the tracker observes
        # all three; the setsid'd sleep is the one process left behind.
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c",
            "sleep 0.8; sleep 0.8; sleep 0.8; "
            "setsid sleep 47474 </dev/null >/dev/null 2>&1 & echo $!; "
            "sleep 1.2",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        tracker = leerie._DescendantTracker(proc.pid)
        tracker.start()
        pid = int((await proc.stdout.readline()).strip())
        survivor.append((pid, leerie._proc_start_time(pid)))
        await proc.wait()
        await asyncio.sleep(0.1)
        return await tracker.stop_and_reap()

    try:
        reaped = asyncio.run(_run())
        pid, start = survivor[0]
        assert start is not None, "the backgrounded sleep was never alive"
        assert reaped == 1, (
            f"stop_and_reap reported {reaped} survivors; exactly one process "
            "(the backgrounded sleep) outlived the worker — the three exited "
            "`sleep 0.8` commands are not survivors")
        deadline = time.monotonic() + 5
        while (leerie._proc_start_time(pid) == start
               and time.monotonic() < deadline):
            time.sleep(0.05)
        assert leerie._proc_start_time(pid) != start, (
            f"survivor {pid} is still alive after stop_and_reap")
    finally:
        for pid, start in survivor:
            _kill_if_still(pid, start)


@pytest.mark.skipif(not _sys0.platform.startswith("linux"),
                    reason="/proc and pidfds are Linux-only")
def test_stop_and_reap_never_signals_a_pid_now_naming_another_process(leerie):
    """A recorded PID whose process is no longer the one observed — here a
    live, unrelated process recorded under a start time it does not have,
    which is exactly what a reissued PID looks like — is not signalled and
    not counted; the same process recorded under its real start time is."""
    import asyncio

    other = subprocess.Popen(["sleep", "30"])
    try:
        start = leerie._proc_start_time(other.pid)
        assert start is not None

        async def _reap(recorded_start: int) -> int:
            tracker = leerie._DescendantTracker(999_999_999)
            tracker._seen = {other.pid: recorded_start}
            return await tracker.stop_and_reap()

        assert asyncio.run(_reap(start + 1)) == 0
        assert other.poll() is None, (
            "a process whose start time differs from the recorded one was "
            "SIGKILLed: the PID was reused, it is not the observed process")
        # Positive control: the observed process itself IS reaped.
        assert asyncio.run(_reap(start)) == 1
        assert other.wait(timeout=5) == -_signal.SIGKILL
    finally:
        if other.poll() is None:
            other.kill()
            other.wait()


@pytest.mark.skipif(not _sys0.platform.startswith("linux"),
                    reason="/proc and pidfds are Linux-only")
def test_mid_run_reaper_never_signals_a_pid_now_naming_another_process(
        leerie, monkeypatch):
    """The pressure-gated mid-run reaper has the same identity rule: an
    orphan candidate (alive, ppid == the orchestrator, old enough) recorded
    under a start time its process does not have is not killed. After the
    subreaper, every worker's orphans have the orchestrator as parent, so a
    bare PID match would take another worker's process."""
    import asyncio

    other = subprocess.Popen(["sleep", "30"])  # ppid == os.getpid()
    try:
        start = leerie._proc_start_time(other.pid)
        assert start is not None
        monkeypatch.setattr(leerie, "_enumerate_descendants",
                            lambda pid: set())
        monkeypatch.setattr(leerie, "_cgroup_stat",
                            lambda sid: (95, 100, 0, 0))  # critical pressure
        monkeypatch.setattr(leerie, "_PID_REAP_CRITICAL_AGE_SEC", 0)

        async def _run() -> None:
            tracker = leerie._DescendantTracker(999_999_999,
                                                cgroup_sid="cg-reused")
            tracker._seen = {other.pid: start + 1}
            tracker.start()
            await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 3)
            tracker._stopped = True
            tracker._task.cancel()

        asyncio.run(_run())
        assert other.poll() is None, (
            "the mid-run reaper SIGKILLed a process whose start time differs "
            "from the recorded one")
    finally:
        if other.poll() is None:
            other.kill()
            other.wait()


@pytest.mark.skipif(not _sys0.platform.startswith("linux"),
                    reason="/proc is Linux-only")
def test_proc_start_time_is_the_live_processes_stat_field_22(leerie):
    """A live process's start time is `/proc/<pid>/stat` field 22; a zombie
    or a PID with no process has none."""
    live = subprocess.Popen(["sleep", "30"])
    zombie = subprocess.Popen(["true"])
    try:
        stat = Path(f"/proc/{live.pid}/stat").read_text()
        expected = int(stat[stat.rindex(")") + 2:].split()[19])
        assert leerie._proc_start_time(live.pid) == expected
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            zstat = Path(f"/proc/{zombie.pid}/stat").read_text()
            if zstat[zstat.rindex(")") + 2:].split()[0] == "Z":
                break
            time.sleep(0.02)
        assert leerie._proc_start_time(zombie.pid) is None
        assert leerie._proc_start_time(2**30) is None
    finally:
        live.kill()
        live.wait()
        zombie.wait()


# --- _signal_pids unit tests ------------------------------------------------

def test_signal_pids_swallows_process_lookup_error(leerie):
    """A PID that is already dead must not raise — this is a best-effort
    cleanup path."""
    # A PID this large is virtually guaranteed not to exist (PID_MAX_LIMIT
    # on Linux is 2**22); os.kill on it raises ProcessLookupError.
    leerie._signal_pids({2**30}, _signal.SIGTERM)  # must not raise


def test_signal_pids_swallows_permission_error(leerie, monkeypatch):
    """A PID we're not allowed to signal (e.g. owned by another user) must
    not abort the cleanup sweep."""
    def fake_kill(pid, sig):
        raise PermissionError("not ours")

    monkeypatch.setattr(leerie.os, "kill", fake_kill)
    leerie._signal_pids({123, 456}, _signal.SIGTERM)  # must not raise


def test_signal_pids_delivers_to_a_live_pid(leerie):
    """Sanity: a real, signalable process actually receives the signal."""
    proc = subprocess.Popen(["sleep", "30"])
    try:
        leerie._signal_pids({proc.pid}, _signal.SIGKILL)
        proc.wait(timeout=5)
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# --- _reparented_orphans unit tests ----------------------------------------

def test_reparented_orphans_filters_by_ppid_and_age(leerie, monkeypatch):
    """`_reparented_orphans` must return only PIDs that are in `seen`,
    have ppid==1, and have etimes >= _PID_REAP_MIN_AGE_SEC."""
    min_age = leerie._PID_REAP_MIN_AGE_SEC

    # Fake ps output: pid 100 (ppid=1, old), pid 101 (ppid=2, old — attached),
    # pid 102 (ppid=1, young), pid 103 (ppid=1, old — NOT in seen)
    fake_ps = (
        "  PID  PPID ELAPSED\n"
        f"  100     1 {min_age + 100}\n"
        f"  101     2 {min_age + 50}\n"
        f"  102     1 {min_age - 1}\n"
        f"  103     1 {min_age + 200}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    seen = {100, 101, 102}
    result = leerie._reparented_orphans(seen)
    assert result == [100], f"expected [100], got {result}"


def test_reparented_orphans_sorted_oldest_first(leerie, monkeypatch):
    """Older PIDs must appear first in the returned list."""
    min_age = leerie._PID_REAP_MIN_AGE_SEC

    fake_ps = (
        "  PID  PPID ELAPSED\n"
        f"  200     1 {min_age + 10}\n"
        f"  201     1 {min_age + 50}\n"
        f"  202     1 {min_age + 30}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    seen = {200, 201, 202}
    result = leerie._reparented_orphans(seen)
    # Oldest-first: 201 (50), 202 (30), 200 (10)
    assert result == [201, 202, 200], f"expected oldest-first order, got {result}"


def test_reparented_orphans_empty_on_ps_failure(leerie, monkeypatch):
    """Must return [] if ps fails — same empty-set fallback as
    _enumerate_descendants."""
    import subprocess as sp

    def fake_run(cmd, **kwargs):
        raise sp.SubprocessError("ps failed")

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    result = leerie._reparented_orphans({1, 2, 3})
    assert result == []


def test_reparented_orphans_empty_set_input(leerie, monkeypatch):
    """Empty seen set always returns []."""
    fake_ps = "  PID  PPID ELAPSED\n  100     1   999\n"

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    result = leerie._reparented_orphans(set())
    assert result == []


def test_reparented_orphans_skips_malformed_lines(leerie, monkeypatch):
    """A garbled `ps` snapshot (too few fields, or non-integer fields) must
    be tolerated: those lines are skipped rather than raising, and a
    well-formed line elsewhere in the same output is still picked up."""
    min_age = leerie._PID_REAP_MIN_AGE_SEC
    fake_ps = (
        "  PID  PPID ELAPSED\n"
        "  100     1\n"                     # too few fields -> skipped
        "  abc   def   ghi\n"                # non-integer -> skipped
        f"  200     1 {min_age + 10}\n"      # well-formed, eligible
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    result = leerie._reparented_orphans({100, 200})
    assert result == [200]


# --- _poll_loop pressure-gated reaping tests -------------------------------

def test_poll_loop_no_reaping_without_cgroup_sid(leerie, monkeypatch):
    """When cgroup_sid is None, _poll_loop must never call _cgroup_stat
    or kill anything — byte-identical to the pre-reaping behavior."""
    import asyncio

    stat_calls: list = []
    kill_calls: list = []

    monkeypatch.setattr(leerie, "_cgroup_stat",
                        lambda sid: stat_calls.append(sid) or None)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: set())

    def fake_signal_observed(pids, s):
        kill_calls.extend(pids)
        return set(pids)

    monkeypatch.setattr(leerie, "_signal_observed", fake_signal_observed)

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid=None)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 3)
        await tracker.stop_and_reap()

    asyncio.run(_run())
    assert stat_calls == [], (
        f"_cgroup_stat must not be called without cgroup_sid; got {stat_calls}")
    assert kill_calls == [], (
        f"No PIDs should be killed without cgroup_sid; got {kill_calls}")


def test_poll_loop_reaps_above_high_water(leerie, monkeypatch):
    """_poll_loop must reap orphans when pressure >= high-water and stop
    killing once pressure drops below low-water."""
    import asyncio

    killed: list[int] = []
    min_age = leerie._PID_REAP_MIN_AGE_SEC
    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        f"  500     1 {min_age + 100}\n"
        f"  501     1 {min_age + 50}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: {500, 501})

    call_count = [0]

    # 4-tuple: _cgroup_stat returns (current, max, events_max, oom_kill) and
    # _poll_loop unpacks all four. A 3-tuple stub raises ValueError inside the
    # loop, silently skipping the whole reaping branch — the test then passes
    # while proving nothing.
    def fake_cgroup_stat(sid):
        call_count[0] += 1
        if call_count[0] == 1:
            return (92, 100, 0, 0)   # armed: 92% >= 90%
        if call_count[0] == 2:
            return (91, 100, 0, 0)   # still above low-water after 1 kill
        return (70, 100, 0, 0)       # below low-water: stop

    monkeypatch.setattr(leerie, "_cgroup_stat", fake_cgroup_stat)
    # Every fake PID is "alive as itself" under one start time, so the
    # tracker's identity check keeps it (DESIGN §6 *A reaped descendant is
    # the process that was observed*).
    monkeypatch.setattr(leerie, "_proc_start_time", lambda pid: 1)
    monkeypatch.setattr(leerie, "_signal_observed",
                        lambda pids, s: killed.extend(pids) or set(pids))

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid="test-cgroup")
        tracker._seen = dict.fromkeys({500, 501}, 1)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 2)
        # Snapshot BEFORE stop_and_reap: that path SIGKILLs everything in
        # `_seen` unconditionally, so asserting after it would pass even if
        # the mid-run reap never fired. The mid-run kill is the contract
        # under test.
        mid_run = list(killed)
        await tracker.stop_and_reap()
        return mid_run

    mid_run = asyncio.run(_run())
    # Exact list, not `len(...) >= 1`. The fixture's 92% -> 91% -> 70% ramp
    # encodes the stop-at-low-water contract, so a loose threshold lets the
    # whole hysteresis mechanism be deleted without failing: real code kills
    # only 500 (oldest first, then the 70% recheck breaks), while a reaper
    # with no low-water break kills 501 too — and `>= 1` accepts both.
    # Verified by mutation: deleting the `rc / rm < _PID_REAP_LOW_WATER`
    # break at the `_poll_loop` call site left all 43 tests in this file
    # passing. Hysteresis is the *safety* half of the reducer (it is what
    # stops an armed reaper from killing every orphan in `_seen`), so it
    # needs the strictest pin here, not the loosest. Asserting the exact
    # list also pins oldest-first ordering: 500 is the older PID.
    assert mid_run == [500], (
        "Expected exactly one MID-RUN kill — the oldest orphan (500) — with "
        "the reaper then stopping at low-water; killing 501 too means the "
        f"hysteresis break is gone. got {mid_run}")


def test_poll_loop_below_high_water_kills_nothing(leerie, monkeypatch):
    """When pressure is below high-water, zero mid-run kills regardless
    of how many old orphans are present in _seen."""
    import asyncio

    mid_run_killed: list[int] = []
    min_age = leerie._PID_REAP_MIN_AGE_SEC
    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        + "".join(f"  {p}     1 {min_age + 200}\n" for p in range(400, 450))
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: set(range(400, 450)))
    # 58% — below 90% high-water
    monkeypatch.setattr(leerie, "_cgroup_stat",
                        lambda sid: (58, 100, 0, 0))

    # Every fake PID is "alive as itself" under one start time, so the
    # tracker's identity check keeps it (DESIGN §6 *A reaped descendant is
    # the process that was observed*).
    monkeypatch.setattr(leerie, "_proc_start_time", lambda pid: 1)
    def track_kills(pids, s):
        mid_run_killed.extend(pids)
        return set(pids)

    monkeypatch.setattr(leerie, "_signal_observed", track_kills)

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid="cg-below")
        tracker._seen = dict.fromkeys(range(400, 450), 1)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 2)
        # Stop without calling stop_and_reap (which would SIGKILL _seen at exit)
        tracker._stopped = True
        if tracker._task:
            tracker._task.cancel()
            tracker._task = None

    asyncio.run(_run())
    assert mid_run_killed == [], (
        f"Expected zero mid-run kills below high-water; got {mid_run_killed}")


def test_poll_loop_young_orphan_not_reaped(leerie, monkeypatch):
    """A reparented PID younger than _PID_REAP_MIN_AGE_SEC must not be reaped
    in the NORMAL tier — armed (>= high-water) but below critical water.

    Scope note: this test formerly stubbed pressure at 95%, which is at or
    above _PID_REAP_CRITICAL_WATER, where the critical tier deliberately
    lowers the floor to _PID_REAP_CRITICAL_AGE_SEC and *does* reap a young
    orphan (DESIGN §6 *the critical tier*). It passed anyway only because its
    3-tuple _cgroup_stat stub raised ValueError inside _poll_loop and skipped
    the reaping branch entirely. With the stub corrected, the pressure is
    pinned between high-water and critical-water so the assertion tests the
    normal-tier floor it names. The critical-tier behavior is covered by
    test_poll_loop_young_orphan_reaped_at_critical_pressure."""
    import asyncio

    killed: list[int] = []
    min_age = leerie._PID_REAP_MIN_AGE_SEC

    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        f"  700     1 {min_age - 1}\n"  # too young for the normal floor
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: {700})
    # Armed but below critical: force a gap so this tier is reachable even
    # though the shipped constants are equal (0.90 == 0.90).
    monkeypatch.setattr(leerie, "_PID_REAP_CRITICAL_WATER", 0.98)
    monkeypatch.setattr(leerie, "_cgroup_stat",
                        lambda sid: (95, 100, 0, 0))  # >= high, < critical
    # Every fake PID is "alive as itself" under one start time, so the
    # tracker's identity check keeps it (DESIGN §6 *A reaped descendant is
    # the process that was observed*).
    monkeypatch.setattr(leerie, "_proc_start_time", lambda pid: 1)
    monkeypatch.setattr(leerie, "_signal_observed",
                        lambda pids, s: killed.extend(pids) or set(pids))

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid="cg-young")
        tracker._seen = dict.fromkeys({700}, 1)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 2)
        tracker._stopped = True
        if tracker._task:
            tracker._task.cancel()
            tracker._task = None

    asyncio.run(_run())
    assert 700 not in killed, f"Young PID 700 must not be reaped; killed={killed}"


def test_poll_loop_attached_pid_not_reaped(leerie, monkeypatch):
    """A PID with ppid != 1 (still attached to the worker tree) must not
    be reaped — only reparented orphans (ppid==1) are eligible."""
    import asyncio

    killed: list[int] = []
    min_age = leerie._PID_REAP_MIN_AGE_SEC

    # PID 800 is old but ppid=1234 (attached)
    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        f"  800  1234 {min_age + 200}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: {800})
    monkeypatch.setattr(leerie, "_cgroup_stat",
                        lambda sid: (95, 100, 0, 0))  # above high-water
    # Every fake PID is "alive as itself" under one start time, so the
    # tracker's identity check keeps it (DESIGN §6 *A reaped descendant is
    # the process that was observed*).
    monkeypatch.setattr(leerie, "_proc_start_time", lambda pid: 1)
    monkeypatch.setattr(leerie, "_signal_observed",
                        lambda pids, s: killed.extend(pids) or set(pids))

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid="cg-attached")
        tracker._seen = dict.fromkeys({800}, 1)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 2)
        tracker._stopped = True
        if tracker._task:
            tracker._task.cancel()
            tracker._task = None

    asyncio.run(_run())
    assert 800 not in killed, f"Attached PID 800 must not be reaped; killed={killed}"


# --- critical-pressure tier (DESIGN §6 *the critical tier*) -------------------
# Regression pins for the measured root cause of run 879defae's wave-2
# integrator death: a burst of leaked `run_in_background` trees saturates
# pids.max in seconds, so every orphan in it is younger than the 60 s normal
# floor. The reaper armed at 90% and found an empty candidate list — reaping
# nothing is not safety, it is a disabled reducer. Reproduced against the real
# `_reparented_orphans` with 20 abandoned setsid trees in a --pids-limit 1024
# container: 0 candidates at age < 60 s, all 20 at 65 s.

def test_poll_loop_young_orphan_reaped_at_critical_pressure(leerie, monkeypatch):
    """At >= _PID_REAP_CRITICAL_WATER, a young reparented orphan IS reaped:
    the floor drops to _PID_REAP_CRITICAL_AGE_SEC. This is the fix for the
    burst case — without it the candidate list is empty exactly when the
    worker is about to die of EAGAIN."""
    import asyncio

    killed: list[int] = []
    # Young by the normal floor, old enough for the critical floor.
    age = leerie._PID_REAP_MIN_AGE_SEC - 1
    assert age > leerie._PID_REAP_CRITICAL_AGE_SEC, (
        "fixture assumes the critical floor is well below the normal floor")

    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        f"  900     1 {age}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    monkeypatch.setattr(leerie, "_enumerate_descendants",
                        lambda pid: {900})
    # 95% >= critical water (0.90): the critical tier arms.
    monkeypatch.setattr(leerie, "_cgroup_stat",
                        lambda sid: (95, 100, 0, 0))
    # Every fake PID is "alive as itself" under one start time, so the
    # tracker's identity check keeps it (DESIGN §6 *A reaped descendant is
    # the process that was observed*).
    monkeypatch.setattr(leerie, "_proc_start_time", lambda pid: 1)
    monkeypatch.setattr(leerie, "_signal_observed",
                        lambda pids, s: killed.extend(pids) or set(pids))

    async def _run():
        tracker = leerie._DescendantTracker(99999, cgroup_sid="cg-crit")
        tracker._seen = dict.fromkeys({900}, 1)
        tracker.start()
        await asyncio.sleep(leerie._DESCENDANT_POLL_SEC * 2)
        # Assert BEFORE stop_and_reap — that path kills `_seen` wholesale and
        # would mask a mid-run reap that never happened.
        tracker._stopped = True
        if tracker._task:
            tracker._task.cancel()
            tracker._task = None

    asyncio.run(_run())
    assert 900 in killed, (
        "A young orphan at critical pressure must be reaped (floor drops to "
        f"_PID_REAP_CRITICAL_AGE_SEC); killed={killed}")


def test_reparented_orphans_min_age_is_parameterized(leerie, monkeypatch):
    """`_reparented_orphans` must honor an explicit `min_age`, and default to
    the normal floor when omitted (so existing callers are unchanged)."""
    age = 10
    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        f"  901     1 {age}\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    # Default floor (60) excludes a 10s orphan.
    assert leerie._reparented_orphans({901}) == []
    # Critical floor (5) includes it.
    assert leerie._reparented_orphans(
        {901}, leerie._PID_REAP_CRITICAL_AGE_SEC) == [901]


def test_reparented_orphans_default_floor_follows_the_constant(leerie,
                                                               monkeypatch):
    """`min_age` must be a *sentinel* default resolved at call time, not a
    literal `= _PID_REAP_MIN_AGE_SEC` bound at def time.

    Python evaluates a default expression once, when the `def` executes. With
    a literal default, monkeypatching `_PID_REAP_MIN_AGE_SEC` leaves the
    signature pinned at its import-time 60 — so a future test that patches
    the floor and calls this bare would silently exercise 60 and pass for the
    wrong reason. That is the same vacuous-pass class as the 3-tuple
    `_cgroup_stat` stubs this file already had to fix, so pin it directly."""
    fake_ps_out = (
        "  PID  PPID ELAPSED\n"
        "  910     1 100\n"
    )

    def fake_run(cmd, **kwargs):
        class R:
            stdout = fake_ps_out
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)

    # Shipped floor is 60; a 100s orphan clears it.
    assert leerie._reparented_orphans({910}) == [910]

    # Raise the floor above the orphan's age. A def-time default ignores this.
    monkeypatch.setattr(leerie, "_PID_REAP_MIN_AGE_SEC", 999)
    assert leerie._reparented_orphans({910}) == [], (
        "the bare-call default must follow _PID_REAP_MIN_AGE_SEC at call "
        "time; it is still bound to the import-time value")


def test_reparented_orphans_ps_call_uses_check_true(leerie, monkeypatch):
    """The `ps` snapshot must pass `check=True`.

    Both paths happen to return `[]`, so the *outcome* cannot distinguish
    them — which is exactly why this needs a mechanism pin. Without
    `check=True` a failing `ps` returns nonzero with unusable stdout that
    parses to `[]`, silently indistinguishable from "no orphans to reap";
    with it, the failure raises into the `except` and takes the documented
    fallback. Verified by mutation: dropping `check=True` left all 43 tests
    in this file passing, because every stub here takes `**kwargs` and
    ignores it. `test_reparented_orphans_empty_on_ps_failure` raises
    `SubprocessError` by hand — it proves the handler exists, never that the
    real call can reach it."""
    seen_kwargs = {}

    def fake_run(cmd, **kwargs):
        seen_kwargs.update(kwargs)

        class R:
            stdout = "  PID  PPID ELAPSED\n"
        return R()

    monkeypatch.setattr(leerie.subprocess, "run", fake_run)
    leerie._reparented_orphans({1})
    assert seen_kwargs.get("check") is True, (
        "_reparented_orphans' ps call must pass check=True so a failing ps "
        "raises into the except clause instead of parsing garbage to an "
        f"empty list; got check={seen_kwargs.get('check')!r}")


def test_reparented_orphans_empty_on_real_ps_failure(leerie):
    """Integration companion to the mechanism pin above: a genuinely failing
    `ps` (real subprocess, no stub) must yield `[]` rather than raise.

    `ps -eo <bogus>` exits nonzero on both macOS and Linux, so this exercises
    the real `check=True` -> `CalledProcessError` -> `except SubprocessError`
    path end to end."""
    real = leerie.subprocess.run

    def failing_ps(cmd, **kwargs):
        return real(["ps", "-eo", "leerie_bogus_column_xyz"], **kwargs)

    orig = leerie.subprocess.run
    leerie.subprocess.run = failing_ps
    try:
        assert leerie._reparented_orphans({1, 2, 3}) == []
    finally:
        leerie.subprocess.run = orig


def test_critical_tier_constants_are_sane(leerie):
    """The critical floor must be well below the normal floor, and the
    critical water must be at or above high-water (never reap younger
    processes at LOWER pressure)."""
    assert leerie._PID_REAP_CRITICAL_AGE_SEC < leerie._PID_REAP_MIN_AGE_SEC
    assert leerie._PID_REAP_CRITICAL_WATER >= leerie._PID_REAP_HIGH_WATER
    assert 0 < leerie._PID_REAP_CRITICAL_AGE_SEC


# --- cgroup_sid=None default — constructor compatibility guard ----------------

def test_descendant_tracker_cgroup_sid_defaults_to_none():
    """Static: `_DescendantTracker.__init__` must declare `cgroup_sid` with
    a `= None` default so the 3 pre-existing direct `_DescendantTracker(proc.pid)`
    constructor call sites in this test file keep working without changes.
    Pin this structurally — a refactor that drops the default breaks all three."""
    leerie_src = LEERIE_PY.read_text()
    m = re.search(
        r"class _DescendantTracker:.*?def __init__\(self[^)]+\):",
        leerie_src, re.DOTALL,
    )
    assert m, "could not locate _DescendantTracker.__init__ in leerie.py"
    init_sig = m.group(0)
    assert "cgroup_sid: str | None = None" in init_sig, (
        "_DescendantTracker.__init__ must declare `cgroup_sid: str | None = None` "
        "so the 3 pre-existing bare _DescendantTracker(proc.pid) constructors "
        "in this test file continue to work without any changes. "
        "A refactor that removes the default or changes the type annotation "
        "breaks backward compatibility with every existing call site."
    )
