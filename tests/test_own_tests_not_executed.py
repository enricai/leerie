"""A subtask's own tests that did not run are no evidence for it (DESIGN §9
*A subtask's own tests that did not run are no evidence for it*; #1135).

A scoped test form can drop setup the canonical command performs, as a
package manager's pre-script does. The subtask's new tests then skip, and
the run exits 0, or red on another file's failure, which a red base excuses.
Live: a test subtask's 4 new database-backed tests all skipped (`4 skipped
(46)`, exit 1), the base was red on `tests`, and the subtask settled
`complete` with its own tests never executed.

Here the canonical command's setup is an environment variable the scoped
form does not set, and the subtask's new test skips without it, as a test
whose database was never created does. Everything runs on the real path:
real git, real pytest, `_run_conformance_phase` → `_measure_axes` →
`_measure_blt` → the confined run → the runner's JUnit report. Only the
conformer is stubbed, and it changes nothing.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import relocate_into_run_repo
from tests.conftest import run_git_cwd_first_stdout as _git

RUN_ID = "fix-001-abcdef"
SID = "t1"
PYTEST = "python3 -m pytest -q -p no:cacheprovider"
SETUP_VAR = "LEERIE_FIXTURE_SETUP_DONE"
CANONICAL = f"{SETUP_VAR}=1 {PYTEST} tests"
SCOPED = f"{PYTEST} {{test_files}}"
# The base's own test: runs whatever the setup.
BASE_TEST = "def test_base():\n    assert True\n"
# The subtask's new test: it runs only once the setup has run, as a test
# whose database a pre-script creates.
NEEDS_SETUP = (
    "import os\nimport pytest\n\n\n"
    f"@pytest.mark.skipif(not os.environ.get({SETUP_VAR!r}),\n"
    "                    reason='the test database was never created')\n"
    "def test_against_the_database():\n    assert True\n")
# Another file in the run that fails: the run exits red, as the live run's
# did, and a red base would excuse a measured red.
FAILING_ELSEWHERE = "def test_elsewhere():\n    assert False\n"


@pytest.fixture(autouse=True)
def _restore_run_conformer(leerie):
    original = leerie._run_conformer
    yield
    leerie._run_conformer = original


def _world(leerie, tmp_path, monkeypatch, *, canonical: str = CANONICAL,
           extra: dict[str, str] | None = None,
           red_base: bool = False) -> dict:
    """A repository whose canonical test command performs a setup its
    declared scoped form drops, and one subtask whose implementer added a
    test that runs only after that setup."""
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)

    async def no_claude(*a, **k):
        raise AssertionError("claude_p must not be reached")
    monkeypatch.setattr(leerie, "claude_p", no_claude)
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "config.toml").write_text(
        f"test = {json.dumps(canonical)}\n"
        f"test_scoped = {json.dumps(SCOPED)}\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_base.py").write_text(BASE_TEST)
    (repo / ".gitignore").write_text(
        ".leerie/runs/\n__pycache__/\n.pytest_cache/\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    run_branch = f"leerie/runs/{RUN_ID}"
    _git(repo, "checkout", "-qb", run_branch)

    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / RUN_ID
    for d in ("subtasks", "criteria", "logs"):
        (run_dir / d).mkdir(parents=True)
    leerie._run_worktrees(run_dir).mkdir()
    worktree = leerie._subtask_worktree_path(run_dir, SID)
    _git(repo, "worktree", "add", "-q", "-b",
         f"leerie/subtasks/{RUN_ID}/{SID}", str(worktree), run_branch)
    files = {"tests/test_against_the_database.py": NEEDS_SETUP,
             **(extra or {})}
    for rel, text in files.items():
        (worktree / rel).write_text(text)
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-qm", "implementer: add the tests")
    subtask = {"id": SID, "files_likely_touched": sorted(files)}
    (run_dir / "subtasks" / f"{SID}.json").write_text(json.dumps(subtask))

    st = leerie.State(leerie_root, RUN_ID)
    st.data = {"task": "x", "answers": {"source_of_truth": "codebase"}}
    st.save()
    relocate_into_run_repo(leerie, st)
    if red_base:
        # The base is red on `tests`: a measured red there is excused as
        # pre-existing, as the live run's was.
        leerie._repo_record(st.data).setdefault("conformance", {})[
            "_baseline"] = {"red_axes": ["tests"]}
        st.save()
    return {"st": st, "run_dir": run_dir, "worktree": worktree,
            "subtask": subtask,
            "caps": {**leerie.DEFAULT_CAPS, "conformance_rounds": 1}}


def _clean_conformer(leerie) -> list[int]:
    """A conformer that changes nothing and reports nothing left."""
    calls: list[int] = []

    async def stub(sid, leerie_dir, worktree, caps, st, models, efforts,
                   **_kw):
        calls.append(1)
        return {"subtask_id": sid, "rules_files_read": [],
                "rule_violations_fixed": [], "rule_violations_residual": [],
                "docs_updates": [], "tests_updates": [],
                "summary": "nothing to do"}
    leerie._run_conformer = stub
    return calls


def _phase(leerie, w: dict):
    _clean_conformer(leerie)
    models = {k: "sonnet" for k in leerie.WORKER_TYPES}
    return asyncio.run(leerie._run_conformance_phase(
        SID, w["run_dir"], str(w["worktree"]), w["subtask"], w["caps"],
        w["st"], models, {}))


def _scoped_only(leerie, w: dict) -> dict:
    """The subtask's scoped tests run alone, as `_measure_axes` gives it."""
    own = leerie._own_test_files(
        ["tests/test_against_the_database.py"], w["worktree"], None)
    cmd = f"{PYTEST} tests/test_against_the_database.py"
    return asyncio.run(leerie._measure_axes(
        str(w["worktree"]), {"tests": cmd}, w["st"], w["caps"],
        log_path=w["run_dir"] / "logs" / "m.log", verbosity="quiet",
        label_prefix="probe", log_prefix="probe",
        own_tests=own))["tests"]


# --- the measurement --------------------------------------------------------

def test_a_scoped_run_whose_own_tests_all_skipped_is_no_verdict(
        leerie, tmp_path, monkeypatch):
    """Exit 0, every case of the subtask's own test skipped: unmeasured,
    the file named, never passed."""
    w = _world(leerie, tmp_path, monkeypatch)
    rec = _scoped_only(leerie, w)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, False, None)
    assert rec["unmeasured_reason"] == "own_tests_not_executed"
    assert rec["own_tests"] == {
        "files": ["tests/test_against_the_database.py"],
        "unexecuted": ["tests/test_against_the_database.py"]}
    assert leerie._own_tests_unexecuted(rec) == [
        "tests/test_against_the_database.py"]
    assert leerie._unmeasured_reason_text(rec) == (
        "the subtask's own tests did not run: "
        "tests/test_against_the_database.py")
    # No reader keeps it green.
    assert leerie._conformance_clean({"tests": rec}, None) is False


def test_a_red_run_a_red_base_would_excuse_is_still_no_verdict(
        leerie, tmp_path, monkeypatch):
    """The live shape: red on another file, the subtask's own tests all
    skipped, the base red on `tests`. A measured red would be excused; the
    run is no verdict for the subtask, so nothing excuses it."""
    w = _world(leerie, tmp_path, monkeypatch, extra={
        "tests/test_elsewhere.py": FAILING_ELSEWHERE})
    own = leerie._own_test_files(
        ["tests/test_against_the_database.py", "tests/test_elsewhere.py"],
        w["worktree"], None)
    rec = asyncio.run(leerie._measure_axes(
        str(w["worktree"]),
        {"tests": f"{PYTEST} tests/test_against_the_database.py "
                  "tests/test_elsewhere.py"},
        w["st"], w["caps"], log_path=w["run_dir"] / "logs" / "m.log",
        verbosity="quiet", label_prefix="probe", log_prefix="probe",
        own_tests=own))["tests"]
    assert rec["rc"] != 0
    assert rec["unmeasured_reason"] == "own_tests_not_executed"
    # The file that ran (and failed) is not unexecuted.
    assert rec["own_tests"]["unexecuted"] == [
        "tests/test_against_the_database.py"]
    red_base = {"red_axes": ["tests"]}
    assert leerie._conformance_clean({"tests": rec}, red_base) is False
    measured_red = {k: v for k, v in rec.items()
                    if k not in ("own_tests", "unmeasured_reason")}
    measured_red.update({"measured": True, "passed": False})
    # Control: the same run read as a measured red is excused by that base.
    assert leerie._conformance_clean({"tests": measured_red},
                                     red_base) is True


def test_own_tests_that_ran_are_a_verdict(leerie, tmp_path, monkeypatch):
    """Control: the same run with the setup done passes, measured."""
    w = _world(leerie, tmp_path, monkeypatch)
    monkeypatch.setenv(SETUP_VAR, "1")
    rec = _scoped_only(leerie, w)
    assert (rec["ran"], rec["measured"], rec["passed"]) == (True, True, True)
    assert "unmeasured_reason" not in rec
    assert rec["own_tests"]["unexecuted"] == []


def test_a_file_the_report_does_not_list_is_not_counted(leerie, tmp_path,
                                                         monkeypatch):
    """A test-shaped file the runner never took as one of its tests is not
    this runner's evidence: counting it would block a subtask no round can
    change."""
    cases = [{"id": "tests/test_base.py :: t", "file": "tests/test_base.py",
              "status": "passed"}]
    res = {"ran": True, "measured": True, "passed": True, "command": "c"}
    got = leerie._own_tests_verdict(res, ["e2e/flow.spec.ts"], cases)
    assert got["measured"] is True and got["passed"] is True
    assert got["own_tests"] == {"files": ["e2e/flow.spec.ts"],
                                "unexecuted": []}
    # A file that failed to load ran and failed: the tree's failure, kept
    # measured red, never "did not run".
    red = {**res, "passed": False}
    got = leerie._own_tests_verdict(red, ["tests/test_broken.py"], [
        {"id": "tests/test_broken.py :: (file failed to load)",
         "file": "tests/test_broken.py", "status": "load_error"}])
    assert (got["measured"], got["passed"]) == (True, False)
    assert got["own_tests"]["unexecuted"] == []
    # No report: the exit code is all there is.
    got = leerie._own_tests_verdict(res, ["e2e/flow.spec.ts"], None)
    assert got["passed"] is True
    assert got["own_tests"]["unexecuted"] is None


def test_a_recorded_result_serves_only_the_same_own_tests(
        leerie, tmp_path, monkeypatch):
    """A green result recorded without the subtask's own-tests check is
    measured again when the check is asked for, and then records it."""
    w = _world(leerie, tmp_path, monkeypatch)
    cmd = f"{PYTEST} tests/test_against_the_database.py"
    kw = dict(log_path=w["run_dir"] / "logs" / "m.log", verbosity="quiet",
              label_prefix="probe", log_prefix="probe")
    first = asyncio.run(leerie._measure_axes(
        str(w["worktree"]), {"tests": cmd}, w["st"], w["caps"],
        **kw))["tests"]
    assert first["passed"] is True and "own_tests" not in first
    again = asyncio.run(leerie._measure_axes(
        str(w["worktree"]), {"tests": cmd}, w["st"], w["caps"],
        own_tests=["tests/test_against_the_database.py"], **kw))["tests"]
    assert again["unmeasured_reason"] == "own_tests_not_executed"


# --- the conformance phase --------------------------------------------------

def test_the_canonical_command_measures_a_subtask_its_scoped_form_did_not(
        leerie, tmp_path, monkeypatch):
    """The scoped form drops the setup; the canonical command performs it,
    the subtask's own test runs there, and that run is the axis's."""
    w = _world(leerie, tmp_path, monkeypatch)
    res, _warnings, blocked = _phase(leerie, w)
    tests = res["tests"]
    assert tests["command"] == CANONICAL
    assert (tests["measured"], tests["passed"]) == (True, True)
    assert tests["own_tests"]["unexecuted"] == []
    assert tests["scoped_fallback"]["unexecuted"] == [
        "tests/test_against_the_database.py"]
    assert SETUP_VAR not in tests["scoped_fallback"]["command"]
    assert blocked is None


def test_own_tests_that_ran_nowhere_block_the_subtask(
        leerie, tmp_path, monkeypatch):
    """The canonical command skips them too: no evidence anywhere, so the
    subtask is blocked, not complete, without --strict-conformer, and
    with a base red on `tests` that would excuse a measured red."""
    w = _world(leerie, tmp_path, monkeypatch,
               canonical=f"{PYTEST} tests", red_base=True)
    assert not w["caps"].get("strict_conformer")
    res, warnings, blocked = _phase(leerie, w)
    assert res["tests"]["unmeasured_reason"] == "own_tests_not_executed"
    assert blocked == (
        "own tests did not run: tests/test_against_the_database.py — the "
        "subtask's tests measurement recorded every case of them skipped "
        "(fix + resume)")
    assert any("own tests did not run" in w_ for w_ in warnings)
