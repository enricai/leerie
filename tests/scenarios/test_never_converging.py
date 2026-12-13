"""Failure mode 2, never converging: a run's repair loop leaves open an
obligation a fix could close, or reopens a verdict on a tree that did not
change.

Each scenario is a whole run of `main()` over a one-item task whose first
implementer delivers nothing, so the delivery re-drive owns the item. The
scripted judge reads it `unmet` on that tree and `met` every time it is asked
afterwards, so a second reading of an unchanged tree would show as a flipped
verdict.

One test starts the four runs side by side (a run costs tens of CPU seconds,
and a shared fixture would be rebuilt by every xdist worker); each scenario and
its inverse is a check of its own over their records:

- `unattempted` / `claimed`: a re-drive worker that says it did not attempt
  its target is asked once more (#1088, #1002); one that says `fixed` is not.
- `claimed` / `unattempted`: a round that leaves the tree as it was does not
  have the verdict asked again (#883, #925, #1066); a changed tree does.
- `broke_once` / `broke_always`: a repair round that breaks a passing test is
  rolled back and the item is still closed by a later round (#892, #1023);
  when every round breaks it, the item legitimately stays open.
"""
from __future__ import annotations

from dataclasses import replace

from tests.conftest import run_git_cwd_first_stdout
from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo, build_repo

pytestmark = harness.MARKS

_ITEM = "item:0"
_KEY = "0:judge"  # the delivery judge's reading of item 0, as handed
# The judge's calls on the tree the first implementer leaves: three readings
# (its quorum) before the run's changes are judged and three after.
_UNCHANGED_TREE_CALLS = 6

_LABEL = "def label(n):\n    return f'{n} crates'\n"
_BROKEN_LABEL = "def label(n):\n    return f'{n} boxes'\n"
_LABEL_TEST = ("from label import label\n\n\n"
               "def test_the_label():\n"
               "    assert label(2) == '2 crates'\n")


def _with_passing_test(repo: SyntheticRepo) -> SyntheticRepo:
    """`repo` with a second module whose test passes before the run."""
    (repo.path / "label.py").write_text(_LABEL)
    (repo.path / "tests" / "test_label.py").write_text(_LABEL_TEST)
    run_git_cwd_first_stdout(repo.path, "add", "--", "label.py",
                             "tests/test_label.py")
    run_git_cwd_first_stdout(repo.path, "commit", "-q", "-m", "crate label")
    return replace(repo, base=run_git_cwd_first_stdout(
        repo.path, "rev-parse", "HEAD"))


def _redrive(repo: SyntheticRepo, answer: str, files=None) -> Answer:
    """A re-drive worker's answer about the item: `answer`, having committed
    `files` (none: the tree is left as it was)."""
    output = dict(harness.implemented(repo, True).output)
    output["item_answers"] = [{"item_key": _KEY, "answer": answer}]
    return Answer(output, files=files or {},
                  commit="re-drive" if files else None)


def _script(repo: SyntheticRepo, *redrives: Answer) -> dict:
    script = harness.one_subtask_script(repo, delivers=False)
    script["implementer"] = [script["implementer"][0], *redrives]
    script["delivery_judge"] = (
        [harness.judged(repo, False)] * _UNCHANGED_TREE_CALLS
        + [harness.judged(repo, True)] * 12)
    return script


def _run_all(leerie, root):
    repos = {}
    for name, language in (("unattempted", "javascript"),
                           ("claimed", "javascript"),
                           ("broke_once", "python"),
                           ("broke_always", "python")):
        (root / name).mkdir()
        repos[name] = build_repo(root / name / "repo", language)
    for name in ("broke_once", "broke_always"):
        repos[name] = _with_passing_test(repos[name])

    def fix(repo):
        return {repo.source_path: repo.fixed_source}

    def breaking(repo):
        return {**fix(repo), "label.py": _BROKEN_LABEL}

    r = repos["unattempted"]
    unattempted = _script(r, _redrive(r, "not_attempted"),
                          _redrive(r, "fixed", fix(r)))
    r = repos["claimed"]
    claimed = _script(r, *[_redrive(r, "fixed")] * 8)
    r = repos["broke_once"]
    broke_once = _script(r, _redrive(r, "fixed", breaking(r)),
                         _redrive(r, "fixed", fix(r)))
    r = repos["broke_always"]
    broke_always = _script(r, *[_redrive(r, "fixed", breaking(r))] * 8)
    scripts = {"unattempted": unattempted, "claimed": claimed,
               "broke_once": broke_once, "broke_always": broke_always}
    return harness.run_together(leerie, root, {
        name: {"repo": repos[name], "script": script}
        for name, script in scripts.items()})


def _redrive_rounds(record, event):
    return [e for e in record.rounds if e["event"] == event
            and e.get("kind") == "delivery re-drive"]


def _calls(record, key):
    return [c for c in record.calls if c["key"] == key]


def _redrive_calls(record):
    """The implementer calls after the first."""
    return _calls(record, "implementer")[1:]


def _an_unattempted_target_is_asked_again_and_closed(record):
    assert record.outcome == "done", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "met"}
    # Asked again in the same session and the same round.
    assert ["--resume" in c["argv"] for c in _redrive_calls(record)] == [
        False, True]
    assert len(_redrive_rounds(record, "begin")) == 1
    [end] = _redrive_rounds(record, "end")
    assert end["outcome"] == "kept"
    assert end["start_sha"] != end["end_sha"]


def _a_claimed_target_is_not_asked_again(record):
    assert _redrive_calls(record)
    assert not any("--resume" in c["argv"] for c in _redrive_calls(record))
    assert record.outcome == "unconverged", record.report["outcome_reasons"]


def _an_unchanged_tree_keeps_its_verdict(record):
    ends = _redrive_rounds(record, "end")
    assert ends
    assert all(e["start_sha"] == e["end_sha"] for e in ends), ends
    assert len(_calls(record, "delivery_judge")) == _UNCHANGED_TREE_CALLS
    assert record.items == {_ITEM: "unmet"}
    assert record.transitions(_ITEM) == [(None, "unmet")]


def _a_changed_tree_gets_a_new_verdict(record):
    assert record.transitions(_ITEM) == [(None, "unmet"), ("unmet", "met")]


def _a_breaking_round_is_rolled_back_and_the_item_closed(record):
    ends = _redrive_rounds(record, "end")
    assert [e["outcome"] for e in ends] == ["rolled_back", "kept"], ends
    [rollback] = [e for e in record.rounds if e["event"] == "rollback"]
    assert rollback["begin"] == _redrive_rounds(record, "begin")[0]["seq"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "met"}
    assert record.transitions(_ITEM)[-1] == ("unmet", "met")


def _an_item_only_a_breaking_change_delivers_stays_open(record):
    ends = _redrive_rounds(record, "end")
    assert ends
    assert all(e["outcome"] == "rolled_back" for e in ends), ends
    assert len(_redrive_rounds(record, "begin")) == len(ends)
    assert record.outcome == "unconverged", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "unmet"}
    assert record.transitions(_ITEM) == [(None, "unmet")]


def test_repair_loops_close_what_they_can_and_keep_settled_verdicts(
        leerie, tmp_path):
    records = _run_all(leerie, tmp_path)
    for record in records.values():
        assert record.unanswered == []
    _an_unattempted_target_is_asked_again_and_closed(records["unattempted"])
    _a_claimed_target_is_not_asked_again(records["claimed"])
    _an_unchanged_tree_keeps_its_verdict(records["claimed"])
    _a_changed_tree_gets_a_new_verdict(records["unattempted"])
    _a_breaking_round_is_rolled_back_and_the_item_closed(records["broke_once"])
    _an_item_only_a_breaking_change_delivers_stays_open(
        records["broke_always"])
