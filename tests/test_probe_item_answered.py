"""A required item handed to a delivery re-drive group on a confirmed probe is
answered typed like any item key, and spends its turn only when it was
attempted (DESIGN §8 *Delivery re-drive* rule 1, *A fixer answers every item
key it is handed, typed, and only an attempt spends its turn*, *Handing a
round a target is not attempting it*; #1486, the probe-backed half of #1104
and #1088).

Before this rule an item's probe key (`<item>:falsifier:<digest>`) had no
answer slot, and the only record of an attempt at it was the self-check call
log — where a call naming no file "runs every one". Measured (#1486): one
group was handed 12 to 15 probe-backed items in each of four rounds; its
fixers wrote that they had not worked on them, the first self-check call ran
every file, and leerie recorded nothing untried, counted every item driven
and handed them all back next round as if attempted.

Real path: `_run_delivery_redrive` over the `World` of
`tests/test_delivery_redrive.py` (real git, State, run repository and
self-check), with only `claude_p` and the held-out evaluation stubbed; the
probe is evaluated like a set file, failing until the tree says EXPORTED.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_delivery_redrive import World
from tests.test_falsifier_probe_shown import (ITEMS, PROBE_REL, _row,
                                              _save_probe, _unmet)

UNTOUCHED = "export const a = 1; // FIXED GENERAL\n"
PROBE_FIXED = "export const a = 1; // FIXED GENERAL EXPORTED\n"


def _world(leerie, tmp_path, monkeypatch, *, answers: list[list[dict]],
           texts: list[str | None]) -> World:
    """One held-out set failing (until the tree says FIXED) and item 0 unmet
    on a confirmed, shown probe alone (failing until it says EXPORTED),
    both handed to s1. Each worker call pops the next of `texts` (a tree to
    commit, or None) and of `answers` (its `item_answers`). Its self-check
    log records one call naming no file — the call that "runs every one"."""
    w = World(leerie, tmp_path, n_sets=1, items=ITEMS, unmet=_unmet(),
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.st.data["delivery_gate"]["items"] = [
        _row(_save_probe(w.st.run_dir), lead_sets=[1])]
    w.st.save()
    w.install(monkeypatch)
    w.prompts: list[str] = []
    w.sids: list[str] = []
    fake_eval = leerie._evaluate_acceptance_sets

    async def eval_with_probe(st, caps, tree, sets, label, *, rev="HEAD",
                              confirm=True):
        out = await fake_eval(st, caps, tree, sets, label, rev=rev,
                              confirm=confirm)
        text = w.a_text(rev)
        for s_, r in zip(sets, out):
            if PROBE_REL in s_["defect_files"] and "EXPORTED" not in text:
                r["failing_files"] = [*r["failing_files"], PROBE_REL]
                r["passed"] = False
        return out

    async def fake_claude_p(**kw):
        if kw.get("schema_key") == "ci_reading":
            return {"omitted_line": "", "strict_argv": []}
        assert (kw.get("sid") or "").startswith("delivery-redrive"), kw
        w.prompts.append(kw["user_prompt"])
        w.sids.append(kw["sid"])
        sc = kw.get("selfcheck_dir")
        if sc:
            log = Path(sc) / "run" / "calls.ndjson"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a") as f:
                f.write(json.dumps({"args": [], "subset": [],
                                    "name_filter": None, "rc": 1,
                                    "secs_total": 1.0}) + "\n")
        text = texts.pop(0)
        if text is not None:
            w.write(text)
        return {"status": "complete", "summary": "done",
                "item_answers": answers.pop(0)}
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", eval_with_probe)
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    return w


def _key(leerie, w) -> str:
    return "0:" + leerie._redrive_probe_key(
        w.st.data["delivery_gate"]["items"][0])


def _groups(w) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"] if "skipped" not in g]


def test_an_untouched_probe_item_is_untried_reasked_and_not_driven(
        leerie, tmp_path, monkeypatch):
    """#1486's shape: the group fixes the held-out case beside the probe
    item, never touches the item, runs a self-check call naming no file and
    gives no item answer. Its own session is asked once more, naming the
    probe's key; still unanswered, the group is kept on its real progress,
    but the item is recorded untried, is not counted driven, and its key's
    draw is handed back."""
    w = _world(leerie, tmp_path, monkeypatch,
               answers=[[], [], [], [], [], []],
               texts=[UNTOUCHED, None, None, None, None, None])
    w.run()
    rec = w.st.data["delivery_redrive"]
    key = _key(leerie, w)
    assert key.startswith("0:falsifier:")
    g = _groups(w)[0]
    # The probe item was shown with its answer key.
    assert f'"item_keys": [\n   "{key}"\n  ]' in w.prompts[0]
    # The self-check ran every file: no probe reads untried by its log.
    assert g["selfcheck_calls"][0]["subset"] == []
    # Re-asked precisely, in its own session, before anything was measured.
    assert w.sids[1].endswith("untried1") or "untried" in w.sids[1]
    assert f"`{key}` `not_attempted`, or did not answer" in w.prompts[1]
    assert g["untried_reasks"][0]["items"] == [key]
    assert g["untried_reasks"][0]["probes"] == []
    # Kept on the fixed held-out case; the probe still fails.
    assert not g.get("rolled_back")
    assert g["probes_after"] == {"0": "fail"}
    # Recorded untried, not an attempt: not driven, its draw handed back.
    assert g["untried"]["items"] == [key]
    assert 0 not in rec["items_driven"]
    assert key in g["untried_handed_back"]
    assert f"{key}@1" in rec["handed_refunds"]
    # So the next round is handed it again, as never attempted.
    nxt = [p_ for p_, s_ in zip(w.prompts, w.sids)
           if s_.startswith("delivery-redrive-r2")]
    assert nxt and f'"{key}"' in nxt[0]


def test_cannot_fix_is_an_attempt_and_spends_the_turn(
        leerie, tmp_path, monkeypatch):
    """A fixer that worked on the probe item and could not fix it says so,
    typed: no re-ask, the item is driven, its key stays charged, and the
    reason is kept for a person. The probe still fails: no answer is a
    measurement."""
    ans = [{"item_key": None, "answer": "cannot_fix",
            "reason": "the export form needs a parser it lacks"}]
    w = _world(leerie, tmp_path, monkeypatch, answers=[ans, [], [], []],
               texts=[UNTOUCHED, None, None, None])
    ans[0]["item_key"] = _key(leerie, w)
    w.run()
    rec = w.st.data["delivery_redrive"]
    key = _key(leerie, w)
    g = _groups(w)[0]
    assert "untried_reasks" not in g and "untried" not in g
    assert g["item_answers"] == {key: {
        "answer": "cannot_fix",
        "reason": "the export form needs a parser it lacks"}}
    assert 0 in rec["items_driven"]
    assert key in rec["evidence_handed"]
    assert g["probes_after"] == {"0": "fail"}


def test_fixed_on_a_failing_probe_is_never_a_pass(leerie, tmp_path,
                                                  monkeypatch):
    """Mode 1: answering the probe key `fixed` while the probe still fails
    leaves the item read from its probe — `fail` in the round ledger, and
    unmet at the end."""
    ans = [{"item_key": None, "answer": "fixed"}]
    w = _world(leerie, tmp_path, monkeypatch, answers=[ans, [], [], []],
               texts=[UNTOUCHED, None, None, None])
    ans[0]["item_key"] = _key(leerie, w)
    w.run()
    g = _groups(w)[0]
    assert g["probes_after"] == {"0": "fail"}
    ends = [json.loads(x) for x in (Path(w.st.run_dir) / "rounds.ndjson")
            .read_text().splitlines()]
    end = next(e for e in ends if e.get("event") == "end"
               and e["round"].startswith("delivery re-drive "))
    assert end["items"]["item:0"] == "fail"
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_a_probe_made_to_pass_is_not_handed_back(leerie, tmp_path,
                                                 monkeypatch):
    """A probe key left unanswered whose probe passes on the group's commit
    is no longer untried at the verdict: it was made to pass, whatever its
    answer, so nothing is handed back for it (the same rule as an untried
    probe's, #1088)."""
    w = _world(leerie, tmp_path, monkeypatch, answers=[[], [], [], []],
               texts=[PROBE_FIXED, None, None, None])
    w.run()
    g = _groups(w)[0]
    key = _key(leerie, w)
    assert g["untried"]["items"] == [key]
    assert g["probes_after"] == {"0": "pass"}
    assert key not in (g.get("untried_handed_back") or [])
    assert leerie._redrive_untried_after(g)["items"] == []


# --- What the change must not move (modes 1 and 3) --------------------------

PROBE_ONLY = {"kind": "unmet_item", "key": "item-3", "item_index": 3,
              "by": ["falsifier"],
              "evidence_keys": ["falsifier:abc"],
              "probe": {"file": "p.test.ts", "dir": "d"}}
BOTH = {"kind": "unmet_item", "key": "item-4", "item_index": 4,
        "by": ["falsifier", "judge"],
        "evidence_keys": ["falsifier:def", "judge"],
        "probe": {"file": "q.test.ts", "dir": "d"}}


def test_a_probe_key_is_answered_but_read_only_by_its_probe(leerie):
    """Every key is an answer key; only a reading's is a reading key — what
    the judge alone measures (zero-progress deferral, the ledger's
    `unknown`, the break hand-back's unmeasured sides, `handed_parts`)."""
    assert leerie._redrive_answer_keys(PROBE_ONLY) == ["3:falsifier:abc"]
    assert leerie._redrive_reading_keys(PROBE_ONLY) == []
    assert leerie._redrive_answer_keys(BOTH) == ["4:falsifier:def",
                                                 "4:judge"]
    assert leerie._redrive_reading_keys(BOTH) == ["4:judge"]
    # Mode 1: a probe-only item is no unmeasured side, so a break beside it
    # is handed back exactly as before (#1336).
    assert leerie._redrive_unmeasured_sides([PROBE_ONLY]) == []
    assert leerie._redrive_unmeasured_sides([BOTH]) == ["4:judge"]
    # Mode 1: the ledger reads a kept probe-only item from its probe, never
    # `unknown`; a reading's item stays `unknown` until the judge reads it.
    items = leerie._redrive_group_items(
        [PROBE_ONLY, BOTH], None, {"3": "fail", "4": "pass"},
        {"rolled_back": False})
    assert items["item:3"] == "fail"
    assert items["item:4"] == "unknown"


def test_a_probe_answer_is_no_located_attempt_and_answers_no_ask(leerie):
    """Mode 3: a probe key's answer is never an attempt under the located
    licence (which would settle a red check unclosable sooner), and a
    reading's ask closes on the turn exactly as before: a probe item only
    when its probe passes."""
    located = {**BOTH, "process": True,
               "locations": [{"path": "src/a.ts"}]}
    untried = {"untried": {"items": ["4:judge"]}}
    # Its probe key answered (tried), its reading untried: no attempt.
    assert leerie._redrive_located_attempts(untried, [located]) == []
    assert leerie._redrive_located_attempts(
        {"untried": {"items": ["4:falsifier:def"]}}, [located]) == [located]
    for probe, answered in (("pass", True), ("fail", False)):
        ge = {"probes_after": {"3": probe},
              "untried": {"items": ["3:falsifier:abc"]}}
        leerie._redrive_record_turn(
            ge, [{**PROBE_ONLY, "reading": "r3"}], ())
        assert bool(ge.get("answered")) is answered, probe


def test_untried_after_drops_only_a_passing_probe_key(leerie):
    """Mode 3: a passing probe drops its own key from what is handed back;
    a reading's key of the same item stays untried, and a failing probe's
    key stays."""
    ge = {"untried": {"defects": [], "probes": [],
                      "items": ["3:falsifier:abc", "4:falsifier:def",
                                "4:judge"]},
          "probes_after": {"3": "fail", "4": "pass"}}
    assert leerie._redrive_untried_after(ge)["items"] == [
        "3:falsifier:abc", "4:judge"]


def test_the_note_asks_for_every_key_and_a_reading_bar_only_with_one(
        leerie):
    """The ITEM ANSWERS paragraph is shown for a probe-only item too, with
    `cannot_fix`; the reading's success bar only when a reading key is
    handed."""
    def note(notes):
        return leerie._redrive_note(
            notes, rnd=1, merged=[], held_names=[], defect_shape="",
            selfcheck=None)
    probe_only = note([{**PROBE_ONLY, "item": "x",
                        "evidence": "e", "claimed_by": []}])
    assert "ITEM ANSWERS:" in probe_only and "`cannot_fix`" in probe_only
    assert '"3:falsifier:abc"' in probe_only
    assert "delivery judge reads the item again" not in probe_only
    both = note([{**BOTH, "item": "y", "evidence": "e",
                  "claimed_by": []}])
    assert "delivery judge reads the item again" in both
    # A reading alone names no probe: a probe the fixer may not see is
    # never hinted at.
    reading = note([{**{k: v for k, v in BOTH.items() if k != "probe"},
                     "item": "y", "evidence": "e", "claimed_by": [],
                     "by": ["judge"], "evidence_keys": ["judge"]}])
    assert "ITEM ANSWERS:" in reading and "falsifier" not in reading


def test_the_reask_asks_a_probe_key_for_the_change_its_probe_needs(leerie):
    text = leerie._untried_target_reask_note(
        {"defects": [], "probes": [], "items": ["3:falsifier:abc"]})
    assert "`3:falsifier:abc` `not_attempted`, or did not answer" in text
    assert "makes its probe pass" in text
    assert "`cannot_fix`" in text
    assert "falsifier…" not in leerie._untried_target_reask_note(
        {"defects": [], "probes": [], "items": ["3:judge"]})


def test_the_schema_offers_cannot_fix(leerie):
    props = leerie.SCHEMAS["implementer"]["properties"]["item_answers"]
    assert props["items"]["properties"]["answer"]["enum"] == [
        "fixed", "not_attempted", "cannot_fix", "contested_reading",
        "in_run_test"]
