"""The no-work decisions (mode 3, false no-work; #1196):

- `_detect_no_work` — the post-plan decision (DESIGN §8 *The planner gate*,
  *The cleared-but-empty terminal state*): a no-work map only when every
  planner is `ready` with no subtasks, each domain's basis quoted or a
  placeholder.
- `_no_work_unprobeable` — which typed items the no-work falsifier is not
  asked, because no probe at the start can show them unmet: a whole
  test-ID-diff item, or an item every part of which is a reading or a test
  outcome (DESIGN §8 *No work is declared on executed evidence*).
- `_settle_dispute_names` — one repository's part of a no-work dispute:
  counts over measured sets only, names only from shown sets and only the
  failing cases that are work.

Each is executed on values; the tables are the decision's arms.
"""
from __future__ import annotations

import pytest

from tests.test_no_work_falsified import (BEHAVIOUR_AND_OUTCOME, OUTCOME_ONLY,
                                          READING, ROOT_AND_NO_REGRESSION,
                                          TYPED_ITEMS, WHOLE_OUTCOME)

NO_BASIS = "<no basis given by planner>"


def _plan(domain="bug-fixing", status="ready", subtasks=(), basis="b",
          **extra) -> dict:
    p = {"domain": domain, "status": status, "subtasks": list(subtasks),
         "confidence": {"basis": basis}, **extra}
    return p


DETECT = [
    ("no_plans", [], None),
    ("every_plan_ready_and_empty",
     [_plan("a", basis="a is done"), _plan("b", basis="b is done")],
     {"a": "a is done", "b": "b is done"}),
    ("subtasks_key_absent",
     [{"domain": "a", "status": "ready", "confidence": {"basis": "x"}}],
     {"a": "x"}),
    ("a_plan_with_work", [_plan("a"), _plan("b", subtasks=[{"id": "s"}])],
     None),
    ("a_blocked_plan", [_plan("a"), _plan("b", status="blocked")], None),
    ("domain_missing", [_plan(None, basis="why")], {"<unknown>": "why"}),
    ("basis_blank", [_plan("a", basis="   ")], {"a": NO_BASIS}),
    ("basis_not_a_string", [_plan("a", basis=5)], {"a": NO_BASIS}),
    ("confidence_not_a_dict",
     [{"domain": "a", "status": "ready", "subtasks": [],
       "confidence": "high"}], {"a": NO_BASIS}),
    ("a_repeated_domain_keeps_the_last",
     [_plan("a", basis="first"), _plan("a", basis="second")],
     {"a": "second"}),
]


@pytest.mark.parametrize("case, plans, expected", DETECT,
                         ids=[d[0] for d in DETECT])
def test_detect_no_work(leerie, case, plans, expected):
    assert leerie._detect_no_work(plans) == expected


@pytest.mark.parametrize("reading, expected", [
    # Typed readings name their item by its index as a string (JSON keys).
    ({"reading_parts": {str(READING): [0],
                        str(ROOT_AND_NO_REGRESSION): [0]}},
     {READING, ROOT_AND_NO_REGRESSION, OUTCOME_ONLY, WHOLE_OUTCOME}),
    # No reading recorded: only the test outcomes are unprobeable.
    ({}, {OUTCOME_ONLY, WHOLE_OUTCOME}),
    # An integer key is not the record's form: it settles nothing.
    ({"reading_parts": {READING: [0], ROOT_AND_NO_REGRESSION: [0]}},
     {OUTCOME_ONLY, WHOLE_OUTCOME}),
    # A two-part item is unprobeable once its parts are covered between them:
    # one part a reading, the other a test outcome. Typed so, the
    # behaviour-and-outcome item joins the set.
    ({"reading_parts": {str(BEHAVIOUR_AND_OUTCOME): [0],
                        str(ROOT_AND_NO_REGRESSION): [0]}},
     {ROOT_AND_NO_REGRESSION, OUTCOME_ONLY, WHOLE_OUTCOME,
      BEHAVIOUR_AND_OUTCOME}),
])
def test_no_work_unprobeable(leerie, reading, expected):
    normalized = [leerie._delivery_norm_item(it) for it in TYPED_ITEMS]
    assert leerie._no_work_unprobeable(normalized, reading) == expected


def _sets() -> list[dict]:
    """Five valid sets: 1-3 shown, 4-5 held back
    (`_acceptance_shown_indices`). Set 2 is bounded by the scope judge to
    one counted case of t/b.py."""
    return [
        {"index": 1, "cases": {"t/a.py": ["a one", "a two"]}},
        {"index": 2, "cases": {"t/b.py": ["b1", "b2"], "t/v.py": ["v1"]},
         "scope": {"bounded": True,
                   "counted_cases": {"t/b.py": ["b1"], "t/v.py": []}}},
        {"index": 3, "cases": {"t/c.py": ["c1"]}},
        {"index": 4, "cases": {"t/d.py": ["d1"]}},
        {"index": 5, "cases": {"t/e.py": ["e1"]}},
    ]


def _res(index, passed, files=(), cases=None, unmeasured=False) -> dict:
    r = {"index": index, "passed": passed, "failing_files": list(files),
         "unmeasured": unmeasured}
    if cases is not None:
        r["failing_cases"] = cases
    return r


def test_dispute_names_count_measured_and_name_shown_work_only(leerie):
    res = [
        _res(1, False, ["t/a.py"]),
        # Bounded: the variant file and the variant case are not work.
        _res(2, False, ["t/b.py", "t/v.py"],
             cases={"t/b.py": ["b1", "b2"], "t/v.py": ["v1"]}),
        # Unmeasured: no evidence either way, in no count.
        _res(3, False, ["t/c.py"], unmeasured=True),
        # Held back: counted as failing, never named.
        _res(4, False, ["t/d.py"]),
        _res(5, True),
    ]
    got = leerie._settle_dispute_names({"sets": _sets()}, res)
    # Set 1's runner named no case: none, never its declared "a one", "a
    # two" (DESIGN §8 *A hand-off names what failed on the commit it
    # describes*).
    assert got == (3, 4, [[], ["b1"]], True)


def test_only_a_held_back_failure_names_nothing_and_shows_no_failure(leerie):
    res = [_res(1, True), _res(2, True), _res(3, True),
           _res(4, False, ["t/d.py"]), _res(5, True)]
    assert leerie._settle_dispute_names({"sets": _sets()}, res) == (
        1, 5, [], False)


def test_a_failing_set_with_no_work_is_counted_but_not_named(leerie):
    """Set 2 fails only on its variant file: a failing set, but no work."""
    res = [_res(1, True), _res(2, False, ["t/v.py"]), _res(3, True)]
    assert leerie._settle_dispute_names({"sets": _sets()}, res) == (
        1, 3, [], True)
