"""Every test starts from the process state a run starts from (#1361, #1450).

The `leerie` module is session-scoped, so whatever one test leaves in it --
a memo, a registry, a latch, a stub bound over a function -- or in
`os.environ` is the next test's world. `tests/conftest.py` reads the start
state off the module (`fresh_module_state`) and the environment
(`fresh_environ`) and puts both back before every test
(`pytest_runtest_setup`), with no list of names to leave one out -- every
module that outlives a test, the session's, a file's own copy, one a
fixture holds for a file and the one importing `leerie` by name leaves in
`sys.modules` alike; what such a module registered to do at exit runs at the end of the test that
made it (`pytest_runtest_teardown`), so emptying the registries those duties
read leaves nothing behind.

The unit cases leave each kind of leftover behind and put the module back by
hand. The last case runs two tests in a pytest of their own, in order, so
the hook itself stands between them: the first leaves the stub
#1450's leaker left (`_stub_measure_axes` over `_measure_axes`) and more,
the second runs the forbidden suite's scoped replacement that measured
nothing on main.

A test ends as its process does in one thing more (#1540): every thread it
started has left the code of those modules, or the test fails naming it. A
thread still running there writes their state after the next test's start
has put it back: a CPU ledger's last step, one poll after its test released
its claim, cached the cgroup quota as None into the next test, whose first
read of its own stubbed quota then returned the cached None. The services
the process keeps for its life stop at its exit, so their threads end with
the test too. The inner pair leaves both behind as well."""
from __future__ import annotations

import ast
import asyncio
import fcntl
import importlib.util
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests import conftest
from tests.conftest import (fresh_environ, fresh_module_state,
                            threads_in_module_code, threads_left_running)
from tests.model_time import HANG_SEC, until

INNER = "LEERIE_TEST_MODULE_STATE_INNER"
# Where the first inner test notes the private temp directory it made.
INNER_NOTE = "LEERIE_TEST_MODULE_STATE_NOTE"
inner_only = pytest.mark.skipif(
    not os.environ.get(INNER),
    reason="run by test_the_next_test_starts_from_the_runs_start_state")
LEERIE_PY = Path(__file__).resolve().parent.parent / "orchestrator" / "leerie.py"


def _own_copy(name: str):
    """A leerie module loaded from its path, as a test file loads its own."""
    spec = importlib.util.spec_from_file_location(name, LEERIE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# A copy this file holds from its import, as some files hold one, and the
# module `from leerie import ...` off `orchestrator/` leaves in
# `sys.modules` for every file that imports so, held by no file's name:
# only for the inner pair, which is the only reader.
FILE_COPY = None
if os.environ.get(INNER):
    FILE_COPY = _own_copy("leerie_file_copy")
    sys.path.insert(0, str(LEERIE_PY.parent))
    from leerie import _DISCOVERED_BLTS  # noqa: E402,F401


@pytest.fixture(scope="module")
def module_copy():
    """A copy a fixture loads once for the whole file."""
    return _own_copy("leerie_module_copy")


def test_a_container_filled_in_place_is_emptied_in_place(leerie):
    blts, pids = leerie._DISCOVERED_BLTS, leerie._REAPABLE_PIDS
    blts["app"] = {"test": "make check"}
    pids.add(8)
    fresh_module_state(leerie)
    assert leerie._DISCOVERED_BLTS == {} and leerie._REAPABLE_PIDS == set()
    # In place: whatever else holds the container sees the same contents.
    assert leerie._DISCOVERED_BLTS is blts and leerie._REAPABLE_PIDS is pids


def test_a_table_import_filled_gets_its_contents_back(leerie):
    schema = leerie.SCHEMAS["classifier"]
    leerie.SCHEMAS["classifier"] = {"type": "null"}
    leerie.SCHEMAS["leftover"] = {}
    fresh_module_state(leerie)
    assert "leftover" not in leerie.SCHEMAS
    assert leerie.SCHEMAS["classifier"] == schema


def test_a_name_rebound_is_bound_to_imports_value_again(leerie):
    real = leerie._measure_axes
    leerie._scoped_degrade_warned = True
    leerie._measure_axes = lambda *a, **k: {}
    fresh_module_state(leerie)
    assert leerie._scoped_degrade_warned is False
    assert leerie._measure_axes is real


def test_a_name_added_is_gone(leerie):
    leerie.LEFT_BY_A_TEST = 1
    fresh_module_state(leerie)
    assert not hasattr(leerie, "LEFT_BY_A_TEST")


def test_an_own_class_instance_gets_its_start_attributes_back(leerie):
    clock = leerie._WORKER_ROOT_CLOCK
    clock.start()
    clock.stop()
    assert clock.seconds() > 0
    fresh_module_state(leerie)
    assert leerie._WORKER_ROOT_CLOCK is clock
    assert clock.seconds() == 0.0


def test_a_functools_cache_is_emptied(leerie):
    leerie._landlock()
    assert leerie._landlock.cache_info().currsize == 1
    fresh_module_state(leerie)
    assert leerie._landlock.cache_info().currsize == 0


def test_the_start_state_leaves_no_kept_descriptor_open(leerie, tmp_path,
                                                        monkeypatch):
    """Putting the tables back forgets what the process kept open in them,
    and forgetting closes it, as the process's exit would: a worker that
    ran many tests ran out of descriptors when it did not (#1450's revert,
    DESIGN §6 *A descriptor the process keeps is owned by what records
    it*)."""
    slots = tmp_path / "build-slots"
    slots.mkdir()
    ledger = tmp_path / "cpu-ledger"
    monkeypatch.setattr(leerie, "_CPU_LEDGER_DIR", ledger)
    assert leerie._take_legacy_fence(slots) is True
    leerie._drop_legacy_fence(slots)
    leerie._cpu_register_run()

    def open_under(d: Path) -> int:
        root = str(d.resolve()) + os.sep
        n = 0
        for fd in os.listdir("/proc/self/fd"):
            try:
                n += os.readlink(f"/proc/self/fd/{fd}").startswith(root)
            except OSError:
                pass
        return n

    assert (open_under(slots), open_under(ledger)) == (
        leerie._LEGACY_SLOT_FENCE, 1)
    fresh_module_state(leerie)
    assert (open_under(slots), open_under(ledger)) == (0, 0)


def test_the_environment_is_the_first_tests(monkeypatch):
    fresh_environ()                    # the session's, already recorded
    before = dict(os.environ)
    os.environ["LEFT_BY_A_TEST"] = "1"
    os.environ["PATH"] = "/nowhere"
    try:
        fresh_environ()
        assert "LEFT_BY_A_TEST" not in os.environ
        assert os.environ["PATH"] == before["PATH"]
    finally:
        os.environ.pop("LEFT_BY_A_TEST", None)
        os.environ["PATH"] = before["PATH"]


def test_a_tests_own_monkeypatch_undoes_to_the_start(leerie):
    fresh_module_state(leerie)
    start = leerie._REAPABLE_PIDS
    mp = pytest.MonkeyPatch()
    mp.setattr(leerie, "_REAPABLE_PIDS", {1761})
    mp.undo()
    assert leerie._REAPABLE_PIDS is start


def _globals_functions_write() -> set[str]:
    """Every name some function of leerie.py declares `global`: what a run
    fills or latches at module level as it goes -- a memo, a TTL cache, a
    once-logged flag, a lazily made service -- read off the source, so a
    new one is in it the day it is written."""
    tree = ast.parse(LEERIE_PY.read_text())
    return {n for node in ast.walk(tree) if isinstance(node, ast.Global)
            for n in node.names}


def test_every_global_a_function_writes_is_put_back(leerie):
    """#1540's `_CPU_QUOTA` and `_CPU_QUOTA_LOGGED`, and every global of
    their shape, each filled as a run would fill it: the next start binds
    each to what import bound it to, or unbinds one import never bound."""
    written = _globals_functions_write()
    assert {"_CPU_QUOTA", "_CPU_QUOTA_LOGGED", "_CPU_SERVER",
            "_EGRESS"} <= written
    _m, at_import, _held = conftest._module_start(leerie)
    filled = object()
    for name in written:
        setattr(leerie, name, filled)
    fresh_module_state(leerie)
    wrong = sorted(n for n in written
                   if (getattr(leerie, n) is not at_import[n]
                       if n in at_import else hasattr(leerie, n)))
    assert wrong == []
    assert leerie._CPU_QUOTA is None and leerie._CPU_QUOTA_LOGGED is False


def test_a_thread_in_leerie_code_is_named_until_it_leaves_it(leerie,
                                                             tmp_path):
    """A thread leerie started, still in leerie's code, is named with
    where it is, and is no longer once it has left; a thread of other code
    the test started is never named."""
    before = {t.ident for t in threading.enumerate()}
    lock = tmp_path / "lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    other = threading.Event()
    idle = threading.Thread(target=other.wait, name="not-leerie")
    idle.start()
    ended = leerie._flock_end(lock)
    left = until(lambda: threads_in_module_code(before))
    assert [w.split(":")[0] for w in left] == ["leerie-flock-end"]
    assert "lock_shared (leerie.py:" in left[0], left
    os.close(fd)                       # the lock ends: the thread leaves
    ended.result(HANG_SEC)
    assert threads_left_running(before) == []
    assert idle.is_alive()
    other.set()
    idle.join(HANG_SEC)


@pytest.mark.parametrize("starter,thread", [
    ("_cpu_claim_server", "thread"), ("_egress_server", "_thread")])
def test_a_service_ends_with_its_process(leerie, starter, thread):
    """The process is a service's block: the start hands the process's
    exit its stop (the duty a test's end runs), which ends its thread and
    its listener, and a second stop -- the test's own, then the exit's --
    does nothing."""
    srv = getattr(leerie, starter)()
    duties = [(fn, a, k) for fn, a, k in conftest._EXIT_DUTIES.values()
              if getattr(fn, "__self__", None) is srv]
    assert [fn.__name__ for fn, _a, _k in duties] == ["stop"]
    fn, a, k = duties[0]
    fn(*a, **k)
    assert not getattr(srv, thread).is_alive()
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with pytest.raises((ConnectionRefusedError, FileNotFoundError)):
        c.connect(str(getattr(srv, "path", None) or srv.socket_path))
    c.close()
    fn(*a, **k)


@inner_only
def test_inner_1_leaves_everything_behind(leerie, tmp_path, module_copy):
    from tests.test_run_conformance_phase import _stub_measure_axes
    _stub_measure_axes(leerie, {})     # #1450's leaker, no restore fixture
    leerie._DISCOVERED_BLTS["app"] = {"test": "make check"}
    leerie._scoped_degrade_warned = True
    leerie.LEFT_BY_A_TEST = 1
    os.environ["LEFT_BY_A_TEST"] = "1"
    for copy_ in (FILE_COPY, module_copy, sys.modules["leerie"]):
        copy_._DISCOVERED_BLTS["app"] = {"test": "make check"}
        copy_._measure_axes = lambda *a, **k: {}
        copy_.LEFT_BY_A_TEST = 1
    # A registry a duty leerie registered for its process's exit reads: the
    # duty runs at this test's end, before the next test's start empties it.
    made = leerie._private_tmp(tmp_path / "measure")
    Path(os.environ[INNER_NOTE]).write_text(str(made))
    # #1540: a CPU claim that waits, released at the test's end, as a
    # command's claim is; its ledger's thread takes one more step a poll
    # later -- two seconds here, past the next test's start -- reading the
    # cgroup quota. And the two services a run keeps for its life.
    leerie._CPU_LEDGER_DIR = tmp_path / "ledger"
    leerie._CPU_POLL_SEC = 2.0
    leerie._cpu_budget_figure = lambda d, quota, **k: {}   # nothing granted
    claim = leerie._cpu_claim_start("left-waiting", None)
    until(lambda: claim.record is not None)
    leerie._cpu_claim_server()
    leerie._egress_server()
    leerie._cpu_release(claim)


@inner_only
def test_inner_2_starts_from_the_runs_start_state(leerie, tmp_path,
                                                 monkeypatch, module_copy):
    assert leerie._DISCOVERED_BLTS == {}
    assert leerie._scoped_degrade_warned is False
    assert not hasattr(leerie, "LEFT_BY_A_TEST")
    assert "LEFT_BY_A_TEST" not in os.environ
    made = Path(Path(os.environ[INNER_NOTE]).read_text())
    assert made.parent == leerie.PRIVATE_TMP_ROOT and not made.exists()
    assert leerie._PRIVATE_TMPS == {}
    # A copy the file holds, one a fixture holds for the file, and the one
    # imported by name, too.
    for copy_ in (FILE_COPY, module_copy, sys.modules["leerie"]):
        assert copy_._DISCOVERED_BLTS == {}
        assert copy_._measure_axes.__name__ == "_measure_axes"
        assert not hasattr(copy_, "LEFT_BY_A_TEST")
    # #1540, as CI ran it: nothing the first test started still runs, so
    # nothing has cached a quota since this test's start, and the quota read
    # is this test's own.
    assert sorted(t.name for t in threading.enumerate()
                  if t.name.startswith("leerie-")) == []
    assert leerie._CPU_QUOTA is None
    monkeypatch.setattr(leerie, "_cgroup_request", lambda verb: "OK 2500")
    assert leerie._cgroup_cpu_quota() == 2.5
    # #1450's test, as CI ran it after the leaker: the forbidden suite's
    # scoped replacement measures the coupled tests.
    from tests.test_forbidden_commands import SUITE, _measure_st, _stub_measure
    from tests.test_tree_scanning_guard_coupling import GUARD, _repo
    root, base, _h = _repo(tmp_path, "src/lib/http.ts")
    ran = _stub_measure(leerie, monkeypatch)
    st = _measure_st(leerie, root, base, {"process_constraints": {
        "entries": SUITE}})
    res = asyncio.run(leerie._measure_axes(
        str(root), {"tests": "pnpm run test"}, st,
        dict(leerie.DEFAULT_CAPS), log_path=tmp_path / "l.log",
        verbosity="quiet", memo=False))
    assert len(ran) == 1 and GUARD in ran[0].split()
    assert res["tests"]["scoped_replacement"]["files"] == [
        GUARD, "src/scraper/request-step.test.ts"]


def test_the_next_test_starts_from_the_runs_start_state(tmp_path):
    """The two inner tests in one pytest, in order, with no xdist: the
    second sees nothing the first left, and what the first made for its
    process's exit to remove is gone."""
    here = Path(__file__)
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:xdist",
         "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'bt'}",
         f"{here}::test_inner_1_leaves_everything_behind",
         f"{here}::test_inner_2_starts_from_the_runs_start_state"],
        cwd=here.parent.parent, env={**os.environ, INNER: "1",
                                         INNER_NOTE: str(tmp_path / "note")},
        capture_output=True, text=True, timeout=HANG_SEC)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "2 passed" in r.stdout.splitlines()[-1], r.stdout[-1000:]
