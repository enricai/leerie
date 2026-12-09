"""A repository command's result on a commit is one record, whoever ran it
(DESIGN §8 *A command's result on a commit is one record, whoever ran it*,
#975).

Measured on 0.113.185: the last wave's validation subtask settled `lint:fix`,
`tsc --noEmit` and `build` green on its commit by execution; twenty minutes
later the delivery gate ran all three again on the same commit, plus a
prerequisite, for required items whose whole content was "this command
passes" — settle-exec neither read the commit's record nor wrote to it, and
an item command no merge check runs was kept only in the item's memo.

Driven for real on the #678 harness (`tests/test_axis_ci_env.py`): a real git
repository, real child processes, the real discovery, base-health baseline,
CI-parity baseline, settle and item command. Only the worker (`claude_p`),
the broker (`_cgroup_create` → None) and the resolved commands (`resolve_blt`)
are stubbed.
"""
from __future__ import annotations

import subprocess

from tests.conftest import _run
from tests.test_axis_ci_env import (  # noqa: F401  (`env` is a fixture)
    BUILD_CMD,
    _phase4,
    env,
)

SHOW = "print('shown')\n"
FAIL = "import sys; sys.exit(3)\n"
# Rewrites itself, a tracked file, and exits 0.
REWRITE = "open(__file__, 'a').write('# fixed\\n')\n"


def _commit(env, name, text):  # noqa: F811
    stg = env["staging"]
    (stg / name).write_text(text)
    subprocess.run(["git", "add", name], cwd=stg, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", name], cwd=stg, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=stg, check=True,
                          capture_output=True, text=True).stdout.strip()


def _settle(env, argvs):  # noqa: F811
    lr, st = env["leerie"], env["st"]
    sub = {"id": "s1", "verify": [{"criterion": f"c{i}", "argv": a}
                                  for i, a in enumerate(argvs)]}
    return _run(lr._settle_by_execution(sub, str(env["staging"]), st,
                                        env["caps"], sid="s1"))


def _spy_runs(env, monkeypatch):  # noqa: F811
    """Every `_run_contained` label, so a test sees which commands ran."""
    lr = env["leerie"]
    real = lr._run_contained
    labels: list[str] = []

    async def spy(argv, **kw):
        labels.append(str(kw.get("label") or ""))
        return await real(argv, **kw)
    monkeypatch.setattr(lr, "_run_contained", spy)
    return labels


def _results(env, sha):  # noqa: F811
    return env["leerie"]._ci_recorded_results(env["st"], sha)


def test_a_settles_pass_is_read_by_the_item_commands_on_its_commit(
        env, monkeypatch):  # noqa: F811
    # The #975 shape: settle-exec passes a merge check's argv and a command
    # no check runs; the item commands on the same commit read both.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "show.py", SHOW)
    rec = _settle(env, [BUILD_CMD.split(), ["python3", "show.py"]])
    assert rec["verdict"] == "pass"
    assert [(c["rc"], c["attempts"]) for c in rec["commands"]] == [(0, 1),
                                                                    (0, 1)]
    show_key = lr._command_record_id(st, ["python3", "show.py"], {})
    got = _results(env, head)
    assert got["build"]["by"] == "settle-exec s1"
    assert (got["build"]["rc"], got["build"]["passed"]) == (0, True)
    assert got[show_key]["by"] == "settle-exec s1"

    async def no_run(*a, **k):
        raise AssertionError("the item command ran again on its commit")
    monkeypatch.setattr(lr, "_passing_command_run", no_run)
    for command in (BUILD_CMD, "python3 show.py"):
        v = _run(lr._passing_command_verdict(st, env["caps"], head, command))
        assert (v["met"], v["rc"], v["source"]) == (True, 0, "ci_parity")


def test_an_item_commands_run_is_read_by_a_settle_on_its_commit(
        env, monkeypatch):  # noqa: F811
    # The converse order: the item commands ran first; the settle runs
    # neither again.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "show.py", SHOW)
    for command in (BUILD_CMD, "python3 show.py"):
        v = _run(lr._passing_command_verdict(st, env["caps"], head, command))
        assert (v["met"], v["source"]) == (True, "run")
    labels = _spy_runs(env, monkeypatch)
    rec = _settle(env, [BUILD_CMD.split(), ["python3", "show.py"]])
    assert rec["verdict"] == "pass"
    assert [(c["rc"], c["attempts"], c.get("read_from"))
            for c in rec["commands"]] == [(0, 0, "item-commands"),
                                          (0, 0, "item-commands")]
    assert not [x for x in labels if x.startswith("settle-exec")]


def test_a_settle_that_failed_keeps_nothing_and_the_item_still_runs(
        env, monkeypatch):  # noqa: F811
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "fail.py", FAIL)
    rec = _settle(env, [BUILD_CMD.split(), ["python3", "fail.py"]])
    assert rec["verdict"] == "fail"
    got = _results(env, head)
    assert "build" not in got
    assert lr._command_record_id(st, ["python3", "fail.py"], {}) not in got
    v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                         "python3 fail.py"))
    assert (v["met"], v["rc"], v["source"]) == (False, 3, "run")


def test_a_kept_pass_that_rewrote_tracked_files_is_run_by_the_settle(
        env, monkeypatch):  # noqa: F811
    # `lint:fix`'s shape: exit 0, but it rewrites a tracked file. The item's
    # run keeps it green and dirty; a settle's pass needs the tracked tree
    # unchanged, so it runs the command itself and fails on what it changed.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "fix.py", REWRITE)
    v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                         "python3 fix.py"))
    assert (v["met"], v["source"]) == (True, "run")
    key = lr._command_record_id(st, ["python3", "fix.py"], {})
    got = _results(env, head)[key]
    assert (got["passed"], got["dirty"], got["by"]) == (True, True,
                                                         "item-commands")
    labels = _spy_runs(env, monkeypatch)
    rec = _settle(env, [["python3", "fix.py"]])
    assert rec["verdict"] == "fail"
    assert rec["commands"][0]["attempts"] == 1
    assert "read_from" not in rec["commands"][0]
    assert rec["why"].startswith("the commands changed tracked files")
    assert [x for x in labels if x.startswith("settle-exec")]


def test_the_key_carries_the_check_or_the_argv_and_its_environment(env):  # noqa: F811
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    argv = BUILD_CMD.split()
    # In the check's environment it is the check; in another, it is not.
    assert lr._command_record_id(st, argv, {"APP_MODE": "ci-config"}) == "build"
    other = lr._command_record_id(st, argv, {})
    assert other.startswith("command:") and other != "build"
    assert (lr._command_record_id(st, ["python3", "x.py"], {"A": "1"})
            != lr._command_record_id(st, ["python3", "x.py"], {}))


def test_a_shell_string_is_its_words_only_when_the_shell_adds_nothing(env):  # noqa: F811
    lr = env["leerie"]
    assert lr._shell_free_words("pnpm run lint:fix") == ["pnpm", "run",
                                                         "lint:fix"]
    for command in ("FOO=1 make", "make && make test", "echo $HOME",
                    "ls *.py", 'npm test -- --grep "a b"', "a  b", ""):
        assert lr._shell_free_words(command) is None, command
