"""A held-out set is valid or discarded only on what was observed of it
(DESIGN §8 *A set is valid or discarded only on what was observed of it*,
#1281): whatever else stops it leaves it unmeasured, its reason typed, and
the next resume measures it.

Real git and real pytest (the held-out sandbox through conftest's emulator);
only `claude_p` is stubbed, and the one thing each test breaks.
"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from tests import test_settled_bar as bar
from tests.test_acceptance_gate import (_IMPORT_DEFECT, CONTROL_TEST,
                                        DEFECT_TEST, EFFORTS, MODELS, _caps,
                                        _import_writer, _repo, _st,
                                        _writer_stub)

DEFECT, CONTROL = "acc/test_defect_sum.py", "acc/test_control_zero.py"
SET = {1: {DEFECT: ("defect", DEFECT_TEST, ["sums"]),
           CONTROL: ("control", CONTROL_TEST, ["zero"])}}


@pytest.fixture(autouse=True)
def _fresh_installs(leerie, monkeypatch):
    leerie._DEPS_INSTALLED.clear()
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield
    leerie._DEPS_INSTALLED.clear()


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, SET)
    return repo, head, st


def _phase(leerie, st):
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    st.data["acceptance"] = acc
    st.save()
    return acc


def _set(leerie, st, head):
    return asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))


def _template(repo: Path, cmd: str) -> None:
    (repo / ".leerie" / "config.toml").write_text(f"test_scoped = '{cmd}'\n")


def _alter_runs(leerie, monkeypatch, alter):
    """Every contained run really happens; `alter(out, kw)` then changes what
    came back of it."""
    real = leerie._run_contained

    async def run(argv, **kw):
        return alter(await real(argv, **kw), kw) or {}
    monkeypatch.setattr(leerie, "_run_contained", run)
    return real


def _lose_report(out, kw):
    kw["report_into"].clear()
    return out


def _unmeasured(s: dict, *words: str) -> None:
    assert s["valid"] is False
    assert "reason" not in s
    for w in words:
        assert w in s["infrastructure"]


# --- the issue's two readings ----------------------------------------------

def test_a_measurement_directory_removed_under_the_run_leaves_the_set_unmeasured(
        leerie, world, monkeypatch):
    """#1281's trace: the tree's measurement directory goes while its grants
    are made. The set is listed unmeasured with the error, never discarded,
    and a resume measures it valid."""
    _repo_, head, st = world
    real = leerie._heldout_grants

    def removed(st_, tree):
        shutil.rmtree(leerie._measure_dir(st_, tree))
        raise FileNotFoundError(2, "No such file or directory", "/tmp/l/x/run")
    monkeypatch.setattr(leerie, "_heldout_grants", removed)
    acc = _phase(leerie, st)
    assert (acc["sets"], acc["discarded"]) == ([], [])
    (u,) = acc["unmeasured"]
    assert u["index"] == 1
    assert u["error"].startswith("FileNotFoundError: ")
    assert "/tmp/l/x/run" in u["error"]

    monkeypatch.setattr(leerie, "_heldout_grants", real)
    (s,) = asyncio.run(leerie._acceptance_measure_unmeasured(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert s["valid"] is True
    assert [len(v) for v in s["base_failing_cases"].values()] == [1]
    assert "unmeasured" not in st.data["acceptance"]


def test_a_defect_file_whose_run_wrote_no_report_was_not_seen_failing(
        leerie, world, monkeypatch):
    """pytest runs and exits 1; its report does not come back. The set was
    kept valid with no case recorded, its scope unbounded."""
    _repo_, head, st = world
    _alter_runs(leerie, monkeypatch, _lose_report)
    s = _set(leerie, st, head)
    _unmeasured(s, DEFECT, "wrote none (exit 1)")


def test_a_control_whose_run_wrote_no_report_was_not_seen_passing(
        leerie, world, monkeypatch):
    _repo_, head, st = world
    _alter_runs(leerie, monkeypatch, lambda out, kw:
                _lose_report(out, kw) if out["rc"] == 0 else out)
    _unmeasured(_set(leerie, st, head), CONTROL, "wrote none (exit 0)")


# --- the rest of the class: anything that is not the set's own ---------------

def test_a_command_the_shell_cannot_run_leaves_the_set_unmeasured(
        leerie, world):
    repo, head, st = world
    _template(repo, "no-such-runner-xyz {test_files}")
    _unmeasured(_set(leerie, st, head), DEFECT, "could not be run (exit 127)")


def test_a_run_the_limits_killed_leaves_the_set_unmeasured(
        leerie, world, monkeypatch):
    _repo_, head, st = world
    _alter_runs(leerie, monkeypatch, lambda out, kw:
                {**out, "killed": True} if out["rc"] else out)
    _unmeasured(_set(leerie, st, head), DEFECT, "killed by the container")


def test_a_writer_that_never_returned_leaves_its_set_unmeasured(
        leerie, world, monkeypatch):
    _repo_, head, st = world

    async def died(**kw):
        raise leerie.WorkerError("no result event")
    monkeypatch.setattr(leerie, "claude_p", died)
    _unmeasured(_set(leerie, st, head), "WorkerError: no result event")


@pytest.mark.parametrize("nth", [1, 2])
def test_a_worktree_status_git_could_not_read_leaves_the_set_unmeasured(
        leerie, world, monkeypatch, nth):
    """Before the writer (the first read) and after it (the second)."""
    _repo_, head, st = world
    real, calls = leerie._untracked_listing, []

    def listing(tree, **kw):
        if (kw.get("which") == "all"
                and "acceptance-1" in str(tree)):
            calls.append(tree)
            if len(calls) == nth:
                return None
        return real(tree, **kw)
    monkeypatch.setattr(leerie, "_untracked_listing", listing)
    s = _set(leerie, st, head)
    assert len(calls) == nth
    _unmeasured(s, "worktree status")


def test_a_budget_exhaustion_is_still_no_result_of_a_set(
        leerie, world, monkeypatch):
    _repo_, head, st = world

    async def spent(**kw):
        raise leerie.WorkerBudgetExhausted("spent")
    monkeypatch.setattr(leerie, "claude_p", spent)
    with pytest.raises(leerie.WorkerBudgetExhausted):
        _set(leerie, st, head)


@pytest.mark.parametrize("how", ["raises", "timeout"])
def test_a_parse_check_leerie_could_not_make_is_not_an_unproven_declaration(
        leerie, world, monkeypatch, how):
    """Not honouring the declaration would discard the set for the load
    failure the writer had declared."""
    _repo_, head, st = world
    _import_writer(leerie, monkeypatch,
                   {"acc/test_defect_mul.py": (_IMPORT_DEFECT, "import")})
    real = leerie._run_contained

    async def run(argv, **kw):
        if "parse-probe" not in kw["label"]:
            return await real(argv, **kw)
        if how == "raises":
            raise OSError(28, "No space left on device")
        return {"rc": None, "tail": "", "timed_out": True}
    monkeypatch.setattr(leerie, "_run_contained", run)
    _unmeasured(_set(leerie, st, head),
                "No space left" if how == "raises" else
                f"{float(_caps(leerie, 1)['worker_timeout_sec'])}s")


# --- what stays a verdict on the set ----------------------------------------

def test_what_the_runner_says_of_the_file_still_discards_the_set(
        leerie, world, monkeypatch):
    _repo_, head, st = world
    _writer_stub(leerie, monkeypatch, {1: {
        DEFECT: ("defect", "import no_such_module\n", ["sums"]),
        CONTROL: ("control", CONTROL_TEST, ["zero"])}})
    s = _set(leerie, st, head)
    assert s["reason"] == f"could not run {DEFECT} on the validity base"
    assert "infrastructure" not in s


def test_a_path_the_tree_already_has_still_discards_the_set(
        leerie, world, monkeypatch):
    _repo_, head, st = world

    async def taken(argv, **kw):
        raise leerie.HeldOutPathTaken("taken")
    monkeypatch.setattr(leerie, "_run_contained", taken)
    s = _set(leerie, st, head)
    assert s["reason"] == f"could not run {DEFECT} on the validity base"
    assert "infrastructure" not in s


def test_a_runner_that_cannot_be_asked_is_judged_by_its_exit_code(
        leerie, world):
    """A plain shell command has no report leerie knows how to ask for."""
    repo, head, st = world
    _template(repo, "case {test_files} in *defect*) exit 1;; esac")
    s = _set(leerie, st, head)
    assert s["valid"] is True, s
    assert (s["defect_files"], s["control_files"]) == ([DEFECT], [CONTROL])
    assert s["base_failing_cases"] == {}


# --- judging a fix ------------------------------------------------------------

def _evaluate(leerie, st, repo, text, rel="test_eval.py"):
    (repo / rel).write_text(text)
    obs: dict = {}
    got = asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), rel, st.run_dir / "logs" / "e.log",
        "e", cases_out=obs))
    return got, obs


def test_a_clean_exit_passes_only_when_its_report_shows_a_case_that_ran(
        leerie, world, monkeypatch):
    repo, _head, st = world
    ok = "def test_a():\n    pass\n"
    got, obs = _evaluate(leerie, st, repo, ok)
    assert got is True and len(obs["passing_cases"]) == 1
    got, _ = _evaluate(leerie, st, repo, "import pytest\n\n"
                       "@pytest.mark.skip\ndef test_a():\n    pass\n")
    assert got is None
    _alter_runs(leerie, monkeypatch, _lose_report)
    assert _evaluate(leerie, st, repo, ok)[0] is None
    # A red exit stays evidence against the fix: the file ran on the base.
    assert _evaluate(leerie, st, repo,
                     "def test_a():\n    assert 0\n")[0] is False


def test_a_set_whose_cases_all_skip_on_the_fix_is_unmeasured_not_passed(
        leerie, world):
    """Through the gate's own evaluation: the fix makes every case skip."""
    repo, head, st = world
    (s,) = _phase(leerie, st)["sets"]
    for rel in (DEFECT, CONTROL):
        p = Path(s["dir"]) / rel
        p.write_text("import pytest\npytestmark = pytest.mark.skip\n"
                     + p.read_text())
    (res,) = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(leerie._run_repo(st)), [s], "t", rev=head))
    assert (res["passed"], res["unmeasured"]) == (False, True)
    assert res["unmeasured_files"] == {DEFECT: "no_runner_verdict",
                                       CONTROL: "no_runner_verdict"}


# --- discovery ----------------------------------------------------------------

def _discover(leerie, st, repo, monkeypatch, verdicts, files=("a.py",)):
    left = list(verdicts)

    async def run(*a, **kw):
        return left.pop(0)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    caps = {**_caps(leerie, 1), "acceptance_intermittent_repeats": 3}
    return asyncio.run(leerie._acceptance_discover(
        st, caps, repo, list(files), st.run_dir / "logs" / "d.log", "d", (),
        lambda rel, obs: True, index=1))


@pytest.mark.parametrize("verdicts,ran,incomplete,reason,found", [
    ([True, True, True], 3, False, "", []),
    ([True, None, True], 2, True, "no_runner_verdict", []),
    ([None, None, None], 0, True, "no_runner_verdict", []),
    # A later rerun still settles the file: nothing is owed.
    ([None, False], 2, False, "", ["a.py"]),
])
def test_a_rerun_with_no_verdict_is_not_a_discovery_round(
        leerie, world, monkeypatch, verdicts, ran, incomplete, reason, found):
    repo, _head, st = world
    d = _discover(leerie, st, repo, monkeypatch, verdicts)
    assert (d["repeats_run"], d["incomplete"], d["reason"], d["found"]) == (
        ran, incomplete, reason, found)
    assert leerie._acceptance_discovery_stopped_short(d) is incomplete


def test_a_lost_rerun_of_a_file_found_since_takes_nothing_from_the_others(
        leerie, world, monkeypatch):
    """`a` gives no verdict, then is found; `b` reran clean every round."""
    repo, _head, st = world
    d = _discover(leerie, st, repo, monkeypatch,
                  [None, True, False, True, True], ("a.py", "b.py"))
    assert (d["found"], d["repeats_run"], d["incomplete"], d["reason"]) == (
        ["a.py"], 3, False, "")


# --- the settled bar ------------------------------------------------------------

@pytest.mark.parametrize("rc", [0, 1, 4])
def test_a_bar_whose_runs_wrote_no_report_neither_holds_nor_drops_a_case(
        leerie, tmp_path, monkeypatch, rc):
    """On a tree carrying the fix. With pytest's exit 4 every case was
    dropped for good and the empty bar then held, which ends a run as no
    work; with exit 1 it read as a regression."""
    *_rest, st = bar._next_run_on(leerie, tmp_path, monkeypatch)
    monkeypatch.setattr(leerie, "claude_p", bar._fresh())
    before = json.dumps(bar._bar(leerie, st)["entries"])
    _alter_runs(leerie, monkeypatch, lambda out, kw:
                {**_lose_report(out, kw), "rc": rc})
    rec = asyncio.run(leerie._settled_bar_own_start_once(
        st.data["task"], st, _caps(leerie, 1)))["bar"]
    assert rec["status"] == "unmeasured"
    assert (rec["passed"], rec["failed"], rec["dropped"]) == (0, 0, [])
    assert rec["unmeasured"] == ["run-done/set-1/acc/test_bar.py",
                                 "run-done/set-1/acc/test_bar_control.py"]
    assert json.dumps(bar._bar(leerie, st)["entries"]) == before
