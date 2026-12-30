"""A gating check's measurement on a commit is kept in the one record of the
commit's tree (`ci_parity.measured`), whichever path measured it, and every
reader takes its verdict from there; a check kept green is not run again for
its own verdict (DESIGN §8 *One record per check and tree*; #828).

Measured on 0.113.139: required items "`<typecheck>` passes" and
"`<build>` passes" ran their commands, each a gating merge check's argv, on
the shipped commit; the final CI pass then made a fresh checkout of the same
commit, installed it and ran both again (about 10.5 min of measurement and
1 min of install), because the item's run was kept only in the item's memo
and the final pass read a commit's record only when it held every gating
check green.
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_out, run_repo_copy_of
from tests.test_requirement_coverage import _repo, _state

IDS = ("lint", "typecheck", "build")



def _quoting(command: str) -> dict:
    """A required item whose whole content quotes `command` succeeding."""
    return {"item": f"`{command}` succeeds",
            "passing_command": [{"command": command}]}

def _world(leerie, tmp_path, monkeypatch, *, red=(), checks=None):
    repo, head = _repo(tmp_path)
    st = _state(leerie, tmp_path)
    st.data["ci_parity"] = {
        "base_sha": head,
        "checks": checks or [{"id": i, "selected": True, "gate": "plain",
                              "argv": ["ci", i]} for i in IDS]}
    st.save()
    run_repo_copy_of(leerie, st, repo)
    # The record is the commit's tree's (DESIGN §8 *One record per check
    # and tree*).
    w = {"st": st, "head": head, "runs": [], "trees": [], "released": [],
         "red": set(red),
         "tree": run_git_out(repo, "rev-parse", f"{head}^{{tree}}")}

    async def contained(argv, **kw):
        w["runs"].append(list(argv))
        kw["log_path"].parent.mkdir(parents=True, exist_ok=True)
        kw["log_path"].write_text("")
        return {"rc": 1 if argv[-1] in w["red"] else 0, "timed_out": False,
                "tail": ""}

    async def worktree(st_, name, sha):
        # A held tree of the run's measurement pool (#1107); `name` is the
        # caller's use, recorded as the tree's name was.
        assert sha == head
        w["trees"].append(name)
        return {"path": repo, "use": name}

    async def prepare(*a, **k):
        return 0.5

    async def head_sha(_staging):
        return head

    async def touched(*a):
        return []

    async def confirm(st_, caps, base_sha, tree, recs, **kw):
        # A red here is confirmed new: B* itself is not this test's subject.
        return {"new": [r["id"] for r in recs]}
    monkeypatch.setattr(leerie, "_run_contained", contained)
    monkeypatch.setattr(leerie, "_ci_worktree", worktree)
    monkeypatch.setattr(leerie, "_release_measurement_tree",
                        lambda e: w["released"].append(e["use"]))
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    monkeypatch.setattr(leerie, "_branch_head_sha", head_sha)
    monkeypatch.setattr(leerie, "_ci_touched", touched)
    monkeypatch.setattr(leerie, "_staging_path", lambda _d: repo)
    monkeypatch.setattr(leerie, "_ci_confirm_red", confirm)
    w["caps"] = dict(leerie.DEFAULT_CAPS)
    return w


def _item(leerie, w, command):
    took = len(w["trees"])
    w["released"].clear()
    v = asyncio.run(leerie._passing_command_verdict(
        w["st"], w["caps"], w["head"], _quoting(command)))
    # Every pool tree the item's run took is given back (#1107).
    assert w["released"] == w["trees"][took:]
    return v


def _final(leerie, w, tmp_path):
    w["runs"].clear()
    w["trees"].clear()
    w["released"].clear()
    unmet = asyncio.run(leerie._run_ci_parity_final(tmp_path, w["st"],
                                                    w["caps"]))
    # Every pool tree the final pass took is given back (#1107).
    assert w["released"] == w["trees"]
    return unmet, w["st"].data["ci_parity"]["final"]


def _record(leerie, w, cid, *, passed=True, by="repair r1g0"):
    leerie._ci_remember(w["st"], w["tree"], {cid: {
        "rc": 0 if passed else 1, "passed": passed, "dirty": False,
        "timed_out": False, "duration_sec": 1.0, "wall_sec": 1.0}}, by)


def test_an_items_run_of_a_checks_argv_is_that_checks_record(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    v = _item(leerie, w, "ci build")
    assert v["met"] is True and v["runs"][0]["source"] == "run"
    assert w["runs"] == [["ci", "build"]] and w["trees"] == ["item-commands"]
    got = w["st"].data["ci_parity"]["measured"][w["tree"]]["results"]
    assert set(got) == {"build"}
    assert got["build"]["rc"] == 0 and got["build"]["passed"] is True
    assert got["build"]["by"] == "item-commands"
    assert got["build"]["timed_out"] is False


def test_every_check_recorded_green_makes_no_checkout_and_runs_nothing(
        leerie, tmp_path, monkeypatch):
    # The issue's shape: two checks settled by required items, the third by
    # a kept round, all on the shipping commit.
    w = _world(leerie, tmp_path, monkeypatch)
    _record(leerie, w, "lint")
    assert _item(leerie, w, "ci typecheck")["met"] is True
    assert _item(leerie, w, "ci build")["met"] is True
    unmet, fin = _final(leerie, w, tmp_path)
    assert unmet == []
    assert w["runs"] == [] and w["trees"] == []
    assert fin["read"] == {"lint": "repair r1g0",
                           "typecheck": "item-commands",
                           "build": "item-commands"}
    assert {i: r["rc"] for i, r in fin["results"].items()} == {
        "lint": 0, "typecheck": 0, "build": 0}


def test_a_missing_first_check_runs_alone_and_the_rest_are_read(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    _item(leerie, w, "ci typecheck")
    _item(leerie, w, "ci build")
    unmet, fin = _final(leerie, w, tmp_path)
    assert unmet == []
    assert w["runs"] == [["ci", "lint"]] and w["trees"] == ["ci-final"]
    assert fin["read"] == {"typecheck": "item-commands",
                           "build": "item-commands"}
    got = w["st"].data["ci_parity"]["measured"][w["tree"]]["results"]
    assert {i: got[i]["by"] for i in IDS} == {
        "lint": "the final pass", "typecheck": "item-commands",
        "build": "item-commands"}


def test_a_missing_last_check_runs_after_every_check_recorded_before_it(
        leerie, tmp_path, monkeypatch):
    # `build` may read what `lint` and `typecheck` wrote: only recorded order
    # says so, so they run before it in its tree, recorded or not.
    w = _world(leerie, tmp_path, monkeypatch)
    _record(leerie, w, "lint")
    _item(leerie, w, "ci typecheck")
    unmet, fin = _final(leerie, w, tmp_path)
    assert unmet == []
    assert w["runs"] == [["ci", "lint"], ["ci", "typecheck"], ["ci", "build"]]
    assert fin["read"] == {}


def test_a_recorded_red_gate_is_measured_in_the_tree_b_star_reruns(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, red={"typecheck"})
    _record(leerie, w, "lint")
    assert _item(leerie, w, "ci typecheck")["met"] is False
    _record(leerie, w, "build")
    unmet, fin = _final(leerie, w, tmp_path)
    assert w["runs"] == [["ci", "lint"], ["ci", "typecheck"]]
    assert w["trees"] == ["ci-final"]
    assert fin["read"] == {"build": "repair r1g0"}
    assert [(u["id"], u["why"], u["rc"]) for u in unmet] == [
        ("typecheck", "red", 1)]


def test_a_gate_only_result_never_stands_for_a_checks_ratchet_half(
        leerie, tmp_path, monkeypatch):
    checks = [{"id": "lint", "selected": True, "gate": "plain",
               "ratchet": "diagnostic", "argv": ["ci", "lint"],
               "strict_argv": ["ci", "lint", "--strict"]}]
    w = _world(leerie, tmp_path, monkeypatch, checks=checks)
    assert _item(leerie, w, "ci lint")["met"] is True
    rec = checks[0]
    # The repair round's ratchet reference reads nothing from it...
    assert leerie._ci_remembered(w["st"], w["tree"], [rec]) is None
    # ...and the final pass measures the check whole.
    _unmet, fin = _final(leerie, w, tmp_path)
    assert w["runs"] == [["ci", "lint"], ["ci", "lint", "--strict"]]
    assert fin["read"] == {}
    got = w["st"].data["ci_parity"]["measured"][w["tree"]]["results"]["lint"]
    assert got["by"] == "the final pass" and got["diagnostics"] == {}


STRICT_GATE = {"id": "lint", "selected": True, "gate": "strict",
               "argv": ["ci", "lint"], "strict_argv": ["ci", "lint", "--strict"],
               "base": {"wall_sec": 999.0}}


def test_an_item_naming_either_form_of_a_check_settles_on_that_form(
        leerie, tmp_path, monkeypatch):
    # #1307: the baseline made the strict form the gate. The plain one, which
    # the check's CI job runs, is green here and the strict one red: an item
    # naming one never runs, keeps or reads the other.
    w = _world(leerie, tmp_path, monkeypatch, red={"--strict"},
               checks=[STRICT_GATE])
    plain, strict = "ci lint", "ci lint --strict"
    for met, command in ((True, plain), (False, strict)):
        v = _item(leerie, w, command)
        assert (v["met"], v["runs"][0]["source"]) == (met, "run")
    assert w["runs"] == [["ci", "lint"], ["ci", "lint", "--strict"]]
    w["runs"].clear()
    w["st"].data.pop("passing_command_runs")
    for met, command in ((False, strict), (True, plain)):
        v = _item(leerie, w, command)
        assert (v["met"], v["runs"][0]["source"]) == (met, "ci_parity")
    assert w["runs"] == []


def test_a_strict_gate_a_round_measured_is_read_by_the_final_pass(
        leerie, tmp_path, monkeypatch):
    # And its recorded cost is that measurement's, not the baseline's.
    w = _world(leerie, tmp_path, monkeypatch, checks=[STRICT_GATE])
    w["st"].data["ci_parity"]["prepare_sec"] = 7.0
    assert leerie._ci_recorded_sec(w["st"]) == 1006.0
    # The round's start, its reading kept by the round before (a start no
    # record holds is measured: DESIGN §8 *A kept repair never narrows what
    # a merge check examines*).
    real_tree = leerie._ci_tree

    async def tree_of(st, sha, where=None):
        return "f" * 40 if sha == "0" * 40 else await real_tree(st, sha, where)
    monkeypatch.setattr(leerie, "_ci_tree", tree_of)
    leerie._ci_remember(w["st"], "f" * 40, {leerie._ci_result_id(
            STRICT_GATE): {
        "rc": 0, "passed": True, "dirty": False, "timed_out": False,
        "duration_sec": 1.0}}, "repair r0")
    out = asyncio.run(leerie._ci_round_regressions(
        w["st"], w["caps"], tmp_path, "0" * 40, w["head"], label="r1"))
    assert out["broke"] == []
    assert w["runs"] == [["ci", "lint", "--strict"]]
    entry = w["st"].data["ci_parity"]["measured"][w["tree"]]
    [(key, got)] = entry["results"].items()
    assert (key != "lint", got["passed"], got["by"]) == (
        True, True, "repair r1")
    assert leerie._ci_recorded_sec(w["st"]) == got["wall_sec"] + 0.5
    unmet, fin = _final(leerie, w, tmp_path)
    assert (unmet, w["runs"]) == ([], [])
    assert fin["read"] == {"lint": "repair r1"}


def test_a_later_measurement_keeps_the_commits_other_results(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    _record(leerie, w, "lint", by="repair r1g0")
    _record(leerie, w, "build", by="repair r2g0")
    entry = w["st"].data["ci_parity"]["measured"][w["tree"]]
    assert {i: r["by"] for i, r in entry["results"].items()} == {
        "lint": "repair r1g0", "build": "repair r2g0"}
    assert entry["label"] == "repair r2g0"


def test_a_ratchets_recorded_no_measurement_is_read_never_run_again(
        leerie, tmp_path, monkeypatch):
    # A strict run that gave no measurement is that run's outcome on the
    # commit (DESIGN §9 *A merge check's run that gives no measurement is no
    # verdict*): read as no verdict, never measured again unchanged.
    checks = [{"id": "lint", "selected": True, "gate": "plain",
               "ratchet": "diagnostic", "argv": ["ci", "lint"],
               "strict_argv": ["ci", "lint", "--strict"]}]
    w = _world(leerie, tmp_path, monkeypatch, checks=checks)
    leerie._ci_remember(w["st"], w["tree"], {"lint": {
        "rc": 0, "passed": True, "dirty": False, "timed_out": False,
        "strict_rc": None, "strict_unmeasured": "timed out",
        "wall_sec": 1.0}}, "repair r1g0")
    assert leerie._ci_remembered(w["st"], w["tree"], checks) is not None
    _unmet, fin = _final(leerie, w, tmp_path)
    assert w["runs"] == [] and w["trees"] == []
    assert fin["read"] == {"lint": "repair r1g0"}
    assert fin["unmeasured"] == [{"id": "lint", "why": "timed out"}]
