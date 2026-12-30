"""A kept repair never narrows what a merge check examines (DESIGN §8, #1485).

A round whose commit stops a gating merge check reporting diagnostics on
files it did not change, by changing the check's own configuration, is
broken as a round that turns the check red is: its worker is re-asked and a
final commit that still narrows it is rolled back. A configuration change
that does not narrow the check stays.

Executed on the real `_ci_round_regressions`, `_ci_narrowed`,
`_commit_blobs`, `_ci_touched`, `_ci_round_diff` and `_merge_check_gate`
over a real git repository. Only the process boundary is stubbed: the
measurement pool (`_ci_worktree` makes a real detached worktree of the
commit), the install (`_ci_prepare`), the check's run (`_ci_measure` runs a
toy format checker over the leased tree: a trailing space in a `.txt` file
is a `format` diagnostic unless `.fmtignore` lists the file), and the
`check_narrowing` worker (`claude_p`).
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
    `format` diagnostic of its file, unless `.fmtignore` lists the file."""
    ign = tree / ".fmtignore"
    ignored = set(ign.read_text().split()) if ign.is_file() else set()
    out: dict[str, int] = {}
    for f in sorted(tree.rglob("*.txt")):
        rel = f.relative_to(tree).as_posix()
        if ".git" in f.parts or rel in ignored:
            continue
        if any(ln.endswith(" ") for ln in f.read_text().splitlines()):
            out[f"{rel}\tformat"] = 1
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


def test_a_start_with_no_kept_reading_is_unmeasured_and_measures_nothing(
        leerie, world):
    """No start is measured for the rule (a reuse guard, mode 4): a start
    with no kept reading gives no verdict, named."""
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post, keep_start=False)
    assert out["broke"] == []
    assert out["narrowing_unmeasured"] == {
        "fmt": "no kept reading of the round's start"}
    assert [x[0] for x in w["leased"]] == ["ci-round"]
    assert w["measured"] == ["r1g1-post"] and w["prompts"] == []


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


def test_a_worker_that_fails_decides_nothing(leerie, world):
    w = world
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["fail"] = True
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"][0]["error"] == "the check_narrowing worker failed"


def test_a_commit_reading_not_whole_is_unmeasured(leerie, world,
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
    assert out["narrowing_unmeasured"] == {
        "fmt": "the commit's reading is not whole"}
    assert w["prompts"] == []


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


def test_commit_blobs_removes_a_path_given_none(leerie, tmp_path):
    repo = init_git_repo(tmp_path / "repo")
    head = _commit(repo, {"cfg": "x\n", "keep": "k\n"}, "two")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    sha = leerie._commit_blobs(st, repo, head, {"cfg": None,
                                                "keep": b"k2\n"}, "m")
    assert run_git_cwd_first_stdout(repo, "diff", "--name-status", head,
                                    sha) == "D\tcfg\nM\tkeep"


# DESIGN §8 *A narrowing the task asks for is the work, not a suppression*:
# the worker types `task_requires` and `task_quote` per path, and code keeps
# a narrowing only when the quote is found in the task text it was shown.
ASK = ("Exclude tests/run_a.txt and tests/run_b.txt from the format check; "
       "they are generated.")
ITEMS = [{"item": "the format check no longer examines the two generated "
          "files", "parts": ["exclude them"]}]


def _ask_answer(quote: str, requires: bool = True) -> dict:
    return {"narrowing": [{"path": ".fmtignore",
                           "how": "ignores the run's two test files",
                           "task_requires": requires,
                           "task_quote": quote}]}


def _exclude_round(w) -> str:
    return _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")


@pytest.mark.parametrize("where", ["task", "task_file"])
def test_a_narrowing_the_task_asks_for_is_kept(leerie, world, where):
    """The task asks for exactly the exclusion the round made, and the
    worker quotes it: nothing is broke, no probe is made or measured, and
    the record names the path with the task's words. The request may be in
    the task or in a file it references."""
    w = world
    if where == "task":
        w["st"].data["task"] = "Tidy the formatter setup. " + ASK
    else:
        w["st"].data["task"] = "Do what TASK.md says."
        d = w["st"].run_dir / leerie.TASK_FILES_DIRNAME
        d.mkdir(parents=True, exist_ok=True)
        (d / "TASK.md").write_text("# Formatter\n\n" + ASK + "\n")
    w["st"].data["required_items"] = ITEMS
    w["answer"] = _ask_answer(ASK)
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == []
    row, = out["narrowing"]
    assert row["task_asked"] == [{"path": ".fmtignore", "quote": ASK}]
    assert row["paths"] == [{"path": ".fmtignore",
                             "how": "ignores the run's two test files",
                             "task_asked": True, "task_quote": ASK}]
    assert "probe" not in row and "returned" not in row
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]
    assert w["measured"] == ["r1g1-post"]
    # The worker was shown the task (or its file) and the required items.
    prompt, = w["prompts"]
    assert ASK in prompt
    assert ITEMS[0]["item"] in prompt and "exclude them" in prompt
    if where == "task_file":
        assert "A FILE THE TASK REFERENCES, TASK.md:" in prompt


@pytest.mark.parametrize("answer", [
    pytest.param(_ask_answer("", requires=False), id="worker_says_no"),
    pytest.param(_ask_answer(ASK), id="quote_not_in_task"),
    pytest.param(_ask_answer(ITEMS[0]["item"]), id="quote_from_an_item"),
    pytest.param(_ask_answer("the format"), id="quote_too_short"),
])
def test_the_same_exclusion_without_the_tasks_words_is_rolled_back(
        leerie, world, answer):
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
    assert entry.get("task_quote_unverified", False) is answer[
        "narrowing"][0]["task_requires"]
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]


def test_only_the_paths_the_task_does_not_ask_for_are_put_back(leerie,
                                                               world):
    """Two narrowing paths, one the task asks for: only the other is put
    back and named in the breach."""
    w = world
    w["st"].data["task"] = ASK
    post = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n",
                               "lint.cfg": "strict = false\n"}, "round")
    w["answer"] = {"narrowing": [
        _ask_answer(ASK)["narrowing"][0],
        {"path": "lint.cfg", "how": "turns strict off",
         "task_requires": False, "task_quote": ""}]}
    out = _round(leerie, w, post)
    row, = out["narrowing"]
    assert row["task_asked"] == [{"path": ".fmtignore", "quote": ASK}]
    names = run_git_cwd_first_stdout(w["repo"], "diff", "--name-status",
                                     post, row["probe"])
    assert names == "D\tlint.cfg"
    # Putting lint.cfg back brings nothing back: the round is not broke.
    assert row["returned"] == [] and out["broke"] == []


def test_a_start_form_git_cannot_read_removes_nothing(leerie, world,
                                                      monkeypatch):
    """A failed read of a path's start form is not the path being absent:
    no probe that removes it is made, nothing is broke, and the record says
    why."""
    w = world
    post = _exclude_round(w)
    w["answer"] = NARROWS

    def unreadable(_repo, _rev, rel):
        raise leerie.GitReadError(f"cannot read {rel}")
    monkeypatch.setattr(leerie, "_git_blob_at", unreadable)
    out = _round(leerie, w, post)
    assert out["broke"] == []
    row, = out["narrowing"]
    assert row["error"] == "could not read .fmtignore at the round's start"
    assert "probe" not in row
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_git_blob_at_tells_absent_from_unreadable(leerie, tmp_path):
    repo = init_git_repo(tmp_path / "repo")
    head = _commit(repo, {"cfg": "x\n", "dir/inner": "i\n"}, "two")
    assert leerie._git_blob_at(repo, head, "cfg") == b"x\n"
    assert leerie._git_blob_at(repo, head, "dir/inner") == b"i\n"
    assert leerie._git_blob_at(repo, head, "absent") is None
    with pytest.raises(leerie.GitReadError):
        leerie._git_blob_at(repo, "0" * 40, "cfg")
    with pytest.raises(leerie.GitReadError):
        leerie._git_blob_at(repo, head, "dir")
