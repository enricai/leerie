"""A citation that shows nothing is no verdict (DESIGN §8 *Delivery
detection*; #587).

#587 (leerie 0.113.37): a constraint over the whole change ("the fix, tests
and fixtures name no site") was found met on every hunk by every judge
sample. The run's own test file's hunks are imports and module-level mocks,
in no case, so each citation of them was `test_outside_case` — a real quote
of a run-written test that is no evidence of the change. The screen made
each sample's met an unmet vote, three were a 3-of-3 majority, and the run
reported `unconverged` with nothing showing a violation
(`judged_after.details`: `unmet_votes 3, rejected 3, unmet_parts []`).

These run the real `_verify_delivery_cite`, `_delivery_screen_sample`,
`_delivery_uninspected` and `_delivery_judge_unmet` — its per-hunk path,
`_sample_entries` — over a real git tree with a real `_ExecutedRecord`
base status; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import re
from pathlib import Path

from tests.conftest import run_git_out
from tests.conftest import per_repo
from tests.test_delivery_checklist import EFFORTS, MODELS

TEST_FILE = "tests/test_store.py"
TEST_TEXT = ("from store import put\n"
             "import os\n"
             "\n"
             "\n"
             "def test_put_keeps_the_key():\n"
             "    assert put(\"fict-key\") == \"fict-key\"\n"
             "\n"
             "\n"
             "def test_put_of_empty():\n"
             "    assert put(\"\") == \"\"\n")
CASE_FAILS = f"{TEST_FILE} :: test_put_keeps_the_key"
CASE_PASSES = f"{TEST_FILE} :: test_put_of_empty"
IMPORT = {"path": TEST_FILE, "line_start": 1, "line_end": 1,
          "quote": "from store import put"}
PASSING = {"path": TEST_FILE, "line_start": 10, "line_end": 10,
           "quote": "assert put(\"\") == \"\""}
CODE = {"path": "store.py", "line_start": 1, "line_end": 2,
        "quote": "def put(key):\n    return key"}
MADE_UP = {"path": "store.py", "line_start": 1, "line_end": 1,
           "quote": "def put(key, site_specific_flag):"}
ITEM = "The fix and its tests name no site from the report."


_git = functools.partial(run_git_out,
                         config=("user.email=t@t", "user.name=t"))


def _tree(tmp_path: Path) -> tuple[Path, str]:
    """A base, and a final commit that fixes `store.py` and adds the run's
    own test file."""
    tree = tmp_path / "repo"
    tree.mkdir()
    _git(tree, "init", "-q")
    (tree / "store.py").write_text("def put(key):\n    return None\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "store.py").write_text("def put(key):\n    return key\n")
    (tree / "tests").mkdir()
    (tree / TEST_FILE).write_text(TEST_TEXT)
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "final")
    return tree, base


def _record(leerie, tree: Path) -> object:
    """The base status of the run's test file as measured on its blob: one
    case fails on the base (evidence), one passes there (no evidence)."""
    blob = _git(tree, "rev-parse", f"HEAD:{TEST_FILE}")
    return leerie._ExecutedRecord("", "", [], {TEST_FILE: {
        "blob": blob, "cases": {CASE_FAILS: "fails",
                                CASE_PASSES: "passes"}}})


def _met(*cites: dict) -> dict:
    return {"item_index": 0, "met": True, "evidence": "no site named",
            "parts": [{"requirement": ITEM, "kind": "static",
                       "status": "met", "checklist_index": 0,
                       "cites": list(cites)}]}


def test_the_citations_show_nothing_and_refute_nothing(leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    rec = _record(leerie, tree)
    v = leerie._verify_delivery_cite
    assert v(IMPORT, tree, rec, {}) == "test_outside_case"
    assert v(PASSING, tree, rec, {}) == "test_passes_on_base"
    assert v(CODE, tree, rec, {}) == "ok"
    assert leerie._DELIVERY_CITE_SHOWS_NOTHING == (
        leerie._ABSENT_UNCHECKED | leerie._DELIVERY_CITE_NOT_BASE_FAILING)
    assert not leerie._DELIVERY_CITE_SHOWS_NOTHING & leerie._DELIVERY_CITE_OK


def test_a_met_held_only_by_a_no_evidence_test_cite_is_re_asked_not_unmet(
        leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    rec = _record(leerie, tree)
    for cite in (IMPORT, PASSING):
        scr = leerie._delivery_screen_sample(
            {"verdicts": [_met(cite)]}, tree, rec, {})
        got = scr["verdicts"][0]
        assert got["parts"][0]["status"] == "not_inspected", (cite, got)
        assert got.get("rejected") != "part_uncited", (cite, got)
        assert leerie._delivery_uninspected(scr, [0]) == [0]


def test_a_real_refutation_beside_it_still_stands(leerie, tmp_path):
    """The cut never hides a fabricated quote: that part's unmet vote
    stands, and the item is not re-asked as uninspected."""
    tree, _ = _tree(tmp_path)
    rec = _record(leerie, tree)
    v = {**_met(IMPORT), "parts": [
        {**_met(IMPORT)["parts"][0]},
        {**_met(MADE_UP)["parts"][0], "checklist_index": 1}]}
    scr = leerie._delivery_screen_sample({"verdicts": [v]}, tree, rec, {})
    got = scr["verdicts"][0]
    assert got["met"] is False
    assert got["rejected"] == "part_uncited"
    assert [p["status"] for p in got["parts"]] == ["met", "met"]
    assert leerie._delivery_uninspected(scr, [0]) == []


def _judge(leerie, tmp_path, monkeypatch, hunk_cite: dict
           ) -> tuple[list, dict, dict, list]:
    """The real `_delivery_judge_unmet` on the recheck, the item quantifying
    over the code the run added (`over: run_additions`, judged hunk by hunk
    in `_sample_entries`); every judge call finds every entry met, the item
    entry citing the fix and each hunk entry citing `hunk_cite`."""
    tree, base = _tree(tmp_path)
    rec = _record(leerie, tree)
    st = leerie.State(tmp_path / ".leerie", "p587")
    st.data = {"task": "fix it, site-agnostic", "worker_count": 0,
               "required_items": [ITEM], **per_repo(base_sha=base)}
    st.save()
    asked_hunks: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_additions",
                              "set": "the code this run added",
                              "members": [], "searches": []}]}
        asked = sorted({int(x) for x in re.findall(
            r'"checklist_index": (\d+)', kw["user_prompt"])})
        asked_hunks.extend(re.findall(r'"part": "([^"]*this run added)"',
                                      kw["user_prompt"]))
        return {"verdicts": [{"item_index": 0, "met": True,
                              "evidence": "no site named in any hunk",
                              "parts": [{"requirement": f"entry {j}",
                                         "kind": "static", "status": "met",
                                         "checklist_index": j,
                                         "cites": [CODE if j == 0
                                                   else hunk_cite]}
                                        for j in asked]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], tree, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "recheck",
        exec_digest=rec, item_details=details, routing=routing))
    gaps = [g for g in st.data.get("needs_human_verification") or []
            if g.get("source") == leerie.JUDGE_UNINSPECTED_GAP_SOURCE]
    return unmet, details, routing, gaps + [asked_hunks]


def test_the_587_pass_does_not_confirm_the_item_unmet(leerie, tmp_path,
                                                     monkeypatch):
    """Before the fix: `unmet == [item 0]`, details `unmet_votes 3,
    rejected 3, unmet_parts []` — #587's record. Now nothing confirms it
    unmet: it is unknown, listed for a human."""
    unmet, details, routing, rest = _judge(leerie, tmp_path, monkeypatch,
                                           IMPORT)
    *gaps, asked_hunks = rest
    assert any(h.startswith(f"{TEST_FILE}:1") for h in asked_hunks)
    assert unmet == [], details
    d = details[0]
    assert (d["unmet_votes"], d["rejected"], d["samples"]) == (0, 0, 3)
    assert d["uninspected"] == 3
    assert d["not_inspected"] is True
    assert routing["not_inspected"] == [0]
    assert [g["item_index"] for g in gaps] == [0]
    assert ITEM in gaps[0]["detail"]


def test_a_hunk_cited_by_evidence_is_met(leerie, tmp_path, monkeypatch):
    """The control: the same pass, each hunk cited by a line of the fix
    (a verified citation), is met — no vote, no gap."""
    unmet, details, routing, rest = _judge(leerie, tmp_path, monkeypatch,
                                           CODE)
    *gaps, _ = rest
    assert unmet == []
    assert details[0]["unmet_votes"] == 0
    assert "not_inspected" not in details[0]
    assert "not_inspected" not in routing
    assert gaps == []
