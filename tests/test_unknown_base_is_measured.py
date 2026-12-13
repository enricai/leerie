"""#1168: the base side of the failing-test-ID diff is a measurement, and B*
never stands in for one (DESIGN §9 *The base side is a measurement; B* never
stands in for one*).

Before: when the whole command's base run gave no failing IDs (it timed out,
here part-way, keeping `stopped_failing_ids` for what it finished), only a
scoped replacement had its base measured per file. For the whole command
every final failure the stopped run had not recorded became a B* candidate,
and B*'s serial base/final pairs inside the confirm budget were the only
measurement of the base. On a real suite (1065 failures in 206 files, an
1800 s budget) they could never settle, and the run ended `unconverged`.

Now the base is measured once, per (base commit, file), with the scoped
runner over the files of the final failures the base is not already known
to fail. Only then is the diff taken, and B* confirms what the base does not
share.

Real git repository, real `_attach_failing_ids`, real
`_confirm_final_test_failures` with its real base measurement and real B*
reruns, in two languages: pytest, and a node runner writing the
jest-compatible JSON report. No worker runs on this path. The confinement
shim is swapped for the bare argv: the measured command is the real runner
either way.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys

import pytest

from tests.conftest import run_git_out as _git

PY_SITE = os.path.dirname(os.path.dirname(pytest.__file__))
PY_RUN = f"env PYTHONPATH={PY_SITE} {sys.executable} -m pytest -q -p no:cacheprovider"

# A runner speaking jest's JSON report. Each test file holds a JSON list of
# [name, how]: "fail" always fails, "pass" always passes, "data" passes only
# while data.txt reads "ok". Arguments naming a test file select it; with
# none, every tests/*.test.js runs.
FAKE_JEST = r"""#!/usr/bin/env node
const fs = require('fs');
const path = require('path');
const cwd = process.cwd();
const arg = process.argv.find(a => a.startsWith('--outputFile='));
const out = arg ? arg.slice('--outputFile='.length) : null;
let files = process.argv.slice(2).filter(
  a => !a.startsWith('-') && a.endsWith('.test.js') &&
       fs.existsSync(path.join(cwd, a)));
if (!files.length) {
  files = fs.readdirSync(path.join(cwd, 'tests'))
    .filter(f => f.endsWith('.test.js')).sort().map(f => 'tests/' + f);
}
const data = fs.existsSync(path.join(cwd, 'data.txt'))
  ? fs.readFileSync(path.join(cwd, 'data.txt'), 'utf8').trim() : '';
let failed = 0;
const results = files.map(f => {
  const cases = JSON.parse(fs.readFileSync(path.join(cwd, f), 'utf8'));
  const rows = cases.map(([name, how]) => {
    const ok = how === 'pass' || (how === 'data' && data === 'ok');
    if (!ok) failed++;
    return ok ? {fullName: name, status: 'passed'}
              : {fullName: name, status: 'failed', failureMessages: ['boom']};
  });
  return {name: path.join(cwd, f),
          status: rows.some(r => r.status === 'failed') ? 'failed' : 'passed',
          assertionResults: rows};
});
if (out) fs.writeFileSync(out, JSON.stringify({testResults: results}));
console.log(failed ? failed + ' failed' : 'all passed');
process.exit(failed ? 1 : 0);
"""

N_FILES = 6


def _py_world():
    """Six test files, each failing three cases on the base; every one but
    test_f1 has a `test_data` that passes only while data.txt reads "ok"."""
    files = {"pytest.ini": "[pytest]\n", "data.txt": "ok"}
    for k in range(1, N_FILES + 1):
        body = "".join(f"def test_shared_{j}():\n    assert False\n\n"
                       for j in range(3))
        if k > 1:
            body += ("def test_data():\n"
                     "    assert open('data.txt').read() == 'ok'\n")
        files[f"tests/test_f{k}.py"] = body
    return {
        "cmd": f"{PY_RUN} tests",
        "scoped": f"{PY_RUN} {{test_files}}",
        "files": files,
        "exec": (),
        "fid": lambda k, name: (f"tests/test_f{k}.py :: "
                                f"tests.test_f{k}.{name}"),
        "shared": [f"test_shared_{j}" for j in range(3)],
        "data": "test_data",
        "file": lambda k: f"tests/test_f{k}.py",
    }


def _js_world():
    files = {"data.txt": "ok", "node_modules/.bin/jest": FAKE_JEST}
    for k in range(1, N_FILES + 1):
        files[f"tests/f{k}.test.js"] = json.dumps(
            [[f"f{k} shared {j}", "fail"] for j in range(3)]
            + ([[f"f{k} data", "data"]] if k > 1 else []))
    return {
        "cmd": "node_modules/.bin/jest",
        "scoped": "node_modules/.bin/jest {test_files}",
        "files": files,
        "exec": ("node_modules/.bin/jest",),
        "fid": lambda k, name: f"tests/f{k}.test.js :: {name}",
        "shared": None,
        "data": None,
        "file": lambda k: f"tests/f{k}.test.js",
    }


def _shared_ids(w, k):
    if w["shared"] is not None:
        return [w["fid"](k, n) for n in w["shared"]]
    return [w["fid"](k, f"f{k} shared {j}") for j in range(3)]


def _data_id(w, k):
    return w["fid"](k, w["data"] if w["data"] else f"f{k} data")


def _write(root, files):
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)


def _commit(root, files, msg):
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)


@pytest.fixture(autouse=True)
def _bare_runner(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_confined_argv", lambda g, cmd, **k: list(cmd))
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_DEPS_INSTALLED", set())
    leerie._BASE_FILE_MISSES.clear()

    async def no_claude(*a, **k):
        raise AssertionError("claude_p must not be reached")
    monkeypatch.setattr(leerie, "claude_p", no_claude)


def _repo(leerie, tmp_path, w, extra=None):
    """The base commit, and a base run that leerie stopped at its budget
    after finishing test file 1 only: its IDs are unknown, its finished
    failures kept (#1155)."""
    repo = tmp_path / "repo"
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "config.toml").write_text(
        f"test = {w['cmd']!r}\ntest_files_scoped = {w['scoped']!r}\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    _write(repo, {".gitignore": ".leerie/runs/\n__pycache__/\n*.pyc\n",
                  **w["files"], **(extra or {})})
    for rel in w["exec"]:
        os.chmod(repo / rel, 0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    run_id = "fix-001-abcdef"
    root = repo / ".leerie"
    run_dir = root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    leerie._run_worktrees(run_dir).mkdir(parents=True)
    st = leerie.State(root, run_id)
    st.data = {
        "task": "x", "working_branch": "main", "base_sha": base,
        "subtask_status": {"feat-001": "done"},
        "baseline_failing_ids": None,
        "conformance": {"_baseline": {"sha": base, "axes": {"tests": {
            "ran": True, "measured": False, "passed": None,
            "command": w["cmd"], "unmeasured_reason": "timed_out",
            "timeout_sec": 5400, "stopped_failing_ids": _shared_ids(w, 1)}}}}}
    st.repo_root = repo
    st.save()
    leerie._ensure_run_repo(st)
    staging = leerie._staging_path(run_dir)
    _git(st.run_repo, "worktree", "add", "-q", "-b",
         f"leerie/runs/{run_id}", str(staging), base)
    return st, staging


def _measure_final(leerie, st, staging, w):
    post = {"tests": {"ran": True, "measured": True, "passed": False,
                      "command": w["cmd"], "summary": ""}}
    assert asyncio.run(leerie._attach_failing_ids(
        post["tests"], str(staging), w["cmd"], st, dict(leerie.DEFAULT_CAPS),
        log_path=st.run_dir / "logs" / "t.log", label="t", timeout=600))
    return post


def _diff(leerie, st, staging, post, label):
    tree = asyncio.run(leerie._view_tree_sha(st, staging))
    return asyncio.run(leerie._confirm_final_test_failures(
        st, {**leerie.DEFAULT_CAPS, "confirm_intermittent_repeats": 0},
        str(staging), post, log_path=st.run_dir / "logs" / "t.log",
        label=label, tree_sha=tree, shipping=True))


@pytest.fixture
def _spy(leerie, monkeypatch):
    """Every base-side measurement's command, and every B* confirm's
    candidates."""
    seen = {"base_files": [], "confirm": []}
    real_axes, real_confirm = leerie._measure_axes, leerie._confirm_against_base

    async def axes(tree, cmds, *a, **k):
        if str(k.get("label_prefix", "")).endswith("-base-files"):
            seen["base_files"].append(cmds["tests"])
        return await real_axes(tree, cmds, *a, **k)

    async def confirm(st, caps, **k):
        seen["confirm"].append(sorted(k["candidates"]))
        return await real_confirm(st, caps, **k)
    monkeypatch.setattr(leerie, "_measure_axes", axes)
    monkeypatch.setattr(leerie, "_confirm_against_base", confirm)
    return seen


def _worlds():
    out = [pytest.param(_py_world, id="pytest")]
    out.append(pytest.param(
        _js_world, id="node",
        marks=pytest.mark.skipif(shutil.which("node") is None,
                                 reason="needs node")))
    return out


@pytest.mark.parametrize("make", _worlds())
def test_an_unknown_base_is_measured_once_and_b_star_confirms_only_the_break(
        leerie, tmp_path, _spy, make):
    w = make()
    st, staging = _repo(leerie, tmp_path, w)
    # The run's change breaks every data case (files 2 to 6).
    _commit(staging, {"data.txt": "bad"}, "final")
    post = _measure_final(leerie, st, staging, w)
    shared = [i for k in range(1, N_FILES + 1) for i in _shared_ids(w, k)]
    brk = _data_id(w, N_FILES)
    assert sorted(post["tests"]["failing_ids"]) == sorted(
        shared + [_data_id(w, k) for k in range(2, N_FILES + 1)])

    v = _diff(leerie, st, staging, post, "final-r0")

    # (a) the base is measured once, over exactly the files of the failures
    # the stopped base run had not recorded: file 1's are all known.
    assert len(_spy["base_files"]) == 1
    measured = _spy["base_files"][0]
    assert w["file"](1) not in measured
    assert all(w["file"](k) in measured for k in range(2, N_FILES + 1))
    rec = st.data["base_files"]
    assert sorted(rec["files"]) == sorted(
        w["file"](k) for k in range(2, N_FILES + 1))
    assert all(rec["files"][w["file"](k)] == {"measured": True}
               for k in range(2, N_FILES + 1))
    # (b) the candidates are only the failures the base does not share:
    # every file's data case (passing on the base), never a shared one.
    data_ids = sorted(_data_id(w, k) for k in range(2, N_FILES + 1))
    assert v["final_candidates"] == data_ids
    assert _spy["confirm"] == [data_ids]
    # (c) they settle: each data case is new, every candidate has a base
    # side, and nothing is unmeasured on the tree that ships.
    assert sorted(v["new"]) == data_ids and brk in v["new"]
    assert "no_base_side" not in v and not v.get("budget_short_unsettled")
    assert not any("not settled against the base" in r
                   for r in leerie._unmeasured_on_shipping_tree(st))
    # The conformer's BASELINE reads the same base side: red on the tests
    # axis, with the shared failures as the base's own.
    view = leerie._baseline_for(st, post["tests"])
    assert view["axes"]["tests"]["passed"] is False
    assert sorted(view["axes"]["tests"]["failing_ids"]) == sorted(shared)
    assert "tests" in view["red_axes"]

    # (d) a second final tree: its diff reruns nothing on the base for the
    # measurement, and its new failure in an already measured file is a
    # candidate with a base side.
    f3 = staging / w["file"](3)
    if w["shared"] is not None:
        added = f3.read_text() + "\ndef test_new():\n    assert False\n"
        new_id = w["fid"](3, "test_new")
    else:
        added = json.dumps(json.loads(f3.read_text()) + [["f3 new", "fail"]])
        new_id = w["fid"](3, "f3 new")
    _commit(staging, {"data.txt": "ok", w["file"](3): added}, "second tree")
    post2 = _measure_final(leerie, st, staging, w)
    v2 = _diff(leerie, st, staging, post2, "final-r1")
    assert len(_spy["base_files"]) == 1
    assert v2["final_candidates"] == [new_id] and v2["new"] == [new_id]
    assert _spy["confirm"][-1] == [new_id]
    assert "no_base_side" not in v2


def test_a_file_the_base_measurement_gives_no_verdict_has_no_base_side(
        leerie, tmp_path, _spy, monkeypatch):
    """With no scoped runner the base measurement gives its files no
    verdict: those failures have no base side, B*'s reruns alone decide
    them, and one they leave unsettled keeps the tree that ships unmeasured
    (DESIGN §9 *A diff with no base side*)."""
    w = _py_world()
    st, staging = _repo(leerie, tmp_path, w)
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: None)
    _commit(staging, {"data.txt": "bad"}, "final")
    post = _measure_final(leerie, st, staging, w)
    v = _diff(leerie, st, staging, post, "final-r0")
    known = set(_shared_ids(w, 1))
    rest = sorted(set(post["tests"]["failing_ids"]) - known)
    assert v["final_candidates"] == rest
    assert v["no_base_side"] == rest
    assert all(st.data["base_files"]["files"][w["file"](k)]
               == {"measured": False, "reason": "no scoped runner"}
               for k in range(2, N_FILES + 1))


FLAKY = "tests/test_flaky.py :: tests.test_flaky.test_flaky"


def _found_by_discovery(leerie, monkeypatch):
    """Discovery reports `test_flaky` failing in a repeat on the final tree:
    a find that is no final failure, in a file nothing has measured."""
    async def disc(*a, **k):
        return {"failed_ids": [FLAKY], "fail_counts": {FLAKY: 1},
                "id_files": {FLAKY: "tests/test_flaky.py"}, "coupled": {},
                "repeats_run": 20, "answered": [FLAKY], "_runs": []}
    monkeypatch.setattr(leerie, "_intermittent_discovery", disc)


@pytest.mark.parametrize("runner", [True, False])
def test_a_discovery_find_gets_a_measured_base_side_too(
        leerie, tmp_path, _spy, monkeypatch, runner):
    """A find of discovery, with the base's IDs unknown, has its file
    measured on the base like every final failure. With a scoped runner the
    find has a base side (the base passes it); with none its file has no
    verdict and the find is in `no_base_side`, where B*'s reruns alone
    decide it. Before, a find was neither: its base side was B*'s alone,
    and reruns that disagreed read as the flake verdict."""
    w = _py_world()
    st, staging = _repo(leerie, tmp_path, w, extra={
        "tests/test_flaky.py": "def test_flaky():\n    assert True\n"})
    _found_by_discovery(leerie, monkeypatch)
    if not runner:
        monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: None)
    _commit(staging, {"data.txt": "bad"}, "final")
    post = _measure_final(leerie, st, staging, w)
    assert FLAKY not in post["tests"]["failing_ids"]
    v = _diff(leerie, st, staging, post, "final-r0")
    rec = st.data["base_files"]["files"]
    assert FLAKY in _spy["confirm"][-1]
    if runner:
        assert any("tests/test_flaky.py" in c for c in _spy["base_files"])
        assert rec["tests/test_flaky.py"] == {"measured": True}
        assert FLAKY not in (v.get("no_base_side") or [])
    else:
        assert rec["tests/test_flaky.py"] == {
            "measured": False, "reason": "no scoped runner"}
        assert FLAKY in v["no_base_side"]
