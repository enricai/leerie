"""DESIGN §6 *Never the caller's either* (#1269): no git of leerie's, or of
its tests, works on the repository of the git command that started it.

A hook, an alias, `git bisect run` or `git rebase --exec` is handed `GIT_DIR`
and the rest of git's repository variables, which git obeys over `-C` and the
working directory. Each place leerie starts from a caller is run here for
real with those variables naming a bystander repository: the launcher (real,
stub `nerdctl`), a worktree script and an image build run by hand, the
installer's update step and a pytest session. The repository that was named must be the one acted on,
and the bystander must keep every byte.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, run_git_out
from tests.launcher_stub_run import make_world, run_argv, run_to_end
from tests.test_remote_image_keyed_by_inputs import _install, _launch_env

CALLER_ENV = REPO_ROOT / "scripts" / "git-caller-env.sh"
# `git -c`'s settings: the operator's, not a repository.
SETTINGS = {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}
# Names the list of the git installed here may lack. Measured on git 2.53.0,
# each of the first three breaks or hides a ref, or stops a git, in a
# repository other than the caller's. The last is a git's before 2.40, which
# has it on its own list.
BEYOND_GITS_LIST = {"GIT_QUARANTINE_PATH", "GIT_NAMESPACE", "GIT_ATTR_SOURCE",
                    "GIT_INTERNAL_SUPER_PREFIX"}


_git = run_git_out


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "f.txt").write_text(path.name)
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", path.name)
    return path


def _bytes(repo: Path) -> dict[str, bytes]:
    return {str(p.relative_to(repo)): p.read_bytes()
            for p in repo.rglob("*") if p.is_file()}


def _as_bisect(repo: Path) -> dict[str, str]:
    """What `git bisect run` hands its command in a linked worktree."""
    return {"GIT_DIR": str(repo / ".git")}


def _as_every_variable(repo: Path) -> dict[str, str]:
    g = str(repo / ".git")
    return {"GIT_DIR": g, "GIT_COMMON_DIR": g, "GIT_WORK_TREE": str(repo),
            "GIT_INDEX_FILE": f"{g}/index", "GIT_CONFIG": f"{g}/config",
            "GIT_OBJECT_DIRECTORY": f"{g}/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": f"{g}/objects",
            "GIT_QUARANTINE_PATH": f"{g}/objects/incoming",
            "GIT_NAMESPACE": "bystander", "GIT_ATTR_SOURCE": "no-such-tree",
            "GIT_PREFIX": "sub/"}


@pytest.fixture(params=[_as_bisect, _as_every_variable],
                ids=["git-dir", "every-variable"])
def bystander(request, tmp_path: Path) -> tuple[Path, dict[str, str]]:
    repo = _repo(tmp_path / "bystander")
    return repo, request.param(repo)


def _left_set(env: dict[str, str]) -> dict[str, str]:
    """`env` after leerie's file has been sourced over it."""
    r = subprocess.run(
        ["/bin/sh", "-euc", '. "$0"; exec "$1" -I -c '
         "'import json, os; print(json.dumps(dict(os.environ)))'",
         str(CALLER_ENV), sys.executable],
        env=env, check=True, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout)


def test_every_variable_git_names_a_repository_by_is_dropped() -> None:
    """git's own list, asked of the git installed here: a variable a later
    git adds turns this red rather than reaching leerie's git."""
    own = set(subprocess.run(["git", "rev-parse", "--local-env-vars"],
                             check=True, capture_output=True, text=True,
                             timeout=60).stdout.split())
    assert {"GIT_DIR", "GIT_INDEX_FILE"} | SETTINGS <= own
    names = own | BEYOND_GITS_LIST
    left = _left_set({n: "x" for n in names})
    assert names & set(left) == SETTINGS


def test_the_operators_settings_are_kept() -> None:
    env = {"GIT_CONFIG_PARAMETERS": "'a.b'='c'", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "color.ui", "GIT_CONFIG_VALUE_0": "never",
           "GIT_CONFIG_GLOBAL": "/x/gitconfig", "GIT_AUTHOR_NAME": "op",
           "GIT_SSH_COMMAND": "ssh -v"}
    left = _left_set({**env, "GIT_DIR": "/x"})
    # Leerie's own setting goes after them (*Done when it returns*).
    assert {k: v for k, v in left.items() if k.startswith("GIT_")} == {
        **env, "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_1": "maintenance.auto",
        "GIT_CONFIG_VALUE_1": "false"}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_launcher_runs_on_the_checkout_it_stands_in(
        tmp_path: Path, bystander) -> None:
    other, caller = bystander
    before = _bytes(other)
    w = make_world(tmp_path)
    rc, out = run_to_end(w, ["--no-push", "a task"], env_extra=caller)
    assert rc == 0, out
    argv = run_argv(w)
    work = [a for a in argv if ":/work/" in a and a.endswith(":ro")]
    assert work == [f"{w['repo'].resolve()}:/work/repo:ro"]
    # The orchestrator's environment is what this argv names.
    assert not [a for a in argv if a.startswith("GIT_")]
    assert _bytes(other) == before


def test_a_script_run_by_hand_cleans_the_repository_it_stands_in(
        tmp_path: Path, bystander) -> None:
    other, caller = bystander
    mine = _repo(tmp_path / "mine")
    for r in (mine, other):
        _git(r, "branch", "leerie/runs/r1")
    (tmp_path / "state" / "runs" / "r1").mkdir(parents=True)
    before = _bytes(other)
    r = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "cleanup.sh"), "--run-id", "r1",
         "--branches"], cwd=mine, capture_output=True, text=True, timeout=120,
        env={**os.environ, **caller, "LEERIE_STATE_DIR": str(
            tmp_path / "state")})
    assert r.returncode == 0, r.stdout + r.stderr
    assert _git(mine, "for-each-ref", "--format=%(refname)") == \
        "refs/heads/main"
    assert _bytes(other) == before


def test_an_image_build_run_by_hand_snapshots_its_own_checkout(
        tmp_path: Path, bystander) -> None:
    """The default tag is a digest of the snapshot build-push.sh takes."""
    other, caller = bystander
    inst = _install(tmp_path)
    before = _bytes(other)

    def tag(env: dict[str, str]) -> str:
        r = subprocess.run(
            ["bash", str(inst / "scripts" / "remote" / "build-push.sh"),
             "--app", "testapp", "--push", "--dry-run"], cwd=other,
            capture_output=True, text=True, timeout=120,
            env={**_launch_env(tmp_path), **env})
        assert r.returncode == 0, r.stdout + r.stderr
        return next(s.split()[-1] for s in r.stdout.splitlines()
                    if "image tag:" in s)
    own = tag({})
    assert own.startswith("registry.fly.io/testapp:9.9.9-")
    (inst / "orchestrator" / "leerie.py").write_text("# edited\n")
    edited = tag(caller)
    assert edited != own and edited == tag({})
    assert _bytes(other) == before


def _install_step() -> str:
    """install.sh's clone-or-update step, as shipped."""
    text = (REPO_ROOT / "scripts" / "install.sh").read_text()
    return text[text.index("# --- 3. clone or update"):
                text.index("# --- 4. symlink launcher")]


def test_the_installer_updates_its_own_checkout(
        tmp_path: Path, bystander) -> None:
    other, caller = bystander
    up = _repo(tmp_path / "up")
    prefix = tmp_path / "prefix"
    _git(tmp_path, "clone", "-q", str(up), str(prefix))
    (up / "f.txt").write_text("newer")
    _git(up, "commit", "-qam", "newer")
    before = _bytes(other)
    r = subprocess.run(
        ["bash", "-euo", "pipefail", "-c",
         'log() { :; }; err() { echo "$*" >&2; }; run() { "$@"; }\n'
         + _install_step()], cwd=tmp_path, capture_output=True, text=True,
        timeout=120, env={**os.environ, **caller, "PREFIX": str(prefix),
                          "REF": "main", "REPO_URL": str(up)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (prefix / "f.txt").read_text() == "newer"
    assert _git(prefix, "rev-parse", "HEAD") == _git(up, "rev-parse", "HEAD")
    assert _bytes(other) == before


def test_the_installer_carries_the_one_list() -> None:
    """It runs before any checkout exists, so it cannot source the file."""
    shipped = [s for s in CALLER_ENV.read_text().splitlines()
               if s and not s.startswith("#")]
    assert [s.split()[0] for s in shipped] == ["unset", "export"]
    step = _install_step().splitlines()
    at = step.index(shipped[0])
    assert step[at:at + 2] == shipped


_INNER = '''
import subprocess


def test_a_tests_git_is_in_its_own_repository(tmp_path):
    run = lambda *a: subprocess.run(
        ["git", *a], cwd=tmp_path, check=True, capture_output=True,
        text=True).stdout.strip()
    run("init", "-q", "-b", "main")
    run("config", "core.bare", "false")
    (tmp_path / "x").write_text("x")
    run("add", "x")
    run("commit", "-qm", "inner")
    assert run("rev-parse", "--absolute-git-dir") == str(tmp_path / ".git")
    assert run("log", "--format=%s") == "inner"
'''


def test_a_session_git_started_writes_only_its_tests_repositories(
        tmp_path: Path, bystander) -> None:
    other, caller = bystander
    before = _bytes(other)
    work = tmp_path / "w"
    work.mkdir()
    (work / "test_inner.py").write_text(_INNER)
    (work / "pytest.ini").write_text("[pytest]\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "no:xdist", "-p", "tests.conftest",
         "-c", str(work / "pytest.ini"), "--rootdir", str(work),
         "--basetemp", str(tmp_path / "bt"), str(work / "test_inner.py")],
        cwd=work, capture_output=True, text=True, timeout=300,
        env={**env, **caller, "PYTHONPATH": str(REPO_ROOT)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 passed" in r.stdout
    assert _bytes(other) == before
