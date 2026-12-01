"""A test run whose report records no test is no verdict (DESIGN §9 *A test
run whose report records no test is no verdict*; #559).

A runner that dies before running any test — `npx`'s own spawn of vitest
failing `E2BIG` past ~128 KiB of operands, vite unable to write its start-up
files, a configuration that throws as it loads — exits non-zero. Leerie read
that exit as a measured red: a false red on the tree that ships, and on the
base side a red that excused a real regression as pre-existing.

The start-up death here is runner-agnostic and real: a root `conftest.py`
that raises `SystemExit` makes pytest exit 1 before it collects a test, and
write no report. Everything runs on the real path — real git, real pytest,
`_measure_axes` → `_measure_blt` → the confined run → `_read_axis_report` —
with only `claude_p` stubbed, and it is never reached. The controls run the
same path with the tree owning a failure (a failing test, a module that
cannot be imported), which must stay measured red.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import needs_landlock, run_git_out as _git
from tests.conftest import skip_without_landlock
from tests.test_acceptance_gate import (
    _make_sets, _repo as _gate_repo, _run_gate, _st as _gate_st, _staging)
from tests.test_acceptance_red_axis_confirm import (
    _confirm, _repo as _confirm_repo, _st as _confirm_st)
from tests.test_runner_operands_never_bounded import _measure, _world

DIES = "raise SystemExit('the runner died at start-up')\n"
# A forbidden command nothing matches: the tests axis is the repository's
# own command, as written.
NO_FORBID = "a-command-no-test-names"


def _dies_at_start_up(repo: Path) -> None:
    (repo / "conftest.py").write_text(DIES)


def _start_up_death(leerie, tmp_path, monkeypatch):
    return _world(leerie, tmp_path, monkeypatch, 3, 40, forbid=NO_FORBID,
                  extra_setup=_dies_at_start_up)


def _spy_capture(leerie, monkeypatch) -> list:
    """Every second report run `_attach_failing_ids` takes: observed only."""
    seen: list = []
    real = leerie._capture_failing_test_ids

    async def spy(*a, **kw):
        seen.append(a)
        return await real(*a, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", spy)
    return seen


def test_a_runner_that_dies_before_any_test_is_no_verdict(
        leerie, tmp_path, monkeypatch):
    st, staging, run_dir, caps, _files, _s = _start_up_death(
        leerie, tmp_path, monkeypatch)
    captures = _spy_capture(leerie, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, False, None)
    assert rec["unmeasured_reason"] == "no_test_ran"
    assert "the runner died at start-up" in rec["summary"]
    assert "failing_ids" not in rec and "failing_id_files" not in rec
    # No verdict, so no second run to find IDs it cannot have.
    assert captures == []
    assert leerie._axis_measured(rec) is False
    assert leerie._axis_attempted(rec) is True
    assert leerie._axis_no_test_ran(rec) is True
    assert leerie._axis_no_test_result(rec) is True
    assert leerie._axis_launch_failed(rec) is False


def test_a_failure_the_tree_owns_stays_measured_red(
        leerie, tmp_path, monkeypatch):
    """The same path, the same exit code, but a report that accounts for a
    test: a test that fails is a verdict, with its ID."""
    st, staging, run_dir, caps, _files, sentinel = _world(
        leerie, tmp_path, monkeypatch, 3, 40, forbid=NO_FORBID)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, True, False)
    assert "unmeasured_reason" not in rec
    (fid,) = rec["failing_ids"]
    assert rec["failing_id_files"] == {fid: sentinel}


def test_a_test_file_that_cannot_load_stays_measured_red(
        leerie, tmp_path, monkeypatch):
    """A file that fails to import is a failure the tree owns: the report
    records it as a load error, so the run is a red verdict, not a run that
    ran no test."""
    def broken_module(repo: Path) -> None:
        (repo / "tests").mkdir(exist_ok=True)
        (repo / "tests" / "test_broken.py").write_text(
            "import a_module_that_does_not_exist\n")
    st, staging, run_dir, caps, _files, _s = _world(
        leerie, tmp_path, monkeypatch, 3, 40, forbid=NO_FORBID,
        extra_setup=broken_module)
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, True, False)
    assert "unmeasured_reason" not in rec
    assert any("test_broken" in i for i in rec["failing_ids"])


def test_a_passing_run_is_unchanged(leerie, tmp_path, monkeypatch):
    st, staging, run_dir, caps, _files, _s = _world(
        leerie, tmp_path, monkeypatch, 3, 40, forbid=NO_FORBID)
    (staging / "pkg" / "core.py").write_text("VALUE = 1\n")
    _git(staging, "commit", "-qam", "the change undone")
    rec = _measure(leerie, st, staging, run_dir, caps)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, True, True)
    assert rec["failing_ids"] == []


def _green(cmd: str) -> dict:
    return {"ran": True, "measured": True, "passed": True, "command": cmd,
            "summary": ""}


def _red(cmd: str) -> dict:
    return {"ran": True, "measured": True, "passed": False, "command": cmd,
            "summary": "1 failed"}


def test_every_reader_keeps_it_neither_red_nor_green(
        leerie, tmp_path, monkeypatch):
    st, staging, run_dir, caps, _files, _s = _start_up_death(
        leerie, tmp_path, monkeypatch)
    rec = _measure(leerie, st, staging, run_dir, caps)
    cmd = rec["command"]
    # Never clean, whatever the baseline: green, or red on this very axis
    # (which a measured red would be excused by).
    for baseline in ({"red_axes": [], "axes": {"tests": _green(cmd)}},
                     {"red_axes": ["tests"], "axes": {"tests": _red(cmd)}}):
        assert leerie._conformance_clean({"tests": rec}, baseline) is False
        assert leerie._conformance_round_needed({"tests": rec}, baseline)
    # A round that leaves an axis measured before it with no test after it
    # reports the axis, whatever it was before.
    for pre in (_green(cmd), _red(cmd)):
        (line,) = leerie._round_axis_regressions({"tests": pre},
                                                 {"tests": rec})
        assert line.startswith("tests: measured before your changes this "
                               "round and ran no test after them — `")
        assert "the runner died at start-up" in line
    # And nothing when there was no verdict before either.
    assert leerie._round_axis_regressions({"tests": dict(rec)},
                                          {"tests": rec}) == []
    text = leerie._unmeasured_reason_text(rec)
    assert text.startswith("the test run ran no test: its report records "
                           "none (")
    assert "the runner died at start-up" in text
    (res,) = leerie._summarize_residuals({"tests": rec})
    assert res.startswith("tests: not measured (the test run ran no test")
    blt = leerie._format_blt_results_section({"tests": rec}, "subtask")
    (line,) = [x for x in blt.splitlines() if x.startswith("- tests:")]
    assert line.startswith("- tests: COULD NOT MEASURE")
    assert "ran no test" in line and "runner is not on PATH" not in line


def test_after_a_failed_install_it_is_the_install_and_no_regression(
        leerie, tmp_path, monkeypatch):
    """Measured without its dependencies, the same run says nothing about
    the tree (DESIGN §9 *A failed install is no measurement*): the install
    is the reason, no round reports it, no repair is confirmed for it."""
    st, staging, run_dir, caps, _files, _s = _start_up_death(
        leerie, tmp_path, monkeypatch)

    async def install_failed(*a, **kw):
        return False
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", install_failed)
    rec = _measure(leerie, st, staging, run_dir, caps)
    # The run's own reading is kept beside the install's: the predicate,
    # not the record, is what must not read it as a run with no test.
    assert rec["deps_failed"] is True
    assert rec["unmeasured_reason"] == "no_test_ran"
    assert (rec["measured"], rec["passed"]) == (False, None)
    assert leerie._axis_no_test_ran(rec) is False
    assert leerie._axis_no_test_result(rec) is False
    assert leerie._unmeasured_reason_text(rec) == (
        "the dependency install failed")
    cmd = rec["command"]
    for pre in (_green(cmd), _red(cmd)):
        assert leerie._round_axis_regressions({"tests": pre},
                                              {"tests": rec}) == []
    blt = leerie._format_blt_results_section({"tests": rec}, "subtask")
    (line,) = [x for x in blt.splitlines() if x.startswith("- tests:")]
    assert "the dependency install failed" in line
    assert "ran no test" not in line


def test_the_tree_that_ships_names_it_and_is_never_done(
        leerie, tmp_path, monkeypatch):
    st, _staging_wt, run_dir, caps, _files, _s = _start_up_death(
        leerie, tmp_path, monkeypatch)
    asyncio.run(leerie._refresh_shipping_test_id_diff(
        run_dir, st, caps, label="test-id-diff-final"))
    gap = st.data["shipping_tests_gap"]
    assert gap["why"].startswith("the test command did not produce a "
                                 "measurement: the test run ran no test")
    (why,) = leerie._unmeasured_on_shipping_tree(st)
    assert "the test run ran no test" in why


@needs_landlock
@skip_without_landlock
def test_an_acceptance_repair_that_leaves_no_test_running_is_confirmed(
        leerie, tmp_path, monkeypatch):
    """Green before the repair, no test run after it: the rollback check
    goes to its confirmation, as a red run with no per-test report does
    (DESIGN §8 *Held-out acceptance tests*)."""
    repo, head = _gate_repo(tmp_path)
    st = _gate_st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    (staging / "conftest.py").write_text(DIES)
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "conformer: r1")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5), "gate": {
        "before_sha": before, "pre_tests_passed": True,
        "rounds": [{"round": 1, "results": []}]}}
    no_test = {"ran": True, "measured": False, "passed": None,
               "command": "python3 -m pytest", "summary": "died",
               "unmeasured_reason": "no_test_ran"}
    _run_gate(leerie, monkeypatch, st, lambda _p: None, measured=[no_test])
    gate = st.data["acceptance"]["gate"]
    assert gate["post_tests_confirm"] == {"new": ["t::x"]}
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


def test_the_confirmation_reproduces_a_suite_that_runs_no_test(
        leerie, tmp_path):
    """The confirmation that check goes to, for real: the repaired tree's
    runner dies before any test, no report gives IDs, and a second run's
    red exit confirms the break."""
    repo = _confirm_repo(tmp_path)
    pre = _git(repo, "rev-parse", "HEAD")
    (repo / "conftest.py").write_text(DIES)
    _git(repo, "commit", "-qam", "repair breaks the runner's start-up")
    st = _confirm_st(leerie, tmp_path, repo)
    reason, rec = _confirm(leerie, st, repo, pre)
    assert rec == {"no_report": True, "reproduced": True}
    assert reason == "turned the test axis red"
