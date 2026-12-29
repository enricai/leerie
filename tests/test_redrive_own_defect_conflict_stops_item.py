"""A conflict stops the item that drives it, matched by what it is between
(DESIGN §8 *A defect the group's own lines introduce is judged, and given
back, in the round*: *A conflict stops the item that drives it, matched by
what it is between*; rule 2 *A probe of an item in conflict is the
resolver's question*; #1480).

Measured (a target repository, TypeScript, leerie 0.113.442): an item was
handed three probes, each inventing a new input shape the task never named.
Each fix of one wrote the same class of regression (an ordinary name/value
array treated as the new kind). Leerie declared an own-defect conflict
twice, under two defect ids at other lines, and still handed the item to an
escalated round between them, then left it unrouted for budget. The
conflict stopped only the defect: the item side kept its rounds, on every
fresh probe key.

Real `_own_defect_settle`, `_redrive_own_defect_contests`,
`_redrive_contests_by_item`, `_redrive_item_notes`, `_redrive_contest_text`
and — for the reading side — the real `_run_delivery_detection` /
`_falsify_items` path with only `claude_p` stubbed. Synthetic text.
"""
from __future__ import annotations

import pytest

from tests.test_falsifier_reading_settled import (_answer, _detect,
                                                  _one_run, _reading_qs,
                                                  _stub)

ITEM = 3
PROCESS_ITEM = 1
DEFECT = {"kind": "set_aside_refused", "where": "src/gen.ts:40-44",
          "file": "src/gen.ts", "line": 40,
          "concrete_case": "an ordinary [{name, value}] answers array is "
                           "read as the new array kind and its values are "
                           "replayed from the recording",
          "why_ships_a_defect": "no regressions"}
DEFECT_2 = {**DEFECT, "where": "src/gen.ts:900-904", "line": 900}
N_ITEMS = 5


def _probe_file(tmp_path, name: str) -> dict:
    """A saved probe `{dir, file}` that is a regular file, as a fixer may be
    shown it (`_falsifier_shown_probe`)."""
    d = tmp_path / "probes" / name
    (d / "src").mkdir(parents=True)
    (d / "src" / f"{name}.test.ts").write_text("it('x', () => {})\n")
    return {"dir": str(d), "file": f"src/{name}.test.ts"}


def _row(i: int, saved: dict, key: str) -> dict:
    """Item `i`'s `delivery_gate.items` row with one confirmed falsifier
    sample whose saved probe is `saved` (a fresh input shape: its own key)."""
    return {"item_index": i, "item": f"item {i}", "falsifier": {
        "confirmed": True, "samples": [{
            "confirmed": True, "lead_sets": [], "probe_saved": saved,
            "case_name": f"case {key}", "case_id": f"id-{key}",
            "assertion_quote": "expect(x).toBe(y)",
            "item_span_quote": f"item {i}", "reason": "it fails"}]}}


def _key(leerie, row: dict) -> list[str]:
    """The evidence keys a note of `row` carries (`_redrive_evidence_keys`):
    a fresh probe is a fresh key."""
    return leerie._redrive_evidence_keys({"by": ["falsifier"]}, row)


def _notes(leerie, rec: dict, rows: list[dict], unmet: list[int],
           claims: dict) -> list[tuple[int, list[str]]]:
    """The item notes a later round is handed: the real note builder, with
    the item contests the re-drive reads (`item_split`)."""
    notes, _records = leerie._redrive_item_notes(
        [{"item_index": i, "item": f"item {i}", "by": ["falsifier"]}
         for i in unmet],
        claims, N_ITEMS, rows, shown_idx=set(),
        contested=set(leerie._redrive_contests_by_item(
            rec.get("contested_probes"))))
    return [(n["item_index"], n["evidence_keys"]) for n in notes]


def _round(leerie, rec: dict, live: list[dict], after: dict, own: list,
           *, rnd: int, answer: str = "fixed", error: bool = False) -> dict:
    """One kept re-drive round whose commit carries `own`, its own lines'
    solution defects, after its worker was given them back once and
    answered `answer`: the settle the verdict runs."""
    keys = [leerie._solution_defect_key(d) for d in own]
    reask = {"post_sha": f"c{rnd}", "defects": keys}
    if error:
        reask["error"] = "no session to resume"
    ge = {"group": 0, "probes_after": after, "own_defect_reasks": [reask],
          "defect_answers": {k: {"answer": answer} for k in keys}}
    vrec = {"round": rnd, "group": 0, "live": live, "pre_sha": f"p{rnd}"}
    leerie._own_defect_settle(rec, ge, vrec, own)
    return ge


def _item_note(i: int, saved: dict, key: str, **extra) -> dict:
    return {"kind": "unmet_item", "key": f"item-{i}", "item_index": i,
            "probe": {"file": saved["file"], "dir": saved["dir"]},
            "evidence_keys": [f"falsifier:{key}"], **extra}


def test_successive_new_probes_of_an_item_stop_after_its_first_conflict(
        leerie, tmp_path):
    """The issue's class: every round's probe of the item is a new shape
    (a new evidence key). Before the first conflict each is handed; after
    the first own-defect conflict none is — not the probe the conflict was
    about, nor any probe drawn later — and no second conflict under another
    defect id can be reached."""
    claims = {ITEM: {"kind": "deliverable", "claimed_by": ["s1"]}}
    rec: dict = {"conflicts": [], "contested_probes": []}
    p1 = _probe_file(tmp_path, "shape-one")
    rows = [_row(ITEM, p1, "k1")]
    first = _key(leerie, rows[0])
    assert _notes(leerie, rec, rows, [ITEM], claims) == [(ITEM, first)]
    _round(leerie, rec, [_item_note(ITEM, p1, "k1")], {str(ITEM): "pass"},
           [dict(DEFECT)], rnd=1)
    assert [c.get("own_defect") for c in rec["conflicts"]] == [True]
    # Two later probes, each inventing another input shape: never handed.
    seen = [first]
    for name, key in (("shape-two", "k2"), ("shape-three", "k3")):
        rows = [_row(ITEM, _probe_file(tmp_path, name), key)]
        assert _key(leerie, rows[0]) not in seen
        seen.append(_key(leerie, rows[0]))
        assert _notes(leerie, rec, rows, [ITEM], claims) == []
    # The defect side stays stopped, as before.
    assert (leerie._solution_defect_key(DEFECT)
            in leerie._redrive_conflicted(rec))


def test_the_contest_names_the_item_and_its_findings(leerie, tmp_path):
    """Values, not keys: the contest is the item's, carries what it is
    between, and the outcome's reason names both sides."""
    rec: dict = {"conflicts": [], "contested_probes": []}
    p1 = _probe_file(tmp_path, "shape-one")
    _round(leerie, rec, [_item_note(ITEM, p1, "k1")], {str(ITEM): "pass"},
           [dict(DEFECT), dict(DEFECT_2)], rnd=2)
    (c,) = rec["contested_probes"]
    assert c == {
        "item_index": ITEM, "kind": "own_defect",
        "probe_test_file": p1["file"], "tests": [], "round": 2, "group": 0,
        "defects": [
            {"key": leerie._solution_defect_key(DEFECT),
             "kind": "set_aside_refused", "where": "src/gen.ts:40-44",
             "concrete_case": DEFECT["concrete_case"]},
            {"key": leerie._solution_defect_key(DEFECT_2),
             "kind": "set_aside_refused", "where": "src/gen.ts:900-904",
             "concrete_case": DEFECT["concrete_case"]}]}
    text = leerie._redrive_contest_text(c)
    assert text.startswith(f"item {ITEM}: making its confirmed falsifier "
                           f"probe {p1['file']} pass wrote solution "
                           "defect(s) [set_aside_refused] src/gen.ts:40-44; "
                           "[set_aside_refused] src/gen.ts:900-904")
    assert text.endswith("a person decides; the item stays unmet")
    # A contest recorded once per item: a later conflict adds no second one.
    _round(leerie, rec, [_item_note(ITEM, p1, "k9")], {str(ITEM): "pass"},
           [dict(DEFECT_2)], rnd=3)
    assert [x["round"] for x in rec["contested_probes"]] == [2]


def test_only_the_driven_side_is_contested(leerie, tmp_path):
    """No real work is stopped: a process item's probe (its later probes are
    the regressions to fix), an item handed with no probe, and an item whose
    probe the round did not make pass are not on the driven side — each is
    still handed later; only the item the round fixed at the defect's price
    is contested. Only the probe stops: the item's judge evidence is still
    handed."""
    claims = {ITEM: {"kind": "deliverable", "claimed_by": ["s1"]},
              PROCESS_ITEM: {"kind": "process", "claimed_by": ["s1"]},
              2: {"kind": "deliverable", "claimed_by": ["s1"]},
              4: {"kind": "deliverable", "claimed_by": ["s1"]}}
    rec: dict = {"conflicts": [], "contested_probes": []}
    pi, pp, p2 = (_probe_file(tmp_path, n) for n in ("i3", "i1", "i2"))
    live = [_item_note(ITEM, pi, "a"),
            _item_note(PROCESS_ITEM, pp, "b", process=True),
            _item_note(2, p2, "c"),
            {"kind": "unmet_item", "key": "item-4", "item_index": 4,
             "evidence_keys": ["judge"]}]
    _round(leerie, rec, live, {str(ITEM): "pass", str(PROCESS_ITEM): "pass",
                               "2": "fail"}, [dict(DEFECT)], rnd=1)
    assert [c["item_index"] for c in rec["contested_probes"]] == [ITEM]
    later = [_row(2, _probe_file(tmp_path, "i2-later"), "c2"),
             _row(ITEM, _probe_file(tmp_path, "i3-later"), "a2")]
    notes, _r = leerie._redrive_item_notes(
        [{"item_index": 2, "item": "item 2", "by": ["falsifier"]},
         {"item_index": 4, "item": "item 4", "by": ["judge"],
          "evidence": "the judge's reading"},
         {"item_index": ITEM, "item": "item 3", "by": ["falsifier", "judge"],
          "evidence_by": {"judge": "the judge's reading"}}],
        claims, N_ITEMS, later,
        shown_idx=set(),
        contested=set(leerie._redrive_contests_by_item(
            rec["contested_probes"])))
    got = {n["item_index"]: n for n in notes}
    assert got[2]["evidence_keys"] == _key(leerie, later[0])
    assert got[4]["evidence_keys"] == ["judge"]
    assert got[ITEM]["by"] == ["judge"] and "probe" not in got[ITEM]


@pytest.mark.parametrize("answer,error", [("not_attempted", False),
                                          ("in_run_test", False),
                                          ("fixed", True)])
def test_no_attempt_no_conflict_no_contest(leerie, tmp_path, answer, error):
    """Only an attempt repeats (#1144): an own defect answered other than
    `fixed`, or a hand-back that failed, records no conflict — and so no
    item contest."""
    rec: dict = {"conflicts": [], "contested_probes": []}
    p1 = _probe_file(tmp_path, "shape-one")
    _round(leerie, rec, [_item_note(ITEM, p1, "k1")], {str(ITEM): "pass"},
           [dict(DEFECT)], rnd=1, answer=answer, error=error)
    assert rec["conflicts"] == [] and rec["contested_probes"] == []


def _seed_conflict(st, item: int) -> dict:
    c = {"item_index": item, "kind": "own_defect",
         "probe_test_file": "src/shape-one.test.ts", "tests": [],
         "round": 1, "group": 0,
         "defects": [{"key": "solution-defect-0123456789abcdef",
                      "kind": "set_aside_refused",
                      "where": "src/gen.ts:40-44",
                      "concrete_case": DEFECT["concrete_case"]}]}
    st.data["delivery_redrive"] = {"contested_probes": [c]}
    st.save()
    return c


class TestAProbeOfAnItemInConflictIsTheResolversQuestion:
    def test_its_settled_sample_is_asked_with_the_finding_and_a_no_is_overreach(
            self, leerie, tmp_path, monkeypatch):
        """A sample that types its reading settled, of an item with no
        decided reading, is still the resolver's question once the item is
        in conflict; the question shows the finding and asks about the
        task's input class; `no` leaves it unconfirmed — no evidence."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 0)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []}, _answer("no"))
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        assert smp["reading"]["decision"] == "no"
        assert smp["reading"]["item_conflicts"][0]["defects"][0]["where"] \
            == "src/gen.ts:40-44"
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        (q,) = _reading_qs(st).values()
        assert "Declared conflicts of item 0" in q["question"]
        assert ("finding [set_aside_refused] at src/gen.ts:40-44: "
                + DEFECT["concrete_case"]) in q["question"]
        assert ("Does this probe's input lie within the inputs the task "
                "describes for this item?") in q["question"]

    def test_a_probe_inside_the_input_class_is_still_unmet_evidence(
            self, leerie, tmp_path, monkeypatch):
        """Keep: a probe inside the task's input class that fails is still
        unmet evidence — the resolver's `yes` confirms it, the item reads
        unmet."""
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 0)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _answer("yes", task_asks="all"))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["reading"]["decision"] == "yes"
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_another_items_conflict_asks_nothing(self, leerie, tmp_path,
                                                 monkeypatch):
        """A conflict of another item changes nothing for this one: its
        settled sample is confirmed as before, no question asked."""
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 2)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []}, None)
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True and "reading" not in smp
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert _reading_qs(st) == {}
