"""A test file's run on a tree is one measurement of its cases, whoever ran it
(DESIGN §8; #1106).

A subtask's pre/post `tests` axis ran its test files on a committed tree and
kept only the exit status, so the run-written cases' head side
(`_run_written_case_base_status`, read by the coverage gate and the delivery
gate) and a re-drive's dropped-case check (`_redrive_dropped_cases`) ran the
same files on the same tree again, seconds later, to read each case's status:
147 such runs, 69.2 minutes, over 32 finished runs.

Every test here drives the real functions over a real git repository and a
real pytest, confined as a measurement is. Only `_run_streaming` is wrapped,
to see which commands really ran; it still runs each one.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_run_written_case_base_status import RUN_TEST, World, _by_name
from tests.test_run_written_case_base_status import _quiet  # noqa: F401

PYTEST = "python3 -m pytest -q -p no:cacheprovider"
FILES = ("tests/test_run.py", "tests/test_old.py", "tests/test_newmod.py")


@pytest.fixture
def ran(leerie, monkeypatch) -> list[str]:
    """The label of every repository command that really ran."""
    labels: list[str] = []
    real = leerie._run_streaming

    async def spy(argv, *a, **k):
        labels.append(str(k.get("label")))
        return await real(argv, *a, **k)
    monkeypatch.setattr(leerie, "_run_streaming", spy)
    return labels


def _axis(w: World, files=FILES, label: str = "s1-pre") -> dict:
    """A subtask's conformance-round `tests` axis, as `_run_conformance_phase`
    measures it: no failing IDs asked for."""
    return asyncio.run(w.leerie._measure_axes(
        str(w.staging), {"tests": f"{PYTEST} {' '.join(files)}"}, w.st,
        w.caps, log_path=w.st.run_dir / "logs" / "axes.log",
        verbosity="quiet", label_prefix=label, log_prefix="s1"))["tests"]


def _runs_of(labels: list[str], prefix: str) -> list[str]:
    return [lb for lb in labels if lb.startswith(prefix)]


EXPECTED = {
    "tests/test_run.py::test_adds_two_numbers": "fails",
    "tests/test_run.py::test_zero_is_zero": "passes",
    "tests/test_newmod.py::test_doubles": "not_run",
    "tests/test_old.py::test_adds_negative": "fails",
}


def test_the_cases_side_reads_the_axis_run_of_the_same_tree(leerie, tmp_path,
                                                            ran):
    w = World(leerie, tmp_path)
    w.the_run()
    axis = _axis(w)
    assert axis["measured"] is True and axis["passed"] is True, axis
    # The axis asked for no failing IDs: its result gains none.
    assert "failing_ids" not in axis
    assert len(_runs_of(ran, "s1-pre-tests: ")) == 1, ran
    before = len(ran)
    rec = w.measure()
    # The tree's own run of the three files is not run again...
    assert _runs_of(ran[before:], "t-cases-ids") == [], ran[before:]
    # ...and its statuses are what that run gave, measured against the base.
    assert rec["measured"] is True, rec
    assert _by_name(rec) == EXPECTED
    # The base side still runs: only the head side is read.
    assert _runs_of(ran[before:], "t-cases-base"), ran[before:]


def test_only_the_files_the_tree_has_no_run_of_are_run(leerie, tmp_path, ran):
    w = World(leerie, tmp_path)
    w.the_run()
    _axis(w, files=("tests/test_run.py",))
    before = len(ran)
    rec = w.measure()
    head = _runs_of(ran[before:], "t-cases-ids")
    assert len(head) == 1, ran[before:]
    # The run's file the axis measured is not among them; the other two are.
    assert "tests/test_run.py" not in head[0]
    assert "tests/test_old.py" in head[0] and "tests/test_newmod.py" in head[0]
    assert _by_name(rec) == EXPECTED


def test_a_recorded_read_equals_a_run(leerie, tmp_path, ran):
    """What a reader is handed from the record is what running the files
    gives: every case, with its status and file."""
    w = World(leerie, tmp_path)
    w.the_run()
    _axis(w)
    kw = dict(label="x", log_path=w.st.run_dir / "logs" / "x.log",
              timeout=120.0, files=list(FILES))
    before = len(ran)
    read = asyncio.run(leerie._capture_failing_test_ids(
        str(w.staging), f"{PYTEST} tests", w.st, w.caps, recorded=True, **kw))
    assert ran[before:] == []
    fresh = asyncio.run(leerie._capture_failing_test_ids(
        str(w.staging), f"{PYTEST} tests", w.st, w.caps, **kw))
    assert len(ran[before:]) == 1
    assert read["cases"] == fresh["cases"]
    assert read["case_files"] == fresh["case_files"]
    assert read["passed"] == fresh["passed"]
    assert read["ids"] == fresh["ids"] == []
    assert read["cases"]["tests/test_run.py :: tests.test_run.test_zero_is_zero"] \
        == "passed"


def test_another_tree_is_measured_again(leerie, tmp_path, ran):
    w = World(leerie, tmp_path)
    w.the_run()
    _axis(w)
    # The next commit changes a test: its tree has no run of the files yet.
    w.commit({"tests/test_run.py": RUN_TEST + "\n\ndef test_more():\n"
              "    assert True\n"})
    before = len(ran)
    rec = w.measure()
    assert len(_runs_of(ran[before:], "t-cases-ids")) == 1, ran[before:]
    assert _by_name(rec)["tests/test_run.py::test_more"] == "passes"


def test_a_rerun_is_never_served_from_the_record(leerie, tmp_path, ran):
    """A caller that does not read the record (a B* rerun asks for another
    sample) runs, whatever the record holds."""
    w = World(leerie, tmp_path)
    w.the_run()
    _axis(w)
    before = len(ran)
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(w.staging), f"{PYTEST} tests", w.st, w.caps, label="b",
        log_path=w.st.run_dir / "logs" / "b.log", timeout=120.0,
        serial=True, files=list(FILES)))
    assert len(_runs_of(ran[before:], "b-ids")) == 1
    assert got["cases"]["tests/test_run.py :: tests.test_run.test_adds_two_numbers"] \
        == "passed"


def test_a_redrive_reads_the_commits_own_form_from_its_round_run(
        leerie, tmp_path, ran):
    w = World(leerie, tmp_path)
    extra = RUN_TEST + "\n\ndef test_extra():\n    assert True\n"
    pre = w.commit({"calc.py": "def add(a, b):\n    return a + b\n",
                    "tests/test_run.py": extra})
    w.commit({"tests/test_run.py": RUN_TEST})
    # The round's own tests ran the file on the commit.
    _axis(w, files=("tests/test_run.py",), label="redrive-r0-ids")
    before = len(ran)
    dropped = asyncio.run(leerie._redrive_dropped_cases(
        w.st, w.caps, w.staging, pre, label="rd",
        log_path=w.st.run_dir / "logs" / "rd.log"))
    # The start form is placed content, run in a sandbox; the commit's own
    # form is read from its run.
    assert _runs_of(ran[before:], "rd-start-form-ids"), ran[before:]
    assert _runs_of(ran[before:], "rd-own-form-ids") == [], ran[before:]
    assert dropped == ["tests/test_run.py :: tests.test_run.test_extra"]
    assert _git(w.staging, "status", "--porcelain") == ""
