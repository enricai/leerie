"""The delivery re-drive's loop stops on its two bounds (DESIGN §8 *Delivery
re-drive*; §13 *A round handed back spends no budget of any kind*): the time
budget `redrive_budget_sec` and the round ceiling
`subtask_redrive_rounds * max(1, subtasks) + 1` (#1196).

Both guards were blind: with the budget check replaced by `if False:` every
test that runs the re-drive stayed green, because each group's own budget
check still refused to drive — the loop went on adding rounds of skipped
groups. The ceiling binds only when the round ledger disagrees with the
members' counters (it "keeps a broken one from spinning"), so no test made it
fire. These drive the real `_run_delivery_redrive` on the real-git `World`
of tests/test_delivery_redrive.py (the worker, the held-out evaluator and the
test-ID diff stubbed) and assert the rounds recorded, the workers run and the
stop logged.
"""
from __future__ import annotations

import pytest

from tests.test_delivery_redrive import World


def _logged(leerie, monkeypatch) -> list[str]:
    lines: list[str] = []
    real = leerie.log

    def log(msg, *a, **k):
        lines.append(msg)
        return real(msg, *a, **k)
    monkeypatch.setattr(leerie, "log", log)
    return lines


def _spend_all(w) -> None:
    w.st.data["redrive_spent_sec"] = float(w.caps["redrive_budget_sec"])


@pytest.mark.parametrize("when, rounds, drives", [
    # Spent before the re-drive starts: no round is opened at all.
    ("on_entry", 0, 0),
    # Spent by the first round's worker: that round stands, no second opens.
    ("in_first_round", 1, 1),
])
def test_a_spent_budget_opens_no_further_round(leerie, tmp_path, monkeypatch,
                                               when, rounds, drives):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    lines = _logged(leerie, monkeypatch)
    if when == "on_entry":
        _spend_all(w)
        w.st.save()
    else:
        # The worker spends the whole budget and fixes nothing, so only the
        # budget can end the re-drive.
        w.edits = [lambda w: (_spend_all(w), w.write(
            "export const a = 1; // other\n"))]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert len(rec["rounds"]) == rounds
    assert len(w.calls) == drives
    assert any("redrive_budget_sec spent — stopping" in ln for ln in lines)
    assert rec["done"]


def test_the_round_ceiling_stops_a_ledger_its_counters_would_not(
        leerie, tmp_path, monkeypatch):
    """One live subtask (s2 blocked) at `subtask_redrive_rounds` 2: the
    ceiling is 2 * 1 + 1 = 3. The ledger already holds three charged rounds
    while s1's own counter is fresh — the disagreement the ceiling exists
    for. A shown-set defect is open (no never-handed item, no escalation), so
    nothing exempts the next round: it must not be driven."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    lines = _logged(leerie, monkeypatch)
    w.st.data["subtask_status"]["s2"] = "blocked"
    w.caps["subtask_redrive_rounds"] = 2
    w.st.data["delivery_redrive"] = {"rounds": [
        {"round": i, "groups": [{
            "group": 0, "members": ["s1"],
            "charge_draws": [{"path": ["redrive_rounds", "s1"], "n": i}]}]}
        for i in (1, 2, 3)]}
    w.st.data["redrive_rounds"] = {}
    w.st.save()
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert leerie._redrive_rounds_spent(rec) == 3
    assert w.calls == []
    assert [rd["round"] for rd in rec["rounds"]] == [1, 2, 3]
    assert any("round ceiling reached" in ln for ln in lines)
