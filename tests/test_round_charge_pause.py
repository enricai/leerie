"""A round leerie's own account pause cut off is not charged (DESIGN §13 *An
account pause is not charged*; issue #639).

The refund-once bound (#505, #544) exists for a crash the round may cause
every time. A rate limit, an exhausted credit balance and an expired login
are the account's standing: leerie stops the run itself, and the rounds it
cut off are handed back however often it happens — even after a crash used
their once. A crash keeps the bound.

Driven for real: `main()`'s own exit arms (only `_orchestrate` stubbed, to
draw a real round on the run's `State` and then pause), and the real
delivery re-drive loop and its real undo, with the state written to and
read back from disk at every resume.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys

import pytest

# The real git repo, stub `claude` and clean state root `main()` needs.
from tests.test_main_exception_arms import repo  # noqa: F401
from tests.test_round_charge_refund import _delivery, _disk, _reload_world

COUNTER = ["redrive_rounds", "s1"]


# --- main()'s pause arms ------------------------------------------------------

def _pause_after_a_crash_used_the_once(leerie, exc, owner: list):
    """An `_orchestrate` that does what the measured run did: a round drawn,
    cut off by a crash and handed back once by the load, redrawn (the same
    count: the same round), then cut off by leerie's own pause. `owner`
    gets `main()`'s `State`, whose lock the test releases to resume."""
    async def _orchestrate(args, caps, leerie_dir, st, *a, **kw):
        owner.append(st)
        leerie._consume_redrive(st, "s1")
        leerie._refund_open_round_charges(st)     # the crash's one refund
        assert st.data["redrive_rounds"] == {"s1": 0}
        assert leerie._consume_redrive(st, "s1") == 1
        raise exc
    return _orchestrate


@pytest.mark.parametrize("exc_name,reason", [
    ("login", "login"),
    ("rate_limit", "rate_limit"),
    ("out_of_credits", "out_of_credits"),
])
def test_main_hands_back_a_round_its_pause_cut_off_uncounted(
        leerie, monkeypatch, repo, exc_name, reason):
    exc = {
        "login": leerie.TerminalAuthFailure("OAuth session expired"),
        "rate_limit": leerie.RateLimitedExit(None, "rate limited"),
        "out_of_credits": leerie.RateLimitedExit(
            None, "out of credits", out_of_credits=True),
    }[exc_name]
    # The rate-limit arm sleeps and re-execs; the test reads what it saved.
    monkeypatch.setattr(leerie, "_sleep_then_reexec",
                        lambda st, wait, reason: 130)
    run_id = f"pause-{exc_name}"
    monkeypatch.setattr(sys, "argv",
                        ["leerie", "a trivial task", "--run-id", run_id])
    owner: list = []
    monkeypatch.setattr(leerie, "_orchestrate",
                        _pause_after_a_crash_used_the_once(leerie, exc, owner))
    with pytest.raises(SystemExit):
        leerie.main()
    owner[0].release_lock()     # the paused process is gone
    run_dir = repo / ".leerie" / "runs" / run_id
    ident = leerie._redrive_draw_id("s1", 1)
    saved = json.loads((run_dir / "state.json").read_text())
    assert saved["redrive_rounds"] == {"s1": 1}
    assert saved["round_charges"][ident]["paused"] == reason

    st = leerie.State(repo / ".leerie", run_id, repo_root=repo)
    assert st.load()
    # The pause did not count: the round is back, and the once the crash
    # used is the only one recorded.
    assert st.data["redrive_rounds"] == {"s1": 0}
    assert "round_charges" not in st.data
    assert list(st.data["round_refunds"]) == [ident]
    st.release_lock()


def test_a_crash_after_the_once_still_keeps_the_round_spent(leerie,
                                                            tmp_path):
    """The bound stays for a crash: the same history with an unmarked
    record — a crash, not a pause — leaves the round spent."""
    st = leerie.State(tmp_path / "state", "run-crash")
    st.data = {}
    st.save()
    leerie._consume_redrive(st, "s1")
    leerie._refund_open_round_charges(st)
    leerie._consume_redrive(st, "s1")
    st.save()
    st.release_lock()
    st = leerie.State(tmp_path / "state", "run-crash")
    assert st.load()
    assert st.data["redrive_rounds"] == {"s1": 1}
    st.release_lock()


# --- the real delivery re-drive loop -----------------------------------------

def _pause_like_main(leerie, w, reason):
    """What `main()`'s pause arm does with the run's state before it exits."""
    leerie._mark_round_charges_paused(w.st, reason)
    w.st.save()


def test_a_delivery_round_cut_off_by_pauses_every_time_is_never_charged(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: the same delivery round cut off by leerie's own
    rate-limit pause on resumes in a row. Each resume finds the round's
    count handed back and the same round continued on the commits the
    pause left (#884; DESIGN §6 *A delivery re-drive group leerie's own
    account pause cut off is continued*); nothing is recorded against its
    once, so a crash after still gets its refund."""
    w, log, _killed = _delivery(leerie, tmp_path, monkeypatch)

    def rev(r: str) -> str:
        return subprocess.run(["git", "rev-parse", r], cwd=w.staging,
                              capture_output=True, text=True).stdout.strip()
    pre = rev("HEAD")
    halves: list[str] = []

    def paused(w_):
        w_.write(f"export const a = 1; // half done {len(halves)}\n", "half")
        raise leerie.RateLimitedExit(None, "rate limited")

    for _ in range(3):
        w.edits = [paused]
        with pytest.raises(leerie.RateLimitedExit):
            w.run()
        halves.append(rev("HEAD"))
        assert w.st.data["redrive_rounds"] == {"s1": 1}
        _pause_like_main(leerie, w, "rate_limit")
        assert _disk(w.st)["delivery_redrive"]["in_flight"]["paused"] \
            == "rate_limit"
        _reload_world(leerie, w, tmp_path)
        assert w.st.data["redrive_rounds"] == {"s1": 0}
        assert "round_refunds" not in w.st.data

    w.edits = [lambda w_: w_.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert "in_flight" not in rec and rec["done"]
    # Every pause's commit kept, each continuation on the last one.
    assert [rev(f"HEAD~{k}") for k in (1, 2, 3, 4)] == [*reversed(halves),
                                                        pre]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert "FIXED" in w.a_text("HEAD")
    w.st.release_lock()


def test_a_delivery_group_cut_off_by_a_pause_hands_its_keys_back_every_time(
        leerie, tmp_path, monkeypatch):
    """The group's evidence-key charge (#544) follows its round: a pause
    hands the key back on every resume and records nothing against its
    once — even after a crash used it."""
    w, _log, _killed = _delivery(leerie, tmp_path, monkeypatch)
    pre = subprocess.run(["git", "rev-parse", "HEAD"], cwd=w.staging,
                         capture_output=True, text=True).stdout.strip()
    # A crash already used the key's once.
    rec = {"evidence_handed": [], "handed_refunds": ["0:judge@1"],
           "handed_draws": {"0:judge": 0}}
    w.st.data["delivery_redrive"] = rec
    w.st.data["redrive_rounds"] = {"s1": 1}   # an earlier round, decided
    for _ in range(2):
        handed = leerie._redrive_charge_handed(rec, [
            {"kind": "unmet_item", "item_index": 0,
             "evidence_keys": ["judge"]}])
        assert handed == [{"key": "0:judge", "n": 1}]
        rec["in_flight"] = {"pre_sha": pre, "round": 2, "group": 0,
                            "handed": handed}
        rec["in_flight"]["charge"] = leerie._charge_round(w.st, [COUNTER])
        w.st.data["delivery_redrive"] = rec
        _pause_like_main(leerie, w, "login")
        _reload_world(leerie, w, tmp_path)
        assert asyncio.run(leerie._resolve_in_flight_redrive(
            w.dir, w.st, w.caps, {}, {}, w.staging))
        for got in (w.st.data, _disk(w.st)):
            assert got["redrive_rounds"] == {"s1": 1}
            dr = got["delivery_redrive"]
            assert "in_flight" not in dr
            assert dr["evidence_handed"] == []
            assert dr["handed_draws"] == {"0:judge": 0}
            assert dr["handed_refunds"] == ["0:judge@1"]
            assert "round_refunds" not in got
        rec = w.st.data["delivery_redrive"]
    w.st.release_lock()


# --- the announcement ----------------------------------------------------------

def test_a_resumes_repeated_loads_announce_a_hand_back_once(leerie, tmp_path,
                                                            capsys):
    """A resume loads `state.json` four times before it writes; the
    hand-back each load replays is logged once per owner."""
    st = leerie.State(tmp_path / "state", "run-log")
    st.data = {}
    st.save()
    leerie._consume_redrive(st, "s1")
    st.release_lock()
    st = leerie.State(tmp_path / "state", "run-log")
    capsys.readouterr()
    for _ in range(4):
        assert st.load()
        assert st.data["redrive_rounds"] == {"s1": 0}
    out = capsys.readouterr()
    lines = [ln for ln in (out.out + out.err).splitlines()
             if "its charge is handed back" in ln]
    assert len(lines) == 1, lines
    st.release_lock()
