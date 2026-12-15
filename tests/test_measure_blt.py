"""`_measure_blt` — the single place leerie executes a repo's own BLT command.

Extracted from `_capture_conformance_baseline` (DESIGN §9) so the baseline and
every later measurement share one implementation. This file covers each branch
of the verdict, and pins the argv contract that the extraction carried with it.

The verdict is exit-code based on purpose: 100% reliable, and it needs no
per-framework output parsing.
"""
from __future__ import annotations

import inspect
import subprocess

import pytest

from tests.conftest import _run
from tests.source_calls import call_offsets


def _call(leerie, cmd="pytest", tree="/tmp/x", timeout=60.0, **kw):
    return _run(leerie._measure_blt(
        "tests", cmd, tree,
        grants=kw.pop("grants", leerie.WorkerGrants((), ())), timeout=timeout,
        log_path=kw.pop("log_path", None), verbosity="quiet",
        forbidden=kw.pop("forbidden", []), **kw))


@pytest.fixture
def streaming(leerie, monkeypatch):
    """Install a stubbed `_run_streaming` and hand back its call log."""
    calls = []

    def install(result):
        async def _fake(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if isinstance(result, BaseException):
                raise result
            return result
        monkeypatch.setattr(leerie, "_run_streaming", _fake)
        return calls
    return install


# --------------------------------------------------------------------------
# The five verdict branches
# --------------------------------------------------------------------------

def test_exit_zero_is_measured_and_passed(leerie, streaming):
    calls = streaming((0, "42 passed"))
    g = leerie.WorkerGrants(("/x",), ("/y",), (("TMPDIR", "/x/tmp"),))
    ax = _call(leerie, grants=g)
    # The command runs confined to the grant its caller derived (DESIGN §6
    # *Leerie's runs of the repository's commands are confined too*).
    assert calls[0][1]["grants"] is g
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, True, True)
    assert ax["command"] == "pytest"
    assert ax["summary"] == "42 passed"


def test_real_failure_is_measured_and_not_passed(leerie, streaming):
    """ANTI-VACUITY PARTNER for the runner-missing test below.

    Without this, an implementation that demotes EVERY non-zero exit to
    `measured: False` passes the demotion test — and then a genuinely red
    axis silently stops counting as red anywhere.
    """
    streaming((1, "2 failed, 9838 passed"))
    ax = _call(leerie)
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, True, False)


@pytest.mark.parametrize("base_out, said", [
    ("first: A\n", ", with the same output (pre-existing, not this run's)"),
    # The same last 400 characters, so the same display summary.
    ("first: B\n", ", with different output"),
])
def test_the_bases_failure_is_compared_by_the_output_not_the_summary(
        leerie, streaming, base_out, said):
    rest = "x" * 500
    streaming((1, base_out + rest))
    base = _call(leerie)
    streaming((1, "first: A\n" + rest))
    final = _call(leerie)
    assert base["summary"] == final["summary"] == "x" * 400
    assert leerie._base_shares_failure(final, base) == \
        " — the base failed this command too" + said


def test_runner_missing_is_unmeasurable_not_red(leerie, streaming):
    """"could not measure" is not "RED". Recording a missing runner as red
    hands the conformer a useless delta and provokes it to re-derive the
    baseline destructively (git stash / checkout <base> -- .)."""
    streaming((127, "bash: line 1: pytest: command not found"))
    ax = _call(leerie)
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, False, None)


def test_timeout_is_unmeasured_with_typed_reason(leerie, streaming):
    streaming(subprocess.TimeoutExpired(cmd="pytest", timeout=60))
    ax = _call(leerie, timeout=60.0)
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, False, None)
    assert ax["unmeasured_reason"] == "timed_out"
    assert ax["timeout_sec"] == 60


def test_contained_timeout_is_unmeasured_with_typed_reason(leerie, monkeypatch):
    async def _fake(argv, **kw):
        return {"rc": None, "tail": "", "timed_out": True, "peak": None}
    monkeypatch.setattr(leerie, "_run_contained", _fake)
    ax = _call(leerie, timeout=60.0, run_id="r")
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, False, None)
    assert ax["unmeasured_reason"] == "timed_out"
    assert ax["timeout_sec"] == 60


def test_unexpected_exception_did_not_run(leerie, streaming):
    streaming(OSError("no such cwd"))
    ax = _call(leerie)
    assert (ax["ran"], ax["measured"], ax["passed"]) == (False, False, None)
    assert "OSError" in ax["summary"]


@pytest.mark.parametrize("cmd", ["", "   ", None])
def test_absent_command_is_not_applicable(leerie, streaming, cmd):
    """A repo with no command for an axis. `ran=False` means 'not
    applicable', and no subprocess is spawned at all."""
    calls = streaming((0, "unreachable"))
    ax = _run(leerie._measure_blt("lint", cmd, "/tmp/x",
                                  grants=leerie.WorkerGrants((), ()),
                                  timeout=1.0,
                                  log_path=None, verbosity="quiet",
                                  forbidden=[]))
    assert (ax["ran"], ax["measured"], ax["passed"]) == (False, False, None)
    assert ax["command"] == ""
    assert calls == [], "an absent command must not spawn a subprocess"


# --------------------------------------------------------------------------
# Shape and argv contract
# --------------------------------------------------------------------------

def test_every_branch_carries_the_full_axis_shape(leerie, streaming):
    """`measured` is mandatory on every axis dict — no consumer supplies a
    default, and a missing key would read as falsy (i.e. unmeasurable)."""
    keys = {"ran", "measured", "passed", "command", "summary"}
    for result in [(0, "ok"), (1, "boom"), (127, "command not found"),
                   subprocess.TimeoutExpired(cmd="c", timeout=1),
                   OSError("x")]:
        streaming(result)
        assert keys <= set(_call(leerie)), result


def test_argv_is_bash_dash_c_exactly(leerie, streaming):
    calls = streaming((0, "ok"))
    _call(leerie, cmd="pnpm run test")
    assert calls[0][0] == ["bash", "-c", "pnpm run test"]


def test_source_never_uses_a_login_shell(leerie):
    """N8. A login shell sources /etc/profile and ~/.bash_profile and
    DISCARDS Docker-ENV-only PATH additions (e.g. mise's shims dir), so a
    `-lc` invocation reports `command not found` for a runner that resolves
    fine under `-c`."""
    src = inspect.getsource(leerie._measure_blt)
    assert '"-lc"' not in src and "'-lc'" not in src
    # The argv is built by the one forbidden-command gate (DESIGN §9).
    assert call_offsets(src, "_blt_shell_argv", "cmd", "forbidden")
    assert '["bash", "-c", cmd]' in inspect.getsource(leerie._blt_shell_argv)


def test_a_forbidden_command_is_not_run(leerie, streaming):
    """DESIGN §9: the orchestrator does not run what the task forbids — the
    axis is unmeasured `forbidden_by_task` and nothing is spawned."""
    calls = streaming((0, "ok"))
    ax = _call(leerie, cmd="pnpm run test", forbidden=["pnpm test"])
    assert calls == []
    assert (ax["ran"], ax["measured"], ax["passed"]) == (False, False, None)
    assert ax["skip_kind"] == "forbidden_by_task"


def test_summary_is_tail_truncated(leerie, streaming):
    """The tail is prompt context and a log line, not a transcript."""
    streaming((1, "x" * 5000))
    assert len(_call(leerie)["summary"]) == 400


def test_runs_in_the_requested_tree(leerie, streaming):
    calls = streaming((0, "ok"))
    _call(leerie, tree="/work/subtask-a")
    assert calls[0][1]["cwd"] == "/work/subtask-a"
