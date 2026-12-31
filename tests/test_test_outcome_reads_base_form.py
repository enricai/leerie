"""An existing test newly failing has one definition, whoever reads it: a test
ID B* confirmed newly failing, or a pinned case the existing-behaviour record
holds `changed` on the same tree (DESIGN §8 *What an existing test pins on
the base holds on the tree that ships*, #1529).

Replay shape (leerie 0.113.461, a measurement run): on the tree that ships
the base-form record held four pinned cases failing in their base form — the
run had edited their test files, so the tree's own copies passed — and the
failing-test-ID diff of that same tree had no new ID. The required item "…
causes no regressions in existing tests", its "Existing tests do not newly
fail" part typed `test_id_diff`, read `met`; its judge cited "orchestrator
reports no newly failing tests", the only thing the record told it. The
outcome's separate `existing_behaviour_changed` reason named the four cases
while the item's verdict read them met.

The end-to-end tests run the real base-form check over a real git repository
and a real pytest (tests/test_existing_behaviour_base_form.py's `World`);
the rest drive the real verdict, row re-read and digest over typed state."""
from __future__ import annotations

import asyncio

from tests.test_existing_behaviour_base_form import (  # noqa: F401
    APPEND, LIB, World, _quiet)

PART = "Existing tests do not newly fail"
MIXED = {"item": "Fix the cause and introduce no regressions in existing "
                 "tests.",
         "parts": ["Fix the cause", PART],
         "part_checks": [{"part": PART, "verifiability": "execution",
                          "check": "test_id_diff"}]}
WHOLE = {"item": "No regressions in existing tests.",
         "verifiability": "execution", "check": "test_id_diff"}
CASE = "tests/test_gone.py :: test_gone_pins_rounds"
ROW = {"id": CASE, "file": "tests/test_gone.py", "message": "assert 2 == 5"}


class _St:
    def __init__(self, data: dict):
        self.data = data
        self.run_dir = "/nonexistent"
        self.run_id = "x"

    def save(self) -> None:
        pass


def _diff(tree: str) -> dict:
    return {"tree_sha": tree, "candidates": [], "new": [], "no_verdict": []}


# --- the verdict ---------------------------------------------------------------

def test_a_base_form_failure_of_this_tree_is_an_existing_test_newly_failing(
        leerie):
    st = _St({"test_id_diff": _diff("t1"),
              "existing_behaviour": {"tree_sha": "t1", "changed": [ROW]}})
    v = leerie._test_outcome_verdict(st, "t1")
    assert v["verdict"] == "unmet"
    assert v["new"] == [] and v["base_form"] == [CASE]
    assert v["reason"] == leerie._base_form_reason([ROW])
    assert CASE in v["reason"] and "existing_behaviour_changed" in v["reason"]


def test_new_ids_and_base_form_cases_are_both_named(leerie):
    st = _St({"test_id_diff": {**_diff("t1"), "new": ["a.py::b"]},
              "existing_behaviour": {"tree_sha": "t1", "changed": [ROW]}})
    v = leerie._test_outcome_verdict(st, "t1")
    assert (v["verdict"], v["new"], v["base_form"]) == (
        "unmet", ["a.py::b"], [CASE])
    why = leerie._met_except_reason([PART], v)
    assert why.index("a.py::b") < why.index(CASE)


def test_a_case_the_task_requires_breaking_is_no_regression(leerie):
    st = _St({"test_id_diff": _diff("t1"),
              "existing_behaviour": {"tree_sha": "t1", "changed": [],
                                     "task_required": [ROW]}})
    assert leerie._test_outcome_verdict(st, "t1") == {
        "verdict": "met", "new": [], "reason": ""}


def test_no_base_form_failure_leaves_the_verdict_as_it_was(leerie):
    """Nothing failing, a record of another tree, one that raised, or none:
    the diff's verdict, byte for byte."""
    for eb in (None,
               {"tree_sha": "t1", "changed": []},
               {"tree_sha": "t0", "changed": [ROW]},
               {"tree_sha": "t1", "changed": [ROW], "error": "boom"}):
        data = {"test_id_diff": _diff("t1")}
        if eb is not None:
            data["existing_behaviour"] = eb
        assert leerie._test_outcome_verdict(_St(data), "t1") == {
            "verdict": "met", "new": [], "reason": ""}, eb
    # The diff's own unknown stays unknown.
    st = _St({"test_id_diff": _diff("t0"),
              "existing_behaviour": {"tree_sha": "t0", "changed": [ROW]}})
    assert leerie._test_outcome_verdict(st, "t1")["verdict"] == "unknown"


def test_at_several_repositories_each_case_names_its_repository(
        leerie, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api,web")
    st = _St({"repos": {
        "api": {"test_id_diff": _diff("ta"),
                "existing_behaviour": {"tree_sha": "ta", "changed": [ROW]}},
        "web": {"test_id_diff": _diff("tw"),
                "existing_behaviour": {"tree_sha": "tw", "changed": []}}}})
    v = leerie._test_outcome_verdict(st, {"api": "ta", "web": "tw"})
    assert (v["verdict"], v["new"], v["base_form"]) == (
        "unmet", [], [f"api:{CASE}"])
    assert v["reason"] == "api: " + leerie._base_form_reason([ROW])
    # The same case on another tree of api than the one read: no verdict
    # moves.
    assert leerie._test_outcome_verdict(st, {"api": "tx", "web": "tw"})[
        "verdict"] == "unknown"
    st.data["repos"]["api"]["existing_behaviour"]["changed"] = []
    assert leerie._test_outcome_verdict(st, {"api": "ta", "web": "tw"}) == {
        "verdict": "met", "new": [], "reason": ""}


# --- the rows the outcome reads --------------------------------------------------

def _rows_world(eb: dict) -> _St:
    return _St({
        "required_items": [MIXED, WHOLE],
        "test_id_diff": _diff("t1"), "existing_behaviour": eb,
        "delivery_gate": {"items": [
            {"item_index": 0, "item": MIXED["item"], "verdict": "met",
             "by": []},
            {"item_index": 1, "item": WHOLE["item"], "verdict": "met",
             "by": ["test_id_diff"], "new": []}]}})


def test_a_no_regression_item_is_not_met_while_a_pinned_case_fails(leerie):
    st = _rows_world({"tree_sha": "t1", "changed": [ROW]})
    leerie._resettle_test_outcome_rows(st, "t1")
    mixed, whole = st.data["delivery_gate"]["items"]
    assert (mixed["verdict"], mixed["by"]) == ("unmet", ["test_id_diff"])
    assert mixed["test_outcome_part"]["verdict"] == "unmet"
    assert CASE in mixed["reason"] and PART in mixed["reason"]
    assert whole["verdict"] == "unmet" and CASE in whole["reason"]


def test_a_task_required_case_leaves_the_rows_met(leerie):
    st = _rows_world({"tree_sha": "t1", "changed": [],
                      "task_required": [ROW]})
    leerie._resettle_test_outcome_rows(st, "t1")
    mixed, whole = st.data["delivery_gate"]["items"]
    assert (mixed["verdict"], whole["verdict"]) == ("met", "met")
    assert "test_outcome_part" not in mixed and "reason" not in whole


# --- end to end: the real check, the rows and the judge's record ----------------

def _break_world(leerie, tmp_path, *, broken: bool) -> World:
    w = World(leerie, tmp_path)
    if broken:
        # The run changes what test_gone pinned and deletes the case: the
        # tree's own tests pass, its base form does not.
        w.commit({"lib.py": LIB.replace("return 5", "return 2", 1),
                  "tests/test_gone.py": None})
    else:
        w.commit({"tests/test_append.py": APPEND
                  + "\ndef test_b():\n    assert True\n"})
    shipping = leerie._shipping_tree(w.st)
    w.st.data.update(
        required_items=[MIXED], test_id_diff=_diff(shipping),
        delivery_gate={"items": [{"item_index": 0, "item": MIXED["item"],
                                  "verdict": "met", "by": []}]})
    w.st.save()
    return w


def test_the_last_check_reaches_the_rows_and_the_record(leerie, tmp_path):
    w = _break_world(leerie, tmp_path, broken=True)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    rec = w.st.data["existing_behaviour"]
    assert rec["tree_sha"] == leerie._shipping_tree(w.st)
    (case,) = [r["id"] for r in rec["changed"]]
    assert "test_gone_pins_rounds" in case
    (row,) = w.st.data["delivery_gate"]["items"]
    assert (row["verdict"], row["by"]) == ("unmet", ["test_id_diff"])
    assert case in row["reason"]
    digest = leerie._orchestrator_results_digest(w.st, w.staging)
    (line,) = [x for x in digest.split("\n")
               if x.startswith("[orchestrator existing-behaviour")]
    assert line.endswith(case) and "failing when the base's own test file" \
        in line
    # The B* line beside it still says none: the record names both.
    assert "[orchestrator B* failing-test diff] tests newly failing on the " \
           "final tree, confirmed against the base: none" in digest


def test_an_unbroken_tree_keeps_its_rows_and_says_none(leerie, tmp_path):
    w = _break_world(leerie, tmp_path, broken=False)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    assert w.st.data["existing_behaviour"]["changed"] == []
    assert w.st.data["delivery_gate"]["items"] == [
        {"item_index": 0, "item": MIXED["item"], "verdict": "met", "by": []}]
    digest = leerie._orchestrator_results_digest(w.st, w.staging)
    assert ("[orchestrator existing-behaviour base-form check] pinned cases "
            "failing when the base's own test file runs against the final "
            "tree: none") in digest.split("\n")


def test_the_record_names_task_required_cases_and_skips_another_tree(leerie):
    rec = {"tree_sha": "t1", "changed": [],
           "task_required": [ROW, {**ROW, "id": "tests/x.py :: c",
                                         "file": "tests/x.py"}]}
    lines = leerie._existing_behaviour_digest_lines(rec, "t1", " (api)")
    assert lines == [
        "[orchestrator existing-behaviour base-form check (api)] pinned "
        "cases failing when the base's own test file runs against the final "
        "tree: none",
        "[orchestrator existing-behaviour base-form check (api)] 2 case(s) "
        "the task requires breaking (judged against the task): not a "
        f"regression: {CASE}; tests/x.py :: c"]
    assert leerie._existing_behaviour_digest_lines(rec, "t2", "") == []
    assert leerie._existing_behaviour_digest_lines(
        {**rec, "error": "boom"}, "t1", "") == []


def test_the_record_names_what_the_check_did_not_measure(leerie):
    """"none" is never read as covering a file that gave no verdict or a
    case the B* budget left unsettled; a file whose run the task forbids is
    the task's constraint, not a gap."""
    rec = {"tree_sha": "t1", "changed": [],
           "unmeasured": ["tests/a.py", "tests/barred.py"],
           "unsupported": ["src/B.java"],
           "unsettled": ["tests/c.py :: slow"],
           "forbidden_by_task": {"command": "x", "files": ["tests/barred.py"]}}
    head = "[orchestrator existing-behaviour base-form check]"
    assert leerie._existing_behaviour_digest_lines(rec, "t1", "") == [
        f"{head} pinned cases failing when the base's own test file runs "
        "against the final tree: none",
        f"{head} not measured on the final tree: 2 file(s) gave no verdict "
        "(tests/a.py; src/B.java); 1 case(s) not settled within the B* "
        "budget (tests/c.py :: slow)"]
