"""Shared pytest fixtures for the leerie test suite.

leerie.py is a single script (no package), so we load it once as a
module via importlib and expose it to every test via the `leerie`
fixture.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import atexit
import collections
import contextlib
import copy
import ctypes
import importlib.util
import json
import os
import types
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
import zlib
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest

from tests.model_time import HANG_SEC, ModelTime
from tests.process_marker import (TEST_PROCESS_ENV, kill_marked,
                                  processes_marked)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _take_the_git_environment() -> None:
    """Give the session's git the environment scripts/git-caller-env.sh
    gives leerie's. A session git started (`git bisect run`, a hook)
    otherwise runs every test's git in that git's repository (DESIGN §6
    *Never the caller's either*, #1269: it set `core.bare` in the
    developer's checkout), and a test that measures a repository it just
    committed to finds git's maintenance still writing it (*Done when it
    returns*, #1290). The file itself is run, so there is one list."""
    kept = json.loads(subprocess.run(
        ["/bin/sh", "-c", '. "$0" && exec "$1" -I -c '
         "'import json, os; print(json.dumps(dict(os.environ)))'",
         str(REPO_ROOT / "scripts" / "git-caller-env.sh"), sys.executable],
        check=True, capture_output=True, text=True).stdout)
    for name in [n for n in os.environ
                 if n.startswith("GIT_") and n not in kept]:
        del os.environ[name]
    os.environ.update({n: v for n, v in kept.items()
                       if n.startswith("GIT_CONFIG_")})


_take_the_git_environment()
os.environ.setdefault("LEERIE_REPO_ALIAS", "app")
os.environ.setdefault("LEERIE_REPO_ALIASES", os.environ["LEERIE_REPO_ALIAS"])
from _pytest import outcomes as _pytest_outcomes

from tests.repo_guards import is_repo_guard

# The launcher's logging and terminal-filter helpers (`remote_log`,
# `_terminal_relay`, `_terminal_safe`), sourced by a harness that runs an
# extracted launcher block: the block prints text a repository or a machine
# chose through the real filter (DESIGN §6 *No text leerie did not write
# reaches the operator's terminal as a control sequence*). A harness that
# stubs `remote_log` defines its stub after this line.
LOG_SH_SOURCE = f'. "{REPO_ROOT}/scripts/remote/_log.sh"\n'
# The launcher sources scripts/dockerfile-frontend.sh near its top
# (LEERIE_DOCKERFILE_FRONTEND, ensure_frontend_in_worker_ns, LEERIE_IMAGE_NS);
# a harness that runs an extracted block holding a build sources it the same
# way.
FRONTEND_SH_SOURCE = f'. "{REPO_ROOT}/scripts/dockerfile-frontend.sh"\n'
# And scripts/leerie-source.sh (LEERIE_SOURCE_PATHS, _snapshot_leerie_code,
# leerie_image_label); a harness's stub of one is defined after this line.
SOURCE_SH_SOURCE = f'. "{REPO_ROOT}/scripts/leerie-source.sh"\n'
# A bash `buildctl` stub for a harness that runs a repository build, defined
# after FRONTEND_SH_SOURCE: leerie_buildkit_resolve asks BuildKit which
# containerd namespaces its workers read (DESIGN §6 *No build consumes what
# another build left in BuildKit*), and a test must not ask the host's daemon
# (CI has none). One daemon, one containerd worker reading
# `$STUB_WORKER_NS` (default `default`, the standard rootless setup's);
# `$STUB_BUILDCTL_RC` non-zero makes no daemon answer; with `$BUILDCTL_LOG`
# set each call's arguments are appended to it. Builtins only.
BUILDCTL_STUB = r"""
buildctl() {
  [ -z "${BUILDCTL_LOG:-}" ] || printf '%s\n' "$*" >> "$BUILDCTL_LOG"
  [ "${STUB_BUILDCTL_RC:-0}" = 0 ] || return "$STUB_BUILDCTL_RC"
  printf '[{"id":"w0","labels":{"org.mobyproject.buildkit.worker.containerd.namespace":"%s"}}]\n' \
    "${STUB_WORKER_NS:-default}"
}
"""

# No test reaches the user's real `~/.leerie` (or anything else under their
# home). The launcher resolves its state dir to `$HOME/.leerie/<repo>` and
# makes `logs/` there before any verb, so a test that ran it without
# `LEERIE_STATE_DIR` wrote into the user's run state (`test_re_seed`,
# `test_version_flag`: `~/.leerie/_self/logs`, `.owner`). The session gets
# its own HOME before any test module is imported, with the git identity CI
# sets globally (.github/workflows/test.yml); `REAL_HOME` is the user's, for
# a test that must read a cache there on purpose.
# The XDG base directories go with it: code under test derives its places
# from `${XDG_CACHE_HOME:-$HOME/.cache}` (leerie's private ssh-agent, the
# Fly image cache), so an inherited `XDG_CACHE_HOME` would put them back in
# the user's home, beyond the session's cleanup and its agent guard.
# Idempotent: a second import of this module (under another name) keeps the
# first one's HOME and its record of the user's.
XDG_BASE_DIRS = {"XDG_CACHE_HOME": ".cache", "XDG_CONFIG_HOME": ".config",
                 "XDG_DATA_HOME": ".local/share",
                 "XDG_STATE_HOME": ".local/state"}
if os.environ.get("PYTEST_LEERIE_TEST_HOME") and \
        os.environ.get("PYTEST_LEERIE_TEST_HOME") == os.environ.get("HOME"):
    REAL_HOME = os.environ.get("PYTEST_LEERIE_REAL_HOME", "")
else:
    REAL_HOME = os.environ.get("HOME", "")
    _TEST_HOME = Path(tempfile.mkdtemp(prefix="leerie-test-home-"))
    # Maintenance off here too: git drops the environment's settings when it
    # enters another repository, so the one a test pushes to, on this host,
    # reads only its files.
    (_TEST_HOME / ".gitconfig").write_text(
        "[user]\n\temail = ci@leerie.invalid\n\tname = Leerie CI\n"
        "[maintenance]\n\tauto = false\n")
    os.environ["HOME"] = str(_TEST_HOME)
    for _var, _rel in XDG_BASE_DIRS.items():
        # The user's own value, so a test can be checked against it.
        os.environ[f"PYTEST_LEERIE_REAL_{_var}"] = os.environ.get(_var, "")
        os.environ[_var] = str(_TEST_HOME / _rel)
    os.environ["PYTEST_LEERIE_TEST_HOME"] = str(_TEST_HOME)
    os.environ["PYTEST_LEERIE_REAL_HOME"] = REAL_HOME
    atexit.register(shutil.rmtree, _TEST_HOME, True)

# No test installs a runtime over the network, and no test prompts. Set for
# every session (not only the `else` branch above: a second import of this
# module under another name must not leave a session un-armed), and
# unconditionally, since no test asserts the prompting or installing arm --
# `grep -rn 'Run it now' tests/` finds only prose.
#
# `require_flyctl` (scripts/remote/lib.sh) auto-installs flyctl when it is
# absent, and `run_bash` leaves the child's stdin at pytest's, which is at
# EOF: `read -r ans` then returns empty and `case "${ans:-Y}"` reads that as
# YES, so the hint arm a reader expects was the installing arm in fact.
# `tests/test_seed_repo_sh.py::test_seed_repo_fails_when_flyctl_missing` pinned
# PATH without flyctl to assert it was missing and thereby ran
# `curl -L https://fly.io/install.sh | sh`, after which flyctl WAS present,
# preflight passed, and `require_fly_ssh` spawned the daemonizing private
# ssh-agent that outlived the session. That test sets these itself; this is
# the same arm for every other test that reaches the same code, since the
# per-test fix does not generalise.
#
# Both knobs, because they are not the same gate (lib.sh:481, :503):
# LEERIE_NO_RUNTIME_INSTALL is install-only, LEERIE_NONINTERACTIVE also
# declines the `flyctl auth login` prompt. A test wanting either arm can still
# override its own subprocess's env; `os.environ.setdefault` is deliberate so
# an operator debugging one locally can export a different value.
#
# Not a PATH stub for `ssh-agent`: `tests/test_require_fly_ssh_isolation.py`
# needs a REAL agent (it gates on `shutil.which("ssh-agent")`), so a
# session-wide no-op first on PATH would silently hollow out the one file
# whose subject this is. Env knobs stop the install that leads to the spawn;
# `_make_stub_ssh_agent` remains the per-test tool for stubbing the spawn.
os.environ.setdefault("LEERIE_NONINTERACTIVE", "1")
os.environ.setdefault("LEERIE_NO_RUNTIME_INSTALL", "1")


def _real_leerie_entries() -> set[str] | None:
    """The names in the user's real `~/.leerie` (read only, never written):
    the state roots of the user's own runs. None when there is no user's
    home to look at."""
    if not REAL_HOME:
        return None
    try:
        return set(os.listdir(Path(REAL_HOME) / ".leerie"))
    except FileNotFoundError:
        return set()
    except OSError:
        return None


# Taken at the first import, before any test runs.
_REAL_LEERIE_AT_START = _real_leerie_entries()


def _beneath(value: str, root: str) -> bool:
    return bool(root) and (
        value == root or value.startswith(root.rstrip("/") + "/"))


def _is_users_place(value: str) -> bool:
    """Whether `value` is the user's real home or beneath it — except the
    system temp directory, which may itself sit beneath the user's home
    (TMPDIR=~/.cache/...): the session HOME and every test's tmp_path are
    made there, and are the session's."""
    return _beneath(value, REAL_HOME) and not _beneath(
        value, os.path.realpath(tempfile.gettempdir())) and not _beneath(
        value, tempfile.gettempdir())


def _session_places_are_the_sessions() -> None:
    """HOME and the XDG base directories are never the user's: a test may
    point one at its own tmp_path (unsetting one is fine too: the code under
    test then falls back beneath the session HOME), never back at the
    user's home or at a value inherited from the user's environment."""
    assert not _is_users_place(os.environ.get("HOME", "")), "HOME"
    for var in XDG_BASE_DIRS:
        value = os.environ.get(var, "")
        if not value:
            continue
        assert not _is_users_place(value), var
        assert value != os.environ.get(f"PYTEST_LEERIE_REAL_{var}"), var


# Every test starts from the process state a run starts from (#1361, #1450).
# The `leerie` module is session-scoped (and a file may hold its own copy, or
# a fixture a copy for a whole module), and leerie keeps what a run fills as
# it goes at module level -- memos, registries, allowlists, latches -- and in
# `os.environ` (`main()` adds its git and corepack settings there). A test
# that leaves any of it behind is the next test's world, and which test that
# is depends on how xdist deals the tests out. So the start state is read off
# the module, never listed: a list of names, a table of them, and a reset
# fixture per file each left the next name out (#1450: a stub one file put on
# `_measure_axes` outlived it, because that file's tests used a stub helper
# without its file's restore fixture, and a later test measured nothing).
_CONTAINERS = (dict, list, set, collections.deque, weakref.WeakKeyDictionary,
               weakref.WeakValueDictionary, weakref.WeakSet)
_WEAK = (weakref.WeakKeyDictionary, weakref.WeakValueDictionary,
         weakref.WeakSet)
# Per module that outlives a test -- the repository's own, imported by name,
# and each a test loaded itself from a path that something longer-lived than
# a test holds: (the module, every name import bound and its value, a deep
# copy of the contents of each container and own-class instance).
_MODULE_STARTS: dict[int, tuple[types.ModuleType, dict[str, object],
                                dict[str, object]]] = {}
# The environment the first test started with, but the variable pytest
# itself sets for each phase of each test.
_RUNNER_OWN_ENV = ("PYTEST_CURRENT_TEST",)
_SESSION_ENV: dict[str, str] | None = None


def _the_repositorys_code(value: object) -> bool:
    """Whether `value` is a module of this repository's own code, outside
    `tests/` (`import leerie` off `orchestrator/` on `sys.path`, `chain`):
    imported by name, it is one module for the whole process."""
    f = getattr(value, "__file__", None) if isinstance(
        value, types.ModuleType) else None
    if not f:
        return False
    p = Path(os.path.realpath(f))
    return p.is_relative_to(REPO_ROOT) and not p.is_relative_to(
        REPO_ROOT / "tests")


def _loaded_by_a_test(value: object) -> bool:
    """Whether `value` is a module a test loaded itself (`exec_module` from
    a path: one no import by name reaches, held as long as what holds it)
    or one of this repository's own (`_the_repositorys_code`)."""
    return (isinstance(value, types.ModuleType)
            and sys.modules.get(value.__name__) is not value
            ) or _the_repositorys_code(value)


def _module_start(mod: types.ModuleType) -> tuple:
    """`mod`'s import state, read once, before any test has run in it: as
    collection ends, for every one imported or held by a test file by then,
    and as a fixture that loads one later hands it over
    (`_ModuleStartReader`)."""
    got = _MODULE_STARTS.get(id(mod))
    if got is None or got[0] is not mod:
        names = {k: v for k, v in vars(mod).items()
                 if not k.startswith("__")}
        held: dict[str, object] = {}
        for k, v in names.items():
            if isinstance(v, _WEAK):
                held[k] = None             # keys and values die with a run
            elif isinstance(v, _CONTAINERS):
                held[k] = copy.deepcopy(v)
            elif (type(v).__module__ == mod.__name__
                  and not isinstance(v, type) and not callable(v)
                  and hasattr(v, "__dict__")):
                held[k] = copy.deepcopy(vars(v))
        got = _MODULE_STARTS[id(mod)] = (mod, names, held)
    return got


def fresh_module_state(mod: types.ModuleType) -> None:
    """Put `mod` back as import left it: a name added since is gone, every
    name is bound to the value import bound it to, a container or an
    instance of the module's own classes whose contents differ gets import's
    contents back in place (whatever else holds it -- a default, a closure,
    another table -- sees them too), and every functools cache is empty.
    Assigned, not monkeypatched: a test's own monkeypatch then undoes to
    this."""
    _m, names, held = _module_start(mod)
    d = vars(mod)
    for k in [k for k in d if not k.startswith("__") and k not in names]:
        del d[k]
    for k, v in names.items():
        d[k] = v
        if k in held:
            start = held[k]
            if isinstance(v, _WEAK):
                v.clear()
            elif isinstance(v, (dict, set)):
                if v != start:
                    v.clear()
                    v.update(copy.deepcopy(start))
            elif isinstance(v, list):
                if v != start:
                    v[:] = copy.deepcopy(start)
            elif isinstance(v, collections.deque):
                if v != start:
                    v.clear()
                    v.extend(copy.deepcopy(start))
            elif vars(v) != start:
                vars(v).clear()
                vars(v).update(copy.deepcopy(start))
        if hasattr(v, "cache_clear") and hasattr(v, "cache_info"):
            v.cache_clear()


def fresh_environ() -> None:
    """Put `os.environ` back to what the first test started with (pytest's
    own per-phase variable aside)."""
    global _SESSION_ENV
    now = {k: v for k, v in os.environ.items() if k not in _RUNNER_OWN_ENV}
    if _SESSION_ENV is None:
        _SESSION_ENV = now
        return
    if now == _SESSION_ENV:
        return
    for k in now.keys() - _SESSION_ENV.keys():
        del os.environ[k]
    os.environ.update(_SESSION_ENV)


# The threads alive as the current test began (`pytest_runtest_setup`), and
# the clock and sleep a wait for the rest reads, bound at import: the wait
# runs once the test's monkeypatches are undone, but a fake clock of its own
# making (`model_time`) must never be what it reads.
_THREADS_AT_START: set[int] = set()
_perf_counter, _sleep = time.perf_counter, time.sleep


def _module_code_frame(thread: threading.Thread) -> str | None:
    """The innermost frame of `thread` that runs code of a module that
    outlives a test (`_MODULE_STARTS`), as `name (file:line)`; else None."""
    owned = [vars(m) for m, _n, _h in _MODULE_STARTS.values()]
    frame = sys._current_frames().get(thread.ident)
    while frame is not None:
        if any(frame.f_globals is g for g in owned):
            code = frame.f_code
            return (f"{code.co_name} "
                    f"({Path(code.co_filename).name}:{frame.f_lineno})")
        frame = frame.f_back
    return None


def threads_in_module_code(before: set[int]) -> list[str]:
    """Every thread not among `before` (idents) that is running code of a
    module that outlives a test, as `thread-name: frame`. A thread of other
    code (an executor's idle worker, the runner's own) is none of them: what
    it runs cannot write the state a test starts from."""
    return [f"{t.name}: {where}" for t in threading.enumerate()
            if t.ident not in before and t.is_alive()
            and (where := _module_code_frame(t)) is not None]


def threads_left_running(before: set[int]) -> list[str]:
    """`threads_in_module_code(before)` once it is empty, or as it stands
    after `HANG_SEC`: a thread a test started is waited for until it has
    left that code, and only one that never does is left."""
    end = _perf_counter() + HANG_SEC
    while (left := threads_in_module_code(before)) and _perf_counter() < end:
        _sleep(0.01)
    return left


class _ModuleStartReader:
    """Reads the import state of every module that outlives a test before
    any test has run in it: as collection ends, the repository's own in
    `sys.modules` and each a test file holds; later, one a fixture loads
    for longer than a test (`leerie`, or a file's own copy for its module)
    as the fixture hands it over, forgotten with the fixture. A plugin, not
    a conftest hook: a conftest's hooks see only the nodes beneath it, and a
    session-scoped fixture's node is the session."""

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        for mod in list(sys.modules.values()):
            if _the_repositorys_code(mod):
                _module_start(mod)
        for held in {id(m): m for m in (getattr(i, "module", None)
                                        for i in session.items)
                     if m is not None}.values():
            for value in list(vars(held).values()):
                if _loaded_by_a_test(value):
                    _module_start(value)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        outcome = yield
        if fixturedef.scope == "function" or outcome.excinfo is not None:
            return                          # a test's own copy dies with it
        mod = outcome.get_result()
        if _loaded_by_a_test(mod):
            _module_start(mod)
            fixturedef.addfinalizer(
                lambda: _MODULE_STARTS.pop(id(mod), None))


# What a module a test loaded registered to do at its process's exit
# (`atexit.register`), keyed so a duty registered again is held once.
_EXIT_DUTIES: dict[tuple, tuple] = {}


def _recording_exit_duties(register: Callable) -> Callable:
    """`atexit.register`, which also holds every duty a module a test
    loaded registers, for the end of the test that made it."""
    def record(fn: Callable, *args: object, **kwargs: object) -> Callable:
        g = getattr(fn, "__globals__", None)
        if any(g is vars(m) for m, _n, _h in _MODULE_STARTS.values()):
            _EXIT_DUTIES[(fn, args, tuple(sorted(kwargs.items())))] = (
                fn, args, kwargs)
        return register(fn, *args, **kwargs)
    return record


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_ModuleStartReader(), "leerie-module-start")
    atexit.register = _recording_exit_duties(atexit.register)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """A test ends as the process it stands for does: after every fixture
    is torn down, what a module a test loaded registered to do at exit
    runs -- the private temp directories its tree made go, the run
    directories it owned are released, the services it started stop --
    before the next test's start empties the registries those duties read
    (`pytest_runtest_setup`). Then every thread the test started has left
    the code of those modules, or the test fails naming it: a thread still
    running there writes their state after the next test's start has put
    it back (#1540: a CPU ledger's last step cached the next test's quota
    as None before that test began)."""
    yield
    duties = list(_EXIT_DUTIES.values())
    _EXIT_DUTIES.clear()
    for fn, args, kwargs in reversed(duties):   # last in, first run: atexit's
        fn(*args, **kwargs)
    left = threads_left_running(_THREADS_AT_START)
    if left:
        pytest.fail("a thread this test started is still running leerie's "
                    f"code past the test, after {HANG_SEC:g} s: "
                    + "; ".join(left), pytrace=False)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """Before every test, ahead of every fixture, so none has patched
    anything yet: the threads already running noted (a thread the test
    starts is waited for at its end, `pytest_runtest_teardown`), and each
    module a test loaded and the environment as a run starts with them
    (`fresh_module_state`, `fresh_environ`). A hook, not
    an autouse fixture: it is the runner's, part of no test's reading."""
    _THREADS_AT_START.clear()
    _THREADS_AT_START.update(t.ident for t in threading.enumerate())
    fresh_environ()
    for mod, _names, _held in list(_MODULE_STARTS.values()):
        fresh_module_state(mod)


@pytest.fixture(autouse=True)
def _home_is_never_the_users():
    """A test that points HOME or an XDG base directory at the user's own
    (their home, or the value inherited from their environment) fails,
    before and after."""
    _session_places_are_the_sessions()
    yield
    _session_places_are_the_sessions()


# What the ssh-agent scan calls, bound when this module is imported (the
# marker scans bind their own the same way, in tests/process_marker.py). A scan
# runs at an autouse fixture's teardown, and that is before the test's
# monkeypatches are undone: `monkeypatch` is one instance per test, set up by
# the first autouse fixture that requests it, so it is torn down after every
# fixture set up later. Looked up at call time, `open` was the stub of a test
# that forbids reading files (tests/test_repo_change_warn_default.py's
# `test_fingerprint_never_reads_contents`, whose `no_open` raises
# AssertionError -- which `ssh_agents_under`'s `except OSError` does not
# catch, so it errored that test's teardown on every 3.10 run), and any test
# patching `os.listdir` or `os.kill` would have blinded or broken a scan
# the same way.
_open = open
_os_isdir, _os_listdir = os.path.isdir, os.listdir
_os_kill = os.kill


def leerie_agent_dir() -> Path:
    """The directory `_leerie_fly_agent_ensure` (scripts/remote/lib.sh)
    puts leerie's private agent's socket in, derived as it derives it."""
    cache = os.environ.get("XDG_CACHE_HOME") or \
        os.path.join(os.environ["HOME"], ".cache")
    return Path(cache) / "leerie" / "agent"


def ssh_agents_under(directory: str | os.PathLike) -> list[int]:
    """The PIDs of every `ssh-agent` whose argv names a path under
    `directory`. leerie's private agent is `ssh-agent -a
    <cache>/leerie/agent/ssh-agent.sock`; it daemonizes, so the test that
    started it is not its parent and must stop it by PID (`SSH_AUTH_SOCK=…
    ssh-agent -k` stops nothing without `SSH_AGENT_PID`)."""
    prefix = os.fspath(directory).rstrip("/") + "/"
    pids = []
    if _os_isdir("/proc"):
        for entry in _os_listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with _open(f"/proc/{entry}/cmdline", "rb") as f:
                    argv = f.read().split(b"\0")
            except OSError:
                continue
            if os.path.basename(argv[0]) == b"ssh-agent" and any(
                    prefix.encode() in a for a in argv[1:]):
                pids.append(int(entry))
        return pids
    out = subprocess.run(["/bin/ps", "-A", "-o", "pid=", "-o", "command="],
                         capture_output=True, text=True, check=False).stdout
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        argv = cmd.split()
        if argv and os.path.basename(argv[0]) == "ssh-agent" and \
                prefix in cmd:
            pids.append(int(pid))
    return pids


def stop_ssh_agents_under(directory: str | os.PathLike) -> list[int]:
    """Stop, by PID, every agent `ssh_agents_under(directory)` finds; the
    PIDs it stopped."""
    pids = ssh_agents_under(directory)
    for pid in pids:
        with contextlib.suppress(OSError):
            _os_kill(pid, 15)
    return pids


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """No leerie ssh-agent the session started outlives the session, and
    the user's real ~/.leerie gains no entry.

    Code on the Fly path (`_leerie_fly_agent_ensure`) starts leerie's private
    agent in `leerie_agent_dir()`, under the session HOME; nothing stopped
    it, so every run leaked one agent per pytest process, on CI too. Only the
    controlling process checks: an xdist worker that finishes early shares
    the HOME with workers still running. A leak fails the session, and the
    agent is stopped either way, so a failing run leaks nothing."""
    if hasattr(session.config, "workerinput"):
        return
    if not os.environ.get("PYTEST_LEERIE_TEST_HOME"):
        return
    # No test writes the user's real ~/.leerie: a launcher run with the
    # user's HOME and no pinned state root made `<repo>/logs` there for every
    # repository name a test used. Names only; nothing there is removed.
    now = _real_leerie_entries()
    if _REAL_LEERIE_AT_START is not None and now is not None:
        gained = sorted(now - _REAL_LEERIE_AT_START)
        if gained:
            sys.stderr.write(
                f"\nconftest: {Path(REAL_HOME) / '.leerie'} gained {gained} "
                "during the session. A test that runs the launcher pins HOME "
                "or LEERIE_STATE_DIR beneath its own tmp_path; nothing was "
                "removed (if you made these yourself meanwhile, ignore "
                "this).\n")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    # A test may give the code an XDG_CACHE_HOME beneath its own tmp_path,
    # so an agent it starts lives under the session's base temp directory
    # (xdist workers' are beneath the controller's).
    agent_dir = leerie_agent_dir()
    leaked = stop_ssh_agents_under(agent_dir)
    factory = getattr(session.config, "_tmp_path_factory", None)
    if factory is not None:
        leaked += stop_ssh_agents_under(factory.getbasetemp())
    if leaked:
        sys.stderr.write(
            f"\nconftest: ssh-agent(s) {leaked} started in the session's "
            f"{agent_dir} outlived the session (stopped now). A test that "
            "starts an agent stops it by PID; a test whose subject is not "
            "the agent must not reach `_leerie_fly_agent_ensure`'s spawn.\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"


def run_git_repo_first(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """`git -C <repo> <args>`, repo-first signature (`_git(repo, *args)`)."""
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True)


def run_git_cwd_kw(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    """`git <args>` run in `cwd`, keyword-only signature (`_git(*args, cwd=)`)."""
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True)


def run_git_cwd_first_stdout(cwd: Path, *args: str) -> str:
    """`git <args>` run in `cwd`, cwd-first signature, returns stripped stdout."""
    out = subprocess.run(["git", *args], cwd=str(cwd), check=True,
                         capture_output=True, text=True)
    return out.stdout.strip()


def run_git_out(cwd: Path, *args: str, check: bool = True,
                env: dict[str, str] | None = None, strip: bool = True,
                errors: str | None = None,
                config: tuple[str, ...] = ()) -> str:
    """`git [-c <k=v> ...] <args>` run in `cwd`, returning its stdout
    (stripped unless `strip=False`). `check=False` returns the stdout of a
    failing command instead of raising; `env` replaces the environment;
    `errors` decodes the output as UTF-8 with that error handler (for git's
    raw byte paths); `config` is `-c` settings laid before `args`. The one
    git runner every test with a local `_git` aliases, so its variants live
    here once (`tests/test_no_duplicate_git_test_helpers.py`)."""
    cfg = [x for kv in config for x in ("-c", kv)]
    kw: dict = ({"encoding": "utf-8", "errors": errors} if errors
                else {"text": True})
    out = subprocess.run(["git", *cfg, *args], cwd=str(cwd), check=check,
                         env=env, capture_output=True, **kw).stdout
    return out.strip() if strip else out


def run_git_at(path: Path, *args: str, check: bool = True) -> str:
    """`git <args>` at `path`, as leerie names a repository: a bare one (the
    run's own) with `--git-dir`, a work tree with `-C`. Returns stripped
    stdout."""
    path = Path(path)
    at = (["--git-dir", str(path)]
          if (path / "HEAD").is_file() and (path / "objects").is_dir()
          else ["-C", str(path)])
    return subprocess.run(["git", *at, *args], check=check,
                          capture_output=True, text=True).stdout.strip()


def run_git_cwd_first_unchecked(
    cwd: Path, *args: str, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """`git <args>` run in `cwd`, cwd-first signature, unchecked (`check=False`)
    so a nonzero rc is returned rather than raised. Several call sites expect
    a nonzero rc (a refused `-d`, a missing branch) as a normal outcome."""
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, check=False, env=env)


def init_git_repo(path: Path) -> Path:
    """Create a minimal git repo at `path` with one commit on `main`."""
    path.mkdir(parents=True, exist_ok=True)
    run_git_repo_first(path, "init", "-q", "-b", "main")
    run_git_repo_first(path, "config", "user.email", "test@x")
    run_git_repo_first(path, "config", "user.name", "test")
    (path / "a.txt").write_text("a\n")
    run_git_repo_first(path, "add", ".")
    run_git_repo_first(path, "commit", "-q", "-m", "a")
    return path


def leerie_container_drop() -> tuple[str, str]:
    """`(prefix, owner)` for a test that starts a leerie image with
    `--user 0 --entrypoint bash` and runs a command as `leerie`: the
    toolchain directories `/leerie-toolchains/{mise,home}` made (the
    launcher mounts the host's toolchain cache there, outside the home,
    beneath which nothing is mounted: DESIGN §6 *Every confined process has
    its own home*), then the drop `scripts/container-entry.sh` makes, with
    the chowns these tests need. The commands' pristine home
    (`/leerie-command-home`) is built as the entry builds it, a copy of the
    image's home: the image sets `LEERIE_COMMAND_HOME` so a confined
    repository command's home overlay names it as its `--base`, and a test
    that bypasses the entry would otherwise face a base that is not a
    directory (DESIGN §6 *A repository command gets nothing the operator
    handed leerie for itself*). The entry's other steps are not reproduced
    (among them its chowns of `/work`, `/leerie-host` and `/tmp/.cache`,
    the staged home's copy into it, the cgroup broker, and
    `USER`/`LOGNAME`).

    Rootless maps outer root onto leerie, so what root owns is leerie's.
    Rootful switches uid after chowning the home and the toolchains to
    leerie (CLAUDE.md's ownership trap), recursively and always: a superset
    of the entry's rootful chown of the image's own toolchain directories
    where nothing is mounted there (Fly), which also makes leerie's the
    root-made subdirectories of a test's tmpfs, as the launcher's mount of
    the host's cache would be.

    `prefix` goes before the command (`f"{prefix} env HOME=... cmd"`).
    `owner` is the `--tmpfs` owner: root under rootless (outer root is the
    inner leerie), else the host user, as whom the launcher builds leerie
    (`HOST_UID`); an image built otherwise has another uid. A tmpfs on a
    path the image lacks (`/leerie-state`) is mode 1777, and on
    `/leerie-toolchains`, which the image has, 0755 (both measured); the
    drop makes the latter's subdirectories leerie's whatever its owner."""
    rootless = Path(
        f"/run/user/{os.getuid()}/containerd-rootless/child_pid").is_file()
    drop = ('unshare --user --map-user="$(id -u leerie)" '
            '--map-group="$(id -g leerie)"' if rootless else
            "chown -R leerie: /home/leerie /leerie-toolchains "
            "/leerie-command-home && runuser -u leerie --")
    owner = ("uid=0,gid=0" if rootless else
             f"uid={os.getuid()},gid={os.getgid()}")
    # The commands' pristine home, as the entry builds it (a copy of the
    # image's home, before any staged credential): the image's
    # LEERIE_COMMAND_HOME makes a repository command's overlay name it, so a
    # test that drives `_measurement_grants` without the entry still has a
    # base that is a directory.
    return ("mkdir -p /leerie-toolchains/home /leerie-toolchains/mise && "
            "cp -a /home/leerie /leerie-command-home && " + drop, owner)


def _run(coro):
    """Run an async coroutine synchronously (this repo does not use
    pytest-asyncio). Single owner for the byte-identical helper that was
    previously redefined in fifteen test files."""
    return asyncio.run(coro)


async def in_view_leases(leerie, coro):
    """Await `coro` inside a `_view_leases` scope, as every measuring
    function runs: a committed view (`_committed_view`, `_measured_tree`)
    is a tree of the measurement pool held until the scope ends (DESIGN §8
    *A view is held only by the measurement that asks for it*). The path
    returned stays on disk at its commit after the scope gives it back."""
    async with leerie._view_leases():
        return await coro


def peaks_here(leerie, memory_bytes: int, pids: int = 0, *,
               cmd: str = "build", capped: bool = False) -> dict:
    """A `blt_peak` record of one command's peak measured on the host the
    test sees now (`_host_identity`, so after any `_mem_total_bytes` stub):
    the only record leerie sizes anything from (DESIGN §6 *A peak is its
    command's, on the host that measured it*)."""
    return {"host": leerie._host_identity(),
            "commands": {cmd: {"memory_bytes": int(memory_bytes),
                               "pids": int(pids), "capped": capped}}}


def pool_trees_at(leerie, st, tree) -> list[Path]:
    """The trees of the run's measurement pool (detached worktrees) at
    `tree`'s HEAD commit: where a committed view of `tree` was measured,
    each left as its measurement left it until the next take moves it."""
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    with leerie._MEASURE_POOL_LOCK:
        return [e["path"] for e in leerie._measure_pool(st, False)
                if e["tip"] == head]


async def ci_parity_baseline_to_end(leerie, leerie_dir, st, caps, models,
                                    efforts) -> None:
    """`_capture_ci_parity_baseline` and the run of the checks it starts
    beside the waves (DESIGN §9 *The base's merge checks run beside the
    waves*), awaited to its end in one loop: what the sequential baseline
    did before the run of the checks became a task. Its error propagates.
    The baseline is of the run's recorded cut (`_diff_base`; issue #995):
    when the test recorded none, the cut is staging's HEAD now, as
    `phase_execute` records it before the first wave. A test that models a
    wave integrated before the baseline records the cut itself first."""
    if not st.repo_get("base_sha"):
        staging = leerie._staging_path(leerie_dir)
        head = await leerie._branch_head_sha(str(staging))
        if head:
            st.repo_set("base_sha", head)
    task = await leerie._capture_ci_parity_baseline(leerie_dir, st, caps,
                                                    models, efforts)
    try:
        if task is not None:
            await task
    finally:
        for key in leerie._ci_parity_baseline_keys(st):
            leerie._CI_PARITY_BASELINE_TASKS.pop(key, None)


def run_bash(
    script: str,
    env: dict | None = None,
    *,
    cwd: Path | None = None,
    input: str | None = None,
) -> subprocess.CompletedProcess:
    """Run a bash script via `bash -c`, merging `env` onto the parent
    process environment. Single owner for the byte-identical `_run_bash`
    helper previously redefined across ~22 test files."""
    base_env = {k: v for k, v in os.environ.items()}
    if env:
        base_env.update(env)
    return subprocess.run(
        ["bash", "-c", script],
        env=base_env,
        cwd=str(cwd) if cwd is not None else None,
        input=input,
        capture_output=True,
        text=True,
    )


try:
    import jsonschema  # type: ignore
    HAS_JSONSCHEMA = True
except ImportError:
    HAS_JSONSCHEMA = False


def validate_or_fallback_required(schema: dict, instance: dict) -> bool:
    """Validate `instance` against `schema`, or fall back to a required-field
    check when `jsonschema` isn't installed.

    Single owner for the idiom duplicated across the schema-test files
    (e.g. tests/test_fit_judge_schema.py:22-30): when jsonschema is
    available, use it directly (raises on an invalid instance) and return
    True; otherwise assert every `schema["required"]` key is present in
    `instance` and return False, so the caller runs its own type-specific
    fallback assertions on top.
    """
    if HAS_JSONSCHEMA:
        jsonschema.validate(instance, schema)
        return True
    for k in schema["required"]:
        assert k in instance, f"missing required field {k!r}"
    return False


def transcript_path(log_dir: Path, name: str) -> Path:
    """Where `_invoke` writes worker transcript `name` of log directory
    `log_dir` (`logs/` or `logs/held-out/`): its transcripts directory,
    apart from leerie's command logs (DESIGN §8 *What a worker ran is read
    from its own transcript*). The directory is made."""
    d = Path(log_dir) / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def register_worker_transcript(log_path: Path) -> Path:
    """Register a hand-written fixture log as a worker's transcript, the
    line `_invoke` appends when it spawns one (`TRANSCRIPTS_REGISTRY`): the
    readers of what a worker ran take registered transcripts only (DESIGN §8
    *What a worker ran is read from its own transcript*). A fixture meant
    to be found by a reader is written at `transcript_path`."""
    with (log_path.parent / "transcripts.ndjson").open("a") as f:
        f.write(json.dumps({"sid": log_path.stem, "log": log_path.name})
                + "\n")
    return log_path


def per_repo(**keys: str) -> dict:
    """A state's per-repo keys as leerie holds them: in `repos[<alias>]`,
    never flat (DESIGN §6 *The workspace*, *Per-repo state*)."""
    return {"repos": {os.environ["LEERIE_REPO_ALIAS"]: dict(keys)}}


def fake_run_state(state_root: Path, run_id: str = "r1",
                   **attrs) -> "types.SimpleNamespace":
    """A stand-in State for code that reads the run's state root: its run
    directory is `<state_root>/runs/<run_id>` (made), and the root is held
    explicitly, as `State` holds it — never derived from the run directory
    (DESIGN §6 *The workspace*, *The state root is explicit*)."""
    run_dir = Path(state_root) / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return types.SimpleNamespace(state_root=Path(state_root), run_dir=run_dir,
                                 run_id=run_id, **attrs)


class PerRepoFields:
    """`State.repo_get` / `State.repo_set` for a test's stand-in State."""

    def repo_get(self, key: str, alias: str | None = None) -> str | None:
        return (((self.data.get("repos") or {})
                 .get(alias or os.environ["LEERIE_REPO_ALIAS"]) or {})
                .get(key))

    def repo_set(self, key: str, value: str,
                 alias: str | None = None) -> None:
        (self.data.setdefault("repos", {})
         .setdefault(alias or os.environ["LEERIE_REPO_ALIAS"], {}))[key] = value


@pytest.fixture(scope="session")
def leerie():
    """The leerie module loaded from orchestrator/leerie.py."""
    spec = importlib.util.spec_from_file_location("leerie", LEERIE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# A test builds the world it asserts about; it never borrows the host's
# (docs/TESTING.md *A test's world is its own, not the host's*). Two host
# facts made tests pass or fail by host alone (#1242): which tools a system
# directory holds, and how long the host's TMPDIR makes a socket path.

def path_without(dest: Path, *names: str) -> str:
    """A PATH on which none of `names` resolves and every other tool on this
    process's PATH does, as it does here: `dest` holds a link to each PATH
    entry's first holder but `names`. A PATH of system directories
    (`/usr/bin:/bin`) is no such thing: on a host whose `aws` lives in
    `/usr/bin`, an "aws absent" test kept it, and one that still passed did
    so on some other error. Raises when a name still resolves, so a test
    can never assert an absence its world does not have."""
    dest.mkdir(parents=True, exist_ok=True)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isdir(d):
            continue
        for entry in Path(d).iterdir():
            if entry.name not in names and not os.path.lexists(dest / entry.name):
                (dest / entry.name).symlink_to(entry)
    path = str(dest)
    present = [n for n in names if shutil.which(n, path=path)]
    if present:
        raise RuntimeError(f"{present} still on the PATH built at {dest}")
    return path


@pytest.fixture
def short_dir(leerie) -> Iterator[Path]:
    """A directory a Unix socket path fits beneath whatever the host's TMPDIR
    or `--basetemp`: leerie's own short private root,
    `/tmp/l/<prefix><random>/` (`_new_private_tmp`; DESIGN §6 *A confined
    command's scratch is short and private*), removed at teardown. Under a
    long TMPDIR a socket beneath `tmp_path` or the session HOME passes
    `sun_path`'s 107 bytes and cannot bind."""
    d = leerie._new_private_tmp("t-")
    yield d
    leerie._rmtree_owned(d)
    leerie._PRIVATE_TMPS.pop(str(d), None)


# The line breaks `ast` counts (`ast._splitlines_no_ff`): \r\n, \r and \n
# only, so a form feed or U+2028 inside a line does not shift line numbers
# the way `str.splitlines` would. A fixed format, matched mechanically.
_AST_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")


def source_segments(source: str) -> Callable[[ast.AST], str | None]:
    """`ast.get_source_segment(source, node)`, with `source` split ONCE.

    `ast.get_source_segment` re-splits the whole source on every call, and
    on Python 3.10 and 3.11 that split is a pure-Python loop over every
    character. Over leerie.py (about 1,700 functions in 3.5 MB) a loop of
    calls cost about 26 minutes on 3.11 and more on 3.10, at COLLECTION
    (tests/test_needs_human_sources_render.py derives its parameters at
    import): the CI legs sat that long before their first test. Same result
    for every node (tests/test_source_segments.py); the only one tests use.
    """
    lines = _AST_LINE.findall(source)

    def segment(node: ast.AST) -> str | None:
        try:
            a, b = node.lineno, node.end_lineno
            start, end = node.col_offset, node.end_col_offset
        except AttributeError:
            return None
        if b is None or end is None:
            return None
        a, b = a - 1, b - 1
        if a == b:
            return lines[a].encode()[start:end].decode()
        first = lines[a].encode()[start:].decode()
        last = lines[b].encode()[:end].decode()
        return "".join([first, *lines[a + 1:b], last])

    return segment


def _has_treesitter() -> bool:
    """True only if the installed tree-sitter stack can actually extract a
    symbol. Delegates to leerie's own `_tree_sitter_extraction_works()`
    functional probe (mere importability is insufficient — an
    installed-but-incompatible language-pack version imports fine yet extracts
    nothing). Shared here so extraction-dependent repo-map test modules gate
    on it without duplication."""
    spec = importlib.util.spec_from_file_location("_leerie_ts_probe", LEERIE_PY)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return mod._tree_sitter_extraction_works()
    except Exception:
        return False


# Evaluated once at collection; extraction-dependent repo-map test modules
# import this to skip cleanly on hosts without a working parser.
HAS_TREESITTER = _has_treesitter()


# Evaluated once at collection; test modules that exercise *host-side* bash
# import this to skip cleanly where `jq` is absent.
#
# Why a gate rather than adding jq to the image: the host/container split is
# deliberate. Host bash uses `jq` — the launcher hard-fails at preflight
# without it (`leerie`'s "jq not found on PATH" check, which tells you to
# `brew install jq`) — while code that runs *inside* the container uses
# python3, exactly as `scripts/remote/seed-auth.sh` documents: "python3 over
# jq because jq isn't in the leerie image (see Dockerfile)".
#
# The gated modules source scripts the host owns (`host-finalize.sh`,
# `provision.sh`'s `decide_teardown`, the launcher's finalize path) and stub
# `git`/`gh` on PATH but not `jq`, so they silently inherit it from whichever
# machine runs pytest. They pass on a dev host and in CI (both ship jq) and
# fail only inside `leerie:<version>` — where the scripts under test could
# never succeed anyway, since gh auth, ssh-agent, and Keychain are all
# host-side (DESIGN §6 *Finalization*).
#
# Do NOT "fix" a skip here by installing jq into the image: that buys a green
# tick, not working code, and erodes the boundary.
HAS_JQ = shutil.which("jq") is not None


def _landlock_abi() -> int:
    """The host kernel's Landlock ABI, 0 where it has none (not Linux, the
    LSM off, a seccomp profile refusing the syscall). The shim's own `abi()`,
    loaded by path so this needs no package import."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "lk_conftest", REPO_ROOT / "scripts" / "landlock_exec.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return int(m.abi())


# Evaluated once at collection; test modules whose SUBJECT is the kernel's
# confinement import this.
#
# Why a gate and not an emulation: Landlock is a Linux LSM with no macOS
# equivalent (`sandbox-exec` is deprecated by Apple and its profiles do not
# express leerie's grants), and faking it away would make a confinement test
# pass on a kernel that cannot confine — a green tick over the one guarantee
# the shim exists to provide. leerie runs in a Linux container, so these
# tests' subject is always on Linux in production; CI (ubuntu-latest) has
# ABI >= 3 and runs every one of them for real.
#
# Where the host has no Landlock, the test runs where leerie runs: with
# LEERIE_TEST_CONTAINER_IMAGE naming a leerie image and `nerdctl` on PATH,
# `_landlock_container_runner` below re-runs it inside the container, which
# has the real LSM (a macOS Colima VM reports ABI 4). Gated on the variable
# as `tests/test_pinned_runtime_runs.py` and `tests/test_work_read_only.py`
# gate theirs, so the reason never names a remedy that does nothing.
LANDLOCK_ABI = _landlock_abi()
MIN_LANDLOCK_ABI = 3
LANDLOCK_IMAGE = os.environ.get("LEERIE_TEST_CONTAINER_IMAGE", "")
# Under CI's per-test cap (`--timeout=600`, .github/workflows/test.yml), and
# matching `tests/test_work_read_only.py`'s own container test. One bound per
# container, which runs a whole module's routed tests (measured 2026-12-14:
# 35-130 s, the largest module `tests/test_confined_network.py`'s 40): a
# longer ceiling than the cap it runs under would be killed by pytest-timeout
# mid-`nerdctl`, and `--rm` does not run when the client is SIGKILLed.
LANDLOCK_CONTAINER_TIMEOUT_SEC = 300


def _landlock_users_env() -> dict[str, str]:
    """The user's own HOME and XDG directories: rootless nerdctl finds its
    network configuration there, and the session's test home has none. Same
    reason as `tests/test_pinned_runtime_runs.py`'s `_users_env`."""
    env = {**os.environ, "HOME": REAL_HOME}
    for var in XDG_BASE_DIRS:
        real = os.environ.get(f"PYTEST_LEERIE_REAL_{var}", "")
        if real:
            env[var] = real
        else:
            env.pop(var, None)
    # The child pytest must not recurse into this hook.
    env.pop("LEERIE_TEST_CONTAINER_IMAGE", None)
    return env

def _container_runtime_usable() -> bool:
    """True when `nerdctl` is there AND its daemon answers.

    `shutil.which` alone is not enough: with Colima installed but stopped --
    an ordinary state on a laptop -- every `nerdctl run` exits fatal on the
    containerd socket, which would turn each gated test into a failure whose
    text says nothing about its subject. A test that cannot be run here must
    skip, so the runtime is probed once.
    """
    if not shutil.which("nerdctl"):
        return False
    try:
        # `_landlock_users_env`, not this process's: conftest has already
        # pointed HOME at a test directory, where rootless nerdctl finds no
        # configuration and reports "colima is not running" on a host where
        # it is running. The runner itself uses the same environment.
        return subprocess.run(["nerdctl", "version"], capture_output=True,
                              timeout=60,
                              env=_landlock_users_env()).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# Public: a module with its own kernel precondition (a `/proc` read, say)
# composes its skipif with this, so its reason stays true too. The probe runs
# only where an image is configured, so it costs a host without one nothing
# (and CI, which sets no image, never pays it).
CAN_RUN_IN_CONTAINER = bool(LANDLOCK_IMAGE) and _container_runtime_usable()
# TWO marks, applied as a list -- never `pytest.mark.needs_landlock(skipif)`,
# which makes the skipif an ARGUMENT of the outer mark instead of a mark of
# its own, so nothing skips and every confined test runs against a kernel
# that cannot confine (measured: 15 such failures).
#   - `needs_landlock` is the name `pytest_collection_modifyitems` looks for;
#     a bare skipif mark is named "skipif", so a name lookup finds nothing.
#   - the skipif stops a test this host can neither run nor hand to a
#     container.
# A list is what pytest applies as a stack of marks, for both a decorator
# (`@needs_landlock`) and a module `pytestmark`.
needs_landlock = pytest.mark.needs_landlock
skip_without_landlock = pytest.mark.skipif(
    LANDLOCK_ABI < MIN_LANDLOCK_ABI and not CAN_RUN_IN_CONTAINER,
    reason=f"the host kernel has no Landlock ABI {MIN_LANDLOCK_ABI} "
           f"(it reports {LANDLOCK_ABI}) and this test's subject is the "
           "kernel's confinement; leerie runs in a Linux container, so "
           "set LEERIE_TEST_CONTAINER_IMAGE to a leerie image and start "
           "the container runtime (`nerdctl version` must answer) and it "
           "runs there instead. CI runs it directly.")


def _isolation_error() -> str | None:
    """None when this host lets the shim build its isolation (`--isolate`,
    `--sandbox`: its own user, mount, network, IPC and PID namespaces);
    else why not, in the shim's own words, with the kernel setting that
    refuses it named when it is the cause."""
    if LANDLOCK_ABI < MIN_LANDLOCK_ABI:
        return (f"the host kernel has no Landlock ABI {MIN_LANDLOCK_ABI} "
                f"(it reports {LANDLOCK_ABI})")
    spec = importlib.util.spec_from_file_location(
        "lk_isolation_conftest", REPO_ROOT / "scripts" / "landlock_exec.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    why = m.isolation_error()
    if why is None:
        return None
    try:
        restricted = Path("/proc/sys/kernel/"
                          "apparmor_restrict_unprivileged_userns"
                          ).read_text().strip() == "1"
    except OSError:
        restricted = False
    return (f"{why}; the host sets "
            "kernel.apparmor_restrict_unprivileged_userns=1, which refuses "
            "an unprivileged user namespace its mounts"
            if restricted else why)


# Evaluated once at collection, like LANDLOCK_ABI: test modules whose
# SUBJECT is the isolation (`@pytest.mark.needs_isolation`) run where it can
# be built, which a developer host and CI often cannot (Ubuntu's
# `kernel.apparmor_restrict_unprivileged_userns=1`). On such a host, with
# LEERIE_TEST_CONTAINER_IMAGE set, the test runs in the container, which
# builds it under the `leerie-container` profile; without an image it skips
# with this reason. Never a stand-in: a test of the isolation that passes
# where nothing isolates passes on a stub that cannot fail.
ISOLATION_ERROR = _isolation_error()


def _container_script() -> str:
    """The script `nerdctl run` runs: the test as leerie runs, as the
    `leerie` user and with its state beneath `/leerie-state`.

    - A copy of the checkout, never the checkout: the suite writes. A git
      worktree's `.git` is a file naming a directory of the host's, which
      the container does not have: the copy is made a repository of its own.
    - The user drop of `scripts/container-entry.sh`, from its one owner
      here, `leerie_container_drop` (rootless `unshare --user` onto
      `leerie`, rootful `runuser -u leerie`), which also builds the
      commands' pristine home a confined repository command's home overlay
      names as its base. As container root the shim's namespaces are not
      the ones leerie's processes get. Rootful also gives leerie the copy
      and the state directory; rootless must not (outer root is the inner
      leerie, and a file chowned to leerie is nobody's there).
    - `--basetemp` beneath `/leerie-state`: the `leerie-container` profile
      allows the sandbox's overlay mounts only there (`mount fstype=overlay
      overlay -> /leerie-state/**`); anywhere else the overlay is EACCES.
    - Each test's verdict is printed (`_VERDICT_PREFIX`, from
      `pytest_runtest_logreport` below) and what the container wrote in the
      bind mount removed by the container itself: those files are a mapped
      uid's, which the host user cannot remove.
    - pytest is not in the image (it is a runtime image, not a test one), so
      it is installed per container (~5 s), on the runner's PYTHONPATH and
      never system-wide: a test that asks whether a confined process finds
      the tree's install (`tests/test_worker_sees_tree_install.py`) drops
      the runner's path and needs a bare `python3` without pytest. Not
      `>/dev/null 2>&1`: a failure (no egress, no index) must reach the
      verdict's text.
    - `TMPDIR` beneath `/leerie-state` too, never `/tmp`: conftest makes the
      session's HOME in it, and every isolated process has its own `/tmp`,
      where that HOME does not exist (a run's HOME is never under `/tmp`).
    """
    drop, _ = leerie_container_drop()
    rootless = "unshare --user" in drop
    return (
        "set -u\n"
        "cp -a /src /w || exit 2\n"
        "cd /w || exit 2\n"
        ". ./scripts/git-caller-env.sh || exit 2\n"
        "git_() { git -c safe.directory=/w -c user.email=t@t "
        "-c user.name=t \"$@\"; }\n"
        "if [ ! -d .git ]; then rm -f .git && git_ init -q && "
        "git_ add -A && git_ commit -qm snapshot || exit 2; fi\n"
        "/usr/bin/python3 -m pip install --quiet --root-user-action=ignore "
        "--target /opt/leerie-test-site pytest jsonschema || exit 2\n"
        "mkdir -p /leerie-state/tmp || exit 2\n"
        + ("" if rootless else "chown -R leerie: /w /leerie-state || exit 2\n")
        + f"{drop} env HOME=/home/leerie USER=leerie LOGNAME=leerie "
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory "
        "GIT_CONFIG_VALUE_0='*' PYTHONPATH=/opt/leerie-test-site "
        "TMPDIR=/leerie-state/tmp "
        f"{_VERDICTS_ENV}=/leerie-state/verdicts.jsonl "
        "/usr/bin/python3 -m pytest -q -p no:cacheprovider "
        "--basetemp=/leerie-state/bt \"$@\"\n"
        "rc=$?\n"
        f"sed 's/^/{_VERDICT_PREFIX}/' /leerie-state/verdicts.jsonl "
        "2>/dev/null\n"
        "rm -rf /leerie-state/bt /leerie-state/tmp "
        "/leerie-state/verdicts.jsonl\n"
        "exit $rc\n")


def _landlock_container_argv(node_ids: list[str], state: Path) -> list[str]:
    """`nerdctl run` argv that runs `node_ids` inside a leerie image, with
    the host directory `state` as its `/leerie-state`.

    The security options mirror `tests/test_pinned_runtime_runs.py`'s real
    container test — rootless containerd needs `seccomp=unconfined` for the
    shim's own seccomp filter, and the sandbox's mounts need the
    `leerie-container` AppArmor profile where it is loaded.
    """
    rootless = Path(f"/run/user/{os.getuid()}/containerd-rootless/child_pid")
    sec = (["--security-opt", "seccomp=unconfined"]
           if rootless.is_file() else [])
    if Path("/etc/apparmor.d/leerie-container").is_file():
        sec += ["--security-opt", "apparmor=leerie-container"]
    return ["nerdctl", "run", "--rm", *sec, "--entrypoint", "bash",
            "-v", f"{REPO_ROOT}:/src:ro", "-v", f"{state}:/leerie-state",
            LANDLOCK_IMAGE, "-c", _container_script(), "bash", *node_ids]


# One JSON line per test report, which the container prints for the host.
_VERDICTS_ENV = "PYTEST_LEERIE_CONTAINER_VERDICTS"
_VERDICT_PREFIX = "LEERIE-TEST-VERDICT "


def pytest_runtest_logreport(report):
    """Inside the container (`_VERDICTS_ENV` set by `_container_script`):
    record each phase's outcome, so the host gives every test the verdict
    the container gave it — a failure, a skip (with its reason) or a pass."""
    out = os.environ.get(_VERDICTS_ENV)
    if not out:
        return
    if report.when != "call" and report.outcome == "passed":
        return
    text = ""
    if report.skipped and isinstance(report.longrepr, tuple):
        text = str(report.longrepr[2])
    elif report.longrepr:
        text = str(report.longrepr)[-4000:]
    with open(out, "a") as f:
        f.write(json.dumps({"nodeid": report.nodeid, "when": report.when,
                            "outcome": report.outcome, "text": text}) + "\n")


def _runs_in_container(item) -> bool:
    """This test's verdict comes from the container, not from this host:
    its subject is the kernel's confinement and this kernel has no Landlock,
    or its subject is the isolation and this host cannot build it."""
    if not CAN_RUN_IN_CONTAINER:
        return False
    return ((LANDLOCK_ABI < MIN_LANDLOCK_ABI
             and item.get_closest_marker("needs_landlock") is not None)
            or (ISOLATION_ERROR is not None
                and item.get_closest_marker("needs_isolation") is not None))


def _shard(value: str) -> tuple[int, int]:
    """`i/n`, the i-th of n shards, as (i, n)."""
    i, _, n = value.partition("/")
    if not (i.isdecimal() and n.isdecimal() and 1 <= int(i) <= int(n)):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not i/n with 1 <= i <= n")
    return int(i), int(n)


def pytest_addoption(parser):
    parser.addoption("--shard", type=_shard, metavar="i/n", default=(1, 1),
                     help="run only the i-th of n disjoint shards of the "
                          "collected tests")


@pytest.hookimpl(specname="pytest_collection_modifyitems")
def pytest_keep_shard(config, items) -> None:
    """`--shard i/n`: keep the tests whose node id hashes to shard i.

    A test's shard depends on its own id alone, never on its position or on
    what else was collected, so the shards of separate CI jobs neither share
    a test nor leave one out even if two jobs collect in a different order."""
    i, n = config.getoption("--shard")
    kept, dropped = [], []
    for item in items:
        mine = zlib.crc32(item.nodeid.encode()) % n == i - 1
        (kept if mine else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept


def pytest_itemcollected(item: pytest.Item) -> None:
    """When `-m` asks for `repo_guard`, put in that selection every test whose
    code reads a whole surface of the repository (`tests/repo_guards.py`) and
    every known defect (`xfail`), so the change that fixes it meets its red
    marker (#1263). Read only then: the reading costs about a minute over the
    whole suite."""
    if "repo_guard" in item.config.getoption("markexpr") and (
            item.get_closest_marker("xfail") is not None
            or is_repo_guard(item)):
        item.add_marker(pytest.mark.repo_guard)


def pytest_collection_modifyitems(config, items):
    """Hand every `needs_landlock` test to the container where this kernel
    has no Landlock, and every `needs_isolation` test where this host cannot
    build the isolation, when an image is configured; skip a
    `needs_isolation` test that can run in neither, naming why.

    The item's own `setup` is replaced, so none of its fixtures is built on
    a host that cannot run it: `tests/test_commands_keep_default_signals`'s
    module-scoped `outside` reads `/proc/self/status` and raised
    StopIteration at setup, long before any body ran. The container's verdict
    becomes the test's. Inside the container the ABI is >= 3, isolation is
    built, and LEERIE_TEST_CONTAINER_IMAGE is cleared from the child's
    environment, so the markers are inert there and the re-run executes the
    body normally — there is no recursion.
    """
    no_isolation = pytest.mark.skip(
        reason=f"this host cannot build leerie's isolation ({ISOLATION_ERROR})"
               " and this test's subject is the isolation; set "
               "LEERIE_TEST_CONTAINER_IMAGE to a leerie image and start the "
               "container runtime (`nerdctl version` must answer) and it "
               "runs there instead")
    for item in items:
        if _runs_in_container(item):
            item.setup = _landlock_container_setup(item)  # type: ignore[method-assign]
        elif (ISOLATION_ERROR is not None
              and item.get_closest_marker("needs_isolation") is not None):
            item.add_marker(no_isolation)


def _container_group(item) -> list:
    """The tests of `item`'s module this session runs in the container:
    read at setup from the session's items, so a test `-k` or a node id
    deselected after collection is never run there."""
    module = item.nodeid.split("::")[0]
    return [i for i in item.session.items
            if i.nodeid.split("::")[0] == module and _runs_in_container(i)]


def _landlock_container_setup(item):
    """`item.setup` that takes the test's verdict from the container instead.

    One container per test module (`_container_group`): a container costs
    ~40 s (the copy and pytest's install), a test a few. The first test of
    the module to set up runs them all; each test then reads its own
    verdict. A container that does not finish within
    LANDLOCK_CONTAINER_TIMEOUT_SEC (one bound per container, under CI's
    per-test cap: see the constant) fails every test it was running. Only recorded here, never raised: a `pytest.fail` at
    setup reports as an ERROR, which reads as "the harness broke" and which
    `-ra` groups away from real failures. `pytest_runtest_call` raises it in
    the call phase instead, where a failure is a failure.
    """
    def setup() -> None:
        ran = getattr(item, "_container_batch", None)
        if ran is None:
            group = _container_group(item) or [item]
            # In the temp directory, not the basetemp: nerdctl reads a bind
            # mount as `src:dst` (`--mount` too, internally), and a basetemp
            # may hold `:` (one named after a node id). The container
            # empties it; the directory itself is the host user's.
            state = Path(tempfile.mkdtemp(prefix="leerie-container-"))
            try:
                r = subprocess.run(
                    _landlock_container_argv([i.nodeid for i in group],
                                             state),
                    capture_output=True, text=True,
                    timeout=LANDLOCK_CONTAINER_TIMEOUT_SEC,
                    env=_landlock_users_env())
            except subprocess.TimeoutExpired as e:
                r = subprocess.CompletedProcess(
                    e.cmd, -1, "", f"the container did not finish in "
                    f"{LANDLOCK_CONTAINER_TIMEOUT_SEC} s")
            finally:
                with contextlib.suppress(OSError):
                    state.rmdir()
            verdicts: dict[str, list[dict]] = {}
            for line in r.stdout.splitlines():
                if line.startswith(_VERDICT_PREFIX):
                    v = json.loads(line[len(_VERDICT_PREFIX):])
                    verdicts.setdefault(v["nodeid"], []).append(v)
            ran = (verdicts, f"{r.stdout[-4000:]}{r.stderr[-4000:]}")
            for i in group:
                i._container_batch = ran
        verdicts, said = ran
        where = (f"in {LANDLOCK_IMAGE} (this host has no Landlock ABI "
                 f"{MIN_LANDLOCK_ABI} or cannot build leerie's isolation)")
        mine = verdicts.get(item.nodeid)
        if not mine:
            item._landlock_container = (
                "failed", f"{where}: the container gave no verdict:\n{said}")
            return
        failed = [v for v in mine if v["outcome"] == "failed"]
        skipped = [v for v in mine if v["outcome"] == "skipped"]
        if failed:
            item._landlock_container = (
                "failed", f"{where}:\n" + "\n".join(v["text"] for v in failed))
        elif skipped:
            item._landlock_container = ("skipped", skipped[0]["text"])
        else:
            item._landlock_container = ("passed", "")
    return setup


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item):
    """The container already decided this test; run no local body."""
    got = getattr(item, "_landlock_container", None)
    if got is None:
        return
    outcome, said = got
    if outcome == "failed":
        pytest.fail(said, pytrace=False)
    if outcome == "skipped":
        pytest.skip(f"in {LANDLOCK_IMAGE}: {said}")
    raise _RanInContainer("the container passed this test")


class _RanInContainer(_pytest_outcomes.Skipped):
    """Carries "the container passed this" out of the call phase, where
    `pytest_runtest_makereport` turns it into the pass it was.

    A `Skipped` subclass, not a plain Exception: `check_interactive_exception`
    exempts `Skipped` by name, so `--pdb` does not open a debugger on a test
    that PASSED in the container. Everything else about the outcome is set by
    the report hook below.
    """


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A test the container passed reports as passed here."""
    out = yield
    rep = out.get_result()
    exc = call.excinfo.value if call.excinfo else None
    if call.when == "call" and isinstance(exc, _RanInContainer):
        rep.outcome = "passed"
        rep.longrepr = None


def _make_caps(leerie, **overrides) -> dict:
    """Shared DEFAULT_CAPS-derived caps builder for the recursive-decompose
    test family (§5½ (P1)). Callers layer on extra keys (e.g.
    `subfile_split_max_span`) via **overrides rather than every file forcing
    an identical cap set."""
    caps = {
        "max_total_workers": 200,
        "decompose_max_depth": leerie.DEFAULT_CAPS["decompose_max_depth"],
        "decompose_fit_threshold": leerie.DEFAULT_CAPS["decompose_fit_threshold"],
        "decompose_noprogress_rounds": leerie.DEFAULT_CAPS["decompose_noprogress_rounds"],
    }
    caps.update(overrides)
    return caps


def _fit_response(score: float) -> dict:
    """Shared stubbed fit_judge worker response for the recursive-decompose
    test family (§5½ (P1))."""
    return {
        "score": score,
        "rationale": f"score={score}",
        "diffuse": "" if score >= 0.70 else "too broad",
        "confidence": {
            "fit": 8.5, "basis": "test",
            "falsifiers_tested": ["x"], "contradictions_reconciled": [],
            "gap_to_close": {},
        },
    }


def _split_response(parent_id: str, n: int) -> dict:
    """Shared stubbed splitter worker response for the recursive-decompose
    test family (§5½ (P1))."""
    return {
        "children": [
            {
                "id": f"{parent_id}-{i + 1}",
                "title": f"child {i + 1}",
                "success_criteria_seed": f"criterion {i + 1}",
                "files_likely_touched": [f"f{i}.py"],
            }
            for i in range(n)
        ],
    }


@pytest.fixture()
def pin():
    """`pin(p)()` is True while `p` is still the file it was when pinned.
    The file is held open until the test ends, so its inode cannot be given
    to a file made after it is removed: a bare `st_ino` comparison across a
    remove-and-remake can match the new file to the old one's freed inode
    (`tests/test_redrive_base_reuse.py` went red on CI that way)."""
    fds: list[int] = []

    def _pin(p: Path) -> Callable[[], bool]:
        fd = os.open(p, os.O_RDONLY)
        fds.append(fd)
        return lambda: os.path.samestat(os.fstat(fd), os.stat(p))
    yield _pin
    for fd in fds:
        os.close(fd)


_HANDED_DEFECT_KEY = re.compile(r'"defect_key": "([^"]+)"')


def attempted_handed_targets(kw: dict, res: dict | None,
                             answer: str = "fixed") -> dict:
    """A stub re-drive implementer's result, as a fixer that attempted what
    it was handed returns it (DESIGN §8 rule 1 *Handing a round a target is
    not attempting it*; #1088): every solution defect its note names (each
    note entry's `"defect_key"`) answered `answer` unless `res` already
    answers it, and one self-check call that ran every file, written to the
    call log its self-check keeps (`<bin>/../run/calls.ndjson`, `bin` the
    first `PATH` entry its session was given) when it has one and the stub
    ran the self-check itself no time yet; and, unless `res` answers them,
    every item key its note shows on a reading (`item_keys`) answered
    `fixed` (`_attempted_items`; #1104). Use it in a
    harness whose subject is not what a fixer leaves untried."""
    # Local: conftest loads before the `tests` package is importable here.
    from tests.stub_helpers import _attempted_items
    res = dict(res or {})
    got = list(res.get("defect_answers") or [])
    have = {a.get("defect_key") for a in got if isinstance(a, dict)}
    for k in _HANDED_DEFECT_KEY.findall(kw.get("user_prompt") or ""):
        if k not in have:
            have.add(k)
            got.append({"defect_key": k, "answer": answer})
    if got:
        res["defect_answers"] = got
    if "item_answers" not in res:
        items = _attempted_items(kw.get("user_prompt") or "")
        if items:
            res["item_answers"] = items
    first = ((kw.get("env_extra") or {}).get("PATH") or "").split(
        os.pathsep)[0]
    log = Path(first).parent / "run" / "calls.ndjson" if first else None
    if (log is not None and log.parent.is_dir()
            and not (log.is_file() and log.read_text().strip())):
        with log.open("a") as f:
            f.write(json.dumps({"args": [], "subset": [], "name_filter": None,
                                "rc": 0, "secs_total": 0.0}) + "\n")
    return res


def fake_claude_on_path(tmp_path: Path, monkeypatch) -> Path:
    """Put a stub `claude` binary on PATH and return it.

    `main()` gates on `shutil.which("claude")` and `die()`s (exit 1) long
    before anything a `main()`-driving test asserts on -- 87 lines before
    `State(...)` mints the run dir, and well before the top-level
    try/except. The binary is on a developer's PATH and NOT on the CI
    runner's, so a suite that drives the real `main()` without this passes
    locally and fails on CI with every expected exit code collapsed to
    `die()`'s 1. That is the trap CLAUDE.md records ("A local pass is not
    evidence until the host lacks `claude`"), and it is how 14 tests in
    `test_main_exception_arms.py` shipped red.

    Single owner on purpose: this lived in `test_main_cli_wiring.py` while
    `test_main_exception_arms.py` -- the same harness minus this one call --
    had no copy at all. Anything driving the real `main()` imports it from
    here rather than reproducing it.
    """
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "claude"
    stub.write_text("#!/bin/sh\necho '{}'\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return stub


# prctl option numbers, mirrored from leerie's own `_PR_SET_CHILD_SUBREAPER` /
# `_PR_GET_CHILD_SUBREAPER`. Duplicated as literals rather than imported
# because this fixture is autouse and must not force the session-scoped
# `leerie` module load onto every test in the suite;
# `tests/test_subreaper.py` carries a coupling guard that the two agree.
_PR_SET_CHILD_SUBREAPER = 36
_PR_GET_CHILD_SUBREAPER = 37


@contextlib.contextmanager
def child_subreaper_restored():
    """Restore this process's `PR_SET_CHILD_SUBREAPER` flag on exit.

    The mechanism behind the autouse fixture below, exposed as a plain
    context manager so a test can drive it without reaching into pytest's
    private fixture internals (which differ across pytest versions).

    Linux-only (`prctl` is a Linux syscall); a no-op everywhere else, and a
    no-op if the flag is unreadable or comes back unchanged.
    """
    if not sys.platform.startswith("linux"):
        yield
        return
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        before = ctypes.c_int(0)
        if libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(before),
                      0, 0, 0) != 0:
            yield
            return
    except OSError:
        yield
        return
    try:
        yield
    finally:
        after = ctypes.c_int(0)
        if (libc.prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(after),
                       0, 0, 0) == 0
                and after.value != before.value):
            libc.prctl(_PR_SET_CHILD_SUBREAPER, before.value, 0, 0, 0)


@pytest.fixture(autouse=True)
def _default_aws_region(monkeypatch):
    """EC2 preflight (`require_aws`) dies without a region, and a dev host
    may have none configured; subprocess tests inherit os.environ. Tests
    that assert the missing-region error set their own env explicitly."""
    monkeypatch.setenv("AWS_REGION", "us-east-1")


@pytest.fixture(autouse=True)
def _ec2_tests_isolated_home(request, tmp_path_factory, monkeypatch):
    """EC2 tests get a throwaway HOME. `run_bash` merges os.environ, and
    ec2_default_key_file writes leerie's key under $HOME/.leerie/.ec2-keys:
    any test that leaves LEERIE_EC2_KEY_NAME blank would otherwise drop a
    stub key into the developer's real home (it did, once)."""
    if "ec2" in request.module.__name__:
        monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture(autouse=True)
def _no_iam_propagation_wait(monkeypatch):
    """`provision_instance` sleeps between run-instances retries while a new
    IAM profile propagates; a test that exercises the retry would otherwise
    spend real seconds per attempt, and the sleeps add up across the suite."""
    monkeypatch.setenv("LEERIE_EC2_IAM_RETRY_S", "0")


def measure_run_dir(tmp_path: Path, *, beside: bool = False) -> Path:
    """A run directory for a test double of the state whose repository
    commands leerie runs. Every such command is confined to its measurement
    grant (DESIGN §6 *Leerie's runs of the repository's commands are
    confined too*), which lives in the run directory; its state root,
    `<tmp_path>/state`, holds nothing else, so the test's own files beside
    it (a tree, a fake binary) stay readable and the tree stays outside.
    `beside`: for a test whose tree is `tmp_path` itself, the run directory
    goes beside it rather than inside it."""
    d = measure_state_root(tmp_path, beside=beside) / "runs" / "r1"
    d.mkdir(parents=True, exist_ok=True)
    return d


def measure_state_root(tmp_path: Path, *, beside: bool = False) -> Path:
    """The state root `measure_run_dir` is a run of, for a test double to
    name explicitly, as `State` does (DESIGN §6 *The workspace*, *The state
    root is explicit*)."""
    base = (tmp_path.parent / f"{tmp_path.name}-run") if beside else tmp_path
    return base / "state"


def measured_tmp_files(run_dir: Path, name: str) -> list[Path]:
    """Every `<private temp dir>/<name>` of the run's measured trees: where
    a confined command's `$TMPDIR` put a file a test reads back (a run
    counter, a marker). Each tree's private temp directory (`/tmp/l/<id>/`)
    is named in its measurement directory's sidecar."""
    out: list[Path] = []
    for side in (Path(run_dir) / "measure").glob("*.tree"):
        try:
            tmp = json.loads(side.read_text()).get("tmp")
        except (OSError, ValueError):
            continue
        if tmp:
            out += Path(tmp).glob(name)
    return sorted(out)


_FAKE_RUN_DIR: Path | None = None
_FAKE_STATE_ROOT: Path | None = None


def fake_run_dir() -> Path:
    """This test's own run directory, for a test double of the state that
    has no real one. `claude_p` makes per-worker directories and a
    configuration template in the run directory (DESIGN §6 *Each worker's
    own configuration and temporary directories*), so one fixed path shared
    by every test (and every suite on the host) would carry one test's
    template and workers into the next."""
    assert _FAKE_RUN_DIR is not None
    return _FAKE_RUN_DIR


def state_root_of(run_dir: Path) -> Path:
    """The state root a test laid `run_dir` out under, `<root>/runs/<id>`,
    for a test double of the state to hold explicitly, as `State` does
    (DESIGN §6 *The workspace*, *The state root is explicit*)."""
    run_dir = Path(run_dir)
    assert run_dir.parent.name == "runs", run_dir
    return run_dir.parent.parent


def fake_state_root() -> Path:
    """The state root `fake_run_dir()` is a run of: a test double of the
    state names it explicitly, as `State` does (DESIGN §6 *The workspace*,
    *The state root is explicit*)."""
    assert _FAKE_STATE_ROOT is not None
    return _FAKE_STATE_ROOT


@pytest.fixture(autouse=True)
def _own_temp_dir_restored():
    """Put the process's temp directory back after a test that ran
    `_run_phases`, which makes the run directory's `tmp/` leerie's own
    (`_use_run_tmp`: `tempfile.tempdir`; its `TMPDIR` goes with the rest of
    the environment, `pytest_runtest_setup`)."""
    saved = tempfile.tempdir
    yield
    tempfile.tempdir = saved


@pytest.fixture(autouse=True)
def _outside_the_world_is_still(request, tmp_path_factory, monkeypatch):
    """Every directory above this test's own temp root is listed once per
    test, and every grant of the test reads that one listing (docs/TESTING.md
    *The directories above a test's temp root are still*, #1464, #1517). A
    grant names everything outside a root by listing each directory on the
    root's path (`_beside`); in production that path starts at `/`, which
    nothing changes during a run, but a test's temp root lies beneath
    directories (TMPDIR, `/tmp`, pytest's basetemp root, the xdist session)
    other workers and other suites write into. What is frozen is the
    directory, not one root's listing: two grants of a test for two roots
    (the state root, a worktree, `SHARED_TMP` above the temp root) read the
    same entries there, as they read the same `/` in production. The
    directories from the first one on a root's path that is not above the
    temp root are listed live, by the real function: everything the test
    makes is beneath its temp root."""
    if "leerie" not in request.fixturenames:
        yield
        return
    leerie = request.getfixturevalue("leerie")
    real = leerie._beside
    world = Path(os.path.realpath(tmp_path_factory.getbasetemp()))
    still: dict[Path, list[tuple[str, Path | None]]] = {}

    def entries(d: Path) -> list[tuple[str, Path | None]]:
        # The real listing of `d` (its unreadable, missing and failing
        # directories handled as the real one handles them): no entry is
        # named NUL, so none is the one on the way. Each link's target is
        # taken with it, so a link repointed later (`pytest-current`) is still
        # too; one that resolves to `d` or above it is left out by the real
        # listing, as it is for every root beneath `d`.
        if d not in still:
            still[d] = [(Path(p).name, Path(os.path.realpath(p))
                         if os.path.islink(p) else None)
                        for p in real(d, d / "\0")]
        return still[d]

    def beside(top: Path, root: Path) -> list[str]:
        top, root = Path(top), Path(root)
        out: list[str] = []
        cur = top
        for part in root.parts[len(top.parts):]:
            if cur == world or not world.is_relative_to(cur):
                return out + real(cur, root)
            out += [str(cur / name) for name, link in entries(cur)
                    if name != part and not (link is not None and (
                        root.is_relative_to(link)
                        or link.is_relative_to(root)))]
            cur = cur / part
        return out
    monkeypatch.setattr(leerie, "_beside", beside)
    yield


@pytest.fixture(autouse=True)
def _fresh_fake_run_dir(tmp_path_factory):
    # Laid out as leerie lays a run out, `<state-root>/runs/<id>`, so the
    # root is this test's own and never the shared base temp directory.
    global _FAKE_RUN_DIR, _FAKE_STATE_ROOT
    _FAKE_STATE_ROOT = tmp_path_factory.mktemp("fake-state")
    _FAKE_RUN_DIR = _FAKE_STATE_ROOT / "runs" / "r1"
    _FAKE_RUN_DIR.mkdir(parents=True)
    yield
    _FAKE_RUN_DIR = _FAKE_STATE_ROOT = None


@pytest.fixture(autouse=True)
def _no_operator_claude_config(tmp_path_factory, monkeypatch):
    """Point the operator's CLI configuration at an empty directory: every
    `claude_p` snapshots it into the run's template (DESIGN §6 *Each
    worker's own configuration and temporary directories*), and the real
    `~/.claude` holds the developer's credentials and tens of MB of skills
    and plugins, which would otherwise land in every test's run directory
    under /tmp. A test of that snapshot sets its own."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR",
                       str(tmp_path_factory.mktemp("operator-claude")))


@pytest.fixture(autouse=True)
def _no_real_item_command_typing(request, monkeypatch):
    """Keep `_delivery_judge_unmet` from typing item commands before it
    routes (`_type_item_commands`, one `verifiability_classifier` call per
    commit read; DESIGN §8 *The command an item needs is the repository's,
    however the item names it*).

    Every test driving a delivery read stubs `claude_p` for the workers its
    subject is about, and counts or orders their calls; the typing call is
    no part of those subjects, and an item command such a test sets on its
    items itself stays as it set it. Opt out with
    `@pytest.mark.real_item_command_typing` when the typing is the subject.
    """
    if request.node.get_closest_marker("real_item_command_typing"):
        return
    leerie = request.getfixturevalue("leerie")

    async def _stub(*a, **k):
        return None

    monkeypatch.setattr(leerie, "_type_item_commands", _stub)


@pytest.fixture(autouse=True)
def _no_break_audit(request, monkeypatch):
    """Keep a round's held-out break from being audited
    (`_audit_heldout_breaks`, `set_audit_samples` `set_auditor` calls per
    set with a broken case; DESIGN §8 *A case a round's commit turns failing
    is audited before it rolls the round back*): it excuses nothing, so a
    break stands as it did before the audit.

    Every test driving the final conformer, the acceptance repair rounds or
    a delivery re-drive stubs `claude_p` for the workers its subject is
    about, and pops one edit or counts one call per worker; the audit is no
    part of those subjects. Opt out with `@pytest.mark.real_break_audit`
    when the audit is the subject.
    """
    if request.node.get_closest_marker("real_break_audit"):
        return
    leerie = request.getfixturevalue("leerie")

    async def _stub(*a, **k):
        return []

    monkeypatch.setattr(leerie, "_audit_heldout_breaks", _stub)


@pytest.fixture(autouse=True)
def _no_real_planning_worktree(request, monkeypatch):
    """Keep `_ensure_planning_worktree` from shelling out to real git.

    It runs `scripts/planning-worktree.sh`, which does a real
    `git worktree add` rooted at `resolve_leerie_root()`. With
    `LEERIE_STATE_DIR` unset -- the default for a direct Python caller -- that
    resolves to `<repo>/.leerie`, so any test driving the real `_run_phases`
    created a FULL CHECKOUT OF THIS REPO inside this repo (registered, since
    per-run repositories, in that run's `<run-dir>/repo`; before them, in
    this repo's own `.git/worktrees/`). The run's repository itself is
    `_no_run_repo_without_a_git_repo`'s concern, below.

    The failure mode is silent in three ways at once, which is why this is a
    conftest-level guard rather than a stub in each driving test: `.leerie/*`
    is gitignored so `git status` stays clean; the directories survive the
    session; and the damage surfaces in an unrelated file, because a nested
    `.leerie/.../worktrees/planning/tests/...` copy does not match the
    `rel.startswith("tests/")` exclusion that scanners like
    `test_helper_naming_convention` use. Measured: two worktrees, 25 MB, and
    one red test with no visible connection to the change that caused it.

    Opt out with `@pytest.mark.real_planning_worktree` when the worktree
    mechanics are themselves the subject.
    """
    if request.node.get_closest_marker("real_planning_worktree"):
        return
    leerie = request.getfixturevalue("leerie")

    async def _stub(st):
        run_dir = Path(getattr(st, "run_dir", "."))

        def tree(alias=None):
            return str(leerie._run_worktrees(run_dir, alias)
                       / leerie._worktree_dirname(run_dir.name, "planning"))

        # Recorded as the real one records them: one tree at one repository,
        # one per alias at several, whose judgment cwd is none of them.
        if leerie._multi_repo():
            key = "planning_worktrees"
            value = {a: tree(a) for a in leerie._repo_aliases()}
            path = str(run_dir / leerie.PLANNING_CWD_NAME)
        else:
            key, path = "planning_worktree", tree()
            value = path
        try:
            st.data[key] = value
            st.save()
        except Exception:
            pass
        return path

    monkeypatch.setattr(leerie, "_ensure_planning_worktree", _stub)


def reading_the_test_world(leerie: types.ModuleType, g: tuple, tmp: Path,
                           state_root: Path) -> tuple:
    """`g`, a `leerie.WorkerGrants`, reading `tmp`, the directory a test
    builds its world in, outside the state root `state_root`, as the real
    grant reads a directory that lies outside `/tmp`: every entry `_apart` names, whether `g` also writes
    it or not (docs/TESTING.md *A test's world is read the same wherever its
    temp root lies*, #1464). pytest's directories are under the host's
    `/tmp`, which no grant names — an isolated command's `/tmp` is its own
    (DESIGN §6 *Every confined process has its own `/tmp`, `/dev/shm` and
    IPC*) — so a fake runner or installer a test puts there could not even
    be executed. In production no tool lives in `/tmp`. Never the state root
    or the host directory (`_apart`), never the rest of `/tmp`."""
    return g._replace(ro=g.ro + tuple(
        p for p in leerie._apart([str(tmp)], state_root) if p not in g.ro))


def readable_by_measurements(leerie, monkeypatch, tmp: Path) -> None:
    """Let a measured command read `tmp` (`reading_the_test_world`)."""
    real = leerie._measurement_grants

    def grants(st, tree, kind=leerie.MEASURE_KIND, **kw):
        return reading_the_test_world(
            leerie, real(st, tree, kind, **kw), tmp,
            leerie._run_dir_of(st).parent.parent)
    monkeypatch.setattr(leerie, "_measurement_grants", grants)


@pytest.fixture(autouse=True)
def _test_tmp_readable_by_measurements(request, monkeypatch):
    """`readable_by_measurements` for a test's own `tmp_path`. A test that
    builds its world in another directory (`tmp_path_factory`) calls it for
    that one."""
    if "tmp_path" in request.fixturenames:
        readable_by_measurements(request.getfixturevalue("leerie"),
                                 monkeypatch,
                                 request.getfixturevalue("tmp_path"))


HELDOUT_SANDBOX_EMULATOR = REPO_ROOT / "tests" / "heldout_sandbox_emulator.py"


@pytest.fixture(autouse=True)
def _no_image_worker_root(request, monkeypatch):
    """Point `WORKER_ROOT` at a path that does not exist, so the suite runs
    the same in leerie's base image and in a repository image, which has a
    worker root at `/opt/leerie-worker-root` (DESIGN §6 *The orchestrator's
    root is leerie's; a repository's root is only a confined process's*).
    `tests/test_worker_root_view.py` drives the shim's `--worker-root`
    itself; a test that needs the image's own opts out with
    `@pytest.mark.real_worker_root`."""
    if request.node.get_closest_marker("real_worker_root"):
        return
    leerie = request.getfixturevalue("leerie")
    monkeypatch.setattr(leerie, "WORKER_ROOT",
                        REPO_ROOT / "tests" / "no-worker-root-in-tests")


@pytest.fixture(autouse=True)
def _emulated_heldout_sandbox(request, monkeypatch):
    """Run every held-out sandbox a test asks for through
    `tests/heldout_sandbox_emulator.py`. Leerie runs a held-out file only in
    a sandbox (`_confined_argv(…, sandbox=)` always emits `--sandbox`), which
    needs an unprivileged user namespace with mounts — refused on a
    developer host and CI (Ubuntu's
    `kernel.apparmor_restrict_unprivileged_userns`), where every real
    held-out run would exit 126. The emulator keeps the sandbox's contract
    with leerie (files placed for the run and gone after it, the report
    back through its descriptor) without its isolation; a test whose
    subject is the isolation opts out with `@pytest.mark.real_heldout_sandbox`
    and skips where `isolation_error()` reports the host cannot build one."""
    if request.node.get_closest_marker("real_heldout_sandbox"):
        return
    leerie = request.getfixturevalue("leerie")
    real = leerie._confined_argv

    def _argv(grants, cmd, *, sandbox=None, report_fd=None, taken_fd=None,
              written_fd=None, **kw):
        if sandbox is None:
            return real(grants, cmd, **kw)
        out = [sys.executable, "-I", str(HELDOUT_SANDBOX_EMULATOR),
               "--view", sandbox.view]
        for src, rel in sandbox.place:
            out += ["--place", src, rel]
        for src, rel in sandbox.replace:
            out += ["--replace", src, rel]
        for rel in sandbox.remove:
            out += ["--remove", rel]
        if taken_fd is not None:
            out += ["--taken-fd", str(taken_fd)]
        if sandbox.report is not None and report_fd is not None:
            out += ["--report", sandbox.report, "--report-fd",
                    str(report_fd)]
        if written_fd is not None:
            out += ["--written-fd", str(written_fd)]
        return out + ["--", *real(grants, cmd)]
    monkeypatch.setattr(leerie, "_confined_argv", _argv)


NO_REAL_HELDOUT_SANDBOX_SITE = REPO_ROOT / "tests" / "no_real_heldout_sandbox_site"


@pytest.fixture(autouse=True)
def _no_real_heldout_sandbox(request, monkeypatch):
    """Keep the entry's `_require_heldout_sandbox` (`_require_confinement`)
    from building a real sandbox. It needs an unprivileged user namespace
    with mounts, which a developer host and CI restrict (Ubuntu's
    `kernel.apparmor_restrict_unprivileged_userns`): every test driving real
    `main()` would die there. The stub also leaves `ISOLATE_ENV` unset,
    so nothing a test spawns is isolated. A Python child a test starts gets
    the same stub through `tests/no_real_heldout_sandbox_site/` put first on
    `PYTHONPATH` (its `sitecustomize`): a test that drives the real `main()`
    in a process of its own would otherwise die at `_require_confinement`
    on that host before reaching its subject. A test whose subject is the
    gate opts out with `@pytest.mark.real_heldout_sandbox` (and skips where
    `isolation_error()` reports the host cannot build one)."""
    # A pytest started inside a leerie sandbox inherits the variable the real
    # gate sets; no test starts isolated. (What a test's own gate sets, there
    # and in the module, `pytest_runtest_setup` puts back.)
    os.environ.pop("LEERIE_ISOLATED", None)
    # Every loaded copy of the orchestrator: the session fixture's, and one a
    # test imports itself (`import leerie` off sys.path, or its own spec), so
    # a test driving `preflight()` through any of them is covered.
    mods = [request.getfixturevalue("leerie")] + [
        m for m in list(sys.modules.values())
        if getattr(m, "__file__", None)
        and os.path.realpath(m.__file__) == os.path.realpath(LEERIE_PY)]
    if not request.node.get_closest_marker("real_heldout_sandbox"):
        for mod in {id(m): m for m in mods}.values():
            if hasattr(mod, "_require_heldout_sandbox"):
                monkeypatch.setattr(mod, "_require_heldout_sandbox",
                                    lambda run_dir: None)
        prior = os.environ.get("PYTHONPATH")
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
            [str(NO_REAL_HELDOUT_SANDBOX_SITE)] + ([prior] if prior else [])))


_WORKER_EXIT_MODULE = None


def worker_exit(tree) -> None:
    """What a worker's exit does in production, for a test that stands in
    for a worker by committing in its tree itself: leerie takes the tree's
    branch from its tree repository into the run repository
    (`_invoke_admitted` → `_take_after_worker`; DESIGN §6 *A repository per
    committing tree (I6)*). A no-op for a tree of no tree repository. The
    real function, from the module loaded once for helpers."""
    global _WORKER_EXIT_MODULE
    if _WORKER_EXIT_MODULE is None:
        spec = importlib.util.spec_from_file_location("_leerie_worker_exit",
                                                      LEERIE_PY)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _WORKER_EXIT_MODULE = mod
    _WORKER_EXIT_MODULE._take_tree_branch(tree)


def run_repo_copy_of(leerie, st, repo: Path) -> Path:
    """The run's own repository (`_run_repo_path`) as a bare copy of the
    test's `repo`, so a commit of it resolves there as a run's commits do
    (DESIGN §6 *The run's own repository*): for a test that builds a state
    by hand and reads what leerie keys by a commit's tree (`_ci_tree`)."""
    dest = leerie._run_repo_path(st.run_dir)
    run_git_out(repo, "clone", "-q", "--bare", str(repo), str(dest))
    return dest


def relocate_into_run_repo(leerie, st) -> Path:
    """Turn a hand-built pre-change layout into the run's own repository
    (DESIGN §6 *The run's own repository*): for a test that committed the
    run's branches in its "user" repository (`st.repo_root`) and checked
    staging out there, make `<run-dir>/repo` (`_ensure_run_repo`), move
    every `leerie/*` branch into it (deleted from the user's repository),
    re-create every worktree of the user's repository that lies under the
    run directory as a worktree of the run's repository on the same branch
    or commit, and record `base_sha` — the cut point, the merge-base of the
    run branch and the working branch — when the state names a working
    branch and has none. Afterwards the user's repository holds no leerie
    ref or worktree, as in a real run. Returns the run's repository."""
    user = Path(st.repo_root)
    run_dir = Path(st.run_dir).resolve()

    def git(cwd, *a, check=True):
        return subprocess.run(["git", "-C", str(cwd), *a], check=check,
                              capture_output=True, text=True).stdout.strip()
    trees = []
    cur: dict = {}
    for line in git(user, "worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if cur.get("path") and Path(cur["path"]).resolve().is_relative_to(
                    run_dir):
                trees.append(cur)
            cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line[len("worktree "):]
        elif line.startswith("HEAD "):
            cur["head"] = line[len("HEAD "):]
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch "):]
    for t in trees:
        git(user, "worktree", "remove", "--force", t["path"])
    repo = leerie._ensure_run_repo(st)
    refs = git(user, "for-each-ref", "--format=%(refname)",
               "refs/heads/leerie").split()
    if refs:
        git(repo, "fetch", "-q", str(user), *[f"+{r}:{r}" for r in refs])
        for r in refs:
            git(user, "update-ref", "-d", r)
    for t in trees:
        if t.get("branch"):
            git(repo, "worktree", "add", "-q", t["path"],
                t["branch"][len("refs/heads/"):])
        else:
            git(repo, "worktree", "add", "-q", "--detach", t["path"],
                t["head"])
    wb = st.repo_get("working_branch")
    run_branch = f"refs/heads/leerie/runs/{st.run_id}"
    if wb and not st.repo_get("base_sha") and git(
            repo, "rev-parse", "-q", "--verify", run_branch, check=False):
        st.repo_set("base_sha", git(repo, "merge-base", run_branch,
                                    f"refs/heads/{wb}"))
        st.save()
    return repo


@pytest.fixture(autouse=True)
def _no_run_repo_without_a_git_repo(request, monkeypatch):
    """Let a test drive `_run_phases` / `phase_execute` / the planning
    worktree over a state whose `repo_root` is no git repository.

    Every run makes its own repository from the user's at start
    (`_ensure_run_repo`, DESIGN §6 *The run's own repository*), and dies
    when it cannot — `_preflight_repo` guarantees a repository in
    production. Many tests drive those phases with the scripts and git
    stubbed, over a temporary directory or a `Mock` state; for them the
    creation and the refresh are no-ops here. A test whose `repo_root` is a
    real repository gets the real thing, unstubbed."""
    leerie = request.getfixturevalue("leerie")
    real_ensure = leerie._ensure_run_repo_or_die
    real_refresh = leerie._refresh_run_repo_base_or_die

    def _has_repo(st) -> bool:
        root = getattr(st, "repo_root", None)
        run_dir = getattr(st, "run_dir", None)
        if not isinstance(root, (str, os.PathLike)) or not isinstance(
                run_dir, (str, os.PathLike)):
            return False
        return subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-dir"],
            capture_output=True).returncode == 0

    async def ensure(st):
        if _has_repo(st):
            # A real run repository is a full copy of the user's branch
            # (measured on this repository: 31 MB, ~11 s). Under this
            # checkout — the default state root `<repo>/.leerie` when
            # LEERIE_STATE_DIR is unset — it would outlive the session,
            # gitignored and unseen, the planning worktree's old leak
            # (above). Fail the test that would make it, by name.
            run_dir = Path(str(st.run_dir)).resolve()
            if run_dir.is_relative_to(REPO_ROOT):
                pytest.fail(
                    f"this test drives the real run repository under this "
                    f"checkout ({run_dir}): pin the state root to tmp_path "
                    "(State(tmp_path / ..., ...) or LEERIE_STATE_DIR)")
            return await real_ensure(st)
        return leerie._run_repo_path(str(getattr(st, "run_dir", ".")))

    async def refresh(st, where):
        if _has_repo(st):
            return await real_refresh(st, where)
        return ""
    monkeypatch.setattr(leerie, "_ensure_run_repo_or_die", ensure)
    monkeypatch.setattr(leerie, "_refresh_run_repo_base_or_die", refresh)


@pytest.fixture(autouse=True)
def _restore_child_subreaper():
    """Put `PR_SET_CHILD_SUBREAPER` back after every test.

    `main()` calls `_become_subreaper()` among its first statements, before
    argparse -- so every test that drives the real `main()` sets
    `prctl(PR_SET_CHILD_SUBREAPER, 1)` on the *pytest* process, and nothing
    ever cleared it. The flag then silently changes the meaning of process
    liveness for every later test in the same session: an orphaned
    grandchild that would normally reparent to PID 1 (which `wait()`s it, so
    the PID vanishes) instead reparents to pytest, which never reaps it. It
    lingers as a zombie -- and a zombie still owns its PID slot, so
    `os.kill(pid, 0)` succeeds and a liveness probe reports a process that
    was in fact killed.

    Measured: this turned three `tests/test_signal_cleanup.py` orphan-reaping
    assertions red on CI while `orchestrator/leerie.py` and that file were
    both byte-identical to main. Collection is alphabetical, so `test_main_*`
    poisons `test_signal_cleanup`; `tests/test_subreaper.py` sets the same
    flag and escaped only by sorting *after* it -- an accident of filename,
    not a fix. Hence a suite-wide autouse restore rather than a per-file one.
    """
    with child_subreaper_restored():
        yield


# Every process a test starts carries `TEST_PROCESS_ENV` (its value is the
# test's own marker), so it can be found after the test however it was
# started: in its own process group or session, or reparented to init once
# its parent died. A marker is `<session>.<test>`; `tests/process_marker.py`
# finds everything beneath a prefix, and is the session's watchdog.

# This session's marker. A pytest run started by a test inherits that test's
# marker, so its session lies beneath it and the outer test's teardown ends
# it too.
SESSION_MARKER = ".".join(
    filter(None, [os.environ.get(TEST_PROCESS_ENV), uuid.uuid4().hex]))


@pytest.fixture(scope="session", autouse=True)
def _no_process_outlives_its_session():
    """Start the session's watchdog (`tests/process_marker.py`): once this
    pytest process is gone, however it went, it kills every process carrying
    the session's marker.

    The per-test teardown below cannot cover an end that skips it, and the
    ends that do are the ones a hung test meets: pytest-timeout's `thread`
    method `os._exit`s, an xdist worker is killed, `timeout` signals the
    process group of a run past its budget. A launch world's processes are
    in a session of their own (`launcher_stub_run.launch`), so that signal
    never reaches them: #1451's stub `nerdctl`, `tail -f` of the run log and
    lock holder lived 3.5 days after a guard pass's `timeout 1800` ended
    its workers. Each process that runs tests (every xdist worker) has a
    watchdog of its own, so a worker killed alone is swept at once."""
    if _os_isdir("/proc"):
        subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).with_name(
                "process_marker.py")), str(os.getpid()), SESSION_MARKER],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
    yield


def child_marker() -> str:
    """A marker beneath the running test's own, for a part of the test one
    of its assertions names (a launch world's processes): what carries it is
    found by `processes_marked(<it>)` alone, and still ended with the test
    and with the session."""
    return f"{os.environ[TEST_PROCESS_ENV]}.{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _no_process_outlives_its_test(monkeypatch):
    """Kill, at teardown, every process the test started that is still
    alive.

    A per-test timeout (pytest-timeout's signal method, CI) raises inside
    the test, and `subprocess.run`'s own timeout kills only its direct
    child: what that child started (the launcher's relay pipeline: `bash -c`
    over `_log.sh`, its `bash` subshells, `terminal-text.py`) was left
    running, reparented to init, for hours. Those children change process
    group (`_build_job` puts a build in one of its own) and lose their
    parent, so neither is a handle; the environment is, since every child
    inherits it. Started after the session's and module's fixtures, so a
    process one of those keeps across tests is not marked.

    Inheritance alone is not enough: a `Popen` given its own `env` (a test
    handing its harness `{"PATH": "/usr/bin:/bin", ...}`, as over a hundred
    files do, or code under test building a scrubbed one) starts a child
    without the marker, and everything it starts was invisible here. That
    is how `test_buildkit_isolation.py`'s stub `nerdctl build`, in a process
    group of its own and blocked on `read -r _ < "$FIFO"`, outlived pytest
    for hours whenever its test failed mid-build. So every `Popen` the test
    makes with an explicit `env` gets the marker added to a copy of it
    (`with_marker`) -- `subprocess.run`, `check_output` and asyncio's
    subprocesses all start through `Popen.__init__`.

    This teardown runs only when the pytest process lives to run it; an end
    that skips it is the session watchdog's (`_no_process_outlives_its_session`),
    which is why the marker lies beneath the session's.
    """
    marker = f"{SESSION_MARKER}.{uuid.uuid4().hex}"
    monkeypatch.setenv(TEST_PROCESS_ENV, marker)
    monkeypatch.setattr(subprocess.Popen, "__init__",
                        _popen_init_marking(marker))
    yield
    kill_marked(marker)


# Popen's own `__init__`, bound once: the per-test wrapper calls it, never
# whatever a previous wrapper left on the class.
_popen_init = subprocess.Popen.__init__
# `env`'s position among Popen's positional parameters (after `self`):
# args, bufsize, executable, stdin, stdout, stderr, preexec_fn, close_fds,
# shell, cwd, env.
_POPEN_ENV_POS = 10


def with_marker(env, marker: str):
    """A copy of `env` (a mapping of str, or of bytes as `os.environb`)
    carrying `TEST_PROCESS_ENV=<marker>`; `env` itself is untouched. A
    marker `env` already names is kept: a caller that chose its own
    (`test_no_process_outlives_its_test.py` does) means it."""
    out = dict(env)
    if any(isinstance(k, bytes) for k in out):
        out.setdefault(TEST_PROCESS_ENV.encode(), marker.encode())
    else:
        out.setdefault(TEST_PROCESS_ENV, marker)
    return out


def _popen_init_marking(marker: str) -> Callable:
    """`Popen.__init__` that adds the test's marker to an explicit `env`
    (None inherits `os.environ`, which already carries it)."""
    def __init__(self, *args, **kwargs):
        if len(args) > _POPEN_ENV_POS:
            if args[_POPEN_ENV_POS] is not None:
                args = (*args[:_POPEN_ENV_POS],
                        with_marker(args[_POPEN_ENV_POS], marker),
                        *args[_POPEN_ENV_POS + 1:])
        elif kwargs.get("env") is not None:
            kwargs["env"] = with_marker(kwargs["env"], marker)
        _popen_init(self, *args, **kwargs)
    return __init__


@pytest.fixture(autouse=True)
def _no_ssh_agent_outlives_its_test(request):
    """Fail the test that started leerie's private ssh-agent and left it
    running, naming it, rather than leaving the whole session to fail at
    `pytest_sessionfinish` with a bare PID.

    The session guard is a poor first responder: under CI's `-n 4` it speaks
    only after the full suite (~23 min) and names a PID, not a test. One
    `test_seed_repo_sh.py` test leaked for exactly that reason while every
    job reported `14188 passed` and exit 1 -- a red check with no test to
    click through to.

    Attributes by DIFFING the agents present before and after, never by
    absolute presence: CI's four xdist workers share one session HOME, so an
    agent another worker started is already there when this test begins.
    Blaming it would fail an innocent test and, worse, stop an agent a
    legitimate agent-test is still using
    (`tests/test_require_fly_ssh_isolation.py`).

    Scans argv (`ssh_agents_under`), not the `TEST_PROCESS_ENV` marker
    `kill_marked` uses: `ssh-agent` is setgid, so `/proc/<pid>/environ` is
    EACCES and the marker is unreadable -- which is why
    `_no_process_outlives_its_test` never caught this leak. `ssh_agents_under`
    also has a `/bin/ps` fallback, so it works where there is no /proc --
    though that arm calls the live `subprocess.run`, so unlike the /proc arm
    (which reads through the import-time `_open`/`_os_listdir`/`_os_isdir`) a
    test stubbing `subprocess.run` would blind it at teardown. Harmless on
    CI, which is Linux and always has /proc.

    Only the agents this test added are stopped, so one leak fails one test
    instead of cascading into every test after it.
    """
    agent_dir = leerie_agent_dir()
    before = set(ssh_agents_under(agent_dir))
    yield
    leaked = sorted(set(ssh_agents_under(agent_dir)) - before)
    for pid in leaked:
        # `_os_kill`, not `os.kill`: a test patching it would break this.
        with contextlib.suppress(OSError):
            _os_kill(pid, signal.SIGTERM)
    if leaked:
        pytest.fail(
            f"{request.node.nodeid} started leerie's private ssh-agent "
            f"{leaked} under {agent_dir} and left it running (stopped now). "
            "It daemonizes, so nothing else stops it: a test whose subject "
            "is not the agent must not reach `_leerie_fly_agent_ensure`'s "
            "spawn (stub it with `stub_helpers._make_stub_ssh_agent`, or "
            "keep flyctl absent with LEERIE_NONINTERACTIVE=1 so "
            "`require_flyctl` takes its hint arm instead of installing it), "
            "and a test that starts one on purpose stops it by PID.",
            pytrace=False)


@pytest.fixture(autouse=True)
def _quiet_host_pressure(request, monkeypatch):
    """The B* confirm gate (`_confirm_gate`) waits, up to
    `confirm_gate_wait_sec` (300 s) per confirm, for the HOST's CPU pressure
    to fall below `confirm_psi_cpu_max`. A test whose subject is not that
    gate then measured the host: on a loaded host (CI's 4 vCPUs under
    `-n 4`, or a developer's) tests/test_clean_tree_gate.py's repair tests
    took 559 s and 600 s, the second cut by the per-test timeout, against
    39 s on a quieter one. A read of the default file is a quiet host here;
    a read of a named file is real, so the reader's own tests still parse
    one. Opt out with `@pytest.mark.real_host_pressure`.
    """
    if (request.node.get_closest_marker("real_host_pressure")
            or "leerie" not in request.fixturenames):
        yield
        return
    mod = request.getfixturevalue("leerie")
    real = getattr(mod, "_host_cpu_psi", None)
    if real is None:
        yield
        return

    def quiet(path: str | None = None) -> float | None:
        return 0.0 if path is None else real(path)

    monkeypatch.setattr(mod, "_host_cpu_psi", quiet)
    yield


@pytest.fixture
def model_time(monkeypatch: pytest.MonkeyPatch) -> ModelTime:
    """`asyncio.run` and `time.monotonic` on a clock that moves only when
    nothing can run, so stand-in work lasts its length whatever the host's
    load (tests/model_time.py). `time.sleep` stays real: the standard library
    polls a real child with it, which is no length of the schedule's."""
    clock = ModelTime()
    monkeypatch.setattr(asyncio.events, "new_event_loop",
                        clock.new_event_loop)
    monkeypatch.setattr(time, "monotonic", lambda: clock.now)
    return clock


@pytest.fixture(autouse=True)
def _no_tree_build_backoff(request, monkeypatch):
    """`_tree_build_with_backoff` waits `tree_build_backoff_sec` (30 s), then
    60 s, between held-out tree-build attempts — right in production, where
    it outlasts a host-wide event (DESIGN §8 *A validity tree that could not
    be built is a measurement failure*). A test whose subject is not that
    spacing then slept it: tests/test_acceptance_tree_build_failure.py went
    from 31.7 s to 184 s with it (#541). Here the real function runs with no
    wait — the same attempts, teardown between them, log lines and returned
    error. Opt out with `@pytest.mark.real_tree_build_backoff`.
    """
    if (request.node.get_closest_marker("real_tree_build_backoff")
            or "leerie" not in request.fixturenames):
        yield
        return
    mod = request.getfixturevalue("leerie")
    real = getattr(mod, "_tree_build_with_backoff", None)
    if real is None:
        yield
        return

    async def no_wait(caps: dict, what: str,
                      build: Callable[[], Awaitable[str]]
                      ) -> tuple[str, int]:
        return await real({**caps, "tree_build_backoff_sec": 0}, what, build)

    monkeypatch.setattr(mod, "_tree_build_with_backoff", no_wait)
    yield


def judge_checkout_in_place(leerie, monkeypatch) -> None:
    """For a test that fakes git itself (`_run_proc` stubbed, a made-up
    commit): `_judge_checkout` yields the given tree instead of adding a
    real checkout of a commit that does not exist. Where the judge reads is
    not such a test's subject; tests/test_pr_review_runs_outside_staging.py
    drives the real one."""
    import contextlib

    @contextlib.asynccontextmanager
    async def in_place(st, staging, name, *, rev=None, install_caps=None):
        yield staging
    monkeypatch.setattr(leerie, "_judge_checkout", in_place)
