"""B*'s reruns over named test files run as shards too, by the same rule
(DESIGN §8 *B\\*'s reruns over named test files run as shards too*;
pre-registration 490c, amendment 1).

The real `_capture_failing_test_ids` and `_confirm_against_base` over a real git
repository and a real pytest, confined as a rerun is. Nothing is stubbed but the
CPUs the host is read to have (`_host_cpu_list`) and the host's CPU pressure
the confirm gate reads. Every sharded result is compared with the same rerun
on one CPU, which is the serial rerun, never asserted alone.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout  # noqa: E402
from tests.test_sharded_measurement import (  # noqa: E402
    CMD, FILES, LEAK, NEED, PREAMBLE, Run, _case)

ALL = [f"tests/test_t{i:02d}.py" for i in range(FILES)]


def _rerun(run: Run, *, timeout: float = 600.0, tree: str | None = None,
           label: str = "cb") -> dict | None:
    return asyncio.run(run.leerie._capture_failing_test_ids(
        tree or str(run.staging), CMD, run.st, run.caps, label=label,
        log_path=run.run_dir / "logs" / "r.log", timeout=timeout,
        serial=True, files=list(ALL)))


def _serial(leerie, tmp_path, monkeypatch, **kw) -> dict:
    """The same rerun on one CPU: the serial rerun, one process."""
    one = Run(leerie, tmp_path / "one", monkeypatch, cpus=1, **kw)
    got = _rerun(one)
    assert got is not None and "sharded" not in got and len(one.runs) == 1
    return got


def _same(a: dict, b: dict) -> None:
    assert a["ids"] == b["ids"]
    assert a["passed"] == b["passed"]
    assert a["cases"] == b["cases"]


def test_a_rerun_over_many_files_is_two_groupings_of_serial_shards(
        leerie, tmp_path, monkeypatch, capsys):
    bad = {"test_t05.py": _case("t05", "assert prod.P == 2")}
    one = _serial(leerie, tmp_path, monkeypatch, tests=bad)
    run = Run(leerie, tmp_path, monkeypatch, tests=bad)
    got = _rerun(run)
    assert got is not None and got["sharded"]["files"] == FILES
    _same(got, one)
    assert [i for i in got["ids"] if "test_t05" in i] == got["ids"] != []
    # Every file ran twice, once in each grouping, each shard in its
    # runner's serial form and never over every file.
    ran = run.files_per_run()
    assert len(ran) == sum(got["sharded"]["shards"])
    assert sorted(f for r in ran for f in r) == sorted(2 * ALL)
    assert all("no:xdist" in r for r in run.runs)
    assert max(len(r) for r in ran) < FILES
    assert "serial rerun sharded" in capsys.readouterr().out


@pytest.mark.parametrize("cpus", [6, 8, 16])
@pytest.mark.parametrize("shape", ["leak", "need"])
def test_a_rerun_the_split_could_change_is_decided_serially(
        leerie, tmp_path, monkeypatch, cpus, shape, capsys):
    """A case red (or green) only beside an earlier file: the split never
    loses the serial rerun's verdict on it."""
    tests = LEAK if shape == "leak" else NEED
    one = _serial(leerie, tmp_path, monkeypatch, tests=tests)
    assert (any("test_t06" in i for i in one["ids"])) == (shape == "leak")
    run = Run(leerie, tmp_path, monkeypatch, cpus=cpus, tests=tests)
    got = _rerun(run)
    assert got is not None
    _same(got, one)
    out = capsys.readouterr().out
    if "sharded" not in got:
        # The groupings disagreed, and the serial rerun over every file
        # decided.
        assert "its shards are no verdict" in out
        assert len(run.files_per_run()[-1]) == FILES


def test_a_shard_past_the_reruns_timeout_gives_no_verdict(
        leerie, tmp_path, monkeypatch):
    slow = {"test_t03.py": (PREAMBLE + "import time\n\ndef test_t03():\n"
                            "    time.sleep(30)\n")}
    run = Run(leerie, tmp_path, monkeypatch, tests=slow)
    assert _rerun(run, timeout=4.0) is None
    # Never a serial rerun after it: the timeout is the rerun's.
    assert all(len(f) < FILES for f in run.files_per_run())


def test_the_confirm_sizes_a_sharded_rerun_by_its_sharded_time(
        leerie, tmp_path, monkeypatch):
    run = Run(leerie, tmp_path, monkeypatch, cpus=16)
    run.st.data["test_file_durations"] = {f: 100.0 for f in ALL}
    serial = leerie._serial_rerun_sec(run.st, run.caps, ALL,
                                      shardable=False, free=None)
    sharded = leerie._serial_rerun_sec(run.st, run.caps, ALL,
                                       shardable=True, free=None)
    assert serial >= 1200.0 and sharded < serial / 2
    sel = leerie._confirm_select(
        ALL, run.st.data["test_file_durations"], rank={}, reps=2,
        budget=1800.0, overhead=0.0)
    sel_sh = leerie._confirm_select(
        ALL, run.st.data["test_file_durations"], rank={}, reps=2,
        budget=1800.0, overhead=0.0,
        rerun_sec=lambda us: leerie._serial_rerun_sec(
            run.st, run.caps, us, shardable=True, free=None))
    assert len(sel["chosen"]) == 9 and len(sel_sh["chosen"]) == FILES


def _confirm(run: Run) -> dict:
    leerie = run.leerie
    final = _rerun(run, label="seed")
    assert final is not None and final["ids"]
    return asyncio.run(leerie._confirm_against_base(
        run.st, run.caps, base_sha=run.st.data["conformance"]["_baseline"][
            "sha"], final_tree=str(run.staging), cmd=CMD,
        candidates=list(final["ids"]), id_files=dict(final["files"]),
        label="cb", log_path=run.run_dir / "logs" / "c.log",
        worktree="confirm-base", deps_label="cb-deps", deps_log="cb-deps",
        run_prefix="cb", confirm_label="cb"))


def _break_on_the_run_branch(run: Run) -> None:
    (run.staging / "tests" / "test_t05.py").write_text(
        _case("t05", "assert prod.P == 2"))
    g = run_git_cwd_first_stdout
    g(run.staging, "add", "-A")
    g(run.staging, "commit", "-qm", "break")


def test_the_sharded_confirm_gives_every_candidate_the_serial_verdict(
        leerie, tmp_path, monkeypatch):
    """C1 and C2 in small: a break made on the run branch is new and one the
    base shares is pre-existing, sharded exactly as serially."""
    shared = {"test_t02.py": _case("t02", "assert prod.P == 3")}
    verdicts = {}
    for cpus in (1, 8):
        run = Run(leerie, tmp_path / f"c{cpus}", monkeypatch, cpus=cpus,
                  tests=shared)
        _break_on_the_run_branch(run)
        verdicts[cpus] = _confirm(run)
        verdicts[cpus]["_runs"] = list(run.runs)
    one, many = verdicts[1], verdicts[8]
    for k in ("new", "pre_existing", "no_verdict", "resource_affected",
              "budget_short_unsettled"):
        assert one[k] == many[k], k
    assert [i for i in one["new"] if "test_t05" in i] == one["new"] != []
    assert [i for i in one["pre_existing"]
            if "test_t02" in i] == one["pre_existing"] != []
    # The sharded side really was cut: more processes, none over every file.
    assert len(many["_runs"]) > len(one["_runs"])
