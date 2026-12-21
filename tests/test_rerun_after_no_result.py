"""A command run again because its latest run on the same tree gave no result
says so (DESIGN §14 *Every repository command leaves one record*; #1253).

A rerun's reasons were only ever declared by the code that repeats a command,
which knows its own decisions and not that an earlier run was cut off: a full
test suite that timed out, or that a stop cut off, was run again with
`rerun_reasons: []` and scored as a re-run nothing asked for. The record's
writer reads that reason from the run's own records.

Real git trees, the real spawners, `_measure_axes` and `_derive_run_report`;
only the cgroup broker (the process boundary) is answered by a fake, and a
resume is the index of the process before it dropped.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import init_git_repo
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.model_time import HANG_SEC
from tests.test_acceptance_gate import _st, _staging
from tests.test_kill_from_cgroup_counters import _fake_broker

# The command finishes at once, or never, by a file outside its tree: the
# argv and the tree are the same whichever it does. It prints the line a fork
# denied by a limit prints, which is also what a genuine failure may print.
CODE = ("import pathlib, sys, time\n"
        "hang = pathlib.Path(sys.argv[1])\n"
        "pathlib.Path(sys.argv[1] + '.started').touch()\n"
        "time.sleep(600 if hang.exists() else 0)\n"
        "print('fork: Resource temporarily unavailable')\n"
        "sys.exit(int(sys.argv[2]))")


def _records(run_dir: Path) -> list[dict]:
    return [json.loads(line) for line in
            (run_dir / "commands.ndjson").read_text().splitlines()]


def _split(leerie, run_dir: Path) -> tuple[int, int]:
    red = leerie._derive_run_report(run_dir)["commands"]["redundant"]
    return red["asked"]["count"], red["unasked"]["count"]


class World:
    def __init__(self, leerie, tmp_path: Path, monkeypatch):
        self.leerie = leerie
        self.run_dir = tmp_path / "runs" / "r"
        self.run_dir.mkdir(parents=True)
        monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", self.run_dir)
        self.tree = init_git_repo(tmp_path / "tree")
        self.hang = tmp_path / "hang"
        self.grants = leerie.WorkerGrants(("/",), ())

    def argv(self, rc: int = 0) -> list[str]:
        return [sys.executable, "-c", CODE, str(self.hang), str(rc)]

    async def stream(self, rc: int = 0, *, tree: Path | None = None,
                     timeout: float = HANG_SEC) -> None:
        with self.leerie._command_purpose("measure"):
            await self.leerie._run_streaming(
                self.argv(rc), grants=self.grants,
                cwd=str(tree or self.tree), verbosity="quiet",
                timeout=timeout)

    def run(self, rc: int = 0, **kw) -> None:
        asyncio.run(self.stream(rc, **kw))

    def time_out(self) -> None:
        self.hang.touch()
        with pytest.raises(subprocess.TimeoutExpired):
            self.run(timeout=0.5)
        self.hang.unlink()

    def resume(self) -> None:
        """The next process: the records are all it has of this one."""
        self.leerie._COMMANDS_ENDED.clear()

    def endings(self) -> list[tuple]:
        return [(r["outcome"], r["rc"], r["rerun_reasons"])
                for r in _records(self.run_dir)]


@pytest.fixture
def world(leerie, tmp_path, monkeypatch) -> World:
    return World(leerie, tmp_path, monkeypatch)


@pytest.mark.parametrize("resumed", [False, True])
def test_a_rerun_after_a_timeout_says_so_and_the_next_one_does_not(
        leerie, world, resumed):
    """The rerun that gives the result the timeout did not is asked for; one
    more, after that result, is not."""
    world.time_out()
    if resumed:
        world.resume()
    world.run()
    # The run log's progress line names the reason the record does.
    assert "rerun: previous_timeout" in leerie._LOG_LATEST_COMMAND
    world.run()
    assert world.endings() == [("timeout", None, []),
                               ("exited", 0, ["previous_timeout"]),
                               ("exited", 0, [])]
    assert _split(leerie, world.run_dir) == (1, 1)


def test_a_rerun_after_an_interrupted_run_says_so_after_a_resume(
        leerie, world):
    """A stop cancels the command: no result, recorded as `error`."""
    started = Path(f"{world.hang}.started")

    async def stopped() -> None:
        world.hang.touch()
        t = asyncio.ensure_future(world.stream())
        # Cancelled once the command is running, as the run's stop does.
        while not started.exists():
            await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(stopped())
    world.hang.unlink()
    world.resume()
    world.run()
    assert world.endings() == [("error", None, []),
                               ("exited", 0, ["previous_error"])]
    assert _split(leerie, world.run_dir) == (1, 0)


@pytest.mark.parametrize("rc,kills,enroll,reads_text,ending,again,killed", [
    # A counter rose over a failing command's life: the limits killed it.
    (1, "OK 1 0 0", "OK", False, "killed", ["previous_killed"], True),
    # None rose: a failure is a result, whatever it printed.
    (1, "OK 0 0 0", "OK", True, "exited", [], False),
    # It passed, whatever the limits did to one of its processes.
    (0, "OK 1 0 0", "OK", True, "exited", [], True),
    # The counters cannot say (unreadable, or it ran outside its cgroup): the
    # output decides, as it does for the verdict of a caller that reads it.
    (1, "ERR no", "OK", True, "killed", ["previous_killed"], None),
    (1, "OK 1 0 0", "ERR no", True, "killed", ["previous_killed"], None),
    (1, "OK 1 0 0", "ERR no", False, "exited", [], None)])
def test_a_killed_command_is_recorded_killed_and_its_rerun_says_so(
        leerie, world, tmp_path, monkeypatch, rc, kills, enroll, reads_text,
        ending, again, killed):
    def contained() -> dict:
        _fake_broker(leerie, monkeypatch,
                     ["OK 0 0 0", kills], enroll=enroll)
        return asyncio.run(leerie._run_contained(
            world.argv(rc), grants=world.grants, cwd=str(world.tree),
            name="m", run_id="r", memory_max_bytes=0, pids_max=0, timeout=HANG_SEC,
            log_path=tmp_path / "m.log", label="m",
            kill_lines=lines))
    lines: list[str] | None = [] if reads_text else None
    out = contained()
    assert (out["rc"], out["killed"]) == (rc, killed)
    if reads_text and rc:
        # The record says what the measurement's own reading says.
        assert leerie._resource_killed(out, "\n".join(lines)) is (
            ending == "killed")
    contained()
    assert world.endings() == [(ending, rc, []), (ending, rc, again)]


def test_a_result_asks_for_no_rerun(leerie, world):
    """A failure is an answer: run again unchanged, nothing asked for it."""
    world.run(1)
    world.run(1)
    assert world.endings() == [("exited", 1, []), ("exited", 1, [])]
    assert _split(leerie, world.run_dir) == (0, 1)


def test_only_a_run_of_the_same_command_on_the_same_clean_tree_counts(
        leerie, world, tmp_path):
    """Another command, another tree or a changed one asks a question the
    timeout left nothing open on; the same tree at another path does not."""
    world.time_out()
    world.run(3)                                      # another command
    other = init_git_repo(tmp_path / "other")
    (other / "new.txt").write_text("x\n")
    world.run(tree=other)                             # a dirty tree
    _git(other, "add", "-A")
    _git(other, "commit", "-qm", "new")
    world.run(tree=other)                             # another tree
    view = tmp_path / "view"
    _git(world.tree, "worktree", "add", "-q", "--detach", str(view))
    world.run(tree=view)                              # the same, elsewhere
    assert [r["rerun_reasons"] for r in _records(world.run_dir)] == [
        [], [], [], [], ["previous_timeout"]]


def test_the_directory_in_the_checkout_is_part_of_the_same_command(
        leerie, world, tmp_path):
    """The same argv at a checkout's root and in a package directory of the
    same tree acts on different files: two commands (#1394). Where the tree
    is checked out is not: the root of a second checkout of that tree is the
    same command as the first's root, and so is its package directory as the
    first's."""
    pkg = world.tree / "pkg"
    pkg.mkdir()
    (pkg / "lock.txt").write_text("nested\n")
    _git(world.tree, "add", "-A")
    _git(world.tree, "commit", "-qm", "pkg")
    view = tmp_path / "view"
    _git(world.tree, "worktree", "add", "-q", "--detach", str(view))
    world.time_out()                                  # the root, cut off
    world.run(tree=pkg)                               # its package directory
    world.run(tree=view)                              # the root, elsewhere
    world.run(tree=view / "pkg")                      # the package, elsewhere
    recs = _records(world.run_dir)
    assert [(r["subdir"], r["rerun_reasons"]) for r in recs] == [
        ("", []), ("pkg/", []), ("", ["previous_timeout"]), ("pkg/", [])]
    assert len({r["tree"] for r in recs}) == 1
    red = leerie._report_commands(recs)["redundant"]
    assert (red["count"], red["asked"]["count"],
            red["unasked"]["count"]) == (2, 1, 1)
    assert [c["runs"] for c in red["commands"]] == [2, 2]


def test_held_out_content_is_part_of_the_same_command(leerie, world):
    """A held-out file's run that was cut off says nothing of the run of
    another version of the file."""
    def record(sha: str, outcome: str) -> None:
        leerie._record_command(
            ["run", "x"], label=None, start=leerie.now(), t0=0.0,
            facts={"tree": "T", "dirty": False, "placed": {"x": sha}},
            outcome=outcome, rc=None if outcome == "timeout" else 0)
    record("h1", "timeout")
    record("h2", "exited")
    record("h1", "exited")
    assert [r["rerun_reasons"] for r in _records(world.run_dir)] == [
        [], [], ["previous_timeout"]]


def test_a_run_started_before_the_other_was_cut_off_is_no_rerun_of_it(
        leerie, world):
    """Two runs of one command side by side: the one that outlives the
    other's timeout did not start because of it; one started after it did."""
    def record(start: str, outcome: str) -> None:
        leerie._record_command(
            ["run", "x"], label=None, start=start, t0=0.0,
            facts={"tree": "T", "dirty": False}, outcome=outcome,
            rc=None if outcome == "timeout" else 0)
    beside = leerie.now()
    record(leerie.now(), "timeout")
    record(beside, "timeout")
    record(leerie.now(), "exited")
    assert [r["rerun_reasons"] for r in _records(world.run_dir)] == [
        [], [], ["previous_timeout"]]


def test_a_decided_reason_comes_before_the_records(leerie, world):
    world.time_out()
    with leerie._command_purpose(reason="confirm"):
        world.run()
    assert world.endings()[-1] == ("exited", 0,
                                   ["confirm", "previous_timeout"])


@pytest.mark.parametrize("resumed", [False, True])
def test_a_measurement_run_again_under_a_larger_budget_says_why(
        leerie, tmp_path, monkeypatch, resumed):
    """The issue's step: the real `_measure_axes` times out under its first
    budget and, reached again on the same commit, runs the command under the
    larger one its recorded timeout gives. Its record says why, and the
    report counts it as asked for."""
    repo = init_git_repo(tmp_path / "repo")
    (repo / "slow.sh").write_text("sleep 6\n")
    (repo / ".gitignore").write_text(".leerie/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, base, working_branch="main",
             base_sha=base)
    staging = _staging(st, repo)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", st.run_dir)
    caps = dict(leerie.DEFAULT_CAPS, measurement_budget_floor_sec=2,
                measurement_budget_max_sec=60)

    def measure() -> dict:
        return asyncio.run(leerie._measure_axes(
            str(staging), {"build": "sh slow.sh"}, st, caps,
            log_path=st.run_dir / "logs" / "axes.log", verbosity="quiet",
            label_prefix="final"))["build"]
    cut = measure()
    assert (cut["measured"], cut["unmeasured_reason"]) == (False, "timed_out")
    if resumed:
        leerie._COMMANDS_ENDED.clear()
    assert measure()["passed"] is True
    runs = [r for r in _records(st.run_dir) if r["purpose"] == "measure"]
    assert [(r["outcome"], r["rc"], r["rerun_reasons"]) for r in runs] == [
        ("timeout", None, []), ("exited", 0, ["previous_timeout"])]
    assert runs[0]["tree"] == runs[1]["tree"]
    assert _split(leerie, st.run_dir) == (1, 0)
