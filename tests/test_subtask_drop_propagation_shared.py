"""Source-coupling guard: `_filter_offtree_subtasks` and
`_filter_satisfied_subtasks` must both call a single shared helper for the
pruned/dropped_provides/_remap_vanished_deps/_prune_orphaned_requires/
dropped_subtasks-persist sequence (DESIGN §5 *Id-vanishing operations*)
rather than each inlining it. Without this, the two enforcement sites can
drift out of lockstep by hand.
"""
from __future__ import annotations

import inspect

from tests.source_calls import call_offsets


def test_both_filters_call_the_shared_drop_propagation_helper(leerie):
    assert hasattr(leerie, "_apply_subtask_drop_propagation"), (
        "expected a shared '_apply_subtask_drop_propagation' helper")

    offtree_src = inspect.getsource(leerie._filter_offtree_subtasks)
    satisfied_src = inspect.getsource(leerie._filter_satisfied_subtasks)

    assert call_offsets(offtree_src, "_apply_subtask_drop_propagation")
    assert call_offsets(satisfied_src, "_apply_subtask_drop_propagation")

    # Neither caller should still inline the sequence itself.
    for src in (offtree_src, satisfied_src):
        assert not call_offsets(src, "_remap_vanished_deps")
        assert not call_offsets(src, "_prune_orphaned_requires")
        assert 'st.data.setdefault("dropped_subtasks"' not in src


def test_shared_helper_does_the_prune_and_persist_work(leerie):
    src = inspect.getsource(leerie._apply_subtask_drop_propagation)
    assert call_offsets(src, "_remap_vanished_deps")
    assert call_offsets(src, "_prune_orphaned_requires")
    assert 'dropped_subtasks' in src
    assert call_offsets(src, "st.save")
    # Logging stays caller-specific — the shared helper must not log.
    assert not call_offsets(src, "log")
