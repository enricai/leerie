"""Stop a harness run dead right after one worker call, and resume it.

The run is a forked child that leaves by `os._exit` as soon as the chosen
call returns, so nothing of leerie's runs after it: what is on disk is what a
killed run leaves. `resumed` then runs `leerie resume` over the same state.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.scenarios import harness

_STOPPED = 42


def run_until(leerie, home: Path, stop: Callable[[str, str, str], bool],
              **kwargs) -> None:
    """`harness.run_leerie(**kwargs)` under `home`, killed when
    `stop(worker type, session id, cwd)` is true of a call that returned."""
    home.mkdir(exist_ok=True)
    pid = os.fork()
    if pid == 0:
        try:
            with pytest.MonkeyPatch.context() as m:
                real = leerie.claude_p

                async def then_stop(*args, **kw):
                    result = await real(*args, **kw)
                    if stop(kw["schema_key"], kw["sid"], kw["cwd"]):
                        os._exit(_STOPPED)
                    return result

                m.setattr(leerie, "claude_p", then_stop)
                harness.run_leerie(leerie, m, home, **kwargs)
        finally:
            os._exit(0)
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert status == _STOPPED, f"the run was not stopped (exit {status})"


def resumed(leerie, home: Path, **kwargs) -> harness.RunRecord:
    """`leerie resume` of the run stopped under `home`."""
    return harness.run_together(
        leerie, home.parent, {home.name: {**kwargs, "task": "resume"}}
    )[home.name]
