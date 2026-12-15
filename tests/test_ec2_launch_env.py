"""The EC2 launch wrapper merges the baked Dockerfile ENV set
(/opt/leerie-image/leerie.env, written by ec2-bake.sh) into the
orchestrator's environment — an instance does not inherit an image's ENV the
way a container does. Executes the launcher's own rendered heredoc."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = (ROOT / "leerie").read_text()


def _child_env_heredoc() -> str:
    # The EC2 branch's child_env block: from `cat <<PY` up to its `PY`.
    start = LAUNCHER.index('_render_launch_prefix ec2 "$_ec2_launch_argv_json"')
    body = LAUNCHER[start:]
    m = re.search(r"\n\s*cat <<PY\n(.*?)\nPY\n", body, re.S)
    return "cat <<PY\n" + m.group(1) + "\nPY\n"


def _render_and_run(tmp_path: Path, env_file_text: str | None, session_env: dict) -> dict:
    env_file = tmp_path / "leerie.env"
    if env_file_text is not None:
        env_file.write_text(env_file_text)
    shell = (
        'LEERIE_LOG_NAME=demo; _ec2_host_tz=UTC; _ec2_leerie_commit_json=\'""\'; '
        "_ec2_oauth_token_json='\"\"'; _ec2_oauth_tokens_json='\"\"'\n" + _child_env_heredoc()
    )
    rendered = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, check=True).stdout
    rendered = rendered.replace("/opt/leerie-image/leerie.env", str(env_file))
    program = "import os, json\n" + rendered + "\nprint(json.dumps(child_env))\n"
    out = subprocess.run(["python3", "-c", program], capture_output=True, text=True,
                         env=session_env, check=True).stdout
    return json.loads(out)


def test_baked_env_overrides_the_session_env_and_session_specifics_win_after(tmp_path):
    session = {"PATH": "/usr/bin:/bin", "HOME": "/root", "KEEP_ME": "session"}
    env = _render_and_run(tmp_path, (
        "MISE_RUBY_COMPILE=false\n"
        "PATH=/usr/local/share/mise/shims:/usr/bin:/bin\n"
        "HOME=/not-used\n"
        "WITH_EQUALS=a=b\n"
    ), session)
    assert env["MISE_RUBY_COMPILE"] == "false"
    assert env["PATH"] == "/usr/local/share/mise/shims:/usr/bin:/bin"
    assert env["WITH_EQUALS"] == "a=b"          # split on the first '=' only
    assert env["KEEP_ME"] == "session"          # untouched keys survive
    assert env["HOME"] == "/home/leerie"         # the wrapper's own settings win
    assert env["LEERIE_LOG_NAME"] == "demo" and env["TZ"] == "UTC"


def test_operator_ami_without_the_file_keeps_the_session_env(tmp_path):
    session = {"PATH": "/usr/bin:/bin", "HOME": "/root"}
    env = _render_and_run(tmp_path, None, session)
    assert env["PATH"] == "/usr/bin:/bin"
    assert "MISE_RUBY_COMPILE" not in env


# Replaces the wrapper's process spawn and its root-only calls; the rest of
# the rendered program runs as written.
_STUBS = """\
import json, os, pwd, subprocess, sys, types
_spawned = []
class _Child:
    pid = 4242
    def poll(self):
        return 0
def _spawn(argv, **kw):
    _spawned.append(list(argv))
    return _Child()
subprocess.Popen = _spawn
os.chown = lambda *a, **k: None
pwd.getpwnam = lambda name: types.SimpleNamespace(pw_uid=1, pw_gid=1)
"""


def _spawned_command(tmp_path: Path, argv: list[str]) -> list[str]:
    """The command the launcher's whole rendered EC2 wrapper (prefix,
    child_env block, suffix) would start for `argv` (the run id first, as
    the launcher passes it): the wrapper is run, with its process spawn
    recorded instead of made and its run directory under `tmp_path`."""
    shell = (
        f". {ROOT}/scripts/remote/seed-common.sh\n"
        "LEERIE_LOG_NAME=demo; _ec2_host_tz=UTC; _ec2_leerie_commit_json='\"\"'; "
        "_ec2_oauth_token_json='\"\"'; _ec2_oauth_tokens_json='\"\"'\n"
        f"_render_launch_prefix ec2 {shlex.quote(json.dumps(argv))}\n"
        + _child_env_heredoc() + "_render_launch_suffix\n")
    rendered = subprocess.run(["bash", "-c", shell], capture_output=True,
                              text=True, check=True).stdout
    work = tmp_path / "work"
    rendered = rendered.replace('"/work/.leerie/runs/"', f'"{work}/.leerie/runs/"')
    program = _STUBS + rendered + "\nprint(json.dumps(_spawned))\n"
    out = subprocess.run(["python3", "-I", "-c", program], capture_output=True,
                         text=True, check=True).stdout
    (spawned,) = json.loads(out)
    return spawned


ORCHESTRATOR = ["/usr/bin/python3", "/opt/leerie-image/orchestrator/leerie.py"]


@pytest.mark.parametrize("orch_args", [
    ["resume", "i-0abc", "--runtime", "ec2"],
    ["Fix the login timeout", "--runtime", "ec2"],
    ["Fix the login timeout", "--no-push", "--runtime", "ec2"],
    ["resume", "--runtime", "ec2", "--no-push"],
])
def test_the_wrapper_forwards_the_orchestrator_argv_unchanged(tmp_path, orch_args):
    # The wrapper adds no flag of its own, drops none and reorders none: a
    # leading --no-push once made the orchestrator miss `resume` (recognized
    # only as argv[0]), and the push choice is the orchestrator's own record,
    # handed to a fresh run by the launcher (DESIGN §6 *One push choice per
    # run, on every runtime*). What the user's own argv holds is theirs.
    assert _spawned_command(tmp_path, ["rid-1", *orch_args]) == ORCHESTRATOR + orch_args


def test_launch_argv_parses_as_resume_in_the_orchestrator(tmp_path, leerie):
    # The orchestrator's own verb handling, applied to the command the
    # wrapper really starts for `leerie resume <id> --runtime ec2`.
    command = _spawned_command(
        tmp_path, ["rid-1", "resume", "i-0abc", "--runtime", "ec2"])
    argv = command[len(ORCHESTRATOR):]
    assert argv[0] == "resume"
    run_id, rest = leerie._extract_resume_run_id(argv[1:])
    assert run_id == "i-0abc" and rest == ["--runtime", "ec2"]


def test_remote_launcher_exit_cleanup_kills_the_keepalive_and_removes_stage(tmp_path):
    # Executes the launcher's own hook: the staged credentials must go.
    body = re.search(r"\n_remote_launcher_exit_cleanup\(\) \{\n.*?\n\}\n", LAUNCHER, re.S).group(0)
    stage = tmp_path / "cfg-x"
    (stage / ".claude").mkdir(parents=True)
    (stage / ".claude" / ".credentials.json").write_text("{}")
    script = (f"( while :; do sleep 1; done ) & _stage_keepalive_pid=$!; STAGE={stage}\n"
              + body + "\n_remote_launcher_exit_cleanup; sleep 0.2; "
              "kill -0 $_stage_keepalive_pid 2>/dev/null && echo alive || echo gone")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "gone"
    assert not stage.exists()


def test_remote_launcher_exit_cleanup_is_safe_with_nothing_staged():
    # Under the launcher's `set -u`, an unset keepalive pid or STAGE must not
    # turn a clean teardown into an unbound-variable failure.
    body = re.search(r"\n_remote_launcher_exit_cleanup\(\) \{\n.*?\n\}\n", LAUNCHER, re.S).group(0)
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + body + "\n_remote_launcher_exit_cleanup; echo ok"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr


def test_launcher_exit_cleanup_removes_stage_when_the_keepalive_is_already_gone(tmp_path):
    # Under the launcher's set -euo pipefail, a failed kill inside the EXIT
    # trap used to end the trap before STAGE (staged credentials) was removed
    # — reproduced on bash 3.2. The keepalive here has already exited.
    body = re.search(r"\n_remote_launcher_exit_cleanup\(\) \{\n.*?\n\}\n", LAUNCHER, re.S).group(0)
    stage = tmp_path / "cfg-y"
    (stage / ".claude").mkdir(parents=True)
    script = ("set -euo pipefail\n"
              f"STAGE={stage}\n( exit 0 ) & _stage_keepalive_pid=$!; wait $_stage_keepalive_pid\n"
              + body + "\ntrap _remote_launcher_exit_cleanup EXIT\necho done")
    r = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "done"
    assert not stage.exists()


def test_launchers_own_stage_traps_tolerate_a_gone_keepalive(tmp_path):
    # The early STAGE trap and the local-runtime traps share the kill-first
    # shape: each kill must be followed by `|| true`.
    traps = re.findall(r"""trap 'kill "\$_stage_keepalive_pid" 2>/dev/null([^;]*);""", LAUNCHER)
    assert len(traps) == 3 and all(t == " || true" for t in traps), traps


def test_rendering_the_child_env_heredoc_runs_no_stray_command():
    """The heredoc is unquoted (`<<PY`) so the host expands its variables;
    any `$(` in its text therefore runs as a command on every EC2 launch.
    b9b1676 put `$(...)` in a comment there: each launch ran a command named
    `...` ("command not found" on stderr) and the comment lost that text."""
    shell = (
        'LEERIE_LOG_NAME=demo; _ec2_host_tz=UTC; _ec2_leerie_commit_json=\'""\'; '
        "_ec2_oauth_token_json='\"\"'; _ec2_oauth_tokens_json='\"\"'\n" + _child_env_heredoc()
    )
    r = subprocess.run(["bash", "-c", shell], capture_output=True, text=True)
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert "# cannot parse then. No dollar-paren either" in r.stdout
