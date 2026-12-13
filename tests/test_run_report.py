"""Every run leaves one report, derived from its records (DESIGN §14; #717).

`run-report.json` is a pure function of the run directory — the verdict and
round ledgers, the command record, `calls.ndjson`, `run.json`, `state.json`
and the run branch's tree — written by the owner of the invocation's exit
(`_records_the_run_death`) and nowhere else. These drive the real `main()`
to each kind of exit with the streams made by their real writers
(`State.save()`, `_record_command`, `_capture_call`), and assert the
report's values; that deriving it again gives the same report; a real run
repository for "a `met` read on the tree that ships"; the round ledger's
outcomes; and the redundant-command rule."""
from __future__ import annotations

import ast
import contextlib
import json
import time
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_main_exception_arms import _run_main, repo  # noqa: F401


def _report(run_dir: Path) -> dict:
    return json.loads((run_dir / "run-report.json").read_text())


def _command(leerie, monkeypatch, run_dir, argv, *, tree, dirty=False,
             secs, start, reasons=(), purpose="measure", placed=None):
    """One record through the real `_record_command`, as a spawner writes
    it: `secs` long, started at `start`."""
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", Path(run_dir))
    facts = {"cwd": "/w", "tree": tree, "dirty": dirty, "install_key": None,
             "install_reused": None}
    if placed is not None:
        facts.update(placed=placed, replaced={}, removed=[])
    with contextlib.ExitStack() as stack:
        stack.enter_context(leerie._command_purpose(purpose))
        for r in reasons:
            stack.enter_context(leerie._command_purpose(reason=r))
        leerie._record_command(argv, label=None, facts=facts, start=start,
                               t0=time.monotonic() - secs, outcome="exited",
                               rc=0)


# --- the real exits ------------------------------------------------------------

def _seed(leerie, monkeypatch, then):
    """A stub `_orchestrate` that leaves what a real run has by the time it
    ends: verdicts (through `State.save()`), a command record and a worker
    call — then ends as `then` says."""
    async def stub(args, caps, run_dir, st, *a):
        st.data.update(
            task="a trivial task", run_layout=leerie.RUN_LAYOUT_VERSION,
            required_items=[{"item": "parse the flag"},
                            {"item": "report the error"}],
            delivery_gate={
                "final_sha": "c1", "final_tree": "t1",
                "items": [
                    {"item_index": 0, "verdict": "met", "by": [],
                     "judge": {"samples": 2}},
                    {"item_index": 1, "verdict": "unmet",
                     "by": ["falsifier"], "judge": {"samples": 2},
                     "falsifier": {"confirmed": True, "samples": []}}]},
            likely_already_satisfied=False,
            # The release that started the run, and every one that resumed it.
            leerie_version="0.1.0",
            leerie_versions=[{"version": "0.1.0"}, {"version": "0.1.0"},
                             {"version": "0.2.0"}])
        st.save()
        _command(leerie, monkeypatch, st.run_dir, ["make", "test"],
                 tree="t1", secs=2.0, start="2026-01-01T00:00:00Z")
        _command(leerie, monkeypatch, st.run_dir, ["make", "test"],
                 tree="t1", secs=3.0, start="2026-01-01T00:01:00Z")
        leerie._capture_call(st.run_dir, {
            "call_id": "c-1", "call_type": "delivery_judge",
            "input_tokens": 10, "output_tokens": 5, "latency_ms": 40,
            "success": True})
        then(st)
    return stub


def _common(report):
    assert report["streams"] == {"verdicts": 3, "rounds": "absent",
                                 "commands": 2, "calls": 1,
                                 "loop_stalls": "absent"}
    items = report["items"]
    assert (items["item:0"]["verdict"], items["item:0"]["checks"],
            items["item:0"]["commit"], items["item:0"]["tree"]) == (
        "met", ["judge"], "c1", "t1")
    assert (items["item:1"]["verdict"], items["item:1"]["by"]) == (
        "unmet", ["falsifier"])
    # No run repository in this run: no tree ships, so no answer.
    assert report["shipped_tree"] is None
    assert items["item:0"]["met_read_on_shipped_tree"] is None
    assert report["commands"]["redundant"]["count"] == 1
    assert report["commands"]["redundant"]["seconds"] == pytest.approx(
        3.0, abs=0.05)
    assert report["calls"]["delivery_judge"]["calls"] == 1
    assert report["no_work"]["task:classifier"]["verdict"] == "not_satisfied"


def test_a_die_leaves_a_report_that_says_failed(leerie, monkeypatch, repo):
    def die(st):
        leerie.die("synthetic failure")
    code, run_dir = _run_main(leerie, monkeypatch, repo, "report-die",
                              orchestrate_stub=_seed(leerie, monkeypatch,
                                                     die))
    assert code == 1
    report = _report(run_dir)
    _common(report)
    assert (report["status"], report["exit_code"]) == ("failed", 1)
    # Derived, never maintained: the same directory gives the same report.
    assert report == json.loads(json.dumps(
        leerie._derive_run_report(run_dir)))


def test_a_completed_run_reports_its_outcome(leerie, monkeypatch, repo):
    def done(st):
        st.data.update(outcome="done", outcome_reasons=[])
        st.save()
    code, run_dir = _run_main(leerie, monkeypatch, repo, "report-done",
                              orchestrate_stub=_seed(leerie, monkeypatch,
                                                     done))
    report = _report(run_dir)
    _common(report)
    assert report["outcome"] == "done"
    assert report["status"] != "failed"
    assert report["exit_code"] == 0
    assert report["leerie_versions"] == ["0.1.0", "0.2.0"]


def test_a_crash_and_a_pause_leave_a_report_too(leerie, monkeypatch, repo):
    def crash(st):
        raise RuntimeError("genuinely unexpected")
    monkeypatch.setattr(
        "sys.argv", ["leerie", "a trivial task", "--run-id", "report-crash"])
    monkeypatch.setattr(leerie, "_orchestrate",
                        _seed(leerie, monkeypatch, crash))
    with pytest.raises(RuntimeError):
        leerie.main()
    crashed = _report(repo / ".leerie" / "runs" / "report-crash")
    _common(crashed)
    assert crashed["status"] == "failed"

    def pause(st):
        raise leerie.ContextOverflow("Prompt is too long", from_worker=True)
    code, run_dir = _run_main(leerie, monkeypatch, repo, "report-pause",
                              orchestrate_stub=_seed(leerie, monkeypatch,
                                                     pause))
    assert code == leerie.EXIT_LOCKED
    paused = _report(run_dir)
    _common(paused)
    assert (paused["status"], paused["exit_code"]) == (
        "in-progress", leerie.EXIT_LOCKED)


# --- the tree that ships ---------------------------------------------------------

def _run_with_repo(leerie, tmp_path):
    """A run directory with a real run repository (`state.run_repo`) whose
    run branch is at commit `ship`, and an older commit `old`."""
    run_id = "report-ship"
    run_dir = tmp_path / "state" / "runs" / run_id
    run_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    run_git_out(work, "init", "-q", "-b", "main")
    ident = ["-c", "user.email=t@t", "-c", "user.name=t"]
    (work / "f").write_text("old\n")
    run_git_out(work, "add", "f")
    run_git_out(work, *ident, "commit", "-q", "-m", "old")
    old = run_git_out(work, "rev-parse", "HEAD")
    (work / "f").write_text("ship\n")
    run_git_out(work, *ident, "commit", "-q", "-am", "ship")
    ship = run_git_out(work, "rev-parse", "HEAD")
    repo_dir = run_dir / "repo.myrepo"
    run_git_out(work, "clone", "-q", "--bare", str(work), str(repo_dir))
    run_git_out(tmp_path, "--git-dir", str(repo_dir), "update-ref",
                f"refs/heads/{leerie._compute_run_branch(run_id)}", ship)
    tree = {c: run_git_out(work, "rev-parse", f"{c}^{{tree}}")
            for c in (old, ship)}
    return run_dir, old, ship, tree


def _verdicts(run_dir: Path, events: list[dict]) -> None:
    with (run_dir / "verdicts.ndjson").open("w") as f:
        for n, ev in enumerate(events, start=1):
            f.write(json.dumps({"seq": n, "stage": None, "by": [],
                                "evidence": {}, "reason": "", **ev}) + "\n")


def test_a_met_is_read_on_the_tree_that_ships_or_not(leerie, tmp_path):
    run_dir, old, ship, tree = _run_with_repo(leerie, tmp_path)
    (run_dir / "state.json").write_text(json.dumps(
        {"run_repo": "repo.myrepo"}))
    _verdicts(run_dir, [
        # Read on the old tree only.
        {"key": "item:0", "kind": "item", "id": 0, "verdict": "met",
         "checks": ["judge"], "commit": old, "tree": tree[old]},
        # Its final verdict on the old tree, but a detection pass read it
        # on the tree that ships — named by commit alone.
        {"key": "item:1", "kind": "item", "id": 1, "verdict": "met",
         "checks": ["judge"], "commit": old, "tree": tree[old]},
        {"key": "item:1:after", "kind": "item", "id": 1, "stage": "after",
         "verdict": "met", "checks": ["judge"], "commit": ship,
         "tree": None},
        # A ratchet's take-back reads nothing.
        {"key": "item:2", "kind": "item", "id": 2, "verdict": "met",
         "checks": ["judge"], "commit": old, "tree": tree[old]},
        {"key": "item:2:after", "kind": "item", "id": 2, "stage": "after",
         "verdict": "unknown", "checks": ["delivery_ratchet"],
         "commit": ship, "tree": tree[ship]},
    ])
    report = leerie._derive_run_report(run_dir)
    assert report["shipped_tree"] == tree[ship]
    got = {k: v["met_read_on_shipped_tree"]
           for k, v in report["items"].items()}
    assert got == {"item:0": False, "item:1": True, "item:2": False}
    assert report["items"]["item:1"]["events"] == 1


def test_the_repository_is_the_one_the_state_names(leerie, tmp_path,
                                                    monkeypatch):
    """Never this process's alias: a report of another run is of its
    repository."""
    run_dir, old, ship, tree = _run_with_repo(leerie, tmp_path)
    monkeypatch.setattr(leerie, "_repo_alias", lambda: "elsewhere")
    (run_dir / "state.json").write_text(json.dumps(
        {"run_repo": "repo.myrepo"}))
    assert leerie._derive_run_report(run_dir)["shipped_tree"] == tree[ship]


# --- rounds --------------------------------------------------------------------

def test_rounds_from_the_round_ledger(leerie, tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    evs = [
        {"seq": 1, "event": "begin", "round": "conformer t1 round 0",
         "kind": "conformer", "items": {"item:0": "unmet"}},
        {"seq": 2, "event": "end", "round": "conformer t1 round 0",
         "begin": 1, "outcome": "kept", "causes": [], "reason": None},
        {"seq": 3, "event": "begin", "round": "delivery re-drive r0g0",
         "kind": "delivery re-drive",
         "items": {"item:0": "unmet", "item:1": "unmet"}},
        {"seq": 4, "event": "rollback", "round": "delivery re-drive r0g0",
         "begin": 3, "round_open": True, "causes": ["broke_existing_test"],
         "reason": "broke a pinned case"},
        {"seq": 5, "event": "end", "round": "delivery re-drive r0g0",
         "begin": 3, "outcome": "rolled_back",
         "causes": ["broke_existing_test"], "reason": "broke a pinned case"},
        {"seq": 6, "event": "begin", "round": "delivery re-drive r1g0",
         "kind": "delivery re-drive", "items": {"item:1": "unmet"}},
        {"seq": 7, "event": "end", "round": "delivery re-drive r1g0",
         "begin": 6, "outcome": "kept", "causes": [], "reason": None},
        {"seq": 8, "event": "rollback", "round": "delivery re-drive r1g0",
         "begin": None, "round_open": False,
         "causes": ["regressed_met_item"], "reason": "regressed item 0"},
        {"seq": 9, "event": "begin", "round": "conformer t1 round 1",
         "kind": "conformer", "items": {"item:0": "met"}},
        {"seq": 10, "event": "end", "round": "conformer t1 round 1",
         "begin": 9, "outcome": "interrupted", "causes": ["interrupted"],
         "reason": "process_ended"},
        {"seq": 11, "event": "begin", "round": "conformer t1 round 2",
         "kind": "conformer", "items": {"item:0": "met"}},
    ]
    (run_dir / "rounds.ndjson").write_text(
        "".join(json.dumps(e) + "\n" for e in evs))
    rounds = leerie._derive_run_report(run_dir)["rounds"]
    assert rounds["source"] == "rounds.ndjson"
    assert rounds["per_item"] == {"item:0": 4, "item:1": 2}
    assert rounds["by_outcome"] == {
        "interrupted": 1, "kept": 1, "kept_then_rolled_back": 1, "open": 1,
        "rolled_back": 1}
    assert [(r["begin"], r["outcome"], r["causes"])
            for r in rounds["not_kept"]] == [
        (3, "rolled_back", ["broke_existing_test"]),
        (6, "kept_then_rolled_back", ["regressed_met_item"]),
        (9, "interrupted", ["interrupted"]),
        (11, "open", [])]


def test_with_no_round_ledger_rounds_come_from_the_verdicts(leerie,
                                                             tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    _verdicts(run_dir, [
        {"key": "item:0", "kind": "item", "id": 0, "verdict": "unmet",
         "checks": ["judge"], "commit": "a", "tree": "t",
         "round": {"round": 0, "group": 0}},
        {"key": "item:0", "kind": "item", "id": 0, "verdict": "met",
         "checks": ["redrive_recheck"], "commit": "b", "tree": "u",
         "round": {"round": 1, "group": 0}},
        {"key": "item:1", "kind": "item", "id": 1, "verdict": "unmet",
         "checks": ["judge"], "commit": "a", "tree": "t", "round": None},
    ])
    report = leerie._derive_run_report(run_dir)
    assert report["streams"]["rounds"] == "absent"
    assert report["rounds"] == {"source": "verdicts.ndjson",
                                "per_item": {"item:0": 2},
                                "by_outcome": None, "not_kept": None}
    assert report["items"]["item:0"]["events"] == 2


# --- commands ------------------------------------------------------------------

def test_redundant_time_is_the_same_command_on_the_same_clean_tree(
        leerie, tmp_path, monkeypatch):
    run_dir = tmp_path / "r"
    run_dir.mkdir()

    def cmd(argv, tree, secs, start, **kw):
        _command(leerie, monkeypatch, run_dir, argv, tree=tree, secs=secs,
                 start=f"2026-01-01T00:00:{start:02d}Z", **kw)
    cmd(["make", "test"], "T", 4.0, 1)
    cmd(["make", "test"], "T", 5.0, 2, reasons=["confirm"])   # asked
    cmd(["make", "test"], "T", 6.0, 3, purpose="ci_parity")   # unasked
    cmd(["make", "test"], "T", 7.0, 4, dirty=True)   # not that tree
    cmd(["make", "test"], "U", 8.0, 5)                # another tree
    cmd(["make", "lint"], "T", 1.0, 6)                # another command
    cmd(["run", "x"], "T", 2.0, 7, purpose="held_out", placed={"a": "h1"})
    cmd(["run", "x"], "T", 2.5, 8, purpose="held_out", placed={"a": "h2"})
    cmd(["run", "x"], "T", 3.0, 9, purpose="held_out", placed={"a": "h1"})
    c = leerie._derive_run_report(run_dir)["commands"]
    approx = lambda v: pytest.approx(v, abs=0.05)  # noqa: E731
    assert c["count"] == 9
    assert c["by_purpose"]["measure"]["count"] == 5
    assert c["by_purpose"]["held_out"]["seconds"] == approx(7.5)
    red = c["redundant"]
    assert red["count"] == 3
    assert red["seconds"] == approx(5.0 + 6.0 + 3.0)
    assert (red["asked"]["count"], red["asked"]["seconds"]) == (
        1, approx(5.0))
    assert (red["unasked"]["count"], red["unasked"]["seconds"]) == (
        2, approx(9.0))
    assert [(r["argv"], r["runs"], r["purposes"]) for r in red["commands"]] \
        == [(["make", "test"], 3, ["ci_parity", "measure"]),
            (["run", "x"], 2, ["held_out"])]


# --- no-work decisions ---------------------------------------------------------

def test_a_subtask_dropped_before_it_ran_is_a_no_work_decision(leerie,
                                                                tmp_path):
    """Mode 3's decisions are subtask drops as much as the run-level ones:
    a drop's reason and evidence reach the report; a subtask that only
    ran (or that only the operator accepted) is no no-work decision."""
    st = leerie.State(tmp_path / "state", "report-nowork")
    try:
        st.data = {
            "subtask_status": {"fix-003": "done", "fix-004": "blocked"},
            "dropped_subtasks": {"fix-002": {
                "reason": "already_satisfied",
                "evidence": "the flag already parses"}},
            "accepted_blocked": {"fix-004": {"at": "t"}},
            "likely_already_satisfied": False,
        }
        st.save()
        no_work = leerie._derive_run_report(st.run_dir)["no_work"]
    finally:
        st.release_lock()
    assert sorted(no_work) == ["subtask:fix-002", "task:classifier"]
    drop = no_work["subtask:fix-002"]
    assert (drop["verdict"], drop["checks"], drop["evidence"]) == (
        "dropped", ["already_satisfied"],
        {"evidence": "the flag already parses"})


# --- absent streams and the rule over the source --------------------------------

def test_an_absent_stream_is_absent_not_zero(leerie, tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    report = leerie._derive_run_report(run_dir)
    assert report["streams"] == {"verdicts": "absent", "rounds": "absent",
                                 "commands": "absent", "calls": "absent",
                                 "loop_stalls": "absent"}
    assert report["loop_stalls"] == "absent"
    assert (report["commands"], report["calls"]) == ("absent", "absent")
    assert (report["status"], report["exit_code"], report["items"]) == (
        "in-progress", None, {})


def test_one_writer_called_only_where_the_invocation_ends(leerie):
    module = ast.parse(Path(leerie.__file__).read_text())
    defs = {n.name: n for n in module.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def callers(name):
        return sorted(n for n, d in defs.items()
                      if any(isinstance(c, ast.Call)
                             and getattr(c.func, "id", None) == name
                             for c in ast.walk(d)))

    def namers(name):
        return sorted(n for n, d in defs.items()
                      if any(isinstance(x, ast.Name) and x.id == name
                             for x in ast.walk(d)))
    assert namers("RUN_REPORT_NAME") == ["_record_run_report",
                                         "_write_run_report"]
    assert callers("_write_run_report") == ["_record_run_report"]
    assert callers("_record_run_report") == ["_records_the_run_death"]
    assert callers("_derive_run_report") == ["_write_run_report"]
