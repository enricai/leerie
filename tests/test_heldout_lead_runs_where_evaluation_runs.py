"""A held-out file a worker may run is run where, and as, the evaluation runs
it (DESIGN §8; #1384).

Whether a runner collects a file is the repository's own configuration, so a
set file copied anywhere but its written path is a different test, or none:
the falsifier's leads were copied under `.leerie-falsifier/acceptance/`, a
repository whose runner collects only `src/**` never collected them, and a
sample told it could run them got "no tests" and exit 0. And two sets may
name one path, so sets placed together run the first one's file under both
names: the self-check placed every shown set into one copy.

Both through the real code: the real `_falsify_items` with only the worker
stubbed, the hook the sample's settings carry, and the real `leerie-selfcheck`
command run as a worker's shell runs it.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_out as _git  # noqa: E402
from tests.test_delivery_detection import (  # noqa: E402
    BUGGY, EFFORTS, MODELS, _claim, _falsifier_stub, _st, _staging)
from tests.test_reader_shell_grant import _decide  # noqa: E402
from tests.test_redrive_selfcheck_out_of_tree import (  # noqa: E402
    _fixture, _run)
from tests.test_tree_reader_tools import _hook_commands  # noqa: E402

LEAD = "src/test_lead.py"
TID = {"item": "Introduce no regressions in existing behaviour.",
       "span": "S1", "verifiability": "execution", "check": "test_id_diff"}


@pytest.fixture(autouse=True)
def _quiet_host(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


def _src_only_repo(tmp_path: Path) -> tuple[Path, str]:
    """A pytest repository whose runner collects only `src/**` — what a
    rooted include pattern does — and whose final commit's `add`
    subtracts."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "calc.py").write_text(BUGGY)
    (repo / "conftest.py").write_text(
        "import sys, pathlib\n"
        "ROOT = pathlib.Path(__file__).parent\n"
        "sys.path.insert(0, str(ROOT))\n\n"
        "def pytest_collection_modifyitems(config, items):\n"
        "    items[:] = [i for i in items if pathlib.Path(i.path)"
        ".resolve().relative_to(ROOT.resolve()).parts[0] == 'src']\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '{test_files}"\n'
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / ".gitignore").write_text(".leerie/runs/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "final")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_a_falsifiers_lead_is_collected_where_the_runner_collects_only_src(
        leerie, tmp_path, monkeypatch):
    repo, sha = _src_only_repo(tmp_path)
    st = _st(leerie, tmp_path, repo, sha, required_items=[TID])
    sdir = tmp_path / "set-1"
    (sdir / "src").mkdir(parents=True)
    (sdir / LEAD).write_text(
        "from calc import add\n\n"
        "def test_sum():\n    assert add(2, 3) == 5\n\n"
        "def test_zero():\n    assert add(0, 0) == 0\n")
    st.data["acceptance"] = {"sets": [{
        "index": 1, "valid": True, "dir": str(sdir),
        "defect_files": [LEAD], "control_files": [], "support_files": []}]}
    st.save()
    _staging(st, repo, sha)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(max_parallel=1, falsifier_samples=1)
    monkeypatch.setattr(leerie, "_ts_resolvable", lambda tree, **_kw: True)
    seen: dict = {}

    def behave(kw, n):
        lane = Path(kw["cwd"])
        sc = str(Path(kw["selfcheck_dir"]) / "bin" / "leerie-selfcheck")
        guard = leerie._worker_guard(kw["allowed_tools"], st.repo_root,
                                     st.data, worker=kw["schema_key"],
                                     selfcheck_dir=kw["selfcheck_dir"])
        (hook,) = [c for c in _hook_commands(json.loads(guard["settings"]))
                   if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
        cmd = f"{sc} {LEAD}"
        seen["decision"] = _decide(hook, lane, cmd)
        seen["listed"] = [(Path(ln[2:]).read_text(),
                           os.access(ln[2:], os.W_OK))
                          for ln in kw["user_prompt"].splitlines()
                          if ln.startswith("- ") and ln.endswith(LEAD)]
        seen["in_checkout"] = (lane / LEAD).exists()
        seen["run"] = subprocess.run(
            [sc, LEAD], cwd=lane, capture_output=True, text=True,
            timeout=300)
        return _claim(verdict="could_not_demonstrate", probe_path="")

    _falsifier_stub(leerie, monkeypatch, st, behave)
    asyncio.run(leerie._falsify_items(
        st, caps, MODELS, EFFORTS, sha=sha,
        normalized=[leerie._delivery_norm_item(TID)], indices=[0],
        parts_by_idx={}, reading={}, progress={}, persist=None))
    # The run the sample is told it may make is granted...
    assert seen["decision"] is None, seen["decision"]
    # ...and collects the lead's cases, where the runner collects: one
    # fails on this tree, one passes — never "no tests" and a clean exit.
    r = seen["run"]
    assert r.returncode == 1, r.stdout
    assert "1 failed, 1 passed" in r.stdout, r.stdout
    assert "SELF-CHECK FAILED" in r.stdout
    # The lead it reads is the self-check's read-only copy, listed in its
    # input; no set file is ever in its checkout.
    assert seen["listed"] == [((sdir / LEAD).read_text(), False)]
    assert seen["in_checkout"] is False


def test_two_sets_of_one_path_each_run_alone(leerie, tmp_path):
    """Shown sets 1 and 2 name `tests/test_add.py` with different contents:
    each runs, placed alone, and set 2's failure is the call's."""
    repo, st, sets = _fixture(tmp_path)
    s2 = tmp_path / "set2"
    (s2 / "tests").mkdir(parents=True)
    (s2 / "tests" / "test_add.py").write_text(
        "def test_set_two():\n    assert False, 'SET TWO RAN'\n")
    sets.append({"index": 2, "dir": str(s2),
                 "defect_files": ["tests/test_add.py"],
                 "control_files": [], "support_files": []})
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, sets,
                                   "delivery-redrive-r1-g0")
    try:
        r = _run(sc["command"], cwd=repo)
        assert r.returncode == 1, r.stdout
        # Set 1, whole: its four cases pass; then set 2's own file.
        assert "4 passed" in r.stdout, r.stdout
        assert "SET TWO RAN" in r.stdout and "1 failed" in r.stdout
        assert r.stdout.count("SELF-CHECK: ") == 2, r.stdout
        # Naming the shared file runs it in each set that holds it.
        r = _run(sc["command"], "test_add.py", cwd=repo)
        assert r.returncode == 1, r.stdout
        assert "2 passed" in r.stdout and "SET TWO RAN" in r.stdout
        # A file only set 1 holds runs set 1 alone.
        r = _run(sc["command"], "test_repo.py", cwd=repo)
        assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout
        assert "SET TWO RAN" not in r.stdout
    finally:
        leerie._selfcheck_cleanup(sc)
