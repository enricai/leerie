"""Behaviour of the run-budget cap `max_total_workers` (DESIGN §13 *An
exhausted budget stops the run*).

The other budget and scheduling caps are covered by the tests that already
execute them; find them by their `covers("cap:<name>")` marks.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.conftest import _fit_response, _run


@pytest.mark.covers("cap:max_total_workers")
def test_the_call_past_the_ceiling_aborts_through_worker_error_handlers(
        leerie, tmp_path):
    """The splitter spawn is the call past the ceiling. Its spawn site in
    `_recursive_decompose` degrades a `WorkerError` to "accept as leaf", so
    the stop has to pass that handler and leave the function; the splitter
    is never run and the charge is on disk for the resume."""
    st = leerie.State(tmp_path / ".leerie", "cap")
    st.data = {"worker_count": 4,
               "planning_worktree": str(tmp_path)}
    st.save()
    # The decomposition share is left wide so only the run ceiling binds.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 5,
            "decompose_budget_share": 1.0}
    spawned: list[str] = []

    async def fake_claude_p(*args, schema_key, **kwargs):
        spawned.append(schema_key)
        return _fit_response(0.10)  # oversized: a split is wanted

    subtask = {"id": "root", "title": "Root", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py", "b.py"]}
    with patch.object(leerie, "claude_p", new=fake_claude_p):
        with pytest.raises(leerie.WorkerBudgetExhausted,
                           match=r"worker budget exhausted \(5\)"):
            _run(leerie._recursive_decompose(
                subtask, 0, st, caps,
                {"fit_judge": "opus", "splitter": "opus"},
                {"fit_judge": "high", "splitter": "high"}, Path(tmp_path)))

    assert spawned == ["fit_judge"]
    assert json.loads(st.path.read_text())["worker_count"] == 6
