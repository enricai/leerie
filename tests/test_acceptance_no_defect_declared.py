"""A held-out set that declares no defect file is discarded before anything
runs (DESIGN §8 *A set that declares no defect file is discarded before
anything runs*; issue #1055): validity needs a defect file that fails on
base, so no run of such a set could change its verdict. It builds no
validity tree, runs no file under the execution lock, is never sent to the
writer's own-start retry, and is discarded as `no defect file declared` —
not as "no defect file fails", since none was written.

Real git and real pytest, the held-out sandbox through conftest's emulator;
only `claude_p` is stubbed. `_validity_tree` and `_run_acceptance_file` are
spied on (they still run for real) to count what was measured.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (CONTROL_TEST, DEFECT_TEST, EFFORTS,
                                        FAILING_CONTROL, MODELS, _caps, _repo,
                                        _st, _writer_stub)


@pytest.fixture(autouse=True)
def _clear_deps_memo(leerie, monkeypatch):
    leerie._DEPS_INSTALLED.clear()
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield
    leerie._DEPS_INSTALLED.clear()


def _spies(leerie, monkeypatch) -> tuple[list, list]:
    """Every validity tree made and every set file run, in order."""
    trees: list[str] = []
    runs: list[str] = []
    real_tree = leerie._validity_tree
    real_run = leerie._run_acceptance_file

    async def tree(st, caps, rev):
        trees.append(rev)
        return await real_tree(st, caps, rev)

    async def run(st, caps, wt, rel, *a, **kw):
        runs.append(rel)
        return await real_run(st, caps, wt, rel, *a, **kw)
    monkeypatch.setattr(leerie, "_validity_tree", tree)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    return trees, runs


def _write(leerie, st, head, caps=None):
    return asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, caps or _caps(leerie, 1), MODELS, EFFORTS,
        head))


@pytest.mark.parametrize("control", [CONTROL_TEST, FAILING_CONTROL],
                         ids=["passing_control", "failing_control"])
def test_a_set_with_only_a_control_file_runs_nothing(leerie, tmp_path,
                                                     monkeypatch, control):
    """The issue's shape: the fix is already on the base, the writer writes
    one control file and no defect file. Whether that control would pass or
    fail on base, the set is discarded for its declaration alone."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    seen = _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_control_zero.py": ("control", control, ["zero"])}})
    trees, runs = _spies(leerie, monkeypatch)
    s = _write(leerie, st, head)
    assert s["valid"] is False and s["declared_defect"] is False
    assert (s["reason"], trees, runs) == ("no defect file declared", [], [])
    # Never the writer's own-start retry: nothing ran, nothing passed.
    assert [kw["sid"] for kw in seen] == ["acceptance-1"]
    assert "own_start_rewrite" not in s


def test_a_set_whose_only_defect_file_is_dropped_runs_nothing(
        leerie, tmp_path, monkeypatch):
    """A defect file the writer declared but that cannot be read out of its
    checkout is dropped before validation; with no defect file left, the
    control is not run either."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    calls = []

    async def writer(**kw):
        calls.append(kw["sid"])
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir()
        (wt / "acc" / "sums.txt").write_text(DEFECT_TEST)
        (wt / "acc" / "test_defect_link.py").symlink_to(wt / "acc" / "sums.txt")
        (wt / "acc" / "test_control_zero.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc/test_defect_link.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc/test_control_zero.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    monkeypatch.setattr(leerie, "claude_p", writer)
    trees, runs = _spies(leerie, monkeypatch)
    s = _write(leerie, st, head)
    assert s["valid"] is False
    assert (s["reason"], trees, runs) == ("no defect file declared", [], [])
    assert calls == ["acceptance-1"]


def test_an_unread_support_file_does_not_decide_the_reason(
        leerie, tmp_path, monkeypatch):
    """A support file that cannot be read replaces the reason of a pass that
    ran without it; a set discarded before anything ran keeps its own."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)

    async def writer(**kw):
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir()
        (wt / "acc" / "test_control_zero.py").write_text(CONTROL_TEST)
        (wt / "acc" / "data.json").symlink_to(wt / "calc.py")
        return {"files": [
            {"path": "acc/test_control_zero.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    monkeypatch.setattr(leerie, "claude_p", writer)
    trees, runs = _spies(leerie, monkeypatch)
    s = _write(leerie, st, head)
    assert (s["reason"], trees, runs) == ("no defect file declared", [], [])


def test_a_set_with_a_defect_file_is_still_measured(leerie, tmp_path,
                                                    monkeypatch):
    """Anti-vacuity: the same harness, a defect file declared, validates the
    set in the validity tree — both files run there, and it is kept."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"]),
        "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}})
    trees, runs = _spies(leerie, monkeypatch)
    s = _write(leerie, st, head)
    assert s["valid"] is True, s
    assert trees == [head]
    assert sorted(runs) == ["acc/test_control_zero.py",
                            "acc/test_defect_sum.py"]


def test_the_phase_records_the_declared_reason(leerie, tmp_path, monkeypatch):
    """Through `phase_acceptance_write`: the discarded record carries the new
    reason, and no validity tree was made for the run."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}})
    trees, runs = _spies(leerie, monkeypatch)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []
    assert (acc["discarded"], trees, runs) == (
        [{"index": 1, "reason": "no defect file declared"}], [], [])
