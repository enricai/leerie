"""The remote teardown traps, as provisioning registers them (DESIGN §6
*Finalization parity*): the EXIT trap passes `exit`, so only that pass runs
the launcher's STAGE cleanup; INT/TERM register the bare teardown, because
the launcher can survive that pass and the rest of the run still needs
$STAGE. Drives the real provision_machine / provision_instance and
resume_machine / resume_instance, and reads the traps bash holds after them."""
from __future__ import annotations

import os

from tests.conftest import run_bash
from tests.ec2_stub import _stub_aws
from tests.test_ec2_provision import EC2_PROVISION_SH, _stub_env
from tests.test_provision_volume import (
    PROVISION_SH, REPO_ROOT, _make_recording_flyctl, _make_run_dir,
)

RESUME_MACHINE_SH = REPO_ROOT / "scripts" / "remote" / "resume-machine.sh"
EC2_RESUME_SH = REPO_ROOT / "scripts" / "remote" / "ec2-resume-instance.sh"
PRINT_TRAPS = "trap -p EXIT; trap -p INT; trap -p TERM; trap - EXIT INT TERM\n"


def _traps(stdout: str) -> dict[str, str]:
    out = {}
    for line in stdout.splitlines():
        if line.startswith("trap -- "):
            action, sig = line[len("trap -- "):].rsplit(" ", 1)
            out[sig.replace("SIG", "")] = action.strip("'")
    return out


def test_fly_provision_registers_exit_with_the_cleanup_pass(tmp_path):
    stub, _ = _make_recording_flyctl(tmp_path)
    run_id = "feat-trap-001"
    _make_run_dir(tmp_path, run_id)
    env = {
        "LEERIE_REPO": str(REPO_ROOT),
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "FLY_IMAGE_TAG": "registry.fly.io/leerie:test",
        "LEERIE_FLY_APP": "leerie", "FLY_APP": "leerie",
        "USER_REPO": str(tmp_path / "user-repo"),
        "LEERIE_STATE_HOST_DIR": str(tmp_path / "user-repo" / ".leerie"),
        "LEERIE_RUN_ID": run_id,
        "LEERIE_MACHINE_START_TIMEOUT": "1",
    }
    r = run_bash(f"source {PROVISION_SH}\nwait_for_started() {{ return 0; }}\n"
                 "provision_machine >/dev/null 2>&1\n" + PRINT_TRAPS, env=env)
    assert _traps(r.stdout) == {"EXIT": "decide_teardown exit",
                                "INT": "decide_teardown", "TERM": "decide_teardown"}, r.stdout


def test_ec2_provision_registers_exit_with_the_cleanup_pass(tmp_path):
    aws_dir = tmp_path / "bin"
    _stub_aws(aws_dir)
    r = run_bash(f"source {EC2_PROVISION_SH}; provision_instance >/dev/null 2>&1\n" + PRINT_TRAPS,
                 env=_stub_env(aws_dir))
    assert _traps(r.stdout) == {"EXIT": "decide_ec2_teardown exit",
                                "INT": "decide_ec2_teardown", "TERM": "decide_ec2_teardown"}, r.stdout


def test_fly_resume_registers_the_same_split(tmp_path):
    """A resumed launch is a fresh launcher: `resume_machine` sets the
    traps `provision_machine` set in the launch that paused."""
    stub, _ = _make_recording_flyctl(tmp_path)
    r = run_bash(f"source {PROVISION_SH}; source {RESUME_MACHINE_SH}\n"
                 "wait_for_started() { return 0; }\n"
                 "resume_machine mach-001 >/dev/null 2>&1; echo rc=$?\n"
                 + PRINT_TRAPS,
                 env={"PATH": f"{stub.parent}:{os.environ['PATH']}",
                      "LEERIE_FLY_APP": "leerie", "FLY_APP": "leerie",
                      "USER_REPO": str(tmp_path / "user-repo"),
                      "LEERIE_STATE_HOST_DIR": str(tmp_path / "state")})
    assert "rc=0" in r.stdout.splitlines(), r.stdout + r.stderr
    assert _traps(r.stdout) == {"EXIT": "decide_teardown exit",
                                "INT": "decide_teardown", "TERM": "decide_teardown"}, r.stdout


def test_ec2_resume_registers_the_same_split(tmp_path):
    aws_dir = tmp_path / "bin"
    _stub_aws(aws_dir)
    r = run_bash(f"source {EC2_PROVISION_SH}\n"
                 "provision_instance >/dev/null 2>&1\n"
                 "stop_instance >/dev/null 2>&1\ntrap - EXIT INT TERM\n"
                 # Sourcing it starts with no instance, as a fresh launch does.
                 f'iid="$LEERIE_EC2_INSTANCE_ID"\nsource {EC2_RESUME_SH}\n'
                 'resume_instance "$iid" >/dev/null 2>&1\n'
                 "echo rc=$?\n" + PRINT_TRAPS, env=_stub_env(aws_dir))
    assert "rc=0" in r.stdout.splitlines(), r.stdout + r.stderr
    assert _traps(r.stdout) == {"EXIT": "decide_ec2_teardown exit",
                                "INT": "decide_ec2_teardown", "TERM": "decide_ec2_teardown"}, r.stdout
