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

from tests.launcher_argv_extract import launch_done_function, launch_helpers_span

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


# The launcher functions `_launch_done` calls, which have their own tests.
_DONE_STUBS = ("_repo_build_done() { :; }\n_code_snapshot_done() { :; }\n"
               "leerie_unlock() { :; }\n")


def test_launch_done_is_safe_with_nothing_staged():
    # Under the launcher's `set -u`, no helper and no STAGE must not turn a
    # clean teardown into an unbound-variable failure.
    r = subprocess.run(["bash", "-c", "set -euo pipefail\nSTAGE=\n" + _DONE_STUBS
                        + launch_helpers_span() + launch_done_function()
                        + "_launch_done; echo ok"],
                       capture_output=True, text=True)
    assert (r.returncode, r.stdout, r.stderr) == (0, "ok\n", "")


def test_launch_done_removes_stage_when_every_step_before_it_fails(tmp_path):
    # Under the launcher's set -euo pipefail, a failed kill inside the EXIT
    # trap used to end the trap before STAGE (staged credentials) was removed
    # — reproduced on bash 3.2. The helper here has already exited, and the
    # other steps fail.
    stage = tmp_path / "cfg-y"
    (stage / ".claude").mkdir(parents=True)
    script = ("set -euo pipefail\n" + _DONE_STUBS.replace(":;", "return 1;")
              + launch_helpers_span() + launch_done_function()
              + f"STAGE={stage}\n_launch_helper true; wait $_LAUNCH_HELPERS\n"
              "trap _launch_done EXIT\necho done")
    r = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "done"
    assert not stage.exists()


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
