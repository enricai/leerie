"""A saved probe is never replaced (DESIGN §8 *A saved probe is never
replaced*, issue #603).

An item is falsified more than once in a run (at detection and again by a
re-check on a moved head). Its confirmed probe used to be kept in one store
per item, `acceptance/probes/i<k>/`, emptied before every save, so a later
probe of the same item deleted the one a scheduled keep-both swing still
named: the next re-drive round's self-check raised `FileNotFoundError`
copying it and the swings never ran. With the same path and other bytes it
did not even crash: the swing ran the wrong probe.

Driven on the real path: the real `_falsifier_save_probe`, the real keep-both
scheduling (`_redrive_keep_both_schedule`, `_redrive_keep_both_open`), the
real probe sets (`_redrive_probe_sets`) and the real self-check copy
(`_selfcheck_prepare`). Nothing is stubbed.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_redrive_selfcheck_out_of_tree import _fixture  # noqa: E402

FIRST = "def test_first():\n    assert 'first' == 'kept'\n"
SECOND = "def test_second():\n    assert 'second' == 'kept'\n"


def _world(leerie, tmp_path: Path):
    repo, _st, _sets = _fixture(tmp_path)
    st = leerie.State(tmp_path / "state", "run-603")
    st.repo_root = repo
    lane = tmp_path / "lane"
    lane.mkdir()
    return repo, st, lane


def _probe(lane: Path, rel: str, src: str) -> dict:
    p_ = lane / rel
    p_.parent.mkdir(parents=True, exist_ok=True)
    p_.write_text(src)
    return {"probe_path": rel}


def _schedule_keep_both(leerie, probe: dict) -> dict:
    """Item 1's probe broke one pinned case the contradiction judge found
    reconcilable: one keep-both swing is scheduled, carrying that probe."""
    rec = {"contradiction_verdicts": [
        {"item_index": 1, "case": "c1", "status": "both_can_hold"}]}
    live = [{"kind": "unmet_item", "item_index": 1, "item": "item one",
             "probe": probe}]
    assert leerie._redrive_keep_both_schedule(
        rec, live, [1], [{"id": "c1"}], rnd=1, gi=0) == {1}
    return rec


def _selfcheck_probe_text(leerie, st, repo: Path, rec: dict) -> str:
    """What the next round's swing is handed: the open keep-both notes'
    probe sets, copied into its self-check."""
    sets = leerie._redrive_probe_sets(leerie._redrive_keep_both_open(rec))
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, [],
                                   "delivery-redrive-r2-g0", probes=sets)
    return Path(sc["probes"][1]).read_text()


@pytest.mark.parametrize("second_rel", ["probe/second.test.py",
                                        "probe/first.test.py"],
                         ids=["another-path", "same-path-other-bytes"])
def test_a_later_probe_of_the_item_leaves_the_scheduled_swings_probe(
        leerie, tmp_path, second_rel):
    repo, st, lane = _world(leerie, tmp_path)
    first = leerie._falsifier_save_probe(
        st, lane, 1, _probe(lane, "probe/first.test.py", FIRST))
    rec = _schedule_keep_both(leerie, first)
    # A later falsifier pass (a re-check on a moved head) confirms another
    # probe of item 1 and saves it, as detection did.
    second = leerie._falsifier_save_probe(
        st, lane, 1, _probe(lane, second_rel, SECOND))
    # The next round hands the swing its probe: the first, byte for byte.
    assert _selfcheck_probe_text(leerie, st, repo, rec) == FIRST
    assert Path(first["dir"], first["file"]).read_text() == FIRST
    assert Path(second["dir"], second["file"]).read_text() == SECOND
    assert second["dir"] != first["dir"]


def test_the_same_probe_saved_again_is_the_same_store(leerie, tmp_path):
    _repo, st, lane = _world(leerie, tmp_path)
    res = _probe(lane, "probe/first.test.py", FIRST)
    a = leerie._falsifier_save_probe(st, lane, 1, res)
    b = leerie._falsifier_save_probe(st, lane, 1, res)
    assert a == b
    root = st.run_dir / "acceptance" / "probes"
    digest = leerie._probe_digest("probe/first.test.py", FIRST.encode())
    assert a == {"dir": str(root / f"i1-{digest}"),
                 "file": "probe/first.test.py"}
    assert sorted(p_.name for p_ in root.iterdir()) == [f"i1-{digest}"]
    assert Path(a["dir"], a["file"]).read_text() == FIRST


def test_the_store_name_is_the_evidence_key_digest(leerie, tmp_path):
    """One identity for a saved probe: the store's name and the re-drive's
    evidence key (`_redrive_probe_key`) read the same digest."""
    _repo, st, lane = _world(leerie, tmp_path)
    saved = leerie._falsifier_save_probe(
        st, lane, 2, _probe(lane, "probe/first.test.py", FIRST))
    key = leerie._redrive_probe_key({"falsifier": {"samples": [
        {"confirmed": True, "probe_saved": saved}]}})
    assert key == "falsifier:" + Path(saved["dir"]).name.removeprefix("i2-")
