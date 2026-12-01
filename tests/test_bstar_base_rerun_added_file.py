"""A base rerun names only the files present on the base (DESIGN §9 *Which
failures are new*; #563).

The run broke an existing test and added a failing test file. B*'s base
rerun used to name the added file too; it does not exist at the base, so the
scoped runner errored with no report, the whole pass had no base result, and
every candidate — the real break included — ended `resource_affected`.
These tests drive the real `_confirm_against_base` against a real git repo
and a real confined pytest suite (`@needs_landlock`).
"""
from __future__ import annotations

import asyncio

from tests.conftest import needs_landlock, run_git_out, skip_without_landlock
from tests.test_bstar_base_verdict_memo import (  # noqa: F401  (fixture)
    CMD, _caps, memo_repo)

_NEW_SUITE = """\
def test_added():
    assert False
"""


def _spy_base_files(leerie, monkeypatch):
    """Each real base rerun's `files`, in order."""
    calls: list[list[str]] = []
    real = leerie._capture_failing_test_ids

    async def wrapped(tree, cmd, st, caps, *, label, **kw):
        if "-base" in label:
            calls.append(list(kw.get("files") or []))
        return await real(tree, cmd, st, caps, label=label, **kw)

    monkeypatch.setattr(leerie, "_capture_failing_test_ids", wrapped)
    return calls


def _add_new_file(staging):
    (staging / "tests" / "test_new.py").write_text(_NEW_SUITE)
    run_git_out(staging, "add", "tests/test_new.py")
    run_git_out(staging, "commit", "-q", "-m", "add test_new")


def _final_ids(leerie, st, staging):
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(staging), CMD, st, _caps(leerie), label="seed",
        log_path=st.run_dir / "logs" / "seed.log", timeout=120, serial=True))
    return got


@needs_landlock
@skip_without_landlock
def test_an_added_failing_file_leaves_the_base_side_measured(
        leerie, memo_repo, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    # The repo's scoped form over named files: a rerun names its files.
    (memo_repo["repo"] / ".leerie" / "config.toml").write_text(
        'test_files_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '{test_files}"\n')
    _add_new_file(staging)
    got = _final_ids(leerie, st, staging)
    regressed = next(c for c in got["ids"] if "test_regressed" in c)
    added = next(c for c in got["ids"] if "test_added" in c)
    cands = [regressed, added]
    id_files = {c: got["files"][c] for c in cands}
    assert id_files[added] == "tests/test_new.py"
    assert id_files[regressed] == "tests/test_b.py"

    base_files = _spy_base_files(leerie, monkeypatch)
    v = asyncio.run(leerie._confirm_against_base(
        st, _caps(leerie), base_sha=base, final_tree=str(staging), cmd=CMD,
        candidates=cands, id_files=id_files, label="t",
        log_path=st.run_dir / "logs" / "t.log", worktree="confirm-base",
        deps_label="t-base", deps_log="t", run_prefix="t", confirm_label="t",
        reuse=True))
    k = leerie.DEFAULT_CAPS["confirm_pairs"]
    assert v["new"] == sorted(cands)
    assert v["resource_affected"] == []
    assert v["no_verdict"] == []
    assert v["pairs_run"] == k
    # The base never names the file it does not have; it still reruns the
    # one it does, every pair.
    assert base_files == [["tests/test_b.py"]] * k


def test_paths_present_at_reads_the_commit_not_the_disk(leerie, tmp_path):
    """A nested file and a directory the commit holds are present; a file
    it lacks is not, even when it is on disk."""
    repo = tmp_path / "r"
    (repo / "tests" / "sub").mkdir(parents=True)
    run_git_out(repo, "init", "-q", "-b", "main")
    run_git_out(repo, "config", "user.email", "t@t")
    run_git_out(repo, "config", "user.name", "t")
    (repo / "tests" / "sub" / "test_x.py").write_text("")
    (repo / "tests" / "test_y.py").write_text("")
    run_git_out(repo, "add", "-A")
    run_git_out(repo, "commit", "-q", "-m", "base")
    sha = run_git_out(repo, "rev-parse", "HEAD")
    (repo / "tests" / "test_new.py").write_text("")
    got = asyncio.run(leerie._paths_present_at(
        repo, sha, ["tests/sub/test_x.py", "tests/sub", "tests/test_new.py",
                    "tests/test_y.py"]))
    assert got == {"tests/sub/test_x.py", "tests/sub", "tests/test_y.py"}
    assert asyncio.run(leerie._paths_present_at(repo, sha, [])) == set()
    assert asyncio.run(leerie._paths_present_at(
        repo, "0" * 40, ["tests/test_y.py"])) is None


@needs_landlock
@skip_without_landlock
def test_a_pass_of_only_added_files_runs_no_base_and_is_new(
        leerie, memo_repo, monkeypatch):
    """A sized pass whose only file the base lacks: its base side is known
    (no such test) without running anything, and the candidate is new."""
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    (memo_repo["repo"] / ".leerie" / "config.toml").write_text(
        'test_files_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '{test_files}"\n')
    _add_new_file(staging)
    got = _final_ids(leerie, st, staging)
    added = next(c for c in got["ids"] if "test_added" in c)
    base_files = _spy_base_files(leerie, monkeypatch)
    v = asyncio.run(leerie._confirm_against_base(
        st, _caps(leerie), base_sha=base, final_tree=str(staging), cmd=CMD,
        candidates=[added], id_files={added: got["files"][added]}, label="t",
        log_path=st.run_dir / "logs" / "t.log", worktree="confirm-base",
        deps_label="t-base", deps_log="t", run_prefix="t", confirm_label="t",
        reuse=True))
    k = leerie.DEFAULT_CAPS["confirm_pairs"]
    assert v["new"] == [added]
    assert v["resource_affected"] == [] and v["no_verdict"] == []
    assert v["pairs_run"] == k
    assert v["per_id"][added] == {"final_failed": k, "base_failed": 0,
                                  "final_runs": k, "base_runs": k}
    assert base_files == []
    # Nothing ran on the base, so nothing is kept as a base measurement.
    key = leerie._base_verdict_memo_key(base, CMD, (), ())
    assert added not in ((st.data.get("base_rerun_memo") or {}).get(key)
                         or {})
