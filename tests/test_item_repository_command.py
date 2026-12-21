"""The command an item needs is the repository's, however the item names it
(DESIGN §8 *Code settles what code can*, *The command an item needs is the
repository's, however the item names it*, *An item code settled unmet is no
finding to set aside*; #1177, subsuming #677's verbatim-only rule and
#1116's gating-check link), and an item that needs a run the delivery judge
is not granted is asked of it once (*Every item is judged before its vote
counts*; #1116).

Measured on 0.113.303: "project-wide coverage is at least 90%" quoted no
command and no gating merge check ran coverage, so no item command was taken;
every worker, denied the whole-suite run, answered from the configured
thresholds, the judges answered "unverified", and the run asked the operator
whether the code still had the defect.

The real path is driven: `_delivery_judge_unmet` → `_ratchet_verifiability`
→ `_item_passing_commands` → `_passing_command_verdict` → `_ci_run`, over a
real git repository. Only the workers (`claude_p`), the measurement-pool
tree (`_ci_worktree` → the repository at HEAD; `_ci_prepare` → nothing to
install) and, where a test says so, the CI environment lookup and the test
database prefix are stubbed; `_run_contained` runs the argv for real, so
exit codes are real.
"""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.stub_helpers import (_delivery_tree, _judge_verdict,
                                _prompt_checklists)
from tests.test_requirement_coverage import EFFORTS, MODELS, _repo, _state


pytestmark = pytest.mark.real_item_command_typing

COVERAGE = "Project-wide coverage is at least 90%."
COV_CMD = "sh scripts/cov.sh"
NEEDS_RUN = "the shell syntax check and the shell linter are clean"
OTHER = "req other"
LINT = {"kind": "lint", "selected": True, "gate": "plain",
        "argv": ["make", "lint"]}


def _commit(repo, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "c")
    return _git(repo, "rev-parse", "HEAD")


def _unread(i: int) -> dict:
    """The live shape: met false, every part typed `not_inspected`."""
    return {"item_index": i, "met": False, "evidence": "Not inspected.",
            "parts": [{"requirement": "x", "kind": "static",
                       "status": "not_inspected", "checklist_index": 0,
                       "cites": []}]}


def _setup(leerie, tmp_path, monkeypatch, *, kinds, rc=0, data=None):
    """`kinds`: item_index -> the verifiability classifier's entry, or a
    callable returning that mapping per call."""
    repo, base = _repo(tmp_path)
    _delivery_tree(repo)
    head = _commit(repo, {
        "scripts/cov.sh": ('[ "$COV_MIN" = 90 ] || exit 9\n'
                           '[ -n "$RUN_TEST_DB" ] || exit 8\n'
                           'exit "$(cat cov-rc)"\n'),
        "cov-rc": f"{rc}\n",
        "docs/TESTING.md": f"Coverage, thresholds enforced:\n\n    {COV_CMD}\n"})
    items = [{"item": COVERAGE, "span": "S1", "verifiability": "tree"},
             {"item": NEEDS_RUN, "span": "S1", "verifiability": "tree"},
             {"item": OTHER, "span": "S1", "verifiability": "tree"}]
    st = _state(leerie, tmp_path, repo_state_before_planning={"head": base},
                requirement_coverage={"spans": [{"id": "S1",
                                                 "parent": None}]},
                required_items=items, **(data or {}))
    # The commit read is in the run's own repository, as staging's are: the
    # command is looked for there (`_quote_in_tree`).
    run_repo = leerie._run_repo_path(st.run_dir)
    subprocess.run(["git", "init", "-q", "--bare", str(run_repo)],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(run_repo), "fetch", "-q", str(repo),
                    f"+{head}:refs/leerie/test-head"], check=True,
                   capture_output=True)
    calls: dict[str, list] = {"judge": [], "classifier": [], "runs": []}

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        if kw["schema_key"] == "verifiability_classifier":
            calls["classifier"].append(kw["cwd"])
            got = kinds() if callable(kinds) else kinds
            return {"items": [{"item_index": i, "reason": "r", **v}
                              for i, v in got.items()]}
        calls["judge"].append(kw["user_prompt"])
        # The judge has no tool that runs a command: it cannot inspect an
        # item that needs one, and calls the ordinary item met.
        return {"verdicts": [
            _unread(i) if i in (0, 1) else _judge_verdict(i, True)
            for i in _prompt_checklists(kw["user_prompt"])]}

    async def real_contained(argv, **kw):
        calls["runs"].append({"argv": list(argv), "cwd": kw["cwd"],
                              "env": kw.get("env")})
        p = subprocess.run(argv, cwd=kw["cwd"], capture_output=True,
                           text=True, env=kw.get("env"))
        out = (p.stdout or "") + (p.stderr or "")
        kw["log_path"].parent.mkdir(parents=True, exist_ok=True)
        kw["log_path"].write_text(out)
        return {"rc": p.returncode, "timed_out": False, "tail": out}

    async def wt(st_, name, sha):
        assert name == "item-commands" and sha == _git(repo, "rev-parse",
                                                       "HEAD")
        return {"path": repo}

    async def prepare(*a, **k):
        return None

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_run_contained", real_contained)
    monkeypatch.setattr(leerie, "_ci_worktree", wt)
    monkeypatch.setattr(leerie, "_release_measurement_tree", lambda e: None)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    # The environment the repository's CI declares for the command, and the
    # run's test database (a Prisma/PostgreSQL repository's, elsewhere none):
    # each reaches the run only through the rule under test.
    monkeypatch.setattr(
        leerie, "_ci_argv_env",
        lambda st_, argv, blt: ({"COV_MIN": "90"}
                                if argv == COV_CMD.split() else {}))
    monkeypatch.setattr(leerie, "_test_db_argv",
                        lambda st_, tree, key, **k: ["env", "RUN_TEST_DB=1"])
    return st, repo, head, calls


def _read(leerie, st, repo):
    routing: dict = {}
    details: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "task", st.data["required_items"], repo, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, phase_label="final",
        routing=routing, item_details=details))
    return {u["item_index"]: u for u in unmet}, routing, details


def _asked(prompts: list[str]) -> set[int]:
    return {i for p in prompts for i in _prompt_checklists(p)}


TYPED = {0: {"verifiability": "execution",
             "commands": [{"command": COV_CMD}]},
         1: {"verifiability": "execution"},
         2: {"verifiability": "in_tree"}}


@pytest.mark.parametrize("rc", [0, 3])
def test_a_command_a_file_of_the_commit_holds_settles_the_item(
        leerie, tmp_path, monkeypatch, rc):
    """#1177: the item names no command; the repository's own command,
    found in a file of the commit, decides it by its exit code — never the
    judge, never the operator."""
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=TYPED, rc=rc)
    unmet, routing, details = _read(leerie, st, repo)
    assert st.data["required_items"][0]["passing_command"] == [
        {"command": COV_CMD, "dir": ""}]
    assert routing["commands"] == [{"item_index": 0, "met": rc == 0,
                                    "runs": [{"command": COV_CMD, "rc": rc,
                                              "source": "run"}]}]
    assert 0 not in _asked(calls["judge"]) and 0 not in details
    # Run once, in the classifier's tree, in its CI environment and with
    # the run's test database.
    [run] = calls["runs"]
    assert run["argv"][:2] == ["env", "RUN_TEST_DB=1"]
    assert run["env"]["COV_MIN"] == "90"
    assert calls["classifier"] == [str(repo)]
    if rc == 0:
        assert 0 not in unmet
    else:
        assert unmet[0]["settled_by"] == "passing_command"
        assert unmet[0]["evidence"] == f"`{COV_CMD}` exits 3 on {head[:12]}"
        # A code-settled unmet item is no finding to set aside: no round
        # can turn it into a question for the operator.
        shown = leerie._set_aside_findings(st, [unmet[0]], None,
                                           lambda p: None)
        assert "unmet-0" not in shown
        text = leerie._format_unmet_required_items_section([unmet[0]])
        assert "finding_id unmet-0" not in text
        assert ("(settled by `passing_command` in code, which decides it "
                "again on your commit: no finding to set aside)") in text


def test_a_command_neither_the_item_nor_the_commit_holds_is_no_verdict(
        leerie, tmp_path, monkeypatch):
    kinds = {**TYPED, 0: {"verifiability": "execution",
                          "commands": [{"command": "sh scripts/made-up.sh"}]}}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds)
    _unmet, routing, _d = _read(leerie, st, repo)
    assert calls["runs"] == []
    assert "commands" not in routing
    assert 0 in _asked(calls["judge"])
    assert st.data["passing_command_runs"][head]["sh scripts/made-up.sh"] == {
        "met": None, "why": "neither the item's words nor a file of the "
        "commit hold the command"}


def test_a_merge_check_item_is_that_checks_measurement_in_its_directory(
        leerie, tmp_path, monkeypatch):
    """#1116: the item quotes no command; the check whose argv and directory
    the typed command is settles it from its own record on the commit."""
    def data(repo, head):
        # The record of the commit's tree (DESIGN §8 *One record per check
        # and tree*).
        return {"ci_parity": {
            "checks": [{**LINT, "id": "lint-root", "cwd": "."},
                       {**LINT, "id": "lint-worker", "cwd": "worker"}],
            "measured": {_git(repo, "rev-parse", f"{head}^{{tree}}"): {
                "label": "the final pass", "results": {
                "lint-root": {"rc": 0, "passed": True, "timed_out": False},
                "lint-worker": {"rc": 2, "passed": False,
                                "timed_out": False}}}}}}
    kinds = {**TYPED, 0: {"verifiability": "execution", "commands": [
        {"command": "make lint", "command_dir": "worker"}]}}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds)
    st.data.update(data(repo, head))
    unmet, routing, _d = _read(leerie, st, repo)
    assert routing["commands"] == [{"item_index": 0, "met": False, "runs": [
        {"command": "make lint", "rc": 2, "source": "ci_parity"}]}]
    assert calls["runs"] == []
    assert unmet[0]["evidence"] == f"`make lint` exits 2 on {head[:12]}"
    assert st.data["required_items"][0]["passing_command"] == [
        {"command": "make lint", "dir": "worker"}]
    assert list(st.data["passing_command_runs"][head]) == [
        "make lint @ worker"]


def test_the_command_is_typed_again_when_the_commit_read_changes(
        leerie, tmp_path, monkeypatch):
    answers = [TYPED, {**TYPED, 0: {"verifiability": "execution"}}]
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=lambda: answers[
                                       min(len(calls["classifier"]) - 1, 1)])
    _read(leerie, st, repo)
    _read(leerie, st, repo)
    # One commit, one typing.
    assert len(calls["classifier"]) == 1
    assert st.data["delivery_ratchet"]["verifiability_sha"] == head
    new = _commit(repo, {"cov-rc": "0\n", "extra.txt": "x\n"})
    _u, routing, _d = _read(leerie, st, repo)
    assert len(calls["classifier"]) == 2
    assert st.data["delivery_ratchet"]["verifiability_sha"] == new
    # The second typing gave no command: the item has none, and is judged.
    assert "passing_command" not in st.data["required_items"][0]
    assert "commands" not in routing


def test_an_execution_item_the_judge_could_not_read_is_asked_once(
        leerie, tmp_path, monkeypatch):
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=TYPED)
    _u, routing, details = _read(leerie, st, repo)
    assert routing["not_inspected"] == [1]
    assert st.data["judge_unreadable"] == {"1": {"sha": head}}
    asked_first = len(calls["judge"])
    assert 1 in _asked(calls["judge"])

    unmet, routing, details = _read(leerie, st, repo)
    # Not asked again: the judge has the same tools on every read.
    assert 1 not in _asked(calls["judge"][asked_first:])
    # Still unknown and listed for a human, with the reason.
    assert 1 not in unmet
    assert routing["not_inspected"] == [1]
    assert details[1]["not_inspected"] is True
    assert details[1]["unreadable_since"] == head[:12]
    assert leerie._judged_unknown_reason(details[1]) == (
        "it needs a run the delivery judge is not granted, which the judge "
        f"could not inspect on {head[:12]}")
    gap = [g for g in st.data.get("needs_human_verification") or []
           if g.get("source") == leerie.JUDGE_UNINSPECTED_GAP_SOURCE]
    assert [g["item_index"] for g in gap] == [1]
    assert f"could not inspect it on {head[:12]}" in gap[0]["detail"]
    # The verifiability classifier ran once for the commit.
    assert len(calls["classifier"]) == 1


def test_an_in_tree_item_the_judge_could_not_read_is_asked_again(
        leerie, tmp_path, monkeypatch):
    kinds = {i: {"verifiability": "in_tree"} for i in range(3)}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds)
    _read(leerie, st, repo)
    assert "judge_unreadable" not in st.data
    first = len(calls["judge"])
    _u, routing, _d = _read(leerie, st, repo)
    assert 1 in _asked(calls["judge"][first:])
    assert routing["not_inspected"] == [0, 1]
