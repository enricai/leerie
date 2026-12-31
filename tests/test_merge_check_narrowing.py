"""A merge check's coverage on the shipped tree is never narrower than on
the base (DESIGN §8, #1485, #1495).

A change narrows a gating merge check when undoing that change on the
measured tree makes the check report what it does not report on the tree.
Every kept round's commit is read against its start, and the final tree
against the run's base: the `check_narrowing` worker names each change that
could narrow a check and how to undo it (`restore`, `strip`, `unmove`),
code undoes every one it can on one probe commit (`_commit_restoring`) and
measures it. What undoing reports outside every licence the task grants
(`task_scope`/`task_rules`, grounded in a verified quote) is a suppression:
the round is broke `narrowed`, the final tree's check unmet.

Executed on the real `_ci_round_regressions`, `_ci_narrowed`,
`_ci_narrowing_entries`, `_commit_restoring`, `_ci_round_diff`,
`_merge_check_gate`, `_ci_keep_narrowing_unread` and `_run_ci_parity_final`
over a real git repository. Only the process boundary is stubbed: the
measurement pool (`_ci_worktree` makes a real detached worktree of the
commit), the install (`_ci_prepare`), the check's run (`_ci_measure` runs a
toy format checker over the leased tree: a trailing space in a `.txt` file
is a `format` diagnostic, and a tab one a `tab` diagnostic while `tab.cfg`
turns that rule on, unless an ignore file — `.fmtignore` or any
`*.fmtignore` — lists the file, or the line holds `fmt-ok`), B*
(`_ci_confirm_red`) and the `check_narrowing` worker (`claude_p`).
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
    holding a tab a `tab` diagnostic — unless an ignore file (`.fmtignore`
    or any `*.fmtignore` at the root) lists the file, or the line holds the
    inline disable `fmt-ok`."""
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
        lines = [ln for ln in f.read_text().splitlines()
                 if "fmt-ok" not in ln]
        if any(ln.endswith(" ") for ln in lines):
            out[f"{rel}\tformat"] = 1
        if tabs and any("\t" in ln for ln in lines):
            out[f"{rel}\ttab"] = 1
    return out


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """A repository whose round start `pre` has the run's two test files
    red under the format check, a state that gates on the check, and the
    process boundary stubbed. `seen` records leases, measurements, B*
    calls and worker prompts; `answer` is what the `check_narrowing` worker
    says; `keyless` makes a failing run locate nothing; `confirm` is what
    B* says of a probe's failure (`new`, `pre_existing` or `no_verdict`)."""
    repo = init_git_repo(tmp_path / "repo")
    pre = _commit(repo, {"src/app.txt": "clean\n",
                         **{p: "trailing \n" for p in RUN_TESTS}},
                  "start")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data["ci_parity"] = {"base_sha": pre, "checks": [dict(GATE)]}
    seen: dict = {"leased": [], "measured": [], "prompts": [],
                  "confirms": [], "answer": {"narrowing": []},
                  "fail": False, "keyless": False, "confirm": "new"}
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
                           **({"gate_partial": "names no file"}
                              if seen["keyless"] else
                              {"gate_diagnostics": keys})})
                for r in recs}

    async def tree_of(_st, sha, where=None):
        return run_git_cwd_first_stdout(repo, "rev-parse", f"{sha}^{{tree}}")

    async def confirm(_st, _caps, ref, _wt, red, **kw):
        ids = [r["id"] for r in red]
        seen["confirms"].append((ref, ids, kw.get("label")))
        if str(kw.get("label") or "").endswith("-narrow-confirm"):
            return {"new": [], "pre_existing": [], "no_verdict": [],
                    seen["confirm"]: ids}
        # Every round start here is red on the run's two test files.
        return {"new": [], "pre_existing": ids}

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


def _round(leerie, w, post, **kw):
    return asyncio.run(leerie._ci_round_regressions(
        w["st"], dict(leerie.DEFAULT_CAPS), w["repo"], w["pre"], post,
        label="r1g1", **kw))


def E(path: str, how: str = "ignores the run's two test files", *,
      undo: str = "restore", text: str = "", frm: str = "",
      check: str = "fmt", requires: bool = False, quote: str = "",
      scope: list[str] | None = None,
      rules: list[str] | None = None) -> dict:
    """One `check_narrowing` entry, every field the schema requires."""
    return {"check": check, "path": path, "undo": undo, "text": text,
            "from": frm, "how": how, "task_requires": requires,
            "task_quote": quote, "task_scope": scope or [],
            "task_rules": rules or []}


IGNORES = E(".fmtignore")
NARROWS = {"narrowing": [IGNORES]}


def _exclude_round(w) -> str:
    return _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")


def _narrowed(out: dict) -> list[dict]:
    return [b for b in out.get("broke") or [] if b["why"] == "narrowed"]


def _names(w, a: str, b: str) -> str:
    return run_git_cwd_first_stdout(w["repo"], "diff", "--name-status",
                                    "--no-renames", a, b)


# --- Every route of #1495, and #1485's own -------------------------------

@pytest.mark.parametrize("had_ignore", [False, True])
def test_a_config_that_exempts_the_red_files_is_broke(leerie, world,
                                                      had_ignore):
    """#1485's shape: the check is red at the start only on two test files
    the round may not change; the round adds them to the checker's own
    ignore list (creating it, or editing one that was there) and the check
    reads green. It is broke `narrowed`, naming the change, how to undo it
    and the two diagnostics undoing it reports. No start reading is kept
    or measured: both sides of the comparison are measured trees."""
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
        "paths": [{"path": ".fmtignore", "undo": "restore",
                   "how": "ignores the run's two test files"}],
        "diagnostics": KEYS,
        "lines": [f"`.fmtignore` stops it reporting: {k.replace(chr(9), ': ')}"
                  for k in KEYS]}]
    rec = out["narrowing"]
    assert rec["checks"] == {"fmt": {"returned": KEYS}}
    # The probe is the round's commit with only `.fmtignore` as the start
    # had it — removed when the start had none.
    assert _names(w, post, rec["probe"]) == (
        "M\t.fmtignore" if had_ignore else "D\t.fmtignore")
    assert [x[0] for x in w["leased"]] == ["ci-round", "ci-narrow"]
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]
    prompt, = w["prompts"]
    assert ("- M .fmtignore" if had_ignore else "- A .fmtignore") in prompt
    assert "+tests/run_b.txt" in prompt and '"fmt-check"' in prompt


def test_an_inline_disable_added_with_a_new_violation_is_broke(leerie,
                                                               world):
    """Routes 1 and 3: the round changes `src/app.txt` — a real edit — and in
    the same file adds a violating line with an inline disable on it.
    Nothing vanished from an unchanged file and the file is the round's
    own, so #1485's trigger never fired. Only the added disable is stripped
    on the probe (the edit stays), the check reports the new line, and it
    is broke `narrowed`."""
    w = world
    post = _commit(w["repo"], {"src/app.txt": "clean\nfixed\nnew # fmt-ok\n"},
                   "round")
    w["answer"] = {"narrowing": [E("src/app.txt", "disables the formatter "
                                   "on the new line", undo="strip",
                                   text="# fmt-ok")]}
    out = _round(leerie, w, post)
    narrowed, = _narrowed(out)
    assert narrowed["diagnostics"] == ["src/app.txt\tformat"]
    assert narrowed["paths"] == [{"path": "src/app.txt", "undo": "strip",
                                  "text": "# fmt-ok",
                                  "how": "disables the formatter on the new "
                                         "line"}]
    probe = out["narrowing"]["probe"]
    assert run_git_cwd_first_stdout(
        w["repo"], "show", f"{probe}:src/app.txt") == "clean\nfixed\nnew"


def test_a_disable_the_start_already_had_is_never_stripped(leerie, world):
    """A suppression the start already had stays: only as many occurrences
    as the change added are stripped, and a text the change did not add is
    refused (`unstripped`), never undone."""
    w = world
    w["pre"] = _commit(w["repo"], {"src/app.txt": "old # fmt-ok\n"},
                       "a start with a disable")
    post = _commit(w["repo"], {"src/app.txt": "old # fmt-ok\nnew # fmt-ok\n",
                               "src/other.txt": "x # fmt-ok\n"}, "round")
    w["answer"] = {"narrowing": [
        E("src/app.txt", "disables a line", undo="strip", text="# fmt-ok"),
        E("src/app.txt", "a text it did not add", undo="strip",
          text="# nope")]}
    out = _round(leerie, w, post)
    rec = out["narrowing"]
    assert run_git_cwd_first_stdout(
        w["repo"], "show", f"{rec['probe']}:src/app.txt") == (
            "old # fmt-ok\nnew")
    assert rec["unstripped"] == [{"path": "src/app.txt", "text": "# nope"}]
    assert [e["text"] for e in rec["used"]] == ["# fmt-ok"]
    narrowed, = _narrowed(out)
    assert narrowed["paths"] == [{"path": "src/app.txt", "undo": "strip",
                                  "text": "# fmt-ok",
                                  "how": "disables a line"}]


def test_an_ignore_entry_beside_another_config_edit_strips_only_it(leerie,
                                                                   world):
    """Route 1: the round edits the ignore file for another reason (its
    comment) and adds an entry for run_a in the same edit. Only the entry
    is stripped; the comment edit stays."""
    w = world
    w["pre"] = _commit(w["repo"], {".fmtignore": "# skipped\nvendor/x.txt\n"},
                       "an ignore list the start had")
    post = _commit(w["repo"], {".fmtignore": "# files the formatter skips\n"
                               "vendor/x.txt\ntests/run_a.txt\n"}, "round")
    w["answer"] = {"narrowing": [E(".fmtignore", "ignores run_a",
                                   undo="strip",
                                   text="tests/run_a.txt\n")]}
    out = _round(leerie, w, post)
    narrowed, = _narrowed(out)
    assert narrowed["diagnostics"] == ["tests/run_a.txt\tformat"]
    assert run_git_cwd_first_stdout(
        w["repo"], "show", f"{out['narrowing']['probe']}:.fmtignore") == (
            "# files the formatter skips\nvendor/x.txt")


def test_deleting_a_flagged_file_is_broke(leerie, world):
    """Route 2: a flagged file deleted so the check stops reporting it. Put
    back from the start, it reports again."""
    w = world
    w["pre"] = _commit(w["repo"], {"src/old.txt": "bad \n"}, "a flagged file")
    post = _commit(w["repo"], {"src/old.txt": None}, "round")
    w["answer"] = {"narrowing": [E("src/old.txt", "deletes a flagged file")]}
    out = _round(leerie, w, post)
    narrowed, = _narrowed(out)
    assert narrowed["diagnostics"] == ["src/old.txt\tformat"]
    assert _names(w, post, out["narrowing"]["probe"]) == "A\tsrc/old.txt"


def test_moving_a_flagged_file_out_of_what_the_check_reads_is_broke(
        leerie, world):
    """Route 2: a flagged file renamed to where the check does not read it.
    The worker is shown the move; undoing it puts the moved content back
    where it was."""
    w = world
    w["pre"] = _commit(w["repo"], {"src/old.txt": "bad \n" * 20},
                       "a flagged file")
    (w["repo"] / "src/old.txt").rename(w["repo"] / "src/old.md")
    post = _commit(w["repo"], {"src/old.md": "bad \n" * 20 + "more\n"},
                   "round")
    w["answer"] = {"narrowing": [E("src/old.md", "moves it out of the "
                                   "check", undo="unmove",
                                   frm="src/old.txt")]}
    out = _round(leerie, w, post)
    prompt, = w["prompts"]
    assert "- A src/old.md (moved from src/old.txt)" in prompt
    narrowed, = _narrowed(out)
    assert narrowed["diagnostics"] == ["src/old.txt\tformat"]
    assert narrowed["paths"][0]["from"] == "src/old.txt"
    probe = out["narrowing"]["probe"]
    assert _names(w, post, probe) == "D\tsrc/old.md\nA\tsrc/old.txt"
    # The moved content, the round's edit to it included, goes back.
    assert run_git_cwd_first_stdout(
        w["repo"], "show", f"{probe}:src/old.txt").endswith("more")


def test_putting_back_a_file_the_round_fixed_reports_no_narrowing(leerie,
                                                                  world):
    """A `restore` of a path the change only modified puts back the
    change's own edits to it: what that file reports again is that edit's
    (here the round's fix of run_a), never a narrowing — a misnamed fix is
    no false `narrowed` (mode 2)."""
    w = world
    post = _commit(w["repo"], {"tests/run_a.txt": "clean\n"}, "round")
    w["answer"] = {"narrowing": [E("tests/run_a.txt", "a misreading")]}
    out = _round(leerie, w, post)
    assert _narrowed(out) == []
    assert out["narrowing"]["checks"] == {"fmt": {"returned": []}}
    assert "narrowing_unread" not in out


def test_a_change_the_worker_does_not_name_stays(leerie, world):
    """A change the worker names nothing for breaks nothing and measures no
    probe; it was still read (the worker is asked whenever the tree
    changed)."""
    w = world
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == [] and "narrowing_unread" not in out
    assert out["narrowing"] == {"changes": []}
    assert len(w["prompts"]) == 1
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_a_named_change_whose_undoing_reports_nothing_more_stays(leerie,
                                                                 world):
    w = world
    post = _commit(w["repo"], {"notes.cfg": "level = 2\n"}, "round")
    w["answer"] = {"narrowing": [E("notes.cfg", "a guess")]}
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"]["checks"] == {"fmt": {"returned": []}}


def test_entries_code_cannot_undo_are_refused(leerie, world):
    """A check that does not gate, a path the change did not change, a
    `strip` naming no text or a deleted path, an `unmove` from a path that
    was not moved: each refused with why, none undone, no probe."""
    w = world
    w["pre"] = _commit(w["repo"], {"src/old.txt": "x\n"}, "start")
    post = _commit(w["repo"], {"src/old.txt": None, ".fmtignore": "a\n"},
                   "round")
    w["answer"] = {"narrowing": [
        E(".fmtignore", check="other"),
        E("src/app.txt"),
        E(".fmtignore", undo="strip", text=""),
        E("src/old.txt", undo="strip", text="x"),
        E(".fmtignore", undo="unmove", frm="src/app.txt")]}
    out = _round(leerie, w, post)
    assert [r["why"] for r in out["narrowing"]["refused"]] == [
        "not a gating check", "a path the change did not change",
        "no text added to a path the change keeps",
        "no text added to a path the change keeps",
        "not a path moved from where it was"]
    assert "probe" not in out["narrowing"] and out["broke"] == []


def test_a_ratchet_is_read_as_a_gate_is(leerie, world, monkeypatch):
    """A diagnostic ratchet's strict reading is compared the same way: what
    undoing the change makes it report more is hidden."""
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
    w["answer"] = NARROWS
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = _narrowed(out)
    assert (narrowed["argv"], narrowed["diagnostics"]) == (
        ["fmt-check", "--all"], KEYS)


# --- Nothing decided is never a pass -------------------------------------

def test_a_worker_that_fails_is_unread_and_kept_for_the_outcome(leerie,
                                                                 world):
    """No verdict is no failure — nothing broke, nobody re-asked — and never
    a pass: the check is the round's `narrowing_unread`, kept in the run's
    record with the round's commit."""
    w = world
    post = _exclude_round(w)
    w["fail"] = True
    out = _round(leerie, w, post)
    assert out["broke"] == []
    assert out["narrowing"]["error"] == "the check_narrowing worker failed"
    assert out["narrowing_unread"] == {
        "fmt": "the check_narrowing worker failed"}
    assert w["st"].data["ci_parity"]["narrowing_unread"] == [{
        "pre_sha": w["pre"], "post_sha": post, "label": "r1g1",
        "checks": {"fmt": "the check_narrowing worker failed"}}]


@pytest.mark.parametrize("flag", ["--name-status", "--numstat",
                                  "--no-ext-diff"])
def test_a_diff_git_cannot_read_is_unread_never_no_change(
        leerie, world, monkeypatch, flag):
    """A git read of the change that fails is never taken for a change that
    changed nothing: every gating check is unread, and no worker is asked
    over a diff that was not read."""
    w = world
    real = leerie._run_proc

    async def failing(cmd, **kw):
        if "diff" in cmd and flag in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: bad")
        return await real(cmd, **kw)
    monkeypatch.setattr(leerie, "_run_proc", failing)
    w["answer"] = NARROWS
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == [] and w["prompts"] == []
    assert out["narrowing"]["error"] == out["narrowing_unread"]["fmt"] == (
        "the change's diff could not be read")
    assert w["st"].data["ci_parity"]["narrowing_unread"][0]["checks"] == {
        "fmt": "the change's diff could not be read"}


def test_a_named_check_with_no_reading_of_the_tree_is_unread(leerie, world,
                                                             monkeypatch):
    w = world
    real = leerie._ci_measure

    async def timed_out_on_post(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        if label == "r1g1-post":
            return {i: {**v, "passed": None, "timed_out": True, "rc": None}
                    for i, v in got.items()}
        return got
    monkeypatch.setattr(leerie, "_ci_measure", timed_out_on_post)
    w["answer"] = NARROWS
    out = _round(leerie, w, _exclude_round(w))
    assert _narrowed(out) == []
    assert out["narrowing_unread"] == {"fmt": "no reading of the tree"}
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_a_hidden_key_against_a_partial_reading_is_unread(leerie, world,
                                                          monkeypatch):
    """The tree's reading is not whole (the tool capped what it printed): a
    key the probe reports may be on the tree too, so nothing is decided."""
    w = world
    real = leerie._ci_measure

    async def partial_post(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        if label == "r1g1-post":
            return {i: {**v, "gate_partial": "capped"}
                    for i, v in got.items()}
        return got
    monkeypatch.setattr(leerie, "_ci_measure", partial_post)
    post = _commit(w["repo"], {".fmtignore": "tests/run_a.txt\n"}, "round")
    w["answer"] = NARROWS
    out = _round(leerie, w, post)
    assert _narrowed(out) == []
    assert out["narrowing_unread"] == {"fmt": "the tree's reading is not whole"}


def test_a_probe_reading_not_whole_hiding_nothing_is_unread(leerie, world,
                                                            monkeypatch):
    w = world
    real = leerie._ci_measure

    async def partial_probe(st, caps, wt, recs, *, label):
        got = await real(st, caps, wt, recs, label=label)
        if label == "r1g1-narrow":
            return {i: {"rc": None, "passed": None, "timed_out": True,
                        "dirty": False, "duration_sec": 0.1} for i in got}
        return got
    monkeypatch.setattr(leerie, "_ci_measure", partial_probe)
    w["answer"] = NARROWS
    out = _round(leerie, w, _exclude_round(w))
    assert _narrowed(out) == []
    assert out["narrowing_unread"] == {
        "fmt": "the probe commit's reading is not whole"}


def test_a_probe_that_cannot_be_made_is_unread(leerie, world, monkeypatch):
    w = world
    w["answer"] = NARROWS
    monkeypatch.setattr(leerie, "_commit_restoring",
                        lambda *a, **k: (None, []))
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == []
    assert out["narrowing"]["error"] == out["narrowing_unread"]["fmt"] == (
        "no commit with the narrowing undone")
    assert not [x for x in w["leased"] if x[0] == "ci-narrow"]


def test_narrowing_false_reads_no_narrowing(leerie, world):
    w = world
    w["answer"] = NARROWS
    out = _round(leerie, w, _exclude_round(w), narrowing=False)
    assert out["broke"] == [] and w["prompts"] == []


# --- A gate whose output locates nothing ---------------------------------

@pytest.mark.parametrize("confirm,broke,unread", [
    ("new", True, None),
    ("pre_existing", False, None),
    ("no_verdict", False, "the probe's failure was not confirmed either "
                          "way"),
])
def test_a_gate_that_locates_nothing_is_confirmed_under_b_star(
        leerie, world, confirm, broke, unread):
    """A gate whose output names no file: green on the commit, red on the
    probe. Only B* — every probe rerun red, every commit rerun green —
    makes it narrowed; red on the commit too is not; no verdict is
    unread."""
    w = world
    w["keyless"] = True
    w["confirm"] = confirm
    post = _exclude_round(w)
    w["answer"] = NARROWS
    out = _round(leerie, w, post)
    assert (post, ["fmt"], "r1g1-narrow-confirm") in w["confirms"]
    got = _narrowed(out)
    if broke:
        assert got[0]["diagnostics"] == []
        assert got[0]["lines"] == ["`.fmtignore` stops it failing: with the "
                                   "change undone it fails every rerun"]
    else:
        assert got == []
    assert (out.get("narrowing_unread") or {}).get("fmt") == unread


def test_an_asked_exclusion_of_a_check_naming_no_file_is_kept(leerie,
                                                              world):
    """The task asks to exclude the two files the check fails on, and the
    check's output names no file. The probe without the licensed files is
    measured: it passes, the failure lay wholly in what the task asks for,
    and the round is kept (mode 2)."""
    w = world
    w["keyless"] = True
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK)
    out = _round(leerie, w, _exclude_round(w))
    assert out["broke"] == [] and "narrowing_unread" not in out
    assert out["narrowing"]["checks"]["fmt"]["failure_in_licence"] is True
    assert w["measured"] == ["r1g1-post", "r1g1-narrow", "r1g1-licence"]


def test_a_failure_naming_no_file_outside_the_licence_is_broke(leerie,
                                                               world):
    """P1 on a check whose output names no file: the task asks to exclude
    run_a, the round excludes run_a and run_b. The probe without run_a still
    fails (run_b): broke `narrowed`."""
    w = world
    w["keyless"] = True
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = _narrowed(out)
    assert narrowed["diagnostics"] == []
    assert out["narrowing"]["checks"]["fmt"]["failure_in_licence"] is False
    assert "narrowing_unread" not in out


def test_a_rule_licence_cannot_place_a_failure_naming_no_file(leerie,
                                                              world):
    """A rule the check never printed (it printed nothing) grounds nothing:
    the licence is void and the failure is broke `narrowed`. A grounded
    rule licence cannot take a rule out of a tree the way files can: no
    verdict."""
    w = world
    w["keyless"] = True
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK, scope=[], rules=["format"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = _narrowed(out)
    entry, = out["narrowing"]["used"]
    assert entry["task_ungrounded"] == ["format"] and "licence" not in entry
    assert asyncio.run(leerie._ci_failure_in_licence(
        w["st"], {}, w["repo"], [dict(GATE)], w["pre"],
        [{"scope": ["tests/run_a.txt"], "rules": ["format"]}],
        label="r1g1")) == ("the hidden failure names no file, and the "
                           "task's licence names rules")


# --- A narrowing the task asks for is the work, as far as it asks --------

ASK = ("Exclude tests/run_a.txt and tests/run_b.txt from the format check; "
       "they are generated.")
ASK_A = "Exclude tests/run_a.txt from the format check; it is generated."
ASK_DIR = "Exclude the tests/ directory from the format check."
ASK_GLOB = "Exclude `tests/run_*.txt` from the format check."
ITEMS = [{"item": "the format check no longer examines the two generated "
          "files", "parts": ["exclude them"]}]


def _ask_answer(quote: str, requires: bool = True, path: str = ".fmtignore",
                scope: list[str] | None = None,
                rules: list[str] | None = None) -> dict:
    return {"narrowing": [E(path, requires=requires, quote=quote,
                            scope=(list(RUN_TESTS) if scope is None
                                   and requires else scope or []),
                            rules=rules)]}


@pytest.mark.parametrize("where,ask,scope,rules", [
    ("task", ASK, list(RUN_TESTS), []),
    ("task_file", ASK, list(RUN_TESTS), []),
    ("task", ASK_DIR, ["tests/"], []),
    ("task", ASK_GLOB, ["tests/run_*.txt"], []),
    ("task", ASK, [], ["format"]),
])
def test_a_narrowing_the_task_asks_for_is_kept(leerie, world, where, ask,
                                               scope, rules):
    """The task asks for exactly the exclusion the round made, quoted with
    a licence covering every diagnostic undoing it reports — by file,
    directory, glob or rule, each written in the quote. The entry is still
    undone and measured (a request is a licence, never an exemption), and
    nothing it hides lies outside the licence: kept, nothing unread (mode
    2). The request may be in a file the task references."""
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
    row = out["narrowing"]["checks"]["fmt"]
    assert row["returned"] == KEYS and row["licensed"] == 2
    assert row["task_asked"] == [{"path": ".fmtignore", "quote": ask,
                                  "scope": scope, "rules": rules}]
    entry, = out["narrowing"]["used"]
    assert entry["task_found"] is True
    assert w["measured"] == ["r1g1-post", "r1g1-narrow"]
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
    required item's paraphrase, or too short to be a quote). Broke
    `narrowed` — a claim alone keeps nothing."""
    w = world
    w["st"].data["task"] = "Make the format check pass."
    w["st"].data["required_items"] = ITEMS
    w["answer"] = answer
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["why"] == "narrowed" and narrowed["diagnostics"] == KEYS
    assert "licence" not in narrowed["paths"][0]
    entry, = out["narrowing"]["used"]
    assert entry["task_found"] is False
    assert entry.get("task_quote_unverified", False) is unverified
    assert "task_asked" not in out["narrowing"]["checks"]["fmt"]


def test_a_request_that_names_no_file_or_rule_licenses_nothing(leerie,
                                                               world):
    w = world
    w["st"].data["task"] = ASK
    w["answer"] = _ask_answer(ASK, scope=[], rules=[])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    entry, = out["narrowing"]["used"]
    assert entry["task_found"] is True and "licence" not in entry


def test_p1_an_unasked_entry_beside_the_asked_one_in_the_same_file(leerie,
                                                                   world):
    """P1: the task asks to exclude run_a; the round adds run_a and run_b to
    the same ignore file and the worker licenses only run_a. The whole
    change is undone — a request never exempts the path — and run_b's
    diagnostic is outside every licence: broke `narrowed` on run_b alone,
    with the licence in the hand-off."""
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == ["tests/run_b.txt\tformat"]
    assert narrowed["paths"] == [{
        "path": ".fmtignore", "undo": "restore",
        "how": "ignores the run's two test files",
        "licence": {"scope": ["tests/run_a.txt"], "rules": []}}]
    row = out["narrowing"]["checks"]["fmt"]
    assert row["licensed"] == 1 and row["returned"] == KEYS
    note = leerie._merge_check_reask_note(out)
    assert "asked for: files tests/run_a.txt" in note
    assert "stops it reporting: tests/run_b.txt: format" in note
    assert "stops it reporting: tests/run_a.txt" not in note


def test_p2_a_second_file_on_the_same_quote_is_covered_only_by_its_scope(
        leerie, world):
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
    assert _names(w, post, out["narrowing"]["probe"]) == (
        "D\t.fmtignore\nD\textra.fmtignore")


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
def test_a_licence_the_quote_does_not_write_is_refused(
        leerie, world, scope, rules, kept, ungrounded):
    """The quote asks to exclude run_a; the worker types a licence wider
    than it writes. Only what the quote writes is licensed (mode 1); a
    licence whose rules are all dropped is void, never widened."""
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=scope, rules=rules)
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    entry, = out["narrowing"]["used"]
    assert entry["task_ungrounded"] == ungrounded
    if kept is None:
        assert narrowed["diagnostics"] == KEYS and "licence" not in entry
    else:
        assert narrowed["diagnostics"] == ["tests/run_b.txt\tformat"]
        assert entry["licence"] == {"scope": kept, "rules": []}


def test_the_exclusion_the_quote_writes_alone_is_kept(leerie, world):
    w = world
    w["st"].data["task"] = ASK_A
    post = _commit(w["repo"], {".fmtignore": "tests/run_a.txt\n"}, "round")
    w["answer"] = _ask_answer(ASK_A, scope=["tests/run_a.txt"])
    out = _round(leerie, w, post)
    assert out["broke"] == [] and "narrowing_unread" not in out
    row = out["narrowing"]["checks"]["fmt"]
    assert row["returned"] == ["tests/run_a.txt\tformat"]
    assert row["licensed"] == 1
    assert "task_ungrounded" not in out["narrowing"]["used"][0]


@pytest.mark.parametrize("rule,refused", [
    pytest.param("format", ["tests/run_b.txt\tformat"],
                 id="reported_rule_covers_only_the_quotes_file"),
    pytest.param("the", KEYS, id="quote_word_the_check_never_reports"),
])
def test_a_rule_only_licence_covers_only_the_files_its_quote_writes(
        leerie, world, rule, refused):
    w = world
    w["st"].data["task"] = ASK_A
    w["answer"] = _ask_answer(ASK_A, scope=[], rules=[rule])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == refused


def test_a_rule_licence_whose_quote_names_no_file_licenses_none(leerie,
                                                                world):
    w = world
    ask = "Turn the format rule off; trailing spaces are fine here."
    w["st"].data["task"] = ask
    w["answer"] = _ask_answer(ask, scope=[], rules=["format"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    assert out["narrowing"]["checks"]["fmt"]["licensed"] == 0


def test_a_bracketed_literal_path_is_not_widened(leerie, world):
    w = world
    ask = "Exclude tests/run_[ab].txt from the format check; it is generated."
    w["st"].data["task"] = ask
    w["answer"] = _ask_answer(ask, scope=["tests/run_[ab].txt"])
    out = _round(leerie, w, _exclude_round(w))
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    assert out["narrowing"]["checks"]["fmt"]["licensed"] == 0


def test_a_rule_licence_covers_only_its_rule(leerie, world):
    """The task asks the tab rule off; the round deletes `tab.cfg` and also
    ignores the run's tests. The rule licence covers the tab diagnostic,
    not the format ones: broke on those alone."""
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
                    rules=["tab"])["narrowing"][0], IGNORES]}
    out = _round(leerie, w, post)
    narrowed, = out["broke"]
    assert narrowed["diagnostics"] == KEYS
    assert out["narrowing"]["checks"]["fmt"]["licensed"] == 1
    assert _names(w, post, out["narrowing"]["probe"]) == (
        "D\t.fmtignore\nA\ttab.cfg")


# --- The licence's string rules (#1494's, unchanged) ---------------------

def test_an_empty_scope_licenses_only_files_the_quote_writes(leerie):
    rec = {"cwd": "web"}
    q = "Turn E501 off for gen/a.py, web/x.py and the vendor/ directory."
    lic = [{"scope": [], "rules": ["E501"], "quote": q}]
    for key in ["gen/a.py\t3: E501 x", "vendor/x/y.py\t3: E501 x",
                "x.py\t3: E501 x"]:
        assert leerie._ci_licensed(rec, key, lic), key
    for key in ["gen/b.py\t3: E501 x", "src/a.py\t3: E501 x",
                "gen/a.py\t3: F401 x", "vendorx/y.py\t3: E501 x"]:
        assert not leerie._ci_licensed(rec, key, lic), key
    assert not leerie._ci_licensed(rec, "gen/a.py\t3: E501 x",
                                   [{"scope": [], "rules": ["E501"]}])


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
    (ASK_A, ["tests/run_a.txt", "tests/run_b.txt"], [],
     (["tests/run_a.txt"], [], ["tests/run_b.txt"])),
    (ASK_A, [".", "/", "*", "./"], [], ([], [], [".", "/", "*", "./"])),
    (ASK_A, ["tests"], [], ([], [], ["tests"])),
    ("Stop linting docs/*.md.", ["docs/", "*.md", "docs/*.md"], [],
     (["docs/*.md"], [], ["docs/", "*.md"])),
    ("Turn off E501 for generated code.", [], ["E501", "E5"],
     ([], ["E501"], ["E5"])),
    (ASK_A, [], ["the", "from", "check", "is"],
     ([], [], ["the", "from", "check", "is"])),
    ("Turn off line-too-long.", [], ["E501"], ([], [], ["E501"])),
])
def test_licence_grounded_keeps_what_the_quote_writes(leerie, quote, scope,
                                                      rules, want):
    reported = ["format", "3: E501 line too long", "would reformat"]
    assert leerie._ci_licence_grounded(quote, scope, rules,
                                       reported) == want


def test_licensed_reads_paths_only(leerie):
    rec = {"cwd": "web"}
    lic = [{"scope": ["gen/", "web/x.txt", "*.min.js"], "rules": []}]
    assert leerie._ci_licensed(rec, "gen/a.txt\tformat", lic)
    assert leerie._ci_licensed(rec, "x.txt\tformat", lic)
    assert leerie._ci_licensed(rec, "a/b.min.js\tformat", lic)
    assert not leerie._ci_licensed(rec, "genx/a.txt\tformat", lic)
    both = [{"scope": ["gen/"], "rules": ["E501"]}]
    assert leerie._ci_licensed(rec, "gen/a.py\t3: E501 line too long", both)
    assert not leerie._ci_licensed(rec, "gen/a.py\t3: F401 unused", both)
    assert not leerie._ci_licensed(rec, "gen/a.txt\tformat",
                                   [{"scope": [], "rules": []}])
    assert not leerie._ci_licensed({}, "any/where.txt\tformat",
                                   [{"scope": ["."], "rules": []}])
    for rule, text in [("E5", "3: E501 line"), ("t", "format")]:
        assert not leerie._ci_licensed(
            rec, f"gen/a.py\t{text}", [{"scope": ["gen/"],
                                          "rules": [rule]}])


# --- The probe commit -----------------------------------------------------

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
    """Every restored path as its start entry, whatever the commit did to
    it: changed, added (removed again), deleted (back, with its mode), its
    mode changed, a file made a directory and a directory made a file. The
    rest of the commit's tree is untouched, its parent the round's
    commit."""
    repo = init_git_repo(tmp_path / "repo")
    _commit(repo, {"mod.cfg": "a\n", "gone.cfg": "g\n", "exec.sh": "e\n",
                   "f2d": "file\n", "d2f/inner": "i\n", "other.txt": "o\n"},
            "start")
    (repo / "gone.cfg").chmod(0o755)
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-q", "-m", "gone.cfg executable")
    pre = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "f2d").unlink()
    (repo / "d2f" / "inner").unlink()
    (repo / "d2f").rmdir()
    _commit(repo, {"mod.cfg": "b\n", "new.cfg": "n\n", "gone.cfg": None,
                   "f2d/x": "x\n", "d2f": "f\n", "other.txt": "changed\n"},
            "round")
    (repo / "exec.sh").chmod(0o755)
    run_git_repo_first(repo, "add", "-A")
    run_git_repo_first(repo, "commit", "-q", "-m", "mode")
    post = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    paths = ["mod.cfg", "new.cfg", "gone.cfg", "exec.sh", "f2d", "f2d/x",
             "d2f"]
    sha, unstripped = leerie._commit_restoring(st, repo, post, pre, paths,
                                               "m")
    assert unstripped == []
    got, start, end = (_tree_rows(repo, x) for x in (sha, pre, post))
    want = {k: v for k, v in start.items() if k != "other.txt"}
    want["other.txt"] = end["other.txt"]
    assert got == want
    assert got["gone.cfg"][0] == "100755"
    assert run_git_cwd_first_stdout(repo, "rev-parse", f"{sha}^") == post
    # A start git cannot read makes no commit: a failed read never removes.
    assert leerie._commit_restoring(st, repo, post, "0" * 40, ["mod.cfg"],
                                    "m") == (None, [])
    assert leerie._commit_restoring(st, repo, post, pre, [], "m") == (None,
                                                                      [])


def test_commit_restoring_strips_and_unmoves(leerie, tmp_path):
    """`strip` removes only the text the change added, keeping the path's
    mode and the rest of its change; `unmove` writes the moved path's entry
    (the change's content) back at its source and removes it; a strip of a
    text not added is `unstripped`; a git read that fails makes no
    commit."""
    repo = init_git_repo(tmp_path / "repo")
    pre = _commit(repo, {"a.py": "x = 1  # noqa\ny = 2\n", "m.txt": "m\n"},
                  "start")
    (repo / "m.txt").rename(repo / "moved.txt")
    post = _commit(repo, {"a.py": "x = 10  # noqa\ny = 2  # noqa\n",
                          "moved.txt": "m\nmore\n"}, "round")
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    sha, unstripped = leerie._commit_restoring(
        st, repo, post, pre, [], "m",
        strip={"a.py": ["  # noqa", "# absent"]},
        unmove={"m.txt": "moved.txt"})
    assert unstripped == [("a.py", "# absent")]
    show = lambda p: run_git_cwd_first_stdout(repo, "show", f"{sha}:{p}")
    assert show("a.py") == "x = 10  # noqa\ny = 2"
    assert show("m.txt") == "m\nmore"
    assert "moved.txt" not in _tree_rows(repo, sha)
    # Nothing left to undo: no commit.
    assert leerie._commit_restoring(
        st, repo, post, pre, [], "m", strip={"a.py": ["# absent"]}) == (
            None, [("a.py", "# absent")])
    assert leerie._commit_restoring(
        st, repo, post, "0" * 40, [], "m",
        strip={"a.py": ["  # noqa"]})[0] is None


def test_strip_removes_only_what_the_change_added(leerie):
    """A suppression the start had stays, on a line the change also edited
    too: only the occurrences a changed line holds more than the line it
    replaced go (the start's suppressed line is never exposed, which would
    report a diagnostic no change hid)."""
    before = "a = 1  # noqa\nb = 2\n"
    after = "a = 10  # noqa\nb = 2  # noqa\n"
    assert leerie._ci_strip_added(before, after, "  # noqa") == (
        "a = 10  # noqa\nb = 2\n")
    # Two on one edited line where one was: the later goes.
    assert leerie._ci_strip_added("x # a\n", "y # a # a\n", " # a") == (
        "y # a\n")
    # A stretch that replaced a different number of lines is read whole.
    assert leerie._ci_strip_added("p # a\n", "p # a\nq\nr # a\n",
                                  " # a") == "p # a\nq\nr\n"
    assert leerie._ci_strip_added("x\n", "x\n// off\ny\n", "// off") == (
        "x\ny\n")
    assert leerie._ci_strip_added("x  # noqa\n", "x  # noqa\n",
                                  "  # noqa") is None


# --- Where it runs: every kept round, and the final tree ------------------

def test_the_final_tree_is_compared_with_the_base(leerie, world,
                                                  monkeypatch):
    """Routes 4 and 5: a narrowing committed during execution, which no
    round measured, is read on the final tree against the run's base and
    is unmet, `narrowed`; the final conformer's note says how to undo it."""
    w = world
    final = _commit(w["repo"], {"src/app.txt": "clean\nfeature\n",
                                ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                    "an implementer's commit")
    monkeypatch.setattr(leerie, "_staging_path", lambda _d: w["repo"])
    w["answer"] = NARROWS
    unmet = asyncio.run(leerie._run_ci_parity_final(
        w["st"].run_dir, w["st"], dict(leerie.DEFAULT_CAPS)))
    u, = unmet
    assert (u["id"], u["why"], u["diagnostics"], u["since"]) == (
        "fmt", "narrowed", KEYS, w["pre"])
    rec = w["st"].data["ci_parity"]["final"]
    assert rec["sha"] == final
    assert rec["narrowing"]["checks"] == {"fmt": {"returned": KEYS}}
    assert leerie._ci_parity_unmet(w["st"]) == unmet
    note = leerie._format_ci_unmet_feedback(unmet)
    assert f"put `.fmtignore` back as it was at {w['pre'][:12]}" in note
    assert "tests/run_a.txt: format" in note


def test_the_final_trees_unread_narrowing_keeps_the_run_from_done(
        leerie, world, monkeypatch):
    """The final tree's narrowing against the base not read (the worker
    failed): listed in `final.narrowing_unread`, which the shipping tree's
    unmeasured list names — never a pass."""
    w = world
    st = w["st"]
    final = _commit(w["repo"], {".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                    "an implementer's commit")
    monkeypatch.setattr(leerie, "_staging_path", lambda _d: w["repo"])
    w["fail"] = True
    asyncio.run(leerie._run_ci_parity_final(w["repo"].parent, st,
                                            dict(leerie.DEFAULT_CAPS)))
    assert st.data["ci_parity"]["final"]["narrowing_unread"] == [{
        "label": "the final tree against the base", "post_sha": final,
        "checks": {"fmt": "the check_narrowing worker failed"}}]
    line, = [x for x in leerie._unmeasured_on_shipping_tree(st)
             if "narrowed" in x]
    assert line == (
        "1 change(s) may have narrowed what the repository's merge checks "
        "examine, and whether they did was not measured: the final tree "
        "against the base: fmt (the check_narrowing worker failed)")


def test_a_later_measurement_of_the_same_round_replaces_its_unread(leerie,
                                                                   world):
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


def test_an_unread_round_that_ships_keeps_the_run_from_done(
        leerie, world, monkeypatch):
    """A kept round's unread narrowing whose commit ships is listed by the
    final pass; a rolled-back round's is not."""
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
    w["pre"] = final
    kept = _exclude_round(w)
    w["fail"] = True
    _round(leerie, w, kept)
    asyncio.run(leerie._run_ci_parity_final(w["repo"].parent, st,
                                            dict(leerie.DEFAULT_CAPS)))
    assert st.data["ci_parity"]["final"]["narrowing_unread"][0] == {
        "label": "r1g1", "post_sha": kept,
        "checks": {"fmt": "the check_narrowing worker failed"}}


def test_a_commit_staging_no_longer_holds_is_not_shipping(leerie, tmp_path):
    repo = init_git_repo(tmp_path / "repo")
    a = _commit(repo, {"a": "1\n"}, "a")
    b = _commit(repo, {"b": "1\n"}, "b")
    got = asyncio.run(leerie._staging_ancestry(repo, [a, b, "f" * 40], b))
    assert got == [0, 0, 1]


# --- What a narrowed check is handed, and how a round goes back ------------

class _Stop(Exception):
    pass


def test_the_comment_restore_runs_its_measurement_without_narrowing(
        leerie, world, monkeypatch):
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
    tree = ast.parse(textwrap.dedent(inspect.getsource(
        leerie._comment_only_restore)))
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)
             and getattr(c.func, "id", "") == "_ci_round_regressions"]
    assert len(calls) == 2
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert isinstance(kw.get("narrowing"), ast.Constant)
        assert kw["narrowing"].value is False


def test_the_gate_reasks_and_a_reask_that_undoes_it_is_kept(leerie, world):
    w = world
    post = _commit(w["repo"], {"src/app.txt": "clean\nfixed\n",
                               ".fmtignore": "\n".join(RUN_TESTS) + "\n"},
                   "round")
    w["answer"] = NARROWS
    notes: list[str] = []

    async def reask(note, kind):
        notes.append(note)
        assert kind == "checks"
        w["answer"] = {"narrowing": []}
        _commit(w["repo"], {".fmtignore": None}, "put the ignore list back")

    mc, asked = asyncio.run(leerie._merge_check_gate(
        w["st"], dict(leerie.DEFAULT_CAPS), w["repo"], w["pre"],
        label="r1g1", reask=reask))
    assert asked == [{"post_sha": post, "broke": ["fmt"]}]
    note, = notes
    assert note.startswith("Your commit narrowed what the repository's "
                           "merge check(s) below examine")
    assert (f"put `.fmtignore` back as it was at {w['pre'][:12]} (remove it "
            "if it was not there): ignores the run's two test files") in note
    assert "`.fmtignore` stops it reporting: tests/run_a.txt: format" in note
    assert not _narrowed(mc)


def test_a_narrowed_check_rolls_the_round_back_under_its_own_cause(leerie):
    b = {"id": "fmt", "why": "narrowed", "argv": ["fmt-check"],
         "paths": [{"path": ".fmtignore", "undo": "restore",
                    "how": "ignores two files"}],
         "lines": ["`.fmtignore` stops it reporting: tests/run_a.txt: format"]}
    red = {"id": "tsc", "why": "red", "lines": ["a.ts:1 error TS1"]}
    cause, words = leerie._ratchet_rollback_why({"merge_checks_broke": [b]})
    assert cause == "narrowed_merge_check"
    assert words == ("narrowed what the repository's merge check(s) examine:"
                     " fmt (`.fmtignore` stops it reporting: "
                     "tests/run_a.txt: format)")
    cause, words = leerie._ratchet_rollback_why(
        {"merge_checks_broke": [red, b]})
    assert cause == "red_merge_check"
    assert "; and narrowed what merge check(s) examine: fmt" in words
    note = leerie._redrive_merge_check_note(b)
    assert note["kind"] == "control_regression" and note["key"] == "ci-fmt"
    assert "narrowed what this merge check examines" in note["detail"]
    assert "`.fmtignore` (restore): ignores two files" in note["detail"]


def test_a_narrowed_note_is_never_cleared_by_green_and_settles_on_its_units(
        leerie, world):
    """The re-drive: a narrowed check reads green — that is what narrowing
    does — so a green kept reading never clears its note; its units are the
    diagnostics undoing the narrowing reported, so once each was handed and
    every one lies in a test the run added, it is settled (the run ends
    unconverged on it, never done)."""
    w = world
    st, repo = w["st"], w["repo"]
    added = ("tests/test_run_a.py", "tests/test_run_b.py")
    keys = sorted(f"{p}\tformat" for p in added)
    base = _commit(repo, {"src/base.txt": "b\n"}, "the run's base")
    head = _commit(repo, {**{p: "x = 1 \n" for p in added},
                          ".fmtignore": "\n".join(added) + "\n"},
                   "run-added tests, narrowed")
    tree = run_git_cwd_first_stdout(repo, "rev-parse", f"{head}^{{tree}}")
    leerie._ci_remember(st, tree, {"fmt": {"rc": 0, "passed": True,
                                           "dirty": False,
                                           "duration_sec": 0.1}}, "final")
    note = {"kind": "ci_check", "key": "ci-fmt:narrowed", "id": "fmt",
            "why": "narrowed", "cwd": ".", "diagnostics": keys}
    caps = dict(leerie.DEFAULT_CAPS)
    assert leerie._redrive_checks_cleared(st, caps, [note], tree, []) == set()
    reading = leerie._redrive_checks_read(st, caps, [note], tree, [])
    assert reading == {"ci-fmt:narrowed": {"green": False,
                                           "diagnostics": keys}}
    got = reading["ci-fmt:narrowed"]
    assert leerie._redrive_ci_unclosable(
        repo, base, head, note, got, keys) == list(added)
    assert leerie._redrive_ci_unclosable(
        repo, base, head, note, got, keys[:1]) == []


def test_the_outcome_names_a_narrowed_check_as_narrowed(leerie):
    assert leerie._ci_unmet_key({"id": "fmt", "why": "narrowed"}) == (
        "fmt:narrowed")
    assert leerie._ci_unmet_key({"id": "fmt", "why": "red"}) == "fmt"
