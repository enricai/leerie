"""The round ledger (DESIGN §14 *The round ledger*; #716).

Every re-drive, repair and conformance round leaves one `begin` and one `end`
event in the run directory's `rounds.ndjson`, made where it opens and where
it settles, and appended by `State.save()` once its state is on disk; every
rollback leaves a `rollback` event with its typed causes. Before this, a
round's life was free text in the log, so whether a run converged could only
be reconstructed by hand.

The conformer tests drive the real `_run_conformance_phase` over a real git
worktree, stubbing only the conformer worker and the measurement (the
harness of tests/test_run_conformance_phase.py). The interrupted-round tests
use a real `State` on disk, saved and loaded as a resume loads it. The
command attribution test runs the real `_run_streaming` under the real
confinement shim."""
from __future__ import annotations

import ast
import asyncio
import json
import subprocess
import threading
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT
from tests.conftest import run_git_cwd_kw as git
from tests.model_time import HANG_SEC
from tests.test_confined_home import _st, _view
from tests.test_worker_confinement import _abi as _landlock_abi
from tests.test_worker_confinement import run  # noqa: F401  (fixture)
from tests.test_run_conformance_phase import (  # noqa: F401  (fixtures)
    _clean_result, _failing_axis, _restore_measure_axes,
    _restore_run_conformer, _run, _stub_measure_axes, _stub_run_conformer,
    env)


def _events(run_dir: Path, name: str = "rounds.ndjson") -> list[dict]:
    path = Path(run_dir) / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _saved(st) -> list[dict]:
    """The ledger after the caller's next save, which appends what the
    round's settle queued."""
    st.save()
    return _events(st.run_dir)


def _head(tree: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree,
                          capture_output=True, text=True).stdout.strip()


def _phase(env):
    c = env["leerie"]
    return asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(env["worktree"]), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))


# --- a conformer round, rolled back and kept ---------------------------------

def test_a_rolled_back_conformer_round_ends_rolled_back_with_its_cause(env):
    """The round a protected-path commit voids: its `begin`, the rollback
    with its typed cause, and an `end` that says `rolled_back` on the commit
    it started from — the work it ran is listed as discarded."""
    c = env["leerie"]

    def bad_commit(wt: Path):
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "x").write_text("bad\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: touched .claude"],
             cwd=wt)

    _stub_measure_axes(c, _failing_axis())
    _stub_run_conformer(c, [_clean_result()], commits={0: bad_commit})
    start = _head(env["worktree"])
    _phase(env)

    rid = "conformer t1 round 0"
    evs = [e for e in _saved(env["st"]) if e["round"] == rid]
    assert [e["event"] for e in evs] == ["begin", "rollback", "end"]
    begin, rollback, end = evs
    assert begin["start_sha"] == start
    assert begin["items"] == {"axis:build": "fail"}
    assert rollback["begin"] == end["begin"] == begin["seq"]
    assert rollback["causes"] == ["protected_path"]
    assert rollback["round_open"] is True and rollback["landed"] is True
    assert rollback["pre_sha"] == start and rollback["post_sha"] != start
    assert end["outcome"] == "rolled_back"
    assert end["causes"] == ["protected_path"]
    assert end["reason"].startswith("protected-path violation")
    assert (end["start_sha"], end["end_sha"]) == (start, start)
    assert end["run_id"] == env["st"].run_id
    # The state row carries the same typed cause, and nothing is left open.
    (row,) = env["st"].data["round_rollbacks"]
    assert row["causes"] == ["protected_path"]
    assert "open_rounds" not in env["st"].data


def test_a_kept_conformer_round_ends_kept_with_its_verdict_changes(env):
    """A round whose commit makes the failing axis pass: `kept`, ending on
    its own commit, with the axis's change from `fail` to `pass`."""
    c = env["leerie"]

    def good_commit(wt: Path):
        (wt / "src.py").write_text("def f():\n    return None\n")
        _run(["git", "add", "-A"], cwd=wt)
        _run(["git", "commit", "-q", "-m", "conformer: fix f"], cwd=wt)

    passing = {"build": {"ran": True, "measured": True, "passed": True,
                         "command": "make", "summary": "ok"}}
    _stub_measure_axes(c, [_failing_axis(), passing])
    _stub_run_conformer(c, [_clean_result()], commits={0: good_commit})
    start = _head(env["worktree"])
    _phase(env)
    end_head = _head(env["worktree"])
    assert end_head != start

    evs = _saved(env["st"])
    assert [(e["event"], e["round"]) for e in evs] == [
        ("begin", "conformer t1 round 0"), ("end", "conformer t1 round 0")]
    end = evs[-1]
    assert end["outcome"] == "kept" and end["causes"] == []
    assert (end["start_sha"], end["end_sha"]) == (start, end_head)
    assert end["changes"] == [
        {"item": "axis:build", "from": "fail", "to": "pass"}]
    assert "open_rounds" not in env["st"].data


def test_each_round_of_a_multi_round_loop_has_its_own_begin_and_end(env):
    """Two rounds that both leave the axis red: each opens and ends on its
    own, the second starting where the first ended."""
    c = env["leerie"]
    _stub_measure_axes(c, _failing_axis())
    env["caps"]["conformance_rounds"] = 2
    _stub_run_conformer(c, [_clean_result(), _clean_result()])
    _phase(env)
    evs = _saved(env["st"])
    assert [(e["event"], e["round"]) for e in evs] == [
        ("begin", "conformer t1 round 0"), ("end", "conformer t1 round 0"),
        ("begin", "conformer t1 round 1"), ("end", "conformer t1 round 1")]
    assert evs[1]["end_sha"] == evs[2]["start_sha"]
    assert [e["seq"] for e in evs] == [1, 2, 3, 4]
    assert (evs[1]["begin"], evs[3]["begin"]) == (1, 3)
    assert {e["outcome"] for e in evs if e["event"] == "end"} == {"kept"}


# --- interrupted rounds --------------------------------------------------------

def _state(leerie, root: Path, run_id: str = "r-ledger"):
    st = leerie.State(root, run_id)
    st.data = {"task": "x"}
    st.save()
    return st


def _reload(leerie, st):
    """A resume's view: the first owner gone, a new one loading the run's
    state from disk (its open charges handed back at load)."""
    root, run_id, run_dir = st.leerie_root, st.run_id, st.run_dir
    st.release_lock()
    st2 = leerie.State(root, run_id)
    assert st2.load()
    assert st2.run_dir == run_dir
    return st2


def test_a_round_a_pause_cut_off_ends_interrupted_paused_on_resume(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    charge = leerie._charge_round(st, [["redrive_rounds", "s1"]])
    leerie._open_round(st, "delivery re-drive", "r0g0", start_sha="abc",
                       items={"item:2": "fail"}, charges=[charge],
                       scope=False)
    leerie._mark_round_charges_paused(st, "rate_limit")
    st.save()
    st2 = _reload(leerie, st)
    # The load handed the paused draw back, on the round's record.
    assert st2.data["open_rounds"]["delivery re-drive r0g0"]["refund"] == [
        '["redrive_rounds","s1"]@1']
    leerie._close_interrupted_rounds(st2)
    begin, end = _events(st2.run_dir)
    assert end["begin"] == begin["seq"]
    assert begin["event"] == "begin" and begin["charge"] == [
        '["redrive_rounds","s1"]@1']
    assert end["event"] == "end" and end["round"] == "delivery re-drive r0g0"
    assert end["outcome"] == "interrupted"
    assert end["causes"] == ["interrupted"]
    assert end["reason"] == "paused: rate_limit"
    assert end["refund"] == ['["redrive_rounds","s1"]@1']
    assert end["start_sha"] == "abc"
    # Closed once, on disk: a second resume writes nothing more.
    st3 = _reload(leerie, st2)
    assert "open_rounds" not in st3.data
    leerie._close_interrupted_rounds(st3)
    assert len(_events(st3.run_dir)) == 2


def test_a_round_its_process_died_in_ends_interrupted_process_ended(
        leerie, tmp_path):
    """A subtask re-drive round opened through its write-ahead
    (`_mark_redrive_in_flight`) and never settled: the resume ends it
    `process_ended`, with the draw the load handed back."""
    st = _state(leerie, tmp_path / "root")
    n = leerie._consume_redrive(st, "s1")
    rid = leerie._mark_redrive_in_flight(st, "s1", "blocked", "def", n,
                                         "blocked")
    assert rid == "blocked re-drive s1 round 1"
    st2 = _reload(leerie, st)
    leerie._close_interrupted_rounds(st2)
    begin, end = _events(st2.run_dir)
    assert begin["items"] == {"subtask:s1": "blocked"}
    assert (end["outcome"], end["reason"]) == ("interrupted", "process_ended")
    assert end["refund"] == ['["redrive_rounds","s1"]@1']
    assert st2.data["redrive_rounds"]["s1"] == 0


def test_the_resume_closes_open_rounds_before_any_phase_runs():
    """`_run_phases`' resume closes the rounds the last process left open
    right after it validates the state it loaded, before anything that can
    open a round again (paired with the behaviour tests above)."""
    src = (REPO_ROOT / "orchestrator" / "leerie.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "_run_phases")
    calls = [n.func.id for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    lines = {name: min(n.lineno for n in ast.walk(fn)
                       if isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Name)
                       and n.func.id == name)
             for name in ("_validate_resume_state", "_close_interrupted_rounds",
                          "_select_active_oauth_token")}
    assert calls.count("_close_interrupted_rounds") == 1
    assert (lines["_validate_resume_state"] < lines["_close_interrupted_rounds"]
            < lines["_select_active_oauth_token"])


# --- a rollback of a round already settled -----------------------------------

def test_a_rollback_of_a_kept_round_is_its_own_event(leerie, tmp_path):
    """A kept round later undone (a flip found after the last round): the
    ledger records the rollback against that round id, not open."""
    st = _state(leerie, tmp_path / "root")
    leerie._open_round(st, "delivery re-drive", "r0g0", start_sha="a",
                       items={"item:0": "fail"}, scope=False)
    leerie._close_round(st, "delivery re-drive", "r0g0", end_sha="b",
                        items={"item:0": "pass"})
    leerie._record_round_rollback(
        st, "delivery re-drive", "r0g0", "regressed it",
        causes=["regressed_met_item"], pre_sha="a", post_sha="c")
    begin, end, rb = _events(st.run_dir)
    assert end["outcome"] == "kept"
    assert end["changes"] == [{"item": "item:0", "from": "fail", "to": "pass"}]
    assert rb["begin"] is None
    assert rb["event"] == "rollback" and rb["round"] == "delivery re-drive r0g0"
    assert rb["round_open"] is False
    assert (rb["causes"], rb["pre_sha"], rb["post_sha"]) == (
        ["regressed_met_item"], "a", "c")


def test_a_rollback_without_a_known_cause_is_refused(leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    for causes in ([], ["it felt wrong"]):
        with pytest.raises(ValueError):
            leerie._record_round_rollback(st, "conformer", "t1 round 0", "x",
                                          causes=causes, pre_sha="a")
    assert "round_rollbacks" not in st.data


def test_the_delivery_reasons_words_and_causes_come_from_one_builder(leerie):
    """Every condition is named in words and typed; a group meeting two
    conditions has both causes."""
    ge = {"zero_progress": True, "new_failures": ["t::a"],
          "committed_staged": ["s.test.ts"]}
    why = leerie._redrive_rollback_why(ge)
    assert leerie._redrive_rollback_reason(ge) == "; ".join(t for _c, t in why)
    assert leerie._redrive_rollback_causes(ge) == [
        "broke_existing_test", "evidence_leak", "no_progress"]
    assert all(c in leerie.ROLLBACK_CAUSES for c, _t in why)


# --- what a round ran ----------------------------------------------------------

def test_a_memo_hit_inside_a_round_is_listed_as_reused(leerie, tmp_path,
                                                       monkeypatch):
    """A measurement the memo served inside an open round is that round's,
    `reused`; the same measurement outside any round is no round's."""
    tree = tmp_path / "wt"
    tree.mkdir()
    git("init", "-q", cwd=tree)
    git("config", "user.email", "t@example.com", cwd=tree)
    git("config", "user.name", "t", cwd=tree)
    (tree / "a.txt").write_text("one\n")
    git("add", "-A", cwd=tree)
    git("commit", "-qm", "init", cwd=tree)

    async def fake(cmd, **kw):
        return 0, "ok"
    monkeypatch.setattr(leerie, "_run_streaming", fake)
    st = _state(leerie, tmp_path / "root")
    st.data["provision"] = {"recipe": []}

    async def go():
        await leerie._measure_axes(str(tree), {"tests": "pytest"}, st, {},
                                   log_path=None, verbosity="quiet")
        leerie._open_round(st, "conformer", "s round 0", start_sha="a")
        await leerie._measure_axes(str(tree), {"tests": "pytest"}, st, {},
                                   log_path=None, verbosity="quiet",
                                   label_prefix="s-post")
        leerie._close_round(st, "conformer", "s round 0", end_sha="a")
        await leerie._measure_axes(str(tree), {"tests": "pytest"}, st, {},
                                   log_path=None, verbosity="quiet")
    leerie._DEPS_INSTALLED.clear()
    try:
        asyncio.run(go())
    finally:
        leerie._DEPS_INSTALLED.clear()
    end = _saved(st)[-1]
    assert len(end["commands"]) == 1
    (cmd,) = end["commands"]
    assert (cmd["what"], cmd["label"], cmd["fate"]) == (
        "reused", "s-post-tests", "kept")
    assert cmd["passed"] is True and len(cmd["tree_sha"]) == 40


@pytest.mark.skipif(_landlock_abi() < 3,
                    reason="the host kernel has no Landlock ABI 3")
def test_a_command_run_inside_a_round_is_listed_with_its_exit(leerie, run,
                                                              tmp_path):
    """The real `_run_streaming`, under the real shim: a command run while a
    round is open is that round's (`ran`, with its exit code), and is
    `discarded` when the round is rolled back; one run after it closed is
    no round's."""
    view = _view(run)
    grants = leerie._measurement_grants(_st(run), view, leerie.MEASURE_KIND)
    st = _state(leerie, tmp_path / "root")

    async def go():
        leerie._open_round(st, "conformer", "s round 0", start_sha="a")
        await leerie._run_streaming(["bash", "-c", "exit 3"], grants=grants,
                                    cwd=str(view), timeout=60,
                                    verbosity="quiet", label="probe-red")
        leerie._record_round_rollback(st, "conformer", "s round 0", "x",
                                      causes=["unclean_tree"], pre_sha="a")
        leerie._close_round(st, "conformer", "s round 0", end_sha="a")
        await leerie._run_streaming(["true"], grants=grants, cwd=str(view),
                                    timeout=60, verbosity="quiet",
                                    label="after")
    asyncio.run(go())
    end = [e for e in _saved(st) if e["event"] == "end"][-1]
    assert end["outcome"] == "rolled_back"
    (cmd,) = end["commands"]
    assert (cmd["what"], cmd["label"], cmd["rc"], cmd["fate"]) == (
        "ran", "probe-red", 3, "discarded")
    assert cmd["seconds"] >= 0


# --- each event once, never ahead of the state --------------------------------

def test_an_event_already_appended_is_not_appended_again_by_a_resume(
        leerie, tmp_path):
    """A save appends the queued events after the state write and drops the
    queue only from the next save's state: a process that ends in between
    leaves them in both the stream and `state.json`. The next process's save
    appends none of them twice."""
    st = _state(leerie, tmp_path / "root")
    leerie._open_round(st, "conformer", "s round 0", start_sha="a",
                       scope=False)
    # The state on disk still queues the begin the save just appended.
    on_disk = json.loads(Path(st.path).read_text())
    assert [e["event"] for e in on_disk["round_events"]] == ["begin"]
    st2 = _reload(leerie, st)
    leerie._close_round(st2, "conformer", "s round 0", end_sha="b")
    evs = _saved(st2)
    assert [(e["event"], e["seq"]) for e in evs] == [("begin", 1), ("end", 2)]
    assert evs[1]["begin"] == 1


def test_an_event_the_append_never_reached_is_appended_by_the_next_save(
        leerie, tmp_path, monkeypatch):
    """A process that ends after the state write and before the append:
    the events are queued in the saved state, and the resumed run's next
    save appends them, once."""
    st = _state(leerie, tmp_path / "root")
    real = leerie._append_ndjson

    def dies(path, record):
        if Path(path).name == leerie.ROUNDS_STREAM:
            raise KeyboardInterrupt("killed between the two writes")
        return real(path, record)
    monkeypatch.setattr(leerie, "_append_ndjson", dies)
    with pytest.raises(KeyboardInterrupt):
        leerie._open_round(st, "conformer", "s round 0", start_sha="a",
                           scope=False)
    monkeypatch.setattr(leerie, "_append_ndjson", real)
    assert _events(st.run_dir) == []
    st2 = _reload(leerie, st)
    leerie._close_interrupted_rounds(st2)
    evs = _events(st2.run_dir)
    assert [(e["event"], e["seq"]) for e in evs] == [("begin", 1), ("end", 2)]
    assert evs[1]["outcome"] == "interrupted" and evs[1]["begin"] == 1


def test_a_stop_while_a_decided_round_ends_leaves_it_decided(
        leerie, tmp_path, monkeypatch):
    """The round's verdict is in before its end commit is read, off the loop:
    a sibling's failure cancels that read, and the marker still goes, so the
    resume does not undo a decided round (#707)."""
    st = _state(leerie, tmp_path / "root")
    n = leerie._consume_redrive(st, "s1")
    leerie._mark_redrive_in_flight(st, "s1", "blocked", "a", n, "blocked")
    st.data["subtask_status"] = {"s1": "complete"}
    reading, go = threading.Event(), threading.Event()

    def branch_sha(_st, _sid):
        reading.set()
        assert go.wait(HANG_SEC)
        return "b"
    monkeypatch.setattr(leerie, "_subtask_branch_sha", branch_sha)

    async def main() -> None:
        task = asyncio.ensure_future(leerie._end_redrive_in_flight(st, "s1"))
        assert await leerie._off_loop(reading.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(main())
    disk = json.loads(st.path.read_text())
    assert "redrive_in_flight" not in disk and "round_charges" not in disk
    assert [(e["event"], e.get("outcome"), e.get("end_sha"))
            for e in _events(st.run_dir)] == [
        ("begin", None, None), ("end", "kept", "")]


def test_a_round_run_again_under_its_label_is_a_new_attempt(leerie, tmp_path):
    """A round a crash cut off runs again under the same label (its counter
    handed back): two attempts, each `end` naming its own `begin`."""
    st = _state(leerie, tmp_path / "root")
    n = leerie._consume_redrive(st, "s1")
    leerie._mark_redrive_in_flight(st, "s1", "blocked", "a", n, "blocked")
    st2 = _reload(leerie, st)
    leerie._close_interrupted_rounds(st2)
    n2 = leerie._consume_redrive(st2, "s1")
    assert n2 == n
    leerie._mark_redrive_in_flight(st2, "s1", "blocked", "a", n2, "blocked")
    st2.data["subtask_status"] = {"s1": "complete"}
    leerie._clear_redrive_in_flight(st2, "s1", "b")
    evs = _saved(st2)
    rid = "blocked re-drive s1 round 1"
    assert [(e["event"], e["round"], e["seq"], e.get("begin")) for e in evs] == [
        ("begin", rid, 1, None), ("end", rid, 2, 1),
        ("begin", rid, 3, None), ("end", rid, 4, 3)]
    assert [e["outcome"] for e in evs if e["event"] == "end"] == [
        "interrupted", "kept"]
    assert evs[3]["changes"] == [
        {"item": "subtask:s1", "from": "blocked", "to": "complete"}]


# --- the verdict ledger names the round ---------------------------------------

def test_a_verdict_changed_in_a_round_names_the_round(leerie, tmp_path):
    """Items are keyed as the verdict ledger keys them, so a verdict event
    made while a round targets its item — open, or ending in that save —
    names the round and its attempt; an item no round targets names none."""
    st = _state(leerie, tmp_path / "root")
    st.data["delivery_gate"] = {"items": [
        {"item_index": 0, "verdict": "unmet"},
        {"item_index": 1, "verdict": "unmet"}]}
    st.save()
    leerie._open_round(st, "delivery re-drive", "r1g0", start_sha="a",
                       items={"item:0": "fail"}, scope=False)
    st.data["delivery_gate"]["items"][1]["verdict"] = "met"
    st.save()
    st.data["delivery_gate"]["items"][0]["verdict"] = "met"
    leerie._close_round(st, "delivery re-drive", "r1g0", end_sha="b",
                        items={"item:0": "pass"})
    st.save()
    begin = next(e for e in _events(st.run_dir) if e["event"] == "begin")
    verdicts = [(e["key"], e["verdict"], e["rounds"])
                for e in _events(st.run_dir, "verdicts.ndjson")
                if e["prev"] is not None]
    assert verdicts == [
        ("item:1", "met", []),
        ("item:0", "met", [{"round": "delivery re-drive r1g0",
                            "begin": begin["seq"]}])]


# --- a round a resume continues is the same attempt -------------------------
#
# The real acceptance gate, stopped and resumed by
# tests/test_acceptance_round_resume.py's harness; the resume's sweep is the
# call `_run_phases` makes after its load.

def _resumed_gate(leerie, tmp_path, monkeypatch, *, move_head: bool):
    from tests.test_acceptance_round_resume import (
        _count, _gate_r1, _run as _run_gate, _setup, _stop_and_reload,
        _worker)
    from tests.test_acceptance_gate import FIXED, _git as _agit
    st, staging, _start = _setup(leerie, tmp_path, monkeypatch)
    _worker(leerie, monkeypatch)
    _count(leerie, monkeypatch, "_evaluate_acceptance_sets", kill_once=True,
           only=_gate_r1)
    _stop_and_reload(leerie, st)
    if move_head:
        (staging / "calc.py").write_text(FIXED + "\n# moved\n")
        _agit(staging, "commit", "-qam", "conformer: moved past the record")
    leerie._close_interrupted_rounds(st)
    _run_gate(leerie, st)
    return [e for e in _saved(st)
            if e["round"] == "acceptance repair round 1"]


def test_a_round_a_resume_finishes_from_its_record_is_one_attempt(
        leerie, tmp_path, monkeypatch):
    """Stopped after its worker's result reached the record: the resume's
    sweep leaves the round open, the gate finishes it from the record, and
    the ledger holds one `begin` and one `end`, `kept`, naming it."""
    evs = _resumed_gate(leerie, tmp_path, monkeypatch, move_head=False)
    assert [e["event"] for e in evs] == ["begin", "end"]
    begin, end = evs
    assert end["begin"] == begin["seq"] and end["outcome"] == "kept"
    assert end["changes"] and all(c["to"] == "pass" for c in end["changes"])


def test_a_round_a_resume_redoes_ends_its_first_attempt_interrupted(
        leerie, tmp_path, monkeypatch):
    """Its record no longer matches staging, so the worker runs again: the
    first attempt ends `interrupted` before the second begins."""
    evs = _resumed_gate(leerie, tmp_path, monkeypatch, move_head=True)
    assert [(e["event"], e.get("outcome")) for e in evs] == [
        ("begin", None), ("end", "interrupted"), ("begin", None),
        ("end", "kept")]
    assert evs[1]["begin"] == evs[0]["seq"]
    assert evs[3]["begin"] == evs[2]["seq"] != evs[0]["seq"]
    assert evs[1]["reason"] == "process_ended"


# --- a rollback that keeps the round's own commit ----------------------------

def _three_commits(tree: Path) -> list[str]:
    tree.mkdir(parents=True)
    git("init", "-q", cwd=tree)
    git("config", "user.email", "t@example.com", cwd=tree)
    git("config", "user.name", "t", cwd=tree)
    shas = []
    for n in range(3):
        (tree / "f.txt").write_text(f"{n}\n")
        git("add", "-A", cwd=tree)
        git("commit", "-qm", f"c{n}", cwd=tree)
        shas.append(_head(tree))
    return shas


@pytest.mark.parametrize("to_own_commit", [True, False])
def test_a_rollback_to_a_commit_the_round_made_keeps_the_round(
        leerie, tmp_path, to_own_commit):
    """The real `_roll_back_round` on a real tree, a round open from the
    first commit. Back to the round's own commit (a resume taking back a
    verdict step cut off past a group's recorded commit), the work after it
    is discarded and the round goes on: its `end` says `kept`. Back to the
    round's start, the round is taken away: `rolled_back`."""
    start, own, past = _three_commits(tmp_path / "tree")
    st = _state(leerie, tmp_path / "root")
    leerie._open_round(st, "delivery re-drive", "r1g0", start_sha=start,
                       items={"item:0": "fail"}, scope=False)
    target = own if to_own_commit else start
    ok = asyncio.run(leerie._roll_back_round(
        st, tmp_path / "tree", target, worker="delivery re-drive",
        label="r1g0", reason="a step was cut off", causes=("interrupted",),
        where="test", branch=None))
    assert ok is True and _head(tmp_path / "tree") == target
    leerie._close_round(st, "delivery re-drive", "r1g0", end_sha=target,
                        items={"item:0": "pass"})
    begin, rb, end = _saved(st)
    assert (rb["event"], rb["begin"], rb["pre_sha"], rb["post_sha"]) == (
        "rollback", begin["seq"], target, past)
    assert rb["round_open"] is True
    assert rb["within_round"] is to_own_commit
    assert end["begin"] == begin["seq"]
    if to_own_commit:
        assert end["outcome"] == "kept"
    else:
        assert (end["outcome"], end["causes"]) == (
            "rolled_back", ["interrupted"])
