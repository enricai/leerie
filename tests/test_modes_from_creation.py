"""A thing leerie makes has its mode from the start, and a git config file is
written whole, by leerie (DESIGN §6; #1252).

On a macOS host, colima's virtiofs mount refused a `chmod` now and then, each
time on another file. Copying the operator's git configuration into the run
directory was one `git config --add` per key, each changing its lock file's
mode, so three of four resumes ended on `chmod on ….lock failed: Operation not
permitted`. Here the kernel refuses every mode change to a child process (a
seccomp filter, so Python's and git's alike), and the child runs leerie's own
code over a real repository.
"""
from __future__ import annotations

import ast
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git_at

REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"
LIB = REPO_ROOT / "scripts" / "worktree-lib.sh"
RUN_ID = "r1abcdef0123"
_git = run_git_at

# chmod, fchmod, fchmodat, fchmodat2 by machine: (audit architecture, numbers)
_CHMODS = {"x86_64": (0xC000003E, (90, 91, 268, 452)),
           "aarch64": (0xC00000B7, (52, 53, 452))}

needs_seccomp = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or platform.machine() not in _CHMODS,
    reason="refuses chmod through a Linux seccomp filter")

_PRELUDE = r'''
import ctypes, json, os, struct, subprocess, sys
from pathlib import Path
sys.path.insert(0, ORCHESTRATOR)
import leerie

def refuse_every_chmod(arch, numbers):
    n = len(numbers)
    code = [(0x20, 0, 0, 4), (0x15, 0, n + 1, arch), (0x20, 0, 0, 0)]
    code += [(0x15, n - i, 0, nr) for i, nr in enumerate(numbers)]
    code += [(0x06, 0, 0, 0x7FFF0000), (0x06, 0, 0, 0x00050000 | 1)]
    raw = ctypes.create_string_buffer(
        b"".join(struct.pack("HBBI", *c) for c in code))
    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(38, 1, 0, 0, 0) == 0
    assert libc.prctl(22, 2, ctypes.byref(
        Prog(len(code), ctypes.addressof(raw))), 0, 0) == 0, ctypes.get_errno()

class St:
    def __init__(self, repo, run_dir):
        self.repo_root, self.run_dir, self.run_id = repo, run_dir, run_dir.name
        self.data = {"repos": {leerie._repo_alias(): {
            "working_branch": "main"}}}
    def repo_get(self, key, alias=None):
        return leerie._repo_field(self.data, key, alias)
    def save(self):
        pass

refuse_every_chmod(*CHMODS)
out = {}
user, run_dir = Path(USER), Path(RUN_DIR)
st = St(user, run_dir)
'''


def _child(world: dict, body: str) -> dict:
    """Run `body` after `_PRELUDE` in a process no mode change succeeds in;
    the `out` it filled."""
    head = (f"ORCHESTRATOR = {str(LEERIE_PY.parent)!r}\n"
            f"CHMODS = {_CHMODS[platform.machine()]!r}\n"
            f"USER = {str(world['user'])!r}\n"
            f"RUN_DIR = {str(world['run_dir'])!r}\n"
            f"LIB = {str(LIB)!r}\n")
    r = subprocess.run(
        [sys.executable, "-c",
         head + _PRELUDE + body + "\nprint('OUT' + json.dumps(out))"],
        env=world["env"], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.rsplit("OUT", 1)[1])


def _world(tmp_path: Path, monkeypatch, *, fmt: str = "sha1") -> dict:
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".claude" / "skills" / "s.md").write_text("skill\n")
    (home / ".claude" / "settings.json").write_text("{}\n")
    (home / ".claude" / "hooks").mkdir()
    hook = home / ".claude" / "hooks" / "h.sh"
    hook.write_text("#!/bin/sh\n")
    hook.chmod(0o755)
    (home / ".claude.json").write_text('{"a": 1}\n')
    (home / ".claude.json").chmod(0o600)
    for k in [k for k in os.environ if k.startswith(("LEERIE_", "GIT_"))]:
        monkeypatch.delenv(k)
    # What the launcher names the one repository of a run.
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "app")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    glob = home / ".gitconfig"
    for k, v in (("credential.helper", "store"), ("color.ui", "auto"),
                 ("filter.lfs.clean", "git-lfs clean -- %f"),
                 ("alias.q", '!f() { echo "a;b" # c; }; f')):
        _git(tmp_path, "config", "-f", str(glob), "--add", k, v)
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main", f"--object-format={fmt}")
    _git(user, "config", "user.email", "t@x")
    _git(user, "config", "user.name", "t")
    _git(user, "config", "gc.auto", "7")
    for n in ("one", "two"):
        (user / "a.txt").write_text(n + "\n")
        _git(user, "add", "-A")
        _git(user, "commit", "-qm", n)
    run_dir = tmp_path / "state" / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    return {"user": user, "run_dir": run_dir, "env": dict(os.environ),
            "home": home}


_RUN_REPO = r'''
try:
    os.chmod(run_dir, 0o700)
    out["control"] = "allowed"
except PermissionError:
    out["control"] = "refused"
repo = leerie._ensure_run_repo(st)
# A resume: the recorded repository, the host's settings copied again.
leerie._HOST_SETTINGS_TAKEN.clear()
assert leerie._ensure_run_repo(st) == repo
settings = leerie._settings_dir_of(repo)
out["repo"], out["settings"] = str(repo), str(settings)
'''


def _config(path: str, *args: str) -> list[str]:
    return _git(Path(path).parent, "config", "-f", path, *args).splitlines()


@needs_seccomp
def test_a_runs_repository_and_settings_need_no_mode_change(tmp_path,
                                                            monkeypatch):
    """The issue's own step, over every key of the operator's configuration:
    the run repository is made and, on a resume, the host's settings are
    copied again. What git reads back is what the operator has. Falsified:
    `_take_host_settings` adding its keys with `git config`, or
    `_ensure_run_repo` running `git init` (the child ends on `chmod on
    ….lock failed: Operation not permitted`)."""
    w = _world(tmp_path, monkeypatch)
    out = _child(w, _RUN_REPO)
    assert out["control"] == "refused"
    host = out["settings"] + "/host.config"
    assert _git(tmp_path, "config", "-f", host, "--list") == _git(
        tmp_path, "config", "-f", str(w["home"] / ".gitconfig"), "--list")
    cfg = out["repo"] + "/config"
    assert _config(cfg, "user.email") == ["t@x"]
    assert _config(cfg, "--get-all", "core.bare") == ["true"]
    assert _config(cfg, "core.filemode") == ["true"]
    # Leerie's seal wins over the operator's own value.
    assert _config(cfg, "gc.auto") == ["0"]
    assert _config(cfg, "core.hooksPath") == [str(w["user"] / ".git/hooks")]
    assert Path(out["settings"], "config").read_bytes() == \
        Path(cfg).read_bytes()
    assert _git(Path(out["repo"]), "rev-parse", "main") == _git(
        w["user"], "rev-parse", "main")
    _git(Path(out["repo"]), "fsck", "--strict")


@needs_seccomp
@pytest.mark.parametrize("fmt", ["sha1", "sha256"])
def test_every_repository_leerie_makes_needs_no_mode_change(
        tmp_path, monkeypatch, fmt):
    """A subtask's tree repository (the script), a ref-less clone with
    leerie's git directory for it, the same clone's `.git` made again, and a
    base-tree reader's: each holds its commit, in the user's object format.
    Falsified: `git init` back in any of them, or `git clone`."""
    w = _world(tmp_path, monkeypatch, fmt=fmt)
    out = _child(w, _RUN_REPO + r'''
head = leerie._git_sync(["--git-dir", str(repo), "rev-parse", "main"]
                        ).stdout.strip()
trees = leerie._run_worktrees(run_dir)
trees.mkdir(parents=True, exist_ok=True)
leerie._git_sync(["--git-dir", str(repo), "branch", "sub", head])
tr = leerie._run_tree_repos(run_dir) / "sub-tree"
env = {**os.environ, "LEERIE_GIT_DIR": str(repo)}
r = subprocess.run(["bash", "-c", 'set -e; . "$1"; leerie_tree "$2" sub "$3"',
                    "_", LIB, str(tr), str(trees / "sub-tree")],
                   env=env, capture_output=True, text=True)
assert r.returncode == 0, r.stderr
out["tree"] = str(trees / "sub-tree")
clone = trees / "acceptance-w1"
out["clone_why"] = leerie._ref_less_clone(repo, clone, head)
out["again_why"] = leerie._ref_less_clone(repo, clone, head, keep=True)
out["clone"], out["shadow"] = str(clone), str(leerie._clone_git_dir(clone))
reader = run_dir / "reader"
leerie._make_reader_repo(clone, [head], reader)
out["reader"] = str(reader / "repo")
''')
    head = _git(w["user"], "rev-parse", "main")
    assert (out["clone_why"], out["again_why"]) == ("", "")
    for tree in ("tree", "clone"):
        assert _git(Path(out[tree]), "rev-parse", "HEAD") == head
        assert _git(Path(out[tree]), "status", "--porcelain") == ""
        assert Path(out[tree], "a.txt").read_text() == "two\n"
        assert _git(Path(out[tree]), "rev-parse",
                    "--show-object-format") == fmt
    clone = Path(out["clone"])
    # Only the commit and its history are reachable.
    assert _git(clone, "for-each-ref") == ""
    assert _git(clone, "remote") == ""
    assert _git(clone, "reflog") == ""
    assert _git(clone, "log", "--format=%s").splitlines() == ["two", "one"]
    for gd in ("shadow", "reader"):
        assert _git(tmp_path, "--git-dir", out[gd], "rev-parse",
                    "HEAD") == head
        assert _git(tmp_path, "--git-dir", out[gd], "ls-files") == "a.txt"


@needs_seccomp
def test_a_workers_configuration_needs_no_mode_change(tmp_path, monkeypatch):
    """The template and a worker's copy are made, each file with the mode it
    is to have: read-only in the template, writable in the worker's copy.
    Falsified: `_copy_file` back on `shutil.copy`."""
    w = _world(tmp_path, monkeypatch)
    out = _child(w, r'''
config, _tmp = leerie._worker_dirs(run_dir, "worker-a", None,
                                   private_tmp=False)
out["config"], out["template"] = str(config), str(
    run_dir / leerie.CLAUDE_CONFIG_TEMPLATE)
leerie._write_beneath(run_dir, run_dir / "s.sh", b"x", mode=0o755)
leerie._write_beneath(run_dir, run_dir / "s.sh", b"y")
''')
    def mode(*p: str) -> int:
        return os.stat(Path(*p)).st_mode & 0o777
    assert mode(out["template"], "hooks", "h.sh") == 0o555
    assert mode(out["template"], "skills", "s.md") == 0o444
    assert mode(out["template"], ".claude.json") == 0o400
    assert mode(out["config"], ".claude.json") == 0o600
    assert Path(out["config"], ".claude.json").read_text() == '{"a": 1}\n'
    assert Path(out["config"], "skills", "s.md").read_text() == "skill\n"
    # Renamed into place over a file, a write keeps that file's mode.
    assert (w["run_dir"] / "s.sh").read_text() == "y"
    assert mode(str(w["run_dir"]), "s.sh") == 0o755


def test_a_rendered_config_is_what_git_reads_back(leerie, tmp_path):
    """Keys as `git config --list -z` prints them, values of every character
    the syntax treats specially. Falsified: any one escape dropped from
    `_git_config_text`."""
    entries = [
        ("user.name", 'A "q" \\ # ; x'), ("a.empty", ""),
        ("a.spaces", "  lead and trail  "), ("a.lines", "one\ntwo\tthree\n"),
        ("a.comment", "# not a comment"), ("a.semi", "; nor this"),
        ("a.same", "1"), ("a.same", "2"), ("a.backslash", "c:\\new\\"),
        ('url.git@h:o/r "x" \\y.insteadof', "https://h/"),
        ("branch.feat.ure/A.merge", "refs/heads/feat.ure/A")]
    cfg = tmp_path / "config"
    cfg.write_text(leerie._git_config_text(entries))
    r = subprocess.run(["git", "config", "-f", str(cfg), "--list", "-z"],
                       capture_output=True, text=True, check=True)
    assert leerie._git_config_entries(r.stdout) == entries


def test_a_key_without_a_value_is_true(leerie):
    assert leerie._git_config_entries("core.bare\0a.b\nc\0") == [
        ("core.bare", "true"), ("a.b", "c")]


@pytest.mark.parametrize("folds,keeps_x", [
    (False, True), (True, True), (False, False)])
def test_what_git_init_tries_out_is_read_off_the_new_files(
        leerie, tmp_path, monkeypatch, folds, keeps_x):
    """`core.ignorecase` where a name is found in another case,
    `core.filemode` false where a file does not keep its executable bit.
    The filesystem's answer is stood in for at `_new_file`. Falsified: either
    entry written as a constant."""
    real = leerie._new_file

    def new_file(path, data, mode):
        real(path, data, mode if keeps_x else 0o644)
        if folds and path.name == "probe":
            real(path.with_name("PROBE"), data, mode)
    monkeypatch.setattr(leerie, "_new_file", new_file)
    gd = tmp_path / "g"
    leerie._make_git_dir(gd, "sha1", bare=True)
    got = dict(leerie._git_config_entries(subprocess.run(
        ["git", "config", "-f", str(gd / "config"), "--list", "-z"],
        capture_output=True, text=True, check=True).stdout))
    assert got.get("core.ignorecase") == ("true" if folds else None)
    assert got["core.filemode"] == str(keeps_x).lower()


def test_a_clone_of_a_shallow_repository_ends_where_it_does(leerie, tmp_path,
                                                            monkeypatch):
    """The history a ref-less clone reaches stops at the boundary its source
    stops at, rather than at a missing parent. Falsified: `shallow` not
    copied (`git log` fails on the parent commit)."""
    w = _world(tmp_path, monkeypatch)
    _git(tmp_path, "clone", "-q", "--bare", "--depth=1",
         f"file://{w['user']}", str(tmp_path / "shallow.git"))
    head = _git(w["user"], "rev-parse", "main")
    wt = tmp_path / "wt"
    assert leerie._ref_less_clone(tmp_path / "shallow.git", wt, head) == ""
    assert _git(wt, "log", "--format=%s") == "two"


def test_a_clone_is_made_from_a_linked_worktree(leerie, tmp_path,
                                                monkeypatch):
    """The checkout a replayed call is read from may itself be a linked
    worktree, whose `.git` is a file. Falsified: the source's objects read
    at `<src>/.git/objects` (the clone cannot read its commit)."""
    w = _world(tmp_path, monkeypatch)
    linked = tmp_path / "linked"
    _git(w["user"], "worktree", "add", "-q", "--detach", str(linked), "main~1")
    head = _git(linked, "rev-parse", "HEAD")
    wt = tmp_path / "wt"
    assert leerie._ref_less_clone(linked, wt, head) == ""
    assert _git(wt, "rev-parse", "HEAD") == head
    assert (wt / "a.txt").read_text() == "one\n"
    assert _git(wt, "for-each-ref") == ""


def test_a_clone_is_never_made_over_files(leerie, tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "left.txt").write_text("x")
    assert "is not empty" in leerie._ref_less_clone(
        w["user"], wt, _git(w["user"], "rev-parse", "main"))


# A repair: the mode of something that exists is what is wrong.
_MODE_REPAIRS = {"_add_dir_bits_beneath", "_own_private_dir",
                 "_reset_tracked_dir"}
# Each sets the copy's mode, or its source's times, flags and extended
# attributes too, once the copy is made (`copytree` on every directory,
# whatever its `copy_function`; #1212).
_SHUTIL_METADATA = {"copy", "copy2", "copytree", "copystat", "copymode"}


@pytest.mark.repo_guard
def test_leerie_changes_no_mode_of_what_it_makes():
    """No mode change outside the repairs, no `shutil` copy that ends in one,
    and no git command that writes a config key by key. Falsified: any site
    put back."""
    tree = ast.parse(LEERIE_PY.read_text())
    modes: list[tuple[str, int]] = []
    git: list[tuple[str, int]] = []
    for fn in [n for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        for n in ast.walk(fn):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and fn.name not in _MODE_REPAIRS
                    and (n.func.attr in ("chmod", "fchmod", "lchmod")
                         or (isinstance(n.func.value, ast.Name)
                             and n.func.value.id == "shutil"
                             and n.func.attr in _SHUTIL_METADATA))):
                modes.append((fn.name, n.lineno))
            # A git argv: the list handed to `_git_sync`, or after `"git"`.
            argv = None
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id in ("_git_sync", "_git", "_g") and n.args):
                argv = (n.args[0].elts if isinstance(n.args[0], ast.List)
                        else n.args)
            elif isinstance(n, ast.List) and n.elts and isinstance(
                    n.elts[0], ast.Constant) and n.elts[0].value == "git":
                argv = n.elts[1:]
            if argv is None:
                continue
            words = [e.value for e in argv if isinstance(e, ast.Constant)
                     and isinstance(e.value, str)]
            if {"init", "clone"} & set(words[:1]) or (
                    "config" in words and "-f" in words
                    and not {"--list", "--get", "--get-all"} & set(words)):
                git.append((fn.name, n.lineno))
    assert modes == []
    assert git == []
    lib = "\n".join(ln for ln in LIB.read_text().splitlines()
                    if not ln.lstrip().startswith("#"))
    assert re.findall(r"\bgit (?:init|clone|config)\b", lib) == []
