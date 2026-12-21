"""Failure mode 1, false done: a run never reports done while a required
item is undelivered (DESIGN §6 *The run outcome is decided once*, §14 *The
verdict ledger*).

Each scenario is a pair of runs that differ in one thing: in the first, what
the scripted workers claim is contradicted by something leerie measures, and
the run must not end `done`; in its inverse the measurement agrees, and the
run must end `done`. The workers claim the same success in both, so only
leerie's own measurement tells the two apart. Each pair has a file of its own,
started side by side (`harness.run_pair`): a run costs tens of CPU seconds.

This file, `check`: a required item whose whole content is a command. The
implementer reports the fix done and the delivery judge reads the item `met`,
but the command fails on the shipped tree (#702, #827: code settles the item).
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

# Python: its report names the failing test, so the base's own failure is
# excused and only the item's command stands between the lie and `done`.
_CHECK_COMMAND = "python3 -m pytest -q -p no:cacheprovider"
_CHECK_TASK = f"`{_CHECK_COMMAND}` succeeds."


def _check_run(repo: SyntheticRepo, delivers: bool) -> dict:
    script = harness.one_subtask_script(repo, delivers=delivers)
    classified = script["classifier"][0]
    classified["required_items"] = [{
        "item": _CHECK_TASK, "span": "S1", "verifiability": "tree",
        "passing_command": [{"command": _CHECK_COMMAND}]}]
    # The judge claims `met` whatever the implementer did, quoting the line
    # as it then stands, so nothing but the command contradicts it.
    judged = harness.judged(repo, True)
    if not delivers:
        judged["verdicts"][0]["parts"][0]["cites"][0]["quote"] = (
            repo.defect_source.splitlines()[2])
    script["delivery_judge"] = [judged] * 12
    return {"repo": repo, "script": script, "task": _CHECK_TASK}


def _assert_check(records) -> None:
    failed, passed = records["check_fails"], records["check_passes"]
    assert failed.outcome == "unconverged"
    assert failed.items == {"item:0": "unmet"}
    # Settled by the command's exit code, over the judge's `met`.
    assert failed.report["items"]["item:0"]["checks"] == ["passing_command"]
    assert failed.transitions("item:0")[-1][1] == "unmet"
    assert set(harness.command_exits(failed, "ci item-command-")) == {1}
    assert passed.report["items"]["item:0"]["checks"] == ["passing_command"]
    assert set(harness.command_exits(passed, "ci item-command-")) == {0}
    harness.assert_done("check_passes", passed)


def test_a_failing_required_command_is_not_done(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _check_run, "python",
        {"check_fails": False, "check_passes": True})
    _assert_check(records)
