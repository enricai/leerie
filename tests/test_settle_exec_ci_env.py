"""A command runs in the environment its merge check declares, whoever runs it
(DESIGN §9 *A command runs in the environment its merge check declares,
whoever runs it*, #708).

A subtask's `verify` argv was word for word a merge check's argv, whose
workflow sets the variables the build needs at config load. CI parity ran
that check green; settle-by-execution ran the same argv with no environment,
it failed for want of the variables on every run, and a `nothing_to_change`
claim was refuted by a failure no worker could prevent.

Driven for real on the #678 harness (`tests/test_axis_ci_env.py`): a real git
repository, real child processes, the real discovery, base-health baseline,
CI-parity baseline and settle. Only the worker (`claude_p`), the broker
(`_cgroup_create` → None) and the resolved commands (`resolve_blt`) are
stubbed.
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from tests.conftest import _run
from tests.test_axis_ci_env import (  # noqa: F401  (`env` is a fixture)
    BUILD_CMD,
    TEST_CMD,
    _phase4,
    env,
)

# Prints the variable, so a run shows the environment it was given.
SHOW = """\
import os
print("APP_MODE=" + os.environ.get("APP_MODE", "<unset>"))
"""


def _settle(env, argvs):  # noqa: F811
    lr, st = env["leerie"], env["st"]
    sub = {"id": "s1", "verify": [{"criterion": f"c{i}", "argv": a}
                                  for i, a in enumerate(argvs)]}
    return _run(lr._settle_by_execution(sub, str(env["staging"]), st,
                                        env["caps"], sid="s1"))


def test_a_verify_argv_a_merge_check_runs_takes_its_environment(env):  # noqa: F811
    # The #708 shape: CI parity runs the build green at the baseline, and the
    # settle runs the same argv. Before the fix: `fail`, rc 1, "config:
    # APP_MODE is missing". The settle runs on a commit past the base, whose
    # build the baseline already kept green and a settle would read, not run
    # (DESIGN §8 *A command's result on a commit is one record, whoever ran
    # it*, #975): this test is about the run's environment.
    _phase4(env)
    stg = env["staging"]
    (stg / "later.txt").write_text("x\n")
    subprocess.run(["git", "add", "later.txt"], cwd=stg, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", "later"], cwd=stg, check=True)
    rec = _settle(env, [BUILD_CMD.split()])
    cmd = rec["commands"][0]
    assert (rec["verdict"], cmd["rc"], cmd["attempts"]) == ("pass", 0, 1)
    assert "built" in cmd["tail"]
    assert "APP_MODE is missing" not in cmd["tail"]


def test_between_discovery_and_the_baseline_it_reads_the_discovery(env):  # noqa: F811
    lr, st = env["leerie"], env["st"]
    _run(lr._discover_ci_checks(env["run_dir"], st, env["caps"],
                                {"ci_checks": "sonnet"},
                                {"ci_checks": "medium"}))
    assert "checks" not in st.data["ci_parity"]
    rec = _settle(env, [BUILD_CMD.split()])
    assert (rec["verdict"], rec["commands"][0]["rc"]) == ("pass", 0)


def test_a_scoped_form_of_an_axis_command_takes_the_axis_environment(env):  # noqa: F811
    # No check runs `pytest ... test_cfg.py`; it is a form of the test axis,
    # whose command a check does run, so it takes that environment — and the
    # test it runs asserts the value, not that a variable is set.
    _phase4(env)
    rec = _settle(env, [TEST_CMD.split() + ["test_cfg.py"]])
    cmd = rec["commands"][0]
    assert (rec["verdict"], cmd["rc"]) == ("pass", 0), cmd["tail"]
    assert "1 passed" in cmd["tail"]


def test_a_command_no_check_runs_keeps_the_process_environment(env):  # noqa: F811
    # The converse: in the same settle, a command no check runs (and no axis
    # command begins) gets no CI variable, beside one that does.
    _phase4(env)
    stg = env["staging"]
    (stg / "show.py").write_text(SHOW)
    subprocess.run(["git", "add", "show.py"], cwd=stg, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", "show"], cwd=stg, check=True)
    rec = _settle(env, [["python3", "show.py"], BUILD_CMD.split()])
    show, build = rec["commands"]
    assert (show["rc"], build["rc"]) == (0, 0)
    assert "APP_MODE=<unset>" in show["tail"]
    assert rec["verdict"] == "pass"


@pytest.mark.parametrize("argv,blt,want", [
    # Exact: the recorded check's own environment.
    (["python3", "build.py"], {}, {"APP_MODE": "exact"}),
    # A form of the build axis: the build axis's environment.
    (["python3", "build.py", "--fast"], {"build": "python3 build.py"},
     {"AX": "build"}),
    # Longest prefix wins over a shorter axis command it also begins with.
    (["python3", "-m", "pytest", "x"],
     {"build": "python3", "test": "python3 -m pytest"}, {"AX": "tests"}),
    # Neither: nothing.
    (["make", "all"], {"build": "python3 build.py"}, {}),
])
def test_the_lookup_is_exact_then_the_longest_axis_prefix(
        leerie, tmp_path, monkeypatch, argv, blt, want):
    calls: list = []

    def fake_map(checks, cmds, tree):
        calls.append((checks, list(cmds), tree))
        return ({"python3 build.py": {"APP_MODE": "exact"}}
                if cmds == ["python3 build.py"] else {})
    monkeypatch.setattr(leerie, "_ci_command_env_map", fake_map)
    st = SimpleNamespace(run_dir=tmp_path, data={"ci_parity": {
        "checks": [{"id": "c"}],
        "axis_env": {"build": {"AX": "build"}, "tests": {"AX": "tests"}}}})
    assert leerie._ci_argv_env(st, argv, blt) == want
    assert calls[0][1] == [" ".join(argv)]
    assert calls[0][2] == leerie._staging_path(tmp_path)


def test_without_recorded_checks_nothing_is_looked_up(leerie, tmp_path):
    st = SimpleNamespace(run_dir=tmp_path, data={})
    assert leerie._ci_argv_env(st, ["python3", "build.py"],
                               {"build": "python3 build.py"}) == {}
