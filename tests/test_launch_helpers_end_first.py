"""A launch's background helpers have ended before what they write is removed
(DESIGN §6 *Nothing the launcher starts outlives it, writes after it or keeps
its output open*; #1291).

Every exit signalled the `$STAGE` keepalive and went on to `rm -rf "$STAGE"`.
A signalled shell acts after the command it is in, so a `touch "$STAGE"` in
flight made the path again: a 0-byte `cfg-*` file that outlived the launch.
The login relay's rename, landing between two of `rm`'s deletions, left the
host's new login in a stage `rm` could not remove.

Both orders are forced here, not raced for: a stand-in `touch`, `mv` or `rm`
on PATH holds the real one until the moment that used to lose.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.conftest import SOURCE_SH_SOURCE
from tests.launcher_argv_extract import (LAUNCHER, launch_helpers_span,
                                         launch_stage_span)
from tests.launcher_stub_run import launch, make_world, marked_pids, reap
from tests.model_time import HANG_SEC

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="reads /proc")

REMOTE = LAUNCHER.parent / "scripts" / "remote"
TOUCH, MV, RM = "/usr/bin/touch", "/usr/bin/mv", "/usr/bin/rm"

# How each runtime's launch ends: its own EXIT trap, or the remote teardown
# that replaced it, whose remote steps (stubbed) come first.
EXITS = {
    "local": "",
    "fly": f'. "{REMOTE}/provision.sh"\n_decide_teardown_body() {{ :; }}\n'
           "trap 'decide_teardown exit' EXIT\n",
    "ec2": f'. "{REMOTE}/ec2-provision.sh"\n'
           "_decide_ec2_teardown_body() { :; }\n"
           "trap 'decide_ec2_teardown exit' EXIT\n",
}


def _fn(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", LAUNCHER.read_text(),
                  re.DOTALL | re.MULTILINE)
    assert m, name
    return m.group(0)


def _stand_in(bindir: Path, name: str, body: str) -> None:
    bindir.mkdir(exist_ok=True)
    (bindir / name).write_text("#!/bin/bash\n" + body)
    (bindir / name).chmod(0o755)


# `touch $STAGE`, held from its start until the launch that owns the stage
# (the PID in its name) has exited.
_HELD_TOUCH = f"""
case "${{1##*/}}" in
  cfg-[0-9]*-*)
    l="${{1##*/cfg-}}"; l="${{l%%-*}}"
    : > "$MARKS/touching"
    for ((i = 0; i < 1200; i++)); do
      kill -0 "$l" 2>/dev/null || break
      /usr/bin/sleep 0.05
    done
    {TOUCH} "$@"
    : > "$MARKS/touched"
    ;;
  *) exec {TOUCH} "$@" ;;
esac
"""


def _stages(home: Path) -> list[str]:
    return sorted(p.name for p in (home / ".cache/leerie").glob("cfg-*"))


def _settled(marks: Path, mark: str) -> None:
    """Until the held `touch` finished, or nothing of the launch is left."""
    deadline = time.monotonic() + HANG_SEC
    while (not (marks / "touched").exists() and marked_pids(mark)
           and time.monotonic() < deadline):
        time.sleep(0.05)


def _launch(tmp_path: Path, runtime: str, body: str,
            **env: str) -> tuple[subprocess.CompletedProcess, Path, str]:
    """The launcher's own helpers, stage and end, around `body`."""
    home, marks = tmp_path / "home", tmp_path / "marks"
    (home / ".cache/leerie").mkdir(parents=True)
    marks.mkdir()
    (tmp_path / "bin").mkdir(exist_ok=True)
    mark = uuid.uuid4().hex
    script = ("set -euo pipefail\n"
              "remote_log() { echo \"$*\" >&2; }\n"
              "_repo_build_done() { :; }\nleerie_unlock() { :; }\n"
              '_code_snapshot_done() { :; }\n'
              f"RUNTIME={runtime}\n" + SOURCE_SH_SOURCE
              + launch_helpers_span() + launch_stage_span()
              + EXITS[runtime] + body)
    r = subprocess.run(["/bin/bash", "-c", script], text=True, timeout=90,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env={"PATH": f"{tmp_path}/bin:/usr/bin:/bin",
                            "HOME": str(home), "MARKS": str(marks),
                            "LEERIE_TEST_MARK": mark, **env})
    return r, home, mark


@pytest.mark.parametrize("runtime", EXITS)
def test_a_touch_in_flight_does_not_make_the_stage_again(tmp_path, runtime):
    """Each runtime's exit, with the keepalive inside its `touch`."""
    _stand_in(tmp_path / "bin", "touch", _HELD_TOUCH)
    mark = ""
    try:
        r, home, mark = _launch(
            tmp_path, runtime,
            'while [ ! -e "$MARKS/touching" ]; do /usr/bin/sleep 0.01; done\n'
            '[ -d "$STAGE" ] && echo STAGED\n')
        assert (r.returncode, r.stdout) == (0, "STAGED\n"), r.stderr
        assert _stages(home) == []
        _settled(tmp_path / "marks", mark)
        assert _stages(home) == []
        assert marked_pids(mark) == []
    finally:
        reap(mark)


def test_the_real_launcher_leaves_no_stage_with_a_touch_in_flight(tmp_path):
    """The whole launcher, a container run and its exit."""
    w = make_world(tmp_path)
    marks = tmp_path / "marks"
    marks.mkdir()
    _stand_in(w["bin"], "touch", _HELD_TOUCH)
    try:
        p = launch(w, ["--no-push", "a task"], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env_extra={"MARKS": str(marks)})
        assert p.wait(timeout=120) == 0
        assert (w["world"] / "run.argv").exists()
        assert (marks / "touching").exists()
        _settled(marks, w["mark"])
        assert _stages(w["home"]) == []
        assert marked_pids(w["mark"]) == []
    finally:
        reap(w["mark"])


def test_a_login_staged_during_the_removal_does_not_survive_it(tmp_path):
    """The relay inside its rename when the launch ends. `rm` has listed the
    login and its `.next` and deleted the login; then the rename lands. `rm`
    finds no `.next`, and the directory is not empty."""
    b = tmp_path / "bin"
    # Held until the removal has deleted the login it replaces.
    _stand_in(b, "mv", f"""
: > "$MARKS/renaming"
for ((i = 0; i < 100; i++)); do
  [ -e "${{@: -1}}" ] || break
  /usr/bin/sleep 0.02
done
{MV} "$@"
: > "$MARKS/renamed"
""")
    # `rm -rf`'s own steps on that directory, the rename between the two.
    _stand_in(b, "rm", f"""
if [ "$1" = -rf ] && [ -d "$2/cli/.claude" ]; then
  d="$2/cli/.claude"
  {RM} "$d/.credentials.json"
  for ((i = 0; i < 100; i++)); do
    [ ! -e "$MARKS/renamed" ] || break
    /usr/bin/sleep 0.01
  done
  {RM} "$d/.credentials.json.next" 2>/dev/null
  /usr/bin/rmdir "$d" "$2/cli" "$2"
  exit
fi
exec {RM} "$@"
""")
    mark = ""
    try:
        r, home, mark = _launch(
            tmp_path, "local",
            _fn("_claude_creds_for_container") + _fn("_login_relay")
            + "_login_relay_sec() { echo 0.01; }\n"
            '_extract_claude_credentials_json() { printf %s \'{"a":"new"}\'; }\n'
            'STAGE_CLI="$STAGE/cli"; /usr/bin/mkdir -p "$STAGE_CLI/.claude"\n'
            'printf old > "$STAGE_CLI/.claude/.credentials.json"\n'
            '_launch_helper _login_relay "$$"\n'
            'while [ ! -e "$MARKS/renaming" ]; do /usr/bin/sleep 0.01; done\n')
        assert r.returncode == 0, r.stderr
        left = {str(p.relative_to(home)): p.read_text()
                for p in (home / ".cache/leerie").rglob("*") if p.is_file()}
        assert left == {}
        assert _stages(home) == []
        assert marked_pids(mark) == []
    finally:
        reap(mark)


def test_the_relay_writes_nothing_outside_the_stage(tmp_path):
    """The resolver records why it refused a login in a file of the
    launcher's; the relay's calls of it leave none behind."""
    reason = tmp_path / "reject-reason"
    (tmp_path / "home/.claude").mkdir(parents=True)
    login = tmp_path / "home/.claude/.credentials.json"
    login.write_text('{"claudeAiOauth":{"accessToken":"host-new"}}')
    mark = ""
    try:
        r, _home, mark = _launch(
            tmp_path, "local",
            _fn("_claude_creds_has_oauth_token")
            + _fn("_extract_claude_credentials_json")
            + _fn("_claude_creds_for_container") + _fn("_login_relay")
            + "_login_relay_sec() { echo 0.01; }\nuname() { echo Linux; }\n"
            'STAGE_CLI="$STAGE/cli"; mkdir -p "$STAGE_CLI/.claude"\n'
            '_launch_helper _login_relay "$$"\n'
            'f="$STAGE_CLI/.claude/.credentials.json"\n'
            'while [ ! -s "$f" ]; do sleep 0.01; done; cat "$f"; echo\n'
            # A login the resolver refuses, so it has a reason to record.
            'printf \'{"mcpOAuth":{}}\' > "$HOME/.claude/.credentials.json"\n'
            'sleep 0.5; cat "$f"\n',
            _CLAUDE_CREDS_REJECT_REASON_FILE=str(reason))
        assert r.returncode == 0, r.stderr
        want = '{"claudeAiOauth":{"accessToken":"host-new"}}'
        # It staged the host's login, and kept it when the next did not resolve.
        assert r.stdout == f"{want}\n{want}"
        assert not reason.exists()
    finally:
        reap(mark)


# `kill`, `wait`, `rm` and `sleep` report, and run. `ps` says what a loaded
# host says right after the wait: a process of the group still running, twice,
# then dead and not yet collected.
_REPORTING = r"""
kill() { echo "kill $*"; builtin kill "$@"; }
wait() { local rc=0; builtin wait "$@" || rc=$?; echo "waited $1"; return $rc; }
rm() { case "$1" in -rf) echo "rm $2";; esac; command rm "$@"; }
sleep() { echo "left $1"; }
ps() {
  echo x >> "$MARKS/ps"
  # The last group's: one that asks about the first alone does not see it.
  case "$(wc -l < "$MARKS/ps")" in
    1|2) echo "$LAST R+";; *) echo "$LAST Z";;
  esac
}
"""


def _ended(*pids: str) -> list[str]:
    return [*(f"kill -KILL -- -{p}" for p in pids),
            *(f"waited {p}" for p in pids), "left 0.05", "left 0.05"]


def test_nothing_is_removed_while_a_process_of_a_helper_is_left(tmp_path):
    """The order each exit runs: every helper's group killed, its shell
    waited for, and every other process of it gone; then the removal."""
    r, home, mark = _launch(
        tmp_path, "local",
        'quiet() { while :; do /usr/bin/sleep 600; done; }\n'
        '_launch_helper quiet; _launch_helper quiet\n'
        'echo "HELPERS$_LAUNCH_HELPERS"; echo "STAGE $STAGE"\n'
        'LAST="${_LAUNCH_HELPERS##* }"\n' + _REPORTING)
    try:
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        pids = lines[0].split()[1:]
        assert len(pids) == 4, lines  # the sweep, the keepalive and the two
        assert lines[2:] == [*_ended(*pids), f"rm {lines[1].split()[1]}"]
        assert _stages(home) == [] and marked_pids(mark) == []
    finally:
        reap(mark)


def test_a_build_job_is_ended_the_same_way(tmp_path):
    """No process of a build is left when its directory is removed."""
    r, _home, mark = _launch(
        tmp_path, "local", _fn("_build_job_end")
        + "build() { /usr/bin/sleep 600; }\nset -m\n"
        "build </dev/null >/dev/null 2>&1 &\n_BUILD_JOB_PID=$!\nset +m\n"
        'echo "$_BUILD_JOB_PID"; LAST="$_BUILD_JOB_PID"\n' + _REPORTING
        + '_build_job_end; echo "ended [$_BUILD_JOB_PID]"\nexec >/dev/null\n')
    try:
        assert r.returncode == 0, r.stderr
        pid, *lines = r.stdout.splitlines()
        assert lines == [*_ended(pid), "ended []"]
        assert marked_pids(mark) == []
    finally:
        reap(mark)


def test_an_inherited_stage_is_never_removed(tmp_path):
    """The end is set before `$STAGE` is made, so a TERM while `mktemp` runs
    reaches it; a `STAGE` the operator exported is not the launch's."""
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "keep").write_text("x")
    # The launcher's PID is in the name it asks for.
    _stand_in(tmp_path / "bin", "mktemp",
              'l="${2##*/cfg-}"; kill -TERM "${l%%-*}"; exec /usr/bin/sleep 1\n')
    r, home, mark = _launch(tmp_path, "local", "echo NOT-REACHED\n",
                            STAGE=str(theirs))
    try:
        assert (r.returncode, r.stdout) == (-15, ""), r.stderr
        assert (theirs / "keep").read_text() == "x"
    finally:
        reap(mark)


def test_a_helper_is_started_one_way():
    """Nothing in the launcher is left beside it without `_launch_helper`: a
    background job whose PID the launcher does not take is a helper no exit
    ends. Every other `&` is followed by its PID being taken."""
    lines = LAUNCHER.read_text().splitlines()
    loose = []
    for i, line in enumerate(lines):
        code = line.strip()
        if code.startswith("#") or not re.search(r"(?<![&>|])&$", code):
            continue
        if "$!" not in "\n".join(lines[i + 1:i + 6]):
            loose.append(f"leerie:{i + 1}: {code}")
    assert loose == []
