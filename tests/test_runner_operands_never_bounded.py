"""A scoped command's operands are never bounded by the kernel's argument
limit, a command is never split into several runs, and a command that could
not be started is a typed gap, never clean (DESIGN §8 *A scoped command's
operands are never bounded by the kernel's argument limit, and a command is
never split into several runs*, §9 *A command that could not be started is
no verdict*; #519, #558).

Everything runs on the real path — real git, a real pytest (and a real
vitest where one is installed), `_measure_axes` → `_measure_blt` →
`_run_streaming`, confined — with only `claude_p` stubbed, and it is never
reached.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import relocate_into_run_repo, run_git_out as _git
from tests.conftest import per_repo
from tests.model_time import HANG_SEC

CMD = "python3 -m pytest -q -p no:cacheprovider tests"
RUN_ID = "fix-001-abcdef"
SENTINEL = ("def test_value():\n"
            "    assert 'VALUE = 1' in open('pkg/core.py').read()\n")
PASSING = "def test_ok():\n    assert open('pkg/core.py').read()\n"


def _paths(n: int, length: int, ext: str = ".py",
           prefix: str = "tests") -> list[str]:
    """`n` test file paths of exactly `length` characters each: past what
    one file name may hold, the rest is a directory of their own."""
    out = []
    for i in range(n):
        head = f"{prefix}/c{i % 40:02d}/"
        name = f"test_{i:05d}_"
        pad = length - len(head) - len(name) - len(ext)
        assert pad >= 1, (length, head)
        if pad > 200:
            head += "d" * (pad - 201) + "/"
            pad = 200
        path = head + name + "x" * pad + ext
        assert len(path) == length
        assert all(len(part) <= 255 for part in path.split("/"))
        out.append(path)
    return out


def _world(leerie, tmp_path, monkeypatch, n: int, length: int, *,
           cmd: str = CMD, config: str | None = None, forbid=None,
           write=None, sentinel_at: int | None = None,
           extra_setup=None):
    """A repository whose `n` coupled test files (each names the production
    file it reads, so every one is coupled to its change) are `length`
    characters long; the run's commit makes one of them fail. The task
    forbids the whole suite, so the tests axis is the scoped replacement
    over the coupled files (DESIGN §9 *A command the task forbids*)."""
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)

    async def no_claude(*a, **k):
        raise AssertionError("claude_p must not be reached")
    monkeypatch.setattr(leerie, "claude_p", no_claude)
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "config.toml").write_text(
        config if config is not None else f'test = "{cmd}"\n')
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "core.py").write_text("VALUE = 1\n")
    # A test coupled to no change here, outside the `tests` root the
    # control runs: the replacement is never the whole suite, which a
    # forbid refuses (#591).
    (repo / "pkg" / "other.py").write_text("OTHER = 1\n")
    (repo / "checks").mkdir()
    (repo / "checks" / "test_other.py").write_text(
        "import os, sys\n"
        "sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n"
        "from pkg import other\n\n\ndef test_other():\n"
        "    assert other.OTHER == 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(
        ".leerie/runs/\n__pycache__/\nnode_modules/\n")
    if extra_setup is not None:
        extra_setup(repo)
    files = (write or _write_pytest)(repo, n, length)
    sentinel = files[n // 2 if sentinel_at is None else sentinel_at]
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-qb", f"leerie/runs/{RUN_ID}")
    (repo / "pkg" / "core.py").write_text("VALUE = 2\n")
    _git(repo, "commit", "-qam", "change that breaks one test")
    _git(repo, "checkout", "-q", "main")
    root = repo / ".leerie"
    run_dir = root / "runs" / RUN_ID
    (run_dir / "logs").mkdir(parents=True)
    staging = leerie._staging_path(run_dir)
    _git(repo, "worktree", "add", "-q", str(staging), f"leerie/runs/{RUN_ID}")
    st = leerie.State(root, RUN_ID)
    st.data = {"task": "x", **per_repo(working_branch="main"),
               "conformance": {"_baseline": {"sha": base}},
               "baseline_failing_ids": [], "subtask_status": {"a": "done"},
               "required_items": [{"item": "change VALUE"}],
               "process_constraints": {"forbidden_commands": [
                   cmd if forbid is None else forbid]}}
    st.repo_root = repo
    st.save()
    relocate_into_run_repo(leerie, st)
    caps = {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0}
    return st, staging, run_dir, caps, files, sentinel


def _write_pytest(repo: Path, n: int, length: int) -> list[str]:
    files = _paths(n, length)
    for i, rel in enumerate(files):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(SENTINEL if i == n // 2 else PASSING)
    return files


def _measure(leerie, st, staging, run_dir, caps, cmd: str = CMD) -> dict:
    return asyncio.run(leerie._measure_axes(
        str(staging), {"tests": cmd}, st, caps,
        log_path=run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="probe", log_prefix="probe",
        failing_ids_axes={"tests"}, carry=False, memo=False))["tests"]


def _spy_reports(leerie, monkeypatch) -> list[list[dict] | None]:
    """Every report `_measure_axes` reads, as its cases: observed, never
    replaced."""
    seen: list[list[dict] | None] = []
    real = leerie._read_axis_report

    def spy(st, tree, res, request):
        got = real(st, tree, res, request)
        seen.append(got)
        return got
    monkeypatch.setattr(leerie, "_read_axis_report", spy)
    return seen


def _control(leerie, staging: Path) -> list[dict]:
    """The same tests run once over their root directory — one operand, no
    split — read by leerie's own report parser."""
    report = staging.parent / "control.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p",
                    "no:cacheprovider", "tests", f"--junitxml={report}"],
                   cwd=staging, capture_output=True, check=False)
    cases = leerie._runner_report_cases("junit", report.read_bytes(),
                                        str(staging))
    report.unlink()
    return cases


# --- the long form of the one launch gate -----------------------------------

def test_a_command_that_fits_is_launched_exactly_as_before(leerie):
    cmd = "python3 -m pytest -q " + "t/a.py " * 100
    assert leerie._blt_shell_argv(cmd, []) == ["bash", "-c", cmd]
    edge = "x" * (leerie._ARGV_STRING_MAX - 1)
    assert leerie._blt_shell_argv(edge, []) == ["bash", "-c", edge]


def test_a_long_command_runs_whole_in_one_shell(leerie, tmp_path):
    """Past one argv string: every string under the kernel's bound, the
    pieces the command itself, and real bash runs it as `bash -c` would —
    `$0`, no positional parameters, quoting, multibyte text, a here-document
    and the exit status — with none of the loader's names left."""
    blob = ("é'\"$HOME`x` " * 30000)
    cmd = ("printf '%s|%s|%s|%s|' \"$0\" \"$#\" \"${__leerie_cmd-unset}\" "
           "\"${__leerie_p-unset}\"\n"
           "cat <<'EOF' | sha256sum | cut -c1-64\n" + blob + "\nEOF\n"
           "exit 7")
    assert len(os.fsencode(cmd)) > leerie._argv_string_max()
    argv = leerie._blt_shell_argv(cmd, [])
    assert argv[:4] == ["bash", "-c", leerie._LONG_COMMAND_LOADER, "bash"]
    assert "".join(argv[4:]) == cmd
    assert all(len(os.fsencode(x)) < leerie._argv_string_max() for x in argv)
    r = subprocess.run(argv, capture_output=True, cwd=tmp_path)
    assert r.returncode == 7, r.stderr[-300:]
    want = hashlib.sha256((blob + "\n").encode()).hexdigest()
    assert r.stdout.decode() == f"bash|0|unset|unset|{want}\n"


def test_the_forbidden_check_reads_the_whole_long_command(leerie):
    cmd = "npm test -- " + " ".join(f"t/{i:06d}_{'y' * 80}.js"
                                    for i in range(2000))
    assert len(cmd.encode()) > leerie._argv_string_max()
    with pytest.raises(leerie.ForbiddenByTask):
        leerie._blt_shell_argv(cmd, ["npm test"])


def test_the_bound_is_the_kernels_per_argument_limit(leerie):
    # Linux: 32 pages (131,072 bytes with 4 KiB pages).
    page = os.sysconf("SC_PAGE_SIZE")
    assert leerie._argv_string_max() == min(32 * page,
                                            os.sysconf("SC_ARG_MAX"))
    assert leerie._ARGV_STRING_MAX == leerie._argv_string_max()


# --- large selections are measured, exactly ----------------------------------

@pytest.mark.parametrize("length", [45, 60, 90])
def test_a_selection_past_the_limit_is_measured_exactly(
        leerie, tmp_path, monkeypatch, length):
    st, staging, run_dir, caps, files, sentinel = _world(
        leerie, tmp_path, monkeypatch, 3000, length)
    whole = leerie._acceptance_cmd(st, files, str(staging))
    assert len(whole.encode()) > leerie._argv_string_max(), (
        "the fixture must be past the kernel's limit")
    seen = _spy_reports(leerie, monkeypatch)
    runs = _spy_runs(leerie, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert rec["measured"] is True and rec["passed"] is False, rec.get(
        "summary")
    assert runs == [rec["command"]]
    coupled = rec["scoped_replacement"]["files"]
    assert sorted(coupled) == sorted(files)
    assert rec["command"] == leerie._acceptance_cmd(st, coupled, str(staging))
    control = _control(leerie, staging)
    want_failing = sorted(c["id"] for c in control
                          if c["status"] in ("failed", "load_error"))
    assert len(want_failing) == 1
    assert rec["failing_ids"] == want_failing
    assert rec["failing_id_files"] == {want_failing[0]: sentinel}
    # One run of the runner, one report: the control's cases, none dropped
    # and none run twice.
    assert len(seen) == 1
    ids = [c["id"] for part in seen for c in part]
    assert len(ids) == len(set(ids)) == 3000
    assert sorted(ids) == sorted(c["id"] for c in control)
    by_file = {c["file"] for part in seen for c in part}
    assert by_file == set(files)


def test_a_selection_within_the_limit_runs_as_one_command(
        leerie, tmp_path, monkeypatch):
    st, staging, run_dir, caps, files, sentinel = _world(
        leerie, tmp_path, monkeypatch, 40, 90)
    runs = _spy_runs(leerie, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps)
    whole = leerie._acceptance_cmd(
        st, rec["scoped_replacement"]["files"], str(staging))
    assert runs == [whole] == [rec["command"]]
    assert (rec["measured"], rec["passed"]) == (True, False)
    (fid,) = rec["failing_ids"]
    assert rec["failing_id_files"] == {fid: sentinel}


# --- far leaks: one run's verdict, never several runs' ----------------------

FAR_N, FAR_LEN = 1600, 90
FAR_OK = "def test_ok():\n    assert open('pkg/core.py').read()\n"
FAR_FIRST = ("import os\n"
             "def test_first():\n"
             "    assert open('pkg/core.py').read()\n"
             "    os.environ['FAR_LEAK'] = '1'\n")
FAR_LAST = {
    # The first file's state breaks the last: one run is red.
    "pollution": ("import os\n"
                  "def test_last():\n"
                  "    assert open('pkg/core.py').read()\n"
                  "    assert 'FAR_LEAK' not in os.environ\n"),
    # The last file needs the first's state: one run is green.
    "dependency": ("import os\n"
                   "def test_last():\n"
                   "    assert open('pkg/core.py').read()\n"
                   "    assert os.environ.get('FAR_LEAK') == '1'\n")}


def _far_writer(shape: str) -> Callable[[Path, int, int], list[str]]:
    def write(repo: Path, n: int, length: int) -> list[str]:
        files = _paths(n, length)
        for i, rel in enumerate(files):
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(FAR_FIRST if i == 0 else FAR_LAST[shape]
                         if i == n - 1 else FAR_OK)
        return files
    return write


def _single_run(leerie, staging: Path, files: list[str]) -> tuple[int, list]:
    """One run of the runner over every file, as from a terminal: an exec
    argv (no shell, so no one string carries the operands), read by
    leerie's own report parser."""
    report = staging.parent / "single.xml"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p",
                        "no:cacheprovider", f"--junitxml={report}", *files],
                       cwd=staging, capture_output=True, check=False)
    cases = leerie._runner_report_cases("junit", report.read_bytes(),
                                        str(staging))
    report.unlink()
    return r.returncode, sorted(c["id"] for c in cases
                                if c["status"] in ("failed", "load_error"))


def _spy_runs(leerie, monkeypatch) -> list[str]:
    """Every command `_measure_blt` runs: observed, never replaced."""
    runs: list[str] = []
    real = leerie._measure_blt

    async def spy(axis, cmd, tree, **kw):
        runs.append(cmd)
        return await real(axis, cmd, tree, **kw)
    monkeypatch.setattr(leerie, "_measure_blt", spy)
    return runs


def _far_world(leerie, tmp_path, monkeypatch, shape: str
               ) -> tuple[object, Path, Path, dict, list[str], int, list[str]]:
    st, staging, run_dir, caps, files, _s = _world(
        leerie, tmp_path, monkeypatch, FAR_N, FAR_LEN,
        write=_far_writer(shape), sentinel_at=1)
    whole = leerie._acceptance_cmd(st, files, str(staging))
    assert len(os.fsencode(whole)) > leerie._argv_string_max(), (
        "the fixture must be past the kernel's per-string limit")
    rc, failing = _single_run(leerie, staging, files)
    # The shapes are what they claim: red in one run, or green in one run.
    assert (rc != 0, len(failing)) == ((True, 1) if shape == "pollution"
                                       else (False, 0))
    return st, staging, run_dir, caps, files, rc, failing


@pytest.mark.parametrize("shape", ["pollution", "dependency"])
def test_a_far_leak_is_measured_as_one_run_measures_it(
        leerie, tmp_path, monkeypatch, shape):
    st, staging, run_dir, caps, files, rc, failing = _far_world(
        leerie, tmp_path, monkeypatch, shape)
    runs = _spy_runs(leerie, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert rec["measured"] is True, rec.get("summary")
    assert rec["passed"] is (rc == 0)
    assert rec["failing_ids"] == failing
    assert runs == [rec["command"]]
    assert sorted(rec["scoped_replacement"]["files"]) == sorted(files)


@pytest.mark.parametrize("shape", ["pollution", "dependency"])
def test_a_far_leak_rerun_captures_what_one_run_reports(
        leerie, tmp_path, monkeypatch, shape):
    """B*'s reruns and discovery (`_capture_failing_test_ids`): the same
    one run, through the same gate's long form."""
    st, staging, run_dir, caps, files, rc, failing = _far_world(
        leerie, tmp_path, monkeypatch, shape)
    launched: list[list[str]] = []
    real = leerie._blt_shell_argv

    def spy(cmd, forbidden, **kw):
        argv = real(cmd, forbidden, **kw)
        launched.append(argv)
        return argv
    monkeypatch.setattr(leerie, "_blt_shell_argv", spy)
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(staging), CMD, st, caps, label="far",
        log_path=run_dir / "logs" / "c.log", timeout=600, files=files))
    assert got is not None
    assert got["ids"] == failing
    assert len(got["passed"]) == FAR_N - len(failing)
    long_form = [a for a in launched if a[2] == leerie._LONG_COMMAND_LOADER]
    assert len(long_form) == 1


# --- a raise is typed, never clean -------------------------------------------

def _green(cmd: str) -> dict:
    return {"tests": {"ran": True, "measured": True, "passed": True,
                      "command": cmd, "summary": ""}}


def _baselines(cmd: str) -> list[dict]:
    return [{"red_axes": [], "axes": _green(cmd)},
            {"red_axes": ["tests"], "axes": {"tests": {
                "ran": True, "measured": True, "passed": False,
                "command": cmd, "summary": "1 failed"}}}]


def _assert_typed_gap(leerie, rec: dict) -> None:
    assert rec["unmeasured_reason"] == "launch_failed"
    assert (rec["ran"], rec["measured"], rec["passed"]) == (False, False, None)
    assert leerie._axis_attempted(rec)
    for baseline in _baselines(rec["command"]):
        assert leerie._conformance_clean({"tests": rec}, baseline) is False
        assert leerie._conformance_round_needed({"tests": rec}, baseline)
    for pre in (_green(rec["command"]), _baselines(rec["command"])[1]["axes"]):
        (line,) = leerie._round_axis_regressions(pre, {"tests": rec})
        assert line.startswith("tests: measured before your changes this "
                               "round and could not be started after them")
    text = leerie._unmeasured_reason_text(rec)
    assert text.startswith("the command could not be started")
    assert rec["summary"].split(":")[0] in text
    (res,) = leerie._summarize_residuals({"tests": rec})
    assert "could not be started" in res
    blt = leerie._format_blt_results_section({"tests": rec}, "subtask")
    (line,) = [x for x in blt.splitlines() if x.startswith("- tests:")]
    assert "not applicable" not in line and "could not be started" in line


def test_an_over_limit_launch_is_typed_with_a_green_or_red_baseline(
        leerie, tmp_path, monkeypatch):
    """E2BIG, forced by lifting leerie's bound past the kernel's: the record is
    a typed gap, never clean, and the tree that ships names the reason."""
    st, staging, run_dir, caps, files, _s = _world(
        leerie, tmp_path, monkeypatch, 3000, 60)
    # The long form off: the command is one argv string past the kernel's
    # bound, so its launch fails `E2BIG`.
    monkeypatch.setattr(leerie, "_ARGV_STRING_MAX", 10 ** 9)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert "Argument list too long" in rec["summary"]
    _assert_typed_gap(leerie, rec)
    asyncio.run(leerie._refresh_shipping_test_id_diff(
        run_dir, st, caps, label="test-id-diff-final"))
    (why,) = leerie._unmeasured_on_shipping_tree(st)
    assert ("did not produce a measurement: the command could not be "
            "started (OSError: [Errno 7] Argument list too long") in why


def test_a_missing_working_directory_is_typed(leerie, tmp_path):
    rec = asyncio.run(leerie._measure_blt(
        "tests", "true", str(tmp_path / "gone"),
        grants=leerie.WorkerGrants((), ()), timeout=HANG_SEC,
        log_path=tmp_path / "m.log", verbosity="quiet", forbidden=[]))
    assert rec["summary"].startswith("FileNotFoundError")
    _assert_typed_gap(leerie, rec)


def test_a_shim_that_cannot_exec_is_typed(leerie, tmp_path, monkeypatch):
    """The confinement shim's interpreter is gone: the launch raises."""
    monkeypatch.setattr(leerie.sys, "executable", str(tmp_path / "no-python"))
    rec = asyncio.run(leerie._measure_blt(
        "tests", "true", str(tmp_path),
        grants=leerie.WorkerGrants((), ()), timeout=HANG_SEC,
        log_path=tmp_path / "m.log", verbosity="quiet", forbidden=[]))
    monkeypatch.undo()
    assert rec["summary"].startswith(("FileNotFoundError", "OSError",
                                      "PermissionError"))
    _assert_typed_gap(leerie, rec)


def test_a_command_past_the_whole_argument_area_is_typed(
        leerie, tmp_path, monkeypatch, capsys):
    """Past `ARG_MAX` even the pieces cannot start: the kernel's `E2BIG` is
    a typed launch failure, never a verdict — and a rerun gets none."""
    big = os.sysconf("SC_ARG_MAX") + 4096
    cmd = "true " + " ".join(["z" * 99] * (big // 100))
    rec = asyncio.run(leerie._measure_blt(
        "tests", cmd, str(tmp_path), grants=leerie.WorkerGrants((), ()),
        timeout=HANG_SEC, log_path=tmp_path / "m.log", verbosity="quiet",
        forbidden=[]))
    assert "Argument list too long" in rec["summary"]
    _assert_typed_gap(leerie, rec)
    st, staging, run_dir, caps, files, _s = _world(
        leerie, tmp_path, monkeypatch, 40, 60)
    fake = _paths(big // 90, 90)
    assert len(os.fsencode(leerie._acceptance_cmd(
        st, fake, str(staging)))) > os.sysconf("SC_ARG_MAX")
    capsys.readouterr()
    assert asyncio.run(leerie._capture_failing_test_ids(
        str(staging), CMD, st, caps, label="huge",
        log_path=run_dir / "logs" / "c.log", timeout=60,
        files=fake)) is None
    # No verdict because the launch itself failed `E2BIG`, not for any other
    # reason a capture can return None.
    said = capsys.readouterr()
    assert ("huge: test IDs not captured — OSError: [Errno 7] Argument "
            "list too long") in said.out + said.err


def test_an_axis_with_no_command_is_still_not_applicable(leerie):
    """The converse: nothing was meant to run, so it stays clean and is
    no regression."""
    rec = asyncio.run(leerie._measure_blt(
        "tests", "", "/nonexistent", grants=leerie.WorkerGrants((), ()),
        timeout=1, log_path=None, verbosity="quiet", forbidden=[]))
    assert not leerie._axis_attempted(rec)
    assert leerie._conformance_clean({"tests": rec},
                                     {"red_axes": [], "axes": {}})
    assert leerie._round_axis_regressions(_green("x"), {"tests": rec}) == []


# --- no new no-converge -------------------------------------------------------

def test_a_breaking_commit_over_2700_files_is_a_confirmed_regression(
        leerie, tmp_path, monkeypatch):
    """The end-to-end replay: what the 40-file control reaches, a confirmed
    new failure, never `unconverged` for an unmeasured tree."""
    st, staging, run_dir, caps, files, sentinel = _world(
        leerie, tmp_path, monkeypatch, 2700, 60)
    assert len(leerie._acceptance_cmd(st, files, str(staging)).encode()
               ) > leerie._argv_string_max()
    asyncio.run(leerie._refresh_shipping_test_id_diff(
        run_dir, st, caps, label="test-id-diff-final"))
    (new,) = st.data["test_id_diff"]["new"]
    assert new.startswith(f"{sentinel} :: ")
    assert leerie._unmeasured_on_shipping_tree(st) == []
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 test(s) newly failing on the final tree, confirmed against the "
        "base"]


# --- a second runner: vitest, where one is installed --------------------------

VITEST_DIR = os.environ.get("LEERIE_TEST_VITEST_DIR", "")
HAS_VITEST = bool(VITEST_DIR) and os.access(
    os.path.join(VITEST_DIR, "node_modules", ".bin", "vitest"), os.X_OK)
# The runner's own binary, not `npx`: npm's `exec` joins its arguments into
# one `sh -c` string of its own, so past the same per-string bound it fails
# `spawn E2BIG` before vitest starts, whatever leerie does (#559).
VCMD = "node_modules/.bin/vitest run test"
VSCOPED = "node_modules/.bin/vitest run {test_files}"
# Few files, long paths: the operands still pass the per-string bound, and
# vitest's start-up per file is what the run's time is.
VITEST_N, VITEST_LEN = 300, 450
V_PASS = ("import { expect, test } from 'vitest';\n"
          "import { readFileSync } from 'node:fs';\n"
          "test('ok', () => { expect(readFileSync('pkg/core.py', 'utf8'))"
          ".toBeTruthy(); });\n")
V_FAIL = ("import { expect, test } from 'vitest';\n"
          "import { readFileSync } from 'node:fs';\n"
          "test('value', () => { expect(readFileSync('pkg/core.py', 'utf8'))"
          ".toContain('VALUE = 1'); });\n")


def _vitest_setup(repo: Path) -> None:
    # The packages linked in, the directory the tree's own: vite writes its
    # bundled config beneath the tree's `node_modules`.
    mods = Path(VITEST_DIR) / "node_modules"
    (repo / "node_modules" / ".bin").mkdir(parents=True)
    for e in mods.iterdir():
        if e.name not in (".bin", ".vite", ".vite-temp", ".vitest"):
            (repo / "node_modules" / e.name).symlink_to(e)
    (repo / "node_modules" / ".bin" / "vitest").symlink_to(
        os.path.realpath(mods / ".bin" / "vitest"))
    # The links committed, so every checkout (the committed view) has them.
    (repo / ".gitignore").write_text(
        ".leerie/runs/\nnode_modules/.vite/\nnode_modules/.vite-temp/\n"
        "node_modules/.vitest/\n")
    (repo / "package.json").write_text('{"type": "module"}\n')
    # Two workers: the bar is the argument limit, not the runner's
    # parallelism, and the host is shared.
    (repo / "vitest.config.mjs").write_text(
        "export default { test: { maxWorkers: 2 } };\n")


def _write_vitest(repo: Path, n: int, length: int) -> list[str]:
    files = _paths(n, length, ext=".test.ts", prefix="test")
    for i, rel in enumerate(files):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(V_FAIL if i == n // 2 else V_PASS)
    return files


@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
def test_a_vitest_selection_past_the_limit_is_measured_exactly(
        leerie, tmp_path, monkeypatch):
    st, staging, run_dir, caps, files, sentinel = _world(
        leerie, tmp_path, monkeypatch, VITEST_N, VITEST_LEN, cmd=VCMD,
        config=f'test = "{VCMD}"\ntest_scoped = "{VSCOPED}"\n',
        write=_write_vitest, extra_setup=_vitest_setup)
    whole = leerie._acceptance_cmd(st, files, str(staging))
    assert len(whole.encode()) > leerie._argv_string_max()
    seen = _spy_reports(leerie, monkeypatch)
    runs = _spy_runs(leerie, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps, cmd=VCMD)
    assert rec["measured"] is True and rec["passed"] is False, rec.get(
        "summary")
    assert runs == [rec["command"]] and len(seen) == 1
    (fid,) = rec["failing_ids"]
    assert rec["failing_id_files"] == {fid: sentinel}
    ids = [c["id"] for part in seen for c in part]
    assert len(ids) == len(set(ids)) == VITEST_N
    assert {c["file"] for part in seen for c in part} == set(files)
