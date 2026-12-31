"""A merge check's verdict reaches the final conformer (DESIGN §9, issue #956).

The final pass measured only the build, lint and test axes; the repository's
own merge checks were first compared with the base after delivery detection,
so a new warning the plain lint exits 0 on was fixed only by a delivery
re-drive round. Here the real CI-parity baseline (a toy linter whose strict
form ratchets per diagnostic) and the real `_run_final_conformance` run over a
real git repository; only the axes measurement and the conformer worker are
stubbed.
"""
from __future__ import annotations

import pytest

from tests.conftest import _run
from tests.test_ci_parity import (PY, _baseline, _check, _commit,  # noqa: F401
                                  env)

_DIAG = "src/a.txt\tlint/style WARN fresh"


def _conformer_result() -> dict:
    return {"subtask_id": "_final", "rules_files_read": [],
            "rule_violations_fixed": [], "rule_violations_residual": [],
            "docs_updates": [], "tests_updates": [], "summary": "x",
            "solution_defects": [],
            "production_evidence": {"exercised": True, "how": "x",
                                    "observed": "x"}}


@pytest.fixture
def warned(leerie, env, monkeypatch):
    """A run whose integrated tree adds a warning the plain lint exits 0 on
    and the strict form's ratchet calls new; every axis green."""
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"],
                               strict=[PY, "lint.py", "src", "--strict"])]
    recs = _baseline(env)
    assert (recs["lint"]["gate"], recs["lint"]["ratchet"]) == (
        "plain", "diagnostic")
    _commit(env, {"src/a.txt": "fine\nWARN fresh\n"})
    st = env["st"]
    st.repo_set("base_sha", st.data["ci_parity"]["base_sha"])
    st.save()

    async def axes(tree, axes_map, st_, caps, **kw):
        return {a: {"ran": True, "measured": True, "passed": True,
                    "command": "x", "summary": ""}
                for a in ("build", "lint", "tests")}
    monkeypatch.setattr(leerie, "_measure_axes", axes)
    return env


def _drive(leerie, env, monkeypatch, fixes: list[bool]) -> list[str]:
    """Run the final pass with a conformer whose round i fixes the warning
    when `fixes[i]`; the prompts it was given, in order."""
    prompts: list[str] = []

    async def conformer(**kw):
        if kw["schema_key"] == "check_narrowing":
            # The final tree's diff, read for a change that narrows a merge
            # check: these rounds narrow none.
            return {"narrowing": []}
        prompts.append(kw["user_prompt"])
        if fixes[len(prompts) - 1]:
            _commit(env, {"src/a.txt": "fine\n"})
        return _conformer_result()
    monkeypatch.setattr(leerie, "claude_p", conformer)
    _run(leerie._run_final_conformance(
        env["run_dir"], env["st"], env["caps"],
        {w: "sonnet" for w in leerie.WORKER_TYPES},
        {w: None for w in leerie.WORKER_TYPES}))
    return prompts


def test_new_diagnostic_is_handed_to_the_first_round_and_fixed_there(
        leerie, warned, monkeypatch):
    env = warned
    st = env["st"]
    prompts = _drive(leerie, env, monkeypatch, [True, True, True])
    # One round: it was told, it fixed it, the tree it left holds.
    assert len(prompts) == 1
    assert "MERGE CHECKS RED ON THIS TREE" in prompts[0]
    assert "- lint (new_diagnostics): `python3 lint.py src --strict` in ." \
        in prompts[0]
    assert "src/a.txt: lint/style WARN fresh" in prompts[0]
    final = st.data["ci_parity"]["final"]
    assert final["unmet"] == []
    assert final["sha"] == _run(
        leerie._branch_head_sha(str(env["staging"])))

    # The post-detection pass on the unmoved tree reads the record and runs
    # nothing.
    async def no_measure(*a, **k):
        raise AssertionError("merge checks measured again on an unmoved tree")
    monkeypatch.setattr(leerie, "_ci_measure", no_measure)
    assert _run(leerie._run_ci_parity_final(
        env["run_dir"], st, env["caps"])) == []


def test_a_check_still_red_keeps_the_loop_going(leerie, warned, monkeypatch):
    env = warned
    st = env["st"]
    prompts = _drive(leerie, env, monkeypatch, [False, True, True])
    # Round 0 left the warning: the loop did not end clean, round 1 was told
    # again and fixed it.
    assert len(prompts) == 2
    assert all("src/a.txt: lint/style WARN fresh" in p for p in prompts)
    assert st.data["ci_parity"]["final"]["unmet"] == []
    assert (st.data["ci_parity"]["final"]["sha"]
            == _run(leerie._branch_head_sha(str(env["staging"]))))


def test_no_merge_check_red_no_section(leerie, warned, monkeypatch):
    env = warned
    _commit(env, {"src/a.txt": "fine\n"})
    prompts = _drive(leerie, env, monkeypatch, [False, False, False])
    assert len(prompts) == 1
    assert "MERGE CHECKS RED" not in prompts[0]
    assert env["st"].data["ci_parity"]["final"]["unmet"] == []
