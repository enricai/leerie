"""#1479: an item is met by what the tree does, never by what the run changed.

A subtask claiming part of a required item was dropped at planning because
the satisfied probe found it met on the base, and three falsifier probes of
it ran and passed there. The run never touched that code. Two of three
delivery-judge samples then read the item unmet because "the diff adds
nothing" for it: the judge's input said nothing about the base read. Every
judge of an item is now handed the typed base reads of it (`on_base`), and a
base read is never a verdict: a `met` still needs every part cited on the
judged tree's HEAD, checked by code (DESIGN §8 *An item is met by what the
tree does, never by what the run changed*).

These drive the real `_delivery_judge_unmet` over a real git tree, the real
`_filter_satisfied_subtasks` record writer and the real ratchet packs, with
only `claude_p` stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,  # noqa: E402
                          _delivery_tree)
from tests.conftest import _run  # noqa: E402
from tests.conftest import run_git_out  # noqa: E402
from tests.test_filter_satisfied_subtasks import (  # noqa: E402
    _CAPS, _EFFORTS, _MODELS, _make_state, _patch_probe, _sub)

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

BASE_SHA = "9" * 40
FEATURE = "the feature exists"
EVIDENCE = "the feature is on the base: its test pins it"
CRITERION = "Make the feature hold — the feature's test passes"


def _falsifier(ran: int, confirmed: int = 0) -> dict:
    return {"confirmed": bool(confirmed), "samples": [
        {"sample": k, "probe_activity": {"created": True, "ran": True},
         "verdict": ("unmet_demonstrated" if k < confirmed
                     else "could_not_demonstrate"),
         "confirmed": k < confirmed} for k in range(ran)]}


def _base_read(state: dict, sid: str, items: list[int], *,
               reason: str = "already_satisfied") -> None:
    state.setdefault("dropped_subtasks", {})[sid] = {
        "reason": reason, "evidence": EVIDENCE, "title": sid,
        "claims": [{"item_index": i, "kind": "deliverable"} for i in items],
        "criterion": CRITERION}
    state.setdefault("satisfied_probe_cache", {})[sid] = {
        "satisfied": True, "evidence": EVIDENCE, "base_sha": BASE_SHA,
        "falsifier": _falsifier(3)}


def _expected_record(sid: str = "feat-002",
                     reason: str = "already_satisfied") -> dict:
    return {"subtask": sid, "reason": reason, "criterion": CRITERION,
            "evidence": EVIDENCE, "read_on": BASE_SHA, "probes_run": 3,
            "probes_passed": 3}


def _entries(user_prompt: str) -> dict[int, dict]:
    start = user_prompt.index("\n", user_prompt.index("REQUIRED ITEMS (")) + 1
    entries, _ = json.JSONDecoder().raw_decode(user_prompt, start)
    return {e["item_index"]: e for e in entries}


def _cite(quote: str = DELIVERY_CITED_LINE) -> dict:
    return {"path": DELIVERY_CITED_FILE, "line_start": 1, "line_end": 1,
            "quote": quote}


def _part(ci: int, status: str, cites: list[dict]) -> dict:
    return {"requirement": f"part {ci}", "kind": "behavioral",
            "checklist_index": ci, "status": status, "cites": cites}


def _run_untouching_the_item(leerie, tmp_path):
    """A staging tree cut at a commit that already carries the item's code
    (the cited file), then one commit of the run that does not touch it: the
    diff is empty for the item."""
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"task": "t", "worker_count": 0}
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    st.repo_set("base_sha", _git(staging, "rev-parse", "HEAD"))
    (staging / "other.txt").write_text("the run's change\n")
    _git(staging, "add", "other.txt")
    _git(staging, "commit", "-qm", "run change elsewhere")
    return st, staging


def _drive(leerie, st, staging, monkeypatch, judge, items=None):
    seen: list[dict] = []

    async def stub(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        entries = _entries(kw["user_prompt"])
        seen.append(entries)
        return {"verdicts": [judge(e) for e in entries.values()]}

    monkeypatch.setattr(leerie, "claude_p", stub)
    confirmed, samples, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", items or [{"item": FEATURE}], staging, st,
        {**leerie.DEFAULT_CAPS}, {}, {}, "final"))
    return confirmed, samples, seen


def _diff_reader(e: dict) -> dict:
    """A judge that reads "absent from the diff" as unmet unless it is told
    the base had it — the measured failure — and, told, verifies the item on
    the tree and cites the line that does it."""
    if e.get("on_base"):
        return {"item_index": e["item_index"], "met": True,
                "parts": [_part(0, "met", [_cite()])],
                "evidence": "on this tree; the base had it"}
    return {"item_index": e["item_index"], "met": False,
            "parts": [_part(0, "unmet", [_cite()])],
            "evidence": "the diff adds nothing for it"}


# --- the guard: an item the base had, with an empty diff, reads met ---------

def test_an_item_the_base_had_and_the_diff_leaves_alone_reads_met(
        leerie, tmp_path, monkeypatch):
    st, staging = _run_untouching_the_item(leerie, tmp_path)
    _base_read(st.data, "feat-002", [0])
    confirmed, _, seen = _drive(leerie, st, staging, monkeypatch,
                                _diff_reader)
    assert confirmed == []
    # Every judge call of the item was handed the base read, by value.
    assert seen and all(s[0]["on_base"] == [_expected_record()]
                        for s in seen)


def test_without_a_base_read_the_item_carries_none(leerie, tmp_path,
                                                   monkeypatch):
    st, staging = _run_untouching_the_item(leerie, tmp_path)
    # Reads of the run branch are no base reads; one claiming another item
    # says nothing of this one.
    _base_read(st.data, "feat-005", [0], reason="satisfied_by_sibling")
    _base_read(st.data, "feat-006", [0], reason="already_satisfied_mid_run")
    _base_read(st.data, "feat-007", [1])
    confirmed, _, seen = _drive(leerie, st, staging, monkeypatch,
                                _diff_reader)
    assert [c["item_index"] for c in confirmed] == [0]
    assert all("on_base" not in s[0] for s in seen)


# --- mode 1: a base read is never a verdict on the judged tree ---------------

def test_a_base_read_never_buys_an_uncited_or_unverified_met(
        leerie, tmp_path, monkeypatch):
    for cites in ([], [_cite("a line that is not on this tree")]):
        st, staging = _run_untouching_the_item(leerie, tmp_path / str(
            len(cites)))
        _base_read(st.data, "feat-002", [0])

        def judge(e, cites=cites):
            return {"item_index": e["item_index"], "met": True,
                    "parts": [_part(0, "met", cites)],
                    "evidence": "the base had it"}

        confirmed, _, seen = _drive(leerie, st, staging, monkeypatch, judge)
        assert seen[0][0]["on_base"] == [_expected_record()]
        # Not met: the met must be shown again on this tree's HEAD.
        assert [c["item_index"] for c in confirmed] == [0], cites


def test_a_base_read_never_drops_an_unmet_vote(leerie, tmp_path,
                                               monkeypatch):
    st, staging = _run_untouching_the_item(leerie, tmp_path)
    _base_read(st.data, "feat-002", [0])

    def judge(e):
        return {"item_index": e["item_index"], "met": False,
                "parts": [_part(0, "unmet", [_cite()])],
                "evidence": "this tree's line fails the item"}

    confirmed, samples, seen = _drive(leerie, st, staging, monkeypatch,
                                      judge)
    assert all(s[0]["on_base"] == [_expected_record()] for s in seen)
    assert [c["item_index"] for c in confirmed] == [0]
    assert samples == 3


def test_a_base_read_of_one_part_leaves_the_items_other_part_unmet(
        leerie, tmp_path, monkeypatch):
    # The measured item: one part the base had, one the run attempted and
    # did not make hold. The base read covers its criterion only.
    st, staging = _run_untouching_the_item(leerie, tmp_path)
    _base_read(st.data, "feat-002", [0])
    item = {"item": FEATURE, "parts": ["the part the base had",
                                       "the part the run attempted"]}

    def judge(e):
        assert [c["checklist_index"] for c in e["checklist"]] == [0, 1]
        return {"item_index": e["item_index"], "met": False,
                "parts": [_part(0, "met", [_cite()]),
                          _part(1, "unmet", [_cite()])],
                "evidence": "the base had part 0; part 1 fails here"}

    confirmed, _, seen = _drive(leerie, st, staging, monkeypatch, judge,
                                items=[item])
    assert seen[0][0]["on_base"] == [_expected_record()]
    assert [c["item_index"] for c in confirmed] == [0]


# --- which reads are handed, by typed fields only ---------------------------

def test_only_base_reads_of_claimed_items_are_handed(leerie):
    state: dict = {}
    _base_read(state, "a-1", [1])
    _base_read(state, "b-2", [1, 2], reason="equivalent_coverage")
    _base_read(state, "c-3", [2], reason="satisfied_on_base")
    # Run-branch reads: not statements about the base.
    _base_read(state, "d-4", [0], reason="satisfied_by_sibling")
    _base_read(state, "e-5", [0], reason="already_satisfied_mid_run")
    _base_read(state, "f-6", [0], reason="already_satisfied_pre_spawn")
    # A drop recorded before drops kept claims names no item.
    state["dropped_subtasks"]["g-7"] = {"reason": "already_satisfied",
                                        "evidence": EVIDENCE}
    # A settle survived the planning sweep: its cache entry there is the base
    # read that found it NOT met, never where it was found met.
    state["satisfied_probe_cache"]["c-3"] = {
        "satisfied": False, "base_sha": "8" * 40, "falsifier": _falsifier(3)}
    # Of b-2's four samples two probes passed, one never ran, and one failed
    # but B* would not confirm it: run 3, passed 2.
    state["satisfied_probe_cache"]["b-2"]["falsifier"] = {
        "confirmed": False, "samples": [
            *_falsifier(2)["samples"],
            {"sample": 2, "probe_activity": {"created": True, "ran": False},
             "verdict": "could_not_demonstrate", "confirmed": False},
            {"sample": 3, "probe_activity": {"created": True, "ran": True},
             "verdict": "unmet_demonstrated", "confirmed": False}]}
    got = leerie._items_on_base(state)
    assert sorted(got) == [1, 2]
    assert got[1] == [_expected_record("a-1"),
                      {**_expected_record("b-2", "equivalent_coverage"),
                       "probes_run": 3, "probes_passed": 2}]
    assert got[2] == [{**_expected_record("b-2", "equivalent_coverage"),
                       "probes_run": 3, "probes_passed": 2},
                      {**_expected_record("c-3", "satisfied_on_base"),
                       "read_on": "", "probes_run": 0, "probes_passed": 0}]


def test_a_satisfied_drop_keeps_its_item_claims_and_criterion(
        leerie, tmp_path, monkeypatch):
    st = _make_state(leerie, tmp_path / "run")
    claims = {"items": [{"item_index": 3, "kind": "deliverable"}],
              "sites": [{"site_id": "D1"}]}
    plans = [{"domain": "feature-implementation", "status": "ready",
              "subtasks": [_sub("feat-002", intent="Make the feature hold",
                                success_criteria_seed="the feature's test "
                                                      "passes",
                                claims=claims),
                           _sub("bugfix-001")]}]
    _patch_probe(leerie, monkeypatch, {
        "feat-002": {"satisfied": True, "evidence": EVIDENCE,
                     "checked": ["tests/feature.test"]}})
    _run(leerie._filter_satisfied_subtasks(
        plans, tmp_path, st, _CAPS, _MODELS, _EFFORTS))
    assert [s["id"] for s in plans[0]["subtasks"]] == ["bugfix-001"]
    drop = st.data["dropped_subtasks"]["feat-002"]
    assert drop["claims"] == [{"item_index": 3, "kind": "deliverable"}]
    assert drop["criterion"] == CRITERION
    got = leerie._items_on_base(st.data)
    assert list(got) == [3]
    assert [(r["subtask"], r["criterion"], r["evidence"]) for r in got[3]] \
        == [("feat-002", CRITERION, EVIDENCE)]
    assert got[3][0]["read_on"] == (
        st.data["satisfied_probe_cache"]["feat-002"]["base_sha"])


# --- the ratchet's judge is a judge of the item too -------------------------

def test_the_ratchets_judge_is_handed_the_base_read(leerie, tmp_path,
                                                    monkeypatch):
    st, staging = _run_untouching_the_item(leerie, tmp_path)
    _base_read(st.data, "feat-002", [0])
    st.data["required_items"] = [{"item": FEATURE}]
    seen: list[dict] = []

    async def stub(**kw):
        start = kw["user_prompt"].index(
            "\n", kw["user_prompt"].index("PREVIOUSLY VERIFIED ITEMS (")) + 1
        entries, _ = json.JSONDecoder().raw_decode(kw["user_prompt"], start)
        seen.extend(entries)
        return {"verdicts": [{"item_index": e["item_index"], "met": True,
                              "parts": [_part(0, "met", [_cite()])],
                              "evidence": "e", "evidence_files": []}
                             for e in entries]}

    monkeypatch.setattr(leerie, "claude_p", stub)
    normalized = [leerie._delivery_norm_item({"item": FEATURE})]
    out = {"judged": [0], "diff_files": 0, "diff_bytes": 0,
           "sample1_flags": [], "touched": [], "candidates": [],
           "per_sample_regressed": [], "confirmed": [], "samples": 0,
           "unmet": {}, "met_evidence": {}, "errors": []}
    asyncio.run(leerie._ratchet_judge_packs(
        st, {**leerie.DEFAULT_CAPS}, {}, {}, staging, [[0]], normalized,
        {0: "met before"}, "0" * 40, "", set(), [], "sys", "test", out))
    assert [e.get("on_base") for e in seen] == [[_expected_record()]]


# --- the rule leaves an absent behaviour a valid unmet ----------------------

def _met_by_the_tree_section() -> str:
    text = (Path(__file__).resolve().parent.parent / "prompts"
            / "delivery_judge.md").read_text()
    head = "## An item is met by what this tree does"
    assert text.count(head) == 1
    return " ".join(text.split(head, 1)[1].split("\n## ", 1)[0].split())


def test_an_absent_behaviour_is_a_valid_unmet():
    """The rule must not make a failing line the only allowed unmet: a
    behaviour the tree simply lacks has no line that fails, and a judge
    told to cite one is pushed toward citing something and reading met
    (DESIGN §8 *An item is met by what the tree does*). The section states
    absence as unmet, cited where it would have to be, and no longer limits
    unmet to a failing line."""
    s = _met_by_the_tree_section()
    assert "no line of this tree does it" in s
    assert "cite where it would have to be" in s
    assert "An absent behaviour is a valid `unmet`" in s
    assert "unmet` only for what this tree does" not in s
    # Absence is offered beside the failing line, not after the record and
    # change-request cases as an afterthought the "only" could still bar.
    assert s.index("where it fails") < s.index("no line of this tree does it") \
        < s.index("EXECUTED COMMANDS RECORD")
