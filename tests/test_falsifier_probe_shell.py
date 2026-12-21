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
LEAD = ".leerie-falsifier/acceptance/set0/test_lead.py"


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
}
GRANTED = {
    "the probe": f"{RUN} {PROBE_REL}",
    "the probe, options and a case": f"{RUN} -x {PROBE_REL}::test_add_returns_the_sum",
    "the probe from its directory": f"cd falsify_probe && {RUN} test_add_probe.py",
    "a lead": f"{RUN} {LEAD}",
    "the run's own diff": "git diff HEAD~1..HEAD --stat",
    "reads": "cat calc.py | head -3; grep -n add calc.py",
}


def _run_sample(leerie, monkeypatch, tmp_path, commands: dict[str, str]):
    """The real `_falsify_items` on a regression item; the sample writes its
    probe and a lead copy, then puts each of `commands` to the hook its
    settings carry. Returns (decisions, notices, the falsifier call)."""
    repo, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, "def add(a, b):\n    return a + b\n")
    seen: dict = {}

    def behave(kw, n):
        cwd = Path(kw["cwd"])
        (cwd / PROBE_REL).parent.mkdir(parents=True, exist_ok=True)
        (cwd / PROBE_REL).write_text(PROBE_SRC)
        (cwd / LEAD).parent.mkdir(parents=True, exist_ok=True)
        (cwd / LEAD).write_text("def test_lead():\n    assert True\n")
        guard = leerie._worker_guard(kw["allowed_tools"], st.repo_root,
                                     st.data, worker=kw["schema_key"])
        (hook,) = [c for c in _hook_commands(json.loads(guard["settings"]))
                   if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
        seen["decisions"] = {k: _decide(hook, cwd, c)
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
        # The reason names the form the sample may use.
        assert (f"`{RUN} <your probe file>`"
                in decision["permissionDecisionReason"]), name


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
    assert shell["leads"] == ".leerie-falsifier"
    assert "find *" not in shell["allow"] and "git diff *" in shell["allow"]
