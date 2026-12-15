"""One pack cannot spend another pack's share of a read (#1139; DESIGN §13
*One pack cannot spend another pack's share of a read*, *Judging cannot
spend the budget the fixing rounds need*).

Measured: a pre-judge of 6 items, one listing 11,757 hunks of the run's own
diff, spent 326 calls and 49 minutes. That item's pack drew 317 of them,
the small items' re-samples were refused at the read's bound, every pack
ended refused, a refusal in the contract pack was raised as a gate crash,
and the pre-judge kept no verdict at all.

Nor can packs wait for each other for ever (#1255): the shares never reserve
more calls than the read can still make, so a pack within its share never
waits and the packs a waiter waits on always finish. Measured: every open
pack of a final read waited for another's share, and the run stood still
with no worker alive until it was killed.

Driven through the real gate (`_delivery_judge_unmet`) and the real
pre-judge (`_run_delivery_prejudge`) over real git trees; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import math
import re

import pytest

from tests.conftest import per_repo, run_git_out
from tests.stub_helpers import _delivery_tree, _judge_verdict

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {k: "medium" for k in MODELS}
BIG = {"item": "Fix the root cause with no band-aids or defensive guards."}
SMALL_1 = {"item": "the parser accepts an empty value",
           "verifiability": "tree"}
SMALL_2 = {"item": "the printer prints an empty value",
           "verifiability": "tree"}
CONTRACT = {"defect_shape": "an empty value is rejected",
            "sites": [{"file": "n.py"}]}
_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))


def _tree(tmp_path, hunks: int):
    """A tree whose run added `hunks` separate one-line hunks to n.py."""
    tree = tmp_path / "t"
    tree.mkdir()
    _git(tree, "init", "-q")
    base = [f"base_{k} = {k}" for k in range(3 * hunks)]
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


def _judge(tree, sids: list[str]):
    """The stub workers. Item 0 lists the run's hunks (its enumerator set is
    `run_additions`) and the judge answers every hunk it is shown met; any
    other item is answered unmet, citing a base line, so its pack's first
    sample flags it and two more samples run. No contract is ever returned,
    so a contract pack also asks three samples."""
    lines = (tree / "n.py").read_text().split("\n")

    def cite(ln):
        return {"path": "n.py", "line_start": ln, "line_end": ln,
                "quote": lines[ln - 1]}

    async def fake(**kw):
        sids.append(kw["sid"])
        await asyncio.sleep(0)
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_additions", "set": "s",
                              "members": [], "searches": []}]}
        if '"item_index": 0' in kw["user_prompt"]:
            asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                                kw["user_prompt"])]
            at = {int(j): int(ln) for j, ln in re.findall(
                r'"checklist_index": (\d+),\s*"part": "n\.py:(\d+)',
                kw["user_prompt"])}
            return {"verdicts": [{
                "item_index": 0, "met": True, "evidence": "e",
                "parts": [{"requirement": "h", "kind": "static",
                           "status": "met", "checklist_index": j,
                           "cites": [cite(1 if j == 0 else at[j])]}
                          for j in asked]}]}
        return {"verdicts": [{
            "item_index": i, "met": False, "evidence": f"gap {i}",
            "parts": [{"requirement": "x", "kind": "static",
                       "status": "unmet", "checklist_index": 0,
                       "cites": [cite(1)]}]}
            for i in (1, 2) if f'"item_index": {i}' in kw["user_prompt"]]}
    return fake


def _gate(leerie, st, tree, items, caps, **kw):
    try:
        return asyncio.run(leerie._delivery_judge_unmet(
            "t", items, tree, st, caps, MODELS, EFFORTS, "pre", **kw))
    except leerie.DeliveryJudgeBudgetExceeded as e:
        return e


def test_an_item_with_thousands_of_hunks_never_starves_the_small_items(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: one item listing 3,000 hunks (150 judge calls a
    sample) beside two small items, in a read whose bound is 60 calls. The
    big item's pack runs away and is refused at the read's bound; the small
    items' pack keeps its share, asks all three samples, and both items are
    confirmed unmet with their evidence. Before, the big pack's spend
    refused the small pack's re-samples: every item refused, no verdict."""
    tree, base = _tree(tmp_path, 3000)
    items = [BIG, SMALL_1, SMALL_2]
    st = _state(leerie, tmp_path, base, items)
    sids: list[str] = []
    monkeypatch.setattr(leerie, "claude_p", _judge(tree, sids))
    # A cap that lists every hunk keeps a pack able to outrun its share:
    # under the default an item's entries are bounded (#1141; DESIGN §8 *An
    # item's judgment is bounded and its unit stable*), and the share rule
    # is about any pack that runs past its share, whatever its size.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 150,
            "delivery_set_members": 10_000}
    details: dict = {}
    routing: dict = {}
    got = _gate(leerie, st, tree, items, caps, item_details=details,
                routing=routing)
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded)
    assert got.refused == [0]
    assert got.partial == ([{"item_index": 1, "item": SMALL_1["item"],
                             "evidence": "gap 1"},
                            {"item_index": 2, "item": SMALL_2["item"],
                             "evidence": "gap 2"}], 3, None)
    # The whole bound was spent, never more: the big pack took what the
    # small pack left.
    assert (got.calls, got.bound) == (60, 60.0)
    assert st.data["delivery_judge_worker_count"] == 60
    small = [s for s in sids if s.startswith("delivery_judge-pre-p0-")]
    assert small == [f"delivery_judge-pre-p0-s{k}" for k in range(3)]
    assert [(d["unmet_votes"], d["samples"]) for d in
            (details[1], details[2])] == [(3, 3), (3, 3)]
    # The refused item is unknown to every reader of the details.
    assert details[0]["refused"] is True and details[0]["samples"] == 0
    assert leerie._judged_unknown_reason(details[0]) == (
        "the delivery judge's read was refused at its bound before it "
        "judged it")
    assert routing["refused"] == [0]


def test_a_read_that_fits_its_bound_spends_what_it_always_did(
        leerie, tmp_path, monkeypatch):
    """The same three items with 1,000 hunks (50 calls a sample): the read
    fits its 60-call bound, and every pack finishes with the 54 calls it
    spent before the shares existed. A share that refused a pack as soon as
    it passed its own share, while another pack still held one, refused the
    big item here at 34 calls."""
    tree, base = _tree(tmp_path, 1000)
    items = [BIG, SMALL_1, SMALL_2]
    st = _state(leerie, tmp_path, base, items)
    sids: list[str] = []
    monkeypatch.setattr(leerie, "claude_p", _judge(tree, sids))
    # A cap that lists every hunk keeps a pack able to outrun its share:
    # under the default an item's entries are bounded (#1141; DESIGN §8 *An
    # item's judgment is bounded and its unit stable*), and the share rule
    # is about any pack that runs past its share, whatever its size.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 150,
            "delivery_set_members": 10_000}
    details: dict = {}
    got = _gate(leerie, st, tree, items, caps, item_details=details)
    assert got == ([{"item_index": 1, "item": SMALL_1["item"],
                     "evidence": "gap 1"},
                    {"item_index": 2, "item": SMALL_2["item"],
                     "evidence": "gap 2"}], 4, None)
    assert len(sids) == 54
    assert leerie._judged_unknown_reason(details[0]) is None


def test_a_refused_contract_pack_keeps_the_other_packs_verdicts(
        leerie, tmp_path, monkeypatch):
    """The contract rides pack 0 with the small item; the hunk item is
    judged alone in pack 1. Bound 4: the enumerator, pack 0's first sample,
    pack 1's one call and pack 0's second sample; pack 0's third sample is
    refused. The read reports pack 1's verdict, pack 0's item as refused and
    the contract unread. Before, the refusal in the contract pack was
    raised bare, with no `partial`: every reader read a crashed gate."""
    tree, base = _tree(tmp_path, 20)
    items = [BIG, SMALL_1]
    st = _state(leerie, tmp_path, base, items)
    sids: list[str] = []
    monkeypatch.setattr(leerie, "claude_p", _judge(tree, sids))
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 10}
    details: dict = {}
    got = _gate(leerie, st, tree, items, caps, item_details=details,
                contract_ctx=CONTRACT)
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded)
    assert got.refused == [1]
    assert got.partial == ([], 1, None)
    assert sorted(sids) == sorted([
        "delivery_enumerator-pre", "delivery_judge-pre-p0-s0",
        "delivery_judge-pre-p0-s1", "delivery_judge-pre-p1-s0"])
    assert details[0]["samples"] == 1 and "refused" not in details[0]
    assert details[1]["refused"] is True


def test_the_pre_judge_keeps_the_verdicts_a_refused_read_reached(
        leerie, tmp_path, monkeypatch):
    """`_run_delivery_prejudge` over two items judged in packs of one: item
    0's pack flags it and is refused at the read's bound on its second
    sample; item 1's pack reads it met. The gate is recorded: no item
    routed unmet on a read that never finished, item 1 met, item 0 unknown
    because the read was refused. Before, any refusal was "gate skipped
    (advisory)" and nothing was recorded."""
    leerie_root = tmp_path / ".leerie"
    run_dir = leerie_root / "runs" / "r"
    staging = _delivery_tree(leerie._staging_path(run_dir))
    items = [{"item": "the API returns paginated results"},
             {"item": "the deliverable never references the term"}]
    st = leerie.State(leerie_root, "r")
    st.data = {"task": "t", "worker_count": 0, "required_items": items}
    st.repo_set("working_branch", "main")
    st.repo_set("base_sha", _git(staging, "rev-parse", "HEAD"))
    st.save()

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        i = 0 if '"item_index": 0' in kw["user_prompt"] else 1
        return {"verdicts": [_judge_verdict(i, i == 1, f"read {i}")]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lines.append)
    # Bound 0.4 * 10 = 4, a share of 1 per pack after two enumerator calls
    # (one per pack): item 0's first sample, then its second waits on item
    # 1's share; item 1's one sample spends the last call, and item 0's
    # second sample is refused.
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 10,
            "d1_pack_items": 1}
    unmet = asyncio.run(leerie._run_delivery_prejudge(
        run_dir, st, caps, {"delivery_judge": "sonnet"},
        {"delivery_judge": "medium"}))
    assert unmet == []
    gate = st.data["delivery_gate"]
    assert gate["unmet_before"] == [] and gate["samples_before"] == 1
    entries = leerie._verdict_pass_entries("before", gate["judged_before"])
    assert {e["id"]: e["verdict"] for e in entries.values()} == {
        0: "unknown", 1: "met"}
    assert entries["item:0:before"]["reason"].startswith(
        "the delivery judge's read was refused at its bound")
    assert gate["routed_before"]["refused"] == [0]
    assert not [ln for ln in lines if "gate skipped" in ln]


# A read that ends takes a second or two; one that outlasts this stands still.
_STANDS_STILL_SEC = 60


def _read_one_item_packs(leerie, tmp_path, monkeypatch, max_workers: int,
                         fails: int | None = None):
    """One read of five items judged in packs of one, each flagged unmet, so
    each pack wants three samples. The five enumerator calls come first.
    `fails` names an item whose judge call fails. Returns (outcome, judge
    calls per item)."""
    tree, base = _tree(tmp_path, 1)
    items = [{"item": f"behaviour {i} holds", "verifiability": "tree"}
             for i in range(5)]
    st = _state(leerie, tmp_path, base, items)
    asked = dict.fromkeys(range(5), 0)

    async def fake(**kw):
        await asyncio.sleep(0)
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        i = int(re.search(r'"item_index": (\d+)',
                          kw["user_prompt"]).group(1))
        asked[i] += 1
        if i == fails:
            raise leerie.WorkerError("the judge's call failed")
        return {"verdicts": [_judge_verdict(i, False, f"gap {i}")]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": max_workers,
            "d1_pack_items": 1, "max_parallel": 3}

    async def read():
        return await asyncio.wait_for(leerie._delivery_judge_unmet(
            "t", items, tree, st, caps, MODELS, EFFORTS, "pre"),
            _STANDS_STILL_SEC)
    try:
        return asyncio.run(read()), asked
    except leerie.WorkerError as e:
        return e, asked


@pytest.mark.parametrize("max_workers,left", [
    (17, 2),    # bound 6.8: fewer calls than packs, so no share at all
    (25, 5),    # bound 10.0: exactly one call a pack
    (30, 7),    # bound 12.0: a share of 1 and two calls left over
    (38, 11)])  # bound 15.2: a share of 2 and one call left over
def test_packs_that_outrun_the_read_are_refused_and_never_wait_for_ever(
        leerie, tmp_path, monkeypatch, max_workers, left):
    """Every pack wants more than its share of a read too small for them
    all: the read spends every call it can make, each pack gets at least its
    whole-call share, and the read ends refused. A share cut as a fraction
    reserved calls no pack could make, and every pack waited for it."""
    got, asked = _read_one_item_packs(leerie, tmp_path, monkeypatch,
                                      max_workers)
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded), repr(got)
    assert got.calls == math.ceil(got.bound) == 5 + left
    assert sum(asked.values()) == left
    assert min(asked.values()) >= left // 5


def test_a_failed_call_ends_the_read_while_other_packs_hold_shares(
        leerie, tmp_path, monkeypatch):
    """A failed call spends the read (#1229), so what the open packs had not
    spent is no longer there to wait for: with calls to spare, the read ends
    with that failure. The shares outlived it, and the four other packs
    waited for each other's."""
    got, asked = _read_one_item_packs(leerie, tmp_path, monkeypatch, 200,
                                      fails=0)
    assert type(got) is leerie.WorkerError, repr(got)
    assert str(got) == "the judge's call failed"
    assert asked[0] == 1


def test_five_packs_that_fit_the_read_finish(leerie, tmp_path, monkeypatch):
    got, asked = _read_one_item_packs(leerie, tmp_path, monkeypatch, 200)
    unmet, samples, contract = got
    assert [(u["item_index"], u["evidence"]) for u in unmet] == [
        (i, f"gap {i}") for i in range(5)]
    assert (samples, contract) == (15, None)
    assert set(asked.values()) == {3}
