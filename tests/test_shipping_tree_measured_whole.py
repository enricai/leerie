"""The tree that ships is measured whole once, whatever earlier rounds
carried (DESIGN §8 *The tree that ships is measured whole once*; #1315).

Real git, the real measurement and diff, and a real confined pytest (`Run` of
`tests/test_one_measurement_per_change.py`). What a carried result gets wrong
is shown on a real runner: pytest also runs the doctests of a product file, a
test no import reaches and no list of test files names."""
from __future__ import annotations

import asyncio

import pytest

import tests.test_one_measurement_per_change as one
from tests.conftest import run_git_cwd_first_stdout
from tests.test_bring_back_after_rewind import _STUBBED_STEPS
from tests.test_one_measurement_per_change import CMD, Run
from tests.test_settled_bring_back import _Args

DOCTEST = "python3 -m pytest -q -p no:cacheprovider --doctest-modules"
ALL = {"tests/test_hub_a.py", "tests/test_hub_b.py", "tests/test_leaf.py"}


# `leaf.py` with no test of its own: the runner reports no result for it.
NO_DOCTEST = "L = 1\n\n\ndef f():\n    return 1\n"


def _with_doctest(returns: int) -> str:
    """A module whose own doctest passes only when it returns 1."""
    return ('L = 1\n\n\ndef f():\n    """\n    >>> f()\n    1\n    """\n'
            f"    return {returns}\n")


@pytest.fixture
def run(leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": CMD})
    return Run(leerie, tmp_path, monkeypatch)


@pytest.fixture
def doctests(leerie, tmp_path, monkeypatch):
    """The same repository, its test command running doctests too."""
    cmd = f"{DOCTEST} ."
    monkeypatch.setattr(one, "CMD", cmd)
    monkeypatch.setattr(one, "SCOPED", DOCTEST + " {test_files}")
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": cmd})
    return Run(leerie, tmp_path, monkeypatch)


def _refresh(run: Run, *, whole: bool) -> dict:
    asyncio.run(run.leerie._refresh_shipping_test_id_diff(
        run.run_dir, run.st, run.caps, label="t", whole=whole))
    return run.st.data["test_id_diff"]


def _tree(run: Run) -> str:
    return run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD^{tree}")


def _carry_everything(run: Run) -> None:
    """The tree that ships differs from the measured one by a document no
    test opens: every result is carried, and the diff says nothing new."""
    run.commit(notes_DOT_md="a\n")
    run.measure()
    run.commit(notes_DOT_md="b\n")
    run.runs.clear()
    diff = _refresh(run, whole=False)
    assert run.runs == []
    assert (diff["tree_sha"], diff["new"]) == (_tree(run), [])


def _no_verdict(run: Run, monkeypatch) -> None:
    """Every run from here on times out."""
    async def timed_out(axis, cmd, tree, **kw):
        return {"ran": True, "measured": False, "passed": None,
                "command": cmd, "unmeasured_reason": "timed_out",
                "summary": "timed out", "duration_sec": 5}
    monkeypatch.setattr(run.leerie, "_measure_blt", timed_out)


def _new_files(diff: dict) -> list[str]:
    return sorted(diff["new_files"].values())


def test_a_fully_carried_tree_gets_one_whole_run(run):
    _carry_everything(run)
    diff = _refresh(run, whole=True)
    assert [run.ran_whole(c) for c in run.runs] == [True], run.runs
    assert (diff["tree_sha"], diff["new"]) == (_tree(run), [])
    # The whole run is now the tree's result, for every reader of it.
    assert "carried" not in run.measure()
    assert _refresh(run, whole=True) == diff
    assert len(run.runs) == 1


def test_a_tree_already_measured_whole_is_not_run_again(run):
    run.measure()
    assert run.ran_whole()
    run.runs.clear()
    assert _refresh(run, whole=True)["new"] == []
    assert run.runs == []


def test_a_test_added_to_an_unreported_file_does_not_ship_unseen(doctests):
    """The change adds a failing test to a product file no run has reported:
    nothing knows it is a test case, so only what imports the file is run
    again and the outcome rests on carried results."""
    run = doctests
    run.commit(leaf_DOT_py=NO_DOCTEST)
    assert run.measure()["passed"] is True
    run.commit(leaf_DOT_py=_with_doctest(2))
    assert _refresh(run, whole=False)["new"] == []
    assert run.leerie._test_outcome_verdict(
        run.st, _tree(run))["verdict"] == "met"
    diff = _refresh(run, whole=True)
    assert _new_files(diff) == ["leaf.py"]
    assert run.leerie._test_outcome_verdict(
        run.st, _tree(run))["verdict"] == "unmet"


def test_a_reported_files_own_broken_test_is_found_before_the_whole_ask(
        doctests):
    """Once the runner has reported a product file, a change breaking its own
    test reaches it (#1322): the narrowed run finds it, running the whole
    command, and the whole ask after it runs nothing and says the same."""
    run = doctests
    run.commit(leaf_DOT_py=_with_doctest(1))
    assert run.measure()["passed"] is True
    run.commit(leaf_DOT_py=_with_doctest(2))
    run.runs.clear()
    found = _refresh(run, whole=False)
    assert found["new"] == ["leaf.py :: leaf.leaf.f"]
    assert found["tree_sha"] == _tree(run)
    assert run.ran_whole(run.runs[0]), run.runs
    run.runs.clear()
    assert _refresh(run, whole=True) == found
    assert run.runs == []


def test_every_listed_file_run_on_the_tree_is_not_the_whole_command(doctests):
    """Near stage and closure together ran every listed file on this very
    tree; a new module's failing test is in no list, so it never ran."""
    run = doctests
    run.commit(other_DOT_py="import hub\nO = 1\n")
    run.measure()
    pre = run_git_cwd_first_stdout(run.staging, "rev-parse", "HEAD")
    run.commit(hub_DOT_py="H = 2\n", leaf_DOT_py="import newmod\nL = 1\n",
               newmod_DOT_py=_with_doctest(2))
    asyncio.run(run.leerie._measure_axes(
        str(run.staging), {"tests": one.CMD}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="n", log_prefix="n", failing_ids_axes={"tests"},
        carry=True, near_of=pre))
    parts = run.measure()
    assert set(parts["carried"]["from_trees"]) == {_tree(run)}
    assert _refresh(run, whole=False)["new"] == []
    assert _new_files(_refresh(run, whole=True)) == ["newmod.py"]


def test_a_whole_run_with_no_verdict_leaves_the_tree_unmeasured(
        run, monkeypatch):
    """The carried diff is no substitute for the run that gave nothing."""
    L = run.leerie
    _carry_everything(run)
    _no_verdict(run, monkeypatch)
    diff = _refresh(run, whole=True)
    assert diff["tree_sha"] is None
    assert diff["stale_for_tree"] == _tree(run)
    assert L._test_outcome_verdict(run.st, _tree(run))["verdict"] == "unknown"
    why = L._repo_tests_ci_unmeasured(run.st, L._repo_record(run.st.data))
    assert len(why) == 1 and "timed out" in why[0], why
    assert L._decide_outcome(run.st, any_commits=True) == "unconverged"


def test_a_failure_confirmed_on_the_tree_stands_without_the_whole_run(
        doctests, monkeypatch):
    """Found by a narrowed run on this tree: a later run that says nothing
    does not take it back."""
    run = doctests
    run.measure()
    run.commit(leaf_DOT_py="L = 2\n")
    found = _refresh(run, whole=False)
    assert _new_files(found) == ["tests/test_leaf.py"]
    _no_verdict(run, monkeypatch)
    assert _refresh(run, whole=True) == found
    assert found["tree_sha"] == _tree(run)
    gap, = [e["detail"] for e in run.st.data["needs_human_verification"]
            if e.get("source") == run.leerie.FINAL_DIFF_GAP_SOURCE]
    assert ("whether the run made another existing test fail than the ones "
            "confirmed there is unknown") in gap


def test_a_forbidden_command_runs_its_whole_replacement(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": CMD})
    run = Run(leerie, tmp_path, monkeypatch, forbidden=[CMD])
    run.commit(leaf_DOT_py="L = 1\n# a\n", hub_DOT_py="H = 2\n")
    _carry_everything(run)
    _refresh(run, whole=True)
    assert len(run.runs) == 1 and not run.ran_whole()
    assert run.ran_files() == ALL


def test_the_run_takes_it_after_the_redrive_and_before_the_outcome(
        doctests, monkeypatch):
    """The real `_run_phases`: the re-drive's last commit adds a failing test
    its own measurement cannot reach, and the outcome is decided on the whole
    run."""
    run, L, st = doctests, doctests.leerie, doctests.st
    run.commit(leaf_DOT_py=NO_DOCTEST)
    run.measure()
    seen: dict = {}

    def step(name):
        async def f(*a, **k):
            if name == "_run_delivery_redrive":
                run.commit(leaf_DOT_py=_with_doctest(2))
                await L._redrive_refresh_test_id_diff(
                    run.run_dir, st, run.caps, run.staging)
                seen["redrive"] = list(st.data["test_id_diff"]["new"])
                run.runs.clear()
            if name == "phase_finalize":
                seen["outcome"] = L._decide_outcome(st, any_commits=True)
                seen["diff"] = st.data["test_id_diff"]
            return [] if name == "_run_delivery_prejudge" else None
        return f
    for name in {*_STUBBED_STEPS, "_run_delivery_redrive",
                 "_resolve_in_flight_redrive"} - {
                     "_refresh_shipping_test_id_diff"}:
        monkeypatch.setattr(L, name, step(name))
    for name in ("_enforce_and_record_cgroup_containment",
                 "_stop_for_intent_questions", "_warn_site_token_leaks"):
        monkeypatch.setattr(L, name, lambda *a, **k: None)
    monkeypatch.setattr(L, "_delivery_recheck_due", lambda *a: False)
    st.data.update({"waves": [["s1"]], "completed_waves": 1,
                    "current_phase": "phase 5: conformance",
                    "worker_count": 1})
    st.save()
    asyncio.run(L._run_phases(_Args(), run.caps, st.run_dir, st, "codebase",
                              "normal", {}, {}))
    assert seen["redrive"] == []
    assert seen["outcome"] == "unconverged"
    assert _new_files(seen["diff"]) == ["leaf.py"]
    assert run.ran_whole(run.runs[0]), run.runs
