"""Every arm of the no-op settle and of the blocker router that reaches it
(DESIGN §5; §13 *A blocked implementer says why, as a type*; §8 *A no-op
the base already carries*; #1196).

`_settle_nothing_to_change` settles a "nothing to change" claim only on the
orchestrator's own evidence. Its first refusal — a subtask branch carrying
commits is never a no-op — survived `if False:` across every settle test,
and its other refusals were reached only incidentally. `_route_blocker_kind`'s
`nothing_to_change` → settle route and its `cannot_reproduce` arms had no
test of the routed outcome; `_branch_has_commits_ahead` /
`check_branch_has_commits` had none for a missing tree, a directory that is
not a repository or a parent branch that does not exist.

Real git (the `env` fixture of tests/test_oom_naming.py: a run branch and a
subtask worktree on it). Stubbed: the verify execution (`_settle_by_execution`)
and the satisfied-probe (`_probe_criteria_satisfied_on_head`), each recording
that it ran, so a refusal that must stop before them is shown to.
"""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from tests.test_oom_naming import env  # noqa: F401  (pytest fixture)

VERIFY = [{"criterion": "the build passes", "argv": ["make", "check"]}]


def _commit(worktree) -> None:
    (worktree / "x.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=worktree, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "w"], cwd=worktree,
                   check=True)


def _stubs(c, monkeypatch, *, verdict="pass", probe=None) -> list[str]:
    """`_settle_by_execution` returns `verdict`; the probe's raw output is
    `probe` (None: no verdict at all) and it returns a drop only when that
    says `satisfied: True`. Returns the order the two ran in."""
    ran: list[str] = []

    async def execute(subtask, worktree, st, caps, *, sid):
        ran.append("execute")
        return {"verdict": verdict, "why": f"exec {verdict}",
                "commands": [{"argv": ["make", "check"], "tail": "boom",
                              "rc": 0 if verdict == "pass" else 1,
                              "passed": verdict == "pass"}],
                "dirty": []}

    async def probe_(subtask, worktree, st, caps, models, efforts, **kw):
        ran.append("probe")
        if probe is None:
            return None
        kw["verdict"].update(probe)
        if probe.get("satisfied") is True:
            return {"reason": "already_satisfied_mid_run",
                    "evidence": probe.get("evidence", ""),
                    "checked": list(probe.get("checked") or [])}
        return None
    monkeypatch.setattr(c, "_settle_by_execution", execute)
    monkeypatch.setattr(c, "_probe_criteria_satisfied_on_head", probe_)
    return ran


def _record_base(env) -> None:
    """The run's base, recorded at the cut as a real run does: whether the
    base had the work is read from it (DESIGN §8 *Whether the base had it is
    read from the base*)."""
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=env["repo"],
                          check=True, capture_output=True, text=True)
    env["st"].repo_set("base_sha", head.stdout.strip())


def _efforts(c) -> dict:
    return {w: None for w in c.WORKER_TYPES}


SATISFIED = {"satisfied": True, "evidence": "already there",
             "checked": ["src.py"]}

# (case, commits, verify, verdict, probe, prior no-op refuted,
#  expected status (None: refused), expected why/kind, ran)
SETTLE_ARMS = [
    ("branch_carries_commits", True, VERIFY, "pass", SATISFIED, False,
     None, "the subtask branch carries commits", []),
    ("verify_hits_environment_limit", False, VERIFY, "environment_limit",
     SATISFIED, False, "unconverged", "environment_limit", ["execute"]),
    ("verify_fails", False, VERIFY, "fail", SATISFIED, False,
     None, "not settled on evidence: settle by execution", ["execute"]),
    ("verify_fails_again_after_a_redrive", False, VERIFY, "fail", SATISFIED,
     True, "unconverged", "no_op_refuted", ["execute"]),
    ("probe_reaches_no_verdict", False, [], "pass", None, False,
     None, "not settled on evidence: the satisfied-probe reached no verdict "
     "on HEAD", ["probe"]),
    ("probe_cannot_verify", False, [], "pass",
     {"satisfied": False, "unsatisfied_reason": "cannot_verify",
      "evidence": "no way to observe it"}, False,
     "unconverged", "undecidable_no_op", ["probe"]),
    ("probe_finds_a_gap", False, [], "pass",
     {"satisfied": False, "evidence": "the handler still drops it",
      "gaps": [{"criterion": "kept", "path": "src.py", "start_line": 3,
                "missing": "the guard"}]}, False,
     None, "not settled on evidence: ", ["probe"]),
    ("verify_passes_and_probe_satisfied", False, VERIFY, "pass", SATISFIED,
     False, "complete", "satisfied_on_base", ["execute", "probe"]),
]


@pytest.mark.parametrize(
    "case, commits, verify, verdict, probe, refuted, status, why, ran",
    SETTLE_ARMS, ids=[a[0] for a in SETTLE_ARMS])
def test_settle_nothing_to_change_arm(env, monkeypatch, case, commits,  # noqa: F811
                                      verify, verdict, probe, refuted,
                                      status, why, ran):
    c, st, sid = env["leerie"], env["st"], env["sid"]
    _record_base(env)
    order = _stubs(c, monkeypatch, verdict=verdict, probe=probe)
    if commits:
        _commit(env["worktree"])
    if refuted:
        st.data["settled_by_execution"] = {sid: {"no_op": True,
                                                 "verdict": "fail"}}
        st.data["redrive_rounds"] = {sid: 1}
    sub = {**env["subtask"], "success_criteria_seed": "it already works",
           "verify": verify}
    settled, reason = asyncio.run(c._settle_nothing_to_change(
        sid, sub, str(env["worktree"]), st, env["caps"], env["models"],
        _efforts(c), res={}))
    assert order == ran
    if status is None:
        assert settled is None
        assert reason.startswith(why)
        if case == "probe_finds_a_gap":
            assert "the handler still drops it" in reason
            assert "src.py:3" in reason and "the guard" in reason
        return
    assert reason == ""
    assert settled["status"] == status
    if status == "unconverged":
        assert st.data["unconverged_subtasks"][sid]["kind"] == why
    else:
        assert st.data["dropped_subtasks"][sid]["reason"] == why


# (kind, commits, verdict, probe, expected status, blocker/drop text, ran)
ROUTE_ARMS = [
    ("nothing_to_change", False, "pass", SATISFIED, "complete",
     "satisfied_on_base", ["probe"]),
    ("nothing_to_change", True, "pass", SATISFIED, "blocked",
     "the subtask branch carries commits", []),
    ("cannot_reproduce", False, "pass", None, "complete",
     "settled_by_execution", ["execute"]),
    ("cannot_reproduce", False, "environment_limit", None, "unconverged",
     "environment_limit", ["execute"]),
    ("cannot_reproduce", False, "fail", None, "blocked",
     "settle by execution", ["execute"]),
    ("cannot_reproduce", True, "pass", None, "blocked",
     "could not reproduce, but the branch carries commits", []),
]


@pytest.mark.parametrize(
    "kind, commits, verdict, probe, status, text, ran", ROUTE_ARMS,
    ids=[f"{a[0]}-{'commits' if a[1] else a[2]}" for a in ROUTE_ARMS])
def test_route_blocker_kind_arm(env, monkeypatch, kind, commits, verdict,  # noqa: F811
                                probe, status, text, ran):
    c, st, sid = env["leerie"], env["st"], env["sid"]
    _record_base(env)
    order = _stubs(c, monkeypatch, verdict=verdict, probe=probe)
    if commits:
        _commit(env["worktree"])
    sub = {**env["subtask"], "success_criteria_seed": "it already works",
           "verify": VERIFY if kind == "cannot_reproduce" else []}
    res = {"subtask_id": sid, "status": "blocked", "blocker": "stuck",
           "blocker_kind": kind}
    out = asyncio.run(c._route_blocker_kind(
        sid, res, sub, str(env["worktree"]), st, env["caps"], 0,
        env["models"], _efforts(c)))
    assert order == ran
    assert out["status"] == status
    assert st.data["blocker_kinds"][sid]["kind"] == kind
    if status == "blocked":
        assert out["blocker"].startswith(f"[{kind}] stuck")
        assert text in out["blocker"]
        assert st.data["subtask_status"][sid] == "blocked"
    elif status == "unconverged":
        assert st.data["unconverged_subtasks"][sid]["kind"] == text
    else:
        assert st.data["dropped_subtasks"][sid]["reason"] == text


# (case, ahead?, check_branch_has_commits)
BRANCH_CASES = [
    ("missing_tree", False, None),
    ("not_a_repository", False, None),
    ("unknown_parent", False, None),
    ("no_commit_ahead", False, "no_commits"),
    ("a_commit_ahead", True, None),
]


@pytest.mark.parametrize("case, ahead, check", BRANCH_CASES,
                         ids=[b[0] for b in BRANCH_CASES])
def test_branch_commit_checks(env, tmp_path, case, ahead, check):  # noqa: F811
    c, parent = env["leerie"], env["run_branch"]
    tree = str(env["worktree"])
    if case == "missing_tree":
        tree = str(tmp_path / "gone")
    elif case == "not_a_repository":
        (tmp_path / "plain").mkdir()
        tree = str(tmp_path / "plain")
    elif case == "unknown_parent":
        parent = "leerie/runs/no-such-run"
    elif case == "a_commit_ahead":
        _commit(env["worktree"])
    assert asyncio.run(c._branch_has_commits_ahead(tree, parent)) is ahead
    got = asyncio.run(c.check_branch_has_commits("t1", tree, parent))
    if check is None:
        assert got is None
    else:
        assert got[0] == check
        assert f"({parent})" in got[1] and "t1" in got[1]


@pytest.mark.parametrize("failure", ["git_exits_nonzero", "spawn_fails"])
def test_an_unreadable_branch_proves_no_commits_and_blocks_nothing(
        env, monkeypatch, failure):  # noqa: F811
    """The process boundary fails: git exits non-zero (whatever it printed)
    or cannot be started. Neither proves a commit (`_branch_has_commits_ahead`
    is False), and neither fails the no-op gate (`check_branch_has_commits`
    is None) — each function's documented safe default."""
    c = env["leerie"]

    async def run_proc(argv, **_kw):
        if failure == "spawn_fails":
            raise OSError("git: not found")
        return subprocess.CompletedProcess(argv, 128, "abc1234 w\n",
                                           "fatal: bad revision")
    monkeypatch.setattr(c, "_run_proc", run_proc)
    tree, parent = str(env["worktree"]), env["run_branch"]
    assert asyncio.run(c._branch_has_commits_ahead(tree, parent)) is False
    assert asyncio.run(c.check_branch_has_commits("t1", tree, parent)) is None
