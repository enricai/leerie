"""A saved falsifier probe whose every case passes, in a file the runner
exits red on an error no case owns, did not fail at its quoted assertion
(DESIGN §8 *A probe has one verdict*; #786).

#786: a TypeScript probe stubbed the process's exit to throw; the product's
`main().catch` called it, and the runner reported the one case passed and
exited 1 on the unhandled rejection. `_saved_probe_rerun_verdict` read the
red exit as `fail`, so every fix that made the case pass was measured as no
progress and rolled back. The same shape for pytest here: the probe installs
an exit hook that ends the process with status 1 after its case passed.

Real path: the real `_redrive_probe_verdicts` -> `_evaluate_acceptance_sets`
-> `_run_acceptance_file`, real pytest in the held-out sandbox, its real
JUnit report, with the B* reruns."""
from __future__ import annotations

import asyncio

from tests.test_delivery_detection import _git, _quiet_host  # noqa: F401
from tests.test_delivery_detection import _repo, _st, _staging

REL = "falsify_probe/test_add_probe.py"
QUOTE = "assert add(2, 3) == 5"
FIXED = "def add(a, b):\n    return a + b\n"
_CASE = ("\n\ndef test_add_returns_the_sum():\n"
         "    assert add(2, 3) == 5\n")
# The case passes on the fixed tree; the file then exits 1 from an exit hook
# the probe installed, outside every case.
CASELESS_SRC = ("import atexit\nimport os\n\nfrom calc import add\n\n"
                "atexit.register(os._exit, 1)\n" + _CASE)
PLAIN_SRC = "from calc import add\n" + _CASE


def _world(leerie, tmp_path, src: str, *, fixed: bool):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo, head)
    if fixed:
        (staging / "calc.py").write_text(FIXED)
        _git(staging, "add", "calc.py")
        _git(staging, "commit", "-qm", "fix add")
    probe_dir = tmp_path / "saved"
    (probe_dir / "falsify_probe").mkdir(parents=True)
    (probe_dir / REL).write_text(src)
    return st, staging, probe_dir


def _caps(leerie) -> dict:
    caps = dict(leerie.DEFAULT_CAPS)
    caps["max_parallel"] = 1
    return caps


def _verdicts(leerie, st, staging, probe_dir) -> dict[int, str]:
    probe = {"item_index": 0, "dir": str(probe_dir), "defect_files": [REL],
             "assertion_quote": QUOTE}
    return asyncio.run(leerie._redrive_probe_verdicts(
        st, _caps(leerie), staging, [probe], "l",
        rev=_git(staging, "rev-parse", "HEAD")))


def test_a_red_file_whose_case_passed_is_no_fail(leerie, tmp_path):
    st, staging, probe_dir = _world(leerie, tmp_path, CASELESS_SRC,
                                    fixed=True)
    assert _verdicts(leerie, st, staging, probe_dir) == {0: "unmeasured"}


def test_the_evaluation_records_the_caseless_failing_file(leerie, tmp_path):
    """The record the verdict reads: the file failed (its exit), confirmed
    under B*, and every failing run's report named no failing case."""
    st, staging, probe_dir = _world(leerie, tmp_path, CASELESS_SRC,
                                    fixed=True)
    [r] = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie), str(staging),
        [leerie._falsifier_probe_set(0, str(probe_dir), REL)], "l"))
    assert r["passed"] is False and r["failing_files"] == [REL]
    assert r["caseless_failing_files"] == [REL]
    assert "failing_run_messages" not in r


def test_a_failing_assertion_still_fails(leerie, tmp_path):
    """The control: the case fails at its quoted assertion on the unfixed
    tree, and the file is not recorded caseless."""
    st, staging, probe_dir = _world(leerie, tmp_path, PLAIN_SRC,
                                    fixed=False)
    assert _verdicts(leerie, st, staging, probe_dir) == {0: "fail"}
    [r] = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie), str(staging),
        [leerie._falsifier_probe_set(0, str(probe_dir), REL)], "l"))
    assert r["failing_files"] == [REL]
    assert "caseless_failing_files" not in r


def test_a_clean_pass_still_passes(leerie, tmp_path):
    st, staging, probe_dir = _world(leerie, tmp_path, PLAIN_SRC, fixed=True)
    assert _verdicts(leerie, st, staging, probe_dir) == {0: "pass"}
