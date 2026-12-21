"""The read after a delivery re-drive group answers each part the group was
handed by its number (DESIGN §8 *Delivery re-drive* rule 4; #1382).

Before this rule a handed part counted as found again only when the fresh
read happened to cite the same path and quote. A read samples: on an item
naming a class of work, two reads of one tree cite different instances. In
one paused run two groups whose commits touched none of the 28 and 32 lines
they were handed were kept as progress and charged, because the read after
each cited other lines.

Real `_delivery_judge_unmet` over a real git tree; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,  # noqa: E402
                          _delivery_tree)
from tests.conftest import per_repo  # noqa: E402
from tests.test_unshown_cite_no_verdict import CODE, _record, _tree  # noqa: E402

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet"}
EFFORTS = {"delivery_judge": "medium", "delivery_enumerator": "medium"}
ITEM = {"item": "every sender uses the shared client",
        "parts": ["every sender uses the shared client"]}
HANDED = [{"requirement": "sender A copies the client", "kind": "static",
           "cites": [{"path": "src/a.py", "line_start": 2, "line_end": 2,
                      "quote": "send(url)"}]},
          {"requirement": "sender B copies the client", "kind": "static",
           "cites": [{"path": "src/b.py", "line_start": 4, "line_end": 4,
                      "quote": "send(other)"}]}]


def _cite() -> dict:
    return {"path": DELIVERY_CITED_FILE, "line_start": 1, "line_end": 1,
            "quote": DELIVERY_CITED_LINE}


def _p(j: int, status: str, cite: dict | None = None) -> dict:
    return {"requirement": f"entry {j}", "kind": "static", "status": status,
            "checklist_index": j, "cites": [cite or _cite()]}


BAD = {"path": DELIVERY_CITED_FILE, "line_start": 1, "line_end": 1,
       "quote": "a line this file does not have"}


def test_handed_parts_are_numbered_entries_after_the_items_own(leerie):
    """Each handed part is one entry after the declared ones, carrying its
    requirement and the lines it cited, marked `handed`."""
    entries = leerie._delivery_checklist(ITEM, None, HANDED)
    assert [e["checklist_index"] for e in entries] == [0, 1, 2]
    assert "handed" not in entries[0]
    assert [e.get("handed") for e in entries[1:]] == [True, True]
    assert "sender A copies the client" in entries[1]["part"]
    assert "src/a.py:2-2: send(url)" in entries[1]["part"]
    assert "src/b.py:4-4: send(other)" in entries[2]["part"]
    assert leerie._delivery_checklist(ITEM) == entries[:1]


def test_a_handed_part_is_fixed_only_where_a_majority_shows_it_met(
        leerie, tmp_path, monkeypatch):
    """Real `_delivery_judge_unmet` handed two parts: the judge's prompt
    lists both as entries, the enumerator's lists neither, and a handed part
    is in `handed_met` only when a strict majority of the samples answer
    its entry met with a citation that verifies. Part A: met on 2 of 3.
    Part B: met on 2 of 3, but one of those cites a line its file does not
    have, and the third sample leaves it unanswered — shown met once, not
    fixed. Part C: answered `unmet` on 2 of 3 — an answer, never a met."""
    staging = _delivery_tree(tmp_path / "t")
    root = tmp_path / ".leerie"
    st = leerie.State(root, "hp")
    st.data = {"task": "route every sender through the shared client",
               "worker_count": 0, "required_items": [ITEM]}
    st.save()
    seen: list[dict] = []
    answers = iter([[_p(1, "met"), _p(2, "met", BAD), _p(3, "unmet")],
                    [_p(1, "met"), _p(2, "met"), _p(3, "unmet")],
                    [_p(1, "unmet")]])
    part_c = {"requirement": "sender C copies the client", "kind": "static",
              "cites": [{"path": "src/c.py", "line_start": 1, "line_end": 1,
                         "quote": "send(c)"}]}

    async def fake(**kw):
        seen.append(kw)
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"verdicts": [{"item_index": 0, "met": False, "evidence": "e",
                              "parts": [_p(0, "unmet"), *next(answers, [])]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], staging, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "redrive",
        item_details=details, handed={0: [*HANDED, part_c]}))
    judges = [k for k in seen if k["schema_key"] == "delivery_judge"]
    assert len(judges) >= 3
    assert "sender A copies the client" in judges[0]["user_prompt"]
    assert "sender B copies the client" in judges[0]["user_prompt"]
    for k in seen:
        if k["schema_key"] == "delivery_enumerator":
            assert "sender A copies the client" not in k["user_prompt"]
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["handed_met"] == [1]
    # Each handed part is an entry to answer, and buys a turn as a set
    # member does: 30 + 6 per item + 3 handed entries.
    assert judges[0]["max_turns"] == 30 + 6 + 3


def test_a_read_with_nothing_handed_records_no_handed_answer(
        leerie, tmp_path, monkeypatch):
    """No handed part, no handed entry: the read and its details are what
    they were."""
    staging = _delivery_tree(tmp_path / "t")
    st = leerie.State(tmp_path / ".leerie", "hp0")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM]}
    st.save()

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"verdicts": [{"item_index": 0, "met": False, "evidence": "e",
                              "parts": [_p(0, "unmet")]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], staging, st, dict(leerie.DEFAULT_CAPS), MODELS,
        EFFORTS, "redrive", item_details=details))
    assert "handed_met" not in details[0]
    assert json.dumps(details[0]).count("found unmet") == 0


def test_handed_entries_are_chunked_like_members(leerie):
    """An item asked entry by entry: its declared part rides the first call,
    and its member and handed entries are cut, in checklist order, into
    calls of at most `k` — a handed part is one more entry a prompt
    answers, never a free rider on the first call."""
    entries = leerie._delivery_checklist(
        ITEM, [{"member_of": 0, "path": "src/a.py", "line": 2, "end": 2,
                "addition": True},
               {"member_of": 0, "path": "src/b.py", "line": 4, "end": 4,
                "addition": True}], HANDED)
    assert [("member_of" in e, bool(e.get("handed"))) for e in entries] == [
        (False, False), (True, False), (True, False), (False, True),
        (False, True)]
    assert leerie._delivery_entry_chunks(entries, range(5), 2) == [
        [0, 1, 2], [3, 4]]
    assert leerie._delivery_entry_chunks(entries, [0, 3, 4], 1) == [
        [0, 3], [4]]


def _judged_met_on_its_own_entry(leerie, tmp_path, monkeypatch,
                                 handed_answer: list[dict]):
    """Real `_delivery_judge_unmet` handed `HANDED`, each sample it draws
    claiming the item met on its own entry with a citation that verifies, plus
    `handed_answer` for the handed entries. Returns (worker calls, unmet,
    details)."""
    staging = _delivery_tree(tmp_path / "t")
    st = leerie.State(tmp_path / ".leerie", "hpm")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM]}
    st.save()
    seen: list[dict] = []

    async def fake(**kw):
        seen.append(kw)
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        met = not any(p["status"] == "unmet" for p in handed_answer)
        return {"verdicts": [{"item_index": 0, "met": met, "evidence": "e",
                              "parts": [_p(0, "met"), *handed_answer]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], staging, st, dict(leerie.DEFAULT_CAPS), MODELS,
        EFFORTS, "redrive", item_details=details, handed={0: HANDED}))
    return seen, unmet, details


def test_a_handed_entry_left_unanswered_leaves_the_item_as_it_reads(
        leerie, tmp_path, monkeypatch):
    """A handed entry measures the group, not the item (DESIGN §8 *Delivery
    re-drive* rule 4): a read that answers the item's own entry met, with a
    citation that verifies, and leaves both handed entries unanswered reads
    the item met — never uninspected, never re-asked, no verifiability
    classifier, never `unknown` — and shows no handed part fixed. Before,
    the unanswered handed entries made every sample uninspected: each was
    re-asked, and the met was turned away as `checklist_unanswered`
    (#1398's scenario `unlanded_rollback`: 20 judge calls where 9 decided
    it, the item `unknown`)."""
    seen, unmet, details = _judged_met_on_its_own_entry(
        leerie, tmp_path, monkeypatch, [])
    keys = [k["schema_key"] for k in seen]
    # One sample: its met verifies, so no second sample and no re-ask.
    assert keys.count("delivery_judge") == 1, keys
    assert set(keys) <= {"delivery_judge", "delivery_enumerator"}, keys
    assert unmet == []
    assert "uninspected" not in details[0]
    assert "not_inspected" not in details[0]
    assert details[0]["handed_met"] == []
    assert details[0]["unmet_votes"] == 0


def test_a_handed_entry_answered_unmet_is_an_unmet_part_of_the_item(
        leerie, tmp_path, monkeypatch):
    """A handed part is a part of the item: answered `unmet` it is an
    unmet part like any other, so the item reads unmet however its own
    entry reads — what the handed entries add is never a looser met."""
    seen, unmet, details = _judged_met_on_its_own_entry(
        leerie, tmp_path, monkeypatch, [_p(1, "unmet"), _p(2, "met")])
    assert [k["schema_key"] for k in seen].count("delivery_judge") == 3
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["handed_met"] == [2]


def test_an_item_asked_entry_by_entry_never_re_asks_a_handed_entry(
        leerie, tmp_path, monkeypatch):
    """An item over the code the run added is asked entry by entry
    (`_sample_entries`), and a later round asks again what is still
    unanswered. A handed entry is asked once, in the first round, and never
    again (`_delivery_entry_owed`): a read that answers every hunk and the
    item's own entry met and leaves the handed entries unanswered is done
    in one call, reads the item met, and shows no handed part fixed.
    Before, every later round asked the handed entries again, in chunks
    half the size, until a round of one answered none."""
    tree, base = _tree(tmp_path)
    rec = _record(leerie, tree)
    st = leerie.State(tmp_path / ".leerie", "hpe")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM],
               **per_repo(base_sha=base)}
    st.save()
    asked_by_call: list[list[int]] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_additions",
                              "set": "the code this run added",
                              "members": [], "searches": []}]}
        asked = sorted({int(x) for x in re.findall(
            r'"checklist_index": (\d+)', kw["user_prompt"])})
        asked_by_call.append(asked)
        handed = set(sorted(asked_by_call[0])[-len(HANDED):])
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": [_p(j, "met", CODE) for j in asked
                                        if j not in handed]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], tree, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        "redrive", exec_digest=rec, item_details=details,
        handed={0: HANDED}))
    # One declared entry, the run's two hunks, two handed entries: all
    # asked in the one call, and nothing asked after it.
    assert asked_by_call == [[0, 1, 2, 3, 4]]
    assert unmet == []
    assert "uninspected" not in details[0]
    assert details[0]["handed_met"] == []


def test_a_re_ask_asks_only_what_the_verdict_owes(leerie):
    """An item re-asked for an entry of its own its verdict left
    unanswered is asked that entry, never its handed ones
    (`_delivery_reask_entries`, `_delivery_entry_owed`)."""
    item = {"item": "two parts", "parts": ["part one", "part two"]}
    entries = leerie._delivery_checklist(item, None, HANDED)
    assert [bool(e.get("handed")) for e in entries] == [
        False, False, True, True]
    v = {"item_index": 0, "met": True, "evidence": "e",
         "parts": [_p(0, "met")]}
    assert leerie._delivery_reask_entries(v, entries) == [1]
    assert leerie._checklist_unanswered(v, entries) == [1]
