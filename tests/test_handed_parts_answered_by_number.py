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
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,  # noqa: E402
                          _delivery_tree)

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
