"""A hand-off names what failed on the commit it describes (DESIGN §8; #1430).

Every hand-off that names a failing held-out file's cases names the cases
the runner measured failing in it on that commit, never every case its
writer declared, and says so when the runner named none. Measured: a
held-back round named all five declared cases of a control file whose
three failed; two fixers ran the five, saw them pass, and answered
`cannot_reproduce`.

Each hand-off is driven through its real builder, over a file that declares
five cases of which the runner measured three failing.
"""
from __future__ import annotations

REL = "test/held/cli-flags.control.test.ts"
DECLARED = ["alpha keeps usage", "beta keeps usage", "gamma keeps usage",
            "delta reaches the run", "epsilon reads its file"]
FAILING_TITLES = DECLARED[:3]
PASSING_TITLES = DECLARED[3:]


def _id(title: str) -> str:
    return f"{REL} :: cli entry points {title}"


FAILING_IDS = [_id(t) for t in FAILING_TITLES]


def _set(index: int, *, control: bool = True) -> dict:
    return {"index": index, "cases": {REL: list(DECLARED)},
            "control_files": [REL] if control else [],
            "defect_files": [] if control else [REL]}


def _result(index: int, ids: list[str] | None = FAILING_IDS) -> dict:
    r = {"index": index, "passed": False, "failing_files": [REL]}
    if ids is not None:
        r["failing_cases"] = {REL: list(ids)}
    else:
        r["no_case_evidence_files"] = [REL]
    return r


def _held_note_text(leerie, sets: list[dict], results: list[dict],
                    index: int) -> str:
    failing, _ = leerie._redrive_failing(results, sets, {index})
    basis = {"by_index": {s_["index"]: s_ for s_ in sets}, "graph": {}}
    notes = [leerie._redrive_set_note(basis, k, v, "held_" + v["kind"])
             for k, v in failing.items()]
    held = leerie._redrive_held_names(notes)
    text = leerie._redrive_note([], rnd=1, merged=[], held_names=held,
                                defect_shape="x", selfcheck=None)
    return text[text.index("HELD-BACK"):text.index("DEFECT CONTRACT")]


def test_held_back_round_names_only_the_cases_that_failed(leerie):
    sets = [_set(k) for k in range(1, 6)]
    text = _held_note_text(leerie, sets, [_result(4)], 4)
    for t in FAILING_TITLES:
        assert f"  - cli entry points {t}" in text
    for t in PASSING_TITLES:
        assert t not in text
    # The held-back file's path stays out of the note (DESIGN §8 rule 6).
    assert REL not in text


def test_held_back_file_with_no_case_named_is_said_so(leerie):
    sets = [_set(k) for k in range(1, 6)]
    text = _held_note_text(leerie, sets, [_result(4, ids=None)], 4)
    assert "failing cases the runner did not name" in text
    assert not any(t in text for t in DECLARED)


def test_shown_redrive_entry_carries_no_declared_case(leerie):
    sets = [_set(1)]
    failing, _ = leerie._redrive_failing([_result(1)], sets, {1})
    basis = {"by_index": {1: sets[0]}, "graph": {}}
    (note,) = [leerie._redrive_set_note(basis, k, v, "control_regression")
               for k, v in failing.items()]
    assert note["failing_cases"] == FAILING_IDS
    text = leerie._redrive_note([note], rnd=1, merged=[], held_names=[],
                                defect_shape="x", selfcheck=None)
    assert not any(t in text for t in PASSING_TITLES)
    unnamed, _ = leerie._redrive_failing([_result(1, ids=None)], sets, {1})
    (bare,) = [leerie._redrive_set_note(basis, k, v, "control_regression")
               for k, v in unnamed.items()]
    text = leerie._redrive_note([bare], rnd=1, merged=[], held_names=[],
                                defect_shape="x", selfcheck=None)
    assert '"failing_cases_not_named": true' in text
    assert not any(t in text for t in DECLARED)


def test_repair_section_names_only_the_cases_that_failed(leerie):
    sets = [_set(1, control=False)]
    text = leerie._format_acceptance_failures_section(
        [_result(1)], sets, {1}, 1, "x", held_back=False)
    for t in FAILING_TITLES:
        assert f"  - cli entry points {t}" in text
    assert not any(t in text for t in PASSING_TITLES)
    bare = leerie._format_acceptance_failures_section(
        [_result(1, ids=None)], sets, {1}, 1, "x", held_back=False)
    assert "runner named none of the failing cases" in bare
    assert not any(t in bare for t in DECLARED)


def test_residual_and_dispute_name_only_the_cases_that_failed(leerie):
    sets = [_set(1, control=False)]
    res = leerie._acceptance_residual_of([_result(1)], sets)
    want = [f"cli entry points {t}" for t in FAILING_TITLES]
    assert res["cases"] == want
    assert leerie._acceptance_residual_unbroken(res, sets)["cases"] == want
    assert leerie._settle_dispute_names({"sets": sets}, [_result(1)])[2] == [
        want]
    assert leerie._settle_dispute_names(
        {"sets": sets}, [_result(1, ids=None)])[2] == [[]]


def test_an_accepted_case_is_left_out_by_its_id(leerie):
    s_ = _set(1, control=False)
    s_["operator_accepted"] = {"cases": [{"file": REL,
                                          "case": FAILING_IDS[0]}]}
    assert leerie._failing_case_names(
        s_, REL, {REL: FAILING_IDS}) == [
        f"cli entry points {t}" for t in FAILING_TITLES[1:]]
