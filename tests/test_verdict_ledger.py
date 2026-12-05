"""The verdict ledger (DESIGN §14 *The verdict ledger*; #713).

Every verdict leerie persists on a required item, a subtask or the task is
one `verdicts.ndjson` event, written by `State.save()` and nowhere else. These
drive the real verdict writers — the re-drive's re-read
(`_redrive_apply_item_verdicts`), the ratchet's demotion
(`_ratchet_mark_unverified`), the satisfied settlement
(`_settle_already_satisfied`), the final-verdict drop — on a real `State`,
and assert each event's values, that the ledger's fold equals what
`state.json` holds, and that a resume continues it, recording what reached
`state.json` without an event (an operator verb the launcher applied)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

RUN_ID = "verdict-ledger-run"


def _events(run_dir: Path) -> list[dict]:
    return [json.loads(line) for line in
            (run_dir / "verdicts.ndjson").read_text().splitlines()]


def _state_verdicts(leerie, st) -> dict[str, dict]:
    """The projection of what `state.json` on disk holds, as the ledger's
    fold must give it."""
    data = json.loads(st.path.read_text())
    return {k: {f: v[f] for f in leerie._VERDICT_BODY_KEYS}
            for k, v in json.loads(json.dumps(
                leerie._verdict_projection(data))).items()}


@pytest.fixture
def st(leerie, tmp_path):
    s = leerie.State(tmp_path / "state", RUN_ID)
    s.data = {
        "required_items": [{"item": "parse the flag"},
                           {"item": "report the error"}],
        "delivery_gate": {
            "final_sha": "c1", "final_tree": "t1",
            "unmet_final": [{"item_index": 1, "item": "report the error",
                             "by": ["falsifier"], "evidence": "e"}],
            "items": [
                {"item_index": 0, "item": "parse the flag", "verdict": "met",
                 "by": [], "judge": {"samples": 2, "unmet_votes": 0}},
                {"item_index": 1, "item": "report the error",
                 "verdict": "unmet", "by": ["falsifier"],
                 "judge": {"samples": 2},
                 "falsifier": {"confirmed": True, "samples": [
                     {"probe_path": "probe/err_test.x", "confirmed": True}]}},
            ]},
        "subtask_status": {"fix-001": "in_progress"},
    }
    s.save()
    yield s
    s.release_lock()


def test_first_save_records_every_verdict_with_its_provenance(leerie, st):
    by_key = {e["key"]: e for e in _events(st.run_dir)}
    assert set(by_key) == {"item:0", "item:1", "subtask:fix-001"}
    met = by_key["item:0"]
    assert (met["prev"], met["verdict"], met["checks"], met["commit"],
            met["tree"]) == (None, "met", ["judge"], "c1", "t1")
    assert met["evidence"] == {"judge_samples": 2}
    unmet = by_key["item:1"]
    assert unmet["by"] == ["falsifier"]
    assert unmet["checks"] == ["judge", "falsifier"]
    assert unmet["evidence"]["probe_paths"] == ["probe/err_test.x"]
    assert unmet["evidence"]["falsifier_confirmed"] is True
    assert by_key["subtask:fix-001"]["verdict"] == "in_progress"
    assert [e["seq"] for e in _events(st.run_dir)] == [1, 2, 3]


def test_a_save_that_changes_no_verdict_appends_nothing(leerie, st):
    before = _events(st.run_dir)
    st.data["current_phase"] = "phase 5"
    st.save()
    st.save()
    assert _events(st.run_dir) == before


def test_redrive_reread_is_an_event_linked_to_its_calls_and_round(
        leerie, st):
    st.data["delivery_redrive"] = {"rounds": [{"round": 1}],
                                   "in_flight": {"round": 2, "group": 0}}
    leerie._capture_call(st.run_dir, {"call_id": "call-a", "x": 1})
    leerie._capture_call(st.run_dir, {"call_id": "call-b", "x": 2})
    leerie._redrive_apply_item_verdicts(
        st, {1: {"unmet": False, "by": [], "evidence": "",
                 "not_inspected": False}}, "c2")
    new = [e for e in _events(st.run_dir) if e["seq"] > 3]
    assert [e["key"] for e in new] == ["item:1"]
    ev = new[0]
    assert (ev["prev"], ev["verdict"], ev["by"]) == ("unmet", "met", [])
    assert ev["checks"] == ["redrive_recheck", "falsifier"]
    # Read on c2, which is not the commit the final verdict is stamped on:
    # no tree is claimed for it.
    assert (ev["commit"], ev["tree"]) == ("c2", None)
    assert ev["evidence"]["not_inspected"] is False
    assert ev["calls"] == ["call-a", "call-b"]
    assert ev["round"] == {"round": 2, "group": 0}
    # The calls went to that event; the next one names only its own.
    leerie._capture_call(st.run_dir, {"call_id": "call-c", "x": 3})
    leerie._ratchet_mark_unverified(st, [0], "c2", "ratchet")
    last = _events(st.run_dir)[-1]
    assert (last["key"], last["prev"], last["verdict"]) == (
        "item:0", "met", "unknown")
    assert last["reason"] == "not re-verified on c2 after ratchet"
    assert last["calls"] == ["call-c"]


def test_the_same_verdict_on_another_tree_is_a_new_event(leerie, st):
    gate = st.data["delivery_gate"]
    gate.update(final_sha="c3", final_tree="t3")
    st.save()
    new = [e for e in _events(st.run_dir) if e["seq"] > 3]
    assert {(e["key"], e["prev"], e["verdict"], e["tree"]) for e in new} == {
        ("item:0", "met", "met", "t3"), ("item:1", "unmet", "unmet", "t3")}


def test_a_dropped_final_verdict_is_a_null_event(leerie, st):
    gate = st.data["delivery_gate"]
    for k in leerie._FINAL_VERDICT_KEYS:
        gate.pop(k, None)
    st.save()
    new = [e for e in _events(st.run_dir) if e["seq"] > 3]
    assert {(e["key"], e["prev"], e["verdict"], e["reason"])
            for e in new} == {("item:0", "met", None, "verdict_dropped"),
                              ("item:1", "unmet", None, "verdict_dropped")}
    assert leerie._fold_verdict_ledger(st.run_dir) == _state_verdicts(
        leerie, st)


def test_satisfied_subtasks_carry_their_evidence(leerie, st):
    leerie._settle_already_satisfied(
        "fix-001", {"reason": "settled_by_execution",
                    "evidence": "verify exits 0 on the run branch",
                    "checked": ["make verify"]}, st)
    st.data.setdefault("dropped_subtasks", {})["fix-002"] = {
        "reason": "already_satisfied", "evidence": "the flag already parses"}
    st.data["likely_already_satisfied"] = False
    st.save()
    by_key = {e["key"]: e for e in _events(st.run_dir) if e["seq"] > 3}
    sat = by_key["subtask:fix-001"]
    assert (sat["prev"], sat["verdict"], sat["checks"]) == (
        "in_progress", "complete", ["settled_by_execution"])
    assert sat["evidence"] == {"evidence": "verify exits 0 on the run branch",
                               "checked": ["make verify"]}
    plan_drop = by_key["subtask:fix-002"]
    assert (plan_drop["prev"], plan_drop["verdict"], plan_drop["checks"]) == (
        None, "dropped", ["already_satisfied"])
    assert plan_drop["evidence"]["evidence"] == "the flag already parses"
    cls = by_key["task:classifier"]
    assert (cls["verdict"], cls["checks"]) == ("not_satisfied",
                                               ["classifier"])


def test_the_fold_agrees_with_state_json(leerie, st):
    leerie._redrive_apply_item_verdicts(
        st, {1: {"unmet": False, "by": [], "evidence": "",
                 "not_inspected": False}}, "c2")
    leerie._ratchet_mark_unverified(st, [0], "c2", "ratchet")
    st.data["subtask_status"]["fix-001"] = "complete"
    st.save()
    fold = leerie._fold_verdict_ledger(st.run_dir)
    assert fold == _state_verdicts(leerie, st)
    assert {k: v["verdict"] for k, v in fold.items()} == {
        "item:0": "unknown", "item:1": "met", "subtask:fix-001": "complete"}


def test_resume_continues_the_ledger_and_records_an_operator_verb(
        leerie, st):
    st.data["subtask_status"]["fix-001"] = "blocked"
    st.data["blocked"] = {"fix-001": "needs a database"}
    st.save()
    n = len(_events(st.run_dir))
    root = st.leerie_root
    st.release_lock()
    # The launcher's accept-blocked edits state.json directly, outside any
    # State (leerie's `accept-blocked` arm).
    data = json.loads(st.path.read_text())
    data["subtask_status"]["fix-001"] = "complete"
    data["accepted_blocked"] = {"fix-001": {
        "at": "2026-12-05T00:00:00Z", "previous_status": "blocked",
        "blocker": "needs a database", "forced": False}}
    data.pop("blocked")
    st.path.write_text(json.dumps(data))
    again = leerie.State(root, RUN_ID)
    try:
        assert again.load()
        again.save()
        new = _events(again.run_dir)[n:]
        assert [(e["key"], e["prev"], e["verdict"], e["checks"], e["seq"])
                for e in new] == [("subtask:fix-001", "blocked", "complete",
                                   ["operator"], n + 1)]
        assert new[0]["evidence"]["accepted"]["blocker"] == "needs a database"
        # Nothing else is re-recorded by the new process.
        again.save()
        assert len(_events(again.run_dir)) == n + 1
        assert leerie._fold_verdict_ledger(again.run_dir) == \
            _state_verdicts(leerie, again)
    finally:
        again.release_lock()


def test_a_row_with_no_verdict_yet_is_never_an_event(leerie, st):
    st.data["delivery_gate"]["items"].append(
        {"item_index": 2, "item": "log it"})
    st.save()
    st.save()
    assert [e["key"] for e in _events(st.run_dir)
            if e["seq"] > 3] == []


def test_the_run_level_no_work_chain_is_recorded_with_its_evidence(
        leerie, st):
    """Mode 3: each decider of "no work" is an entry of its own — the
    classifier's claim, the no-work judge, the falsifier, the held-out
    check and the run's final decision with its reasons."""
    st.data.update(
        likely_already_satisfied=True,
        likely_already_satisfied_evidence="the flag parses on HEAD",
        no_work_confirmation={"classifier_evidence": "the flag parses",
                              "judge_evidence": "parse_flag handles it",
                              "checked": ["src/flags.x"]},
        no_work_falsifier={"sha": "c1", "confirmed": []},
        no_work_acceptance={"verdict": "settled_bar_holds", "advisory": 0})
    # A run ending as no work has planned and judged nothing.
    st.data["subtask_status"] = {}
    st.data.pop("delivery_gate")
    st.save()
    leerie._finish_no_work_run(
        st, {"<confirmed already-satisfied>": "parse_flag handles it"},
        reset_plan_state=False)
    by_key = {e["key"]: e for e in _events(st.run_dir)
              if e["key"].startswith("task:")}
    assert {k: v["verdict"] for k, v in by_key.items()} == {
        "task:classifier": "already_satisfied",
        "task:no_work_judge": "confirmed",
        "task:no_work_falsifier": "not_falsified",
        "task:no_work_acceptance": "settled_bar_holds",
        "task:no_work": "no_work"}
    assert by_key["task:no_work_judge"]["evidence"] == {
        "evidence": "parse_flag handles it", "checked": ["src/flags.x"]}
    assert by_key["task:no_work_falsifier"]["commit"] == "c1"
    assert by_key["task:no_work"]["evidence"] == {"reasons": {
        "<confirmed already-satisfied>": "parse_flag handles it"}}
    # A later dispute of the same claim is a new verdict of the judge.
    st.data["no_work_dispute"] = {"judge_evidence": "a case fails",
                                  "checked": []}
    st.save()
    last = _events(st.run_dir)[-1]
    assert (last["key"], last["prev"], last["verdict"]) == (
        "task:no_work_judge", "confirmed", "disputed")
    assert leerie._fold_verdict_ledger(st.run_dir) == _state_verdicts(
        leerie, st)


def test_resume_records_an_accepted_integration_finding(leerie, st):
    """`accept-integration` changes only the subtask's `integration_gate`
    entry, in `state.json` outside any `State`: the resume's first save
    records it as the operator's verdict on the subtask."""
    st.data["subtask_status"]["fix-001"] = "complete"
    st.data["integration_gate"] = {"fix-001": {
        "defects": [{"what": "a caller still passes the old flag"}],
        "advisories": [], "accepted": False, "outcome": "judged"}}
    st.save()
    n = len(_events(st.run_dir))
    assert _events(st.run_dir)[-1]["evidence"]["integration"] == {
        "outcome": "judged", "accepted": False, "accepted_at": None,
        "defects": 1}
    root = st.leerie_root
    st.release_lock()
    data = json.loads(st.path.read_text())
    entry = data["integration_gate"]["fix-001"]
    entry.update(accepted=True, accepted_at="2026-12-05T00:00:00Z",
                 accepted_defects=entry["defects"])
    st.path.write_text(json.dumps(data))
    again = leerie.State(root, RUN_ID)
    try:
        assert again.load()
        again.save()
        new = _events(again.run_dir)[n:]
        assert [(e["key"], e["prev"], e["verdict"], e["checks"])
                for e in new] == [("subtask:fix-001", "complete",
                                   "complete", ["operator"])]
        assert new[0]["evidence"]["integration"]["accepted_at"] == \
            "2026-12-05T00:00:00Z"
        assert new[0]["reason"] == (
            "integration finding accepted by the operator "
            "(accept-integration)")
    finally:
        again.release_lock()
