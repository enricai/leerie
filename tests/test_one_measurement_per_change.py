"""A test's result is measured once per change that can affect it (DESIGN §8).

Every test here runs the real `_measure_axes` over a real git repository and a
real pytest, confined as a measurement is. Only the worker (`claude_p`) is ever
stubbed. Two things are counted: how many times the command really ran
(`runs`, a spy that calls through) and which test files it named.
"""
from __future__ import annotations

import ast
import asyncio
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import relocate_into_run_repo  # noqa: E402
from tests.conftest import run_git_cwd_first_stdout  # noqa: E402
from tests.conftest import per_repo  # noqa: E402

CMD = "python3 -m pytest -q -p no:cacheprovider tests"
SCOPED = "python3 -m pytest -q -p no:cacheprovider {test_files}"

PREAMBLE = ("import os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n")


def _test_file(module: str | None, name: str, ok: str = "True") -> str:
    imp = f"import {module}\n" if module else ""
    return f"{PREAMBLE}{imp}\ndef test_{name}():\n    assert {ok}\n"


class Run:
    """A repository with `hub.py` (reached by two tests), `leaf.py` (by one)
    and `other.py`, whose one test no change here reaches, on a staging tree.
    (A test importing nothing of the product would be reached by every
    change: `tests/test_unreached_test_coupling.py`.)"""

    def __init__(self, leerie, tmp_path, monkeypatch, *, forbidden=None,
                 test_other_ok: str = "True"):
        self.leerie = leerie
        monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
        repo = tmp_path / "repo"
        (repo / "tests").mkdir(parents=True)
        (repo / ".leerie").mkdir()
        run_git_cwd_first_stdout(repo, "init", "-q", "-b", "main")
        run_git_cwd_first_stdout(repo, "config", "user.email", "t@t")
        run_git_cwd_first_stdout(repo, "config", "user.name", "t")
        (repo / ".leerie" / "config.toml").write_text(
            f'test = "{CMD}"\ntest_scoped = "{SCOPED}"\n')
        (repo / ".gitignore").write_text(".leerie/\n__pycache__/\n")
        (repo / "hub.py").write_text("H = 1\n")
        (repo / "leaf.py").write_text("L = 1\n")
        (repo / "other.py").write_text("O = 1\n")
        (repo / "data.json").write_text("{}\n")
        (repo / "tests" / "test_hub_a.py").write_text(
            _test_file("hub", "hub_a"))
        (repo / "tests" / "test_hub_b.py").write_text(
            _test_file("hub", "hub_b"))
        (repo / "tests" / "test_leaf.py").write_text(
            _test_file("leaf", "leaf", "leaf.L == 1"))
        (repo / "tests" / "test_other.py").write_text(
            _test_file("other", "other", test_other_ok))
        run_git_cwd_first_stdout(repo, "add", "-A")
        run_git_cwd_first_stdout(repo, "commit", "-qm", "base")
        base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
        run_id = "fix-001-abcdef"
        run_git_cwd_first_stdout(repo, "branch", f"leerie/runs/{run_id}")
        root = tmp_path / "state"
        self.run_dir = root / "runs" / run_id
        (self.run_dir / "logs").mkdir(parents=True)
        self.staging = leerie._staging_path(self.run_dir)
        run_git_cwd_first_stdout(repo, "worktree", "add", "-q", str(self.staging),
             f"leerie/runs/{run_id}")
        st = leerie.State(root, run_id)
        st.data = {"task": "x", **per_repo(working_branch="main"),
                   "conformance": {"_baseline": {"sha": base}},
                   "baseline_failing_ids": [], "subtask_status": {"a": "done"}}
        if forbidden:
            st.data["process_constraints"] = {"forbidden_commands": forbidden}
        st.repo_root = repo
        st.save()
        relocate_into_run_repo(leerie, st)
        self.st = st
        self.caps = {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0}
        self.runs: list[str] = []
        real = leerie._run_streaming

        async def spy(cmd, **kw):
            label = str(kw.get("label") or "")
            if "install" not in label:
                self.runs.append(" ".join(cmd))
            return await real(cmd, **kw)
        monkeypatch.setattr(leerie, "_run_streaming", spy)

    def commit(self, **files: str) -> None:
        """Write and commit; a key's `__` is `/`, its `_DOT_` a dot."""
        for name, text in files.items():
            path = self.staging / name.replace("__", "/").replace("_DOT_", ".")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        run_git_cwd_first_stdout(self.staging, "add", "-A")
        run_git_cwd_first_stdout(self.staging, "commit", "-qm", "round")

    def measure(self, label: str = "m") -> dict:
        return asyncio.run(self.leerie._measure_axes(
            str(self.staging), {"tests": self.cmd()}, self.st, self.caps,
            log_path=self.run_dir / "logs" / "m.log", verbosity="quiet",
            label_prefix=label, log_prefix=label,
            failing_ids_axes={"tests"}, carry=True))["tests"]

    def cmd(self) -> str:
        return CMD

    def ran_whole(self, c: str | None = None) -> bool:
        """The last command (or `c`) is the whole one: `CMD` is a prefix of
        every narrowed form, so never a substring test."""
        c = self.runs[-1] if c is None else c
        return c.split(CMD, 1)[-1] in ("", "'", '"') if CMD in c else False

    def ran_files(self) -> set[str]:
        """The test files named by the last command that ran."""
        return {w for w in self.runs[-1].replace("'", " ").split()
                if w.startswith("tests/test_")}

    def ledger(self) -> dict:
        return self.st.data["test_ledger"]


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    return Run(leerie, tmp_path, monkeypatch)


# --- Candidate 1: identical tree, and a failing run's report is its own -----

def test_a_failing_run_gives_its_verdict_and_its_ids_in_one_run(
        leerie, tmp_path, monkeypatch):
    """The report used to be a second whole run of the same tree: 36 minutes
    on barnacle a2a825c2, invisible in its log because it printed nothing."""
    run = Run(leerie, tmp_path, monkeypatch, test_other_ok="False")
    res = run.measure()
    assert len(run.runs) == 1
    assert res["passed"] is False
    assert res["failing_ids"] == ["tests/test_other.py :: test_other"] or (
        any("test_other" in i for i in res["failing_ids"])
        and len(res["failing_ids"]) == 1)
    assert list(res["failing_id_files"].values()) == ["tests/test_other.py"]
    # The failure is the run's own: its messages travel with it.
    assert list(res["failing_messages"]) == res["failing_ids"]


def test_an_identical_tree_is_never_measured_again(run):
    run.measure()
    n = len(run.runs)
    second = run.measure()
    assert len(run.runs) == n
    assert second["passed"] is True
    # A new commit with the same tree is the same measurement.
    run_git_cwd_first_stdout(run.staging, "commit", "-q", "--allow-empty", "-m", "empty")
    assert run.measure()["passed"] is True
    assert len(run.runs) == n


def test_the_ratchet_reads_a_tree_already_measured_without_running(run):
    """Measuring it again was 25 minutes on a2a825c2: the delivery ratchet's
    first read of the tree the final conformer had just measured."""
    res = run.measure()
    n = len(run.runs)
    got = asyncio.run(run.leerie._ratchet_test_ids(
        run.st, run.caps, str(run.staging), label="ratchet",
        log_path=run.run_dir / "logs" / "r.log"))
    assert len(run.runs) == n
    assert got["ids"] == res["failing_ids"] == []


def test_the_ratchet_carries_like_every_other_measurement(run):
    run.measure()
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    got = asyncio.run(run.leerie._ratchet_test_ids(
        run.st, run.caps, str(run.staging), label="ratchet",
        log_path=run.run_dir / "logs" / "r.log"))
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert got["ids"] == []


# --- Candidate 2: a round re-runs what its diff can reach -------------------

def test_a_leaf_change_reruns_its_tests_and_carries_the_rest(run):
    first = run.measure()
    assert "carried" not in first
    assert len(run.runs) == 1 and run.ran_whole()
    tree0 = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    tree1 = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    res = run.measure()
    assert len(run.runs) == 2
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert res["passed"] is True
    assert res["whole_command"] == CMD
    assert res["carried"] == {"files": 3, "ran": 1, "from_trees": {tree0: 3}}
    led = run.ledger()
    assert led == {tree0: dict.fromkeys(ALL, True),
                   tree1: {"tests/test_leaf.py": True}}
    assert list(led) == [tree0, tree1]


def test_a_regression_in_the_leaf_is_caught_by_the_narrowed_run(run):
    run.measure()
    run.commit(leaf_DOT_py="L = 2\n")
    res = run.measure()
    assert res["passed"] is False
    assert list(res["failing_id_files"].values()) == ["tests/test_leaf.py"]


def test_a_changed_hub_reruns_everything_it_reaches_and_no_more(run):
    run.measure()
    run.commit(hub_DOT_py="H = 2\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_hub_a.py", "tests/test_hub_b.py"}
    assert res["carried"]["files"] == 2


def test_a_change_reaching_every_test_runs_the_whole_command(run):
    run.measure()
    run.commit(leaf_DOT_py="L = 1\n#\n", hub_DOT_py="H = 2\n",
               tests__test_other_DOT_py=_test_file("other", "other", "1 == 1"))
    res = run.measure()
    assert run.ran_whole()
    assert "carried" not in res


def test_a_changed_test_file_runs_itself_and_a_new_one_too(run):
    run.measure()
    run.commit(tests__test_other_DOT_py=_test_file("other", "other", "1 == 1"),
               tests__test_new_DOT_py=_test_file(None, "new"))
    run.measure()
    assert run.ran_files() == {"tests/test_other.py", "tests/test_new.py"}


@pytest.mark.parametrize("name,text", [
    # A fixture no graph holds, new: nothing opened it on the measured tree
    # because it was not there (an edited one nothing opened is carried:
    # tests/test_unread_path_reach.py).
    ("fixture_DOT_json", '{"a": 1}\n'),
    ("package-lock_DOT_json", "{}\n"),          # a lockfile
    ("pytest_DOT_ini", "[pytest]\n"),           # runner config
    ("conftest_DOT_py", "X = 1\n"),             # reached through the runner
    ("vitest_DOT_config_DOT_ts", "export {}\n"),
    ("main_DOT_go", "package main\n"),          # a language with no graph
    ("docs__x_DOT_md", "# x\n"),                # a test may read it
    ("untested_DOT_py", "Y = 1\n"),             # reaches no test: unknowable
])
def test_a_change_nobody_can_scope_invalidates_everything(run, name, text):
    run.measure()
    before = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    run.commit(**{name: text})
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res
    # The whole measurement enters every file on this tree, last, and leaves
    # the earlier tree's results standing for a return to it (#705).
    tree = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    assert list(run.ledger()) == [before, tree]
    assert run.ledger()[tree] == dict.fromkeys(ALL, True)
    assert run.ledger()[before] == dict.fromkeys(ALL, True)


def test_a_deleted_source_file_invalidates_everything(run):
    run.measure()
    (run.staging / "leaf.py").unlink()
    run_git_cwd_first_stdout(run.staging, "add", "-A")
    run_git_cwd_first_stdout(run.staging, "commit", "-qm", "gone")
    res = run.measure()
    assert run.ran_whole()
    assert "carried" not in res


# --- A carried result: a failure re-runs, and staleness is the diff's -------

def test_a_carried_failure_is_rerun_and_still_red(leerie, tmp_path,
                                                  monkeypatch):
    """The start is clean, so its passes stand beside the failure; the red
    runs after it give the leaf beside the failure no pass (#1312)."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.measure()
    run.commit(tests__test_other_DOT_py=_test_file("other", "other", "False"))
    run.measure()
    assert run.ran_files() == {"tests/test_other.py"}
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_leaf.py", "tests/test_other.py"}
    assert res["passed"] is False
    assert any("test_other" in i for i in res["failing_ids"])
    tree = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    assert run.ledger()[tree] == {"tests/test_leaf.py": None,
                                  "tests/test_other.py": False}


def test_a_failure_the_round_fixed_stops_being_rerun(leerie, tmp_path,
                                                     monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch, test_other_ok="False")
    run.measure()
    run.commit(tests__test_other_DOT_py=_test_file("other", "other", "True"))
    assert run.measure()["passed"] is True
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    assert run.measure()["passed"] is True
    assert run.ran_files() == {"tests/test_leaf.py"}


def test_staleness_is_the_tree_diff_not_the_order_of_rounds(run):
    """A file's result on tree B is stale on any tree that differs from B
    where it reaches, however recently it passed: here the leaf's edit is
    reverted. A round counter or a "last measured" flag reads it as fresh.
    The revert gives back the start tree's leaf, whose result stands for it
    (#705); a leaf neither tree measured runs."""
    run.measure()
    a = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    run.commit(leaf_DOT_py="L = 1\n# edit\n")   # B: test_leaf measured here
    run.measure()
    run.commit(hub_DOT_py="H = 2\n")            # C: leaves test_leaf at B
    c = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    run.measure()
    assert run.ran_files() == {"tests/test_hub_a.py", "tests/test_hub_b.py"}
    run.commit(leaf_DOT_py="L = 1\n")           # D: differs from B at leaf.py
    n = len(run.runs)
    res = run.measure()
    assert run.runs[n:] == []
    assert res["carried"] == {"files": 4, "ran": 0,
                              "from_trees": {a: 2, c: 2}}
    run.commit(leaf_DOT_py="L = 1\n# other\n")  # E: no tree measured it
    run.measure()
    assert run.ran_files() == {"tests/test_leaf.py"}


def test_a_rollback_to_a_measured_tree_reuses_it(run):
    run.measure()
    good = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(leaf_DOT_py="L = 2\n")
    assert run.measure()["passed"] is False
    n = len(run.runs)
    run_git_cwd_first_stdout(run.staging, "reset", "-q", "--hard", good)
    assert run.measure()["passed"] is True
    assert len(run.runs) == n
    # Moving on from the good tree, the leaf is the one that passed: its
    # red answers only for the leaf it was measured on (#705).
    run.commit(hub_DOT_py="H = 2\n")
    assert run.measure()["passed"] is True
    assert run.ran_files() == {"tests/test_hub_a.py", "tests/test_hub_b.py"}
    # The ledger still holds the red: the broken leaf back re-runs it.
    run.commit(leaf_DOT_py="L = 2\n")
    assert run.measure()["passed"] is False
    assert run.ran_files() == {"tests/test_leaf.py"}


# --- #705: a result stands for its tree whatever was measured since ---------

ALL = ("tests/test_hub_a.py", "tests/test_hub_b.py", "tests/test_leaf.py",
       "tests/test_other.py")
# The same suite under another whole command: what a resume's grown scoped
# selection is to the memo, a miss, so only the ledger can carry.
CMD_AGAIN = "python3 -m pytest -q -p no:cacheprovider -p no:doctest tests"


def _rolled_back_after_a_whole_round(run) -> str:
    """Measure the start tree, then a round no graph can scope (measured
    whole), then roll back to the start: the issue's re-drive."""
    run.measure()
    start = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(data_DOT_json='{"a": 1}\n')
    run.measure()
    assert run.ran_whole()
    run_git_cwd_first_stdout(run.staging, "reset", "-q", "--hard", start)
    return run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")


def _measure_cmd(run, cmd: str) -> dict:
    return asyncio.run(run.leerie._measure_axes(
        str(run.staging), {"tests": cmd}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="m", log_prefix="m", failing_ids_axes={"tests"},
        carry=True))["tests"]


def test_a_return_to_a_measured_tree_runs_nothing_it_measured(run):
    start = _rolled_back_after_a_whole_round(run)
    n = len(run.runs)
    res = _measure_cmd(run, CMD_AGAIN)
    assert run.runs[n:] == []
    assert res["passed"] is True
    assert res["carried"] == {"files": 4, "from_trees": {start: 4}, "ran": 0}


def test_files_new_since_the_measured_tree_run_alone(run):
    start = _rolled_back_after_a_whole_round(run)
    run.commit(tests__test_new_DOT_py=_test_file("other", "new"))
    n = len(run.runs)
    res = _measure_cmd(run, CMD_AGAIN)
    assert len(run.runs) == n + 1
    assert run.ran_files() == {"tests/test_new.py"}
    assert res["passed"] is True
    assert res["carried"] == {"files": 4, "from_trees": {start: 4}, "ran": 1}


def test_the_newest_standing_result_answers_for_a_file(leerie, tmp_path,
                                                       monkeypatch):
    """test_other fails on the start tree and passes once fixed; a later tree
    whose diff from the fix reaches nothing of it carries the pass, and a
    return to the start, reached from the fix but not from the start itself,
    takes the start's own failure and runs it."""
    run = Run(leerie, tmp_path, monkeypatch, test_other_ok="False")
    run.measure()
    start = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(tests__test_other_DOT_py=_test_file("other", "other", "True"))
    assert run.measure()["passed"] is True
    run_git_cwd_first_stdout(run.staging, "reset", "-q", "--hard", start)
    n = len(run.runs)
    res = _measure_cmd(run, CMD_AGAIN)
    assert run.runs[n:] and run.ran_files() == {"tests/test_other.py"}
    assert res["passed"] is False


def test_a_narrowed_run_no_case_accounts_for_takes_only_what_it_ran(run):
    leerie = run.leerie
    run.measure()
    tree = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    leerie._ledger_record(run.st, "f" * 40, {"passed": True, "failing_ids": []},
                          [{"id": "tests/test_leaf.py :: t",
                            "file": "tests/test_leaf.py",
                            "status": "passed"}], None)
    leerie._ledger_record(run.st, tree, {"passed": False, "failing_ids": []},
                          [], {"files": ["tests/test_leaf.py"]})
    assert run.ledger() == {
        "f" * 40: {"tests/test_leaf.py": True},
        tree: {f: True for f in ALL if f != "tests/test_leaf.py"}}


def test_a_ledger_of_one_tree_per_file_is_read_by_tree(leerie):
    class St:
        data = {"test_ledger": {
            "tests/a.py": {"tree": "t1", "passed": True},
            "tests/b.py": {"tree": "t2", "passed": False},
            "tests/c.py": {"tree": "t1", "passed": False}}}
    assert leerie._test_ledger(St()) == {
        "t1": {"tests/a.py": True, "tests/c.py": False},
        "t2": {"tests/b.py": False}}


def test_a_red_run_no_case_accounts_for_gives_no_pass(run):
    """vitest exits red on an unhandled error with every test passing: that
    says nothing a file can carry, so the next measurement is whole."""
    leerie = run.leerie
    run.measure()
    tree = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")
    # Control: a green run with the same cases is entered.
    cases = [{"id": "tests/test_leaf.py :: t", "file": "tests/test_leaf.py",
              "status": "passed"}]
    leerie._ledger_record(run.st, tree, {"passed": True, "failing_ids": []},
                          cases, None)
    assert run.ledger() == {tree: {"tests/test_leaf.py": True}}
    leerie._ledger_record(run.st, tree, {"passed": False, "failing_ids": []},
                          cases, None)
    assert run.ledger() == {tree: {"tests/test_leaf.py": None}}
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    assert "carried" not in run.measure()
    assert run.ran_whole()


# --- #1312: a pass is evidence only from a run that exited clean ------------

# Exits 1 when a test raised something pytest has no case for, as a runner
# does on an error between its cases: no report names it.
STRAY_CONFTEST = """import sys


def pytest_sessionfinish(session, exitstatus):
    if getattr(sys, "_stray_error", False):
        session.exitstatus = 1
"""
STRAY_TEST = (f"{PREAMBLE}import hub\n\ndef test_hub_a():\n"
              "    sys._stray_error = True\n")


def _tree(run) -> str:
    return run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")


def _measure_near(run, pre: str, cmd: str = CMD) -> dict:
    return asyncio.run(run.leerie._measure_axes(
        str(run.staging), {"tests": cmd}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="near", log_prefix="near", failing_ids_axes={"tests"},
        carry=True, near_of=pre))["tests"]


def test_a_red_no_case_records_is_not_carried_away(leerie, tmp_path,
                                                   monkeypatch):
    """The whole run is red twice over: a failing case the report names, and
    an error from test_hub_a it does not. Fixing the first used to narrow to
    that file alone, green on a tree whose whole command is red."""
    run = Run(leerie, tmp_path, monkeypatch, test_other_ok="False")
    run.commit(conftest_DOT_py=STRAY_CONFTEST,
               tests__test_hub_a_DOT_py=STRAY_TEST)
    first = run.measure()
    assert first["passed"] is False
    assert list(first["failing_id_files"].values()) == ["tests/test_other.py"]
    assert run.ledger() == {_tree(run): {**dict.fromkeys(ALL),
                                         "tests/test_other.py": False}}
    run.commit(tests__test_other_DOT_py=_test_file("other", "other"))
    res = run.measure()
    assert run.ran_whole(), run.runs[-1]
    assert "carried" not in res
    assert res["passed"] is False and res["failing_ids"] == []


def test_a_red_run_that_stopped_early_lists_no_whole(run):
    """`-x` reports only the files up to the first failure. Carried passes
    used to make that list the suite: test_zz was never run again."""
    stops = CMD.replace("pytest ", "pytest -x ", 1)
    run.commit(tests__test_kk_DOT_py=_test_file("leaf", "kk", "False"),
               tests__test_zz_DOT_py=_test_file("other", "zz", "False"))
    assert _measure_cmd(run, stops)["passed"] is False
    assert "tests/test_zz.py" not in run.ledger()[_tree(run)]
    run.commit(tests__test_kk_DOT_py=_test_file("leaf", "kk"))
    why: dict = {}
    assert asyncio.run(run.leerie._carried_selection(
        run.st, str(run.staging), _tree(run), stops, None, [],
        log_prefix="x", why=why)) is None
    assert why == {"reason": "no run has exited clean over the whole "
                             "command, so nothing says which test files it "
                             "runs"}
    res = _measure_cmd(run, stops)
    assert "carried" not in res
    assert res["passed"] is False
    assert list(res["failing_id_files"].values()) == ["tests/test_zz.py"]


def test_a_new_test_a_red_narrowed_run_never_reached_still_runs(run):
    """The scoped runner stops at test_aa, so no report names test_zz. It is
    new since the clean start, though not since the red tree measured last."""
    config = run.st.repo_root / ".leerie" / "config.toml"
    config.write_text(config.read_text().replace(
        SCOPED, SCOPED.replace("pytest ", "pytest -x ", 1)))
    run.measure()
    run.commit(tests__test_aa_DOT_py=_test_file("leaf", "aa", "False"),
               tests__test_zz_DOT_py=_test_file("other", "zz", "False"))
    assert run.measure()["passed"] is False
    assert run.ran_files() == {"tests/test_aa.py", "tests/test_zz.py"}
    assert run.ledger()[_tree(run)] == {"tests/test_aa.py": False}
    run.commit(tests__test_aa_DOT_py=_test_file("leaf", "aa"))
    res = run.measure()
    assert run.ran_files() == {"tests/test_aa.py", "tests/test_zz.py"}
    assert list(res["failing_id_files"].values()) == ["tests/test_zz.py"]


def _red_round_then_its_fix(run) -> str:
    """Clean, then a round adding one passing and one failing test, then the
    failing one fixed. Returns the red round's commit."""
    run.measure()
    run.commit(tests__test_ok_DOT_py=_test_file("other", "ok"),
               tests__test_bad_DOT_py=_test_file("leaf", "bad", "False"))
    assert run.measure()["passed"] is False
    assert run.ledger()[_tree(run)] == {"tests/test_ok.py": None,
                                        "tests/test_bad.py": False}
    red = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(tests__test_bad_DOT_py=_test_file("leaf", "bad"))
    return red


def test_a_file_a_red_run_listed_runs_again_beside_the_clean_passes(run):
    _red_round_then_its_fix(run)
    res = run.measure()
    assert run.ran_files() == {"tests/test_ok.py", "tests/test_bad.py"}
    assert res["passed"] is True and res["carried"]["files"] == len(ALL)


def test_a_red_runs_silence_hides_no_earlier_clean_pass(run):
    """The red round ran the hub's tests and said nothing of them. The hub put
    back reaches them from that tree, so the clean start's passes answer."""
    run.measure()
    start = _tree(run)
    run.commit(hub_DOT_py="H = 2\n", leaf_DOT_py="L = 2\n")
    assert run.measure()["passed"] is False
    assert run.ledger()[_tree(run)] == {"tests/test_hub_a.py": None,
                                        "tests/test_hub_b.py": None,
                                        "tests/test_leaf.py": False}
    run.commit(hub_DOT_py="H = 1\n", leaf_DOT_py="L = 1\n# fixed\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert res["carried"] == {"files": 3, "ran": 1, "from_trees": {start: 3}}


def test_a_file_a_red_run_listed_is_not_lost_behind_a_near_stage(run):
    """The clean near stage is then the newest tree holding a pass, and the
    file is not new since it; it is new since the clean start, the tree that
    lists what the command runs (#1317)."""
    red = _red_round_then_its_fix(run)
    near = _measure_near(run, red)
    assert near["passed"] is True and near["near_stage"]["files"] == 1
    n = len(run.runs)
    res = run.measure()
    assert len(run.runs) == n + 1
    assert run.ran_files() == {"tests/test_ok.py"}
    assert res["passed"] is True
    assert res["carried"]["files"] == len(ALL) + 1


def test_a_red_base_still_takes_a_near_stage(leerie, tmp_path, monkeypatch):
    """The files a red run lists are still the command's, and only the failing
    one is near for having failed."""
    run = Run(leerie, tmp_path, monkeypatch, test_other_ok="False")
    run.measure()
    pre = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    near = _measure_near(run, pre)
    assert near["near_stage"] == {"files": 2, "of": len(ALL)}
    assert run.ran_files() == {"tests/test_leaf.py", "tests/test_other.py"}


@pytest.mark.parametrize("passed,statuses,want", [
    (True, {"a": "passed", "b": "skipped"}, {"a": True, "b": True}),
    (False, {"a": "passed", "b": "failed"}, {"a": None, "b": False}),
    (False, {"a": "passed", "b": "load_error"}, {"a": None, "b": False}),
    (False, {"a": "passed"}, {"a": None}),
    # A failing case that names no file could be any file's.
    (False, {"a": "passed", None: "failed"}, {"a": None}),
    # An exit that denies a failure its own report records.
    (True, {"a": "passed", "b": "failed"}, {"a": None, "b": False}),
])
def test_the_ledger_takes_a_pass_only_from_a_clean_run(leerie, passed,
                                                       statuses, want):
    class St:
        data = {"test_ledger": {"t0": {"a": True}}}
    cases = [{"id": f"{f} :: t", "file": f, "status": s}
             for f, s in statuses.items()]
    failing = [c["id"] for c in cases if c["status"] != "passed"]
    leerie._ledger_record(St, "t1", {"passed": passed, "failing_ids": failing},
                          cases, None)
    assert St.data["test_ledger"] == {"t0": {"a": True}, "t1": want}


def test_an_unreadable_measured_tree_measures_whole(run):
    run.measure()
    run.st.data["test_ledger"] = {"0" * 40: v
                                  for v in run.ledger().values()}
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    assert "carried" not in run.measure()
    assert run.ran_whole()


def test_measuring_without_carry_never_narrows(run):
    run.measure()
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    res = asyncio.run(run.leerie._measure_axes(
        str(run.staging), {"tests": CMD}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="x", log_prefix="x"))["tests"]
    assert run.ran_whole()
    assert "carried" not in res


# --- Forbidden commands stay in force ---------------------------------------

@pytest.fixture
def forbidding(leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch, forbidden=[CMD])
    # A run branch that changed leaf.py and hub.py: the replacement's coupling.
    run.commit(leaf_DOT_py="L = 1\n# a\n", hub_DOT_py="H = 2\n")
    return run


def test_a_forbidden_command_is_replaced_then_narrowed_never_run(forbidding):
    run = forbidding
    first = run.measure()
    assert first["scoped_replacement"]["replaces"] == CMD
    assert run.ran_files() == {"tests/test_hub_a.py", "tests/test_hub_b.py",
                               "tests/test_leaf.py"}
    run.commit(leaf_DOT_py="L = 1\n# b\n")
    res = run.measure()
    assert run.ran_files() == {"tests/test_leaf.py"}
    assert res["scoped_replacement"]["replaces"] == CMD
    assert res["carried"]["files"] == 2
    assert not any(run.ran_whole(c) for c in run.runs)


def test_a_config_change_under_a_forbid_runs_the_replacement_not_the_suite(
        forbidding):
    run = forbidding
    run.measure()
    run.commit(pytest_DOT_ini="[pytest]\n")
    run.measure()
    assert not any(run.ran_whole(c) for c in run.runs)
    assert run.ran_files() == {"tests/test_hub_a.py", "tests/test_hub_b.py",
                               "tests/test_leaf.py"}


def test_a_scoped_runner_the_task_forbids_runs_the_whole_replacement(
        leerie, tmp_path, monkeypatch):
    """A narrowing that the task forbids is no narrowing: the selection says
    run whole, and the whole command then passes through the same gate."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.measure()
    run.commit(leaf_DOT_py="L = 1\n# touched\n")
    run.st.data["process_constraints"] = {
        "forbidden_commands": ["python3 -m pytest -q -p no:cacheprovider "
                               "tests/test_leaf.py"]}
    assert asyncio.run(leerie._carried_selection(
        run.st, str(run.staging),
        run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}"), CMD, None,
        leerie._forbidden_specs(run.st.data), log_prefix="x")) is None


# --- The round loop still sees a regression through a narrowed run ----------

def test_a_regression_is_compared_across_a_narrowed_measurement(run):
    leerie = run.leerie
    pre = run.measure()
    run.commit(leaf_DOT_py="L = 2\n")
    post = run.measure()
    assert pre["command"] != post["command"]
    got = leerie._round_axis_regressions({"tests": pre}, {"tests": post})
    assert len(got) == 1 and got[0].startswith("tests: passed before")


# --- The final conformer's real loop ----------------------------------------

def test_final_rounds_and_phase_five_measure_only_what_changed(run, leerie,
                                                               monkeypatch):
    run.st.data["required_items"] = [{"item": "x"}]
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": CMD})
    monkeypatch.setattr(leerie, "_validate_conformance_result",
                        lambda r, wt, *, deleted: None)
    monkeypatch.setattr(leerie, "check_production_evidence", lambda r: [])
    monkeypatch.setattr(leerie, "_conformance_clean", lambda r, b: False)
    rounds = []

    async def conformer(*a, **k):
        rounds.append(1)
        if len(rounds) == 1:
            run.commit(leaf_DOT_py="L = 1\n# fixed\n")
        return {}
    monkeypatch.setattr(leerie, "claude_p", conformer)
    run.caps["conformance_rounds"] = 2
    run.commit(hub_DOT_py="H = 2\n")   # the integrated tree
    asyncio.run(leerie._run_final_conformance(
        run.run_dir, run.st, run.caps, {"conformer": "sonnet"},
        {"conformer": "low"}))
    assert run.ran_whole(run.runs[0])
    assert run.st.data["test_ledger"]
    narrowed = [c for c in run.runs[1:] if "tests/test_leaf.py" in c]
    assert narrowed, run.runs
    assert not any(run.ran_whole(c) for c in run.runs[1:])
    n = len(run.runs)
    asyncio.run(leerie._refresh_shipping_test_id_diff(
        run.run_dir, run.st, run.caps, label="test-id-diff-acceptance"))
    assert len(run.runs) == n
    # Before the outcome the carried tree gets its one whole run (DESIGN §8
    # *The tree that ships is measured whole once*).
    for _ in range(2):
        asyncio.run(leerie._refresh_shipping_test_id_diff(
            run.run_dir, run.st, run.caps, label="test-id-diff-final",
            whole=True))
    assert len(run.runs) == n + 1 and run.ran_whole()


# --- `_change_reach` over the JS graph, and what makes it safe --------------

@pytest.fixture
def js(tmp_path):
    d = tmp_path / "js"
    d.mkdir()
    run_git_cwd_first_stdout(d, "init", "-q", "-b", "main")
    run_git_cwd_first_stdout(d, "config", "user.email", "t@t")
    run_git_cwd_first_stdout(d, "config", "user.name", "t")
    files = {
        "src/hub.ts": "export const h = 1;\n",
        "src/mid.ts": "import { h } from './hub';\nexport const m = h;\n",
        "src/alone.ts": "export const a = 1;\n",
        "src/read.ts": "export const r = 1;\n",
        "src/hub.test.ts": "import { h } from './hub';\n",
        "src/mid.test.ts": "import { m } from './mid';\n",
        "src/other.ts": "export const o = 1;\n",
        "src/other.test.ts": "import { o } from './other';\n",
        "src/source-reader.test.ts":
            "const t = readFileSync('src/read.ts');\n",
        "test/helper.ts": "export const k = 1;\n",
        # Each imports a production file: a test importing nothing of the
        # product is reached by every change (DESIGN §8 *A change's reach is
        # never guessed*).
        "src/helped.test.ts":
            "import { k } from '../test/helper';\nimport { o } from './other';\n",
        "vitest.config.ts": "export default {};\n",
        "jest.config.ts": "export const c = 1;\n",
        "src/config-reader.test.ts": "import { c } from '../jest.config';\n",
    }
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    run_git_cwd_first_stdout(d, "add", "-A")
    run_git_cwd_first_stdout(d, "commit", "-qm", "x")
    return d, run_git_cwd_first_stdout(d, "rev-parse", "HEAD")


def test_reach_follows_the_closure(leerie, js):
    d, rev = js
    # With the test that reads a source as text and imports nothing: no
    # import bounds its reach, so every change reaches it (#605).
    assert leerie._change_reach(d, rev, ["src/hub.ts"]) == (
        {"src/hub.test.ts", "src/mid.test.ts", "src/source-reader.test.ts"},
        [])


def test_reach_of_a_test_case_is_itself(leerie, js):
    d, rev = js
    assert leerie._change_reach(d, rev, ["src/other.test.ts"]) == (
        {"src/other.test.ts"}, [])


def test_reach_walks_a_test_helper(leerie, js):
    """`_coupled_test_files` skips a helper as test-shaped, so a changed
    helper couples nothing there: here it would carry a stale pass."""
    d, rev = js
    assert leerie._coupled_test_files(d, rev, ["test/helper.ts"]) == {}
    assert leerie._change_reach(d, rev, ["test/helper.ts"]) == (
        {"src/helped.test.ts"}, [])


def test_reach_sees_a_test_that_reads_a_source_as_text(leerie, js):
    d, rev = js
    assert leerie._change_reach(d, rev, ["src/read.ts"]) == (
        {"src/source-reader.test.ts"}, [])


@pytest.mark.parametrize("path", [
    "vitest.config.ts",           # the runner's own config, in the graph
    "jest.config.ts",             # and one a test imports: still everything
    "src/alone.ts",               # reaches no test
    "package.json", "pnpm-lock.yaml", "tsconfig.json", ".env",
    "src/gone.ts",                # not there: deleted
    "src/fixtures/a.json", "README.md", "main.go",
])
def test_reach_says_it_does_not_know(leerie, js, path):
    d, rev = js
    assert leerie._change_reach(d, rev, [path])[1] == [path]


# --- The report request ------------------------------------------------------

def test_vitest_keeps_its_output_beside_the_report(leerie, tmp_path):
    """vitest's one request form keeps its default reporter, in every run
    (#1230: one form per runner)."""
    path = tmp_path / "r"
    cmd, _env, kind = leerie._acceptance_report_spec(
        "npx vitest run a.test.ts", path)
    assert cmd == ("npx vitest run a.test.ts --reporter=default "
                   f"--reporter=json --outputFile.json={path}")
    assert kind == "jest-json"


def test_a_coverage_run_asks_for_its_report_as_every_vitest_run_does(
        leerie, tmp_path):
    """One request form, written once (#1256): the coverage measurement's
    command carries the very words an axis run's does, path quoting
    included."""
    path = tmp_path / "a dir" / "r.json"
    cmd, _env, _kind = leerie._acceptance_report_spec("vitest run", path)
    argv = leerie._vitest_argv(Path("vitest"), ["a.test.ts"], ["a.ts"],
                               report=path, covdir=tmp_path / "cov")
    asked = ["--reporter=default", "--reporter=json",
             f"--outputFile.json={path}"]
    assert shlex.split(cmd) == ["vitest", "run", *asked]
    assert argv[:5] == ["vitest", "run", *asked]
    assert argv[-2:] == ["--coverage.include=a.ts", "a.test.ts"]


def test_a_report_request_is_spelled_only_in_the_runner_table(leerie):
    """The option that names a runner's report file is written in
    `_RUNNER_REPORTS` and nowhere else in leerie.py, as a word of a command
    (`--opt=...`) or as an argv's element: a second spelling is the one a
    change of the first leaves behind (#1256)."""
    options = {m for _kind, how in leerie._RUNNER_REPORTS.values()
               for m in re.findall(r"(--\w+)(?:\.\w+)?[= ]\{path\}", how)}
    assert options == {"--outputFile", "--out"}
    word = re.compile(r"(?:%s)(?:\.\w+)?=" % "|".join(sorted(options)))
    tree = ast.parse(Path(leerie.__file__).read_text())
    skip: set[int] = set()
    argv: set[int] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.AnnAssign)
                and getattr(node.target, "id", "") == "_RUNNER_REPORTS"):
            skip |= {id(n) for n in ast.walk(node)}
        elif isinstance(node, ast.Expr):          # a docstring
            skip.add(id(node.value))
        elif isinstance(node, ast.List):
            argv |= {id(n) for n in node.elts}
    assert skip
    again = [(n.lineno, n.value) for n in ast.walk(tree)
             if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and id(n) not in skip
             and (word.search(n.value)
                  or id(n) in argv and n.value in options)]
    assert again == []


@pytest.mark.parametrize("cmd,flags,kind", [
    ("go test ./...", "-json", "go-json"),
    ("cargo test", "-- -Z unstable-options --format json", "libtest-json"),
])
def test_a_runner_whose_report_is_its_stdout_reports_in_its_verdict_run(
        leerie, tmp_path, monkeypatch, cmd, flags, kind):
    """The run that gives the axis its verdict is the report run: its
    standard output is the report (#1230)."""
    monkeypatch.setattr(leerie, "_measure_dir", lambda st, tree: tmp_path / "m")
    got = leerie._axis_report_request(None, str(tmp_path), cmd, "l")
    assert got is not None
    assert got["run_cmd"] == f"{cmd} {flags} >{got['report']}"
    assert got["kind"] == kind and got["source"] == cmd


@pytest.mark.parametrize("script", [
    {"test": "vitest run"},
    {"test": "vitest run", "pretest": "tsc"},
    {"test": "vitest run", "posttest": "x"},
])
def test_a_script_call_keeps_its_hooks(leerie, tmp_path, monkeypatch, script):
    """The request is given to the call, never to its body run in the call's
    place, so the manager runs a `pretest`/`posttest` hook itself and the
    verdict's run still gives the report (DESIGN §9 *Which failures are
    new*, #1321)."""
    import json
    (tmp_path / "package.json").write_text(json.dumps({"scripts": script}))
    monkeypatch.setattr(leerie, "_measure_dir", lambda st, tree: tmp_path / "m")
    got = leerie._axis_report_request(None, str(tmp_path), "pnpm run test",
                                      "l")
    assert got is not None
    assert got["source"] == "pnpm run test"
    assert got["run_cmd"] == (
        "pnpm run test --reporter=default --reporter=json "
        f"--outputFile.json={got['report']}")
    assert got["env"] is None and got["runner"] == "vitest"
