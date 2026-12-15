"""DESIGN §6 *The host never runs a program the checkout chose*, part 1:
leaving the checkout must not change what any host command means (review
round 27, exec M1, L1, L3).

The launcher now changes to `/` before it runs anything, so every value the
host used to take from its working directory has to name the checkout
instead:
- M1: `seed_auth` / `ec2_seed_auth` read the git identity with a bare
  `git config`, which from `/` no longer sees a repository-local identity.
  The run shipped the global identity, or died when the identity existed only
  in the repository.
- L1: `log()` labelled a line with `USER_REPO` or the cwd's name; the host
  seams that load the orchestrator had neither, so every line read `[?]`.
- L3: dash's `pwd -P` in a deleted directory prints nothing and exits 0, so
  the prologue's guard never fired and `USER_REPO` was empty.

Each fix is tested by running the shipped code from `/` with the value only in
the checkout, plus a rule over the class (DESIGN §6 *The workspace*): a fact
about the workspace is resolved once, where the launcher resolves the
workspace, so no host file works out a stand-in for the checkout, the image's
repository, the state root or the log label, and no host seam is handed one
(#1270: a seventh seam was not, and with more than one repository the value
handed was empty).
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_bash
from tests.launcher_stub_run import make_world, run_to_end
from tests.test_host_python_is_isolated import _host_files, _logical_lines

REPO = Path(__file__).resolve().parent.parent
LAUNCHER = REPO / "leerie"
SEED_AUTH = REPO / "scripts" / "remote" / "seed-auth.sh"
EC2_SEED_AUTH = REPO / "scripts" / "remote" / "ec2-seed-auth.sh"
EC2_LIB = REPO / "scripts" / "remote" / "ec2-lib.sh"

_ID = ("R27 Repo-Local Identity", "repo-local@r27.invalid")


def _repo_with_local_identity(tmp_path: Path) -> tuple[Path, dict]:
    """A checkout whose identity is set only in its own config, and an
    environment whose global and system config hold none."""
    co = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(co)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(co), "config", "user.name", _ID[0]],
                   check=True, timeout=60)
    subprocess.run(["git", "-C", str(co), "config", "user.email", _ID[1]],
                   check=True, timeout=60)
    empty = tmp_path / "empty-global"
    empty.write_text("")
    return co, {"GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_NOSYSTEM": "1",
                "HOME": str(tmp_path)}


def _stage(tmp_path: Path) -> Path:
    # The CLI's login is the cli/ class, which is what seed-auth tars to the
    # machine (DESIGN §6 *A repository command gets nothing the operator
    # handed leerie for itself*).
    stage = tmp_path / "stage"
    (stage / "cli" / ".claude").mkdir(parents=True)
    (stage / "cli" / ".claude" / ".credentials.json").write_text(
        '{"claudeAiOauth":{"accessToken":"tok"}}')
    return stage


def test_fly_seed_auth_ships_the_checkouts_identity_from_root(
        tmp_path: Path) -> None:
    co, genv = _repo_with_local_identity(tmp_path)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # Builtins and an absolute path only: drains the transport's stdin.
    (stubs / "flyctl").write_text("#!/bin/sh\nexec /bin/cat >/dev/null\n")
    (stubs / "flyctl").chmod(0o755)
    r = subprocess.run(
        ["/bin/bash", "-c", f"source {SEED_AUTH}; seed_auth"], cwd="/",
        capture_output=True, text=True, timeout=120,
        env={**genv, "PATH": f"{stubs}:/usr/bin:/bin",
             "LEERIE_MACHINE_ID": "m-1", "USER_REPO": str(co),
             "STAGE": str(_stage(tmp_path)), "CLAUDE_CODE_OAUTH_TOKEN": ""})
    assert r.returncode == 0, r.stderr[-1500:]
    assert f"git identity set ({_ID[0]} <{_ID[1]}>)" in r.stderr, \
        r.stderr[-1500:]


def test_ec2_seed_auth_ships_the_checkouts_identity_from_root(
        tmp_path: Path) -> None:
    from tests.stub_helpers import _make_stub_timeout
    from tests.test_ec2_seed_auth import _make_stub_aws, _make_stub_ssh
    co, genv = _repo_with_local_identity(tmp_path)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    dest = tmp_path / "instance"
    dest.mkdir()
    log = tmp_path / "exec.log"
    _make_stub_aws(stubs / "aws", log, dest)
    _make_stub_ssh(stubs / "ssh", log, dest)
    _make_stub_timeout(stubs)
    r = subprocess.run(
        ["/bin/bash", "-c",
         f"source {EC2_LIB}; source {EC2_SEED_AUTH}; ec2_seed_auth"],
        cwd="/", capture_output=True, text=True, timeout=120,
        env={**genv, "PATH": f"{stubs}:/usr/bin:/bin",
             "LEERIE_EC2_INSTANCE_ID": "i-0123456789abcdef0",
             "LEERIE_EC2_SSH_TARGET": "ec2-user@1.2.3.4",
             "LEERIE_AWS_REGION": "us-east-1",
             "USER_REPO": str(co), "STAGE": str(_stage(tmp_path)),
             "CLAUDE_CODE_OAUTH_TOKEN": ""})
    assert f"({_ID[0]} <{_ID[1]}>)" in r.stderr, r.stderr[-1500:]


def test_seed_auth_refuses_without_the_checkout() -> None:
    """No `USER_REPO`: refused, never read from the working directory."""
    for script, fn in ((SEED_AUTH, "seed_auth"),
                       (EC2_SEED_AUTH, "ec2_seed_auth")):
        text = script.read_text()
        body = text[text.index(f"{fn}() {{"):]
        assert 'git -C "$USER_REPO" config user.name' in body
        assert 'git -C "$USER_REPO" config user.email' in body
        assert re.search(r'if \[ -z "\$\{USER_REPO:-\}" \]; then\n\s*'
                         r'remote_log "' + fn + r': USER_REPO is not set',
                         body)


# What the launcher resolves about the workspace and every step reads by name.
_FACT = (r"(?:USER_REPO|_REPO_DF_ROOT|WORKSPACE_PATHS\[0\]|LEERIE_LOG_NAME"
         r"|LEERIE_STATE_HOST_DIR|LEERIE_REPO_ALIAS(?:ES)?)")
# Anything in the fact's place, a value or a word of the step's own: only
# `${FACT:-}`, which says it is absent, is not.
_DEFAULTED = re.compile(r"\$\{" + _FACT + r":?[-=](?!\})")
_STAND_IN = re.compile(
    _DEFAULTED.pattern
    + r"|\$\(pwd\b|\$PWD\b|\$\{PWD\b|`pwd`"
    r'|"\$\(git config '
    + r"|:-[\"']?\$\{?" + _FACT                 # the fact in something's place
    # A checkout's `.leerie/` holds two files; any other path in it is the
    # state root worked out a second time.
    + r"|\$\{?USER_REPO\}?/\.leerie(?!/(?:config\.toml|Dockerfile)\b)")


def _stand_ins(paths: list[Path], rule: re.Pattern = _STAND_IN) -> list[str]:
    """Every line but a comment: a helper returns its value by printing it."""
    return [f"{p.name}:{n}: {s.strip()}" for p in paths
            for n, s in enumerate(p.read_text().splitlines(), 1)
            if not s.lstrip().startswith("#") and rule.search(s)
            and not (p == LAUNCHER
                     and s.lstrip().startswith("LEERIE_LAUNCHER_CWD=$(pwd -P)"))]


@pytest.mark.repo_guard
def test_no_host_file_works_out_a_stand_in_for_a_workspace_fact() -> None:
    """The class: no `${USER_REPO:-$PWD}`-style fallback in either direction,
    no `$(pwd)` or `$PWD` outside the launcher's prologue, no bare
    `git config` read (a local git command names the checkout with `-C`), and
    no state path beneath the checkout."""
    assert _stand_ins(_host_files()) == []


@pytest.mark.repo_guard
def test_no_script_puts_a_default_for_a_workspace_fact() -> None:
    """The half of the class that holds off the host too, where a script may
    read its own working directory: the scripts of the container and of a
    machine name their trees by the alias, and stop without one."""
    files = sorted((REPO / "scripts").rglob("*.sh"))
    assert REPO / "scripts" / "worktree-lib.sh" in files
    assert _stand_ins(files, _DEFAULTED) == []


def test_the_rule_catches_a_stand_in(tmp_path: Path) -> None:
    f = tmp_path / "x.sh"
    f.write_text('USER_REPO="${USER_REPO:-$PWD}"\n'
                 'n="$(git config user.name)"\n'
                 '# a comment naming $(pwd)\n'
                 'git -C "${_REPO_DF_ROOT:-${USER_REPO:-x}}" archive HEAD\n'
                 'local _repo="${1:-$USER_REPO}"\n'
                 'r="${root:-${WORKSPACE_PATHS[0]}}"\n'
                 'l="$(basename "${USER_REPO:-$WORKSPACE_NAME}")"\n'
                 'if [ -z "${USER_REPO:-}" ]; then exit 1; fi\n'
                 'l="${LEERIE_LOG_NAME:-?}"\n'
                 's="${LEERIE_STATE_HOST_DIR:-$HOME/.leerie/x}"\n'
                 'if [ -n "${LEERIE_STATE_HOST_DIR:-}" ]; then\n'
                 '  d="$LEERIE_STATE_HOST_DIR/runs"\n'
                 'elif [ -n "${USER_REPO:-}" ]; then\n'
                 '  d="$USER_REPO/.leerie/runs"\n'
                 'fi\n'
                 '_state_base="$USER_REPO/.leerie"\n'
                 'c="$USER_REPO/.leerie/config.toml"\n'
                 'printf %s "$USER_REPO/.leerie/runs/$id/run.json"\n'
                 'printf %s "${a:-${LEERIE_REPO_ALIAS:-repo}}"\n'
                 'printf %s "${LEERIE_LOG_NAME:+ [$LEERIE_LOG_NAME]}"\n')
    assert [int(b.split(":")[1]) for b in _stand_ins([f])] == [
        1, 2, 4, 5, 6, 7, 9, 10, 14, 16, 18, 19]
    assert [int(b.split(":")[1]) for b in _stand_ins([f], _DEFAULTED)] == [
        1, 4, 7, 9, 10, 19]


def _py_stand_ins(src: str) -> tuple[int, list[int]]:
    """(reads of a workspace fact from the environment, the lines of those
    that put something in its place) in Python source: a default that is not
    empty, or an `or` after the read. The variable is named by a literal or
    by a module constant."""
    tree = ast.parse(src)
    names: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                pairs = (zip(t.elts, node.value.elts)
                         if isinstance(t, ast.Tuple)
                         and isinstance(node.value, ast.Tuple)
                         else [(t, node.value)])
                names |= {a.id: b.value for a, b in pairs
                          if isinstance(a, ast.Name)
                          and isinstance(b, ast.Constant)}

    def reads(node: ast.AST) -> bool:
        if not (isinstance(node, ast.Call) and node.args
                and ast.unparse(node.func) in ("os.environ.get",
                                               "os.getenv")):
            return False
        arg = node.args[0]
        var = (arg.value if isinstance(arg, ast.Constant)
               else names.get(getattr(arg, "id", "")))
        return isinstance(var, str) and bool(re.fullmatch(_FACT, var))

    n, hits = 0, []
    for node in ast.walk(tree):
        if reads(node):
            n += 1
            if any(not (isinstance(d, ast.Constant) and not d.value)
                   for d in [*node.args[1:], *(k.value for k in node.keywords)]):
                hits.append(node.lineno)
        elif (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)
              and any(reads(v) for v in node.values[:-1])):
            hits.append(node.lineno)
    return n, sorted(hits)


@pytest.mark.repo_guard
def test_no_python_reader_puts_a_stand_in_for_a_workspace_fact() -> None:
    """The same class in the Python that reads these facts: `log()`'s label
    had a `?` and a flat run.json's entry an alias `repo` (#1289)."""
    files = [REPO / "orchestrator" / "leerie.py",
             *sorted((REPO / "scripts").rglob("*.py"))]
    got = {str(p.relative_to(REPO)): _py_stand_ins(p.read_text())
           for p in files}
    assert {f: hits for f, (_, hits) in got.items() if hits} == {}
    assert got["orchestrator/leerie.py"][0] > 1      # the scan sees the reads


def test_the_python_rule_catches_a_stand_in() -> None:
    assert _py_stand_ins(
        'A, B = "LEERIE_REPO_ALIASES", "LEERIE_REPO_ALIAS"\n'
        'os.environ.get("LEERIE_LOG_NAME") or "?"\n'
        'os.environ.get(B) or "repo"\n'
        'os.environ.get("LEERIE_LOG_NAME", "leerie")\n'
        'os.getenv("USER_REPO", os.getcwd())\n'
        'os.environ.get(A, "")\n'
        'os.environ.get("LEERIE_LOG_NAME")\n'
        'os.environ.get("HOME") or "/"\n') == (6, [2, 3, 4, 5])


@pytest.mark.repo_guard
def test_the_log_label_is_resolved_in_one_place() -> None:
    """Assigned only where the launcher resolves the workspace (its two
    adjacent lines there), so no seam is handed one."""
    hits = [(p.name, n) for p in _host_files() for n, s in _logical_lines(p)
            if re.search(r"(?<![\w$])LEERIE_LOG_NAME=", s)]
    at = LAUNCHER.read_text().splitlines().index(
        'LEERIE_LOG_NAME="$WORKSPACE_NAME"') + 1
    assert hits == [("leerie", at), ("leerie", at + 1)]


def labels(out: str) -> set[str]:
    """The name each `[leerie] [<name>]` line of `out` carries."""
    return set(re.findall(r"^\S+ \[leerie\] \[([^\]]*)\] ", out, re.M))


@pytest.mark.parametrize("flags, label", [
    ([], "repo"),
    (["--repo", "repo", "--repo", "api"], "api+repo")])
def test_the_launcher_and_its_container_carry_the_runs_name(
        tmp_path: Path, flags, label) -> None:
    """The real launcher, with one repository (from its subdirectory) and
    with two (from a directory that is neither): its own lines, and what the
    container's `log()` is given. The host seams are driven in
    tests/test_host_finalize_rebaser_alias.py."""
    w = make_world(tmp_path)
    subprocess.run(["git", "clone", "-q", str(w["repo"]),
                    str(w["world"] / "api")], check=True, timeout=60)
    # A log in a checkout: the launcher warns, so it prints a line.
    (w["repo"] / "leerie-x.log").write_text("")
    rc, out = run_to_end(w, [*flags, "--no-push", "a task"],
                         cwd=w["world"] if flags else w["repo"] / "sub")
    assert rc == 0, out
    assert labels(out) == {label}, out
    assert (w["world"] / "run.log-name").read_text() == label, out


def test_the_launcher_refuses_a_deleted_cwd(tmp_path: Path) -> None:
    """dash's `pwd -P` in a deleted directory exits 0 and prints nothing."""
    gone = tmp_path / "gone"
    gone.mkdir()
    r = run_bash(
        f'cd "{gone}" && rmdir "{gone}" && exec /bin/sh "{LAUNCHER}" list',
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
             "LEERIE_STATE_DIR": str(tmp_path / "state")})
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "cannot resolve the current directory" in r.stderr
