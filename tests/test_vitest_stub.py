"""`tests/vitest_stub.py` reads a command line as vitest does (#1256): the
stand-ins built on it answer a change of leerie's report request the way
vitest would, with the report or with an error, never with silence."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.vitest_stub import VITEST_CLI

ECHO = VITEST_CLI + """
import json
print(json.dumps({"out": out, "tests": tests, "pat": pat, "covon": covon,
                  "cov": cov, "inc": inc}))
"""


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    exe = tmp_path / "vitest"
    exe.write_text(ECHO)
    return subprocess.run([sys.executable, str(exe), *args],
                          capture_output=True, text=True)


def _read(tmp_path: Path, *args: str) -> dict:
    got = _run(tmp_path, *args)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


@pytest.mark.parametrize("asked", [
    ["--outputFile=/r.json"],
    ["--outputFile", "/r.json"],
    ["--outputFile.json=/r.json"],
    ["--outputFile.json", "/r.json"],
])
def test_either_spelling_names_the_json_report(tmp_path, asked):
    got = _read(tmp_path, "run", "--reporter=default", "--reporter=json",
                *asked, "a.test.ts")
    assert got["out"] == "/r.json"
    assert got["tests"] == ["a.test.ts"]


def test_no_json_reporter_is_no_json_report(tmp_path):
    assert _read(tmp_path, "run", "--reporter=default",
                 "--outputFile.json=/r.json", "a.test.ts")["out"] is None


def test_an_option_vitest_does_not_have_runs_nothing(tmp_path):
    got = _run(tmp_path, "run", "--reporter=json", "--reportFile=/r.json",
               "a.test.ts")
    assert got.returncode == 1
    assert got.stdout == ""
    assert "Unknown option `--reportFile`" in got.stderr


def test_a_coverage_run_of_leeries_is_read_whole(leerie, tmp_path):
    """Leerie's own argv, not one written here."""
    argv = leerie._vitest_argv(
        Path("vitest"), ["a.test.ts", "b.test.ts"], ["a.ts", "b.ts"],
        report="/r.json", covdir="/cov", name_pattern="^adds$")
    assert _read(tmp_path, *argv[1:]) == {
        "out": "/r.json", "tests": ["a.test.ts", "b.test.ts"],
        "pat": "^adds$", "covon": True, "cov": "/cov",
        "inc": ["a.ts", "b.ts"]}
