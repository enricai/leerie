"""A round's breaks are given back to its worker only beside sides a check
measures, and a hand-back's commit keeps what the round fixed (DESIGN §8 *A
round's worker sees the existing test cases its commit broke*, *A break is
given back only beside sides a check measures*, *A break is given back only
when every judge found both can hold*, *A hand-back keeps what the round
fixed*; #1314, #1336, #1345).

Measured on recorded runs: of 22 rounds the hand-back would give back, 17
were handed a solution defect or an item on a reading, and confined workers
handed such a break back restored what their item told them to remove, or
blocked, in 38 of 38 trials. A worker handed back a break beside a probe
traded the probe back in 11 of 16.

Drives the real `_run_delivery_redrive` over the real git repository and
pytest of tests/test_shown_probe_contest.py's `World` (B*, the base-form
check, the shown sets, the contradiction judge's evidence check). Only
workers are stubbed. Synthetic placeholders only."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import tests.test_shown_probe_contest as tsp
from tests.conftest import (attempted_handed_targets,
                            register_worker_transcript)
from tests.conftest import run_git_out as _git
from tests.test_contradiction_judge import EXCLUSIVE, _intent
from tests.test_delivery_detection import _facts_for, _placed
from tests.test_round_charge_pause import _pause_like_main
from tests.test_shown_probe_contest import (  # noqa: F401
    FITTED, HONEST, PIN_ID, World, _groups, _quiet_host)

# The base's pinned `add(2, 2) == 0` and the set's `add(1, 2) == 3` pass; the
# kept `isinstance(add(1, 1), int)` case fails.
FLOATED = "def add(a, b):\n    return float(a + b) if a != b else 0.0\n"
# The set case `add(1, 2) == 3`, failing on the start (-1); `HONEST` fixes
# it and breaks the base's pinned case, `FITTED` fixes it and keeps both.
ONE_CASE = ("from calc import add\n\n\n"
            "def test_d():\n"
            "    assert add(1, 2) == 3\n")
# Two shown held-out cases failing on the start: `add(1, 2) == 3` and
# `add(2, 2) == 4`, the second the opposite of the base's pinned case.
TWO_CASES = ("from calc import add\n\n\n"
             "def test_d():\n"
             "    assert add(1, 2) == 3\n\n\n"
             "def test_e():\n"
             "    assert add(2, 2) == 4\n")


def _put(text: str):
    return lambda w: w.commit({"calc.py": text})


class HandBack(World):
    """`World`, its implementer's calls recorded with their session and
    resumed session, each worker leaving the transcript a real one does so a
    hand-back resumes it. Item 0 is unmet on its confirmed probe only: every
    side the round is handed is measured by a check. `answer` maps any
    other worker's schema key to its answer."""

    def __init__(self, leerie, tmp_path: Path, **kw):
        super().__init__(leerie, tmp_path, **kw)
        self.root, self.repo = tmp_path / "state", tmp_path / "repo"
        self.answer: dict = {}

    def run(self, monkeypatch, *, resume: bool = False) -> dict:
        world = self

        async def fake_claude_p(**kw):
            if kw["schema_key"] == "probe_objection_judge":
                return world.ruling(kw["user_prompt"])
            if kw["schema_key"] in world.answer:
                world.judged.append(kw["schema_key"])
                return world.answer[kw["schema_key"]]
            assert kw["schema_key"] == "implementer", kw["schema_key"]
            world.calls.append({"prompt": kw["user_prompt"],
                                "sid": kw["sid"],
                                "resume": kw.get("resume_session")})
            edit = world.edits.pop(0) if world.edits else None
            if edit:
                edit(world)
            path = world.L._worker_log_path(world.st.run_dir, kw["sid"],
                                            kw["schema_key"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"type": "result",
                                        "session_id": f"S-{kw['sid']}"})
                            + "\n")
            register_worker_transcript(path)
            return attempted_handed_targets(
                kw, {"status": "complete", "summary": "done"})
        monkeypatch.setattr(self.L, "claude_p", fake_claude_p)
        if resume:
            self.st.release_lock()
            self.st = self.L.State(self.root, self.st.run_id,
                                   repo_root=self.repo)
            assert self.st.load()
        asyncio.run(self.L._run_delivery_redrive(
            self.st.run_dir, self.st, self._caps(),
            {"implementer": "sonnet"}, {"implementer": "low"}))
        return self.st.data["delivery_redrive"]


class SetWorld(HandBack):
    """`HandBack` whose item 0 is met and whose shown held-out set holds
    `cases` (`ONE_CASE` by default), every case failing on the start: the
    round's only work is the set, its progress the cases it fixes."""

    def __init__(self, leerie, tmp_path: Path, *, cases: str = ONE_CASE,
                 **kw):
        super().__init__(leerie, tmp_path, **kw)
        (Path(self.sets[0]["dir"]) / tsp.SET_REL).write_text(cases)
        self.sets[0]["cases"] = {tsp.SET_REL: [
            ln.split("(")[0][4:] for ln in cases.splitlines()
            if ln.startswith("def ")]}
        final = asyncio.run(leerie._evaluate_acceptance_sets(
            self.st, self._caps(), str(self.staging), self.sets, "start2"))
        assert final[0]["failing_files"] == [tsp.SET_REL]
        self.st.data["acceptance"]["gate"] = {"final_sha": self.head,
                                              "final": final}
        self.st.data["delivery_gate"]["unmet_final"] = []
        self.st.data["delivery_gate"]["items"][0]["verdict"] = "met"
        self.st.data["baseline_failing_ids"] = []
        self.st.save()


def _backs(w) -> list[dict]:
    return [c for c in w.calls if "-broken" in c["sid"]]


def test_a_break_beside_a_probe_is_given_back_and_repaired_in_the_round(
        leerie, tmp_path, monkeypatch):
    """The commit fixes the set case and breaks the base's pinned case: its
    worker is shown the case, in its own session, and its repair, which
    keeps the set case fixed, is kept on the repair's commit."""
    w = SetWorld(leerie, tmp_path)
    w.edits = [_put(HONEST), _put(FITTED)]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    [asked] = g["broken_case_reasks"]
    assert [PIN_ID in c for c in asked["cases"]] == [True]
    assert asked["made_pass"] == []
    assert [c.startswith(f"1:{tsp.SET_REL}::") for c in
            asked["fixed_cases"]] == [True]
    assert "hand_back_withheld" not in g and "hand_back_traded" not in g
    [back] = _backs(w)
    assert back["resume"] == "S-delivery-redrive-r1-g0"
    assert PIN_ID in back["prompt"] and "Keep this too" not in back["prompt"]
    assert g["fixed"] == [f"1:{tsp.SET_REL}"]
    assert g["post_sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert (w.staging / "calc.py").read_text() == FITTED


def test_each_case_is_shown_once_and_another_break_is_shown_too(
        leerie, tmp_path, monkeypatch):
    """A repair that breaks another case is shown that one too; a case
    shown once is never shown again, so the round ends rolled back."""
    w = SetWorld(leerie, tmp_path)
    w.edits = [_put(HONEST), _put(FLOATED), _put(HONEST + "# again\n")]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    asked = g["broken_case_reasks"]
    assert [[PIN_ID in c for c in a["cases"]] for a in asked] == [
        [True], [False]]
    [kept_case] = asked[1]["cases"]
    assert "test_add_returns_an_int" in kept_case
    assert g["rolled_back"] is True
    assert len(_backs(w)) == 2


@pytest.mark.covers("cap:broken_case_reasks")
def test_the_hand_backs_stop_at_the_cap(leerie, tmp_path, monkeypatch):
    """With `broken_case_reasks` at 1, a repair that breaks another case is
    never shown it: the round is rolled back after its one hand-back."""
    w = SetWorld(leerie, tmp_path)
    w.edits = [_put(HONEST), _put(FLOATED)]
    real = w._caps
    monkeypatch.setattr(w, "_caps", lambda: {**real(),
                                             "broken_case_reasks": 1})
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    [asked] = g["broken_case_reasks"]
    assert [PIN_ID in c for c in asked["cases"]] == [True]
    assert g["rolled_back"] is True and len(_backs(w)) == 1
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


def test_a_hand_back_cut_off_is_continued_with_its_note(
        leerie, tmp_path, monkeypatch):
    """The stopped process took the session along: the group is continued by
    a fresh one, on the repair's commit, with the hand-back's note."""
    w = SetWorld(leerie, tmp_path)

    def cut(w_):
        w_.commit({"calc.py": FITTED})
        raise leerie.RateLimitedExit(None, "rate limited")
    w.edits = [_put(HONEST), cut]
    with pytest.raises(leerie.RateLimitedExit):
        w.run(monkeypatch)
    repaired = _git(w.staging, "rev-parse", "HEAD")
    _pause_like_main(leerie, w, "rate_limit")
    rec = w.run(monkeypatch, resume=True)
    g = _groups(rec)[0]
    last = w.calls[-1]
    assert last["sid"] == "delivery-redrive-r1-g0-cont1"
    assert last["resume"] is None and PIN_ID in last["prompt"]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["post_sha"] == repaired == _git(w.staging, "rev-parse", "HEAD")
    assert len(g["broken_case_reasks"]) == 1


# --- a hand-back keeps what the round fixed ---------------------------------

def test_a_hand_back_that_trades_a_fixed_case_back_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """The commit fixes both set cases and breaks the base's pinned case; it
    is given back. The hand-back's commit makes the pinned case pass by
    giving `add(2, 2) == 4` back, keeping only the other case. Measured
    against the group's start that is progress with no break — kept before
    #1336. It no longer passes a case the commit it was given made pass: it
    is rolled back like the round, its trade on record."""
    w = SetWorld(leerie, tmp_path, cases=TWO_CASES)
    w.edits = [_put(HONEST), _put(FITTED)]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    [asked] = g["broken_case_reasks"]
    assert len(asked["fixed_cases"]) == 2, asked
    [traded] = g["hand_back_traded"]
    assert traded.startswith(f"1:{tsp.SET_REL}::") and "test_e" in traded
    assert g["rolled_back"] is True
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    # Named as why, typed (DESIGN §8 *A rollback says why*).
    assert g["rollback_reason"] == (
        "its hand-back's commit no longer passes what the commit it was "
        f"given back had made pass: {traded}")
    [rb] = [x for x in w.st.data["round_rollbacks"]
            if x["label"] == "r1g0"]
    assert rb["causes"] == ["broke_heldout_case"]


def test_a_hand_back_that_keeps_every_fixed_case_is_kept(
        leerie, tmp_path, monkeypatch):
    """The same round, its hand-back's commit keeping both fixed cases and
    leaving the pinned case broken: no trade — the case still broken rolls
    it back, as before #1336, and nothing names a trade."""
    w = SetWorld(leerie, tmp_path, cases=TWO_CASES)
    w.edits = [_put(HONEST), _put(HONEST + "# tidied\n")]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert len(g["broken_case_reasks"]) == 1
    assert "hand_back_traded" not in g
    assert g["rolled_back"] is True


# --- a break is handed back only when every judge found both can hold ------

RUN_WRITTEN_FIRST = "tests/test_a_run_pin.py"


class Weighed(SetWorld):
    """`SetWorld` with `ONE_CASE` and a test the run wrote (sorted ahead of
    the base's) pinning `add(3, 1) == 2`: a commit that fixes the set case
    breaks both. The run-written case is weighed against the set case by
    the contradiction judge, which answers `verdict`; the intent resolver
    keeps the run's test."""

    def __init__(self, leerie, tmp_path: Path, monkeypatch, verdict: dict):
        monkeypatch.setattr(tsp, "RUN_PIN_REL", RUN_WRITTEN_FIRST)
        super().__init__(leerie, tmp_path, run_pin=True)
        self.answer = {"contradiction_judge": verdict,
                       "intent_resolver": _intent("no")}
        monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
            lambda tree, src, case: _facts_for(Path(src).read_text())))


RUN_SIDE = {**EXCLUSIVE, "evidence": [
    {"test": "pinned", "quote": "assert add(3, 1) == 2"},
    {"test": "independent", "quote": "assert add(1, 2) == 3"}],
    "explanation": "an implementation can tell them apart"}


def test_a_break_a_judge_did_not_find_both_can_hold_is_never_given_back(
        leerie, tmp_path, monkeypatch):
    """#1345's rule on a held-out side: the run's own case is weighed against
    the set case it fixed and ruled `exclusive`. It is a break no hand-back
    may keep, so nothing is handed back beside it: the round is rolled
    back without its worker being shown the base's case."""
    w = Weighed(leerie, tmp_path, monkeypatch,
                {**RUN_SIDE, "mutually_exclusive": True})
    w.edits = [_put(HONEST)]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    [v] = [v for v in rec["contradiction_verdicts"] if v.get("set_case")]
    assert v["status"] != "both_can_hold"
    assert "broken_case_reasks" not in g and _backs(w) == []
    assert g["rolled_back"] is True


def test_a_break_every_judge_found_both_can_hold_is_given_back_naming_it(
        leerie, tmp_path, monkeypatch):
    """Ruled `both_can_hold`, the run's case goes back with the base's, its
    note naming the set case it was weighed against — keep this too."""
    w = Weighed(leerie, tmp_path, monkeypatch,
                {**RUN_SIDE, "mutually_exclusive": False})
    w.edits = [_put(HONEST)]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    [v] = [v for v in rec["contradiction_verdicts"] if v.get("set_case")]
    assert v["status"] == "both_can_hold"
    [asked] = g["broken_case_reasks"]
    assert len(asked["cases"]) == 2
    [back] = _backs(w)
    assert ("Keep this too: held-out set 1's case `" in back["prompt"]
            and "an implementation can tell them apart" in back["prompt"])


# --- a break is handed back only beside sides a check measures -------------

def test_an_item_on_a_reading_or_a_solution_defect_is_an_unmeasured_side(
        leerie):
    """The sides no check of a commit measures: a solution defect's key and
    an item's evidence other than its probe; a probe, a set case, a
    control, a merge check are measured."""
    live = [
        {"kind": "unmet_item", "item_index": 0,
         "evidence_keys": ["falsifier-abc"]},
        {"kind": "unmet_item", "item_index": 2,
         "evidence_keys": ["judge", "falsifier-def"]},
        {"kind": "solution_defect", "key": "solution-defect-1"},
        {"kind": "defect", "key": "1:acc/test_d.py", "set_index": 1},
        {"kind": "control_regression", "key": "ci-lint"}]
    assert leerie._redrive_unmeasured_sides(live) == [
        "2:judge", "solution-defect-1"]
    assert leerie._redrive_unmeasured_sides(live[:1] + live[3:]) == []


def test_the_flip_note_carries_its_probe_into_the_next_self_check(
        leerie, tmp_path):
    """P5: a flip's note carries the flipped probe as a fixer may be shown
    it, and the next group's self-check places it as a control; a probe
    that read a held-back set is held-out content and stays out."""
    d = tmp_path / "probe"
    (d / "p").mkdir(parents=True)
    (d / "p/test_x.py").write_text("def test_x():\n    assert True\n")
    smp = {"confirmed": True, "case_id": "p/test_x.py::test_x",
           "lead_sets": [1], "case_name": "test_x",
           "assertion_quote": "assert True", "reason": "r",
           "probe_saved": {"dir": str(d), "file": "p/test_x.py"}}
    shown = leerie._falsifier_shown_probe(
        {"falsifier": {"samples": [smp]}}, {1}, None)
    note = leerie._redrive_flip_note(3, "f() returns 1", smp, probe=shown)
    assert note["item_index"] == 3 and note["probe"]["file"] == "p/test_x.py"
    assert note["detail"].endswith(
        "Its probe `p/test_x.py` is in your self-check: keep it passing.")
    assert leerie._redrive_keep_probe_sets([note], []) == [
        {"index": "keep-i3-0", "item_index": 3, "dir": str(d),
         "defect_files": [], "control_files": ["p/test_x.py"],
         "support_files": []}]
    assert leerie._redrive_keep_probe_sets([note], ["p/test_x.py"]) == []
    held = leerie._falsifier_shown_probe(
        {"falsifier": {"samples": [smp]}}, {2}, None)
    assert held is None
    bare = leerie._redrive_flip_note(3, "f() returns 1", smp, probe=held)
    assert "probe" not in bare and "item_index" not in bare
    assert leerie._redrive_keep_probe_sets([bare], []) == []


def test_what_a_hand_back_traded_is_only_what_was_measured_given_back(
        leerie):
    """A probe the given-back commit made pass is traded only when measured
    failing now; a set case only when its set was measured now. No verdict
    is no evidence (DESIGN §9)."""
    ge = {"broken_case_reasks": [
        {"post_sha": "a", "cases": ["c"]},
        {"post_sha": "b", "cases": ["d"], "made_pass": [0, 2],
         "fixed_cases": ["1:acc/t.py::x", "1:acc/t.py::y",
                         "3:acc/u.py::z"]}]}
    assert leerie._redrive_traded_back(
        ge, {0: "fail", 2: "unmeasured"}, ["1:acc/t.py::y"], {1}) == [
        "probe 0", "1:acc/t.py::x"]
    assert leerie._redrive_traded_back(
        ge, {0: "pass", 2: "pass"}, ["1:acc/t.py::x", "1:acc/t.py::y",
                                    "3:acc/u.py::z"], {1, 3}) == []
    assert leerie._redrive_traded_back({}, {0: "fail"}, [], {1}) == []
    assert leerie._redrive_rollback_why(
        {"hand_back_traded": ["probe 0", "1:acc/t.py::x"]}) == [
        ("regressed_unmet_item",
         "its hand-back's commit no longer passes what the commit it was "
         "given back had made pass: probe 0"),
        ("broke_heldout_case",
         "its hand-back's commit no longer passes what the commit it was "
         "given back had made pass: 1:acc/t.py::x")]
