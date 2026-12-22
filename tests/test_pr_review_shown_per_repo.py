"""At several repositories, what the PR lists of the whole-PR review is
checked per repository (`_record_pr_review_shown_multi`, DESIGN §9 *The
review the PR shows is of the tree that ships*; #1195): each verified
finding's quote against its own repository's file at that repository's run
branch head, and the record names each repository's commit and tree.

Executed on the real path: two real bare run repositories
(`<run-dir>/repo.<alias>`), real `git show`/`rev-parse`, entered through
`_record_pr_review_shown` with no repository bound.
"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import init_git_repo, run_git_at, run_git_out

FILES = {"api": ("src/handler.py", "def handle(req):\n    return req.body\n"),
         "web": ("src/view.ts", "export const view = () => render(page)\n")}


def _run_repos(leerie, tmp_path: Path, st) -> dict[str, tuple[str, str]]:
    """Each alias's bare run repository holding the run branch: {alias:
    (commit, tree)}."""
    out = {}
    for alias, (rel, text) in FILES.items():
        work = init_git_repo(tmp_path / f"work-{alias}")
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
        run_git_out(work, "add", "-A")
        run_git_out(work, "commit", "-qm", alias)
        bare = leerie._run_repo_path(st.run_dir, alias)
        run_git_out(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
        sha = run_git_out(work, "rev-parse", "HEAD")
        run_git_at(bare, "branch", leerie._compute_run_branch(st.run_id), sha)
        out[alias] = (sha, run_git_out(work, "rev-parse", "HEAD^{tree}"))
    return out


def _finding(repo: str | None, path: str, quote: str) -> dict:
    return {"repo": repo, "path": path, "quote": quote, "line_start": 1,
            "line_end": 2, "verified": True, "title": f"{repo}:{quote}"}


def test_each_finding_is_checked_in_its_own_repository(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api,web")
    st = leerie.State(tmp_path / "state", "r1195", repo_root=tmp_path)
    heads = _run_repos(leerie, tmp_path, st)
    own_api = _finding("api", "src/handler.py", "return req.body")
    own_web = _finding("web", "./src/view.ts", "render(page)")
    st.data["pr_review"] = {
        "head": {a: c for a, (c, _t) in heads.items()},
        "findings": [
            own_api, own_web,
            # Its quote is in the other repository's file only.
            _finding("web", "src/handler.py", "return req.body"),
            # A repository the run does not have.
            _finding("docs", "README.md", "anything"),
            # Not verified: never listed.
            {**own_api, "verified": False}]}
    leerie._record_pr_review_shown(st)
    rec = st.data["pr_review_shown"]
    assert rec["source"] == "pr_review"
    assert rec["commits"] == {a: c for a, (c, _t) in heads.items()}
    assert rec["tree"] == {a: t for a, (_c, t) in heads.items()}
    assert rec["commit"] == ", ".join(f"{a} {c[:12]}"
                                      for a, (c, _t) in heads.items())
    # The review was of the trees that ship: the reader compares it with
    # `tree` (`_pr_advisory`).
    assert rec["reviewed_tree"] == rec["tree"]
    assert [(f["repo"], f["path"], f["line_ok"]) for f in rec["findings"]] \
        == [("api", "src/handler.py", True), ("web", "./src/view.ts", True)]
    assert rec["n_quote_gone"] == 2


def test_a_review_of_an_earlier_head_names_the_trees_that_ship(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api,web")
    st = leerie.State(tmp_path / "state", "r1195", repo_root=tmp_path)
    heads = _run_repos(leerie, tmp_path, st)
    st.data["pr_review"] = {"head": {"api": heads["api"][0], "web": ""},
                            "findings": []}
    leerie._record_pr_review_shown(st)
    rec = st.data["pr_review_shown"]
    # Not the trees that ship: never equal to `tree`.
    assert rec["reviewed_tree"] == ""
    assert rec["tree"] == {a: t for a, (_c, t) in heads.items()}
    assert rec["findings"] == [] and rec["n_quote_gone"] == 0


def test_an_earlier_reviews_finding_is_listed_in_its_own_repository(
        leerie, tmp_path, monkeypatch):
    """#1441 at several repositories: the review of the trees that ship is
    silent on `api`'s finding the first review raised, on lines unchanged
    at `api`'s run branch head. It is still listed, checked in its own
    repository and naming the commit its review read; `web`'s finding, whose
    quote is not in its file, is not."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api,web")
    st = leerie.State(tmp_path / "state", "r1441", repo_root=tmp_path)
    heads = _run_repos(leerie, tmp_path, st)
    epoch = {a: c for a, (c, _t) in heads.items()}
    own_api = _finding("api", "src/handler.py", "return req.body")
    st.data["pr_review"] = {
        "head": epoch, "at": "2026-01-01T00:00:00+00:00",
        "findings": [own_api, _finding("web", "src/view.ts", "absent()")]}
    st.data["pr_review_shipped"] = {
        "head": epoch, "at": "2026-01-02T00:00:00+00:00", "findings": []}
    leerie._record_pr_review_shown(st)
    rec = st.data["pr_review_shown"]
    assert rec["source"] == "pr_review_shipped"
    assert [(f["repo"], f["path"], f["reviewed"]) for f in rec["findings"]] \
        == [("api", "src/handler.py", heads["api"][0])]
