"""A held-out set that is written is kept, whatever stops the phase (DESIGN
§8 *A held-out set that is written is kept, whatever stops the phase*; #916).

Phase 2 writes its held-out sets in parallel, and the acceptance record was
saved only once every writer had returned. A pause (the account's rate
limit) while some writers were still running lost every set already
finished: the resume wrote all of them again — the writer, its checkout's
install and its validation — and drew a fresh set in place of one already
validated.

Real paths: a real pytest repository, the real run repository, real `State`
re-opened from disk between invocations (a resume is a new process: the
install memo is cleared too), the real `phase_acceptance_write`,
`_acceptance_write_indices`, `_write_acceptance_set` with its real checkout,
install and validation, the real `_acceptance_measure_unmeasured` and the
real `_run_phases`. Stubbed: the `acceptance_writer` worker (`claude_p`),
which raises the real `RateLimitedExit` for the writers the pause stops.
Synthetic names only.
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (CONTROL_TEST, DEFECT_TEST, EFFORTS,
                                        MODELS, _caps, _repo, _st)
from tests.test_resume_planning_reentry import (_StopAtExecute, _args,
                                                _stub_common)

SET = {"acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"]),
       "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}
RUN = "run-a"


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()
    yield
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()


def _new_process(leerie, st):
    """What a resume starts from: the run's state as it is on disk, and no
    in-memory install memo."""
    for memo in (leerie._DEPS_INSTALLED, leerie._DEPS_FAILED,
                 leerie._DEPS_FAIL_REASON, leerie._KEPT_TREES,
                 leerie._KEPT_INSTALLS):
        memo.clear()
    st.release_lock()
    again = leerie.State(st.leerie_root, RUN, repo_root=st.repo_root)
    assert again.load()
    return again


def _on_disk(st) -> dict:
    return json.loads((st.run_dir / "state.json").read_text())


class _Writers:
    """`acceptance_writer` by set index: writes SET for every index in
    `write`, and raises the real rate-limit pause for every index in
    `pause`, once every index in `first` has returned from
    `_write_acceptance_set` (so the pause strictly follows them)."""

    def __init__(self, leerie, monkeypatch, *, pause=(), first=()):
        self.spawned: list[int] = []
        self.returned: dict[int, dict] = {}
        self.pause, self.first = set(pause), set(first)
        self._done: asyncio.Event | None = None
        real = leerie._write_acceptance_set

        async def write_set(k, *a, **kw):
            r = await real(k, *a, **kw)
            self.returned[k] = copy.deepcopy(r)
            if self.first <= set(self.returned):
                self._event().set()
            return r

        async def claude_p(**kw):
            assert kw["schema_key"] == "acceptance_writer", kw["schema_key"]
            k = int(kw["sid"].split("-")[-1])
            self.spawned.append(k)
            if k in self.pause:
                await self._event().wait()
                raise leerie.RateLimitedExit(None, "five_hour limit reached",
                                             limit_type="five_hour")
            decl = []
            for rel, (kind, text, cases) in SET.items():
                p = Path(kw["cwd"]) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text)
                decl.append({"path": rel, "kind": kind, "cases": cases,
                             "failure_mode": "assertion"})
            return {"files": decl}
        monkeypatch.setattr(leerie, "_write_acceptance_set", write_set)
        monkeypatch.setattr(leerie, "claude_p", claude_p)

    def _event(self) -> asyncio.Event:
        if self._done is None:
            self._done = asyncio.Event()
        return self._done


def _installs(leerie, monkeypatch) -> list[str]:
    seen: list[str] = []
    real = leerie._ensure_worktree_deps

    async def deps(path, *a, **k):
        seen.append(str(path))
        return await real(path, *a, **k)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    return seen


def _write(leerie, st, n):
    return asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, {**_caps(leerie, n), "max_parallel": n},
        MODELS, EFFORTS))


def _files(set_: dict) -> dict[str, str]:
    root = Path(set_["dir"])
    return {str(p.relative_to(root)): p.read_text()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_set_written_before_a_pause_is_not_written_again(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    w = _Writers(leerie, monkeypatch, pause={2, 3, 4, 5}, first={1})
    with pytest.raises(leerie.RateLimitedExit):
        _write(leerie, st, 5)
    assert w.returned[1]["valid"] is True, w.returned[1]
    # Recorded the moment it settled, on disk before the pause stopped the
    # phase: the set as it was validated, at the commit it was validated at.
    rec = _on_disk(st)["acceptance_written"]
    assert rec["base"] == head
    want = {k: v for k, v in w.returned[1].items() if k != "declared_defect"}
    assert rec["sets"] == [want]
    assert "acceptance" not in _on_disk(st)
    files_before = _files(want)
    assert set(files_before) == set(SET)

    st = _new_process(leerie, st)
    w = _Writers(leerie, monkeypatch)
    installs = _installs(leerie, monkeypatch)
    acc = _write(leerie, st, 5)
    # Only the four unfinished writers run; the finished one is neither
    # spawned nor has its checkout installed.
    assert sorted(w.spawned) == [2, 3, 4, 5]
    assert sorted(w.returned) == [2, 3, 4, 5]
    one = str(leerie._helper_worktree_path(st, "acceptance-1"))
    assert one not in installs
    assert sum(str(leerie._helper_worktree_path(st, f"acceptance-{k}"))
               in installs for k in (2, 3, 4, 5)) == 4
    # The record holds writer 1's set exactly as it was validated, beside
    # the four new ones; its files are the ones it was validated with.
    assert [s_["index"] for s_ in acc["sets"]] == [1, 2, 3, 4, 5]
    assert {k: acc["sets"][0][k] for k in want} == want
    assert _files(acc["sets"][0]) == files_before
    assert acc["written"] == 5 and acc["discarded"] == []


def test_a_set_recorded_at_another_commit_is_written_afresh(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    other = "0" * 40
    stale = {"index": 1, "valid": True, "dir": str(st.run_dir / "nowhere"),
             "defect_files": ["acc/old.py"], "control_files": []}
    st.data["acceptance_written"] = {"base": other, "sets": [stale]}
    st.save()
    w = _Writers(leerie, monkeypatch)
    acc = _write(leerie, st, 2)
    assert sorted(w.spawned) == [1, 2]
    assert [s_["index"] for s_ in acc["sets"]] == [1, 2]
    assert acc["sets"][0]["defect_files"] == ["acc/test_defect_sum.py"]
    assert st.data["acceptance_written"]["base"] == head
    assert sorted(s_["index"] for s_ in
                  st.data["acceptance_written"]["sets"]) == [1, 2]


def test_a_set_recorded_unmeasured_is_written_again(
        leerie, tmp_path, monkeypatch):
    """Unmeasured is no verdict (DESIGN §8 *An unmeasured held-out set is
    unfinished work*): its record keeps nothing, and the set is written and
    validated again."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    st.data["acceptance_written"] = {"base": head, "sets": [
        {"index": 1, "valid": False, "infrastructure": "tree not built"}]}
    st.save()
    w = _Writers(leerie, monkeypatch)
    acc = _write(leerie, st, 1)
    assert w.spawned == [1]
    assert [s_["index"] for s_ in acc["sets"]] == [1]
    assert "unmeasured" not in acc
    assert [(r["index"], r["valid"]) for r in
            st.data["acceptance_written"]["sets"]] == [(1, True)]


def test_a_re_measure_keeps_a_set_written_before_a_pause(
        leerie, tmp_path, monkeypatch):
    """The resume's re-write of unmeasured sets keeps what it finished too,
    and the per-set records end in the save that records its merge."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    st.data["acceptance"] = {
        "validity_base": head, "report_base": head, "sets": [],
        "written": 2, "discarded": [],
        "unmeasured": [{"index": 1, "error": "tree not built"},
                       {"index": 2, "error": "tree not built"}]}
    st.save()
    caps = {**_caps(leerie, 2), "max_parallel": 2}
    w = _Writers(leerie, monkeypatch, pause={2}, first={1})
    with pytest.raises(leerie.RateLimitedExit):
        asyncio.run(leerie._acceptance_measure_unmeasured(
            st.data["task"], st, caps, MODELS, EFFORTS))
    disk = _on_disk(st)
    assert [s_["index"] for s_ in disk["acceptance_written"]["sets"]] == [1]
    assert [u["index"] for u in disk["acceptance"]["unmeasured"]] == [1, 2]

    st = _new_process(leerie, st)
    w = _Writers(leerie, monkeypatch)
    got = asyncio.run(leerie._acceptance_measure_unmeasured(
        st.data["task"], st, caps, MODELS, EFFORTS))
    assert w.spawned == [2]
    assert [s_["index"] for s_ in got] == [1, 2]
    disk = _on_disk(st)
    assert [s_["index"] for s_ in disk["acceptance"]["sets"]] == [1, 2]
    assert "unmeasured" not in disk["acceptance"]
    assert "acceptance_written" not in disk


def test_run_phases_records_the_whole_from_the_kept_sets_and_drops_them(
        leerie, tmp_path, monkeypatch):
    """The real `_run_phases` resume of a run paused in phase 2: no writer
    runs for the set already written, the acceptance record holds it, and
    the per-set records are gone from disk in the save that records it."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    caps = {**_caps(leerie, 1), "max_parallel": 1}
    w = _Writers(leerie, monkeypatch)
    asyncio.run(leerie._acceptance_write_indices(
        st.data["task"], st, caps, MODELS, EFFORTS, head, [1]))
    assert w.spawned == [1]
    kept = _on_disk(st)["acceptance_written"]["sets"][0]
    assert kept["valid"] is True
    st.data.update({"plans_after_classify": [], "artifact_registry": [],
                    "provision": {"recipe": [], "gate": {}}})
    st.save()

    st = _new_process(leerie, st)
    calls: dict = {}
    _stub_common(leerie, monkeypatch, calls)
    w = _Writers(leerie, monkeypatch)
    try:
        asyncio.run(leerie._run_phases(
            _args(), caps, st.run_dir, st, "codebase", "normal",
            MODELS, EFFORTS))
    except _StopAtExecute:
        pass
    assert w.spawned == []
    disk = _on_disk(st)
    assert [s_["index"] for s_ in disk["acceptance"]["sets"]] == [1]
    assert {k: disk["acceptance"]["sets"][0][k] for k in kept} == kept
    assert "acceptance_written" not in disk
    assert "acceptance_written" not in st.data
