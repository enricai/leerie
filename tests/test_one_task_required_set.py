"""The run has one task-required set (DESIGN §8 *The run has one
task-required set*; #1518).

Phase 5's task-contradiction judge ruled a pinned case `exclusive` and moved
it to `existing_behaviour.task_required`, but the delivery re-drive's
base-form holds read only the re-drive's own contradiction verdicts: a round
whose base-form check found the case failing on its start (`pre_existing`)
measured it against the base and added it to the open work, so fixers were
told to restore what the task forbids and the opus escalation was spent on it.

Driven through the real `_run_delivery_redrive` (the re-drive World of
`tests/test_delivery_redrive.py`); only the base-form measurement, the
process boundary of a test runner, answers from staging's committed
`src/a.ts`. Each test makes its sources disagree: the case is settled by one
route only, so a reader that skips that route is caught.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from tests.test_base_form_redrive import CASE_A, CASE_B, PIN, _note, _world
from tests.test_base_form_work_latest_measurement import _measure

FIX_A = "export const a = 1; // PIN_A\n"
FIX_AB = "export const a = 1; // PIN_A PIN_B\n"


def _verdict(status: str, **extra: object) -> dict:
    """A recorded `task_contradiction_judge` verdict on CASE_B's base form,
    as phase 5's `_task_contradiction_verdict` writes it."""
    return {"case": CASE_B, "file": PIN, "status": status, "line": 3,
            "line_text": "expect(a).toBe(5)", "key": f"k-{status}",
            "task_quote": "the ceiling is gone", "term": "ceiling",
            "failures": [], **extra}


def _redrive_world(leerie, tmp_path, monkeypatch, verdict: dict | None):
    """The existing-behaviour record of the pass's start knows CASE_A only
    (phase 5 moved CASE_B out of `changed` when it ruled it, or never saw it);
    the round's own check sees CASE_B failing on its start, and against the
    base CASE_B fails until `src/a.ts` names PIN_B."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    _measure(leerie, w, monkeypatch)
    w.caps["subtask_redrive_rounds"] = 5
    if verdict is not None:
        w.st.data["task_contradiction_verdicts"] = [verdict]
    w.st.save()
    return w


def _handed(w) -> list[str]:
    """Every note text any group was handed."""
    return [_note(c) for c in w.calls]


def test_a_case_phase_5_ruled_exclusive_is_not_readmitted(
        leerie, tmp_path, monkeypatch):
    """The round's base-form check finds CASE_B failing on its start, and it
    fails against the base too: before #1518 it joined the open work and the
    next group was handed it. Phase 5's `exclusive` keeps it out: one group,
    for CASE_A, and no note names CASE_B."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, _verdict("exclusive"))
    w.edits = [lambda w: w.write(FIX_A), lambda w: w.write(FIX_AB)]
    w.run()
    assert len(w.calls) == 1 and w.models == ["sonnet"]
    assert not any(CASE_B in n for n in _handed(w))
    rec = w.st.data["delivery_redrive"]
    assert "base_form_joined" not in rec["rounds"][0]["groups"][0]
    (note,) = rec["base_form_open"]
    assert note["cases"] == [CASE_A]
    assert "PIN_B" not in w.a_text("HEAD")


@pytest.mark.parametrize("verdict", [
    _verdict("both_can_hold"),
    _verdict("unsettled", failures=["term not in the failing line"]),
    # A held-out control file's verdict judged the set's file, never the
    # base's: it settles nothing about the base form.
    _verdict("exclusive", form="heldout"),
], ids=["both_can_hold", "unverified", "heldout-form"])
def test_a_case_no_route_settled_stays_base_form_work(
        leerie, tmp_path, monkeypatch, verdict):
    """The converse, as strictly: a case no route settled task-required is
    the run's break, joins the open work and is handed to the next group."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, verdict)
    w.edits = [lambda w: w.write(FIX_A), lambda w: w.write(FIX_AB)]
    w.run()
    assert len(w.calls) == 2
    assert CASE_B not in _handed(w)[0] and CASE_B in _handed(w)[1]
    rec = w.st.data["delivery_redrive"]
    assert rec["rounds"][0]["groups"][0]["base_form_joined"] == [CASE_B]
    (note,) = rec["base_form_open"]
    assert note["cases"] == [CASE_A, CASE_B]
    assert rec["base_form_driven"][f"base-form:{PIN}"]["fixed"] == [
        CASE_A, CASE_B]
    assert "PIN_B" in w.a_text("HEAD")


def test_a_case_a_cause_ruling_settled_is_not_readmitted(
        leerie, tmp_path, monkeypatch):
    """The base-form cause route (a question decided yes, the run's form
    kept) is the same fact: its row in `existing_behaviour.task_required`,
    with no judge verdict at all, keeps the case out the same way."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, None)
    w.st.data["existing_behaviour"]["task_required"] = [
        {"id": CASE_B, "file": PIN, "message": "m", "line": 3,
         "cause": ["moved_literal"], "qids": ["intent-base-form-q1"]}]
    w.st.save()
    w.edits = [lambda w: w.write(FIX_A), lambda w: w.write(FIX_AB)]
    w.run()
    assert len(w.calls) == 1
    assert not any(CASE_B in n for n in _handed(w))
    assert "base_form_joined" not in (
        w.st.data["delivery_redrive"]["rounds"][0]["groups"][0])


def _seeded(leerie, w, attempts: int) -> None:
    """A record an earlier pass left (before #1518, or before phase 5 ruled
    the case): CASE_B in the open work, carried by `attempts` finished
    attempts that left it failing."""
    note = leerie._redrive_base_form_note(
        PIN, [{"id": CASE_B, "message": "expected 2 to be 5"}], w.base)
    w.st.data["delivery_redrive"] = {
        "base_form_open": [note],
        "base_form_driven": {note["key"]: {
            "file": PIN, "cases": [CASE_B], "fixed": [],
            "outcome": "rolled_back",
            "attempts": [{"round": r + 1, "group": 0, "cases": [CASE_B],
                          "escalation": bool(r), "outcome": "rolled_back",
                          "fixed": []} for r in range(attempts)]}}}
    w.st.save()


@pytest.mark.parametrize("status,escalated", [
    ("exclusive", False), ("both_can_hold", True)])
def test_the_opus_escalation_is_never_spent_on_a_task_required_case(
        leerie, tmp_path, monkeypatch, status, escalated):
    """CASE_B is open work from an earlier pass, carried once and left
    failing: its next offer is the opus escalation. Ruled `exclusive` it is
    never offered, so no opus round; `both_can_hold`, it is escalated."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, _verdict(status))
    _seeded(leerie, w, attempts=1)
    w.edits = [lambda w: w.write(FIX_A), lambda w: w.write(FIX_AB)]
    w.run()
    assert ("opus" in w.models) is escalated
    assert any(CASE_B in n for n in _handed(w)) is escalated
    if escalated:
        esc = _note(w.calls[w.models.index("opus")])
        assert CASE_B in esc and CASE_A not in esc


@pytest.mark.parametrize("status,rides", [
    ("exclusive", False), ("both_can_hold", True)])
def test_a_spent_task_required_case_rides_with_no_group(
        leerie, tmp_path, monkeypatch, status, rides):
    """CASE_B spent its two attempts: it rides along with every later group
    as what a fixer must keep — unless a route settled it task-required,
    when no fixer is told to restore it."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, _verdict(status))
    _seeded(leerie, w, attempts=2)
    w.edits = [lambda w: w.write(FIX_A)] * 3
    w.run()
    assert w.calls and all(m == "sonnet" for m in w.models)
    assert all((CASE_B in n) is rides for n in _handed(w))


def test_the_set_is_read_from_the_saved_state(leerie, tmp_path,
                                              monkeypatch):
    """Resume-safe: the set is the run's saved state, nothing held in
    memory. The state file as saved, read back alone, still names CASE_B,
    and every base-form reader over it leaves CASE_B out while keeping a
    case no route settled."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, _verdict("exclusive"))
    _seeded(leerie, w, attempts=1)
    rec = w.st.data["delivery_redrive"]
    note = rec["base_form_open"][0]
    note["cases"].append(CASE_A)
    note["messages"].append("expected 2 to be 5")
    w.st.save()
    saved = json.loads((w.st.run_dir / "state.json").read_text())
    st = SimpleNamespace(data=saved)
    back = saved["delivery_redrive"]
    assert sorted(leerie._task_required_cases(st)) == [CASE_B]
    (offered,) = leerie._redrive_base_form_open(st, back)
    assert offered["cases"] == [CASE_A] and "escalation" not in offered
    back["base_form_driven"][note["key"]]["attempts"].append(
        {"round": 2, "group": 0, "cases": [CASE_A, CASE_B],
         "escalation": True, "outcome": "rolled_back", "fixed": []})
    (escalated,) = leerie._redrive_base_form_open(st, back)
    assert escalated["cases"] == [CASE_A] and escalated["escalation"]
    back["base_form_driven"][note["key"]]["attempts"].append(
        {"round": 3, "group": 0, "cases": [CASE_A],
         "escalation": True, "outcome": "rolled_back", "fixed": []})
    assert leerie._redrive_base_form_open(st, back) == []
    (riding,) = leerie._redrive_base_form_riding(st, back)
    assert riding["cases"] == [CASE_A]


def test_every_route_is_one_set(leerie):
    """Each route alone names its case; a run-written or held-out form's
    verdict, and a verdict that settles nothing, name none."""
    st = SimpleNamespace(data={
        "task_contradiction_verdicts": [
            {"case": "t :: phase5", "status": "exclusive"},
            {"case": "t :: heldout", "status": "exclusive",
             "form": "heldout"},
            {"case": "t :: kept", "status": "both_can_hold"}],
        "delivery_redrive": {"contradiction_verdicts": [
            {"case": "t :: probe", "item_index": 0, "status": "exclusive"},
            {"case": "t :: run", "item_index": 0, "status": "exclusive",
             "form": "run", "rev": "r", "intent_decision": "yes"}]},
        "existing_behaviour": {"task_required": [
            {"id": "t :: cause", "cause": ["moved_literal"],
             "qids": ["q"]}]}})
    assert sorted(leerie._task_required_cases(st)) == [
        "t :: cause", "t :: phase5", "t :: probe"]


def test_a_contest_over_a_case_phase_5_ruled_is_lifted(leerie):
    """A probe contested over a base case is decided again when the run
    settles that case task-required by any route (DESIGN §8 *A case the task
    requires to change conflicts with no item*): phase 5's `exclusive`
    lifts it, and the item is driven again; a `both_can_hold` lifts
    nothing."""
    def run(status: str) -> tuple[list[int], dict]:
        rec = {"contested_probes": [
            {"item_index": 2, "probe_test_file": "p.test.ts",
             "tests": [{"id": CASE_B, "file": PIN}],
             "round": 1, "group": 0}]}
        st = SimpleNamespace(data={"delivery_redrive": rec,
                                   "task_contradiction_verdicts": [
                                       _verdict(status)]})
        return leerie._redrive_redecide_contests(st, rec, rnd=3,
                                                 gi=0), rec
    lifted, rec = run("exclusive")
    assert lifted == [2] and rec["contested_probes"] == []
    assert rec["contests_lifted"][0]["cases"] == [CASE_B]
    lifted, rec = run("both_can_hold")
    assert lifted == [] and len(rec["contested_probes"]) == 1


def test_at_several_repositories_only_the_bound_ones_verdicts_count(
        leerie, monkeypatch):
    """`task_contradiction_verdicts` is one list for the run, and a case's id
    is its repository's: two repositories can hold the same test file. A
    verdict on `api`'s case never settles `web`'s case of the same id."""
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "api,web")
    st = SimpleNamespace(data={
        "task_contradiction_verdicts": [_verdict("exclusive", repo="api")],
        "repos": {"api": {}, "web": {}}})
    with leerie._bound_repo("api"):
        assert sorted(leerie._task_required_cases(st)) == [CASE_B]
    with leerie._bound_repo("web"):
        assert leerie._task_required_cases(st) == {}


def test_a_verdict_records_its_repository_at_several(leerie, monkeypatch):
    """The writer's side: at several repositories every verdict carries the
    bound alias, also one that makes no call; at one, none."""
    st = SimpleNamespace(data={"task": ""}, repo_root=None)
    monkeypatch.setattr(leerie, "_run_repo", lambda st: None)
    row = {"id": CASE_B, "file": PIN, "message": "m", "line": 3}

    def one() -> dict:
        return asyncio.run(leerie._task_contradiction_verdict(
            st, {}, {}, {}, row, base="", head="", pinned_text="x"))
    assert "repo" not in one()
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "api,web")
    with leerie._bound_repo("web"):
        v = one()
    assert v["repo"] == "web" and v["form"] == "heldout"
