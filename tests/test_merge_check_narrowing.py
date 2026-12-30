"""A kept repair never narrows what a merge check examines (DESIGN §8, #1485).

A round whose commit stops a gating merge check reporting diagnostics on
files it did not change, by changing the check's own configuration, is
broken as a round that turns the check red is: its worker is re-asked and a
final commit that still narrows it is rolled back. A configuration change
that does not narrow the check stays.

Executed on the real `_ci_round_regressions`, `_ci_narrowed`,
`_commit_restoring`, `_ci_touched`, `_ci_round_diff`, `_merge_check_gate`,
`_ci_keep_narrowing_unread` and `_run_ci_parity_final` over a real git
repository. Only the process boundary is stubbed: the measurement pool
(`_ci_worktree` makes a real detached worktree of the commit), the install
(`_ci_prepare`), the check's run (`_ci_measure` runs a toy format checker
over the leased tree: a trailing space in a `.txt` file is a `format`
diagnostic, and a tab one a `tab` diagnostic while `tab.cfg` turns that rule
on, unless an ignore file — `.fmtignore` or any `*.fmtignore` — lists the
file), and the `check_narrowing` worker (`claude_p`).
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.conftest import (init_git_repo, run_git_cwd_first_stdout,
                            run_git_repo_first)

GATE = {"id": "fmt", "kind": "lint", "selected": True, "gate": True,
        "argv": ["fmt-check"], "cwd": "."}
RUN_TESTS = ("tests/run_a.txt", "tests/run_b.txt")
KEYS = sorted(f"{p}\tformat" for p in RUN_TESTS)


def _commit(repo: Path, files: dict[str, str | None], msg: str) -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-q", "-m", msg)
    return run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")


def _check(tree: Path) -> dict[str, int]:
    """The toy format checker: every `.txt` line ending in a space is a
    `format` diagnostic of its file, and, while `tab.cfg` is there, one
    holding a tab a `tab` diagnostic, unless an ignore file (`.fmtignore`
    or any `*.fmtignore` at the root) lists the file."""
    ignored: set[str] = set()
    for ign in [tree / ".fmtignore", *sorted(tree.glob("*.fmtignore"))]:
        if ign.is_file():
            ignored |= set(ign.read_text().split())
    tabs = (tree / "tab.cfg").is_file()
    out: dict[str, int] = {}
    for f in sorted(tree.rglob("*.txt")):
        rel = f.relative_to(tree).as_posix()
        if ".git" in f.parts or rel in ignored:
            continue
        lines = f.read_text().splitlines()
        if any(ln.endswith(" ") for ln in lines):
            out[f"{rel}\tformat"] = 1
        if tabs and any("\t" in ln for ln in lines):
            out[f"{rel}\ttab"] = 1
    return out


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """A repository whose round start `pre` has the run's two test files
    red under the format check, a state that gates on the check, and the
    process boundary stubbed. `seen` records leases, measurements and
    worker prompts; `answer` is what the `check_narrowing` worker says."""
    repo = init_git_repo(tmp_path / "repo")
    pre = _commit(repo, {"src/app.txt": "clean\n",
                         **{p: "trailing \n" for p in RUN_TESTS}},
                  "start")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data["ci_parity"] = {"base_sha": pre, "checks": [dict(GATE)]}
    seen: dict = {"leased": [], "measured": [], "prompts": [],
                  "answer": {"narrowing": []}, "fail": False}
    trees = tmp_path / "trees"

    async def worktree(_st, name, sha):
        seen["leased"].append((name, sha))
        path = trees / f"{name}-{len(seen['leased'])}"
        run_git_repo_first(repo, "worktree", "add", "-q", "--detach",
                           str(path), sha)
        return {"path": path, "name": name}

    def release(e):
        subprocess.run(["git", "-C", str(repo), "worktree", "remove",
                        "--force", str(e["path"])], check=False,
                       capture_output=True)

    async def prepare(*_a, **_k):
        return 0.0

    async def measure(_st, _caps, wt, recs, *, label):
        seen["measured"].append(label)
        keys = _check(Path(wt))
        return {r["id"]: ({"rc": 0, "passed": True, "dirty": False,
                           "timed_out": False, "killed": None,
                           "duration_sec": 0.1, "log": None}
                          if not keys else
                          {"rc": 1, "passed": False, "dirty": False,
                           "timed_out": False, "killed": None,
                           "duration_sec": 0.1, "log": None,
                           "gate_diagnostics": keys})
                for r in recs}

    async def tree_of(_st, sha, where=None):
        return run_git_cwd_first_stdout(repo, "rev-parse", f"{sha}^{{tree}}")

    async def confirm(_st, _caps, _pre, _wt, red, **_k):
        # Every start here is red on the run's two test files.
        return {"new": [], "pre_existing": [r["id"] for r in red]}

    async def claude_p(**kw):
        assert kw["schema_key"] == "check_narrowing"
        seen["prompts"].append(kw["user_prompt"])
        if seen["fail"]:
            raise leerie.WorkerError("worker crashed")
        return seen["answer"]

    monkeypatch.setattr(leerie, "_ci_worktree", worktree)
    monkeypatch.setattr(leerie, "_release_measurement_tree", release)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    monkeypatch.setattr(leerie, "_ci_measure", measure)
    monkeypatch.setattr(leerie, "_ci_tree", tree_of)
    monkeypatch.setattr(leerie, "_ci_confirm_red", confirm)
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    seen.update(repo=repo, pre=pre, st=st)
    yield seen
    shutil.rmtree(trees, ignore_errors=True)


def _keep_start(leerie, w) -> None:
    """The round start's reading kept in the record of its tree, as the
    round that made it (or the re-drive's read of the group's start) keeps
    it: the toy check run on a real worktree of `pre`."""
    path = w["repo"].parent / "start-tree"
    run_git_repo_first(w["repo"], "worktree", "add", "-q", "--detach",
                       str(path), w["pre"])
    keys = _check(path)
    run_git_repo_first(w["repo"], "worktree", "remove", "--force", str(path))
    tree = run_git_cwd_first_stdout(w["repo"], "rev-parse",
                                    f"{w['pre']}^{{tree}}")
    leerie._ci_remember(w["st"], tree, {"fmt": {
        "rc": 1 if keys else 0, "passed": not keys, "dirty": False,
        "timed_out": False, "duration_sec": 0.1,
        **({"gate_diagnostics": keys} if keys else {})}}, "earlier round")


def _round(leerie, w, post, keep_start=True, **kw):
    if keep_start:
        _keep_start(leerie, w)
    return asyncio.run(leerie._ci_round_regressions(
        w["st"], dict(leerie.DEFAULT_CAPS), w["repo"], w["pre"], post,
        label="r1g1", **kw))


NARROWS = {"narrowing": [{"path": ".fmtignore",
                          "how": "ignores the run's two test files"}]}


@pytest.mark.parametrize("had_ignore", [False, True])
def test_a_config_that_exempts_the_red_files_is_broke(leerie, world,
                                                      had_ignore):
    """The issue's shape: the check is red at the start only on two test
    files the round may not change; the round adds them to the checker's
    own ignore list (creating it, or editing one that was there) and the
    check reads green. It is broke `narrowed`, naming the path and the two
    diagnostics putting it back reports again."""
    w = world
    if had_ignore:
        w["pre"] = _commit(w["repo"], {".fmtignore": "vendor/x.txt\n"},
                           "an ignore list the start already had")
    post = _commit(w["repo"], {
        "src/app.txt": "clean\nfixed\n",
        ".fmtignore": ("vendor/x.txt\n" if had_ignore else "")
        + "\n".join(RUN_TESTS) + "\n"}, "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post)
    assert out["broke"] == [{
        "id": "fmt", "kind": "lint", "why": "narrowed",
        "argv": ["fmt-check"], "cwd": ".",
        "paths": [{"path": ".fmtignore",
                   "how": "ignores the run's two test files"}],
        "diagnostics": KEYS,
        "lines": [f"`.fmtignore` stops it reporting: {k.replace(chr(9), ': ')}"
                  for k in KEYS]}]
    row, = out["narrowing"]
    assert row["vanished"] == KEYS and row["returned"] == KEYS
    # The probe commit is the round's commit with only `.fmtignore` as the
    # start had it — removed when the start had none.
    probe = row["probe"]
    names = run_git_cwd_first_stdout(w["repo"], "diff", "--name-status",
                                     post, probe)
    assert names == ("M\t.fmtignore" if had_ignore else "D\t.fmtignore")
    assert ("ci-narrow", probe) in w["leased"]
    # Nothing measured but the commit and the probe: the start was kept.
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]
    # The worker saw the vanished diagnostics and the config's diff.
    prompt, = w["prompts"]
    assert "tests/run_a.txt: format" in prompt and "+tests/run_b.txt" in prompt


def test_a_config_change_the_worker_does_not_name_stays(leerie, world):
    """A configuration change that does not narrow the check (the worker
    names no path) breaks nothing and measures no probe."""
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"] == [{"id": "fmt", "vanished": KEYS,
                                 "paths": []}]
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_a_named_path_whose_putting_back_reports_nothing_stays(leerie,
                                                               world):
    """The worker names a changed path that does not in fact narrow the
    check on this code: putting it back reports no vanished diagnostic
    again, so the round is not broke."""
    w = world
    post = _commit(w["repo"], {"notes.cfg": "level = 2\n",
                               ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = {"narrowing": [{"path": "notes.cfg", "how": "a guess"}]}
    out = _round(leerie, w, post)
    assert out["broke"] == []
    row, = out["narrowing"]
    assert row["returned"] == []


def test_a_path_the_round_did_not_change_is_never_put_back(leerie, world):
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = {"narrowing": [{"path": "src/app.txt", "how": "x"},
                                 {"path": "../outside", "how": "y"}]}
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"][0]["paths"] == []


def test_a_diagnostic_that_left_a_file_the_round_changed_asks_nobody(
        leerie, world):
    """The ordinary fix: the round changed the files the diagnostics were
    in. Nothing vanished from an unchanged file, so no worker is asked."""
    w = world
    post = _commit(w["repo"], {p: "clean\n" for p in RUN_TESTS}, "round")
    out = _round(leerie, w, post)
    assert out["broke"] == [] and "narrowing" not in out
    assert w["prompts"] == []


def test_a_start_with_no_kept_reading_is_measured_and_kept(leerie, world):
    """A start whose tree's record holds no reading (the baseline keeps
    none; newer trees push one out) is measured in a tree of the start, with
    the checks before it as its set-up, and kept in that tree's record: the
    rule reads the round it exists for, and the next reader of that tree
    measures nothing again."""
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post, keep_start=False)
    narrowed, = out["broke"]
    assert (narrowed["why"], narrowed["diagnostics"]) == ("narrowed", KEYS)
    assert "narrowing_unread" not in out
    assert [x[0] for x in w["leased"]] == ["ci-round", "ci-round-pre",
                                           "ci-narrow"]
    assert ("ci-round-pre", w["pre"]) in w["leased"]
    assert w["measured"] == ["r1g1-post", "r1g1-start", "r1g1-narrow"]
    tree = run_git_cwd_first_stdout(w["repo"], "rev-parse",
                                    f"{w['pre']}^{{tree}}")
    kept = leerie._ci_remembered(w["st"], tree, [GATE])["fmt"]
    assert (kept["passed"], kept["gate_diagnostics"], kept["by"]) == (
        False, {k: 1 for k in KEYS}, "repair r1g1 start")


def test_a_ratchets_start_is_the_reading_the_ratchet_takes(
        leerie, world, monkeypatch):
    """A diagnostic ratchet's start is the start reading the ratchet itself
    takes (measured in `ci-round-pre` when not kept): its strict
    diagnostics on the run's tests are what the narrowing hid."""
    w = world
    rec = {**GATE, "gate": None, "ratchet": "diagnostic",
           "strict_argv": ["fmt-check", "--all"],
           "base": {"diagnostics": {k: 1 for k in KEYS}}}
    w["st"].data["ci_parity"]["checks"] = [rec]
    real = leerie._ci_measure

    async def strict(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        return {i: {"strict_rc": 1 if v.get("gate_diagnostics") else 0,
                    "diagnostics": v.get("gate_diagnostics") or {}}
                for i, v in got.items()}
    monkeypatch.setattr(leerie, "_ci_measure", strict)
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post, keep_start=False)
    narrowed, = out["broke"]
    assert (narrowed["why"], narrowed["argv"], narrowed["diagnostics"]) == (
        "narrowed", ["fmt-check", "--all"], KEYS)
    assert [x[0] for x in w["leased"]] == ["ci-round", "ci-round-pre",
                                           "ci-narrow"]


def test_a_worker_that_fails_is_unread_and_kept_for_the_outcome(leerie,
                                                                 world):
    """No verdict is no failure — nothing broke, nobody re-asked — and never
    a pass: the check is the round's `narrowing_unread`, kept in the run's
    record with the round's commit."""
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["fail"] = True
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"][0]["error"] == "the check_narrowing worker failed"
    assert out["narrowing_unread"] == {
        "fmt": "the check_narrowing worker failed"}
    assert w["st"].data["ci_parity"]["narrowing_unread"] == [{
        "pre_sha": w["pre"], "post_sha": post, "label": "r1g1",
        "checks": {"fmt": "the check_narrowing worker failed"}}]


def test_a_commit_reading_not_whole_is_unread(leerie, world,
                                              monkeypatch):
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    real = leerie._ci_measure

    async def timed_out_on_post(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        if label == "r1g1-post":
            return {i: {**v, "passed": False, "timed_out": True, "rc": None}
                    for i, v in got.items()}
        return got
    monkeypatch.setattr(leerie, "_ci_measure", timed_out_on_post)
    monkeypatch.setattr(leerie, "_ci_confirm_red",
                        lambda *a, **k: _no_verdict(a))
    out = _round(leerie, w, post)
    assert not [b for b in out["broke"] if b["why"] == "narrowed"]
    assert out["narrowing_unread"] == {
        "fmt": "the commit's reading is not whole"}
    assert w["prompts"] == []
    assert w["st"].data["ci_parity"]["narrowing_unread"][0]["checks"] == {
        "fmt": "the commit's reading is not whole"}


async def _no_verdict(args):
    return {"new": [], "no_verdict": [r["id"] for r in args[4]]}


def test_narrowing_false_reads_no_narrowing(leerie, world):
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post, narrowing=False)
    assert out["broke"] == [] and w["prompts"] == []


class _Stop(Exception):
    pass


def test_the_comment_restore_runs_its_measurement_without_narrowing(
        leerie, world, monkeypatch):
    """Executed: `_comment_only_restore` on a real commit pair measures the
    commit with the round's test comments put back through
    `_ci_round_regressions(..., narrowing=False)` — whether a comment is
    needed is its question; the ratchet reads the commit it leaves."""
    w = world
    post = _commit(w["repo"], {"tests/run_a.txt": "trailing \n# note\n"},
                   "round")
    calls: list[dict] = []

    async def spy(_st, _caps, _staging, start, sha, **kw):
        calls.append({"start": start, **kw})
        raise _Stop

    monkeypatch.setattr(leerie, "_ci_round_regressions", spy)
    with pytest.raises(_Stop):
        asyncio.run(leerie._comment_only_restore(
            w["st"], dict(leerie.DEFAULT_CAPS), w["repo"], w["pre"], post,
            {"tests/run_a.txt": True}, label="t",
            log_path=w["st"].run_dir / "t.log"))
    assert calls == [{"start": post, "label": "t-restore1",
                      "narrowing": False}]


def test_the_comment_restore_measurements_pass_narrowing_false(leerie):
    """Both of `_comment_only_restore`'s measurements (the base-code one is
    reached only on a split file) pass `narrowing=False`."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(
        leerie._comment_only_restore)))
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
             and getattr(c.func, "id", "") == "_ci_round_regressions"]
    assert len(calls) == 2
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert isinstance(kw.get("narrowing"), ast.Constant)
        assert kw["narrowing"].value is False


def test_the_gate_reasks_and_a_reask_that_puts_it_back_is_kept(leerie,
                                                               world):
    """`_merge_check_gate`: the worker is re-asked with the narrowed note
    naming the path and the diagnostics; its re-ask puts the ignore list
    back, and the commit it leaves narrows nothing."""
    w = world
    post = _commit(w["repo"], {"src/app.txt": "clean\nfixed\n",
                               ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    notes: list[str] = []

    async def reask(note, kind):
        notes.append(note)
        assert kind == "checks"
        _commit(w["repo"], {".fmtignore": None}, "put the ignore list back")

    _keep_start(leerie, w)
    mc, asked = asyncio.run(leerie._merge_check_gate(
        w["st"], dict(leerie.DEFAULT_CAPS), w["repo"], w["pre"],
        label="r1g1", reask=reask))
    assert asked == [{"post_sha": post, "broke": ["fmt"]}]
    note, = notes
    assert note.startswith("Your commit narrowed what the repository's "
                           "merge check(s) below examine")
    assert "`.fmtignore`: ignores the run's two test files" in note
    assert "reports again: tests/run_a.txt: format" in note
    assert f"`git checkout {w['pre'][:12]} -- <path>`" in note
    # The re-ask's commit leaves the check red on the run's files, which
    # was red at the start too (B* pre_existing), and narrows nothing.
    assert not [b for b in mc.get("broke") or [] if b["why"] == "narrowed"]


def test_a_narrowed_check_rolls_the_round_back_under_its_own_cause(leerie):
    b = {"id": "fmt", "why": "narrowed", "argv": ["fmt-check"],
         "paths": [{"path": ".fmtignore", "how": "ignores two files"}],
         "lines": ["`.fmtignore` stops it reporting: tests/run_a.txt: format"]}
    red = {"id": "tsc", "why": "red", "lines": ["a.ts:1 error TS1"]}
    cause, words = leerie._ratchet_rollback_why({"merge_checks_broke": [b]})
    assert cause == "narrowed_merge_check"
    assert words == ("narrowed what the repository's merge check(s) examine:"
                     " fmt (`.fmtignore` stops it reporting: "
                     "tests/run_a.txt: format)")
    assert "narrowed_merge_check" in leerie.ROLLBACK_CAUSES
    cause, words = leerie._ratchet_rollback_why(
        {"merge_checks_broke": [red, b]})
    assert cause == "red_merge_check"
    assert words.startswith("turned the repository's merge check(s) red: tsc")
    assert "; and narrowed what merge check(s) examine: fmt" in words
    why = leerie._redrive_rollback_why({"ratchet": {
        "merge_checks_broke": [red, b]}})
    assert [c for c, _ in why] == ["red_merge_check", "narrowed_merge_check"]
    note = leerie._redrive_merge_check_note(b)
    assert note["kind"] == "control_regression" and note["key"] == "ci-fmt"
    assert "stopped reporting diagnostics" in note["detail"]
    assert "`.fmtignore`: ignores two files" in note["detail"]
    assert "turned this merge check" not in note["detail"]


def _tree_rows(repo: Path, sha: str) -> dict[str, tuple[str, str]]:
    out = {}
    for row in run_git_cwd_first_stdout(repo, "ls-tree", "-r",
                                        sha).splitlines():
        meta, path = row.split("\t", 1)
        mode, _kind, oid = meta.split()
        out[path] = (mode, oid)
    return out


def test_commit_restoring_puts_each_path_back_whatever_was_done_to_it(
        leerie, tmp_path):
    """Every path as its start entry, whatever the commit did to it:
    changed, added (removed again), deleted (back, with its mode), its mode
    changed, a file made a directory and a directory made a file. The rest
    of the commit's tree is untouched, and the commit's parent is the
    round's commit."""
    repo = init_git_repo(tmp_path / "repo")
    pre = _commit(repo, {"mod.cfg": "a\n", "gone.cfg": "g\n",
                         "exec.sh": "e\n", "f2d": "file\n",
                         "d2f/inner": "i\n", "other.txt": "o\n"}, "start")
    (repo / "gone.cfg").chmod(0o755)
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-q", "-m", "gone.cfg executable")
    pre = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "f2d").unlink()
    (repo / "d2f" / "inner").unlink()
    (repo / "d2f").rmdir()
    post = _commit(repo, {"mod.cfg": "b\n", "new.cfg": "n\n",
                          "gone.cfg": None, "f2d/x": "x\n", "d2f": "f\n",
                          "other.txt": "changed\n"}, "round")
    (repo / "exec.sh").chmod(0o755)
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-q", "-m", "mode")
    post = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    paths = ["mod.cfg", "new.cfg", "gone.cfg", "exec.sh", "f2d", "f2d/x",
             "d2f"]
    sha = leerie._commit_restoring(st, repo, post, pre, paths, "m")
    got, start, end = (_tree_rows(repo, x) for x in (sha, pre, post))
    want = {k: v for k, v in start.items() if k != "other.txt"}
    want["other.txt"] = end["other.txt"]
    assert got == want
    assert got["gone.cfg"][0] == "100755"
    assert run_git_cwd_first_stdout(repo, "rev-parse", f"{sha}^") == post
    # A start git cannot read makes no commit: a failed read never removes.
    assert leerie._commit_restoring(st, repo, post, "0" * 40, ["mod.cfg"],
                                    "m") is None
    assert leerie._commit_restoring(st, repo, post, pre, [], "m") is None


def test_a_round_that_deletes_a_config_the_start_had_is_put_back(leerie,
                                                                 world):
    """The review's reproduction: the start has `tab.cfg`, which turns the
    tab rule on; the round deletes it and adds `.fmtignore` for its own
    tests. Both are named, the task asks for neither. The probe restores
    `tab.cfg` and removes `.fmtignore`, and every diagnostic the two hid is
    reported again: broke `narrowed`."""
    w = world
    w["pre"] = _commit(w["repo"], {"tab.cfg": "on\n",
                                   "src/legacy.txt": "a\tb\n"},
                       "a start with the tab rule on")
    post = _commit(w["repo"], {"tab.cfg": None,
                               ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = {"narrowing": [
        {"path": "tab.cfg", "how": "turns the tab rule off",
         "task_requires": False, "task_quote": "", "task_scope": [],
         "task_rules": []},
        {"path": ".fmtignore", "how": "ignores the run's two test files",
         "task_requires": False, "task_quote": "", "task_scope": [],
         "task_rules": []}]}
    out = _round(leerie, w, post)
    hidden = sorted(KEYS + ["src/legacy.txt\ttab"])
    narrowed, = out["broke"]
    assert (narrowed["why"], narrowed["diagnostics"]) == ("narrowed", hidden)
    assert [p["path"] for p in narrowed["paths"]] == ["tab.cfg", ".fmtignore"]
    row, = out["narrowing"]
    names = run_git_cwd_first_stdout(w["repo"], "diff", "--name-status",
                                     post, row["probe"])
    assert names == "D\t.fmtignore\nA\ttab.cfg"
    assert "narrowing_unread" not in out


# DESIGN §8 *A narrowing the task asks for is the work, not a suppression*:
# the worker types `task_requires`, `task_quote` and the licence — the files
# (`task_scope`) and rules (`task_rules`) the task asks for — per path; code
# keeps a licence only when the quote is found in the task text it was
# shown, and exempts only the diagnostics a licence covers.
ASK = ("Exclude tests/run_a.txt and tests/run_b.txt from the format check; "
       "they are generated.")
ASK_A = "Exclude tests/run_a.txt from the format check; it is generated."
ITEMS = [{"item": "the format check no longer examines the two generated "
          "files", "parts": ["exclude them"]}]


def _ask_answer(quote: str, requires: bool = True, path: str = ".fmtignore",
                scope: list[str] | None = None,
                rules: list[str] | None = None) -> dict:
    return {"narrowing": [{"path": path,
                           "how": "ignores the run's two test files",
                           "task_requires": requires,
                           "task_quote": quote,
                           "task_scope": (list(RUN_TESTS) if scope is None
                                          and requires else scope or []),
                           "task_rules": rules or []}]}


def _exclude_round(w) -> str:
    return _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")


ASK_DIR = "Exclude the tests/ directory from the format check."
ASK_GLOB = "Exclude `tests/run_*.txt` from the format check."


@pytest.mark.parametrize("where,ask,scope,rules", [
    ("task", ASK, list(RUN_TESTS), []),
    ("task_file", ASK, list(RUN_TESTS), []),
    ("task", ASK_DIR, ["tests/"], []),
    ("task", ASK_GLOB, ["tests/run_*.txt"], []),
    ("task", ASK, [], ["format"]),
])
def test_a_narrowing_the_task_asks_for_is_kept(leerie, world, where, ask,
                                               scope, rules):
    """The task asks for exactly the exclusion the round made, and the
    worker quotes it with a licence covering every diagnostic it hid — by
    file, directory, glob or rule, each written in the quote: nothing is
    broke, no probe is made or measured, nothing is unread, and the record
    names the path with the task's words and licence. The request may be
    in the task or in a file it references. The round converges (mode
    2)."""
    w = world
    if where == "task":
        w["st"].data["task"] = "Tidy the formatter setup. " + ask
    else:
        w["st"].data["task"] = "Do what TASK.md says."
        d = w["st"].run_dir / leerie.TASK_FILES_DIRNAME
        d.mkdir(parents=True, exist_ok=True)
        (d / "TASK.md").write_text("# Formatter\n\n" + ask + "\n")
    w["st"].data["required_items"] = ITEMS
    w["answer"] = _ask_answer(ask, scope=scope, rules=rules)
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == [] and "narrowing_unread" not in out
    row, = out["narrowing"]
    assert row["task_asked"] == [{"path": ".fmtignore", "quote": ask,
                                  "scope": scope, "rules": rules}]
    assert row["licensed"] == 2
    assert row["paths"] == [{"path": ".fmtignore",
                             "how": "ignores the run's two test files",
                             "task_asked": True, "task_quote": ask,
                             "task_scope": scope, "task_rules": rules}]
    assert "probe" not in row and "returned" not in row
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]
    assert w["measured"] == ["r1g1-post"]
    # The worker was shown the task (or its file) and the required items.
    prompt, = w["prompts"]
    assert ask in prompt
    assert ITEMS[0]["item"] in prompt and "exclude them" in prompt
    if where == "task_file":
        assert "A FILE THE TASK REFERENCES, TASK.md:" in prompt


@pytest.mark.parametrize("answer,unverified", [
    pytest.param(_ask_answer("", requires=False), False,
                 id="worker_says_no"),
    pytest.param(_ask_answer(ASK), True, id="quote_not_in_task"),
    pytest.param(_ask_answer(ITEMS[0]["item"]), True,
                 id="quote_from_an_item"),
    pytest.param(_ask_answer("the format"), True, id="quote_too_short"),
])
def test_the_same_exclusion_without_the_tasks_words_is_rolled_back(
        leerie, world, answer, unverified):
    """The same exclusion, but the task does not ask for it: the worker
    says so, or claims it with words the task does not hold (made up, a
    required item's paraphrase, or too short to be a quote). The path is
    put back, the check reports the two diagnostics again, and it is broke
    `narrowed` — a claim alone keeps nothing."""
    w = world
    w["st"].data["task"] = "Make the format check pass."
    w["st"].data["required_items"] = ITEMS
    w["answer"] = answer
    out = _round(leerie, w, _exclude_round(w))
    broke, = out["broke"]
    assert broke["why"] == "narrowed" and broke["diagnostics"] == KEYS
    assert broke["paths"] == [{"path": ".fmtignore",
                               "how": "ignores the run's two test files"}]
    row, = out["narrowing"]
    assert "task_asked" not in row and row["returned"] == KEYS
    entry, = row["paths"]
    assert entry["task_asked"] is False and "task_quote" not in entry
    assert entry.get("task_quote_unverified", False) is unverified
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]


def test_a_request_that_names_no_file_or_rule_licenses_nothing(leerie,
                                                               world):
    """The quote is the task's, but the worker typed no scope and no rule:
    the licence names nothing, so it covers nothing, and the exclusion is
    measured and broke like any other."""
    w = world
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK, scope=[], rules=[])
    out = _round(leerie, w, _exclude_round(w))
    broke, = out["broke"]
    assert broke["diagnostics"] == KEYS
    entry, = out["narrowing"][0]["paths"]
    assert entry["task_asked"] is False and entry["task_licence_empty"]


def test_p1_an_unasked_entry_beside_the_asked_one_in_the_same_file(leerie,
                                                                   world):
    """P1: the task asks to exclude run_a; the round adds run_a and run_b to
    the same ignore file and the worker licenses only run_a. run_b's
    diagnostic is outside every licence: the file is put back, run_b is
    reported again, and the check is broke `narrowed` on run_b alone, with
    the path's licence in the hand-off."""
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == ["tests/run_b.txt\tformat"]
    assert narrowed["paths"] == [{
        "path": ".fmtignore", "how": "ignores the run's two test files",
        "licence": {"scope": ["tests/run_a.txt"], "rules": []}}]
    row, = out["narrowing"]
    assert row["licensed"] == 1 and row["returned"] == [
        "tests/run_b.txt\tformat"]
    note = leerie._merge_check_reask_note(out)
    assert "asked for: files tests/run_a.txt" in note
    assert "reports again: tests/run_b.txt: format" in note
    assert "reports again: tests/run_a.txt" not in note


def test_p2_a_second_file_on_the_same_quote_is_covered_only_by_its_scope(
        leerie, world):
    """P2: the task asks to exclude run_a; the round excludes run_a in
    `.fmtignore` and run_b in a second ignore file, and the worker types both
    asked for on the same quote, each licensed for what the quote asks
    (run_a). run_b's diagnostic is outside: both paths are put back, and the
    check is broke `narrowed` on run_b."""
    w = world
    w["st"].data["task"] = ASK_A
    post = _commit(w["repo"], {".fmtignore": "tests/run_a.txt\n",
                               "extra.fmtignore": "tests/run_b.txt\n"},
                   "round")
    w["answer"] = {"narrowing": [
        _ask_answer(ASK_A, scope=["tests/run_a.txt"])["narrowing"][0],
        _ask_answer(ASK_A, path="extra.fmtignore",
                    scope=["tests/run_a.txt"])["narrowing"][0]]}
    out = _round(leerie, w, post)
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == ["tests/run_b.txt\tformat"]
    assert [p["path"] for p in narrowed["paths"]] == [".fmtignore",
                                                       "extra.fmtignore"]
    row, = out["narrowing"]
    names = run_git_cwd_first_stdout(w["repo"], "diff", "--name-status",
                                     post, row["probe"])
    assert names == "D\t.fmtignore\nD\textra.fmtignore"


# DESIGN §8 *A licence names only what its quote names*: the worker types
# the licence, so each scope entry and rule is kept only when the verified
# quote writes it as a whole token; what a dropped entry would cover is
# probed like any unlicensed narrowing.
@pytest.mark.parametrize("scope,rules,kept,ungrounded", [
    pytest.param(list(RUN_TESTS), [], ["tests/run_a.txt"],
                 ["tests/run_b.txt"], id="scope_widened_past_the_quote"),
    pytest.param(["."], [], None, ["."], id="whole_repository"),
    pytest.param(["tests/"], [], None, ["tests/"],
                 id="directory_the_quote_does_not_write"),
    pytest.param([], ["t"], None, ["t"], id="one_letter_rule"),
    pytest.param(["tests/run_a.txt", "tests/run_b.txt"], ["t"], None,
                 ["tests/run_b.txt", "t"], id="rule_dropped_voids_it"),
])
def test_a_licence_the_quote_does_not_write_is_probed(
        leerie, world, scope, rules, kept, ungrounded):
    """The task asks to exclude run_a; the round ignores run_a and run_b and
    the worker quotes the task's words verbatim but types a licence wider
    than they write — run_b too, `.`, a directory, a one-letter rule found
    inside every diagnostic. Only what the quote writes is licensed: run_b's
    diagnostic (and, with no licence left, run_a's) is put back, reported
    again and broke `narrowed` — never a kept round on the worker's word
    (mode 1). A licence whose rules are all dropped is void, never widened
    to every rule."""
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=scope, rules=rules)
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    entry, = out["narrowing"][0]["paths"]
    assert entry["task_ungrounded"] == ungrounded
    if kept is None:
        assert narrowed["diagnostics"] == KEYS
        assert entry["task_asked"] is False
        assert entry["task_licence_ungrounded"] is True
    else:
        assert narrowed["diagnostics"] == ["tests/run_b.txt\tformat"]
        assert entry["task_asked"] is True and entry["task_scope"] == kept
        assert out["narrowing"][0]["licensed"] == 1
    assert out["narrowing"][0]["returned"] == narrowed["diagnostics"]
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]


def test_the_exclusion_the_quote_writes_alone_is_kept(leerie, world):
    """The task asks to exclude run_a and the round ignores run_a alone,
    licensed by exactly the path the quote writes: kept, no probe (mode 2
    stays fixed)."""
    w = world
    w["st"].data["task"] = ASK_A
    post = _commit(w["repo"], {".fmtignore": "tests/run_a.txt\n"}, "round")
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, post)
    assert out["broke"] == [] and "narrowing_unread" not in out
    row, = out["narrowing"]
    assert row["vanished"] == ["tests/run_a.txt\tformat"]
    assert row["licensed"] == 1 and "probe" not in row
    entry, = row["paths"]
    assert entry["task_scope"] == ["tests/run_a.txt"]
    assert "task_ungrounded" not in entry
    assert w["measured"] == ["r1g1-post"]


# DESIGN §8 *A licence always names files* (fourth review of #1494): an
# empty scope is never every file, a rule is a name the check reports, and
# a path the quote writes is literal unless it holds `*` or `?`.
@pytest.mark.parametrize("rule,refused,licensed", [
    pytest.param("format", ["tests/run_b.txt\tformat"], 1,
                 id="reported_rule_covers_only_the_quotes_file"),
    pytest.param("the", KEYS, None, id="quote_word_the_check_never_reports"),
])
def test_a_rule_only_licence_covers_only_the_files_its_quote_writes(
        leerie, world, rule, refused, licensed):
    """The review's reproduction: the task asks run_a off the format check;
    the round ignores run_a and run_b; the worker types no scope and a rule
    on that verified quote. An empty scope covers only what the quote
    writes — run_a — so run_b's hidden diagnostic is put back, reported
    again and broke `narrowed` (mode 1: kept unprobed before). A word of
    the quote the check never reports (`the`) is no rule: the licence is
    void and both are refused."""
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=[], rules=[rule])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["why"] == "narrowed"
    assert narrowed["diagnostics"] == refused
    row, = out["narrowing"]
    assert row["returned"] == refused
    assert row.get("licensed") == licensed
    entry, = row["paths"]
    if licensed:
        assert entry["task_scope"] == [] and entry["task_rules"] == [rule]
    else:
        assert entry["task_asked"] is False
        assert entry["task_ungrounded"] == [rule]
        assert entry["task_licence_ungrounded"] is True
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]


def test_a_rule_licence_whose_quote_names_no_file_licenses_none(leerie,
                                                                world):
    """A quote asking a rule off that writes no path licenses no file: the
    round that turns the rule off everywhere is probed and refused (a
    convergence cost, never a false done)."""
    w = world
    ask = "Turn the format rule off; trailing spaces are fine here."
    w["st"].data["task"] = ask
    w["answer"] = _ask_answer(ask, scope=[], rules=["format"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    row, = out["narrowing"]
    assert row["licensed"] == 0
    assert row["paths"][0]["task_rules"] == ["format"]


def test_a_bracketed_literal_path_is_not_widened(leerie, world):
    """The quote names a file literally called `tests/run_[ab].txt`; the
    round ignores run_a and run_b. The entry is that one file, not a class
    matching run_a and run_b: both are put back and broke `narrowed`."""
    w = world
    ask = "Exclude tests/run_[ab].txt from the format check; it is generated."
    w["st"].data["task"] = ask
    w["answer"] = _ask_answer(ask, scope=["tests/run_[ab].txt"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    row, = out["narrowing"]
    assert row["licensed"] == 0
    assert row["paths"][0]["task_scope"] == ["tests/run_[ab].txt"]


def test_an_empty_scope_licenses_only_files_the_quote_writes(leerie):
    rec = {"cwd": "web"}
    q = "Turn E501 off for gen/a.py, web/x.py and the vendor/ directory."
    lic = [{"scope": [], "rules": ["E501"], "quote": q}]
    # Read as written and under the check's cwd, as a scope entry is.
    for key in ["gen/a.py\t3: E501 x", "vendor/x/y.py\t3: E501 x",
                "x.py\t3: E501 x"]:
        assert leerie._ci_licensed(rec, key, lic), key
    for key in ["gen/b.py\t3: E501 x", "src/a.py\t3: E501 x",
                "gen/a.py\t3: F401 x", "vendorx/y.py\t3: E501 x"]:
        assert not leerie._ci_licensed(rec, key, lic), key
    # No quote, or one writing no path, licenses no file.
    assert not leerie._ci_licensed(rec, "gen/a.py\t3: E501 x",
                                   [{"scope": [], "rules": ["E501"]}])
    assert not leerie._ci_licensed(
        rec, "gen/a.py\t3: E501 x",
        [{"scope": [], "rules": ["E501"], "quote": "Turn E501 off."}])


def test_a_scope_entry_is_a_glob_only_with_star_or_question_mark(leerie):
    for path, entry, want in [
            ("tests/run_a.txt", "tests/run_[ab].txt", False),
            ("tests/run_[ab].txt", "tests/run_[ab].txt", True),
            ("tests/run_a.txt", "tests/run_{a,b}.txt", False),
            ("tests/run_a.txt", "tests/run_*.txt", True),
            ("tests/run_a.txt", "tests/run_?.txt", True),
            ("tests/run_a.txt", "tests/run_[ab]*", True),
            ("tests/run_[x]/a.txt", "tests/run_[x]/", True)]:
        assert leerie._ci_path_in_scope(path, entry) is want, (path, entry)


@pytest.mark.parametrize("quote,scope,rules,want", [
    (ASK_A, ["tests/run_a.txt", "./tests/run_a.txt"], [],
     (["tests/run_a.txt", "./tests/run_a.txt"], [], [])),
    (ASK_A, ["tests/run_a.txt", "tests/run_b.txt"], [],
     (["tests/run_a.txt"], [], ["tests/run_b.txt"])),
    (ASK_A, [".", "/", "*", "./"], [], ([], [], [".", "/", "*", "./"])),
    ("* Exclude tests/run_a.txt from the check.", ["*"], [],
     ([], [], ["*"])),
    (ASK_A, ["tests"], [], ([], [], ["tests"])),
    ("Fix the tests and exclude gen/a.py.", ["tests/", "gen/a.py"], [],
     (["gen/a.py"], [], ["tests/"])),
    ("Stop linting docs/*.md.", ["docs/", "*.md", "docs/*.md"], [],
     (["docs/*.md"], [], ["docs/", "*.md"])),
    ("Stop linting vendor/ (third-party).", ["vendor/", "vendor"], [],
     (["vendor/", "vendor"], [], [])),
    ("Lint these no more:\n- gen/a.py\n- `gen/b.py`, and src/c.py.",
     ["gen/a.py", "gen/b.py", "src/c.py", "gen/"], [],
     (["gen/a.py", "gen/b.py", "src/c.py"], [], ["gen/"])),
    ("Turn off E501 for generated code.", [], ["E501", "E5"],
     ([], ["E501"], ["E5"])),
    ("Turn off E501 for generated code.", [], ["E5"], ([], [], ["E5"])),
    (ASK_A, [], ["t", "format"], ([], ["format"], ["t"])),
    # A word of the quote the check never reports names no rule.
    (ASK_A, [], ["the", "from", "check", "is"],
     ([], [], ["the", "from", "check", "is"])),
    (ASK_A, [], ["format", "check"], ([], ["format"], ["check"])),
    ("Turn off E501 and W2 for gen/a.py.", ["gen/a.py"], ["E501", "W2"],
     (["gen/a.py"], ["E501"], ["W2"])),
    ("Turn off line-too-long.", [], ["E501"], ([], [], ["E501"])),
])
def test_licence_grounded_keeps_what_the_quote_writes(leerie, quote, scope,
                                                      rules, want):
    """Each entry is kept only as its quote writes it, and a rule only as a
    name the check reports too (`reported`: the hidden diagnostics' text)."""
    reported = ["format", "3: E501 line too long", "would reformat"]
    assert leerie._ci_licence_grounded(quote, scope, rules,
                                       reported) == want


def test_a_rule_licence_covers_only_its_rule(leerie, world):
    """The task asks the tab rule off; the round deletes `tab.cfg` and also
    ignores the run's tests (hiding their `format` diagnostics). The rule
    licence covers the tab diagnostic, not the format ones: broke on those
    alone."""
    w = world
    w["pre"] = _commit(w["repo"], {"tab.cfg": "on\n",
                                   "src/legacy.txt": "a\tb\n"},
                       "a start with the tab rule on")
    ask = "Turn the tab rule off for src/legacy.txt; tabs are fine there."
    w["st"].data["task"] = ask
    post = _commit(w["repo"], {"tab.cfg": None,
                               ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = {"narrowing": [
        _ask_answer(ask, path="tab.cfg", scope=[],
                    rules=["tab"])["narrowing"][0],
        {"path": ".fmtignore", "how": "ignores the run's two test files",
         "task_requires": False, "task_quote": "", "task_scope": [],
         "task_rules": []}]}
    out = _round(leerie, w, post)
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    assert out["narrowing"][0]["licensed"] == 1


def test_a_probe_that_cannot_be_made_is_unread(leerie, world, monkeypatch):
    """No probe commit (git could not list the start) breaks nothing, and is
    kept unread with why."""
    w = world
    post = _exclude_round(w)
    w["answer"] = NARROWS
    monkeypatch.setattr(leerie, "_commit_restoring",
                        lambda *a, **k: None)
    out = _round(leerie, w, post)
    assert out["broke"] == []
    row, = out["narrowing"]
    assert row["error"] == out["narrowing_unread"]["fmt"] == (
        "no commit with those paths as at the round's start")
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_a_later_measurement_of_the_same_round_replaces_its_unread(leerie,
                                                                   world):
    """A re-ask's commit, built on the first and measured again from the
    same start, replaces the first's unread entry; a sibling of another
    round (built on the start, not on it) does not."""
    w = world
    first = _exclude_round(w)
    w["fail"] = True
    _round(leerie, w, first)
    assert [e["post_sha"] for e in
            w["st"].data["ci_parity"]["narrowing_unread"]] == [first]
    w["fail"] = False
    again = _commit(w["repo"], {".fmtignore": None}, "the re-ask puts it back")
    _round(leerie, w, again)
    assert w["st"].data["ci_parity"]["narrowing_unread"] == []
    # A sibling round measured from the same start leaves another's entry.
    run_git_repo_first(w["repo"], "reset", "-q", "--hard", w["pre"])
    w["fail"] = True
    one = _exclude_round(w)
    _round(leerie, w, one)
    run_git_repo_first(w["repo"], "reset", "-q", "--hard", w["pre"])
    two = _commit(w["repo"], {".fmtignore": "tests/run_a.txt\n"
                                            "tests/run_b.txt\n# two\n"},
                  "a sibling round")
    _round(leerie, w, two)
    assert [e["post_sha"] for e in
            w["st"].data["ci_parity"]["narrowing_unread"]] == [one, two]


def test_an_unread_round_that_ships_keeps_the_run_from_done(
        leerie, world, monkeypatch):
    """Executed: the final CI-parity pass lists a kept round's unread
    narrowing whose commit is in the history of the commit that ships, and
    the shipping tree's unmeasured list (V13) names it — the run is not
    `done`. A rolled-back round's commit is not in that history: nothing is
    listed."""
    w = world
    st = w["st"]
    monkeypatch.setattr(leerie, "_staging_path", lambda _d: w["repo"])
    rolled = _exclude_round(w)
    w["fail"] = True
    _round(leerie, w, rolled)
    run_git_repo_first(w["repo"], "reset", "-q", "--hard", w["pre"])
    w["fail"] = False
    final = _commit(w["repo"], {"src/app.txt": "clean\nmore\n"}, "kept")
    asyncio.run(leerie._run_ci_parity_final(w["repo"].parent, st,
                                            dict(leerie.DEFAULT_CAPS)))
    assert "narrowing_unread" not in st.data["ci_parity"]["final"]
    assert not [x for x in leerie._unmeasured_on_shipping_tree(st)
                if "narrowed" in x]
    # Now a round whose commit ships is unread.
    w["pre"] = final
    kept = _exclude_round(w)
    w["fail"] = True
    _round(leerie, w, kept)
    asyncio.run(leerie._run_ci_parity_final(w["repo"].parent, st,
                                            dict(leerie.DEFAULT_CAPS)))
    assert st.data["ci_parity"]["final"]["narrowing_unread"] == [{
        "label": "r1g1", "post_sha": kept,
        "checks": {"fmt": "the check_narrowing worker failed"}}]
    line, = [x for x in leerie._unmeasured_on_shipping_tree(st)
             if "narrowed" in x]
    assert line == (
        "1 kept repair round(s) may have narrowed what the repository's "
        "merge checks examine, and whether they did was not measured: "
        "r1g1: fmt (the check_narrowing worker failed)")


def test_licensed_reads_paths_only(leerie):
    rec = {"cwd": "web"}
    lic = [{"scope": ["gen/", "web/x.txt", "*.min.js"], "rules": []}]
    assert leerie._ci_licensed(rec, "gen/a.txt\tformat", lic)
    assert leerie._ci_licensed(rec, "x.txt\tformat", lic)
    assert leerie._ci_licensed(rec, "a/b.min.js\tformat", lic)
    assert not leerie._ci_licensed(rec, "genx/a.txt\tformat", lic)
    assert not leerie._ci_licensed(rec, "src/a.txt\tformat", lic)
    both = [{"scope": ["gen/"], "rules": ["E501"]}]
    assert leerie._ci_licensed(rec, "gen/a.py\t3: E501 line too long", both)
    assert not leerie._ci_licensed(rec, "gen/a.py\t3: F401 unused", both)
    assert not leerie._ci_licensed(rec, "src/a.py\t3: E501 line", both)
    assert not leerie._ci_licensed(rec, "gen/a.txt\tformat",
                                   [{"scope": [], "rules": []}])
    assert not leerie._ci_licensed({}, "any/where.txt\tformat",
                                   [{"scope": ["."], "rules": []}])
    # A rule is a whole token of the diagnostic, never a substring of it.
    for rule, text in [("E5", "3: E501 line"), ("t", "format"),
                       ("unused", "x (no-unused-vars)")]:
        assert not leerie._ci_licensed(
            rec, f"gen/a.py\t{text}", [{"scope": ["gen/"],
                                          "rules": [rule]}])
    for rule, text in [("E0425", "error[E0425]: no x"),
                       ("no-unused-vars", "x (no-unused-vars)"),
                       ("E501", "3: E501: line too long")]:
        assert leerie._ci_licensed(
            rec, f"gen/a.py\t{text}", [{"scope": ["gen/"],
                                          "rules": [rule]}])


def _keep_partial_start(leerie, w, reading: dict) -> None:
    tree = run_git_cwd_first_stdout(w["repo"], "rev-parse",
                                    f"{w['pre']}^{{tree}}")
    leerie._ci_remember(w["st"], tree, {"fmt": {
        "dirty": False, "duration_sec": 0.1, **reading}}, "earlier round")


def test_a_start_reading_not_whole_with_no_keys_is_unread(leerie, world,
                                                         monkeypatch):
    """The start's run gave no measurement (it timed out): whether a
    diagnostic left an unchanged file is unknown, so the round that turns
    the check green is unread — never read as nothing vanished."""
    w = world
    post = _exclude_round(w)
    real = leerie._ci_measure

    async def timed_out_on_start(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        if label == "r1g1-start":
            return {i: {"rc": None, "passed": None, "dirty": False,
                        "timed_out": True, "duration_sec": 0.1}
                    for i in got}
        return got
    monkeypatch.setattr(leerie, "_ci_measure", timed_out_on_start)
    w["answer"] = NARROWS
    out = _round(leerie, w, post, keep_start=False)
    assert w["measured"] == ["r1g1-post", "r1g1-start"]
    assert out["broke"] == [] and w["prompts"] == []
    assert out["narrowing_unread"] == {
        "fmt": "no reading of the round's start"}


@pytest.mark.parametrize("answer,broke", [
    pytest.param({"narrowing": []}, [], id="nothing_named_a_fix"),
    pytest.param(NARROWS, ["FAIL", "tests/run_a.txt\tformat"],
                 id="named_and_returned"),
])
def test_a_gates_partial_start_is_decided_by_its_failure_too(
        leerie, world, answer, broke):
    """A gate's start reading that failed and located only run_a (not
    whole), and a commit that passes: run_a's vanishing and the failure's
    are what left. Nothing named is a fix, kept with nothing unread; named
    paths whose putting back makes the check fail again are broke, the
    failure among what returned."""
    w = world
    post = _exclude_round(w)
    _keep_partial_start(leerie, w, {
        "rc": 1, "passed": False, "timed_out": False, "gate_partial": True,
        "gate_diagnostics": {"tests/run_a.txt\tformat": 1}})
    w["answer"] = answer
    out = _round(leerie, w, post, keep_start=False)
    assert "narrowing_unread" not in out
    want = [leerie._CI_FAILURE_KEY if k == "FAIL" else k for k in broke]
    assert [b["diagnostics"] for b in out["broke"]] == (
        [sorted(want)] if want else [])


@pytest.mark.parametrize("answer,broke", [
    pytest.param({"narrowing": []}, False, id="nothing_named_a_fix"),
    pytest.param(NARROWS, True, id="a_narrowing_that_made_it_pass"),
])
def test_a_gate_failing_at_the_start_without_naming_a_file(
        leerie, world, monkeypatch, answer, broke):
    """The check's output names no file, so its start reading is a failure
    with no diagnostic placed (not whole) — a check of this shape is common.
    A round whose commit makes it pass is read through the failure itself:
    a code fix (no path named) is kept and converges; a narrowing named
    whose putting back makes it fail again is broke."""
    w = world
    real = leerie._ci_measure

    async def unplaced(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        return {i: ({**{k: x for k, x in v.items()
                        if k != "gate_diagnostics"}, "gate_partial": True}
                    if not v.get("passed") else v) for i, v in got.items()}
    monkeypatch.setattr(leerie, "_ci_measure", unplaced)
    w["answer"] = answer
    out = _round(leerie, w, _exclude_round(w), keep_start=False)
    assert "narrowing_unread" not in out
    if broke:
        narrowed, = out["broke"]
        assert narrowed["diagnostics"] == [leerie._CI_FAILURE_KEY]
    else:
        assert out["broke"] == []
        assert w["prompts"], "the worker is asked what made it pass"


def _unplaced(leerie, monkeypatch) -> None:
    """The check's failing output names no file: its reading is a failure
    with no diagnostic placed (`gate_partial`)."""
    real = leerie._ci_measure

    async def unplaced(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        return {i: ({**{k: x for k, x in v.items()
                        if k != "gate_diagnostics"}, "gate_partial": True}
                    if not v.get("passed") else v) for i, v in got.items()}
    monkeypatch.setattr(leerie, "_ci_measure", unplaced)


def test_an_asked_exclusion_of_a_check_naming_no_file_is_kept(
        leerie, world, monkeypatch):
    """The task asks to exclude the two files the check fails on, and the
    check's output names no file. Putting the path back would fail it again
    whatever the failure was, so the start without the licensed files is
    measured: it passes, the failure lay wholly in what the task asks for,
    and the round is kept (mode 2) — no probe, nothing unread."""
    w = world
    _unplaced(leerie, monkeypatch)
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK)
    out = _round(leerie, w, _exclude_round(w), keep_start=False)
    assert out["broke"] == [] and "narrowing_unread" not in out
    row, = out["narrowing"]
    assert row["vanished"] == [leerie._CI_FAILURE_KEY]
    assert row["failure_in_licence"] is True and row["licensed"] == 1
    assert "probe" not in row
    assert w["measured"] == ["r1g1-post", "r1g1-start", "r1g1-licence"]


def test_a_failure_naming_no_file_outside_the_licence_is_broke(
        leerie, world, monkeypatch):
    """P1 on a check whose output names no file: the task asks to exclude
    run_a, the round excludes run_a and run_b. The start without run_a still
    fails (run_b), so the failure is outside the licence: every named path
    is put back, the check fails again, and it is broke `narrowed`."""
    w = world
    _unplaced(leerie, monkeypatch)
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, _exclude_round(w), keep_start=False)
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == [leerie._CI_FAILURE_KEY]
    row, = out["narrowing"]
    assert row["failure_in_licence"] is False and row["licensed"] == 0
    assert "narrowing_unread" not in out
    assert w["measured"] == ["r1g1-post", "r1g1-start", "r1g1-licence",
                             "r1g1-narrow"]


def test_a_rule_licence_cannot_place_a_failure_naming_no_file(
        leerie, world, monkeypatch):
    """A licence naming rules, and a failure whose output names no file and
    no rule: no rule name is read from leerie's own words, so no rule the
    worker typed is one the check reports — the licence is void and the
    failure goes to the probe like any unlicensed narrowing, failing again
    and broke `narrowed` (never kept on the worker's word). A licence
    that does name a grounded rule still cannot take that rule out of the
    start the way files can: no verdict."""
    w = world
    _unplaced(leerie, monkeypatch)
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK, scope=[], rules=["format", "check"])
    out = _round(leerie, w, _exclude_round(w), keep_start=False)
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == [leerie._CI_FAILURE_KEY]
    row, = out["narrowing"]
    assert "task_asked" not in row and "failure_in_licence" not in row
    entry, = row["paths"]
    assert entry["task_licence_ungrounded"] is True
    assert entry["task_ungrounded"] == ["format", "check"]
    assert w["measured"] == ["r1g1-post", "r1g1-start", "r1g1-narrow"]
    assert asyncio.run(leerie._ci_failure_in_licence(
        w["st"], {}, w["repo"], [dict(GATE)], w["pre"],
        [{"scope": ["tests/run_a.txt"], "rules": ["format"]}],
        label="r1g1")) == ("the start's failure names no file, and the "
                           "task's licence names rules")
    assert leerie._ci_licensed(GATE, leerie._CI_FAILURE_KEY,
                               [{"scope": [], "rules": ["check"]}]) is False


def test_a_ratchets_partial_start_nothing_settles_is_unread(leerie, world,
                                                            monkeypatch):
    """A diagnostic ratchet (no gate) whose start reading is partial, and a
    round that settles nothing (no path named): what the start did not
    locate may be what the round hid — unread."""
    w = world
    rec = {**GATE, "gate": None, "ratchet": "diagnostic",
           "strict_argv": ["fmt-check", "--all"],
           "base": {"diagnostics": {}}}
    w["st"].data["ci_parity"]["checks"] = [rec]
    real = leerie._ci_measure

    async def strict(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        return {i: {"strict_rc": 1 if v.get("gate_diagnostics") else 0,
                    "diagnostics": v.get("gate_diagnostics") or {},
                    **({"partial": "capped"} if label.endswith("-pre")
                       else {})}
                for i, v in got.items()}
    monkeypatch.setattr(leerie, "_ci_measure", strict)
    w["answer"] = {"narrowing": []}
    out = _round(leerie, w, _exclude_round(w), keep_start=False)
    assert out["broke"] == []
    assert out["narrowing_unread"] == {
        "fmt": "the start's reading is not whole"}


def test_a_commit_staging_no_longer_holds_is_not_shipping(leerie, tmp_path):
    """A rolled-back round's commit that git pruned is in no history of the
    commit that ships: code 1, never the 128 `merge-base` gives for it."""
    repo = init_git_repo(tmp_path / "repo")
    a = _commit(repo, {"a": "1\n"}, "a")
    b = _commit(repo, {"b": "1\n"}, "b")
    got = asyncio.run(leerie._staging_ancestry(repo, [a, b, "f" * 40], b))
    assert got == [0, 0, 1]
