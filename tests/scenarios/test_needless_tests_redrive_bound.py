"""Mode 4, needless tests (see `test_needless_tests.py`), `redrive_bound`: a
re-drive implementer is handed leerie's measurement of its tree, so the hook
leerie installs for it denies a run of the whole test axis (#1080).

Its inverse, over the same run: a run of one test file is allowed, and so is
the whole axis for the first implementer, which was handed no measurement.

The stand-in runs no hooks, so the test runs the very hook command each
worker was started with.
"""
from __future__ import annotations

import json
import subprocess

from tests.model_time import HANG_SEC
from tests.scenarios import harness
from tests.scenarios.synthetic_repos import build_repo

pytestmark = harness.MARKS

_AXIS = "python3 -m pytest -q -p no:cacheprovider"


def _denied(call: dict, command: str) -> bool:
    argv = call["argv"]
    settings = json.loads(argv[argv.index("--settings") + 1])
    [hook] = [h["command"] for m in settings["hooks"]["PreToolUse"]
              if m["matcher"] == "Bash" for h in m["hooks"]]
    done = subprocess.run(
        hook, shell=True, capture_output=True, text=True, timeout=HANG_SEC,
        input=json.dumps({"tool_name": "Bash", "cwd": call["cwd"],
                          "tool_input": {"command": command}}))
    assert done.returncode in (0, 2), done.stderr
    return done.returncode == 2 or '"deny"' in done.stdout


def test_a_redrive_worker_cannot_rerun_the_test_axis(
        leerie, monkeypatch, tmp_path):
    repo = build_repo(tmp_path / "repo", "python")
    script = harness.one_subtask_script(repo, delivers=False)
    script["implementer"].insert(1, harness.implemented(repo, True))
    script["delivery_judge"] = ([harness.judged(repo, False)] * 6
                                + [harness.judged(repo, True)] * 12)
    record = harness.run_leerie(leerie, monkeypatch, tmp_path, repo, script)
    harness.assert_done("redrive", record)

    implementers = sorted((c for c in record.calls
                           if c["key"] == "implementer"),
                          key=lambda c: c["at"])
    first, redrive = implementers[0], implementers[1]
    assert first["cwd"].endswith("-bugfix-001")
    assert _denied(redrive, _AXIS)
    assert not _denied(redrive, f"{_AXIS} {repo.test_path}")
    assert not _denied(first, _AXIS)
