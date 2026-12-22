"""A test run that falls back to a wider or blinder form says which fact made
it (DESIGN §8, #1316).

The observed shape: the test command was a package script behind a wrapper, a
`pretest` hook beside it, so no run gave a per-test report, nothing was ever
carried, and every round ran the whole suite with no line saying why. That
shape is now asked through the call (#1321,
`tests/test_report_request_through_pm_call.py`); the end-to-end cases here use
a wrapper whose words name no runner. The end-to-end tests run the real `_measure_axes` over real git and a real
command; nothing is stubbed but the host's load reading.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_one_measurement_per_change import CMD, Run

SCRIPTS = {"test": "vitest run", "other": "make t", "lint": "eslint .",
           "hooked": "vitest run", "prehooked": "make db",
           "outer": "npm run hooked"}


def _why(leerie, tmp_path, monkeypatch, cmd: str) -> str | None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": SCRIPTS}))
    monkeypatch.setattr(leerie, "_measure_dir",
                        lambda st, tree: tmp_path / "m")
    why: dict = {}
    got = leerie._axis_report_request(None, str(tmp_path), cmd, "l", why=why)
    return None if got is not None else why["reason"]


REASONS = [
    ("make test", "no_runner"),
    ("pnpm run other", "no_runner"),
    ("./w.sh pnpm run other", "no_runner"),
    # Another `package.json` would be the one read.
    ("cd web && pnpm test", "no_runner"),
    # pnpm passes the `--` on: the request would be the runner's operands.
    ("pnpm run test -- src/a.test.ts", "flags_unplaced"),
    # `outer` calls `npm run hooked` with no `--`: npm keeps option words as
    # its own, so the request would never reach the runner.
    ("npm run outer", "flags_unplaced"),
    ("docker run img vitest run", "runner_in_container"),
    ("vitest run | tee out", "flags_unplaced"),
    ("go test ./... && echo done", "flags_unplaced"),
]


@pytest.mark.parametrize("cmd,reason", REASONS)
def test_each_refused_request_names_the_fact(leerie, tmp_path, monkeypatch,
                                             cmd, reason):
    assert _why(leerie, tmp_path, monkeypatch, cmd) == reason


@pytest.mark.parametrize("cmd", [
    "vitest run", "./w.sh vitest run", "pnpm test", "pnpm lint && pnpm test",
    "pytest -q", "go test ./...", "./w.sh pnpm run test",
    "./w.sh --db x pnpm run hooked", "CI=1 npm test", "pnpm run hooked",
    "tsc && pnpm test", "npm run test -- src/a.test.ts"])
def test_a_request_that_can_be_placed_has_no_reason(leerie, tmp_path,
                                                    monkeypatch, cmd):
    """One word's difference from a refused one: the reason is the fact's,
    never the presence of a wrapper, a hook or a script (DESIGN §9 *Which
    failures are new*: the request goes through the call)."""
    assert _why(leerie, tmp_path, monkeypatch, cmd) is None


def test_a_measurement_directory_that_refuses_is_named(leerie, tmp_path,
                                                       monkeypatch):
    (tmp_path / "m").write_text("a file where the directory goes")
    assert _why(leerie, tmp_path, monkeypatch, "vitest run") == \
        "no_report_dir"


def test_every_reason_is_one_some_run_gives(leerie):
    """No reason without a case here, and none a case gives without words."""
    given = {r for _, r in REASONS} | {"no_report_dir", "not_written",
                                       "merge_check_job"}
    assert given == set(leerie._NO_REPORT_WHY)
    assert leerie._NO_REPORT_RESPELL < given


# --- End to end -------------------------------------------------------------

WRAPPED = "./w.sh"


class Wrapped(Run):
    """The repository's test command is a wrapper whose words name no
    runner; it runs the same pytest and exits as it does."""

    command = WRAPPED

    def __init__(self, leerie, tmp_path, monkeypatch):
        super().__init__(leerie, tmp_path, monkeypatch)
        self.commit(w_DOT_sh=f"#!/bin/sh\nexec {CMD}\n")
        (self.staging / "w.sh").chmod(0o755)
        self.commit()

    def cmd(self) -> str:
        return self.command

    def reload(self) -> None:
        """The run stopped and was resumed: its state read from disk."""
        self.st.save()
        self.st.data = json.loads(
            (self.run_dir / "state.json").read_text())


def _said(capsys) -> list[str]:
    return [ln for ln in capsys.readouterr().out.splitlines()
            if "no per-test report" in ln or "measured whole" in ln]


def test_a_command_with_no_report_is_said_once_and_every_run_counted(
        leerie, tmp_path, monkeypatch, capsys):
    run = Wrapped(leerie, tmp_path, monkeypatch)
    capsys.readouterr()
    first = run.measure()
    assert first["passed"] is True, first
    out = _said(capsys)
    assert len(out) == 2, out
    assert f"`{WRAPPED}` gives no per-test report (no_runner)" in out[0]
    assert "WARNING" in out[0] and ".leerie/config.toml" in out[0]
    assert "no earlier run left a per-test result" in out[1]

    run.reload()
    run.commit(leaf_DOT_py="L = 1\n# a\n")
    second = run.measure()
    out = _said(capsys)
    # Said once for the run, a resume included; the whole run says why again.
    assert len(out) == 1 and "measured whole" in out[0], out
    assert run.ledger() == {}
    [entry] = run.st.data["no_test_report"]
    assert entry == {
        "repo": leerie._repo_alias(), "axis": "tests", "command": WRAPPED,
        "reason": "no_runner", "runs": 2,
        "seconds": pytest.approx(first["duration_sec"]
                                 + second["duration_sec"], abs=0.01)}
    assert entry["seconds"] > 0
    # What the mode-4 audit reads.
    report = leerie._derive_run_report(run.run_dir)
    assert report["no_test_report"] == [entry]


def test_the_reason_is_said_before_the_run_it_is_about(
        leerie, tmp_path, monkeypatch, capsys):
    """A suite that outlasts its budget leaves no verdict, and the operator
    has still been told: the line is there when the command starts. Such a
    run is not counted: it has a typed reason of its own."""
    run = Wrapped(leerie, tmp_path, monkeypatch)
    real = leerie._measure_blt
    seen: list[list[dict]] = []

    async def stopped(axis, cmd, *a, **k):
        seen.append(json.loads(json.dumps(run.st.data["no_test_report"])))
        res = await real(axis, cmd, *a, **k)
        return {**res, "measured": False, "passed": None,
                "unmeasured_reason": "timed_out"}
    monkeypatch.setattr(leerie, "_measure_blt", stopped)
    run.measure()
    assert [e["reason"] for e in seen[0]] == ["no_runner"]
    assert run.st.data["no_test_report"][0]["runs"] == 0


def test_a_report_that_comes_back_is_no_gap(leerie, tmp_path, monkeypatch,
                                            capsys):
    run = Run(leerie, tmp_path, monkeypatch)
    run.measure()
    assert "no_test_report" not in run.st.data
    run.commit(leaf_DOT_py="L = 2\nL = 1\n")
    run.measure()
    out = _said(capsys)
    # The first tree has nothing to carry from; the second is narrowed.
    assert len(out) == 1 and "no earlier run left" in out[0], out
    assert leerie._derive_run_report(run.run_dir)["no_test_report"] == []


def test_a_run_that_was_asked_and_wrote_nothing_is_named(
        leerie, tmp_path, monkeypatch):
    """A wrapper that drops the environment the request travels in: the run
    passes, and only its missing report says so."""
    run = Wrapped(leerie, tmp_path, monkeypatch)
    run.command = "env -u PYTEST_ADDOPTS " + CMD
    assert run.measure()["passed"] is True
    [entry] = run.st.data["no_test_report"]
    assert (entry["reason"], entry["runs"], entry["command"]) == (
        "not_written", 1, run.command)


def test_a_merge_checks_own_job_is_named_as_one(leerie, tmp_path,
                                                monkeypatch):
    """An axis run as a merge check's job runs is never asked for a report:
    its argv is the check's."""
    run = Run(leerie, tmp_path, monkeypatch)
    monkeypatch.setattr(leerie, "_axis_ci_check",
                        lambda st, cmd, env: {"id": "ci/test", "argv": []})
    monkeypatch.setattr(leerie, "_ci_result_id", lambda check, argv: "k")

    async def ready(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_ci_prepare", ready)
    res = asyncio.run(leerie._measure_axes(
        str(run.staging), {"tests": CMD}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet"))["tests"]
    assert res["passed"] is True, res
    [entry] = run.st.data["no_test_report"]
    assert (entry["reason"], entry["runs"]) == ("merge_check_job", 1)


def test_a_tree_measured_whole_says_what_kept_it_from_carrying(
        leerie, tmp_path, monkeypatch, capsys):
    run = Run(leerie, tmp_path, monkeypatch)
    run.measure()
    _said(capsys)
    run.commit(hub_DOT_py="H = 2\n", leaf_DOT_py="L = 1\n#\n",
               other_DOT_py="O = 2\n")
    run.measure()
    [line] = _said(capsys)
    assert line.endswith("tests measured whole — no earlier result still "
                         "stands on this tree")
    # A tree that could have carried, whose narrowed form the task forbids.
    run.commit(leaf_DOT_py="L = 1\n# b\n")
    real = leerie._forbidden_command_hit
    monkeypatch.setattr(leerie, "_forbidden_command_hit",
                        lambda cmd, forbidden: "x" if "test_leaf" in cmd
                        else real(cmd, forbidden))
    run.measure()
    [line] = _said(capsys)
    assert line.endswith("the task forbids the narrowed command")
    monkeypatch.setattr(leerie, "_forbidden_command_hit", real)
    # One the repository has no scoped runner for.
    run.commit(leaf_DOT_py="L = 1\n# c\n")
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: None)
    run.measure()
    [line] = _said(capsys)
    assert line.endswith("the repository has no scoped test runner")
    (run.staging / "leaf.py").write_text("L = 1\n# uncommitted\n")
    monkeypatch.setattr(leerie, "_committed_view", _no_view)
    run.measure()
    [line] = _said(capsys)
    assert line.endswith("the tree has uncommitted changes")


async def _no_view(st, tree):
    return None


def test_the_scoped_tests_warning_names_why(leerie, monkeypatch, capsys):
    monkeypatch.setattr(leerie, "_scoped_degrade_warned", False)
    leerie._warn_scoped_degraded_once({"test": "make test"}, {}, "scoped",
                                      "no_scoped_runner:make")
    out = " ".join(capsys.readouterr().out.split())
    assert "resolved for: tests (tests: no_scoped_runner:make). Here" in out
