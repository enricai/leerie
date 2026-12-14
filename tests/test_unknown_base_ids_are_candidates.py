"""With the base tree's failing test IDs unknown, every failing test on the
tree that ships is a candidate B*'s base reruns decide, and one they do not
settle leaves that tree unmeasured, so the run is never `done` on it (DESIGN
§9 *A diff with no base side*, #518). Each base axis with no verdict is
reported by its own typed reason (DESIGN §9 *Base-tree health baseline*).

Real git repository and real pytest (the `e3_repo` style of
tests/test_bstar_confirm.py), driven through `_confirm_final_test_failures`
-> `_unmeasured_on_shipping_tree` -> `_decide_outcome`; no worker runs on
this path. The confinement shim is swapped for the bare argv: the measured
command is the real runner either way. The repository harness is the judged
attempt's (refs/runs/lfix-518)."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git

# The measurement sandbox re-roots HOME, hiding a user-site pytest: name its
# directory explicitly.
CMD = (f"env PYTHONPATH={os.path.dirname(os.path.dirname(pytest.__file__))} "
       f"{sys.executable} -m pytest -q -p no:cacheprovider tests")

_PY = sys.executable


def _caps(leerie, **over):
    return {**leerie.DEFAULT_CAPS, **over}


def _make_repo(leerie, tmp_path, base_files, final_files):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(".leerie/\n__pycache__/\n")

    def write(root, files):
        for rel, body in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
    write(repo, base_files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    run_id = "fix-001-abcdef"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    (leerie._run_worktrees(run_dir)).mkdir(parents=True)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "x", "working_branch": "main", "base_sha": base,
               "subtask_status": {"feat-001": "done"},
               "conformance": {"_baseline": {"sha": base}}}
    st.repo_root = repo
    st.save()
    leerie._ensure_run_repo(st)
    staging = leerie._staging_path(run_dir)
    _git(st.run_repo, "worktree", "add", "-q", "-b", f"leerie/runs/{run_id}",
         str(staging), base)
    write(staging, final_files)
    _git(staging, "add", "-A")
    _git(staging, "commit", "-q", "-m", "final")
    return st, staging


@pytest.fixture(autouse=True)
def _bare_runner(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_confined_argv", lambda g, cmd, **k: list(cmd))
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)


def _measure(leerie, st, staging):
    """The final measurement as `_measure_axes` records it, IDs attached."""
    post = {"tests": {"ran": True, "measured": True, "passed": False,
                      "command": CMD, "summary": ""}}
    assert asyncio.run(leerie._attach_failing_ids(
        post["tests"], str(staging), CMD, st, _caps(leerie),
        log_path=st.run_dir / "logs" / "t.log", label="t", timeout=600))
    return post


def _confirm(leerie, st, staging, post):
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    return asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))


# (a) a data file nothing imports, (b) a transitive import, (c) a process the
# test spawns: the run's change reaches the test by a path no import-coupling
# of the test file names, and the base IDs are unknown.
_REGRESSIONS = {
    "data_file": (
        {"tests/test_r.py": "def test_reads():\n"
                            "    assert open('data.txt').read() == 'ok'\n",
         "data.txt": "ok"},
        {"data.txt": "bad"}),
    "transitive_import": (
        {"tests/test_r.py": "import sys, os\n"
                            "sys.path.insert(0, os.getcwd())\n"
                            "from pkg import a\n\n"
                            "def test_reads():\n    assert a.V == 1\n",
         "pkg/__init__.py": "", "pkg/a.py": "from pkg import b\nV = b.V\n",
         "pkg/b.py": "V = 1\n"},
        {"pkg/b.py": "V = 2\n"}),
    "subprocess": (
        {"tests/test_r.py": "import subprocess, sys\n\n"
                            "def test_runs():\n"
                            "    r = subprocess.run([sys.executable, 'tool.py'])\n"
                            "    assert r.returncode == 0\n",
         "tool.py": "raise SystemExit(0)\n"},
        {"tool.py": "raise SystemExit(1)\n"}),
}




def _outcome(leerie, st):
    st.data["outcome_reasons"] = []
    return leerie._decide_outcome(st, any_commits=True)


@pytest.mark.parametrize("kind", sorted(_REGRESSIONS))
def test_a_break_by_no_import_is_new_with_the_base_ids_unknown(
        leerie, tmp_path, kind):
    """Bar 1: a data file, a transitive import, a spawned process. Each was
    `done` before: no final failure was a candidate."""
    base_files, final_files = _REGRESSIONS[kind]
    st, staging = _make_repo(leerie, tmp_path, base_files, final_files)
    st.data["baseline_failing_ids"] = None
    post = _measure(leerie, st, staging)
    (fid,) = post["tests"]["failing_ids"]
    v = _confirm(leerie, st, staging, post)
    assert v["final_candidates"] == [fid] and v["new"] == [fid]
    # No scoped runner renders this repository's test files, so the base
    # measurement gives the file no verdict: the failure has no base side
    # and B*'s reruns decide it (#1168).
    assert v["no_base_side"] == [fid] and "ids_unknown" not in v
    assert st.data["base_files"]["files"] == {
        "tests/test_r.py": {"measured": False, "reason": "no scoped runner"}}
    assert _outcome(leerie, st) == "unconverged"
    assert any("newly failing" in r for r in st.data["outcome_reasons"])


_FIVE = "".join(f"def test_p{i}():\n    assert False\n\n" for i in range(5))


def _five(leerie, tmp_path, base_ids):
    tmp_path.mkdir()
    st, staging = _make_repo(
        leerie, tmp_path,
        {"tests/test_p.py": _FIVE, "note.txt": "a"}, {"note.txt": "b"})
    post = _measure(leerie, st, staging)
    ids = sorted(post["tests"]["failing_ids"])
    st.data["baseline_failing_ids"] = ids if base_ids else None
    v = _confirm(leerie, st, staging, post)
    return st, ids, v


def test_five_failures_the_base_shares_end_as_the_known_base_does(
        leerie, tmp_path):
    """Bar 2: the base reruns call all five pre-existing, and the outcome
    and its reasons are the control's, whose base IDs were known."""
    st, ids, v = _five(leerie, tmp_path / "unknown", base_ids=False)
    assert len(ids) == 5 and v["new"] == []
    assert sorted(v["pre_existing"]) == ids
    assert not v.get("no_verdict") and not v.get("budget_short_unsettled")
    assert leerie._unmeasured_on_shipping_tree(st) == []
    ctl, cids, cv = _five(leerie, tmp_path / "known", base_ids=True)
    assert cv["candidates"] == [] and cids == ids
    assert _outcome(leerie, st) == _outcome(leerie, ctl) == "done"
    assert st.data["outcome_reasons"] == ctl.data["outcome_reasons"]


def test_a_failure_the_budget_leaves_unsettled_is_never_done(
        leerie, tmp_path, monkeypatch):
    """Bar 3: within the B* budget; what it cannot settle is unmeasured on
    the tree that ships, with its count, why and the budget."""
    st, staging = _make_repo(
        leerie, tmp_path,
        {"tests/test_a.py": "def test_a():\n    assert False\n",
         "tests/test_b.py": "def test_b():\n    assert False\n",
         "note.txt": "a"}, {"note.txt": "b"})
    st.data["baseline_failing_ids"] = None
    post = _measure(leerie, st, staging)
    assert len(post["tests"]["failing_ids"]) == 2
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_budget_sec=1.0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    unsettled = v.get("budget_short_unsettled") or []
    assert unsettled and v["new"] == [] and v["budget_sec"] == 1.0
    reasons = leerie._unmeasured_on_shipping_tree(st)
    (line,) = [r for r in reasons if "not settled against the base" in r]
    shown = set(unsettled) | set(v.get("resource_affected") or [])
    assert line.startswith(f"{len(shown)} test(s) failing")
    assert "B* budget 1s" in line
    assert _outcome(leerie, st) != "done"


def test_with_the_base_ids_known_the_diff_is_as_before(leerie, tmp_path):
    """Bar 4: the base side known, candidates are the final IDs the base
    did not fail, and the verdict carries none of the new fields."""
    suite = ("def test_old():\n    assert False\n\n"
             "def test_stable():\n    assert {}\n")
    st, staging = _make_repo(
        leerie, tmp_path, {"tests/test_s.py": suite.format("True")},
        {"tests/test_s.py": suite.format("False")})
    old = "tests/test_s.py :: tests.test_s.test_old"
    new = "tests/test_s.py :: tests.test_s.test_stable"
    st.data["baseline_failing_ids"] = [old]
    v = _confirm(leerie, st, staging, _measure(leerie, st, staging))
    assert v["candidates"] == [new] and v["new"] == [new]
    assert "base_files" not in st.data
    for k in ("ids_unknown", "no_base_side", "budget_sec"):
        assert k not in v


def test_a_diff_of_the_shipping_tree_with_no_diff_is_not_measured(
        leerie, tmp_path):
    """The final side's IDs unknown, or a diff saved before the base side's
    were made candidates: no diff, so the tree that ships is not measured."""
    st, staging = _make_repo(
        leerie, tmp_path,
        {"tests/test_ok.py": "def test_ok():\n    assert True\n"},
        {"note.txt": "b"})
    st.data["baseline_failing_ids"] = []
    post = {"tests": {"ran": True, "measured": True, "passed": False,
                      "command": CMD, "summary": "", "failing_ids": None}}
    v = _confirm(leerie, st, staging, post)
    assert v["ids_unknown"] is True
    assert leerie._shipping_tree(st) == v["tree_sha"]
    assert any("not compared with the base" in r
               for r in leerie._unmeasured_on_shipping_tree(st))
    assert _outcome(leerie, st) != "done"
    # Saved by a version before this rule, of another tree: not this one's.
    st.data["test_id_diff"] = {"tree_sha": "0" * 40, "candidates": [],
                               "new": [], "ids_unknown": True}
    assert not any("not compared with the base" in r
                   for r in leerie._unmeasured_on_shipping_tree(st))


# Bar 5: each base axis with no verdict, by its own typed reason.

def _ax(**kw):
    return {"ran": True, "measured": False, "passed": None, "command": "c",
            **kw}


_OK = {"ran": True, "measured": True, "passed": True, "command": "c"}


@pytest.mark.parametrize("ax,why", [
    (_ax(deps_failed=True), "the dependency install failed"),
    (_ax(unmeasured_reason="timed_out", timeout_sec=30),
     "timed out within the 30s budget"),
    ({"ran": False, "measured": False, "passed": None, "command": "c",
      "skip_kind": "forbidden_by_task"}, "the task forbids it"),
    (_ax(unmeasured_reason="resource_killed"),
     "the container's resource limits killed it"),
    (_ax(unmeasured_reason="runner_missing"), "no runner was available"),
])
def test_phase4_names_each_reason_and_runner_only_when_missing(
        leerie, ax, why):
    msg = leerie._format_baseline_message(
        {"axes": {"build": _OK, "tests": ax}})
    assert f"tests could not be measured — {why};" in msg
    if "runner" not in why:
        assert "runner" not in msg


def test_phase4_mixed_reasons_name_each_axis(leerie):
    msg = leerie._format_baseline_message({"axes": {
        "build": _ax(unmeasured_reason="timed_out", timeout_sec=9),
        "lint": _ax(unmeasured_reason="resource_killed"),
        "tests": {"ran": False, "measured": False, "passed": None,
                  "command": ""}}})
    assert ("build: timed out within the 9s budget; lint: the container's "
            "resource limits killed it; tests: no command is configured"
            in msg)
    assert "runner" not in msg
    section = leerie._unmeasured_why(
        {"lint": _ax(unmeasured_reason="resource_killed"),
         "tests": _ax(unmeasured_reason="runner_missing")},
        ["lint", "tests"])
    assert section == ("lint: the container's resource limits killed it; "
                       "tests: no runner was available")


@pytest.mark.parametrize("out,kind", [
    ("bash: pytest: command not found", "runner_missing"),
    ("spawn worker thread: Resource temporarily unavailable (os error 11)",
     "resource_killed"),
])
def test_measure_blt_types_what_left_no_verdict(leerie, tmp_path, out, kind):
    """The real `_measure_blt` on a real failing command: typed from its
    output, and a record saved before the field is read the same way."""
    script = tmp_path / "c.sh"
    script.write_text(f"echo '{out}' >&2\nexit 1\n")
    res = asyncio.run(leerie._measure_blt(
        "tests", f"bash {script}", str(tmp_path),
        grants=leerie.WorkerGrants((), ()), timeout=60.0,
        log_path=tmp_path / "l.log", verbosity="quiet", forbidden=[]))
    assert res["measured"] is False and res["unmeasured_reason"] == kind
    legacy = {k: v for k, v in res.items() if k != "unmeasured_reason"}
    legacy["summary"] = out
    assert (leerie._unmeasured_reason_text(legacy)
            == leerie._unmeasured_reason_text(res))


# What left a candidate unsettled, said as what happened (#518 verdict on
# PR #526): the budget when it ran out, resource pressure only when the
# pressure gate fired. Each counts its own runs per tree, so which rerun is
# slow, and which side disagrees, is fixed by the test, not by the host.

def _counted_suite(counter, *, slow_base_from=None, base_passes_even=False):
    """One test that always fails on the final tree (note.txt "b"). On the
    base (note.txt "a") it fails, sleeps past any budget from its
    `slow_base_from`-th run, or passes on its even-numbered runs."""
    return {"tests/test_c.py": (
        "import json, os, time\n\n"
        f"C = {str(counter)!r}\nSLOW = {slow_base_from!r}\n"
        f"EVEN = {base_passes_even!r}\n\n\n"
        "def test_c():\n"
        "    here = os.path.dirname(os.path.dirname(os.path.abspath("
        "__file__)))\n"
        "    side = 'base' if open(os.path.join(here, 'note.txt')).read()"
        " == 'a' else 'final'\n"
        "    n = json.load(open(C)) if os.path.exists(C) else {}\n"
        "    n[side] = n.get(side, 0) + 1\n"
        "    json.dump(n, open(C, 'w'))\n"
        "    if side == 'base':\n"
        "        if SLOW is not None and n[side] >= SLOW:\n"
        "            time.sleep(600)\n"
        "        if EVEN and n[side] % 2 == 0:\n"
        "            return\n"
        "    assert False\n"),
        "note.txt": "a"}


def _unsettled_line(leerie, st):
    (line,) = [r for r in leerie._unmeasured_on_shipping_tree(st)
               if "not settled against the base" in r]
    return line


def test_a_budget_that_ran_out_on_a_quiet_host_is_said_to_cut_them_short(
        leerie, tmp_path):
    """The first pair's base rerun outlasts the budget: `budget_exhausted`,
    0 of 3 pairs, the candidate `budget_short_unsettled` on a host whose
    pressure gate never fired. The budget cut it short; nothing was under
    pressure. (Before #1182 this test let one pair finish with both sides
    failing and pinned that as mixed evidence: agreeing reruns are never
    the flake label, and that pair now decides it `pre_existing`.)"""
    st, staging = _make_repo(
        leerie, tmp_path,
        _counted_suite(tmp_path / "n.json", slow_base_from=1),
        {"note.txt": "b"})
    st.data["baseline_failing_ids"] = None
    post = _measure(leerie, st, staging)
    (fid,) = post["tests"]["failing_ids"]
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_budget_sec=30.0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    assert v["budget_exhausted"] is True and v["gate"]["timed_out"] is False
    assert (v["pairs_run"], v["pairs_required"]) == (0, 3)
    assert v["budget_short_unsettled"] == [fid] and v["new"] == []
    assert v["resource_affected"] == []
    line = _unsettled_line(leerie, st)
    assert "(1 cut short by the budget; B* budget 30s)" in line
    assert "pressure" not in line
    assert _outcome(leerie, st) != "done"


@pytest.mark.parametrize("pressure", [True, False])
def test_reruns_that_disagree_name_pressure_only_when_the_gate_fired(
        leerie, tmp_path, monkeypatch, pressure):
    """Every pair runs within the budget and the base side disagrees with
    itself: `resource_affected`, not cut. Under a pressure gate that timed
    out on a pressure it read, that is "rerun only under resource
    pressure"; on a quiet host it is reruns that disagreed, with no word of
    pressure."""
    st, staging = _make_repo(
        leerie, tmp_path,
        _counted_suite(tmp_path / "n.json", base_passes_even=True),
        {"note.txt": "b"})
    st.data["baseline_failing_ids"] = None
    post = _measure(leerie, st, staging)
    (fid,) = post["tests"]["failing_ids"]
    if pressure:
        monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 99.0)
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    v = asyncio.run(leerie._confirm_final_test_failures(
        st, _caps(leerie, confirm_gate_wait_sec=0), str(staging), post,
        log_path=st.run_dir / "logs" / "t.log", label="final-r0",
        tree_sha=tree, shipping=True))
    assert v["gate"]["timed_out"] is pressure
    assert v["budget_exhausted"] is False
    assert v["pairs_run"] == v["pairs_required"] == (5 if pressure else 3)
    assert v["resource_affected"] == [fid] and v["new"] == []
    line = _unsettled_line(leerie, st)
    if pressure:
        assert "(1 rerun only under resource pressure; B* budget" in line
    else:
        assert "(1 whose reruns disagreed; B* budget" in line
        assert "pressure" not in line
    assert "cut short" not in line
    assert _outcome(leerie, st) != "done"


# The base axes as the real `_measure_axes` records them (the confinement
# shim swapped for the bare argv, as above), then the phase-4 line and the
# conformer's BASELINE section over that record.

_FORBID = {"process_constraints": {"forbidden_commands": ["forbidden-tool"]}}


def _base_axes(leerie, tmp_path, cmds):
    st, staging = _make_repo(leerie, tmp_path, {"x.txt": "1\n"},
                             {"x.txt": "2\n"})
    # Before the baseline is recorded: no `_baseline.sha` yet.
    st.data.pop("conformance")
    st.data.update(_FORBID)
    axes = asyncio.run(leerie._measure_axes(
        str(staging), cmds, st, _caps(leerie, measurement_budget_floor_sec=2,
                              measurement_budget_max_sec=4),
        log_path=st.run_dir / "logs" / "m.log",
        verbosity=leerie.VERBOSITY_DEFAULT))
    bl = {"axes": axes, "red_axes": []}
    return (axes, leerie._format_baseline_message(bl),
            leerie._format_baseline_section(bl))


def test_a_test_command_forbidden_before_the_baseline_reads_forbidden(
        leerie, tmp_path):
    """The tests axis forbidden before there is a change to scope it to is
    recorded `scoped_at_final`: the task forbids it, as for the forbidden
    lint axis beside it, never "it could not be started"."""
    axes, phase4, section = _base_axes(leerie, tmp_path, {
        "build": "true", "lint": "forbidden-tool x",
        "tests": "forbidden-tool y"})
    assert axes["tests"]["skip_kind"] == "scoped_at_final"
    assert axes["lint"]["skip_kind"] == "forbidden_by_task"
    assert ("(lint/tests could not be measured — the task forbids it;"
            in phase4)
    assert "could not be started" not in phase4 + section


def test_an_axis_with_no_command_is_named_beside_green_ones(
        leerie, tmp_path):
    axes, phase4, _ = _base_axes(leerie, tmp_path, {
        "build": "", "lint": "true", "tests": "true"})
    assert axes["build"]["ran"] is False
    assert phase4.startswith("phase 4: base tree is GREEN (lint/tests)")
    assert ("(build could not be measured — no command is configured;"
            in phase4)


def test_the_baseline_section_names_what_the_phase4_line_names(
        leerie, tmp_path):
    """A forbidden axis and a timed-out one: the conformer's section names
    both, each by the phase-4 line's own reason, the timeout with its
    seconds."""
    axes, phase4, section = _base_axes(leerie, tmp_path, {
        "build": "forbidden-tool x", "lint": "sleep 30", "tests": "true"})
    assert axes["lint"]["unmeasured_reason"] == "timed_out"
    why = "build: the task forbids it; lint: timed out within the 2s budget"
    assert f"(build/lint could not be measured — {why};" in phase4
    assert (f"UNMEASURED on the base tree ({why}): build, lint." in section)
