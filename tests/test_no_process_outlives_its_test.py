"""No process a test starts outlives the test, however the test ended
(`tests/conftest.py::_no_process_outlives_its_test`).

A run killed mid-test left the launcher's relay pipeline (`bash -c` over
`_log.sh`, its `bash` subshells, `terminal-text.py`) reparented to init for
hours. A per-test timeout makes that the normal way a hung test ends:
pytest-timeout's signal method raises inside the test, and
`subprocess.run` kills only its direct child. These tests time a test out
for real and look for what it started — a grandchild in the test's own
session and one in a session of its own (`setsid`, which a process-group
kill would miss).
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.conftest import _POPEN_ENV_POS, HAS_JQ, _popen_init
from tests.handshake import published
from tests.model_time import HANG_SEC
from tests.process_marker import (TEST_PROCESS_ENV, kill_marked,
                                  processes_marked)

REPO_ROOT = Path(__file__).resolve().parent.parent

# The guarantee is CI's (Linux): the fixture finds a process through
# /proc/<pid>/environ, and `setsid` -- the session the proof turns on -- is
# not in base macOS, so SPAWN's absolute paths do not exist there. Skipping
# beats substituting the host's paths, which would drop the setsid arm and
# leave a weaker test wearing this one's name.
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="needs /proc and setsid: the Linux guarantee this fixture backs",
)

# Absolute paths only: nothing here resolves a program on PATH.
# Each spawned process's pid is published whole to a file of its own,
# `<pids>.0` and `<pids>.1` (`tests/handshake.py`): the tests wait for them.
SPAWN = ("/usr/bin/sleep 300 & echo $! > {pids}.0.tmp; "
         "/usr/bin/mv -f {pids}.0.tmp {pids}.0; "
         "/usr/bin/setsid /usr/bin/sleep 300 & echo $! > {pids}.1.tmp; "
         "/usr/bin/mv -f {pids}.1.tmp {pids}.1; wait")


def _alive(pid: int) -> bool:
    """Running and not a zombie (an orphan's zombie waits on its reaper)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            st = f.read()
    except OSError:
        return False
    return st[st.rindex(b")") + 2:st.rindex(b")") + 3] != b"Z"


def _gone(pids: list[int], within: float = HANG_SEC) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        if not any(_alive(p) for p in pids):
            return True
        time.sleep(0.05)
    return False


def _pids(path: Path) -> list[int]:
    return [int(published(Path(f"{path}.{i}"))) for i in range(2)]


def _marked(pids: list[int], marker: str, within: float = HANG_SEC) -> list[int]:
    """`processes_marked(marker)` once it can see every pid in `pids`.

    A spawn is asynchronous in a way `_pids` and `_alive` do not cover, and
    asserting on one scan made this test flaky on CI rather than wrong:
    `echo $!` reports the pid when `fork` returns, and `/proc/<pid>/stat`
    exists from that moment, but `/proc/<pid>/environ` carries the marker
    only once `exec` has installed the new environment. Scanning in between
    sees a live, markerless process and the set comparison fails -- `assert
    {218511, 218512} <= {218511}`, test (3.12) of run 42238184378, while
    (3.10) and (3.11) of the same commit passed. Measured in an ubuntu:24.04
    CI-parity container: 94 of 400 spawns (~24%) had at least one pid whose
    environ was not yet readable at the instant the pidfile held both, and
    the failure reproduces on a pristine main (1 in 12 runs of this test),
    so it predates the change that surfaced it.

    Polling is the fix rather than a sleep: it keeps the assertion exactly
    as strong -- both pids must be found through their environment, which is
    the property this test exists for -- and returns as soon as that is
    true. The window is microseconds in practice; the generous bound only
    has to beat a loaded CI host.
    """
    end = time.monotonic() + within
    wanted = set(pids)
    while True:
        found = processes_marked(marker)
        if wanted <= set(found):
            return found
        if time.monotonic() >= end:
            return found
        time.sleep(0.02)


def test_kill_marked_finds_a_process_by_its_environment(tmp_path):
    """Neither parent, group nor session is the handle: the setsid child
    is in none of the test's, and both outlive the shell that started
    them."""
    marker = uuid.uuid4().hex
    pidfile = tmp_path / "pids"
    env = {**os.environ, TEST_PROCESS_ENV: marker}
    subprocess.run(["/bin/bash", "-c",
                    SPAWN.format(pids=pidfile).replace("; wait", "")],
                   env=env, check=True)
    pids = _pids(pidfile)
    assert all(_alive(p) for p in pids)
    assert set(pids) <= set(_marked(pids, marker))
    killed = kill_marked(marker)
    assert set(pids) <= set(killed)
    assert _gone(pids)
    assert processes_marked(marker) == []


INNER_CONFTEST = """\
{import_line}
"""

INNER_TEST = """\
import subprocess


def test_hangs():
    subprocess.run(["/bin/bash", "-c", {spawn!r}], timeout=120)
"""


def _run_inner(tmp_path: Path, *, with_fixture: bool) -> list[int]:
    d = tmp_path / ("with" if with_fixture else "without")
    d.mkdir()
    pidfile = d / "pids"
    (d / "conftest.py").write_text(INNER_CONFTEST.format(
        import_line=("from tests.conftest import "
                     "_no_process_outlives_its_test  # noqa: F401"
                     if with_fixture else "")))
    (d / "test_inner.py").write_text(
        INNER_TEST.format(spawn=SPAWN.format(pids=pidfile)))
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(
               [str(REPO_ROOT), *filter(None, [os.environ.get("PYTHONPATH")])])}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "no:xdist", "--timeout=3", "-o", "addopts=",
         "--rootdir", str(d), str(d / "test_inner.py")],
        cwd=d, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Timeout" in r.stdout, r.stdout
    return _pids(pidfile)


@pytest.mark.skipif(importlib.util.find_spec("pytest_timeout") is None,
                    reason="pytest-timeout is not installed here")
def test_a_test_that_times_out_leaves_no_process(tmp_path):
    pids = _run_inner(tmp_path, with_fixture=True)
    assert _gone(pids), [p for p in pids if _alive(p)]


@pytest.mark.skipif(importlib.util.find_spec("pytest_timeout") is None,
                    reason="pytest-timeout is not installed here")
def test_without_the_fixture_the_timed_out_test_leaves_both(tmp_path):
    """Anti-vacuity: the same timed-out test, without the fixture, leaves
    both grandchildren running (killed here, by the outer test's own
    fixture at the latest — they carry its marker)."""
    pids = _run_inner(tmp_path, with_fixture=False)
    try:
        assert all(_alive(p) for p in pids)
    finally:
        for p in pids:
            with contextlib.suppress(OSError):
                os.kill(p, 9)


# --- a child given an environment of its own (an explicit `env`) ------------

def test_an_explicit_env_still_carries_the_marker():
    """A `Popen` handed its own `env` -- by keyword, by position, or as
    bytes -- starts a child that carries this test's marker, and the
    caller's mapping is left as it was. Falsified: the `Popen.__init__`
    wrapper dropped from the fixture (the child prints an empty line)."""
    marker = os.environ[TEST_PROCESS_ENV]
    argv = ["/bin/bash", "-c", 'printf %s "$' + TEST_PROCESS_ENV + '"']
    env = {"PATH": "/usr/bin:/bin"}
    assert subprocess.run(argv, env=env, capture_output=True,
                          text=True).stdout == marker
    assert subprocess.check_output(
        argv, env={b"PATH": b"/usr/bin:/bin"}) == marker.encode()
    p = subprocess.Popen(argv, -1, None, None, subprocess.PIPE, None, None,
                         True, False, None, env)
    assert p.communicate()[0] == marker.encode()
    assert env == {"PATH": "/usr/bin:/bin"}


def test_env_is_where_the_wrapper_reads_it():
    """The wrapper finds a positional `env` by index; pin that index to
    Popen's own signature on this Python."""
    import inspect
    names = list(inspect.signature(_popen_init).parameters)
    assert names[_POPEN_ENV_POS + 1] == "env", names


# The shape `test_buildkit_isolation.py` leaked (issue 20): a harness started
# with a fresh environment and a session of its own, whose build runs in a
# group of its own blocked on a FIFO nobody writes once the test has failed.
# The reader writes its own pid once it runs in its new session (second
# line), not `$!` at fork: killed between the fork and `setsid()`, it would
# still be in the test's group, die with it, and pass both tests below for
# the wrong reason (CI, py3.10: the anti-vacuity test found it dead).
FIFO_SPAWN = ("/usr/bin/sleep 300 & echo $! > {pids}.0.tmp; "
              "/usr/bin/mv -f {pids}.0.tmp {pids}.0; "
              "/usr/bin/setsid /bin/bash -c "
              "'echo $$ > \"$0.1.tmp\"; /usr/bin/mv -f \"$0.1.tmp\" \"$0.1\"; "
              "read -r _ < \"$FIFO\"' {pids} & wait")

INNER_FAILING_TEST = """\
import os
import subprocess
import time


def test_fails_mid_build(tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    p = subprocess.Popen(["/bin/bash", "-c", {spawn!r}],
                         start_new_session=True,
                         env={{"PATH": "/usr/bin:/bin", "FIFO": str(fifo)}})
    try:
        end = time.monotonic() + 10
        while time.monotonic() < end and not all(
                os.path.exists({pids!r} + f".{{i}}") for i in range(2)):
            time.sleep(0.05)
        assert False, "a failing assertion mid-build"
    finally:
        os.killpg(p.pid, 9)
        p.wait(timeout=10)
"""


def _run_inner_failing(tmp_path: Path, *, with_fixture: bool) -> list[int]:
    d = tmp_path / ("with" if with_fixture else "without")
    d.mkdir()
    pidfile = d / "pids"
    (d / "conftest.py").write_text(INNER_CONFTEST.format(
        import_line=("from tests.conftest import "
                     "_no_process_outlives_its_test  # noqa: F401"
                     if with_fixture else "")))
    (d / "test_inner.py").write_text(INNER_FAILING_TEST.format(
        spawn=FIFO_SPAWN.format(pids=pidfile), pids=str(pidfile)))
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(
               [str(REPO_ROOT), *filter(None, [os.environ.get("PYTHONPATH")])])}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "no:xdist", "-o", "addopts=",
         "--rootdir", str(d), str(d / "test_inner.py")],
        cwd=d, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "a failing assertion mid-build" in r.stdout, r.stdout
    return _pids(pidfile)


def test_a_failed_test_with_a_fresh_env_leaves_no_process(tmp_path):
    """The FIFO reader in a session of its own, started with an environment
    the test wrote itself, is gone once the failed test is torn down.
    Falsified: the `Popen.__init__` wrapper dropped from the fixture (the
    reader stays, blocked on the FIFO, reparented to init)."""
    pids = _run_inner_failing(tmp_path, with_fixture=True)
    try:
        assert _gone(pids), [p for p in pids if _alive(p)]
    finally:
        for p in pids:
            with contextlib.suppress(OSError):
                os.kill(p, 9)


def test_without_the_fixture_the_fifo_reader_stays(tmp_path):
    """Anti-vacuity: without the fixture the same failed test leaves the
    FIFO reader running (killed here: it carries no marker of ours)."""
    pids = _run_inner_failing(tmp_path, with_fixture=False)
    try:
        assert _alive(pids[1])
    finally:
        for p in pids:
            with contextlib.suppress(OSError):
                os.kill(p, 9)


# --- a pytest that ends without its teardown (#1451) ------------------------
#
# A guard pass's `timeout 1800` signalled its process group, ending the xdist
# workers before any teardown ran; the launch world's processes, in a session
# of their own, carried on for 3.5 days. The inner test here starts that
# same tree -- the real launcher on the stub shim that never answers, as
# `test_launcher_waits_on_run_end.py::test_a_run_that_has_not_ended_is_waited_on`
# does -- in a fixture, publishes its marker, the processes that carry it, and
# its anchors, and then waits on the launcher for good.
#
# The anchors are the processes the fixture holds by handle that cannot end
# on their own: the launcher (waiting on a run end that never comes) and the
# shim (`STUB_SHIM_HANG=1`, the init's parent). A survivor check names them;
# it never counts survivors against the processes there at publish time,
# which include ones that end by themselves -- the launcher's poll `sleep`s
# come and go, and a count of 12 at publish left 11 on CI (#1474). The
# fixture adds one such process of its own, so every run has one that ends
# between the publish and the scan. Its function alone is timed
# (`timeout_func_only`), so the tree is up before any timeout fires, however
# slow the host.

INNER_SESSION_CONFTEST = """\
from tests.conftest import _no_process_outlives_its_test  # noqa: F401
{session_line}
"""

INNER_LAUNCH_TEST = """\
import json
import os
import subprocess

import pytest

from tests.handshake import publish
from tests.model_time import until
from tests.process_marker import TEST_PROCESS_ENV, processes_marked
from tests.test_launcher_waits_on_run_end import (_init_pid, _shim_env,
                                                  _start, _world)


def _ppid(pid):
    with open(f"/proc/{{pid}}/stat") as f:
        st = f.read()
    return int(st[st.rindex(")") + 2:].split()[1])


@pytest.fixture
def launched(tmp_path):
    w, run_dir = _world(tmp_path)
    p, _log = _start(w, _shim_env(run_dir, STUB_RUN_SECONDS="300",
                                  STUB_SHIM_HANG="1"))
    init = _init_pid(w)
    marker = os.environ[TEST_PROCESS_ENV]
    # A process of the test's that ends on its own, as the launcher's poll
    # sleeps do, seen by the scan before the tree is published.
    transient = subprocess.Popen(["/usr/bin/sleep", "1"])
    until(lambda: transient.pid in processes_marked(marker))
    publish({ready!r}, json.dumps({{
        "marker": marker, "ready": processes_marked(marker),
        "anchors": [p.pid, _ppid(init)], "transient": transient.pid}}))
    return p


def test_waits_on_the_launcher(launched):
    launched.wait()
"""


def _inner_launch(tmp_path: Path, *, watchdog: bool, end: str) -> dict:
    """Run the inner launch test in a pytest of its own and end it by `end`:
    pytest-timeout's `thread` or `signal` method, or a SIGKILL from here
    once the tree is up. Returns what the inner test published -- its
    `marker`, the processes carrying it when the tree was up (`ready`), its
    `anchors` and its `transient` process -- and, as `left`, which processes
    still carry the marker once that pytest is gone (the HANG_SEC a dying
    tree is given to go)."""
    d = tmp_path / f"{end}-{'watched' if watchdog else 'unwatched'}"
    d.mkdir()
    ready = d / "ready"
    (d / "conftest.py").write_text(INNER_SESSION_CONFTEST.format(
        session_line=("from tests.conftest import "
                      "_no_process_outlives_its_session  # noqa: F401"
                      if watchdog else "")))
    (d / "test_inner.py").write_text(
        INNER_LAUNCH_TEST.format(ready=str(ready)))
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(
               [str(REPO_ROOT), *filter(None, [os.environ.get("PYTHONPATH")])])}
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "-p", "no:xdist", "-o", "addopts=", "--rootdir", str(d),
            "--basetemp", str(d / "bt")]
    if end != "kill":
        argv += ["--timeout=2", f"--timeout-method={end}",
                 "-o", "timeout_func_only=true"]
    p = subprocess.Popen([*argv, str(d / "test_inner.py")], cwd=d, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tree = json.loads(published(ready))
    if end == "kill":
        p.kill()
    out = p.communicate(timeout=HANG_SEC * 2)[0].decode(errors="replace")
    if end != "kill":
        assert "Timeout" in out, out
    end_by = time.monotonic() + HANG_SEC
    while processes_marked(tree["marker"]) and time.monotonic() < end_by:
        time.sleep(0.1)
    return {**tree, "left": processes_marked(tree["marker"])}


ENDS_WITHOUT_TEARDOWN = ["thread", "kill"]


# The launch pushes by default, and the launcher refuses one without jq.
NEEDS_JQ = pytest.mark.skipif(not HAS_JQ, reason="the launcher refuses a "
                              "pushing launch on a host without jq")


@NEEDS_JQ
@pytest.mark.skipif(importlib.util.find_spec("pytest_timeout") is None,
                    reason="pytest-timeout is not installed here")
@pytest.mark.parametrize("end", [*ENDS_WITHOUT_TEARDOWN, "signal"])
def test_a_pytest_that_ends_however_leaves_no_launch_process(tmp_path, end):
    """The launch tree (launcher, stub `nerdctl run`, `tail -f` of the run
    log, lock holder, shim) is gone once its pytest is, whether that pytest
    ran the test's teardown (`signal`) or ended without it (`thread`:
    `os._exit`; `kill`: SIGKILL). Falsified for `thread` and `kill`: the
    watchdog's start dropped from `_no_process_outlives_its_session`."""
    tree = _inner_launch(tmp_path, watchdog=True, end=end)
    # Substance: the tree was there to leave -- the launcher, its relay and
    # lock holder, the stub client and the shim and its init all carried the
    # inner test's marker, the anchors among them.
    ready = set(tree["ready"]) - {tree["transient"]}
    assert set(tree["anchors"]) <= ready and len(ready) >= 6, tree
    assert tree["left"] == [], tree


@NEEDS_JQ
@pytest.mark.skipif(importlib.util.find_spec("pytest_timeout") is None,
                    reason="pytest-timeout is not installed here")
@pytest.mark.parametrize("end", ENDS_WITHOUT_TEARDOWN)
def test_without_the_watchdog_a_pytest_ended_so_leaves_the_tree(tmp_path,
                                                                 end):
    """Anti-vacuity: the same ends, without the session's watchdog, leave
    the launch tree running (killed here, through the marker it carries).
    Its anchors -- the processes that cannot end on their own -- are what
    must be left, named, not a count of every process there at publish
    time: the transient one is gone by then, and so is any poll `sleep` of
    the launcher's (#1474). A tree gone here, with no watchdog, went for
    some other reason: no anchor is left, and this fails."""
    tree = _inner_launch(tmp_path, watchdog=False, end=end)
    try:
        assert set(tree["anchors"]) <= set(tree["ready"]), tree
        assert set(tree["anchors"]) <= set(tree["left"]), tree
        # The case that made the count flaky ran: a process of the test's
        # that ended on its own between the publish and the scan.
        assert tree["transient"] in tree["ready"], tree
        assert tree["transient"] not in tree["left"], tree
    finally:
        kill_marked(tree["marker"])


def test_a_marker_finds_what_lies_beneath_it_and_nothing_beside_it(tmp_path):
    """`<m>` finds `<m>` and `<m>.<part>`, never `<m>x`: a scan for a test's
    marker reaches a launch world's, and a test whose marker another's
    begins with is not swept with it."""
    base = uuid.uuid4().hex
    procs = {}
    for value in (base, f"{base}.part", f"{base}x"):
        procs[value] = subprocess.Popen(
            ["/usr/bin/sleep", "300"],
            env={"PATH": "/usr/bin:/bin", TEST_PROCESS_ENV: value})
    try:
        pids = {v: p.pid for v, p in procs.items()}
        found = set(_marked([pids[base], pids[f"{base}.part"]], base))
        assert found == {pids[base], pids[f"{base}.part"]}
        assert set(processes_marked(f"{base}.part")) == {pids[f"{base}.part"]}
    finally:
        for p in procs.values():
            p.kill()
            p.wait()
