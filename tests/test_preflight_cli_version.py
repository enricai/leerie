"""Preflight CLI version-check coupling tests.

Leerie's worker invocation requires `--json-schema`, which is only
present in the `claude` CLI from v2.1.22 onward, and `--tools`, which honours
`Grep`/`Glob` on a native build only from v2.1.162 (DESIGN §12 *A worker's
tool surface is its grant*), so the floor is v2.1.162. A too-old CLI used to
surface as a cryptic "unknown option '--json-schema'" inside the smoke-
test error path. `_check_claude_cli_version()` replaces that with a
specific actionable error.

`_parse_claude_version()`, a pure function, is tested on its own: it
extracts versions and falls through on garbage. The check is tested by
running it, and its place by running `preflight()` with `skip_smoke`: a stub
`claude` below the floor stops it, one at the floor does not.
"""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from tests.conftest import fake_run_state


# --- behavioral tests on _parse_claude_version ----------------------------

def test_parse_version_typical_native_output(leerie):
    assert leerie._parse_claude_version("2.1.150 (Claude Code)\n") == (2, 1, 150)


def test_parse_version_at_minimum(leerie):
    assert leerie._parse_claude_version("2.1.162 (Claude Code)") == (2, 1, 162)


def test_parse_version_old_v1(leerie):
    assert leerie._parse_claude_version("1.0.72 (Claude Code)") == (1, 0, 72)


def test_parse_version_empty_string(leerie):
    assert leerie._parse_claude_version("") is None


def test_parse_version_none(leerie):
    assert leerie._parse_claude_version(None) is None


def test_parse_version_unrecognized_text(leerie):
    """Falls through (not closed) so the live smoke test can handle exotic
    CLI builds. Failing closed on a regex is the worse failure mode."""
    assert leerie._parse_claude_version("hello world") is None


def test_parse_version_extra_whitespace(leerie):
    assert leerie._parse_claude_version("   2.1.143  ") == (2, 1, 143)


# --- ordering comparison sanity (the actual gate logic) -------------------

def test_min_claude_cli_constant_value(leerie):
    """The floor is documented at v2.1.162 in DESIGN/IMPLEMENTATION and in
    the source comment. Bumping it is intentional, not incidental — this
    test catches accidental edits."""
    assert leerie.MIN_CLAUDE_CLI == (2, 1, 162)


def test_old_version_below_floor(leerie):
    assert leerie._parse_claude_version("1.0.72") < leerie.MIN_CLAUDE_CLI


def test_boundary_version_at_floor(leerie):
    assert leerie._parse_claude_version("2.1.162") == leerie.MIN_CLAUDE_CLI


def test_new_version_above_floor(leerie):
    assert leerie._parse_claude_version("2.1.333") > leerie.MIN_CLAUDE_CLI


# --- behavioral tests on _check_claude_cli_version() itself ---------------

def _stub_claude(tmp_path, monkeypatch, *, version_line: str | None,
                  sleep_forever: bool = False):
    """Put a fake `claude` executable on PATH that prints `version_line` (or
    hangs, for the timeout case) in response to `--version`."""
    stub = tmp_path / "claude"
    if sleep_forever:
        stub.write_text("#!/bin/sh\nsleep 3600\n")
    else:
        stub.write_text(f"#!/bin/sh\nprintf '%s\\n' '{version_line}'\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{__import__('os').pathsep}"
                        f"{__import__('os').environ.get('PATH', '')}")


def test_check_cli_version_dies_on_too_old_cli(leerie, tmp_path, monkeypatch):
    _stub_claude(tmp_path, monkeypatch, version_line="1.0.72 (Claude Code)")
    with pytest.raises(SystemExit):
        leerie._check_claude_cli_version()


def test_check_cli_version_too_old_message_names_the_floor(
        leerie, tmp_path, monkeypatch, capsys):
    _stub_claude(tmp_path, monkeypatch, version_line="1.0.72 (Claude Code)")
    with pytest.raises(SystemExit):
        leerie._check_claude_cli_version()
    err = capsys.readouterr().err
    assert "1.0.72" in err
    assert "2.1.162" in err
    assert "--json-schema" in err
    assert "--tools" in err


def test_check_cli_version_passes_on_new_enough_cli(leerie, tmp_path, monkeypatch):
    _stub_claude(tmp_path, monkeypatch, version_line="2.1.333 (Claude Code)")
    # Must not raise.
    leerie._check_claude_cli_version()


def test_check_cli_version_passes_at_exact_floor(leerie, tmp_path, monkeypatch):
    _stub_claude(tmp_path, monkeypatch, version_line="2.1.162 (Claude Code)")
    leerie._check_claude_cli_version()


def test_check_cli_version_defers_on_unrecognized_output(leerie, tmp_path, monkeypatch):
    """An unparseable `--version` string falls through to the live smoke
    test rather than failing closed on a regex miss."""
    _stub_claude(tmp_path, monkeypatch, version_line="not a version at all")
    leerie._check_claude_cli_version()


def test_check_cli_version_dies_on_timeout(leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(
        leerie.subprocess, "run",
        lambda *a, **k: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(cmd=["claude", "--version"], timeout=30)))
    with pytest.raises(SystemExit):
        leerie._check_claude_cli_version()


# --- where preflight() runs it --------------------------------------------

def _preflight(leerie, tmp_path, monkeypatch) -> None:
    """`preflight()` under `--skip-smoke`, its checks of this host (signal
    disposition, free disk) answered."""
    monkeypatch.setattr(leerie, "_sigchld_is_ignored", lambda: False)
    monkeypatch.setattr(leerie, "_disk_free_ratio", lambda _path: 0.9)
    st = fake_run_state(tmp_path / "state", data={})
    asyncio.run(leerie.preflight(st.run_dir, skip_smoke=True, st=st, caps={}))


def test_preflight_stops_on_an_old_cli_though_the_smoke_test_is_skipped(
        leerie, tmp_path, monkeypatch, capsys):
    """`--skip-smoke` skips the live model call (auth + a turn), not local
    CLI sanity: without the check there a stale CLI surfaces as a cryptic
    'unknown option --json-schema' from the first worker."""
    _stub_claude(tmp_path, monkeypatch, version_line="1.0.72 (Claude Code)")
    with pytest.raises(SystemExit):
        _preflight(leerie, tmp_path, monkeypatch)
    err = capsys.readouterr().err
    assert "claude CLI 1.0.72 is too old" in err
    assert "2.1.162" in err


def test_preflight_passes_at_the_floor(leerie, tmp_path, monkeypatch):
    """Anti-vacuity: what stops the run above is the version alone."""
    _stub_claude(tmp_path, monkeypatch, version_line="2.1.162 (Claude Code)")
    _preflight(leerie, tmp_path, monkeypatch)
