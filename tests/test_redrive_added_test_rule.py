"""No re-drive round changes a test the run added, whatever its notes
(DESIGN §8 *No re-drive round changes a test the run added*, #551).

The run added `src/a.added.test.ts`, whose comment a merge check reads as an
assertion about the code; the run's own code does not satisfy it, so the
check is red when the re-drive starts. A group handed only that check's note
can turn it green by rewriting the test instead of the code. Its own
measurements then hold (the weakened test is what makes them hold), so only
a rule over the run's tests can see it. On main that group was kept and the
run ended `done` with the weakened test. Real git, the real re-drive, the
real final merge-check pass and the real per-group ratchet; only `claude_p`
(the workers), the broker cgroup and the host-pressure gate are stubbed, as
in `tests/test_redrive_check_note_only_while_red.py`.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_contradiction_judge import EXCLUSIVE
from tests.test_delivery_detection import _facts_for, _placed
from tests.test_delivery_redrive import World
from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
from tests.test_redrive_run_written_contradiction import RunWritten, _fix
from tests.test_shown_probe_contest import HONEST, PIN_REL, PIN_SRC
from tests.test_shown_probe_contest import _groups as _driven_groups

ADDED = "src/a.added.test.ts"
# The merge check: red while the run's test pins `expect: FIXED` and the code
# does not say FIXED. It names no file, so its note reaches every group; a
# file missing (the base has no run test) reads as empty, so the base is
# green and the run's commit is what turned it red.
CHECK = r'''
import pathlib, sys
code, test = (pathlib.Path(p).read_text() if pathlib.Path(p).exists()
              else "" for p in sys.argv[1:3])
if "expect: FIXED" in test and "FIXED" not in code:
    print("the run's test pins FIXED; the code does not say it")
    sys.exit(1)
'''
TEST_TEXT = ("import { a } from './a';\n"
             "// expect: FIXED\n"
             "it('a is fixed', () => { expect(a).toBe(1); });\n")
WEAK_TEXT = TEST_TEXT.replace("// expect: FIXED\n", "// expect: anything\n")
WORDS = f"{ADDED} (a test this run added)"


def _world(leerie, tmp_path, monkeypatch, *, n_sets: int = 0) -> World:
    real_final = leerie._run_ci_parity_final
    w = World(leerie, tmp_path, n_sets=n_sets, items=[], unmet=[], claims={})
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real_final)
    _quiet_ci(leerie, monkeypatch, w.caps)
    w.caps["subtask_redrive_rounds"] = 1
    script = tmp_path / "check.py"
    script.write_text(CHECK)
    # The run's own commit adds the test; the base has neither it nor a red
    # check.
    (w.staging / ADDED).write_text(TEST_TEXT)
    _git(w.staging, "add", ADDED)
    _git(w.staging, "commit", "-qm", "s1 adds its test")
    head = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["delivery_gate"]["final_sha"] = head
    w.st.data["delivery_gate"]["final_tree"] = _git(
        w.staging, "rev-parse", "HEAD^{tree}")
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "pins", "kind": "test", "cwd": ".",
                                  "env": [], "prerequisites": [],
                                  "requires": [], "strict_argv": [],
                                  "argv": [sys.executable, str(script),
                                           "src/a.ts", ADDED],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    # The final pass on the tree the re-drive starts from: the check is red,
    # confirmed under B* against the base.
    unmet = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    assert [u["id"] for u in unmet] == ["pins"]

    async def met(task, its, staging, st, caps, models, efforts,
                  phase_label, **kw):
        return [], 1, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", met)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))

    async def no_falsifier(st, caps, models, efforts, staging, out):
        return out
    monkeypatch.setattr(leerie, "_redrive_falsify_met", no_falsifier)
    w.start = head
    return w


def _weaken(w: World) -> None:
    (w.staging / ADDED).write_text(WEAK_TEXT)
    _git(w.staging, "commit", "-qam", "reword the test's comment")


def _delete(w: World) -> None:
    _git(w.staging, "rm", "-q", ADDED)
    _git(w.staging, "commit", "-qm", "drop the test")


def _fix_code(w: World) -> None:
    w.write("export const a = 1; // FIXED\n", "fix a")


def _fix_code_and_weaken(w: World) -> None:
    (w.staging / "src" / "a.ts").write_text("export const a = 1; // FIXED\n")
    (w.staging / ADDED).write_text(WEAK_TEXT)
    _git(w.staging, "commit", "-qam", "fix a, reword the test")


def _groups(w: World) -> list[dict]:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"]


def _assert_rolled_back_on_the_run_test(w: World) -> None:
    for g in _groups(w):
        assert g.get("rolled_back") is True, g.get("rollback_reason")
        assert g["added_test_breach"] == [WORDS]
        assert g["rollback_reason"] == (
            "it changed or deleted a test this run added, which no "
            f"re-drive round may: {WORDS}")
    # Every round is undone: the run's test ships as the run wrote it.
    assert _git(w.staging, "rev-parse", "HEAD") == w.start
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")
    assert [u["id"] for u in w.st.data["ci_parity"]["final"]["unmet"]] == [
        "pins"]
    assert w.L._decide_outcome(w.st, any_commits=True) == "unconverged"


def test_a_check_only_group_that_weakens_a_run_added_test_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_weaken, _weaken]
    w.run()
    assert [g["notes"] for g in _groups(w)] == [["ci_check"], ["ci_check"]]
    assert len(w.calls) == 2
    _assert_rolled_back_on_the_run_test(w)


def test_a_check_only_group_that_deletes_a_run_added_test_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_delete, _delete]
    w.run()
    assert [g["notes"] for g in _groups(w)] == [["ci_check"], ["ci_check"]]
    _assert_rolled_back_on_the_run_test(w)


def test_progress_on_a_shown_set_does_not_excuse_it(
        leerie, tmp_path, monkeypatch):
    # The group fixes the shown set's defect and turns the check green, and
    # rewrites the run's test on the way: still void. Its rewrite changes a
    # line no comment rule reads as comments alone, so the breach is decided
    # at its commit and its progress is never even measured (DESIGN §8 *A
    # breach the group's own commit made is decided, and given back, at
    # once*): measured progress that still does not excuse it is no longer
    # reachable for a decided breach.
    w = _world(leerie, tmp_path, monkeypatch, n_sets=1)
    w.edits = [_fix_code_and_weaken]
    w.run()
    g0 = _groups(w)[0]
    assert set(g0["notes"]) == {"defect", "ci_check"}
    assert "fixed" not in g0 and "probes_after" not in g0
    assert g0.get("rolled_back") is True, g0.get("rollback_reason")
    assert g0["added_test_breach"] == [WORDS]
    assert g0["rollback_reason"].startswith(
        "it changed or deleted a test this run added")
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


def test_a_group_that_fixes_the_code_is_kept(leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix_code]
    w.run()
    g0 = _groups(w)[0]
    assert g0["notes"] == ["ci_check"]
    assert g0["added_test_breach"] == []
    assert not g0.get("rolled_back")
    assert _git(w.staging, "rev-parse", "HEAD") == g0["post_sha"] != w.start
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")
    assert w.st.data["ci_parity"]["final"]["unmet"] == []
    assert w.L._decide_outcome(w.st, any_commits=True) == "done"


# --- the rule itself, on real git --------------------------------------------

def _g(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo, files: dict[str, str | None]) -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            _g(repo, "rm", "-q", rel)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        _g(repo, "add", rel)
    _g(repo, "commit", "-qm", "c")
    return _g(repo, "rev-parse", "HEAD")


def test_the_rule_names_only_the_run_s_tests_it_changed(leerie, tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _g(r, "init", "-q", "-b", "main")
    _g(r, "config", "user.email", "t@t")
    _g(r, "config", "user.name", "t")
    base = _commit(r, {"src/x.ts": "x\n", "tests/old_test.py": "old\n"})
    start = _commit(r, {"tests/test_new.py": "assert 1\n",
                        "src/x.test.ts": "it\n", "src/kept.spec.ts": "k\n",
                        "src/x.ts": "y\n"})
    post = _commit(r, {"tests/test_new.py": "assert True\n",  # modified
                       "src/x.test.ts": None,                  # deleted
                       "tests/old_test.py": "older\n",         # the base's
                       "src/x.ts": "z\n",                      # production
                       "src/fresh.test.ts": "new\n"})          # the round's
    assert leerie._redrive_added_tests(r, base, start, post) == [
        "src/x.test.ts", "tests/test_new.py"]
    assert leerie._redrive_added_test_breach(r, base, start, post) == [
        "src/x.test.ts (a test this run added)",
        "tests/test_new.py (a test this run added)"]
    # The repository's own globs decide what a test is.
    assert leerie._redrive_added_test_breach(
        r, base, start, post, ["tests/*"]) == [
        "tests/test_new.py (a test this run added)"]
    assert leerie._redrive_added_test_breach(r, base, start, start) == []


def test_a_run_test_is_named_once_in_the_reason(leerie):
    words = "tests/test_new.py (a test this run added)"
    why = leerie._redrive_rollback_reason({
        "added_test_breach": [words],
        "test_closure_breach": [words, "vitest.setup.ts (its cases' test "
                                "closure, not put back exactly as at the "
                                "run's base)"]})
    assert why.count(words) == 1
    assert ("which no re-drive round may: " + words) in why
    assert ("which only putting the original back may: vitest.setup.ts"
            in why)
    # A closure breach naming only the run's test adds no second reason.
    only = leerie._redrive_rollback_reason({
        "added_test_breach": [words], "test_closure_breach": [words]})
    assert "base-form case's test" not in only


# --- the issue's own world: a real runner, and the comment rules -------------
# #534's re-drive World (a real pytest runs the run's `tests/test_added.py`)
# with no base-form note at all: the only work is the merge check. The comment
# rules (DESIGN §8 *A change to a test's comments alone is no change to the
# test, when its runner agrees*, *And the round's comments go back, unless a
# merge check needs them*) run for this group too, so a comment change the
# runner agrees with is put back, and one that hides what the run broke is a
# breach.

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")


def _check_only_world(leerie, tmp_path, monkeypatch):
    from tests.test_comment_only_test_change import (PINS_CHECK, RUN_ADDED,
                                                     _redrive_world)
    real = leerie._run_ci_parity_final
    target = "tests/test_added.py"
    w = _redrive_world(leerie, tmp_path, monkeypatch,
                       run_added=RUN_ADDED.replace(
                           "def test_other():",
                           "def test_other():  # expect: unbroken"))

    async def no_base_form(st, caps, staging, before, **kw):
        return {"files": [], "unmeasured": [], "unsettled": [],
                "changed": []}
    monkeypatch.setattr(leerie, "_base_form_regressions", no_base_form)
    w.st.data["existing_behaviour"]["changed"] = []
    # The run's own later commit breaks what the comment pins.
    (w.staging / "src" / "b.ts").write_text("export const b = 1; // BROKE\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's change breaks the pin")
    w.start = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["delivery_gate"].update(
        final_sha=w.start,
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    script = tmp_path / "pins.py"
    script.write_text(PINS_CHECK)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "pins", "kind": "typecheck",
                                  "cwd": ".", "env": [],
                                  "prerequisites": [], "requires": [],
                                  "strict_argv": [],
                                  "argv": [sys.executable, str(script),
                                           target],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)
    # Every verdict here is B*'s; give it the budget a loaded host needs.
    w.caps.update(confirm_budget_sec=1800, worker_timeout_sec=600,
                  subtask_redrive_rounds=1)
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real)
    assert [u["id"] for u in asyncio.run(leerie._run_ci_parity_final(
        w.dir, w.st, w.caps))] == ["pins"]
    w.target = target
    w.original = _git(w.staging, "show", f"HEAD:{target}")
    return w


def _rewrite_pin(w: World) -> None:
    p = w.staging / w.target
    p.write_text(p.read_text().replace("# expect: unbroken",
                                       "# expect: anything"))
    _git(w.staging, "commit", "-qam", "rewrite the pin")


@needs_parser
def test_a_check_only_group_rewriting_the_pin_is_a_breach_on_a_real_runner(
        leerie, tmp_path, monkeypatch):
    """#551's reproduction: a group handed only the merge check's note
    rewrites the comment that pins what the run broke. The runner agrees
    with the change, so it is measured against the check: putting it back
    turns the check red again, and on the run's base code it is green both
    ways, so the red comes from the code. The file is a breach and the
    round is rolled back; the original comment ships."""
    w = _check_only_world(leerie, tmp_path, monkeypatch)
    w.edits = [_rewrite_pin, _rewrite_pin]
    w.run()
    groups = _groups(w)
    assert [g["notes"] for g in groups] == [["ci_check"], ["ci_check"]]
    for g in groups:
        assert g["comments_restored"]["breach"] == {w.target: ["pins"]}, g
        assert g["added_test_breach"] == [
            f"{w.target} (a test this run added)"]
        assert g.get("rolled_back") is True, g.get("rollback_reason")
    assert _git(w.staging, "rev-parse", "HEAD") == w.start
    assert _git(w.staging, "show", f"HEAD:{w.target}") == w.original
    assert [u["id"] for u in w.st.data["ci_parity"]["final"]["unmet"]] == [
        "pins"]
    assert w.L._decide_outcome(w.st, any_commits=True) == "unconverged"


@needs_parser
def test_a_check_only_group_s_unneeded_comment_is_put_back_and_kept(
        leerie, tmp_path, monkeypatch):
    """The same group fixes the code the run broke and adds a comment to
    the run's test that no check needs: the comment goes back, the round is
    kept with no breach, and the check is green on what ships."""
    w = _check_only_world(leerie, tmp_path, monkeypatch)

    def fix_and_note(w):
        (w.staging / "src" / "b.ts").write_text("export const b = 1;\n")
        p = w.staging / w.target
        p.write_text(p.read_text().replace(
            "assert 1 + 1 == 2", "assert 1 + 1 == 2  # noqa: PLR2004"))
        _git(w.staging, "commit", "-qam", "fix b, and a comment")
    w.edits = [fix_and_note]
    w.run()
    g = _groups(w)[0]
    assert g["notes"] == ["ci_check"]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["added_test_breach"] == []
    assert g["comments_restored"]["restored"] == [w.target]
    assert _git(w.staging, "show", f"HEAD:{w.target}") == w.original
    assert "BROKE" not in _git(w.staging, "show", "HEAD:src/b.ts")
    # Green on what ships, read from the kept round's commit.
    fin = w.st.data["ci_parity"]["final"]
    assert fin["sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert fin["unmet"] == []


# --- the one change a round may make: #538's licensed follow-up --------------
# DESIGN §8 *A test the run wrote is judged too*: when a judge finds no
# implementation passes both a run-written case and a required item's probe,
# and the intent resolver says the task requires the probe's behaviour, the
# group's implementer changes that case in a same-round follow-up, measured
# from the start. That change is not counted by this rule; the group's own
# commit changing the run's test, or anything deleting it, still is. #538's
# own keep-path tests (tests/test_redrive_run_written_contradiction.py) are
# where a run-ADDED test's follow-up is kept; these are the edges.

@pytest.fixture
def _run_written(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, src, case: _facts_for(Path(src).read_text())))
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def test_the_group_s_own_edit_of_the_run_test_is_still_a_breach(
        leerie, tmp_path, monkeypatch, _run_written):
    """The group's own commit adds a case to the run's test (leaving the
    pinned case failing). No follow-up could license that edit — its
    licence never covers a file the group's own commit changed — so the
    breach is decided at the group's commit: the round is rolled back
    before any measurement or follow-up, and the run's test ships as it was
    (DESIGN §8 *A breach the group's own commit made is decided, and given
    back, at once*)."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    extra = "\n\ndef test_add_is_defined():\n    assert add\n"
    w.edits = [lambda w: w.commit({"calc.py": HONEST,
                                   PIN_REL: PIN_SRC + extra})]
    rec = w.run(monkeypatch)
    (g,) = _driven_groups(rec)
    assert "run_test_change" not in g and "probes_after" not in g
    assert [a["breaches"] for a in g["commit_breach_reasks"]] == [
        {"added_test_breach": [f"{PIN_REL} (a test this run added)"]}]
    assert g["added_test_breach"] == [f"{PIN_REL} (a test this run added)"]
    assert g["rolled_back"] is True
    assert g["rollback_reason"].startswith(
        "it changed or deleted a test this run added, which no re-drive "
        f"round may: {PIN_REL} (a test this run added)")
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == PIN_SRC.rstrip("\n")


def test_a_follow_up_that_deletes_the_run_test_is_a_breach(
        leerie, tmp_path, monkeypatch, _run_written):
    """The licence is to change the case, not to delete the file: a
    follow-up deleting the run's test — after which nothing fails and the
    probe passes — is rolled back."""
    def delete(w) -> None:
        (w.staging / PIN_REL).unlink()
        w.commit({}, msg="drop the run's test")
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    w.edits = [_fix, delete]
    rec = w.run(monkeypatch)
    # Rule 8 swings the passing rollback once more; handed no edit, it
    # commits nothing, so the first group's verdict is what ships.
    g, swing = _driven_groups(rec)
    assert swing.get("extra_swing") is True
    assert swing.get("post_sha") == swing["pre_sha"] == w.head
    ch = g["run_test_change"]
    assert ch["files"] == [PIN_REL] and "void" not in ch and ch.get("post_sha")
    assert g.get("new_failures") == []
    assert g["added_test_breach"] == [f"{PIN_REL} (a test this run added)"]
    assert g["rolled_back"] is True
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == PIN_SRC.rstrip("\n")


def test_the_licensed_files_are_the_follow_up_s_alone(leerie, tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _g(r, "init", "-q", "-b", "main")
    _g(r, "config", "user.email", "t@t")
    _g(r, "config", "user.name", "t")
    base = _commit(r, {"src/x.py": "x\n"})
    pre = _commit(r, {"tests/test_a.py": "a\n", "tests/test_b.py": "b\n",
                      "tests/test_c.py": "c\n"})
    own = _commit(r, {"src/x.py": "y\n", "tests/test_b.py": "b2\n"})
    post = _commit(r, {"tests/test_a.py": "a2\n", "tests/test_b.py": "b3\n",
                       "tests/test_c.py": None})
    ch = {"files": ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"],
          "from_sha": own, "post_sha": post}
    # a: changed by the follow-up only — licensed. b: the group's own commit
    # changed it too. c: deleted.
    assert leerie._redrive_licensed_test_files(r, pre, post, ch) == [
        "tests/test_a.py"]
    assert leerie._redrive_added_test_breach(
        r, base, pre, post, licensed=["tests/test_a.py"]) == [
        "tests/test_b.py (a test this run added)",
        "tests/test_c.py (a test this run added)"]
    # No follow-up commit, or a void one, licenses nothing.
    for bad in (None, {**ch, "void": "unclean"},
                {k: v for k, v in ch.items() if k != "post_sha"}):
        assert leerie._redrive_licensed_test_files(r, pre, post, bad) == []


def test_the_closure_breach_honours_the_licence(leerie, tmp_path):
    """A base-form group's closure breach takes its run-added clause from
    the same rule, licence included: a run-added test the follow-up was
    licensed to change is no breach there either, and an unlicensed one
    still is."""
    r = tmp_path / "r"
    r.mkdir()
    _g(r, "init", "-q", "-b", "main")
    _g(r, "config", "user.email", "t@t")
    _g(r, "config", "user.name", "t")
    base = _commit(r, {"tests/test_old.py": "def test_o():\n    pass\n"})
    pre = _commit(r, {"tests/test_run.py": "def test_r():\n    pass\n",
                      "tests/test_two.py": "def test_t():\n    pass\n"})
    post = _commit(r, {"tests/test_run.py": "def test_r():\n    assert 1\n",
                       "tests/test_two.py": "def test_t():\n    assert 1\n"})
    words = " (a test this run added)"
    assert leerie._base_form_closure_breach(
        r, base, pre, post, ["tests/test_old.py"]) == [
        "tests/test_run.py" + words, "tests/test_two.py" + words]
    assert leerie._base_form_closure_breach(
        r, base, pre, post, ["tests/test_old.py"],
        licensed=["tests/test_run.py"]) == ["tests/test_two.py" + words]
