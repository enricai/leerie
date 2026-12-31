"""A failure the B* budget left unsettled on the tree that ships leaves that
tree unmeasured, with the base's failing test IDs known or not, so the run is
never `done` on it (DESIGN §9 *Which failures are new*, step 4; §6 *`done`
rests on measurements that ran*; #532).

Before, only a diff with no base side (#518) counted such a candidate: with
the base IDs known, a real break too slow for one base/final pair within the
budget was `budget_short_unsettled`, listed under "Needs human verification",
and the run ended `done` with no reason. A scoped final command and a red
merge check CI parity's final confirm left unsettled ended `done` the same
way.

Real git repository and real pytest (the harness of
tests/test_unknown_base_ids_are_candidates.py, and CI parity's own `env` of
tests/test_ci_parity.py), driven through the real measurement,
`_confirm_final_test_failures` / `_run_ci_parity_final` ->
`_unmeasured_on_shipping_tree` -> `_decide_outcome`; no worker runs on this
path. Only the confinement argv and the host's pressure reading are stubbed.
Each slow test sleeps longer than the small budget, so which reruns the
budget cuts does not depend on host speed."""
from __future__ import annotations

import asyncio

import pytest

from tests.test_ci_parity import (  # noqa: F401
    PY, _baseline, _check, _commit, _final, env)
from tests.test_unknown_base_ids_are_candidates import (  # noqa: F401
    _bare_runner, _caps, _make_repo, _measure, _outcome)

# Three failures the base shares and one the run's change makes, each slower
# than the small budget: the break reaches the test only through a data file.
_SLOW_OLD = ("import time\n\n\ndef test_x():\n    time.sleep(2)\n"
             "    assert False\n")
_BREAK = ("import os, time\n\n\ndef test_broken():\n    time.sleep(2)\n"
          "    p = os.path.join(os.path.dirname(__file__), '..', 'cfg.txt')\n"
          "    assert open(p).read() == 'ok'\n")
_BASE = {**{f"tests/test_s{i}.py": _SLOW_OLD for i in range(3)},
         "tests/test_zbreak.py": _BREAK, "cfg.txt": "ok"}
_CHANGE = {"cfg.txt": "bad"}

_KNOWN_LINE = ("1 test(s) failing on the tree that ships were not settled "
               "against the base within the B* budget, so whether the run "
               "made them fail is unknown (1 cut short by the budget; "
               "B* budget 1s)")


def _crowded(leerie, tmp_path, budget, *, scoped=False):
    """The final measurement and its diff, the base IDs known: every
    failure but the break is the base's own."""
    st, staging = _make_repo(leerie, tmp_path, _BASE, _CHANGE)
    post = _measure(leerie, st, staging)
    ids = sorted(post["tests"]["failing_ids"])
    brk = [i for i in ids if "test_zbreak" in i]
    assert len(ids) == 4 and len(brk) == 1, ids
    st.data["baseline_failing_ids"] = [i for i in ids if i not in brk]
    if scoped:
        # A scoped replacement the base never ran: its base list is empty,
        # so every final failure is a candidate (DESIGN §9 *A command the
        # task forbids*). Only the break is in it, as the run scoped it.
        post["tests"]["scoped_replacement"] = {"replaces": "tests"}
        post["tests"]["failing_ids"] = brk
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_budget_sec=budget,
                  confirm_intermittent_repeats=0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    return st, v, brk


@pytest.mark.parametrize("scoped", [False, True])
def test_a_break_the_budget_crowds_out_is_never_done(leerie, tmp_path,
                                                     scoped):
    """The base IDs known (or a scoped command): the break's first base
    rerun is cut, no pair finishes, and the tree that ships is not measured
    for it. It is never `new`, and the run is never `done` either."""
    st, v, brk = _crowded(leerie, tmp_path, 1.0, scoped=scoped)
    assert v["budget_short_unsettled"] == brk and v["new"] == []
    assert v["pairs_run"] == 0
    assert v.get("no_base_side", []) == (brk if scoped else [])
    # The outcome first: on main it is `done` with no reason.
    assert _outcome(leerie, st) == "unconverged", st.data["outcome_reasons"]
    assert st.data["outcome_reasons"] == [_KNOWN_LINE]
    assert leerie._unmeasured_on_shipping_tree(st) == [_KNOWN_LINE]
    assert v["budget_sec"] == 1.0
    # Still listed for a person, as before.
    gaps = [e for e in st.data["needs_human_verification"]
            if e.get("source") == leerie.CONFIRM_BUDGET_GAP_SOURCE]
    assert len(gaps) == 1
    assert "tests/test_zbreak.py" in gaps[0]["detail"]


def test_with_a_budget_that_fits_the_same_break_is_new(leerie, tmp_path):
    """Control: the same break with room for its pairs is confirmed new, as
    it was before, and nothing is left unsettled or unmeasured."""
    st, v, brk = _crowded(leerie, tmp_path, 300.0)
    assert v["new"] == brk and v["budget_short_unsettled"] == []
    assert "budget_sec" not in v
    assert leerie._unmeasured_on_shipping_tree(st) == []
    assert _outcome(leerie, st) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 test(s) newly failing on the final tree, confirmed against the "
        "base"]


def test_failures_the_base_shares_still_end_done(leerie, tmp_path):
    """Control: with the base IDs known and every final failure the base's
    own, nothing is a candidate, so nothing is unsettled and the run is
    `done`."""
    st, staging = _make_repo(
        leerie, tmp_path,
        {"tests/test_a.py": "def test_a():\n    assert False\n",
         "note.txt": "a"}, {"note.txt": "b"})
    post = _measure(leerie, st, staging)
    st.data["baseline_failing_ids"] = list(post["tests"]["failing_ids"])
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_budget_sec=1.0,
                  confirm_intermittent_repeats=0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    assert v["candidates"] == [] and "budget_sec" not in v
    assert leerie._unmeasured_on_shipping_tree(st) == []
    assert _outcome(leerie, st) == "done"
    assert st.data["outcome_reasons"] == []


_CI_LINE = ("1 of the repository's own merge check(s) red on the tree that "
            "ships were not settled against the base within the B* budget: "
            "build (1 cut short by the budget; B* budget 1s)")


def test_a_merge_check_the_budget_cuts_is_never_done(leerie, env):
    """CI parity's final confirm: a build check the run's change makes red,
    slower than the budget, is cut with no pair finished. It is never
    `unmet`, and the tree that ships is not measured for it."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"build.py": "import sys, time\ntime.sleep(4)\nsys.exit(1)\n"})
    env["caps"]["confirm_budget_sec"] = 1.5
    assert _final(env) == []
    final = env["st"].data["ci_parity"]["final"]
    assert final["budget_short_unsettled"] == ["build"]
    assert final["b_star"]["pairs_run"] == 0
    st = env["st"]
    # The outcome first: on main it is `done` with no reason.
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged", \
        st.data["outcome_reasons"]
    assert st.data["outcome_reasons"] == [_CI_LINE]
    assert leerie._unmeasured_on_shipping_tree(st) == [_CI_LINE]
    assert final["budget_sec"] == 1.5


def test_a_merge_check_record_of_another_tree_is_not_this_trees(leerie, env):
    """A CI parity record whose commit is not of the tree that ships says
    nothing about that tree's checks: its unsettled checks are not named as
    the shipping tree's — the tree that ships has no record, so each of its
    gating checks gave no verdict there (#1520)."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"build.py": "import sys, time\ntime.sleep(4)\nsys.exit(1)\n"})
    env["caps"]["confirm_budget_sec"] = 1.5
    _final(env)
    _commit(env, {"build.py": "import sys\nsys.exit(0)\n"})
    st = env["st"]
    assert st.data["ci_parity"]["final"]["budget_short_unsettled"] == ["build"]
    assert leerie._unmeasured_on_shipping_tree(st) == [
        "1 of the repository's own merge check(s) gave no verdict on the "
        "tree that ships: build (no record of the tree that ships)"]
