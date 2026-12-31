"""Mode 4, needless tests: a run must not measure a tree it already measured,
nor install a dependency set it already has (DESIGN §14 *Every repository
command leaves one record*).

Each claim is paired with its inverse: a changed tree is measured again, a
changed lockfile is installed again, a command that differs from the recorded
one is run. All values come from the run's `commands.ndjson`, `rounds.ndjson`
and `run-report.json`. Three runs serve every scenario, started side by side.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import pickle

import pytest

from tests.conftest import run_git_cwd_first_stdout
from tests.scenarios import harness
from tests.scenarios.harness import Answer
from tests.scenarios.synthetic_repos import build_repo

pytestmark = harness.MARKS

_LINT = "node --check src/crates.js"
# The same lint, spelled so that it is another argv than the axis command.
_OTHER_LINT = "node --check ./src/crates.js"

_WORKFLOW = """\
name: ci
on: [push, pull_request]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: {command}
"""


def _unchanged_tree(tmp_path):
    """An implementer that reports done and commits nothing: every later
    check of the run reads a tree that was measured at the start."""
    repo = build_repo(tmp_path / "repo", "python")
    script = harness.one_subtask_script(repo)
    nothing = Answer(script["implementer"][0].output)
    script["implementer"] = [nothing] * 8
    script["delivery_judge"] = [harness.judged(repo, False)] * 12
    # The re-drives settle more often than a delivering run does.
    script["satisfied_probe"] *= 3
    return repo, script


def _with_merge_check(tmp_path, ci_command: str):
    """A JavaScript project with a lockfile, a lint axis, and one CI lint job
    running `ci_command`."""
    repo = build_repo(tmp_path / "repo", "javascript", with_manifest=True)
    config = repo.path / ".leerie" / "config.toml"
    config.write_text(config.read_text() + f'lint = "{_LINT}"\n')
    workflow = repo.path / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(_WORKFLOW.format(command=ci_command))
    run_git_cwd_first_stdout(repo.path, "add", "-A")
    run_git_cwd_first_stdout(repo.path, "commit", "-q", "-m", "ci")
    script = harness.one_subtask_script(repo)
    script["provision_judge"] = [{
        "recipe_reviewed": True, "recipe_failures": [],
        "rationale": "the lockfile's install"}] * 6
    script["dep_capture"] = [{"setup_packages": []}] * 3
    script["verifiability_classifier"] = [{"items": [{
        "item_index": 0, "verifiability": "in_tree",
        "reason": "arithmetic"}]}] * 6
    script["ci_checks"] = [{"excluded": [], "checks": [{
        "id": "ci-lint", "kind": "lint", "command": ci_command,
        "argv": ci_command.split(), "shell": ["bash", "-e", "{0}"],
        "cwd": ".", "env": [], "runner_inputs": [], "other_job_inputs": [], "prerequisites": [],
        "trigger": ["pull_request"], "path_filters": [], "requires": [],
        "strict_argv": [], "strict_command": "", "notes": "",
        "toolchain": [],
        "source": {"file": ".github/workflows/ci.yml", "job": "lint",
                   "step": ""},
        "coverage": {"summary_path": "", "config_file": "",
                     "thresholds": []}}]}] * 4
    # Every measured tree's diff is read for a change that narrows a
    # merge check (DESIGN §8 *A merge check's coverage on the shipped
    # tree is never narrower than on the base*); this run narrows none.
    script["check_narrowing"] = [{"narrowing": []}] * 8
    return repo, script


def _kept_lockfile(tmp_path):
    return _with_merge_check(tmp_path, _LINT)


def _changed_lockfile(tmp_path):
    """The implementer also moves the vendored dependency to a new version."""
    repo, script = _with_merge_check(tmp_path, _OTHER_LINT)
    delivery = script["implementer"][0]
    files = dict(delivery.files)
    for name in ("package-lock.json", "vendor/tinylabel/package.json"):
        text = (repo.path / name).read_text()
        assert '"version": "1.0.0"' in text
        head, _, tail = text.rpartition('"version": "1.0.0"')
        files[name] = head + '"version": "1.0.1"' + tail
    script["implementer"][0] = Answer(delivery.output, files=files,
                                      commit=delivery.commit)
    return repo, script


_RUNS = {"unchanged": _unchanged_tree, "kept": _kept_lockfile,
         "relocked": _changed_lockfile}
# Neither writes a command record, and each run costs tens of CPU seconds.
_ARGS = (*harness.SKIP_ACCEPTANCE, "--skip-repo-map", "--skip-smoke")
_RECORDS: dict[str, harness.RunRecord] = {}


@pytest.fixture
def records(leerie, monkeypatch, tmp_path_factory):
    """The three runs, made once per test session, xdist workers included.
    Function-scoped so that the autouse fixtures of `conftest.py` are in place
    when they run."""
    if _RECORDS:
        return _RECORDS
    # An xdist worker's base temp lies beneath the session's.
    session = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        session = session.parent
    shared = session / "needless-records.pickle"
    # A second worker waits here for the first one's runs.
    with open(f"{shared}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if shared.is_file():
            _RECORDS.update(pickle.loads(shared.read_bytes()))
            return _RECORDS
        # One re-drive round is enough to read an unchanged tree again.
        monkeypatch.setitem(leerie.DEFAULT_CAPS, "subtask_redrive_rounds", 1)
        # The base's merge checks run beside the waves, and a measurement
        # that asks while they hold the base's tree makes and installs
        # another (DESIGN §8 *Leerie's measurement trees are keyed by what
        # they hold, not by who asks*). Which of the two comes first is the
        # host's doing, so here the checks end before the wave starts;
        # tests/test_ci_parity_beside_waves.py runs them side by side.
        capture = leerie._capture_ci_parity_baseline

        async def captured_to_its_end(*args):
            task = await capture(*args)
            if task is not None:
                await asyncio.wait([task])
            return task
        monkeypatch.setattr(leerie, "_capture_ci_parity_baseline",
                            captured_to_its_end)
        root = tmp_path_factory.mktemp("needless")
        runs = {}
        for name, make in _RUNS.items():
            (root / name).mkdir()
            repo, script = make(root / name)
            runs[name] = {"repo": repo, "script": script, "args": _ARGS}
        _RECORDS.update(harness.run_together(leerie, root, runs))
        shared.write_bytes(pickle.dumps(_RECORDS))
    return _RECORDS


def _text(command: dict) -> str:
    """The command line a record ran, whether through a shell or not."""
    argv = command["argv"]
    return argv[-1] if argv[-3:-1] == ["bash", "-c"] else " ".join(argv)


def _of(record, purpose: str, text: str | None = None) -> list[dict]:
    return [c for c in record.commands
            if c["purpose"] == purpose and text in (None, _text(c))]


def _tests(record) -> list[dict]:
    return [c for c in _of(record, "measure") if "test" in _text(c)]


def _in_measure_tree(commands: list[dict]) -> list[dict]:
    return [c for c in commands if "-measure-" in c["cwd"]]


def _redundant(record) -> dict:
    return record.report["commands"]["redundant"]


def _reused_trees(record) -> list[str]:
    return [c["tree_sha"] for event in record.rounds
            for c in event.get("commands") or [] if c["what"] == "reused"]


def test_later_checks_of_an_unchanged_tree_read_the_recorded_result(records):
    """Class of #1089 and #1106: re-drive rounds and the final pass over a
    tree already measured read that measurement."""
    record = records["unchanged"]
    assert record.outcome == "unconverged", record.report["outcome_reasons"]
    assert record.items == {"item:0": "unmet"}
    # Later rounds did happen, and read the result.
    assert sum(c["key"] == "implementer" for c in record.calls) > 1
    [measured] = _tests(record)
    assert (measured["dirty"], measured["rc"]) == (False, 1)
    assert measured["rerun_reasons"] == []
    assert _reused_trees(record)
    assert set(_reused_trees(record)) == {measured["tree"]}
    assert _redundant(record)["count"] == 0


def test_a_changed_tree_is_measured_again(records):
    """The inverse: the same command, once on each of the two trees."""
    record = records["kept"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    base, final = _tests(record)
    assert base["identity"] == final["identity"]
    assert base["tree"] != final["tree"]
    assert [base["rc"], final["rc"]] == [1, 0]
    assert [base["dirty"], final["dirty"]] == [False, False]
    # Every later read is of the new tree's result.
    assert set(_reused_trees(record)) == {final["tree"]}


def test_a_moved_tree_with_the_same_lockfile_is_not_installed_again(records):
    """Class of #805, #810, #829 and #889."""
    record = records["kept"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    base, final = _tests(record)
    assert base["tree"] != final["tree"]
    [install] = _in_measure_tree(_of(record, "install"))
    assert (install["tree"], install["rc"]) == (base["tree"], 0)
    # A kept measurement tree made afresh: its install's one rerun reason is
    # why it was made (#1214).
    assert install["rerun_reasons"] == ["no_tree"]
    assert base["install_key"] and final["install_key"] == base["install_key"]
    assert [base["install_reused"], final["install_reused"]] == [False, True]


def test_a_changed_lockfile_is_installed_again(records):
    record = records["relocked"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    base, final = _tests(record)
    first, again = _in_measure_tree(_of(record, "install"))
    assert first["identity"] == again["identity"]
    assert [first["tree"], again["tree"]] == [base["tree"], final["tree"]]
    assert again["rc"] == 0 and again["install_reused"] is False
    assert base["install_key"] and final["install_key"]
    assert final["install_key"] != base["install_key"]


def test_a_red_tests_axis_is_run_once_per_tree(records):
    """The run that reads the axis red also names its failing cases: no run
    of it is made for them, not even a declared one (`report_run`), and every
    command of the two delivering runs is run once per tree, but a re-run
    that says why (`rerun_reasons`)."""
    for name in ("kept", "relocked"):
        record = records[name]
        assert record.outcome == "done", record.report["outcome_reasons"]
        base = _tests(record)[0]
        assert (base["rc"], base["dirty"]) == (1, False)
        assert _of(record, "failing_ids") == []
        assert _redundant(record)["unasked"]["count"] == 0, _redundant(record)


def test_a_merge_check_that_is_an_axis_command_is_not_run_beside_it(records):
    """Class of #975 and #1132 (and of #955's one reading of one result):
    the base's lint is measured once, and CI parity reads it."""
    record = records["kept"]
    base_tree = _tests(record)[0]["tree"]
    on_base = [c for c in record.commands
               if c["tree"] == base_tree and _text(c) == _LINT]
    assert [c["purpose"] for c in on_base] == ["measure"]
    assert not [c for c in _of(record, "ci_parity")
                if c["tree"] == base_tree]


def test_a_merge_check_that_differs_from_the_axis_command_is_run(records):
    record = records["relocked"]
    base_tree = _tests(record)[0]["tree"]
    [axis] = [c for c in _of(record, "measure", _LINT)
              if c["tree"] == base_tree]
    [check] = [c for c in _of(record, "ci_parity", _OTHER_LINT)
               if c["tree"] == base_tree]
    assert (axis["rc"], check["rc"]) == (0, 0)


def test_a_gate_command_measured_on_a_tree_is_not_run_on_it_again(records):
    """The lint axis measured the gate on the subtask's commit; the merge
    commit integration makes holds the same tree, so the final pass reads
    that result and does not run it again (DESIGN §8 *One record per check
    and tree*)."""
    record = records["kept"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    final_tree = _tests(record)[-1]["tree"]
    runs = [c for c in record.commands
            if c["tree"] == final_tree and _text(c) == _LINT]
    assert [(c["purpose"], c["rc"]) for c in runs] == [("measure", 0)]
