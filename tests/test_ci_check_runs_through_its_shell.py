"""A check runs through the shell its file runs it with (DESIGN §9 *A check
runs through the shell its file runs it with*, #1350).

A step's `run:` text is a shell script its CI system hands to a shell. CI
parity recorded only the worker's split of it (`argv`) and exec'd that, so a
step whose words the shell changes (a glob) ran as another command: leerie's
own `shellcheck -x scripts/*.sh ...` exited 2 at every commit and never gated.

The scenario tests drive the real baseline and final pass against a git
repository with real child processes (the harness of
`tests/test_axis_ci_env.py`): only the worker (`claude_p`), the broker and the
resolved commands are stubbed.
"""
from __future__ import annotations

import pytest

from tests.conftest import _run, run_git_out
from tests.test_axis_ci_env import WORKFLOW as BASE_WORKFLOW
from tests.test_axis_ci_env import CHECKS, _check, _phase4, env  # noqa: F401
from tests.test_passing_command_item import (_LEASES, _items, _judge,
                                             _setup, _tree)

GLOB_ARGV = ["python3", "lint.py", "src/*.txt"]
GLOB_CMD = "python3 lint.py src/*.txt"
STRICT_ARGV = ["python3", "lint.py", "--strict", "src/*.txt"]
STRICT_CMD = "python3 lint.py --strict src/*.txt"
BASH = ["bash", "-e", "{0}"]
# Green only when every path it is given exists: a literal `src/*.txt` is
# no file, so exec'd as its words it is red on every tree.
LINT = """\
import os, sys
paths = [a for a in sys.argv[1:] if not a.startswith("-")]
missing = [a for a in paths if not os.path.exists(a)]
print("missing: %s" % missing if missing else "clean")
sys.exit(1 if missing or not paths else 0)
"""
WORKFLOW = BASE_WORKFLOW + """\
      - run: python3 lint.py src/*.txt
        env:
          APP_MODE: ci-config
"""


def _glob_check(**over):
    c = _check("lintglob", GLOB_ARGV, "lint")
    c.update({"command": GLOB_CMD, "shell": list(BASH),
              "strict_argv": list(STRICT_ARGV),
              "strict_command": STRICT_CMD})
    c.update(over)
    return c


def _setup_glob(env, **over):  # noqa: F811
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (staging / "src").mkdir(exist_ok=True)
    (staging / "src" / "a.txt").write_text("a\n")
    (staging / "lint.py").write_text(LINT)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "glob step")
    env["checks"][:] = [dict(c) for c in CHECKS] + [_glob_check(**over)]
    _phase4(env)
    return next(r for r in env["st"].data["ci_parity"]["checks"]
                if r["id"] == "lintglob")


def _final(env):  # noqa: F811
    _run(env["leerie"]._run_ci_parity_final(env["run_dir"], env["st"],
                                            env["caps"]))
    return env["st"].data["ci_parity"]["final"]


# ---- the real path ---------------------------------------------------------

def test_a_glob_step_is_green_at_the_base_and_gates(env):  # noqa: F811
    """Run through its shell, the glob matches `src/a.txt`: green at the
    base, so a gate, its strict form (also through the shell) too. Exec'd
    as its words it was `red_at_baseline`."""
    rec = _setup_glob(env)
    assert rec["selected"] is True, rec
    assert rec["base"]["rc"] == 0, rec
    assert rec["base"].get("strict_rc") == 0, rec
    assert rec.get("gate") == "strict", rec
    assert rec.get("reason") is None, rec


def test_a_final_that_drops_the_only_match_is_unmet(env):  # noqa: F811
    """The glob matches nothing on the final, so the shell hands the
    pattern itself to the tool, which fails: the check gates on its merits."""
    _setup_glob(env)
    run_git_out(env["staging"], "rm", "-q", "src/a.txt")
    run_git_out(env["staging"], "commit", "-q", "-m", "drop the only match")
    final = _final(env)
    unmet = {u["id"]: u for u in final.get("unmet") or []}
    assert unmet["lintglob"]["why"] == "red", final
    assert final["results"]["lintglob"]["rc"] == 1, final


def test_a_final_that_adds_a_match_is_met(env):  # noqa: F811
    _setup_glob(env)
    (env["staging"] / "src" / "b.txt").write_text("b\n")
    run_git_out(env["staging"], "add", "-A")
    run_git_out(env["staging"], "commit", "-q", "-m", "another match")
    final = _final(env)
    assert not final.get("unmet"), final
    assert final["results"]["lintglob"]["rc"] == 0, final


def test_a_shell_naming_no_script_runs_nothing(env):  # noqa: F811
    """A shell without `{0}` is no way to run the text: nothing runs, and
    the run is no measurement — never a run of the words."""
    lr, st = env["leerie"], env["st"]
    staging = env["staging"]
    (staging / "lint.py").write_text(LINT)
    rec = _glob_check(shell=["bash", "-e"])
    out = _run(lr._ci_run(GLOB_ARGV, tree=staging, rec=rec, st=st,
                          caps=env["caps"], label="noshell"))
    assert out["skipped"] == "no_shell", out
    assert out["rc"] is None, out
    assert lr._ci_run_unmeasured(out) == "no_shell"


GEN = """\
import os, sys
paths = sys.argv[1:]
if paths and all(os.path.exists(a) for a in paths):
    open("gen.out", "w").write("ok")
"""
CHECK_GEN = "import os, sys; sys.exit(0 if os.path.exists('gen.out') else 1)\n"


def test_a_prerequisite_runs_through_its_shell_too(env):  # noqa: F811
    """A prerequisite is a step of the same job, run as its file runs it:
    its glob reaches the generator, which writes what the check reads, so
    the check is green at the base. Exec'd as its words, the generator got
    the literal pattern, wrote nothing, and the check was red there."""
    staging = env["staging"]
    (staging / ".github" / "workflows" / "ci.yml").write_text(
        BASE_WORKFLOW + """\
      - run: python3 gen.py src/*.txt
      - run: python3 check_gen.py
""")
    (staging / "src").mkdir(exist_ok=True)
    (staging / "src" / "a.txt").write_text("a\n")
    (staging / "gen.py").write_text(GEN)
    (staging / "check_gen.py").write_text(CHECK_GEN)
    (staging / ".gitignore").write_text(".leerie/\n__pycache__/\ngen.out\n")
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-q", "-m", "generated input")
    gen = _check("gen", ["python3", "check_gen.py"], "lint", env=())
    gen.update({"command": "python3 check_gen.py", "shell": list(BASH),
                "prerequisites": [{
                    "command": "python3 gen.py src/*.txt",
                    "argv": ["python3", "gen.py", "src/*.txt"],
                    "shell": list(BASH), "cwd": ".", "root": "none",
                    "rootless_argv": [], "leaves": ["tree"],
                    "uses_database": False}]})
    env["checks"][:] = [dict(c) for c in CHECKS] + [gen]
    _phase4(env)
    rec = next(r for r in env["st"].data["ci_parity"]["checks"]
               if r["id"] == "gen")
    assert rec["base"]["rc"] == 0, rec
    assert rec.get("gate") == "plain", rec


# ---- what is matched to what ------------------------------------------------

def test_no_argv_is_a_form_of_a_shell_run_check(leerie):
    rec = _glob_check()
    assert leerie._ci_check_running([rec], GLOB_ARGV) is None
    assert leerie._ci_check_running([rec], STRICT_ARGV) is None
    plain = _check("b", ["python3", "build.py"], "lint")
    plain["command"] = "python3 build.py"
    assert leerie._ci_check_running([rec, plain],
                                    ["python3", "build.py"]) is plain
    # A record from before the field runs its words, and is matched by them.
    old = _check("old", GLOB_ARGV, "lint")
    assert leerie._ci_check_running([old], GLOB_ARGV) is old


def test_an_item_command_the_shell_reads_otherwise_is_not_a_checks_result(
        leerie, tmp_path, monkeypatch):
    """An item's `test -e src.p?` is a glob: the shell reads it as other words
    than the exec'd check `test -e 'src.p?'`, whose recorded red is no result
    of it. It runs itself, and the glob matches `src.py`."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    _LEASES.clear()
    st.data["ci_parity"] = {
        "checks": [{"id": "literal", "selected": True, "gate": "plain",
                    "argv": ["test", "-e", "src.p?"]}],
        "measured": {_tree(repo, head): {"label": "the final pass",
                                         "results": {
            "literal": {"rc": 1, "passed": False, "timed_out": False}}}}}
    st.save()
    item = {"item": "`test -e src.p?` passes", "span": "S1",
            "verifiability": "tree", "passing_command": "test -e src.p?"}
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert 0 not in unmet, unmet
    assert routing["commands"] == [{"item_index": 0,
                                    "command": "test -e src.p?",
                                    "met": True, "rc": 0, "source": "run"}]
    assert runs == [["bash", "-c", "test -e src.p?"]]
    assert [e["held"] for e in _LEASES] == [False] * len(_LEASES)


# ---- provenance -------------------------------------------------------------

FOLDED = """\
name: ci
on: [pull_request]
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: >
          python3 lint.py
          src/*.txt
      - run: |
          if [ -f build.py ]; then
            python3 build.py
          fi
      - run: python3 build.py --mode "ci"
      - run: !custom python3 tagged.py src/*.txt
"""


@pytest.fixture
def tree(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(FOLDED)
    return tmp_path


def _probs(leerie, tree, command, argv, **over):
    c = _check("c", argv, "lint", env=())
    c.update({"command": command, "shell": list(BASH)})
    c.update(over)
    return leerie._ci_check_problems(c, tree)


def test_a_folded_block_is_found_only_as_the_one_line_its_shell_reads(
        leerie, tree):
    assert _probs(leerie, tree, GLOB_CMD, GLOB_ARGV) == []
    # The file's line breaks are no line breaks of the script: bash would
    # run two commands.
    probs = _probs(leerie, tree, "python3 lint.py\nsrc/*.txt", GLOB_ARGV)
    assert probs == ["command 'python3 lint.py\\nsrc/*.txt' does not "
                     "appear in ci.yml"]


def test_a_literal_block_keeps_its_line_breaks(leerie, tree):
    block = "if [ -f build.py ]; then\n  python3 build.py\nfi"
    # A shell-run command's argv is never compared: it is never run.
    assert _probs(leerie, tree, block, ["test", "-f", "build.py"]) == []
    assert _probs(leerie, tree, " ".join(block.split()),
                  ["test", "-f", "build.py"]) == [
        "command 'if [ -f build.py ]; then python3 build.py fi' does not "
        "appear in ci.yml"]


def test_a_command_the_shell_reads_as_its_words_must_be_its_argv(
        leerie, tree):
    assert _probs(leerie, tree, "python3 build.py",
                  ["python3", "build.py"]) == []
    assert _probs(leerie, tree, "python3 build.py",
                  ["python3", "build.py", "--mode", "ci"]) == [
        "command 'python3 build.py' is not its argv's words"]


def test_a_quoted_command_is_shell_run_and_its_argv_not_compared(
        leerie, tree):
    """`--mode "ci"` is no `shlex.join` of its words, so it runs through its
    shell; a fragment argv beside it is harmless, as it never runs."""
    cmd = 'python3 build.py --mode "ci"'
    assert leerie._ci_shell_run({"command": cmd}) is True
    assert _probs(leerie, tree, cmd, ["python3", "build.py"]) == []


def test_a_command_absent_from_the_file_is_refused(leerie, tree):
    assert _probs(leerie, tree, "python3 other.py src/*.txt",
                  ["python3", "other.py", "src/*.txt"]) == [
        "command 'python3 other.py src/*.txt' does not appear in ci.yml"]


def test_a_tag_the_decoder_does_not_know_is_read_as_its_text(leerie, tree):
    assert _probs(leerie, tree, "python3 tagged.py src/*.txt",
                  ["python3", "tagged.py", "src/*.txt"]) == []


def test_a_record_from_before_the_field_is_judged_by_its_words(leerie, tree):
    c = _check("c", ["python3", "nowhere.py"], "lint", env=())
    assert "command" not in c
    assert leerie._ci_check_problems(c, tree) == [
        "token 'nowhere.py' does not appear in ci.yml"]
    c["argv"] = ["python3", "build.py"]
    assert leerie._ci_check_problems(c, tree) == []


def test_a_prerequisite_command_is_held_to_the_same_rule(leerie, tree):
    pre = {"command": "python3 lint.py\nsrc/*.txt", "argv": GLOB_ARGV,
           "shell": list(BASH), "cwd": ".", "root": "none",
           "rootless_argv": [], "leaves": ["tree"], "uses_database": False}
    probs = _probs(leerie, tree, "python3 build.py", ["python3", "build.py"],
                   prerequisites=[pre])
    assert probs == ["prerequisite command 'python3 lint.py\\nsrc/*.txt' "
                     "does not appear in ci.yml"]


# ---- strict forms and duplicates ---------------------------------------------

def test_a_strict_form_runs_through_its_shell_only_with_its_own_text(
        leerie, tmp_path):
    rec = _glob_check()
    script = tmp_path / "s.sh"
    argv, text = leerie._ci_shell_argv(rec, STRICT_ARGV, script)
    assert (argv, text) == (["bash", "-e", str(script)], STRICT_CMD)
    assert script.read_text() == STRICT_CMD + "\n"
    # A respelled strict form carries no text of its own: it runs as its
    # words, never as the old text beside a new argv.
    leerie._ci_set_strict(rec, ["python3", "lint.py", "--all", "src"])
    assert rec["strict_command"] is None
    assert leerie._ci_shell_argv(rec, rec["strict_argv"], script) is None


@pytest.mark.parametrize("strict_command, problem", [
    # A word no file holds.
    ("python3 lint.py --strict src/*.txt other.py",
     "strict token 'other.py' appears in neither the CI file nor a manifest"),
    # A word of the command dropped: no longer the command with flags added.
    ("python3 --strict src/*.txt",
     "strict command 'python3 --strict src/*.txt' drops a word of its "
     "command; only flags may be added"),
])
def test_a_strict_text_is_the_command_with_flags_added(
        leerie, tree, strict_command, problem):
    """What a shell-run strict form runs is its text, so its text is held to
    the strict form's provenance: it drops alone, the plain check stays."""
    (tree / "lint.py").write_text(LINT)
    rec = leerie._ci_select([_glob_check(strict_command=strict_command,
                                         env=[])], tree)[0]
    assert rec["selected"] is True, rec
    assert problem in rec["strict_problems"], rec
    assert (rec["strict_argv"], rec["strict_command"]) == (None, None)
    ok = leerie._ci_select([_glob_check(env=[])], tree)[0]
    assert (ok["strict_argv"], ok["strict_command"]) == (STRICT_ARGV,
                                                         STRICT_CMD), ok


def test_a_twin_gives_its_strict_text_with_its_strict_form(leerie, tree):
    (tree / "lint.py").write_text(LINT)
    kept = _glob_check(id="a", strict_argv=[], strict_command="", env=[])
    twin = _glob_check(id="b", env=[])
    for c in (kept, twin):
        c["source"]["file"] = ".github/workflows/ci.yml"
    recs = leerie._ci_select([kept, twin], tree)
    a = next(r for r in recs if r["id"] == "a")
    b = next(r for r in recs if r["id"] == "b")
    assert b["reason"] == "duplicate" and b["duplicate_of"] == "a"
    assert (a["strict_argv"], a["strict_command"]) == (STRICT_ARGV,
                                                       STRICT_CMD)


def test_a_shell_run_check_and_its_words_are_not_one_run(leerie):
    """Twins merge only when they run the same thing: a shell-run check and
    an exec'd check with its argv run different commands."""
    old = _check("old", GLOB_ARGV, "lint")
    assert leerie._ci_run_key(_glob_check()) != leerie._ci_run_key(old)
    assert leerie._ci_run_key(_glob_check(id="x")) == leerie._ci_run_key(
        _glob_check(id="y"))


def test_the_shell_text_is_what_the_task_forbids(leerie, tree):
    """A form its shell runs is matched against the task's forbidden
    commands by its text, all of it: its argv is only a fragment."""
    cmd = GLOB_CMD + " && python3 deploy.py"
    recs = leerie._ci_select([_glob_check(command=cmd, strict_argv=[],
                                          strict_command="", env=[])], tree,
                             ["python3 deploy.py"])
    assert recs[0]["reason"] == "forbidden_by_task", recs
    assert recs[0]["forbidden"] == "python3 deploy.py"
