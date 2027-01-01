"""*A change's new tests have one planned owner* (DESIGN §9, #1482), on the
real `_settle_subtask`: a test file a subtask's commits added is recorded
for its planned test owners whichever worker wrote it, and leaves an owner's
tree only when every case in it is new to the run, the owner's implementer
names it as replaced by its own tests, and the owner's conformance then
measures the tree without it. Where the file sits decides nothing.

Every case runs the real `_settle_subtask` over a tree the real
`scripts/new-worktree.sh` made (the `env` fixture of `test_coverage_redrive`),
with only the implementer and the conformance phase stubbed. The stubbed
conformance phase records the tree it was handed: the owner's measurements
run there. Which existing cases the run dropped is the test runner's answer,
read on the base and the tree for real through the repository's configured
test command: a stand-in vitest (`_RUNNER`) that reports each case it finds.
"""
from __future__ import annotations

import json

import pytest

from tests.conftest import _run, per_repo, run_git_out
from tests.test_coverage_redrive import _commit, env  # noqa: F401  (fixture)
from tests.vitest_stub import VITEST_CLI

# A runner that reports every case by the name it is declared with
# (`test("…"`, `it("…"`, a `#[test]` function), in the files it is handed,
# or, handed none, in every file of the tree it runs in, whatever the file
# is named — as a whole-suite run collects an inline test module too.
_RUNNER = VITEST_CLI + r'''
import json, os, pathlib, re
DECL = re.compile(r"""\b(?:test|it)\(\s*["']([^"']+)["']"""
                  r"|#\[test\]\s*fn\s+(\w+)")
if not tests:
    tests = [str(p) for p in pathlib.Path(".").rglob("*") if p.is_file()
             and not {".git", "node_modules"} & set(p.parts)]
results = []
for t in sorted(tests):
    p = pathlib.Path(t)
    text = p.read_text(errors="replace") if p.is_file() else ""
    names = [a or b for a, b in DECL.findall(text)]
    if names:
        results.append({"name": os.path.abspath(t), "status": "passed",
                        "assertionResults": [{"fullName": n,
                                              "status": "passed"}
                                             for n in names]})
if out:
    pathlib.Path(out).write_text(json.dumps({"testResults": results}))
sys.exit(0)
'''


@pytest.fixture(autouse=True)
def _runner(env, tmp_path):
    """The repository's test command is the stand-in, in every tree a
    measurement runs in: the recipe's install copies it into a view
    (`tmp_path/fake-vitest`), and the subtask tree holds it too."""
    (tmp_path / "fake-vitest").write_text(_RUNNER)
    (env["tree"] / "node_modules" / ".bin" / "vitest").write_text(_RUNNER)
    cfg = env["repo"] / ".leerie" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('test = "node_modules/.bin/vitest run"\n'
                   'test_scoped = "node_modules/.bin/vitest run '
                   '{test_files}"\n')

OWNER = "feat-001"
DUP = "src/a.onclick.test.ts"
DUP_TEXT = ('import { f } from "./a";\n'
            'test("selector holds onclick", () => {\n'
            '  expect(f()).toContain("[onclick]");\n'
            "});\n")
OWN = "src/a.test.ts"
OWN_TEXT = ('import { g } from "./a";\n'
            'test("an onclick div is a candidate", () => {\n'
            "  expect(g(div)).toBe(true);\n"
            "});\n")
CORE = "src/core.test.ts"
PARSE_CASE = ('test("parse splits a header", () => {\n'
              '  expect(parse("a: b")).toEqual(["a", "b"]);\n'
              "});\n")


def _plan(env, owner_files=(OWN,)) -> None:
    (env["run_dir"] / "plan.json").write_text(json.dumps({
        "task": "x", "waves": [], "subtasks": {
            "fix-001": {"change_kind": "fix", "title": "Fix f",
                        "depends_on": [], "requires": [], "provides": []},
            OWNER: {"change_kind": "test", "title": "Test f",
                    "success_criteria_seed": "f is tested end to end",
                    "files_likely_touched": list(owner_files),
                    "depends_on": ["fix-001"], "requires": [],
                    "provides": []}}}))


def _base(env, files: dict[str, str] | None = None) -> str:
    """The run's base: the tree's head, after `files` are committed there."""
    if files:
        _commit(env["tree"], files, msg="base")
    base = run_git_out(env["tree"], "rev-parse", "HEAD")
    env["st"].data.update(per_repo(base_sha=base, working_branch="main"))
    return base


def _integrate(env, files: dict[str, str], *, recorded: list[str],
               owners=(OWNER,)) -> None:
    """fix-001's work reaches the owner's tree; `recorded` are the files its
    settle recorded (`_record_added_tests`'s shape)."""
    _commit(env["tree"], files, msg="leerie: integrate fix-001")
    env["st"].data["added_tests"] = {"fix-001": {
        p: {"blob": run_git_out(env["tree"], "rev-parse", f"HEAD:{p}"),
            "owners": list(owners)} for p in recorded}}
    env["st"].data["subtask_status"] = {"fix-001": "complete"}
    env["st"].save()


def _settle(env, monkeypatch, sid=OWNER, *, commit=None, declared=None,
            blocked=None, fail=False, seen=None) -> dict:
    lr = env["leerie"]

    async def _impl(sid, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        if fail:
            raise lr.WorkerError("the implementer crashed")
        if commit:
            _commit(env["tree"], commit)
        out = {"subtask_id": sid, "status": "complete", "summary": "tests",
               "confidence": {"root_cause": 9.5, "solution": 9.5,
                              "basis": "ran it", "falsifiers_tested": ["x"],
                              "contradictions_reconciled": []},
               "production_evidence": {"exercised": True, "how": "ran it",
                                       "observed": "ok"}}
        if declared is not None:
            out["superseded_tests"] = declared
        return out

    async def _conf(sid, leerie_dir, worktree, subtask, caps, st, models,
                    efforts, impl_res=None):
        if seen is not None:
            seen.append(run_git_out(worktree, "ls-files").split())
        return ({"subtask_id": sid, "solution_defects": [],
                 "file_updates": []}, [], blocked)
    monkeypatch.setattr(lr, "_run_implementer", _impl)
    monkeypatch.setattr(lr, "_run_conformance_phase", _conf)
    caps = {**env["caps"], "failed_retries": 0}
    models = {w: "sonnet" for w in lr.WORKER_TYPES}

    async def go():
        with lr._bound_subtask(env["run_dir"], sid):
            return await lr._settle_subtask(sid, env["run_dir"], caps,
                                            env["st"], models, {})
    return _run(go())


def _files(env) -> list[str]:
    return run_git_out(env["tree"], "ls-files").split()


def _subjects(env) -> list[str]:
    return run_git_out(env["tree"], "log", "--format=%s").splitlines()


def _leerie_commits(env) -> list[str]:
    return [s for s in _subjects(env) if s.startswith("leerie: ")
            and "integrate" not in s]


# --- the #1482 duplicate: still removed, and measured without it -----------

def test_a_declared_duplicate_of_new_cases_leaves_before_the_owner_is_measured(
        env, monkeypatch):
    """#1482's shape: fix-001 added a test of the token, the owner wrote the
    behavioural test and names the duplicate. It leaves in one commit of
    leerie's, BEFORE the owner's conformance, which measures the tree
    without it."""
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    seen: list[list[str]] = []
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP],
                  seen=seen)
    assert res["status"] == "complete", res
    assert DUP not in _files(env) and OWN in _files(env)
    assert len(seen) == 1 and DUP not in seen[0] and OWN in seen[0]
    assert _leerie_commits(env) == [
        "leerie: feat-001's tests replace these; remove the test file(s) "
        "fix-001 added"]
    assert run_git_out(env["tree"], "log", "-1", "--format=%an") == "leerie"
    assert run_git_out(env["tree"], "status", "--porcelain") == ""
    assert res["conformance_warnings"][0] == (
        f"removed ['{DUP}']: test file(s) a plan predecessor added that this "
        "planned test owner's own tests replace, every case in them new to "
        "the run")


def test_an_owner_test_reading_the_removed_file_is_measured_without_it(
        env, monkeypatch):
    """The owner's test imports from the duplicate it names. The removal is
    before the owner's conformance, so the tree its measurements run on —
    the one that ships — is the one without the file, and its red is seen
    there. Before the fix the removal came after the last measurement, and
    the measured tree still held the file."""
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    seen: list[list[str]] = []
    reads = {OWN: 'import { helper } from "./a.onclick.test";\n' + OWN_TEXT}
    _settle(env, monkeypatch, commit=reads, declared=[DUP], seen=seen)
    assert seen == [_files(env)]
    assert DUP not in seen[0]


# --- moved existing cases: never removed -------------------------------------

def test_existing_cases_moved_into_a_new_file_are_never_removed(
        env, monkeypatch):
    """Review 2's reproduction: the base's core test holds the parse cases;
    fix-001 moves them (an addition and an edit, no rename) into a new file
    beside the owner's planned one, editing the import. Even named by the
    owner, the file holds cases that existed in the base, so it stays.
    Before the fix it was removed, and existing coverage of parse was gone."""
    _plan(env, owner_files=("src/new.test.ts",))
    _base(env, {CORE: 'import { parse } from "./core";\n' + PARSE_CASE
                + 'test("core runs", () => {});\n'})
    moved = "src/parser.test.ts"
    _integrate(env, {CORE: 'import { run } from "./core";\n'
                           'test("core runs", () => {});\n',
                     moved: 'import { parse } from "./parser";\n'
                            + PARSE_CASE}, recorded=[moved])
    # What the directory form recorded for the same commit (its conformer
    # result's `owned_tests`, the file beside the owner's planned one): that
    # form removed it on the owner's delivery. Nothing reads it now.
    env["st"].data["conformance"] = {"fix-001": {"result": {"owned_tests": {
        moved: env["st"].data["added_tests"]["fix-001"][moved]}}}}
    env["st"].save()
    res = _settle(env, monkeypatch,
                  commit={"src/new.test.ts": OWN_TEXT}, declared=[moved])
    assert res["status"] == "complete", res
    assert (env["tree"] / moved).read_text().endswith(PARSE_CASE)
    assert not _leerie_commits(env)
    assert res["conformance_warnings"][0] == (
        f"kept ['{moved}']: named in superseded_tests but no test file a plan "
        "predecessor added for this owner, unchanged and with every case new "
        "to the run")


def test_a_whole_existing_file_moved_is_never_new(env, monkeypatch):
    """A rename git does not see (the file moved and edited past its
    similarity): every line it keeps was removed from the base's file."""
    _plan(env)
    _base(env, {CORE: 'import { parse } from "./core";\n' + PARSE_CASE})
    run_git_out(env["tree"], "rm", "-q", CORE)
    moved = "src/headers.test.ts"
    _integrate(env, {moved: 'import { parse } from "./headers";\n'
                            '// moved\n' + PARSE_CASE}, recorded=[moved])
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[moved])
    assert moved in _files(env)
    assert res["status"] == "complete", res


def test_an_existing_case_moved_out_of_a_source_file_is_never_new(
        env, monkeypatch):
    """Review 3's reproduction: the base's case is inline in a source file
    (a test module inside it, as many languages keep tests), not in a file
    named like a test. fix-001 strips it from the source and adds it to a
    new test file; the owner names that file. Its case existed in the base,
    so it stays. Before the fix only test-shaped base files were read for
    what the run removed, the source file's case was invisible, and the
    only copy of an existing case was removed."""
    _plan(env, owner_files=("tests/new_test.rs",))
    src = "src/core.rs"
    inline = ("#[cfg(test)]\n"
              "mod tests {\n"
              "    use super::*;\n"
              "    #[test]\n"
              "    fn parse_splits_a_header() {\n"
              '        assert_eq!(parse("a: b"), ("a", "b"));\n'
              "    }\n"
              "}\n")
    _base(env, {src: "pub fn parse(s: &str) -> (&str, &str) {\n"
                     '    s.split_once(": ").unwrap()\n'
                     "}\n" + inline})
    moved = "tests/parser_test.rs"
    _integrate(env, {src: "pub fn parse(s: &str) -> (&str, &str) {\n"
                          '    s.split_once(": ").unwrap()\n'
                          "}\n",
                     moved: "use crate_under_test::parse;\n"
                            + inline.replace("    use super::*;\n", "")},
               recorded=[moved])
    res = _settle(env, monkeypatch,
                  commit={"tests/new_test.rs": "#[test]\nfn owner_case() "
                          "{ assert!(true); }\n"},
                  declared=[moved])
    assert res["status"] == "complete", res
    assert (env["tree"] / moved).read_text().count(
        "fn parse_splits_a_header()") == 1
    assert not _leerie_commits(env)
    assert res["conformance_warnings"][0] == (
        f"kept ['{moved}']: named in superseded_tests but no test file a plan "
        "predecessor added for this owner, unchanged and with every case new "
        "to the run")


def test_existing_cases_moved_with_every_line_rewritten_are_never_removed(
        env, monkeypatch):
    """#1555: fix-001 moves the base's parse cases into a new file and
    rewrites every line on the way — the subject renamed, `test(` turned
    into `it(`, each case renamed, the assertions and the import rewritten
    — so the file shares no line with anything the run removed. The owner
    names it. Its cases descend from the base's, which the run dropped from
    the core test, so it stays. Before the fix no line of it was one the run
    removed, it read as new, and it was removed."""
    _plan(env, owner_files=("src/new.test.ts",))
    _base(env, {CORE: 'import { parse } from "./core";\n' + PARSE_CASE
                + 'test("core runs", () => {});\n'})
    moved = "src/header-split.test.ts"
    rewritten = ('import { splitHeader as split } from "./headers";\n'
                 'it("divides one header line at its colon", () => {\n'
                 '  const [k, v] = split("a: b");\n'
                 '  expect(k).toBe("a"); expect(v).toBe("b");\n'
                 "});\n")
    _integrate(env, {CORE: 'import { run } from "./core";\n'
                           'test("core runs", () => {});\n',
                     moved: rewritten}, recorded=[moved])
    res = _settle(env, monkeypatch,
                  commit={"src/new.test.ts": OWN_TEXT}, declared=[moved])
    assert res["status"] == "complete", res
    assert (env["tree"] / moved).read_text() == rewritten
    assert not _leerie_commits(env)
    assert res["conformance_warnings"][0] == (
        f"kept ['{moved}']: named in superseded_tests but no test file a plan "
        "predecessor added for this owner, unchanged and with every case new "
        "to the run")


def test_an_edit_that_keeps_every_existing_case_leaves_the_duplicate_removable(
        env, monkeypatch):
    """The other side of #1555's rule: what decides is a dropped case, never
    an edited line. fix-001 changes the source, rewrites the core test's
    assertion and import while keeping its cases, and adds a duplicate of
    new cases; the owner names the duplicate. No existing case is gone, so
    it leaves."""
    _plan(env)
    _base(env, {CORE: 'import { parse } from "./core";\n' + PARSE_CASE})
    _integrate(env, {"src/a.ts": "export const f = () => 1;\n",
                     CORE: PARSE_CASE.replace(
                         'toEqual(["a", "b"])', 'toStrictEqual(["a", "b"])'),
                     DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP])
    assert res["status"] == "complete", res
    assert DUP not in _files(env) and OWN in _files(env)
    assert _leerie_commits(env) == [
        "leerie: feat-001's tests replace these; remove the test file(s) "
        "fix-001 added"]


def test_no_runner_answer_removes_nothing(env, monkeypatch):
    """With no test command to ask which existing cases the run kept, no
    file is shown new: the duplicate stays."""
    (env["repo"] / ".leerie" / "config.toml").write_text("")
    _plan(env)
    _base(env, {CORE: 'import { parse } from "./core";\n' + PARSE_CASE})
    _integrate(env, {"src/a.ts": "export const f = () => 1;\n",
                     DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP])
    assert res["status"] == "complete", res
    assert (env["tree"] / DUP).read_text() == DUP_TEXT
    assert not _leerie_commits(env)


# --- the owner decides, not the directory -----------------------------------

def test_a_duplicate_the_owner_does_not_name_stays(env, monkeypatch):
    """Beside the owner's planned file, new cases, but not named: kept.
    Before the fix its directory alone removed it."""
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT})
    assert res["status"] == "complete", res
    assert (env["tree"] / DUP).read_text() == DUP_TEXT
    assert not _leerie_commits(env)


def test_a_named_file_anywhere_is_removed_when_its_cases_are_new(
        env, monkeypatch):
    """The implementer variant's shape: the owner added its case to an
    existing file elsewhere and names the earlier subtask's new file, in
    another directory from anything it planned."""
    _plan(env, owner_files=("other/spec.test.ts",))
    _base(env)
    elsewhere = "src/scripts/header-echo.test.ts"
    _integrate(env, {elsewhere: DUP_TEXT}, recorded=[elsewhere])
    res = _settle(env, monkeypatch, commit={
        "src/old.test.ts": 'import { f } from "./a";\n' + OWN_TEXT},
        declared=[elsewhere])
    assert res["status"] == "complete", res
    assert elsewhere not in _files(env)


def test_a_file_the_owner_changed_is_the_owners(env, monkeypatch):
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, commit={DUP: DUP_TEXT + "// more\n"},
                  declared=[DUP])
    assert res["status"] == "complete", res
    assert (env["tree"] / DUP).read_text().endswith("// more\n")
    assert not _leerie_commits(env)


def test_a_file_recorded_for_another_owner_is_not_this_owners(
        env, monkeypatch):
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP], owners=("feat-002",))
    _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP])
    assert DUP in _files(env)


def test_an_owner_that_fails_keeps_the_predecessors_test(env, monkeypatch):
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, fail=True)
    assert res["status"] == "failed", res
    assert (env["tree"] / DUP).read_text() == DUP_TEXT


def test_a_blocked_owner_does_not_settle_complete(env, monkeypatch):
    """Blocked after its measurement (strict conformer): it does not settle
    complete, and only a complete subtask is integrated, so its tree — the
    removal with it — never reaches the run branch, which keeps fix-001's
    test."""
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    res = _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP],
                  blocked="strict-conformer: tests red")
    assert res["status"] == "blocked", res
    assert env["st"].data["subtask_status"][OWNER] != "complete"


def test_removal_happens_only_once(env, monkeypatch):
    _plan(env)
    _base(env)
    _integrate(env, {DUP: DUP_TEXT}, recorded=[DUP])
    _settle(env, monkeypatch, commit={OWN: OWN_TEXT}, declared=[DUP])
    lr = env["leerie"]
    assert _run(lr._remove_superseded_tests(
        OWNER, env["run_dir"], str(env["tree"]), env["st"], env["caps"],
        [DUP])) \
        == ([], [DUP])
    assert len(_leerie_commits(env)) == 1


# --- the change's side: every worker's added test is recorded ----------------

def test_a_test_file_the_implementer_added_is_recorded_for_the_owner(
        env, monkeypatch):
    """The implementer variant (#1482's comment): the change's IMPLEMENTER
    commits a new test file and no conformer adds anything. Settling
    complete records it for the planned owner, with its blob, so the owner
    can name it. Before the fix only conformer rounds were recorded."""
    (env["run_dir"] / "plan.json").write_text(json.dumps({
        "task": "x", "waves": [], "subtasks": {
            OWNER: {"change_kind": "fix", "title": "Fix f",
                    "depends_on": [], "requires": [],
                    "provides": ["f-fixed"]},
            "test-001": {"change_kind": "test", "title": "Test f",
                         "depends_on": [], "provides": [],
                         "requires": [{"tag": "f-fixed",
                                       "extent": "in_plan"}]}}}))
    _base(env)
    res = _settle(env, monkeypatch, commit={
        "src/a.ts": "export const f = () => 1;\n",
        "src/a.echo.test.ts": DUP_TEXT,
        "src/fixtures/rows.json": "[]\n"})
    assert res["status"] == "complete", res
    assert env["st"].data["added_tests"] == {OWNER: {"src/a.echo.test.ts": {
        "blob": run_git_out(env["tree"], "rev-parse",
                            "HEAD:src/a.echo.test.ts"),
        "owners": ["test-001"]}}}


def test_with_no_planned_owner_nothing_is_recorded(env, monkeypatch):
    _plan(env)
    _base(env)
    (env["run_dir"] / "plan.json").write_text(json.dumps({
        "task": "x", "waves": [], "subtasks": {
            OWNER: {"change_kind": "fix", "title": "Fix f", "depends_on": [],
                    "requires": [], "provides": []}}}))
    _settle(env, monkeypatch, commit={"src/a.echo.test.ts": DUP_TEXT})
    assert not env["st"].data.get("added_tests")
