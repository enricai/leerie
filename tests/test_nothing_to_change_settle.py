"""A no-op a sibling already delivered is settled on evidence (DESIGN §8
*A no-op a sibling already delivered is settled on evidence*, §13 routing
table).

The defect, reproduced from a live two-wave run: wave 1's `bugfix-001`
landed the slugify fix, and its conformer also wrote the regression test.
Wave 2's `bugfix-002`, planned to add that test, reported
`nothing_to_change`. It was re-driven twice, reported the same thing each
time, and the run ended `unconverged` with its whole deliverable on the
branch. These tests build that repo shape for real: the sibling's
`leerie: integrate bugfix-001` merge on the run branch, with the wave-2
worktree cut from it. They drive the real `_settle_subtask` with only the
implementer, the verify execution and the probe's `claude_p` stubbed. The
claim settles `complete` on execution and the probe; the sibling merge is
now provenance (`satisfied_by_sibling`), and the e33 shape is re-driven on
the probe's gap (DESIGN §8 *A no-op the base already carries*).
"""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest
from tests.conftest import run_git_out  # noqa: E402

RUN_ID = "synth-002-abcdef"
SID = "bugfix-002"
SIBLING = "bugfix-001"
TEST_FILE = "tests/test_textutil.py"


_git = run_git_out


def _commit_on_branch(repo, branch, base, files: dict[str, str], msg):
    _git(repo, "checkout", "-q", "-b", branch, base)
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def synth(leerie, tmp_path):
    """The synth run's repo after wave 1: `bugfix-001`'s fix and its
    conformer's regression test merged into the run branch as `leerie:
    integrate bugfix-001`; `bugfix-002`'s worktree cut from that tip."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "textutil.py").write_text(
        'def slugify(t):\n    return t.lower().replace(" ", "-")\n')
    (repo / TEST_FILE).write_text("def test_slugify_basic():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    run_branch = f"leerie/runs/{RUN_ID}"
    _git(repo, "checkout", "-q", "-b", run_branch)
    sib_branch = f"leerie/subtasks/{RUN_ID}/{SIBLING}"
    _commit_on_branch(repo, sib_branch, run_branch, {
        "src/textutil.py": 'def slugify(t):\n    return "-".join('
                           "t.lower().split())\n"}, "fix slugify")
    (repo / TEST_FILE).write_text(
        "def test_slugify_basic():\n    pass\n\n"
        "def test_slugify_collapses_and_strips_whitespace():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "conformer: test slugify whitespace")
    _git(repo, "checkout", "-q", run_branch)
    _git(repo, "merge", "--no-ff", "-q", "-m", f"leerie: integrate {SIBLING}",
         sib_branch)
    merge = _git(repo, "rev-parse", "HEAD")

    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / RUN_ID
    for d in ("subtasks", "criteria", "logs", "worktrees"):
        (run_dir / d).mkdir(parents=True)
    worktree = leerie._subtask_worktree_path(run_dir, SID)
    _git(repo, "worktree", "add", "-q", "-b",
         f"leerie/subtasks/{RUN_ID}/{SID}", str(worktree), run_branch)
    st = leerie.State(leerie_root, RUN_ID)
    st.data = {"task": "x", "answers": {"source_of_truth": "codebase"}}
    st.repo_set("base_sha", _git(repo, "rev-parse", "main"))
    st.save()
    caps = dict(leerie.DEFAULT_CAPS)
    caps["failed_retries"] = 0
    return {"leerie": leerie, "repo": repo, "run_dir": run_dir, "st": st,
            "worktree": worktree, "caps": caps, "merge": merge,
            "models": {w: "sonnet" for w in leerie.WORKER_TYPES},
            "efforts": {w: None for w in leerie.WORKER_TYPES}}


def _spec(env, **fields):
    sub = {"id": SID, "title": "Add slugify regression test",
           "success_criteria_seed": "a regression test asserts "
                                    "slugify('  Hello   World ') == "
                                    "'hello-world' and passes",
           "files_likely_touched": [TEST_FILE],
           "verify": [{"criterion": "regression test passes",
                       "argv": ["python3", "-m", "pytest", TEST_FILE]}],
           "verification_only": False}
    sub.update(fields)
    (env["run_dir"] / "subtasks" / f"{SID}.json").write_text(json.dumps(sub))


def _implementer(env, monkeypatch, result):
    calls = []

    async def _stub(sid, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        calls.append(note)
        return {"subtask_id": sid, **result}
    monkeypatch.setattr(env["leerie"], "_run_implementer", _stub)
    return calls


NOTHING = {"status": "blocked", "blocker_kind": "nothing_to_change",
           "blocker": "the regression test is already there",
           "summary": "nothing to change"}
COMPLETE_NO_COMMITS = {"status": "complete", "summary": "already done",
                       "criteria_results": [],
                       "production_evidence": {"exercised": True,
                                               "how": "n/a",
                                               "observed": "n/a"}}


def _execution(env, monkeypatch, verdict):
    ran = []

    async def _ex(subtask, worktree, st, caps, *, sid):
        ran.append(str(worktree))
        return {"verdict": verdict, "why": f"exec {verdict}", "dirty": [],
                "commands": [{"argv": ["python3", "-m", "pytest", TEST_FILE],
                              "tail": "1 failed", "rc": 0
                              if verdict == "pass" else 1}]}
    monkeypatch.setattr(env["leerie"], "_settle_by_execution", _ex)
    return ran


def _probe(env, monkeypatch, satisfied, checked=(TEST_FILE,)):
    seen = []

    async def _cp(*, user_prompt, sid, cwd=None, **kw):
        seen.append({"prompt": user_prompt, "sid": sid, "cwd": cwd,
                     "tools": kw.get("allowed_tools"),
                     "schema": kw.get("schema_key")})
        return {"satisfied": satisfied,
                "evidence": "tests/test_textutil.py has "
                            "test_slugify_collapses_and_strips_whitespace",
                "checked": list(checked)}
    monkeypatch.setattr(env["leerie"], "claude_p", _cp)
    return seen


def _settle(env):
    c = env["leerie"]
    return asyncio.run(c._settle_subtask(
        SID, env["run_dir"], env["caps"], env["st"], env["models"],
        env["efforts"]))


@pytest.mark.parametrize("claim", [NOTHING, COMPLETE_NO_COMMITS],
                         ids=["nothing_to_change", "complete_no_commits"])
def test_sibling_delivered_noop_settles_complete_in_one_pass(
        synth, monkeypatch, claim):
    env = synth
    _spec(env)
    calls = _implementer(env, monkeypatch, claim)
    ran = _execution(env, monkeypatch, "pass")
    seen = _probe(env, monkeypatch, True)

    res = _settle(env)

    assert res["status"] == "complete"
    assert len(calls) == 1, "settled on the first claim, no re-drive"
    assert ran == [str(env["worktree"])], "verify ran on the subtask's HEAD"
    assert len(seen) == 1 and seen[0]["cwd"] == str(env["worktree"])
    assert seen[0]["schema"] == "satisfied_probe"
    assert seen[0]["tools"] == env["leerie"].TREE_READER_TOOLS
    # The probe judges the subtask's own criteria, not only the seed.
    payload = json.loads(seen[0]["prompt"].split("SUBTASK:\n", 1)[1]
                         .split("\n\nReturn only", 1)[0])
    assert payload["criteria"] == [{"id": "criterion-1",
                                    "criterion": "regression test passes"}]
    st = env["st"].data
    assert st["subtask_status"][SID] == "complete"
    drop = st["dropped_subtasks"][SID]
    assert drop["reason"] == "satisfied_by_sibling"
    assert drop["satisfied_by"] == [{"sid": SIBLING, "commit": env["merge"],
                                     "files": [TEST_FILE]}]
    assert drop["executed"] == [f"python3 -m pytest {TEST_FILE}"]
    assert "conformance" in st and SID in st["conformance"]
    assert SID not in (st.get("blocked") or {})


def test_without_verify_argvs_the_probe_decides_with_the_precondition(
        synth, monkeypatch):
    env = synth
    _spec(env, verify=[{"criterion": "regression test exists", "argv": []}])
    _implementer(env, monkeypatch, NOTHING)
    ran = _execution(env, monkeypatch, "pass")
    seen = _probe(env, monkeypatch, True)

    res = _settle(env)

    assert res["status"] == "complete"
    assert ran == [], "nothing to execute"
    assert len(seen) == 1
    drop = env["st"].data["dropped_subtasks"][SID]
    assert drop["reason"] == "satisfied_by_sibling" and "executed" not in drop


def test_e33_shape_nothing_landed_is_decided_by_execution_and_the_probe(
        leerie, tmp_path, monkeypatch):
    """Wave 1, nothing integrated yet. The sibling check no longer refuses
    the claim outright (DESIGN §8 *A no-op the base already carries*): the
    verify commands run and the probe judges; a probe that finds the case
    missing keeps it re-driven, never complete."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "tests").mkdir()
    (repo / TEST_FILE).write_text("def test_slugify_basic():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", f"leerie/runs/{RUN_ID}")
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / RUN_ID
    for d in ("subtasks", "criteria", "logs", "worktrees"):
        (run_dir / d).mkdir(parents=True)
    wt = leerie._subtask_worktree_path(run_dir, SID)
    _git(repo, "worktree", "add", "-q", "-b",
         f"leerie/subtasks/{RUN_ID}/{SID}", str(wt), f"leerie/runs/{RUN_ID}")
    st = leerie.State(leerie_root, RUN_ID)
    st.data = {"task": "x"}
    st.repo_set("base_sha", _git(repo, "rev-parse", "main"))
    st.save()
    env = {"leerie": leerie, "run_dir": run_dir, "st": st, "worktree": wt,
           "caps": {**leerie.DEFAULT_CAPS, "failed_retries": 0},
           "models": {w: "sonnet" for w in leerie.WORKER_TYPES},
           "efforts": {w: None for w in leerie.WORKER_TYPES}}
    _spec(env)
    _implementer(env, monkeypatch, NOTHING)
    ran = _execution(env, monkeypatch, "pass")
    seen = _probe(env, monkeypatch, False)

    res = _settle(env)

    assert res["status"] == "blocked"
    assert ran == [str(wt)] and len(seen) == 1
    assert "satisfied-probe found the criteria not met" in res["blocker"]
    assert st.data["subtask_status"][SID] == "blocked"
    assert SID not in (st.data.get("dropped_subtasks") or {})


def _settled_reason(env, monkeypatch, *, checked=(TEST_FILE,), **spec):
    _spec(env, **spec)
    _implementer(env, monkeypatch, NOTHING)
    _execution(env, monkeypatch, "pass")
    _probe(env, monkeypatch, True, checked=checked)
    assert _settle(env)["status"] == "complete"
    return env["st"].data["dropped_subtasks"][SID]


@pytest.mark.parametrize("planned", [["docs/usage.md"], []],
                         ids=["off_the_planned_list", "nothing_planned"])
def test_a_sibling_that_wrote_what_the_probe_read_is_the_provenance(
        synth, monkeypatch, planned):
    """enricai/leerie#1414: the sibling added the case in a file off the
    no-op's planned list (or the subtask planned none), and the probe found
    it there. The base never had it, so the record names the sibling and
    `## Already on the base` does not list it (DESIGN §8 *Whether the base
    had it is read from the base*)."""
    env = synth
    drop = _settled_reason(env, monkeypatch, files_likely_touched=planned)
    assert drop["reason"] == "satisfied_by_sibling"
    assert drop["satisfied_by"] == [{"sid": SIBLING, "commit": env["merge"],
                                     "files": [TEST_FILE]}]
    leerie = env["leerie"]
    assert leerie._pr_already_on_base(env["st"].data) == []
    assert not any(SID in line for line in
                   leerie._pr_already_on_base_lines(env["st"].data))


def test_the_implementers_cited_file_is_read_too(synth, monkeypatch):
    """The probe names only a file no sibling touched, but the implementer's
    claim cites the sibling's file: the settle rests on both."""
    env = synth
    claim = {**NOTHING, "criteria_results": [{
        "criterion": "regression test", "met": True, "evidence": "there",
        "locations": [{"path": TEST_FILE, "start_line": 4}]}]}
    _spec(env, files_likely_touched=["docs/usage.md"])
    _implementer(env, monkeypatch, claim)
    _execution(env, monkeypatch, "pass")
    _probe(env, monkeypatch, True, checked=["docs/usage.md"])
    assert _settle(env)["status"] == "complete"
    drop = env["st"].data["dropped_subtasks"][SID]
    assert drop["reason"] == "satisfied_by_sibling"
    assert [d["sid"] for d in drop["satisfied_by"]] == [SIBLING]


def test_files_no_commit_changed_since_the_base_are_the_base(
        synth, monkeypatch):
    """A sibling landed, but on nothing the settle read: the probe's read of
    its files is a read of the base."""
    env = synth
    drop = _settled_reason(env, monkeypatch,
                           files_likely_touched=["docs/usage.md"],
                           checked=["docs/usage.md"])
    assert drop["reason"] == "satisfied_on_base"
    assert "satisfied_by" not in drop
    assert [e["id"] for e in env["leerie"]._pr_already_on_base(
        env["st"].data)] == [SID]


def test_an_integration_merge_the_base_already_had_is_not_a_sibling(
        synth, monkeypatch):
    """A `leerie: integrate` merge reachable from the run's base is the
    base's history, not this run's sibling: provenance is read since the
    base only."""
    env = synth
    env["st"].repo_set("base_sha", env["merge"])
    env["st"].save()
    drop = _settled_reason(env, monkeypatch)
    assert drop["reason"] == "satisfied_on_base"
    assert "satisfied_by" not in drop


def test_failed_execution_redrives_and_skips_the_probe(synth, monkeypatch):
    env = synth
    _spec(env)
    _implementer(env, monkeypatch, NOTHING)
    _execution(env, monkeypatch, "fail")
    seen = _probe(env, monkeypatch, True)

    res = _settle(env)

    assert res["status"] == "blocked"
    assert seen == []
    assert "settle by execution: exec fail" in res["blocker"]
    assert "untrusted data" in res["blocker"]
    assert SID not in (env["st"].data.get("dropped_subtasks") or {})


def test_probe_not_satisfied_redrives(synth, monkeypatch):
    """Execution passing is not enough: a test file's existing tests pass
    whether or not the new case was written (bench E4/d4 `e33`)."""
    env = synth
    _spec(env)
    _implementer(env, monkeypatch, COMPLETE_NO_COMMITS)
    _execution(env, monkeypatch, "pass")
    _probe(env, monkeypatch, False)

    res = _settle(env)

    assert res["status"] == "blocked"
    assert "satisfied-probe found the criteria not met" in res["blocker"]
    assert env["st"].data["subtask_status"][SID] == "blocked"


def test_execution_killed_at_the_ceiling_settles_unconverged(
        synth, monkeypatch):
    env = synth
    _spec(env)
    _implementer(env, monkeypatch, NOTHING)
    _execution(env, monkeypatch, "environment_limit")
    seen = _probe(env, monkeypatch, True)

    res = _settle(env)

    assert res["status"] == "unconverged"
    assert seen == []
    assert env["st"].data["unconverged_subtasks"][SID]["kind"] == \
        "environment_limit"


def test_sibling_deliveries_reads_only_integration_merges(synth):
    env = synth
    c = env["leerie"]
    wt = str(env["worktree"])
    base = env["st"].repo_get("base_sha")

    def ask(paths, sid=SID, since=base):
        return asyncio.run(c._sibling_deliveries(wt, sid, paths, since))
    assert ask([TEST_FILE]) == [{"sid": SIBLING, "commit": env["merge"],
                                 "files": [TEST_FILE]}]
    # Its own integration is never a sibling's delivery; the merge still
    # changed the file since the base, so the base is not what was read.
    assert ask([TEST_FILE], sid=SIBLING) == []
    # A directory covers the files under it; `./` is a no-op.
    for d in ("tests", "tests/", "./tests/"):
        assert [x["files"] for x in ask([d])] == [[TEST_FILE]], d
    # Beside a file no commit changed, a prefix that is not a directory, a
    # symbol, a `path:line`, an absolute path or a `..` path names no file
    # the merge changed.
    for p in ("tests_old", "test_slugify_basic", f"{TEST_FILE}:3",
              f"/{TEST_FILE}", f"tests/../{TEST_FILE}"):
        assert ask(["docs/usage.md", p]) is None, p
    # No usable file named: the whole tree, which a sibling changed.
    for none in ([], [f"/{TEST_FILE}"]):
        assert [x["sid"] for x in ask(none)] == [SIBLING], none
    # Nothing since the base changed anything.
    assert ask([], since=env["merge"]) is None


def test_sibling_deliveries_reads_a_bracketed_path_literally(
        leerie, tmp_path):
    """Path characters git would read as a glob (`[`, `]`) are a file's own
    name: a pathspec is read literally."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    weird = "app/[locale]/page.test.ts"
    (repo / "app" / "[locale]").mkdir(parents=True)
    (repo / weird).write_text("a\n")
    (repo / "app" / "l").mkdir()
    (repo / "app" / "l" / "page.test.ts").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    base = _git(repo, "rev-parse", "HEAD")
    _commit_on_branch(repo, "sib", "main", {"app/l/page.test.ts": "b\n"},
                      "sib")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m",
         f"leerie: integrate {SIBLING}", "sib")
    # As a glob `[locale]` matches `l`; read literally it is its own file.
    assert asyncio.run(leerie._sibling_deliveries(
        str(repo), SID, [weird], base)) is None
    _commit_on_branch(repo, "sib2", "main", {weird: "b\n"}, "sib2")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-q", "-m", "leerie: integrate test-009",
         "sib2")
    got = asyncio.run(leerie._sibling_deliveries(str(repo), SID, [weird],
                                                 base))
    assert got == [{"sid": "test-009",
                    "commit": _git(repo, "rev-parse", "HEAD"),
                    "files": [weird]}]
