"""Guard: judgment phases log their check-loop warnings BEFORE die().

`_run_checked_loop` catches a worker exception and stores the underlying
cause as a warning ("<name> round N: worker crashed: <exc>"). A crash on
every round leaves result=None (a `WorkerError` is retried first — it is
infrastructure, not a verdict — so None means the retries were exhausted
too; any other exception abandons the loop immediately). Every judgment
phase then die()s on the None — but four of them logged the warnings
*after* the die. `die()` calls sys.exit(), so those loops were
unreachable and the cause was destroyed: the operator saw only the
generic "<worker> crashed and produced no result" with no hint of why.

That is not a cosmetic bug. It is what made a real classifier crash
undiagnosable — the exception text (which distinguishes an OOM from a
nonzero exit from a missing result event) never reached the terminal, and
it is unrecoverable after the fact because nothing else persists it.

These are source-coupling guards (mirroring test_dep_capture_wiring.py):
the ordering is only observable by inspection, since die() exits.
"""
from __future__ import annotations

import inspect
import re

import pytest

from tests.source_calls import call_at, call_offsets


# (function name, the log-prefix string it uses for its warnings)
_PHASES = [
    ("phase_classify", '  classifier: '),
    ("_detect_base_recipe", '  provision: '),
    ("phase_reconcile", '  reconciler: '),
    ("phase_overlap_judge", '  overlap-judge: '),
]


def _find_phase(leerie, name):
    fn = getattr(leerie, name, None)
    if fn is None:
        pytest.skip(f"{name} not present under that name")
    return inspect.getsource(fn)


@pytest.mark.parametrize("fn_name,prefix", _PHASES)
def test_warnings_are_logged_before_die(leerie, fn_name, prefix):
    src = _find_phase(leerie, fn_name)
    assert prefix in src, f"{fn_name}: warning log line not found"
    log_at = src.index(prefix)
    # The die() guarded by the None check — the first die mentioning
    # "crashed and produced no result".
    die_at = src.index("crashed and produced no result")
    assert log_at < die_at, (
        f"{fn_name}: warnings are logged AFTER die() — die() calls "
        f"sys.exit(), so the failure cause is destroyed unprinted")


def test_run_checked_loop_still_records_the_exception_text(leerie):
    """The warnings are only worth printing because they carry the cause.
    Pin that `_run_checked_loop` still interpolates the exception — on
    **both** of its crash arms.

    A bare `"worker crashed: {exc}" in src` is not enough any more. The loop
    now has two crash arms — the retry arm (infrastructure: `WorkerError`,
    and `subprocess.TimeoutExpired` since the per-worker ceilings landed) and
    `except Exception` (breaks; a leerie bug) — so a substring check matches
    whichever one it finds first and would keep passing if the other lost its
    cause. Check both.

    Asserting `{exc}` LITERALLY twice was the previous form, and it broke for
    a good reason: the retry arm now renders `{_brief_worker_exc(exc)}`,
    because `str()` on a TimeoutExpired interpolates the whole `claude -p`
    argv (a 50 KB terminal dump — see `_run_implementer`'s handler). That is
    still the cause, just without the payload. So the property to pin is
    "each arm's warning derives from `exc`", not the spelling — while still
    failing if an arm drops the cause entirely.
    """
    src = inspect.getsource(leerie._run_checked_loop)
    arms = re.split(r"\n        except ", src)[1:]
    crash_arms = [a for a in arms if "worker crashed" in a]
    assert len(crash_arms) == 2, (
        "expected exactly two crash arms in _run_checked_loop (the "
        f"infrastructure retry and the catch-all break); found {len(crash_arms)}")
    for arm in crash_arms:
        head = arm.split("\n", 1)[0]
        appended = arm[arm.index("worker crashed"):]
        assert re.search(r"\{[^}]*\bexc\b[^}]*\}", appended), (
            f"the `except {head}` arm records 'worker crashed' without "
            "interpolating anything derived from `exc`, so the warning is "
            "printed with no cause attached")


def test_integrate_wave_logs_crash_warnings_before_backing_out(leerie):
    """Rewritten: an integrator crash no longer die()s — it is retried in
    the run and, retries spent, backs the subtask out (DESIGN §7 *The
    integrator*). The convention this guarded still holds on that path: the
    crash's warnings carry its cause, so they are logged before the
    back-out discards the merge. The crash block itself has no die()."""
    src = inspect.getsource(leerie.integrate_wave)
    log_at = src.index("for w in int_warnings")
    back_out_at = call_at(src, "_back_out_unmerged", "st", "staging", "sid",
                          "pre_sha", "reason")
    assert log_at < back_out_at
    crash_block = src[src.index("crash_cap = "):
                      src.index('if ires.get("status") == "resolved"')]
    assert not call_offsets(crash_block, "die")
    assert 'setdefault("blocked"' not in crash_block


def test_integrate_wave_records_blocked_before_die(leerie):
    """The other half of the local convention its own neighbor documents:
    record the block to state before dying, so `resume` and the operator
    can see why the run stopped. Since an integrator crash stopped dying,
    the precondition failure is the die this pins."""
    src = inspect.getsource(leerie.integrate_wave)
    blocked_at = src.index('setdefault("blocked", {})[sid]')
    die_at = next(i for i in call_offsets(src, "die")
                  if "integrate.sh precondition failure" in src[i:i + 60])
    assert blocked_at < die_at, (
        "integrate_wave: blocked[sid] must be recorded (and saved) before "
        "die()")


def test_die_exits_immediately(leerie):
    """The premise of the whole guard: anything after die() is dead code."""
    src = inspect.getsource(leerie.die)
    assert call_offsets(src, "sys.exit")
