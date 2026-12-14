"""Failure mode 2, never converging (see `test_never_converging.py`), in the
uncovered-subtask re-drive (DESIGN §9 *Changed lines no test executes are
re-driven*): a subtask that reports an untested change is re-driven, and the
round that writes the test closes the gap; a round that writes none leaves it
listed as untested, after a bounded number of rounds.

The gap is settled by the project's type check, a stand-in `tsc` that passes
only once the test file exists.
"""
from __future__ import annotations

import json

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_TEST = "test/rounding.test.js"
_TSC = ("#!/bin/sh\n"
        f"test -f {_TEST} || exit 1\n"
        'echo "$PWD/src/crates.js"\n')


def _add_type_check(repo: SyntheticRepo) -> None:
    tsc = repo.path / "node_modules" / ".bin" / "tsc"
    tsc.parent.mkdir(parents=True)
    tsc.write_text(_TSC)
    tsc.chmod(0o755)
    harness.commit_files(repo, {"node_modules/.bin/tsc": _TSC,
                                "tsconfig.json": "{}\n"})


def _uncovered_run(repo: SyntheticRepo, writes_test: bool) -> dict:
    _add_type_check(repo)
    script = harness.one_subtask_script(repo)
    first = script["implementer"][0]
    risk = {"kind": "untested_change", "detail": "the rounding is untested",
            "gap": "test_missing", "settle_by": "typecheck",
            "where_paths": [repo.source_path]}
    # The risk register holds the latest result's risks, so the re-drive
    # reports it again, and only the type check can say it is settled.
    reports_it = dict(first.output, self_reported_risks=[risk])
    script["implementer"] = [Answer(
        reports_it, files=first.files, commit=first.commit)
    ] + [Answer(reports_it)] * 7
    if writes_test:
        script["implementer"][1] = Answer(
            reports_it, files={_TEST: "require('node:test');\n"},
            commit="cover the rounding")
    return {"repo": repo, "script": script}


def _coverage(record) -> dict:
    state = json.loads((record.run_dir / "state.json").read_text())
    return state["coverage_redrive"][harness.SUBTASK]


def _assert_uncovered(records) -> None:
    covered, untested = records["gap_covered"], records["gap_left"]
    assert _coverage(covered)["final"] == "covered"
    assert _coverage(untested)["final"] == "untested"
    for record in (covered, untested):
        # One round each (`coverage_redrive_rounds` is capped at 1): the
        # open gap is driven, and never driven for ever.
        assert _coverage(record)["drawn"] == 1
        harness.assert_done("uncovered", record)


def test_an_untested_change_is_covered_or_listed(
        leerie, monkeypatch, tmp_path):
    monkeypatch.setitem(leerie.DEFAULT_CAPS, "coverage_redrive_rounds", 1)
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _uncovered_run, "javascript",
        {"gap_covered": True, "gap_left": False})
    _assert_uncovered(records)
