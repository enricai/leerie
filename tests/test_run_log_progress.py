"""The run log says the run is working while it works (DESIGN §14 *The run
log says the run is working while it works*; issues #834, #1234).

#834: a held-out discovery reran quiet commands every ~40 s for 1.1 h and the
run log got no line. #1234: a resumed run removed and re-added a kept tree
whose install record it dropped — leerie's own work, off the loop, ending no
command — for 22 minutes with no line. The line is the run's clock's
(`_loop_watch`), written from the CPU the run spends, so every kind of work
reaches it and a run whose work has stopped stays silent. These drive the REAL
clock thread over REAL work (quiet commands through `_run_streaming`, a real
kept tree's teardown through `_off_loop`) and read the log lines it printed,
asserting their values.
"""
from __future__ import annotations

import asyncio
import functools
import re
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from tests.conftest import _run, init_git_repo


def _open(leerie: types.ModuleType):
    return leerie.WorkerGrants(("/",), ())


def _recording(leerie: types.ModuleType, monkeypatch: pytest.MonkeyPatch,
               tmp_path: Path) -> Path:
    run_dir = tmp_path / "runs" / "run-834"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", run_dir)
    return run_dir


class _Steps:
    """The run's clock, stepped by the test: what `_loop_watch` is given as
    its `stop`, whose `wait` is where each pass ends. A pass starts only when
    asked for, so each reading is taken where the test says, never where the
    wall clock and the host's load put it (#1275)."""

    def __init__(self) -> None:
        self._stopping = False
        self._ended = threading.Semaphore(0)
        self._next = threading.Semaphore(0)

    def wait(self, _timeout: float) -> bool:
        self._ended.release()
        self._next.acquire()
        return self._stopping

    def set(self) -> None:
        self._stopping = True
        self._next.release()

    def ended(self) -> None:
        assert self._ended.acquire(timeout=60), "the clock's pass never ended"

    def step(self) -> None:
        self._next.release()
        self.ended()


def _clocked(leerie: types.ModuleType, tmp_path: Path, work, *,
             silent_for: float | None = 300.0) -> None:
    """Run `work(reading)` on a loop with the run's real clock beside it, as
    `_orchestrate` runs it. The log is made silent for `silent_for` seconds
    (None: a line just now) and the clock takes its first reading of the
    silence, the baseline; `await reading()` in the work takes each further
    one."""
    run_dir = tmp_path / "clock-run"
    run_dir.mkdir(exist_ok=True)
    st = types.SimpleNamespace(run_dir=run_dir, data={})
    # An earlier test's silence would make the clock's first pass, before the
    # log is made silent here, the baseline.
    leerie._LOG_LAST_AT = time.monotonic()

    async def go():
        loop = asyncio.get_running_loop()
        clock = _Steps()

        async def reading() -> None:
            await loop.run_in_executor(None, clock.step)
        watch = threading.Thread(
            target=leerie._loop_watch, daemon=True,
            args=(st, loop, threading.current_thread(), clock),
            kwargs={"sample_sec": 0.0})
        watch.start()
        try:
            await loop.run_in_executor(None, clock.ended)
            leerie._LOG_LAST_AT = time.monotonic() - (silent_for or 0.0)
            await reading()
            await work(reading)
        finally:
            clock.set()
            await loop.run_in_executor(None, watch.join)
    _run(go())


def _then_read(quiet):
    """The work of `quiet()` and one reading after it."""
    async def work(reading):
        await quiet()
        await reading()
    return work


def _quiet(leerie: types.ModuleType, tree: Path, labels: list[str]):
    """One quiet command per label, as a discovery's reruns do."""
    async def go():
        with leerie._command_purpose("acceptance"), \
                leerie._command_purpose(reason="discovery_repeat"):
            for label in labels:
                await leerie._run_streaming(
                    [sys.executable, "-c",
                     "import time\nt=time.process_time()\n"
                     "while time.process_time()-t<0.1: pass"],
                    grants=_open(leerie), cwd=str(tree), verbosity="quiet",
                    label=label)
    return go


def _warm(leerie: types.ModuleType, tree: Path) -> None:
    """One command first: a process's first spawn may log once on its own
    (the CPU budget's note), and any log line resets the clock."""
    _run(_quiet(leerie, tree, ["warm-up"])())


@pytest.fixture(autouse=True)
def _no_commands_yet(leerie, monkeypatch):
    """The module's count of commands since the log's last line is the
    module's, shared by every test: each starts with none."""
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 0)
    monkeypatch.setattr(leerie, "_LOG_LATEST_COMMAND", None)


def _working(out: str) -> list[str]:
    return [ln for ln in out.splitlines() if "]   working: " in ln]


def _kept_tree(tmp_path: Path, files: int) -> tuple[Path, Path]:
    """A real repository and a kept tree of it holding a large untracked
    dependency directory, as a measurement tree's installed `node_modules`."""
    repo = init_git_repo(tmp_path / "repo")
    wt = tmp_path / "worktrees" / "run-1234-measure-1"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach",
                    str(wt)], check=True, capture_output=True)
    for i in range(files // 100):
        d = wt / "node_modules" / f"pkg{i}"
        d.mkdir(parents=True)
        for j in range(100):
            (d / f"f{j}.js").write_text("x")
    return repo, wt


def test_quiet_commands_in_a_silent_log_get_one_line_naming_them(
        leerie, tmp_path, monkeypatch, capsys):
    _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 0)
    capsys.readouterr()
    _clocked(leerie, tmp_path, _then_read(_quiet(leerie, tree, [
        "acceptance-r2g1-discover3-tests",
        "acceptance-r2g1-discover4-tests"])))
    lines = _working(capsys.readouterr().out)
    assert len(lines) == 1, lines
    assert re.search(
        r"working: \d+\.\d s of CPU in the last \d+ s, the run log's last "
        r"line 5\.\d min ago; 2 repository command\(s\) ended since, latest "
        r"acceptance-r2g1-discover4-tests \(acceptance; rerun: "
        r"discovery_repeat\), exited 0 after \d+ s$", lines[0]), lines[0]


def test_a_log_with_a_recent_line_gets_none(leerie, tmp_path, monkeypatch,
                                            capsys):
    _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 0)
    capsys.readouterr()
    _clocked(leerie, tmp_path,
             _then_read(_quiet(leerie, tree, ["a", "b", "c"])),
             silent_for=None)
    assert _working(capsys.readouterr().out) == []
    assert leerie._LOG_QUIET_COMMANDS == 3


def test_any_log_line_resets_the_clock_and_the_count(
        leerie, monkeypatch, model_time):
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", model_time.now - 1000)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 7)
    leerie.log("something")
    assert leerie._LOG_QUIET_COMMANDS == 0
    assert leerie._LOG_LAST_AT == model_time.now


def test_a_kept_trees_teardown_off_the_loop_is_named_and_its_end_said(
        leerie, tmp_path, monkeypatch, capsys):
    """#1234: the removal of a kept tree whose install record was dropped
    ends no command; the clock names it while it runs and it says when it
    ends. The real removal is held at its end, its CPU spent, until the clock
    has read it."""
    repo, wt = _kept_tree(tmp_path, 100)
    removed, read = threading.Event(), threading.Event()
    real = leerie._rmtree_owned

    def held(path, *a, **kw):
        real(path, *a, **kw)
        t = time.thread_time()
        while time.thread_time() - t < 0.1:
            pass
        removed.set()
        assert read.wait(60)
    monkeypatch.setattr(leerie, "_rmtree_owned", held)
    capsys.readouterr()

    async def teardown(reading):
        done = asyncio.ensure_future(
            leerie._kept_teardown(repo / ".git", wt))
        try:
            assert await asyncio.to_thread(removed.wait, 60)
            await reading()
        finally:
            read.set()
        await done
    _clocked(leerie, tmp_path, teardown)
    out = capsys.readouterr().out
    assert not wt.exists()
    lines = _working(out)
    assert len(lines) == 1, out
    assert re.search(
        r"working: \d+\.\d s of CPU in the last \d+ s, the run log's last "
        r"line 5\.\d min ago; _remove_worktree\(run-1234-measure-1\) running "
        r"off the loop for \d+\.\d min in \w+ \(leerie\.py:\d+\)$",
        lines[0]), lines[0]
    assert "repository command(s) ended" not in lines[0]
    done = [ln for ln in out.splitlines() if "]   done: " in ln]
    assert len(done) == 1, out
    assert re.search(r"done: _remove_worktree\(run-1234-measure-1\) after "
                     r"\d+\.\d min off the loop$", done[0]), done[0]


def test_work_that_has_stopped_writes_nothing(leerie, tmp_path, monkeypatch,
                                              capsys):
    """A wait that never returns spends no CPU: the log stays silent, so its
    silence still means the run is not working. The threshold is raised to
    5 % only to keep the 10 ms CPU tick out of the noise of the second the
    reading covers; an idle orchestrator measured ~0."""
    monkeypatch.setattr(leerie, "RUN_LOG_PROGRESS_CPU", 0.05)
    blocked = threading.Event()

    async def stuck(reading):
        wait = asyncio.ensure_future(leerie._off_loop(blocked.wait, 60))
        try:
            await asyncio.sleep(1.0)
            await reading()
        finally:
            blocked.set()
        await wait
    capsys.readouterr()
    _clocked(leerie, tmp_path, stuck)
    out = capsys.readouterr().out
    assert _working(out) == [], out
    assert "]   done: " not in out


def test_an_off_loop_call_is_labelled_by_what_it_works_on(leerie):
    label = leerie._off_loop_label
    wt = Path("/s/worktrees/run-1-measure-1")
    assert label(leerie._remove_worktree, (["--git-dir", "/s/repo"], wt)) \
        == "_remove_worktree(run-1-measure-1)"
    assert label(subprocess.run, (["git", "worktree", "add"],)) \
        == "run(git worktree)"
    assert label(functools.partial(leerie._rmtree_owned, wt), ()) \
        == "_rmtree_owned(run-1-measure-1)"
    assert label(lambda: None, ()) == "<lambda>"
