"""The lines a red merge check's fixer is handed are the commit's own (DESIGN
§8 *The lines a check's fixer is handed are the commit's own*; issue #911).

A live run's Biome check went red on a round's formatting error. The re-ask
handed the worker five copies of a `noNonNullAssertion` warning's help text —
"…fails with an error that the compiler could not catch" — which the start's
passing run printed just as often; the real diagnostic named a file but not
the word "error", and on two measurements the tool had capped its own output
below it. Here a real check script prints that shape, in a real git repo,
measured by the real `_ci_round_regressions` with real B* reruns; only the
broker cgroup and the host-pressure gate are stubbed.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _caps, _repo, _st, _staging
from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci

HELP = ("  i A non-null assertion tells TypeScript to ignore a possible null "
        "or undefined value. If the value is missing at runtime, the code "
        "fails with an error that the compiler could not catch.")

# A linter's shape: 20 warnings on `calc.py`, each at a position that moves
# with the file's length and followed by the help text above; a formatting
# error when the file holds `BAD_FORMAT`, printed — or, with `--cap`, cut by
# the tool's own cap on what it prints.
LINT = r'''
import pathlib, sys
HELP = %r
text = pathlib.Path("calc.py").read_text()
shift = text.count("\n")
for i in range(20):
    print(f"calc.py:{shift + i}:5 lint/style/noNonNullAssertion ━━━━━━━━")
    print()
    print("  ! Forbidden non-null assertion.")
    print()
    print(HELP)
    print()
bad = "BAD_FORMAT" in text
if bad and "--cap" in sys.argv:
    print("The number of diagnostics exceeds the limit allowed.")
    print("Diagnostics not shown: 1.")
elif bad:
    print("calc.py format ━━━━━━━━━━")
    print()
    print("  × Formatter would have printed the following content:")
print(f"Checked 3 files in {1200 + len(text)}ms. No fixes applied.")
if bad:
    print("Found 1 error.")
print("Found 20 warnings.")
sys.exit(1 if bad else 0)
''' % HELP


def _round(leerie, tmp_path, monkeypatch, *, cap: bool) -> dict:
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    pre = _git(staging, "rev-parse", "HEAD")
    script = tmp_path / "lint.py"
    script.write_text(LINT)
    st.data["ci_parity"] = {"baseline_done": True, "base_sha": head,
                            "checks": [{
                                "id": "ci-lint", "kind": "lint", "cwd": ".",
                                "env": [], "prerequisites": [],
                                "requires": [], "strict_argv": [],
                                "argv": [sys.executable, str(script)]
                                + (["--cap"] if cap else []),
                                "selected": True, "gate": "plain",
                                "base": {"rc": 0}}]}
    st.save()
    caps = _caps(leerie, 1)
    _quiet_ci(leerie, monkeypatch, caps)
    # The round's commit: two lines more (every warning moves) and the
    # formatting error.
    calc = staging / "calc.py"
    calc.write_text(calc.read_text() + "\n# BAD_FORMAT\n")
    _git(staging, "commit", "-qam", "round")
    post = _git(staging, "rev-parse", "HEAD")
    return asyncio.run(leerie._ci_round_regressions(
        st, caps, staging, pre, post, label="redrive-r2g0"))


def test_the_worker_is_handed_the_commits_diagnostic_not_the_bases_prose(
        leerie, tmp_path, monkeypatch):
    mc = _round(leerie, tmp_path, monkeypatch, cap=False)
    (b,) = mc["broke"]
    assert (b["id"], b["why"], b["rc"]) == ("ci-lint", "red", 1)
    # The line naming the file the commit broke first, then the error count,
    # then the rest the commit printed; no warning the start printed too,
    # wherever the edit moved it.
    assert b["lines"] == [
        "calc.py format ━━━━━━━━━━",
        "Found 1 error.",
        "  × Formatter would have printed the following content:"]
    assert b["located"] is True
    note = leerie._merge_check_reask_note(mc)
    assert "non-null" not in note
    assert "      calc.py format ━━━━━━━━━━" in note
    assert "(It passed" not in note
    assert leerie._ci_broke_text(mc["broke"]) == \
        "ci-lint (calc.py format ━━━━━━━━━━)"
    # B* kept the start's passing rerun, and that is what was compared with.
    base_logs = mc["b_star"]["base_logs"]
    assert list(base_logs) == ["ci-lint"]
    base_text = Path(base_logs["ci-lint"]).read_text()
    assert base_text.count(HELP.strip()) == 20
    assert "Found 1 error." not in base_text


def test_a_tool_that_hid_its_diagnostic_is_said_plainly(
        leerie, tmp_path, monkeypatch):
    mc = _round(leerie, tmp_path, monkeypatch, cap=True)
    (b,) = mc["broke"]
    assert b["lines"] == [
        "Found 1 error.",
        "The number of diagnostics exceeds the limit allowed.",
        "Diagnostics not shown: 1."]
    assert b["located"] is False
    note = leerie._merge_check_reask_note(mc)
    assert "non-null" not in note
    # The plain statement follows the check's lines, naming the start it
    # passed at and the file the round changed.
    stated = leerie._ci_red_rows(b)[-1]
    assert stated.startswith(f"(It passed at {b['since'][:12]} and fails here")
    assert "The files changed since: calc.py." in stated
    assert f"      {stated}" in note
    assert note.index("Diagnostics not shown: 1.") < note.index(stated)
    assert leerie._ci_broke_text(mc["broke"]) == "ci-lint (Found 1 error.)"
    rn = leerie._redrive_merge_check_note(b)
    assert "non-null" not in rn["detail"]
    # Read by a later group about an earlier attempt's commit: never "yours".
    assert "your commit" not in rn["detail"]
    assert rn["detail"].endswith(stated)


# --- pure ---------------------------------------------------------------------

def _trees(tmp_path) -> tuple[Path, Path]:
    commit, base = tmp_path / "ci-round", tmp_path / "ci-confirm-base"
    for t in (commit, base):
        (t / "src").mkdir(parents=True)
        (t / "src" / "a.ts").write_text("x\n")
        (t / "src" / "b.ts").write_text("y\n")
    return commit, base


def test_shared_lines_moved_lines_and_tree_paths_are_the_bases(leerie,
                                                               tmp_path):
    commit, base = _trees(tmp_path)
    base_text = (f"=== ci x-base1-tc: tsc (cwd={base}) ===\n"
                 f"{base}/src/b.ts(3,1): error TS2322: old\n"
                 "Found 1 error in 0.9s\n")
    text = (f"=== ci x-post-tc: tsc (cwd={commit}) ===\n"
            f"{commit}/src/b.ts(5,1): error TS2322: old\n"
            f"{commit}/src/a.ts(536,25): error TS2345: Argument of type\n"
            "Found 2 errors in 1.1s\n")
    assert leerie._ci_new_lines(text, base_text, tree=commit, base_tree=base,
                                cwd=".") == (
        ["src/a.ts(536,25): error TS2345: Argument of type",
         "Found 2 errors in 1.1s"], True)


def test_a_repeated_line_keeps_its_extra_copies(leerie, tmp_path):
    commit, base = _trees(tmp_path)
    assert leerie._ci_new_lines("src/a.ts:1 unused x\nsrc/a.ts:7 unused x\n",
                                "src/a.ts:9 unused x\n", tree=commit,
                                base_tree=base, cwd=".") == (
        ["src/a.ts:7 unused x"], True)


def test_only_a_regular_file_of_the_tree_locates(leerie, tmp_path):
    commit, base = _trees(tmp_path)
    (commit / "out.ts").symlink_to(commit / "src" / "a.ts")
    lines, located = leerie._ci_new_lines(
        "../../etc/passwd:1 a\n/etc/passwd:1 b\nsrc:1 c\nout.ts:1 d\n"
        "  File \"src/b.ts\", line 3, in f\n", "", tree=commit,
        base_tree=base, cwd=".")
    assert (lines[0], located) == ('  File "src/b.ts", line 3, in f', True)
    assert leerie._ci_new_lines(
        "../../etc/passwd:1 a\n/etc/passwd:1 b\nsrc:1 c\nout.ts:1 d\n", "",
        tree=commit, base_tree=base, cwd=".")[1] is False


def test_paths_are_read_beneath_the_checks_directory(leerie, tmp_path):
    commit, base = _trees(tmp_path)
    assert leerie._ci_new_lines("a.ts:3 bad\n", "", tree=commit,
                                base_tree=base, cwd="src") == (
        ["a.ts:3 bad"], True)
    assert leerie._ci_new_lines("a.ts:3 bad\n", "", tree=commit,
                                base_tree=base, cwd=".")[1] is False


def test_nothing_new_is_nothing_handed(leerie, tmp_path):
    commit, base = _trees(tmp_path)
    log = "src/a.ts:3 warn: an error could happen\nFound 1 warning\n"
    assert leerie._ci_new_lines(log, log, tree=commit, base_tree=base,
                                cwd=".") == ([], False)
