"""A run's lock goes with the invocation that took it, never with the object
that holds it (DESIGN §6 *Single owner per run dir*, #1347).

The run-directory flock is held by a `State`'s descriptor. It was released
only when that object was freed, so whatever kept the object alive kept the
run: on CI a finalizer raised during a collection inside the first `main()`,
pytest's unraisable-exception hook kept the record, its traceback kept
`main()`'s frame and the frame its `State`, and a second `main()` on the same
run in the same process was refused as "another orchestrator", before its
confinement entry (`test_phase_heal_passes_through_the_entry`, intermittent,
events `[]`).

Both tests run with the collector off, so their verdict does not rest on when
it fires: one keeps the first invocation's `State` itself, the other makes the
CI holder (a collection inside the first `main()` whose garbage's finalizer
raises).
"""
from __future__ import annotations

import gc
import weakref

import pytest

from tests.test_confinement_entry import _Seen, _arm, _fresh, _main
from tests.test_main_exception_arms import repo  # noqa: F401  (fixture)


class _RaisesWhenCollected:
    """Garbage only the collector frees (a cycle), whose finalizer raises:
    what a coroutine that ignores GeneratorExit is to the collector."""

    def __init__(self) -> None:
        self.me = self

    def __del__(self) -> None:
        raise RuntimeError("coroutine ignored GeneratorExit (stand-in)")


@pytest.mark.parametrize("holder", ["kept-state", "raising-garbage"])
def test_a_second_main_takes_a_run_whose_state_is_still_held(
        leerie, monkeypatch, repo, holder):
    taken: list = []
    init = leerie.State.__init__

    def keep(self, *a, **k):
        # The first form holds each State strongly, as a kept traceback does;
        # the second only watches it.
        taken.append(self if holder == "kept-state" else weakref.ref(self))
        return init(self, *a, **k)
    monkeypatch.setattr(leerie.State, "__init__", keep)
    seen = _Seen()
    _arm(leerie, monkeypatch, seen)
    landlock = leerie._require_landlock

    def landlock_then_a_collection():
        landlock()
        if holder == "raising-garbage" and not taken[1:]:
            _RaisesWhenCollected()
            gc.collect()
    monkeypatch.setattr(leerie, "_require_landlock",
                        landlock_then_a_collection)
    gc.disable()
    try:
        _fresh(leerie, monkeypatch, seen, "lock-held")
        first = [t if holder == "kept-state" else t() for t in taken]
        first = [st for st in first if st is not None]
        seen.events.clear()
        monkeypatch.delenv(leerie.ISOLATE_ENV, raising=False)
        _main(leerie, monkeypatch, ["resume", "lock-held"])
    finally:
        gc.enable()
    assert seen.events == ["landlock", "sandbox",
                           ("orchestrate", True, True)]
    assert [st._lock_fd for st in first] == [None] * len(first)


def test_no_invocation_registry_outside_main(leerie, monkeypatch, repo):
    """A `State` taken outside an invocation (a test's own, a host-side
    one-shot) is not registered, and the registry is gone once `main()`
    has returned."""
    seen = _Seen()
    _arm(leerie, monkeypatch, seen)
    _fresh(leerie, monkeypatch, seen, "lock-outside")
    assert leerie._INVOCATION_LOCKS is None
    st = leerie.State(repo / ".leerie", "lock-outside", repo_root=repo)
    try:
        assert st._lock_fd is not None
        assert leerie._INVOCATION_LOCKS is None
    finally:
        st.release_lock()
