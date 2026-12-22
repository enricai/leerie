"""A final-conformer round that turns a passing held-out case failing is
rolled back before the next round builds on it (DESIGN §8; lane FC, barnacle
39c4c5ad; #1023, run b15-1009).

39c4c5ad's shape on real git, real pytest held-out sets and the real
final-conformance pass and acceptance gate: on the integrated tree set 1
fails (its defect is not fixed) and sets 2-5 pass. The final conformer's
round 0 commits a change that makes sets 2-5 fail (`9712d56`, "keep replay
success as transport verdict"); its round 1 commits more on top. Until
#1023 the break was found only by the gate, after the pass, which rolled
back to round 0's start and took round 1 with it (b15-1009: rounds 1 and 2,
about 1h42m of conformer work and scoped test runs, thrown away). The round
is now checked on its own commit, before its post-measurement and before
the next round starts.

Stubbed, as tests/test_acceptance_gate.py stubs them: `claude_p` (the
conformer and the repair), `_measure_axes` for the build/lint/test axes
(this rule reads held-out sets only; the delivery ratchet's measurement
stays real), B* reruns of a failing set file and held-case discovery
(`_confirm_at_once`), and the post-repair set audit (`_no_set_audit`).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (  # noqa: F401  (fixtures by name)
    BUGGY, EFFORTS, FIXED, MODELS, _caps, _clear_deps_memo, _confirm_at_once,
    _git, _no_set_audit, _repo, _st, _staging)

# Set 1 tests a function the integrated tree does not have yet (its defect
# is open); sets 2-5 test `add`, which the integrated tree fixed.
SUB_TEST = ("from calc import sub\n\n"
            "def test_sub():\n    assert sub(5, 3) == 2\n")
ADD_TEST = ("from calc import add\n\n"
            "def test_add_sums():\n    assert add(2, 3) == 5\n")
CONTROL = ("from calc import add\n\n"
           "def test_add_zero():\n    assert add(0, 0) == 0\n")
WITH_SUB = FIXED + "\n\ndef sub(a, b):\n    return a - b\n"


def _sets(st) -> list[dict]:
    sets = []
    for k in range(1, 6):
        d = st.run_dir / "acceptance" / f"set-{k}"
        (d / "acc").mkdir(parents=True)
        (d / "acc" / f"test_defect_{k}.py").write_text(
            SUB_TEST if k == 1 else ADD_TEST)
        (d / "acc" / f"test_control_{k}.py").write_text(CONTROL)
        sets.append({"index": k, "valid": True, "dir": str(d),
                     "defect_files": [f"acc/test_defect_{k}.py"],
                     "control_files": [f"acc/test_control_{k}.py"],
                     "cases": {f"acc/test_defect_{k}.py": [f"case {k}"],
                               f"acc/test_control_{k}.py": ["control"]}})
    return sets


def _conformer_result(defect: bool) -> dict:
    res = {
        "subtask_id": "whole-tree", "rules_files_read": [],
        "rule_violations_fixed": [], "rule_violations_residual": [],
        "docs_updates": [], "tests_updates": [],
        "build": {"ran": False, "passed": False, "command": "",
                  "summary": ""},
        "lint": {"ran": False, "passed": False, "command": "",
                 "summary": ""},
        "tests": {"ran": False, "passed": False, "command": "",
                  "summary": ""},
        "summary": "conformance",
        "production_evidence": {"exercised": True, "how": "pytest",
                                "observed": "ran"},
    }
    if defect:
        # Keeps the pass going into a second round (DESIGN §9, final-tree
        # pass: an unfixed defect is what the remaining rounds are for).
        res["solution_defects"] = [{
            "kind": "unhandled_case", "where": "calc.py:1",
            "file": "calc.py", "line": 1,
            "concrete_case": "add(-1, 1)", "actionable": True}]
    return res


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             base_sha=head)
    staging = _staging(st, repo)
    # The integrated tree: `add` fixed by the run's subtasks, `sub` not.
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-qam", "wave-1: integrate")
    st.data["acceptance"] = {"sets": _sets(st)}
    st.save()
    real = leerie._measure_axes
    # The final pass's axis measurements, by label: which ones a round paid.
    axes: list[str] = []

    async def green(tree, axes_, st_, caps, **kw):
        if kw.get("log_prefix") == "delivery ratchet":
            return await real(tree, axes_, st_, caps, **kw)
        if kw.get("log_prefix") == "final-conformer":
            axes.append(kw.get("label_prefix"))
        return {a: {"ran": True, "measured": True, "passed": True,
                    "command": c, "summary": ""} for a, c in axes_.items()}
    monkeypatch.setattr(leerie, "_measure_axes", green)
    # Every held-out evaluation actually run: (label, commit) — the sets
    # placed in the evaluation tree, not an evaluation the record served.
    evals: list[tuple[str, str]] = []
    # And which sets each of them ran: (label, indices).
    eval_sets: list[tuple[str, list[int]]] = []
    real_run = leerie._acceptance_run_placed

    async def spy(st_, caps, wt, sets, label, **kw):
        evals.append((label, _git(Path(wt), "rev-parse", "HEAD")))
        eval_sets.append((label, sorted(s_["index"] for s_ in sets)))
        return await real_run(st_, caps, wt, sets, label, **kw)
    monkeypatch.setattr(leerie, "_acceptance_run_placed", spy)
    return {"leerie": leerie, "st": st, "staging": staging,
            "caps": _caps(leerie, 5), "monkeypatch": monkeypatch,
            "axes": axes, "evals": evals, "eval_sets": eval_sets}


def _final_conformer(r, rounds: list) -> list[str]:
    """Run the real final pass; `rounds[i]` edits staging in round i (or
    None) and the round commits it. Returns HEAD after each round."""
    c, staging = r["leerie"], r["staging"]
    heads: list[str] = []

    async def conformer(**kw):
        i = len(heads)
        edit = rounds[i] if i < len(rounds) else None
        if edit is not None:
            edit(Path(kw["cwd"]))
            _git(Path(kw["cwd"]), "commit", "-qam", f"conformer: round {i}")
        heads.append(_git(staging, "rev-parse", "HEAD"))
        return _conformer_result(defect=i < len(rounds) - 1)
    r["monkeypatch"].setattr(c, "claude_p", conformer)
    asyncio.run(c._run_final_conformance(
        r["st"].run_dir, r["st"], r["caps"],
        {"conformer": "sonnet"}, {"conformer": None}))
    return heads


def _gate(r, repair=None) -> list[dict]:
    c = r["leerie"]
    calls: list[dict] = []

    async def fixer(**kw):
        calls.append(kw)
        if repair is not None:
            repair(Path(kw["cwd"]))
        return {}
    r["monkeypatch"].setattr(c, "claude_p", fixer)
    asyncio.run(c._run_acceptance_gate(r["st"].run_dir, r["st"], r["caps"],
                                       MODELS, EFFORTS))
    return calls


def _break_add(tree: Path) -> None:
    (tree / "calc.py").write_text(BUGGY)


def _add_doc(name: str):
    def edit(tree: Path) -> None:
        (tree / name).write_text("conformance note\n")
        _git(tree, "add", name)
    return edit


def _add_sub(tree: Path) -> None:
    (tree / "calc.py").write_text(WITH_SUB)
    _git(tree, "commit", "-qam", "conformer: add sub")


def _passing(results: list[dict]) -> list[int]:
    return [x["index"] for x in results if x.get("passed")]


def test_replay_b15_1009_the_breaking_round_goes_before_the_next_builds(run):
    """Round 0 breaks sets 2-5 (the break audit excuses nothing: conftest's
    `_no_break_audit`). Round 0 is rolled back on its own commit, before its
    post-measurement, and the pass ends there: round 1 would start from the
    restored tree with round 0's inputs, byte for byte, and make round 0
    again (#1403). The gate then starts from the restored start."""
    staging = run["staging"]
    start = _git(staging, "rev-parse", "HEAD")
    heads = _final_conformer(run, [_break_add, _add_doc("NOTES.md")])
    # One conformer call: no round on the rolled-back round's inputs.
    assert len(heads) == 1
    assert _git(staging, "rev-parse", "HEAD") == start
    assert not (staging / "NOTES.md").exists()
    assert (staging / "calc.py").read_text() == FIXED
    rows = run["st"].data["round_rollbacks"]
    assert [(x["worker"], x["label"], x["reason"], x["causes"],
             x["pre_sha"], x["post_sha"]) for x in rows] == [
        ("final conformer", "round 0",
         "broke previously passing held-out case(s)",
         ["broke_heldout_case"], start, heads[0])]
    # The committing round's commit once, then the start once, for the
    # sets that commit fails (#1390).
    assert run["evals"] == [("conformer-r0", heads[0]),
                            ("conformer-start", start)]
    # The broken round's post-measurement never ran.
    assert run["axes"] == ["final-pre"]
    warnings = run["st"].data["conformance"]["_final"]["warnings"]
    assert ("final conformer round 0: rolled back — broke 4 previously "
            "passing held-out case(s)") in warnings

    run["evals"].clear()
    calls = _gate(run, repair=_add_sub)
    gate = run["st"].data["acceptance"]["gate"]
    assert "conformer_flip" not in gate
    # The gate's first verdict is the restored start's, from the record.
    assert gate["initial_sha"] == start
    assert _passing(gate["initial"]) == [2, 3, 4, 5]
    assert "gate-initial" not in [label for label, _ in run["evals"]]
    # The repair then fixed set 1 alone.
    assert len(calls) == 1
    assert _passing(gate["final"]) == [1, 2, 3, 4, 5]
    assert (staging / "calc.py").read_text() == WITH_SUB


def test_a_round_that_broke_nothing_is_kept(run):
    """Control: set 1 fails on the commit as on the start; nothing passing
    on the start fails, so the round's commit stands and is post-measured."""
    staging = run["staging"]
    start = _git(staging, "rev-parse", "HEAD")
    heads = _final_conformer(run, [_add_doc("NOTES.md")])
    # The start only for set 1, the one set its commit fails (#1390).
    assert run["eval_sets"] == [("conformer-r0", [1, 2, 3, 4, 5]),
                                ("conformer-start", [1])]
    assert run["evals"] == [("conformer-r0", heads[0]),
                            ("conformer-start", start)]
    assert "round_rollbacks" not in run["st"].data
    assert run["axes"] == ["final-pre", "final-post"]
    run["evals"].clear()
    _gate(run)
    gate = run["st"].data["acceptance"]["gate"]
    assert gate["initial_sha"] == heads[0]
    assert "gate-initial" not in [label for label, _ in run["evals"]]
    assert (staging / "NOTES.md").exists()


def test_only_the_round_that_broke_a_case_goes(run):
    """Round 0 is harmless and round 1 breaks `add`: round 1 alone is rolled
    back, to round 0's commit, whose verdict is round 1's start verdict and
    is not measured again."""
    staging = run["staging"]
    start = _git(staging, "rev-parse", "HEAD")
    heads = _final_conformer(run, [_add_doc("NOTES.md"), _break_add])
    assert _git(staging, "rev-parse", "HEAD") == heads[0]
    assert (staging / "NOTES.md").exists()
    assert (staging / "calc.py").read_text() == FIXED
    rows = run["st"].data["round_rollbacks"]
    assert [(x["label"], x["pre_sha"], x["post_sha"]) for x in rows] == [
        ("round 1", heads[0], heads[1])]
    assert run["evals"] == [("conformer-r0", heads[0]),
                            ("conformer-start", start),
                            ("conformer-r1", heads[1])]


def test_a_run_with_no_held_out_sets_evaluates_nothing(run):
    """No sets, no check: the round stands as the pass leaves it."""
    st = run["st"]
    st.data["acceptance"] = {"skipped": "no scoped test command"}
    st.save()
    heads = _final_conformer(run, [_break_add])
    assert run["evals"] == []
    assert _git(run["staging"], "rev-parse", "HEAD") == heads[0]
    assert "round_rollbacks" not in st.data


def test_a_round_that_commits_nothing_pays_nothing(run):
    """No commit, no evaluation: not even the start is measured."""
    _final_conformer(run, [None])
    assert run["evals"] == []


def _with_sub(run) -> str:
    """The integrated tree with `sub` too: every set passes on it."""
    staging = run["staging"]
    (staging / "calc.py").write_text(WITH_SUB)
    _git(staging, "commit", "-qam", "wave-2: integrate sub")
    return _git(staging, "rev-parse", "HEAD")


def _drop_sub(tree: Path) -> None:
    (tree / "calc.py").write_text(FIXED)


def test_a_commit_that_fails_no_case_measures_nothing_on_its_start(run):
    """Every held case passes on the round's commit: no case can be broken,
    whatever the start holds, so the start is not evaluated at all (#1390;
    one run paid 72 runs, 756 s, on a start no decision read)."""
    start = _with_sub(run)
    heads = _final_conformer(run, [_add_doc("NOTES.md")])
    assert run["eval_sets"] == [("conformer-r0", [1, 2, 3, 4, 5])]
    assert run["evals"] == [("conformer-r0", heads[0])]
    assert heads[0] != start
    assert _git(run["staging"], "rev-parse", "HEAD") == heads[0]
    assert "round_rollbacks" not in run["st"].data
    assert run["axes"] == ["final-pre", "final-post"]


def test_the_start_is_measured_only_for_the_sets_a_commit_fails(run):
    """The round breaks set 1 alone: only set 1 is evaluated on the start,
    after the commit, where it passed, so the round is rolled back and the
    pass ends (#1390, #1403)."""
    staging = run["staging"]
    start = _with_sub(run)
    heads = _final_conformer(run, [_drop_sub, _add_doc("NOTES.md")])
    assert len(heads) == 1
    assert run["eval_sets"] == [("conformer-r0", [1, 2, 3, 4, 5]),
                                ("conformer-start", [1])]
    assert run["evals"] == [("conformer-r0", heads[0]),
                            ("conformer-start", start)]
    rows = run["st"].data["round_rollbacks"]
    assert [(x["label"], x["causes"], x["pre_sha"], x["post_sha"])
            for x in rows] == [
        ("round 0", ["broke_heldout_case"], start, heads[0])]
    warnings = run["st"].data["conformance"]["_final"]["warnings"]
    assert ("final conformer round 0: rolled back — broke 1 previously "
            "passing held-out case(s)") in warnings
    assert _git(staging, "rev-parse", "HEAD") == start
    assert (staging / "calc.py").read_text() == WITH_SUB


def _verdict(index: int, kind: str) -> dict:
    f = f"acc/test_defect_{index}.py"
    if kind == "pass":
        return {"index": index, "passed": True, "failing_files": []}
    if kind == "unmeasured":
        return {"index": index, "passed": False, "unmeasured": True,
                "failing_files": []}
    if kind == "blind":
        return {"index": index, "passed": False, "failing_files": [f]}
    cases = {"a": ["a"], "ab": ["a", "b"], "b": ["b"]}[kind]
    return {"index": index, "passed": False, "failing_files": [f],
            "failing_cases": {f: cases}}


def test_the_start_measured_for_failing_sets_alone_decides_as_the_whole(
        leerie, monkeypatch):
    """The in-round check decides exactly what it decided with the whole
    start measured first (#1023, #1390): over every pair of per-set start and
    commit verdicts — pass, unmeasured, failing with no case record, failing
    cases {a}, {a, b}, {b} — the broken cases read against the start
    `_conformer_start_verdict` returns equal those read against the whole
    start, and only the sets the commit fails are measured there."""
    import itertools
    kinds = ["pass", "unmeasured", "blind", "a", "ab", "b"]
    sets = [{"index": i} for i in (1, 2)]
    asked: list[list[int]] = []
    combos = 0
    for s1, s2, a1, a2 in itertools.product(kinds, repeat=4):
        whole = [_verdict(1, s1), _verdict(2, s2)]
        after = [_verdict(1, a1), _verdict(2, a2)]

        async def measured(st, caps, tree, sets_, sha, label, whole=whole):
            assert (sha, label) == ("start-sha", "conformer-start")
            asked.append([s_["index"] for s_ in sets_])
            return [r for r in whole
                    if r["index"] in {s_["index"] for s_ in sets_}]
        monkeypatch.setattr(leerie, "_acceptance_sets_on", measured)
        asked.clear()
        start = asyncio.run(leerie._conformer_start_verdict(
            None, {}, "tree", sets, after, "start-sha"))
        assert (leerie._acceptance_broken_cases(start, after)
                == leerie._acceptance_broken_cases(whole, after))
        failing = {r["index"] for r in after
                   if r.get("failing_files") and not r.get("unmeasured")}
        assert asked == ([sorted(failing)] if failing else [])
        combos += 1
    assert combos == len(kinds) ** 4
