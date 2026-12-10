"""The workspace checkout (IMPLEMENTATION §0.5 *Stage 3*, **The workspace
checkout**): a worker that judges the whole change of a run of several
repositories reads one directory whose child `<alias>` is that repository's
detached checkout, and every path it returns is read in the repository it
names (`_repo_tree`). At one repository it is the one `_judge_checkout`.

Two real repositories, each with its own run repository and staging
worktree on the run branch; only workers (`claude_p`) are stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path

import pytest

from tests.conftest import (relocate_into_run_repo,
                            run_git_cwd_first_stdout)

ALIASES = ("alpha", "beta")
RUN_ID = "r-ws-judges"


def _user_repo(root: Path, alias: str) -> None:
    """`main` at a base commit and the run branch one commit ahead. Both
    repositories hold `shared.py`, each its own text, so a path read in the
    wrong repository reads the other's file."""
    root.mkdir(parents=True)
    run_git_cwd_first_stdout(root, "init", "-q", "-b", "main")
    run_git_cwd_first_stdout(root, "config", "user.email", "t@t")
    run_git_cwd_first_stdout(root, "config", "user.name", "t")
    (root / "shared.py").write_text(f"OWNER = 'the {alias} repository'\n")
    run_git_cwd_first_stdout(root, "add", "-A")
    run_git_cwd_first_stdout(root, "commit", "-qm", "base")
    run_git_cwd_first_stdout(root, "checkout", "-qb", f"leerie/runs/{RUN_ID}")
    (root / f"{alias}.py").write_text(f"ADDED = 'by the run in {alias}'\n")
    run_git_cwd_first_stdout(root, "add", "-A")
    run_git_cwd_first_stdout(root, "commit", "-qm", "wave-1")
    run_git_cwd_first_stdout(root, "checkout", "-q", "main")


@pytest.fixture
def ws(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.setenv("LEERIE_REPO_ALIAS", ALIASES[0])
    work = tmp_path / "work"
    for a in ALIASES:
        _user_repo(work / a, a)
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=work)
    st.data = {
        "task": "x", "answers": {"source_of_truth": "codebase"},
        "verbosity": "quiet", "required_items": [],
        "repos": {a: {"root": str(work / a), "working_branch": "main"}
                  for a in ALIASES},
    }
    st.save()
    (st.run_dir / "logs").mkdir(exist_ok=True)
    for a in ALIASES:
        with leerie._bound_repo(a):
            staging = leerie._staging_path(st.run_dir)
            staging.parent.mkdir(parents=True)
            run_git_cwd_first_stdout(work / a, "worktree", "add", "-q", str(staging),
                 f"leerie/runs/{RUN_ID}")
            relocate_into_run_repo(leerie, st)
    st.save()
    yield st
    st.release_lock()


def _tip(leerie, st, alias: str) -> str:
    return run_git_cwd_first_stdout(leerie._staging_path(st.run_dir, alias), "rev-parse", "HEAD")


def _base(leerie, st, alias: str) -> str:
    return run_git_cwd_first_stdout(leerie._staging_path(st.run_dir, alias), "rev-parse",
                "HEAD~1")


def _enter(leerie, st, name: str, revs=None, body=None) -> dict:
    """Enter a workspace checkout, record what it holds, leave it."""
    seen: dict = {}

    async def run() -> None:
        async with leerie._judge_workspace_checkout(st, name, revs) as tree:
            seen["tree"] = tree
            seen["children"] = {
                a: Path(os.path.realpath(leerie._repo_tree(tree, a)))
                for a in ALIASES}
            seen["heads"] = {a: run_git_cwd_first_stdout(leerie._repo_tree(tree, a), "rev-parse",
                                     "HEAD") for a in ALIASES}
            if body is not None:
                seen["body"] = await body(tree)
    asyncio.run(run())
    return seen


def test_each_child_is_its_own_repositorys_commit(leerie, ws):
    seen = _enter(leerie, ws, "delivery-judge")
    tree = seen["tree"]
    assert tree.parent == ws.run_dir / leerie.WORKSPACE_CHECKOUTS_NAME
    assert seen["heads"] == {a: _tip(leerie, ws, a) for a in ALIASES}
    for a in ALIASES:
        child = seen["children"][a]
        # A detached checkout of that repository's run repository, never
        # its staging, under that repository's own worktrees.
        assert child.parent == leerie._run_worktrees(ws.run_dir, a).resolve()
        assert child != leerie._staging_path(ws.run_dir, a).resolve()
    # Everything goes with the call: the directory, each checkout and its
    # registration.
    assert not tree.exists()
    for a in ALIASES:
        assert not seen["children"][a].exists()
        listed = run_git_cwd_first_stdout(leerie._staging_path(ws.run_dir, a), "worktree",
                      "list", "--porcelain")
        assert leerie.WORKSPACE_CHILD_PREFIX not in listed


def test_an_epoch_picks_each_repositorys_commit(leerie, ws):
    base = _base(leerie, ws, "alpha")
    seen = _enter(leerie, ws, "pr-review", {"alpha": base})
    # The epoch names alpha's base; beta, which it does not name, is at
    # its staging HEAD.
    assert seen["heads"] == {"alpha": base, "beta": _tip(leerie, ws, "beta")}


def test_a_cite_is_read_in_the_repository_it_names(leerie, ws):
    async def body(tree: Path) -> dict:
        cache: dict = {}

        def status(repo: str, path: str, quote: str) -> str:
            return leerie._verify_delivery_cite(
                {"repo": repo, "path": path, "line_start": 1,
                 "line_end": 1, "quote": quote}, tree, "", cache)
        return {
            "own": status("alpha", "alpha.py", "ADDED = 'by the run in alpha'"),
            "other": status("beta", "alpha.py",
                            "ADDED = 'by the run in alpha'"),
            # Equal paths in both repositories, read through one cache:
            # each is its own repository's file.
            "a_shared": status("alpha", "shared.py",
                               "OWNER = 'the alpha repository'"),
            "b_shared": status("beta", "shared.py",
                               "OWNER = 'the alpha repository'"),
            "b_own": status("beta", "shared.py",
                            "OWNER = 'the beta repository'"),
            # An absolute path inside the named child is made relative to
            # that child, not to the workspace directory.
            "abs": status("beta", str(leerie._repo_tree(tree, "beta")
                                      / "shared.py"),
                          "OWNER = 'the beta repository'"),
        }
    got = _enter(leerie, ws, "delivery-judge", body=body)["body"]
    assert got == {"own": "ok", "other": "no_file", "a_shared": "ok",
                   "b_shared": "absent", "b_own": "ok", "abs": "ok"}


def test_enumerated_members_carry_and_are_read_in_their_repository(
        leerie, ws):
    async def body(tree: Path) -> dict:
        raw = {"sets": [{
            "item_index": 0, "checklist_index": 0, "over": "places",
            "set": "s",
            "members": [{"repo": "alpha", "path": "alpha.py", "line": 1,
                         "place": "p"},
                        {"repo": "beta", "path": "alpha.py", "line": 1,
                         "place": "absent in beta"}],
            "searches": [{"repo": "beta", "regex": "OWNER",
                          "pathspec": ""}]}]}
        return leerie._delivery_enumeration(
            raw, tree, {0: [{"checklist_index": 0, "part": "p"}]})
    got = _enter(leerie, ws, "delivery-judge", body=body)["body"]
    members = {(m["repo"], m["path"]) for m in got[0]}
    assert members == {("alpha", "alpha.py"), ("beta", "shared.py")}
    checklist = leerie._delivery_checklist({"item": "x"}, got[0])
    assert {e.get("repo") for e in checklist[1:]} == {"alpha", "beta"}
    assert any(e["part"].startswith("alpha:alpha.py") for e in checklist)


def test_run_additions_are_each_repositorys_own_hunks(leerie, ws):
    # A set over the code the run adds lists every repository's hunks from
    # its own base in the epoch, each member naming its repository.
    base = {a: _base(leerie, ws, a) for a in ALIASES}

    async def body(tree: Path) -> dict:
        raw = {"sets": [{"item_index": 0, "checklist_index": 0,
                         "over": "run_additions", "set": "s",
                         "members": [], "searches": []}]}
        return leerie._delivery_enumeration(
            raw, tree, {0: [{"checklist_index": 0, "part": "p"}]},
            base=base)
    got = _enter(leerie, ws, "delivery-judge", body=body)["body"]
    assert sorted((m["repo"], m["path"], m["line"]) for m in got[0]) == [
        ("alpha", "alpha.py", 1), ("beta", "beta.py", 1)]


def test_a_review_finding_is_verified_in_the_repository_it_names(
        leerie, ws, monkeypatch):
    seen: dict = {}

    async def claude_p(**kw):
        cwd = Path(kw["cwd"])
        seen["cwd"] = cwd
        seen["prompt"] = kw["user_prompt"]
        seen["children"] = leerie._workspace_checkout_children(ws.run_dir,
                                                               cwd)
        quote = "OWNER = 'the beta repository'"
        return {"findings": [
            {"repo": "beta", "item_id": None, "kind": "bug",
             "path": "shared.py", "line_start": 1, "line_end": 1,
             "quote": quote, "item_span_quote": None, "explanation": "e"},
            {"repo": "alpha", "item_id": None, "kind": "bug",
             "path": "shared.py", "line_start": 1, "line_end": 1,
             "quote": quote, "item_span_quote": None, "explanation": "e"}]}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(ws, "bump_workers", lambda caps: None,
                        raising=False)
    bases = {a: _base(leerie, ws, a) for a in ALIASES}
    heads = {a: _tip(leerie, ws, a) for a in ALIASES}
    rec = asyncio.run(leerie._pr_review_record(
        ws, {}, {}, {}, None, bases, heads, "pr-review"))
    assert "error" not in rec, rec
    assert [f["verified"] for f in rec["findings"]] == [True, False]
    # The worker ran in the workspace checkout, each child its repository.
    assert set(seen["children"]) == set(ALIASES)
    assert seen["cwd"].parent == ws.run_dir / leerie.WORKSPACE_CHECKOUTS_NAME
    # Its diff is every repository's, each path named by its repository.
    assert "alpha:alpha.py" in seen["prompt"]
    assert "beta:beta.py" in seen["prompt"]


def test_each_repositorys_final_conformance_gets_only_its_findings(
        leerie, ws):
    ws.data["pr_review"] = {"findings": [
        {"repo": "alpha", "verified": True, "kind": "bug", "path": "a.py",
         "line_start": 1, "line_end": 1, "quote": "q", "explanation": "e"},
        {"repo": "beta", "verified": True, "kind": "bug", "path": "b.py",
         "line_start": 1, "line_end": 1, "quote": "q", "explanation": "e"}]}
    shown = {}
    for a in ALIASES:
        with leerie._bound_repo(a):
            shown[a] = sorted(leerie._set_aside_findings(
                ws, None, None, lambda _p: "q"))
    # Numbered across the review, each handed to its own repository.
    assert shown == {"alpha": ["pr-0"], "beta": ["pr-1"]}


def test_a_workspace_checkouts_children_are_granted_as_views(leerie, ws):
    async def body(tree: Path) -> dict:
        children = leerie._workspace_checkout_children(ws.run_dir, tree)
        return {"repoless": leerie._is_repoless_cwd(ws.run_dir, tree),
                "reads": leerie._extra_view_reads(
                    ws.run_dir, list(children.values()))}
    got = _enter(leerie, ws, "observability-judge", body=body)["body"]
    assert got["repoless"] is True
    # Each child read, with its run repository; nothing else.
    assert {Path(r).name for r in got["reads"]} >= {
        f"repo.{a}" for a in ALIASES}
    assert len(got["reads"]) == 2 * len(ALIASES)


def test_one_repository_is_the_one_judge_checkout(leerie, tmp_path,
                                                  monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "app")
    calls: list = []

    @contextlib.asynccontextmanager
    async def judge_checkout(st, staging, name, *, rev=None,
                             install_caps=None):
        calls.append((staging, name, rev, install_caps))
        yield Path("/made/checkout")
    monkeypatch.setattr(leerie, "_judge_checkout", judge_checkout)

    async def run() -> Path:
        async with leerie._judge_workspace_checkout(
                object(), "pr-review", "abc123", staging=Path("/staging"),
                install_caps={"workers": 3}) as tree:
            return tree
    assert asyncio.run(run()) == Path("/made/checkout")
    assert calls == [(Path("/staging"), "pr-review", "abc123",
                      {"workers": 3})]
    # And a path is the tree itself.
    assert leerie._repo_tree("/t", "app") == Path("/t")


def test_each_child_is_installed_and_its_stores_go_with_it(leerie, ws,
                                                           monkeypatch):
    """`install_caps` (the PR reviewer's, #817) reaches every child, each
    installed under its own repository's binding and logged in that
    repository's log directory (`_logs_dir`: one shared `logs/` had both
    repositories' installs, of one step name, write one file); on exit each
    child's own
    stores — in its repository's stores home, where the install made them
    (`_tree_stores_dir`) — are removed, though the children are left after
    every binding has ended."""
    caps = {"workers": 7}
    installs: list = []

    async def ensure(tree, st, got_caps, **kw):
        installs.append({"alias": leerie._repo_alias(),
                         "tree_alias": leerie._tree_alias(tree),
                         "caps": got_caps,
                         "log": os.path.relpath(kw["log_path"], st.run_dir)})
        _t, stores = leerie._tree_stores_dir(tree)
        stores.mkdir(parents=True)
        (stores / "made-by-install").write_text("x\n")
        return True
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", ensure)
    seen: dict = {}

    async def run() -> None:
        async with leerie._judge_workspace_checkout(
                ws, "pr-review", install_caps=caps) as tree:
            seen["stores"] = {
                a: leerie._tree_stores_dir(
                    os.path.realpath(leerie._repo_tree(tree, a)))[1]
                for a in ALIASES}
            seen["present"] = {a: p.is_dir()
                               for a, p in seen["stores"].items()}
    asyncio.run(run())
    assert installs == [{"alias": a, "tree_alias": a, "caps": caps,
                         "log": f"logs.{a}/workspace-pr-review-install.log"}
                        for a in ALIASES]
    assert seen["present"] == {a: True for a in ALIASES}
    # Each in its own repository's stores home, so the two are apart.
    assert seen["stores"]["alpha"] != seen["stores"]["beta"]
    assert {a: p.exists() for a, p in seen["stores"].items()} == {
        a: False for a in ALIASES}


def test_an_added_absence_claim_reads_its_repositorys_own_start(leerie, ws):
    """An `ABSENT_ADDED` citation (#833) at several repositories is checked
    against the run's own start of the repository it names: the record
    holds one per alias, as for `UNCHANGED:`."""
    record = leerie._ExecutedRecord(
        "", own_start={a: _base(leerie, ws, a) for a in ALIASES})

    async def body(tree: Path) -> dict:
        def status(repo: str, quote: str) -> str:
            return leerie._delivery_cite_located(
                {"repo": repo, "path": "ABSENT_ADDED", "quote": quote},
                tree, record, {})[0]
        return {
            # A line the run added in beta matches: the claim is false.
            "added": status("beta", "by the run in beta"),
            # A line on beta's base matches only there: no added line does.
            "base": status("beta", "the beta repository"),
            # Nothing the run added in alpha says beta.
            "other": status("alpha", "by the run in beta"),
        }
    got = _enter(leerie, ws, "delivery-judge", body=body)["body"]
    assert got == {"added": "absent_found", "base": "absent_ok",
                   "other": "absent_ok"}


def _commit_review_tests(leerie, st, alias: str, files: dict) -> str:
    """Commit `files` on `alias`'s staging; the new commit's tree."""
    staging = leerie._staging_path(st.run_dir, alias)
    for rel, text in files.items():
        (staging / rel).parent.mkdir(parents=True, exist_ok=True)
        (staging / rel).write_text(text)
    run_git_cwd_first_stdout(staging, "add", "-A")
    run_git_cwd_first_stdout(staging, "-c", "user.email=t@t", "-c",
                             "user.name=t", "commit", "-qm", "tests")
    return run_git_cwd_first_stdout(staging, "rev-parse", "HEAD^{tree}")


def test_a_reviewers_runner_runs_each_repositorys_own_test_files(
        leerie, ws, monkeypatch):
    """#1011's rule at several repositories: the reviewer's checkout is the
    workspace checkout, whose child `<alias>` links to that repository's
    own checkout, so the test-run grant is each repository's, rooted at its
    child (`_test_runs_payload(..., {alias: root})`, `_test_run_refusal`).
    One repository's grant read against the checkout's own root refused
    every file the reviewer named. The results it is handed are each
    repository's: a ledger tree counts only for the repository that holds
    it, so the same path in two repositories keeps two results."""
    from tests.test_reader_shell_grant import _decide
    from tests.test_tree_reader_tools import _hook_commands
    monkeypatch.setattr(leerie, "_blt_verbs", lambda _r: [])
    monkeypatch.setattr(leerie, "_canonical_test_command",
                        lambda _r, *a: "python3 -m pytest")
    monkeypatch.setattr(ws, "bump_workers", lambda caps: None,
                        raising=False)
    bases = {a: _base(leerie, ws, a) for a in ALIASES}
    test = "def test_x():\n    pass\n"
    trees = {
        "alpha": _commit_review_tests(leerie, ws, "alpha",
                                      {"tests/test_a.py": test}),
        "beta": _commit_review_tests(leerie, ws, "beta",
                                     {"tests/test_a.py": test,
                                      "tests/test_b.py": test}),
    }
    heads = {a: _tip(leerie, ws, a) for a in ALIASES}
    # Oldest first. The newest, a tree no repository holds, would make
    # beta's `tests/test_b.py` FAILED if it were read for beta.
    ws.data["test_ledger"] = {
        trees["alpha"]: {"tests/test_a.py": True},
        trees["beta"]: {"tests/test_a.py": False, "tests/test_b.py": True},
        "0" * 40: {"tests/test_b.py": False},
    }
    ws.save()
    commands = {
        "a file of alpha": "python3 -m pytest alpha/tests/test_a.py",
        "a file of beta from its child": "cd beta && python3 -m pytest "
                                         "tests/test_b.py",
        "a name filter beside a file": "python3 -m pytest -k login "
                                       "alpha/tests/test_a.py",
        "a directory of beta": "python3 -m pytest beta/tests/",
        "a non-test file of alpha": "python3 -m pytest alpha/shared.py",
        "a name filter alone": "python3 -m pytest -k login",
    }
    seen: dict = {}

    async def claude_p(**kw):
        cwd = Path(kw["cwd"])
        # `claude_p` gives a worker here the workspace guard.
        seen["repoless"] = leerie._is_repoless_cwd(ws.run_dir, cwd)
        guard = leerie._workspace_guard(kw["allowed_tools"], ws,
                                        worker=kw["schema_key"])
        (hook,) = [c for c in _hook_commands(json.loads(guard["settings"]))
                   if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
        seen["decisions"] = {k: _decide(hook, cwd, c)
                             for k, c in commands.items()}
        seen["prompt"] = kw["user_prompt"]
        return {"findings": []}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    rec = asyncio.run(leerie._pr_review_record(
        ws, {}, {}, {}, None, bases, heads, "pr-review"))
    assert "error" not in rec, rec
    assert seen["repoless"] is True
    verdicts = {k: (d or {}).get("permissionDecision", "allow")
                for k, d in seen["decisions"].items()}
    reasons = {k: d["permissionDecisionReason"].split(" — ", 1)[0]
               for k, d in seen["decisions"].items()
               if d and d.get("permissionDecision") == "deny"}
    assert reasons == {
        "a directory of beta": "`beta/tests/` is a directory",
        "a non-test file of alpha": "`alpha/shared.py` is not a test file",
        "a name filter alone": "the run names no test file"}
    assert {k for k, v in verdicts.items() if v != "deny"} == {
        "a file of alpha", "a file of beta from its child",
        "a name filter beside a file"}
    lines = seen["prompt"].split("LEERIE'S OWN TEST RESULTS", 1)[1]
    lines = [ln for ln in lines.splitlines()[1:] if ln.startswith("- ")]
    assert lines == [
        "- `beta:tests/test_a.py`: FAILED (on this commit)",
        "- `alpha:tests/test_a.py`: passed (on this commit)",
        "- `beta:tests/test_b.py`: passed (on this commit)"]
    # Each repository's test line, labelled.
    assert ("alpha: The repository's test command is `python3 -m pytest`; "
            "it runs only test files you name by path") in seen["prompt"]
