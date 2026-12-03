"""Tests for scripts/remote/collect-subtrees.sh.

collect-subtrees.sh is sourced by the leerie launcher's finalize path.
It SSHes a bash payload to the Fly Machine that runs setup-run.sh +
integrate.sh for un-merged subtask branches. These tests exercise the
payload logic in isolation via subprocess, with flyctl and claude stubbed
and a fixture git repo standing in for /work + /opt/leerie-image/scripts/.

The bash payload discovers un-integrated subtask branches, runs
setup-run.sh to ensure the staging worktree exists, then merges each
via integrate.sh. Conflicts are resolved by a `claude -p` integrator
worker; unresolvable conflicts are skipped. Sentinels communicate the
result to the host-side wrapper.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.conftest import needs_landlock, skip_without_landlock, run_bash, run_git_repo_first
from tests.fly_stub import make_fake_flyctl

REPO_ROOT = Path(__file__).resolve().parent.parent
COLLECT_SH = REPO_ROOT / "scripts" / "remote" / "collect-subtrees.sh"
SCRIPTS_DIR = REPO_ROOT / "scripts"
PROMPTS_DIR = REPO_ROOT / "prompts"


def _make_fixture_repo(tmp_path: Path) -> Path:
    """Create a minimal git repo with an initial commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git_repo_first(repo, "init", "-b", "main")
    run_git_repo_first(repo, "config", "user.name", "test")
    run_git_repo_first(repo, "config", "user.email", "test@test.com")
    (repo / "README.md").write_text("hello\n")
    run_git_repo_first(repo, "add", "README.md")
    run_git_repo_first(repo, "commit", "-m", "initial")
    return repo


def _make_subtask_branch(
    repo: Path, run_id: str, sid: str, parent_branch: str, files: dict[str, str]
) -> None:
    """Create a subtask branch with commits off parent_branch."""
    branch = f"leerie/subtasks/{run_id}/{sid}"
    run_git_repo_first(repo, "branch", branch, parent_branch)
    run_git_repo_first(repo, "checkout", branch)
    for name, content in files.items():
        (repo / name).write_text(content)
        run_git_repo_first(repo, "add", name)
    run_git_repo_first(repo, "commit", "-m", f"subtask {sid}")
    run_git_repo_first(repo, "checkout", "main")


def _make_run_branch(repo: Path, run_id: str) -> None:
    """Create the run branch at HEAD (simulates setup-run.sh having run)."""
    branch = f"leerie/runs/{run_id}"
    run_git_repo_first(repo, "branch", branch, "HEAD")


def _flyctl_stub(tmp_path: Path, repo: Path, state_dir: Path) -> Path:
    """Stub flyctl that routes `bash -s` payloads to a local bash invocation
    with paths rewritten to point at the fixture repo."""
    extra_preamble = (
        f'REPO="{repo}"\n'
        f'STATE_DIR="{state_dir}"\n'
        f'SCRIPTS="{SCRIPTS_DIR}"\n'
        f'PROMPTS="{PROMPTS_DIR}"\n'
    )
    case_body = (
        '[ -z "$CMD" ] && exit 0\n'
        'case "$CMD" in\n'
        '  bash*-s*)\n'
        '    SCRIPT="$(cat)"\n'
        # Rewrite in-machine paths to fixture paths.
        '    REWRITTEN="${SCRIPT//\\/opt\\/leerie-image\\/scripts/$SCRIPTS}"\n'
        '    REWRITTEN="${REWRITTEN//\\/opt\\/leerie-image\\/prompts/$PROMPTS}"\n'
        '    REWRITTEN="${REWRITTEN//\\/work\\/.leerie/$STATE_DIR}"\n'
        # The payload names leerie's Python by path (DESIGN §6 *Leerie names
        # its own Python by path*); a test stands its own in by this name.
        '    [ -n "${LEERIE_TEST_PYTHON3:-}" ] && '
        'REWRITTEN="${REWRITTEN//\\/usr\\/bin\\/python3/$LEERIE_TEST_PYTHON3}"\n'
        # The run's own repository (DESIGN §6 *The run's own repository*)
        # is `<run-dir>/repo.<alias>`, the name its state.json records
        # (`_make_state_json`); the fixture repository's git dir stands in.
        '    for d in "$STATE_DIR"/runs/*/; do\n'
        '      [ -d "$d" ] && ln -sfn "$REPO/.git" "${d}repo.app"\n'
        # leerie's copy of its settings, which a real run takes with the
        # repository (DESIGN §8 *The settings are leerie's*); a tree
        # repository's config is copied from it.
        '      if [ -d "$d" ] && [ ! -d "${d}repo-settings" ]; then\n'
        '        mkdir -p "${d}repo-settings"\n'
        '        cp "$REPO/.git/config" "${d}repo-settings/config"\n'
        '        [ -d "$REPO/.git/info" ] && cp -R "$REPO/.git/info" "${d}repo-settings/info"\n'
        '      fi\n'
        '    done\n'
        # Override LEERIE_STATE_DIR for the payload.
        f'    export LEERIE_STATE_DIR="{state_dir}"\n'
        '    printf "%s" "$REWRITTEN" | bash -s\n'
        '    exit $?\n'
        '    ;;\n'
        '  *) exit 0 ;;\n'
        'esac\n'
    )
    return make_fake_flyctl(
        tmp_path, case_body, extra_preamble=extra_preamble, filename="bin/flyctl"
    )


def _make_fake_claude(tmp_path: Path, *, succeed: bool = True) -> Path:
    """Stub claude that resolves merge conflicts by accepting theirs.

    When succeed=True: resolves all conflicted files by running
    `git checkout --theirs . && git add -A && git commit`, then emits
    a JSON envelope with structured_output.status="resolved".

    When succeed=False: aborts and emits status="failed".
    """
    stub = tmp_path / "bin" / "claude"
    stub.parent.mkdir(parents=True, exist_ok=True)
    if succeed:
        stub.write_text(
            '#!/usr/bin/env bash\n'
            '# Fake claude: resolve conflicts by accepting theirs.\n'
            'git checkout --theirs . >/dev/null 2>&1\n'
            'git add -A >/dev/null 2>&1\n'
            'git commit --no-edit >/dev/null 2>&1\n'
            'echo \'{"type":"result","structured_output":'
            '{"incoming_subtask":"test","status":"resolved",'
            '"resolution_summary":"accepted theirs","diagnosis":null}}\'\n'
        )
    else:
        stub.write_text(
            '#!/usr/bin/env bash\n'
            '# Fake claude: fail to resolve.\n'
            'echo \'{"type":"result","structured_output":'
            '{"incoming_subtask":"test","status":"failed",'
            '"resolution_summary":null,'
            '"diagnosis":"could not resolve"}}\'\n'
        )
    stub.chmod(0o755)
    return stub


def _make_state_json(
    state_dir: Path,
    run_id: str,
    waves: list[list[str]] | None = None,
    completed_waves: int = 0,
) -> None:
    """Write a minimal state.json for wave ordering."""
    run_dir = state_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    data = {"run_id": run_id, "task": "test",
            # Layout 5 (DESIGN §6 *The workspace*): the run's repository is
            # `repo.<alias>`, named here for the scripts that find it.
            "run_layout": 5, "run_repo": "repo.app"}
    if waves is not None:
        data["waves"] = waves
        data["completed_waves"] = completed_waves
    (run_dir / "state.json").write_text(json.dumps(data, indent=2))
    # Also create working-branch file (needed by setup-run.sh)
    (run_dir / "working-branch").write_text("main\n")


def test_collect_subtrees_sh_exists():
    assert COLLECT_SH.exists()


def test_refuses_when_no_machine_id():
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie ''",
        env={"LEERIE_REPO": str(REPO_ROOT)},
    )
    assert result.returncode != 0
    assert "LEERIE_MACHINE_ID" in result.stderr


def test_collected_none_when_all_integrated(tmp_path):
    """When every subtask branch is already an ancestor of the run branch,
    sentinel is COLLECTED-NONE."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-all-integrated-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1"]], completed_waves=1)

    # Create a subtask branch at the same commit as run branch (already integrated).
    run_git_repo_first(repo, "branch", f"leerie/subtasks/{run_id}/s1",
         f"leerie/runs/{run_id}")

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "already integrated" in result.stderr.lower() or "COLLECTED-NONE" in result.stderr


def test_collected_all_clean_merges(tmp_path):
    """Two un-integrated subtasks that touch different files merge cleanly."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-clean-merge-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2"]], completed_waves=0)

    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"file_a.txt": "content a\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"file_b.txt": "content b\n"})

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 2" in result.stderr.lower()

    # Verify the run branch now has both files.
    show_a = subprocess.run(
        ["git", "-C", str(repo), "show", f"leerie/runs/{run_id}:file_a.txt"],
        capture_output=True, text=True, check=False)
    show_b = subprocess.run(
        ["git", "-C", str(repo), "show", f"leerie/runs/{run_id}:file_b.txt"],
        capture_output=True, text=True, check=False)
    assert show_a.returncode == 0, "file_a.txt missing from run branch"
    assert show_b.returncode == 0, "file_b.txt missing from run branch"


# The payload refuses to run an unconfined integrator (collect-subtrees.sh:
# `guard_confine` empty -> the branch is skipped), so a conflict is only
# ever resolved where the kernel can confine.
@needs_landlock
@skip_without_landlock
def test_conflict_resolved_by_integrator(tmp_path):
    """When two subtasks modify the same file region, one merges cleanly
    and the other is resolved by the claude integrator."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-conflict-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2"]], completed_waves=0)

    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    claude_stub = _make_fake_claude(tmp_path, succeed=True)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 2" in result.stderr.lower()

    # The run branch should have conflict.txt (content from s2 via theirs).
    show = subprocess.run(
        ["git", "-C", str(repo), "show", f"leerie/runs/{run_id}:conflict.txt"],
        capture_output=True, text=True, check=False)
    assert show.returncode == 0, "conflict.txt missing from run branch"


def test_conflict_skipped_when_integrator_fails(tmp_path):
    """When the integrator cannot resolve a conflict, the branch is skipped."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-conflict-fail-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2"]], completed_waves=0)

    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    claude_stub = _make_fake_claude(tmp_path, succeed=False)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    # One integrated cleanly, one skipped (integrator returned "failed").
    assert "integrated 1" in result.stderr.lower()
    assert "skipped 1" in result.stderr.lower()


def test_conflict_skipped_when_no_claude(tmp_path):
    """When claude is not on PATH, conflicts fall back to skip."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-conflict-noclaude-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2"]], completed_waves=0)

    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    # No fake claude on PATH — use stub dir (flyctl) + system dirs but
    # ensure no claude binary is reachable. The stub dir is first so
    # flyctl is found; system dirs provide bash/git/python3.
    no_claude_dir = tmp_path / "no-claude-bin"
    no_claude_dir.mkdir()
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{no_claude_dir}:{stub.parent}:{os.environ['PATH']}",
    }
    # Shadow any real claude with a stub that exits 127 (not found).
    no_claude = no_claude_dir / "claude"
    no_claude.write_text("#!/usr/bin/env bash\nexit 127\n")
    no_claude.chmod(0o755)
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 1" in result.stderr.lower()
    assert "skipped 1" in result.stderr.lower()


def test_collected_none_when_no_subtask_branches(tmp_path):
    """When no subtask branches exist at all, sentinel is COLLECTED-NONE."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-no-branches-abc"
    state_dir = tmp_path / "state"

    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[[]], completed_waves=0)

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "already integrated" in result.stderr.lower() or "COLLECTED-NONE" in result.stderr


def test_setup_run_creates_missing_worktree(tmp_path):
    """When the run branch doesn't exist yet, setup-run.sh creates it
    and the collection can still proceed."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-no-run-branch-abc"
    state_dir = tmp_path / "state"

    # Don't create run branch — setup-run.sh inside the payload should do it.
    _make_state_json(state_dir, run_id, waves=[["s1"]], completed_waves=0)

    _make_subtask_branch(repo, run_id, "s1", "main",
                         {"new_file.txt": "new content\n"})

    stub = _flyctl_stub(tmp_path, repo, state_dir)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
    }
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 1" in result.stderr.lower()

    # Verify the run branch was created and has the file.
    show = subprocess.run(
        ["git", "-C", str(repo), "show", f"leerie/runs/{run_id}:new_file.txt"],
        capture_output=True, text=True, check=False)
    assert show.returncode == 0, "new_file.txt missing from run branch"


# --- the integrator carries the same worker guard as every other worker ------

def _worker_dir(state_dir: Path, run_id: str) -> Path:
    """A worker directory of the run (`<run-dir>/workers/`), the one place
    outside its tree a confined stub may write (DESIGN §6 *A worker writes
    only where it is granted*): the payload's `TMPDIR`."""
    d = state_dir / "runs" / run_id / "worktrees.app" / ".stores" / "cache" / "stub"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _recording_claude(tmp_path: Path, rec_dir: Path) -> tuple[Path, Path]:
    """A stub claude that records its argv (NUL-separated), two env values
    and whether its own configuration directory is there, then resolves
    the conflict by accepting theirs."""
    rec = rec_dir / "claude-argv"
    stub = tmp_path / "bin" / "claude"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        '#!/usr/bin/env bash\n'
        f'printf "%s\\0" "$@" > "{rec}"\n'
        f'printf "%s" "${{LEERIE_FORBIDDEN_SCRIPTS:-}}" > "{rec}.env"\n'
        f'[ -d "${{CLAUDE_CONFIG_DIR:-/nonexistent}}" ] && '
        f'echo CLAUDE_CONFIG_DIR > "{rec}.cfg"\n'
        'git checkout --theirs . >/dev/null 2>&1\n'
        'git add -A >/dev/null 2>&1\n'
        'git commit --no-edit >/dev/null 2>&1\n'
        'echo \'{"type":"result","structured_output":'
        '{"incoming_subtask":"s2","status":"resolved",'
        '"resolution_summary":"theirs","diagnosis":null}}\'\n')
    stub.chmod(0o755)
    return stub, rec


def _conflicting_run(tmp_path: Path, run_id: str, extra_state: dict):
    repo = _make_fixture_repo(tmp_path)
    state_dir = tmp_path / "state"
    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2"]],
                     completed_waves=0)
    sj = state_dir / "runs" / run_id / "state.json"
    sj.write_text(json.dumps({**json.loads(sj.read_text()), **extra_state}))
    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})
    return repo, state_dir


# The payload refuses to run an unconfined integrator (collect-subtrees.sh:
# `guard_confine` empty -> the branch is skipped), so a conflict is only
# ever resolved where the kernel can confine.
@needs_landlock
@skip_without_landlock
def test_the_integrator_gets_the_shared_kill_deny_notice_and_hook(
        tmp_path, leerie):
    run_id = "test-guard-abc"
    repo, state_dir = _conflicting_run(tmp_path, run_id, {
        "process_constraints": {"forbidden_commands": ["npm run deploy"]}})
    stub = _flyctl_stub(tmp_path, repo, state_dir)
    wdir = _worker_dir(state_dir, run_id)
    _claude, rec = _recording_claude(tmp_path, wdir)
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env={"LEERIE_REPO": str(REPO_ROOT), "TMPDIR": str(wdir),
             "PATH": f"{stub.parent}:{os.environ['PATH']}"})
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 2" in result.stderr.lower()
    # The integrator had its own copy of the credentials while it ran, and
    # the payload removed it, and the template, when it was done (DESIGN §6
    # *No copy of the credentials outlives its run's process*); the shared
    # caches stay.
    run_dir = state_dir / "runs" / run_id
    assert "CLAUDE_CONFIG_DIR" in (rec.parent / "claude-argv.cfg").read_text()
    assert not (run_dir / "claude-config").exists()
    assert list((run_dir / "workers").glob("integrator-*")) == []
    assert wdir.is_dir()
    argv = rec.read_text().split("\0")[:-1]

    def after(flag: str) -> str:
        return argv[argv.index(flag) + 1]
    staging = state_dir / "runs" / run_id / "worktrees.app" / "staging"
    expect = leerie._worker_guard(
        leerie.ACT_TOOLS, str(staging),
        {"process_constraints": {"forbidden_commands": ["npm run deploy"]}})
    # The deny list is the base list plus exactly what `claude_p` adds.
    assert after("--disallowedTools") == (
        leerie.DISALLOWED_TOOLS + "," + expect["deny"])
    for rule in ("Bash(pkill)", "Bash(xargs kill *)", "Bash(npm run deploy)"):
        assert rule in after("--disallowedTools").split(","), rule
    assert "TaskStop" in after("--allowedTools").split(",")
    assert "TaskStop" not in after("--disallowedTools").split(",")
    # Every notice, on the user prompt, as claude_p appends them; the last
    # says where its grant lets it write.
    prompt = after("-p")
    assert prompt.startswith("Resolve the in-progress merge conflict")
    guard_part, writes = prompt.rsplit("\nNOTE FROM ORCHESTRATOR: ", 1)
    assert guard_part.endswith("".join(f"\nNOTE FROM ORCHESTRATOR: {n}"
                                       for n in expect["notices"]))
    assert writes.startswith("your processes can write only these: "
                             "your working directory; $TMPDIR")
    assert leerie.PROCESS_KILL_NOTICE in prompt
    # The PreToolUse hook (kills + the forbidden command) and the script
    # shell guard's environment.
    hook = json.loads(after("--settings"))
    cmd = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "forbidden-command-hook.py" in cmd
    assert (rec.parent / "claude-argv.env").read_text() == "deploy"


def test_the_integrator_never_runs_without_its_guard(tmp_path, leerie):
    """Without a loadable guard there are no grants, so the branch is
    skipped and no integrator runs (DESIGN §6 *A worker writes only where
    it is granted*) — before, it ran with the embedded deny list alone."""
    run_id = "test-guard-fallback"
    repo, state_dir = _conflicting_run(tmp_path, run_id, {})
    stub = _flyctl_stub(tmp_path, repo, state_dir)
    wdir = _worker_dir(state_dir, run_id)
    _claude, rec = _recording_claude(tmp_path, wdir)
    shadow = tmp_path / "py"
    shadow.mkdir()
    # A python3 that fails only the guard script, so the payload's other
    # python3 uses still work. The payload names its interpreter
    # /usr/bin/python3, which the stub rewrites to this one.
    (shadow / "python3").write_text(
        "#!/bin/bash\n"
        'case "$*" in *worker-guard.py*) exit 1 ;; esac\n'
        'exec /usr/bin/python3 "$@"\n')
    (shadow / "python3").chmod(0o755)
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env={"LEERIE_REPO": str(REPO_ROOT), "TMPDIR": str(wdir),
             "LEERIE_TEST_PYTHON3": str(shadow / "python3"),
             "PATH": f"{stub.parent}:{os.environ['PATH']}"})
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 1, skipped 1" in result.stderr.lower()
    assert not rec.exists()


def _make_messy_claude(tmp_path: Path, *, status: str) -> Path:
    """Stub integrator that edits a file outside the merge (README.md) and
    leaves a scratch file, then returns `status` — `failed`, or a
    `resolved` that commits the merge but leaves the scratch file."""
    stub = tmp_path / "bin" / "claude"
    stub.parent.mkdir(parents=True, exist_ok=True)
    commit = ("git checkout --theirs conflict.txt >/dev/null 2>&1\n"
              "git add conflict.txt >/dev/null 2>&1\n"
              "git commit --no-edit >/dev/null 2>&1\n"
              if status == "resolved" else "")
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'printf "integrator scratch\\n" >> README.md\n'
        'printf "x\\n" > scratch.txt\n'
        + commit +
        'echo \'{"type":"result","structured_output":'
        '{"incoming_subtask":"test","status":"' + status + '",'
        '"resolution_summary":null,"diagnosis":"d"}}\'\n')
    stub.chmod(0o755)
    return stub


import pytest  # noqa: E402


@pytest.mark.parametrize("status", ["failed", "resolved"])
def test_a_skipped_branch_leaves_staging_as_it_found_it(tmp_path, status):
    """I1 for the collection's integrator: a `failed` verdict, or a
    `resolved` one that left its tree dirty, is backed out to the commit
    before the merge. `git merge --abort` used to keep the integrator's edit
    to README.md, so the next branch — which touches README.md — could not
    merge and was handed to an integrator too (skipped), and a `resolved`
    with a scratch file counted as integrated."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-messy-abc"
    state_dir = tmp_path / "state"
    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2", "s3"]],
                     completed_waves=0)
    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})
    _make_subtask_branch(repo, run_id, "s3", f"leerie/runs/{run_id}",
                         {"README.md": "hello from s3\n"})
    stub = _flyctl_stub(tmp_path, repo, state_dir)
    _make_messy_claude(tmp_path, status=status)
    env = {"LEERIE_REPO": str(REPO_ROOT),
           "PATH": f"{stub.parent}:{os.environ['PATH']}"}
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env)
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 2" in result.stderr.lower(), result.stderr
    assert "skipped 1" in result.stderr.lower(), result.stderr
    readme = subprocess.run(
        ["git", "-C", str(repo), "show", f"leerie/runs/{run_id}:README.md"],
        capture_output=True, text=True, check=True).stdout
    assert readme == "hello from s3\n"
    staging = state_dir / "runs" / run_id / "worktrees.app" / "staging"
    assert subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=staging, capture_output=True, text=True).stdout == ""


# The payload refuses to run an unconfined integrator (collect-subtrees.sh:
# `guard_confine` empty -> the branch is skipped), so a conflict is only
# ever resolved where the kernel can confine.
@needs_landlock
@skip_without_landlock
def test_a_reset_that_fails_stops_the_collection(tmp_path):
    """A back-out that cannot restore staging (here an `index.lock` the
    integrator left, which every git write then refuses) stops the
    collection: the remaining branch is skipped, not merged onto a tree the
    reset could not restore, and no second integrator is spawned on it.
    Before, the `|| true` back-out let the loop go on."""
    repo = _make_fixture_repo(tmp_path)
    run_id = "test-stuck-abc"
    state_dir = tmp_path / "state"
    _make_run_branch(repo, run_id)
    _make_state_json(state_dir, run_id, waves=[["s1", "s2", "s3"]],
                     completed_waves=0)
    _make_subtask_branch(repo, run_id, "s1", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version A\n"})
    _make_subtask_branch(repo, run_id, "s2", f"leerie/runs/{run_id}",
                         {"conflict.txt": "version B\n"})
    _make_subtask_branch(repo, run_id, "s3", f"leerie/runs/{run_id}",
                         {"other.txt": "s3\n"})
    stub = _flyctl_stub(tmp_path, repo, state_dir)
    wdir = _worker_dir(state_dir, run_id)
    calls = wdir / "integrator-calls"
    claude = tmp_path / "bin" / "claude"
    claude.write_text(
        '#!/usr/bin/env bash\n'
        f'echo x >> "{calls}"\n'
        'touch "$(git rev-parse --git-dir)/index.lock"\n'
        'echo \'{"type":"result","structured_output":'
        '{"incoming_subtask":"t","status":"failed","diagnosis":"d"}}\'\n')
    claude.chmod(0o755)
    env = {"LEERIE_REPO": str(REPO_ROOT), "TMPDIR": str(wdir),
           "PATH": f"{stub.parent}:{os.environ['PATH']}"}
    result = run_bash(
        f"source {COLLECT_SH}; collect_subtrees_remote leerie machine-xxx",
        env=env)
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert "integrated 1" in result.stderr.lower(), result.stderr
    assert "skipped 2" in result.stderr.lower(), result.stderr
    assert calls.read_text().count("x") == 1
