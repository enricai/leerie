"""This repository's own test commands, as leerie builds them for a run on
this repository, run the way its CI runs them (#577).

Leerie runs a repository's commands as the repository declares them: the
canonical `test` (`resolve_blt`) and the per-subtask `test_scoped` proxy
(`resolve_blt_scoped`, rendered by `_render_scoped`) come from
`.leerie/config.toml`, and the provision worker installs what the
development setup says, which reaches it through `_gather_provision_fixtures`.
In a leerie-on-leerie run all three omitted what CI uses
(`.github/workflows/test.yml`: pytest-xdist's `-n` and pytest-timeout's
per-test `--timeout`), so every test run of a 118-file sweep was serial with
no per-test bound: leerie's scoped measurement of it timed out at its 5400 s
cap at 88%.

The expected values are read from CI's own workflow, never restated here,
so a change to CI's flags moves the expectation with it. Everything read is a
mechanical string: a YAML `run:` line and shell `pip install` lines.
"""
from __future__ import annotations

import pathlib
import shlex

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
CI_WORKFLOW = REPO / ".github" / "workflows" / "test.yml"


def _ci_lines(prefix: str) -> list[list[str]]:
    """The shell words of every line of CI's test workflow that starts (after
    an optional `run:`) with `prefix`."""
    out = []
    for raw in CI_WORKFLOW.read_text().splitlines():
        line = raw.strip()
        if line.startswith("run:"):
            line = line[len("run:"):].strip()
        if line.startswith(prefix):
            out.append(shlex.split(line))
    return out


def _ci_suite_words() -> list[str]:
    runs = _ci_lines("pytest tests/")
    assert len(runs) == 1, f"CI's suite run is not one line: {runs}"
    return runs[0]


def _ci_pytest_plugins() -> set[str]:
    """The pytest plugins CI installs."""
    pkgs = {w for words in _ci_lines("pip install ") for w in words[2:]
            if not w.startswith("-")}
    return {p for p in pkgs if p.startswith("pytest-")}


def _bound_and_parallel(words: list[str]) -> dict[str, str]:
    """The parallelism (`-n <N>`) and per-test bound (`--timeout=<S>`) a
    pytest command's words pass."""
    out = {}
    for i, w in enumerate(words):
        if w == "-n":
            out["-n"] = words[i + 1]
        elif w.startswith("--timeout="):
            out["--timeout"] = w.split("=", 1)[1]
    return out


def _flags(cmd: str) -> dict[str, str]:
    return _bound_and_parallel(shlex.split(cmd))


def test_ci_runs_its_suite_parallel_with_a_per_test_bound():
    """The premise, read from CI: if CI stops running parallel with a
    per-test bound, the tests below stop demanding it."""
    ci = _bound_and_parallel(_ci_suite_words())
    assert set(ci) == {"-n", "--timeout"}, ci
    assert int(ci["--timeout"]) > 0


def test_canonical_test_command_carries_cis_bound_and_parallelism(leerie):
    ci = _bound_and_parallel(_ci_suite_words())
    cmd = leerie.resolve_blt(REPO)["test"]
    got = _flags(cmd)
    assert got.get("--timeout") == ci["--timeout"], cmd
    # Parallel on the CPUs leerie grants the command: `auto` sizes from its
    # affinity, where CI's fixed count is the CI runner's.
    assert got.get("-n") == "auto", cmd
    assert shlex.split(cmd)[:3] == ["python3", "-m", "pytest"], cmd


@pytest.mark.parametrize("diff", [
    ["tests/test_run_repo.py"],
    ["orchestrator/leerie.py", "tests/test_run_repo.py",
     "tests/test_run_layer.py", "docs/DESIGN.md"],
])
def test_scoped_measurement_carries_cis_bound_and_parallelism(leerie, diff):
    """The command leerie's per-subtask measurement actually runs: the
    declared proxy rendered over a diff, as `_select_subtask_axes` renders
    it."""
    ci = _bound_and_parallel(_ci_suite_words())
    tmpl = leerie.resolve_blt_scoped(REPO)["test"]
    cmd = leerie._render_scoped(tmpl, diff, "base")
    assert cmd is not None, tmpl
    got = _flags(cmd)
    assert got.get("--timeout") == ci["--timeout"], cmd
    assert got.get("-n") == "auto", cmd
    tests = [f for f in diff if f.startswith("tests/")]
    assert [w for w in shlex.split(cmd) if w.startswith("tests/")] == tests


def test_development_setup_installs_the_plugins_ci_runs_under(leerie):
    """The provision worker installs what the development setup says
    (`prompts/provision.md`: CONTRIBUTING wins over a generic command); its
    input is `_gather_provision_fixtures`. Every pytest plugin CI installs
    for a flag the declared commands pass must be in that setup, or `-n` /
    `--timeout` is an unknown argument and every measurement errors. CI's
    `pytest-cov` serves only `--cov`, a coverage report neither declared
    command asks for."""
    declared = " ".join([leerie.resolve_blt(REPO)["test"],
                         leerie.resolve_blt_scoped(REPO)["test"]])
    assert "--cov" not in declared
    needed = _ci_pytest_plugins() - {"pytest-cov"}
    assert needed == {"pytest-timeout", "pytest-xdist"}, needed

    fixtures = leerie._gather_provision_fixtures(REPO)
    contributing = fixtures.get("contributing") or ""
    installed = {w for line in contributing.splitlines()
                 if line.strip().startswith("pip install ")
                 for w in shlex.split(line.split("#", 1)[0])[2:]
                 if not w.startswith("-")}
    assert needed <= installed, (needed - installed, installed)
