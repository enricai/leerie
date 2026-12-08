"""A worker that does not commit never runs in a tree leerie measures
(DESIGN §8 *A worker that does not commit never runs in a tree leerie
measures*).

Review round 15 M1 (`test_zz_r15e_pr_review_leftover_dies.py`): the
advisory pr_reviewer ran the repo's commands in staging and then undid
them with a restore of its own that unlinked only regular files. A file in
a directory a test made read-only, a dangling symlink and a nested fixture
repository survived it, and the final conformance then `die()`d with
"leerie's own invariant is broken" before the conformer ran. The
reviewer — and the other non-committing workers that ran in staging,
`ci_checks` and `integration_judge` — now read and run in their own
disposable checkout (`_judge_checkout`), removed with whatever is in it.

Each test drives the real function, its worker stubbed to leave the shape
behind in its cwd. The M1 shapes are the reviewer's driver with its
verdict inverted: the final conformance now runs its conformer.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from tests.test_finalize_evidence import (EFFORTS, MODELS, _review_env,
                                          _stub_reviewer)
from tests.test_run_final_conformance import env  # noqa: F401


def _porcelain(tree: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=tree, capture_output=True, text=True, check=True).stdout


def _readonly_dir(cwd: Path) -> None:
    d = cwd / "tmp-perm"
    d.mkdir()
    (d / "out.txt").write_text("x\n")
    d.chmod(0o555)


def _dangling_symlink(cwd: Path) -> None:
    os.symlink("/nonexistent-target", cwd / "latest-report")


def _nested_repo(cwd: Path) -> None:
    d = cwd / "fixture-repo"
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    (d / "f").write_text("x\n")


@pytest.mark.parametrize("mutate", [_readonly_dir, _dangling_symlink,
                                    _nested_repo])
def test_what_the_reviewer_leaves_never_stops_the_run(
        env, monkeypatch, mutate):  # noqa: F811
    leerie = env["leerie"]
    _review_env(env)
    seen: list[Path] = []

    def record(cwd: Path) -> None:
        seen.append(cwd)
        mutate(cwd)
    calls = _stub_reviewer(leerie, monkeypatch, [], mutate=record)
    rec = asyncio.run(leerie._run_pr_review(
        env["run_dir"], env["st"], env["caps"], MODELS, EFFORTS))
    assert "error" not in rec, rec
    # It ran in its own checkout, which is gone with the shape in it.
    assert seen and seen[0] != env["staging"] and not seen[0].exists()
    assert _porcelain(env["staging"]) == ""
    died: list[str] = []

    def fake_die(msg, code=1):
        died.append(msg)
        raise SystemExit(code)
    monkeypatch.setattr(leerie, "die", fake_die)
    asyncio.run(leerie._run_final_conformance(
        env["run_dir"], env["st"], env["caps"], env["models"],
        env["efforts"]))
    assert died == []
    assert [c for c in calls if c["schema_key"] == "conformer"]


def _ignore_node_modules(st_: Path) -> None:
    (st_ / ".gitignore").write_text("node_modules/\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=st_, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "ignore"], cwd=st_, check=True)


def _fake_install(leerie, monkeypatch, env) -> list[dict]:
    """The provision recipe's install, at the process boundary
    (`_run_streaming`): it writes, where it runs, the dependency of the
    commit checked out there, so a read of it names both the tree and the
    commit it was installed for."""
    env["st"].data["provision"] = {"recipe": [
        {"kind": "install", "command": ["pkg-manager", "install"]}]}
    runs: list[dict] = []

    async def fake(cmd, **kw):
        cwd = Path(kw["cwd"])
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd,
                              capture_output=True, text=True,
                              check=True).stdout.strip()
        runs.append({"cmd": cmd, "cwd": cwd, "head": head})
        dep = cwd / "node_modules" / "dep"
        dep.mkdir(parents=True, exist_ok=True)
        (dep / "index.js").write_text(f"installed at {head}\n")
        return (0, "ok")
    monkeypatch.setattr(leerie, "_run_streaming", fake)
    return runs


def _reviewer_reads_dep(leerie, monkeypatch) -> list[dict]:
    seen: list[dict] = []

    def read_dep(cwd: Path) -> None:
        dep = cwd / "node_modules" / "dep" / "index.js"
        seen.append({"cwd": cwd,
                     "dep": dep.read_text() if dep.exists() else None,
                     "stores": leerie._installed_tree_stores(cwd)})
    _stub_reviewer(leerie, monkeypatch, [], mutate=read_dep)
    return seen


def test_the_reviewer_runs_on_leeries_install_of_the_commit_it_reviews(
        env, monkeypatch):  # noqa: F811
    """#817: it runs the repo's build and test verbs, so its checkout holds
    leerie's install of exactly the reviewed commit, made there before it
    starts. Staging carries no install (leerie installs only its committed
    view), so a checkout given staging's ignored paths had none: the
    reviewer's test runner was "not found"."""
    leerie = env["leerie"]
    _review_env(env)
    st_ = env["staging"]
    _ignore_node_modules(st_)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=st_,
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    runs = _fake_install(leerie, monkeypatch, env)
    seen = _reviewer_reads_dep(leerie, monkeypatch)
    rec = asyncio.run(leerie._run_pr_review(
        env["run_dir"], env["st"], env["caps"], MODELS, EFFORTS))
    assert "error" not in rec, rec
    (r,) = seen
    # The install ran once, in the reviewer's own checkout, at the reviewed
    # commit, and the reviewer read what it made.
    assert [(x["cmd"], x["cwd"], x["head"]) for x in runs] == [
        (["pkg-manager", "install"], r["cwd"], head)]
    assert r["dep"] == f"installed at {head}\n"
    # It runs on that install's stores, the checkout's own.
    assert r["stores"] is not None and r["stores"].name == r["cwd"].name
    # Staging stayed as it was: nothing installed there.
    assert not (st_ / "node_modules").exists()
    assert _porcelain(st_) == ""
    # The checkout, its stores and leerie's record of its install are gone.
    assert not r["cwd"].exists() and not r["stores"].exists()
    assert os.path.realpath(r["cwd"]) not in leerie._DEPS_INSTALLED


def test_the_reviewer_never_reads_an_install_staging_was_left_with(
        env, monkeypatch):  # noqa: F811
    """An install in staging is a leftover of another commit (a re-drive's
    database session installs staging once per process, at the commit it
    had then): the reviewer reads leerie's install of its own commit, not
    staging's, which stays untouched."""
    leerie = env["leerie"]
    _review_env(env)
    st_ = env["staging"]
    _ignore_node_modules(st_)
    (st_ / "node_modules" / "dep").mkdir(parents=True)
    (st_ / "node_modules" / "dep" / "index.js").write_text("stale\n")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=st_,
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    _fake_install(leerie, monkeypatch, env)
    seen = _reviewer_reads_dep(leerie, monkeypatch)
    asyncio.run(leerie._run_pr_review(
        env["run_dir"], env["st"], env["caps"], MODELS, EFFORTS))
    assert [s["dep"] for s in seen] == [f"installed at {head}\n"]
    assert (st_ / "node_modules" / "dep" / "index.js").read_text() \
        == "stale\n"
    assert _porcelain(st_) == ""


def _stub_cwd(leerie, monkeypatch, result: dict) -> list[Path]:
    seen: list[Path] = []

    async def fake(**kw):
        cwd = Path(kw["cwd"])
        seen.append(cwd)
        _readonly_dir(cwd)
        _nested_repo(cwd)
        return result
    monkeypatch.setattr(leerie, "claude_p", fake)
    return seen


def test_ci_checks_runs_outside_staging(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    st_ = env["staging"]
    (st_ / ".github" / "workflows").mkdir(parents=True)
    (st_ / ".github" / "workflows" / "ci.yml").write_text("on: [push]\n")
    subprocess.run(["git", "add", "-A"], cwd=st_, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "ci"], cwd=st_, check=True)
    seen = _stub_cwd(leerie, monkeypatch, {"checks": [], "excluded": []})
    out = asyncio.run(leerie._ci_discover(
        st_, env["st"], env["caps"], env["models"], env["efforts"]))
    assert "skipped" not in out, out
    assert seen and seen[0] != st_ and not seen[0].exists()
    assert _porcelain(st_) == ""


def test_integration_judge_runs_outside_staging(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    st_ = env["staging"]
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=st_,
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    seen = _stub_cwd(leerie, monkeypatch, {
        "merge_reviewed": True, "defects": [], "rationale": "clean"})
    out = asyncio.run(leerie._integration_judge_verdict(
        "feat-001", st_, head, {"intent": "x"}, [], env["caps"], env["st"],
        env["models"], env["efforts"]))
    assert out == ([], [])
    # It judged exactly the merge commit, in a checkout of it.
    assert seen and seen[0] != st_ and not seen[0].exists()
    assert _porcelain(st_) == ""
