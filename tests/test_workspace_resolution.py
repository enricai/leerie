"""Workspace resolution in the launcher: precedence, aliases, the state-root
name and its .owner, inspect dirs and `leerie workspace`, for one repository
(unchanged: mounted at /work/<alias>, state root named by its basename) and
for several (DESIGN §6 *The workspace*)."""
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


def _two_repos(w: dict) -> tuple[Path, Path]:
    return w["repo"].resolve(), _git_repo(w["world"] / "api").resolve()


def _listed(out: str) -> list[str]:
    return [l for l in out.splitlines() if l.startswith("  ")
            and not l.startswith("  manifest")]


def _default_state(w: dict, args: list[str], name: str,
                   cwd: Path | None = None) -> tuple[Path, str]:
    """Launch with no state-dir override; the root it claimed. What the
    launch does after claiming it is not asserted here."""
    _, out = run_to_end(w, ["--no-push", *args, "a task"],
                        cwd=cwd or w["world"],
                        env_extra={"LEERIE_STATE_DIR": ""})
    return w["home"] / ".leerie" / name, out


def test_repo_flags_resolve_exactly_the_named_repositories(tmp_path: Path):
    """Two `--repo` flags win over the manifest above and the enclosing git
    repository; the set is listed in alias order, and nothing else is in
    it."""
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    other = _git_repo(w["world"] / "other")
    _manifest(w, '[repos.other]\npath = "other"\n')
    rc, out = run_to_end(w, ["--repo", str(repo), "--repo", f"zed={api}",
                             "workspace"], cwd=other)
    assert rc == 0, out
    assert "workspace repo+zed (from --repo)" in out
    assert _listed(out) == [f"  repo  {repo}", f"  zed  {api}"]


def test_a_two_repo_manifest_beats_the_git_repository(tmp_path: Path):
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    _manifest(w, 'name = "shop"\n[repos.web]\npath = "repo"\n'
                 '[repos.api]\npath = "api"\n')
    # Below the manifest but in no repository: the manifest applies.
    below = w["world"] / "bin"
    rc, out = run_to_end(w, ["workspace"], cwd=below)
    assert rc == 0, out
    assert "workspace shop (from manifest" in out
    assert _listed(out) == [f"  api  {api}", f"  web  {repo}"]


@pytest.mark.parametrize("argv, says", [
    (["--repo", "x=repo", "--repo", "x=api"], "two repositories are both 'x'"),
    (["--repo", "repo", "--repo", "nested/repo"],
     "two repositories are both 'repo'"),
    (["--repo", "repo", "--repo", "b=repo/sub"], "named twice"),
])
def test_colliding_repositories_die(tmp_path: Path, argv, says):
    w = make_world(tmp_path)
    _two_repos(w)
    _git_repo(w["world"] / "nested" / "repo")
    rc, out = run_to_end(w, ["--no-push", *argv, "a task"], cwd=w["world"])
    assert rc == 1, out
    assert says in out
    assert run_argv(w) == []


def test_state_root_of_several_repositories_and_its_owner(tmp_path: Path):
    """Unnamed: the sorted aliases joined with `+`; .owner records every top
    level, and a different set under the same name is refused."""
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    flags = ["--repo", "repo", "--repo", "api"]
    root, out = _default_state(w, flags, "api+repo")
    owner = f"api={api}\nrepo={repo}\n"
    assert (root / ".owner").read_text() == owner, out
    _git_repo(w["world"] / "elsewhere" / "api")
    _, out = _default_state(
        w, ["--repo", "repo", "--repo", "elsewhere/api"], "api+repo")
    assert "state-dir collision" in out, out
    assert f"api={api}" in out and "elsewhere/api" in out
    assert (root / ".owner").read_text() == owner


def test_a_manifest_name_names_the_state_root(tmp_path: Path):
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    _manifest(w, 'name = "shop"\n[repos.web]\npath = "repo"\n'
                 '[repos.api]\npath = "api"\n')
    rc, out = run_to_end(w, ["workspace", "trust"], cwd=w["world"])
    assert rc == 0, out
    root, out = _default_state(w, [], "shop")
    assert (root / ".owner").read_text() == f"api={api}\nweb={repo}\n", out


def test_state_root_inside_any_repository_is_refused(tmp_path: Path):
    w = make_world(tmp_path)
    _, api = _two_repos(w)
    rc, out = run_to_end(
        w, ["--no-push", "--repo", "repo", "--repo", "api", "a task"],
        cwd=w["world"], env_extra={"LEERIE_STATE_DIR": str(api / "state")})
    assert rc == 1, out
    assert f"overlaps the checkout {api}" in out
    assert not (api / "state").exists()


@pytest.mark.parametrize("repos", [
    ["--repo", "repo"], ["--repo", "repo", "--repo", "api"]])
@pytest.mark.parametrize("via_env", [False, True])
def test_a_workspace_repository_is_no_inspect_dir(tmp_path: Path, repos,
                                                  via_env):
    w = make_world(tmp_path)
    repo, _ = _two_repos(w)
    flag = [] if via_env else ["--inspect-dir", str(repo)]
    rc, out = run_to_end(
        w, ["--no-push", *repos, *flag, "a task"], cwd=w["world"],
        env_extra={"LEERIE_INSPECT_DIRS": str(repo)} if via_env else {})
    assert rc == 1, out
    assert "is the workspace repository 'repo'" in out
    assert run_argv(w) == []


def test_other_inspect_dirs_still_work(tmp_path: Path):
    """A directory outside the workspace mounts under /inspect; one inside a
    repository is passed as its path beneath that repository's mount."""
    w = make_world(tmp_path)
    ref = w["world"] / "ref"
    ref.mkdir()
    rc, out = run_to_end(
        w, ["--no-push", "--inspect-dir", str(ref), "--inspect-dir",
            str(w["repo"] / "sub"), "a task"], cwd=w["repo"])
    assert rc == 0, out
    argv = run_argv(w)
    assert f"{ref.resolve()}:/inspect/ref:ro" in argv
    passed = [argv[i + 1] for i, t in enumerate(argv) if t == "--inspect-dir"]
    assert passed == ["/inspect/ref", f"/work/{w['repo'].name}/sub"]


@pytest.mark.parametrize("argv", [["--repo", "."], ["--repo", "sub/.."]])
def test_a_dot_path_takes_the_repositorys_name(tmp_path: Path, argv):
    w = make_world(tmp_path)
    (w["repo"] / "sub").mkdir(exist_ok=True)
    rc, out = run_to_end(w, [*argv, "workspace"], cwd=w["repo"])
    assert rc == 0, out
    assert _listed(out) == [f"  repo  {w['repo'].resolve()}"]


def test_relative_paths_at_several_repositories(tmp_path: Path):
    """From inside a repository a relative task file and --answers value are
    passed as `<alias>/<subdir>/...`, relative to /work."""
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    sub = repo / "sub"
    sub.mkdir(exist_ok=True)
    (sub / "t.md").write_text("a task\n")
    rc, out = run_to_end(
        w, ["--no-push", "--repo", str(repo), "--repo", str(api),
            "--answers", "a.json", "t.md"], cwd=sub)
    assert rc == 0, out
    argv = run_argv(w)
    assert "repo/sub/t.md" in argv
    assert argv[argv.index("--answers") + 1] == "repo/sub/a.json"


@pytest.mark.parametrize("args", [
    ["t.md"], ["--answers", "a.json", "a task"],
    ["--answers=a.json", "a task"]])
def test_relative_path_inside_no_repository_dies(tmp_path: Path, args):
    w = make_world(tmp_path)
    _two_repos(w)
    (w["world"] / "t.md").write_text("a task\n")
    rc, out = run_to_end(
        w, ["--no-push", "--repo", "repo", "--repo", "api", *args],
        cwd=w["world"])
    assert rc == 1, out
    assert "inside none of the workspace's repositories" in out
    assert run_argv(w) == []


def test_config_needs_one_repository(tmp_path: Path):
    w = make_world(tmp_path)
    _two_repos(w)
    rc, out = run_to_end(w, ["--repo", "repo", "--repo", "api", "config"],
                         cwd=w["world"])
    assert rc == 1, out
    assert "name one" in out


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


# --- the run over several repositories (DESIGN §6 *N>1 before stages 3–5*)

_TWO = ["--repo", "repo", "--repo", "api"]


def _env_values(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, t in enumerate(argv) if t == "-e"]


@pytest.mark.parametrize("tail", [["a task"], ["resume", "--push"]])
def test_several_repositories_are_mounted_and_never_pushed(tmp_path: Path,
                                                           tail):
    """Each repository read-only at `/work/<alias>`, the container in /work,
    the aliases named, no one repository named, and the run non-pushing
    whatever the command line says."""
    w = make_world(tmp_path)
    repo, api = _two_repos(w)
    args = [*tail, *_TWO] if tail[0] == "resume" else [*_TWO, *tail]
    rc, out = run_to_end(w, args, cwd=w["world"])
    assert rc == 0, out
    argv = run_argv(w)
    assert [t for t in argv if ":/work/" in t] == [
        f"{api}:/work/api:ro", f"{repo}:/work/repo:ro"]
    assert argv[argv.index("-w") + 1] == "/work"
    env = _env_values(argv)
    assert "LEERIE_REPO_ALIASES=api,repo" in env
    assert "USER_REPO=api+repo" in env
    assert not [e for e in env if e.startswith(
        ("LEERIE_REPO_ALIAS=", "LEERIE_REPO_DIR="))]
    assert "--no-push" in argv
    assert "delivery of a run over more than one repository" in out


@pytest.mark.parametrize("flag, crosses", [
    ([], True), (["--pr-base-branch", "x"], False)])
def test_manifest_pr_bases_cross_unless_the_operator_names_one(
        tmp_path: Path, flag, crosses):
    w = make_world(tmp_path)
    _two_repos(w)
    _manifest(w, '[repos.web]\npath = "repo"\npr_base = "develop"\n'
                 '[repos.api]\npath = "api"\n')
    rc, out = run_to_end(w, ["workspace", "trust"], cwd=w["world"])
    assert rc == 0, out
    rc, out = run_to_end(w, [*flag, "a task"], cwd=w["world"])
    assert rc == 0, out
    assert ("LEERIE_REPO_PR_BASES=web=develop" in run_argv(w)) is crosses


@pytest.mark.parametrize("args, env, says", [
    (["--runtime", "fly", "a task"], {}, "the fly runtime"),
    (["--runtime=ec2", "a task"], {}, "the ec2 runtime"),
    (["a task"], {"LEERIE_RUNTIME": "fly"}, "the fly runtime"),
    (["chain", "a task"], {}, "leerie chain"),
    (["re-seed", "r1"], {}, "leerie re-seed"),
])
def test_what_stage_5_delivers_dies_before_any_container(
        tmp_path: Path, args, env, says):
    w = make_world(tmp_path)
    _two_repos(w)
    rc, out = run_to_end(w, [*_TWO, *args], cwd=w["world"], env_extra=env)
    assert rc == 1, out
    assert says in out and "stage 5" in out
    assert not (w["world"] / "nerdctl.calls").exists()


@pytest.mark.parametrize("bad, says", [
    ("link", "is a symbolic link"),
    ("key", "leerie.toml sets runtime"),
])
def test_each_repositorys_config_is_checked(tmp_path: Path, bad, says):
    w = make_world(tmp_path)
    repo, _ = _two_repos(w)
    # `repo` sorts after `api`: not only the first repository is checked.
    if bad == "link":
        (repo / "leerie.toml").symlink_to(repo / "README.md")
    else:
        (repo / "leerie.toml").write_text('runtime = "fly"\n')
    rc, out = run_to_end(w, [*_TWO, "a task"], cwd=w["world"])
    assert rc == 1, out
    assert says in out and str(repo) in out
    assert run_argv(w) == []



def test_a_linked_worktree_among_several_repositories_dies(tmp_path: Path):
    w = make_world(tmp_path)
    repo, _ = _two_repos(w)
    linked = w["world"] / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q",
                    "--detach", str(linked)], check=True)
    # `linked` sorts after `api`: not only the first repository is checked.
    rc, out = run_to_end(
        w, ["--repo", "api", "--repo", "linked", "a task"], cwd=w["world"])
    assert rc == 1, out
    assert f"{linked.resolve()} is a linked git worktree" in out
    assert run_argv(w) == []


@pytest.mark.parametrize("repos, applies", [
    (["--repo", "repo"], True), (_TWO, False)])
def test_no_repositorys_leerie_toml_sets_a_run_level_knob_at_several(
        tmp_path: Path, repos, applies):
    """`skip_repo_map` in a repository's leerie.toml is a run-level setting of
    the launcher's: honoured with that repository alone, ignored among
    several, whichever repository holds it."""
    w = make_world(tmp_path)
    for r in _two_repos(w):
        (r / "leerie.toml").write_text("skip_repo_map = true\n")
    rc, out = run_to_end(w, ["--no-push", *repos, "a task"], cwd=w["world"])
    assert rc == 0, out
    assert ("--skip-repo-map" in run_argv(w)) is applies


@pytest.mark.parametrize("repos", [["--repo", "repo"], _TWO])
def test_no_repositorys_leerie_toml_is_read_for_no_push_at_several(
        tmp_path: Path, repos):
    """A value that stops a run of that repository alone as unreadable is
    never read among several, which are not pushed whatever it says."""
    w = make_world(tmp_path)
    repo, _ = _two_repos(w)
    (repo / "leerie.toml").write_text("no_push = maybe\n")
    rc, out = run_to_end(w, [*repos, "a task"], cwd=w["world"])
    if repos == _TWO:
        assert rc == 0, out
        assert "--no-push" in run_argv(w)
    else:
        assert rc == 1, out
        assert "is not a boolean" in out
        assert run_argv(w) == []
