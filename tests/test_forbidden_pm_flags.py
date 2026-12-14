"""The forbidden-command matcher reads each package manager's own flags, and
reads backslash escapes as bash does (DESIGN §9 *A command the task forbids
is denied in every spelling*; review r1 L1).

One value-option table served every manager, and it listed `-w`: npm's `-w`
is `--workspace <name>`, but pnpm's is the FLAG `--workspace-root`, so
`pnpm -w test` read as "`test` is -w's value" and ran past a forbidden
`pnpm test`. The table also missed most of pnpm's value options, there was
no reading of the scope subcommands (`pnpm recursive run test`, `yarn
workspace web test`), and an unquoted escaped blank split the word, so
`bash -c pnpm\\ test` passed `-c` only `pnpm`.

Three layers, each the review's method:
- the expected verdicts, from each tool's `--help`;
- real bash with argv-printing stubs: what bash actually hands the stub is
  the ground truth for the shell-reading cases;
- the real pnpm/npm/yarn, when installed, running a workspace whose `test`
  script prints a marker: "did `test` run" is the ground truth.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


FORBIDDEN = ["pnpm test"]

# (command, the test script runs) — from pnpm 11 / npm 11 / yarn 1 `--help`.
TABLE = [
    ("pnpm -w test", True),                 # -w is a flag in pnpm
    ("pnpm --workspace-root test", True),
    ("pnpm -w build", False),
    ("npm -w web test", True),              # ...and takes a value in npm
    ("npm -w test build", False),           # `test` is the workspace name
    ("pnpm recursive run test", True),
    ("pnpm multi run test", True),
    ("pnpm m run test", True),
    ("pnpm recursive --filter web run test", True),
    ("pnpm --filter-prod web test", True),
    ("pnpm --workspace-concurrency 1 -r test", True),
    ("pnpm --resume-from web -r test", True),
    ("pnpm --test-pattern x -r test", True),
    ("pnpm --changed-files-ignore-pattern x -r test", True),
    ("pnpm run --filter web test", True),
    ("pnpm run --filter test build", False),
    ("npm --script-shell bash test", True),
    ("npm run --workspace web test", True),
    ("yarn workspace web test", True),
    ("yarn workspace web run test", True),
    ("yarn workspace test build", False),   # `test` is the workspace name
    ("yarn workspaces run test", True),
    ("yarn workspaces foreach -A run test", True),
    ("yarn --cwd web test", True),
    ("bun --cwd web test", True),
    ("bash -c pnpm\\ test", True),
    ("sh -c pnpm\\ \\ test", True),
    ("bash -c 'pnpm test'", True),
    ("pnpm te\\\nst", True),                # backslash-newline is removed
    ("pnpm build \\\n  && pnpm test", True),
    ("pnpm\\ test", False),                 # one word: no such command
]


@pytest.mark.parametrize("cmd,runs", TABLE)
def test_matcher_reads_each_managers_own_flags(leerie, cmd, runs):
    assert bool(leerie._forbidden_command_hit(cmd, FORBIDDEN)) is runs


# --- real bash, argv-printing stubs ------------------------------------------

STUB_CASES = [
    "bash -c pnpm\\ test",
    "sh -c pnpm\\ \\ test",
    "bash -c 'pnpm test'",
    "bash -c \"pnpm\\ test\"",
    "env FOO=1 pnpm test",
    "timeout 30 pnpm test",
    "true && pnpm\\ test",
    "pnpm\\ test",
    "pnpm te\\\nst",
    "pnpm build \\\n  test",
    "echo pnpm\\ test",
    "bash -c 'echo pnpm test'",
]


@pytest.mark.parametrize("cmd", STUB_CASES)
def test_shell_reading_matches_real_bash(leerie, tmp_path, cmd):
    """Ground truth is what real bash hands an argv-printing `pnpm` stub:
    the matcher hits exactly when the stub was run with `test` as its
    first argument (the shape of the forbidden command)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "argv.log"
    stub = bin_dir / "pnpm"
    stub.write_text("#!/bin/sh\nprintf '%s\\037' \"$@\" >> \"$ARGV_LOG\"\n"
                    "printf '\\n' >> \"$ARGV_LOG\"\n")
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "ARGV_LOG": str(log)}
    subprocess.run(["bash", "-c", cmd], env=env, capture_output=True,
                   timeout=60, check=False, cwd=str(tmp_path))
    calls = ([line.split("\037")[:-1] for line in
              log.read_text().splitlines()] if log.exists() else [])
    ran_test = any(c[:1] == ["test"] for c in calls)
    assert bool(leerie._forbidden_command_hit(cmd, FORBIDDEN)) is ran_test, (
        cmd, calls)


# --- the real package managers -----------------------------------------------

REAL_CASES = [
    "pnpm test", "pnpm -w test", "pnpm -w build", "pnpm -r test",
    "pnpm recursive run test", "pnpm m run test", "pnpm --filter x test",
    "pnpm --filter-prod x test", "pnpm --workspace-concurrency 1 -r test",
    "pnpm --resume-from x -r test", "pnpm run --filter x test",
    "pnpm run --filter x build", "npm test", "npm -w x test",
    "npm --script-shell sh test", "npm run --workspace x test",
    "npm run build", "yarn test", "yarn workspace x test",
    "yarn workspace x run test", "yarn workspaces run test", "yarn build",
    "bash -c pnpm\\ test",
]


def _workspace(root: Path) -> None:
    def w(rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    scripts = {"test": "echo RAN-TEST", "build": "echo RAN-BUILD"}
    w("package.json", json.dumps({"name": "root", "version": "1.0.0",
                                  "private": True,
                                  "workspaces": ["packages/*"],
                                  "scripts": scripts}))
    w("pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n")
    w("packages/x/package.json", json.dumps(
        {"name": "x", "version": "1.0.0", "scripts": scripts}))


@pytest.mark.skipif(not all(shutil.which(t) for t in ("pnpm", "npm", "yarn")),
                    reason="pnpm, npm and yarn are not all installed")
def test_matcher_agrees_with_the_real_package_managers(leerie, tmp_path):
    root = tmp_path / "ws"
    _workspace(root)
    env = {**os.environ, "npm_config_cache": str(tmp_path / "npm-cache"),
           "npm_config_update_notifier": "false",
           "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"}
    wrong = []
    for cmd in REAL_CASES:
        r = subprocess.run(["bash", "-c", cmd], cwd=str(root), env=env,
                           capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL, check=False)
        ran = "RAN-TEST" in r.stdout + r.stderr
        if bool(leerie._forbidden_command_hit(cmd, FORBIDDEN)) is not ran:
            wrong.append((cmd, ran, (r.stdout + r.stderr)[-300:]))
    assert not wrong, wrong


# --- every version of pnpm's binary fallback is read --------------------------
# (DESIGN §9 *Every version of a tool is read*.) pnpm 11.21 reads no option
# value on the way to a binary (`pnpm -C vitest x` runs `vitest x` inside
# `vitest/`, `pnpm --dir . vitest` runs `.`, `-r`/`--filter` run scripts
# only); pnpm 12.29 reads them (`pnpm --dir . vitest x` runs `vitest x`) and
# runs the binary per selected package. The matcher read pnpm 11 alone, so a
# forbidden runner ran on pnpm 12 (#1239). Ground truth: an argv-printing
# `vitest` in each package's `node_modules/.bin` and in a directory named
# `vitest`, reached through real bash. Each major version's verdicts are
# pinned in the fixture; the live check re-measures the installed pnpm.

PNPM_FIXTURE = json.loads((Path(__file__).parent / "fixtures"
                           / "forbid_runner_options.json").read_text())[
    "pnpm binary fallback"]

_PNPM_STUB = ("#!/bin/sh\nprintf '%s\\037' \"${PWD#$WS_ROOT}\" vitest \"$@\""
              " >> \"$ARGV_LOG\"\nprintf '\\n' >> \"$ARGV_LOG\"\n")


def _pnpm_fallback_ws(root: Path) -> None:
    def w(rel: str, text: str, mode: int | None = None) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
        if mode:
            (root / rel).chmod(mode)
    w("package.json", json.dumps({"name": "root", "private": True,
                                  "scripts": {"test": "echo RAN-TEST"}}))
    w("pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n")
    w("packages/a/package.json", json.dumps(
        {"name": "a", "scripts": {"test": "echo RAN-TEST"}}))
    w("vitest/package.json", json.dumps({"name": "v"}))
    for d in ("", "packages/a/", "vitest/"):
        w(f"{d}node_modules/.bin/vitest", _PNPM_STUB, 0o755)


def _pnpm_ran(root: Path, cmd: str, log: Path, env: dict) -> list[dict]:
    log.write_text("")
    subprocess.run(["bash", "-c", cmd], cwd=str(root), env=env,
                   capture_output=True, text=True, timeout=120,
                   stdin=subprocess.DEVNULL, check=False)
    out = []
    for line in log.read_text().splitlines():
        cwd, *argv = line.split("\037")[:-1]
        out.append({"cwd": cwd.lstrip("/") or ".", "argv": argv})
    return out


def test_pnpm_value_table_keeps_its_value_options(leerie):
    """`-C`/`--dir`/`-F`/`--filter` do take a value on the way to a command
    or script (`pnpm -C packages/a test` runs a's `test`); `-w`/`-r` never
    do."""
    t = leerie._FORBID_PM_VALUE_OPTS["pnpm"]
    assert {"-C", "--dir", "-F", "--filter", "--filter-prod"} <= t
    assert not t & {"-w", "--workspace-root", "-r", "--recursive"}
    assert leerie._FORBID_PNPM_SCRIPT_ONLY_OPTS == frozenset({
        "-r", "--recursive", "-F", "--filter", "--filter-prod"})


def _ran_by_any_version(case: dict) -> list[list[str]]:
    out: list[list[str]] = []
    for ran in case["ran"].values():
        out += [r["argv"] for r in ran if r["argv"] not in out]
    return out


def test_fixture_pins_both_pnpm_generations():
    """The versions differ on the cases #1239 found: a fixture holding one
    version alone is the defect again."""
    by = {c["command"]: c["ran"] for c in PNPM_FIXTURE["cases"]}
    assert set(by["pnpm --dir . vitest x"]) == {"11", "12"}
    assert by["pnpm --dir . vitest x"]["11"] == []
    assert by["pnpm --dir . vitest x"]["12"] == [
        {"argv": ["vitest", "x"], "cwd": "."}]
    assert by["pnpm -C vitest x"]["11"] == [
        {"argv": ["vitest", "x"], "cwd": "vitest"}]
    assert by["pnpm -C vitest x"]["12"] == []


@pytest.mark.parametrize("case", PNPM_FIXTURE["cases"],
                         ids=[c["command"] for c in PNPM_FIXTURE["cases"]])
def test_pnpm_binary_reading_matches_the_real_pnpm(leerie, case):
    """Every argv any measured pnpm ran is one the matcher reads, and the
    matcher reads `vitest` as the binary only where some version ran it."""
    ran = _ran_by_any_version(case)
    reads = leerie._forbidden_argvs(case["command"])
    for argv in ran:
        assert argv in reads, (case, reads)
    as_binary = [r for r in reads if r[:1] == ["vitest"]]
    assert sorted(as_binary) == sorted(ran), (case, reads)
    hit = bool(leerie._forbidden_command_hit(
        case["command"], [{"command": "vitest", "scope": "any"}]))
    assert hit is bool(ran), case


@pytest.mark.parametrize("cmd,argv", [
    ("pnpm --dir . vitest x", ["vitest", "x"]),
    ("pnpm -C . vitest x", ["vitest", "x"]),
    ("pnpm -C . -- vitest y", ["vitest", "y"]),
    ("pnpm --dir packages/a vitest x", ["vitest", "x"]),
    ("pnpm -r vitest x", ["vitest", "x"]),
    ("pnpm --filter a vitest x", ["vitest", "x"]),
    ("pnpm recursive vitest x", ["vitest", "x"]),
    ("pnpm --reporter default vitest x", ["vitest", "x"])])
def test_forbidden_vitest_through_pnpm_12_options_is_refused(
        leerie, cmd, argv):
    """pnpm 12 runs `argv` for each of these (the fixture's "12"
    verdicts); a task that forbids vitest refuses them (#1239)."""
    assert leerie._forbidden_command_hit(
        cmd, [{"command": "vitest", "scope": "any"}])
    assert argv in leerie._forbidden_argvs(cmd)


@pytest.mark.skipif(shutil.which("pnpm") is None, reason="pnpm not installed")
def test_pinned_pnpm_fallback_still_matches_the_real_pnpm(leerie, tmp_path):
    """The installed pnpm, whatever its version, runs only argvs the matcher
    reads; and when its major version is pinned, the pin is its own."""
    root = tmp_path / "ws"
    _pnpm_fallback_ws(root)
    log = tmp_path / "argv.log"
    env = {**os.environ, "ARGV_LOG": str(log), "WS_ROOT": str(root),
           "npm_config_update_notifier": "false", "CI": "1",
           "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"}
    version = subprocess.run(
        ["pnpm", "--version"], cwd=str(root), env=env, capture_output=True,
        text=True, timeout=120, stdin=subprocess.DEVNULL,
        check=True).stdout.strip()
    major = version.split(".")[0]
    unread, drift = [], []
    for case in PNPM_FIXTURE["cases"]:
        ran = _pnpm_ran(root, case["command"], log, env)
        reads = leerie._forbidden_argvs(case["command"])
        unread += [(case["command"], r["argv"]) for r in ran
                   if r["argv"] not in reads]
        if major in case["ran"] and ran != case["ran"][major]:
            drift.append((case["command"], case["ran"][major], ran))
    assert not unread, (version, unread)
    assert not drift, (version, drift)
