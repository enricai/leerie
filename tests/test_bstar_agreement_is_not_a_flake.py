"""B*'s flake label, `resource_affected` ("the reruns disagreed"), is given
only when the reruns of that ID actually differ; reruns that all agree are
decided, or left unsettled, never labelled a flake (DESIGN §9 *Which failures
are new*, step 3; #1182).

Before, `_confirm_new_failures` classified a candidate by ordered arms whose
last one, taking whatever no earlier arm claimed, was `resource_affected`.
With the budget finishing one pair of three, an ID failing on both sides in
that pair matched no arm and read "disagreed" (#1182: 239 such IDs), and a
final-only failure whose cut pair's base rerun ended with no report did too —
which with a base side is the flake verdict that excuses it.

The engine is driven for real on a clock the test advances; the end-to-end
case runs a real git repository and real pytest through
`_confirm_final_test_failures` -> `_unmeasured_on_shipping_tree` (the harness
of tests/test_unknown_base_ids_are_candidates.py)."""
from __future__ import annotations

import asyncio

from tests.test_unknown_base_ids_are_candidates import (  # noqa: F401
    _bare_runner, _caps, _counted_suite, _make_repo, _measure)


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


def _side(clock: _Clock, results: list[tuple[float, object]]):
    """A rerun runner: each call costs its seconds of the clock and returns
    its result, or, when the cost reaches the budget left, is cut (None at
    the budget)."""
    it = iter(results)

    async def run(left: float):
        cost, res = next(it)
        if cost >= left:
            clock.t += left
            return None
        clock.t += cost
        return res
    return run


def _confirm(leerie, base, final, clock, cands, *, budget=1000.0,
             observed="pair"):
    caps = {**leerie.DEFAULT_CAPS, "confirm_pairs": 3,
            "confirm_budget_sec": budget}
    return asyncio.run(leerie._confirm_new_failures(
        cands, base, final, caps, label="t", observed=observed,
        read_psi=lambda: 0.0, sleep=clock.sleep, clock=clock))


def test_one_pair_failing_on_both_sides_is_pre_existing_not_a_flake(leerie):
    """#1182's shape: the budget finishes 1 of 3 pairs and the ID failed on
    the base and on the final tree in it. Every rerun agreed; the base fails
    it on the pairs the budget allowed: `pre_existing`, listed in
    `budget_short`. A final-only failure in the same pair is `new` there,
    under the same rule."""
    c = _Clock()
    v = _confirm(leerie,
                 _side(c, [(300.0, {"a"}), (900.0, {"a"})]),
                 _side(c, [(300.0, {"a", "b"})]), c, ["a", "b"])
    assert (v["pairs_run"], v["budget_exhausted"]) == (1, True)
    assert v["resource_affected"] == []
    assert v["pre_existing"] == ["a"] and v["new"] == ["b"]
    assert v["budget_short"] == ["a", "b"]
    assert v["per_id"]["a"] == {"final_failed": 1, "base_failed": 1,
                                "final_runs": 1, "base_runs": 1}


def test_agreeing_reruns_with_a_no_verdict_base_are_unsettled_not_a_flake(
        leerie):
    """The same pair, then the cut pair's base rerun ends early with no
    report (not the budget: it is not spent) and the budget cuts the final
    side. That is no budget shortfall alone, so neither ID is decided — but
    no rerun disagreed, so neither is the flake label either: both are
    `budget_short_unsettled`, which the tree that ships reports as not
    measured whatever the base side (#532), never excused."""
    c = _Clock()
    v = _confirm(leerie,
                 _side(c, [(300.0, {"a"}), (50.0, None)]),
                 _side(c, [(300.0, {"a", "b"}), (900.0, None)]), c,
                 ["a", "b"])
    assert (v["pairs_run"], v["budget_exhausted"]) == (1, True)
    assert v["resource_affected"] == []
    assert v["new"] == [] and v["pre_existing"] == []
    assert v["budget_short_unsettled"] == ["a", "b"]


def test_reruns_that_do_differ_stay_the_flake_label(leerie):
    """The label is not gone, only earned: the base failing in one pair and
    passing in the other, or the final passing once, is mixed evidence
    whether or not the budget cut the rest."""
    c = _Clock()
    v = _confirm(leerie,
                 _side(c, [(100.0, {"a"}), (100.0, set()), (900.0, set())]),
                 _side(c, [(100.0, {"a", "b"}), (100.0, {"a"})]), c,
                 ["a", "b"])
    assert (v["pairs_run"], v["budget_exhausted"]) == (2, True)
    assert v["resource_affected"] == ["a", "b"]
    assert v["new"] == [] and v["pre_existing"] == []
    assert v["budget_short_unsettled"] == []


def test_no_side_a_agreeing_reruns_with_one_no_report_are_no_verdict(
        leerie):
    """With no side A the same rule: two reruns failed it and one gave no
    report, the budget never ran out — not `confirmed`, and not a flake."""
    c = _Clock()
    v = _confirm(leerie, None,
                 _side(c, [(10.0, {"x"}), (10.0, None), (10.0, {"x"})]), c,
                 ["x"], observed="asserted")
    assert v["confirmed"] == [] and v["resource_affected"] == []
    assert v["no_verdict"] == ["x"]


def test_a_disagreement_under_a_cut_budget_is_said_to_disagree(leerie):
    """`_budget_unsettled_why` no longer calls every candidate of a cut
    confirm "cut short … whatever the finished pairs said": a
    `resource_affected` one is now a real disagreement and is said so."""
    why = leerie._budget_unsettled_why(
        {"resource_affected": ["a"], "budget_short_unsettled": ["b"],
         "budget_exhausted": True, "pairs_run": 1, "pairs_required": 3,
         "budget_sec": 60}, ["a", "b"])
    assert why == ("1 whose reruns disagreed; 1 cut short by the budget; "
                   "B* budget 60s")


def test_a_shared_failure_one_pair_shows_is_settled_on_the_shipping_tree(
        leerie, tmp_path):
    """End to end, real pytest: the base's failing IDs unknown, one test
    failing on the final tree and on the base, the second pair's base rerun
    outlasting the budget. Before #1182 it read `resource_affected` and the
    tree that ships was "not settled … 1 cut short by the budget" for a
    failure its own finished pair showed the base has."""
    st, staging = _make_repo(
        leerie, tmp_path,
        _counted_suite(tmp_path / "n.json", slow_base_from=2),
        {"note.txt": "b"})
    st.data["baseline_failing_ids"] = None
    post = _measure(leerie, st, staging)
    (fid,) = post["tests"]["failing_ids"]
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_budget_sec=30.0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    assert v["budget_exhausted"] is True
    assert (v["pairs_run"], v["pairs_required"]) == (1, 3)
    assert v["pre_existing"] == [fid] and v["resource_affected"] == []
    assert v["new"] == [] and v["budget_short_unsettled"] == []
    assert [r for r in leerie._unmeasured_on_shipping_tree(st)
            if "not settled against the base" in r] == []
