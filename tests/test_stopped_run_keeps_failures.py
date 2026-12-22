"""A run leerie stops at its budget is stopped the way an operator stops it,
and the failures its runner finished are kept (DESIGN §9 *A stopped run is
interrupted, and its finished failures are kept*; #1155).

Before: a command that hit its budget got SIGTERM to its whole tree at once
(and the Landlock shim turned a SIGINT into that same teardown), so a runner
that writes its report when interrupted never wrote it; and
`_read_axis_report` returned on "not measured" before parsing whatever
report there was. A base-health run stopped at 45% of its suite left no
failing ID, and every failure of the integrated tree became a B* candidate.

Real path: real git, a real pytest and a node runner speaking the
jest-compatible JSON report, through `_capture_conformance_baseline` /
`_measure_axes` -> `_measure_blt` -> `_run_contained` -> `_run_streaming`
and `_read_axis_report`, then the real `_confirm_final_test_failures` with
real B* reruns. The confinement shim is swapped for the bare argv in those
tests (the host gives no namespaces); the shim's own part — SIGINT reaches
the command instead of stopping it — runs the real shim, confined.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.conftest import needs_landlock, run_git_out as _git
from tests.conftest import skip_without_landlock
from tests.handshake import signal_wait
from tests.model_time import HANG_SEC

REPO = Path(__file__).resolve().parent.parent
# The measured command is a real pytest; HOME is re-rooted under
# measurement, so its import path is named.
PYTEST = (f"env PYTHONPATH={os.path.dirname(os.path.dirname(pytest.__file__))}"
          f" {sys.executable} -m pytest -q -p no:cacheprovider tests")
BUDGET = 4321          # a length only the measurements these tests stop have
RUN_ID = "fix-001-abcdef"

# Collected in this order, serially: two files finish (one failure each,
# one pass), then the slow file says that it runs by making
# `<SLOW_FLAG>.running` (its existence is the whole message), and the
# budget runs out (`_slow`): the base-health run sees the flag, and nothing
# after it does. The slow file says so only once the interrupt that marker
# brings can no longer be lost (`signal_wait`; #1434: as `time.sleep(600)`,
# an interrupt taken just before the sleep blocked left it sleeping).
SLOW_TEST = ("import os\n\n"
             "def test_slow():\n"
             "    flag = os.environ.get('SLOW_FLAG', '')\n"
             "    if os.path.exists(flag):\n"
             + textwrap.indent(
                 signal_wait("open(flag + '.running', 'w').close()"),
                 " " * 8))
BASE_FILES = {
    "tests/test_a.py": "def test_a_fails():\n    assert 0\n\n"
                       "def test_a_passes():\n    assert 1\n",
    "tests/test_b.py": "def test_b_fails():\n    assert 0\n",
    "tests/test_c.py": "def test_c_passes():\n"
                       "    assert open('data.txt').read() == 'ok'\n",
    "tests/test_z_slow.py": SLOW_TEST,
    "data.txt": "ok",
    # Its own rootdir, wherever the test's temp directory lies.
    "pytest.ini": "[pytest]\n",
}
A_FAILS = "tests/test_a.py :: tests.test_a.test_a_fails"
B_FAILS = "tests/test_b.py :: tests.test_b.test_b_fails"
C_ID = "tests/test_c.py :: tests.test_c.test_c_passes"


@pytest.fixture(autouse=True)
def _interruptible():
    """The commands these tests start get SIGINT at its default action, as
    from a terminal: a harness that runs pytest in the background starts it
    with SIGINT ignored, which `exec` hands on to every command, as it
    would outside leerie (DESIGN §6 *A command leerie runs starts with the
    signal dispositions it would have outside leerie*)."""
    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, old)


@pytest.fixture(autouse=True)
def _bare_runner(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_confined_argv", lambda g, cmd, **k: list(cmd))
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_DEPS_INSTALLED", set())
    monkeypatch.setattr(leerie, "_CASE_RECORD", {})

    async def no_claude(*a, **k):
        raise AssertionError("claude_p must not be reached")
    monkeypatch.setattr(leerie, "claude_p", no_claude)


@pytest.fixture
def _slow(tmp_path, monkeypatch):
    flag = tmp_path / "slow.flag"
    flag.write_text("")
    running = tmp_path / "slow.flag.running"
    monkeypatch.setenv("SLOW_FLAG", str(flag))
    real = asyncio.wait_for

    async def wait_for(aw, timeout=None):
        """The budget runs out once the slow file is running, however long
        the host took to get there."""
        if timeout != BUDGET:
            return await real(aw, timeout)
        work = asyncio.ensure_future(aw)
        while not work.done() and not running.exists():
            await asyncio.sleep(0.05)
        return await real(work, 0)
    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    return flag


def _caps(leerie, **over):
    return {**leerie.DEFAULT_CAPS, "measurement_budget_floor_sec": BUDGET,
            "measurement_budget_max_sec": BUDGET,
            "confirm_intermittent_repeats": 0, **over}


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, body in files.items():
        p = root / rel
        if body is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


def _world(leerie, tmp_path, cmd: str, files: dict[str, str],
           executable: tuple[str, ...] = ()):
    """A repository with `files` (`executable` ones committed with their
    mode) and `cmd` as its test command; the run's staging worktree checked
    out at the base commit."""
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "config.toml").write_text(f"test = {cmd!r}\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(
        ".leerie/runs/\n__pycache__/\n*.pyc\n")
    _write(repo, files)
    for rel in executable:
        os.chmod(repo / rel, 0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / RUN_ID
    (run_dir / "logs").mkdir(parents=True)
    leerie._run_worktrees(run_dir).mkdir(parents=True)
    st = leerie.State(leerie_root, RUN_ID)
    st.data = {"task": "x", "working_branch": "main", "base_sha": base,
               "subtask_status": {"feat-001": "done"}}
    st.repo_root = repo
    st.save()
    leerie._ensure_run_repo(st)
    staging = leerie._staging_path(run_dir)
    _git(st.run_repo, "worktree", "add", "-q", "-b", f"leerie/runs/{RUN_ID}",
         str(staging), base)
    return st, staging, run_dir


def _baseline(leerie, st, run_dir, caps, monkeypatch) -> dict:
    # A run its interrupt does not end outlives the test's hang bound.
    monkeypatch.setattr(leerie, "_INTERRUPT_GRACE_SEC", 10 * HANG_SEC)
    t0 = time.monotonic()
    asyncio.run(leerie._capture_conformance_baseline(run_dir, st, caps))
    took = time.monotonic() - t0
    rec = st.data["conformance"]["_baseline"]["axes"]["tests"]
    return {**rec, "_took": took}


def _assert_stopped(rec: dict) -> None:
    # (c) the axis is unmeasured, typed timed out: never red, never green.
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, False, None)
    assert rec["unmeasured_reason"] == "timed_out"
    assert "failing_ids" not in rec and "failing_id_files" not in rec


def test_a_stopped_pytest_base_keeps_the_failures_it_finished(
        leerie, tmp_path, _slow, monkeypatch):
    st, staging, run_dir = _world(leerie, tmp_path, PYTEST, BASE_FILES)
    rec = _baseline(leerie, st, run_dir, _caps(leerie), monkeypatch)
    _assert_stopped(rec)
    # (a) exactly the two failures the runner finished; the slow case it was
    # running when interrupted is no failure.
    assert rec["stopped_failing_ids"] == [A_FAILS, B_FAILS]
    # The interrupt ended it, not the teardown (`_baseline`'s grace).
    assert rec["_took"] < HANG_SEC
    # The base's own failing IDs stay unknown: a stopped run is no list of
    # every failing case.
    assert st.data["baseline_failing_ids"] is None
    # (b) no file of the stopped run has a result: none in the case record,
    # no durations to size by.
    assert leerie._CASE_RECORD == {}
    assert not st.data.get("test_file_durations")


def test_the_diff_takes_the_stopped_base_as_the_base_side(leerie, tmp_path,
                                                         _slow, monkeypatch):
    """The base side of the failing-test-ID diff: a final failure the stopped
    base run failed too is the base's, not a candidate; one it did not
    record failing stays a candidate, its file measured on the base first
    (DESIGN §9 *The base side is a measurement; B* never stands in for
    one*)."""
    st, staging, run_dir = _world(leerie, tmp_path, PYTEST, BASE_FILES)
    caps = _caps(leerie)
    rec = _baseline(leerie, st, run_dir, caps, monkeypatch)
    assert rec["stopped_failing_ids"] == [A_FAILS, B_FAILS]
    _slow.unlink()
    # The run's change breaks test_c.
    _write(staging, {"data.txt": "bad"})
    _git(staging, "add", "-A")
    _git(staging, "commit", "-q", "-m", "final")
    post = {"tests": {"ran": True, "measured": True, "passed": False,
                      "command": PYTEST, "summary": ""}}
    assert asyncio.run(leerie._attach_failing_ids(
        post["tests"], str(staging), PYTEST, st, caps,
        log_path=run_dir / "logs" / "t.log", label="t", timeout=600))
    assert sorted(post["tests"]["failing_ids"]) == [A_FAILS, B_FAILS, C_ID]
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    verdict = asyncio.run(leerie._confirm_final_test_failures(
        st, caps, str(staging), post, log_path=run_dir / "logs" / "t.log",
        label="final-r0", tree_sha=tree, shipping=True))
    assert verdict["final_candidates"] == [C_ID]
    assert verdict["new"] == [C_ID]
    # The base is measured only over the file of the failure the stopped
    # run did not record failing (#1168): test_a's and test_b's failures are
    # already known on the base.
    assert set(st.data["base_files"]["files"]) == {"tests/test_c.py"}


# --- a second language: a node runner writing the jest-compatible report ---

FAKE_JEST = r"""#!/usr/bin/env node
// Two files finish (one failure), a third is in flight; on SIGINT it
// writes what it finished, as a runner with a report-on-interrupt does,
// unless WRITES is false (as jest and vitest themselves: they write none).
const fs = require('fs');
const WRITES = %s;
const arg = process.argv.find(a => a.startsWith('--outputFile='));
const out = arg ? arg.slice('--outputFile='.length) : null;
const cwd = process.cwd();
const done = [
  {name: cwd + '/tests/a.test.js', status: 'failed', assertionResults: [
    {fullName: 'a fails', status: 'failed', failureMessages: ['boom']},
    {fullName: 'a passes', status: 'passed'}]},
  {name: cwd + '/tests/b.test.js', status: 'passed', assertionResults: [
    {fullName: 'b passes', status: 'passed'}]}];
process.on('SIGINT', () => {
  if (WRITES && out) fs.writeFileSync(out, JSON.stringify({testResults: done}));
  process.exit(130);
});
console.log('running tests/c.test.js');
fs.closeSync(fs.openSync(process.env.SLOW_FLAG + '.running', 'w'));
setInterval(() => {}, 1000);
"""
JS_FILES = {"tests/a.test.js": "", "tests/b.test.js": "",
            "tests/c.test.js": ""}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("writes", [True, False])
def test_a_stopped_js_runner_keeps_what_its_report_holds(
        leerie, tmp_path, _slow, writes, monkeypatch):
    files = {**JS_FILES, "node_modules/.bin/jest":
             FAKE_JEST % ("true" if writes else "false")}
    st, staging, run_dir = _world(leerie, tmp_path, "node_modules/.bin/jest",
                                  files, executable=("node_modules/.bin/jest",))
    rec = _baseline(leerie, st, run_dir, _caps(leerie), monkeypatch)
    _assert_stopped(rec)
    if writes:
        assert rec["stopped_failing_ids"] == ["tests/a.test.js :: a fails"]
    else:
        # A runner that leaves no report keeps nothing, as before.
        assert "stopped_failing_ids" not in rec
    assert rec["_took"] < HANG_SEC
    assert leerie._CASE_RECORD == {}


def test_only_leerie_s_own_stop_keeps_failures(leerie, tmp_path):
    """A run with no verdict that leerie did not stop (killed by the
    container's limits, here) keeps no failure: something else may have
    disturbed its cases."""
    report = tmp_path / "r.xml"
    report.write_text(
        '<testsuites><testsuite><testcase classname="tests.test_a" '
        'name="test_a_fails" file="tests/test_a.py"><failure message="x"/>'
        "</testcase></testsuite></testsuites>")
    st = type("S", (), {"data": {}})()
    req = {"own": tmp_path, "report": report, "kind": "junit"}
    killed = {"ran": True, "measured": False, "passed": None,
              "unmeasured_reason": "resource_killed"}
    assert leerie._read_axis_report(st, str(tmp_path), killed, req) is None
    assert "stopped_failing_ids" not in killed


# --- the shim: an interrupt is the command's, never the shim's stop ---------

@needs_landlock
@skip_without_landlock
def test_the_shim_lets_the_command_take_the_interrupt(tmp_path):
    """SIGINT to the confined command's process group reaches the command,
    which finishes on its own terms (here: a trap that takes half a second,
    as a runner writing its report), and the shim exits as it did. Before,
    the shim took SIGINT as a stop and SIGTERMed the command mid-trap."""
    out = tmp_path / "out"
    script = (f"trap 'sleep 0.5; echo report > {out}; exit 3' INT; "
              "echo ready; sleep 600 & wait")
    p = subprocess.Popen(
        [sys.executable, str(REPO / "scripts" / "landlock_exec.py"),
         "--rw", str(tmp_path), "--rw", "/dev/null", "--ro", "/",
         "--", "bash", "-c", script],
        start_new_session=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE)
    assert p.stdout.readline() == b"ready\n"
    os.killpg(p.pid, signal.SIGINT)
    try:
        rc = p.wait(HANG_SEC)
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
    assert out.read_text() == "report\n"
    assert rc == 3, p.stderr.read()[-400:] if p.stderr else rc
