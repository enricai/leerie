"""A base-tree reader's repository holds only the commits it is given
(DESIGN §8, #662). A git a reader's granted program starts — `awk`'s
`system()` or a pipe in its program, GNU `sed`'s `e` — is read by no rule
on the command line, so the rule is the repository: whatever starts it, git
finds HEAD's commit and the commits the call names, and no other repository
is readable.

Driven through the real `claude_p` -> `_invoke` -> Landlock shim, with a stub
`claude` that runs each command as the CLI runs a Bash-tool command (through
`CLAUDE_CODE_SHELL_PREFIX`, so it is the worker's own) and reports what it
printed. The run's repository has a branch `other` holding a file HEAD lacks:
the deliverable a history-spanning reader would "find".
"""
from __future__ import annotations

import asyncio
import functools
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import (REPO_ROOT, needs_landlock, run_git_out,
                            skip_without_landlock)

RUN_ID = "readerrepo00"
SHIM = REPO_ROOT / "scripts" / "landlock_exec.py"

STUB = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
sys.stdin.read()
out = {}
for name, cmd in json.loads(os.environ["STUB_CMDS"]):
    # As the CLI runs a Bash-tool command: through the shell prefix, which
    # marks it as the worker's own (`worker-shell.py`).
    r = subprocess.run([os.environ["CLAUDE_CODE_SHELL_PREFIX"], cmd],
                       capture_output=True, text=True)
    out[name] = r.stdout + r.stderr
# The CLI's own git: the `git` first on its PATH, unmarked.
r = subprocess.run(["git", "rev-list", "--all"], capture_output=True,
                   text=True)
out["cli git"] = r.stdout + r.stderr
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "result": "ok", "session_id": "s1",
                  "structured_output": out,
                  "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''


_git = functools.partial(run_git_out, config=("user.email=t@x",
                                              "user.name=t"))


def _shim():
    spec = importlib.util.spec_from_file_location("lk_reader", SHIM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """A run whose repository holds `base`, HEAD (`head`, one commit on) and
    a branch `other` holding `deliverable.txt`; a judgment tree (a worktree
    of the run repository at HEAD, as `_judge_checkout` makes one); a stub
    `claude` on PATH."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    (user / "f.txt").write_text("f\n")
    _git(user, "add", "-A")
    _git(user, "commit", "-qm", "base")
    base = _git(user, "rev-parse", "HEAD")
    (user / "g.txt").write_text("g\n")
    _git(user, "add", "-A")
    _git(user, "commit", "-qm", "head")
    head = _git(user, "rev-parse", "HEAD")
    _git(user, "checkout", "-qb", "other")
    (user / "deliverable.txt").write_text("DELIVERABLE\n")
    _git(user, "add", "-A")
    _git(user, "commit", "-qm", "other")
    other = _git(user, "rev-parse", "HEAD")
    _git(user, "checkout", "-q", "main")
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=user)
    st.data = {"verbosity": "quiet", "worker_count": 0,
               "repos": {os.environ["LEERIE_REPO_ALIAS"]: {
                   "working_branch": "main"}}}
    st.save()
    (st.run_dir / "logs").mkdir(parents=True, exist_ok=True)
    repo = leerie._ensure_run_repo(st)
    subprocess.run(["git", "--git-dir", str(repo), "fetch", "-q", str(user),
                    "other:refs/heads/other"], check=True)
    tree = leerie._run_worktrees(st.run_dir) / "judge-tree"
    subprocess.run(["git", "--git-dir", str(repo), "worktree", "add", "-q",
                    "--detach", str(tree), head], check=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "claude").write_text(STUB)
    (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return {"st": st, "user": user, "repo": repo, "tree": tree,
            "base": base, "head": head, "other": other}


def _cmds(w: dict) -> list[list[str]]:
    o = w["other"]
    return [
        ["awk system", "awk 'BEGIN{system(\"git rev-list --all\")}'"],
        ["awk pipe", "awk 'BEGIN{print \"x\" | \"git cat-file -p "
         + o + ":deliverable.txt\"}'"],
        ["sed e", "echo | sed 'e git log --all --format=%H'"],
        ["object", f"git cat-file -t {o}"],
        ["run repository",
         f"git --git-dir {w['repo']} log --all --format=%H"],
        ["user checkout", f"git -C {w['user']} log --all --format=%H"],
        ["status", "git status --porcelain"],
        ["diff base", f"git diff --stat {w['base']}"],
        ["show head", "git show HEAD:g.txt"],
    ]


def _read(leerie, w: dict, monkeypatch, *, tools=None, revisions=None):
    monkeypatch.setenv("STUB_CMDS", json.dumps(_cmds(w)))
    return asyncio.run(leerie.claude_p(
        user_prompt="read", system_prompt="sys", schema_key="delivery_judge",
        cwd=str(w["tree"]), allowed_tools=tools or leerie.TREE_READER_TOOLS,
        max_turns=1, autonomous=False, caps=dict(leerie.DEFAULT_CAPS),
        st=w["st"], model="haiku", sid="reader",
        **({"read_revisions": revisions} if revisions else {})))


def _leaked(w: dict, out: dict) -> list[str]:
    """Every output holding the other branch's file, or naming its commit
    when the command did not (git's own error echoes a revision it was
    given: "path … does not exist in '<sha>'")."""
    named = {name for name, cmd in _cmds(w) if w["other"] in cmd}
    return sorted(k for k, v in out.items()
                  if "DELIVERABLE" in v
                  or (w["other"] in v and k not in named))


@needs_landlock
@skip_without_landlock
@pytest.mark.parametrize("tools", ["TREE_READER_TOOLS",
                                   "SATISFIED_PROBE_TOOLS"])
def test_no_git_a_reader_starts_reaches_another_commit(leerie, world,
                                                       monkeypatch, tools):
    """Not isolated (this host): no overlay, so the tree's `.git` names the
    run repository, which the reader's grant no longer reads — every git
    fails closed, and none reaches `other`. Before the rule, `awk`'s
    `system()` listed `other`'s commit and the pipe printed its file."""
    w = world
    out = _read(leerie, w, monkeypatch, tools=getattr(leerie, tools),
                revisions=[w["base"]] if tools == "TREE_READER_TOOLS"
                else None)
    assert _leaked(w, out) == []
    # The other repositories are not repositories to the reader at all.
    for k in ("run repository", "user checkout", "awk system", "sed e"):
        assert not any(len(t) == 40 for t in out[k].split()), (k, out[k])
    # And the reader's repository is gone with the call.
    assert not list((w["st"].run_dir / "reader-repos").iterdir())


@needs_landlock
@skip_without_landlock
def test_a_worker_that_is_no_base_tree_reader_still_reads_the_run(
        leerie, world, monkeypatch):
    """The converse: the same commands under INSPECT_TOOLS (no base-tree
    list) reach `other` — the fixture's branch is reachable, so the
    assertion above is the grant's and not an empty world."""
    w = world
    out = _read(leerie, w, monkeypatch, tools=leerie.INSPECT_TOOLS)
    assert "awk system" in _leaked(w, out)
    assert "run repository" in _leaked(w, out)


def test_the_reader_repository_holds_only_the_given_commits(leerie, world):
    """`_make_reader_repo`: HEAD and the given commit, shallow; no ref but
    HEAD; no object of `other`; an index of HEAD's tree, so status of the
    tree is clean."""
    w = world
    commits = leerie._reader_commits(w["tree"], [w["base"]])
    assert commits == [w["head"], w["base"]]
    dest = leerie._reader_repo_dir(w["st"].run_dir, w["tree"], commits)
    leerie._make_reader_repo(w["tree"], commits, dest)
    gd = ["git", "--git-dir", str(dest / "repo")]

    def g(*a: str) -> subprocess.CompletedProcess:
        return subprocess.run([*gd, *a], capture_output=True, text=True)
    assert g("for-each-ref").stdout == ""
    assert g("rev-list", "--all").stdout.split() == [w["head"]]
    assert g("cat-file", "-e", w["other"]).returncode != 0
    assert g("cat-file", "-e", f"{w['base']}^{{commit}}").returncode == 0
    objs = {ln.split()[0] for ln in g(
        "cat-file", "--batch-all-objects", "--batch-check").stdout.splitlines()}
    other_blob = _git(w["user"], "rev-parse", "other:deliverable.txt")
    assert other_blob not in objs
    assert set(g("rev-parse", "HEAD").stdout.split()) == {w["head"]}
    st = subprocess.run([*gd, "--work-tree", str(w["tree"]), "status",
                         "--porcelain"], capture_output=True, text=True)
    assert (st.returncode, st.stdout) == (0, "")
    assert (dest / "view" / ".git").read_text() == \
        f"gitdir: {dest / 'repo'}\n"


def test_a_revision_that_is_no_commit_fails_the_call(leerie, world):
    with pytest.raises(leerie.WorkerError):
        leerie._reader_commits(world["tree"], ["no-such-ref"])


def test_a_readers_grant(leerie, world):
    """The grant itself: the reader's repository read and laid over its
    tree; the run repository, the tree's and the user's checkout not read;
    the CLI's own git named to the reader's repository."""
    w = world
    st = w["st"]
    dest = st.run_dir / "reader-repos" / "k"
    g = leerie._worker_grants(
        run_dir=st.run_dir, state=st.data, schema_key="satisfied_probe",
        cwd=w["tree"], allowed_tools=leerie.SATISFIED_PROBE_TOOLS,
        env={}, state_root=leerie._checked_state_root(st),
        checkouts=[w["user"]], reader_repo=dest)
    real = {os.path.realpath(p) for p in g.ro}
    user = os.path.realpath(w["user"])
    assert not [p for p in real if p == user or p.startswith(user + "/")]
    assert os.path.realpath(w["repo"]) not in real
    assert os.path.realpath(dest) in real
    view = [o for o in g.overlays
            if o.target == os.path.realpath(w["tree"])]
    assert [o.lowers for o in view] == [(os.path.realpath(dest / "view"),)]
    assert g.git_dir == os.path.realpath(dest / "repo")
    with pytest.raises(ValueError):
        leerie._worker_grants(
            run_dir=st.run_dir, state=st.data, schema_key="satisfied_probe",
            cwd=w["tree"], allowed_tools=leerie.SATISFIED_PROBE_TOOLS,
            env={}, state_root=leerie._checked_state_root(st))


def _covered(path: Path, reads: tuple[str, ...]) -> bool:
    return any(Path(path).is_relative_to(os.path.realpath(p)) for p in reads)


def test_leeries_own_repository_is_not_read_by_a_reader(leerie, world):
    """Leerie's install (`ROOT`), read for its hooks and shell, is a git
    tree here (and in the local runtime, which mounts the operator's
    checkout of leerie): its repository is another one, and on a run of
    leerie it is the run's. A reader reads none of where it is stored; an
    inspect worker, which is no base-tree reader, does — so the assertion
    is the rule's and not an empty set."""
    w = world
    st = w["st"]
    stores = leerie._repo_store_dirs(leerie.ROOT)
    assert stores, "leerie's install is a git tree in this checkout"
    kw = dict(run_dir=st.run_dir, state=st.data, cwd=w["tree"], env={},
              state_root=leerie._checked_state_root(st), checkouts=[w["user"]])
    reader = leerie._worker_grants(
        schema_key="satisfied_probe",
        allowed_tools=leerie.SATISFIED_PROBE_TOOLS, **kw)
    inspect = leerie._worker_grants(
        schema_key="integration_judge", allowed_tools=leerie.INSPECT_TOOLS,
        **kw)
    assert [d for d in stores if _covered(d, reader.ro)] == []
    assert [d for d in stores if _covered(d, inspect.ro)] == stores
    # Its code is still read: the hooks and the shell run from it.
    assert _covered(Path(os.path.realpath(leerie.ROOT)) / "scripts",
                    reader.ro)


def test_a_reader_repository_left_mid_build_is_never_removed_under_a_later_call(
        leerie, world, tmp_path, monkeypatch):
    """The last holder leaving while the build still runs (a cancelled
    call) keeps the entry until the build ends: a later call on the same
    tree and commits shares that build, and its repository is there while
    it holds it."""
    import threading
    w = world
    gate = threading.Event()
    builds: list[int] = []
    dest = tmp_path / "reader-repos" / "k"

    def slow(cwd, commits, d):
        builds.append(1)
        gate.wait(10)
        (d / "repo").mkdir(parents=True)

    monkeypatch.setattr(leerie, "_make_reader_repo", slow)

    async def scenario() -> tuple[bool, int]:
        first = asyncio.ensure_future(
            leerie._reader_repo_acquire(dest, w["tree"], [w["head"]]))
        await asyncio.sleep(0.05)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.ensure_future(
            leerie._reader_repo_acquire(dest, w["tree"], [w["head"]]))
        await asyncio.sleep(0.05)
        gate.set()
        await second
        # Let the build's done-callback run before looking.
        await asyncio.sleep(0.05)
        held = (dest / "repo").is_dir()
        leerie._reader_repo_release(dest)
        return held, len(builds)

    held, n = asyncio.run(scenario())
    assert (held, n) == (True, 1)
    assert not dest.exists()
    assert str(dest) not in leerie._READER_REPOS


@needs_landlock
@skip_without_landlock
@pytest.mark.real_heldout_sandbox
def test_isolated_the_reader_sees_head_and_its_commits_alone(
        leerie, world, monkeypatch):
    """Isolated (every run's workers): the overlay puts the reader's
    repository in place, so git answers — from HEAD and the given base
    alone. Skips where the host cannot isolate (a developer host and CI)."""
    why = _shim().isolation_error()
    if why:
        pytest.skip(f"no isolation here: {why}")
    monkeypatch.setenv(leerie.ISOLATE_ENV, "1")
    w = world
    out = _read(leerie, w, monkeypatch, revisions=[w["base"]])
    assert _leaked(w, out) == []
    assert out["awk system"].split() == [w["head"]]
    assert out["sed e"].split() == [w["head"]]
    assert out["cli git"].split() == [w["head"]]
    assert out["status"] == ""
    assert "g.txt" in out["diff base"]
    assert out["show head"] == "g\n"
