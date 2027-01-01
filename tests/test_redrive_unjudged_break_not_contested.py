"""A pinned case no verdict reads is no evidence either way (DESIGN §8 *A
pinned case no verdict reads is no evidence either way*, issues #602, #1383).

A broken pinned case can carry no verdict: a group newly adjudicates at
most `_REDRIVE_CONTEST_TESTS_MAX` cases (a bound on the judge's calls; a case
past it is pending until a later group's batch reaches it, #1533), a call can
fail, and off JS/TS the facts script reads no case, so the record is an
`unsettled` no judge gave. These Worlds are Python's: no judge is asked. Read as a conflict, such a break was contested
with no judge (#602: a later session met the same items without touching
those tests). Read the other way, as a verdict against the implementation,
it was rolled back with no keep-both swing and spent the item's turn
(#1383: 20 cases of one test file, the item's last turn spent, the pair
never adjudicated). Neither reading has evidence: the item gets its one
keep-both swing, told to keep every broken case, however many; only a
verdict contests, and once the swing is spent an unjudged break is rolled
back and the item driven again.

Every World test drives the real `_run_delivery_redrive` over a real git
repository and a real pytest (the `World` of `test_shown_probe_contest`);
only `claude_p` is stubbed, and it plays only the implementer — a judge call
would fail its assertion.
"""
from __future__ import annotations

import pytest

import tests.test_shown_probe_contest as contest
from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import HONEST, PIN_REL, World
# Its autouse isolation (B*'s host PSI pinned quiet, `_DEPS_INSTALLED`
# cleared) applies to every `World` here too.
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401

# Sums, and keeps every `add(k, k) == 0` the base pins: the fix that keeps
# both.
KEEPS_BOTH = "def add(a, b):\n    return a + b if a != b else 0\n"


def _pin_src(n: int) -> str:
    """A base test file pinning `n` cases the honest fix breaks."""
    return "from calc import add\n\n\n" + "".join(
        f"def test_equal_{k}_is_zero():\n    assert add({k}, {k}) == 0\n\n\n"
        for k in range(1, n + 1))


def _world(leerie, tmp_path, monkeypatch, n: int) -> World:
    monkeypatch.setattr(contest, "PIN_SRC", _pin_src(n))
    w = World(leerie, tmp_path)
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": KEEPS_BOTH})]
    return w


def _swing(rec: dict) -> dict:
    """Item 0's one keep-both record, whatever set its key names."""
    [d] = rec["keep_both_driven"].values()
    assert d["item_index"] == 0
    return d


def _drove(rec: dict) -> list[dict]:
    return [g for r in rec["rounds"] for g in r["groups"]
            if not g.get("skipped")]


def test_a_break_past_the_judge_bound_gets_its_keep_both_swing(
        leerie, tmp_path, monkeypatch):
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 1
    w = _world(leerie, tmp_path, monkeypatch, n)
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    # Round 1 made the probe pass and broke all n pinned cases: rolled back,
    # never contested, no judge answered — and, no verdict calling any case
    # irreconcilable, its item's one keep-both swing is scheduled.
    assert first["probes_after"] == {"0": "pass"}
    assert first["rolled_back"] is True
    assert len(first["new_failures"]) == n
    assert "probe_conflict" not in first
    assert first["keep_both_scheduled"] == [0]
    assert rec["contested_probes"] == []
    assert not any(leerie._contradiction_answered(v)
                   for v in rec["contradiction_verdicts"])
    assert first["rollback_reason"].startswith(f"{n} test(s) newly fail: ")
    [kb] = rec["keep_both_open"]
    assert kb["keep_pinned"] == sorted(first["new_failures"])
    assert all(any(f"test_equal_{k}_is_zero" in c for c in kb["keep_pinned"])
               for k in range(1, n + 1))
    # Round 2 is the swing: driven alone on the keep-both escalation, told
    # to keep every broken case, and its fix that keeps both was kept.
    assert len(w.calls) == 2
    [att] = _swing(rec)["attempts"]
    assert att["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION
    assert att["effort"] == leerie.EFFORT_KEEP_BOTH_ESCALATION
    prompt = w.calls[1]["prompt"]
    assert "keep_both_case" in prompt
    assert all(f"test_equal_{k}_is_zero" in prompt for k in range(1, n + 1))
    assert _swing(rec)["outcome"] == "kept"
    assert second["probes_after"] == {"0": "pass"}
    assert not second.get("rolled_back")
    assert second["new_failures"] == []
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == _pin_src(n).rstrip()
    # The item a fix could complete was completed.
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert leerie._decide_outcome(w.st, any_commits=True) == "done"


def test_an_unsettled_no_judge_gave_contests_nothing(leerie, tmp_path,
                                                     monkeypatch):
    """Within a group's batch too: the facts script reads JS/TS only, so
    each case is recorded with no call (`unjudged`, no `status`) — no
    verdict, and pending: no judge answered it (#1543). It contests
    nothing; the item gets its keep-both swing, whose fix keeps both
    (#1533; it contested at once before, the reading #1383 measured as
    wrong)."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX
    w = _world(leerie, tmp_path, monkeypatch, n)
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    assert first["rolled_back"] is True
    assert first["keep_both_scheduled"] == [0]
    assert "probe_conflict" not in first and rec["contested_probes"] == []
    assert rec["contradiction_verdicts"]
    assert all(v.get("unjudged") == "facts_unreadable" and "status" not in v
               and not leerie._contradiction_answered(v)
               for v in rec["contradiction_verdicts"])
    assert first["contradiction_pending"] == sorted(first["new_failures"])
    assert len(first["contradiction_pending"]) == n
    assert first["contradiction_calls"] == 0
    assert not second.get("rolled_back")
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert w.st.data["delivery_gate"]["unmet_final"] == []


@pytest.mark.parametrize("n, judged", [(0, True), (1, True), (10, True),
                                       (11, False), (21, False)])
def test_the_licence_bound(leerie, n, judged):
    """`_redrive_break_judged` bounds only the run-written cases the intent
    resolver's licence questions take; the contradiction judge reads every
    case, in batches (`test_redrive_judge_every_broken_case`)."""
    assert leerie._REDRIVE_CONTEST_TESTS_MAX == 10
    assert leerie._redrive_break_judged(
        [{"id": f"c{k}", "file": "f"} for k in range(n)]) is judged


def test_once_the_swing_is_spent_an_unjudged_break_is_driven_again(
        leerie, tmp_path, monkeypatch):
    """The swing is one per item: a swing that breaks the same unjudged
    cases again is not kept, and with no verdict reading the break the item
    is still not contested — rolled back and driven again, to the fix that
    keeps both."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 1
    w = _world(leerie, tmp_path, monkeypatch, n)
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": HONEST + "\n"}),
               lambda w: w.commit({"calc.py": KEEPS_BOTH})]
    rec = w.run(monkeypatch)
    first, swing, third = _drove(rec)
    assert first["keep_both_scheduled"] == [0]
    [att] = _swing(rec)["attempts"]
    assert att["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION
    assert att["effort"] == leerie.EFFORT_KEEP_BOTH_ESCALATION
    assert swing["rolled_back"] is True
    assert swing["probes_after"] == {"0": "pass"}
    assert _swing(rec)["outcome"] == "not_kept"
    assert "keep_both_scheduled" not in swing
    assert "probe_conflict" not in swing
    assert rec["contested_probes"] == []
    assert not any(leerie._contradiction_answered(v)
                   for v in rec["contradiction_verdicts"])
    assert not third.get("rolled_back")
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert w.st.data["delivery_gate"]["unmet_final"] == []
