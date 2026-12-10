"""#510: a failure reaches a repair worker only once it is shown to be the
run's. When the task forbids the test command, the final tree is measured
with its scoped replacement, and the base is measured with that same scoped
command over the files the final failures are in (DESIGN §9 *The base is
measured with the scoped command too*). Before, the diff's base list for a
scoped result was empty: every failure the base shared was a candidate, the
conformer's BASELINE called the test axis unmeasured, and B* paid a
base/final pair per shared ID.

Real git repository, real pytest, real `_measure_axes`, B* and
`_run_final_conformance`; only the conformer worker (`claude_p`) is stubbed,
and the confinement shim is swapped for the bare argv (the command measured
is the real runner either way)."""
from __future__ import annotations

import asyncio
import os
import sys
import types

import pytest

from tests.conftest import relocate_into_run_repo
from tests.conftest import per_repo
from tests.conftest import run_git_out as _git

# The measurement sandbox re-roots HOME, hiding a user-site pytest: name its
# directory explicitly.
RUN = (f"env PYTHONPATH={os.path.dirname(os.path.dirname(pytest.__file__))} "
       f"{sys.executable} -m pytest -q -p no:cacheprovider")
# The command the task forbids; the scoped runner replaces it.
CMD = f"{RUN} tests"

SHARED_SRC = ("import sys, os\n"
              "sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n"
              "import mod\n\n"
              "def test_shared():\n    assert False\n\n"
              "def test_ok():\n    assert mod.X\n")
BREAK_SRC = ("def test_break():\n"
             "    assert open('cfg.txt').read() == 'ok'\n")
NEW_SRC = "def test_new():\n    assert False\n"
SHARED = "tests/test_a.py :: tests.test_a.test_shared"
BREAK = "tests/test_b.py :: tests.test_b.test_break"
NEW = "tests/test_new.py :: tests.test_new.test_new"


@pytest.fixture(autouse=True)
def _bare_runner(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_confined_argv",
                        lambda g, cmd, **k: list(cmd))
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    leerie._SCOPED_BASE_MISSES.clear()


def _write(root, files):
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


OTHER_SRC = ("import os, sys\n"
             "sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n"
             "import other\n\n\ndef test_other():\n"
             "    assert other.Y == 1\n")


def _world(leerie, tmp_path, monkeypatch, change, *, scoped_tpl=True):
    """A base whose `test_shared` already fails, and a run branch carrying
    `change`. The task forbids the test command."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    cfg = f'test = "{CMD}"\n'
    if scoped_tpl:
        cfg += f'test_files_scoped = "{RUN} {{test_files}}"\n'
    _write(repo, {".gitignore": ".leerie/\n__pycache__/\n",
                  ".leerie/config.toml": cfg, "mod.py": "X = 1\n",
                  "cfg.txt": "ok", "tests/test_a.py": SHARED_SRC,
                  "tests/test_b.py": BREAK_SRC,
                  # Coupled to no change here: the replacement is never the
                  # whole suite, which a forbid refuses (#591).
                  "other.py": "Y = 1\n",
                  "tests/test_other.py": OTHER_SRC})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    run_id = "fix-001-abcdef"
    _git(repo, "checkout", "-qb", f"leerie/runs/{run_id}")
    _write(repo, change)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feature")
    _git(repo, "checkout", "-q", "main")
    root = tmp_path / "state"
    run_dir = root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    staging = leerie._staging_path(run_dir)
    _git(repo, "worktree", "add", "-q", str(staging), f"leerie/runs/{run_id}")
    st = leerie.State(root, run_id)
    st.data = {"task": "x", **per_repo(working_branch="main"),
               "conformance": {"_baseline": {"sha": base}},
               "baseline_failing_ids": None,
               "subtask_status": {"a": "done"},
               "process_constraints": {"forbidden_commands": [CMD]}}
    st.repo_root = repo
    st.save()
    relocate_into_run_repo(leerie, st)
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": CMD})
    caps = {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0}
    return {"st": st, "staging": staging, "run_dir": run_dir, "caps": caps,
            "base": base}


def _final(leerie, w, files):
    """The final tree's scoped measurement, as `_measure_axes` records it."""
    st = w["st"]
    cmd = leerie._acceptance_cmd(st, files, str(w["staging"]))
    post = {"tests": {"ran": True, "measured": True, "passed": False,
                      "command": cmd, "summary": "",
                      "scoped_replacement": {"replaces": CMD,
                                             "forbidden": CMD,
                                             "files": list(files)}}}
    assert asyncio.run(leerie._attach_failing_ids(
        post["tests"], str(w["staging"]), cmd, st, w["caps"],
        log_path=w["run_dir"] / "logs" / "t.log", label="t",
        timeout=600))
    return post


def _spies(leerie, monkeypatch):
    """B*'s base reruns, and the scoped base measurements, by label."""
    seen = {"bstar_base": [], "scoped_base": []}
    real_capture = leerie._capture_failing_test_ids
    real_measure = leerie._measure_axes

    async def capture(tree, cmd, st, caps, *, label, **k):
        if "-base" in label:
            seen["bstar_base"].append(label)
        return await real_capture(tree, cmd, st, caps, label=label, **k)

    async def measure(tree, axes, st, caps, **k):
        if str(k.get("label_prefix", "")).endswith("-scoped-base"):
            seen["scoped_base"].append(axes["tests"])
        return await real_measure(tree, axes, st, caps, **k)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    return seen


def _confirm(leerie, w, post, label="final-r0"):
    return asyncio.run(leerie._confirm_final_test_failures(
        w["st"], w["caps"], str(w["staging"]), post,
        log_path=w["run_dir"] / "logs" / "t.log", label=label))


def test_a_failure_the_base_shares_is_no_candidate(leerie, tmp_path,
                                                   monkeypatch):
    """The base fails `test_shared`; the run breaks `test_break` through a
    data file and adds a failing `test_new.py`. Only the run's two are
    candidates: the base's own failure is not B*'s to decide."""
    w = _world(leerie, tmp_path, monkeypatch,
               {"cfg.txt": "bad", "tests/test_new.py": NEW_SRC})
    files = ["tests/test_a.py", "tests/test_b.py", "tests/test_new.py"]
    post = _final(leerie, w, files)
    assert sorted(post["tests"]["failing_ids"]) == sorted(
        [SHARED, BREAK, NEW])
    v = _confirm(leerie, w, post)
    assert v["final_candidates"] == sorted([BREAK, NEW])
    assert sorted(v["candidates"]) == sorted([BREAK, NEW])
    assert not v.get("pre_existing")
    assert "no_base_side" not in v
    rec = w["st"].data["scoped_base"]
    assert rec["sha"] == w["base"]
    assert rec["files"] == {
        "tests/test_a.py": {"measured": True},
        "tests/test_b.py": {"measured": True},
        "tests/test_new.py": {"measured": False, "absent": True}}
    assert rec["failing_ids"] == [SHARED]


def test_shared_failures_cost_no_bstar_rerun_and_the_base_runs_once(
        leerie, tmp_path, monkeypatch):
    """#510's shape: every final failure is the base's own. None is a
    candidate, so B* reruns nothing on the base. A later diff measures only
    a file the base has not been measured on."""
    w = _world(leerie, tmp_path, monkeypatch, {"mod.py": "X = 2\n"})
    seen = _spies(leerie, monkeypatch)
    post = _final(leerie, w, ["tests/test_a.py"])
    assert post["tests"]["failing_ids"] == [SHARED]
    v = _confirm(leerie, w, post)
    assert v["final_candidates"] == [] and v["new"] == []
    assert seen["bstar_base"] == []
    assert len(seen["scoped_base"]) == 1
    assert "tests/test_a.py" in seen["scoped_base"][0]
    # The same base file again: kept, not measured again. A new failing file
    # is measured on its own.
    post2 = _final(leerie, w, ["tests/test_a.py"])
    post2["tests"]["failing_ids"] = [SHARED, BREAK]
    post2["tests"]["failing_id_files"] = {SHARED: "tests/test_a.py",
                                          BREAK: "tests/test_b.py"}
    _confirm(leerie, w, post2, label="final-r1")
    assert len(seen["scoped_base"]) == 2
    assert "tests/test_b.py" in seen["scoped_base"][1]
    assert "tests/test_a.py" not in seen["scoped_base"][1]


def test_the_prompt_reads_the_base_side_it_was_measured_with(leerie, tmp_path,
                                                             monkeypatch):
    """The conformer's BASELINE is built from the same baseline the round
    checks read: red on tests when the base shares a failure, green when it
    fails none of the failing files' tests."""
    w = _world(leerie, tmp_path, monkeypatch,
               {"mod.py": "X = 2\n", "cfg.txt": "bad"})
    st = w["st"]
    shared = _final(leerie, w, ["tests/test_a.py"])
    _confirm(leerie, w, shared)

    def baseline_text(pre):
        up = leerie._final_conformer_prompt(
            st, w["run_dir"], "main", "", pre, None, None, None, None)
        (sec,) = [s for s in up if s.startswith("\nBASELINE:")]
        return sec
    red = baseline_text(shared)
    assert "already RED on the following axis/axes: tests" in red
    assert ("tests (pre-existing): 1 failing test(s) on the base, measured "
            "with the scoped replacement over 1 of the 1 file(s) failing "
            "here") in red
    assert "task forbids" not in red
    assert leerie._baseline_red_axes(
        leerie._baseline_for(st, shared["tests"])) == {"tests"}
    # The run's own break, in a file whose tests the base passes.
    broke = _final(leerie, w, ["tests/test_b.py"])
    assert broke["tests"]["failing_ids"] == [BREAK]
    v = _confirm(leerie, w, broke, label="final-r1")
    assert v["final_candidates"] == [BREAK] and v["new"] == [BREAK]
    green = baseline_text(broke)
    assert "was GREEN on every axis that could be measured" in green
    assert "RED" not in green


def test_a_base_with_no_verdict_is_never_pre_existing(leerie, tmp_path,
                                                      monkeypatch):
    """The base's scoped measurement times out: the failure has no base
    side. B*'s budget cannot settle it, so the tree that ships is not
    measured for it — never called the base's own."""
    w = _world(leerie, tmp_path, monkeypatch, {"mod.py": "X = 2\n"})
    real_measure = leerie._measure_axes
    budget = {"sec": 0.001}
    base_runs: list[float] = []

    async def measure(tree, axes, st, caps, **k):
        if str(k.get("label_prefix", "")).endswith("-scoped-base"):
            caps = {**caps, "measurement_budget_floor_sec": budget["sec"],
                    "measurement_budget_max_sec": budget["sec"]}
            base_runs.append(budget["sec"])
        return await real_measure(tree, axes, st, caps, **k)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    post = _final(leerie, w, ["tests/test_a.py"])
    w["caps"]["confirm_budget_sec"] = 0.001
    v = _confirm(leerie, w, post)
    # A timeout is no fact about the file: kept for this process only.
    assert "tests/test_a.py" not in w["st"].data["scoped_base"]["files"]
    miss = leerie._SCOPED_BASE_MISSES[(w["base"], "tests/test_a.py")]
    assert "timed out" in miss
    assert base_runs == [0.001]
    assert v["final_candidates"] == [SHARED]
    assert v["no_base_side"] == [SHARED]
    assert SHARED not in (v.get("pre_existing") or [])
    assert v["budget_sec"] == 0.001
    st = w["st"]
    monkeypatch.setattr(leerie, "_shipping_tree",
                        lambda st_: v["tree_sha"])
    (line,) = [ln for ln in leerie._unmeasured_on_shipping_tree(st)
               if "not settled against the base" in ln]
    # The budget cut it: that is why it is unsettled, base side or not.
    assert line == (
        "1 test(s) failing on the tree that ships were not settled against "
        "the base within the B* budget, so whether the run made them fail is "
        "unknown (1 cut short by the budget; B* budget 0s)")
    # The same process does not measure it again.
    _confirm(leerie, w, post, label="final-r1")
    assert base_runs == [0.001]


def test_a_timed_out_base_is_measured_again_under_a_larger_budget(
        leerie, tmp_path, monkeypatch):
    """A resume (a new process) with a larger budget measures the base
    again, and the failure the base shares is then no candidate."""
    w = _world(leerie, tmp_path, monkeypatch, {"mod.py": "X = 2\n"})
    real_measure = leerie._measure_axes
    budget = {"sec": 0.001}
    base_runs: list[float] = []

    async def measure(tree, axes, st, caps, **k):
        if str(k.get("label_prefix", "")).endswith("-scoped-base"):
            caps = {**caps, "measurement_budget_floor_sec": budget["sec"],
                    "measurement_budget_max_sec": budget["sec"]}
            base_runs.append(budget["sec"])
        return await real_measure(tree, axes, st, caps, **k)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    post = _final(leerie, w, ["tests/test_a.py"])
    v = _confirm(leerie, w, post)
    assert v["no_base_side"] == [SHARED]
    leerie._SCOPED_BASE_MISSES.clear()
    budget["sec"] = 600.0
    v = _confirm(leerie, w, post, label="final-r1")
    assert base_runs == [0.001, 600.0]
    assert v["final_candidates"] == [] and "no_base_side" not in v
    assert w["st"].data["scoped_base"]["files"]["tests/test_a.py"] == {
        "measured": True}


def test_reruns_that_disagreed_with_no_base_side_are_unmeasured(
        leerie, monkeypatch):
    """With a base side, reruns that finished and disagreed are the flake
    verdict; for a failure in `no_base_side` they are all the evidence there
    is, so the tree that ships is not measured for it."""
    diff = {"tree_sha": "t", "resource_affected": ["a :: x", "b :: y"],
            "no_base_side": ["a :: x"], "budget_sec": 60.0,
            "pairs_run": 2, "pairs_required": 2}
    st = types.SimpleNamespace(data={"test_id_diff": diff},
                               repo_root=None)
    monkeypatch.setattr(leerie, "_shipping_tree", lambda st_: "t")
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {"test": "x"})
    lines = leerie._unmeasured_on_shipping_tree(st)
    (line,) = [ln for ln in lines if "not settled" in ln]
    assert line == (
        "1 test(s) failing on the tree that ships were not settled against "
        "the base, whose own failing tests were unknown, so whether the run "
        "made them fail is unknown (1 whose reruns disagreed; B* budget 60s)")


def test_a_final_pass_whose_failures_the_base_shares_spends_one_round(
        leerie, tmp_path, monkeypatch):
    """The real final loop: every failure is the base's own. The first round
    runs (the green control) and is told the base is red on tests; B* never
    reruns the base, and no second round starts."""
    w = _world(leerie, tmp_path, monkeypatch, {"mod.py": "X = 2\n"})
    seen = _spies(leerie, monkeypatch)
    monkeypatch.setattr(leerie, "_validate_conformance_result",
                        lambda r, wt, *, deleted: None)
    monkeypatch.setattr(leerie, "check_production_evidence", lambda r: [])
    prompts: list[str] = []

    async def conformer(*a, **k):
        prompts.append(k["user_prompt"])
        return {}
    monkeypatch.setattr(leerie, "claude_p", conformer)
    asyncio.run(leerie._run_final_conformance(
        w["run_dir"], w["st"], w["caps"], {"conformer": "sonnet"},
        {"conformer": "low"}))
    assert len(prompts) == 1
    assert "already RED on the following axis/axes: tests" in prompts[0]
    assert "tests (pre-existing): 1 failing test(s) on the base" in prompts[0]
    assert seen["bstar_base"] == []
    diff = w["st"].data["test_id_diff"]
    assert diff["final_candidates"] == [] and diff["new"] == []
    assert w["st"].data["final_failing_ids"] == [SHARED]
