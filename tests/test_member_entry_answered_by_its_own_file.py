"""A part's citation of the file its own member entry lists locates code
(DESIGN §8 *So does a part's citation of the file its own member entry
lists*; #891).

#891 (run 70d3dee3, leerie 0.113.162 → 0.113.168): the delivery enumerator
expanded an item with a search; `_delivery_enumeration` keeps one line per
file, so for the unit-test file the run changed the member entry was
`<test file>:3 — matches the search /…/`, an import above every case. Every
one of 9 judge samples answered that entry `met`, citing the member's own
lines (the import, or a case that passes on the base too), and none counted:
the base-status rule refused each citation (`test_outside_case`,
`test_passes_on_base`), the entry stayed unanswered through every re-ask,
and the met item shipped `unknown`, handed to a person.

These run the real `_delivery_enumeration`, `_delivery_checklist`,
`_delivery_entry_cite_status` and `_delivery_judge_unmet` over a real git
tree with a real `_ExecutedRecord` base status for the run's test file's
blob; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from tests.conftest import per_repo
from tests.test_delivery_checklist import EFFORTS, MODELS
from tests.test_unshown_cite_no_verdict import (CODE, IMPORT, PASSING,
                                                TEST_FILE, _record, _tree)

ITEM = "Every use of put keeps the key it is given."
SEARCH = {"regex": "from store import", "pathspec": ""}


def _judge(leerie, tmp_path, monkeypatch, member_cite: dict
           ) -> tuple[list, int, dict, dict, list, list]:
    """The real `_delivery_judge_unmet` at final detection, the item's one
    declared entry quantifying over a set the enumerator lists by a search
    that hits the run's test file on its import line; every judge call
    answers every entry met, the declared entry citing the fix and the
    member citing `member_cite`."""
    tree, base = _tree(tmp_path)
    rec = _record(leerie, tree)
    st = leerie.State(tmp_path / ".leerie", "p891")
    st.data = {"task": "keep the key", "worker_count": 0,
               "required_items": [ITEM], **per_repo(base_sha=base)}
    st.save()
    asked: list[list[str]] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "set": "the places that use put",
                              "members": [], "searches": [SEARCH]}]}
        ents = re.findall(r'"checklist_index": (\d+),\s*"part": "([^"]*)"',
                          kw["user_prompt"])
        asked.append([p for _, p in ents])
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": [{"requirement": p, "kind": "static",
                                         "status": "met",
                                         "checklist_index": int(j),
                                         "cites": [CODE if j == "0"
                                                   else member_cite]}
                                        for j, p in ents]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, samples, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], tree, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "recheck",
        exec_digest=rec, item_details=details, routing=routing))
    gaps = [g for g in st.data.get("needs_human_verification") or []
            if g.get("source") == leerie.JUDGE_UNINSPECTED_GAP_SOURCE]
    return unmet, samples, details, routing, gaps, asked


@pytest.mark.parametrize("cite", [IMPORT, PASSING],
                         ids=["the-search-hit-line", "a-base-passing-case"])
def test_a_search_member_in_a_run_written_test_file_is_answered(
        leerie, tmp_path, monkeypatch, cite):
    """#891's shape: the member entry is the test file's import line. Cited
    by that line (outside every case) or by a case there that passes on the
    base too, the member is answered on the first call: the item is met in
    one sample — not re-asked in every sample and left `unknown` for a
    person (before the fix: 3 samples, each re-asking `[1]`, `uninspected
    3`, routing `not_inspected [0]`, one gap)."""
    unmet, samples, details, routing, gaps, asked = _judge(
        leerie, tmp_path, monkeypatch, cite)
    assert asked == [[ITEM, f"{TEST_FILE}:1 \\u2014 matches the search "
                            f"/{SEARCH['regex']}/"]]
    assert unmet == []
    assert samples == 1
    assert details[0]["unmet_votes"] == 0
    assert details[0].get("uninspected") is None
    assert details[0].get("not_inspected") is None
    assert routing.get("not_inspected") is None
    assert gaps == []


def test_every_entry_kind_with_a_place_is_answerable_by_its_own_lines(
        leerie, tmp_path):
    """The guard, derived from what the real enumerator emits: for every
    checklist entry with a place in the run's test file — a hunk the run
    added, a member a worker listed (with and without a line), a member a
    search found — a verified citation of that entry's own listed line,
    an import above every case, answers it. Every entry with no place, or a
    citation outside the entry's place, keeps the base-status rule; a
    fabricated quote in the place still refutes."""
    tree, base = _tree(tmp_path)
    rec = _record(leerie, tree)
    item = {"item": ITEM, "parts": ["put keeps its key",
                                    "the run's code names no site",
                                    "every listed use"]}
    declared = {0: leerie._delivery_checklist(item)}
    raw = {"sets": [
        {"item_index": 0, "checklist_index": 0, "members": [],
         "searches": [SEARCH]},
        {"item_index": 0, "checklist_index": 1, "over": "run_additions",
         "members": [], "searches": []},
        {"item_index": 0, "checklist_index": 2, "searches": [],
         "members": [{"path": TEST_FILE, "line": 10},
                     {"path": TEST_FILE, "line": 0}]}]}
    members = leerie._delivery_enumeration(raw, tree, declared,
                                           base=base)[0]
    entries = leerie._delivery_checklist(item, members)
    status = leerie._delivery_entry_cite_status

    def own_line(e: dict) -> dict:
        ln = e["line"] or 1
        text = (tree / TEST_FILE).read_text().split("\n")[ln - 1]
        return {"path": TEST_FILE, "line_start": ln, "line_end": ln,
                "quote": text}
    placed = [e for e in entries if e.get("path") == TEST_FILE]
    kinds = {("addition" if e.get("addition") else
              "search" if "matches the search" in e["part"] else
              "listed", bool(e["line"])) for e in placed}
    assert kinds == {("addition", True), ("search", True), ("listed", True),
                     ("listed", False)}
    for e in placed:
        c = own_line(e)
        assert leerie._verify_delivery_cite(c, tree, rec, {}) in (
            leerie._DELIVERY_CITE_NOT_BASE_FAILING), e
        assert status(c, e, tree, rec, {}) == "ok", e
        assert status(IMPORT, e, tree, rec, {}) == "ok", e
        fake = {**c, "quote": "from store import put_everything_elsewhere"}
        assert status(fake, e, tree, rec, {}) == "absent", e

    # No place: the declared parts. Off the place: the hunk of `store.py`.
    for e in entries:
        if e.get("path") != TEST_FILE:
            assert status(IMPORT, e, tree, rec, {}) == "test_outside_case", e
            assert status(PASSING, e, tree, rec,
                          {}) == "test_passes_on_base", e
    assert any(e.get("path") == "store.py" for e in entries)

    # A set past the cap is grouped (DESIGN §8 *An item's judgment is
    # bounded and its unit stable*): a group is answered by a citation in
    # any of its places, as a member is, and by no other.
    grouped = [e for e in leerie._delivery_checklist(
        item, leerie._delivery_enumeration(raw, tree, declared, cap=0,
                                           base=base)[0])
               if e.get("group")]
    assert grouped
    for e in grouped:
        holds = any(g["path"] == TEST_FILE for g in e["group"])
        assert (status(IMPORT, e, tree, rec, {}) == "ok") is holds, e


def test_a_member_is_answered_only_in_its_own_repository(
        leerie, tmp_path, monkeypatch):
    """At several repositories a path names its repository (IMPLEMENTATION
    *Stage 3* *The `repo` field*), so a member's place is that file in that
    repository. Two repositories hold the same run-written test file: a
    citation of the member's own import line answers the member only when
    it names the member's repository; the same lines in the other
    repository are outside the place and keep the base-status rule."""
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "alpha,beta")
    monkeypatch.delenv(leerie.REPO_ALIAS_ENV, raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    for alias in ("alpha", "beta"):
        (tmp_path / f"src-{alias}").mkdir()
        tree, _ = _tree(tmp_path / f"src-{alias}")
        tree.rename(ws / alias)
    # Each repository's run-written test file, keyed by its label as the
    # record holds them at several repositories: one case fails on the
    # base, one passes there.
    one = _record(leerie, ws / "alpha").base_status[TEST_FILE]
    rec = leerie._ExecutedRecord("", "", [], {
        leerie._repo_path_label(a, TEST_FILE): one
        for a in ("alpha", "beta")})
    entry = {"checklist_index": 1, "member_of": 0, "path": TEST_FILE,
             "repo": "alpha", "line": 1,
             "part": f"alpha/{TEST_FILE}:1 — matches the search"}
    status = leerie._delivery_entry_cite_status
    own = {**IMPORT, "repo": "alpha"}
    other = {**IMPORT, "repo": "beta"}
    assert status(own, entry, ws, rec, {}) == "ok"
    assert leerie._verify_delivery_cite(other, ws, rec, {}) == (
        "test_outside_case")
    assert status(other, entry, ws, rec, {}) == "test_outside_case"
