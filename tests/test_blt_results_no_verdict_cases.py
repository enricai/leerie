"""#675: a red test result is handed to a conformer by its cases, as B*
typed them (DESIGN §9 *A red test result is handed over by its cases, as B*
typed them*).

Before, `_format_blt_results_section` rendered `tests` PASSED or FAILED from
`passed` alone, followed by the raw output tail: a reused result whose one
failing case B* typed `resource_affected` reached the final conformer on the
tree that ships as `tests: FAILED` over a tail of package-manager notices,
and the conformer recorded a residual it could not act on.

Real path: a real git repository, a real pytest run measured by the real
`_measure_axes`, a real B* confirm whose reruns disagree, and the real
`_run_final_conformance` and `_redecide_final_defects`; only the conformer
worker (`claude_p`) is stubbed, and the confinement shim is swapped for the
bare argv (the command measured is the real runner either way)."""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

from tests.conftest import per_repo, relocate_into_run_repo
from tests.conftest import run_git_out as _git
from tests.test_run_final_conformance import _clean_result

RUN = (f"env PYTHONPATH={os.path.dirname(os.path.dirname(pytest.__file__))} "
       f"{sys.executable} -m pytest -q -p no:cacheprovider")
CMD = f"{RUN} tests"
NOISE = "npm notice New major version of npm available"


def _flaky_src(counter) -> str:
    """Fails on its 1st, 3rd, ... run, passes on the others: the run's own
    measurement fails it, its reruns disagree."""
    return ("import pathlib\n\n"
            "def test_flaky():\n"
            f"    p = pathlib.Path({str(counter)!r})\n"
            "    n = int(p.read_text()) + 1 if p.exists() else 1\n"
            "    p.write_text(str(n))\n"
            "    print('" + NOISE + "')\n"
            "    assert n % 2 == 0, 'AssertionError: flaky on run %d' % n\n")


@pytest.fixture(autouse=True)
def _bare_runner(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_confined_argv",
                        lambda g, cmd, **k: list(cmd))
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": CMD})


@pytest.fixture
def world(leerie, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(".leerie/\n__pycache__/\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    run_id = "fix-001-abcdef"
    _git(repo, "checkout", "-qb", f"leerie/runs/{run_id}")
    counter = tmp_path / "runs.txt"
    (repo / "tests" / "test_flaky.py").write_text(_flaky_src(counter))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feature")
    _git(repo, "checkout", "-q", "main")
    root = tmp_path / "state"
    run_dir = root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    staging = leerie._staging_path(run_dir)
    _git(repo, "worktree", "add", "-q", str(staging), f"leerie/runs/{run_id}")
    st = leerie.State(root, run_id)
    st.data = {"task": "x", "answers": {"source_of_truth": "codebase"},
               **per_repo(working_branch="main"),
               "conformance": {"_baseline": {"sha": base}},
               "baseline_failing_ids": [],
               "subtask_status": {"a": "done"}}
    st.repo_root = repo
    st.save()
    relocate_into_run_repo(leerie, st)
    caps = {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0,
            "confirm_pairs": 2, "conformance_rounds": 2}
    return {"st": st, "run_dir": run_dir, "staging": staging, "caps": caps,
            "counter": counter}


DEFECT = {"kind": "bug", "where": "tests/test_flaky.py:1",
          "file": "tests/test_flaky.py", "line": 1,
          "concrete_case": "an unrelated open defect keeps the loop going",
          "actionable": True, "fixed": False,
          "why_ships_a_defect": "reported"}


def _stub_conformer(leerie, monkeypatch, prompts):
    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        if sk != "conformer":
            raise AssertionError(f"unexpected worker {sk} {sid}")
        prompts.append((sid, kw["user_prompt"]))
        # An open defect: the pass runs its next round on the same tree,
        # whose B* verdict is now recorded.
        return _clean_result(solution_defects=[dict(DEFECT)])
    monkeypatch.setattr(leerie, "claude_p", fake)


def _tests_block(prompt: str) -> str:
    sec = prompt[prompt.index("BLT_RESULTS"):]
    start = sec.index("- tests:")
    rest = sec[start:]
    end = rest.find("\n- ", 1)
    end2 = rest.find("\n\n", 1)
    cut = min(x for x in (end, end2, len(rest)) if x != -1)
    return rest[:cut]


def _run_pass(leerie, w):
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    asyncio.run(leerie._run_final_conformance(
        w["run_dir"], w["st"], w["caps"], models, efforts,
        unmet_required_items=[]))
    return models, efforts


FLAKY = "tests/test_flaky.py :: tests.test_flaky.test_flaky"


def test_a_case_whose_reruns_disagreed_is_handed_over_as_no_verdict(
        leerie, world, monkeypatch):
    prompts: list[tuple[str, str]] = []
    _stub_conformer(leerie, monkeypatch, prompts)
    _run_pass(leerie, world)
    st = world["st"]
    diff = st.data["test_id_diff"]
    # B* reran the one failing case and the reruns disagreed: no verdict.
    assert diff["resource_affected"] == [FLAKY]
    assert diff["final_ids"] == [FLAKY]
    assert diff["new"] == [] and diff["pre_existing"] == []
    assert [sid for sid, _ in prompts] == ["final-conformer-r0",
                                           "final-conformer-r1"]
    # Round 0 saw the tree before any B* verdict of it: the case by its ID
    # and message, said to be unconfirmed — never the tail.
    r0 = _tests_block(prompts[0][1])
    assert r0.splitlines()[0] == (
        f"- tests: FAILED — `{CMD}` — 1 failing case(s) on this tree, not "
        "yet confirmed against the base:")
    assert r0.splitlines()[1].startswith(f"      {FLAKY}: ")
    assert "flaky on run 1" in r0
    assert NOISE not in r0
    # Round 1 measured the same tree (the memo), whose verdict typed the
    # one failing case `resource_affected`: unmeasured, never FAILED.
    r1 = _tests_block(prompts[1][1])
    assert r1.splitlines() == [
        f"- tests: UNMEASURED — `{CMD}` (its only failing case(s) had no "
        "verdict) — no verdict either way; not yours to run, measure or "
        "attribute:",
        f"      {FLAKY} — its reruns disagreed"]
    assert "FAILED" not in r1 and NOISE not in r1


def test_the_tree_that_ships_hands_over_its_own_verdict(leerie, world,
                                                        monkeypatch):
    """The re-decision on the tree that ships reads the same verdict: the
    observed #675 path (a reused result, B* typed it resource_affected)."""
    prompts: list[tuple[str, str]] = []
    _stub_conformer(leerie, monkeypatch, prompts)
    models, efforts = _run_pass(leerie, world)
    st = world["st"]
    assert st.data["test_id_diff"]["resource_affected"] == [FLAKY]
    # The re-drive was handed the standing defect: the re-decision runs.
    st.data["delivery_redrive"] = {"defects_driven": [
        leerie._solution_defect_key(DEFECT)]}
    st.save()

    async def no_review(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_run_shipping_pr_review", no_review)
    rec = asyncio.run(leerie._redecide_final_defects(
        world["run_dir"], st, world["caps"], models, efforts))
    assert rec is not None and "error" not in rec
    (shipped,) = [p for sid, p in prompts if sid == "final-conformer-shipped"]
    block = _tests_block(shipped)
    assert block.splitlines() == [
        f"- tests: UNMEASURED — `{CMD}` (its only failing case(s) had no "
        "verdict) — no verdict either way; not yours to run, measure or "
        "attribute:",
        f"      {FLAKY} — its reruns disagreed"]


# ---------------------------------------------------------------------------
# The rule itself, case by case (pure)
# ---------------------------------------------------------------------------

def _red(ids, msgs=None, summary=NOISE):
    return {"ran": True, "measured": True, "passed": False,
            "command": "runner", "summary": summary,
            "failing_ids": list(ids), "failing_messages": msgs or {}}


def test_a_mixed_result_names_its_failures_and_sets_the_rest_apart(leerie):
    """A `new` case, a case the base failed (no candidate on the final side
    the diff was taken on), a case B* found failing on the base, a case the
    verdict never saw, and three no-verdict cases with their reasons."""
    tests = _red(["a", "b", "c", "g", "d", "e", "f"],
                 {"a": "boom a", "b": "boom b", "c": "boom c",
                  "d": "flake d", "g": "boom g"})
    verdict = {"tree_sha": "T", "final_candidates": ["a", "c", "d", "e", "f"],
               "final_ids": ["a", "b", "c", "d", "e", "f"],
               "new": ["a"], "pre_existing": ["c"],
               "resource_affected": ["d"], "no_verdict": ["e"],
               "budget_short_unsettled": ["f"]}
    out = leerie._format_blt_results_section({"tests": tests}, "full",
                                             verdict)
    block = out[out.index("- tests:"):]
    assert block.splitlines() == [
        "- tests: FAILED — `runner` — 4 failing case(s):",
        "      a [new]: boom a",
        "      b [pre-existing]: boom b",
        "      c [pre-existing]: boom c",
        "      g [not yet confirmed against the base]: boom g",
        "    3 more failed but had no verdict — not failures, not yours to "
        "attribute:",
        "      d — its reruns disagreed",
        "      e — no rerun produced a verdict",
        "      f — it could not be confirmed within the confirm budget"]
    assert NOISE not in out


def test_a_verdict_without_its_final_side_confirms_no_base_failure(leerie):
    """A verdict recorded without `final_ids` cannot say a non-candidate was
    on the side it measured: that case is unconfirmed, never pre-existing."""
    tests = _red(["b"], {"b": "boom b"})
    verdict = {"tree_sha": "T", "final_candidates": [], "new": [],
               "pre_existing": []}
    assert leerie._tests_case_verdicts(tests, verdict) == {
        "failing": [("b", "unconfirmed")], "no_verdict": []}


def test_a_verdict_of_another_tree_types_nothing(leerie):
    st = type("S", (), {})()
    st.data = {"test_id_diff": {"tree_sha": "OTHER", "final_candidates":
                                ["a"], "new": [], "resource_affected": ["a"]}}
    assert leerie._tests_verdict_of(st, "T") is None
    assert leerie._tests_verdict_of(st, None) is None
    assert leerie._tests_verdict_of(st, "OTHER")["resource_affected"] == ["a"]
    st.data["test_id_diff"]["ids_unknown"] = True
    assert leerie._tests_verdict_of(st, "OTHER") is None


def test_a_result_naming_no_case_keeps_its_tail(leerie):
    """No report named a failing case: the tail is all there is."""
    for ids in (None, []):
        tests = _red([], summary="3 failed")
        if ids is None:
            del tests["failing_ids"]
        out = leerie._format_blt_results_section(
            {"tests": tests}, "full", {"tree_sha": "T", "new": []})
        assert "- tests: FAILED — `runner`\n    3 failed" in out
