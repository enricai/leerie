"""Two confirmed probes that drive one entry point to opposite outcomes are
never both enforced (DESIGN §8 *A confirmed probe's reading is the task's to
settle*, point 5; #910).

Live (a target repository, leerie 0.113.17x): item 2's probe expected a
later call, made after an earlier read wedged, to start a fresh read; a
round made it pass and was kept, so it was watched. The next reads confirmed
probes of items 0 and 6 expecting no new read while the previous one is
pending. The trade-off judge found each pair on the same entry point with
opposite outcomes, on a line the task states (item 6's words) and code can
decide exactly: `holds`, so both new probes stayed confirmed — and nothing
touched the kept one. It stayed watched and handed: the kept round was
rolled back for flipping items 0 and 6, and item 2 was driven again from
the start, a round that could only succeed by flipping them again.
`roll_back_flips` recorded `flip_rollbacks`, which nothing reads, and no
trade pair.

Two halves, each through the real path with only `claude_p` stubbed:
- the judge now says which probe's outcome the stated line's words take
  (`line_side`): `new` withdraws the kept probe as evidence, `kept` leaves
  the new probe unconfirmed (`yields`), anything else pulls;
- a flip rollback pairs the probe the culprit group was handed with the
  other item's probe it flipped (`trade_pairs`), and the same pair twice
  contests the handed probe (`contested_probes`, kind `probe_pair`).
Synthetic text.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_delivery_detection import EFFORTS, MODELS
from tests.test_falsifier_reading_settled import _answer
from tests.test_met_items_refalsified_after_kept_rounds import (
    Replay, _fix_mul, _fix_mul_undo_add)
from tests.test_probe_tradeoff import (KEPT_CASE, KEPT_QUOTE, NEW_QUOTE,
                                       PROPERTY, _detect, _pair, _stub,
                                       _stub_contested, _watched_run)

TASK_QUOTE = "add(2, 3) returns 5"


def _stated(side: str) -> dict:
    return _pair(line_stated=True, line_exact=True, line_side=side,
                 task_quote=TASK_QUOTE)


class TestTheStatus:
    @pytest.mark.parametrize("over, status", [
        ({"line_stated": True, "line_exact": True, "line_side": "new"},
         "holds"),
        ({"line_stated": True, "line_exact": True, "line_side": "kept"},
         "yields"),
        # The words name the property but state neither outcome.
        ({"line_stated": True, "line_exact": True, "line_side": "neither"},
         "pulls"),
        # No side given: the line is not decided for either probe.
        ({"line_stated": True, "line_exact": True}, "pulls"),
        # A side the words take, on a line code cannot decide exactly.
        ({"line_stated": True, "line_exact": False, "line_side": "new"},
         "pulls"),
        ({"line_stated": False, "line_exact": True, "line_side": "kept"},
         "pulls"),
        # Not opposite outcomes, or another entry point: no line at all.
        ({"opposite_outcomes": False, "line_side": "kept"}, "holds"),
        ({"same_entry_point": False, "line_side": "kept"}, "holds"),
    ])
    def test_the_line_side_decides_a_stated_exact_line(self, leerie, over,
                                                       status):
        assert leerie._probe_tradeoff_status(_pair(**over), []) == status
        assert leerie._probe_tradeoff_status(_pair(**over), ["x"]) \
            == "unsettled"

    def test_the_schema_requires_the_side(self, leerie):
        pair = leerie.SCHEMAS["probe_tradeoff_judge"]["properties"][
            "pairs"]["items"]
        assert "line_side" in pair["required"]
        assert pair["properties"]["line_side"]["enum"] == [
            "new", "kept", "neither"]


class TestALineTheTaskDecidesForTheNewProbe:
    def test_the_kept_probe_on_the_other_side_is_withdrawn(
            self, leerie, tmp_path, monkeypatch):
        """The #910 shape: the new probe stays confirmed, and the kept probe
        expecting the opposite leaves the watched set, its item's kept reads
        go, the verdict records it, and the PR says why."""
        st, caps, head = _watched_run(leerie, tmp_path, monkeypatch)
        st.data["delivery_item_reads"] = {"0" * 40: {
            "3": {"row": {"item_index": 3}, "unmet": None},
            "1": {"row": {"item_index": 1}, "unmet": None}}}
        st.save()
        _stub(leerie, monkeypatch, st,
              {"pairs": [_stated("new")], "explanation": "stated"})
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        (v,) = st.data["probe_tradeoffs"]
        assert smp["tradeoff"] == {"key": v["key"], "status": "holds",
                                   "pulls_against": [], "withdrew": [3]}
        (p,) = v["pairs"]
        assert (p["status"], p["withdraws_kept"], p["line_side"]) == (
            "holds", True, "new")
        assert v["withdrew"] == [3]
        # Gone from the watch: no later round is rolled back to keep it.
        assert leerie._ratchet_watch(st) == {}
        # Item 3's kept reads are dropped; another item's stay.
        assert st.data["delivery_item_reads"]["0" * 40] == {
            "1": {"row": {"item_index": 1}, "unmet": None}}
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        lines = leerie._pr_probe_tradeoff_lines(st.data)
        assert lines[0].startswith("Each pair below drives one entry point "
                                   "to opposite outcomes")
        assert lines[2] == (
            f"- Item 3's kept probe `test_kept_probe.py` (\"{KEPT_CASE}\", "
            f"`{KEPT_QUOTE}`) was withdrawn as evidence: item 0's probe "
            f"`{v['probe_test_file']}` (\"test_add_returns_the_sum\", "
            f"`{NEW_QUOTE}`) expects the opposite on {PROPERTY}, the task "
            f"says: \"{TASK_QUOTE}\"")
        body = leerie._format_pr_end_state_section(st.data)
        assert "## Trade-offs between required items" in body

    def test_the_rechecks_row_sample_is_withdrawn(self, leerie, tmp_path,
                                                  monkeypatch):
        """The re-drive's re-check (`_redrive_falsify_met`): item 3's row
        still carries the kept probe as its confirmed sample, so it is
        marked withdrawn there and the item reads without it."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        kept = dict(st.data["delivery_ratchet"]["watch"]["3"]["sample"])
        gate = st.data.setdefault("delivery_gate", {})
        gate["items"] = [{"item_index": 3, "verdict": "unmet",
                          "by": ["falsifier"],
                          "falsifier": {"confirmed": True,
                                        "samples": [dict(kept)]}}]
        st.save()
        _stub(leerie, monkeypatch, st,
              {"pairs": [_stated("new")], "explanation": "stated"})
        out = {0: {"unmet": False, "by": [], "evidence": ""}}
        asyncio.run(leerie._redrive_falsify_met(
            st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir),
            out))
        assert out[0]["unmet"] is True and out[0]["by"] == ["falsifier"]
        (v,) = st.data["probe_tradeoffs"]
        row3 = next(r for r in st.data["delivery_gate"]["items"]
                    if r["item_index"] == 3)
        (s3,) = row3["falsifier"]["samples"]
        assert s3["confirmed"] is False
        assert s3["withdrawn"] == {"tradeoff": v["key"], "by_item": 0}
        assert row3["falsifier"]["confirmed"] is False
        assert leerie._falsifier_withdrawn(row3) is True
        assert leerie._ratchet_watch(st) == {}

    def test_a_probe_its_reading_leaves_unconfirmed_withdraws_nothing(
            self, leerie, tmp_path, monkeypatch):
        """The withdrawal waits for the sample's reading: a resolver `no`
        leaves the new probe unconfirmed, so it is no evidence against the
        kept one."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub_contested(leerie, monkeypatch, st,
                        {"pairs": [_stated("new")], "explanation": "stated"},
                        _answer("no", task_asks="none"))
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["tradeoff"]["status"] == "holds"
        assert smp["confirmed"] is False
        assert "withdrew" not in smp["tradeoff"]
        assert sorted(leerie._ratchet_watch(st)) == [3]
        (v,) = st.data["probe_tradeoffs"]
        assert "withdrew" not in v
        assert leerie._pr_probe_tradeoff_lines(st.data) == []


class TestALineTheTaskDecidesForTheKeptProbe:
    def test_the_new_probe_yields_and_withdraws_nothing(
            self, leerie, tmp_path, monkeypatch):
        """The same pair swapped: the stated words take the kept probe's
        side, so the new probe is no evidence — never confirmed, never
        withdrawing the probe the task's words back."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [_stated("kept")], "explanation": "stated"})
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        (v,) = st.data["probe_tradeoffs"]
        assert v["status"] == "yields"
        assert smp["tradeoff"] == {"key": v["key"], "status": "yields",
                                   "pulls_against": [], "yields_to": [3]}
        assert row0["falsifier"]["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        assert sorted(leerie._ratchet_watch(st)) == [3]
        lines = leerie._pr_probe_tradeoff_lines(st.data)
        assert lines[2] == (
            f"- Item 0's probe `{v['probe_test_file']}` "
            f"(\"test_add_returns_the_sum\", `{NEW_QUOTE}`) was not counted "
            f"as unmet: it expects the opposite of item 3's kept probe "
            f"`test_kept_probe.py` (\"{KEPT_CASE}\", `{KEPT_QUOTE}`) on "
            f"{PROPERTY}, the task says: \"{TASK_QUOTE}\"")

    def test_words_that_take_neither_side_pull(self, leerie, tmp_path,
                                               monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [_stated("neither")], "explanation": "stated"})
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is False
        assert smp["tradeoff"]["status"] == "pulls"
        assert smp["tradeoff"]["pulls_against"] == [3]
        assert sorted(leerie._ratchet_watch(st)) == [3]


# --- the re-drive: a flip between two items' confirmed probes ------------

MUL_PROBE_FILE = "test_mul_probe.py"
MUL_CASE = "test_mul_returns_the_product"
MUL_PROBE = ("from calc import mul\n\n\n"
             f"def {MUL_CASE}():\n"
             "    assert mul(2, 3) == 6\n")


def _item1_unmet_by_a_probe(r: Replay, tmp_path) -> None:
    """Item 1 is unmet by a confirmed falsifier probe (`mul(2, 3) == 6`,
    failing on the start, where mul adds), so the group driving it is
    handed that probe's evidence key."""
    d = tmp_path / "item1-probe"
    d.mkdir()
    (d / MUL_PROBE_FILE).write_text(MUL_PROBE)
    smp = {"confirmed": True, "case_id": f"{MUL_PROBE_FILE}::{MUL_CASE}",
           "case_name": MUL_CASE, "assertion_quote": "assert mul(2, 3) == 6",
           # It read no held-out set, so a fixer may be shown it.
           "lead_sets": [],
           "probe_saved": {"dir": str(d), "file": MUL_PROBE_FILE}}
    gate = r.st.data["delivery_gate"]
    gate["unmet_final"][0]["by"] = ["falsifier"]
    gate["unmet_final"][0]["evidence_by"] = {"falsifier": "mul(2, 3) is 5"}
    row1 = next(x for x in gate["items"] if x["item_index"] == 1)
    row1.update(by=["falsifier"], falsifier={"confirmed": True,
                                             "samples": [smp]})
    r.st.save()


def _replay(leerie, tmp_path, monkeypatch, trade_pairs=None) -> Replay:
    tmp_path.mkdir(parents=True, exist_ok=True)
    r = Replay(leerie, tmp_path, monkeypatch,
               edit=[_fix_mul_undo_add, _fix_mul, _fix_mul])
    _item1_unmet_by_a_probe(r, tmp_path)
    if trade_pairs is not None:
        # What an earlier re-drive pass recorded: the record carries its
        # trade pairs from pass to pass, and a handed key is handed once
        # per pass (rule 8), so a repeat meets it in a later pass.
        r.st.data["delivery_redrive"] = {"trade_pairs": trade_pairs}
        r.st.save()
    r.run()
    return r


def test_a_cross_item_flip_is_a_trade_pair_and_the_second_contests(
        leerie, tmp_path, monkeypatch):
    """Item 1's handed probe passes on the group's commit, and the commit
    turns item 0's confirmed probe from passing to failing, so the group is
    rolled back. The rollback records the pair of the two probes; a pass
    that meets the same pair again contests item 1's probe, and the outcome
    names both."""
    r = _replay(leerie, tmp_path / "first", monkeypatch)
    rec = r.st.data["delivery_redrive"]
    (g1,) = [g for rd in rec["rounds"] for g in rd["groups"]
             if g.get("handed_probes")]
    (h,) = g1["handed_probes"]
    assert h["key"].startswith("1:falsifier:")
    assert h["file"] == MUL_PROBE_FILE
    assert g1["rolled_back"] is True
    assert [c["item_index"] for c in g1["flip_regressed"]] == [0]
    (pair,) = rec["trade_pairs"]
    assert pair[0] == h["key"] and pair[1].startswith("0:falsifier:")
    assert [c for c in rec["contested_probes"]
            if c.get("kind") == "probe_pair"] == []

    r2 = _replay(leerie, tmp_path / "second", monkeypatch,
                 trade_pairs=[pair])
    rec2 = r2.st.data["delivery_redrive"]
    assert rec2["trade_pairs"] == [pair]
    (c,) = [c for c in rec2["contested_probes"]
            if c.get("kind") == "probe_pair"]
    assert (c["item_index"], c["other_item"]) == (1, 0)
    assert c["probe_test_file"] == MUL_PROBE_FILE
    assert c["watched_case"].endswith("test_add_returns_the_sum")
    assert leerie._redrive_contest_text(c) == (
        f"item 1: its confirmed falsifier probe {MUL_PROBE_FILE} and item "
        f"0's confirmed probe case {c['watched_case']} cannot both pass "
        "with the approaches tried — making the first pass turned the "
        "second from passing to failing twice (the last in round "
        f"{c['round']}, group {c['group']}); each change was rolled back "
        "and the probe is not driven again — the two probes read the task "
        "two ways, a person decides; the item stays unmet")


def test_the_flip_pair_is_each_handed_probe_against_the_flipped_one(
        leerie, tmp_path):
    d = tmp_path / "p"
    d.mkdir()
    (d / MUL_PROBE_FILE).write_text(MUL_PROBE)
    smp = {"confirmed": True, "case_id": f"{MUL_PROBE_FILE}::{MUL_CASE}",
           "probe_saved": {"dir": str(d), "file": MUL_PROBE_FILE}}
    k = leerie._redrive_probe_key({"falsifier": {"samples": [smp]}})
    assert leerie._redrive_flip_trade_pairs([
        ([{"key": "2:falsifier:aa", "file": "a.py"},
          {"key": f"4:{k}", "file": "b.py"}], 4, smp)]) == [
        ("2:falsifier:aa", f"4:{k}")]
    # A flipped sample with no readable saved probe pairs with nothing.
    assert leerie._redrive_flip_trade_pairs([
        ([{"key": "2:falsifier:aa", "file": "a.py"}], 4,
         {"confirmed": True, "case_id": "x"})]) == []
