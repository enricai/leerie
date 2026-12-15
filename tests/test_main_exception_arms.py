"""Execution coverage for `main()`'s top-level try/except dispatch
(orchestrator/leerie.py, roughly :32811-:33457).

Nothing in the suite ever called `main()` before this file — every existing
pin on this region is source-coupling (`inspect.getsource(leerie.main)`,
e.g. `tests/test_terminal_auth_routing.py`, `tests/test_disk_preflight.py`,
`tests/test_warnings_before_die.py`), which proves the handler text exists
but never proves any of it *executes*. That is precisely the trap
CLAUDE.md's "structure vs substance" table documents: a source-coupling
guard can pass unconditionally while the branch it names is dead. This file
drives the real `main()` end to end (real argv, real git repo, a real
`State`) with `_orchestrate` stubbed to raise each of main()'s handled
exceptions in turn, and asserts on the OBSERABLE result — the process exit
code, `state.json` on disk, and the `orchestrator.exit_code` sidecar file —
not on source text.

`_orchestrate` is the seam: everything above it in `main()` (argv parsing,
the ~30 `resolve_*` calls, `State` construction, `_install_run_log_tee`) has
to run for real to reach it, and everything below it (the exception
dispatch under test) runs for real too. Stubbing anything closer to the
try/except (e.g. `asyncio.run` itself) would make the resolver block
between argv and the try inert.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys

import pytest

from tests.conftest import fake_claude_on_path


@pytest.fixture
def repo(leerie, tmp_path, monkeypatch):
    """A real git repo with a clean working tree and configured identity —
    `_preflight_repo()` (called unconditionally on a non-resume run, before
    the try/except under test) requires both.

    Also installs the two prerequisites every `main()` invocation in this
    file needs. They live here rather than in `_run_main` because three
    tests below call `leerie.main()` directly, and a prerequisite attached
    to the harness would silently miss them."""
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-q", "--allow-empty", "-m", "init"],
        cwd=r, check=True)
    monkeypatch.chdir(r)
    # This process itself runs inside a leerie container, which sets
    # LEERIE_STATE_DIR=/leerie-state so the real orchestrator's own state
    # never lands in a repo checkout. `resolve_leerie_root` honours that env
    # var over the repo-relative default, so without clearing it here every
    # run in this file would try to mint `<run-id>` directories under the
    # REAL state root this run's own orchestrator owns.
    monkeypatch.delenv("LEERIE_STATE_DIR", raising=False)
    # main() gates on `shutil.which("claude")` and die()s (exit 1) before it
    # ever mints the run dir, let alone reaches the try/except under test.
    # The binary is absent on CI runners, so without this stub every exit-code
    # assertion in this file collapses to `1 == <expected>`. See the helper's
    # docstring in tests/conftest.py.
    fake_claude_on_path(tmp_path, monkeypatch)
    # `leerie` is a session-scoped fixture (one module load for the whole
    # suite) and `_CURRENT_RUN_ID` is a module-level global that `die()` reads
    # to annotate its message -- it otherwise leaks a prior test's run id into
    # this one's error text.
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    return r


def _run_main(leerie, monkeypatch, repo, run_id, *, orchestrate_stub):
    """Invoke the real `main()` with `_orchestrate` replaced by
    `orchestrate_stub` (an async callable). Returns (exit_code_or_None,
    run_dir)."""
    monkeypatch.setattr(
        sys, "argv", ["leerie", "a trivial task", "--run-id", run_id])
    monkeypatch.setattr(leerie, "_orchestrate", orchestrate_stub)
    # main()'s first two statements (_restore_sigchld_default,
    # _become_subreaper) are left unstubbed so they get exercised for real.
    # They are NOT side-effect-free: _become_subreaper() makes this pytest
    # process a child-subreaper, which changes what process liveness means
    # for every later test. conftest's autouse `_restore_child_subreaper`
    # fixture puts the flag back.
    run_dir = repo / ".leerie" / "runs" / run_id
    exit_code = None
    try:
        leerie.main()
    except SystemExit as e:
        exit_code = e.code
    return exit_code, run_dir


def _state_json(run_dir):
    return json.loads((run_dir / "state.json").read_text())


class TestWorkerError:
    def test_worker_error_exits_1(self, leerie, monkeypatch, repo):
        async def _boom(*a, **kw):
            raise leerie.WorkerError("worker died")

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-worker-error",
            orchestrate_stub=_boom)

        assert exit_code == 1
        assert (run_dir / "orchestrator.exit_code").read_text().strip() == "1"
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)


class TestContextOverflow:
    def test_context_overflow_pauses_resumably(self, leerie, monkeypatch,
                                                repo):
        async def _boom(*a, **kw):
            raise leerie.ContextOverflow("Prompt is too long",
                                         from_worker=True)

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-ctx-overflow",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        assert (run_dir / "orchestrator.exit_code").read_text().strip() == \
            str(leerie.EXIT_LOCKED)
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)

    def test_context_overflow_preflight_smoke_test_message(
            self, leerie, monkeypatch, repo, capsys):
        """`from_worker=False` selects the other remedy message (naming the
        preflight smoke test rather than worker prompt size)."""
        async def _boom(*a, **kw):
            raise leerie.ContextOverflow("Prompt is too long",
                                         from_worker=False)

        exit_code, _run_dir = _run_main(
            leerie, monkeypatch, repo, "main-ctx-overflow-preflight",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        out = capsys.readouterr().out
        assert "preflight smoke test" in out


class TestDiskLowSpace:
    def test_disk_low_space_pauses_resumably(self, leerie, monkeypatch,
                                             repo):
        async def _boom(*a, **kw):
            raise leerie.DiskLowSpace("2.1% free on /leerie-state")

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-disk-low",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)


class TestTerminalAuthFailure:
    def test_terminal_auth_failure_pauses_resumably(self, leerie,
                                                     monkeypatch, repo):
        async def _boom(*a, **kw):
            raise leerie.TerminalAuthFailure("OAuth session expired")

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-auth-locked",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)


class TestRateLimitedExit:
    def test_out_of_credits_pauses_resumably(self, leerie, monkeypatch,
                                             repo):
        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(
                None, "out of credits", out_of_credits=True)

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-out-of-credits",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)

    def test_rate_limit_with_no_reset_time_uses_fixed_backoff(
            self, leerie, monkeypatch, repo):
        """reset_at=None takes the fixed-backoff auto-resume arm, which
        calls `_sleep_then_reexec`. Stub that too — it either os.execv's
        (never returns) or returns an int exit code on interrupt/failure;
        stubbing it to return a sentinel code proves main() reached and
        used its return value rather than the out-of-credits arm."""
        sentinel_rc = 130

        def _fake_sleep_then_reexec(st, wait_seconds, reason):
            assert wait_seconds == leerie.RATE_LIMIT_RETRY_BACKOFF_SEC
            assert "no reset time" in reason
            return sentinel_rc

        monkeypatch.setattr(
            leerie, "_sleep_then_reexec", _fake_sleep_then_reexec)

        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(None, "rate limited",
                                         out_of_credits=False)

        exit_code, _run_dir = _run_main(
            leerie, monkeypatch, repo, "main-rate-limited-no-reset",
            orchestrate_stub=_boom)

        assert exit_code == sentinel_rc

    @pytest.mark.covers("cap:max_rate_limit_wait_sec")
    def test_wait_within_the_ceiling_still_sleeps(
            self, leerie, monkeypatch, repo):
        """A five-hour session limit is bounded and legitimately sleepable —
        the ceiling must not turn every rate-limit into a pause."""
        called = {}

        def _fake_sleep_then_reexec(st, wait_seconds, reason):
            called["wait"] = wait_seconds
            return 130

        monkeypatch.setattr(leerie, "_sleep_then_reexec",
                            _fake_sleep_then_reexec)
        soon = (leerie.datetime.now(leerie.timezone.utc)
                + leerie.timedelta(hours=2))

        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(soon, "rate_limit_event",
                                         limit_type="five_hour")

        exit_code, _ = _run_main(
            leerie, monkeypatch, repo, "main-rate-limited-short",
            orchestrate_stub=_boom)

        assert exit_code == 130
        assert called["wait"] > 0

    @pytest.mark.covers("cap:max_rate_limit_wait_sec")
    def test_wait_beyond_the_ceiling_pauses_instead_of_sleeping(
            self, leerie, monkeypatch, repo):
        """The weekly-limit case. Corpus run e6f7f8c3 computed a 43.7-HOUR
        wait from a `seven_day` rejection and slept on it, holding the
        run-directory flock; the user killed it. Asserts the DISPOSITION
        (EXIT_LOCKED, `_sleep_then_reexec` never reached), not just that
        some code path ran."""
        def _must_not_sleep(st, wait_seconds, reason):
            raise AssertionError(
                f"slept {wait_seconds}s instead of pausing")

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _must_not_sleep)
        far = (leerie.datetime.now(leerie.timezone.utc)
               + leerie.timedelta(hours=43, minutes=42))

        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(far, "rate_limit_event",
                                         limit_type="seven_day")

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-rate-limited-weekly",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        assert isinstance(_state_json(run_dir), dict)

    def test_ceiling_is_keyed_on_the_wait_not_the_limit_type(
            self, leerie, monkeypatch, repo):
        """A renamed/unknown `rateLimitType` must not defeat the ceiling —
        the failure shape CLAUDE.md records for `Agent` -> `Task`."""
        def _must_not_sleep(st, wait_seconds, reason):
            raise AssertionError("slept despite exceeding the ceiling")

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _must_not_sleep)
        far = (leerie.datetime.now(leerie.timezone.utc)
               + leerie.timedelta(days=3))

        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(far, "rate_limit_event",
                                         limit_type=None)

        exit_code, _ = _run_main(
            leerie, monkeypatch, repo, "main-rate-limited-unknown-type",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED

    @pytest.mark.covers("cap:max_rate_limit_wait_sec")
    def test_env_override_raises_the_ceiling_enough_to_sleep(
            self, leerie, monkeypatch, repo):
        """The ceiling is a resolved cap, not a frozen constant: a wait that
        pauses at the default must sleep once the operator raises it. Makes
        the two runs DISAGREE on the same input, so a test that ignored the
        override could not pass by coincidence."""
        far = (leerie.datetime.now(leerie.timezone.utc)
               + leerie.timedelta(hours=10))

        async def _boom(*a, **kw):
            raise leerie.RateLimitedExit(far, "rate_limit_event",
                                         limit_type="seven_day")

        # Default ceiling is 6h, so a 10h wait pauses.
        def _must_not_sleep(st, wait_seconds, reason):
            raise AssertionError("slept at the default ceiling")

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _must_not_sleep)
        assert _run_main(
            leerie, monkeypatch, repo, "main-rl-default-ceiling",
            orchestrate_stub=_boom)[0] == leerie.EXIT_LOCKED

        # Same wait, ceiling raised past it → sleeps instead.
        slept = {}

        def _record(st, wait_seconds, reason):
            slept["wait"] = wait_seconds
            return 130

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _record)
        monkeypatch.setenv(leerie.MAX_RATE_LIMIT_WAIT_ENV, str(20 * 3600))
        assert _run_main(
            leerie, monkeypatch, repo, "main-rl-raised-ceiling",
            orchestrate_stub=_boom)[0] == 130
        assert slept["wait"] > 0


class TestRateLimitEventWireFormatToPause:
    """The wire-format -> exception -> handler chain, end to end.

    Every other test in this file CONSTRUCTS `RateLimitedExit` by hand, so
    the step that actually parses Claude Code's stream JSON has never been
    exercised together with the handler that acts on it. A field renamed in
    `_summarize_stream_event`'s parser (or a `limit_type` that silently
    stops being populated) would leave all of those green while the real
    pause path stopped working.

    The payload shape below is not invented: `leerie.py`'s parser documents
    it as verified from captured worker logs, and the 0.28.0 run corpus
    contains real instances of exactly this triple, e.g.
    `rate_limit_event status=rejected rateLimitType=five_hour resetsAt=...`.
    """

    @staticmethod
    def _event(limit_type, offset_hours):
        import time
        return {"type": "rate_limit_event",
                "rate_limit_info": {
                    "status": "rejected",
                    "rateLimitType": limit_type,
                    "resetsAt": int(time.time()) + int(offset_hours * 3600)}}

    def test_parser_raises_with_limit_type_and_reset_at(self, leerie):
        """Parse, don't construct."""
        with pytest.raises(leerie.RateLimitedExit) as ei:
            leerie._summarize_stream_event(
                "feat-001", self._event("seven_day", 48), "stream")
        exc = ei.value
        assert exc.limit_type == "seven_day"
        assert exc.out_of_credits is False
        assert exc.reset_at is not None
        delta = (exc.reset_at
                 - leerie.datetime.now(leerie.timezone.utc)).total_seconds()
        assert 47 * 3600 < delta < 49 * 3600, (
            f"resetsAt did not round-trip into reset_at: {exc.reset_at}")

    @pytest.mark.parametrize("status", ["allowed", "allowed_warning"])
    def test_allowed_statuses_do_not_raise(self, leerie, status):
        """The negative direction: a normal utilization event must not be
        mistaken for a rejection, or every run would pause at the first
        threshold crossing."""
        ev = self._event("five_hour", 3)
        ev["rate_limit_info"]["status"] = status
        leerie._summarize_stream_event("feat-001", ev, "stream")

    def test_parsed_exception_drives_the_pause(self, leerie, monkeypatch,
                                               repo):
        """The whole chain: the parser's own exception object is what
        reaches `main()`'s handler. A 48h reset exceeds the 6h default
        ceiling, so the disposition must be the resumable pause."""
        parsed = {}
        try:
            leerie._summarize_stream_event(
                "feat-001", self._event("seven_day", 48), "stream")
        except leerie.RateLimitedExit as e:
            parsed["exc"] = e
        assert "exc" in parsed, "parser did not raise — chain is broken"

        def _must_not_sleep(st, wait_seconds, reason):
            raise AssertionError(f"slept {wait_seconds}s instead of pausing")

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _must_not_sleep)

        async def _boom(*a, **kw):
            raise parsed["exc"]

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-rl-wire-format",
            orchestrate_stub=_boom)

        assert exit_code == leerie.EXIT_LOCKED
        assert isinstance(_state_json(run_dir), dict)

    def test_parsed_five_hour_within_ceiling_still_sleeps(
            self, leerie, monkeypatch, repo):
        """Same chain, bounded window: a 2h five-hour reset is under the
        default ceiling and must auto-resume, not pause. Makes the two
        wire-format cases DISAGREE, so a handler ignoring `reset_at`
        entirely cannot pass both."""
        try:
            leerie._summarize_stream_event(
                "feat-001", self._event("five_hour", 2), "stream")
            raise AssertionError("parser did not raise")
        except leerie.RateLimitedExit as e:
            parsed = e

        slept = {}

        def _record(st, wait_seconds, reason):
            slept["wait"] = wait_seconds
            return 130

        monkeypatch.setattr(leerie, "_sleep_then_reexec", _record)

        async def _boom(*a, **kw):
            raise parsed

        exit_code, _ = _run_main(
            leerie, monkeypatch, repo, "main-rl-wire-five-hour",
            orchestrate_stub=_boom)

        assert exit_code == 130
        assert slept["wait"] > 3600, (
            f"expected a ~2h wait, got {slept.get('wait')}")


class TestRateLimitWaitCapResolution:
    """CLI > env > leerie.toml > DEFAULT_CAPS, the same ladder
    `resolve_worker_timeout_sec` uses."""

    def test_default(self, leerie, tmp_path):
        assert (leerie.resolve_max_rate_limit_wait_sec(tmp_path, None)
                == leerie.DEFAULT_CAPS["max_rate_limit_wait_sec"])

    def test_cli_beats_env_and_file(self, leerie, tmp_path, monkeypatch):
        monkeypatch.setenv(leerie.MAX_RATE_LIMIT_WAIT_ENV, "1800")
        (tmp_path / leerie.MAX_RATE_LIMIT_WAIT_FILE).write_text(
            "max_rate_limit_wait_sec = 3600\n")
        assert leerie.resolve_max_rate_limit_wait_sec(tmp_path, 999) == 999

    def test_env_beats_file(self, leerie, tmp_path, monkeypatch):
        (tmp_path / leerie.MAX_RATE_LIMIT_WAIT_FILE).write_text(
            "max_rate_limit_wait_sec = 3600\n")
        monkeypatch.setenv(leerie.MAX_RATE_LIMIT_WAIT_ENV, "1800")
        assert leerie.resolve_max_rate_limit_wait_sec(tmp_path, None) == 1800

    def test_file_beats_default(self, leerie, tmp_path, monkeypatch):
        monkeypatch.delenv(leerie.MAX_RATE_LIMIT_WAIT_ENV, raising=False)
        (tmp_path / leerie.MAX_RATE_LIMIT_WAIT_FILE).write_text(
            "max_rate_limit_wait_sec = 3600\n")
        assert leerie.resolve_max_rate_limit_wait_sec(tmp_path, None) == 3600


class TestKeyboardInterrupt:
    def test_keyboard_interrupt_exits_130(self, leerie, monkeypatch, repo):
        async def _boom(*a, **kw):
            raise KeyboardInterrupt()

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-keyboard-interrupt",
            orchestrate_stub=_boom)

        assert exit_code == 130
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)


class TestInterruptedBySignal:
    def test_sigterm_exits_143(self, leerie, monkeypatch, repo):
        async def _boom(*a, **kw):
            raise leerie.InterruptedBySignal("SIGTERM")

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-sigterm",
            orchestrate_stub=_boom)

        assert exit_code == 143  # 128 + 15
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)

    def test_sighup_exits_129(self, leerie, monkeypatch, repo):
        async def _boom(*a, **kw):
            raise leerie.InterruptedBySignal("SIGHUP")

        exit_code, _run_dir = _run_main(
            leerie, monkeypatch, repo, "main-sighup",
            orchestrate_stub=_boom)

        assert exit_code == 129  # 128 + 1


class TestSystemExit:
    def test_die_inside_orchestrate_reraises_and_writes_sidecars(
            self, leerie, monkeypatch, repo):
        """die() raises SystemExit; main()'s handler is a clean pass-through
        (not treated as an unhandled crash) but still writes
        finished_at/run.json/orchestrator.exit_code before re-raising, so a
        die() mid-run stays discoverable by `fetch_branch`'s completion
        probe."""
        async def _boom(*a, **kw):
            leerie.die("synthetic mid-run failure", code=7)

        exit_code, run_dir = _run_main(
            leerie, monkeypatch, repo, "main-systemexit",
            orchestrate_stub=_boom)

        assert exit_code == 7
        assert (run_dir / "orchestrator.exit_code").read_text().strip() == "7"
        # state.json itself is only re-saved here when `st.data["task"]` is
        # truthy (guards against poisoning a stub run's state with a bare
        # `{}`) — since `_orchestrate` was stubbed before task-seeding ever
        # runs, that guard is deliberately NOT met here; run.json's
        # `finished_at` is unconditional and is what fetch_branch's
        # discovery script actually depends on.
        run_json = json.loads((run_dir / "run.json").read_text())
        assert run_json.get("finished_at") is not None


def _locked(run_dir):
    """Whether some process holds the run's lock."""
    fd = os.open(run_dir, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


class TestTheEndRecordIsTheLastWrite:
    @pytest.mark.parametrize("how,code", [
        ("return", 0), ("die", 7), ("raise", 1)])
    def test_nothing_of_the_run_is_left_when_its_end_is_recorded(
            self, leerie, monkeypatch, repo, how, code):
        """#1252: a run still removing its trees and package stores, its
        lock held, had already recorded its end, so the launcher took it for
        an ended run whose container would not exit and the next resume was
        refused. The cleanup, the report and the removal of what the process
        made for its own use each find no record; the record is written
        after them, with the lock still held. Falsified: a record written in
        `main()` (each step reads one); the release left to the
        interpreter's exit (the store is still there when the record is
        made); `_RUN_END_OWNER` holding the run directory instead of the
        `State` (a clean exit drops the lock first)."""
        seen: list[tuple] = []

        async def body(args, caps, run_dir, st, *a, **kw):
            store = leerie._stores_home(st.run_dir, leerie._repo_alias())
            store.mkdir(parents=True, exist_ok=True)
            seen.append(store)
            if how == "die":
                leerie.die("synthetic", code=code)
            if how == "raise":
                raise RuntimeError("synthetic")

        def watch(name, at_run_dir):
            real = getattr(leerie, name)

            def spy(first, *a, **kw):
                d = at_run_dir(first)
                if seen:
                    store = seen[0]
                    seen.append((name, _record(d), _locked(d),
                                 store.exists()))
                return real(first, *a, **kw)
            monkeypatch.setattr(leerie, name, spy)

        def _record(d):
            f = d / "orchestrator.exit_code"
            return f.read_text() if f.exists() else None
        watch("_cleanup_on_abnormal_exit", lambda st: st.run_dir)
        watch("_record_run_report", lambda d: d)
        watch("_release_run_dir", lambda d: d)
        watch("_record_run_end", lambda d: d)
        try:
            _run_main(leerie, monkeypatch, repo, f"main-end-{how}",
                      orchestrate_stub=body)
        except RuntimeError:
            assert how == "raise"
        steps = ([] if how == "return" else ["_cleanup_on_abnormal_exit"]) + [
            "_record_run_report", "_release_run_dir"]
        assert [s[:3] for s in seen[1:]] == [
            (n, None, True) for n in [*steps, "_record_run_end"]]
        assert seen[-1] == ("_record_run_end", None, True, False)
        run_dir = repo / ".leerie" / "runs" / f"main-end-{how}"
        assert _record(run_dir) == f"{code}\n"
        report = json.loads(
            (run_dir / leerie.RUN_REPORT_NAME).read_text())
        assert report["exit_code"] == code


class TestUnhandledException:
    def test_unhandled_exception_reraises_and_cleans_up(
            self, leerie, monkeypatch, repo, capsys):
        class _Boom(RuntimeError):
            pass

        async def _boom(*a, **kw):
            raise _Boom("genuinely unexpected")

        monkeypatch.setattr(
            sys, "argv",
            ["leerie", "a trivial task", "--run-id", "main-unhandled"])
        monkeypatch.setattr(leerie, "_orchestrate", _boom)

        with pytest.raises(_Boom):
            leerie.main()

        out = capsys.readouterr().out
        assert "unhandled exception: _Boom" in out
        run_dir = repo / ".leerie" / "runs" / "main-unhandled"
        # Confirms state.json exists and round-trips (the arm reached
        # `_save_state_best_effort`); the task field itself is seeded
        # inside the stubbed `_orchestrate`, so it's absent here.
        data = _state_json(run_dir)
        assert isinstance(data, dict)


class TestCleanExit:
    def test_clean_run_exits_zero_with_no_sys_exit(
            self, leerie, monkeypatch, repo):
        """A normal completion (no exception, exit_code stays 0) never calls
        `sys.exit()` at all — `main()` just returns. This is the one arm
        the exception-focused tests above cannot exercise: every one of
        them raises, so a bare `sys.exit(exit_code)` with exit_code == 0
        would never be observed as skipped without this positive control."""
        async def _ok(*a, **kw):
            return None

        monkeypatch.setattr(
            sys, "argv",
            ["leerie", "a trivial task", "--run-id", "main-clean-exit"])
        monkeypatch.setattr(leerie, "_orchestrate", _ok)

        # No SystemExit raised at all.
        leerie.main()

        run_dir = repo / ".leerie" / "runs" / "main-clean-exit"
        assert (run_dir / "orchestrator.exit_code").read_text().strip() == "0"


class TestPhaseFlagShortCircuit:
    def test_phase_heal_with_no_index_and_no_failures_returns_early(
            self, leerie, monkeypatch, repo):
        """`--phase heal` with no judge INDEX.json runs phase_judge first
        (stubbed to a no-op), finds no index afterward either, and returns
        without ever reaching phase_heal or `_orchestrate` — covering the
        `index_path.exists()` / `failing_by_type` early-return arm at
        :32993-32995 without needing a real judge/heal worker run."""
        run_id = "main-phase-heal"
        run_dir = repo / ".leerie" / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "subtasks").mkdir()
        (run_dir / "state.json").write_text(json.dumps(
            {"task": "a trivial task",
             "run_layout": leerie.RUN_LAYOUT_VERSION}))

        judge_calls = []

        async def _fake_phase_judge(*a, **kw):
            judge_calls.append(1)

        async def _orchestrate_unreached(*a, **kw):
            raise AssertionError(
                "--phase heal must not fall through to _orchestrate")

        monkeypatch.setattr(leerie, "phase_judge", _fake_phase_judge)
        monkeypatch.setattr(leerie, "_orchestrate", _orchestrate_unreached)
        monkeypatch.setattr(
            sys, "argv",
            ["leerie", "--phase", "heal", "--run-id", run_id])

        # --phase short-circuits before the try/except under test; main()
        # returns normally (no SystemExit).
        leerie.main()

        assert judge_calls == [1], "phase_judge should run once (no index)"



class TestListShowsADeath:
    """DESIGN §6 *A run that died says so*: `leerie list` derives each run's
    status from what the real `main()` left behind. A `die()` used to list
    `done` (its discovery stamp of `finished_at` was the only record) and a
    worker error `in-progress`; a pause or an interrupt is not a death.

    Each stub first records what a real run has by the time it can die —
    its task and its layout — so `state.json` exists for `list` to find."""

    @staticmethod
    def _status(leerie, repo, run_id):
        rows = {r[0]: r[2]
                for r in leerie._collect_run_rows(repo / ".leerie")}
        return rows[run_id]

    @staticmethod
    def _seeded(leerie, then, held=None):
        async def stub(args, caps, run_dir, st, *a):
            st.data.update(task="a trivial task",
                           run_layout=leerie.RUN_LAYOUT_VERSION)
            st.save()
            if held is not None:
                held.append(st)
            then()
        return stub

    def _run_json(self, repo, run_id):
        p = repo / ".leerie" / "runs" / run_id / "run.json"
        return json.loads(p.read_text()) if p.is_file() else {}

    def test_a_die_lists_failed(self, leerie, monkeypatch, repo):
        def die():
            leerie.die("synthetic mid-run failure")
        exit_code, _ = _run_main(leerie, monkeypatch, repo, "list-die",
                                 orchestrate_stub=self._seeded(leerie, die))
        assert exit_code == 1
        rj = self._run_json(repo, "list-die")
        assert rj["finished_at"] and rj["failed_at"]
        assert self._status(leerie, repo, "list-die") == "failed"

    def test_a_worker_error_and_a_crash_list_failed(self, leerie,
                                                    monkeypatch, repo):
        def worker():
            raise leerie.WorkerError("worker died")
        _run_main(leerie, monkeypatch, repo, "list-worker",
                  orchestrate_stub=self._seeded(leerie, worker))
        assert self._status(leerie, repo, "list-worker") == "failed"

        def crash():
            raise RuntimeError("genuinely unexpected")
        monkeypatch.setattr(
            sys, "argv", ["leerie", "a trivial task", "--run-id", "list-crash"])
        monkeypatch.setattr(leerie, "_orchestrate",
                            self._seeded(leerie, crash))
        with pytest.raises(RuntimeError):
            leerie.main()
        assert self._status(leerie, repo, "list-crash") == "failed"

    def test_a_pause_an_interrupt_and_a_clean_exit_do_not(
            self, leerie, monkeypatch, repo):
        def ctx():
            raise leerie.ContextOverflow("Prompt is too long",
                                         from_worker=True)

        def ctrl_c():
            raise KeyboardInterrupt()

        def answers():
            sys.exit(leerie.EXIT_NEEDS_ANSWERS)

        def ok():
            return None
        for run_id, then in (("list-pause", ctx), ("list-ctrl-c", ctrl_c),
                             ("list-answers", answers), ("list-ok", ok)):
            _run_main(leerie, monkeypatch, repo, run_id,
                      orchestrate_stub=self._seeded(leerie, then))
            assert not self._run_json(repo, run_id).get("failed_at"), run_id
            assert self._status(leerie, repo, run_id) in (
                "in-progress", "done"), run_id

    def test_a_resume_that_ends_cleanly_is_no_longer_failed(
            self, leerie, monkeypatch, repo):
        held: list = []

        def die():
            leerie.die("synthetic failure")
        _run_main(leerie, monkeypatch, repo, "list-resumed",
                  orchestrate_stub=self._seeded(leerie, die, held))
        assert self._status(leerie, repo, "list-resumed") == "failed"
        # The first invocation's process would have exited by now.
        held[0].release_lock()

        async def _ok(*a, **kw):
            return None
        monkeypatch.setattr(sys, "argv", ["leerie", "resume", "list-resumed"])
        monkeypatch.setattr(leerie, "_orchestrate", _ok)
        leerie.main()
        assert self._run_json(repo, "list-resumed")["failed_at"] is None
        assert self._status(leerie, repo, "list-resumed") != "failed"


class TestEveryExitOfTheRunIsSeen:
    """The death record has one owner, `_records_the_run_death`, which wraps
    the whole of `main()` and is armed where the run's `State` is acquired
    and its layout accepted. Review round 23 found the record owned by the
    exit arms around `_orchestrate` instead: a `die()` at the confinement
    entry, or in any resolver before the `try:`, recorded nothing, and the
    run listed `in-progress` — which a bare `resume` auto-picks."""

    @staticmethod
    def _main_and_module(leerie):
        import ast
        from pathlib import Path
        module = ast.parse(Path(leerie.__file__).read_text())
        defs = {n.name: n for n in module.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        return module, defs

    def test_by_rule_no_exit_after_the_state_is_outside_the_owner(
            self, leerie):
        import ast
        module, defs = self._main_and_module(leerie)
        main = defs["main"]

        def calls(node, name):
            return [c for c in ast.walk(node) if isinstance(c, ast.Call)
                    and (getattr(c.func, "id", None) == name
                         or getattr(c.func, "attr", None) == name)]

        # One owner: nothing but the decorator wrapping main() writes it.
        writers = sorted(n for n, d in defs.items()
                         if calls(d, "_record_run_died"))
        assert writers == ["_records_the_run_death"], writers
        assert [getattr(d, "id", None) for d in main.decorator_list] == [
            "_records_the_run_death"]

        # Armed right where the run becomes this process's: the statements
        # between the State's acquisition and the arm are the layout refusal
        # alone (a directory of another layout is not this leerie's to write).
        acquire = [i for i, s in enumerate(main.body)
                   if any(isinstance(n, ast.Call)
                          and getattr(n.func, "id", None) == "State"
                          for n in ast.walk(s))]
        arm = [i for i, s in enumerate(main.body)
               if calls(s, "_own_the_run_death_record")]
        assert len(acquire) == 1 and len(arm) == 1, (acquire, arm)
        between = main.body[acquire[0] + 1:arm[0]]
        assert all(calls(s, "_refuse_other_run_layout") for s in between)
        assert len(between) == 1
        # Disarmed only for `--phase`, which never continues the run, and
        # for a `resume` of a run that completed (TestACompletedRunStays-
        # Completed executes both faces).
        assert ast.unparse(main.body[arm[0]].test) == (
            "not (args.phase or (args.resume and "
            "_run_has_nothing_left(st.data)))")

        # Every exit after the arm is a raise the owner classifies or a
        # returned code: no `sys.exit`/`os._exit` that would make a pause
        # indistinguishable from a death.
        after = main.body[arm[0] + 1:]
        exits = [ast.unparse(c) for s in after for c in ast.walk(s)
                 if isinstance(c, ast.Call)
                 and ast.unparse(c.func) in ("sys.exit", "os._exit")]
        assert exits == []

    @pytest.mark.parametrize("where", ["entry", "resolver"])
    def test_a_resume_that_dies_before_the_orchestrate_try_lists_failed(
            self, leerie, monkeypatch, repo, where):
        T = TestListShowsADeath
        run_id = f"died-at-{where}"
        held: list = []
        _run_main(leerie, monkeypatch, repo, run_id,
                  orchestrate_stub=T._seeded(leerie, lambda: None, held))
        held[0].release_lock()
        assert T._status(leerie, repo, run_id) == "in-progress"

        def dies(*a, **kw):
            leerie.die("kernel has no Landlock")
        if where == "entry":
            monkeypatch.setattr(leerie, "_require_confinement", dies)
        else:
            monkeypatch.setattr(leerie, "resolve_runtime", dies)

        async def _unreached(*a, **kw):
            raise AssertionError("the resume died before _orchestrate")
        monkeypatch.setattr(sys, "argv", ["leerie", "resume", run_id])
        monkeypatch.setattr(leerie, "_orchestrate", _unreached)
        with pytest.raises(SystemExit) as e:
            leerie.main()
        assert e.value.code == 1
        assert T()._run_json(repo, run_id)["failed_at"]
        assert T._status(leerie, repo, run_id) == "failed"
        # Not auto-picked: the run is this repo's only one, and a bare
        # `resume` finds nothing it may choose.
        with pytest.raises(SystemExit):
            leerie.resolve_run_id(repo / ".leerie", None, resumable_only=True)

    def test_an_interrupt_at_the_entry_is_not_a_death(
            self, leerie, monkeypatch, repo):
        T = TestListShowsADeath
        held: list = []
        _run_main(leerie, monkeypatch, repo, "ctrl-c-at-entry",
                  orchestrate_stub=T._seeded(leerie, lambda: None, held))
        held[0].release_lock()

        def interrupted(*a, **kw):
            raise KeyboardInterrupt()
        monkeypatch.setattr(leerie, "_require_confinement", interrupted)
        monkeypatch.setattr(sys, "argv", ["leerie", "resume",
                                          "ctrl-c-at-entry"])
        with pytest.raises(KeyboardInterrupt):
            leerie.main()
        assert not T()._run_json(repo, "ctrl-c-at-entry").get("failed_at")
        assert T._status(leerie, repo, "ctrl-c-at-entry") == "in-progress"


class TestACompletedRunStaysCompleted:
    """DESIGN §6 *A run that died says so* (review round 24, L1): an
    invocation's death is a fact about the invocation, the run's status a
    fact about the run. A `resume` of a run that completed has nothing to
    continue, so a death of it (an argv typo caught by a resolver) does not
    relabel the run `failed`; a resume of a run with work left that dies the
    same way still does. Real `main()`, real resolver: `--worker-memory-max
    bogus` dies after the `State` is taken, where the arm sits."""

    @staticmethod
    def _seed(leerie, monkeypatch, repo, run_id, *, finalized):
        T = TestListShowsADeath
        held: list = []

        def then():
            st = held[0]
            if finalized:
                st.data.update(finished_at=leerie.now(),
                               current_phase="phase 6: finalize")
                st.save()
                leerie._write_run_json(st.run_dir, finished_at=leerie.now())
        _run_main(leerie, monkeypatch, repo, run_id,
                  orchestrate_stub=T._seeded(leerie, then, held))
        held[0].release_lock()

    @staticmethod
    def _resume_with_a_bad_flag(leerie, monkeypatch, run_id):
        async def _unreached(*a, **kw):
            raise AssertionError("the resolver should have died first")
        monkeypatch.setattr(leerie, "_orchestrate", _unreached)
        monkeypatch.setattr(sys, "argv", ["leerie", "resume", run_id,
                                          "--worker-memory-max", "bogus"])
        with pytest.raises(SystemExit) as e:
            leerie.main()
        assert e.value.code == 1

    def test_a_finished_run_stays_done_after_a_dying_no_op_resume(
            self, leerie, monkeypatch, repo):
        T = TestListShowsADeath
        self._seed(leerie, monkeypatch, repo, "finished", finalized=True)
        assert T._status(leerie, repo, "finished") == "done"
        self._resume_with_a_bad_flag(leerie, monkeypatch, "finished")
        assert not T()._run_json(repo, "finished").get("failed_at")
        assert T._status(leerie, repo, "finished") == "done"

    def test_a_run_with_work_left_lists_failed_after_the_same_death(
            self, leerie, monkeypatch, repo):
        T = TestListShowsADeath
        self._seed(leerie, monkeypatch, repo, "mid-run", finalized=False)
        assert T._status(leerie, repo, "mid-run") == "in-progress"
        self._resume_with_a_bad_flag(leerie, monkeypatch, "mid-run")
        assert T()._run_json(repo, "mid-run")["failed_at"]
        assert T._status(leerie, repo, "mid-run") == "failed"

    def test_a_died_finalize_is_work_left(self, leerie):
        # `die()` stamps `finished_at` for discovery but leaves the phase
        # where it died: that run is not complete, so its resume is armed.
        assert not leerie._run_has_nothing_left(
            {"finished_at": "t", "current_phase": "phase 5: execute"})
        assert leerie._run_has_nothing_left(
            {"finished_at": "t", "current_phase": "phase 6: finalize"})
        assert leerie._run_has_nothing_left({"no_work_required": True})
        assert not leerie._run_has_nothing_left({})
