"""An axis command runs in the environment its merge check declares (DESIGN §9
*An axis command runs in the environment its merge check declares*, #678).

The build axis ran the repository's build with no environment: it failed at
config load, identically on the base and the final tree, while CI parity, which
had read the variables from the workflow for the same command, ran it green on
both. The failure reached the delivery judge's record as the final tree's.

Driven for real against a git repository with real child processes, as
`tests/test_ci_parity.py` is: only the worker (`claude_p`), the broker
(`_cgroup_create` → None) and the resolved commands (`resolve_blt`, config
input) are stubbed.
"""
from __future__ import annotations

import inspect
import subprocess

import pytest

from tests.conftest import (_run, ci_parity_baseline_to_end,
                            relocate_into_run_repo, run_git_out)
from tests.source_calls import call_at

WORKFLOW = """\
name: ci
on:
  pull_request:
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: python3 build.py
        env:
          APP_MODE: ci-config
      - run: python3 -m pytest -q -p no:cacheprovider
        env:
          APP_MODE: ci-config
"""

# Fails at "config load" unless the variable the workflow declares is set.
BUILD = """\
import os, sys
if os.environ.get("APP_MODE") != "ci-config":
    print("config: APP_MODE is missing"); sys.exit(1)
print("built")
"""

TEST = """\
import os


def test_config_loads():
    assert os.environ.get("APP_MODE") == "ci-config"
"""

BUILD_CMD = "python3 build.py"
TEST_CMD = "python3 -m pytest -q -p no:cacheprovider"


def _sh(argv, cwd):
    subprocess.run(argv, cwd=str(cwd), capture_output=True, check=True)


def _check(cid, argv, kind, env=(("APP_MODE", "ci-config"),),
           trigger=("pull_request",), cwd="."):
    return {"id": cid, "kind": kind, "argv": list(argv), "cwd": cwd,
            "env": [{"name": n, "value": v} for n, v in env],
            "prerequisites": [], "trigger": list(trigger),
            "path_filters": [], "requires": [], "strict_argv": [],
            "source": {"file": ".github/workflows/ci.yml", "job": "checks",
                       "step": cid},
            "coverage": {"summary_path": "", "config_file": "",
                         "thresholds": []},
            "notes": ""}


CHECKS = [_check("build", BUILD_CMD.split(), "build"),
          _check("tests", TEST_CMD.split(), "test")]


@pytest.fixture
def env(leerie, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _sh(["git", "init", "-q", "-b", "main"], cwd=repo)
    _sh(["git", "config", "user.email", "t@t"], cwd=repo)
    _sh(["git", "config", "user.name", "t"], cwd=repo)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (repo / "build.py").write_text(BUILD)
    (repo / "test_cfg.py").write_text(TEST)
    (repo / ".gitignore").write_text(".leerie/\n__pycache__/\n")
    _sh(["git", "add", "-A"], cwd=repo)
    _sh(["git", "commit", "-q", "-m", "base"], cwd=repo)
    run_id = "ax-001-abcdef"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    staging = leerie._staging_path(run_dir)
    _sh(["git", "worktree", "add", "-q", "-b", f"leerie/runs/{run_id}",
         str(staging), "main"], cwd=repo)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "x"}
    st.repo_root = repo
    st.save()
    relocate_into_run_repo(leerie, st)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update({"worker_timeout_sec": 120})
    monkeypatch.setattr(leerie, "_cgroup_create", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "resolve_blt", lambda _r: {
        "build": BUILD_CMD, "lint": "", "test": TEST_CMD})
    calls: list[dict] = []
    checks = [dict(c) for c in CHECKS]

    async def fake_claude_p(**kw):
        calls.append(kw)
        return {"checks": checks, "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return {"leerie": leerie, "repo": repo, "run_dir": run_dir,
            "staging": staging, "st": st, "caps": caps, "calls": calls,
            "checks": checks}


def _phase4(env):
    """Phase 4's CI and base-health steps, in the order `phase_execute`
    runs them."""
    lr, st = env["leerie"], env["st"]
    models, efforts = {"ci_checks": "sonnet"}, {"ci_checks": "medium"}
    _run(lr._discover_ci_checks(env["run_dir"], st, env["caps"], models,
                                efforts))
    _run(lr._capture_conformance_baseline(env["run_dir"], st, env["caps"]))
    _run(ci_parity_baseline_to_end(lr, env["run_dir"], st, env["caps"],
                                   models, efforts))


# ---- the real path ---------------------------------------------------------

def test_the_base_build_axis_runs_in_its_checks_environment(leerie, env):
    """#678's shape: the base build fails without the workflow's variable and
    passes with it. The base-health baseline must measure it green, as CI
    parity does."""
    _phase4(env)
    axes = env["st"].data["conformance"]["_baseline"]["axes"]
    assert (axes["build"]["measured"], axes["build"]["passed"]) == (True, True)
    assert axes["build"]["summary"] == "built"
    assert (axes["tests"]["measured"], axes["tests"]["passed"]) == (True, True)
    assert axes["tests"]["failing_ids"] == []
    assert env["st"].data["conformance"]["_baseline"]["red_axes"] == []
    ci = env["st"].data["ci_parity"]
    assert ci["axis_env"] == {"build": {"APP_MODE": "ci-config"},
                              "tests": {"APP_MODE": "ci-config"}}
    # CI parity agrees with the axis now: its build gate is green too.
    assert {c["id"]: c.get("gate") for c in ci["checks"]}["build"] == "plain"
    # One discovery, reused by the CI parity baseline.
    assert len(env["calls"]) == 1
    assert "discovery" not in ci


def test_once_ci_parity_ran_the_base_build_axis_is_green(leerie, env):
    """Through the two functions alone, whichever order they run: once the
    merge checks are discovered, the base build axis is measured in the
    check's environment, and CI parity and the axis agree."""
    lr, st = env["leerie"], env["st"]
    _run(ci_parity_baseline_to_end(
        lr, env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
        {"ci_checks": "medium"}))
    _run(lr._capture_conformance_baseline(env["run_dir"], st, env["caps"]))
    build = st.data["conformance"]["_baseline"]["axes"]["build"]
    assert (build["passed"], build["summary"]) == (True, "built")
    gates = {c["id"]: c.get("gate") for c in st.data["ci_parity"]["checks"]}
    assert gates["build"] == "plain"


def test_a_later_measurement_and_a_failing_id_run_use_it_too(leerie, env):
    """The final tree is measured, and its test runner rerun for failing IDs
    (B*), in the same environment as the base: base and final alike."""
    _phase4(env)
    st, staging = env["st"], env["staging"]
    (staging / "extra.txt").write_text("x\n")
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "work")
    res = _run(leerie._measure_axes(
        str(staging), {"build": BUILD_CMD, "tests": TEST_CMD}, st,
        env["caps"], log_path=env["run_dir"] / "logs" / "final.log",
        verbosity="quiet", label_prefix="final", log_prefix="final",
        failing_ids_axes={"tests"}))
    assert (res["build"]["passed"], res["tests"]["passed"]) == (True, True)
    got = _run(leerie._capture_failing_test_ids(
        str(staging), TEST_CMD, st, env["caps"], label="bstar",
        log_path=env["run_dir"] / "logs" / "bstar.log", timeout=120.0))
    assert got is not None and got["ids"] == []
    assert any("test_config_loads" in c for c in got["passed"])


ADDOPTS_WORKFLOW = """\
name: ci
on:
  pull_request:
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: python3 -m pytest -q -p no:cacheprovider
        env:
          APP_MODE: ci-config
          PYTEST_ADDOPTS: "-o python_functions=check_*"
"""

ADDOPTS_TEST = """\
import os


def check_config_loads():
    assert os.environ.get("APP_MODE") == "ci-config"
"""


def test_a_report_run_keeps_the_ci_value_of_a_variable_it_adds_to(
        leerie, env):
    """The report request adds to `PYTEST_ADDOPTS`; a CI that sets it for the
    test command keeps its value under the request's, so the report run
    collects what the CI collects (here: only `check_*` functions)."""
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(
        ADDOPTS_WORKFLOW)
    (staging / "test_cfg.py").write_text(ADDOPTS_TEST)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "addopts")
    env["checks"][:] = [_check(
        "tests", TEST_CMD.split(), "test",
        env=(("APP_MODE", "ci-config"),
             ("PYTEST_ADDOPTS", "-o python_functions=check_*")))]
    _phase4(env)
    st = env["st"]
    assert st.data["ci_parity"]["axis_env"] == {"tests": {
        "APP_MODE": "ci-config",
        "PYTEST_ADDOPTS": "-o python_functions=check_*"}}
    got = _run(leerie._capture_failing_test_ids(
        str(staging), TEST_CMD, st, env["caps"], label="bstar",
        log_path=env["run_dir"] / "logs" / "bstar.log", timeout=120.0))
    assert got is not None and got["ids"] == []
    assert [c for c in got["passed"] if "check_config_loads" in c]


def test_the_report_request_composes_onto_the_base_environment(
        leerie, tmp_path):
    path = tmp_path / "r.xml"
    _cmd, env_, _kind = leerie._acceptance_report_spec(
        "pytest -q", path, base_env={"PYTEST_ADDOPTS": "-p no:x", "A": "1"})
    assert env_["PYTEST_ADDOPTS"] == f"-p no:x --junitxml={path}"
    assert env_["A"] == "1"


def test_without_a_matching_check_the_axis_runs_as_before(leerie, env):
    """Anti-vacuity partner: the same repository whose CI runs the build
    another way gives the axis no environment, and the build is red on the
    base exactly as before."""
    env["checks"][:] = [_check("build", ["python3", "build.py", "--prod"],
                               "build")]
    _phase4(env)
    axes = env["st"].data["conformance"]["_baseline"]["axes"]
    assert (axes["build"]["measured"], axes["build"]["passed"]) == (True,
                                                                    False)
    assert axes["build"]["summary"] == "config: APP_MODE is missing"
    assert env["st"].data["ci_parity"]["axis_env"] == {}


def test_discovery_precedes_the_base_health_baseline(leerie):
    """Structure, paired with the real-path tests above: `phase_execute`
    discovers before it measures the base."""
    src = inspect.getsource(leerie.phase_execute)
    disc = call_at(src, "_discover_ci_checks")
    base = call_at(src, "_capture_conformance_baseline")
    ci = call_at(src, "_capture_ci_parity_baseline")
    assert disc < base < ci


# ---- the match, on values --------------------------------------------------

@pytest.mark.parametrize("check, matched", [
    (_check("b", ["python3", "build.py"], "build"), True),
    # Another command, another directory, not merge-gating: no match.
    (_check("b", ["python3", "build.py", "--prod"], "build"), False),
    (_check("b", ["python3", "build.py"], "build", cwd="web"), False),
    (_check("b", ["python3", "build.py"], "build", trigger=("push",)), False),
    # A value the CI file does not hold fails provenance: never used.
    (_check("b", ["python3", "build.py"], "build",
            env=(("APP_MODE", "something-else"),)), False),
    # No environment declared: nothing to give.
    (_check("b", ["python3", "build.py"], "build", env=()), False),
])
def test_the_match_is_the_command_at_the_root_of_a_gating_check(
        leerie, tmp_path, check, matched):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (tmp_path / "web").mkdir()
    got = leerie._ci_command_env_map([check], [BUILD_CMD, ""], tmp_path)
    assert got == ({BUILD_CMD: {"APP_MODE": "ci-config"}} if matched else {})


def test_the_run_keeps_what_it_set_itself(leerie, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("HOME", "/home/x")
    run = {"HOME": "/home/x", "PYTEST_ADDOPTS": "--junitxml=r.xml"}
    got = leerie._with_ci_env(run, {"PYTEST_ADDOPTS": "-q",
                                    "APP_MODE": "ci-config"})
    assert got["PYTEST_ADDOPTS"] == "--junitxml=r.xml"
    assert got["APP_MODE"] == "ci-config"
    assert got["HOME"] == "/home/x"
    assert leerie._with_ci_env(None, {}) is None
    assert leerie._with_ci_env(None, {"A": "1"})["A"] == "1"


def test_the_environment_is_part_of_the_memo_key(leerie):
    k = leerie._blt_memo_key
    assert k("build", "x", "t") == k("build", "x", "t", {})
    assert k("build", "x", "t") != k("build", "x", "t", {"A": "1"})
    assert k("build", "x", "t", {"A": "1"}) != k("build", "x", "t", {"A": "2"})


# ---- the judge's record ----------------------------------------------------

def _digest(leerie, tmp_path, base: dict, final: dict) -> str:
    tree = tmp_path / "t"
    tree.mkdir()
    _sh(["git", "init", "-q", "-b", "main"], cwd=tree)
    _sh(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
         "--allow-empty", "-m", "x"], cwd=tree)
    head_tree = run_git_out(tree, "rev-parse", "HEAD^{tree}").strip()
    st = leerie.State.__new__(leerie.State)
    st.data = {"conformance": {
        "_baseline": {"axes": {"build": base}},
        "_final": {"tree_sha": head_tree, "result": {"build": final}}}}
    return leerie._orchestrator_results_digest(st, tree)


FAILED = {"command": "make build", "ran": True, "measured": True,
          "passed": False, "summary": "config: APP_MODE is missing",
          "output_sha": "a" * 64}


def test_a_failure_the_base_shares_is_shown_as_the_bases(leerie, tmp_path):
    d = _digest(leerie, tmp_path, dict(FAILED), dict(FAILED))
    assert ("result: failed — the base failed this command too, with the "
            "same output (pre-existing, not this run's) — config: APP_MODE "
            "is missing") in d


@pytest.mark.parametrize("base, tail", [
    ({**FAILED, "output_sha": "b" * 64},
     " — the base failed this command too, with different output — config"),
    ({**FAILED, "passed": True}, " — config"),
    ({**FAILED, "command": "make all"}, " — config"),
    ({**FAILED, "measured": False, "passed": None}, " — config"),
])
def test_a_failure_the_base_does_not_share_is_the_final_trees(
        leerie, tmp_path, base, tail):
    d = _digest(leerie, tmp_path, base, dict(FAILED))
    assert "result: failed" + tail in d
