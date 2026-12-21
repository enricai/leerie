"""An axis whose command is a gate's command is that check, in the same record
(DESIGN §8, and §9 *An axis command runs in the environment its merge check
declares* as amended for #870).

A finished run's build axis was `env DATABASE_URL=… pnpm run build`; its merge
check `pnpm run build` with those variables and `NODE_ENV=production`. The axis
matched no check (its words began with `env`), so it ran without a variable
the CI sets; and the axis and the check each measured the build on the base, a
round's commit and the shipped commit, ~25 min of repeats.

Driven for real on `tests/test_axis_ci_env.py`'s harness: a git repository,
real child processes; only the worker (`claude_p`), the broker
(`_cgroup_create` → None) and the resolved commands (`resolve_blt`) are
stubbed. Runs are counted by wrapping — never replacing — `_run_contained`,
the process boundary every confined command crosses.
"""
from __future__ import annotations

import inspect
import os

import pytest

from tests.conftest import _run, pool_trees_at, run_git_out
from tests.test_axis_ci_env import (  # noqa: F401  (fixture)
    BUILD_CMD, TEST_CMD, WORKFLOW, _check, _phase4, env)

INLINE_SAME = "env APP_MODE=ci-config python3 build.py"


def _blt(leerie, monkeypatch, build: str) -> None:
    monkeypatch.setattr(leerie, "resolve_blt", lambda _r: {
        "build": build, "lint": "", "test": TEST_CMD})


def _count_runs(leerie, monkeypatch) -> list[str]:
    """The label of every confined run whose argv runs `build.py`."""
    seen: list[str] = []
    real = leerie._run_contained

    async def spy(argv, *a, **k):
        if any("build.py" in str(x) for x in argv):
            seen.append(str(k.get("label") or ""))
        return await real(argv, *a, **k)
    monkeypatch.setattr(leerie, "_run_contained", spy)
    return seen


def _commit_work(staging) -> str:
    (staging / "extra.txt").write_text("x\n")
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "work")
    return run_git_out(staging, "rev-parse", "HEAD").strip()


def _tree(staging, sha: str) -> str:
    """The tree commit `sha` names: the key of its record (`_ci_tree`)."""
    return run_git_out(staging, "rev-parse", f"{sha}^{{tree}}").strip()


def _axes(leerie, env, build: str, label: str) -> dict:
    return _run(leerie._measure_axes(
        str(env["staging"]), {"build": build}, env["st"], env["caps"],
        log_path=env["run_dir"] / "logs" / f"{label}.log",
        verbosity="quiet", label_prefix=label, log_prefix=label))


# ---- the match reads the command's argv after its assignments --------------

def test_an_inline_env_prefix_still_takes_the_checks_environment(
        leerie, env, monkeypatch):
    """The issue's shape: check `{argv: [python3, build.py], env: {APP_MODE}}`
    and axis `env EXTRA=1 python3 build.py`. The axis's environment is the
    check's, the command's own variable composed onto it, so the base build
    — which needs APP_MODE — is green, as CI parity has it."""
    _blt(leerie, monkeypatch, "env EXTRA=1 python3 build.py")
    _phase4(env)
    ci = env["st"].data["ci_parity"]
    assert ci["axis_env"]["build"] == {"APP_MODE": "ci-config"}
    build = env["st"].data["conformance"]["_baseline"]["axes"]["build"]
    assert (build["measured"], build["passed"], build["summary"]) == (
        True, True, "built")


@pytest.mark.parametrize("words, want", [
    (["env", "A=1", "B=x=y", "pnpm", "run", "build"],
     ({"A": "1", "B": "x=y"}, ["pnpm", "run", "build"])),
    (["A=1", "make", "all"], ({"A": "1"}, ["make", "all"])),
    (["env", "make"], ({}, ["make"])),
    # `env` with an option of its own changes the environment otherwise:
    # nothing is read off.
    (["env", "-i", "A=1", "make"], ({}, ["env", "-i", "A=1", "make"])),
    (["make", "A=1"], ({}, ["make", "A=1"])),
    (["1A=2", "make"], ({}, ["1A=2", "make"])),
    ([], ({}, [])),
])
def test_peel_env_prefix_values(leerie, words, want):
    assert leerie._peel_env_prefix(words) == want


# ---- one record: the base ----------------------------------------------------

def test_the_base_build_runs_once_for_the_axis_and_the_check(
        leerie, env, monkeypatch):
    """The axis measures the base build as the check; the CI baseline reads
    that run instead of running the build again, and decides the same
    gate."""
    _blt(leerie, monkeypatch, INLINE_SAME)
    seen = _count_runs(leerie, monkeypatch)
    _phase4(env)
    st = env["st"]
    assert seen == [f"baseline-build: {INLINE_SAME}"]
    ci = st.data["ci_parity"]
    build = {c["id"]: c for c in ci["checks"]}["build"]
    assert (build.get("gate"), build["base"]["rc"]) == ("plain", 0)
    base = ci["measured"][_tree(env["staging"], ci["base_sha"])][
        "results"]["build"]
    assert (base["by"], base["passed"], base["rc"]) == (
        "baseline-build", True, 0)
    axis = st.data["conformance"]["_baseline"]["axes"]["build"]
    assert (axis["passed"], axis["summary"]) == (True, "built")


@pytest.mark.parametrize("build", [
    # A variable the check does not declare: another environment, another
    # measurement.
    "env APP_MODE=ci-config EXTRA=1 python3 build.py",
    # The check's variable with another value.
    "env APP_MODE=other python3 build.py",
])
def test_another_environment_is_another_measurement(
        leerie, env, monkeypatch, build):
    _blt(leerie, monkeypatch, build)
    seen = _count_runs(leerie, monkeypatch)
    _phase4(env)
    assert seen == [f"baseline-build: {build}", "ci base-build: python3 build.py"]
    assert "measured" not in env["st"].data["ci_parity"]


# ---- one record: a later commit, either order --------------------------------

def test_the_axis_reads_the_checks_green_result_on_the_commit(
        leerie, env, monkeypatch):
    """The check measured on commit C first (a required item's run of its
    argv); the axis on C's tree then runs nothing and returns the check's
    verdict."""
    _blt(leerie, monkeypatch, INLINE_SAME)
    _phase4(env)
    st = env["st"]
    sha = _commit_work(env["staging"])
    v = _run(leerie._passing_command_verdict(
        st, env["caps"], sha,
        {"item": f"`{BUILD_CMD}` succeeds",
         "passing_command": [{"command": BUILD_CMD}]}))
    assert (v["met"], v["runs"][0]["source"]) == (True, "run")
    seen = _count_runs(leerie, monkeypatch)
    res = _axes(leerie, env, INLINE_SAME, "final-pre")["build"]
    assert seen == []
    assert (res["measured"], res["passed"]) == (True, True)
    assert res["ci_check"] == {"id": "build", "commit": sha,
                               "by": "item-commands"}


def test_the_final_pass_reads_the_axis_result_on_the_commit(
        leerie, env, monkeypatch):
    """The axis measured on commit C first; CI parity's final pass on C then
    reads it and runs no build."""
    _blt(leerie, monkeypatch, INLINE_SAME)
    _phase4(env)
    st = env["st"]
    sha = _commit_work(env["staging"])
    seen = _count_runs(leerie, monkeypatch)
    res = _axes(leerie, env, INLINE_SAME, "final-post")["build"]
    assert (res["passed"], "ci_check" in res) == (True, False)
    assert seen == [f"final-post-build: {INLINE_SAME}"]
    assert st.data["ci_parity"]["measured"][_tree(env["staging"], sha)][
        "results"]["build"]["by"] == "final-post-build"
    unmet = _run(leerie._run_ci_parity_final(env["run_dir"], st, env["caps"]))
    assert unmet == []
    assert seen == [f"final-post-build: {INLINE_SAME}"]
    final = st.data["ci_parity"]["final"]
    assert (final["sha"], final["read"]) == (sha, {"build": "final-post-build"})


# ---- it runs as the check's CI job runs ----------------------------------------

GEN_WORKFLOW = """\
name: ci
on:
  pull_request:
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: python3 gen.py
      - run: python3 build.py
        env:
          APP_MODE: ci-config
"""

# `gen.out` is ignored output; `stamp.txt` is not, so it must leave the tree
# with the command (DESIGN §6½ *Leerie's own commands leave a worker's tree
# as they found it*).
GEN = ('open("gen.out", "w").write("ok")\n'
       'open("stamp.txt", "w").write("generated")\n')

GEN_BUILD = """\
import os, sys
if os.environ.get("APP_MODE") != "ci-config":
    print("config: APP_MODE is missing"); sys.exit(1)
if not os.path.exists("gen.out"):
    print("gen.out is missing: run the generator first"); sys.exit(1)
print("built")
"""


def test_the_checks_prerequisites_run_first_in_the_axis_tree(
        leerie, env, monkeypatch):
    """The check declares a prerequisite (a generator); the axis that is the
    check runs it first, as the CI job does, so the axis's verdict is the
    check's and the baseline reads it."""
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(GEN_WORKFLOW)
    (staging / "gen.py").write_text(GEN)
    (staging / "build.py").write_text(GEN_BUILD)
    (staging / ".gitignore").write_text(".leerie/\n__pycache__/\ngen.out\n")
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "gen")
    chk = _check("build", BUILD_CMD.split(), "build")
    chk["prerequisites"] = [{"argv": ["python3", "gen.py"], "cwd": ".",
                             "root": "none", "rootless_argv": []}]
    env["checks"][:] = [chk]
    _blt(leerie, monkeypatch, INLINE_SAME)
    seen = _count_runs(leerie, monkeypatch)
    # The view is a tree of the run's measurement pool, which the CI
    # parity baseline at the same commit also takes (DESIGN §8 *A view is
    # held only by the measurement that asks for it*): what the axis left is
    # read as its measurement gives the tree back.
    given_back: list[tuple[Path, bool, set[str]]] = []
    real_release = leerie._release_measurement_tree

    def release(e):
        if any(f.function == "_view_leases" for f in inspect.stack()):
            given_back.append((e["path"], (e["path"] / "gen.out").is_file(),
                               leerie._untracked_files(e["path"])))
        return real_release(e)
    monkeypatch.setattr(leerie, "_release_measurement_tree", release)
    _phase4(env)
    axis = env["st"].data["conformance"]["_baseline"]["axes"]["build"]
    assert (axis["passed"], axis["summary"]) == (True, "built")
    assert seen == [f"baseline-build: {INLINE_SAME}"]
    assert {c["id"]: c.get("gate")
            for c in env["st"].data["ci_parity"]["checks"]}["build"] == "plain"
    # The tree measured is staging's committed view. What the prerequisite
    # wrote that is not ignored left it with the command; its ignored output
    # stays, as a build's does.
    (view,) = pool_trees_at(leerie, env["st"], staging)
    assert given_back == [(view, True, set())], given_back


def test_a_run_that_is_not_an_axis_reads_the_axis_words_after_the_prefix(
        leerie, tmp_path):
    """`_ci_argv_env`'s fallback: an argv that begins with the axis
    command's words — after its leading assignments — is a form of the axis
    and takes its environment."""
    st = leerie.State.__new__(leerie.State)
    st.run_dir = tmp_path / "run"
    st.data = {"ci_parity": {"baseline_done": True, "checks": [],
                             "axis_env": {"build": {"APP_MODE": "ci-config"}}}}
    blt = {"build": "env EXTRA=1 python3 build.py", "lint": "", "test": ""}
    got = leerie._ci_argv_env(st, ["python3", "build.py", "--x"], blt)
    assert got == {"APP_MODE": "ci-config"}
    assert leerie._ci_argv_env(st, ["python3", "other.py"], blt) == {}


# ---- the match, on values ------------------------------------------------------

def _st(leerie, tmp_path, checks, *, baseline_done):
    st = leerie.State.__new__(leerie.State)
    st.run_dir = tmp_path / "run"
    ci = ({"baseline_done": True, "checks": checks} if baseline_done
          else {"discovery": {"checks": checks}})
    st.data = {"ci_parity": ci}
    return st


@pytest.mark.parametrize("change, matched", [
    ({}, True),
    ({"requires": ["database"]}, False),
    ({"cwd": "web"}, False),
    # A coverage check is judged on the summary it writes, not its exit.
    ({"kind": "coverage"}, False),
    ({"selected": False}, False),
    # What the baseline decided about the check does not change which check
    # the command is (#1307): its CI job runs this argv either way.
    ({"gate": None}, True),
    ({"gate": "strict", "strict_argv": ["python3", "build.py", "--strict"]},
     True),
])
def test_which_check_an_axis_is(leerie, tmp_path, change, matched):
    rec = {**_check("build", BUILD_CMD.split(), "build"), "selected": True,
           "gate": "plain", **change}
    st = _st(leerie, tmp_path, [rec], baseline_done=True)
    got = leerie._axis_ci_check(st, INLINE_SAME, {"APP_MODE": "ci-config"})
    assert (got["id"] if got else None) == ("build" if matched else None)
    # The axis's CI environment must be the check's.
    assert leerie._axis_ci_check(st, INLINE_SAME, {}) is None


GLOB_ARGV = ["python3", "build.py", "src/*.txt"]
GLOB_CMD = "python3 build.py src/*.txt"


@pytest.mark.parametrize("cmd, check_argv, matched", [
    # The shell expands the glob; the check exec's the literal pattern (#1346).
    (GLOB_CMD, GLOB_ARGV, False),
    # Quoted, the shell hands the pattern itself: the same words.
    ("python3 build.py 'src/*.txt'", GLOB_ARGV, True),
    # Quoting the shell drops is another string of the same words.
    ("python3 'build.py'", ["python3", "build.py"], False),
    ("python3 build.py $X", ["python3", "build.py", "$X"], False),
    ("python3 build.py && true", ["python3", "build.py", "&&", "true"], False),
    # A leading assignment stays a word the match reads off (#870).
    (INLINE_SAME, BUILD_CMD.split(), True),
])
def test_an_axis_is_a_check_only_as_the_words_the_shell_runs(
        leerie, tmp_path, cmd, check_argv, matched):
    rec = {**_check("build", check_argv, "build"), "selected": True,
           "gate": "plain"}
    st = _st(leerie, tmp_path, [rec], baseline_done=True)
    got = leerie._axis_ci_check(st, cmd, {"APP_MODE": "ci-config"})
    assert (got["id"] if got else None) == ("build" if matched else None)


STRICT = ["python3", "build.py", "--strict"]


@pytest.mark.parametrize("decided", [
    {"gate": "plain"}, {"gate": "strict"},
    {"gate": "plain", "ratchet": "diagnostic"}, {"ratchet": "diagnostic"},
    {"reason": "red_at_baseline"},
    # The baseline deselects a check it saw rewrite tracked files.
    {"selected": False, "reason": "writes_tracked_files",
     "base": {"rc": 0, "dirty": True}},
])
def test_a_commands_key_is_the_same_before_and_after_the_baseline(
        leerie, tmp_path, decided):
    """#1307: the same argv in the same environment has one key in the
    record whatever the baseline then decides, and the two forms of a check
    have two."""
    staging = leerie._staging_path(tmp_path / "run")
    (staging / ".github" / "workflows").mkdir(parents=True)
    (staging / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    check = {**_check("build", BUILD_CMD.split(), "build"),
             "strict_argv": STRICT}
    before = _st(leerie, tmp_path, [check], baseline_done=False)
    after = _st(leerie, tmp_path, [{**check, "selected": True, **decided}],
                baseline_done=True)
    env = {"APP_MODE": "ci-config"}
    plain, strict = (
        [leerie._command_record_id(st, argv, env) for st in (before, after)]
        for argv in (BUILD_CMD.split(), STRICT))
    assert plain == ["build", "build"]
    assert strict[0] == strict[1] and strict[0].startswith("build:")


@pytest.mark.parametrize("decided, form", [
    ({"gate": "plain"}, "argv"),
    ({"gate": "plain", "ratchet": "diagnostic"}, "argv"),
    ({"ratchet": "coverage"}, "argv"),
    ({"gate": "strict"}, "strict_argv"),
    ({"ratchet": "diagnostic"}, "strict_argv"),
])
def test_a_checks_verdict_is_read_under_the_form_that_decides_it(
        leerie, decided, form):
    rec = {"id": "build", "argv": BUILD_CMD.split(), "strict_argv": STRICT,
           **decided}
    assert leerie._ci_result_id(rec) == leerie._ci_result_id(rec, rec[form])
    assert (leerie._ci_result_id(rec) == "build") == (form == "argv")


@pytest.mark.parametrize("change, want", [
    # The id the baseline's selection gives it (a repeated, unsafe id).
    ({}, "a_b_"),
    # Checks the baseline would never run: no axis is one.
    ({"requires": ["browser"]}, None),
    ({"kind": "test"}, None),
    ({"argv": ["python3", "build.py", "--prod"]}, None),
])
def test_before_the_baseline_only_a_check_the_baseline_selects_matches(
        leerie, tmp_path, change, want):
    """Before the baseline the candidates are `_ci_select`'s selected checks
    over the discovery: an axis never runs the prerequisites of, or records
    a result for, a check CI parity would not run."""
    st = leerie.State.__new__(leerie.State)
    st.run_dir = tmp_path / "run"
    staging = leerie._staging_path(st.run_dir)
    (staging / ".github" / "workflows").mkdir(parents=True)
    (staging / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    checks = [_check("a b", ["python3", "-m", "pytest", "-q", "-p",
                             "no:cacheprovider"], "lint"),
              {**_check("a b", BUILD_CMD.split(), "build"), **change}]
    st.data = {"ci_parity": {"discovery": {"checks": checks}}}
    got = leerie._axis_ci_check(st, INLINE_SAME, {"APP_MODE": "ci-config"})
    assert (got["id"] if got else None) == want


# ---- a shell-expanded axis is not the exec'd check (#1346) -----------------

# Green when every argument names a file: the shell's expansion passes, the
# literal pattern exec'd does not.
FILES_BUILD = """\
import os, sys
missing = [a for a in sys.argv[1:] if not os.path.exists(a)]
print("missing: %s" % missing if missing else "built"); sys.exit(1 if missing else 0)
"""
# Green only when it is handed the pattern itself: exec'd passes, the shell's
# expansion does not.
PATTERN_BUILD = """\
import sys
ok = any("*" in a for a in sys.argv[1:])
print("built" if ok else "no pattern"); sys.exit(0 if ok else 1)
"""
GLOB_WORKFLOW = """\
name: ci
on:
  pull_request:
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: python3 build.py src/*.txt
        env:
          APP_MODE: ci-config
"""


def _glob_setup(leerie, env, monkeypatch, build_py: str) -> str:
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(GLOB_WORKFLOW)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "glob step")
    env["checks"][:] = [_check("build", GLOB_ARGV, "build")]
    _blt(leerie, monkeypatch, GLOB_CMD)
    _phase4(env)
    (staging / "src").mkdir(exist_ok=True)
    (staging / "src" / "a.txt").write_text("a\n")
    (staging / "build.py").write_text(build_py)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "work")
    return run_git_out(staging, "rev-parse", "HEAD").strip()


def test_a_shell_axis_green_is_not_the_exec_checks_green(
        leerie, env, monkeypatch):
    """The axis's shell run is green, the check exec'd is red: the final pass
    measures the check, never reads the axis's green as it."""
    sha = _glob_setup(leerie, env, monkeypatch, FILES_BUILD)
    st = env["st"]
    res = _axes(leerie, env, GLOB_CMD, "final-post")["build"]
    assert res["passed"] is True
    held = st.data["ci_parity"].get("measured", {}).get(
        _tree(env["staging"], sha), {}).get("results", {}).get("build")
    assert not (held and held.get("by") == "final-post-build"), held
    seen = _count_runs(leerie, monkeypatch)
    _run(leerie._run_ci_parity_final(env["run_dir"], st, env["caps"]))
    assert any(s.startswith("ci ") for s in seen), seen
    final = st.data["ci_parity"]["final"]
    assert "build" not in (final.get("read") or {}), final


def test_an_exec_check_green_is_not_the_shell_axis_green(
        leerie, env, monkeypatch):
    """The check exec'd is green on the commit (an item's run of its argv),
    the axis's shell run is red: the axis runs and is red, never reads the
    check's green (a false green)."""
    sha = _glob_setup(leerie, env, monkeypatch, PATTERN_BUILD)
    st = env["st"]
    v = _run(leerie._passing_command_verdict(
        st, env["caps"], sha,
        {"item": f"`{' '.join(GLOB_ARGV)}` succeeds",
         "passing_command": [{"command": "python3 build.py 'src/*.txt'"}]}))
    assert v["met"] is True, v
    seen = _count_runs(leerie, monkeypatch)
    res = _axes(leerie, env, GLOB_CMD, "final-pre")["build"]
    assert "ci_check" not in res, res
    assert seen, "the axis read the exec'd check's green instead of running"
    assert res["passed"] is False, res
