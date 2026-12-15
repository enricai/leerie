"""A run on `main` ends with its checks' verdict, and a hung test ends alone.

On `main` every push cancelled the test run in progress, and the jobs no push
reached were cancelled by a bound the suite had outgrown: of 190 runs 183 were
cancelled, 7 failed and none passed, and a breakage sat on main for 13 releases
(#1257; IMPLEMENTATION §11 *CI workflows*). So a push run is never cancelled, whatever
workflow it is, and the suite is split into shards that fit the bound.

The job ran the suite serially with no per-test bound, so a suite that grew
past `timeout-minutes` and a single hung test looked the same: every leg
"cancelled", no test named (runs 41732738003, 41756388905, 41777003910's
py3.10 leg at 96%). The workflow now runs the suite on `pytest-xdist` and
bounds every test with `pytest-timeout`. These pins read the workflow's raw
text (no YAML parser: pytest and its plugins are the only dev dependencies)
and then EXECUTE the run line's options, since a flag the installed plugins
do not own is a usage error that fails the job before a test runs.
"""
from __future__ import annotations

import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "test.yml"


def _text() -> str:
    return WORKFLOW.read_text()


def _run_argv() -> list[str]:
    lines = [ln.strip() for ln in _text().splitlines()
             if re.match(r"\s*run: pytest\b", ln)]
    assert len(lines) == 1, lines
    return shlex.split(lines[0][len("run: "):])


def _install_packages() -> set[str]:
    pkgs: set[str] = set()
    for ln in _text().splitlines():
        m = re.match(r"\s*pip install (?!-r)(.*)$", ln)
        if m:
            pkgs.update(shlex.split(m.group(1)))
    return pkgs


def _option(argv: list[str], name: str) -> str | None:
    for i, tok in enumerate(argv):
        if tok == name and i + 1 < len(argv):
            return argv[i + 1]
        if tok.startswith(name + "="):
            return tok.split("=", 1)[1]
    return None


def test_the_suite_runs_on_four_workers_with_the_plugin_installed():
    argv = _run_argv()
    assert _option(argv, "-n") == "4"
    assert "pytest-xdist" in _install_packages()


def test_every_test_is_bounded_below_the_job():
    """A per-test bound at or above the job's leaves a hang to the job's
    cancel again, which names no test."""
    argv = _run_argv()
    per_test = _option(argv, "--timeout")
    assert per_test is not None and int(per_test) > 0
    assert "pytest-timeout" in _install_packages()
    job = re.search(r"^\s*timeout-minutes:\s*(\d+)", _text(), re.M)
    assert job is not None
    assert int(per_test) < int(job.group(1)) * 60


@pytest.mark.skipif(
    importlib.util.find_spec("xdist") is None
    or importlib.util.find_spec("pytest_timeout") is None,
    reason="pytest-xdist and pytest-timeout are not installed here")
def test_the_run_lines_options_are_accepted(tmp_path):
    """Execute, don't read: the run line's own options, minus coverage (a
    CI-only plugin) and `--shard` (this repository's own conftest's, executed
    with it below), against a one-test directory. An option no installed
    plugin owns exits 4 before collection."""
    argv = _run_argv()
    opts: list[str] = []
    it = iter(argv[1:])
    for tok in it:
        if tok == "tests/" or tok.startswith(("--cov", "--shard=")):
            continue
        opts.append(tok)
        if tok == "-n":
            opts.append(next(it))
    (tmp_path / "test_one.py").write_text("def test_one():\n    pass\n")
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *opts,
         "-o", "addopts=", str(tmp_path / "test_one.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 passed" in r.stdout


def _cancels(workflow: Path, event: str) -> bool:
    """Whether a newer run cancels this workflow's run in progress, for a run
    of `event`. Only the two spellings the workflows use are evaluated; any
    other fails here rather than being guessed at."""
    text = workflow.read_text()
    if not re.search(r"^\s*concurrency:", text, re.M):
        return False
    found = re.findall(r"^\s*cancel-in-progress:\s*(.+?)\s*$", text, re.M)
    assert len(found) == 1, (workflow.name, found)
    if found[0] in ("true", "false"):
        return found[0] == "true"
    m = re.fullmatch(r"\$\{\{ github\.event_name == '(\w+)' \}\}", found[0])
    assert m is not None, (workflow.name, found[0])
    return event == m.group(1)


def _runs_on(event: str) -> set[str]:
    return {p.name for p in WORKFLOWS.glob("*.y*ml")
            if re.search(rf"^  {event}:", p.read_text(), re.M)}


@pytest.mark.repo_guard
def test_no_run_on_main_is_cancelled_by_a_later_push():
    on_push = _runs_on("push")
    assert {"test.yml", "syntax.yml", "shellcheck.yml",
            "release.yml"} <= on_push
    assert {w for w in on_push if _cancels(WORKFLOWS / w, "push")} == set()


def test_a_newer_push_still_cancels_a_pull_requests_run():
    on_pr = _runs_on("pull_request")
    assert {"test.yml", "syntax.yml", "shellcheck.yml"} <= on_pr
    assert {w for w in on_pr
            if not _cancels(WORKFLOWS / w, "pull_request")} == set()


def _shards() -> list[str]:
    found = re.findall(r"^\s*shard: \[(.+)\]$", _text(), re.M)
    assert len(found) == 1, found
    return [w.strip().strip("'") for w in found[0].split(",")]


def test_cis_jobs_are_every_shard_of_one_split():
    shards = _shards()
    n = len(shards)
    assert n > 1
    assert shards == [f"{i}/{n}" for i in range(1, n + 1)]
    # The run line takes the job's own entry.
    assert _option(_run_argv(), "--shard") == "$SHARD"
    assert re.findall(r"^\s*SHARD: (.+)$", _text(), re.M) == [
        "${{ matrix.shard }}"]


# What the shards below are taken of: two small files.
COLLECTED = "tests/test_release_workflow.py", "tests/test_source_segments.py"


def _pytest(*args: str) -> subprocess.CompletedProcess[str]:
    """pytest over COLLECTED in this checkout, under its real conftest."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
         *args, *COLLECTED],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=300)


def _collected(*args: str) -> list[str]:
    r = _pytest("--collect-only", "-q", *args)
    assert r.returncode == 0, r.stdout + r.stderr
    return [ln for ln in r.stdout.splitlines() if "::" in ln]


def test_cis_shards_run_every_test_exactly_once():
    whole = _collected()
    assert len(whole) > 10
    parts = [_collected(f"--shard={s}") for s in _shards()]
    # Not vacuous: no shard is the whole, so `--shard` selects.
    assert all(0 < len(p) < len(whole) for p in parts)
    assert sorted(t for p in parts for t in p) == sorted(whole)


@pytest.mark.skipif(importlib.util.find_spec("xdist") is None,
                    reason="pytest-xdist is not installed here")
def test_a_shard_is_the_same_tests_on_xdist_workers():
    """CI runs a shard on `-n 4`, where each worker collects for itself."""
    shard = _shards()[0]
    r = _pytest("-n", "2", f"--shard={shard}", "-v")
    # Whatever each test's verdict: the subject is which tests ran.
    ran = set(re.findall(r"^\[gw\d+\].* [A-Z]+ (tests/\S+)", r.stdout, re.M))
    assert ran == set(_collected(f"--shard={shard}")), r.stdout + r.stderr


@pytest.mark.parametrize("bad", ["0/4", "5/4", "4", "a/4", "1/0"])
def test_a_shard_outside_the_split_is_refused(bad):
    r = _pytest("--collect-only", f"--shard={bad}")
    assert r.returncode == 4, r.stdout + r.stderr
    assert "is not i/n with 1 <= i <= n" in r.stderr
