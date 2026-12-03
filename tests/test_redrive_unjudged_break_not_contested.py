"""A break too wide to judge contests nothing (DESIGN §8 *A break too wide to
judge contests nothing*, issue #602).

The contradiction judge reads at most `_REDRIVE_CONTEST_TESTS_MAX` pinned
cases per re-drive group, a bound on its cost. Before this rule a group whose
commit made an item's probe pass and broke more pinned cases than that was
not judged, and its probe was contested anyway: rolled back, "not driven
again", handed to a person. Measured on two runs (13 and 21 cases broken),
a later session met the same items without touching those tests. An
unadjudicated break is evidence against that implementation, not of a
conflict: the group is rolled back, its breaks handed on, and the item is
driven again.

Every test drives the real `_run_delivery_redrive` over a real git
repository and a real pytest (the `World` of `test_shown_probe_contest`);
only `claude_p` is stubbed, and it plays only the implementer — a judge call
would fail its assertion.
"""
from __future__ import annotations

import pytest

import tests.test_shown_probe_contest as contest
from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import HONEST, PIN_REL, PROBE_REL, World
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


def _drove(rec: dict) -> list[dict]:
    return [g for r in rec["rounds"] for g in r["groups"]
            if not g.get("skipped")]


def test_a_break_past_the_judge_bound_is_driven_again_to_a_fix(
        leerie, tmp_path, monkeypatch):
    n = leerie._REDRIVE_CONTEST_TESTS_MAX + 1
    w = _world(leerie, tmp_path, monkeypatch, n)
    rec = w.run(monkeypatch)
    first, second = _drove(rec)
    # Round 1 made the probe pass and broke all n pinned cases: rolled back
    # as a regression of the change, never contested, no judge asked.
    assert first["probes_after"] == {"0": "pass"}
    assert first["rolled_back"] is True
    assert len(first["new_failures"]) == n
    assert first["pinned_unjudged"] == {"items": [0], "cases": n}
    assert "probe_conflict" not in first
    assert "keep_both_scheduled" not in first
    assert rec["contested_probes"] == []
    assert not rec.get("contradiction_verdicts")
    assert first["rollback_reason"].startswith(f"{n} test(s) newly fail: ")
    # Round 2 was driven, handed the broken cases to keep and the rolled-back
    # commit, and its fix that keeps both was kept.
    assert len(w.calls) == 2
    prompt = w.calls[1]["prompt"]
    assert all(f"test_equal_{k}_is_zero" in prompt for k in range(1, n + 1))
    assert first["post_sha"] in prompt
    assert second["probes_after"] == {"0": "pass"}
    assert not second.get("rolled_back")
    assert second["new_failures"] == []
    assert (w.staging / "calc.py").read_text() == KEEPS_BOTH
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == _pin_src(n).rstrip()
    # The item a fix could complete was completed.
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert leerie._decide_outcome(w.st, any_commits=True) == "done"


def test_a_break_the_judge_reads_still_contests(leerie, tmp_path,
                                                monkeypatch):
    """The bound itself: a break of exactly `_REDRIVE_CONTEST_TESTS_MAX`
    cases is adjudicated (here `unsettled`: the facts script reads JS/TS
    only), so it contests as before and is not driven again."""
    n = leerie._REDRIVE_CONTEST_TESTS_MAX
    w = _world(leerie, tmp_path, monkeypatch, n)
    rec = w.run(monkeypatch)
    [g] = _drove(rec)
    assert g["rolled_back"] is True and "pinned_unjudged" not in g
    [c] = rec["contested_probes"]
    assert c["item_index"] == 0 and c["probe_test_file"] == PROBE_REL
    assert len(c["tests"]) == n
    assert g["probe_conflict"]["items"] == [0]
    assert len(w.calls) == 1
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


@pytest.mark.parametrize("n, judged", [(0, True), (1, True), (10, True),
                                       (11, False), (21, False)])
def test_the_judge_bound_is_the_contest_bound(leerie, n, judged):
    assert leerie._REDRIVE_CONTEST_TESTS_MAX == 10
    assert leerie._redrive_break_judged(
        [{"id": f"c{k}", "file": "f"} for k in range(n)]) is judged
