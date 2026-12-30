"""A re-drive fixer's typed "no change I keep closes this" — `cannot_fix` or
`contested_reading` — is kept only with its reason, and given for one item
answer key in kept groups of two different rounds settles the item: handed
to no later group, still unmet, the run `unconverged`, the outcome naming
the fixer's reasons (DESIGN §8 *Delivery re-drive* rule 1, *A key a fixer
says, with its reason, no change it keeps closes, two rounds running, is
handed no more*; #1505, the follow-up to #1486).

Before this rule a reasonless answer counted as an attempt and spent the
key's turn, and a reasoned one was recorded and nothing more: the item was
handed back each round until its owners' round cap ran out. Measured on the
saved state of a 0.113.416 measurement run: a judge-read item answered
`contested_reading`, with its reason, by kept groups of rounds 1 and 2 was
handed to a group of four subtasks in round 3, which changed nothing.

Real path: `_run_delivery_redrive` over the `World` of
`tests/test_delivery_redrive.py` (real git, State, run repository and
self-check) through `tests/test_probe_item_answered.py`'s probe-item world,
with only `claude_p` and the held-out evaluation stubbed.
"""
from __future__ import annotations

import pytest

from tests.test_probe_item_answered import UNTOUCHED, _groups, _key, _world

REASON = "the export form needs a parser the module does not have"


def _three_round_world(leerie, tmp_path, monkeypatch, answers):
    """The probe-item world with a third round in its owner's budget, so a
    settle at round 3's start is observable. `answers` is a list of
    per-call answer lists whose `item_key` None is filled with the probe
    key."""
    w = _world(leerie, tmp_path, monkeypatch, answers=answers,
               texts=[UNTOUCHED] + [None] * (len(answers) - 1))
    w.caps["subtask_redrive_rounds"] = 3
    key = _key(leerie, w)
    for call in answers:
        for a in call:
            if a.get("item_key") is None:
                a["item_key"] = key
    return w, key


def _handed_rounds(w, key) -> list[int]:
    """The rounds whose worker prompt handed the probe key."""
    return sorted({int(s_.removeprefix("delivery-redrive-r").split("-")[0])
                   for p_, s_ in zip(w.prompts, w.sids) if f'"{key}"' in p_})


@pytest.mark.parametrize("answer", ["cannot_fix", "contested_reading"])
def test_two_rounds_of_a_reasoned_answer_settle_the_item_unmet(
        leerie, tmp_path, monkeypatch, answer):
    """Two kept rounds answer the probe key `answer`, with a reason: round 3
    hands the item to no one, records it settled with both reasons, and the
    item is still unmet — the outcome `unconverged`, naming the reasons."""
    ans = [[{"item_key": None, "answer": answer, "reason": REASON}]
           for _ in range(6)]
    w, key = _three_round_world(leerie, tmp_path, monkeypatch, ans)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _handed_rounds(w, key) == [1, 2]
    got = rec["item_unclosable"]["0"]
    assert got["reason"] == leerie.ITEM_REASONED_UNCLOSABLE_REASON
    assert got["keys"] == [key]
    assert [(a["round"], a["answer"], a["reason"]) for a in got["answers"]
            ] == [(1, answer, REASON), (2, answer, REASON)]
    assert got["round"] == 3
    r3 = [g for r in rec["rounds"] if r["round"] == 3 for g in r["groups"]]
    assert r3 and r3[0]["items_settled"] == [0]
    assert r3[0]["skipped"] == "nothing_left"
    # Settling is no measurement: the item is unmet, the run unconverged.
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    why = [r for r in w.st.data["outcome_reasons"]
           if r.startswith("item 0 ")]
    assert why and REASON in why[0]
    assert leerie.ITEM_REASONED_UNCLOSABLE_REASON in why[0]


def test_a_single_reasoned_cannot_fix_changes_nothing(leerie, tmp_path,
                                                      monkeypatch):
    """One `cannot_fix`, then `fixed` (the probe still failing): the next
    round is handed the item again, and nothing is settled."""
    ans = [[{"item_key": None, "answer": "cannot_fix", "reason": REASON}],
           *[[{"item_key": None, "answer": "fixed"}] for _ in range(5)]]
    w, key = _three_round_world(leerie, tmp_path, monkeypatch, ans)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _handed_rounds(w, key) == [1, 2, 3]
    assert "0" not in rec["item_unclosable"]
    assert not any(g.get("items_settled") for g in _groups(w))


def test_an_answer_in_between_starts_the_count_again(leerie, tmp_path,
                                                     monkeypatch):
    """`cannot_fix`, `fixed`, `cannot_fix`: the key's last two answers are
    not both reasoned, so round 3 is still handed it."""
    ans = [[{"item_key": None, "answer": "cannot_fix", "reason": REASON}],
           [{"item_key": None, "answer": "fixed"}],
           *[[{"item_key": None, "answer": "cannot_fix", "reason": REASON}]
             for _ in range(4)]]
    w, key = _three_round_world(leerie, tmp_path, monkeypatch, ans)
    w.run()
    assert _handed_rounds(w, key) == [1, 2, 3]
    assert "0" not in w.st.data["delivery_redrive"]["item_unclosable"]


def test_a_round_that_left_the_key_unanswered_starts_the_count_again(
        leerie, tmp_path, monkeypatch):
    """`cannot_fix`, then a round handed the key that never answers it (its
    re-ask unanswered too), then `cannot_fix`: the unanswered round is
    between them, so round 3 is still handed the item."""
    cf = {"item_key": None, "answer": "cannot_fix", "reason": REASON}
    ans = [[dict(cf)], [], [], *[[dict(cf)] for _ in range(4)]]
    w, key = _three_round_world(leerie, tmp_path, monkeypatch, ans)
    w.run()
    rec = w.st.data["delivery_redrive"]
    r2 = [g for r in rec["rounds"] if r["round"] == 2 for g in r["groups"]]
    assert r2[0]["untried"]["items"] == [key]
    assert _handed_rounds(w, key) == [1, 2, 3]
    assert "0" not in rec["item_unclosable"]


@pytest.mark.parametrize("answer", ["cannot_fix", "contested_reading"])
def test_a_reasonless_answer_is_refused_and_reasked(leerie, tmp_path,
                                                    monkeypatch, answer):
    """`answer` with no reason is no answer: the key reads untried, the
    group's session is asked again naming it, the item is not counted
    driven, its draw is handed back — and two rounds of it settle nothing."""
    ans = [[{"item_key": None, "answer": answer}] for _ in range(8)]
    w, key = _three_round_world(leerie, tmp_path, monkeypatch, ans)
    w.run()
    rec = w.st.data["delivery_redrive"]
    g = _groups(w)[0]
    assert "item_answers" not in g
    assert g["untried_reasks"][0]["items"] == [key]
    assert f"`{key}` `not_attempted`, or did not answer" in w.prompts[1]
    assert g["untried"]["items"] == [key]
    assert 0 not in rec["items_driven"]
    assert key in g["untried_handed_back"]
    assert "0" not in rec["item_unclosable"]


def test_the_parser_refuses_a_reasonless_reasoned_answer(leerie):
    live = [{"kind": "unmet_item", "key": "item-3", "item_index": 3,
             "by": ["falsifier", "judge"],
             "evidence_keys": ["falsifier:abc", "judge"],
             "probe": {"file": "p.test.ts", "dir": "d"}}]
    got = leerie._redrive_item_answers([
        {"item_key": "3:falsifier:abc", "answer": "cannot_fix",
         "reason": "  "},
        {"item_key": "3:judge", "answer": "contested_reading"}], live)
    assert got == {}
    assert leerie._redrive_untried_item_keys(live, got) == [
        "3:falsifier:abc", "3:judge"]
    got = leerie._redrive_item_answers([
        {"item_key": "3:falsifier:abc", "answer": "cannot_fix",
         "reason": "no parser"},
        {"item_key": "3:judge", "answer": "contested_reading",
         "reason": "already there"}], live)
    assert got == {"3:falsifier:abc": {"answer": "cannot_fix",
                                       "reason": "no parser"},
                   "3:judge": {"answer": "contested_reading",
                               "reason": "already there"}}
    assert leerie._redrive_untried_item_keys(live, got) == []


N = {"kind": "unmet_item", "key": "item-8", "item_index": 8,
     "by": ["judge"], "evidence_keys": ["judge"]}


def _rec(*groups):
    """`rec["rounds"]` from `(round, group, answer|None, reason, rolled)`;
    answer `"untried"` is the key handed and left unanswered."""
    rounds: dict[int, list] = {}
    for rnd, gi, answer, reason, rolled in groups:
        ge: dict = {"group": gi}
        if answer == "untried":
            ge["untried"] = {"defects": [], "probes": [],
                             "items": ["8:judge"]}
        elif answer:
            ge["item_answers"] = {"8:judge": {
                "answer": answer, **({"reason": reason} if reason else {})}}
        if rolled:
            ge["rolled_back"] = True
        rounds.setdefault(rnd, []).append(ge)
    return {"rounds": [{"round": r, "groups": g}
                       for r, g in sorted(rounds.items())]}


def test_the_settle_reads_kept_groups_of_two_rounds_only(leerie):
    """The saved state's shape (round 2's first group rolled back) settles;
    two answers in one round, a rolled-back one, or a reasonless one do
    not."""
    f = leerie._redrive_reasoned_unclosable
    saved = _rec((1, 0, "contested_reading", "r1", False),
                 (2, 0, "fixed", None, True),
                 (2, 1, "contested_reading", "r2", False))
    assert f(saved, N) == {"keys": ["8:judge"], "answers": [
        {"key": "8:judge", "answer": "contested_reading", "reason": "r1",
         "round": 1, "group": 0},
        {"key": "8:judge", "answer": "contested_reading", "reason": "r2",
         "round": 2, "group": 1}]}
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (1, 4, "cannot_fix", "b", False)), N) is None
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, "cannot_fix", "b", True)), N) is None
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, "cannot_fix", "", False)), N) is None
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, "not_attempted", None, False)), N) is None
    # Handed and left unanswered between them: the count starts again.
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, "untried", None, False),
                  (3, 0, "cannot_fix", "b", False)), N) is None
    # A group not handed the key says nothing of it.
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, None, None, False),
                  (3, 0, "cannot_fix", "b", False)), N)["keys"] == ["8:judge"]
    assert f(_rec((1, 0, "cannot_fix", "a", False),
                  (2, 0, "contested_reading", "b", False)), N)["keys"] == [
        "8:judge"]


def test_the_outcome_words_are_the_entrys_reasons(leerie):
    text = leerie._item_unclosable_text({
        "reason": leerie.ITEM_REASONED_UNCLOSABLE_REASON,
        "keys": ["8:judge"], "answers": [
            {"key": "8:judge", "answer": "cannot_fix", "reason": "no parser",
             "round": 1, "group": 0},
            {"key": "8:judge", "answer": "cannot_fix", "reason": "still none",
             "round": 2, "group": 1}]})
    assert "no parser" in text and "still none" in text
    assert "round 1" in text and "round 2" in text
    located = leerie._item_unclosable_text({
        "reason": leerie.ITEM_UNCLOSABLE_REASON, "files": ["a.test.ts"]})
    assert "a.test.ts" in located and "no parser" not in located
