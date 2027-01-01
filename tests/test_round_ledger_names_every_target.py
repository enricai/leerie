"""A round names every target it was handed (DESIGN §14 *The round ledger*,
*A round names every target it was handed*; #1077).

A delivery re-drive group handed only a red merge check, a solution defect,
an existing test's base-form cases or a keep-both swing opened in
`rounds.ndjson` with `items: {}` (26 runs; one run's 9 of 10 groups), the
final conformer listed only its axes, and an acceptance repair round only its
sets — so what drove a round, and what it came to, could be read only from the
run log. Each test drives the real target builders through the real
`_open_round` / `_close_round` on a real `State` on disk and reads the events
the save appended."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from tests.test_run_final_conformance import (  # noqa: F401  (fixtures)
    _clean_result, _stub_claude_p, env)


def _state(leerie, root: Path):
    st = leerie.State(root, "r-targets")
    st.data = {"task": "x"}
    st.save()
    return st


def _events(st) -> list[dict]:
    path = Path(st.run_dir) / "rounds.ndjson"
    return [json.loads(line) for line in path.read_text().splitlines()]


DEFECT = {"kind": "solution_defect", "key": "solution-defect-0123abcd"}
CHECK = {"kind": "ci_check", "key": "ci-lint", "id": "lint"}
BASE_FORM = {"kind": "base_form_case", "key": "base-form:tests/test_a.py",
             "file": "tests/test_a.py", "cases": ["test_one", "test_two"]}
KEEP_BOTH = {"kind": "keep_both_case", "key": "keep_both:3",
             "item_index": 3}
HANDED = [DEFECT, CHECK, BASE_FORM, KEEP_BOTH]
OPEN = {"defect:solution-defect-0123abcd": "fail", "check:lint": "fail",
        "base-form:tests/test_a.py": "fail", "keep_both:3": "fail"}


def _group(leerie, st, live: list[dict], ge: dict) -> tuple[dict, dict]:
    """A re-drive group's begin and end, as the re-drive opens and settles
    it."""
    leerie._open_round(st, "delivery re-drive", "r1g0", start_sha="a",
                       items=leerie._redrive_group_items(live, {}, None),
                       scope=False)
    leerie._close_round(st, "delivery re-drive", "r1g0", end_sha="b",
                        items=leerie._redrive_group_items(
                            live, None, None, ge))
    st.save()
    begin, end = _events(st)
    return begin, end


def test_a_group_handed_no_item_or_case_opens_naming_what_it_was_handed(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    begin, _ = _group(leerie, st, HANDED, {"rolled_back": True})
    assert begin["event"] == "begin"
    assert begin["items"] == OPEN


def test_a_kept_group_ends_with_each_target_read_on_its_commit(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    # The swing was told to make its item's probe pass (no `targets`: the
    # probe), and it passes on the commit: it held (DESIGN §8 *A break is
    # blamed on what the commit changed*; #1577).
    _, end = _group(leerie, st, HANDED, {
        "base_form_fixed": ["test_one", "test_two"],
        "probes_after": {"3": "pass"}})
    assert end["outcome"] == "kept"
    assert end["items"] == {
        "defect:solution-defect-0123abcd": "unknown", "check:lint": "unknown",
        "base-form:tests/test_a.py": "pass", "keep_both:3": "pass"}
    assert [(c["item"], c["from"], c["to"]) for c in end["changes"]] == [
        ("base-form:tests/test_a.py", "fail", "pass"),
        ("check:lint", "fail", "unknown"),
        ("defect:solution-defect-0123abcd", "fail", "unknown"),
        ("keep_both:3", "fail", "pass")]


def test_a_kept_group_that_restored_part_of_a_base_form_leaves_it_failing(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    _, end = _group(leerie, st, [BASE_FORM, KEEP_BOTH], {
        "base_form_fixed": ["test_one"], "probe_conflict": {"item": 3}})
    assert end["items"] == {"base-form:tests/test_a.py": "fail",
                            "keep_both:3": "fail"}
    assert end["changes"] == []


def test_a_rolled_back_group_ends_with_every_target_still_failing(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    _, end = _group(leerie, st, HANDED, {
        "rolled_back": True, "base_form_fixed": ["test_one", "test_two"]})
    assert end["items"] == OPEN
    assert end["changes"] == []


def test_a_case_no_measurement_read_at_the_end_is_unknown_never_dropped(
        leerie):
    case = {"kind": "defect", "key": "0:tests/held.py", "set_index": 0}
    assert leerie._redrive_group_items([case], {"0:tests/held.py": {}},
                                       None) == {"case:0:tests/held.py": "fail"}
    assert leerie._redrive_group_items([case], None, None,
                                       {"rolled_back": True}) == {
        "case:0:tests/held.py": "unknown"}


def _acc(index: int, cases: list[str] | None, *, unmeasured: bool = False,
         rel: str = "tests/held_test.py") -> dict:
    if unmeasured:
        return {"index": index, "unmeasured": True}
    if not cases:
        return {"index": index, "passed": True}
    return {"index": index, "passed": False, "failing_files": [rel],
            "failing_cases": {rel: list(cases)}}


def _acceptance_round(leerie, st, start: list[dict], ended: list[dict]):
    leerie._open_round(st, "acceptance repair", "round 0", start_sha="a",
                       items={**leerie._acceptance_set_verdicts(start),
                              **leerie._acceptance_case_verdicts(start)},
                       scope=False)
    leerie._close_round(
        st, "acceptance repair", "round 0", end_sha="b",
        items={**leerie._acceptance_set_verdicts(ended),
               **leerie._acceptance_case_verdicts(
                   ended, leerie._open_round_items(
                       st, "acceptance repair", "round 0"))})
    st.save()
    return _events(st)


def test_an_acceptance_round_that_fixed_a_case_in_a_failing_set_shows_it(
        leerie, tmp_path):
    """Its set fails before and after — the only change a kept round with
    `set:0 fail → fail` made is per case, and the ledger now shows it."""
    st = _state(leerie, tmp_path / "root")
    begin, end = _acceptance_round(leerie, st, [_acc(0, ["c1", "c2"])],
                                   [_acc(0, ["c2"])])
    assert begin["items"] == {
        "set:0": "fail", "case:0:tests/held_test.py": "fail",
        "case:0:tests/held_test.py::c1": "fail",
        "case:0:tests/held_test.py::c2": "fail"}
    assert [(c["item"], c["from"], c["to"]) for c in end["changes"]] == [
        ("case:0:tests/held_test.py::c1", "fail", "pass")]


def test_an_acceptance_round_ending_unmeasured_reads_its_cases_unknown(
        leerie, tmp_path):
    st = _state(leerie, tmp_path / "root")
    _, end = _acceptance_round(leerie, st, [_acc(0, ["c1"]), _acc(1, None)],
                               [_acc(0, None, unmeasured=True),
                                _acc(1, None)])
    assert end["items"] == {
        "set:0": "unmeasured", "set:1": "pass",
        "case:0:tests/held_test.py": "unknown",
        "case:0:tests/held_test.py::c1": "unknown"}


def test_a_final_conformer_round_names_its_items_defects_and_checks(leerie):
    defect = {"kind": "missing_case", "where": "f()", "concrete_case": "x=1",
              "file": "src/f.py"}
    other = {"kind": "missing_case", "where": "g()", "concrete_case": "y=2",
             "file": "src/g.py"}
    k1 = leerie._solution_defect_key(defect)
    k2 = leerie._solution_defect_key(other)
    assert k1 != k2
    axes = {"lint": {"passed": True}}
    bf_a = {"kind": "base_form_case", "key": "base-form:tests/test_a.py"}
    bf_b = {"kind": "base_form_case", "key": "base-form:tests/test_b.py"}
    handed = ([{"item_index": 4}], [defect, other],
              [{"id": "typecheck"}, {"id": "lint"}], [bf_a, bf_b])
    assert leerie._final_round_targets(axes, *handed) == {
        "axis:lint": "pass", "item:4": "fail", f"defect:{k1}": "fail",
        f"defect:{k2}": "fail", "check:typecheck": "fail",
        "check:lint": "fail", "base-form:tests/test_a.py": "fail",
        "base-form:tests/test_b.py": "fail"}
    # Its own commit read: what it still shows fails, the rest passes.
    assert leerie._final_round_targets(axes, *handed, after={
        "defects": [other], "checks": [{"id": "lint"}],
        "base_forms": [bf_b]}) == {
        "axis:lint": "pass", "item:4": "unknown", f"defect:{k1}": "pass",
        f"defect:{k2}": "fail", "check:typecheck": "pass",
        "check:lint": "fail", "base-form:tests/test_a.py": "pass",
        "base-form:tests/test_b.py": "fail"}
    # Its commit never read (a crashed or rolled-back round): unknown.
    ended = leerie._final_round_targets(axes, *handed, after={})
    assert {k: v for k, v in ended.items() if k != "axis:lint"} == {
        k: "unknown" for k in ended if k != "axis:lint"}


def test_the_final_conformer_round_handed_a_defect_names_it_and_its_fix(
        env):
    """The real final pass over a real staging worktree, its conformer
    stubbed: round 0 leaves a defect, round 1 is handed it and fixes it.
    Round 1's `begin` names the defect it was handed and its `end` reads it
    fixed — before #1077 both listed only axes."""
    c = env["leerie"]
    defect = {"kind": "unhandled_case", "where": "src.py:10",
              "file": "src.py", "concrete_case": "empty input list",
              "actionable": True}
    key = f"defect:{c._solution_defect_key(defect)}"
    _stub_claude_p(c, [_clean_result(solution_defects=[defect]),
                       _clean_result()])
    asyncio.run(c._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    env["st"].save()
    by = {(e["event"], e["label"]): e for e in _events(env["st"])
          if e.get("kind") == "final conformer"}
    assert key not in by[("begin", "round 0")]["items"]
    assert by[("begin", "round 1")]["items"][key] == "fail"
    assert by[("end", "round 1")]["items"][key] == "pass"
    assert {"item": key, "from": "fail", "to": "pass"} in by[
        ("end", "round 1")]["changes"]


def test_a_kept_group_whose_swing_target_did_not_change_reads_it_failing(
        leerie, tmp_path):
    """Kept, but the swing's probe still fails on the commit: what it was
    told to change did not change, so it never reads held (#1577)."""
    st = _state(leerie, tmp_path / "root")
    _, end = _group(leerie, st, [KEEP_BOTH], {"probes_after": {"3": "fail"}})
    assert end["items"] == {"keep_both:3": "fail"}
