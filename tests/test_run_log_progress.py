"""The run log says the run is working while its commands end (DESIGN §14
*The run log says the run is working while its commands end*; issue #834).

A held-out discovery reran quiet commands every ~40 s for 1.1 h and the run
log got no line, so a working run looked hung. The progress line is written
where every repository command's record is (`_record_command`), so no loop can
forget it. These drive the REAL spawner (`_run_streaming`, quiet, on a real git
tree) and read the log lines it printed, asserting their values.
"""
from __future__ import annotations

import sys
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


def _quiet(leerie: types.ModuleType, tree: Path, labels: list[str]):
    """Run one quiet command per label, as a discovery's reruns do."""
    async def go():
        with leerie._command_purpose("acceptance"), \
                leerie._command_purpose(reason="discovery_repeat"):
            for label in labels:
                await leerie._run_streaming(
                    [sys.executable, "-c", "pass"], grants=_open(leerie),
                    cwd=str(tree), verbosity="quiet", label=label)
    _run(go())


def _warm(leerie: types.ModuleType, tree: Path) -> None:
    """One command first: a process's first spawn may log once on its own
    (the CPU budget's note), and any log line resets the clock."""
    _quiet(leerie, tree, ["warm-up"])


def _working(out: str) -> list[str]:
    return [ln for ln in out.splitlines() if "]   working: " in ln]


def test_quiet_reruns_after_a_silent_log_write_one_line_naming_them(
        leerie, tmp_path, monkeypatch, capsys):
    _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    # The log's last line was five minutes ago, and two quiet reruns ended
    # since without a line (as in the issue's run).
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic() - 300)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 2)
    capsys.readouterr()
    _quiet(leerie, tree, ["acceptance-r2g1-discover3-tests",
                          "acceptance-r2g1-discover4-tests"])
    lines = _working(capsys.readouterr().out)
    # Exactly one line: the first command that ended after the silence
    # wrote it, and that line reset the clock for the second.
    assert len(lines) == 1, lines
    line = lines[0]
    assert "working: 3 repository command(s) ended" in line
    assert "last line 5.0 min ago" in line
    assert ("latest acceptance-r2g1-discover3-tests "
            "(acceptance; rerun: discovery_repeat), exited 0 after "
            ) in line
    assert line.endswith(" s"), line
    # The line reset the count: the second command is the only one since.
    assert leerie._LOG_QUIET_COMMANDS == 1


def test_a_log_with_a_recent_line_gets_none(leerie, tmp_path, monkeypatch,
                                            capsys):
    _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic())
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 0)
    capsys.readouterr()
    _quiet(leerie, tree, ["a", "b", "c"])
    assert _working(capsys.readouterr().out) == []
    assert leerie._LOG_QUIET_COMMANDS == 3


def test_any_log_line_resets_the_clock_and_the_count(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic() - 1000)
    monkeypatch.setattr(leerie, "_LOG_QUIET_COMMANDS", 7)
    leerie.log("something")
    assert leerie._LOG_QUIET_COMMANDS == 0
    assert time.monotonic() - leerie._LOG_LAST_AT < 5


def test_nothing_recording_writes_no_line(leerie, tmp_path, monkeypatch,
                                          capsys):
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", None)
    tree = init_git_repo(tmp_path / "tree")
    _warm(leerie, tree)
    monkeypatch.setattr(leerie, "_LOG_LAST_AT", time.monotonic() - 1000)
    capsys.readouterr()
    _quiet(leerie, tree, ["a"])
    assert _working(capsys.readouterr().out) == []
