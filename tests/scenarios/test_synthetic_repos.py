"""The synthetic repositories really do tell a defect from its fix, and their
offline installs really run, through the commands leerie would read."""
from __future__ import annotations

import os
import shlex
import subprocess

import pytest

from tests.conftest import run_git_cwd_first_stdout
from tests.scenarios.synthetic_repos import LANGUAGES, build_repo


def _project_env(tmp_path) -> dict[str, str]:
    env = dict(os.environ)
    # The configured commands are a fresh project's: no option of the outer
    # pytest run, and a private npm cache.
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("NODE_TEST_CONTEXT", None)
    env["npm_config_cache"] = str(tmp_path / "npm-cache")
    return env


def _run(argv, repo, tmp_path) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), cwd=repo.path, env=_project_env(tmp_path),
                          capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("with_manifest", [False, True])
@pytest.mark.parametrize("fixed", [False, True])
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_configured_commands_tell_the_defect_from_the_fix(
        leerie, tmp_path, language, fixed, with_manifest):
    repo = build_repo(tmp_path / "repo", language, fixed=fixed,
                      with_manifest=with_manifest)
    canonical = leerie.resolve_blt(repo.path)["test"]
    scoped = leerie.resolve_blt_scoped(repo.path)["test"].replace(
        "{test_files}", repo.test_path)
    for command in (canonical, scoped):
        result = _run(shlex.split(command), repo, tmp_path)
        assert (result.returncode == 0) is fixed, result.stdout + result.stderr
        # One real test ran and judged the code; not a collection error.
        counted = ("pass", "passed") if fixed else ("fail", "failed")
        tally = {"python": f"1 {counted[1]}",
                 "javascript": f"{counted[0]} 1"}[language]
        assert tally in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_repo_is_committed_on_main_and_clean(tmp_path, language):
    repo = build_repo(tmp_path / "repo", language, with_manifest=True)
    assert run_git_cwd_first_stdout(
        repo.path, "branch", "--show-current") == "main"
    assert run_git_cwd_first_stdout(repo.path, "rev-parse", "HEAD") == repo.base
    assert run_git_cwd_first_stdout(repo.path, "status", "--porcelain") == ""
    assert (repo.path / repo.source_path).read_text() == repo.defect_source
    assert repo.fixed_source != repo.defect_source


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_manifest_variant_installs_offline_and_stays_clean(
        leerie, tmp_path, language):
    repo = build_repo(tmp_path / "repo", language, with_manifest=True)
    result = _run(repo.install_argv, repo, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    installed = {"python": ".deps/tinylabel.py",
                 "javascript": "node_modules/tinylabel/index.js"}[language]
    assert (repo.path / installed).is_file()
    assert run_git_cwd_first_stdout(repo.path, "status", "--porcelain") == ""


@pytest.mark.parametrize("language", LANGUAGES)
def test_leerie_takes_the_install_by_the_route_the_builder_states(
        leerie, tmp_path, language):
    repo = build_repo(tmp_path / "repo", language, with_manifest=True)
    table = leerie._detect_recipe_from_lockfiles(repo.path)
    if language == "javascript":
        assert [tuple(e["command"]) for e in table] == [repo.install_argv]
    else:
        # The table abstains, so the `provision` worker names the install.
        assert table == []
        leerie._validate_provision_recipe([{
            "kind": "install", "command": list(repo.install_argv),
            "working_dir": "."}])


def test_a_repo_without_a_manifest_has_nothing_to_install(leerie, tmp_path):
    for language in LANGUAGES:
        repo = build_repo(tmp_path / language, language)
        assert repo.install_argv is None
        assert leerie._detect_recipe_from_lockfiles(repo.path) == []
