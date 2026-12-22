"""A trade against the run's own test is judged, and a conflict stops only its
pair's work (DESIGN §8 *Delivery re-drive* rules 5 and 6, *A held-out set case
the run's test contradicts is judged the same way*; issue #684).

Measured on a target repository's run: a re-drive commit fixed a held-out set
file and broke one case of a test the run itself had written. The old path
read that only as a trade: no contradiction judge saw it, the rollback note
called it "this existing test … Keep it passing", the next attempt broke it
again, and the `conflict` stopped the whole re-drive — a base-form regression
another group had already been shown how to fix was never driven again, and
the held-back sets were never run.

Every test drives the real `_run_delivery_redrive` over a real git repository
(and, for the run-written case, a real pytest: the set evaluated in the
held-out sandbox, the failing-test-ID diff under B*, the base-form check).
Stubbed: `claude_p` (the implementer, committing in staging; the judge and the
intent resolver, answering recorded verdicts), the facts script's read of a
pytest file (`_facts_for`), and, in the conflict-scope test, the set
evaluation (`tests/test_delivery_redrive.py`'s `World`).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import tests.test_delivery_redrive as tdr
import tests.test_shown_probe_contest as tsp
from tests.conftest import run_git_out as _git
from tests.test_contradiction_judge import EXCLUSIVE
from tests.test_redrive_run_written_contradiction import (  # noqa: F401
    PIN_AGREES, RunWritten, _quiet)
from tests.test_shown_probe_contest import HONEST, PIN_ID, PIN_REL, PIN_SRC

# The shown held-out set's case: the opposite of the run's own test
# (`add(2, 2) == 0`) for the same input, as EXCLUSIVE's quotes say.
SET_SRC = ("from calc import add\n\n\n"
           "def test_d():\n"
           "    assert add(2, 2) == 4\n")
SET_CASE = f"1:{tsp.SET_REL}::acc.test_d :: acc.test_d.test_d"


# === a conflict stops only its pair's work (rules 5, 6) ======================

def test_a_conflict_on_the_shown_sets_still_runs_the_held_back_round(
        leerie, tmp_path, monkeypatch):
    """Four sets, two held back. Two attempts each fix both shown sets'
    defect file by breaking their control: the recurring pairs are a
    conflict. The shown defect files are not driven again, but the held-back
    sets — work the pair does not involve — still get their round."""
    w = tdr.World(leerie, tmp_path, n_sets=4)
    # The runner's measured failing IDs, as real results carry them: the
    # held-back note names those, never a failing file's declared cases.
    w.runner_names = True
    # A round left for the held-back work after the two trades.
    w.caps["subtask_redrive_rounds"] = 3
    w.install(monkeypatch)

    def trade(w):
        w.write("export const a = 1; // FIXED BROKE\n")

    def general(w):
        w.write("export const a = 1; // GENERAL\n")
    w.edits = [trade, trade, general]
    w.run()
    rec = w.st.data["delivery_redrive"]
    [c] = rec["conflicts"]
    assert c["round"] == 2
    assert c["pairs"] == [[f"{i}:{tdr.DEFECT}", f"{j}:{tdr.CONTROL}"]
                          for i in (1, 2) for j in (1, 2)]
    assert "conflict" not in rec
    # The conflict did not end the re-drive: a third drive, the held-back
    # round, naming the held-back cases and none of the conflicted files.
    assert len(w.calls) == 3
    r3 = rec["rounds"][2]
    assert r3["held_mode"] is True
    [g3] = r3["groups"]
    assert g3["notes"] == ["held_defect"]
    assert "case 3" in w.calls[2]["prompt"]
    assert "case 4" in w.calls[2]["prompt"]
    assert not g3.get("rolled_back"), g3.get("rollback_reason")
    assert g3["held_fixed"] == [f"3:{tdr.HELD}", f"4:{tdr.HELD}"]
    # What shipped is the held-back fix; the conflicted files stay failing.
    assert "GENERAL" in w.a_text("HEAD")
    assert w.L._decide_outcome(w.st, any_commits=True) == "unconverged"
    assert c["reason"] in w.st.data["outcome_reasons"]
    assert f"held-out set 1's {tdr.DEFECT}" in c["reason"]


def test_a_legacy_single_conflict_is_still_an_outcome_reason(leerie):
    """A state written before conflicts were a list carries one `conflict`:
    it is still read, alongside any listed ones."""
    rec = {"conflict": {"pairs": [["1:a", "b"]], "round": 1, "reason": "old"},
           "conflicts": [{"pairs": [["2:c", "d"]], "round": 3,
                          "reason": "new"}]}
    assert [c["reason"] for c in leerie._redrive_conflicts(rec)] == [
        "new", "old"]
    assert leerie._redrive_conflicted(rec) == {"1:a", "2:c"}
    assert leerie._redrive_conflicts(None) == []


# === the run's own test is judged against the set case (rule 4) =============

class SetTrade(RunWritten):
    """`RunWritten` (the run's own `tests/test_pin.py` pins `add(2, 2) == 0`)
    with required item 0 already met and the shown held-out set's case
    asserting `add(2, 2) == 4`, failing on the start: the only work is the
    set, and fixing it breaks the run's test."""

    def __init__(self, leerie, tmp_path: Path, verdicts: list[dict], *,
                 intent: str, rounds: int = 2):
        super().__init__(leerie, tmp_path, verdicts, intent=intent,
                         rounds=rounds)
        (Path(self.sets[0]["dir"]) / tsp.SET_REL).write_text(SET_SRC)
        final = asyncio.run(leerie._evaluate_acceptance_sets(
            self.st, self._caps(), str(self.staging), self.sets, "start2"))
        assert final[0]["failing_files"] == [tsp.SET_REL]
        self.st.data["acceptance"]["gate"] = {"final_sha": self.head,
                                              "final": final}
        self.st.data["delivery_gate"]["unmet_final"] = []
        self.st.data["delivery_gate"]["items"][0]["verdict"] = "met"
        self.st.save()


def _fix(w) -> None:
    w.commit({"calc.py": HONEST})


def _change_run_test(w) -> None:
    w.commit({PIN_REL: PIN_AGREES}, msg="the run's test agrees with the set")


def test_a_set_case_the_task_requires_changes_the_run_test_in_the_same_round(
        leerie, tmp_path, monkeypatch):
    """#684's shape: the commit fixes the set case and breaks only the run's
    own test. It is judged against the set case (the set file as the set has
    it), the resolver says the task requires the set's behaviour, the same
    implementer changes the run's test, and the round is kept: no trade, no
    conflict, every test green."""
    w = SetTrade(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    [g] = tsp._groups(rec)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["fixed"] == [f"1:{tsp.SET_REL}"]
    assert g.get("new_failures") == [] and not g.get("trade")
    assert rec["trade_pairs"] == [] and rec["conflicts"] == []
    # Judged once, shown the run's test as the run wrote it and the set file.
    [payload] = w.judged
    assert payload[f"pinned/{PIN_REL}"] == PIN_SRC
    assert payload[f"independent/{tsp.SET_REL}"] == SET_SRC
    [v] = rec["contradiction_verdicts"]
    assert (v["form"], v["status"], v["intent_decision"]) == (
        "run", "exclusive", "yes")
    assert v["set_case"] == SET_CASE and v["item_index"] is None
    # The resolver was asked about the held-out case, with every item.
    [r] = w.resolved
    assert "held-out acceptance case `acc.test_d :: acc.test_d.test_d`" in \
        r["user_prompt"]
    assert "Does the task require the behaviour that held-out case " \
        "asserts" in r["user_prompt"]
    assert f'(0) "{tsp.ITEM}"' in r["user_prompt"]
    # The same-round follow-up, told which case and why.
    assert len(w.calls) == 2
    p = w.calls[1]["prompt"]
    assert "SAME-ROUND FOLLOW-UP" in p and PIN_ID in p
    assert "held-out set 1's case" in p
    ch = g["run_test_change"]
    assert ch["files"] == [PIN_REL] and ch["sets"] == [SET_CASE]
    assert ch["items"] == []
    [tr] = g["task_required"]
    assert tr["set_case"] == SET_CASE and tr["form"] == "run"
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == \
        PIN_AGREES.rstrip("\n")
    assert w.staging_pytest().returncode == 0
    gate = w.st.data["acceptance"]["gate"]
    assert gate["final"][0]["passed"] is True


def test_a_set_case_the_task_does_not_require_leaves_the_trade_rule(
        leerie, tmp_path, monkeypatch):
    """The resolver says the run's test is right: the commit is rolled back
    as a trade, and the note on the run's case calls it the run's own test,
    never an existing test to keep passing. The verdict is reused, never
    asked again, and the recurring pair is a conflict."""
    w = SetTrade(leerie, tmp_path, [EXCLUSIVE], intent="no")
    w.edits = [_fix, _fix]
    rec = w.run(monkeypatch)
    g1, g2 = tsp._groups(rec)
    assert g1["rolled_back"] is True and g1["trade"] is True
    assert any(PIN_ID in c for c in g1["new_failures"])
    [n] = [n for n in rec["pending_controls"] if PIN_ID in n["key"]]
    assert "this run itself wrote earlier" in n["detail"]
    assert "existing test" not in n["detail"]
    assert "Keep it passing" not in n["detail"]
    assert len(w.judged) == 1 and len(w.resolved) == 1
    [v] = rec["contradiction_verdicts"]
    assert v["intent_decision"] == "no"
    [c] = rec["conflicts"]
    assert c["pairs"] == [[f"1:{tsp.SET_REL}", g1["new_failures"][0]]]
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


def test_a_settled_case_left_red_is_never_half_of_a_trade(
        leerie, tmp_path, monkeypatch):
    """The set case wins but each follow-up changes nothing: every round is
    rolled back with the run's case still failing. That case is
    task-required, not a broken side, so no trade pair is recorded and the
    two rounds are no conflict; the next round is told to change the run's
    test to what the set case asserts."""
    w = SetTrade(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    w.edits = [_fix, None, _fix, None]
    rec = w.run(monkeypatch)
    g1, g2 = tsp._groups(rec)
    for g in (g1, g2):
        assert g["rolled_back"] is True and g["trade"] is True
        assert g["run_test_change"].get("no_change") is True
        assert g["task_required"][0]["set_case"] == SET_CASE
    assert rec["trade_pairs"] == [] and rec["conflicts"] == []
    [n] = [n for n in rec["pending_controls"] if PIN_ID in n["key"]]
    assert n["detail"].startswith(
        "held-out set 1's case `acc.test_d :: acc.test_d.test_d` "
        "contradicts this test case, which this run itself wrote earlier")
    assert "Change this test case to what that case asserts" in n["detail"]
    assert "held-out set 1's case" in w.calls[2]["prompt"]
    assert len(w.judged) == 1 and len(w.resolved) == 1
