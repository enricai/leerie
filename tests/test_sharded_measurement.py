"""A measurement over named test files runs as shards, and two groupings must
agree (DESIGN §8).

Every test here runs the real `_measure_axes` over a real git repository and a
real pytest, confined as a measurement is. Nothing is stubbed but the CPUs the
host is read to have (`_host_cpu_list`, so the shard count does not depend on
the machine running the suite). A forbidden whole command makes the scoped
replacement the measurement, so the files are ones leerie named itself.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import relocate_into_run_repo  # noqa: E402
from tests.conftest import run_git_cwd_first_stdout  # noqa: E402

CMD = "python3 -m pytest -q -p no:cacheprovider tests"
SCOPED = "python3 -m pytest -q -p no:cacheprovider {test_files}"
FILES = 12
PREAMBLE = ("import os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n"
            "import prod\n")


def _case(name: str, body: str = "assert prod.P == 1") -> str:
    return f"{PREAMBLE}\ndef test_{name}():\n    {body}\n"


class Run:
    """`prod.py`, imported by `FILES` test files, changed on the run branch;
    the whole command is forbidden, so the replacement runs all of them."""

    def __init__(self, leerie, tmp_path, monkeypatch, *, cpus: int = 8,
                 tests: dict[str, str] | None = None) -> None:
        self.leerie = leerie
        monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
        monkeypatch.setattr(leerie, "_host_cpu_list",
                            lambda: list(range(cpus)))
        repo = tmp_path / "repo"
        (repo / "tests").mkdir(parents=True)
        (repo / ".leerie").mkdir()
        g = run_git_cwd_first_stdout
        g(repo, "init", "-q", "-b", "main")
        g(repo, "config", "user.email", "t@t")
        g(repo, "config", "user.name", "t")
        (repo / ".leerie" / "config.toml").write_text(
            f'test = "{CMD}"\ntest_scoped = "{SCOPED}"\n')
        (repo / ".gitignore").write_text(".leerie/\n__pycache__/\n")
        (repo / "prod.py").write_text("P = 1\n")
        for i in range(FILES):
            (repo / "tests" / f"test_t{i:02d}.py").write_text(_case(f"t{i:02d}"))
        for name, text in (tests or {}).items():
            (repo / "tests" / name).write_text(text)
        g(repo, "add", "-A")
        g(repo, "commit", "-qm", "base")
        base = g(repo, "rev-parse", "HEAD")
        run_id = "fix-001-abcdef"
        g(repo, "branch", f"leerie/runs/{run_id}")
        root = tmp_path / "state"
        self.run_dir = root / "runs" / run_id
        (self.run_dir / "logs").mkdir(parents=True)
        self.staging = self.run_dir / "worktrees" / "staging"
        g(repo, "worktree", "add", "-q", str(self.staging),
          f"leerie/runs/{run_id}")
        st = leerie.State(root, run_id)
        st.data = {"task": "x", "working_branch": "main",
                   "conformance": {"_baseline": {"sha": base}},
                   "baseline_failing_ids": [], "subtask_status": {"a": "done"},
                   "process_constraints": {"forbidden_commands": [CMD]}}
        st.repo_root = repo
        st.save()
        relocate_into_run_repo(leerie, st)
        self.st = st
        self.caps = {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0}
        (self.staging / "prod.py").write_text("P = 1\n# changed\n")
        g(self.staging, "add", "-A")
        g(self.staging, "commit", "-qm", "change")
        self.runs: list[str] = []
        real = leerie._run_streaming

        async def spy(cmd, **kw):
            if "install" not in str(kw.get("label") or ""):
                self.runs.append(" ".join(cmd))
            return await real(cmd, **kw)
        monkeypatch.setattr(leerie, "_run_streaming", spy)

    def measure(self, label: str = "m") -> dict:
        return asyncio.run(self.leerie._measure_axes(
            str(self.staging), {"tests": CMD}, self.st, self.caps,
            log_path=self.run_dir / "logs" / "m.log", verbosity="quiet",
            label_prefix=label, log_prefix=label, memo=False,
            failing_ids_axes={"tests"}))["tests"]

    def files_per_run(self) -> list[list[str]]:
        return [sorted(w.strip("'") for w in r.split()
                       if w.strip("'").startswith("tests/test_"))
                for r in self.runs]


def _ids(res: dict) -> list[str]:
    return sorted(res.get("failing_ids") or [])


def _unsharded(leerie, tmp_path, monkeypatch, **kw) -> dict:
    """The same repository measured on one CPU: one invocation."""
    one = Run(leerie, tmp_path / "one", monkeypatch, cpus=1, **kw)
    res = one.measure()
    assert len(one.runs) == 1 and "sharded" not in res
    return res


def test_a_green_replacement_runs_as_two_groupings_and_passes(
        leerie, tmp_path, monkeypatch, capsys):
    run = Run(leerie, tmp_path, monkeypatch)
    res = run.measure()
    assert res["measured"] and res["passed"] is True
    assert res["failing_ids"] == []
    sh = res["sharded"]
    assert sh["files"] == FILES and sh["shards"][1] == sh["shards"][0] + 1
    # Every file ran exactly twice, once in each grouping, never all at once.
    ran = run.files_per_run()
    assert len(ran) == sum(sh["shards"])
    every = sorted(f for r in ran for f in r)
    assert every == sorted(2 * [f"tests/test_t{i:02d}.py" for i in range(FILES)])
    assert max(len(r) for r in ran) < FILES
    # The result names the one command it stands for, as the memo keys it.
    assert res["command"].count("tests/test_t") == FILES
    assert "tests sharded" in capsys.readouterr().out


def test_a_red_file_gives_the_ids_the_single_invocation_gives(
        leerie, tmp_path, monkeypatch):
    bad = {"test_t05.py": _case("t05", "assert prod.P == 2")}
    run = Run(leerie, tmp_path, monkeypatch, tests=bad)
    res = run.measure()
    one = _unsharded(leerie, tmp_path, monkeypatch, tests=bad)
    assert "sharded" in res
    assert res["measured"] and res["passed"] is False
    assert _ids(res) == _ids(one) == [
        next(i for i in one["failing_ids"] if "test_t05" in i)]
    assert res["failing_id_files"] == one["failing_id_files"]


# A file that leaves state behind and a later one that asserts it is not
# there: red as one invocation, green wherever a cut separates them. Named to
# sort right after each other, so every grouping keeps their order.
LEAK = {
    "test_t05.py": (PREAMBLE + "import builtins\n\ndef test_t05():\n"
                    "    builtins._shard_flag = 1\n"),
    "test_t06.py": (PREAMBLE + "import builtins\n\ndef test_t06():\n"
                    "    assert getattr(builtins, '_shard_flag', 0) == 0\n"),
}
# The inverse: a later file that needs what an earlier one left. Green as one
# invocation, red wherever a cut separates them.
NEED = {
    "test_t05.py": LEAK["test_t05.py"],
    "test_t06.py": (PREAMBLE + "import builtins\n\ndef test_t06():\n"
                    "    assert getattr(builtins, '_shard_flag', 0) == 1\n"),
}


@pytest.mark.parametrize("cpus", [6, 8, 16])
def test_a_case_red_only_beside_an_earlier_file_is_never_a_pass(
        leerie, tmp_path, monkeypatch, cpus):
    """The c6 shape that turned a red suite green on the earlier attempt."""
    one = _unsharded(leerie, tmp_path, monkeypatch, tests=LEAK)
    assert one["passed"] is False and any("test_t06" in i
                                          for i in one["failing_ids"])
    run = Run(leerie, tmp_path, monkeypatch, cpus=cpus, tests=LEAK)
    res = run.measure()
    assert res["measured"] and res["passed"] is False
    assert _ids(res) == _ids(one)


@pytest.mark.parametrize("cpus", [6, 8, 16])
def test_a_case_green_only_beside_an_earlier_file_is_never_a_red(
        leerie, tmp_path, monkeypatch, cpus):
    one = _unsharded(leerie, tmp_path, monkeypatch, tests=NEED)
    assert one["passed"] is True
    run = Run(leerie, tmp_path, monkeypatch, cpus=cpus, tests=NEED)
    res = run.measure()
    assert res["measured"] and res["passed"] is True
    assert res["failing_ids"] == []


def test_a_disagreement_is_measured_again_as_one_invocation(
        leerie, tmp_path, monkeypatch, capsys):
    run = Run(leerie, tmp_path, monkeypatch, tests=LEAK)
    res = run.measure()
    # 8 CPUs: four A shards cut at t03, t06, t09, so t05 and t06 are apart
    # in A and together in B's shard t05..t07.
    assert "sharded" not in res
    assert "disagree" in res["shard_fallback"]
    assert "test_t06" in res["shard_fallback"]
    # The last run is the single invocation over every file.
    assert len(run.files_per_run()[-1]) == FILES
    assert "measured as one invocation" in capsys.readouterr().out
    # Its verdict is the single invocation's: red on the leaking pair.
    assert res["passed"] is False
    assert any("test_t06" in i for i in res["failing_ids"])


def test_every_cut_of_one_grouping_falls_inside_a_shard_of_the_other(leerie):
    costs = [1.0, 9.0, 1.0, 1.0, 5.0, 1.0, 1.0, 1.0, 2.0, 1.0, 1.0, 3.0]
    for k in range(2, len(costs) // 2 + 1):
        a, b = leerie._shard_cuts(costs, k)
        assert len(a) == k - 1 and len(b) == k
        edges = [0, *a, len(costs)]
        assert all(y - x >= 2 for x, y in zip(edges, edges[1:]))
        assert not set(a) & set(b)
        # Every neighbouring pair shares a process in one grouping or both.
        for i in range(len(costs) - 1):
            assert (i + 1) not in a or (i + 1) not in b


def test_a_shard_command_too_long_for_one_argument_is_cut_again(
        leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch)
    two_files = len(leerie._acceptance_cmd(
        run.st, ["tests/test_t00.py", "tests/test_t01.py"], str(run.staging)))
    monkeypatch.setattr(leerie, "_MAX_ARG_STRLEN", two_files + 1)
    res = run.measure()
    assert res["measured"] and res["passed"] is True
    assert sum(res["sharded"]["shards"]) > 2 * 4 + 1
    assert all(len(r) <= 2 for r in run.files_per_run())


def test_a_shard_past_the_budget_is_a_timeout_never_a_pass(
        leerie, tmp_path, monkeypatch):
    slow = {"test_t05.py": (PREAMBLE + "import time\n\ndef test_t05():\n"
                            "    time.sleep(60)\n")}
    run = Run(leerie, tmp_path, monkeypatch, tests=slow)
    run.caps["worker_timeout_sec"] = 8
    res = run.measure()
    assert res["measured"] is False and res["passed"] is None
    assert res["unmeasured_reason"] == "timed_out"
    assert leerie._axis_timed_out(res)


def test_a_runner_that_runs_files_side_by_side_is_never_cut(
        leerie, tmp_path, monkeypatch):
    """A runner whose own reports show it runs files side by side (its files'
    durations add up to more than its wall time) runs as one invocation."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.st.data["test_measure_cost"] = [
        {"files": 12, "wall_sec": 2.0, "reported_sec": 9.0}]
    res = run.measure()
    assert "sharded" not in res and len(run.runs) == 1
    assert res["measured"] and res["passed"] is True


def test_no_free_build_slot_runs_once_and_never_waits(
        leerie, tmp_path, monkeypatch):
    """Every further process takes a host build slot without waiting; with
    none free there is no second process, so no cut."""
    run = Run(leerie, tmp_path, monkeypatch)
    run.st.data["blt_peak"] = {"slots": 2}
    d = leerie._build_sem_dir(run.st)
    d.mkdir(parents=True, exist_ok=True)
    held = []
    # The measurement's own slot is slot 0, taken by `_build_class_slot`;
    # slot 1 is someone else's.
    fd = os.open(str(d / "slot-1"), os.O_RDONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    held.append(fd)
    try:
        res = run.measure()
    finally:
        for f in held:
            os.close(f)
    assert "sharded" not in res and len(run.runs) == 1
    assert res["measured"] and res["passed"] is True


def test_the_further_slots_are_released_when_the_measurement_ends(
        leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch)
    run.st.data["blt_peak"] = {"slots": 4}
    res = run.measure()
    assert "sharded" in res
    d = leerie._build_sem_dir(run.st)
    for i in range(4):
        fd = os.open(str(d / f"slot-{i}"), os.O_RDONLY | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


def test_a_process_cost_is_recorded_per_shard(leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch)
    res = run.measure()
    rows = run.st.data["test_measure_cost"]
    assert len(rows) == sum(res["sharded"]["shards"])
    assert sum(r["files"] for r in rows) == 2 * FILES
    assert all(r["wall_sec"] > 0 for r in rows)


def test_a_command_that_cannot_start_has_a_typed_reason_and_is_not_clean(
        leerie, tmp_path, monkeypatch):
    """E2BIG on one argument, the mode-1 shape: a spawn that raises is no
    verdict, and `_conformance_clean` reads it so."""
    run = Run(leerie, tmp_path, monkeypatch, cpus=1)

    async def e2big(cmd, **kw):
        raise OSError(7, "Argument list too long")
    monkeypatch.setattr(leerie, "_run_streaming", e2big)
    res = run.measure()
    assert res["measured"] is False and res["passed"] is None
    assert res["unmeasured_reason"] == "not_started"
    assert leerie._conformance_clean({"tests": res}) is False
    assert leerie._unmeasured_reason_text(res) == "it could not be started"


# A runner that runs its files side by side reports more time than its process
# took: this conftest makes pytest's own report say so (each case 5 s).
SIDE_BY_SIDE = ("import pytest\n\n@pytest.hookimpl(hookwrapper=True)\n"
                "def pytest_runtest_makereport(item, call):\n"
                "    out = yield\n"
                "    out.get_result().duration = 5.0\n")


def test_before_anything_is_measured_one_shard_runs_alone_first(
        leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch)
    spans: list[tuple[float, float]] = []
    inner = leerie._run_streaming

    async def timed(cmd, **kw):
        t0 = asyncio.get_running_loop().time()
        try:
            return await inner(cmd, **kw)
        finally:
            spans.append((t0, asyncio.get_running_loop().time()))
    monkeypatch.setattr(leerie, "_run_streaming", timed)
    res = run.measure()
    assert "sharded" in res
    first = min(spans)
    assert all(t0 >= first[1] for t0, _ in spans if (t0, _) != first)
    # The probe is a shard of two files or more: one file cannot show files
    # side by side.
    assert len(run.files_per_run()[0]) >= 2


def test_a_runner_seen_side_by_side_in_its_first_shard_runs_once(
        leerie, tmp_path, monkeypatch, capsys):
    run = Run(leerie, tmp_path, monkeypatch,
              tests={"conftest.py": SIDE_BY_SIDE})
    res = run.measure()
    assert "sharded" not in res
    assert "side by side" in res["shard_fallback"]
    ran = run.files_per_run()
    assert len(ran) == 2 and len(ran[0]) < FILES and len(ran[1]) == FILES
    assert res["measured"] and res["passed"] is True
    assert "measured as one invocation" in capsys.readouterr().out
    # And it is never cut again in this run.
    run.runs.clear()
    run.measure("m2")
    assert len(run.runs) == 1


def test_the_processes_at_once_never_exceed_the_slots_free(
        leerie, tmp_path, monkeypatch):
    """One build, one slot: every process runs in a slot of its own, so with
    one of four slots held elsewhere at most three shards run at once, though
    the CPUs would allow six — and they are measured, cut, and agree with the
    single invocation."""
    one = _unsharded(leerie, tmp_path, monkeypatch)
    run = Run(leerie, tmp_path / "many", monkeypatch, cpus=16)
    run.st.data["blt_peak"] = {"slots": 4}
    d = leerie._build_sem_dir(run.st)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(d / "slot-3"), os.O_RDONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    spans: list[tuple[float, float]] = []
    inner = leerie._run_streaming

    async def timed(cmd, **kw):
        t0 = asyncio.get_running_loop().time()
        try:
            return await inner(cmd, **kw)
        finally:
            spans.append((t0, asyncio.get_running_loop().time()))
    monkeypatch.setattr(leerie, "_run_streaming", timed)
    try:
        res = run.measure()
    finally:
        os.close(fd)
    assert "sharded" in res and res["sharded"]["processes"] == 3
    most = max(sum(1 for a, b in spans if a <= t < b) for t, _ in spans)
    assert most == 3
    assert res["passed"] == one["passed"] and _ids(res) == _ids(one)
