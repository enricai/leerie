"""A re-drive fixer that withholds its probe fix is re-asked to commit it
(DESIGN §8 *Delivery re-drive* rule 4; #930).

A fixer handed a confirmed probe that can only pass by breaking a case an
existing test pins may revert, commit nothing and object
`breaks_existing_test`. Before #930 that round went through as any round
that committed nothing: the contradiction judge, which reads only a break a
commit made, was never asked, and the item ended unmet on the fixer's word.
Now its own session is re-asked, in the same round, and what it commits is
measured and judged like any group's commit.

Drives the real `_run_delivery_redrive` over the real git repository and
pytest of tests/test_shown_probe_contest.py's `World` (the probe re-run in
the held-out sandbox, B*, the pinned-break measurement, the contradiction
judge). Only workers are stubbed: `claude_p` plays the implementer and its
re-ask (told apart by `resume_session`) and the objection judge, and the
intent resolver
`_contradiction_intent`. Synthetic placeholders only."""
from __future__ import annotations

import asyncio

from tests.conftest import attempted_handed_targets
from tests.test_shown_probe_contest import (  # noqa: F401
    HONEST, IRRECONCILABLE, PIN_ID, PIN_REL, PROBE_REL, World, _groups,
    _irreconcilable, _quiet_host)

BREAKS = {"probe_test_file": PROBE_REL, "kind": "breaks_existing_test",
          "reason": "passing it breaks an existing test, so I reverted"}
WRONG = {"probe_test_file": PROBE_REL, "kind": "contradicts_task",
         "reason": "the probe asks what the task forbids"}


def _drive(leerie, w: World, monkeypatch, *, first: dict,
           commit_first: bool = False) -> tuple[dict, list[dict]]:
    """Run the re-drive. The first call of each round answers `first`
    (committing HONEST when `commit_first`); a re-ask (a resumed session)
    commits HONEST and reports complete."""
    seen: list[dict] = []
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    # The judge calls the break irreconcilable: a verdict it gave, which
    # contests (an `unsettled` no judge gave would not: #1533).
    _irreconcilable(leerie, monkeypatch, w)

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "contradiction_judge":
            return IRRECONCILABLE
        if kw["schema_key"] == "probe_objection_judge":
            # A `contradicts_task` objection to a probe still failing is
            # ruled on (DESIGN §8 *A probe is evidence only while its
            # failure shows its deviation*): `World`'s judge overrules it.
            w.judged.append(kw["user_prompt"])
            return w.ruling(kw["user_prompt"])
        assert kw["schema_key"] == "implementer", kw["schema_key"]
        seen.append({"sid": kw["sid"], "resume": kw.get("resume_session"),
                     "prompt": kw["user_prompt"]})
        if kw.get("resume_session") or commit_first:
            w.commit({"calc.py": HONEST})
            if kw.get("resume_session"):
                return attempted_handed_targets(
                    kw, {"status": "complete", "summary": "committed"})
        # It ran the probe through its self-check before objecting (#1088).
        return attempted_handed_targets(
            kw, {"status": "failed", "summary": "reverted", **first})

    async def no_intent(*_a, **_k):
        return None
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_contradiction_intent", no_intent)
    asyncio.run(leerie._run_delivery_redrive(
        w.st.run_dir, w.st, w._caps(), {"implementer": "sonnet"},
        {"implementer": "low"}))
    return w.st.data["delivery_redrive"], seen


def test_a_withheld_probe_fix_is_reasked_and_its_break_judged(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    rec, seen = _drive(leerie, w, monkeypatch,
                       first={"probe_objections": [BREAKS]})
    # The same session, re-asked once in round 1 — no second round needed.
    assert [(c["sid"], c["resume"]) for c in seen] == [
        ("delivery-redrive-r1-g0", None),
        ("delivery-redrive-r1-g0-probe1", "sess-1")]
    assert seen[1]["prompt"].startswith(
        f"You committed nothing: HEAD is still {w.head[:12]}.")
    assert f"`{PROBE_REL}`" in seen[1]["prompt"]
    [g] = _groups(rec)
    [asked] = g["withheld_probe_reasks"]
    assert asked["probes"] == [PROBE_REL]
    assert asked["post_sha"] not in ("", w.head)
    # The committed attempt was measured and its break judged.
    assert g["probes_after"] == {"0": "pass"}
    [v] = rec["contradiction_verdicts"]
    assert (v["item_index"], v["file"], v["probe_test_file"]) == (
        0, PIN_REL, PROBE_REL)
    assert PIN_ID in v["case"]
    [c] = rec["contested_probes"]
    assert (c["item_index"], [t["file"] for t in c["tests"]]) == (0, [PIN_REL])
    assert g["rolled_back"] is True
    # One round's charge, nothing skipped for budget.
    assert g["charge_draws"] == [{"path": ["redrive_rounds", "s1"], "n": 1}]
    assert rec["items_budget_skipped"] == []
    # The item ends on the measured, judged conflict.
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    assert any(r.startswith(f"item 0: its falsifier probe {PROBE_REL} "
                            "conflicts with existing tests")
               for r in w.st.data["outcome_reasons"])


def test_a_probe_objected_to_as_wrong_is_not_reasked(
        leerie, tmp_path, monkeypatch):
    """`contradicts_task` licenses an empty commit, even beside a
    `breaks_existing_test` objection to the same probe."""
    w = World(leerie, tmp_path)
    rec, seen = _drive(leerie, w, monkeypatch,
                       first={"probe_objections": [BREAKS, WRONG]})
    assert all(c["resume"] is None for c in seen)
    assert not any(g.get("withheld_probe_reasks") for g in _groups(rec))
    assert rec["contradiction_verdicts"] == []


def test_a_committed_round_with_an_objection_is_not_reasked(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    rec, seen = _drive(leerie, w, monkeypatch,
                       first={"probe_objections": [BREAKS]},
                       commit_first=True)
    assert [(c["sid"], c["resume"]) for c in seen] == [
        ("delivery-redrive-r1-g0", None)]
    [g] = _groups(rec)
    assert "withheld_probe_reasks" not in g
    assert [c["item_index"] for c in rec["contested_probes"]] == [0]


def test_withheld_probes_reads_only_typed_fields(leerie):
    other = "falsify_probe/test_other.py"
    objs = [BREAKS, {**BREAKS, "probe_test_file": other}, WRONG]
    # PROBE_REL is also objected to as wrong; only `other` is withheld.
    assert leerie._redrive_withheld_probes(objs, moved=False) == [other]
    assert leerie._redrive_withheld_probes(objs, moved=True) == []
    assert leerie._redrive_withheld_probes([BREAKS], moved=False) == [
        PROBE_REL]
    assert leerie._redrive_withheld_probes([WRONG], moved=False) == []


def _note(leerie, notes: list[dict]) -> str:
    return leerie._redrive_note(notes, rnd=1, merged=[],
                                held_names=[], defect_shape="",
                                selfcheck=None)


def test_a_keep_passing_note_beside_a_probe_says_the_trade_is_judged(leerie):
    probe = {"kind": "unmet_item", "item": "x", "evidence": "e",
             "item_index": 0,
             "probe": {"test_file": PROBE_REL, "failing_case": "c",
                       "failing_assertion": "a", "why_it_fails": "w"}}
    ctl = {"kind": "control_regression", "key": "k", "test": "k",
           "detail": "an earlier re-drive attempt broke this existing test "
                     "(confirmed against the tree before it) and was "
                     "reverted. Keep it passing."}
    trade = ("An existing test listed above as a control_regression to keep "
             "passing is no exception: if a probe can pass only by changing "
             "what that test pins, commit the probe's change anyway")
    with_ctl = _note(leerie, [probe, ctl])
    assert trade in with_ctl
    assert trade not in _note(leerie, [probe])
    # It follows the probe rule, in the PROBES paragraph.
    assert with_ctl.index("PROBES:") < with_ctl.index(trade)
