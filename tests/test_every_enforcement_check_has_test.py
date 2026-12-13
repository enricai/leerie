"""Every DESIGN §12 check has a behaviour test, every `check:` mark names one, and
the docs/TESTING.md table says which (`tests/coverage_marks.py`).
"""
from __future__ import annotations

import pytest

from tests import coverage_marks

_PREFIX = "check:"
_TESTING_MD = coverage_marks.TESTS_DIR.parent / "docs" / "TESTING.md"


@pytest.fixture(scope="module")
def marked():
    return coverage_marks.collect()


@pytest.fixture(scope="module")
def live():
    return set(coverage_marks.collect(live_only=True))


@pytest.fixture
def expected(leerie):
    entries = {e for e in coverage_marks.expected_entries(leerie)
               if e.startswith(_PREFIX)}
    assert entries, "derived no check; the guard would pass on nothing"
    return entries


@pytest.fixture(scope="module")
def rows():
    return coverage_marks.doc_rows(_TESTING_MD.read_text(encoding="utf-8"))


def test_every_check_has_a_live_behaviour_test(expected, marked, live):
    uncovered, _ = coverage_marks.coverage_gaps(
        _PREFIX, expected, set(marked), live)
    assert not uncovered, (
        f"no behaviour test (skip and reasonless xfail do not count): "
        f"{uncovered}")


def test_every_check_mark_names_a_live_entry(expected, marked, live):
    _, stale = coverage_marks.coverage_gaps(
        _PREFIX, expected, set(marked), live)
    assert not stale, (
        f"covers marks naming nothing: "
        f"{ {e: marked[e] for e in stale} }")


def test_the_documented_check_map_is_the_collected_one(marked, rows):
    drift = coverage_marks.doc_drift(_PREFIX, rows, marked)
    assert not drift, (
        f"docs/TESTING.md '## Entry-to-test map' differs from the marks for "
        f"{drift}")


def test_an_added_entry_is_reported_as_uncovered(expected, marked, live):
    added = _PREFIX + "synthetic-added"
    assert coverage_marks.coverage_gaps(
        _PREFIX, expected | {added}, set(marked), live) == ([added], [])


def test_a_stale_mark_is_reported(expected, marked, live):
    gone = _PREFIX + "synthetic-gone"
    assert coverage_marks.coverage_gaps(
        _PREFIX, expected, set(marked) | {gone}, live | {gone}) == ([], [gone])


def test_documented_map_drift_is_reported(expected, marked, rows):
    entry = sorted(expected)[0]
    added, gone = _PREFIX + "synthetic-added", _PREFIX + "synthetic-gone"
    test_id = ["tests/test_synthetic.py::test_x"]
    for synthetic_rows, synthetic_marks, name in [
            (rows, marked | {added: test_id}, added),
            (rows | {gone: test_id}, marked, gone),
            (rows | {entry: test_id}, marked, entry)]:
        assert coverage_marks.doc_drift(
            _PREFIX, synthetic_rows, synthetic_marks) == [name]


def test_every_mark_belongs_to_a_guarded_family(marked):
    """A mistyped prefix would otherwise be seen by none of the three
    guards."""
    stray = [e for e in marked
             if not e.startswith(("cap:", "schema:", "check:"))]
    assert not stray, f"unknown covers prefix: {stray}"


def test_every_section12_exemption_is_still_needed():
    design = coverage_marks.DESIGN_MD.read_text(encoding="utf-8")
    assert coverage_marks.stale_exemptions(design) == []


def test_a_stale_or_unexplained_exemption_is_reported():
    design = "## 12. X\n\n- kept\n- blank\n"
    assert coverage_marks.stale_exemptions(
        design, {"kept": "why", "blank": " ", "gone": "why"}) == [
            "blank", "gone"]
