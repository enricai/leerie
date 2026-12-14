"""`--skip-smoke` reaches `preflight(skip_smoke=)` through the real
`main()` (IMPLEMENTATION §2½ *CLI flags*), and only when given: a fresh run
without it smoke-tests `claude -p` before its first worker.

`preflight` itself is recorded and the run stopped there; what it does with
the flag is `tests/test_preflight_cli_version.py`'s and
`tests/test_confined_cli_env.py`'s subject.
"""
from __future__ import annotations

import sys

import pytest

from tests.test_main_exception_arms import repo  # noqa: F401  (fixture)
from tests.test_resume_after_phase1_death import _arm


class _AtPreflight(BaseException):
    """Out of every `except Exception` between `main()` and `preflight`."""


@pytest.mark.parametrize("flag,want", [([], False), (["--skip-smoke"], True)])
def test_the_flag_decides_preflights_smoke_test(leerie, monkeypatch, repo,
                                                flag, want):
    _arm(leerie, monkeypatch, lambda kw: None)
    seen: list[dict] = []

    async def preflight(leerie_dir, **kw):
        seen.append(kw)
        kw["st"].release_lock()
        raise _AtPreflight()
    monkeypatch.setattr(leerie, "preflight", preflight)
    monkeypatch.setattr(sys, "argv", ["leerie", "a trivial task", "--run-id",
                                      f"smoke-{want}", "--no-push", *flag])
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    with pytest.raises(_AtPreflight):
        leerie.main()
    assert [kw["skip_smoke"] for kw in seen] == [want]
