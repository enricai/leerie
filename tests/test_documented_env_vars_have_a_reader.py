"""Every environment variable the configuration reference names is read.

IMPLEMENTATION §2½ *Environment variables and `leerie.toml` keys* is the one
place an operator learns which variables to set. A row whose variable no code
reads is a setting that silently changes nothing: `LEERIE_REGION` was
documented as the Fly region after its only readers were deleted, while
`provision.sh` read an undocumented `FLY_REGION` (#1190); the same table told
operators to export the CLI's `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, which the
launcher never forwards into the container a run worker lives in.

The class guard binds each documented name to a reader in shipped code; the
behavioural tests drive `provision_machine` and assert the region that reaches
`flyctl`.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path

from tests.conftest import run_bash
from tests.test_provision_volume import (
    _make_recording_flyctl,
    _make_run_dir,
    _read_calls,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
IMPL_MD = REPO_ROOT / "docs" / "IMPLEMENTATION.md"
PROVISION_SH = REPO_ROOT / "scripts" / "remote" / "provision.sh"

_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def _documented_env_vars() -> set[str]:
    text = IMPL_MD.read_text()
    start = text.index("\n## 2½. Configuration reference\n")
    sec = text[start:text.index("\n## 3. ", start)]
    sub = sec[sec.index("### Environment variables and `leerie.toml` keys"):]
    sub = sub[:sub.index("\n### ", 10)]
    names = set()
    for line in sub.splitlines():
        m = re.match(r"\|\s*`([A-Z][A-Z0-9_]+)`\s*\|", line)
        if m:
            names.add(m.group(1))
    assert len(names) > 60, "the §2½ environment table was not found"
    return names


def _shipped_code_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_ROOT,
                         check=True, capture_output=True).stdout
    files = []
    for rel in out.decode().split("\0"):
        if not rel or rel.endswith(".md") or rel.startswith(
                ("docs/", "tests/", "prompts/", "commands/")):
            continue
        files.append(REPO_ROOT / rel)
    return files


def _python_reads(src: str) -> set[str]:
    """Names a Python file reads: a string constant equal to the name (the
    `os.environ.get("X")` form) or an identifier, never a docstring."""
    tree = ast.parse(src)
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(
                    first.value, ast.Constant):
                docstrings.add(id(first.value))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings \
                and _NAME.fullmatch(node.value):
            found.add(node.value)
        elif isinstance(node, ast.Name):
            found.add(node.id)
    return found


def _code_text_outside_comments() -> tuple[set[str], str]:
    py_names: set[str] = set()
    other: list[str] = []
    for path in _shipped_code_files():
        try:
            src = path.read_text()
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue
        if path.suffix == ".py":
            try:
                py_names |= _python_reads(src)
            except SyntaxError:
                continue
        else:
            other += [ln for ln in src.splitlines()
                      if not ln.lstrip().startswith("#")]
    return py_names, "\n".join(other)


def test_every_documented_env_var_has_a_reader():
    py_names, other = _code_text_outside_comments()
    unread = sorted(
        n for n in _documented_env_vars()
        if n not in py_names
        and not re.search(rf"(?<![A-Za-z0-9_]){n}(?![A-Za-z0-9_])", other))
    assert unread == [], (
        "IMPLEMENTATION §2½ documents variables no shipped code reads, so "
        f"setting them changes nothing: {unread}")


def _provision_regions(tmp_path: Path, regions: dict[str, str]) -> list[str]:
    """The `--region` each `flyctl` create call receives, with exactly the
    region variables `regions` names set (the host's own are unset)."""
    tmp_path = tmp_path / ("-".join(f"{k}={v}" for k, v in regions.items())
                           or "unset")
    tmp_path.mkdir()
    stub, log = _make_recording_flyctl(tmp_path)
    run_id = "feat-region-001"
    _make_run_dir(tmp_path, run_id)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "FLY_IMAGE_TAG": "registry.fly.io/leerie:test",
        "LEERIE_FLY_APP": "leerie",
        "USER_REPO": str(tmp_path / "user-repo"),
        "LEERIE_STATE_HOST_DIR": str(tmp_path / "user-repo" / ".leerie"),
        "LEERIE_RUN_ID": run_id,
        "FLY_VM_DISK_GB": "8",
        "LEERIE_MACHINE_START_TIMEOUT": "1",
    }
    exports = "".join(f"export {k}={v}\n" for k, v in regions.items())
    result = run_bash(
        "unset LEERIE_REGION FLY_REGION\n"
        f"{exports}"
        f"source {PROVISION_SH}\n"
        "wait_for_started() { return 0; }\n"
        "provision_machine\n",
        env=env,
    )
    assert result.returncode == 0, result.stderr
    calls = [c for c in _read_calls(log) if c[:2] in (
        ["volumes", "create"], ["machine", "run"])]
    assert [c[:2] for c in calls] == [["volumes", "create"],
                                      ["machine", "run"]], calls
    return [c[c.index("--region") + 1] for c in calls]


def test_leerie_region_decides_the_volume_and_machine_region(tmp_path):
    assert _provision_regions(tmp_path, {"LEERIE_REGION": "ams"}) == [
        "ams", "ams"]


def test_region_defaults_to_iad(tmp_path):
    assert _provision_regions(tmp_path, {}) == ["iad", "iad"]


def test_leerie_region_is_the_only_region_variable(tmp_path):
    """The two names disagree: only the documented one decides."""
    assert _provision_regions(
        tmp_path, {"FLY_REGION": "nrt", "LEERIE_REGION": "ams"}) == [
        "ams", "ams"]
    assert _provision_regions(tmp_path, {"FLY_REGION": "nrt"}) == [
        "iad", "iad"]
