"""Single owner of `_run_argv` extraction from the launcher.

`tests/test_launcher_state_mount.py` and `tests/test_launcher_env_forwarding.py`
both need the real `nerdctl run` argv array construction, extracted verbatim
from `leerie` rather than reproduced — the exact hazard
`tests/test_no_duplicate_launcher_blocks.py`'s docstring names by example
(`test_launcher_state_mount.py` previously shipped a stale, incomplete
reproduction of this block). Keeping one extraction function importable by
both means the two files cannot silently diverge.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"


def extract_run_argv() -> str:
    """The real `nerdctl run` argv array, with the workspace mounts and
    contract assembled just before it, lifted verbatim from the launcher. A
    harness supplies WORKSPACE_PATHS, WORKSPACE_ALIASES and
    WORKSPACE_PR_BASES."""
    src = LAUNCHER.read_text()
    m = re.search(r"(  _repo_run_args=\(\)\n.*?\n  _run_argv=\(\n.*?\n  \)\n)", src, re.DOTALL)
    assert m, "could not locate the _run_argv array in the launcher"
    return m.group(1)


def launch_helpers_span() -> str:
    """`_launch_helper` and `_launch_helpers_end`, verbatim: how the launcher
    starts and ends what it leaves running beside itself."""
    src = LAUNCHER.read_text()
    start = src.index("# --- what the launch leaves running beside itself ---")
    return src[start:src.index("# --- the leerie code this launch runs ---")]


def launch_stage_span() -> str:
    """The launcher's `$STAGE` from its sweep to its keepalive, verbatim:
    `_sweep_stale_stages`, `_stage_keepalive`, `_launch_done`, the EXIT trap
    and the directory."""
    src = LAUNCHER.read_text()
    start = src.index("_sweep_stale_stages() {")
    return src[start:src.index("# Each file is staged by its purpose")]


def launch_done_function() -> str:
    """`_launch_done`, the launch's end on every exit, verbatim."""
    src = LAUNCHER.read_text()
    start = src.index("_launch_done() {\n")
    return src[start:src.index("\n}\n", start) + 3]
