"""An item's judgment is bounded and its unit stable, whatever its sets hold
(#1141; DESIGN §8 *An item's judgment is bounded and its unit stable,
whatever its sets hold*, *An item's members are fixed once per commit*).

An item's checklist was as long as the sets it quantified over: a set over
the run's hunks was exempt from `delivery_set_members`, so one item listed
11,757 entries and its pack drew 317 of its read's 326 calls with no verdict
(#1139), and a set of places past the bound became one entry no verdict
answered, so its item could never be met. Its odds of a false unmet grew as
pⁿ with the entry count. And the enumerator's reading of an item was drawn
afresh on every read.

Driven through the real enumeration and the real gate
(`_delivery_judge_unmet`) over real git trees; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import re

from tests.conftest import per_repo, run_git_out

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {k: "medium" for k in MODELS}
ITEM = {"item": "Every line the run adds follows the project's conventions."}
N = 200         # hunks the run added, far past `delivery_set_members`
_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))
# A checklist entry's first place, as the prompt names it: a member's
# "n.py:<line>" or a group's "… from n.py:<line>–<end> to …".
_PLACE = re.compile(r'"checklist_index": (\d+),\s*"part": "(?:\d+ places of '
                    r"entry \d+'s set, every one in path order from )?"
                    r'n\.py:(\d+)')


def _tree(tmp_path):
    tree = tmp_path / "t"
    tree.mkdir()
    _git(tree, "init", "-q")
    base = [f"base_{k} = {k}" for k in range(3 * N)]
    (tree / "n.py").write_text("\n".join(base) + "\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    b = _git(tree, "rev-parse", "HEAD")
    final = []
    for k, ln in enumerate(base):
        final.append(ln)
        if k % 3 == 0:
            final.append(f"added_{k} = {k}")
    (tree / "n.py").write_text("\n".join(final) + "\n")
    _git(tree, "commit", "-qam", "final")
    return tree, b


def _state(leerie, tmp_path, base, items):
    st = leerie.State(tmp_path / ".leerie", "t")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"task": "t", "worker_count": 0, "required_items": items,
               **per_repo(base_sha=base)}
    st.save()
    return st


class Workers:
    """The stub enumerator types the item's one entry over the run's
    additions — or, from its second call on, over its decisions, as a fresh
    reading may. The judge answers every entry it is shown met, citing the
    first place the entry names."""

    def __init__(self, tree):
        self.tree = tree
        self.enumerated = 0
        self.judged: list[list[int]] = []

    async def __call__(self, **kw):
        if kw["schema_key"] == "delivery_enumerator":
            self.enumerated += 1
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": ("run_additions" if self.enumerated == 1
                                       else "run_decisions"),
                              "set": "s", "members": [], "searches": []}]}
        lines = (self.tree / "n.py").read_text().split("\n")
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        self.judged.append(asked)
        at = {int(j): int(ln) for j, ln in _PLACE.findall(kw["user_prompt"])}

        def cite(ln):
            return {"path": "n.py", "line_start": ln, "line_end": ln,
                    "quote": lines[ln - 1]}
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": [{"requirement": "r", "kind": "static",
                                         "status": "met", "checklist_index": j,
                                         "cites": [cite(at.get(j, 1))]}
                                        for j in asked]}]}


def _read(leerie, st, tree, label):
    return asyncio.run(leerie._delivery_judge_unmet(
        "t", st.data["required_items"], tree, st, dict(leerie.DEFAULT_CAPS),
        MODELS, EFFORTS, label))


def _hunks_set():
    return {"sets": [{"item_index": 0, "checklist_index": 0,
                      "over": "run_additions", "set": "s", "members": [],
                      "searches": []}]}


def test_an_items_entries_are_bounded_whatever_its_hunks(leerie, tmp_path):
    """200 hunks under the bound of 54: the item has at most 54 member
    entries, every hunk is in exactly one of them, and the same tree gives
    the same entries."""
    tree, base = _tree(tmp_path)
    cap = leerie.DEFAULT_CAPS["delivery_set_members"]
    declared = {0: leerie._delivery_checklist(ITEM)}
    got = leerie._delivery_enumeration(_hunks_set(), tree, declared,
                                       base=base)
    entries = leerie._delivery_checklist(ITEM, got[0])
    members = [e for e in entries if "member_of" in e]
    assert 0 < len(members) <= cap, len(members)
    places = [pl for e in members for pl in leerie._delivery_entry_places(e)]
    hunks = leerie._run_addition_hunks(tree, base)
    assert len(hunks) == N
    assert sorted(places) == sorted((None, h["path"], h["line"], h["end"])
                                    for h in hunks)
    again = leerie._delivery_enumeration(_hunks_set(), tree, declared,
                                         base=base)
    assert again == got


def test_a_large_item_is_judged_in_bounded_calls_and_met(
        leerie, tmp_path, monkeypatch):
    """The real gate over the 200-hunk item: its first sample asks at most
    ceil(54 / d1_pack_items) judge calls, never one per 20 hunks, and the
    item comes out met (no unmet, one sample)."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    w = Workers(tree)
    monkeypatch.setattr(leerie, "claude_p", w)
    assert _read(leerie, st, tree, "pre") == ([], 1, None)
    caps = leerie.DEFAULT_CAPS
    bound = -(-(caps["delivery_set_members"] + 1) // caps["d1_pack_items"])
    assert w.enumerated == 1
    assert 0 < len(w.judged) <= bound, [len(a) for a in w.judged]


def test_a_reread_of_the_same_commit_lists_the_kept_members(
        leerie, tmp_path, monkeypatch):
    """A second read of the same commit lists the item from the sets the
    first read kept: no enumerator call, so a different reading cannot
    change its members."""
    tree, base = _tree(tmp_path)
    st = _state(leerie, tmp_path, base, [ITEM])
    w = Workers(tree)
    monkeypatch.setattr(leerie, "claude_p", w)
    _read(leerie, st, tree, "pre")
    head = _git(tree, "rev-parse", "HEAD")
    kept = st.data["delivery_enumerations"]
    assert list(kept) == [head]
    assert kept[head]["0"]["item"] == ITEM["item"]
    assert [x["over"] for x in kept[head]["0"]["sets"]] == ["run_additions"]
    first = len(w.judged)
    _read(leerie, st, tree, "recheck")
    assert w.enumerated == 1
    # Every group entry's answer is carried (its key and basis are its
    # hunks'): the re-read asks the declared entry alone, in one call.
    assert w.judged[first:] == [[0]]
    # A new commit is a new reading.
    (tree / "n.py").write_text((tree / "n.py").read_text() + "tail = 1\n")
    _git(tree, "commit", "-qam", "round")
    _read(leerie, st, tree, "after")
    assert w.enumerated == 2


def test_a_decision_in_a_groups_later_hunk_is_the_groups(leerie, tmp_path):
    """A decision is a group entry's when its `at` overlaps any one of the
    group's hunks — not only its first — and is set aside when it overlaps
    none."""
    tree, base = _tree(tmp_path)
    declared = {0: leerie._delivery_checklist(ITEM)}
    raw = _hunks_set()
    raw["sets"][0]["over"] = "run_decisions"
    got = leerie._delivery_enumeration(raw, tree, declared, base=base)
    entries = leerie._delivery_checklist(ITEM, got[0])
    group = next(e for e in entries if e.get("group"))
    assert group["decisions"] is True and len(group["group"]) > 1
    lines = (tree / "n.py").read_text().split("\n")

    def cite(ln):
        return {"path": "n.py", "line_start": ln, "line_end": ln,
                "quote": lines[ln - 1]}
    last = group["group"][-1]["line"]
    part = {"decisions": [{"at": cite(last), "handles": "x",
                           "excluded_by": [cite(1)], "failure": "none",
                           "asked_by": []}]}
    breaks = leerie._delivery_breaks(part, group, tree, "", {}, "", entries)
    assert breaks == [{"rule": "defensive", "path": "n.py",
                       "at": [last, last], "excluded": [["n.py", 1, 1]]}]
    # Base line 1 is in no hunk: a decision there is not the group's.
    off = {"decisions": [{**part["decisions"][0], "at": cite(1)}]}
    assert leerie._delivery_breaks(off, group, tree, "", {}, "",
                                   entries) == []
