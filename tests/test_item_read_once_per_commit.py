"""A finished read of an item is reused on the commit it was made on (DESIGN
§8 *A finished read of an item is reused on the commit it was made on*;
#823).

Live (#823, an unconverged TypeScript run, leerie 0.113.143 → 0.113.146):
the commit that shipped was read at detection's full bar four times with
nothing changed between. A re-drive pass that drove nothing compared its
end with the first pass's start, a day earlier, and counted only re-check
reads, so detection's read of that very commit was "not read"; the fresh
draw flipped item 1 to unmet, and a rollback to the same commit read it a
fourth time, the row having kept only the rolled-back round's read. Each
resume ran detection whole on a HEAD whose items carried reads of it.

Each test drives the real path — `_run_delivery_redrive`,
`_restamp_verdict_on_head`, `_run_delivery_detection` — with only the
workers (`claude_p`) stubbed, or the read boundary
(`_redrive_recheck_items`) recorded. Synthetic text."""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _prompt_checklists
from tests.test_delivery_detection import (ITEMS, _detection_env,
                                           _falsifier_stub,
                                           _repo as _det_repo, _st, _staging)
from tests.test_met_items_refalsified_after_kept_rounds import (
    EFFORTS, ITEM0, ITEM1, MODELS, _repo)


@pytest.fixture(autouse=True)
def _quiet_host(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def _row(gate: dict, i: int) -> dict:
    return next(r for r in gate["items"] if r["item_index"] == i)


def _met(i: int) -> dict:
    return {"unmet": False, "by": [], "evidence": ""}


def _unmet(ev: str) -> dict:
    return {"unmet": True, "by": ["judge"], "evidence": ev,
            "evidence_by": {"judge": ev}}


# --- a pass that drives nothing over a detection verdict of HEAD -----------

def test_a_pass_that_drives_nothing_reads_no_item_again(
        leerie, tmp_path, monkeypatch):
    """Detection read HEAD (item 0 met, item 1 unmet); an earlier pass,
    started on the run's base, left the record open; this pass's budget is
    spent, so it drives nothing. It ends on the commit it started on, which
    detection read: no item is judged or falsified again, and item 0 keeps
    detection's met. Before #823 the pass compared HEAD with the first
    pass's start and counted only re-check reads, so item 0 was judged and
    falsified afresh on the commit detection had just read."""
    repo, base, head = _repo(tmp_path)
    items = [{"item": ITEM0, "span": "S1", "verifiability": "tree"},
             {"item": ITEM1, "span": "S2", "verifiability": "tree"}]
    st = _st(leerie, tmp_path, repo, base, required_items=items)
    staging = _staging(st, repo, head)
    st.data["subtask_status"] = {"s1": "complete"}
    st.data["delivery_gate"] = {
        "final_sha": head,
        "final_tree": _git(staging, "rev-parse", "HEAD^{tree}"),
        "unmet_final": [
            {"item_index": 1, "item": ITEM1, "evidence": "mul adds",
             "by": ["judge"], "evidence_by": {"judge": "mul adds"}}],
        "items": [
            {"item_index": 0, "item": ITEM0, "verdict": "met", "by": [],
             "falsifier": {"confirmed": False, "samples": []}},
            {"item_index": 1, "item": ITEM1, "verdict": "unmet",
             "by": ["judge"]}]}
    # An earlier pass's record: started on the base, not done.
    st.data["delivery_redrive"] = {"start_sha": base, "rounds": []}
    st.data["redrive_spent_sec"] = 10 ** 9
    st.save()
    (st.run_dir / "plan.json").write_text(json.dumps({"subtasks": {
        "s1": {"id": "s1", "title": "calc", "intent": "fix calc",
               "change_kind": "fix", "files_likely_touched": ["calc.py"],
               "claims": {"sites": [], "items": [
                   {"item_index": 0, "kind": "deliverable"},
                   {"item_index": 1, "kind": "deliverable"}]}}}}))
    keys: list[str] = []

    async def workers(**kw):
        keys.append(kw["schema_key"])
        if kw["schema_key"] == "delivery_judge":
            lists = _prompt_checklists(kw["user_prompt"])
            return {"verdicts": [{
                "item_index": i, "evidence": "read", "met": False,
                "parts": [{"requirement": "r", "kind": "static",
                           "status": "unmet", "checklist_index": j,
                           "cites": []} for j in lists[i]]}
                for i in sorted(lists)]}
        return {}
    monkeypatch.setattr(leerie, "claude_p", workers)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(max_parallel=1, falsifier_samples=3)
    asyncio.run(leerie._run_delivery_redrive(st.run_dir, st, caps, MODELS,
                                             EFFORTS))
    assert _git(staging, "rev-parse", "HEAD") == head
    assert [k for k in keys if k in ("delivery_judge", "falsifier")] == []
    gate = st.data["delivery_gate"]
    assert _row(gate, 0)["verdict"] == "met"
    assert "redrive_recheck" not in _row(gate, 0)
    assert [u["item_index"] for u in gate["unmet_final"]] == [1]
    # The pass's start is this pass's, not the earlier pass's.
    assert st.data["delivery_redrive"]["start_sha"] == head


def test_detections_read_counts_as_a_read_of_its_commit(leerie, tmp_path):
    """`_redrive_met_unread`: a met row detection wrote (no re-check stamp)
    was read on the gate's `final_sha`, so it is not unread there — and is
    on any other commit."""
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data = {"required_items": [{"item": ITEM0, "verifiability": "tree"},
                                  {"item": ITEM1, "verifiability": "tree"}],
               "delivery_gate": {"final_sha": "D", "unmet_final": [],
                                 "items": [
                                     {"item_index": 0, "verdict": "met"},
                                     {"item_index": 1, "verdict": "met",
                                      "redrive_recheck": {"sha": "E"}}]}}
    unread = leerie._redrive_met_unread
    assert unread(st, "D") == [1]
    assert unread(st, "E") == [0]
    assert unread(st, "F") == [0, 1]


def test_a_row_put_back_from_another_commit_is_not_read_on_this_one(
        leerie, tmp_path):
    """Detection read item 0 met on A and its read was kept; staging went
    back to A, which put that row back. The gate's verdict is of B, where no
    read of item 0 was kept (it was unknown there). The row carries no
    commit of its own, so it is not a read of B: item 0 is read there, not
    shipped on A's met."""
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data = {"required_items": [{"item": ITEM0, "verifiability": "tree"}],
               "delivery_gate": {"final_sha": "A", "unmet_final": [],
                                 "items": [{"item_index": 0,
                                            "verdict": "met", "by": []}]}}
    leerie._record_item_reads(st, "A", [0], ("met", "unmet"))
    st.data["delivery_gate"] = {"final_sha": "B", "unmet_final": [],
                                "items": [{"item_index": 0,
                                           "verdict": "unknown", "by": []}]}
    assert leerie._reuse_item_reads(st, "A", [0]) == []
    assert _row(st.data["delivery_gate"], 0)["verdict"] == "met"
    assert leerie._redrive_met_unread(st, "B") == [0]
    assert leerie._redrive_items_unread(st, [0], "B", "B") == [0]
    assert leerie._redrive_met_unread(st, "A") == []


# --- returning to a commit restores its read --------------------------------

def _two_reads(leerie, tmp_path):
    """Item 0 met and item 1 read met on HEAD, then both read again on
    another commit X (item 1 unmet there) — the gate now describes X, as
    after a kept round that a rollback then undoes."""
    repo, head = _det_repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, required_items=[
        {"item": ITEM0, "span": "S1", "verifiability": "tree"},
        {"item": ITEM1, "span": "S2", "verifiability": "tree"}])
    staging = _staging(st, repo, head)
    st.data["delivery_gate"] = {
        "final_sha": head, "unmet_final": [],
        "items": [{"item_index": 0, "item": ITEM0, "verdict": "met",
                   "by": []},
                  {"item_index": 1, "item": ITEM1, "verdict": "met",
                   "by": []}]}
    st.save()
    leerie._redrive_apply_read(st, {0: _met(0), 1: _met(1)}, head, None)
    other = "a" * 40
    leerie._redrive_apply_read(st, {0: _met(0),
                                    1: _unmet("mul still adds on X")},
                               other, None)
    gate = st.data["delivery_gate"]
    gate["final_sha"] = other
    st.data["delivery_gate"] = gate
    st.save()
    assert _row(gate, 1)["verdict"] == "unmet"
    return st, staging, head, other


def test_a_commit_returned_to_takes_its_read_and_draws_none(
        leerie, tmp_path, monkeypatch):
    """Staging is back on HEAD (a rollback) while the verdict describes X:
    the re-stamp on HEAD takes each item's finished read of HEAD — item 1
    met again, `unmet_final` empty, stamped HEAD — and draws no read.
    Before #823 a row kept only its last read, so every item was read on
    HEAD again."""
    st, staging, head, other = _two_reads(leerie, tmp_path)
    reads: list[list[int]] = []

    async def recheck(_ld, _st, _c, _m, _e, _staging, indices):
        reads.append(list(indices))
        return {}
    monkeypatch.setattr(leerie, "_redrive_recheck_items", recheck)
    asyncio.run(leerie._restamp_verdict_on_head(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, staging))
    assert reads == []
    gate = st.data["delivery_gate"]
    assert gate["final_sha"] == head
    assert _row(gate, 1)["verdict"] == "met"
    assert _row(gate, 1)["redrive_recheck"]["sha"] == head
    assert gate["unmet_final"] == []


def test_a_read_no_sample_inspected_is_read_again(leerie, tmp_path):
    """A re-check of H in which no sample inspected item 0 (`not_inspected`)
    read nothing there: nothing is kept for it, so the next need to read it
    on H reads it — while a met read of H is kept and taken."""
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data = {"delivery_gate": {"final_sha": "X", "unmet_final": [],
                                 "items": [{"item_index": 0,
                                            "verdict": "met", "by": []},
                                           {"item_index": 1,
                                            "verdict": "met", "by": []}]}}
    leerie._redrive_apply_read(
        st, {0: {"unmet": False, "by": [], "evidence": "", "unknown": True,
                 "not_inspected": True},
             1: _met(1)}, "H", None)
    assert _row(st.data["delivery_gate"], 0)["verdict"] == "unknown"
    assert set(leerie._item_reads_on(st, "H")) == {1}
    assert leerie._reuse_item_reads(st, "H", [0, 1]) == [0]


def test_a_withdrawn_probe_drops_the_items_reads(leerie, tmp_path,
                                                 monkeypatch):
    """The evidence changed, not the commit: once an item's reads are
    dropped (`_redrive_withdraw_probes` drops them), returning to HEAD
    reads it again; the other item still takes its read."""
    st, staging, head, other = _two_reads(leerie, tmp_path)
    leerie._drop_item_reads(st, [1])
    reads: list[list[int]] = []

    async def recheck(_ld, _st, _c, _m, _e, _staging, indices):
        reads.append(list(indices))
        return {i: _met(i) for i in indices}
    monkeypatch.setattr(leerie, "_redrive_recheck_items", recheck)
    asyncio.run(leerie._restamp_verdict_on_head(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, staging))
    assert reads == [[1]]
    assert st.data["delivery_gate"]["final_sha"] == head


# --- detection on a resume reads only what HEAD has no read of -------------

def _resume_env(leerie, tmp_path, monkeypatch, read_on_head: list[int]):
    """Detection's environment (ITEMS: 0 and 3 falsified, 1 external, 2
    settled by its untouched paths), with a verdict of another commit and a
    finished re-check read of HEAD for `read_on_head`."""
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          judged=False, k=1)
    rows = [{"item_index": i, "item": it["item"],
             "verdict": "external" if it["verifiability"] == "external"
             else "met", "by": []} for i, it in enumerate(ITEMS)]
    st.data["delivery_gate"] = {"final_sha": "b" * 40, "unmet_final": [],
                                "items": rows}
    st.save()
    leerie._redrive_apply_read(st, {i: _met(i) for i in read_on_head}, head,
                               None)
    return head, st, caps


def test_detection_on_a_resume_reads_nothing_already_read_on_head(
        leerie, tmp_path, monkeypatch):
    head, st, caps = _resume_env(leerie, tmp_path, monkeypatch, [0, 2, 3])
    calls = _falsifier_stub(leerie, monkeypatch, st, lambda kw, n: {})
    asyncio.run(leerie._run_delivery_detection(st.run_dir, st, caps, MODELS,
                                               EFFORTS))
    assert [c["schema_key"] for c in calls
            if c["schema_key"] in ("delivery_judge", "falsifier")] == []
    gate = st.data["delivery_gate"]
    assert gate["final_sha"] == head
    assert gate["final_judge"]["source"] == "reads"
    assert [(r["item_index"], r["verdict"]) for r in gate["items"]] == [
        (0, "met"), (1, "external"), (2, "met"), (3, "met")]
    assert _row(gate, 0)["redrive_recheck"]["sha"] == head


def test_detection_on_a_resume_reads_only_the_items_head_has_no_read_of(
        leerie, tmp_path, monkeypatch):
    head, st, caps = _resume_env(leerie, tmp_path, monkeypatch, [0, 2])
    calls = _falsifier_stub(leerie, monkeypatch, st,
                            lambda kw, n: {"verdict": "could_not_demonstrate"})
    asyncio.run(leerie._run_delivery_detection(st.run_dir, st, caps, MODELS,
                                               EFFORTS))
    judged = sorted({i for c in calls if c["schema_key"] == "delivery_judge"
                     for i in _prompt_checklists(c["user_prompt"])})
    assert judged == [3]
    falsified = [c for c in calls if c["schema_key"] == "falsifier"]
    assert len(falsified) == 1          # k=1, item 3 only
    gate = st.data["delivery_gate"]
    assert gate["final_sha"] == head
    # Item 0 keeps its read of HEAD; item 3 is detection's read now, kept too.
    assert _row(gate, 0)["redrive_recheck"]["sha"] == head
    assert "redrive_recheck" not in _row(gate, 3)
    assert set(leerie._item_reads_on(st, head)) == {0, 2, 3}
