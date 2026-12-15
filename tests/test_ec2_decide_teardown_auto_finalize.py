"""decide_ec2_teardown's clean-exit branch auto-finalizes (host_finalize)
after a successful fetch and before terminate, mirroring provision.sh."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ

pytestmark = pytest.mark.skipif(
    not HAS_JQ,
    reason="host-only script: needs real `jq`, which the launcher guarantees "
           "on the host and the leerie image deliberately omits",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EC2_PROVISION_SH = REPO_ROOT / "scripts" / "remote" / "ec2-provision.sh"


def _run(tmp_path: Path, *, rc: int = 0, fetch_rc: int = 0,
         finalize_rc: int = 0, finished_at: str | None = "2026-06-02T10:30:00Z",
         sidecar_no_push: bool | None = None, no_push_env: str = "",
         launcher_hook: bool = False, exit_pass: bool = True,
         ) -> str:
    user_repo = tmp_path / "user_repo"
    run_dir = user_repo / ".leerie" / "runs" / "rid-001"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        f'{{"finished_at": "{finished_at}"}}' if finished_at else "{}")
    if sidecar_no_push is not None:
        (run_dir / "ec2-instance.json").write_text(
            f'{{"ec2_instance_id": "i-123", "host_no_push": {str(sidecar_no_push).lower()}}}')
    leerie_repo = tmp_path / "leerie_repo"
    (leerie_repo / "scripts").mkdir(parents=True)
    (leerie_repo / "scripts" / "host-finalize.sh").write_text(
        'host_finalize() { echo "CALL host_finalize"; '
        f'printf "%s\\n" "$@" > {tmp_path}/finalize_args; '
        f'return {finalize_rc}; }}\n')
    script = f"""
source {EC2_PROVISION_SH}
_try_fetch_state_for_ec2_teardown() {{ echo "CALL fetch"; return {fetch_rc}; }}
terminate_instance() {{ echo "CALL terminate"; LEERIE_EC2_INSTANCE_ID=''; }}
stop_instance() {{ echo "CALL stop"; LEERIE_EC2_INSTANCE_ID=''; }}
update_run_json() {{ :; }}
export LEERIE_EC2_INSTANCE_ID=i-123 LEERIE_REMOTE_EXIT_RC={rc}
export LEERIE_RUN_ID=rid-001 USER_REPO={user_repo} LEERIE_REPO={leerie_repo}
export LEERIE_STATE_HOST_DIR={user_repo}/.leerie
NO_PUSH={no_push_env}
{'_remote_launcher_exit_cleanup() { echo "CALL cleanup"; }' if launcher_hook else ''}
decide_ec2_teardown
{'decide_ec2_teardown exit' if exit_pass else ''}
"""
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                       env={**os.environ})
    assert r.returncode == 0, r.stderr
    return r.stdout + r.stderr


def _calls(out: str) -> list[str]:
    return [ln.split("CALL ", 1)[1] for ln in out.splitlines()
            if ln.startswith("CALL ")]


def test_clean_exit_order_fetch_finalize_terminate(tmp_path):
    assert _calls(_run(tmp_path)) == ["fetch", "host_finalize", "terminate"]


def test_finalize_failure_leaves_instance_running(tmp_path):
    out = _run(tmp_path, finalize_rc=1)
    assert _calls(out) == ["fetch", "host_finalize"]
    assert "auto-finalize push FAILED" in out


def test_unfinished_run_skips_finalize_but_terminates(tmp_path):
    assert _calls(_run(tmp_path, rc=10, finished_at=None)) == [
        "fetch", "terminate"]


def test_sync_failure_never_finalizes(tmp_path):
    assert _calls(_run(tmp_path, fetch_rc=1)) == ["fetch"]


def test_non_clean_rc_does_not_finalize(tmp_path):
    assert "host_finalize" not in _calls(_run(tmp_path, rc=1))


def test_detach_rc_130_does_not_finalize_or_terminate(tmp_path):
    calls = _calls(_run(tmp_path, rc=130))
    assert "host_finalize" not in calls
    assert "terminate" not in calls


@pytest.mark.parametrize("kw", [{"sidecar_no_push": True}, {"no_push_env": "true"},
                                {"sidecar_no_push": False}])
def test_teardown_leaves_the_push_choice_to_host_finalize(tmp_path, kw):
    # DESIGN §6 *One push choice per run, on every runtime*: host_finalize
    # reads the run's one record, run.json.no_push; a sidecar field or this
    # launcher's NO_PUSH is not a second owner and changes nothing here.
    assert _calls(_run(tmp_path, **kw)) == ["fetch", "host_finalize", "terminate"]
    # ...and is handed the run directory alone: the record it reads is the
    # run's own, so no flag or value from here rides along.
    run_dir = tmp_path / "user_repo" / ".leerie" / "runs" / "rid-001"
    assert (tmp_path / "finalize_args").read_text().splitlines() == [str(run_dir)]


def test_launcher_cleanup_runs_once_on_the_exit_pass(tmp_path):
    # The replacement EXIT trap keeps the launcher's STAGE cleanup: after
    # the teardown, once, on the `exit` pass (the INT pass before it skips).
    calls = _calls(_run(tmp_path, launcher_hook=True))
    assert calls == ["fetch", "host_finalize", "terminate", "cleanup"]


def test_an_int_pass_alone_keeps_stage(tmp_path):
    # A Ctrl-C the launcher survives must not delete the staged credentials.
    calls = _calls(_run(tmp_path, launcher_hook=True, exit_pass=False))
    assert calls == ["fetch", "host_finalize", "terminate"]


def test_launcher_cleanup_runs_when_the_instance_is_left_running(tmp_path):
    calls = _calls(_run(tmp_path, fetch_rc=1, launcher_hook=True))
    assert calls[0] == "fetch" and calls[-1] == "cleanup"
    assert "terminate" not in calls
