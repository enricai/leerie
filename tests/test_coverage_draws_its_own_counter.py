"""A coverage re-drive round draws its own counter (DESIGN §13 *One re-drive
budget per subtask*; #1196): `_coverage_draw_path` names
`coverage_redrive[sid].drawn`, never the shared `redrive_rounds[sid]` the
re-drives whose residual can stop the run need, and
`coverage_redrive_rounds` bounds that counter alone.

Only integration tests (tests/test_coverage_redrive.py) reached it; this
executes `_consume_coverage_redrive` and `_coverage_redrive_allowed` on a
real `State`. (`_delivery_judge_read_kept`, the other share #1196 names, is
pinned by tests/test_delivery_judge_partial_read_kept.py.)
"""
from __future__ import annotations


def _state(leerie, tmp_path, data):
    root = tmp_path / ".leerie"
    (root / "runs" / "share-r").mkdir(parents=True)
    st = leerie.State(root, "share-r")
    st.data = dict(data)
    st.save()
    return st


def test_a_coverage_round_draws_only_its_own_counter(leerie, tmp_path):
    st = _state(leerie, tmp_path, {"redrive_rounds": {"feat-001": 2},
                                   "redrive_spent_sec": 0.0})
    caps = {**leerie.DEFAULT_CAPS, "coverage_redrive_rounds": 2,
            "subtask_redrive_rounds": 2}
    # The shared counter is spent; the coverage re-drive's is not.
    assert leerie._coverage_redrive_allowed(st, caps, "feat-001")
    assert [leerie._consume_coverage_redrive(st, "feat-001")
            for _ in range(2)] == [1, 2]
    assert st.data["coverage_redrive"]["feat-001"]["drawn"] == 2
    assert st.data["redrive_rounds"] == {"feat-001": 2}
    # Its own cap, on its own counter, ends it.
    assert not leerie._coverage_redrive_allowed(st, caps, "feat-001")
    # Another subtask's coverage counter is untouched.
    assert leerie._coverage_redrive_allowed(st, caps, "feat-002")
