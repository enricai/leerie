"""The confinement check every entry runs stops the run on each way a probe
can fail (DESIGN §6 *A confinement failure stops the run; it is never a
result*, *A held-out evaluation runs alone, in a world that dies with it
(I3)*, *A confined process has its own network*, *The orchestrator's root is
leerie's; a repository's root is only a confined process's*;
enricai/leerie#1199).

`tests/test_heldout_sandbox_preflight.py` drives each property the sandbox
probe reports; these drive the branches it does not: a probe that cannot be
run at all, a report that is not one, and a write that reached the real
home. Each executes the real gate with only its child process faked (this
host cannot build the sandbox; `test_the_real_gate_passes_in_a_runtime_that_
allows_it` runs it for real where it can), and asserts the run stopped,
named why, and turned no isolation on.
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from tests.test_heldout_sandbox_preflight import _fake_run, _good, _own_home

pytestmark = pytest.mark.real_heldout_sandbox


def _stopped(leerie, capsys, call) -> str:
    with pytest.raises(SystemExit) as ex:
        call()
    assert ex.value.code == 1
    assert os.environ.get(leerie.ISOLATE_ENV) is None
    return capsys.readouterr().err


def _probe_cannot_start(leerie, monkeypatch, exc: BaseException) -> None:
    real = subprocess.run

    def run(argv, *a, **kw):
        if any(str(x).endswith(("landlock_exec.py",)) for x in argv):
            raise exc
        return real(argv, *a, **kw)
    monkeypatch.setattr(leerie.subprocess, "run", run)


# --- each probe that cannot be run at all -----------------------------------

@pytest.mark.parametrize("exc", [
    OSError(7, "Argument list too long"),
    subprocess.TimeoutExpired(["shim"], 60),
], ids=["oserror", "timeout"])
def test_a_sandbox_probe_that_cannot_run_stops_the_run(
        leerie, monkeypatch, tmp_path, capsys, exc):
    _probe_cannot_start(leerie, monkeypatch, exc)
    err = _stopped(leerie, capsys,
                   lambda: leerie._require_heldout_sandbox(tmp_path))
    assert "could not run the held-out sandbox probe" in err
    assert type(exc).__name__ in err
    assert not (tmp_path / leerie._SANDBOX_PROBE_DIRNAME).exists()


@pytest.mark.parametrize("exc", [
    OSError(7, "Argument list too long"),
    subprocess.TimeoutExpired(["shim"], 60),
], ids=["oserror", "timeout"])
def test_a_network_probe_that_cannot_run_stops_the_run(
        leerie, monkeypatch, capsys, exc):
    monkeypatch.setattr(leerie, "_egress_server", lambda: type(
        "P", (), {"_refused": set(), "socket_path": "/x"})())
    _probe_cannot_start(leerie, monkeypatch, exc)
    err = _stopped(leerie, capsys, leerie._require_egress_relay)
    assert "could not run the network probe" in err
    assert type(exc).__name__ in err


@pytest.mark.parametrize("exc", [
    OSError(7, "Argument list too long"),
    subprocess.TimeoutExpired(["shim"], 60),
], ids=["oserror", "timeout"])
def test_a_worker_view_probe_that_cannot_run_stops_the_run(
        leerie, monkeypatch, tmp_path, capsys, exc):
    root = tmp_path / "wr"
    root.mkdir()
    monkeypatch.setattr(leerie, "WORKER_ROOT", root)
    monkeypatch.setenv(leerie.ISOLATE_ENV, "1")
    _probe_cannot_start(leerie, monkeypatch, exc)
    with pytest.raises(SystemExit) as ex:
        leerie._require_worker_view()
    assert ex.value.code == 1
    err = capsys.readouterr().err
    assert "could not run a command in the repository's root" in err
    assert type(exc).__name__ in err


# --- a report that is not one -----------------------------------------------

def test_a_sandbox_report_that_is_not_json_names_every_property(
        leerie, monkeypatch, tmp_path, capsys):
    """An unreadable report is no report: every property is missing, and
    the run stops naming them, never taking silence for isolation."""
    _own_home(leerie, monkeypatch, tmp_path)
    real = subprocess.run

    def run(argv, *a, **kw):
        if "--sandbox" not in argv:
            return real(argv, *a, **kw)
        fd = int(argv[argv.index("--report-fd") + 1])
        os.write(fd, b"{not json")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", run)
    err = _stopped(leerie, capsys,
                   lambda: leerie._require_heldout_sandbox(tmp_path))
    for named in ("IPC namespace", "not only lo", "/tmp is not its own",
                  "/dev/shm is not its own", "not EROFS", "add_key",
                  "placed file is not in the view", "home is not writable"):
        assert named in err, (named, err)


def test_a_network_report_that_is_not_json_stops_the_run(
        leerie, monkeypatch, capsys):
    monkeypatch.setattr(leerie, "_egress_server", lambda: type(
        "P", (), {"_refused": set(), "socket_path": "/x"})())
    monkeypatch.setattr(leerie.subprocess, "run", lambda *a, **k:
                        subprocess.CompletedProcess(a, 0, "{not json\n", ""))
    err = _stopped(leerie, capsys, leerie._require_egress_relay)
    assert "was not reached through the relay" in err
    assert "from a confined process's namespace, not refused" in err


@pytest.mark.parametrize("dropped", sorted(
    {"ipc_ns", "interfaces", "tmp_private", "shm_private", "erofs",
     "add_key", "placed", "home_written"}))
def test_every_property_of_a_good_report_is_required(
        leerie, monkeypatch, tmp_path, capsys, dropped):
    """Derived the other way round from `_good`: the good report passes,
    and each property it carries, left out, stops the run — so no property
    the probe reports goes unchecked."""
    assert set(_good(leerie)) == {
        "ipc_ns", "interfaces", "tmp_private", "shm_private", "erofs",
        "add_key", "placed", "home_written"}
    _own_home(leerie, monkeypatch, tmp_path)
    rep = _good(leerie)
    del rep[dropped]
    _fake_run(leerie, monkeypatch, report=rep)
    monkeypatch.setattr(leerie, "_require_egress_relay", lambda: None)
    _stopped(leerie, capsys,
             lambda: leerie._require_heldout_sandbox(tmp_path))


def test_a_good_report_passes(leerie, monkeypatch, tmp_path):
    """The control for the test above: the same report, whole, passes."""
    _own_home(leerie, monkeypatch, tmp_path)
    _fake_run(leerie, monkeypatch, report=_good(leerie))
    monkeypatch.setattr(leerie, "_require_egress_relay", lambda: None)
    leerie._require_heldout_sandbox(tmp_path)
    assert os.environ[leerie.ISOLATE_ENV] == "1"


# --- a write that reached the real home -------------------------------------

def test_a_probe_write_that_reached_the_real_home_stops_the_run(
        leerie, monkeypatch, tmp_path, capsys):
    """The probe's home is an overlay of the real one: its mark must not be
    in the real home afterwards. One that is there stops the run, and the
    mark is removed."""
    _own_home(leerie, monkeypatch, tmp_path)
    home = tmp_path / "home"
    real = subprocess.run

    def run(argv, *a, **kw):
        if "--sandbox" not in argv:
            return real(argv, *a, **kw)
        mark = argv[-1]
        assert mark.startswith(".leerie-probe-")
        (home / mark).write_text("reached\n")
        fd = int(argv[argv.index("--report-fd") + 1])
        os.write(fd, json.dumps(_good(leerie)).encode())
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(leerie.subprocess, "run", run)
    err = _stopped(leerie, capsys,
                   lambda: leerie._require_heldout_sandbox(tmp_path))
    assert "a write to its home reached the real home" in err
    assert list(home.iterdir()) == []
