"""Discovery reruns only what the run saw fail (DESIGN §9 *Discovery reruns
what the run saw fail*; #606).

Five barnacle runs (0.113.39–0.113.45) ran 16 discovery passes of 20–30 min
each and failed no ID: discovery reran the import-coupled tests of every
final-side measurement whether or not any failure called for it. A coupled
file is now rerun only when it holds a suspect — an ID a measurement of a run
tree failed, the base did not, and no B* verdict settled — and with none,
discovery runs nothing at all. These drive the real
`_confirm_final_test_failures` and `_ratchet_exec_in` over a fake runner."""
from __future__ import annotations

import asyncio

import pytest


# 0.1 s apart so the shortest-first ranking never favours the suspect's file
# by accident: it is the 150th shortest of 301.
_FILES = [f"src/t{i:03d}.test.ts" for i in range(301)]
_FLAKY_FILE = "src/t150.test.ts"
_FLAKY = f"{_FLAKY_FILE} :: renders the thing"
_BROKEN_FILE = "src/t007.test.ts"
_BROKEN = f"{_BROKEN_FILE} :: breaks for real"
_MEASURED = [{"files": 1, "wall_sec": 8.0, "reported_sec": 3.0},
             {"files": 2, "wall_sec": 11.0, "reported_sec": 6.0}]


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    """301 test files directly importing one changed module, durations and
    rerun cost already measured. The fake runner fails nothing and records
    each call's label and files."""
    staging = tmp_path / "staging"
    for f in _FILES:
        (staging / f).parent.mkdir(parents=True, exist_ok=True)
        (staging / f).write_text("")
    calls: list[dict] = []

    async def capture(tree, cmd, st, caps, *, label, log_path, timeout,
                      serial=False, files=None, **_k):
        calls.append({"label": label, "files": list(files or [])})
        return {"ids": [], "files": {}, "kind": "jest-json",
                "messages": {}, "durations": {}, "wall_sec": 1.0}

    async def head(_s):
        return "h"

    async def changed(_s, _b):
        return ["src/flow-runner.ts"]

    async def gate(_caps, **_k):
        return {"waited_sec": 0.0, "timed_out": False, "psi": 0.0,
                "readable": True}

    async def no_retry(*_a, **_k):
        return None

    async def tree_sha(_s):
        return None
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_changed_files", changed)
    monkeypatch.setattr(leerie, "_confirm_gate", gate)
    monkeypatch.setattr(leerie, "_retry_failed_baseline", no_retry)
    monkeypatch.setattr(leerie, "_worktree_tree_sha", tree_sha)
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: "x")
    monkeypatch.setattr(leerie, "resolve_test_file_globs", lambda _r: [])
    monkeypatch.setattr(
        leerie, "_coupled_test_files",
        lambda *a, **k: {f: ["src/flow-runner.ts"] for f in _FILES})
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"baseline_failing_ids": [],
               "conformance": {"_baseline": {"sha": "base"}},
               "test_file_durations": {f: 3.0 + i * 0.1
                                       for i, f in enumerate(_FILES)},
               "test_run_overhead": list(_MEASURED)}
    st.repo_root = tmp_path
    return {"st": st, "staging": staging, "calls": calls}


def _repeats(calls: list[dict]) -> list[dict]:
    return [c for c in calls if "-repeat" in c["label"]
            or "-calibrate" in c["label"]]


def _final(leerie, run, failing: list[str], files: dict[str, str], *,
           tree: str, shipping: bool = True) -> dict:
    post = {"tests": {"ran": True, "measured": True,
                      "passed": not failing, "command": "x",
                      "failing_ids": list(failing),
                      "failing_id_files": dict(files)}}
    return asyncio.run(leerie._confirm_final_test_failures(
        run["st"], dict(leerie.DEFAULT_CAPS), str(run["staging"]), post,
        log_path=run["st"].run_dir / "t.log", label="final-r0",
        tree_sha=tree, shipping=shipping))


def test_a_clean_tree_with_no_failure_seen_reruns_nothing(leerie, run):
    """The #606 shape: the final run failed nothing and the run never saw a
    failure. On the tree that ships, where a partial discovery is accepted,
    discovery used to rerun the 28 shortest of 301 coupled files 20 times;
    now nothing runs, not even a calibration."""
    v = _final(leerie, run, [], {}, tree="t1")
    assert run["calls"] == []
    assert v["new"] == []
    assert v["discovery"]["skipped"] == "no failure needs a verdict"
    assert v["discovery"]["repeats_run"] == 0
    assert v["discovery"]["files"] == []
    # The coupling is still recorded, for the typing.
    assert len(v["discovery"]["coupled"]) == 301


def test_a_failure_seen_earlier_reruns_its_own_file_only(leerie, run):
    """An ID an earlier measurement failed and no verdict settled: the
    clean final tree's discovery reruns exactly that ID's file, all 20
    times — not the shortest files the budget would hold."""
    run["st"].data["observed_failures"] = {_FLAKY: _FLAKY_FILE}
    v = _final(leerie, run, [], {}, tree="t1")
    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    assert v["discovery"]["files"] == [_FLAKY_FILE]
    assert v["discovery"]["repeats_run"] == reps
    repeats = [c for c in run["calls"] if "-repeat" in c["label"]]
    assert [c["files"] for c in repeats] == [[_FLAKY_FILE]] * reps


def test_what_a_verdict_settled_is_no_suspect_and_the_rest_is_recorded(
        leerie, run, monkeypatch):
    """The final run fails two IDs: B* confirms one new, the other passes
    its reruns (resource_affected). Only the unsettled one is recorded as
    seen, and a later clean tree's discovery reruns its file — never the
    file of the failure B* already confirmed new, nor the base's."""
    async def confirm(st, caps, *, candidates, **_k):
        return {"candidates": list(candidates),
                "new": [c for c in candidates if c == _BROKEN],
                "pre_existing": [],
                "resource_affected": [c for c in candidates if c != _BROKEN],
                "no_verdict": [], "pairs_run": 3, "pairs_required": 3}
    monkeypatch.setattr(leerie, "_confirm_against_base", confirm)
    v = _final(leerie, run, [_BROKEN, _FLAKY],
               {_BROKEN: _BROKEN_FILE, _FLAKY: _FLAKY_FILE}, tree="t1",
               shipping=False)
    assert v["new"] == [_BROKEN]
    # Rejected off the tree that ships: not repeated.
    assert _repeats(run["calls"]) == []
    assert run["st"].data["observed_failures"] == {_FLAKY: _FLAKY_FILE}

    v2 = _final(leerie, run, [], {}, tree="t2")
    assert v2["discovery"]["files"] == [_FLAKY_FILE]
    assert {f for c in _repeats(run["calls"]) for f in c["files"]} \
        == {_FLAKY_FILE}


def test_a_failure_the_base_shares_is_no_suspect(leerie, run):
    run["st"].data["observed_failures"] = {_FLAKY: _FLAKY_FILE}
    run["st"].data["baseline_failing_ids"] = [_FLAKY]
    v = _final(leerie, run, [], {}, tree="t1")
    assert run["calls"] == []
    assert v["discovery"]["skipped"] == "no failure needs a verdict"


def test_a_ratchet_round_with_no_failure_seen_reruns_nothing(
        leerie, run, monkeypatch):
    """The re-drive's ratchet (`_ratchet_exec_in`): a round whose tests fail
    nothing new and no earlier failure unsettled — no discovery rerun."""
    async def new_failures(*_a, **_k):
        return {"new": [], "pre_existing": [], "no_verdict": [],
                "resource_affected": [], "budget_short_unsettled": [],
                "unmeasured": False, "files": {}, "verdict": None}
    monkeypatch.setattr(leerie, "_redrive_new_failures", new_failures)
    out = asyncio.run(leerie._ratchet_exec_in(
        run["st"], dict(leerie.DEFAULT_CAPS), run["staging"], "base",
        {"ids": [], "files": {}}, {"ids": [], "files": {}, "command": "x"},
        label="redrive-r1g0", log_path=run["st"].run_dir / "t.log"))
    assert run["calls"] == []
    assert out["discovery"]["skipped"] == "no failure needs a verdict"


def test_a_ratchet_round_reruns_and_records_an_unsettled_failure(
        leerie, run, monkeypatch):
    """A round whose tests fail one ID B* leaves resource_affected: its file
    is the one discovery reruns. Every repeat passing answers it (#926): it
    is not recorded for later trees, and what answered it is."""
    async def new_failures(*_a, **_k):
        return {"new": [], "pre_existing": [], "no_verdict": [],
                "resource_affected": [_FLAKY], "budget_short_unsettled": [],
                "unmeasured": False, "files": {}, "verdict": None}
    monkeypatch.setattr(leerie, "_redrive_new_failures", new_failures)
    out = asyncio.run(leerie._ratchet_exec_in(
        run["st"], dict(leerie.DEFAULT_CAPS), run["staging"], "base",
        {"ids": [], "files": {}},
        {"ids": [_FLAKY], "files": {_FLAKY: _FLAKY_FILE}, "command": "x"},
        label="redrive-r1g0", log_path=run["st"].run_dir / "t.log"))
    assert out["discovery"]["files"] == [_FLAKY_FILE]
    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    assert out["discovery"]["repeats_run"] == reps
    assert out["discovery"]["answered"] == [_FLAKY]
    assert run["st"].data.get("observed_failures", {}) == {}
    assert run["st"].data["answered_suspects"] == {_FLAKY: {
        "file": _FLAKY_FILE, "commit": "h", "label": "redrive-r1g0-discovery",
        "repeats_run": reps}}


def test_suspects_drop_the_base_the_settled_and_the_fileless(leerie,
                                                             tmp_path):
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"observed_failures": {"a": "fa", "b": "fb", "c": None}}
    got = leerie._discovery_suspects(
        st, {"d": "fd", "e": None}, base_ids=["b"], settled={"d"})
    assert got == {"a": "fa"}
    leerie._record_observed_failures(st, {"a": None, "f": "ff"})
    # A known file is never replaced by None.
    assert st.data["observed_failures"] == {"a": "fa", "b": "fb", "c": None,
                                            "f": "ff"}


def test_a_suspect_recorded_since_rediscovers_a_tree_already_diffed(
        leerie, run, monkeypatch):
    """Tree t1's diff ran with no suspect, so no discovery. A re-drive round
    on another tree then leaves an ID unsettled, and the run rolls back to
    t1: t1's diff is no longer settled, and the real shipping refresh runs
    its discovery for the new suspect — once."""
    first = _final(leerie, run, [], {}, tree="t1")
    assert first["discovery"]["skipped"] == "no failure needs a verdict"
    assert first["discovery_evidence"] == []
    leerie._record_observed_failures(run["st"], {_FLAKY: _FLAKY_FILE})

    async def tree_sha(_st, _s):
        return "t1"

    async def measure(*_a, **_k):
        return {"tests": {"ran": True, "measured": True, "passed": True,
                          "command": "x", "failing_ids": [],
                          "failing_id_files": {}}}
    monkeypatch.setattr(leerie, "_view_tree_sha", tree_sha)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    monkeypatch.setattr(leerie, "resolve_blt", lambda _r: {"test": "x"})

    def refresh() -> None:
        asyncio.run(leerie._refresh_test_id_diff(
            run["st"], dict(leerie.DEFAULT_CAPS), run["staging"],
            log_path=run["st"].run_dir / "t.log",
            label="test-id-diff-final", log_prefix="p"))
    refresh()
    v = run["st"].data["test_id_diff"]
    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    assert v["discovery"]["files"] == [_FLAKY_FILE]
    assert v["discovery"]["repeats_run"] == reps
    # Every repeat passed: the suspect is answered (#926), so the verdict
    # leaves no evidence open.
    assert v["discovery"]["answered"] == [_FLAKY]
    assert v["discovery_evidence"] == []
    # Settled for that evidence: asking again runs nothing more.
    n = len(run["calls"])
    refresh()
    assert len(run["calls"]) == n


# --- A complete discovery answers a suspect (#926) --------------------------

def _resource_affected(monkeypatch, leerie) -> None:
    """B* confirms nothing new: every candidate passes its reruns."""
    async def confirm(st, caps, *, candidates, **_k):
        return {"candidates": list(candidates), "new": [],
                "pre_existing": [],
                "resource_affected": list(candidates),
                "no_verdict": [], "pairs_run": 3, "pairs_required": 3}
    monkeypatch.setattr(leerie, "_confirm_against_base", confirm)


def test_a_suspect_one_discovery_answered_is_never_rerun_on_another_tree(
        leerie, run, monkeypatch):
    """The #926 shape: a final measurement fails an ID once, B* leaves it
    resource_affected, and discovery reruns its file 20 times on that tree
    with no failure. Every later tree — a re-drive round, a rollback, the
    tree that ships — reran the file 20 more times for the same run-wide
    suspect. Now the suspect is answered once and no later caller reruns
    anything for it."""
    _resource_affected(monkeypatch, leerie)
    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    v = _final(leerie, run, [_FLAKY], {_FLAKY: _FLAKY_FILE}, tree="t1")
    assert v["discovery"]["files"] == [_FLAKY_FILE]
    assert v["discovery"]["repeats_run"] == reps
    assert v["discovery"]["answered"] == [_FLAKY]
    # The measurement's own candidate is not recorded back once answered.
    assert run["st"].data.get("observed_failures", {}) == {}
    assert run["st"].data["answered_suspects"] == {_FLAKY: {
        "file": _FLAKY_FILE, "commit": "h", "label": "final-r0",
        "repeats_run": reps}}
    assert v["discovery_evidence"] == []
    n = len(run["calls"])

    async def new_failures(*_a, **_k):
        return {"new": [], "pre_existing": [], "no_verdict": [],
                "resource_affected": [], "budget_short_unsettled": [],
                "unmeasured": False, "files": {}, "verdict": None}
    monkeypatch.setattr(leerie, "_redrive_new_failures", new_failures)
    out = asyncio.run(leerie._ratchet_exec_in(
        run["st"], dict(leerie.DEFAULT_CAPS), run["staging"], "base",
        {"ids": [], "files": {}}, {"ids": [], "files": {}, "command": "x"},
        label="redrive-final", log_path=run["st"].run_dir / "t.log"))
    assert out["discovery"]["skipped"] == "no failure needs a verdict"
    for tree in ("t2", "t3"):
        v = _final(leerie, run, [], {}, tree=tree)
        assert v["discovery"]["skipped"] == "no failure needs a verdict"
    assert len(run["calls"]) == n


def test_an_answered_suspect_that_fails_again_is_a_suspect_again(
        leerie, run, monkeypatch):
    """An answer is a rate measured, not a pardon: a later measurement that
    sees the ID fail again makes it a suspect, and its file is rerun."""
    _resource_affected(monkeypatch, leerie)
    _final(leerie, run, [_FLAKY], {_FLAKY: _FLAKY_FILE}, tree="t1")
    assert run["st"].data.get("observed_failures", {}) == {}
    leerie._record_observed_failures(run["st"], {_FLAKY: _FLAKY_FILE})
    n = len(run["calls"])
    v = _final(leerie, run, [], {}, tree="t2")
    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    assert v["discovery"]["files"] == [_FLAKY_FILE]
    assert v["discovery"]["repeats_run"] == reps
    assert len([c for c in run["calls"][n:] if "-repeat" in c["label"]]) \
        == reps


def test_a_discovery_that_saw_the_id_fail_or_ran_short_answers_nothing(
        leerie, run, monkeypatch):
    """Only the full rate answers: a repeat that failed the ID keeps it a
    suspect, and so does a discovery cut short or deferred."""
    _resource_affected(monkeypatch, leerie)
    calls = run["calls"]

    async def flaky_once(tree, cmd, st, caps, *, label, log_path, timeout,
                         serial=False, files=None, **_k):
        calls.append({"label": label, "files": list(files or [])})
        ids = [_FLAKY] if label.endswith("-repeat3") else []
        return {"ids": ids, "files": {c: _FLAKY_FILE for c in ids},
                "kind": "jest-json", "messages": {c: "boom" for c in ids},
                "durations": {}, "wall_sec": 1.0}
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", flaky_once)
    run["st"].data["observed_failures"] = {_FLAKY: _FLAKY_FILE}
    v = _final(leerie, run, [], {}, tree="t1")
    assert v["discovery"]["fail_counts"] == {_FLAKY: 1}
    assert run["st"].data["observed_failures"] == {_FLAKY: _FLAKY_FILE}
    assert "answered_suspects" not in run["st"].data

    reps = leerie.DEFAULT_CAPS["confirm_intermittent_repeats"]
    short = {"files": [_FLAKY_FILE], "repeats_required": reps,
             "repeats_run": reps - 1, "budget_exhausted": True,
             "failed_ids": []}
    deferred = {"files": [], "repeats_required": 0, "repeats_run": 0,
                "deferred": True, "failed_ids": []}
    for out in (short, deferred):
        assert leerie._answer_suspects(
            run["st"], {_FLAKY: _FLAKY_FILE}, out, commit="h",
            label="x") == []
    assert run["st"].data["observed_failures"] == {_FLAKY: _FLAKY_FILE}


def test_a_kept_discovery_of_the_tree_answers_a_suspect_recorded_since(
        leerie, run, monkeypatch):
    """A tree already discovered clean is not discovered again (#854): a
    suspect recorded since in the same file reuses that kept result, and the
    reuse answers it too — no repeat runs for it, now or later."""
    async def tree_sha(_s):
        return "T"
    monkeypatch.setattr(leerie, "_worktree_tree_sha", tree_sha)
    other = f"{_FLAKY_FILE} :: renders the other thing"
    run["st"].data["observed_failures"] = {_FLAKY: _FLAKY_FILE}
    first = _final(leerie, run, [], {}, tree="t1")
    assert first["discovery"]["answered"] == [_FLAKY]
    assert "reused" not in first["discovery"]
    n = len(run["calls"])
    leerie._record_observed_failures(run["st"], {other: _FLAKY_FILE})
    again = _final(leerie, run, [], {}, tree="t1")
    assert again["discovery"]["reused"] is True
    assert again["discovery"]["answered"] == [other]
    assert len(run["calls"]) == n
    assert run["st"].data["observed_failures"] == {}
    assert set(run["st"].data["answered_suspects"]) == {_FLAKY, other}


def test_a_suspect_answered_since_reopens_no_verdict(leerie, tmp_path):
    """A stored verdict re-opens for a suspect recorded since, never for one
    answered since: that takes nothing from what its discovery measured,
    and re-opening it would rerun the files it still holds."""
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"observed_failures": {"a": "fa"}}
    stored = {"discovery_evidence": ["fa", "fb"]}
    assert leerie._discovery_evidence_changed(st, stored) is False
    st.data["observed_failures"] = {"a": "fa", "c": "fc"}
    assert leerie._discovery_evidence_changed(st, stored) is True
