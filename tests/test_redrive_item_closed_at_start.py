"""An unmet item whose confirmed probe an earlier re-drive group made pass is
handed to no later group of the round (DESIGN §8 *Delivery re-drive* rule 3;
#944).

In one finished run three re-drive groups in a row were each handed an item
on the commit where the group before had just made its confirmed probe pass
— the ratchet had logged it passing there. Each fixer reported the probe
already passing; one returned `nothing_to_change`, its round not refunded;
one committed a speculative change. Here the same shape runs on the real
re-drive (`tests/test_delivery_redrive.py`'s World: a real git repo, the real
routing, group loop, probe re-runs, ratchet and `probe_results`): two
subtasks that share no file both claim one item, unmet on a shown confirmed
probe alone. Only the workers (`claude_p`) and the probe runner's report are
stubbed.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_delivery_redrive import World, _git
from tests.test_falsifier_probe_shown import (CASE, ITEMS, PROBE_REL, _row,
                                              _save_probe, _unmet)

CID = f"{PROBE_REL} :: {CASE}"
GOOD = "export const a = 1; // EXPORTED\n"


def _world(leerie, tmp_path, monkeypatch) -> tuple[World, dict]:
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS, unmet=_unmet(),
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}],
                      "s2": [{"item_index": 0, "kind": "deliverable"}]})
    w.install(monkeypatch)
    inner = leerie._evaluate_acceptance_sets

    async def runner(st, caps, tree, sets, label, *, rev="HEAD",
                     confirm=True):
        # The probe's runner: its case passes once src/a.ts says EXPORTED,
        # reported as the real runner reports it (the passing cases and the
        # commit run), so the real `_saved_probe_rerun_verdict` records it.
        out = await inner(st, caps, tree, sets, label, rev=rev,
                          confirm=confirm)
        sha = _git(w.staging, "rev-parse", rev)
        text = w.a_text(rev)
        res = []
        for s_, r in zip(sets, out):
            rel = s_["defect_files"][0]
            if rel == PROBE_REL:
                ok = "EXPORTED" in text
                r = {**r, "passed": ok, "failing_files": [] if ok else [rel]}
                if ok:
                    r["passing_cases"] = {rel: [CID]}
            res.append({**r, "sha": sha})
        return res
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", runner)
    row = _row(_save_probe(w.st.run_dir), lead_sets=[])
    row["falsifier"]["samples"][0]["case_id"] = CID
    w.st.data["delivery_gate"].update(items=[row])
    w.st.save()
    return w, row


def test_a_later_group_is_not_handed_an_item_whose_probe_passes_on_its_start(
        leerie, tmp_path, monkeypatch):
    w, _row_ = _world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write(GOOD)]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g0, g1 = rec["rounds"][0]["groups"]
    assert g0["members"] == ["s1"] and g1["members"] == ["s2"]
    # Group 0 made the probe pass, measured by its own re-run of it.
    assert g0["probes_after"] == {"0": "pass"}
    assert w.a_text(g0["post_sha"]) == GOOD.strip()
    # Group 1 starts on that commit: the item is closed there, never handed
    # on, and the group is skipped without a draw or a worker.
    assert g1["items_closed"] == ["item-0"]
    assert g1["skipped"] == "nothing_left"
    assert "pre_sha" not in g1 and "charge_draws" not in g1
    assert g1["notes"] == []
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0"]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert _git(w.staging, "rev-parse", "HEAD") == g0["post_sha"]


def test_a_later_group_is_still_handed_an_item_whose_probe_still_fails(
        leerie, tmp_path, monkeypatch):
    # The converse: group 0 does not make the probe pass, so group 1's start
    # reads no pass and the item reaches it as before.
    w, _row_ = _world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // tried\n"),
               lambda w: (w.staging / "src" / "b.ts").write_text("// b\n")
               or _git(w.staging, "commit", "-qam", "b")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert g0["probes_after"] == {"0": "fail"}
    assert "items_closed" not in g1
    assert g1["notes"] == ["unmet_item"] and "pre_sha" in g1
    assert [c["sid"] for c in w.calls][:2] == ["delivery-redrive-r1-g0",
                                          "delivery-redrive-r1-g1"]
    assert '"kind": "unmet_item"' in w.calls[1]["prompt"]


def _note(**kw) -> dict:
    return {"kind": "unmet_item", "key": "item-0", "item_index": 0,
            "by": ["falsifier"], **kw}


def _st_probe(leerie, tmp_path):
    st = leerie.State(tmp_path / "state", "run-x")
    d = tmp_path / "probe"
    (d / PROBE_REL).parent.mkdir(parents=True)
    (d / PROBE_REL).write_text("probe body\n")
    row = _row(d, lead_sets=[])
    row["falsifier"]["samples"][0]["case_id"] = CID
    st.data["delivery_gate"] = {"items": [row]}
    probe = leerie._falsifier_shown_probe(row, [], None)
    key = leerie._probe_result_key(b"probe body\n", CID, "tests", "a" * 40)
    return st, probe, key


def test_only_a_pass_read_on_that_commit_closes_a_probe_only_item(
        leerie, tmp_path):
    st, probe, key = _st_probe(leerie, tmp_path)
    n = _note(probe=probe)
    sha = "a" * 40
    # No reading on the start: open.
    assert leerie._redrive_items_passing_at(st, [n], sha) == set()
    leerie._probe_result_put(st, key, "fail", sha=sha, case_id=CID, by="set")
    assert leerie._redrive_items_passing_at(st, [n], sha) == set()
    leerie._probe_result_put(st, key, "pass", sha=sha, case_id=CID, by="set")
    assert leerie._redrive_items_passing_at(st, [n], sha) == {"item-0"}
    # The same pass read on another commit says nothing of this one.
    assert leerie._redrive_items_passing_at(st, [n], "b" * 40) == set()
    # Evidence the start cannot settle keeps the item open.
    assert leerie._redrive_items_passing_at(
        st, [_note(probe=probe, by=["falsifier", "judge"])], sha) == set()
    assert leerie._redrive_items_passing_at(
        st, [_note(by=["judge"])], sha) == set()
    # Another kind is never an item.
    assert leerie._redrive_items_passing_at(
        st, [{**n, "kind": "keep_both_case"}], sha) == set()


def test_the_open_rule_closes_an_item_on_passing_only(leerie):
    def open_(kind: str, passing: set[str]) -> bool:
        return leerie._redrive_open_at_start(
            {"kind": kind, "key": "k", "item_index": 0, "file": "f"},
            failing={"k"}, held={"k"}, cleared=set(), closed=set(),
            base_forms_open={"k"}, round_bf=set(), keep_both_open={"k"},
            round_kb=set(), passing=passing)
    assert open_("unmet_item", set()) is True
    assert open_("unmet_item", {"k"}) is False
    # `passing` is an item's reading: no other kind closes on it.
    for kind in leerie._REDRIVE_ROUTES:
        if kind != "unmet_item":
            assert open_(kind, {"k"}) is True, kind


def test_the_probe_file_is_read_beneath_its_dir(leerie, tmp_path):
    # The helper reads leerie's saved copy, never through a link.
    st, probe, key = _st_probe(leerie, tmp_path)
    p_ = Path(probe["dir"]) / PROBE_REL
    p_.unlink()
    p_.symlink_to(tmp_path / "elsewhere")
    (tmp_path / "elsewhere").write_text("probe body\n")
    leerie._probe_result_put(st, key, "pass", sha="a" * 40, case_id=CID,
                             by="set")
    assert leerie._redrive_items_passing_at(
        st, [_note(probe=probe)], "a" * 40) == set()
