"""DESIGN §6 *Done when it returns* (#1290): no git of leerie's, or of its
tests, leaves git's background maintenance writing a repository after the
command returned.

Asserted on what git starts (`GIT_TRACE2_EVENT` names every git process and
its arguments), not on the lock file a test would have to catch in time. Each
place a leerie process starts from is run for real in an environment without
the test session's own protection, and must run the git commands that start
maintenance when nobody says otherwise (the first test) without starting any.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, init_git_repo, run_git_out
from tests.launcher_stub_run import launch_env, make_world, reap
from tests.test_git_never_takes_the_callers_repository import _install_step

CALLER_ENV = REPO_ROOT / "scripts" / "git-caller-env.sh"
HOST_FINALIZE = REPO_ROOT / "scripts" / "host-finalize.sh"


class Traced:
    """An operator's environment (the session's own git settings taken out,
    a HOME that sets an identity only) whose gits are traced."""

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / "trace"
        self.dir.mkdir()
        home = tmp_path / "operator"
        home.mkdir()
        (home / ".gitconfig").write_text(
            "[user]\n\temail = op@leerie.invalid\n\tname = op\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_", "LEERIE_GIT_", "XDG_"))}
        self.env.update(HOME=str(home), GIT_TRACE2_EVENT=str(self.dir))

    def run(self, *argv: str, cwd: Path, **env: str) -> str:
        r = subprocess.run(argv, cwd=cwd, env={**self.env, **env},
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.strip()

    def git_commands(self) -> list[str]:
        """The first word after `git` and its options, of every git run."""
        out = []
        for f in self.dir.iterdir():
            for line in f.read_text().splitlines():
                e = json.loads(line)
                if e["event"] == "cmd_name":
                    out.append(e["name"])
        return out

    def quiet_after(self, *names: str) -> bool:
        """Whether git started no maintenance, having run every command in
        `names` (asserted, so a caller that ran none cannot pass)."""
        got = self.git_commands()
        assert set(names) <= set(got), got
        return "maintenance" not in got and "gc" not in got


@pytest.fixture
def traced(tmp_path: Path) -> Traced:
    return Traced(tmp_path)


def _upstream(tmp_path: Path) -> tuple[Path, Path]:
    """A repository, and a clone of it one commit behind."""
    up = init_git_repo(tmp_path / "up")
    run_git_out(tmp_path, "clone", "-q", str(up), str(tmp_path / "clone"))
    (up / "a.txt").write_text("newer\n")
    run_git_out(up, "commit", "-qam", "newer")
    return up, tmp_path / "clone"


def test_git_leaves_maintenance_behind_unless_told(tmp_path: Path,
                                                   traced: Traced) -> None:
    """What the rest of the file rules out, and that the trace shows it."""
    r = init_git_repo(tmp_path / "r")
    traced.run("git", "commit", "-q", "--allow-empty", "-m", "x", cwd=r)
    assert not traced.quiet_after("commit")


def test_the_sessions_git_leaves_none(tmp_path: Path, monkeypatch) -> None:
    """Every command a test sets a repository up with, the push to another
    repository on this host among them: git drops the environment's settings
    when it enters the receiving one."""
    up, clone = _upstream(tmp_path)
    run_git_out(tmp_path, "init", "-q", "--bare", str(tmp_path / "o.git"))
    t = Traced(tmp_path)
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(t.dir))
    run_git_out(clone, "commit", "-q", "--allow-empty", "-m", "mine")
    run_git_out(clone, "fetch", "-q", "origin")
    run_git_out(clone, "merge", "-q", "--no-edit", "origin/main")
    run_git_out(clone, "push", "-q", str(tmp_path / "o.git"), "main")
    assert t.quiet_after("commit", "fetch", "merge", "receive-pack")


def test_the_sessions_git_leaves_none_under_a_tests_own_config(
        tmp_path: Path, monkeypatch) -> None:
    """A test that gives its git another HOME or global config."""
    r = init_git_repo(tmp_path / "r")
    t = Traced(tmp_path)
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(t.dir))
    monkeypatch.setenv("HOME", t.env["HOME"])
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", f"{t.env['HOME']}/.gitconfig")
    run_git_out(r, "commit", "-q", "--allow-empty", "-m", "x")
    assert t.quiet_after("commit")


def test_the_setting_follows_the_operators_own(traced: Traced,
                                               tmp_path: Path) -> None:
    got = traced.run(
        "/bin/sh", "-euc", '. "$0"; git config --get-regexp '
        "'^(color.ui|maintenance.auto)$'", str(CALLER_ENV), cwd=tmp_path,
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="color.ui",
        GIT_CONFIG_VALUE_0="never")
    assert got.splitlines() == ["color.ui never", "maintenance.auto false"]


def test_the_installers_update_leaves_none(tmp_path: Path,
                                           traced: Traced) -> None:
    up, clone = _upstream(tmp_path)
    traced.run(
        "bash", "-euo", "pipefail", "-c",
        'log() { :; }; err() { echo "$*" >&2; }; run() { "$@"; }\n'
        + _install_step(), cwd=tmp_path, PREFIX=str(clone), REF="main",
        REPO_URL=str(up))
    assert (clone / "a.txt").read_text() == "newer\n"
    assert traced.quiet_after("fetch", "pull")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_launcher_leaves_none(tmp_path: Path, traced: Traced) -> None:
    """The real launcher, from an install whose upstream moved on: the fetch
    that tells the operator so. Whatever else it starts on the host (the
    finalize, the chain's merges, a remote run's fetches) inherits the
    environment that fetch ran in."""
    inst = tmp_path / "install"
    inst.mkdir()
    for name in ("leerie", "Dockerfile", "requirements.txt", "scripts",
                 "orchestrator", "prompts", "commands", ".claude-plugin",
                 "chain"):
        src = REPO_ROOT / name
        if src.is_dir():
            shutil.copytree(src, inst / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, inst / name)
    init_git_repo(inst)
    run_git_out(tmp_path, "clone", "-q", "--bare", str(inst),
                str(tmp_path / "up.git"))
    run_git_out(inst, "remote", "add", "origin", str(tmp_path / "up.git"))
    run_git_out(inst, "fetch", "-q", "origin")
    run_git_out(inst, "branch", "-q", "-u", "origin/main")
    run_git_out(inst, "commit", "-q", "--allow-empty", "-m", "ahead")
    run_git_out(inst, "push", "-q", "origin", "main")
    run_git_out(inst, "reset", "-q", "--hard", "HEAD~1")
    w = make_world(tmp_path)
    env = {k: v for k, v in launch_env(w).items()
           if not k.startswith(("GIT_", "XDG_CONFIG"))}
    try:
        r = subprocess.run(
            [str(inst / "leerie"), "--no-push", "a task"], cwd=w["repo"],
            env={**env, "GIT_TRACE2_EVENT": str(traced.dir)},
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=300, start_new_session=True)
    finally:
        reap(w["mark"])
    assert "commit(s) behind" in r.stderr, r.stdout + r.stderr
    assert traced.quiet_after("fetch")


def test_a_chains_merge_leaves_none(tmp_path: Path, traced: Traced) -> None:
    """chain/git_ops.py as the launcher starts it: in its environment."""
    up, clone = _upstream(tmp_path)
    run_git_out(up, "checkout", "-qb", "dep", "HEAD~1")
    (up / "dep.txt").write_text("d\n")
    run_git_out(up, "add", "-A")
    run_git_out(up, "commit", "-qm", "dep")
    traced.run(
        "bash", "-euc", '. "$0"; "$1" -c "$2" "$3"', str(CALLER_ENV),
        sys.executable, "import sys\n"
        "from chain.git_ops import synth_merge_branches as s\n"
        "s(sys.argv[1], 'main', ['dep'], 'stage')", str(clone),
        cwd=tmp_path, PYTHONPATH=str(REPO_ROOT))
    assert (clone / "dep.txt").read_text() == "d\n"
    assert traced.quiet_after("fetch", "merge")


def test_the_rebasers_repository_is_quiet_when_it_is_deleted(
        tmp_path: Path, traced: Traced) -> None:
    up, _ = _upstream(tmp_path)
    run_git_out(up, "branch", "leerie/runs/r1")
    traced.run(
        "bash", "-euc", '. "$0"; . "$1"; USER_REPO="$2"\n'
        '_host_finalize_rebase_repo "$3" leerie/runs/r1 main',
        str(CALLER_ENV), str(HOST_FINALIZE), str(up),
        str(tmp_path / "rebase.git"), cwd=tmp_path)
    assert run_git_out(tmp_path / "rebase.git", "rev-parse", "main") == \
        run_git_out(up, "rev-parse", "main")
    assert traced.quiet_after("clone", "fetch")


def test_a_worktree_script_run_by_hand_leaves_none(tmp_path: Path,
                                                   traced: Traced) -> None:
    """The take of a subtask tree's branch and integrate.sh's merge commit,
    in repositories nothing sealed."""
    mine = init_git_repo(tmp_path / "mine")
    state = str(tmp_path / "state")

    def sh(name: str, *a: str) -> str:
        return traced.run("bash", str(REPO_ROOT / "scripts" / name), *a,
                          cwd=mine, LEERIE_STATE_DIR=state)
    sh("setup-run.sh", "run1", "main")
    wt = Path(sh("new-worktree.sh", "s1", "run1").splitlines()[-1])
    (wt / "f.txt").write_text("f\n")
    run_git_out(wt, "add", "-A")
    run_git_out(wt, "commit", "-qm", "f")
    traced.run(
        "bash", "-euc", '. "$0"; leerie_take_tree_branch "$1" "$2"',
        str(REPO_ROOT / "scripts" / "worktree-lib.sh"),
        run_git_out(wt, "rev-parse", "--path-format=absolute",
                    "--git-common-dir"),
        run_git_out(wt, "symbolic-ref", "--short", "HEAD"), cwd=mine)
    sh("integrate.sh", "s1", "run1")
    assert run_git_out(mine, "log", "-1", "--format=%s", "leerie/runs/run1") \
        == "leerie: integrate s1"
    assert traced.quiet_after("fetch", "merge")


def test_the_orchestrators_git_leaves_none_and_a_workers_is_its_own(
        leerie, tmp_path: Path, traced: Traced) -> None:
    """`main()`'s environment, and what a worker and a repository command get
    of it: the repository's own settings."""
    r = init_git_repo(tmp_path / "r")
    traced.env["LEERIE_PROBE"] = "kept"
    own = dict(traced.env)
    leerie._own_git_settings(own)
    commit = ["commit", "-q", "--allow-empty", "-m", "x"]
    assert leerie._git_sync(["-C", str(r), *commit], env=own).returncode == 0
    assert traced.quiet_after("commit")
    theirs = leerie._repo_command_env(own)
    assert theirs == traced.env
    assert leerie._git_sync(["-C", str(r), *commit],
                            env=theirs).returncode == 0
    assert not traced.quiet_after("commit")


@pytest.mark.parametrize("operators", [
    {}, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "color.ui",
         "GIT_CONFIG_VALUE_0": "never"}], ids=["none", "one"])
def test_a_pushs_hook_gets_the_operators_settings(
        tmp_path: Path, traced: Traced, operators: dict[str, str]) -> None:
    co = init_git_repo(tmp_path / "co")
    run_git_out(tmp_path, "init", "-q", "--bare", str(tmp_path / "o.git"))
    run_git_out(co, "remote", "add", "origin", str(tmp_path / "o.git"))
    seen = tmp_path / "seen"
    hook = co / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\nenv | grep -E '^(GIT_CONFIG|OWN_GIT)' "
                    f"> '{seen}'\nexit 0\n")
    hook.chmod(0o755)
    traced.run("bash", "-euc", '. "$0"; . "$1"\n'
               '_repo_git_push "$2" -q origin HEAD:refs/heads/x\n'
               # The caller keeps leerie's setting after the push.
               "git config --get maintenance.auto", str(CALLER_ENV),
               str(HOST_FINALIZE), str(co), cwd=tmp_path, **operators)
    got = dict(s.split("=", 1) for s in seen.read_text().splitlines())
    # git hands the hook its own `-c core.hooksPath`; leerie's hook takes
    # that back, so what is left is the operator's.
    assert got == operators
