"""`leerie accept-heldout` on a run of several repositories (IMPLEMENTATION
*Stage 3*, **Held-out sets.**; *Operator-accepted held-out cases*): the
held-out record is per repository, so a set is named `<alias>/<set>` and
only that repository's record changes."""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_accept_blocked import _run_accept

RUN = "heldout-multi-001"
F1 = "acc/defect_one.test.ts"
CASE = f"{F1} :: write body asks for more than the report"


def _acceptance() -> dict:
    return {"sets": [{"index": 1, "scope": {
                "bounded": True, "counted_cases": {F1: [CASE]}}}],
            "gate": {"final": [{"index": 1, "passed": False,
                                "failing_cases": {F1: [CASE]}}]}}


def _state(tmp_path: Path) -> Path:
    run_dir = tmp_path / "state" / "runs" / RUN
    run_dir.mkdir(parents=True)
    path = run_dir / "state.json"
    path.write_text(json.dumps({
        "task": "t", "finished_at": "2026-12-01T00:00:00Z",
        "repos": {"alpha": {"root": "/work/alpha",
                            "acceptance": _acceptance()},
                  "beta": {"root": "/work/beta",
                           "acceptance": _acceptance()}}}))
    return path


def _repos(path: Path) -> dict:
    return json.loads(path.read_text())["repos"]


def test_a_named_repository_set_is_accepted_there_only(tmp_path):
    path = _state(tmp_path)
    r = _run_accept(path, "beta/1", verb="accept-heldout")
    assert r.returncode == 0, r.stderr
    assert "ACCEPTED: every case of held-out set 1 of beta" in r.stdout
    repos = _repos(path)
    beta = repos["beta"]["acceptance"]["sets"][0]
    assert beta["operator_accepted"]["whole_set"]["at"]
    assert beta["scope"]["counted_cases"] == {}
    alpha = repos["alpha"]["acceptance"]["sets"][0]
    assert "operator_accepted" not in alpha
    assert alpha["scope"]["counted_cases"] == {F1: [CASE]}


def test_a_case_is_named_under_its_repository(tmp_path):
    path = _state(tmp_path)
    r = _run_accept(path, "alpha/1/write body asks for more than the report",
                    verb="accept-heldout")
    assert r.returncode == 0, r.stderr
    repos = _repos(path)
    assert repos["alpha"]["acceptance"]["sets"][0]["scope"][
        "counted_cases"] == {F1: []}
    assert repos["beta"]["acceptance"]["sets"][0]["scope"][
        "counted_cases"] == {F1: [CASE]}


def test_a_set_without_its_repository_is_refused_and_nothing_changes(
        tmp_path):
    path = _state(tmp_path)
    before = path.read_text()
    for spec in ("1", "gamma/1"):
        r = _run_accept(path, spec, verb="accept-heldout")
        assert r.returncode == 1
        assert "<repo> one of: alpha, beta" in r.stderr
    assert path.read_text() == before


F2 = "acc/defect_two.test.ts"
TITLE = "write body asks for more than the report"


def _refusal_state(tmp_path: Path) -> Path:
    """alpha holds set 1 (a settled bar), set 2 (not bounded) and set 3
    (bounded, one title in two files); beta's record is the plain one."""
    run_dir = tmp_path / "state" / "runs" / RUN
    run_dir.mkdir(parents=True)
    path = run_dir / "state.json"
    sets = [
        {"index": 1, "settled_bar": True,
         "scope": {"bounded": True, "counted_cases": {F1: [CASE]}}},
        {"index": 2, "scope": {"bounded": False}},
        {"index": 3, "scope": {"bounded": True, "counted_cases": {
            F1: [CASE], F2: [f"{F2} :: {TITLE}"]}}},
    ]
    path.write_text(json.dumps({
        "task": "t", "finished_at": "2026-12-01T00:00:00Z",
        "repos": {"alpha": {"root": "/work/alpha",
                            "acceptance": {"sets": sets, "gate": {}}},
                  "beta": {"root": "/work/beta",
                           "acceptance": _acceptance()}}}))
    return path


def test_every_refusal_names_the_repository(tmp_path):
    """IMPLEMENTATION *Stage 3* (`accept-heldout`): every message names the
    repository, and the not-bounded hint gives the whole set in the form a
    run of several repositories accepts (`<repo>/<set>`, never the bare
    number, which it refuses)."""
    path = _refusal_state(tmp_path)
    before = path.read_text()
    cases = [
        ("alpha/1", "'alpha/1': set 1 of alpha holds tests that passed"),
        ("alpha/2/x", "'alpha/2/x': set 2 of alpha is not bounded"),
        ("alpha/3/", "'alpha/3/': no case named after the set number "
                     "(set 3 of alpha)"),
        ("alpha/3/nope", "'alpha/3/nope': set 3 of alpha has no case named "
                         "'nope'"),
        (f"alpha/3/{TITLE}", f"names cases in 2 files of set 3 of alpha "
                             f"({F1}, {F2})"),
    ]
    for spec, want in cases:
        r = _run_accept(path, spec, verb="accept-heldout")
        assert r.returncode == 1, (spec, r.stdout)
        assert want in r.stderr, (spec, r.stderr)
    r = _run_accept(path, "alpha/2/x", verb="accept-heldout")
    assert "accept the whole set with alpha/2\n" in r.stderr, r.stderr
    assert path.read_text() == before
    # The hint is a spec the verb takes: accepting it succeeds.
    r = _run_accept(path, "alpha/2", verb="accept-heldout")
    assert r.returncode == 0, r.stderr
    assert "ACCEPTED: every case of held-out set 2 of alpha" in r.stdout
