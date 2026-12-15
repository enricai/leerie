"""A kept group that breaks behaviour of an item already unmet is found as
the culprit and rolled back (DESIGN §8 *A kept group that turns a met
item's confirmed probe from passing to failing is rolled back*, *An item
already unmet is tried too*; #851).

Live (a TypeScript target repository, leerie 0.113.129 → 0.113.138): an
item unmet from detection on was driven for five rounds by one merged
group, every round kept. Each re-check after a round held the item unmet on
a *new* confirmed probe that passed on the run's start and failed on the
round's commit; the culprit search ran only over the end-of-pass read of
met items, so nothing asked whether the round wrote it, and the next round
got the regression as fresh evidence.

The replay: a real pytest repository, its run repository and staging, the
real `_run_delivery_redrive` — routing, the groups' real commits, the
ratchet, the re-checks, the falsifier's real gates and the flip's real B*
reruns on pristine checkouts of each commit — with only `claude_p` stubbed,
and the TS AST facts, since the probes here are Python. Item 1 ("mul(2, 3)
returns 6, the product of its arguments") is unmet at detection; round 1's
commit makes mul multiply except when its arguments are equal, which breaks
`mul(2, 2) == 4` — a probe that passed on the round's start, where mul
added. Synthetic text."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _falsifier_checked_item
from tests.test_delivery_detection import _claim
from tests.test_met_items_refalsified_after_kept_rounds import (
    BUGGY_MUL, FIXED_ADD, FIXED_MUL, ITEM1, Replay, _fix_mul,
    _fix_mul_undo_add)

BAD_MUL = "def mul(a, b):\n    return a * b if a != b else a + b + 1\n"
MUL_PROBE_REL = "falsify_probe/test_mul_probe.py"
MUL_PROBE = ("from calc import mul\n\n\n"
             "def test_mul_of_equal_arguments():\n"
             "    assert mul(2, 2) == 4\n")


def _bad_mul(staging) -> None:
    (staging / "calc.py").write_text(FIXED_ADD + "\n\n" + BAD_MUL)
    _git(staging, "commit", "-qam", "fix mul, but not for equal arguments")


def _with_item1_falsifier(leerie, r: Replay, monkeypatch) -> None:
    """Item 1's falsifier demonstrates `mul(2, 2) == 4` failing on any tree
    whose mul special-cases equal arguments, and nothing on any other; its
    judge reads item 1 unmet, by its part, on any tree whose mul still adds
    (the judge decides by its parts, DESIGN §8 *An item is judged on its
    declared parts*), and met on round 1's half-fix, as the live run's judge
    did."""
    inner = leerie.claude_p

    async def workers(**kw):
        if kw["schema_key"] == "delivery_judge":
            out = await inner(**kw)
            now = (r.staging / "calc.py").read_text()
            lines = now.splitlines()
            n = lines.index("def mul(a, b):") + 2
            for v in out["verdicts"]:
                if v["item_index"] == 1:
                    v["met"] = BUGGY_MUL not in now
                    for part in v["parts"]:
                        part["status"] = "met" if v["met"] else "unmet"
                        part["cites"] = [{
                            "path": "calc.py", "line_start": n,
                            "line_end": n, "quote": lines[n - 1]}]
            return out
        if (kw["schema_key"] == "falsifier"
                and ITEM1 in _falsifier_checked_item(kw["user_prompt"])):
            r.calls.append({**kw, "head": _git(r.staging, "rev-parse",
                                               "HEAD")})
            if "a != b" in (Path(kw["cwd"]) / "calc.py").read_text():
                p = Path(kw["cwd"]) / MUL_PROBE_REL
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(MUL_PROBE)
                return _claim(probe_path=MUL_PROBE_REL,
                              case_name="test_mul_of_equal_arguments",
                              assertion_quote="assert mul(2, 2) == 4",
                              item_span_quote="the product of its arguments",
                              entry_point="mul", reason="mul(2, 2) is 5")
            return _claim(verdict="could_not_demonstrate", probe_path="")
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", workers)


def _prompts(r: Replay) -> list[str]:
    return [c["prompt"] if "prompt" in c else c.get("user_prompt", "")
            for c in r.calls if c["schema_key"] == "implementer"]


def test_a_round_that_breaks_an_unmet_items_behaviour_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """The #851 shape. The re-check after round 1 confirms item 1's probe on
    round 1's commit; it passed on the round's start, so round 1 wrote it:
    the group is rolled back right after the round, and round 2 is handed a
    `control_regression` note naming the probe's case — never the
    regression as fresh evidence on a kept commit. Its second attempt keeps
    the behaviour and ships with item 1 met."""
    r = Replay(leerie, tmp_path, monkeypatch, judge_reads_tree=True,
               falsify0=False, edit=[_bad_mul, _fix_mul])
    _with_item1_falsifier(leerie, r, monkeypatch)
    r.run()
    rec = r.st.data["delivery_redrive"]
    g1 = rec["rounds"][0]["groups"][0]
    assert g1["rolled_back"] is True
    (flip,) = g1["flip_regressed"]
    assert flip["item_index"] == 1 and flip["was_met"] is False
    assert flip["pre_sha"] == r.head and flip["post_sha"] == g1["post_sha"]
    assert flip["case_id"].endswith("test_mul_of_equal_arguments")
    assert flip["b_star"]["new"] == [flip["case_id"]]
    assert g1["rollback_reason"] == (
        "its commit turned the confirmed falsifier probe of required item(s) "
        "from passing on its start to failing on its commit (B*): "
        f"item 1 ({flip['case_id']})")
    assert rec["flip_rollbacks"] == [{
        "group": "r1g0", "pre_sha": r.head, "items": [1]}]
    (rb,) = [x for x in r.st.data["round_rollbacks"]
             if x["label"] == "r1g0"]
    assert rb["causes"] == ["regressed_unmet_item"]
    # Round 2 starts on round 1's start, told what broke.
    p1, p2 = _prompts(r)
    assert flip["case_id"] not in p1
    assert '"test": "required item 1"' in p2 and flip["case_id"] in p2
    assert "broke behaviour of this required item, unmet before it" in p2
    (note,) = rec["pending_controls"]
    assert note["key"] == "met-item-1"
    impl = [c for c in r.calls if c["schema_key"] == "implementer"]
    assert impl[1]["head"] == r.head
    # Its second attempt is kept, and what ships has item 1 met.
    g2 = rec["rounds"][1]["groups"][0]
    assert not g2.get("rolled_back") and "flip_regressed" not in g2
    final = _git(r.staging, "rev-parse", "HEAD")
    assert final == g2["post_sha"]
    assert (r.staging / "calc.py").read_text() == (
        FIXED_ADD + "\n\n" + FIXED_MUL)
    gate = r.st.data["delivery_gate"]
    assert gate["unmet_final"] == []
    assert {x["item_index"]: x["verdict"] for x in gate["items"]} == {
        0: "met", 1: "met"}


def test_a_met_item_flip_still_names_a_met_item(leerie, tmp_path,
                                                monkeypatch):
    """The end-of-pass read of a met item goes through the same search:
    round 1 fixes item 1 and undoes item 0, met before it, so the culprit
    records `was_met` and the met-item cause, and the note says the item
    was met."""
    r = Replay(leerie, tmp_path, monkeypatch, judge_reads_tree=True,
               edit=[_fix_mul_undo_add, _fix_mul])
    r.run()
    rec = r.st.data["delivery_redrive"]
    g1 = rec["rounds"][0]["groups"][0]
    (flip,) = g1["flip_regressed"]
    assert flip["item_index"] == 0 and flip["was_met"] is True
    (rb,) = [x for x in r.st.data["round_rollbacks"]
             if x["label"] == "r1g0"]
    assert rb["causes"] == ["regressed_met_item"]
    (note,) = rec["pending_controls"]
    assert note["key"] == "met-item-0"
    assert note["detail"].startswith(
        "an earlier re-drive attempt made this required item, met before "
        "it, unmet: ")


def test_the_flip_note_says_what_the_item_read_before(leerie):
    smp = {"case_id": "p.py::test_x", "assertion_quote": "assert f() == 1",
           "failure_message": "AssertionError: 2 != 1"}
    met = leerie._redrive_flip_note(3, "f() returns 1", smp)
    unmet = leerie._redrive_flip_note(3, "f() returns 1", smp, was_met=False)
    assert met["key"] == unmet["key"] == "met-item-3"
    assert met["kind"] == unmet["kind"] == "control_regression"
    assert met["detail"] == (
        "an earlier re-drive attempt made this required item, met before "
        "it, unmet: the falsifier's probe case `p.py::test_x` passed on the "
        "tree before the attempt and failed on its commit (confirmed under "
        "B*), so the attempt was reverted. Keep it met: f() returns 1\n"
        "The probe's assertion: assert f() == 1\n"
        "Its failure on that commit: AssertionError: 2 != 1")
    assert unmet["detail"] == (
        "an earlier re-drive attempt broke behaviour of this required item, "
        "unmet before it, that held before the attempt: the falsifier's "
        "probe case `p.py::test_x` passed on the tree before the attempt "
        "and failed on its commit (confirmed under B*), so the attempt was "
        "reverted. Fix the item without breaking that behaviour: "
        "f() returns 1\n"
        "The probe's assertion: assert f() == 1\n"
        "Its failure on that commit: AssertionError: 2 != 1")


def test_met_items_are_the_rows_reported_met(leerie):
    st = SimpleNamespace(data={})
    st.data["delivery_gate"] = {"items": [
        {"item_index": 0, "verdict": "met"},
        {"item_index": 1, "verdict": "unmet", "other_parts": "met"},
        {"item_index": 2, "verdict": "unmet"},
        {"item_index": 3, "verdict": "unknown"}, "not a row"]}
    assert leerie._redrive_met_items(st) == {0, 1}
