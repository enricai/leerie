"""DESIGN §9 *A CI runner's places are the tree's own* (#1352): a CI step's
runner variables are supplied by what they mean, so a check whose setup uses
its runner's scratch directory and env file is measured on its merits; a
variable nothing sets gives no verdict, never red; and the runner's scratch
is kept only with its measurement directory, so a kept tree's reuse at one
commit stays green.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import _run, run_git_out
from tests.test_axis_ci_env import WORKFLOW as BASE_WORKFLOW
from tests.test_axis_ci_env import CHECKS, _check, _phase4, env  # noqa: F401
from tests.test_view_moves import _commit, _measure
from tests.test_view_moves import env as vm_env  # noqa: F401

BASH = ["bash", "-e", "{0}"]


GEN_CMD = ('python3 gen.py "$RUNNER_TEMP/gen"\n'
           'echo "GEN_DIR=$RUNNER_TEMP/gen" >> "$GITHUB_ENV"')
CHECK_CMD = 'python3 check_gen.py "$GEN_DIR"'
WORKFLOW = BASE_WORKFLOW + """\
      - run: |
          python3 gen.py "$RUNNER_TEMP/gen"
          echo "GEN_DIR=$RUNNER_TEMP/gen" >> "$GITHUB_ENV"
      - run: python3 check_gen.py "$GEN_DIR"
      - run: python3 check_ci.py "$CI"
      - run: python3 check_gen.py "$GITHUB_SHA"
"""
# Writes its fixture where it is told, outside the checkout.
GEN = """\
import os, sys
d = sys.argv[1]
assert d.startswith("/") and len(d) > 4, d
os.makedirs(d, exist_ok=True)
open(os.path.join(d, "fixture"), "w").write("a\\n")
"""
# Green when the fixture the earlier step made matches the code's own value:
# so it is a check on the code's merits.
CHECK_GEN = """\
import os, sys
d = sys.argv[1] if len(sys.argv) > 1 else ""
fx = os.path.join(d, "fixture")
if not d or not os.path.exists(fx):
    print("no fixture at %r" % d); sys.exit(1)
ok = open(fx).read() == open("src/value.txt").read()
print("fixture matches" if ok else "fixture differs"); sys.exit(0 if ok else 1)
"""
CHECK_CI = "import sys; sys.exit(0 if sys.argv[1:] == [''] else 1)\n"


def _pre(command, argv, inputs):
    return {"command": command, "argv": argv, "shell": list(BASH),
            "cwd": ".", "root": "none", "rootless_argv": [],
            "leaves": ["tool_store"], "uses_database": False,
            "runner_inputs": [{"name": n, "meaning": m} for n, m in inputs]}


def _gen_check(cid="gen", command=CHECK_CMD, pre_command=GEN_CMD,
               pre_inputs=(("RUNNER_TEMP", "temp_dir"),
                           ("GITHUB_ENV", "env_file")),
               inputs=()):
    c = _check(cid, ["python3", "check_gen.py", "$GEN_DIR"], "lint", env=())
    c.update({"command": command, "shell": list(BASH),
              "runner_inputs": [{"name": n, "meaning": m}
                                for n, m in inputs],
              "prerequisites": [_pre(pre_command,
                                     ["python3", "gen.py",
                                      "$RUNNER_TEMP/gen"], pre_inputs)]})
    return c


def _setup(env, *checks):  # noqa: F811
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (staging / "src").mkdir(exist_ok=True)
    (staging / "src" / "value.txt").write_text("a\n")
    (staging / "gen.py").write_text(GEN)
    (staging / "check_gen.py").write_text(CHECK_GEN)
    (staging / "check_ci.py").write_text(CHECK_CI)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "runner places")
    env["checks"][:] = [dict(c) for c in CHECKS] + list(checks)
    _phase4(env)
    return {r["id"]: r for r in env["st"].data["ci_parity"]["checks"]}


def _final(env):  # noqa: F811
    _run(env["leerie"]._run_ci_parity_final(env["run_dir"], env["st"],
                                            env["caps"]))
    return env["st"].data["ci_parity"]["final"]


# ---- the issue's scenario: measured on its merits ---------------------------

def test_a_step_using_runner_temp_is_green_at_the_base_and_gates(env):  # noqa: F811
    rec = _setup(env, _gen_check())["gen"]
    assert rec["selected"] is True, rec
    assert rec["base"]["rc"] == 0, rec
    assert rec.get("gate") == "plain", rec


def test_a_final_that_breaks_the_code_is_unmet(env):  # noqa: F811
    _setup(env, _gen_check())
    (env["staging"] / "src" / "value.txt").write_text("b\n")
    run_git_out(env["staging"], "commit", "-qam", "break it")
    final = _final(env)
    unmet = {u["id"]: u for u in final.get("unmet") or []}
    assert unmet["gen"]["why"] == "red", final
    assert final["results"]["gen"]["rc"] == 1, final


def test_a_final_that_keeps_the_code_is_met(env):  # noqa: F811
    _setup(env, _gen_check())
    (env["staging"] / "other.txt").write_text("x\n")
    run_git_out(env["staging"], "add", "-A")
    run_git_out(env["staging"], "commit", "-qm", "unrelated")
    final = _final(env)
    assert not final.get("unmet"), final
    assert final["results"]["gen"]["rc"] == 0, final


# ---- no verdict on a variable nothing sets ----------------------------------

def test_a_dropped_handoff_line_gives_no_verdict_never_red(env):  # noqa: F811
    """The worker kept only the generator's line, not the env-file line:
    `$GEN_DIR` is set by nothing here. The check is not run — unmeasured at
    the base, never `red_at_baseline`."""
    c = _gen_check(pre_command='python3 gen.py "$RUNNER_TEMP/gen"',
                   pre_inputs=(("RUNNER_TEMP", "temp_dir"),))
    rec = _setup(env, c)["gen"]
    assert rec["selected"] is True, rec
    assert rec.get("reason") == "unmeasured_at_baseline", rec
    assert rec.get("gate") is None, rec


def test_an_identity_flag_stays_unset_and_the_step_runs(env):  # noqa: F811
    c = _check("ci", ["python3", "check_ci.py", "$CI"], "lint", env=())
    c.update({"command": 'python3 check_ci.py "$CI"', "shell": list(BASH),
              "runner_inputs": [{"name": "CI", "meaning": "identity_flag"}]})
    rec = _setup(env, c)["ci"]
    assert rec["base"]["rc"] == 0, rec
    assert rec.get("gate") == "plain", rec


def test_leeries_own_identity_flag_stays_unset(env, monkeypatch):  # noqa: F811
    """#1366: leerie itself running where `CI` is set (a CI service exports
    `CI=true`) must not hand it to the check: the step sees it unset, so its
    verdict is the code's, not where leerie runs."""
    monkeypatch.setenv("CI", "true")
    c = _check("ci", ["python3", "check_ci.py", "$CI"], "lint", env=())
    c.update({"command": 'python3 check_ci.py "$CI"', "shell": list(BASH),
              "runner_inputs": [{"name": "CI", "meaning": "identity_flag"}]})
    rec = _setup(env, c)["ci"]
    assert rec["base"]["rc"] == 0, rec
    assert rec.get("gate") == "plain", rec


def test_another_runner_fact_is_never_run(env):  # noqa: F811
    c = _check("sha", ["python3", "check_gen.py", "$GITHUB_SHA"], "lint",
               env=())
    c.update({"command": 'python3 check_gen.py "$GITHUB_SHA"',
              "shell": list(BASH),
              "runner_inputs": [{"name": "GITHUB_SHA", "meaning": "other"}]})
    rec = _setup(env, c)["sha"]
    assert rec["selected"] is False and rec["reason"] == "needs_ci_runner"
    assert "base" not in rec, rec


def test_an_invented_runner_input_is_a_provenance_problem(leerie, tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    c = _gen_check(inputs=(("RUNNER_TOOL_CACHE", "temp_dir"),))
    assert ("runner input 'RUNNER_TOOL_CACHE' is not read by its command"
            in leerie._ci_check_problems(c, tmp_path))


def test_the_guard_reads_shell_text_mechanically(leerie):
    own = frozenset({"PWD"})
    assert leerie._ci_unset_reads('echo "$A" ${B:-x} $PWD', {}, own) == ["A"]
    # `${X?}` aborts when X is unset: it reads it, so it is no default.
    assert leerie._ci_unset_reads('echo "${X:?no X}" ${Y?} ${Z=1}', {},
                                  own) == ["X", "Y"]
    assert leerie._ci_unset_reads("X=1; echo $X '$Y' \\$Z", {}, own) == []
    assert leerie._ci_unset_reads("for f in a; do echo $f; done", {},
                                  own) == []
    assert leerie._ci_unset_reads('echo "$HOME"', {"HOME": "/h"}, own) == []


def test_an_env_file_is_read_in_its_documented_form(leerie):
    got = leerie._ci_env_file_vars("A=1\nB<<EOF\nx\ny\nEOF\nC=a=b\n")
    assert got == {"A": "1", "B": "x\ny", "C": "a=b"}


# ---- kept tree: scratch is kept only with its directory ----------------------

@pytest.mark.real_planning_worktree
def test_a_same_commit_reuse_of_a_kept_tree_stays_green(leerie, vm_env):  # noqa: F811
    """Two uses of a kept tree at one commit: the second is a new
    measurement directory, so its runner scratch is empty; the prerequisite
    that filled it runs again there, and the check stays green."""
    st, staging, caps, _count = vm_env
    _commit(leerie, staging, {"src/a.txt": "2"})
    rec = {"id": "scratch", "kind": "lint", "cwd": ".", "env": [],
           "argv": ["test", "-f", "$RUNNER_TEMP/x/f"],
           "command": 'test -f "$RUNNER_TEMP/x/f"', "shell": list(BASH),
           "runner_inputs": [{"name": "RUNNER_TEMP", "meaning": "temp_dir"}],
           "prerequisites": [_pre('mkdir -p "$RUNNER_TEMP/x" && '
                                  'echo ok > "$RUNNER_TEMP/x/f"',
                                  ["mkdir", "-p", "$RUNNER_TEMP/x"],
                                  [("RUNNER_TEMP", "temp_dir")])]}
    rcs = []
    for use in range(2):
        v = _measure(leerie, st, staging, caps)
        asyncio.run(leerie._ci_prepare(v, [rec], st, caps, "base"))
        out = asyncio.run(leerie._ci_run(rec["argv"], tree=v, rec=rec, st=st,
                                         caps=caps, label=f"scratch-{use}"))
        rcs.append(out["rc"])
    assert rcs == [0, 0], rcs
