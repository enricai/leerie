"""Every test starts from fresh leerie process-lifetime state (#1361).

The `leerie` module is session-scoped, so a memo, registry or allowlist one
test fills is the next test's world unless something gives each test its
own. `tests/conftest.py::PER_TEST_MODULE_STATE` is that one place, driven by
`fresh_module_state`; these tests leave state behind the way a test that
never cleans up does, and assert the next test does not see it."""
from __future__ import annotations

import pytest

from tests.conftest import fresh_module_state

# What a test leaves behind, per name, written out rather than read from the
# table: a row dropped from the table is a case here that goes red.
LEFTOVERS = {
    "_HEAD_ACCEPTANCE_RESULTS": lambda v: v.__setitem__(("run", "sha"), {}),
    "_BASE_FILE_MISSES": lambda v: v.__setitem__(("base", "t.py"), "miss"),
    "_REAPABLE_PIDS": lambda v: v.add(8),
    "_REAPABLE_PID_FIRST_ECHILD": lambda v: v.__setitem__(8, 1.0),
    "_ASYNCIO_MANAGED_PIDS": lambda v: v.add(8),
}
MEMOS = {
    "_CGROUP_PROBE_RESULT": False,
    "_CGROUP_HIERARCHY": "v1",
    "_APPEND_SYSTEM_PROMPT_FILE_SUPPORTED": True,
}


@pytest.mark.parametrize("name", sorted(LEFTOVERS))
def test_a_registry_a_test_filled_is_empty_for_the_next(leerie, name):
    left = getattr(leerie, name)
    LEFTOVERS[name](left)
    assert left
    nxt = pytest.MonkeyPatch()
    fresh_module_state(leerie, nxt)
    try:
        assert getattr(leerie, name) is not left
        assert not getattr(leerie, name)
        assert type(getattr(leerie, name)) is type(left)
    finally:
        nxt.undo()
    assert getattr(leerie, name) is left


@pytest.mark.parametrize("name", sorted(MEMOS))
def test_a_memo_a_test_set_is_unset_for_the_next(leerie, monkeypatch, name):
    monkeypatch.setattr(leerie, name, MEMOS[name])
    nxt = pytest.MonkeyPatch()
    fresh_module_state(leerie, nxt)
    try:
        assert getattr(leerie, name) is None
    finally:
        nxt.undo()
    assert getattr(leerie, name) == MEMOS[name]


def test_a_test_patching_a_name_too_is_undone_in_order(leerie):
    """The test's own monkeypatch carries both, so a test's patch of a
    name in the table is undone before the fresh value, and the module
    ends with what it had before the test."""
    before = leerie._REAPABLE_PIDS
    mp = pytest.MonkeyPatch()
    fresh_module_state(leerie, mp)
    mp.setattr(leerie, "_REAPABLE_PIDS", {1761})
    mp.undo()
    assert leerie._REAPABLE_PIDS is before
