"""A confirmed probe's reading is the task's to settle (DESIGN §8, #699).

Measured (#699): two runs on one repository kept re-opening items on
falsifier probes that asserted a reading the task does not settle — a
deferred request fired 20 s after a navigation, where one item gave 10 s
only as an example and another capped the settle at about 15 s; and two
samples whose own `reason` said "the item doesn't settle that reading". Each
was confirmed on execution alone. Now the falsifier is handed the task's
other required items and types its reading (`reading_settled`,
`conflicts_with`); a sample its own facts contest is an intent question
(source `reading`), and only the resolver's or the user's `yes` confirms it
— through the real `_run_delivery_detection` / `_falsify_items` path, only
`claude_p` stubbed. And an item's two probes that cannot both pass are a
trade: the same pair twice contests the item's probe."""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_delivery_detection import (EFFORTS, ITEMS, MODELS, _claim,
                                           _demonstrate, _detection_env,
                                           _falsifier_stub)

OTHER = ITEMS[3]["item"]          # "the module keeps its name"
TASK_QUOTE = "make add return the sum"


def _cnd(**over) -> dict:
    return _claim(**{"verdict": "could_not_demonstrate", "probe_path": "",
                     "observed_deviation": "", "untested_scope": [],
                     "reading_settled": True, "conflicts_with": [], **over})


def _one_run(leerie, tmp_path, monkeypatch):
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          k=1)
    return st, caps, head


def _stub(leerie, monkeypatch, st, sample0: dict, answer: dict | None):
    """Item 0's sample demonstrates with `sample0`'s reading fields; every
    other item's concedes nothing. The intent resolver answers `answer`
    (None: it is never expected to be asked)."""
    def behave(kw, n):
        if "falsifier-i0-" in kw["sid"]:
            return {**_demonstrate(kw, n), **sample0}
        return _cnd()
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def with_resolver(**kw):
        if kw["schema_key"] == "intent_resolver":
            calls.append(kw)
            assert answer is not None, "the resolver was asked"
            return answer
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", with_resolver)
    return calls


def _answer(ans: str, *, status: str = "settled",
            task_asks: str = "none") -> dict:
    return {"task_asks": task_asks, "base_has_it": False,
            "decision": f"the task's words answer {ans}", "answer": ans,
            "evidence": [{"source": "task", "quote": TASK_QUOTE,
                          "locator": "task"}],
            "status": status}


def _detect(leerie, st, caps):
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    row0 = next(r for r in gate["items"] if r["item_index"] == 0)
    return gate, row0, row0["falsifier"]["samples"][0]


def _reading_qs(st) -> dict:
    return {qid: q for qid, q in
            (st.data.get("intent_questions") or {}).items()
            if q.get("source") == "reading"}


class TestTheFalsifierSeesTheOtherItems:
    def test_its_payload_lists_every_other_item_and_not_its_own(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": True, "conflicts_with": []}, None)
        _detect(leerie, st, caps)
        p0 = next(c["user_prompt"] for c in calls
                  if c["schema_key"] == "falsifier"
                  and "falsifier-i0-" in c["sid"])
        head, _, block = p0.partition("OTHER REQUIRED ITEMS of this task")
        assert block, "the other items are listed"
        listed = json.loads(block[block.index("["):block.index("\n]") + 2])
        assert [(x["item_index"], x["item"]) for x in listed] == [
            (j, ITEMS[j]["item"]) for j in (1, 2, 3)]
        assert ITEMS[0]["item"] in head

    def test_a_single_item_payload_is_unchanged(self, leerie):
        got = leerie._falsifier_user_prompt(
            "Fix add.", {"item": "add returns the sum", "span": "s"},
            "abc", "", [], [], [])
        assert got == leerie._falsifier_user_prompt(
            "Fix add.", {"item": "add returns the sum", "span": "s"},
            "abc", "", [], [], [], others=())
        assert "OTHER REQUIRED ITEMS" not in got


class TestAContestedReadingIsTheResolversQuestion:
    def test_an_unsettled_reading_the_resolver_finds_unrequired_is_no_evidence(
            self, leerie, tmp_path, monkeypatch):
        """Run 2's shape: the probe fails under B*, its falsifier says the
        item's words do not settle what it asserts, and the resolver settles
        `no` — the sample is not confirmed and item 0 does not read unmet."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": False, "conflicts_with": []},
                      _answer("no"))
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        assert smp["reading"] == {
            "reading_settled": False, "conflicts": [], "stated_by": [],
            "qid": f"intent-reading-i0-s0-{head[:12]}", "decision": "no"}
        assert row0["falsifier"]["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        (qid, q), = _reading_qs(st).items()
        assert qid == smp["reading"]["qid"]
        # The question names the probe and every required item in its words.
        for it in ITEMS:
            assert f"] {it['item']}" in q["question"]
        assert "test_add_returns_the_sum" in q["question"]
        assert q["context"]["sample"]["case_id"] == smp["case_id"]
        assert len([c for c in calls
                    if c["schema_key"] == "intent_resolver"]) == 1

    def test_a_verified_conflict_the_resolver_finds_required_stays_confirmed(
            self, leerie, tmp_path, monkeypatch):
        """Run 1's shape: the reading is settled by the item, but the probe
        cannot hold together with item 3; the resolver settles `yes`."""
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": [
                  {"item_index": 3, "item_quote": "keeps its  name"}]},
              _answer("yes", task_asks="all"))
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["reading"]["conflicts"] == [
            {"item_index": 3, "item_quote": "keeps its  name"}]
        assert smp["reading"]["decision"] == "yes"
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        (q,) = _reading_qs(st).values()
        assert f"item 3 (\"{OTHER}\")" in q["question"]

    @pytest.mark.parametrize("conflicts", [
        [],
        [{"item_index": 3, "item_quote": "renames the module"}],
        [{"item_index": 0, "item_quote": "returns 5"}],
        [{"item_index": 9, "item_quote": "keeps its name"}],
    ])
    def test_a_settled_reading_with_no_verified_conflict_asks_nothing(
            self, leerie, tmp_path, monkeypatch, conflicts):
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": conflicts}, None)
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True and "reading" not in smp
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert _reading_qs(st) == {}

    def test_an_open_question_is_asked_and_the_answer_decides_the_same_sample(
            self, leerie, tmp_path, monkeypatch):
        """Unsettled verdict: the run stops (unattended, exit 10) with the
        question pending; a resume with the user's `yes` reads the same
        sample confirmed, and no new sample is run for it."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": False, "conflicts_with": []},
                      _answer("no", status="unsettled"))
        normalized = [leerie._delivery_norm_item(it) for it in ITEMS]

        def falsify():
            progress: dict = {"items": {}}
            asyncio.run(leerie._falsify_items(
                st, caps, MODELS, EFFORTS, sha=head, normalized=normalized,
                indices=[0], parts_by_idx={}, progress=progress,
                persist=None))
            return progress
        with pytest.raises(SystemExit) as ex:
            falsify()
        assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
        (qid,) = _reading_qs(st)
        pending = json.loads(
            (st.path.parent / "pending-questions.json").read_text())
        assert [p["id"] for p in pending["questions"]] == [qid]
        n_falsifier = len([c for c in calls
                           if c["schema_key"] == "falsifier"])
        st.data.setdefault("answers", {})[qid] = "yes"
        progress = falsify()
        rec = progress["items"]["0"]
        assert rec["confirmed"] is True
        (smp,) = rec["samples"]
        assert smp["reading"]["qid"] == qid
        assert smp["reading"]["decision"] == "yes"
        assert len([c for c in calls
                    if c["schema_key"] == "falsifier"]) == n_falsifier


class TestConflictQuotesAreChecked:
    def test_only_a_quote_of_another_named_item_is_kept(self, leerie):
        norm = [{"item": "a returns 1", "parts": []},
                {"item": "b keeps its name",
                 "parts": ["b is exported as default"]}]
        got = leerie._falsifier_reading_conflicts({"conflicts_with": [
            {"item_index": 1, "item_quote": "keeps its\nname"},
            {"item_index": 1, "item_quote": "exported as default"},
            {"item_index": 1, "item_quote": "keeps its name"},
            {"item_index": 1, "item_quote": "renamed"},
            {"item_index": 0, "item_quote": "returns 1"},
            {"item_index": 2, "item_quote": "x"},
            {"item_index": True, "item_quote": "keeps its name"},
        ]}, norm, 0)
        assert got == [{"item_index": 1, "item_quote": "keeps its\nname"},
                       {"item_index": 1,
                        "item_quote": "exported as default"}]
        assert leerie._falsifier_reading_contested(
            {"reading_settled": True, "conflicts_with": [
                {"item_index": 1, "item_quote": "renamed"}]}, norm, 0) is None
        assert leerie._falsifier_reading_contested(
            {"reading_settled": False, "conflicts_with": []}, norm, 0) == {
            "reading_settled": False, "conflicts": [], "stated_by": []}


class TestAnItemsTwoProbesThatCannotBothPassAreATrade:
    def _watched(self, leerie, tmp_path):
        d = tmp_path / "probes" / "i1-w"
        d.mkdir(parents=True)
        (d / "probe_a.test.ts").write_text("it('nonce', () => {})\n")
        return {1: [{"sample": {"confirmed": True, "case_id": "a :: nonce",
                                "probe_saved": {"dir": str(d),
                                                "file": "probe_a.test.ts"}}}]}

    def test_a_handed_probe_made_to_pass_by_flipping_the_watched_one(
            self, leerie, tmp_path):
        watched = self._watched(leerie, tmp_path)
        wk = leerie._redrive_probe_key(
            {"falsifier": {"samples": [watched[1][0]["sample"]]}})
        assert wk.startswith("falsifier:")
        rat = {"watch": [{"item_index": 1, "case_id": "a :: nonce",
                          "probe_saved": watched[1][0]["sample"][
                              "probe_saved"], "flip": True}]}
        live = [{"kind": "unmet_item", "item_index": 1,
                 "evidence_keys": ["falsifier:bbbb"],
                 "probe": {"dir": "/s", "file": "probe_b.test.ts"}},
                {"kind": "unmet_item", "item_index": 2,
                 "evidence_keys": ["falsifier:cccc"]}]
        pairs = leerie._redrive_own_probe_pairs(
            rat, live, {"1": "pass", "2": "pass"}, watched)
        assert pairs == [("1:falsifier:bbbb", f"1:{wk}")]
        # The handed probe still failing is no trade; no flip is none.
        assert leerie._redrive_own_probe_pairs(
            rat, live, {"1": "fail"}, watched) == []
        assert leerie._redrive_own_probe_pairs(
            {"watch": [{"item_index": 1, "flip": False}]}, live,
            {"1": "pass"}, watched) == []
        (c,) = leerie._redrive_own_probe_contests(pairs, rat, live,
                                                  rnd=10, gi=0)
        assert c == {"item_index": 1, "kind": "own_probes",
                     "probe_test_file": "probe_b.test.ts",
                     "watched_case": "a :: nonce", "tests": [],
                     "round": 10, "group": 0}
        text = leerie._redrive_contest_text(c)
        assert "probe_b.test.ts" in text and "a :: nonce" in text
        assert "conflicts with existing tests" not in text
        # A contested item's probe is never handed on again.
        notes, _records = leerie._redrive_item_notes(
            [{"item_index": 1, "item": "x", "by": ["falsifier"]}], {}, 3,
            [], contested={1})
        assert notes == []


class TestAReadingIsJudgedAgainstTheWordsThatStateIt:
    """#760: three unattended runs stopped (exit 10) on samples of the
    task's whole-change quality item whose probe asserted a behaviour
    another, behavioural item states. Judged on the quality item's words
    alone, such a reading can only be unsettled. The falsifier now names the
    items whose words state its probe's behaviour (`stated_by`, quotes
    checked in code) and judges `reading_settled` against those words; a
    question that remains names them as the words it was judged against.
    Through the real `_run_delivery_detection` / `_falsify_items`, only
    `claude_p` stubbed; item 0 plays the probed item, item 3 the one that
    states the behaviour."""

    def test_the_falsifier_is_asked_for_and_returns_stated_by(
            self, leerie, tmp_path, monkeypatch):
        schema = leerie.SCHEMAS["falsifier"]
        assert "stated_by" in schema["required"]
        assert schema["properties"]["stated_by"]["items"]["required"] == [
            "item_index", "item_quote"]
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": True, "conflicts_with": [],
                       "stated_by": [{"item_index": 3,
                                      "item_quote": "keeps its name"}]},
                      None)
        _gate, _row0, smp = _detect(leerie, st, caps)
        p0 = next(c["user_prompt"] for c in calls
                  if c["schema_key"] == "falsifier"
                  and "falsifier-i0-" in c["sid"])
        assert ("name in `stated_by` any whose words state the behaviour "
                "your probe asserts") in p0
        # The sample's record keeps what it returned.
        assert smp["stated_by"] == [{"item_index": 3,
                                     "item_quote": "keeps its name"}]

    def test_a_reading_the_stating_item_settles_asks_no_one(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": [],
               "stated_by": [{"item_index": 3,
                              "item_quote": "keeps its name"}]}, None)
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True and "reading" not in smp
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert _reading_qs(st) == {}

    def test_an_open_reading_is_asked_against_the_stating_items_words(
            self, leerie, tmp_path, monkeypatch):
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": False, "conflicts_with": [],
               "stated_by": [
                   {"item_index": 3, "item_quote": "keeps  its name"},
                   {"item_index": 3, "item_quote": "renames the module"},
                   {"item_index": 0, "item_quote": "returns"},
                   {"item_index": 7, "item_quote": "keeps its name"}]},
              _answer("no"))
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is False
        assert smp["reading"] == {
            "reading_settled": False, "conflicts": [],
            "stated_by": [{"item_index": 3,
                           "item_quote": "keeps  its name"}],
            "qid": f"intent-reading-i0-s0-{head[:12]}", "decision": "no"}
        (q,) = _reading_qs(st).values()
        assert q["question"].splitlines()[0].endswith(
            "but the falsifier judged that the words stating the behaviour "
            "its probe asserts — the item's own, and item 3 "
            f"(\"{OTHER}\"), which says \"keeps  its name\" — do not "
            "settle the reading it asserts.")
        assert "renames the module" not in q["question"]

    def test_only_a_quote_of_another_named_item_states_it(self, leerie):
        norm = [{"item": "a returns 1", "parts": []},
                {"item": "b keeps its name",
                 "parts": ["b is exported as default"]}]
        got = leerie._falsifier_reading_stated_by({"stated_by": [
            {"item_index": 1, "item_quote": "exported as default"},
            {"item_index": 1, "item_quote": "exported  as default"},
            {"item_index": 1, "item_quote": "renamed"},
            {"item_index": 0, "item_quote": "returns 1"},
            {"item_index": 2, "item_quote": "x"},
        ]}, norm, 0)
        assert got == [{"item_index": 1,
                        "item_quote": "exported as default"}]
        assert leerie._falsifier_reading_contested(
            {"reading_settled": False, "stated_by": [
                {"item_index": 1, "item_quote": "keeps its name"}]},
            norm, 0) == {
            "reading_settled": False, "conflicts": [],
            "stated_by": [{"item_index": 1,
                           "item_quote": "keeps its name"}]}
