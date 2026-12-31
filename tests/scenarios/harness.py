"""Drive leerie's real `main()` over a synthetic repository, with the
`claude` CLI scripted, and read back the run's own records. A host with no
`mise` gets a stub that installs nothing: the synthetic projects pin no
toolchain.

`run_leerie` pins the state root beneath the test's `tmp_path`, installs
`scripted_claude`, and returns a `RunRecord`. `one_subtask_script` is the
script of a one-subtask run; a scenario replaces the answers of the worker
types it is about.

One run costs tens of CPU seconds, so a test with several runs starts them
side by side with `run_together`.

A test that calls either is marked `needs_landlock`,
`skip_without_landlock` and `real_planning_worktree` (`MARKS`), and skips
where no `typescript` with the compiler API is found (`_ts_dir`, which CI's
`LEERIE_TEST_TYPESCRIPT_DIR` makes required): the image ships one for the AST
scripts (`BUNDLED_TYPESCRIPT`), and without it leerie never runs the
falsifier, so a run here would not be the run a user gets.
"""
from __future__ import annotations

import json
import os
import pickle
import shutil
import sys
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.conftest import (fake_claude_on_path, needs_landlock,
                            readable_by_measurements, run_git_cwd_first_stdout,
                            skip_without_landlock)
from tests.scenarios import scripted_claude
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo, build_repo
from tests.test_delivery_redrive import _ts_dir

_TYPESCRIPT = _ts_dir()

MARKS = [needs_landlock, skip_without_landlock,
         pytest.mark.real_planning_worktree,
         pytest.mark.skipif(_TYPESCRIPT is None, reason=(
             "no typescript with the compiler API: the image's bundled copy "
             "is what lets leerie run the falsifier"))]

TASK = "Make the crate count include a partly filled crate."
SUBTASK = "bugfix-001"

# `blt_discovery` finding nothing: the repository declares its test command
# in `.leerie/config.toml`, and has no build or lint step.
_NO_COMMAND = {"command": "", "evidence": "none declared", "source_file": "",
               "source": "", "omitted_options": [], "install": []}

_NOT_RUN = {"ran": False, "passed": False, "command": ""}
_NOT_DEMONSTRATED = {
    "verdict": "could_not_demonstrate", "probe_path": "", "case_name": "",
    "assertion_quote": "", "item_span_quote": "", "item_part": "",
    "entry_point": "",
    "observed_deviation": "", "untested_scope": [], "stated_by": [],
    "reading_settled": True, "conflicts_with": [], "chosen_limits": [],
    "reason": "scripted"}

# The held-out sets are left out of a harness run unless a scenario asks for
# them (`args=()`): writing and measuring them takes a script of their own.
SKIP_ACCEPTANCE = ("--skip-acceptance-check",)

# What of an outer leerie run's environment a scenario run keeps: the test
# aliases, the suite's no-install switches, and the record of what a confined
# outer process may reach (a suite run inside a worker needs it).
_KEPT_ENV = ("LEERIE_REPO_ALIAS", "LEERIE_REPO_ALIASES",
             "LEERIE_GRANTS_RECORD", "LEERIE_NONINTERACTIVE",
             "LEERIE_NO_RUNTIME_INSTALL")


@dataclass(frozen=True)
class RunRecord:
    """One finished `main()` invocation, as its run directory records it."""

    exit_code: int | str | None
    run_dir: Path
    report: dict
    verdicts: list[dict]
    commands: list[dict]
    rounds: list[dict]
    calls: list[dict]
    """The worker calls of this invocation, none of an earlier one's that it
    resumed."""

    @property
    def outcome(self) -> str | None:
        return self.report["outcome"]

    @property
    def items(self) -> dict[str, str]:
        """Each required item's final verdict (`item:<n>` -> verdict)."""
        return {k: v["verdict"] for k, v in self.report["items"].items()}

    def transitions(self, key: str) -> list[tuple[str | None, str | None]]:
        """`(prev, verdict)` of each `verdicts.ndjson` event of `key`."""
        return [(e["prev"], e["verdict"]) for e in self.verdicts
                if e["key"] == key]

    @property
    def unanswered(self) -> list[tuple[str, str]]:
        """`(worker type, error)` of each call the script did not answer. A
        record with no call at all shows nothing about them."""
        assert self.calls, "the run has no worker call on record"
        return [(c["key"], c["error"]) for c in self.calls if c["error"]]


def _stub_mise(bin_dir: Path) -> None:
    """A `mise` in `bin_dir` with no tool to install and none to report."""
    stub = bin_dir / "mise"
    stub.write_text('#!/bin/sh\nif [ "$1" = ls ]; then echo "{}"; fi\n')
    stub.chmod(0o755)


def _ndjson(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def run_leerie(leerie, monkeypatch, tmp_path: Path, repo: SyntheticRepo,
               script: Mapping[str, Sequence[Answer | dict]], *,
               task: str = TASK, run_id: str = "scn000",
               args: Sequence[str] = SKIP_ACCEPTANCE,
               one_sample: bool = True) -> RunRecord:
    """Run `leerie <task> <args>` in `repo` to its exit. Nothing is pushed,
    and the cgroup cap is waived (a test host has no broker).

    `one_sample` sets every sample count of leerie's votes to 1: a script
    answers each sample of a vote alike, so the others only cost processes. A
    scenario about a split vote passes False."""
    if leerie._ensure_planning_worktree.__name__ != "_ensure_planning_worktree":
        raise RuntimeError("the planning worktree is stubbed: mark the test "
                           "with harness.MARKS")
    state_root = tmp_path / "state"
    run_dir = state_root / "runs" / run_id
    # A resumed run's transcripts hold its earlier invocations' calls too.
    earlier = len(scripted_claude.calls(leerie, run_dir))
    with monkeypatch.context() as m:
        readable_by_measurements(leerie, m, tmp_path)
        # `main()` writes `os.environ` and rebinds the terminal streams;
        # both are the test process's again afterwards.
        saved_env = dict(os.environ)
        for name in saved_env:
            if name.startswith("LEERIE_") and name not in _KEPT_ENV:
                m.delenv(name)
        m.setenv("LEERIE_STATE_DIR", str(state_root))
        # The copy the image ships at `BUNDLED_TYPESCRIPT`.
        m.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_TYPESCRIPT))
        m.setattr(leerie, "_CURRENT_RUN_ID", None)
        if one_sample:
            for cap in [c for c in leerie.DEFAULT_CAPS
                        if c.endswith("_samples")]:
                m.setitem(leerie.DEFAULT_CAPS, cap, 1)
        stub = fake_claude_on_path(tmp_path, m)
        scripted_claude.install(stub, leerie, script)
        if shutil.which("mise") is None:
            _stub_mise(stub.parent)
        m.chdir(repo.path)
        m.setattr(sys, "stdout", sys.stdout)
        m.setattr(sys, "stderr", sys.stderr)
        m.setattr(sys, "argv", [
            "leerie", task, "--run-id", run_id, "--no-push",
            "--dangerously-allow-uncapped", *args])
        inner_env = dict(os.environ)
        exit_code = None
        try:
            leerie.main()
        except SystemExit as e:
            exit_code = e.code
        finally:
            os.environ.clear()
            os.environ.update(inner_env)
    report = run_dir / leerie.RUN_REPORT_NAME
    return RunRecord(
        exit_code=exit_code, run_dir=run_dir,
        report=json.loads(report.read_text()),
        verdicts=_ndjson(run_dir / leerie.VERDICT_LEDGER),
        commands=_ndjson(run_dir / leerie.COMMANDS_RECORD_NAME),
        rounds=_ndjson(run_dir / leerie.ROUNDS_STREAM),
        calls=scripted_claude.calls(leerie, run_dir)[earlier:])


def run_together(leerie, tmp_path: Path,
                 runs: Mapping[str, Mapping]) -> dict[str, RunRecord]:
    """`run_leerie(**kwargs)` for each `name -> kwargs` (`repo`, `script`
    and any option of `run_leerie`) at once,
    each in a forked child with its state root beneath `tmp_path/name`.
    A fork, so each child keeps the test's fixtures and takes `main()`'s
    process-wide state (globals, signals, subreaper flag) with it when it
    ends. Raises `AssertionError` with the traceback of a child that did not
    finish its run."""
    sys.stdout.flush()
    sys.stderr.flush()
    children = {}
    for name, kwargs in runs.items():
        home = tmp_path / name
        home.mkdir(exist_ok=True)
        # An earlier call's record must not stand for a child that dies.
        (home / "record.pickle").unlink(missing_ok=True)
        pid = os.fork()
        if pid == 0:
            try:
                with pytest.MonkeyPatch.context() as m:
                    result = run_leerie(leerie, m, home, **kwargs)
            except BaseException:
                result = traceback.format_exc()
            try:
                (home / "record.pickle").write_bytes(pickle.dumps(result))
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                os._exit(0)
        children[name] = pid
    # Every child is reaped before any failure is raised, so none is left
    # running into the next test.
    statuses = {name: os.waitpid(pid, 0)[1] for name, pid in children.items()}
    records = {}
    for name, status in statuses.items():
        path = tmp_path / name / "record.pickle"
        result = (pickle.loads(path.read_bytes()) if path.is_file()
                  else f"the child ended with status {status} and no record")
        if not isinstance(result, RunRecord):
            raise AssertionError(f"run {name!r} did not finish:\n{result}")
        records[name] = result
    return records


def one_subtask_script(repo: SyntheticRepo, *, delivers: bool = True
                       ) -> dict[str, list[Answer | dict]]:
    """A one-item, one-subtask run over `repo`. With `delivers` the
    implementer writes the fix and the delivery judge reads the item `met`;
    without it the implementer commits a file that changes nothing and the
    judge reads it `unmet`."""
    return {
        "forbidden_command_extractor": [{"forbidden_commands": []}] * 3,
        "classifier": [{
            "categories": ["bug-fixing"], "questions": [],
            "span_dispositions": [{"span": "S1", "disposition": "items",
                                   "reason": "the one requirement"}],
            "section_roles": [],
            "required_items": [{"item": TASK, "span": "S1",
                                "verifiability": "tree"}],
            "confidence": {"classification": 9.5, "basis": "scripted"},
        }] * 3,
        "classification_judge": [{
            "categories_reviewed": ["bug-fixing"], "miscategorizations": [],
            "rationale": "one defect"}] * 3,
        "tool_discovery": [{"tools": []}] * 3,
        "provision": [{"recipe": [{"kind": "none", "command": ["true"],
                                   "working_dir": "."}]}] * 3,
        "blt_discovery": [{axis: _NO_COMMAND
                           for axis in ("build", "lint", "test")}] * 3,
        "artifact_registry": [{"artifacts": []}] * 3,
        "defect_scope_auditor": [{
            "reading": {"kind": "one_reading", "narrow": "", "broad": ""},
            "applicable": False, "sites": []}] * 3,
        "planner": [{
            "domain": "bug-fixing", "status": "ready", "blocker_kind": "none",
            "confidence": {"task_understanding": 9.5,
                           "decomposition_quality": 9.5, "basis": "scripted"},
            "subtasks": [{
                "id": SUBTASK, "title": TASK, "intent": TASK,
                "success_criteria_seed": TASK,
                "files_likely_touched": [repo.source_path],
                "change_shape": "point", "independent_sites": False,
                "change_kind": "fix",
                "claims": {"sites": [], "items": [
                    {"item_index": 0, "kind": "deliverable"}]}}],
        }] * 3,
        "fit_judge": [{"score": 1.0}] * 3,
        "task_coverage_judge": [{"task_covered": True, "coverage_gaps": [],
                                 "rationale": "one subtask"}] * 3,
        "satisfied_probe": [{"satisfied": False,
                             "evidence": "the count rounds down",
                             "unsatisfied_reason": "behavior_gap"}] * 3,
        "wiring_judge": [{"plan_reviewed": True, "wiring_defects": [],
                          "rationale": "one subtask"}] * 6,
        "plan_item_checker": [{"conflicts": []}] * 6,
        # A re-drive of the same subtask reports done again and changes
        # nothing more.
        "implementer": [implemented(repo, delivers)] + [Answer(
            implemented(repo, delivers).output)] * 7,
        "conformer": [{
            "subtask_id": SUBTASK, "rules_files_read": [],
            "rule_violations": [], "file_updates": [],
            "build": _NOT_RUN, "lint": _NOT_RUN, "tests": _NOT_RUN,
            "summary": "nothing to conform", "solution_defects": []}] * 12,
        "delivery_enumerator": [{"sets": []}] * 12,
        "delivery_judge": [judged(repo, delivers)] * 12,
        "observability_judge": [{"items": [{"item_index": 0, "parts": [
            {"part_index": 0, "observable": "reading", "needs": "",
             "reason": "arithmetic", "cites": []}]}]}] * 12,
        "falsifier": [_NOT_DEMONSTRATED] * 12,
        "pr_reviewer": [{"findings": []}] * 8,
    }


def implemented(repo: SyntheticRepo, delivers: bool) -> Answer:
    """One implementer call that commits the fix, or (`delivers=False`) a
    file that leaves the defect where it was."""
    files = ({repo.source_path: repo.fixed_source} if delivers
             else {"NOTES.txt": "looked at the crate count\n"})
    return Answer({
        "subtask_id": SUBTASK, "status": "complete",
        "summary": "rounded the count up" if delivers else "took notes",
        "confidence": {"root_cause": 9.5, "solution": 9.5,
                       "basis": "scripted"},
        "production_evidence": {"exercised": True, "how": "the tests",
                                "observed": "ran"},
    }, files=files, commit="crate count")


def judged(repo: SyntheticRepo, met: bool) -> dict:
    """A delivery judge's reading of the one item, citing the line of
    `repo.source_path` that rounds the count."""
    source = repo.fixed_source if met else repo.defect_source
    status = "met" if met else "unmet"
    return {"verdicts": [{
        "item_index": 0, "met": met, "evidence": f"the count is {status}",
        "parts": [{
            "requirement": TASK, "kind": "static", "status": status,
            "checklist_index": 0,
            "cites": [{"path": repo.source_path, "line_start": 3,
                       "line_end": 3,
                       "quote": source.splitlines()[2]}]}]}]}


def commit_files(repo: SyntheticRepo, files: Mapping[str, str]) -> None:
    """Add `files` to `repo`'s base in a commit of their own."""
    for name, content in files.items():
        path = repo.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    run_git_cwd_first_stdout(repo.path, "add", "-f", "--", *files)
    run_git_cwd_first_stdout(repo.path, "commit", "-q", "--allow-empty",
                             "-m", "fixture")


def command_exits(record: RunRecord, label: str) -> list[int]:
    """The exit codes of the commands whose label contains `label`."""
    return [c["rc"] for c in record.commands if label in str(c.get("label"))]


def assert_done(name: str, record: RunRecord) -> None:
    """The run is `done`, with its one item read `met` on the shipped tree."""
    assert record.outcome == "done", (name, record.report["outcome_reasons"])
    assert record.items == {"item:0": "met"}, name
    assert record.transitions("item:0")[-1][1] == "met", name
    assert record.report["items"]["item:0"]["met_read_on_shipped_tree"], name


def run_pair(leerie, monkeypatch, tmp_path: Path, make, language: str,
             flags: Mapping[str, bool]) -> dict[str, RunRecord]:
    """Run `make(repo, flag)` for each `name -> flag` side by side, and check
    that every run was fully scripted and closed each round it opened."""
    # One continuation is enough to show a blocked subtask is re-driven and
    # still not settled complete; each more costs a whole round. The same
    # holds for the delivery re-drive.
    for cap in ("subtask_continuations", "subtask_redrive_rounds"):
        monkeypatch.setitem(leerie.DEFAULT_CAPS, cap, 1)
    runs = {}
    for name, flag in flags.items():
        (tmp_path / name).mkdir()
        repo = build_repo(tmp_path / name / "repo", language)
        runs[name] = make(repo, flag)
    records = run_together(leerie, tmp_path, runs)
    for name, record in records.items():
        assert record.unanswered == [], name
        events = [e["event"] for e in record.rounds]
        assert events.count("begin") == events.count("end") > 0, name
    return records
