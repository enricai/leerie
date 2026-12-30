"""A required item handed to a delivery re-drive group on a reading — the
delivery judge's, not a probe the fixer can run — is answered typed, measured
by the judge's re-read on the group's own commit, and spends its turn only
when it was attempted (DESIGN §8 *Delivery re-drive* rule 1, *A fixer answers
every item it is handed on a reading, typed, and only an attempt spends its
turn*; rule 4; §14 *A round names every target it was handed*; #1104).

Before this rule such an item had no typed answer and no measurement in the
keep decision: a group kept on any other progress counted it driven and kept
its key charged even when its fixer wrote that it did not touch it; a group
handed only such items had nothing measured and was kept unread; and the
round ledger read `item:<n>` from the item's probe alone.

Real path: `_run_delivery_redrive` over the `World` of
`tests/test_delivery_redrive.py` (real git, State, run repository and
self-check), with only `claude_p`, the held-out evaluation and the delivery
judge's model call (`_delivery_judge_unmet`) stubbed.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_delivery_redrive import DEFECT, World, _git

ITEM = {"item": "a does X", "span": "S1", "verifiability": "tree"}


def _world(leerie, tmp_path, monkeypatch, *, n_sets: int,
           replies: list[dict]) -> World:
    """Item 0 read unmet by the judge alone, claimed by s1. Each re-drive
    drive pops the next of `replies`: `{"text": <src/a.ts to commit, or
    None>, "answers": <item_answers>}`. The judge reads item 0 met exactly
    when the tree it is shown says ITEM."""
    w = World(leerie, tmp_path, n_sets=n_sets, items=[ITEM],
              unmet=[{"item_index": 0, "item": ITEM["item"],
                      "evidence": "X is never done", "by": ["judge"]}],
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "item": ITEM["item"], "verdict": "unmet",
         "by": ["judge"]}]
    w.st.save()
    w.install(monkeypatch)
    w.prompts: list[str] = []
    w.sids: list[str] = []
    w.judged: list[str] = []

    async def fake_claude_p(**kw):
        assert (kw.get("sid") or "").startswith("delivery-redrive"), kw
        w.prompts.append(kw["user_prompt"])
        w.sids.append(kw["sid"])
        r = replies.pop(0)
        if r.get("text") is not None:
            w.write(r["text"])
        return {"status": "complete", "summary": "done",
                "item_answers": r.get("answers") or []}

    async def fake_judge(task, its, staging, st, caps, models, efforts,
                         phase_label, **kw):
        text = (Path(staging) / "src" / "a.ts").read_text()
        w.judged.append(text)
        return ([] if "ITEM" in text else
                [{"item_index": 0, "item": ITEM["item"],
                  "evidence": "X is still never done"}]), 1, None
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    # A re-ask resumes the drive's own session (`_clean_tree_reasker`).
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    return w


def _ledger_ends(w) -> dict[str, dict]:
    path = Path(w.st.run_dir) / "rounds.ndjson"
    return {e["round"].rsplit(" ", 1)[1]: e for e in map(json.loads,
                                       path.read_text().splitlines())
            if e.get("event") == "end"
            and e["round"].startswith("delivery re-drive ")}


def _groups(w) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"] if "skipped" not in g]


def test_the_helpers_read_only_typed_answers_to_handed_reading_keys(leerie):
    """An item note's answer keys are every one of its evidence keys, its
    probe's too (#1486), and its reading keys those that are not a probe's;
    only an answer to a handed key, of the five kinds, is kept;
    `not_attempted` and no answer are untried."""
    live = [{"kind": "unmet_item", "item_index": 5,
             "evidence_keys": ["falsifier:abc", "judge"]},
            {"kind": "unmet_item", "item_index": 6,
             "evidence_keys": ["falsifier:def"]},
            {"kind": "unmet_item", "item_index": 7,
             "evidence_keys": ["judge", "untouched_paths"]},
            {"kind": "solution_defect", "key": "solution-defect-1"}]
    assert [leerie._redrive_answer_keys(n) for n in live] == [
        ["5:falsifier:abc", "5:judge"], ["6:falsifier:def"],
        ["7:judge", "7:untouched_paths"], []]
    assert [leerie._redrive_reading_keys(n) for n in live] == [
        ["5:judge"], [], ["7:judge", "7:untouched_paths"], []]
    got = leerie._redrive_item_answers([
        {"item_key": "5:judge", "answer": "fixed", "reason": " "},
        {"item_key": "5:judge", "answer": "not_attempted"},
        {"item_key": "6:falsifier:def", "answer": "fixed"},
        {"item_key": "6:falsifier:zzz", "answer": "fixed"},
        {"item_key": "7:judge", "answer": "contested_reading",
         "reason": "the task scopes X to b"},
        {"item_key": "7:untouched_paths", "answer": "made_up"},
        "junk"], live)
    assert got == {"5:judge": {"answer": "fixed"},
                   "6:falsifier:def": {"answer": "fixed"},
                   "7:judge": {"answer": "contested_reading",
                               "reason": "the task scopes X to b"}}
    assert leerie._redrive_untried_item_keys(live, got) == [
        "5:falsifier:abc", "7:untouched_paths"]
    assert leerie._redrive_untried_item_keys(
        live, {**got, "5:judge": {"answer": "not_attempted"}}) == [
        "5:falsifier:abc", "5:judge", "7:untouched_paths"]


def test_an_item_not_attempted_beside_fixed_work_is_handed_back(
        leerie, tmp_path, monkeypatch):
    """#1104 run B's shape: the group is handed the judge-read item beside
    other work (a failing held-out case), fixes only the other work and
    answers the item `not_attempted`. Its own session is asked once more to
    attempt it before its commit is measured (#1088's untried-target
    re-ask); still untried, the group is kept on its real progress, but the
    item is not counted driven, its key's draw is handed back, and the
    ledger does not read the item from anything but its verdict. The next
    round is handed it again and attempts it."""
    w = _world(leerie, tmp_path, monkeypatch, n_sets=1, replies=[
        {"text": "export const a = 1; // FIXED\n",
         "answers": [{"item_key": "0:judge", "answer": "not_attempted"}]},
        {"text": None,
         "answers": [{"item_key": "0:judge", "answer": "not_attempted"}]},
        {"text": "export const a = 1; // FIXED ITEM\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    w.run()
    rec = w.st.data["delivery_redrive"]
    g1, g2 = _groups(w)
    # Round 1 was shown the item with its key and the success bar.
    assert '"item_keys": [\n   "0:judge"\n  ]' in w.prompts[0]
    assert "ITEM ANSWERS:" in w.prompts[0]
    # Its own session was re-asked for the untried item key, once.
    assert w.sids[1] == w.sids[0] + "-untried1"
    assert w.prompts[1].startswith("Before anything you committed is measured")
    assert "`0:judge`" in w.prompts[1] and "`item_answers`" in w.prompts[1]
    [asked] = g1["untried_reasks"]
    assert asked["items"] == ["0:judge"]
    assert asked["item_answers"] == {"0:judge": {"answer": "not_attempted"}}
    # Kept on the held-out case it fixed; the item it left untouched is
    # handed back, not driven, and the group attempted something.
    assert not g1.get("rolled_back") and g1["fixed"] == [f"1:{DEFECT}"]
    assert g1["item_answers"] == {"0:judge": {"answer": "not_attempted"}}
    assert g1["untried"] == {"defects": [], "probes": [],
                             "items": ["0:judge"]}
    assert g1["untried_handed_back"] == ["0:judge"]
    assert "zero_progress_deferred_items" not in g1
    # The next round was handed it again, attempted it, and the judge's
    # read on its own commit found it met: kept.
    assert "a does X" in w.prompts[2] and len(w.prompts) == 3
    assert g2["item_answers"] == {"0:judge": {"answer": "fixed"}}
    assert "untried" not in g2 and "untried_reasks" not in g2
    assert g2["zero_progress_deferred_items"] == [0]
    assert g2["items_judged"] is True and "items_refound" not in g2
    assert not g2.get("rolled_back")
    # One draw of the key was handed back (round 1's); round 2's stands.
    assert rec["handed_refunds"] == ["0:judge@1"]
    assert rec["handed_draws"]["0:judge"] == 1
    assert rec["evidence_handed"] == ["0:judge"]
    assert rec["items_driven"] == [0]
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    # The ledger reads the item `unknown` at each kept group's end: no
    # check reads the judge's reading on the group's commit before then.
    ends = _ledger_ends(w)
    assert ends["r1g0"]["items"]["item:0"] == "unknown"
    assert ends["r2g0"]["items"]["item:0"] == "unknown"


def test_a_group_handed_only_a_reading_is_judged_and_rolled_back_when_it_stays_unmet(
        leerie, tmp_path, monkeypatch):
    """A group handed only the judge-read item has nothing a test measures:
    its keep waits for the judge's read of the item on its own commit,
    right after it. Read unmet again, it fixed nothing and is rolled back,
    so its hedge never ships."""
    w = _world(leerie, tmp_path, monkeypatch, n_sets=0, replies=[
        {"text": "export const a = 1; // hedge\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]},
        {"text": "export const a = 1; // hedge again\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    start = _git(w.staging, "rev-parse", "HEAD")
    start_text = w.a_text("HEAD")
    w.run()
    groups = _groups(w)
    assert len(groups) == 2
    for g in groups:
        assert g["zero_progress_deferred_items"] == [0]
        assert g["items_judged"] is True and g["items_refound"] == [0]
        assert g["rolled_back"] is True and g["zero_progress"] is True
        assert g["rollback_reason"] == (
            "it fixed no failing case it could be measured on, and the "
            "delivery judge's read on its commit found again every part of "
            "the item(s) it was handed on a reading: item(s) 0")
    # Each was read on its own commit, not only at the round's end.
    assert any("// hedge\n" in t for t in w.judged)
    assert any("hedge again" in t for t in w.judged)
    assert _git(w.staging, "rev-parse", "HEAD") == start
    assert w.a_text("HEAD") == start_text


def test_a_group_that_commits_without_trying_its_reading_leaves_it_open(
        leerie, tmp_path, monkeypatch):
    """A group handed only the judge-read item commits something else and
    answers it `not_attempted`, again when re-asked: the item's key goes
    back (#1088's rule over #1104's typed record), its reading is not
    answered, and the judge's re-read of its commit rolls it back. The next
    round attempts it and is kept. Both rounds ran their worker, so both
    draws stand (#1285)."""
    w = _world(leerie, tmp_path, monkeypatch, n_sets=0, replies=[
        {"text": "export const a = 1; // hedge\n",
         "answers": [{"item_key": "0:judge", "answer": "not_attempted"}]},
        {"text": None, "answers": []},
        {"text": "export const a = 1; // ITEM\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    w.run()
    rec = w.st.data["delivery_redrive"]
    g1, g2 = _groups(w)
    assert len(g1["untried_reasks"]) == 1 and len(w.prompts) == 3
    assert g1["untried"]["items"] == ["0:judge"]
    assert g1["untried_handed_back"] == ["0:judge"]
    assert g1["rolled_back"] is True and "answered" not in g1
    assert not g2.get("rolled_back")
    assert rec["handed_refunds"] == ["0:judge@1"]
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_group_handed_only_a_reading_is_kept_when_the_judge_reads_it_met(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, n_sets=0, replies=[
        {"text": "export const a = 1; // ITEM\n",
         "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    [g] = _groups(w)
    assert g["zero_progress_deferred_items"] == [0]
    assert g["items_judged"] is True and "items_refound" not in g
    assert not g.get("rolled_back") and g["zero_progress"] is False
    assert _git(w.staging, "rev-parse", "HEAD") != start
    assert w.a_text("HEAD") == "export const a = 1; // ITEM"
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert w.st.data["delivery_redrive"]["items_driven"] == [0]
    assert not w.st.data["delivery_redrive"].get("handed_refunds")


def test_unfixed_groups_need_every_deferred_judgment_to_find_it_again(leerie):
    """`_redrive_unfixed_groups`: a group waiting on both defects and items
    fixed nothing only when both judgments are made and found every one
    again; an unread item judgment decides nothing."""
    def g(gi, **kw):
        return {"group": gi, "pre_sha": f"p{gi}", "post_sha": f"q{gi}", **kw}
    rec = {"rounds": [{"round": 1, "groups": [
        g(0, zero_progress_deferred_items=[0], items_judged=True,
          items_refound=[0]),
        g(1, zero_progress_deferred_items=[0, 1], items_judged=True,
          items_refound=[0]),
        g(2, zero_progress_deferred_items=[0]),
        g(3, zero_progress_deferred=["k"], defects_judged=True,
          defects_refound=["k"], zero_progress_deferred_items=[0]),
        g(4, zero_progress_deferred=["k"], defects_judged=True,
          defects_refound=["k"], zero_progress_deferred_items=[0],
          items_judged=True, items_refound=[0]),
        g(5, zero_progress_deferred=["k"], defects_judged=True,
          defects_refound=[], zero_progress_deferred_items=[0],
          items_judged=True, items_refound=[0])]}]}
    got = leerie._redrive_unfixed_groups(rec)
    assert [ge["group"] for _r, _g, ge in got] == [0, 4]


# A group is measured against the parts of the item it was handed, never the
# whole item (DESIGN §8 *Delivery re-drive* rule 4; #1160).

def _part(path: str, quote: str) -> dict:
    return {"requirement": "r", "kind": "static",
            "cites": [{"path": path, "line_start": 1, "line_end": 1,
                       "quote": quote}]}


def _cited_world(leerie, tmp_path, monkeypatch, *, handed: list[dict],
                 after: list[dict], fixed: list[int],
                 replies: list[dict]) -> World:
    """Item 0 read unmet with the cited parts `handed`; every re-read of it
    reads it unmet again, citing the parts `after`, and shows met (by a
    majority, cited) exactly the handed part entries it is asked
    (`handed`, numbered after the item's one declared entry) at the handed
    positions in `fixed`."""
    w = _world(leerie, tmp_path, monkeypatch, n_sets=0, replies=replies)
    w.st.data["delivery_gate"]["items"][0]["judge"] = {"unmet_parts": handed}
    w.st.save()
    w.asked: list[dict] = []

    async def fake_judge(task, its, staging, st, caps, models, efforts,
                         phase_label, **kw):
        w.judged.append((Path(staging) / "src" / "a.ts").read_text())
        w.asked.append(dict(kw.get("handed") or {}))
        if kw.get("item_details") is not None:
            hs = [1 + j for j in range(len((kw.get("handed") or {})
                                           .get(0) or []))]
            kw["item_details"][0] = {
                "unmet_parts": list(after), "samples": 3,
                **({"handed_met": [1 + j for j in fixed]} if hs else {})}
        return [{"item_index": 0, "item": ITEM["item"],
                 "evidence": "still unmet elsewhere"}], 1, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    return w


def test_a_group_that_removed_every_handed_part_is_kept_though_the_item_stays_unmet(
        leerie, tmp_path, monkeypatch):
    """#1160's shape: an item naming a class of work ("remove every unused
    X") is handed on the judge's reading of two parts. The group removes
    both; the read on its commit, asked each handed part by number, shows
    both met, and finds the item unmet only on a part it was never handed.
    It made progress: kept, its commit stays, and nothing is refound."""
    handed = [_part("src/a.ts", "OLD_ONE"),
              _part("messages/en.json", '"oldKey": "Old"')]
    w = _cited_world(
        leerie, tmp_path, monkeypatch, handed=handed,
        after=[_part("src/b.ts", "export const unusedOther")],
        fixed=[0, 1],
        replies=[{"text": "export const a = 1; // removed both\n",
                  "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    g = _groups(w)[0]
    assert g["handed_parts"] == {"0": handed}
    assert {0: handed} in w.asked
    assert g["zero_progress_deferred_items"] == [0]
    assert g["items_judged"] is True and "items_refound" not in g
    assert not g.get("rolled_back") and g["zero_progress"] is False
    assert _git(w.staging, "rev-parse", "HEAD") != start
    assert w.a_text("HEAD") == "export const a = 1; // removed both"


def test_a_group_whose_handed_parts_still_hold_is_rolled_back_though_the_read_cites_other_lines(
        leerie, tmp_path, monkeypatch):
    """#1382's shape: the read after the group cites none of the lines the
    group was handed — a read samples, and on a broad item cites other
    instances — and, asked each handed part by number, shows none met
    (it answers some `unmet` and leaves the rest). The group fixed nothing
    it was handed: rolled back, whatever lines the read happened to
    cite."""
    w = _cited_world(
        leerie, tmp_path, monkeypatch,
        handed=[_part("src/a.ts", "OLD_ONE"),
                _part("messages/en.json", '"oldKey": "Old"')],
        after=[_part("src/b.ts", "export const unusedOther"),
               _part("src/c.ts", "export const unusedThird")],
        fixed=[],
        replies=[{"text": "export const a = 1; // hedge\n",
                  "answers": [{"item_key": "0:judge",
                               "answer": "contested_reading",
                               "reason": "already fixed"}]},
                 {"text": "export const a = 1; // hedge again\n",
                  "answers": [{"item_key": "0:judge",
                               "answer": "contested_reading",
                               "reason": "already fixed"}]}])
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    g = _groups(w)[0]
    assert g["items_refound"] == [0]
    assert g["rolled_back"] is True and g["zero_progress"] is True
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_group_that_fixed_one_of_two_handed_parts_is_kept(
        leerie, tmp_path, monkeypatch):
    """The parts disagree: one handed part is shown met, the other not. A
    part fixed is progress: kept."""
    w = _cited_world(
        leerie, tmp_path, monkeypatch,
        handed=[_part("src/a.ts", "OLD_ONE"),
                _part("messages/en.json", '"oldKey": "Old"')],
        after=[_part("src/a.ts", "OLD_ONE")], fixed=[1],
        replies=[{"text": "export const a = 1; // fixed one\n",
                  "answers": [{"item_key": "0:judge", "answer": "fixed"}]}])
    w.run()
    g = _groups(w)[0]
    assert g["items_judged"] is True and "items_refound" not in g
    assert not g.get("rolled_back")


def test_read_parts_are_the_latest_reads_unmet_parts(leerie):
    """`_redrive_read_parts` over inputs that disagree: the re-check's parts
    over detection's when it has one, detection's otherwise, none for a met
    row."""
    def part(q):
        return {**_part("src/a.ts", q), "fails": ["x"]}
    row = {"verdict": "unmet", "judge": {"unmet_parts": [part("OLD")]},
           "redrive_recheck": {"unmet_parts": [part("NEW")]}}
    assert leerie._redrive_read_parts(row) == [_part("src/a.ts", "NEW")]
    assert leerie._redrive_read_parts(
        {"verdict": "unmet", "judge": {"unmet_parts": [part("OLD")]}}) == [
        _part("src/a.ts", "OLD")]
    assert leerie._redrive_read_parts({**row, "verdict": "met"}) == []
