"""Base-form work is what the run's latest measurement shows (DESIGN §8 *A fix
that keeps both, on opus when sonnet could not*, *Base-form work is what the
run's latest measurement shows*; #1009).

The delivery re-drive's base-form work list used to be built once, at a
record's first pass: a later pass's existing-behaviour check, and every
round's base-form check that found a pinned case already failing on the
group's start (`pre_existing` there), never reached it — and a file's two
attempts were counted per file, so a case that joined after them was never
offered. The run then ended unconverged on cases no round was handed.

Driven through the real `_run_delivery_redrive` (the re-drive World of
`tests/test_delivery_redrive.py`); only the base-form measurement, the
process boundary of a test runner, answers from staging's committed
`src/a.ts`.
"""
from __future__ import annotations

import json

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import (CASE_A, CASE_B, PIN, _in_run,
                                         _note, _world)

OTHER = "src/other.test.ts"
CASE_O = "src/other.test.ts :: pins the floor"
MARKS = {CASE_A: "PIN_A", CASE_B: "PIN_B"}


def _measure(leerie, w, monkeypatch, *, cases=(CASE_A, CASE_B),
             base_red=()):
    """The base-form measurement: against the run's base (no `reach_of`) a
    case of `cases` fails until `src/a.ts` names its marker, unless the base
    fails it too (`base_red`: B* reads it `pre_existing` there, never
    `changed`). A round's own check (`reach_of`, against its start) reads
    every such case failing on its start as well: `pre_existing`."""
    calls: list[dict] = []

    async def base_form(st, caps, staging, before, **kw):
        calls.append({"before": before, **kw})
        text = _git(staging, "show", "HEAD:src/a.ts")
        failing = [c for c in cases if MARKS[c] not in text]
        rows = [{"id": c, "file": PIN, "message": f"expected {c[-5:]}"}
                for c in failing]
        if kw.get("reach_of"):
            return {"files": [PIN], "unmeasured": [], "unsettled": [],
                    "passed": [], "changed": [], "pre_existing": rows}
        return {"files": [PIN], "unmeasured": [], "unsettled": [],
                "after": _git(staging, "rev-parse", "HEAD"),
                "passed": [c for c in cases if c not in failing],
                "changed": [r for r in rows if r["id"] not in base_red],
                "pre_existing": [r for r in rows if r["id"] in base_red]}
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    return calls


def _shown_cases(call: dict) -> list[str]:
    n = _note(call)
    shown = json.JSONDecoder().raw_decode(n[n.index("\n[") + 1:])[0]
    return sorted(f["case"] for e in shown if e["kind"] == "base_form_case"
                  for f in e.get("failing") or [])


def test_a_later_pass_hands_what_its_existing_behaviour_check_found(
        leerie, tmp_path, monkeypatch, capsys):
    """An earlier pass left `base_form_open` holding another file, fixed. The
    existing-behaviour check of this pass's start names a case of `PIN`: the
    pass logs it among the files failing in their base form, and a group is
    handed it as a `base_form_case`."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    _measure(leerie, w, monkeypatch, cases=(CASE_A,))
    other = leerie._redrive_base_form_note(
        OTHER, [{"id": CASE_O, "message": "m"}], w.base)
    w.st.data["delivery_redrive"] = {
        "base_form_open": [other],
        "base_form_driven": {other["key"]: {
            "file": OTHER, "cases": [CASE_O], "fixed": [CASE_O],
            "outcome": "kept",
            "attempts": [{"round": 1, "group": 0, "cases": [CASE_O],
                          "escalation": False, "outcome": "kept",
                          "fixed": [CASE_O]}]}}}
    w.st.save()
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A\n")]
    w.run()
    out = capsys.readouterr()
    assert ("1 existing test file(s) failing in their base form"
            in out.out + out.err)
    (call,) = w.calls
    assert _shown_cases(call) == [CASE_A]
    rec = w.st.data["delivery_redrive"]
    assert [n["key"] for n in rec["base_form_open"]] == [
        other["key"], f"base-form:{PIN}"]
    d = rec["base_form_driven"][f"base-form:{PIN}"]
    assert d["fixed"] == [CASE_A]


def test_a_rounds_pre_existing_case_the_base_passes_is_handed_next(
        leerie, tmp_path, monkeypatch):
    """The pass's start check knew only CASE_A. The round driving it finds
    CASE_B already failing on its start (`pre_existing`); against the run's
    base CASE_B fails too, so it is the run's break: it joins the open work
    and the next group is handed it."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    seen = _measure(leerie, w, monkeypatch)
    w.caps["subtask_redrive_rounds"] = 5
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A\n"),
               lambda w: w.write("export const a = 1; // PIN_A PIN_B\n")]
    w.run()
    assert len(w.calls) == 2
    assert _shown_cases(w.calls[0]) == [CASE_A]
    assert _shown_cases(w.calls[1]) == [CASE_B]
    rec = w.st.data["delivery_redrive"]
    g0 = rec["rounds"][0]["groups"][0]
    assert g0["base_form_joined"] == [CASE_B]
    (note,) = rec["base_form_open"]
    assert note["cases"] == [CASE_A, CASE_B]
    d = rec["base_form_driven"][f"base-form:{PIN}"]
    assert d["fixed"] == [CASE_A, CASE_B]
    # Its second attempt was its file's second, CASE_B's first: as found,
    # not the opus escalation.
    assert [a["cases"] for a in d["attempts"]] == [[CASE_A], [CASE_B]]
    assert [a["escalation"] for a in d["attempts"]] == [False, False]
    # Measured against the run's base on the round's commit.
    assert any(s["before"] == w.st.repo_get("base_sha")
               and s.get("also") == [PIN] and not s.get("reach_of")
               for s in seen)
    assert "PIN_B" in w.a_text("HEAD")


def test_a_rounds_pre_existing_case_the_base_fails_too_is_no_work(
        leerie, tmp_path, monkeypatch):
    """The same, but the base fails CASE_B too: no round could restore it,
    so it joins nothing and no further group is driven."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    _measure(leerie, w, monkeypatch, base_red=(CASE_B,))
    w.caps["subtask_redrive_rounds"] = 5
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A\n")] * 3
    w.run()
    assert len(w.calls) == 1
    rec = w.st.data["delivery_redrive"]
    (note,) = rec["base_form_open"]
    assert note["cases"] == [CASE_A]
    assert "base_form_joined" not in rec["rounds"][0]["groups"][0]


def test_the_attempt_budget_is_counted_per_case(leerie):
    """A case that joined a file after its two attempts is offered as found;
    after one attempt carried it, once more on opus; after two it rides
    along with the file's other spent cases."""
    case_c = "src/a.test.ts :: pins the floor"
    note = leerie._redrive_base_form_note(
        PIN, [{"id": c, "message": f"m-{c[-5:]}"}
              for c in (CASE_A, CASE_B, case_c)], "b0")
    spent = [{"cases": [CASE_A, CASE_B], "outcome": "rolled_back"},
             {"cases": [CASE_A, CASE_B], "outcome": "rolled_back"}]

    def rec(attempts):
        return {"base_form_open": [note], "base_form_driven": {
            note["key"]: {"attempts": attempts, "fixed": []}}}
    (n,) = leerie._redrive_base_form_open(*_in_run(rec(spent)))
    assert n["cases"] == [case_c] and "escalation" not in n
    assert n["messages"] == [f"m-{case_c[-5:]}"]
    (r,) = leerie._redrive_base_form_riding(*_in_run(rec(spent)))
    assert r["cases"] == [CASE_A, CASE_B]
    once = [*spent, {"cases": [case_c], "outcome": "no_change"}]
    (n,) = leerie._redrive_base_form_open(*_in_run(rec(once)))
    assert n["cases"] == [case_c] and n["escalation"] is True
    # An interrupted attempt does not count.
    cut = [*spent, {"cases": [case_c], "outcome": "interrupted"}]
    (n,) = leerie._redrive_base_form_open(*_in_run(rec(cut)))
    assert n["cases"] == [case_c] and "escalation" not in n
    twice = [*once, {"cases": [case_c], "outcome": "rolled_back"}]
    assert leerie._redrive_base_form_open(*_in_run(rec(twice))) == []
    (r,) = leerie._redrive_base_form_riding(*_in_run(rec(twice)))
    assert r["cases"] == [CASE_A, CASE_B, case_c]


def test_a_pass_merge_reopens_a_fixed_case_its_check_finds_failing(leerie):
    """A case an attempt fixed that a later measurement shows failing again
    is not fixed: it joins its file's `reopened`, and is offered again."""
    note = leerie._redrive_base_form_note(
        PIN, [{"id": CASE_A, "message": "m"}], "b0")
    rec = {"base_form_open": [dict(note, cases=[CASE_A], messages=["m"])],
           "base_form_driven": {note["key"]: {
               "fixed": [CASE_A],
               "attempts": [{"cases": [CASE_A], "outcome": "kept"}]}}}
    assert leerie._redrive_base_form_open(*_in_run(rec)) == []
    joined = leerie._redrive_base_form_merge(rec, [note])
    assert joined == []
    assert rec["base_form_driven"][note["key"]]["reopened"] == [CASE_A]
    (n,) = leerie._redrive_base_form_open(*_in_run(rec))
    assert n["cases"] == [CASE_A] and n["escalation"] is True


def test_a_spent_case_rides_along_beside_its_files_live_case(
        leerie, tmp_path, monkeypatch):
    """CASE_A's two attempts are spent; CASE_B joined its file since. The
    group driving CASE_B is shown CASE_A too, riding along: a riding case is
    never a live one, so its key being live hides nothing."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    _measure(leerie, w, monkeypatch)
    note = leerie._redrive_base_form_note(
        PIN, [{"id": c, "message": f"expected {c[-5:]}"}
              for c in (CASE_A, CASE_B)], w.base)
    att = [{"round": r, "group": 0, "cases": [CASE_A],
            "escalation": r == 2, "model": m, "effort": e,
            "outcome": "rolled_back", "fixed": [],
            "reason": "it fixed no failing case"}
           for r, m, e in ((1, "sonnet", "low"), (2, "opus", "high"))]
    w.st.data["delivery_redrive"] = {
        "base_form_open": [note],
        "base_form_driven": {note["key"]: {
            "file": PIN, "cases": [CASE_A], "fixed": [],
            "attempts": att, "outcome": "rolled_back"}}}
    w.st.save()
    w.edits = [None]
    w.run()
    call = w.calls[0]
    n = _note(call)
    shown = json.JSONDecoder().raw_decode(n[n.index("\n[") + 1:])[0]
    entries = sorted(tuple(f["case"] for f in e["failing"])
                     for e in shown if e["kind"] == "base_form_case")
    assert entries == [(CASE_A,), (CASE_B,)]
    d = w.st.data["delivery_redrive"]["base_form_driven"][note["key"]]
    # The live note is CASE_B's first attempt; CASE_A records none.
    assert d["attempts"][2]["cases"] == [CASE_B]
    assert not d["attempts"][2]["escalation"]
