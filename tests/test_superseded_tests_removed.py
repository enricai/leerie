"""The owner's side of *A change's new tests have one planned owner*
(DESIGN §9, #1482): a test file a predecessor's conformer added for a planned
test owner leaves with the owner's branch only when the owner settles
complete. An owner that fails or is blocked is never merged, so the change
keeps that test: it never ships with neither.

Every case runs the real `_settle_subtask` over a tree the real
`scripts/new-worktree.sh` made (the `env` fixture of `test_coverage_redrive`),
with only the implementer and the conformance phase stubbed.
"""
from __future__ import annotations

import json

from tests.conftest import _run, run_git_out
from tests.test_coverage_redrive import _commit, env  # noqa: F401  (fixture)

OWNER = "feat-001"
DUP = "src/a.onclick.test.ts"
DUP_TEXT = 'import { f } from "./a";\n// checks a selector token\n'


def _setup(env, *, owner_files=("src/a.test.ts",)) -> str:
    """plan: `fix-001` (a fix), `feat-001` (its test subtask). The run's
    tree already holds the duplicate fix-001's conformer added, recorded on
    fix-001's conformance result as the real phase records it. Returns the
    duplicate's blob."""
    (env["run_dir"] / "plan.json").write_text(json.dumps({
        "task": "x", "waves": [], "subtasks": {
            "fix-001": {"change_kind": "fix", "title": "Fix f",
                        "depends_on": [], "requires": [], "provides": []},
            OWNER: {"change_kind": "test", "title": "Test f",
                    "success_criteria_seed": "f is tested end to end",
                    "files_likely_touched": list(owner_files),
                    "depends_on": ["fix-001"], "requires": [],
                    "provides": []}}}))
    _commit(env["tree"], {DUP: DUP_TEXT}, msg="integrate fix-001")
    blob = run_git_out(env["tree"], "rev-parse", f"HEAD:{DUP}")
    env["st"].data["conformance"] = {"fix-001": {"result": {
        "owned_tests": {DUP: {"blob": blob, "owners": [OWNER]}}}}}
    env["st"].data["subtask_status"] = {"fix-001": "complete"}
    env["st"].save()
    return blob


def _settle(env, monkeypatch, *, commit: dict[str, str] | None,
            blocked: str | None = None, fail: bool = False) -> dict:
    lr = env["leerie"]

    async def _impl(sid, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        if fail:
            raise lr.WorkerError("the implementer crashed")
        if commit:
            _commit(env["tree"], commit)
        return {"subtask_id": sid, "status": "complete", "summary": "tests",
                "confidence": {"root_cause": 9.5, "solution": 9.5,
                               "basis": "ran it", "falsifiers_tested": ["x"],
                               "contradictions_reconciled": []},
                "production_evidence": {"exercised": True, "how": "ran it",
                                        "observed": "ok"}}

    async def _conf(sid, leerie_dir, worktree, subtask, caps, st, models,
                    efforts, impl_res=None):
        return ({"subtask_id": sid, "solution_defects": [],
                 "file_updates": []}, [], blocked)
    monkeypatch.setattr(lr, "_run_implementer", _impl)
    monkeypatch.setattr(lr, "_run_conformance_phase", _conf)
    caps = {**env["caps"], "failed_retries": 0}
    models = {w: "sonnet" for w in lr.WORKER_TYPES}

    async def go():
        with lr._bound_subtask(env["run_dir"], OWNER):
            return await lr._settle_subtask(OWNER, env["run_dir"], caps,
                                            env["st"], models, {})
    return _run(go())


def _files(env) -> list[str]:
    return run_git_out(env["tree"], "ls-files").split()


def _subjects(env) -> list[str]:
    return run_git_out(env["tree"], "log", "--format=%s").splitlines()


_OWN_TEST = {"src/a.test.ts": 'import { g } from "./a";\n// behaviour\n'}


def test_an_owner_that_delivers_removes_the_duplicate(env, monkeypatch):
    _setup(env)
    res = _settle(env, monkeypatch, commit=_OWN_TEST)
    assert res["status"] == "complete", res
    assert DUP not in _files(env)
    assert "src/a.test.ts" in _files(env)
    assert _subjects(env)[0] == (
        "leerie: feat-001 owns these tests; remove the duplicate(s) "
        "fix-001's conformer added")
    assert run_git_out(env["tree"], "log", "-1", "--format=%an") == "leerie"
    assert run_git_out(env["tree"], "status", "--porcelain") == ""
    assert res["conformance_warnings"][-1:] == [
        f"removed ['{DUP}']: test file(s) a predecessor's conformer added "
        "that this planned test owner's own tests replace"]


def test_an_owner_that_is_blocked_keeps_the_conformers_test(env, monkeypatch):
    """Blocked (and so accepted-blocked, which merges nothing either): the
    owner's branch is never integrated, and the change keeps its test.
    Before the fix the producer's round had already thrown it away."""
    _setup(env)
    res = _settle(env, monkeypatch, commit=_OWN_TEST,
                  blocked="strict-conformer: tests red")
    assert res["status"] == "blocked", res
    assert (env["tree"] / DUP).read_text() == DUP_TEXT
    assert not [s for s in _subjects(env) if s.startswith("leerie: ")]


def test_an_owner_that_fails_keeps_the_conformers_test(env, monkeypatch):
    _setup(env)
    res = _settle(env, monkeypatch, commit=None, fail=True)
    assert res["status"] == "failed", res
    assert (env["tree"] / DUP).read_text() == DUP_TEXT


def test_a_file_the_owner_changed_is_the_owners(env, monkeypatch):
    _setup(env)
    res = _settle(env, monkeypatch,
                  commit={DUP: DUP_TEXT + "// and the behaviour\n"})
    assert res["status"] == "complete", res
    assert (env["tree"] / DUP).read_text().endswith("// and the behaviour\n")
    assert not [s for s in _subjects(env) if s.startswith("leerie: ")]


def test_a_duplicate_for_another_owner_is_not_this_owners(env, monkeypatch):
    _setup(env)
    env["st"].data["conformance"]["fix-001"]["result"]["owned_tests"][DUP][
        "owners"] = ["feat-002"]
    res = _settle(env, monkeypatch, commit=_OWN_TEST)
    assert res["status"] == "complete", res
    assert DUP in _files(env)


def test_removal_happens_only_once(env, monkeypatch):
    """A second settle of the same owner (a resume, a re-drive) finds the
    file gone and commits nothing more."""
    _setup(env)
    _settle(env, monkeypatch, commit=_OWN_TEST)
    lr = env["leerie"]
    assert _run(lr._remove_superseded_tests(
        OWNER, env["run_dir"], str(env["tree"]), env["st"])) == []
    assert sum(s.startswith("leerie: ") for s in _subjects(env)) == 1
