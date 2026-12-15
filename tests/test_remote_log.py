"""Tests for scripts/remote/_log.sh and lib.sh's remote_log helper.

Asserts the ISO-8601 [leerie] [<repo>] <msg> prefix shape — the user-
visible contract for telling parallel runs apart in interleaved stderr.
Time first so a glance at the leftmost column gives a chronological scan.
The helper lives in _log.sh; lib.sh sources it. Tests exercise both
sourcing routes so the two can't drift silently.
"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LOG_SH = REPO_ROOT / "scripts" / "remote" / "_log.sh"
LIB_SH = REPO_ROOT / "scripts" / "remote" / "lib.sh"

# Matches the same ISO-8601 second-precision local-tz shape produced
# by orchestrator/leerie.py's log() — both halves of the shell ↔
# python boundary must render the same prefix so interleaved stderr
# stays consistent.
PREFIX_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} "
    r"\[leerie\] \[(?P<repo>[^\]]+)\] (?P<body>.*)$"
)


def _run(source_path: Path, msg: str, name: str | None = None) -> str:
    env = {"PATH": "/usr/bin:/bin"}
    if name is not None:
        env["LEERIE_LOG_NAME"] = name
    r = subprocess.run(
        ["bash", "-c", f"source {source_path}; remote_log {msg!r}"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stderr.rstrip("\n")


def test_log_sh_exists():
    assert LOG_SH.exists(), "scripts/remote/_log.sh is missing"


def test_log_sh_is_executable():
    assert os.access(LOG_SH, os.X_OK), (
        "scripts/remote/_log.sh is not executable"
    )


def test_remote_log_format_via_log_sh():
    line = _run(LOG_SH, "hello world", name="myapp")
    m = PREFIX_RE.match(line)
    assert m, f"no prefix match: {line!r}"
    assert m.group("repo") == "myapp"
    assert m.group("body") == "hello world"


def test_remote_log_format_via_lib_sh():
    # Same shape must come out of lib.sh, which sources _log.sh.
    line = _run(LIB_SH, "hello world", name="myapp")
    m = PREFIX_RE.match(line)
    assert m, f"no prefix match: {line!r}"
    assert m.group("repo") == "myapp"
    assert m.group("body") == "hello world"


@pytest.mark.parametrize("name", [None, ""])
def test_a_line_with_no_resolved_name_has_no_label(name):
    """The same line `log()` prints (tests/test_orchestrator_log.py): no
    token stands in for the name (#1289)."""
    stamp, _, rest = _run(LOG_SH, "hi", name=name).partition(" ")
    assert datetime.fromisoformat(stamp).tzinfo is not None
    assert rest == "[leerie] hi"


def test_remote_log_passes_percent_through_unchanged():
    # Literal % in body must not be interpreted as printf format spec.
    line = _run(LOG_SH, "machine at 95% CPU", name="myapp")
    m = PREFIX_RE.match(line)
    assert m and m.group("body") == "machine at 95% CPU"
