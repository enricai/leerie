"""A clean run's report is the runner's answer about what it collects (DESIGN
§9; #1149).

A run that exits 0 and writes a readable report has answered, even when the
report records no case: a named file it holds no case of is one the runner
does not collect, so no case of it can be dropped or changed. Leerie read such
a report as "no report", so a delivery re-drive round that changed a test file
the runner's configuration excludes (a sub-package with its own runner) was
rolled back as "it dropped case(s) ... or could not show it kept them: (not
measured)", typed as a broken existing test, though no measurement found one.

Every test here drives the real functions over a real git repository and a
real pytest, confined as a measurement is. The repository's `conftest.py`
deselects every case under `worker/` and turns pytest's "no tests ran" exit
(5) into 0 — pytest's form of `--passWithNoTests` — so a scoped run of a file
there exits clean with a report holding no case, as the issue's `vitest run`
over an `exclude`d directory did. Only `_run_streaming` is wrapped, to see
which commands ran; it still runs each one.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_run_written_case_base_status import RUN_TEST, World
from tests.test_run_written_case_base_status import _quiet  # noqa: F401

PYTEST = "python3 -m pytest -q -p no:cacheprovider"
PATH_HOOK = ("import sys, pathlib\n"
             "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
DESELECT = (PATH_HOOK
            + "def pytest_collection_modifyitems(config, items):\n"
              "    out = [i for i in items if 'worker' in i.path.parts]\n"
              "    if out:\n"
              "        config.hook.pytest_deselected(items=out)\n"
              "        items[:] = [i for i in items if i not in out]\n")
# The runner's "nothing to run here" is a clean exit, as `--passWithNoTests`
# makes it for vitest and jest.
PASS_WITH_NO_TESTS = (DESELECT
                      + "def pytest_sessionfinish(session, exitstatus):\n"
                        "    if exitstatus == 5:\n"
                        "        session.exitstatus = 0\n")
WORKER_TEST = "def test_worker():\n    assert True\n"
WORKER_TEST_CHANGED = ("def test_worker():\n    assert 1 + 1 == 2\n\n"
                       "def test_more():\n    assert True\n")
GONE = "def gone():\n    return 1\n"
GONE_TEST = "from gone import gone\n\n\ndef test_gone():\n    assert gone() == 1\n"


@pytest.fixture
def ran(leerie, monkeypatch) -> list[tuple[str, list[str]]]:
    """`(label, argv)` of every repository command that really ran."""
    seen: list[tuple[str, list[str]]] = []
    real = leerie._run_streaming

    async def spy(argv, *a, **k):
        seen.append((str(k.get("label")), list(argv)))
        return await real(argv, *a, **k)
    monkeypatch.setattr(leerie, "_run_streaming", spy)
    return seen


def _world(leerie, tmp_path, conftest: str = PASS_WITH_NO_TESTS) -> World:
    w = World(leerie, tmp_path)
    w.commit({"conftest.py": conftest, "worker/test_worker.py": WORKER_TEST,
              "gone.py": GONE, "tests/test_gone.py": GONE_TEST,
              "tests/test_run.py": RUN_TEST})
    return w


def _labelled(seen, prefix: str) -> list[list[str]]:
    return [argv for label, argv in seen if label.startswith(prefix)]


def _capture(w: World, label: str, files: list[str], **kw) -> dict | None:
    return asyncio.run(w.leerie._capture_failing_test_ids(
        str(w.staging), f"{PYTEST} tests", w.st, w.caps, label=label,
        log_path=w.st.run_dir / "logs" / f"{label}.log", timeout=120.0,
        serial=True, files=files, **kw))


def test_a_clean_report_of_no_case_is_a_measurement_and_is_recorded(
        leerie, tmp_path, ran):
    """The runner's clean "nothing collected here" is an answer: a result
    with no case, the file recorded with none, so a reader of the record
    runs nothing for it again."""
    w = _world(leerie, tmp_path)
    got = _capture(w, "c1", ["worker/test_worker.py"])
    assert got is not None
    assert (got["ids"], got["cases"], got["passed"]) == ([], {}, [])
    # One run: a clean report is no "no report", so no as-written retry.
    assert len(_labelled(ran, "c1-ids")) == 1
    before = len(ran)
    again = _capture(w, "c2", ["worker/test_worker.py"], recorded=True)
    assert again is not None and again["cases"] == {}
    assert ran[before:] == []


def test_a_red_run_whose_report_records_nothing_stays_no_verdict(
        leerie, tmp_path, ran):
    """The converse (#559): pytest's own exit 5 with a report of no case is
    not a clean answer — no verdict, and nothing recorded."""
    w = _world(leerie, tmp_path, conftest=DESELECT)
    assert _capture(w, "r1", ["worker/test_worker.py"]) is None
    before = len(ran)
    _capture(w, "r2", ["worker/test_worker.py"], recorded=True)
    assert _labelled(ran[before:], "r2-ids"), ran[before:]


def test_a_round_changing_an_uncollected_test_file_drops_nothing(
        leerie, tmp_path, ran):
    """#1149's shape: the round deletes a dead module and its test (whose
    start form then fails to load on the commit) and changes a test file the
    runner never collects. Nothing passed in a start form, so nothing can be
    dropped: `[]`, never unmeasured."""
    w = _world(leerie, tmp_path)
    pre = _git(w.staging, "rev-parse", "HEAD")
    _git(w.staging, "rm", "-q", "gone.py", "tests/test_gone.py")
    w.commit({"worker/test_worker.py": WORKER_TEST_CHANGED})
    got = asyncio.run(leerie._redrive_dropped_cases(
        w.st, w.caps, w.staging, pre, label="rd",
        log_path=w.st.run_dir / "logs" / "rd.log"))
    assert got == []
    assert _git(w.staging, "status", "--porcelain") == ""


def test_the_commits_own_form_runs_only_files_holding_a_passed_case(
        leerie, tmp_path, ran):
    """Only a file whose start form passed a case can lose one: the
    uncollected file is never run in its own form, and a dropped case of the
    other file is still found."""
    w = _world(leerie, tmp_path)
    pre = _git(w.staging, "rev-parse", "HEAD")
    w.commit({"worker/test_worker.py": WORKER_TEST_CHANGED,
              "tests/test_run.py": RUN_TEST.split("\n\ndef test_zero")[0]
              + "\n"})
    got = asyncio.run(leerie._redrive_dropped_cases(
        w.st, w.caps, w.staging, pre, label="rd",
        log_path=w.st.run_dir / "logs" / "rd.log"))
    assert [g.rsplit(".", 1)[-1] for g in got] == ["test_zero_is_zero"]
    own = _labelled(ran, "rd-own-form-ids")
    assert own, ran
    assert not any("worker/test_worker.py" in " ".join(a) for a in own)


def test_both_forms_collecting_no_case_agree(leerie, tmp_path):
    """The comment rule's runner check: a file neither form collects a case
    of has the same cases in both — True, not unmeasured."""
    w = _world(leerie, tmp_path)
    pre = _git(w.staging, "rev-parse", "HEAD")
    post = w.commit({"worker/test_worker.py":
                     "# a comment\n" + WORKER_TEST})
    got = asyncio.run(leerie._same_cases_verdicts(
        w.st, w.caps, w.staging, pre, post, ["worker/test_worker.py"],
        label="sc", log_path=w.st.run_dir / "logs" / "sc.log"))
    assert got == {"worker/test_worker.py": True}


def test_an_unmeasured_dropped_case_check_is_never_a_broken_test(leerie):
    """No measurement found a dropped case: its own cause and words."""
    why = leerie._redrive_rollback_why({"dropped_cases": [],
                                        "dropped_unmeasured": True})
    assert [c for c, _t in why] == ["unchecked_existing_test"]
    assert "gave no verdict" in why[0][1]
    assert "dropped case(s)" not in why[0][1]
    assert all(c in leerie.ROLLBACK_CAUSES for c, _t in why)
    dropped = leerie._redrive_rollback_why({"dropped_cases": ["t :: a"]})
    assert [c for c, _t in dropped] == ["broke_existing_test"]
    assert "could not show" not in dropped[0][1]
