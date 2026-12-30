"""A change's new tests have one planned owner (DESIGN §9, #1482).

When the plan gives a change's tests to a later `change_kind: "test"`
subtask, every worker that may add tests in the change's own tree is told
that owner as data. Nothing the change's conformer commits is rolled back;
which added test files an owner's own tests replace is the owner's to say
(`tests/test_superseded_tests_removed.py`).

The producer-side tests drive the real `_run_conformance_phase` over a real
git worktree (the `env` fixture of `test_run_conformance_phase`), with only
the conformer worker and the measurement stubbed; the owner-side tests drive
the real `_settle_subtask` over a tree `scripts/new-worktree.sh` made (the
`env` fixture of `test_coverage_redrive`, here `owner_env`), with only the
implementer and the conformance phase stubbed.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from tests.test_run_conformance_phase import (  # noqa: F401  (fixture)
    _clean_result, _run, _stub_measure_axes, _stub_run_conformer, env)


def _write_plan(run_dir: Path, subtasks: dict) -> None:
    (run_dir / "plan.json").write_text(json.dumps(
        {"task": "x", "waves": [], "subtasks": subtasks}))


_FIX = {"change_kind": "fix", "title": "Fix f", "depends_on": [],
        "requires": [], "provides": ["f-fixed"]}
_OWNER = {"change_kind": "test", "title": "Test f end to end",
          "success_criteria_seed": "f returns None for every caller",
          "files_likely_touched": ["test_src.py"],
          "depends_on": ["t1"], "requires": [], "provides": []}


def _head(tree: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree,
                          capture_output=True, text=True).stdout.strip()


def _tree_files(tree: Path) -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=tree, capture_output=True,
                          text=True).stdout.split()


def _add_test(wt: Path) -> None:
    (wt / "test_src_extra.py").write_text(
        "from src import f\n\ndef test_f():\n    assert f() is None\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "conformer: test f"], cwd=wt)


def _add_doc(wt: Path) -> None:
    (wt / "README.md").write_text("# repo\n\nf() returns None.\n")
    _run(["git", "add", "-A"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "conformer: document f"], cwd=wt)


def _tests_result(path: str = "test_src_extra.py") -> dict:
    return _clean_result(file_updates=[
        {"kind": "tests", "path": path, "reason": "covers f"}])


# --- who owns a change's tests ---------------------------------------------

def test_owners_are_direct_test_successors_by_either_edge(env):
    c, run_dir, st = env["leerie"], env["run_dir"], env["st"]
    _write_plan(run_dir, {
        "t1": _FIX,
        # depends_on edge
        "t2": _OWNER,
        # requires -> provides edge
        "t3": {"change_kind": "test", "title": "Test via tag",
               "depends_on": [], "provides": [],
               "requires": [{"tag": "f-fixed", "extent": "in_plan"}]},
        # a dependent that is not a test subtask
        "t4": {"change_kind": "fix", "title": "Use f", "depends_on": ["t1"],
               "requires": [], "provides": ["g"]},
        # a test subtask downstream only through t4: not a direct owner
        "t5": {"change_kind": "test", "title": "Test g", "depends_on": ["t4"],
               "requires": [], "provides": []},
        # a test subtask with no edge to t1
        "t6": {"change_kind": "test", "title": "Unrelated", "depends_on": [],
               "requires": [], "provides": []},
    })
    owners = c._planned_test_owners(run_dir, "t1", st)
    assert [o["id"] for o in owners] == ["t2", "t3"]
    assert owners[0] == {"id": "t2", "title": "Test f end to end",
                         "success_criteria_seed":
                             "f returns None for every caller",
                         "files_likely_touched": ["test_src.py"]}
    assert [o["id"] for o in c._planned_test_owners(run_dir, "t4", st)] \
        == ["t5"]
    assert c._planned_test_owners(run_dir, "t2", st) == []


def test_an_owner_that_settled_without_delivering_owns_nothing(env):
    c, run_dir, st = env["leerie"], env["run_dir"], env["st"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    for status, owned in (("failed", False), ("blocked", False),
                          ("unconverged", False),
                          ("accepted_external", False),
                          ("in_progress", True), ("complete", True)):
        st.data["subtask_status"] = {"t2": status}
        assert bool(c._planned_test_owners(run_dir, "t1", st)) is owned, \
            status


# --- the workers that may add tests are told -------------------------------

def test_conformer_prompt_names_the_owner(env, monkeypatch):
    c, run_dir = env["leerie"], env["run_dir"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    prompts: list[str] = []

    async def _claude_p(*, user_prompt, **_kw):
        prompts.append(user_prompt)
        raise c.WorkerError("stop here")

    async def _no_views(*_a, **_kw):
        return None
    monkeypatch.setattr(c, "claude_p", _claude_p)
    monkeypatch.setattr(c, "_make_peer_views", _no_views)
    asyncio.run(c._run_conformer(
        "t1", run_dir, str(env["worktree"]), env["caps"], env["st"],
        env["models"], {"conformer": None}, rules_files=[], blt_results={},
        blt_scope="scoped", diff_base=env["run_branch"]))
    assert len(prompts) == 1
    block = prompts[0].split("PLANNED_TEST_OWNERS:", 1)[1]
    owner = json.loads(block.splitlines()[1])
    assert owner["id"] == "t2"
    assert owner["title"] == "Test f end to end"
    assert owner["success_criteria_seed"] == "f returns None for every caller"


def test_implementer_prompt_names_the_owner_and_only_when_there_is_one(env):
    c, run_dir, st, caps = env["leerie"], env["run_dir"], env["st"], \
        env["caps"]
    _write_plan(run_dir, {"t1": _FIX, "t2": _OWNER})
    up = "\n".join(c._implementer_base_prompt("t1", run_dir, caps, st,
                                              cwd_line="cwd"))
    owner = json.loads(up.split("PLANNED_TEST_OWNERS:", 1)[1].splitlines()[1])
    assert owner["id"] == "t2"
    # The owner itself has no test owner downstream: no block.
    up2 = "\n".join(c._implementer_base_prompt("t2", run_dir, caps, st,
                                               cwd_line="cwd"))
    assert "PLANNED_TEST_OWNERS" not in up2


# --- the change's conformer: nothing rolled back, duplicates recorded --------

def _conform(env, results, commits, caps=None):
    c = env["leerie"]
    _stub_measure_axes(c, {})
    state = _stub_run_conformer(c, results, commits=commits)
    res, warnings, blocked = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        caps or env["caps"], env["st"], env["models"], env["efforts"]))
    return res, warnings, state


def _blob(tree: Path, path: str) -> str:
    return subprocess.run(["git", "rev-parse", f"HEAD:{path}"], cwd=tree,
                          capture_output=True, text=True).stdout.strip()


def _commit_files(tree: Path, files: dict[str, str], msg: str) -> None:
    for rel, text in files.items():
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text)
    _run(["git", "add", "-A"], cwd=tree)
    _run(["git", "commit", "-q", "-m", msg], cwd=tree)


_OWNER_IN_TESTS = dict(_OWNER, files_likely_touched=["tests/test_new.py"])


def test_a_fixture_an_existing_tests_repair_needs_is_kept(env):
    """The review's mode-2 reproduction: the implementer broke
    tests/test_existing.py and the repair needs a new fixture. With a planned
    owner the fixture is kept and the phase ends in one round, as it does
    with none. Before the fix every round was rolled back."""
    wt = env["worktree"]
    _commit_files(wt, {"tests/test_existing.py": "def test_e():\n    pass\n"},
                  "implementer: break the existing test")
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER_IN_TESTS})

    def _repair(tree: Path) -> None:
        _commit_files(tree, {
            "tests/fixtures/data.json": '{"rows": [1]}\n',
            "tests/conftest.py": "import json\n",
            "tests/__init__.py": "",
            "tests/test_existing.py":
                "import json\n\ndef test_e():\n    assert json\n"},
            "conformer: repair the existing test")

    res, warnings, state = _conform(
        env, [_tests_result("tests/test_existing.py")], {0: _repair})
    assert state["i"] == 1
    assert (wt / "tests" / "fixtures" / "data.json").read_text() \
        == '{"rows": [1]}\n'
    assert {"tests/conftest.py", "tests/__init__.py",
            "tests/fixtures/data.json"} <= set(_tree_files(wt))
    assert not res.get("conformer_repair_rolled_back")
    assert not env["st"].data.get("round_rollbacks")
    assert not [w for w in warnings if "planned test owner" in w]


def test_a_renamed_existing_test_is_no_added_test(env):
    """A rename of an existing test beside the owner's planned test file is
    kept and not recorded: before the fix `--no-renames` read it as an
    added test file and rolled the round back."""
    wt = env["worktree"]
    body = "def test_e():\n    assert 1 + 1 == 2\n" * 4
    _commit_files(wt, {"tests/test_existing.py": body}, "implementer: e")
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER_IN_TESTS})

    def _rename(tree: Path) -> None:
        _run(["git", "mv", "tests/test_existing.py",
              "tests/test_renamed.py"], cwd=tree)
        _run(["git", "commit", "-q", "-m", "conformer: rename"], cwd=tree)

    res, _warnings, state = _conform(
        env, [_tests_result("tests/test_renamed.py")], {0: _rename})
    assert state["i"] == 1
    assert (wt / "tests" / "test_renamed.py").read_text() == body
    assert not env["st"].data.get("round_rollbacks")


def test_on_the_last_round_too_the_rounds_fixes_are_kept(env):
    """With one round, the round that adds the duplicate also keeps its
    doc fix: before the fix the last round's other fixes were lost."""
    wt = env["worktree"]
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER})

    def _doc_and_test(tree: Path) -> None:
        _add_doc(tree)
        _add_test(tree)

    res, _warnings, state = _conform(
        env, [_tests_result()], {0: _doc_and_test},
        caps={**env["caps"], "conformance_rounds": 1})
    assert state["i"] == 1
    assert (wt / "README.md").read_text() == "# repo\n\nf() returns None.\n"
    assert "test_src_extra.py" in _tree_files(wt)
    assert not env["st"].data.get("round_rollbacks")


def test_with_no_planned_owner_nothing_is_recorded(env):
    """No regression: a change no other subtask is planned to test keeps
    the test its conformer adds, and nothing is recorded."""
    wt = env["worktree"]
    # A dependent exists, but it is not a test subtask: no owner.
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": {
        "change_kind": "fix", "title": "Use f", "depends_on": ["t1"],
        "requires": [], "provides": []}})
    res, warnings, state = _conform(env, [_tests_result()], {0: _add_test})
    assert (wt / "test_src_extra.py").read_text().endswith(
        "assert f() is None\n")
    assert not [w for w in warnings if "planned test owner" in w]
    assert state["i"] == 1


def test_an_owner_that_failed_is_no_owner(env):
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER})
    env["st"].data["subtask_status"] = {"t2": "failed"}
    res, _warnings, _state = _conform(env, [_tests_result()],
                                      {0: _add_test})
    assert "test_src_extra.py" in _tree_files(env["worktree"])


def test_an_existing_test_updated_is_not_an_added_test(env):
    """Only a new test file can be the owner's: an existing test the change
    broke is still the conformer's to update."""
    wt = env["worktree"]
    _commit_files(wt, {"test_src.py": "def test_f():\n    pass\n"},
                  "implementer: test f")
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER})

    def _tighten(tree: Path) -> None:
        _commit_files(tree, {"test_src.py": "from src import f\n\n"
                             "def test_f():\n    assert f() is None\n"},
                      "conformer: tighten")

    res, _warnings, _state = _conform(
        env, [_tests_result("test_src.py")], {0: _tighten})
    assert "assert f() is None" in (wt / "test_src.py").read_text()


def test_the_block_is_data_and_names_no_exception(env):
    """The block carries the owners only: what a worker may still add is
    its own prompt's rule, so the conformer is never told an exception its
    code check would roll back."""
    c = env["leerie"]
    block = c._format_planned_test_owners_section([
        {"id": "t2", "title": "T", "success_criteria_seed": "S",
         "files_likely_touched": []}])
    assert block.splitlines() == [
        "PLANNED_TEST_OWNERS: the plan gives this change's new tests to the "
        "subtask(s) below, which run after this one.",
        '{"files_likely_touched": [], "id": "t2", '
        '"success_criteria_seed": "S", "title": "T"}']
    assert c._format_planned_test_owners_section([]) is None


def test_the_changes_test_survives_an_owner_that_then_does_not_deliver(env):
    """Scenario 4 on the producer's side: the owner is pending while the
    change's conformer runs (it depends on the change), so the conformer's
    test must be on the branch that integrates — only the owner's own tree,
    which is never merged when the owner fails, is blocked or is accepted
    blocked, removes it (`test_superseded_tests_removed.py`). Before the fix
    the round was rolled back, and the change shipped with neither test."""
    c, wt, st = env["leerie"], env["worktree"], env["st"]
    _write_plan(env["run_dir"], {"t1": _FIX, "t2": _OWNER})
    assert [o["id"] for o in c._planned_test_owners(
        env["run_dir"], "t1", st)] == ["t2"]
    _conform(env, [_tests_result()], {0: _add_test})
    branch = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                            cwd=wt, capture_output=True, text=True
                            ).stdout.strip()
    assert branch == "leerie/subtasks/fix-001-abcdef/t1"
    shipped = subprocess.run(["git", "show", f"{branch}:test_src_extra.py"],
                             cwd=wt, capture_output=True, text=True)
    assert shipped.returncode == 0
    assert shipped.stdout.endswith("assert f() is None\n")


def test_every_added_test_case_file_counts_wherever_it_sits(env):
    """`_subtask_added_tests` over one commit adding every shape: each test
    case file proper counts, wherever it sits and whatever the plan names;
    a helper and a fixture do not, nor does a rename."""
    c, wt = env["leerie"], env["worktree"]
    _commit_files(wt, {"tests/test_old.py": "def test_o():\n    pass\n" * 4},
                  "implementer: old")
    start = _head(wt)
    _commit_files(wt, {
        "tests/test_new.py": "def test_n():\n    pass\n",
        "other/test_elsewhere.py": "def test_e():\n    pass\n",
        "tests/helpers.py": "H = 1\n",
        "tests/fixtures/rows.json": "[]\n"}, "worker: many")
    _run(["git", "mv", "tests/test_old.py", "tests/test_moved.py"], cwd=wt)
    _run(["git", "commit", "-q", "-m", "worker: rename"], cwd=wt)
    got = asyncio.run(c._subtask_added_tests(str(wt), start, None))
    assert got == {"other/test_elsewhere.py":
                       _blob(wt, "other/test_elsewhere.py"),
                   "tests/test_new.py": _blob(wt, "tests/test_new.py")}
    assert asyncio.run(c._subtask_added_tests(str(wt), "", None)) == {}
