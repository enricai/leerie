"""A run directory of an older layout is carried forward, not refused
(DESIGN §6 *A run directory is continued only by a leerie of its layout*;
enricai/leerie#619).

The fixture is a layout-4 run directory with the git records leerie 0.113.43
itself wrote (measured on a directory its own `_ensure_run_repo`,
`setup-run.sh`, `new-worktree.sh`, `_worktree_add_detached_async` and
`_ref_less_clone` made): the flat `repo`, a tree repository per committing
tree in `tree-repos/` borrowing `repo/objects` through an absolute
`alternates`, each tree's `.git` file and each administrative `gitdir` naming
the other by its absolute path, a ref-less clone with its leerie-owned git
directory in `clone-gits/` (`core.worktree`), and the stores beside the trees.
Its `state.json` carries the flat per-repo keys and the path values a real
layout-4 run's state held (`planning_worktree`, the provision's version-file
path). The real `main()` resumes it with only `_orchestrate` stubbed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import fake_claude_on_path, run_git_out
from tests.test_run_layout import _main

RID = "r1abcdef0123"
SHORT = RID[:12]


# Every path the fixture hands git is absolute, so where it runs is moot.
_ID = ("user.email=t@t", "user.name=t")
ROOT = Path("/")


def _tree_repo(rd: Path, name: str, branch: str, sha: str) -> Path:
    """A layout-4 tree repository and its worktree, as `worktree-lib.sh`
    made them: a bare repository borrowing the run repository's objects (an
    absolute `alternates`), one branch, and its worktree in `worktrees/`."""
    tr = rd / "tree-repos" / name
    run_git_out(ROOT, "init", "-q", "--bare", str(tr), config=_ID)
    (tr / "objects" / "info" / "alternates").write_text(
        f"{rd / 'repo' / 'objects'}\n")
    run_git_out(ROOT, "--git-dir", str(tr), "update-ref",
                f"refs/heads/{branch}", sha, config=_ID)
    run_git_out(ROOT, "--git-dir", str(tr), "worktree", "add", "-q",
                str(rd / "worktrees" / name), branch, config=_ID)
    return rd / "worktrees" / name


@pytest.fixture()
def layout4(leerie, tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    run_git_out(user, "init", "-q", "-b", "main", config=_ID)
    (user / "app.py").write_text("x = 1\n")
    (user / ".gitignore").write_text("deps/\n")
    run_git_out(user, "add", "-A", config=_ID)
    run_git_out(user, "commit", "-qm", "base", config=_ID)
    base = run_git_out(user, "rev-parse", "HEAD", config=_ID)
    monkeypatch.chdir(user)
    state_root = tmp_path / "state"
    monkeypatch.setenv("LEERIE_STATE_DIR", str(state_root))
    fake_claude_on_path(tmp_path, monkeypatch)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    rd = state_root / "runs" / RID
    (rd / "logs").mkdir(parents=True)

    repo = rd / "repo"
    run_git_out(ROOT, "init", "-q", "--bare", str(repo), config=_ID)
    run_git_out(ROOT, "--git-dir", str(repo), "fetch", "-q", str(user),
                "main:refs/heads/main", config=_ID)
    staging = _tree_repo(rd, "staging", f"leerie/runs/{RID}", base)
    tree = _tree_repo(rd, f"{SHORT}-s1", f"leerie/subtasks/{RID}/s1", base)
    (tree / "feat.py").write_text("y = 2\n")
    run_git_out(tree, "add", "-A", config=_ID)
    run_git_out(tree, "commit", "-qm", "feat", config=_ID)
    (tree / "app.py").write_text("x = 1\n# wip\n")      # uncommitted
    (tree / "deps").mkdir()
    (tree / "deps" / "bin").write_text(f"#!{tree}/deps/python\n")
    helper = rd / "worktrees" / f"{SHORT}-confirm-base"
    run_git_out(ROOT, "--git-dir", str(repo), "worktree", "add", "-q",
                "--detach", str(helper), base, config=_ID)
    clone = rd / "worktrees" / f"{SHORT}-falsifier-c1"
    run_git_out(ROOT, "clone", "-q", "--shared", "--no-checkout",
                str(repo), str(clone), config=_ID)
    run_git_out(clone, "checkout", "-q", "--detach", base, config=_ID)
    cg = rd / "clone-gits" / clone.name
    run_git_out(ROOT, "init", "-q", "--bare", str(cg), config=_ID)
    (cg / "objects" / "info" / "alternates").write_text(
        f"{repo / 'objects'}\n")
    run_git_out(ROOT, "--git-dir", str(cg), "config", "core.worktree",
                str(clone), config=_ID)
    (cg / "HEAD").write_text(base + "\n")
    run_git_out(ROOT, "--git-dir", str(cg), "--work-tree", str(clone),
                "read-tree", base, config=_ID)
    (rd / "worktrees" / ".stores" / "stores" / "npm").mkdir(parents=True)
    (rd / "worktrees" / ".stores" / "stores" / "npm" / "old-pkg").write_text(
        f"{rd}/worktrees/.stores\n")

    state = {
        "task": "a task", "started_at": "2026-12-02T00:00:00+00:00",
        "categories": ["feature"], "current_phase": "phase 4-5: implementing",
        "waves": [["s1"]], "completed_waves": 0,
        "subtask_status": {"s1": "in_progress"},
        "leerie_version": "0.113.43", "run_layout": 4, "run_repo": "repo",
        "working_branch": "main", "pr_base_branch": "release",
        "base_sha": base,
        "planning_worktree": str(rd / "worktrees" / f"{SHORT}-planning"),
        "provision": {"mise_versions": {"node": [{"source": {
            "path": str(rd / "worktrees" / f"{SHORT}-provision" / ".nv")}}]}},
        "outcome_reasons": [f"{rd}/worktrees is where the trees were"],
        "inspect_dirs": ["/elsewhere//x/"],
    }
    (rd / "state.json").write_text(json.dumps(state))
    (rd / "run.json").write_text(json.dumps(
        {"run_id": RID, "started_at": state["started_at"]}))
    return {"rd": rd, "base": base,
            "tree_sha": run_git_out(tree, "rev-parse", "HEAD", config=_ID),
            "names": [staging.name, tree.name, helper.name, clone.name]}


def _old_prefixes(rd: Path) -> list[str]:
    """Every file under `rd` outside reflogs that still names a directory
    by its layout-4 path."""
    olds = [f"{rd}/{n}/" for n in ("repo", "worktrees", "tree-repos",
                                   "clone-gits")]
    hits = []
    for p in rd.rglob("*"):
        rel = p.relative_to(rd)
        if not p.is_file() or p.is_symlink() or "logs" in rel.parts \
                or rel.name == "state.json":
            continue
        if "objects" in rel.parts and rel.name != "alternates":
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        if any(o in text for o in olds):
            hits.append(str(p.relative_to(rd)))
    return sorted(hits)


def test_resume_carries_a_layout_4_run_forward_and_drives_it(
        leerie, layout4, monkeypatch):
    rd, alias = layout4["rd"], os.environ["LEERIE_REPO_ALIAS"]
    # The migrated directory is read as the resumed run has it, before its
    # end removes what the process owns there (the clone's git directory).
    monkeypatch.setattr(leerie, "_release_owned_run_dirs", lambda: None)
    code, seen = _main(leerie, monkeypatch, ["resume", RID])
    assert (code, seen) == (None, {"run_id": RID})

    on_disk = json.loads((rd / "state.json").read_text())
    assert on_disk["run_layout"] == 5
    assert on_disk["run_repo"] == f"repo.{alias}"
    assert on_disk["repos"][alias] == {
        "root": str(Path.cwd()), "working_branch": "main",
        "pr_base_branch": "release", "base_sha": layout4["base"]}
    assert not {"working_branch", "pr_base_branch", "base_sha"} & set(on_disk)
    assert on_disk["planning_worktree"] == \
        str(rd / f"worktrees.{alias}" / f"{SHORT}-planning")
    assert on_disk["provision"]["mise_versions"]["node"][0]["source"]["path"] \
        == str(rd / f"worktrees.{alias}" / f"{SHORT}-provision" / ".nv")
    # Prose that mentions a path is no path value: left as it was.
    assert on_disk["outcome_reasons"] == \
        [f"{rd}/worktrees is where the trees were"]
    # A path outside the moved directories keeps its exact spelling.
    assert on_disk["inspect_dirs"] == ["/elsewhere//x/"]

    assert sorted(p.name for p in rd.iterdir()
                  if p.name.split(".")[0] in ("repo", "worktrees",
                                              "tree-repos", "clone-gits")) \
        == sorted(f"{n}.{alias}" for n in ("repo", "worktrees", "tree-repos",
                                           "clone-gits"))
    assert _old_prefixes(rd) == []

    trees = rd / f"worktrees.{alias}"
    staging, sub, helper, clone = (trees / n for n in layout4["names"])
    # Each tree is found in its new repository, as leerie finds it.
    assert leerie._run_tree_location(staging)[0] == \
        rd / f"tree-repos.{alias}" / "staging"
    assert leerie._run_tree_location(sub)[0] == \
        rd / f"tree-repos.{alias}" / sub.name
    assert leerie._run_tree_location(helper)[0] == rd / f"repo.{alias}"
    assert leerie._run_tree_location(clone)[0] == \
        rd / f"clone-gits.{alias}" / clone.name

    def tgit(t: Path, *args: str) -> str:
        return run_git_out(ROOT, *leerie._tree_git_args(t), *args, config=_ID)
    # The subtask's commit and its uncommitted edit came through; what its
    # install made for the old path did not.
    assert tgit(sub, "rev-parse", "HEAD") == layout4["tree_sha"]
    assert tgit(sub, "status", "--porcelain") == "M app.py"
    assert (sub / "app.py").read_text() == "x = 1\n# wip\n"
    assert not (sub / "deps").exists()
    # The old stores went; what `main()` makes there afresh is this run's.
    assert not (trees / ".stores" / "stores" / "npm" / "old-pkg").exists()
    for t in (staging, helper, clone):
        assert tgit(t, "rev-parse", "HEAD") == layout4["base"]
        assert tgit(t, "status", "--porcelain") == ""
    # The run repository passes the check the resume's `_ensure_run_repo`
    # makes: it holds the run's `base_sha`, read from where it moved.
    recorded = SimpleNamespace(
        repo_get=lambda key: leerie._repo_field(on_disk, key, alias))
    assert leerie._run_repo_unusable(recorded, rd / f"repo.{alias}") == ""
    # Plain git, from the tree's own `.git`, reads it too.
    assert run_git_out(sub, "rev-parse", "HEAD", config=_ID) == \
        layout4["tree_sha"]
    for r in (rd / f"repo.{alias}", rd / f"tree-repos.{alias}" / sub.name):
        run_git_out(ROOT, "--git-dir", str(r), "fsck",
                    "--connectivity-only", config=_ID)


def test_a_bare_resume_picks_and_carries_forward_a_layout_4_run(
        leerie, layout4, monkeypatch):
    """A layout a resume carries forward is no other leerie's run: a bare
    `resume` picks it like any other."""
    code, seen = _main(leerie, monkeypatch, ["resume"])
    assert (code, seen) == (None, {"run_id": RID})
    assert json.loads((layout4["rd"] / "state.json").read_text())[
        "run_layout"] == 5


def test_phase_carries_a_layout_4_run_forward_before_its_workers(
        leerie, layout4, monkeypatch):
    rd, alias = layout4["rd"], os.environ["LEERIE_REPO_ALIAS"]
    seen_by_judge: list = []

    async def judge(*a, **k):
        seen_by_judge.append(
            (json.loads((rd / "state.json").read_text())["run_layout"],
             (rd / f"worktrees.{alias}").is_dir(),
             (rd / "worktrees").exists()))
    monkeypatch.setattr(leerie, "phase_judge", judge)
    code, _seen = _main(leerie, monkeypatch,
                        ["--phase", "judge", "--run-id", RID])
    assert code in (None, 0)
    assert seen_by_judge == [(5, True, False)]


def test_the_step_is_idempotent_after_an_interruption(leerie, layout4):
    """A step cut short leaves `run_layout` at 4; running it again (part of
    the directories already renamed, the records already re-pointed)
    finishes it with the same result."""
    rd, alias = layout4["rd"], os.environ["LEERIE_REPO_ALIAS"]
    os.rename(rd / "tree-repos", rd / f"tree-repos.{alias}")
    st = leerie.State(rd.parent.parent, RID, repo_root=Path.cwd())
    assert st.load()
    for _ in range(2):
        leerie._run_layout_4_to_5(st)
    sub = rd / f"worktrees.{alias}" / layout4["names"][1]
    assert _old_prefixes(rd) == []
    assert run_git_out(ROOT, *leerie._tree_git_args(sub), "rev-parse",
                       "HEAD", config=_ID) == \
        layout4["tree_sha"]
    assert st.data["repos"][alias]["pr_base_branch"] == "release"
    assert st.data["run_layout"] == 4, "the step itself records no layout"


def test_a_relative_record_stays_relative(leerie, tmp_path):
    old, new = tmp_path / "worktrees", tmp_path / "worktrees.app"
    moves = {old: new, tmp_path / "tree-repos": tmp_path / "tree-repos.app"}
    text = "gitdir: ../../tree-repos/staging/worktrees/staging\n"
    got = leerie._repoint_path_record(text, "gitdir: ", old / "staging",
                                      new / "staging", moves)
    assert got == "gitdir: ../../tree-repos.app/staging/worktrees/staging\n"
    absolute = f"{old}/s1/.git\n"
    assert leerie._repoint_path_record(absolute, "", tmp_path, tmp_path,
                                       moves) == f"{new}/s1/.git\n"
    # A path outside every moved directory is left alone.
    assert leerie._repoint_path_record("/elsewhere/x\n", "", tmp_path,
                                       tmp_path, moves) == "/elsewhere/x\n"


def test_every_layout_since_the_oldest_migratable_has_its_step(leerie):
    """A layout bump without its step would strand every run in flight at
    the upgrade (#619)."""
    assert sorted(leerie._RUN_LAYOUT_STEPS) == list(
        range(leerie.OLDEST_MIGRATABLE_LAYOUT, leerie.RUN_LAYOUT_VERSION))
    assert leerie._run_layout_migratable(4)
    for layout in (None, 1, 3, leerie.RUN_LAYOUT_VERSION,
                   leerie.RUN_LAYOUT_VERSION + 1, True, "4"):
        assert not leerie._run_layout_migratable(layout), layout


def test_a_step_that_fails_stops_the_verb_and_records_nothing(
        leerie, layout4, capsys):
    """The refusal (#1199): a layout step that cannot finish — here both a
    flat directory and its `.<alias>` sibling exist, so the step cannot tell
    which is the run's — stops `resume` naming the layouts and the cause,
    and `run_layout` stays 4 on disk, so the next `resume` runs the step
    again. Once the cause is gone, that next call carries it to 5."""
    rd, alias = layout4["rd"], os.environ["LEERIE_REPO_ALIAS"]
    stray = rd / f"worktrees.{alias}"
    stray.mkdir()
    st = leerie.State(rd.parent.parent, RID, repo_root=Path.cwd())
    assert st.load()
    with pytest.raises(SystemExit) as ex:
        leerie._migrate_run_layout(st, "resume")
    assert ex.value.code == 1
    err = capsys.readouterr().err
    assert ("could not carry its run directory from run layout 4 to 5 "
            "before `resume`") in err, err
    assert f"both worktrees and worktrees.{alias} exist" in err, err
    assert json.loads((rd / "state.json").read_text())["run_layout"] == 4
    assert (rd / "worktrees").is_dir()
    stray.rmdir()
    leerie._migrate_run_layout(st, "resume")
    assert json.loads((rd / "state.json").read_text())["run_layout"] == \
        leerie.RUN_LAYOUT_VERSION
    assert _old_prefixes(rd) == []
