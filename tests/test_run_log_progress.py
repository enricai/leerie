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

SAMPLE_SEC = 0.25


def _open(leerie: types.ModuleType):
    return leerie.WorkerGrants(("/",), ())


def _recording(leerie: types.ModuleType, monkeypatch: pytest.MonkeyPatch,
               tmp_path: Path) -> Path:
    run_dir = tmp_path / "runs" / "run-834"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", run_dir)
    return run_dir


def _clocked(leerie: types.ModuleType, tmp_path: Path, work, *,
             silent_for: float | None = 300.0,
             sample_sec: float = SAMPLE_SEC) -> None:
    """Run `work()` (a coroutine function) on a loop with the run's real clock
    beside it, as `_orchestrate` runs it. The log is made silent for
    `silent_for` seconds (None: a line just now), the clock takes its first
    reading of the silence, then the work runs, then the clock takes two more
    readings."""
    run_dir = tmp_path / "clock-run"
    run_dir.mkdir(exist_ok=True)
    st = types.SimpleNamespace(run_dir=run_dir, data={})

    async def go():
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        watch = threading.Thread(
            target=leerie._loop_watch, daemon=True,
            args=(st, loop, threading.current_thread(), stop),
            kwargs={"sample_sec": sample_sec})
        watch.start()
        try:
            await asyncio.sleep(sample_sec * 1.5)
            leerie._LOG_LAST_AT = time.monotonic() - (silent_for or 0.0)
            # The clock reads the run's CPU only once the log is near due:
            # its first reading of this silence is the work's baseline.
            await asyncio.sleep(sample_sec * 2)
            await work()
            await asyncio.sleep(sample_sec * 2.5)
        finally:
            stop.set()
            await loop.run_in_executor(None, watch.join)
    _run(go())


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
    _clocked(leerie, tmp_path, _quiet(leerie, tree, [
        "acceptance-r2g1-discover3-tests", "acceptance-r2g1-discover4-tests"]))
    lines = _working(capsys.readouterr().out)
    # One line: the first reading after the commands spent CPU wrote it, and
    # it reset the clock (`RUN_LOG_PROGRESS_SEC` has not passed again).
    assert len(lines) == 1, lines
    line = lines[0]
    assert re.search(r"working: \d+\.\d s of CPU in the last \d+ s, the run "
                     r"log's last line 5\.\d min ago; ", line), line
    m = re.search(r"; (\d) repository command\(s\) ended since, latest "
                  r"(acceptance-r2g1-discover\d-tests) \(acceptance; rerun: "
                  r"discovery_repeat\), exited 0 after \d+ s", line)
    assert m, line
    assert line.endswith(" s"), line
    # The line came after at least the first command, from the commands'
    # own record: the count and the latest agree.
    assert int(m.group(1)) == int(m.group(2)[-7]) - 2, line


def test_a_log_with_a_recent_line_gets_none(leerie, tmp_path, monkeypatch,
                                            capsys):
    _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 0)
    capsys.readouterr()
    _clocked(leerie, tmp_path, _quiet(leerie, tree, ["a", "b", "c"]),
             silent_for=None)
    assert _working(capsys.readouterr().out) == []
    assert leerie._LOG_QUIET_COMMANDS == 3


def test_any_log_line_resets_the_clock_and_the_count(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic() - 1000)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 7)
    leerie.log("something")
    assert leerie._LOG_QUIET_COMMANDS == 0
    assert time.monotonic() - leerie._LOG_LAST_AT < 5


def test_a_kept_trees_teardown_off_the_loop_is_named_and_its_end_said(
        leerie, tmp_path, capsys):
    """#1234: the removal of a kept tree whose install record was dropped
    ends no command; the clock names it while it runs and it says when it
    ends."""
    repo, wt = _kept_tree(tmp_path, 30000)
    capsys.readouterr()

    async def teardown():
        await leerie._kept_teardown(repo / ".git", wt)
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
    5 % only to keep the 10 ms CPU tick out of a 1 s interval's noise; an
    idle orchestrator measured ~0."""
    monkeypatch.setattr(leerie, "RUN_LOG_PROGRESS_CPU", 0.05)
    blocked = threading.Event()

    async def stuck():
        await leerie._off_loop(blocked.wait, 3.5)
    capsys.readouterr()
    _clocked(leerie, tmp_path, stuck, sample_sec=1.0)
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
