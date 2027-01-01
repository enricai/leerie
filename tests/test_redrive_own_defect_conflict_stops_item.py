"""A conflict stops exactly what it is between: the probe it named and the
lines it located (DESIGN §8 *A defect the group's own lines introduce is
judged, and given back, in the round*: *A conflict stops exactly what it is
between: the probe it named and the lines it located*; rule 2 *A probe of an
item in conflict is the resolver's question*; #1480, #1551).

Measured (a target repository, TypeScript, leerie 0.113.442): an item was
handed three probes, each inventing a new input shape the task never named.
Each fix of one wrote the same class of regression (an ordinary name/value
array treated as the new kind). Leerie declared an own-defect conflict
twice, under two defect ids at other lines, and still handed the item to an
escalated round between them, then left it unrouted for budget. The
conflict stopped only the defect: the item side kept its rounds, on every
fresh probe key. #1480 first matched the contest by the item, which #1551
measured stopping probes on code the conflict is not about: the contest now
stops the probe it named and probes failing in its lines, and an item in
conflict gets no second trade (`tests/test_redrive_own_defect_conflict_scope.py`
drives that on the real re-drive path).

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


def _scope(leerie, rec: dict):
    """The re-drive's `conflict_scope` (`item_split`): each item's own-defect
    contests read by `_redrive_conflict_scope`. DEFECT carries no code, so
    placing it reads no git."""
    def scope(i, row):
        own = [c for c in rec.get("contested_probes") or []
               if c.get("kind") == "own_defect" and c["item_index"] == i]
        return leerie._redrive_conflict_scope([], own, row) if own else None
    return scope


def _split(leerie, rec: dict, unmet: list[dict], rows: list[dict],
           claims: dict) -> list[dict]:
    """The item notes a later round is handed: the real note builder, with
    the contests the re-drive reads (`item_split`)."""
    notes, _records = leerie._redrive_item_notes(
        unmet, claims, N_ITEMS, rows, shown_idx=set(),
        contested=leerie._redrive_item_wide_contests(
            rec.get("contested_probes")),
        conflict_scope=_scope(leerie, rec))
    return notes


def _notes(leerie, rec: dict, rows: list[dict], unmet: list[int],
           claims: dict) -> list[tuple[int, list[str]]]:
    notes = _split(leerie, rec, [{"item_index": i, "item": f"item {i}",
                                  "by": ["falsifier"]} for i in unmet],
                   rows, claims)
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
    leerie._own_defect_settle(rec, ge, vrec, own, rewritten=(), located={})
    return ge


def _item_note(i: int, saved: dict, key: str, **extra) -> dict:
    return {"kind": "unmet_item", "key": f"item-{i}", "item_index": i,
            "probe": {"file": saved["file"], "dir": saved["dir"]},
            "evidence_keys": [f"falsifier:{key}"], **extra}


def test_successive_new_probes_of_an_item_after_its_first_conflict(
        leerie, tmp_path):
    """The issue's class, scoped (#1551): every round's probe of the item is
    a new shape (a new evidence key). After the first own-defect conflict,
    the probe it named stays stopped, and so does a later probe whose failing
    run the runner places in the defect's lines; a later probe failing
    elsewhere is handed, carrying the conflicted defect — and a round whose
    fix of it writes its own defect again is rolled back, never a second
    conflict beside the first (#1480's second trade)."""
    claims = {ITEM: {"kind": "deliverable", "claimed_by": ["s1"]}}
    rec: dict = {"conflicts": [], "contested_probes": []}
    p1 = _probe_file(tmp_path, "shape-one")
    rows = [_row(ITEM, p1, "k1")]
    first = _key(leerie, rows[0])
    assert _notes(leerie, rec, rows, [ITEM], claims) == [(ITEM, first)]
    _round(leerie, rec, [_item_note(ITEM, p1, first[0].split(":", 1)[1])],
           {str(ITEM): "pass"}, [dict(DEFECT)], rnd=1)
    assert [c.get("own_defect") for c in rec["conflicts"]] == [True]
    # The probe the conflict named: stopped.
    assert _notes(leerie, rec, rows, [ITEM], claims) == []
    # A later shape the runner says fails in the defect's line: stopped.
    inside = _row(ITEM, _probe_file(tmp_path, "shape-two"), "k2")
    inside["falsifier"]["samples"][0].update(
        confirmed_sha="c1", failure_sites=[["src/gen.ts", 40]])
    assert _notes(leerie, rec, [inside], [ITEM], claims) == []
    # A later shape failing elsewhere: handed, with the conflicted defect.
    p3 = _probe_file(tmp_path, "shape-three")
    outside = _row(ITEM, p3, "k3")
    outside["falsifier"]["samples"][0].update(
        confirmed_sha="c1", failure_sites=[["src/gen.ts", 41],
                                           ["src/other.ts", 40]])
    [n] = _split(leerie, rec, [{"item_index": ITEM, "item": "item 3",
                                "by": ["falsifier"]}], [outside], claims)
    assert n["evidence_keys"] == _key(leerie, outside) != first
    assert n["probe"]["file"] == p3["file"]
    assert [d["key"] for d in n["conflicted"]] == [
        leerie._solution_defect_key(DEFECT)]
    # Its fix writes the same class of regression at other lines: no second
    # trade — rolled back, no second conflict, its probe contested too.
    ge = _round(leerie, rec, [n], {str(ITEM): "pass"}, [dict(DEFECT_2)],
                rnd=2)
    assert ge["item_conflict_retrade"] == {
        "items": [ITEM], "defects": [leerie._solution_defect_key(DEFECT_2)]}
    assert [c.get("round") for c in rec["conflicts"]] == [1]
    assert ("item_in_conflict", ) == tuple(
        c for c, _w in leerie._redrive_rollback_why(ge))
    assert [c["probe_key"] for c in rec["contested_probes"]] == [
        first[0], n["evidence_keys"][0]]
    assert _notes(leerie, rec, [outside], [ITEM], claims) == []
    # The defect side stays stopped, as before.
    assert (leerie._solution_defect_key(DEFECT)
            in leerie._redrive_conflicted(rec))


def test_the_contest_names_the_item_and_its_findings(leerie, tmp_path):
    """Values, not keys: the contest carries what it is between — the probe
    it named by its evidence key and each defect as its typed row — and the
    outcome's reason names both sides and what stays stopped."""
    rec: dict = {"conflicts": [], "contested_probes": []}
    p1 = _probe_file(tmp_path, "shape-one")
    _round(leerie, rec, [_item_note(ITEM, p1, "k1")], {str(ITEM): "pass"},
           [dict(DEFECT), dict(DEFECT_2)], rnd=2)
    (c,) = rec["contested_probes"]
    assert c == {
        "item_index": ITEM, "kind": "own_defect",
        "probe_test_file": p1["file"], "probe_key": "falsifier:k1",
        "tests": [], "round": 2, "group": 0,
        "defects": [
            {"key": leerie._solution_defect_key(DEFECT),
             "kind": "set_aside_refused", "where": "src/gen.ts:40-44",
             "file": "src/gen.ts", "line": 40,
             "why_ships_a_defect": "no regressions",
             "concrete_case": DEFECT["concrete_case"]},
            {"key": leerie._solution_defect_key(DEFECT_2),
             "kind": "set_aside_refused", "where": "src/gen.ts:900-904",
             "file": "src/gen.ts", "line": 900,
             "why_ships_a_defect": "no regressions",
             "concrete_case": DEFECT["concrete_case"]}]}
    text = leerie._redrive_contest_text(c)
    assert text.startswith(f"item {ITEM}: making its confirmed falsifier "
                           f"probe {p1['file']} pass wrote solution "
                           "defect(s) [set_aside_refused] src/gen.ts:40-44; "
                           "[set_aside_refused] src/gen.ts:900-904")
    assert ("so that probe, and any probe failing in the defect's lines, is "
            "not driven again, and no round may change those lines or trade "
            "the item again") in text
    assert text.endswith("a person decides; the item stays unmet until a "
                         "probe of it passes")
    # One contest per item and probe: the same probe again adds none, another
    # probe of the item its own.
    _round(leerie, rec, [_item_note(ITEM, p1, "k1")], {str(ITEM): "pass"},
           [dict(DEFECT_2)], rnd=3)
    assert [x["round"] for x in rec["contested_probes"]] == [2]
    _round(leerie, rec, [_item_note(ITEM, p1, "k9")], {str(ITEM): "pass"},
           [dict(DEFECT_2)], rnd=4)
    assert [(x["round"], x["probe_key"]) for x in rec["contested_probes"]] \
        == [(2, "falsifier:k1"), (4, "falsifier:k9")]


def test_only_the_driven_side_is_contested(leerie, tmp_path):
    """No real work is stopped: a process item's probe (its later probes are
    the regressions to fix), an item handed with no probe, and an item whose
    probe the round did not make pass are not on the driven side — each is
    still handed later; only the item the round fixed at the defect's price
    is contested. Only the probe stops: the item's judge evidence is still
    handed, and carries the conflicted defect."""
    claims = {ITEM: {"kind": "deliverable", "claimed_by": ["s1"]},
              PROCESS_ITEM: {"kind": "process", "claimed_by": ["s1"]},
              2: {"kind": "deliverable", "claimed_by": ["s1"]},
              4: {"kind": "deliverable", "claimed_by": ["s1"]}}
    rec: dict = {"conflicts": [], "contested_probes": []}
    pi, pp, p2 = (_probe_file(tmp_path, n) for n in ("i3", "i1", "i2"))
    named = _key(leerie, _row(ITEM, pi, "a"))[0].split(":", 1)[1]
    live = [_item_note(ITEM, pi, named),
            _item_note(PROCESS_ITEM, pp, "b", process=True),
            _item_note(2, p2, "c"),
            {"kind": "unmet_item", "key": "item-4", "item_index": 4,
             "evidence_keys": ["judge"]}]
    _round(leerie, rec, live, {str(ITEM): "pass", str(PROCESS_ITEM): "pass",
                               "2": "fail"}, [dict(DEFECT)], rnd=1)
    assert [c["item_index"] for c in rec["contested_probes"]] == [ITEM]
    # Item 3's probe is still the one the conflict named.
    later = [_row(2, _probe_file(tmp_path, "i2-later"), "c2"),
             _row(ITEM, pi, "a2")]
    notes = _split(
        leerie, rec,
        [{"item_index": 2, "item": "item 2", "by": ["falsifier"]},
         {"item_index": 4, "item": "item 4", "by": ["judge"],
          "evidence": "the judge's reading"},
         {"item_index": ITEM, "item": "item 3", "by": ["falsifier", "judge"],
          "evidence_by": {"judge": "the judge's reading"}}],
        later, claims)
    got = {n["item_index"]: n for n in notes}
    assert got[2]["evidence_keys"] == _key(leerie, later[0])
    assert "conflicted" not in got[2]
    assert got[4]["evidence_keys"] == ["judge"]
    assert got[ITEM]["by"] == ["judge"] and "probe" not in got[ITEM]
    assert [d["key"] for d in got[ITEM]["conflicted"]] == [
        leerie._solution_defect_key(DEFECT)]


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


# An earlier probe of item 0, ruled over-reach (`no`, settled, trusted) on
# another commit: its input lay outside the inputs the task describes.
QA = "intent-reading-i0-s0-0123456789ab"


def _seed_overreach_no(st) -> None:
    from tests.test_delivery_detection import ITEMS
    st.data.setdefault("intent_questions", {})[QA] = {
        "source": "reading", "question": "Does this probe's input lie ...?",
        "context": {"name": "i0", "sha": "0123456789ab" * 3, "item_index": 0,
                    "item_text": ITEMS[0]["item"], "settled_readings": [],
                    "input_class": True,
                    "sample": {"case_name": "an_object_shape_never_named",
                               "assertion_quote": "expect(read(o)).toBe(1)",
                               "reason": "an invented input shape"}},
        "verdict": {**_answer("no"), "trusted": True}}
    st.save()


def _same_class(ans: dict, qid: str, same: bool) -> dict:
    return {**ans, "same_reading_as": qid, "same_input_class": same}


class TestAnInputClassRulingBindsOnlyTheInputItJudged:
    """Mode 1 (false done). An over-reach `no` is a ruling on one probe's
    input; a later probe of the same item with an input inside the task's
    class is not decided by it, whatever the resolver names in
    `same_reading_as`, unless it types the match as the same input class
    (`same_input_class`) on a settled, trusted answer of its own."""

    @pytest.mark.parametrize("status", ["settled", "unsettled"])
    def test_an_in_class_failing_probe_naming_the_overreach_no_stays_unmet(
            self, leerie, tmp_path, monkeypatch, status):
        """The review's path: the new draw names the `no` reading but does
        not type the same input class. Before: an unsettled draw inherited
        `no` (item dropped from unmet_final: false done) and a settled one
        was a reversal for a person. Now the match does not bind: the draw
        is decided on its own answer — a settled `yes` confirms the item
        unmet; an unsettled one leaves the question open (exit 10), never
        `no`."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 0)
        _seed_overreach_no(st)
        assert leerie._intent_decision(st, QA) == "no"
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same_class(_answer("yes", status=status, task_asks="all"),
                          QA, False))
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        if status == "unsettled":
            with pytest.raises(SystemExit) as ex:
                _detect(leerie, st, caps)
            assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
            assert leerie._intent_decision(st, q1) is None
            assert "same_reading_as" not in _reading_qs(st)[q1]["verdict"]
            return
        gate, _row0, smp = _detect(leerie, st, caps)
        v1 = _reading_qs(st)[q1]["verdict"]
        assert "same_reading_as" not in v1 and "reverses" not in v1
        assert smp["reading"]["decision"] == "yes"
        assert smp["confirmed"] is True
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        q = _reading_qs(st)[q1]
        assert q["context"]["input_class"] is True
        assert q["context"]["settled_readings"] == [QA]
        assert "same_input_class" in q["question"]
        assert "whatever the commit or the probe's concrete values" \
            not in q["question"]

    def test_a_typed_same_input_class_on_a_settled_answer_binds(
            self, leerie, tmp_path, monkeypatch):
        """Keep #883 for the input class: a draw that types the same input
        class on a settled, trusted answer agreeing with the earlier `no` is
        bound to it — the item is not unmet."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 0)
        _seed_overreach_no(st)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same_class(_answer("no"), QA, True))
        gate, _row0, smp = _detect(leerie, st, caps)
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        assert _reading_qs(st)[q1]["verdict"]["same_reading_as"] == QA
        assert smp["reading"]["decision"] == "no"
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]

    def test_a_typed_same_input_class_on_an_unsettled_answer_does_not_bind(
            self, leerie, tmp_path, monkeypatch):
        """An inherited decision passes the checks a fresh one does: the
        same input class typed on an unsettled draw inherits nothing; the
        question stays open (exit 10), never the earlier `no`."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _seed_conflict(st, 0)
        _seed_overreach_no(st)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same_class(_answer("no", status="unsettled"), QA, True))
        with pytest.raises(SystemExit) as ex:
            _detect(leerie, st, caps)
        assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        assert "same_reading_as" not in _reading_qs(st)[q1]["verdict"]
        assert leerie._intent_decision(st, q1) is None

    def test_same_input_class_on_a_question_without_conflicts_changes_nothing(
            self, leerie, tmp_path, monkeypatch):
        """Only an input-class question reads the typed class: on an item
        with no declared conflict, a listed match binds as before (#883),
        an unsettled draw included."""
        from tests.test_falsifier_reading_decided_binds import (
            Q0, _decided_by_a_person)
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_by_a_person(st)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same_class(_answer("yes", status="unsettled",
                                  task_asks="all"), Q0, False))
        gate, _row0, smp = _detect(leerie, st, caps)
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        assert _reading_qs(st)[q1]["verdict"]["same_reading_as"] == Q0
        assert "input_class" not in _reading_qs(st)[q1]["context"]
        assert smp["reading"]["decision"] == "no"
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
