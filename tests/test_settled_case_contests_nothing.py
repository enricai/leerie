"""A case the task requires to change conflicts with no item (DESIGN §8
*Delivery re-drive* rule 4, *A case the task requires to change conflicts
with no item*; #917).

Measured on one run: a re-drive group made the probes of items 1, 2, 3, 4, 6,
8 and 9 pass and
broke base case A (`both_can_hold` for every item) and run-written case B. The
intent resolver settled B task-required for item 8, so `_redrive_task_required`
stopped judging B there, returned `{}` (not EVERY case was task-required),
item 9 had no verdict on B, `_redrive_keep_both_schedule` gave it no swing, and
it was contested over A and B — and stayed contested after later rounds
settled B again and changed it.

The rule: a case some verdict settles task-required is left out of every
item's keep-both and contest decision; a recorded contest is decided again
when the run settles one of its cases, and lifted when none is left.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    HONEST,
    PIN_ID,
    RUN_PIN_ID,
    World,
    _groups,
    _quiet_host,
)

A = {"id": "a.test.ts :: one", "file": "a.test.ts"}
B = {"id": "b.test.ts :: two", "file": "b.test.ts", "form": "run",
     "rev": "r1"}


def _stub_judge(leerie, monkeypatch, status_of, *, intent_yes=True):
    """The contradiction judge answers `status_of(case, item)`, recording each
    verdict in `rec` as `_contradiction_verdict` does (a run-written case's
    with its `form` and `rev`); the intent resolver answers `yes` to every
    question a run-written verdict asks."""
    async def verdict(st, caps, models, efforts, staging, rec, *, base,
                      case, item_index, probe, rnd, gi, fresh=True):
        run = case.get("form") == "run"
        status = status_of(case, item_index)
        # A verdict the judge answered: its answer fields are recorded.
        v = {"case": str(case.get("id")), "file": case.get("file"),
             "item_index": item_index, "probe_test_file": probe.get("file"),
             "round": rnd, "group": gi, "status": status,
             "mutually_exclusive": status != "both_can_hold",
             **({"form": "run", "rev": case.get("rev"),
                 "same_entry_point": True, "same_observable": True}
                if run else {})}
        rec.setdefault("contradiction_verdicts", []).append(v)
        return v

    async def intent(st, caps, models, efforts, v):
        if leerie._contradiction_asks(v):
            v["intent_qid"] = f"q-{v['case']}-{v['item_index']}"
            v["intent_decision"] = "yes" if intent_yes else "no"
    monkeypatch.setattr(leerie, "_contradiction_verdict", verdict)
    monkeypatch.setattr(leerie, "_contradiction_intent", intent)


# --- the issue's shape, over the real judging and schedule -------------------

def test_a_case_settled_for_one_item_blocks_no_other_items_swing(
        leerie, monkeypatch):
    _stub_judge(leerie, monkeypatch, lambda c, i: "both_can_hold")
    monkeypatch.setattr(leerie, "_diff_base", lambda st: "base-sha")
    probes = {8: {"file": "p8.test.ts"}, 9: {"file": "p9.test.ts"}}
    rec: dict = {}
    found = asyncio.run(leerie._redrive_task_required(
        None, {}, {}, {}, None, rec, [A, B], probes, rnd=1, gi=0,
        run_probes=probes))
    # B is settled (for item 8, the first item judged on it); A is not.
    assert list(found) == [B["id"]]
    assert found[B["id"]]["item_index"] == 8
    assert leerie._contradiction_rule(found[B["id"]]) == "task_required"
    # Item 9 was never judged on B: B is no longer in question.
    assert [(v["case"], v["item_index"])
            for v in rec["contradiction_verdicts"]] == [
        (A["id"], 8), (A["id"], 9), (B["id"], 8)]
    # Over the cases still in question, BOTH items get their swing, each
    # keeping A only.
    live = [{"kind": "unmet_item", "item_index": i, "item": "x",
             "claimed_by": ["s1"], "probe": probes[i]} for i in (8, 9)]
    still = [c for c in (A, B) if c["id"] not in found]
    assert leerie._redrive_keep_both_schedule(
        rec, live, [8, 9], still, rnd=1, gi=0) == {8, 9}
    assert {n["item_index"]: n["keep_pinned"]
            for n in rec["keep_both_open"]} == {8: [A["id"]], 9: [A["id"]]}


# --- the real re-drive loop -------------------------------------------------

def test_a_settled_run_case_is_neither_contested_nor_blocks_the_swing(
        leerie, tmp_path, monkeypatch):
    """The group's commit makes item 0's probe pass and breaks the base pin
    (`both_can_hold`) and the run's own pin (`exclusive`, the resolver says
    the task requires the probe's behaviour). The run's pin is a test that
    changes: item 0 gets its keep-both swing over the base pin alone, and no
    contest names either case. A contest an earlier round recorded over the
    run's pin alone (item 5's) is lifted once the group settles that pin."""
    w = World(leerie, tmp_path, run_pin=True)
    _stub_judge(leerie, monkeypatch, lambda c, i: (
        "exclusive" if c.get("form") == "run" else "both_can_hold"))
    w.edits = [lambda world: world.commit({"calc.py": HONEST})]
    rel = "tests/test_run_pin.py"
    old_contest = {"item_index": 5, "probe_test_file": "p5.py",
                   "tests": [{"id": f"{rel} :: tests.test_run_pin."
                                    f"{RUN_PIN_ID}", "file": rel,
                              "rev": w.head, "form": "run"}],
                   "round": 0, "group": 0}
    w.st.data["delivery_redrive"] = {"contested_probes": [old_contest]}
    w.st.save()
    caps = w._caps()
    caps["subtask_redrive_rounds"] = 1
    monkeypatch.setattr(w, "_caps", lambda: caps)
    rec = w.run(monkeypatch)
    g1 = _groups(rec)[0]
    assert g1["probes_after"] == {"0": "pass"}
    assert g1["rolled_back"] is True
    [run_case] = [c for c in rec["contradiction_verdicts"]
                  if c.get("form") == "run"]
    run_id = run_case["case"]
    assert RUN_PIN_ID in run_id
    # The run's pin is reported settled, but not all cases are: the commit
    # is not excused.
    assert g1["task_required_cases"] == [
        {"id": run_id, "item_index": 0, "form": "run"}]
    assert "task_required" not in g1
    # The swing over the base pin alone, and no contest.
    assert g1.get("keep_both_scheduled") == [0]
    kb = [n for n in rec["keep_both_open"] if n["item_index"] == 0]
    kept = (kb[0]["keep_pinned"] if kb
            else rec["keep_both_driven"]["keep_both:0"]["keep_pinned"])
    assert len(kept) == 1 and PIN_ID in kept[0]
    assert "probe_conflict" not in g1
    assert all(c["item_index"] != 0 for c in rec["contested_probes"])
    # The earlier contest named only the run pin's same text: lifted.
    assert old_contest["tests"][0]["id"] == run_id
    assert rec["contested_probes"] == []
    [lift] = rec["contests_lifted"]
    assert (lift["item_index"], lift["cases"], lift["lifted_round"]) == (
        5, [run_id], 1)


def test_a_contest_over_a_case_settled_since_is_lifted_and_driven(
        leerie, tmp_path, monkeypatch):
    """A state carries item 0's contest over the base pin, and a verdict that
    settled that pin task-required (`exclusive` on its base form). The next
    pass decides the contest again: lifted, and item 0 is driven."""
    w = World(leerie, tmp_path)
    _stub_judge(leerie, monkeypatch, lambda c, i: "exclusive")
    pin = f"tests/test_pin.py :: tests.test_pin.{PIN_ID}"
    w.st.data["delivery_redrive"] = {
        "contested_probes": [{
            "item_index": 0, "probe_test_file": "falsify_probe/x.py",
            "tests": [{"id": pin, "file": "tests/test_pin.py"}],
            "round": 1, "group": 0}],
        "contradiction_verdicts": [{
            "case": pin, "file": "tests/test_pin.py", "item_index": 3,
            "status": "exclusive", "round": 1, "group": 1}]}
    w.st.save()
    rec = w.run(monkeypatch)
    assert rec["contested_probes"] == []
    [lift] = rec["contests_lifted"]
    assert (lift["item_index"], lift["cases"], lift["lifted_round"]) == (
        0, [pin], None)
    # Driven again: an implementer round was handed item 0.
    assert len(w.calls) >= 1
    assert 0 in rec.get("items_driven", [])


# --- the re-decision, over a real git repository ---------------------------

def _repo(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    revs = []
    for name, text in (("t.py", "one\n"), ("other.py", "x\n"),
                       ("t.py", "two\n")):
        (repo / name).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", name)
        revs.append(_git(repo, "rev-parse", "HEAD"))
    return repo, revs


def _in_run(rec: dict) -> SimpleNamespace:
    """A run whose state holds `rec` as its `delivery_redrive`."""
    return SimpleNamespace(data={"delivery_redrive": rec})


def _run_contest(rev: str, *extra: dict) -> dict:
    return {"item_index": 4, "probe_test_file": "p.py",
            "tests": [{"id": "t.py::c", "file": "t.py", "rev": rev,
                       "form": "run"}, *extra],
            "round": 1, "group": 0}


def _run_verdict(rev: str, decision: str = "yes") -> dict:
    return {"case": "t.py::c", "file": "t.py", "item_index": 2,
            "form": "run", "rev": rev, "status": "exclusive",
            "intent_decision": decision}


def test_redecide_matches_a_run_written_case_on_its_text(
        leerie, tmp_path, monkeypatch):
    repo, (r1, r2, r3) = _repo(tmp_path)
    monkeypatch.setattr(leerie, "_run_repo", lambda st: repo)
    # Settled at r1, contested at r2: the same text — lifted.
    rec = {"contested_probes": [_run_contest(r2)],
           "contradiction_verdicts": [_run_verdict(r1)]}
    assert leerie._redrive_redecide_contests(
        _in_run(rec), rec, rnd=3, gi=1) == [4]
    assert rec["contested_probes"] == []
    assert rec["contests_lifted"] == [{
        "item_index": 4, "probe_test_file": "p.py", "cases": ["t.py::c"],
        "round": 1, "group": 0, "lifted_round": 3, "lifted_group": 1}]
    # Contested at r3, whose text differs: that verdict says nothing of it.
    rec = {"contested_probes": [_run_contest(r3)],
           "contradiction_verdicts": [_run_verdict(r1)]}
    assert leerie._redrive_redecide_contests(
        _in_run(rec), rec, rnd=3, gi=1) == []
    assert [t["rev"] for t in rec["contested_probes"][0]["tests"]] == [r3]
    # Not task-required (the resolver said no): nothing changes.
    rec = {"contested_probes": [_run_contest(r2)],
           "contradiction_verdicts": [_run_verdict(r1, "no")]}
    assert leerie._redrive_redecide_contests(
        _in_run(rec), rec, rnd=3, gi=1) == []
    assert len(rec["contested_probes"]) == 1


def test_redecide_keeps_a_contest_over_the_cases_still_in_question(leerie):
    base_open = {"id": "a.py::open", "file": "a.py"}
    base_done = {"id": "a.py::done", "file": "a.py"}
    own = {"item_index": 7, "kind": "own_probes", "probe_test_file": "q.py",
           "watched_case": "w", "tests": [], "round": 1, "group": 0}
    # A flip-rollback trade (#910's `probe_pair`) names no pinned case either.
    pair = {"item_index": 5, "kind": "probe_pair", "probe_test_file": "p2.py",
            "other_item": 0, "watched_case": "a.py::done", "tests": [],
            "round": 1, "group": 0}
    rec = {"contested_probes": [
               {"item_index": 1, "probe_test_file": "p.py",
                "tests": [base_open, base_done], "round": 1, "group": 0},
               own, pair],
           "contradiction_verdicts": [
               {"case": "a.py::done", "item_index": 0, "status": "exclusive"},
               # A run-written verdict never settles a base form.
               {"case": "a.py::open", "item_index": 0, "status": "exclusive",
                "form": "run", "rev": "r", "intent_decision": "yes"}]}
    assert leerie._redrive_redecide_contests(
        _in_run(rec), rec, rnd=2, gi=0) == []
    first, second, third = rec["contested_probes"]
    assert first["tests"] == [base_open]
    assert second is own
    assert third is pair and third["tests"] == []
    assert "contests_lifted" not in rec
