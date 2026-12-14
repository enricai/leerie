"""The re-drive's self-check never launches a channel whose command the task
forbids (DESIGN §9 *A command the task forbids*; `selfcheck_main`): its
files are unmeasured — exit 2, a typed record, no runner started — never a
pass and never a failure.

The real `leerie-selfcheck` command (`_selfcheck_prepare`), run as the
worker runs it, on a real pytest repository. The one other test of this
arm is in `tests/test_shown_probe_contest.py`, which is red on main for
other reasons, so a regression here would not show.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_redrive_selfcheck_out_of_tree import _fixture, _run  # noqa: E402

LABEL = "delivery-redrive-r1-g0"
FILES = ["gen/test_gen.py", "tests/test_add.py", "tests/test_repo.py"]


def _check(leerie, tmp_path, forbidden: list[str]):
    repo, st, sets = _fixture(tmp_path)
    st.run_id = "run-r"
    st.data["process_constraints"] = {"forbidden_commands": forbidden}
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, sets,
                                   LABEL)
    try:
        r = _run(sc["command"], cwd=repo)
        return r, leerie._selfcheck_calls(sc)
    finally:
        leerie._selfcheck_cleanup(sc)


def test_a_forbidden_channel_is_never_launched_and_has_no_verdict(
        leerie, tmp_path):
    r, calls = _check(leerie, tmp_path, ["python3 -m pytest"])
    assert r.returncode == 2, r.stdout
    assert "SELF-CHECK: " not in r.stdout            # no runner started
    assert "SELF-CHECK PASSED" not in r.stdout
    assert "SELF-CHECK FAILED" not in r.stdout
    assert (f"SELF-CHECK UNMEASURED: {', '.join(FILES)} not run — the task "
            "forbids `python3 -m pytest`") in r.stdout
    [call] = calls
    assert call["rc"] == 2
    assert call["unmeasured"] == {f: "forbidden_by_task" for f in FILES}
    assert call["forbidden"] == "the task forbids `python3 -m pytest`"


def test_a_command_the_task_does_not_forbid_runs(leerie, tmp_path):
    """The same call with an unrelated command forbidden: the runner starts
    and the unfixed defect fails, as without any constraint."""
    r, calls = _check(leerie, tmp_path, ["make deploy"])
    assert r.returncode == 1 and "1 failed" in r.stdout, r.stdout
    [call] = calls
    assert call["rc"] == 1 and "unmeasured" not in call
