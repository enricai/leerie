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

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import _delivery_tree  # noqa: E402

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
    """The re-read names the calls its re-judge made (`call_ids`, which
    `_redrive_recheck_items` carries from the judge's detail), never the
    calls that ran before it: a worker call no check's verdict rests on (an
    implementer's, say) is credited to nothing."""
    st.data["delivery_redrive"] = {"rounds": [{"round": 1}],
                                   "in_flight": {"round": 2, "group": 0}}
    leerie._capture_call(st.run_dir, {"call_id": "implementer-1", "x": 0})
    leerie._redrive_apply_item_verdicts(
        st, {1: {"unmet": False, "by": [], "evidence": "",
                 "not_inspected": False,
                 "call_ids": ["call-a", "call-b"]}}, "c2")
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
    # The ratchet's downgrade is the ratchet's, on its commit, by no worker
    # call: never the detection judge whose record the row still carries,
    # and never a call that merely ran before it.
    leerie._capture_call(st.run_dir, {"call_id": "call-c", "x": 3})
    leerie._ratchet_mark_unverified(st, [0], "c2", "ratchet")
    last = _events(st.run_dir)[-1]
    assert (last["key"], last["prev"], last["verdict"]) == (
        "item:0", "met", "unknown")
    assert last["checks"] == ["delivery_ratchet"]
    assert (last["commit"], last["tree"]) == ("c2", None)
    assert last["evidence"] == {"label": "ratchet"}
    assert last["reason"] == "not re-verified on c2 after ratchet"
    assert last["calls"] == []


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
                for e in new] == [
            ("integration:fix-001", "not_accepted", "accepted",
             ["operator"]),
            ("subtask:fix-001", "complete", "complete", ["operator"])]
        assert new[1]["evidence"]["integration"]["accepted_at"] == \
            "2026-12-05T00:00:00Z"
        assert new[0]["reason"] == new[1]["reason"] == (
            "integration finding accepted by the operator "
            "(accept-integration)")
    finally:
        again.release_lock()


# --- #715: each verdict names the calls that reached it ----------------------

def _called_ids(run_dir: Path) -> list[str]:
    return [json.loads(line)["call_id"] for line in
            (run_dir / "calls.ndjson").read_text().splitlines() if line]


def _record_call(leerie, st, call_type: str) -> None:
    """What the real `claude_p` does for every call it makes."""
    leerie._capture_call(st.run_dir, {"call_id": str(uuid.uuid4()),
                                      "run_id": st.run_id,
                                      "call_type": call_type})


@pytest.fixture
def bare(leerie, tmp_path):
    s = leerie.State(tmp_path / "bare", RUN_ID)
    yield s
    s.release_lock()


def test_a_call_scope_holds_the_ids_claude_p_recorded(leerie, bare,
                                                      monkeypatch):
    """The real `claude_p` (only `_invoke` stubbed): the ids a scope collects
    are the ids written to calls.ndjson by the calls made beneath it,
    gathered ones included, and a scope sees nothing recorded outside it."""
    st = bare
    st.data = {"telemetry": {"calls": 0, "cost_usd": 0.0,
                             "input_tokens": 0, "output_tokens": 0},
               "verbosity": "quiet"}

    async def fake_invoke(*a, **kw):
        return {"type": "result", "subtype": "success", "is_error": False,
                "terminal_reason": "completed", "result": "{}",
                "structured_output": {"answer": 1},
                "usage": {"input_tokens": 1, "output_tokens": 1}}
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)

    async def one(sid: str) -> None:
        await leerie.claude_p(
            user_prompt="u", system_prompt="s", schema_key="classifier",
            cwd=str(st.run_dir), allowed_tools="Read", max_turns=5,
            autonomous=False, caps={"worker_timeout_sec": 60,
                                    "max_total_workers": 99},
            st=st, model="sonnet", sid=sid)

    async def run() -> tuple[list[str], list[str]]:
        await one("before")
        with leerie._calls_collected() as outer:
            with leerie._calls_collected() as inner:
                await one("x")
            await asyncio.gather(one("y"), one("z"))
        await one("after")
        return outer, inner

    outer, inner = asyncio.run(run())
    called = _called_ids(st.run_dir)
    assert len(called) == 5
    assert inner == [called[1]]
    assert sorted(outer) == sorted(called[1:4])


def test_a_satisfied_decision_names_its_call_and_base(leerie, bare,
                                                      tmp_path, monkeypatch):
    """`_filter_satisfied_subtasks`: each probe decision is a `satisfied:<id>`
    event naming the call that reached it — not its sibling's, though both
    ran concurrently — and the base it was reached on."""
    import subprocess
    repo = _delivery_tree(tmp_path / "repo")
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                         capture_output=True, text=True,
                         check=True).stdout.strip()
    st = bare
    st.data = {"planning_worktree": str(repo), "worker_count": 0,
               "verbosity": "quiet"}
    plans = [{"domain": "d", "status": "ready", "subtasks": [
        {"id": "feat-001", "title": "t", "success_criteria_seed": "s"},
        {"id": "feat-002", "title": "t", "success_criteria_seed": "s"}]}]

    async def probe(*, sid, st, **_kw):
        _record_call(leerie, st, "satisfied_probe")
        await asyncio.sleep(0)
        if sid.endswith("feat-001"):
            return {"satisfied": True, "evidence": "on HEAD",
                    "checked": ["src/feature.py"]}
        return {"satisfied": False, "evidence": "missing",
                "unsatisfied_reason": "not_implemented"}
    monkeypatch.setattr(leerie, "claude_p", probe)
    monkeypatch.setattr(leerie, "_falsify_satisfied_drops",
                        lambda *a, **k: asyncio.sleep(0))
    asyncio.run(leerie._filter_satisfied_subtasks(
        plans, repo, st, {"max_parallel": 2, "max_total_workers": 99},
        {"satisfied_probe": "sonnet"}, {"satisfied_probe": None}))

    cache = st.data["satisfied_probe_cache"]
    called = _called_ids(st.run_dir)
    assert len(called) == 2
    one, two = cache["feat-001"]["call_ids"], cache["feat-002"]["call_ids"]
    assert len(one) == len(two) == 1
    assert sorted(one + two) == sorted(called)
    ev = {e["key"]: e for e in _events(st.run_dir)}
    sat = ev["satisfied:feat-001"]
    assert (sat["verdict"], sat["checks"], sat["commit"], sat["calls"]) == (
        "already_satisfied", ["satisfied_probe"], sha, one)
    assert sat["evidence"] == {"evidence": "on HEAD",
                               "checked": ["src/feature.py"]}
    other = ev["satisfied:feat-002"]
    assert (other["verdict"], other["reason"], other["calls"]) == (
        "not_satisfied", "not_implemented", two)


def test_a_judge_pass_names_every_call_its_item_rests_on(leerie, bare,
                                                         monkeypatch):
    """`_delivery_judge_unmet`: an item's detail carries its enumerator's and
    judge's calls in the order recorded, and the pass's `item:<n>:after`
    event carries them with the pass's commit and tree."""
    st = bare
    st.data = {"task": "t", "worker_count": 0}
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    st.repo_root = staging

    async def judge(**kw):
        _record_call(leerie, st, kw["schema_key"])
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"verdicts": [{
            "item_index": 0, "met": True, "evidence": "e",
            "parts": [{"requirement": "the feature exists",
                       "kind": "in_tree", "status": "met",
                       "checklist_index": 0,
                       "cites": [{"path": "RECORD", "line_start": 0,
                                  "line_end": 0, "quote": "q"}]}]}]}
    monkeypatch.setattr(leerie, "claude_p", judge)
    details: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "t", [{"item": "the feature exists"}], staging, st,
        dict(leerie.DEFAULT_CAPS), {}, {}, "final", item_details=details))

    called = _called_ids(st.run_dir)
    assert len(called) >= 2
    assert details[0]["call_ids"] == called
    st.data["delivery_gate"] = {"judged_after": leerie._delivery_judged_record(
        "c" * 40, unmet, details, "d" * 40)}
    st.save()
    (ev,) = [e for e in _events(st.run_dir) if e["key"] == "item:0:after"]
    assert (ev["kind"], ev["id"], ev["stage"]) == ("item", 0, "after")
    assert ev["calls"] == called
    assert (ev["commit"], ev["tree"]) == ("c" * 40, "d" * 40)
    assert ev["verdict"] == ("unmet" if unmet else
                             "unknown" if leerie._judged_unknown_reason(
                                 details[0]) else "met")


def test_a_detection_pass_records_each_items_reading(leerie, bare):
    """Both passes' readings of an item are events of their own — the before
    pass's unmet, settled by execution, and the after pass's met — each on
    its own commit, with its own calls."""
    st = bare
    st.data = {"delivery_gate": {
        "judged_before": {"sha": "a" * 40, "tree": "b" * 40,
                          "unmet": [{"item_index": 0,
                                     "settled_by": "execution"}],
                          "details": [{"item_index": 0, "samples": 3,
                                       "unmet_votes": 3,
                                       "call_ids": ["j-0"]}]},
        "judged_after": {"sha": "c" * 40, "tree": "d" * 40, "unmet": [],
                         "details": [{"item_index": 0, "samples": 3,
                                      "unmet_votes": 0,
                                      "call_ids": ["j-1", "j-2"]}]}}}
    st.save()
    ev = {e["key"]: e for e in _events(st.run_dir)}
    assert set(ev) == {"item:0:before", "item:0:after"}
    before, after = ev["item:0:before"], ev["item:0:after"]
    assert (before["verdict"], before["by"], before["checks"],
            before["commit"], before["tree"], before["calls"]) == (
        "unmet", ["execution"], ["execution"], "a" * 40, "b" * 40, ["j-0"])
    assert (after["verdict"], after["checks"], after["commit"],
            after["calls"]) == ("met", ["judge"], "c" * 40, ["j-1", "j-2"])
    assert after["evidence"] == {"judge_samples": 3, "unmet_votes": 0}


def test_a_recheck_reading_names_its_own_commit_tree_and_calls(leerie, bare):
    """A re-drive re-check's verdict is that reading's — its commit, its tree
    and its calls — never the detection judge's the row still carries."""
    st = bare
    st.data = {"delivery_gate": {
        "final_sha": "a" * 40, "final_tree": "b" * 40, "unmet_final": [],
        "items": [{"item_index": 0, "item": "x", "verdict": "met", "by": [],
                   "judge": {"samples": 3, "call_ids": ["detect-1"]},
                   "redrive_recheck": {"sha": "e" * 40, "tree": "9" * 40,
                                       "call_ids": ["recheck-1"],
                                       "not_inspected": False}}]}}
    st.save()
    (ev,) = _events(st.run_dir)
    assert ev["checks"] == ["redrive_recheck"]
    assert ev["calls"] == ["recheck-1"]
    assert (ev["commit"], ev["tree"]) == ("e" * 40, "9" * 40)


def test_a_final_verdict_names_every_call_in_order(leerie, bare):
    """Final detection's unmet, shown by a falsifier: the event names the
    judge's calls, then each falsifier sample's, in sample order."""
    st = bare
    st.data = {"delivery_gate": {
        "final_sha": "a" * 40, "final_tree": "b" * 40,
        "unmet_final": [{"item_index": 0, "item": "x", "by": ["falsifier"],
                         "evidence": "long prose"}],
        "items": [{
            "item_index": 0, "item": "x", "verdict": "unmet",
            "by": ["falsifier"],
            "judge": {"samples": 3, "unmet_votes": 0,
                      "call_ids": ["j-1", "j-2"]},
            "falsifier": {"confirmed": True, "samples": [
                {"sample": 0, "confirmed": False, "call_ids": ["f-0"]},
                {"sample": 1, "confirmed": True, "call_ids": ["f-1", "f-1r"],
                 "probe_path": "tests/probe_x.test.ts"}]}}]}}
    st.save()
    (ev,) = _events(st.run_dir)
    assert ev["checks"] == ["judge", "falsifier"]
    assert ev["calls"] == ["j-1", "j-2", "f-0", "f-1", "f-1r"]
    assert ev["evidence"]["probe_paths"] == ["tests/probe_x.test.ts"]


def test_a_judges_acceptance_is_no_operators(leerie, bare):
    """An integration verdict the judge reached is the judge's — on the
    subtask entry too — and only an operator's `accept-integration`
    (`accepted_at`) is credited to the operator."""
    st = bare
    st.data = {"subtask_status": {"feat-001": "complete"},
               "integration_gate": {"feat-001": {
                   "accepted": True, "outcome": "repaired", "defects": [],
                   "judged_sha": "c" * 40, "call_ids": ["ij-2"]}}}
    st.save()
    ev = {e["key"]: e for e in _events(st.run_dir)}
    gate = ev["integration:feat-001"]
    assert (gate["verdict"], gate["checks"], gate["commit"], gate["calls"],
            gate["reason"]) == ("accepted", ["integration_judge"], "c" * 40,
                                ["ij-2"], "")
    assert ev["subtask:feat-001"]["checks"] == []


def test_an_integration_verdict_names_the_judge_calls_it_rests_on(
        leerie, tmp_path, monkeypatch):
    """The real `_run_integration_judge_gate` over a real two-parent merge:
    the judge rejects, the integrator repairs, the re-judge passes. The
    rejection names the first judge call, the acceptance the re-judge's —
    never the integrator's."""
    from tests.test_integration_repair_loop import (DEFECT, SID, _run,
                                                    _setup, _Workers)

    class _Recorded(_Workers):
        async def __call__(self, **kw):
            _record_call(leerie, kw["st"], kw["schema_key"])
            return await super().__call__(**kw)

    st, staging, _p1, _merge = _setup(leerie, tmp_path)
    assert _run(leerie, st, staging, monkeypatch,
                _Recorded(staging, [[DEFECT], []])) is True
    by_type = [(json.loads(line)["call_type"], json.loads(line)["call_id"])
               for line in (st.run_dir / "calls.ndjson").read_text()
               .splitlines() if line]
    assert [t for t, _ in by_type] == ["integration_judge", "integrator",
                                       "integration_judge"]
    first, rejudge = by_type[0][1], by_type[2][1]
    rec = st.data["integration_gate"][SID]
    assert rec["outcome"] == "repaired"
    assert rec["call_ids"] == [rejudge]
    ev = [e for e in _events(st.run_dir) if e["key"] == f"integration:{SID}"]
    assert [(e["verdict"], e["calls"]) for e in ev] == [
        ("not_accepted", [first]), ("accepted", [rejudge])]
    assert all(e["checks"] == ["integration_judge"] for e in ev)
