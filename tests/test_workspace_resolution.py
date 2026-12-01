"""Workspace resolution for a single git repository (N=1): the alias is the
repo's basename, mounted at /work/<alias> with cwd /work; the state-root name
is unchanged; a non-git directory dies naming --repo."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.launcher_stub_run import make_world, run_argv, run_to_end

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="reads /proc")


def test_single_repo_mounts_at_work_alias(tmp_path: Path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["repo"])
    assert rc == 0, out
    argv = run_argv(w)
    alias = w["repo"].name
    assert f"{w['repo'].resolve()}:/work/{alias}:ro" in argv
    assert f"LEERIE_REPO_DIR=/work/{alias}" in argv
    assert argv[argv.index("-w") + 1] == "/work"


def test_state_root_name_is_the_basename(tmp_path: Path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["repo"],
                         env_extra={"LEERIE_STATE_DIR": ""})
    assert rc == 0, out
    assert (w["home"] / ".leerie" / w["repo"].name / ".owner").exists()


def test_non_git_directory_dies_naming_repo(tmp_path: Path):
    w = make_world(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=plain)
    assert rc == 1, out
    assert "--repo" in out
    assert run_argv(w) == []
