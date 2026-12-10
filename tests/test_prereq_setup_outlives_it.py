"""A prerequisite's setup is what outlives it (DESIGN §9 *A prerequisite's
setup is what outlives it*; #973).

A run's browser suite declared `db:generate`, `db:push`, `db:seed` and a
browser install as its prerequisites. Every falsifier checkout ran the seed
as tree setup, each in a throwaway database (`_test_db_argv`) that died with
the command — 13 runs, 539 s, setting nothing up — and the generator and the
browser install were each given a database they never connected to.

Driven through the real CI-parity baseline (`_capture_ci_parity_baseline`)
and the real `_ci_prepare` / `_ci_run` over real git trees and real child
processes, with `tests/test_ci_parity.py`'s stubs (the worker, the broker,
the host-pressure gate) and its stand-in for the database wrapper (an `env`
prefix exporting the URL, recording which command was given one). Each
prerequisite appends its name to an untracked file in its tree, so every
assertion reads what really ran there.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import (PY, _baseline, _check, _commit,  # noqa: E402,F401
                            _fake_test_db, _final, env)

pytestmark = pytest.mark.real_planning_worktree

# Each step records its name and whether it was given a database, then
# writes what its name says it leaves.
STEP = ("import os, pathlib, sys\n"
        "name = sys.argv[1]\n"
        "d = pathlib.Path('out'); d.mkdir(exist_ok=True)\n"
        "db = 'db' if os.environ.get('DATABASE_URL', '').endswith('_test') "
        "else 'nodb'\n"
        "with open(d / 'ran', 'a') as f: f.write(f'{name}:{db}\\n')\n"
        "if name in ('gen', 'migrate'):\n"
        "    (d / (name + '.txt')).write_text(name)\n")
# The dependent check: green only with its own database and the generated
# output in its tree.
CHECK = ("import os, pathlib, sys\n"
         "ok = (os.environ.get('DATABASE_URL', '').endswith('_test')\n"
         "      and pathlib.Path('out/gen.txt').exists())\n"
         "sys.exit(0 if ok else 1)\n")
WORKFLOW_ADD = """\
  e2e:
    runs-on: ubuntu-latest
    steps:
      - run: python3 step.py gen
      - run: python3 step.py seed
      - run: python3 step.py migrate
      - run: python3 check.py
"""


def _pre(name: str, leaves=None, uses_database=None) -> dict:
    p = {"argv": [PY, "step.py", name], "cwd": ".", "root": "none",
         "rootless_argv": []}
    if leaves is not None:
        p["leaves"] = list(leaves)
    if uses_database is not None:
        p["uses_database"] = uses_database
    return p


def _setup(env, prereqs: list[dict]) -> None:
    wf = env["staging"] / ".github" / "workflows" / "ci.yml"
    _commit(env, {".github/workflows/ci.yml": wf.read_text() + WORKFLOW_ADD,
                  "step.py": STEP, "check.py": CHECK,
                  ".gitignore": ".leerie/\n.flaky_ran\nout/\n"})
    c = _check("e2e", [PY, "check.py"], kind="build",
               requires=("database",))
    c["prerequisites"] = prereqs
    env["checks"][:] = [c]


def _ran(tree: Path) -> list[str]:
    p = tree / "out" / "ran"
    return p.read_text().split() if p.exists() else []


def _spy(leerie, monkeypatch) -> list[str]:
    """The labels of the prerequisites `_ci_run` was asked to run."""
    ran: list[str] = []
    real = leerie._ci_run

    async def spy(argv, **kw):
        if "-pre" in str(kw.get("label")):
            ran.append(str(kw["label"]))
        return await real(argv, **kw)
    monkeypatch.setattr(leerie, "_ci_run", spy)
    return ran


def _final_tree(leerie, env) -> Path:
    """The final pass's tree: the run's measurement-pool tree at the commit
    it measured (#1107; it was `ci-final`)."""
    sha = env["st"].data["ci_parity"]["final"]["sha"]
    [tree] = [e["path"] for e in leerie._measure_pool(env["st"], False)
              if e["tip"] == sha]
    return tree


TYPED = [_pre("gen", ["tree"], False), _pre("seed", ["database"], True),
         _pre("migrate", ["tree", "database"], True)]


def test_a_database_only_step_sets_nothing_up_and_a_file_step_gets_no_database(
        leerie, env, monkeypatch):
    made = _fake_test_db(leerie, monkeypatch)
    ran = _spy(leerie, monkeypatch)
    _setup(env, TYPED)
    recs = _baseline(env)
    # The check still gets its database and the generator's output.
    assert recs["e2e"]["gate"] == "plain", recs["e2e"]
    # The seed never ran; the generator ran without a database; the step
    # that both generates and migrates ran with one.
    assert ran == ["base-e2e-pre0", "base-e2e-pre2"]
    assert [k for _t, k in made] == ["ci-base-e2e-pre2", "ci-base-e2e"]
    # And so at every later commit, in every tree.
    made.clear()
    ran.clear()
    _commit(env, {"note.txt": "change\n"})
    assert _final(env) == []
    final = _final_tree(leerie, env)
    assert _ran(final) == ["gen:nodb", "migrate:db"]
    assert ran == ["final-e2e-pre0", "final-e2e-pre2"]
    assert [k for _t, k in made] == ["ci-final-e2e-pre2", "ci-final-e2e"]


def test_a_record_from_before_the_fields_runs_as_written(leerie, env,
                                                        monkeypatch):
    made = _fake_test_db(leerie, monkeypatch)
    ran = _spy(leerie, monkeypatch)
    _setup(env, [_pre("gen"), _pre("seed"), _pre("migrate")])
    recs = _baseline(env)
    assert recs["e2e"]["gate"] == "plain", recs["e2e"]
    assert ran == ["base-e2e-pre0", "base-e2e-pre1", "base-e2e-pre2"]
    assert [k for _t, k in made] == ["ci-base-e2e-pre0", "ci-base-e2e-pre1",
                                     "ci-base-e2e-pre2", "ci-base-e2e"]
    _commit(env, {"note.txt": "change\n"})
    assert _final(env) == []
    final = _final_tree(leerie, env)
    assert _ran(final) == ["gen:db", "seed:db", "migrate:db"]


def test_a_database_only_step_is_not_what_a_check_runs(leerie):
    a = _check("a", [PY, "check.py"], requires=("database",))
    a["prerequisites"] = [_pre("gen", ["tree"], False)]
    seeded = dict(a, prerequisites=[*a["prerequisites"],
                                    _pre("seed", ["database"], True)])
    assert leerie._ci_run_key(seeded) == leerie._ci_run_key(a)
    # One that leaves anything outside a database is.
    for leaves in (["tool_store"], ["tree", "database"]):
        c = dict(a, prerequisites=[*a["prerequisites"],
                                   _pre("seed", leaves, True)])
        assert leerie._ci_run_key(c) != leerie._ci_run_key(a), leaves
    assert leerie._ci_prereq_argv(_pre("seed", ["database"], True)) is None
    assert leerie._ci_prereq_argv(_pre("seed")) == [PY, "step.py", "seed"]
    assert leerie._ci_prereq_argv(_pre("gen", [], False)) is None
