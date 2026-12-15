"""The launcher-run world answers the launch's image step, not the host
(tests/launcher_stub_run.py, `make_world(images=...)`).

The tests that run the real launcher against a stub `nerdctl` are not about
BuildKit, but a launch that finds no base image asks BuildKit for its
worker's namespace, builds, and moves the result into leerie's namespace
before `nerdctl run`. Where the world left that unanswered, two of them
stopped at "could not ask BuildKit which containerd namespace its worker
writes" and no longer reached the removal they pin (#1254).

Each state is driven through the real launcher; the stores, the stub's calls
and the argv it hands `nerdctl run` are the evidence. The host here is one
whose own BuildKit and rootless containerd would answer, or fail, the launch:
each of its tools records being run, and none may be.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tests.launcher_stub_run import (VERSION, images, make_world, run_argv,
                                     run_to_end)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="reads /proc")

BASE = f"leerie:{VERSION}"


@pytest.fixture
def host(tmp_path: Path, monkeypatch) -> Path:
    """A host with a BuildKit and a rootless containerd of its own, whose
    tools write one line each to the file returned when anything runs them."""
    touched = tmp_path / "touched"
    bindir = tmp_path / "host-bin"
    bindir.mkdir()
    for name in ("buildctl", "containerd-rootless-setuptool.sh"):
        (bindir / name).write_text(
            f'#!/bin/bash\nprintf "%s\\n" {name} >> "{touched}"\nexit 1\n')
        (bindir / name).chmod(0o755)
    rootless = tmp_path / "host-run" / "containerd-rootless"
    rootless.mkdir(parents=True)
    (rootless / "child_pid").write_text("1\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "host-run"))
    monkeypatch.setenv("BUILDKIT_HOST", "unix:///host/buildkitd.sock")
    return touched


def _calls(w: dict) -> list[str]:
    return (w["world"] / "nerdctl.calls").read_text().splitlines()


def _builds(w: dict) -> list[str]:
    return [c for c in _calls(w) if c.startswith("--namespace leerie build ")]


def test_a_world_with_no_base_builds_it_and_runs_on_it(tmp_path, host):
    """The whole step: one build, on the world's daemon; its export moved
    into leerie's namespace and kept in the worker's, under the base's name
    and no other; then the run on it."""
    w = make_world(tmp_path, images=())
    rc, out = run_to_end(w, ["--no-push", "fix it"])
    assert rc == 0, out
    [build] = _builds(w)
    assert f"--buildkit-host unix://{w['world']}/run/" in build, build
    assert images(w) == [BASE], _calls(w)
    kept = images(w, "default")
    assert BASE in kept, kept
    assert not [n for n in kept if "leerie-export/" in n], kept
    assert BASE in run_argv(w), out
    assert not host.exists(), host.read_text()


def test_a_world_with_its_base_builds_nothing(tmp_path, host):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "fix it"])
    assert rc == 0, out
    assert _builds(w) == []
    assert images(w) == [BASE]
    assert BASE in run_argv(w), out
    assert not host.exists(), host.read_text()


def test_a_world_with_no_daemon_stops_before_the_build(tmp_path, host):
    w = make_world(tmp_path, images=())
    rc, out = run_to_end(w, ["--no-push", "fix it"],
                         env_extra={"STUB_BUILDCTL_RC": "1"})
    assert rc == 1, out
    assert (f"no BuildKit daemon answered at unix://{w['world']}/run/"
            in out), out
    assert _builds(w) == []
    assert run_argv(w) == []
    assert not host.exists(), host.read_text()
