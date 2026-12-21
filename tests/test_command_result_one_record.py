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

import asyncio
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
# Fails on its first run, passes on every later one (an untracked marker in
# its own tree, which the settle's put-back removes only after its reruns).
FLAKY = ("import os, sys; n = os.path.exists('.flaky'); "
         "open('.flaky', 'w').write('x'); sys.exit(0 if n else 3)\n")
# A failing command's runs in one settle: its first and `confirm_pairs`
# (3) B* reruns.
RUNS = 4



def _quoting(command: str) -> dict:
    """A required item whose whole content quotes `command` succeeding."""
    return {"item": f"`{command}` succeeds",
            "passing_command": [{"command": command}]}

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
    """The record of the tree `sha` names (DESIGN §8 *One record per check
    and tree*)."""
    tree = subprocess.run(["git", "rev-parse", f"{sha}^{{tree}}"],
                          cwd=env["staging"], check=True, capture_output=True,
                          text=True).stdout.strip()
    return env["leerie"]._ci_recorded_results(env["st"], tree)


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
        v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                             _quoting(command)))
        assert (v["met"], v["runs"][0]["rc"], v["runs"][0]["source"]) == (True, 0, "ci_parity")


def test_an_item_commands_run_is_read_by_a_settle_on_its_commit(
        env, monkeypatch):  # noqa: F811
    # The converse order: the item commands ran first; the settle runs
    # neither again.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "show.py", SHOW)
    for command in (BUILD_CMD, "python3 show.py"):
        v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                             _quoting(command)))
        assert (v["met"], v["runs"][0]["source"]) == (True, "run")
    labels = _spy_runs(env, monkeypatch)
    rec = _settle(env, [BUILD_CMD.split(), ["python3", "show.py"]])
    assert rec["verdict"] == "pass"
    assert [(c["rc"], c["attempts"], c.get("read_from"))
            for c in rec["commands"]] == [(0, 0, "item-commands"),
                                          (0, 0, "item-commands")]
    assert not [x for x in labels if x.startswith("settle-exec")]


def test_a_failed_settle_keeps_its_green_and_its_confirmed_red(
        env, monkeypatch):  # noqa: F811
    # Each command's result is kept on its own (#1132): the green `build`
    # it ran first, clean, and the failing command's red, which B*
    # confirmed on every rerun; the item commands read both instead of
    # running them.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "fail.py", FAIL)
    rec = _settle(env, [BUILD_CMD.split(), ["python3", "fail.py"]])
    assert rec["verdict"] == "fail"
    assert (rec["commands"][1]["rc"], rec["commands"][1]["attempts"]) == (
        3, RUNS)
    got = _results(env, head)
    assert (got["build"]["rc"], got["build"]["passed"],
            got["build"]["by"]) == (0, True, "settle-exec s1")
    red = got[lr._command_record_id(st, ["python3", "fail.py"], {})]
    assert (red["rc"], red["passed"], red["confirmed_red"], red["dirty"],
            red["by"]) == (3, False, RUNS, False, "settle-exec s1")

    async def no_run(*a, **k):
        raise AssertionError("the item command ran again on its commit")
    monkeypatch.setattr(lr, "_passing_command_run", no_run)
    v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                         _quoting("python3 fail.py")))
    assert (v["met"], v["runs"][0]["rc"], v["runs"][0]["source"]) == (False, 3, "ci_parity")
    v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                         _quoting(BUILD_CMD)))
    assert (v["met"], v["runs"][0]["rc"], v["runs"][0]["source"]) == (True, 0, "ci_parity")


def _settle_runs(labels):
    return [x for x in labels if x.startswith("settle-exec")]


def test_a_confirmed_red_is_read_by_every_later_settle_on_its_commit(
        env, monkeypatch):  # noqa: F811
    # #1132: a re-drive settle, or a sibling sharing the verify command,
    # settles on the same commit; the red its B* already confirmed there is
    # read, with no first run and no reruns.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "fail.py", FAIL)
    labels = _spy_runs(env, monkeypatch)
    first = _settle(env, [["python3", "fail.py"]])
    assert first["verdict"] == "fail"
    assert len(_settle_runs(labels)) == RUNS
    sub = {"id": "s2", "verify": [{"criterion": "c",
                                   "argv": ["python3", "fail.py"]}]}
    again = _run(lr._settle_by_execution(sub, str(env["staging"]), st,
                                         env["caps"], sid="s2"))
    assert len(_settle_runs(labels)) == RUNS
    assert again["verdict"] == "fail"
    c = again["commands"][0]
    assert (c["rc"], c["attempts"], c["read_from"], c["confirmed_red"]) == (
        3, 0, "settle-exec s1", RUNS)
    assert again["why"] == (f"`python3 fail.py` exited 3 on {RUNS} run(s) "
                            f"on {head[:12]} (settle-exec s1)")


def test_concurrent_settles_of_one_command_on_one_commit_measure_it_once(
        env, monkeypatch):  # noqa: F811
    # #1132's first pair: two split subtasks settled the same verify command
    # on the same commit 9 s apart, and each ran it and its reruns.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    _commit(env, "fail.py", FAIL)
    labels = _spy_runs(env, monkeypatch)
    subs = [{"id": s, "verify": [{"criterion": "c",
                                  "argv": ["python3", "fail.py"]}]}
            for s in ("a", "b")]

    async def both():
        return await asyncio.gather(*[
            lr._settle_by_execution(s, str(env["staging"]), st, env["caps"],
                                    sid=s["id"]) for s in subs])
    recs = _run(both())
    assert [r["verdict"] for r in recs] == ["fail", "fail"]
    assert len(_settle_runs(labels)) == RUNS
    assert sorted(r["commands"][0]["attempts"] for r in recs) == [0, RUNS]


def test_concurrent_settles_of_a_passing_command_run_it_once(
        env, monkeypatch):  # noqa: F811
    # The green half of #1132's pair: the first settle keeps its green
    # inside the lock, so the one that waited reads it.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    _commit(env, "show.py", SHOW)
    labels = _spy_runs(env, monkeypatch)
    subs = [{"id": s, "verify": [{"criterion": "c",
                                  "argv": ["python3", "show.py"]}]}
            for s in ("a", "b")]

    async def both():
        return await asyncio.gather(*[
            lr._settle_by_execution(s, str(env["staging"]), st, env["caps"],
                                    sid=s["id"]) for s in subs])
    recs = _run(both())
    assert [r["verdict"] for r in recs] == ["pass", "pass"]
    assert len(_settle_runs(labels)) == 1
    assert sorted(r["commands"][0]["attempts"] for r in recs) == [0, 1]


def test_a_red_a_rerun_passed_is_not_kept(env, monkeypatch):  # noqa: F811
    # B* did not confirm it (a rerun passed, `resource_affected`): no result
    # of the command on the commit, so the next settle measures it again.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "flaky.py", FLAKY)
    rec = _settle(env, [["python3", "flaky.py"]])
    assert rec["verdict"] == "pass"
    assert rec["commands"][0]["resource_affected"] is True
    assert lr._command_record_id(st, ["python3", "flaky.py"], {}) not in (
        _results(env, head))


def test_a_kept_pass_that_rewrote_tracked_files_is_run_by_the_settle(
        env, monkeypatch):  # noqa: F811
    # `lint:fix`'s shape: exit 0, but it rewrites a tracked file. The item's
    # run keeps it green and dirty; a settle's pass needs the tracked tree
    # unchanged, so it runs the command itself and fails on what it changed.
    lr, st = env["leerie"], env["st"]
    _phase4(env)
    head = _commit(env, "fix.py", REWRITE)
    v = _run(lr._passing_command_verdict(st, env["caps"], head,
                                         _quoting("python3 fix.py")))
    assert (v["met"], v["runs"][0]["source"]) == (True, "run")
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
