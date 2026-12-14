"""Stop harness runs dead, each at one call of leerie's.

Each run is a forked child that leaves by `os._exit` at its chosen call, so
nothing of leerie's runs after it: what is on disk is what a killed run
leaves. `harness.run_together` with `task="resume"` then runs `leerie resume`
over the same state.
"""
from __future__ import annotations

import inspect
import os
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests.scenarios import harness

_STOPPED = 42


def run_until(leerie, root: Path, runs: Mapping[str, Mapping]) -> None:
    """Each `name -> spec` started side by side, as `harness.run_together`
    does, under `root/name`, and killed at the first call of leerie's
    coroutine function `spec["at"]` (default `claude_p`) whose arguments, by
    name, `spec["stop"]` is true of: as it returns (a worker's answer that
    nothing recorded yet), or, with `spec["before"]`, as it starts (everything
    saved before it stands). The rest of `spec` is `harness.run_leerie`'s."""
    children = {}
    for name, spec in runs.items():
        spec = dict(spec)
        stop = spec.pop("stop")
        at = spec.pop("at", "claude_p")
        before = spec.pop("before", False)
        home = root / name
        home.mkdir(exist_ok=True)
        pid = os.fork()
        if pid == 0:
            try:
                with pytest.MonkeyPatch.context() as m:
                    real = getattr(leerie, at)
                    named = inspect.signature(real)

                    async def then_stop(*args, **kw):
                        call = named.bind(*args, **kw).arguments
                        if before and stop(call):
                            os._exit(_STOPPED)
                        result = await real(*args, **kw)
                        if not before and stop(call):
                            os._exit(_STOPPED)
                        return result

                    m.setattr(leerie, at, then_stop)
                    harness.run_leerie(leerie, m, home, **spec)
            finally:
                os._exit(0)
        children[name] = pid
    status = {name: os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
              for name, pid in children.items()}
    assert status == {name: _STOPPED for name in runs}, (
        f"not every run was stopped (exit codes {status})")
