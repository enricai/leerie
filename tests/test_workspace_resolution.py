"""Workspace resolution for a single git repository (N=1): the alias is the
repo's basename, mounted at /work/<alias> with cwd /work; the state-root name
is unchanged; a non-git directory dies naming --repo."""
from __future__ import annotations

import subprocess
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


# --- `--repo`, the manifest and its trust (DESIGN §6 *The workspace*,
# *Workspace manifest is operator authority*) --------------------------------

def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t.invalid"]
    subprocess.run([*git, "init", "-q", str(path)], check=True)
    subprocess.run([*git, "-C", str(path), "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)
    return path


def _mount_and_alias(w: dict) -> tuple[list[str], list[str]]:
    argv = run_argv(w)
    return ([t for t in argv if ":/work/" in t],
            [t for t in argv if t.startswith("LEERIE_REPO_ALIAS=")])


def test_repo_flag_names_the_repository_from_any_directory(tmp_path: Path):
    """From a directory that is no repository, `--repo <path>` is the
    workspace: the named repository is mounted, under its basename."""
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "--repo", "repo", "a task"],
                         cwd=w["world"])
    assert rc == 0, out
    mounts, alias = _mount_and_alias(w)
    assert mounts == [f"{w['repo'].resolve()}:/work/repo:ro"]
    assert alias == ["LEERIE_REPO_ALIAS=repo"]
    assert "--repo" not in run_argv(w)


def test_repo_flag_with_an_alias_and_a_derived_alias(tmp_path: Path):
    """`--repo <alias>=<path>` names the alias; a directory name outside
    [a-z0-9-] still runs, under its normalised alias (`My_Repo` ->
    `my-repo`)."""
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "--repo=api=repo", "a task"],
                         cwd=w["world"])
    assert rc == 0, out
    assert _mount_and_alias(w) == (
        [f"{w['repo'].resolve()}:/work/api:ro"], ["LEERIE_REPO_ALIAS=api"])
    odd = _git_repo(w["world"] / "My_Repo")
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=odd,
                         env_extra={"LEERIE_STATE_DIR": str(w["world"] / "s2")})
    assert rc == 0, out
    assert _mount_and_alias(w) == (
        [f"{odd.resolve()}:/work/my-repo:ro"], ["LEERIE_REPO_ALIAS=my-repo"])


@pytest.mark.parametrize("argv, says", [
    (["--repo", "Bad_A=repo"], "must match [a-z0-9][a-z0-9-]*"),
    (["--repo", "nowhere"], "is not a git work tree"),
])
def test_a_bad_repo_flag_stops_before_any_container(tmp_path: Path, argv,
                                                    says):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", *argv, "a task"], cwd=w["world"])
    assert rc == 1, out
    assert says in out
    assert run_argv(w) == []


def test_more_than_one_repository_is_stage_2(tmp_path: Path):
    w = make_world(tmp_path)
    _git_repo(w["world"] / "web")
    rc, out = run_to_end(w, ["--no-push", "--repo", "repo", "--repo", "web",
                             "a task"], cwd=w["world"])
    assert rc == 1, out
    assert "names 2 repositories" in out and "stage 2" in out
    assert run_argv(w) == []


def test_no_workspace_dies_naming_both_ways_and_the_repos_seen(
        tmp_path: Path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["world"])
    assert rc == 1, out
    assert "--repo <path>" in out and "leerie workspace init <path>" in out
    assert "git repositories here:" in out and str(w["repo"]) in out
    assert run_argv(w) == []


def _manifest(w: dict, body: str) -> Path:
    mf = w["world"] / "leerie-workspace.toml"
    mf.write_text(body)
    return mf


def test_a_manifest_is_used_only_once_trusted_and_only_as_trusted(
        tmp_path: Path):
    """The manifest names the repository and the state root's name; it is
    refused until `leerie workspace trust`, and again once edited."""
    w = make_world(tmp_path)
    _manifest(w, 'name = "shop"  # the workspace\n[repos.svc]\n'
                 'path = "repo"\n')
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["world"])
    assert rc == 1 and "is not trusted" in out, out
    assert run_argv(w) == []

    rc, out = run_to_end(w, ["workspace", "trust"], cwd=w["world"])
    assert rc == 0 and "trusted" in out, out
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["world"],
                         env_extra={"LEERIE_STATE_DIR": ""})
    assert rc == 0, out
    assert _mount_and_alias(w) == (
        [f"{w['repo'].resolve()}:/work/svc:ro"], ["LEERIE_REPO_ALIAS=svc"])
    assert (w["home"] / ".leerie" / "shop" / ".owner").exists()

    _manifest(w, 'name = "shop"\n[repos.svc]\npath = "./repo"\n')
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["world"])
    assert rc == 1 and "is not trusted" in out, out


def test_a_manifest_inside_a_work_tree_is_refused(tmp_path: Path):
    """Repository content chooses no workspace: a manifest in a checkout is
    refused, never read (even by `workspace trust`)."""
    w = make_world(tmp_path)
    (w["repo"] / "sub" / "leerie-workspace.toml").write_text(
        '[repos.x]\npath = ".."\n')
    for argv in (["--no-push", "a task"], ["workspace", "trust"]):
        rc, out = run_to_end(w, argv, cwd=w["repo"] / "sub")
        assert rc == 1 and "inside a git work tree" in out, out
    assert run_argv(w) == []


def test_a_manifest_line_outside_its_shape_stops_naming_it(tmp_path: Path):
    """Never trusted, never run: a manifest means only what the reader
    read."""
    w = make_world(tmp_path)
    _manifest(w, '[repos.svc]\npath = "repo"\nhooks = "x"\n')
    rc, out = run_to_end(w, ["workspace", "trust"], cwd=w["world"])
    assert rc == 1 and "line 3: key 'hooks' does not belong here" in out, out
    # Trust refused it, so a run refuses it unread.
    rc, out = run_to_end(w, ["--no-push", "a task"], cwd=w["world"])
    assert rc == 1 and "is not trusted" in out, out
    assert run_argv(w) == []


def test_workspace_init_writes_and_trusts_a_manifest(tmp_path: Path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["workspace", "init", "repo"], cwd=w["world"])
    assert rc == 0, out
    assert (w["world"] / "leerie-workspace.toml").read_text() == (
        'name = "world"\n[repos.repo]\npath = "repo"\n')
    rc, out = run_to_end(w, ["workspace"], cwd=w["world"])
    assert rc == 0, out
    assert "workspace world (from manifest" in out
    assert f"repo  {w['repo'].resolve()}" in out
    assert "manifest trusted" in out
    rc, out = run_to_end(w, ["workspace", "init", "repo"], cwd=w["world"])
    assert rc == 1 and "already exists" in out, out
