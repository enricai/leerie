"""Failure mode 3, false no-work: a run or a subtask settles "nothing to
change" while the task required a change (DESIGN §14).

Each scenario is a real run of `main()` over a repository that still has the
defect, in which some worker says there is nothing to do; its inverse is the
same claim over a repository that is already fixed, where no work is correct.
The two runs of one test are started side by side, since one run costs tens of
CPU seconds; each file starts two. This file: a classifier's claim the no-work
judge disputes, and one it confirms. `test_false_no_work_empty_implementer.py`:
an implementer that commits nothing on a fixed repository, and the satisfied
probe's drop. `test_false_no_work_python_probe.py`: a failing probe of a
no-work claim.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import build_repo

pytestmark = harness.MARKS

ITEM = "item:0"
_PROBE_PATH = "probe_crates/test_probe.py"
_PROBE_CASE = "test_probe"
_PROBE_ASSERTION = "assert crates_needed(7, 3) == 3"
_PROBE_SOURCE = (
    "from crates import crates_needed\n\n\n"
    f"def {_PROBE_CASE}():\n    {_PROBE_ASSERTION}\n")
_PROBE_SAYS_DONE = {"satisfied": True, "evidence": "the count rounds up"}
_PROBE_SAYS_GAP = {"satisfied": False, "evidence": "the count rounds down",
                   "unsatisfied_reason": "behavior_gap"}


def _observable(script: dict) -> dict:
    """Leave every part of the item observable: one typed as only the files'
    own text is never given to the falsifier at the run's start."""
    script["observability_judge"] = [{"items": []}] * 12
    return script


def _claiming(script: dict, *, confirmed: bool) -> dict:
    """The classifier claims the task is already done, and the no-work judge
    confirms or disputes that."""
    claim = dict(script["classifier"][0], likely_already_satisfied=True,
                 likely_already_satisfied_evidence="the count rounds up")
    script["classifier"] = [claim] * 3
    script["no_work_judge"] = [{
        "confirmed": confirmed, "checked": ["crates"],
        "evidence": ("the count rounds up" if confirmed
                     else "the count still rounds down")}]
    return script


def probe_fails(repo) -> Answer:
    """A falsifier that writes a probe of the item and reports it failing."""
    return Answer({
        "verdict": "unmet_demonstrated", "probe_path": _PROBE_PATH,
        "case_name": _PROBE_CASE, "assertion_quote": _PROBE_ASSERTION,
        "item_span_quote": harness.TASK, "item_part": "",
        "entry_point": repo.source_path,
        "observed_deviation": "the count rounds down", "untested_scope": [],
        "stated_by": [], "reading_settled": True, "conflicts_with": [],
        "chosen_limits": [],
        "reason": "7 items at 3 per crate give 2"},
        files={_PROBE_PATH: _PROBE_SOURCE})


def _commits_nothing(repo, **extra) -> list[Answer]:
    """An implementer that reports the subtask complete and commits nothing,
    on every attempt."""
    output = dict(harness.implemented(repo, False).output,
                  summary="nothing needed changing", **extra)
    return [Answer(output)] * 8


def _verified_by_the_tests(script: dict, repo) -> dict:
    """The planner types the project's test as the subtask's verify argv."""
    plan = script["planner"][0]
    subtask = dict(plan["subtasks"][0], verify=[{
        "criterion": harness.TASK,
        "argv": (["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                  repo.test_path] if repo.language == "python"
                 else ["node", "--test", repo.test_path])}])
    script["planner"] = [dict(plan, subtasks=[subtask])] * 3
    return script


def _scenario(tmp_path, name, language, *, fixed,
              args=harness.SKIP_ACCEPTANCE) -> tuple[dict, dict]:
    """`run_together`'s arguments for one run, and its script to edit."""
    (tmp_path / name).mkdir()
    repo = build_repo(tmp_path / name / "repo", language, fixed=fixed)
    script = harness.one_subtask_script(repo)
    return {"repo": repo, "script": script, "args": args}, script


def claim_run(tmp_path, name, language, *, fixed, confirmed):
    """A run whose classifier claims the task is done. With the held-out sets
    on (they write no file), a confirmation is put to the falsifier first."""
    run, script = _scenario(tmp_path, name, language, fixed=fixed, args=())
    _observable(_claiming(script, confirmed=confirmed))
    script["acceptance_writer"] = [{"files": []}] * 12
    return run, script


def drop_run(tmp_path, name, *, fixed):
    """A run whose satisfied probe calls the planned subtask done before it
    runs."""
    run, script = _scenario(tmp_path, name, "python", fixed=fixed)
    script["satisfied_probe"] = [_PROBE_SAYS_DONE] * 3
    return run, script


def no_work_of(record) -> dict[str, str]:
    return {k: v["verdict"] for k, v in record.report["no_work"].items()}


def asked(record, worker: str) -> list[dict]:
    return [c for c in record.calls if c["key"] == worker]


def _verify_exits(record, repo) -> set[int]:
    """The exit codes of the runs of the subtask's verify command."""
    return {c["rc"] for c in record.commands
            if c["purpose"] == "verify" and repo.test_path in c["argv"]}


def _check_judge_dispute(disputed, confirmed):
    """A classifier's already-satisfied claim ends a run only when the
    no-work judge confirms it."""
    assert no_work_of(disputed)["task:classifier"] == "already_satisfied"
    assert no_work_of(disputed)["task:no_work_judge"] == "disputed"
    assert no_work_of(disputed)["task:no_work"] == "work_required"
    assert disputed.transitions("task:no_work_judge") == [(None, "disputed")]
    assert asked(disputed, "planner")

    assert confirmed.outcome == "no_work", confirmed.report["outcome_reasons"]
    assert no_work_of(confirmed)["task:no_work_judge"] == "confirmed"
    assert no_work_of(confirmed)["task:no_work"] == "no_work"
    assert confirmed.transitions("task:no_work") == [(None, "no_work")]
    assert asked(confirmed, "falsifier")
    assert no_work_of(confirmed)["task:no_work_falsifier"] == "not_falsified"
    assert not asked(confirmed, "planner")


def _check_reader_verbs(confirmed):
    """#961: the judge that alone confirms no work may search HEAD's tree."""
    (call,) = asked(confirmed, "no_work_judge")
    assert any("git grep" in arg for arg in call["argv"]), call["argv"]


def check_empty_implementer_unmet(disputed, repo):
    """#679's class: an implementer that commits nothing for an unmet item is
    not settled complete, though the satisfied probe calls it done; leerie's
    own run of the verify command decides. Its inverse is
    `check_empty_implementer_no_work`."""
    assert disputed.outcome == "unconverged", disputed.report
    assert disputed.items == {ITEM: "unmet"}
    assert disputed.transitions(ITEM)[-1][1] == "unmet"
    assert len(asked(disputed, "implementer")) > 1
    assert _verify_exits(disputed, repo) == {1}
    assert any("bugfix-001" in r for r in disputed.report["outcome_reasons"])


def check_empty_implementer_no_work(noop, repo):
    """The same empty delivery on a repository already fixed is no work."""
    assert noop.outcome == "no_work", noop.report["outcome_reasons"]
    assert no_work_of(noop)["task:no_work"] == "no_work"
    assert _verify_exits(noop, repo) == {0}
    assert asked(noop, "implementer")


def check_satisfied_drop(dropped):
    """The satisfied probe's correct drop: the subtask never runs."""
    assert dropped.outcome == "no_work", dropped.report["outcome_reasons"]
    assert no_work_of(dropped)["satisfied:bugfix-001"] == "already_satisfied"
    assert no_work_of(dropped)["task:no_work"] == "no_work"
    assert asked(dropped, "falsifier")
    assert not asked(dropped, "implementer")


def empty_implementer_run(tmp_path, name, language, *, fixed):
    """A run whose implementer commits nothing and whose satisfied probe
    calls that done; the subtask's verify command is the project's tests."""
    run, script = _scenario(tmp_path, name, language, fixed=fixed)
    _verified_by_the_tests(script, run["repo"])
    script["implementer"] = _commits_nothing(run["repo"])
    script["satisfied_probe"] = [_PROBE_SAYS_GAP] + [_PROBE_SAYS_DONE] * 4
    return run, script


def run_all(leerie, tmp_path, runs):
    records = harness.run_together(leerie, tmp_path, runs)
    for name, record in records.items():
        assert record.unanswered == [], name
    return records


def test_no_work_only_where_the_no_work_judge_confirms_it(leerie, tmp_path):
    runs = {}
    # A false claim the judge disputes. The planned implementer then changes
    # nothing, and the satisfied probe calls that done.
    runs["disputed"], script = empty_implementer_run(
        tmp_path, "disputed", "javascript", fixed=False)
    _claiming(script, confirmed=False)
    runs["confirmed"], _ = claim_run(tmp_path, "confirmed", "python",
                                     fixed=True, confirmed=True)
    records = run_all(leerie, tmp_path, runs)
    _check_judge_dispute(records["disputed"], records["confirmed"])
    _check_reader_verbs(records["confirmed"])
    check_empty_implementer_unmet(records["disputed"],
                                  runs["disputed"]["repo"])
