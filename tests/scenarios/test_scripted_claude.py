"""The scripted `claude` stand-in, driven through the real `claude_p` ->
`_invoke` -> Landlock shim."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import jsonschema
import pytest

from tests.conftest import (fake_claude_on_path, init_git_repo, needs_landlock,
                            run_git_out, skip_without_landlock)
from tests.scenarios import scripted_claude
from tests.scenarios.scripted_claude import Answer


def _pr(title: str) -> dict:
    return {"title": title, "body": "b", "used_template": None}


def _implemented(summary: str) -> dict:
    return {"subtask_id": "feat-001", "status": "complete",
            "summary": summary,
            "confidence": {"root_cause": 9.5, "solution": 9.5,
                           "basis": "scripted"}}


@pytest.fixture
def stub(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return fake_claude_on_path(tmp_path, monkeypatch)


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    """A run with its own repository and a subtask tree made by leerie's
    own `new-worktree.sh`."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    user = tmp_path / "user"
    user.mkdir()
    init_git_repo(user)
    st = leerie.State(tmp_path / "state", "scripted000", repo_root=user)
    st.data = {"verbosity": "quiet", "worker_count": 0,
               "repos": {os.environ["LEERIE_REPO_ALIAS"]: {
                   "working_branch": "main"}}}
    st.save()
    (st.run_dir / "logs").mkdir(parents=True, exist_ok=True)
    repo = leerie._ensure_run_repo(st)
    subprocess.run(["git", "--git-dir", str(repo), "branch",
                    "leerie/runs/scripted000", "main"], check=True)
    made = asyncio.run(leerie._run_script("new-worktree.sh", "feat-001",
                                          "scripted000", st=st))
    assert made.returncode == 0, made.stderr
    tree = Path(made.stdout.strip().splitlines()[-1])
    return st, tree


def _call(leerie, run, key: str) -> dict:
    st, tree = run
    return asyncio.run(leerie.claude_p(
        user_prompt=f"prompt for {key}", system_prompt="sys", schema_key=key,
        cwd=str(tree), allowed_tools=leerie.ACT_TOOLS, max_turns=1,
        autonomous=True, caps=dict(leerie.DEFAULT_CAPS), st=st,
        model="haiku", sid=f"{key}-w"))


@needs_landlock
@skip_without_landlock
def test_answers_follow_call_order_per_worker_type(leerie, stub, run):
    scripted_claude.install(stub, leerie, {
        "pr_writer": [_pr("first"), _pr("second")],
        "implementer": [_implemented("other")]})
    assert _call(leerie, run, "pr_writer") == _pr("first")
    assert _call(leerie, run, "implementer") == _implemented("other")
    assert _call(leerie, run, "pr_writer") == _pr("second")
    log = scripted_claude.calls(leerie, run[0].run_dir)
    assert [(c["key"], c["n"]) for c in log] == [
        ("pr_writer", 0), ("implementer", 0), ("pr_writer", 1)]
    assert log[0]["prompt"].startswith("prompt for pr_writer")
    assert scripted_claude.failures(leerie, run[0].run_dir) == []


@needs_landlock
@skip_without_landlock
def test_an_acting_answer_edits_and_commits(leerie, stub, run):
    scripted_claude.install(stub, leerie, {"implementer": [Answer(
        _implemented("edited"), files={"pkg/new.txt": "delivered\n"},
        commit="it's delivered")]})
    _call(leerie, run, "implementer")
    tree = run[1]
    assert run_git_out(tree, "show", "HEAD:pkg/new.txt") == "delivered"
    assert run_git_out(tree, "log", "-1", "--format=%s") == "it's delivered"
    assert run_git_out(tree, "status", "--porcelain") == ""


@needs_landlock
@skip_without_landlock
@pytest.mark.parametrize("script, key, message", [
    ({}, "pr_writer", "unscripted worker 'pr_writer'"),
    ({"pr_writer": []}, "pr_writer", "script of 'pr_writer' is exhausted"),
])
def test_a_call_with_no_answer_fails_loudly(leerie, stub, run, script, key,
                                            message):
    scripted_claude.install(stub, leerie, script)
    with pytest.raises(leerie.WorkerError, match=message):
        _call(leerie, run, key)
    failed = scripted_claude.failures(leerie, run[0].run_dir)
    assert failed and all(message in c["error"] for c in failed)


def test_the_stand_in_answers_version_and_the_flag_probe(leerie, stub):
    scripted_claude.install(stub, leerie, {})
    out = subprocess.run(["claude", "--version"], capture_output=True,
                         text=True, check=True).stdout
    assert leerie._parse_claude_version(out) >= leerie.MIN_CLAUDE_CLI
    leerie._check_claude_cli_version()
    assert leerie._append_system_prompt_file_supported() is True


def test_install_refuses_an_invalid_payload_or_type(leerie, stub):
    with pytest.raises(jsonschema.ValidationError):
        scripted_claude.install(stub, leerie, {"pr_writer": [{"title": "t"}]})
    with pytest.raises(KeyError):
        scripted_claude.install(stub, leerie, {"no_such_worker": []})


def test_preflights_smoke_call_is_answered_without_a_script(leerie, stub):
    """The smoke test passes its prompt on argv and is no worker's call."""
    scripted_claude.install(stub, leerie, {})
    argv = leerie._contained_claude_argv(
        schema=leerie.SMOKE_SCHEMA, allowed_tools=leerie.SMOKE_TOOLS,
        max_turns=leerie.SMOKE_MAX_TURNS, model="haiku",
        prompt=leerie.SMOKE_PROMPT)
    out = subprocess.run(argv, capture_output=True, text=True, check=True,
                         stdin=subprocess.DEVNULL).stdout
    result = json.loads(out.splitlines()[-1])
    assert (result["type"], result["is_error"]) == ("result", False)


@needs_landlock
@skip_without_landlock
def test_a_held_out_worker_counts_in_its_own_cache_set(leerie, stub, run):
    """Its grant names the held-out cache set and not the fixers', so its
    counter and transcript live apart, and `calls` reads both."""
    judged = {"report_ranges": [], "cases": []}
    scripted_claude.install(stub, leerie, {
        "scope_judge": [judged, judged], "pr_writer": [_pr("first")]})
    for key in ("scope_judge", "pr_writer", "scope_judge"):
        _call(leerie, run, key)
    run_dir = run[0].run_dir
    log = scripted_claude.calls(leerie, run_dir)
    assert [(c["key"], c["n"]) for c in log] == [
        ("scope_judge", 0), ("pr_writer", 0), ("scope_judge", 1)]
    held = leerie._worker_cache_dir(run_dir, "scope_judge")
    assert held != leerie._worker_cache_dir(run_dir, "pr_writer")
    assert (held / scripted_claude.STATE_DIRNAME / "scope_judge.count"
            ).read_text() == "2"
    assert scripted_claude.failures(leerie, run_dir) == []


@needs_landlock
@skip_without_landlock
def test_the_calls_are_read_back_once_the_run_has_ended(leerie, stub, run):
    """A run's end removes what its process made for its own use, the
    workers' directories and caches among it; what the stand-in was asked is
    in what the run keeps."""
    run_dir = run[0].run_dir
    scripted_claude.install(stub, leerie, {
        "pr_writer": [_pr("first")],
        "scope_judge": [{"report_ranges": [], "cases": []}]})
    _call(leerie, run, "pr_writer")
    _call(leerie, run, "scope_judge")
    with pytest.raises(leerie.WorkerError):
        _call(leerie, run, "planner")
    leerie._own_run_dir_until_exit(run_dir, run[0])
    leerie._release_owned_run_dirs()
    assert not (run_dir / leerie.WORKERS_DIR).exists()
    log = scripted_claude.calls(leerie, run_dir)
    assert [(c["key"], c["n"], c["cwd"]) for c in log[:2]] == [
        ("pr_writer", 0, str(run[1])), ("scope_judge", 0, str(run[1]))]
    assert log[0]["prompt"].startswith("prompt for pr_writer")
    failed = scripted_claude.failures(leerie, run_dir)
    assert failed == log[2:] and {c["key"] for c in failed} == {"planner"}
