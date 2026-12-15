"""Tests for orchestrator/leerie.py's log() prefix helper.

Asserts the ISO-8601 [leerie] [<repo>] <msg> prefix shape — the same
user-visible contract that tests/test_remote_log.py guards for the
host-side bash remote_log(). Both halves of the shell ↔ python boundary
have to render the same `<repo>` tag, otherwise the prefix flips
mid-stream when the launcher starts tailing the remote orchestrator
(observed: bash prints `[sibling-service]`, python prints `[work]`, when
each derived the tag itself).

Both print `LEERIE_LOG_NAME`, which the launcher resolves once with the
workspace (DESIGN §6 *The workspace*). These tests set it directly; that it
reaches every process is tested in tests/test_host_reads_name_the_checkout.py
and tests/test_launcher_env_forwarding.py.
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
ORCH = REPO_ROOT / "orchestrator" / "leerie.py"

# ISO-8601 with second precision and a local-tz offset: e.g.
# `2026-06-03T05:07:10-05:00` or `2026-06-03T10:07:10+00:00`. The
# offset is always present because log() goes through .astimezone(),
# which never produces a naive datetime.
PREFIX_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} "
    r"\[leerie\] \[(?P<repo>[^\]]+)\] (?P<body>.*)$"
)


def _invoke_log(msg: str, name: str | None, cwd: Path) -> str:
    # Import log() out of the orchestrator module without executing main().
    # The module guards main() behind `if __name__ == "__main__":`, so a
    # plain importlib load is safe.
    script = (
        "import importlib.util, sys;"
        f"spec = importlib.util.spec_from_file_location('leerie', {str(ORCH)!r});"
        "mod = importlib.util.module_from_spec(spec);"
        "spec.loader.exec_module(mod);"
        f"mod.log({msg!r})"
    )
    env = {"PATH": "/usr/bin:/bin"}
    # Never what names the line, whatever the environment holds.
    env["USER_REPO"] = "/somewhere/a-checkout"
    if name is not None:
        env["LEERIE_LOG_NAME"] = name
    r = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stdout.rstrip("\n")


def test_log_prints_the_resolved_name(tmp_path):
    for name in ("sibling-service", "api+web"):
        m = PREFIX_RE.match(_invoke_log("hello", name=name, cwd=tmp_path))
        assert m and m.group("repo") == name
        assert m.group("body") == "hello"


@pytest.mark.parametrize("name", [None, ""])
def test_a_line_with_no_resolved_name_has_no_label(tmp_path, name):
    """A process leerie's launcher did not start has no name, and nothing
    stands in for it: no token, not its working directory's name, not a
    checkout's (#1289)."""
    cwd = tmp_path / "work"
    cwd.mkdir()
    stamp, _, rest = _invoke_log("hi", name=name, cwd=cwd).partition(" ")
    assert datetime.fromisoformat(stamp).tzinfo is not None
    assert rest == "[leerie] hi"
