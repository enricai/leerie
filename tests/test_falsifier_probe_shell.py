"""A falsifier's shell runs its probe and reads (issue #622; DESIGN §8 *A
falsifier's shell runs its probe and reads*).

Existing tests' outcome is leerie's own measurement, and a sample's verdict
rests on its one probe, which code re-runs. Told so in its payload, a "no
regressions" sample still ran the existing tests coupled to the change for
85-90 minutes under the execution lock. So the falsifier's shell is a
granted shell, decided by leerie's PreToolUse hook: reads, and the
repository's own scoped test-file command over the files the sample created
and its held-out leads. Anything else is denied — an allow list, so a shape
it does not read (a file list in a shell variable) is refused.

Driven as the CLI runs it: the real `_falsify_items` on a synthetic pytest
repository with a real git checkout (only `claude_p` and the TS AST facts
stubbed). Inside the sample, after it writes its probe, the settings are
built exactly as `claude_p` builds them (`_worker_guard` for the call's own
tools and worker) and the real hook script those settings name decides real
PreToolUse events in the sample's own checkout. One test reads the real
`claude_p` argv. Synthetic text throughout."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest

from tests.test_delivery_detection import (EFFORTS, MODELS, PROBE_REL,
                                           PROBE_SRC, _claim,
                                           _falsifier_stub)
from tests.test_reader_shell_grant import _decide
from tests.test_regression_item_falsified import TID, _regression_env
from tests.test_tree_reader_tools import _hook_commands, _spawn

RUN = "python3 -m pytest -q -p no:cacheprovider"
# A shown held-out set's test file, by its repository path, and the
# sample's self-check command (`{SC}`, filled in per sample).
LEAD = "acc/test_lead.py"
SC = "{SC}"


@pytest.fixture(autouse=True)
def _quiet_host(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


# What a sample types: the tracked test file `test_extra.py` and the root
# are the repository's existing tests; the probe is the file it wrote.
DENIED = {
    "existing file": f"{RUN} test_extra.py",
    "existing file beside the probe": f"{RUN} {PROBE_REL} test_extra.py",
    "an existing file as an option's value":
        f"{RUN} {PROBE_REL} --pyargs test_extra.py",
    "the root as an option's value": f"{RUN} {PROBE_REL} --rootdir=.",
    "whole suite": "python3 -m pytest -q",
    "the root": f"{RUN} .",
    "shell-variable list (#622)": f'F="test_extra.py {PROBE_REL}"; {RUN} $F',
    "loop over test files": f"for f in test_*.py; do {RUN} $f; done",
    "background batch": f"({RUN} test_extra.py > out.log 2>&1 &)",
    "substitution": f"{RUN} $(git ls-files 'test_*.py')",
    "sh -c": f"sh -c '{RUN} test_extra.py'",
    "xargs": f"git ls-files | xargs {RUN}",
    "an ad-hoc interpreter": "python3 -c 'import calc; print(calc.add(2, 3))'",
    # A lead runs only through the self-check, which places it where the
    # evaluation does (#1384): never by the test command, and the
    # self-check never over an existing test or with no lead named.
    "a lead by the test command": f"{RUN} {LEAD}",
    "the self-check over an existing test": f"{SC} test_extra.py",
    "the self-check over a lead and an existing test":
        f"{SC} {LEAD} test_extra.py",
    "the self-check naming no lead": f"{SC} -x",
    "the self-check over the probe": f"{SC} {PROBE_REL}",
}
GRANTED = {
    "the probe": f"{RUN} {PROBE_REL}",
    "the probe, options and a case": f"{RUN} -x {PROBE_REL}::test_add_returns_the_sum",
    "the probe from its directory": f"cd falsify_probe && {RUN} test_add_probe.py",
    "a lead, through the self-check": f"{SC} {LEAD}",
    "a lead, through the self-check, with a name filter":
        f"{SC} {LEAD} -k test_lead",
    "the run's own diff": "git diff HEAD~1..HEAD --stat",
    "reads": "cat calc.py | head -3; grep -n add calc.py",
}


def _run_sample(leerie, monkeypatch, tmp_path, commands: dict[str, str]):
    """The real `_falsify_items` on a regression item with one shown
    held-out set; the sample writes its probe, then puts each of `commands`
    (`{SC}` its self-check command) to the hook its settings carry.
    Returns (decisions, notices, the falsifier call)."""
    repo, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, "def add(a, b):\n    return a + b\n")
    sdir = tmp_path / "set-1"
    (sdir / "acc").mkdir(parents=True)
    (sdir / LEAD).write_text("def test_lead():\n    assert True\n")
    st.data["acceptance"] = {"sets": [{
        "index": 1, "valid": True, "dir": str(sdir),
        "defect_files": [LEAD], "control_files": [], "support_files": []}]}
    st.save()
    seen: dict = {}

    def behave(kw, n):
        cwd = Path(kw["cwd"])
        (cwd / PROBE_REL).parent.mkdir(parents=True, exist_ok=True)
        (cwd / PROBE_REL).write_text(PROBE_SRC)
        sc = str(Path(kw["selfcheck_dir"]) / "bin" / "leerie-selfcheck")
        guard = leerie._worker_guard(kw["allowed_tools"], st.repo_root,
                                     st.data, worker=kw["schema_key"],
                                     selfcheck_dir=kw["selfcheck_dir"])
        (hook,) = [c for c in _hook_commands(json.loads(guard["settings"]))
                   if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
        seen["decisions"] = {k: _decide(hook, cwd, c.replace(SC, sc))
                             for k, c in commands.items()}
        seen["notices"] = guard["notices"]
        seen["kw"] = kw
        return _claim(verdict="could_not_demonstrate", probe_path="")

    _falsifier_stub(leerie, monkeypatch, st, behave)
    asyncio.run(leerie._falsify_items(
        st, caps, MODELS, EFFORTS, sha=sha,
        normalized=[leerie._delivery_norm_item(TID)], indices=[0],
        parts_by_idx={}, reading={}, progress={}, persist=None))
    return seen


def test_a_falsifier_cannot_run_the_existing_tests(leerie, tmp_path,
                                                   monkeypatch):
    seen = _run_sample(leerie, monkeypatch, tmp_path, DENIED)
    assert seen["kw"]["schema_key"] == "falsifier"
    for name, decision in seen["decisions"].items():
        assert decision is not None, f"{name}: let through"
        assert decision["permissionDecision"] == "deny", name
        # The reason names the forms the sample may use.
        reason = decision["permissionDecisionReason"]
        assert f"`{RUN} <your probe file>`" in reason, name
        assert "leerie-selfcheck <held-out lead file>`" in reason, name


def test_a_falsifier_runs_its_probe_its_leads_and_reads(leerie, tmp_path,
                                                        monkeypatch):
    seen = _run_sample(leerie, monkeypatch, tmp_path, GRANTED)
    for name, decision in seen["decisions"].items():
        assert decision is None, f"{name}: {decision}"


def test_the_notice_goes_with_the_deny(leerie, tmp_path, monkeypatch):
    """#292: deny alone ended 2/2 workers `blocked`; the same owner sends
    the notice, naming the form the deny reason names."""
    seen = _run_sample(leerie, monkeypatch, tmp_path,
                       {"x": "python3 -m pytest -q"})
    reason = seen["decisions"]["x"]["permissionDecisionReason"]
    assert reason in seen["notices"]
    assert f"`{RUN} <your probe file>`" in reason


def test_no_other_worker_gets_the_falsifiers_shell(leerie, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    for worker in ("conformer", "implementer", "acceptance_writer"):
        guard = leerie._worker_guard(leerie.ACT_TOOLS, repo, {},
                                     worker=worker)
        payload = json.loads(base64.b64decode(
            [c for c in _hook_commands(json.loads(guard["settings"]))
             if str(leerie.FORBIDDEN_COMMAND_HOOK) in c][0].split()[-1]))
        assert "probe_shell" not in payload, worker
        assert not any("YOUR SHELL RUNS YOUR PROBE" in n
                       for n in guard["notices"]), worker


def test_the_falsifiers_argv_carries_the_grant(
        leerie, monkeypatch, tmp_path):
    """Through the real `claude_p`: the hook payload holds the grant built
    from the repository's own scoped command."""
    (tmp_path / "user" / ".leerie").mkdir(parents=True)
    (tmp_path / "user" / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{RUN} {{test_files}}"\n')
    _allowed, settings = _spawn(leerie, monkeypatch, tmp_path,
                                allowed_tools=leerie.ACT_TOOLS,
                                schema_key="falsifier")
    (hook,) = [c for c in _hook_commands(settings)
               if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    payload = json.loads(base64.b64decode(hook.split()[-1]))
    shell = payload["probe_shell"]
    assert shell["runs"] == [{"template": f"{RUN} {{test_files}}",
                              "env": []}]
    assert "leads" not in shell
    assert "find *" not in shell["allow"] and "git diff *" in shell["allow"]


def test_the_self_check_is_granted_only_with_a_command_to_run_it(
        leerie, tmp_path):
    """The self-check runs a lead through the repository's scoped test-file
    command: with none, no run of a lead is granted or announced (#1384)."""
    sc = tmp_path / "sc"
    sc.mkdir()
    (sc / "config.json").write_text(json.dumps({"run_files": [LEAD]}))
    wrapper = str(sc / "bin" / "leerie-selfcheck")
    bare = tmp_path / "bare"
    bare.mkdir()
    shell = leerie._falsifier_shell_payload(bare, {}, leerie.ACT_TOOLS, sc)
    assert shell["runs"] == []
    assert "leerie-selfcheck" not in leerie._falsifier_shell_notice(shell)
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{RUN} {{test_files}}"\n')
    shell = leerie._falsifier_shell_payload(repo, {}, leerie.ACT_TOOLS, sc)
    assert shell["runs"] == [
        {"template": f"{RUN} {{test_files}}", "env": []},
        {"template": f"{wrapper} {{test_files}}", "env": [],
         "files": [LEAD]}]
    assert (f"`{wrapper} <held-out lead file>`"
            in leerie._falsifier_shell_notice(shell))


# A sample's first probe write, as the audited runs typed it (#1389).
HEREDOC_WRITE = (f"mkdir -p falsify_probe && cat > {PROBE_REL} <<'EOF'\n"
                 "def test_add():\n    assert True\nEOF")


def test_a_refused_shell_write_is_told_the_tools_that_write(
        leerie, tmp_path, monkeypatch):
    """#1389: the shell writes no file, and the sample is asked to write a
    probe. The deny reason (the notice itself) names the sample's own tools
    that create and edit files, and those that read them."""
    seen = _run_sample(leerie, monkeypatch, tmp_path, {"w": HEREDOC_WRITE})
    decision = seen["decisions"]["w"]
    assert decision["permissionDecision"] == "deny"
    reason = decision["permissionDecisionReason"]
    assert reason in seen["notices"]
    assert ("Create and edit files (your probe too) with your Write, "
            "Edit tools." in reason)
    assert "Read files with your Read, Grep, Glob tools." in reason


def test_the_notice_names_the_tools_the_grant_holds(leerie, tmp_path):
    """The tools named are the grant's own, never a fixed list: a grant of
    Write without Edit or Glob names Write and Read, Grep alone."""
    repo = tmp_path / "r"
    repo.mkdir()
    guard = leerie._worker_guard("Read,Grep,Bash,Write", repo, {},
                                 worker="falsifier")
    (notice,) = [n for n in guard["notices"]
                 if "YOUR SHELL RUNS YOUR PROBE" in n]
    assert notice.endswith(
        "Read files with your Read, Grep tools. Create and edit files (your "
        "probe too) with your Write tool.")
    assert "Edit" not in notice and "Glob" not in notice
