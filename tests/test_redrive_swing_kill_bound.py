"""A delivery re-drive group's evidence keys are charged when it is driven,
and a group cut off before its verdict hands them back once per draw (DESIGN
§8 *Delivery re-drive* rule 8; #544).

Rule 8 gives an unmet item one swing past its owners' spent re-drive rounds
while it carries an evidence key no worker was handed. The key used to join
`evidence_handed` only after the implementer returned, so a run killed during
that swing recorded nothing: the key still read never handed, no wall time
was charged, and every resume granted the same swing again — five kills, five
sessions, with no end (failure mode 2: no converge).

The tests drive the real `_run_delivery_redrive` and its resume path
(`_resolve_in_flight_redrive`, the real rollback on a real staging tree), with
only the `World` harness's stubs: the worker (`claude_p`), the held-out
measurement, the item re-check, the test-ID read and CI parity. A kill is a `BaseException` raised inside the implementer's
session, and a resume reloads the state from disk (`State.load()`).
"""
from __future__ import annotations

import json

from tests.test_redrive_unrouted_items import _world


class Killed(BaseException):
    """The process dying mid-session: nothing after it runs."""


def _kill(w) -> None:
    raise Killed()


def _commit_fix(w) -> None:
    w.write("export const a = 1; // tried\n")


def _resumes(w, edits: list) -> None:
    """One process per entry of `edits`, each resumed from what the last one
    left on disk."""
    for edit in edits:
        w.edits = [edit]
        try:
            w.run()
        except Killed:
            pass
        w.st.load()


def _spent_owner(leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, "unconverged")
    w.st.data["redrive_rounds"] = {"s1": int(w.caps["subtask_redrive_rounds"])}
    w.st.save()
    return w


def test_a_swing_killed_on_every_attempt_runs_at_most_twice(
        leerie, tmp_path, monkeypatch):
    w = _spent_owner(leerie, tmp_path, monkeypatch)
    _resumes(w, [_kill] * 5)
    rec = w.st.data["delivery_redrive"]
    # The first kill is continued on its commits (#1174); the continuation,
    # killed again, is the draw's second session: spent.
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0",
                                           "delivery-redrive-r1-g0-cont1"]
    assert rec["evidence_handed"] == ["0:judge"]
    assert rec["handed_draws"] == {"0:judge": 1}
    assert rec["handed_refunds"] == ["0:judge@1"]
    assert "in_flight" not in rec
    # The resumes after that find only a handed key: the budget case.
    last = rec["rounds"][-1]["groups"][0]
    assert last["skipped"] == "budget" and "extra_swing" not in last
    assert rec["done"] is True


def test_one_kill_then_a_verdict_drives_the_item_once_more(
        leerie, tmp_path, monkeypatch):
    w = _spent_owner(leerie, tmp_path, monkeypatch)
    _resumes(w, [_kill, _commit_fix])
    rec = w.st.data["delivery_redrive"]
    assert len(w.calls) == 2
    assert rec["items_driven"] == [0]
    assert rec["evidence_handed"] == ["0:judge"]
    assert rec["handed_refunds"] == ["0:judge@1"]
    # The second session was the swing's continuation, not a second swing.
    assert [g.get("extra_swing") for r in rec["rounds"]
            for g in r["groups"] if "skipped" not in g] == [True]
    assert w.calls[1]["sid"] == "delivery-redrive-r1-g0-cont1"
    # A third process finds the key spent and drives nothing.
    rec.pop("done")
    w.st.save()
    _resumes(w, [_kill])
    assert len(w.calls) == 2


def test_a_swing_that_reaches_its_verdict_records_no_refund(
        leerie, tmp_path, monkeypatch):
    w = _spent_owner(leerie, tmp_path, monkeypatch)
    _resumes(w, [_commit_fix])
    rec = w.st.data["delivery_redrive"]
    assert len(w.calls) == 1
    assert rec["evidence_handed"] == ["0:judge"]
    assert rec["handed_draws"] == {"0:judge": 1}
    assert "handed_refunds" not in rec


def test_the_charge_is_on_disk_before_the_session_starts(
        leerie, tmp_path, monkeypatch):
    """The key and its charge are written with `in_flight`, before the
    implementer runs: a kill at the session's first instruction already
    finds them on disk."""
    w = _spent_owner(leerie, tmp_path, monkeypatch)
    seen = {}

    def look(w):
        disk = json.loads((w.st.run_dir / "state.json").read_text())
        seen.update(disk["delivery_redrive"])
        raise Killed()
    w.edits = [look]
    try:
        w.run()
    except Killed:
        pass
    assert seen["evidence_handed"] == ["0:judge"]
    assert seen["in_flight"]["handed"] == [{"key": "0:judge", "n": 1}]


def test_refund_is_once_per_draw(leerie):
    rec = {"evidence_handed": ["0:judge", "1:judge"],
           "handed_draws": {"0:judge": 2, "1:judge": 1}}
    leerie._redrive_refund_handed(rec, [{"key": "0:judge", "n": 2}])
    assert rec == {"evidence_handed": ["1:judge"],
                   "handed_draws": {"0:judge": 1, "1:judge": 1},
                   "handed_refunds": ["0:judge@2"]}
    # The redone draw takes n = 2 again; cut off again, it stays spent.
    got = leerie._redrive_charge_handed(rec, [
        {"kind": "unmet_item", "item_index": 0, "evidence_keys": ["judge"]},
        {"kind": "ci_check", "key": "lint"}])
    assert got == [{"key": "0:judge", "n": 2}]
    leerie._redrive_refund_handed(rec, got)
    assert rec["evidence_handed"] == ["0:judge", "1:judge"]
    assert rec["handed_refunds"] == ["0:judge@2"]


def test_an_already_handed_key_is_not_charged_again(leerie):
    rec = {"evidence_handed": ["0:judge"], "handed_draws": {"0:judge": 1}}
    got = leerie._redrive_charge_handed(rec, [
        {"kind": "unmet_item", "item_index": 0,
         "evidence_keys": ["judge", "falsifier"]}])
    assert got == [{"key": "0:falsifier", "n": 1}]
    assert rec["evidence_handed"] == ["0:falsifier", "0:judge"]
    assert rec["handed_draws"] == {"0:judge": 1, "0:falsifier": 1}
    # Refunding that charge never un-hands the key handed before it.
    leerie._redrive_refund_handed(rec, got)
    assert rec["evidence_handed"] == ["0:judge"]
