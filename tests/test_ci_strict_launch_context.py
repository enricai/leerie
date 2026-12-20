"""A strict form runs where its plain check runs (DESIGN §9 *A strict form
runs where its plain check runs*, #931).

On a real run the lint step `<pm> run lint` (whose manifest script is
`<linter> check src`) passed on every tree, while its strict form
`<linter> check src --error-on-warnings` — the tool called bare, as the
prompt told the worker — exited 127 on all four trees: only the package
manager's script runner puts a package-local tool on PATH. #815 made that
no verdict, so the strict form dropped at the baseline on every run, without
a word in the PR, and a warning the run added was never measured.

Driven on the real path with `tests/test_ci_parity.py`'s fixture (real git,
real child processes; only the worker `claude_p`, the broker and the
host-pressure gate stubbed). The repository's runner `./run lint` puts its
own `bin/` on PATH and runs `mylint src`; bare `mylint` is not on PATH.
"""
from __future__ import annotations

import json
import os

import pytest

from tests.test_ci_parity import (  # noqa: F401
    _baseline, _check, _commit, _final, _git, env)

RUN = ('#!/bin/sh\nPATH="$PWD/bin:$PATH"\nexport PATH\ntask="$1"; shift\n'
       'case "$task" in lint) exec mylint src "$@";; esac\nexit 2\n')
MYLINT = '#!/bin/sh\nexec python3 lint.py "$@"\n'
BARE = ["mylint", "src", "--strict"]
VIA_RUNNER = ["./run", "lint", "--strict"]
NOT_FOUND = "exit 127: the command could not be found or run"


def _runner_repo(env) -> None:
    """A repository whose lint tool only its own runner puts on PATH."""
    s = env["staging"]
    (s / "run").write_text(RUN)
    os.chmod(s / "run", 0o755)
    (s / "bin").mkdir()
    (s / "bin" / "mylint").write_text(MYLINT)
    os.chmod(s / "bin" / "mylint", 0o755)
    (s / "package.json").write_text('{"scripts": {"lint": "mylint src"}}\n')
    wf = s / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + "      - run: ./run lint\n")
    _git(s, "add", "-A")
    _git(s, "commit", "-qm", "runner")


def _worker(leerie, env, monkeypatch, respelled: list[str]) -> list[dict]:
    """Discovery types lint with the bare strict form; the respelling call
    answers `respelled`. Returns every call's kwargs."""
    calls: list[dict] = []
    env["checks"][:] = [_check("lint", ["./run", "lint"], strict=BARE)]

    async def fake_claude_p(**kw):
        calls.append(kw)
        if kw["sid"].startswith("ci-reading"):
            # Its red run says nothing was left out: a whole reading.
            return {"omitted_line": "", "strict_argv": []}
        if kw["sid"].startswith("ci-checks-strict"):
            return {"checks": [_check("lint", ["./run", "lint"],
                                      strict=respelled)], "excluded": []}
        return {"checks": env["checks"], "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return calls


def test_a_strict_form_that_cannot_launch_is_respelled_and_measures(
        leerie, env, monkeypatch):
    _runner_repo(env)
    calls = _worker(leerie, env, monkeypatch, VIA_RUNNER)
    rec = _baseline(env)["lint"]
    # The bare form really ran and really could not launch; the worker was
    # asked once more, with the failure, the plain argv and the form.
    assert rec["base"]["strict_first"] == {
        "argv": BARE, "rc": 127, "why": NOT_FOUND}
    # The respelled form runs red, so `ci_reading` reads it once (DESIGN §9
    # *A check's diagnostics are compared only from a whole reading*).
    assert [c["sid"] for c in calls] == [
        "ci-checks", "ci-checks-strict-lint", "ci-reading-lint"]
    ask = calls[1]["user_prompt"]
    assert NOT_FOUND in ask
    sent = json.loads(ask.split("The check:\n", 1)[1].split("\n\n", 1)[0])
    assert (sent["id"], sent["argv"], sent["cwd"]) == (
        "lint", ["./run", "lint"], ".")
    assert "Its strict form: " + json.dumps(BARE) + "\n" in ask
    assert calls[1]["schema_key"] == "ci_checks"
    # Its answer's toolchain is not read: the respelling fetches no list.
    assert "its `toolchain` `[]`" in ask
    # The respelling launched and measured: a real diagnostic exit, the
    # base's warning recorded, a per-diagnostic ratchet — not dropped.
    assert rec["strict_argv"] == VIA_RUNNER
    assert rec["base"]["strict_rc"] == 1
    assert "strict_unmeasured" not in rec["base"]
    assert rec["ratchet"] == "diagnostic"
    assert rec["base"]["diagnostics"] == {
        "src/old.txt\tlint/style WARN legacy": 1}
    assert rec["gate"] == "plain"
    assert leerie._ci_strict_dropped_lines(env["st"].data) == []
    # A warning the run's own change adds is caught on the final tree.
    _commit(env, {"src/a.txt": "fine\nWARN fresh\n"})
    unmet = _final(env)
    assert [(u["id"], u["why"], u["argv"], u["diagnostics"])
            for u in unmet] == [
        ("lint", "new_diagnostics", VIA_RUNNER,
         ["src/a.txt\tlint/style WARN fresh"])]


def test_a_respelling_that_cannot_launch_either_drops_and_is_listed(
        leerie, env, monkeypatch):
    _runner_repo(env)
    # Every word traced, so the second form passes provenance and runs.
    wf = env["staging"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + "      - run: other-mylint src\n")
    _git(env["staging"], "commit", "-qam", "trace")
    second = ["other-mylint", "src", "--strict"]
    calls = _worker(leerie, env, monkeypatch, second)
    rec = _baseline(env)["lint"]
    assert len(calls) == 2
    assert rec["strict_argv"] == second
    assert rec["base"]["strict_rc"] == 127
    assert rec["base"]["strict_unmeasured"] == NOT_FOUND
    assert "ratchet" not in rec and rec["gate"] == "plain"
    line = ("- [ ] `lint`: its warnings-as-errors form gave no measurement "
            f"at the baseline ({NOT_FOUND}), so the check gated on its "
            "plain command only and whether the run added a warning is "
            "unknown; tried `mylint src --strict`, `other-mylint src "
            "--strict`")
    assert leerie._ci_strict_dropped_lines(env["st"].data) == [line]
    groups = leerie._pr_not_verified(env["st"].data, lambda _sid: True)
    assert line in groups["Regression checks the run could not settle"]


def test_a_respelling_that_fails_provenance_is_never_run(
        leerie, env, monkeypatch):
    _runner_repo(env)
    calls = _worker(leerie, env, monkeypatch,
                    ["./run", "untraced-task", "--strict"])
    rec = _baseline(env)["lint"]
    assert len(calls) == 2
    assert rec["base"]["strict_respell_problems"] == [
        "strict token 'untraced-task' appears in neither the CI file nor a "
        "manifest"]
    # Not run: the strict run judged is the bare one, kept as typed.
    assert rec["strict_argv"] == BARE
    assert rec["base"]["strict_rc"] == 127
    assert rec["base"]["strict_unmeasured"] == NOT_FOUND
    assert not (env["run_dir"] / "logs" / "ci"
                / "base-lint-strict-2.log").exists()
    [line] = leerie._ci_strict_dropped_lines(env["st"].data)
    assert line.endswith(
        "tried `mylint src --strict`; no launchable respelling (strict token "
        "'untraced-task' appears in neither the CI file nor a manifest)")


def test_the_same_form_again_is_refused(leerie, env, monkeypatch):
    _runner_repo(env)
    _worker(leerie, env, monkeypatch, BARE)
    rec = _baseline(env)["lint"]
    assert rec["base"]["strict_respell_problems"] == [
        "the same strict form again"]
    assert rec["base"]["strict_unmeasured"] == NOT_FOUND


def test_a_check_that_gates_on_nothing_is_not_listed(leerie, env,
                                                     monkeypatch):
    """Red at the baseline, the check stays selected but gates on nothing:
    its dropped strict form is no "gated on its plain command" gap."""
    _runner_repo(env)
    _commit(env, {"src/broken.txt": "ERROR here\n"})
    _worker(leerie, env, monkeypatch, BARE)
    rec = _baseline(env)["lint"]
    assert rec["base"]["rc"] == 1
    assert rec["selected"] is True and rec["reason"] == "red_at_baseline"
    assert "gate" not in rec
    assert rec["base"]["strict_unmeasured"] == NOT_FOUND
    assert leerie._ci_strict_dropped_lines(env["st"].data) == []


@pytest.mark.parametrize("run,launched", [
    ({"rc": 127}, False),
    ({"rc": 126}, False),
    ({"rc": None, "error": "FileNotFoundError: x"}, False),
    ({"rc": None, "timed_out": True}, True),
    ({"rc": 137}, True),
    ({"rc": 1}, True),
    ({"rc": 0}, True),
    ({"rc": None, "skipped": "db_reset"}, True),
])
def test_what_could_not_launch(leerie, run, launched):
    assert leerie._ci_run_could_not_launch(run) is (not launched)
