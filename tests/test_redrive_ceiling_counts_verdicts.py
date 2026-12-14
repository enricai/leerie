"""The delivery re-drive's round ceiling counts only rounds whose charge
stands (DESIGN §13 *A round a crash interrupted hands its charge back,
once*; #704).

A round a crash interrupted is rolled back and its members' draws handed
back, but its entry stays in `delivery_redrive.rounds`. The ceiling used to
count every entry, so a run whose rounds were cut off by host events stopped
on `round ceiling reached` while its members still had rounds: one round was
free by the members' counters and spent by the ceiling (failure mode 2: the
loop stops with budget left).

The tests drive the real `_run_delivery_redrive` and its resume path
(`_resolve_in_flight_redrive`, the real rollback on a real staging tree),
with only the `World` harness's stubs. A kill is a `BaseException` raised
as the group's note is built, after its draw and before its drive is on
record — a group cut off there has nothing to continue and is rolled back
(DESIGN §6; one cut off after it is continued, #1174); a resume reloads the
state from disk.
"""
from __future__ import annotations

import asyncio

from tests.test_redrive_unrouted_items import _world


class Killed(BaseException):
    """The process dying mid-session: nothing after it runs."""


def _kill(w) -> None:
    raise Killed()


def _try(tag: str):
    def edit(w) -> None:
        w.write(f"export const a = 1; // {tag}\n")
    return edit


def _process(w, edits: list) -> None:
    """One process: one group per entry of `edits`, in order — `_kill` cuts
    that group off before its drive, any other entry is its implementer's
    edit — then the state is reloaded from disk as the next process would
    find it."""
    w.kills = [e is _kill for e in edits]
    w.edits = [e for e in edits if e is not _kill]
    try:
        w.run()
    except Killed:
        pass
    w.st.load()


def _resume_undo(w) -> None:
    """What the next process does first: undo the round left in flight
    (`_resolve_in_flight_redrive`, idempotent; the re-drive runs it too)."""
    asyncio.run(w.L._resolve_in_flight_redrive(
        w.dir, w.st, w.caps, {}, {}, w.staging))


def _owner_with_two_rounds(leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, "unconverged")
    # s1 is the one subtask the re-drive drives (s2 is blocked: its blocker
    # is outside the tree), so max_rounds = 2 * 1 + 1 = 3.
    w.st.data["subtask_status"]["s2"] = "blocked"
    w.st.save()
    w.caps["subtask_redrive_rounds"] = 2
    w.kills = []
    note = leerie._redrive_note

    def killed_before_drive(*a, **k):
        if w.kills and w.kills.pop(0):
            raise Killed()
        return note(*a, **k)
    monkeypatch.setattr(leerie, "_redrive_note", killed_before_drive)
    return w


def test_rounds_handed_back_do_not_spend_the_ceiling(
        leerie, tmp_path, monkeypatch, capsys):
    w = _owner_with_two_rounds(leerie, tmp_path, monkeypatch)
    _process(w, [_kill])                       # r1: cut off, handed back
    _process(w, [_try("one"), _kill])          # r2: verdict; r3: cut off
    _resume_undo(w)
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    rec = w.st.data["delivery_redrive"]
    assert len(rec["rounds"]) == 3             # three entries, one verdict
    assert w.L._redrive_rounds_spent(rec) == 1
    capsys.readouterr()
    _process(w, [_try("two")])                 # r4: the owner's second round
    rec = w.st.data["delivery_redrive"]
    # r1 and r3 were cut off before their implementers started.
    assert [c["sid"] for c in w.calls] == [
        "delivery-redrive-r2-g0", "delivery-redrive-r4-g0"]
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    assert w.L._redrive_rounds_spent(rec) == 2
    out = capsys.readouterr()
    assert "round ceiling reached" not in out.out + out.err
    # Spent by the members' counters is spent by the ceiling: the next
    # round finds the owner out of rounds, not the ceiling.
    g = rec["rounds"][-1]["groups"][0]
    assert g["skipped"] == "budget"


def test_the_interrupted_groups_record_whether_their_charge_stands(
        leerie, tmp_path, monkeypatch):
    w = _owner_with_two_rounds(leerie, tmp_path, monkeypatch)
    _process(w, [_kill])                       # draw s1@1, handed back
    _process(w, [_kill])                       # draw s1@1 again: stays spent
    _resume_undo(w)
    rec = w.st.data["delivery_redrive"]
    marks = [r["groups"][0].get("interrupted") for r in rec["rounds"][:2]]
    assert marks == [{"refunded": True}, {"refunded": False}]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    # The second interruption spent the owner's round, so it spends the
    # ceiling's too: the two counters agree.
    assert w.L._redrive_rounds_spent(rec) == 1


def test_rounds_spent_counts_rounds_not_groups(leerie):
    draw = [{"path": ["redrive_rounds", "s1"], "n": 1}]
    drove = {"pre_sha": "a", "charge_draws": draw}
    back = {"pre_sha": "b", "charge_draws": draw,
            "interrupted": {"refunded": True}}
    kept = {"pre_sha": "c", "charge_draws": draw,
            "interrupted": {"refunded": False}}
    escalation = {"pre_sha": "d", "escalation_swing": True}
    skipped = {"skipped": "budget"}
    rec = {"rounds": [
        {"round": 1, "groups": [drove, dict(drove)]},   # two groups: 1
        {"round": 2, "groups": [back]},                 # handed back: 0
        {"round": 3, "groups": [back, drove]},          # one verdict: 1
        {"round": 4, "groups": [kept]},                 # stays spent: 1
        {"round": 5, "groups": [escalation]},           # drew nothing: 0
        {"round": 6, "groups": [skipped]},              # nothing driven: 0
        {"round": 7, "groups": []},
    ]}
    assert leerie._redrive_rounds_spent(rec) == 3


def test_an_escalation_round_spends_none_of_the_ceiling(
        leerie, tmp_path, monkeypatch):
    """The base-form opus attempt is driven past its owner's one round and
    draws none (DESIGN §8 rule 8's second exception): the ceiling counts the
    owner's round only, as the owner's counter does."""
    from tests.test_base_form_redrive import _world as _bf_world
    w = _bf_world(leerie, tmp_path, monkeypatch)
    w.caps["subtask_redrive_rounds"] = 1
    w.edits = [lambda w: w.write("export const a = 1; // other\n"),
               lambda w: w.write("export const a = 1; // PINNED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    driven = [g for r in rec["rounds"] for g in r["groups"]
              if not g.get("skipped")]
    assert [g.get("escalation_swing") for g in driven] == [None, True]
    assert [len(g.get("charge_draws") or []) for g in driven] == [1, 0]
    assert sum(w.st.data["redrive_rounds"].values()) == 1
    assert leerie._redrive_rounds_spent(rec) == 1
