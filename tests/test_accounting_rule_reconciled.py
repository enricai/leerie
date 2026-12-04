"""A persisted accounting value is never read in a unit it was not charged in.

DESIGN §13 *A persisted accounting value carries the rule it was charged
under*; IMPLEMENTATION §8 `accounting_rules`. Issue #673.

The defect this pins: 0.113.48 changed `redrive_spent_sec` from each
re-drive window's wall time to its worker time, and nothing recorded which
rule a stored value was charged under. A run started on 0.113.43 had 20,432 s
of wall time charged; every later resume read it as worker time against the
14,400 s budget, so the delivery re-drive stopped at once ("redrive_budget_sec
spent") with fixable items open.

The end-to-end tests drive the real `main()` twice on one run directory: a
fresh run (through the real `_run_phases` state seed, stopped at the
containment gate), then the state is rewritten to the shape an older release
left, then a real `resume` through the real `_run_phases` resume branch,
stopped at the same gate — after the branch's state seed is saved and before
anything charges.
"""
from __future__ import annotations

import json
import sys

import pytest

from tests.test_run_choices_on_resume import (  # noqa: F401 (fixture)
    RUN_ID, _fresh, _ReachedGate, run_env)


def _resume_through_run_phases(leerie, monkeypatch) -> None:
    async def _orchestrate(args, caps, leerie_dir, st, *rest):
        try:
            await leerie._run_phases(args, caps, leerie_dir, st, *rest)
        finally:
            st.release_lock()

    monkeypatch.setattr(leerie, "_orchestrate", _orchestrate)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    monkeypatch.setattr(sys, "argv", ["leerie", "resume", RUN_ID])
    with pytest.raises(_ReachedGate):
        leerie.main()


def _run_from(leerie, monkeypatch, run_env, edit) -> dict:
    """Fresh run, `edit(state)` on its state.json, real resume; the state
    the resume saved."""
    _repo, run_dir = run_env
    _fresh(leerie, monkeypatch, [])
    path = run_dir / "state.json"
    state = json.loads(path.read_text())
    # Past classification, so `resume` continues the run rather than
    # starting it again from its recorded task.
    state["current_phase"] = "phase_execute"
    edit(state)
    path.write_text(json.dumps(state))
    _resume_through_run_phases(leerie, monkeypatch)
    return json.loads(path.read_text())


def _versions(state: dict, *versions: str) -> None:
    state["leerie_version"] = versions[0]
    state["leerie_versions"] = [{"version": v, "commit": None, "at": "x"}
                                for v in versions]


def _budget_left(leerie, state: dict) -> bool:
    st = leerie.State.__new__(leerie.State)
    st.data = state
    return leerie._redrive_time_left(st, dict(leerie.DEFAULT_CAPS))


class TestResumedRun:
    def test_wall_time_charge_is_not_read_as_worker_time(
            self, leerie, monkeypatch, run_env):
        """#673's run: started on 0.113.43, resumed on 0.113.67 and now,
        20,432 s of wall time charged against a 14,400 s budget."""
        def edit(state):
            state.pop("accounting_rules", None)
            _versions(state, "0.113.43", "0.113.67")
            state["redrive_spent_sec"] = 20432.0

        state = _run_from(leerie, monkeypatch, run_env, edit)
        assert state.get("redrive_spent_sec", 0.0) == 0.0
        assert _budget_left(leerie, state) is True
        assert state["accounting_rules"] == {
            "redrive_spent_sec": "worker_time"}

    def test_worker_time_charge_from_unrecorded_releases_is_kept(
            self, leerie, monkeypatch, run_env):
        """A run only ever run by releases of the worker-time rule, made
        before the rule was recorded: its value is worker time, kept."""
        def edit(state):
            state.pop("accounting_rules", None)
            _versions(state, "0.113.48", "0.113.67")
            state["redrive_spent_sec"] = 14500.0

        state = _run_from(leerie, monkeypatch, run_env, edit)
        assert state["redrive_spent_sec"] == 14500.0
        assert _budget_left(leerie, state) is False
        assert state["accounting_rules"] == {
            "redrive_spent_sec": "worker_time"}

    def test_recorded_rule_is_read_over_the_versions(
            self, leerie, monkeypatch, run_env):
        """The recorded rule decides, not the versions: the two disagree
        here, so a read of the versions instead would drop the value."""
        def edit(state):
            _versions(state, "0.113.43")
            state["accounting_rules"] = {"redrive_spent_sec": "worker_time"}
            state["redrive_spent_sec"] = 900.5

        state = _run_from(leerie, monkeypatch, run_env, edit)
        assert state["redrive_spent_sec"] == 900.5

    def test_value_recorded_under_another_rule_is_dropped(
            self, leerie, monkeypatch, run_env):
        def edit(state):
            _versions(state, "0.113.80")
            state["accounting_rules"] = {"redrive_spent_sec": "wall_time"}
            state["redrive_spent_sec"] = 20432.0

        state = _run_from(leerie, monkeypatch, run_env, edit)
        assert "redrive_spent_sec" not in state
        assert state["accounting_rules"]["redrive_spent_sec"] == "worker_time"


def test_fresh_run_records_the_rule(leerie, monkeypatch, run_env):
    _repo, run_dir = run_env
    _fresh(leerie, monkeypatch, [])
    state = json.loads((run_dir / "state.json").read_text())
    assert state["accounting_rules"] == {"redrive_spent_sec": "worker_time"}


@pytest.mark.parametrize("versions, expected", [
    (["0.113.43"], None),
    (["0.113.47", "0.113.80"], None),
    (["0.113.48"], "worker_time"),
    (["0.114.0", "1.0.0-rc1"], "worker_time"),
    (["0.113.80", "not-a-version"], None),
])
def test_unrecorded_rule_is_read_from_every_version(leerie, versions,
                                                    expected):
    st = leerie.State.__new__(leerie.State)
    st.data = {}
    _versions(st.data, *versions)
    assert leerie._accounting_rule_charged(st, "redrive_spent_sec") \
        == expected


@pytest.mark.parametrize("versions, expected", [
    (["0.113.48", "0.113.80"], "worker_time"),
    (["0.113.43", "0.113.80"], None),
])
def test_a_record_without_the_key_reads_the_versions(leerie, versions,
                                                     expected):
    """A record made before the key joined `ACCOUNTING_RULES` does not name
    it: the version history decides, so the value is not dropped merely
    because the record predates the key."""
    st = leerie.State.__new__(leerie.State)
    st.data = {"accounting_rules": {"some_other_total": "rule"}}
    _versions(st.data, *versions)
    assert leerie._accounting_rule_charged(st, "redrive_spent_sec") \
        == expected
