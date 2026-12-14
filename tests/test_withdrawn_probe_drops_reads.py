"""A probe withdrawn as evidence drops its item's kept reads (DESIGN §8 *A
finished read of an item is reused on the commit it was made on*, *A probe
the task does not ask for is withdrawn*, *A confirmed probe's reading is the
task's to settle* point 5; #1195): the evidence changed, not the commit, so
no read made with the probe is reused — through both paths that withdraw
one, `_probe_tradeoff_withdraw_kept` and `_redrive_withdraw_probes`.

Executed on the real functions over a real saved probe file; no stub.
"""
from __future__ import annotations

from pathlib import Path

H, X = "a" * 40, "b" * 40
PROBE_FILE = "probe_test.py"


def _sample(probe_dir: Path, case: str = "case_1") -> dict:
    return {"confirmed": True, "case_id": case,
            "probe_saved": {"dir": str(probe_dir), "file": PROBE_FILE}}


def _read(i: int) -> dict:
    return {"row": {"item_index": i, "verdict": "met", "by": []},
            "unmet": None}


def _st(leerie, tmp_path):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    probe = tmp_path / "probe-1"
    probe.mkdir()
    (probe / PROBE_FILE).write_text("def test_case_1():\n    assert f()\n")
    other = tmp_path / "probe-2"
    other.mkdir()
    (other / PROBE_FILE).write_text("def test_case_2():\n    assert g()\n")
    st.data["delivery_gate"] = {"items": [
        {"item_index": 1, "verdict": "met",
         "falsifier": {"confirmed": True, "samples": [_sample(probe)]}},
        {"item_index": 2, "verdict": "met",
         "falsifier": {"confirmed": True,
                       "samples": [_sample(other, "case_2")]}}]}
    # Both items read on two commits.
    st.data["delivery_item_reads"] = {H: {"1": _read(1), "2": _read(2)},
                                      X: {"1": _read(1), "2": _read(2)}}
    st.save()
    return st, probe


def _reads(leerie, st) -> dict[str, list[int]]:
    return {sha: sorted(leerie._item_reads_on(st, sha)) for sha in (H, X)}


def _row(st, i: int) -> dict:
    return next(r for r in st.data["delivery_gate"]["items"]
                if r["item_index"] == i)


def test_a_tradeoff_withdrawal_drops_the_kept_probes_reads(leerie,
                                                           tmp_path):
    st, probe = _st(leerie, tmp_path)
    st.data["delivery_ratchet"] = {"watch": {
        "1": [{"sample": _sample(probe), "sha": H, "since": "r1g1"}]}}
    v = {"key": "t1", "pairs": [
        {"withdraws_kept": True, "item_index": 1,
         "probe_dir": str(probe), "probe_test_file": PROBE_FILE},
        # A pair that withdraws nothing.
        {"withdraws_kept": False, "item_index": 2,
         "probe_dir": str(tmp_path / "probe-2"),
         "probe_test_file": PROBE_FILE}]}
    assert leerie._probe_tradeoff_withdraw_kept(st, v, 0) == [1]
    s_ = _row(st, 1)["falsifier"]["samples"][0]
    assert s_["confirmed"] is False
    assert s_["withdrawn"] == {"tradeoff": "t1", "by_item": 0}
    assert _row(st, 1)["falsifier"]["confirmed"] is False
    assert leerie._ratchet_watch(st) == {}
    assert v["withdrew"] == [1]
    # Item 1's reads are gone on every commit; item 2's stay.
    assert _reads(leerie, st) == {H: [2], X: [2]}


def _redrive(leerie, tmp_path, *, rule: str):
    st, probe = _st(leerie, tmp_path)
    st.data["intent_questions"] = {"q1": {"verdict": {
        "status": "settled", "trusted": True, "answer": "no",
        "task_asks": "none"}}}
    verdicts = [{"item_index": 1, "case": "pinned::a", "form": "run",
                 "intent_qid": "q1"}]
    if rule == "task_required":
        verdicts.append({"item_index": 1, "case": "pinned::a",
                         "status": "exclusive"})
    rec: dict = {"contradiction_verdicts": verdicts}
    out = leerie._redrive_withdraw_probes(
        st, rec, [1], [{"id": "pinned::a"}],
        [{"item_index": 1, "dir": str(probe), "defect_files": [PROBE_FILE]}],
        rnd=2, gi=0)
    return st, rec, out


def test_a_redrive_withdrawal_drops_the_items_reads(leerie, tmp_path):
    st, rec, out = _redrive(leerie, tmp_path, rule="not_required")
    assert out == {1}
    s_ = _row(st, 1)["falsifier"]["samples"][0]
    assert s_["confirmed"] is False
    assert s_["withdrawn"] == {"qid": "q1", "round": 2, "group": 0}
    assert rec["withdrawn_probes"] == [{
        "item_index": 1, "probe_test_file": PROBE_FILE, "qid": "q1",
        "round": 2, "group": 0}]
    assert _reads(leerie, st) == {H: [2], X: [2]}


def test_a_task_required_verdict_withdraws_nothing(leerie, tmp_path):
    st, rec, out = _redrive(leerie, tmp_path, rule="task_required")
    assert out == set()
    assert _row(st, 1)["falsifier"]["samples"][0]["confirmed"] is True
    assert "withdrawn_probes" not in rec
    assert _reads(leerie, st) == {H: [1, 2], X: [1, 2]}
