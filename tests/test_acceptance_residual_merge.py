"""A held-out set a resume measures on the final commit adds its failures to
the recorded residual (`_acceptance_residual_add` through
`_acceptance_remeasure_final(only=...)`, DESIGN §8 *An unmeasured held-out
set is unfinished work*; #1195): what the recorded residual holds stays as it
is, its `unmeasured_final` flag included, and the new set's counts, sets,
cases and files join it.

Executed on the real path; only the evaluation of the set
(`_acceptance_sets_on`, the sandboxed held-out run) is stubbed.
"""
from __future__ import annotations

import asyncio

SHA = "f" * 40
SETS = [{"index": 1, "cases": {"tests/a_test.py": ["case_a"]}},
        {"index": 2, "cases": {"tests/b_test.py": ["case_b"]}}]
OLD_RESULT = {"index": 1, "passed": False,
              "failing_files": ["tests/a_test.py"],
              "failing_cases": {"tests/a_test.py": ["case_a"]}}
NEW_RESULT = {"index": 2, "passed": False,
              "failing_files": ["tests/b_test.py"],
              "failing_cases": {"tests/b_test.py": ["case_b"]}}


def _st(leerie, tmp_path):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    old = leerie._acceptance_residual_of([OLD_RESULT], SETS)
    old["unmeasured_final"] = True
    st.data["acceptance"] = {"gate": {
        "final": [OLD_RESULT], "final_sha": SHA, "final_lacks": [2],
        "residual": old}}
    return st, old


def test_a_resumed_sets_failure_joins_the_recorded_residual(
        leerie, tmp_path, monkeypatch):
    st, old = _st(leerie, tmp_path)

    async def sets_on(_st, _caps, _tree, targets, sha, _label):
        assert [s["index"] for s in targets] == [2] and sha == SHA
        return [NEW_RESULT]
    monkeypatch.setattr(leerie, "_acceptance_sets_on", sets_on)
    assert asyncio.run(leerie._acceptance_remeasure_final(
        st, dict(leerie.DEFAULT_CAPS), str(tmp_path), SETS, SHA, "resume",
        only=[SETS[1]])) is True
    g = st.data["acceptance"]["gate"]
    assert g["final"] == [OLD_RESULT, NEW_RESULT]
    assert "final_lacks" not in g
    assert g["residual"] == {
        "failing_sets": 2, "held_back_failing_sets": 0, "total_sets": 2,
        "sets": [1, 2], "cases": ["case_a", "case_b"],
        "cases_by_set": {"1": ["case_a"], "2": ["case_b"]},
        "files_by_set": {"1": ["tests/a_test.py"],
                         "2": ["tests/b_test.py"]},
        "failing_cases_by_set": {"1": {"tests/a_test.py": ["case_a"]},
                                 "2": {"tests/b_test.py": ["case_b"]}},
        # Kept as the recorded residual had it.
        "unmeasured_final": True}


def test_every_part_of_both_residuals_is_kept(leerie):
    """Derived over every key the merge reads: each count is the sum, each
    list the recorded one then the new one, each map the union."""
    old = {"failing_sets": 1, "held_back_failing_sets": 1, "total_sets": 3,
           "sets": [4], "intermittent": [4], "cases": ["o"],
           "cases_by_set": {"4": ["o"]}, "files_by_set": {"4": ["o.py"]},
           "failing_cases_by_set": {"4": {"o.py": ["o"]}},
           "unmeasured_final": True}
    new = {"failing_sets": 2, "held_back_failing_sets": 0, "total_sets": 2,
           "sets": [5, 6], "intermittent": [6], "cases": ["n"],
           "cases_by_set": {"5": ["n"]}, "files_by_set": {"5": ["n.py"]},
           "failing_cases_by_set": {"5": {"n.py": ["n"]}}}
    got = leerie._acceptance_residual_add(old, new)
    for k in ("failing_sets", "held_back_failing_sets", "total_sets"):
        assert got[k] == old[k] + new[k], k
    for k in ("sets", "intermittent", "cases"):
        assert got[k] == old[k] + new[k], k
    for k in ("cases_by_set", "files_by_set", "failing_cases_by_set"):
        assert got[k] == {**old[k], **new[k]}, k
    assert got["unmeasured_final"] is True
    # The recorded residual itself is not changed.
    assert old["sets"] == [4] and old["failing_sets"] == 1
    # The case list stays bounded.
    many = leerie._acceptance_residual_add(
        {"cases": [f"o{k}" for k in range(15)]},
        {"cases": [f"n{k}" for k in range(15)]})
    assert many["cases"] == ([f"o{k}" for k in range(15)]
                             + [f"n{k}" for k in range(5)])
