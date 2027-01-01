"""A case the task keeps asserts, after a round, what it asserted before
(DESIGN §8 *A case the task keeps asserts, after a round, what it asserted
before*; #1563).

A run-written case the intent resolver decided `no` (`keep_what_it_asserts`)
may be changed by a round — a control note's `run_case` lines (#1550), the
same-round follow-up's kept cases (#901) — in its form only. Until #1563 that
limit was the prompt's alone: a round that loosened an assertion inside the
licensed lines passed the breach check, because the located licence reads
where a change is, never what it does.

Now the kept-case read (`_redrive_kept_case_read`) holds it: on the run's own
start, the case's file in the form the round found and in the form it
leaves must report the case by the same ID with the same outcome
(`_same_cases_verdicts(at=)`), and on the round's commit the case must still
be reported. Real git, real confined pytest (the World of
`tests/test_existing_behaviour_base_form.py`: its base, the run's own start,
subtracts where `add` should add); only the round's commits are made by hand.
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_existing_behaviour_base_form import FIXED, World

REL = "tests/test_run_written.py"
# The IDs the runner gives on the round's commit, where the file is on disk
# (on the run's start it is placed, and the runner names it otherwise).
ADDS = "tests/test_run_written.py :: tests.test_run_written.test_adds"
OTHER = "tests/test_run_written.py :: tests.test_run_written.test_other"
# The run's own test: `test_adds` fails on the run's start (add subtracts)
# and passes on the fix; `test_other` passes on both.
OLD = ("from calc import add\n\n"
       "def test_adds():\n    assert add(2, 2) == 4\n\n"
       "def test_other():\n    assert add(0, 0) == 0\n")
# Its form changed, what it asserts kept.
FORM = ("from calc import add\n\n"
        "def test_adds():\n    assert add(2, 2) == 4, 'the sum'\n\n"
        "def test_other():\n    assert add(0, 0) == 0\n")
# Loosened inside the case's own lines: it passes wherever `add` returns.
WEAK = ("from calc import add\n\n"
        "def test_adds():\n    assert add(2, 2) is not None\n\n"
        "def test_other():\n    assert add(0, 0) == 0\n")
# Renamed: the case it kept is gone.
RENAMED = ("from calc import add\n\n"
           "def test_sums():\n    assert add(2, 2) == 4\n\n"
           "def test_other():\n    assert add(0, 0) == 0\n")


def _world(leerie, tmp_path) -> tuple[World, str]:
    w = World(leerie, tmp_path)
    pre = w.commit({"calc.py": FIXED, REL: OLD}, "the fix and its test")
    return w, pre


def _keep_note() -> dict:
    """A control note on the run's case decided `no`, citing its lines at
    the group's start, as the group loop hands it (#1550)."""
    return {"kind": "control_regression", "key": ADDS,
            "run_case": {"file": REL, "intent_qid": "intent-run-case-x",
                         "intent_decision": "no",
                         "decision": "keep_what_it_asserts",
                         "start_line": 3, "end_line": 4}}


def _breaches(leerie, w, pre: str, notes: list[dict],
              reads: dict | None = None) -> dict:
    reads = {} if reads is None else reads
    _head, found = asyncio.run(leerie._commit_breaches_of_head(
        w.st, w.staging, pre, notes, [], {}, caps=w.caps, kept_reads=reads))
    return found


# --- the breach the group's own commit made ----------------------------------

def test_a_loosened_kept_case_is_a_breach(leerie, tmp_path):
    """The issue's shape: the round loosens the assertion inside the kept
    case's licensed lines. The located licence passes it (no
    `added_test_breach`); the kept-case read does not: on the run's start
    the found form fails the case and the loosened one passes it. On main
    the breaches were empty."""
    w, pre = _world(leerie, tmp_path)
    w.commit({REL: WEAK}, "loosen")
    found = _breaches(leerie, w, pre, [_keep_note()])
    assert "added_test_breach" not in found
    assert found["kept_case_breach"] == {"void": True, "changed": [ADDS],
                                         "lost": []}
    part = leerie._commit_breach_parts(found, pre)
    assert f"  - `{ADDS}`" in part
    assert "never loosen, drop, skip or rename them" in part
    assert f"as it was at the commit this round started from ({pre[:12]})" \
        in part


def test_a_form_only_change_is_kept(leerie, tmp_path):
    """The same case with its form changed reads alike on the run's start
    (failed in both forms) and is reported on the round's commit: no
    breach."""
    w, pre = _world(leerie, tmp_path)
    w.commit({REL: FORM}, "form only")
    reads: dict = {}
    assert _breaches(leerie, w, pre, [_keep_note()], reads) == {}
    [read] = reads.values()
    assert read == {"void": False, "changed": [], "lost": []}


def test_a_renamed_kept_case_is_a_breach(leerie, tmp_path):
    """Renaming the case drops it: its ID reads otherwise on the run's start
    and is not reported on the round's commit."""
    w, pre = _world(leerie, tmp_path)
    w.commit({REL: RENAMED}, "rename")
    found = _breaches(leerie, w, pre, [_keep_note()])
    assert found["kept_case_breach"] == {"void": True, "changed": [ADDS],
                                         "lost": [ADDS]}


def test_a_case_decided_yes_is_not_held(leerie, tmp_path):
    """A `yes` case is to change to agree: what it asserts is not kept, so
    the read does not hold it — the same loosening is no kept-case
    breach."""
    w, pre = _world(leerie, tmp_path)
    w.commit({REL: WEAK}, "loosen")
    note = _keep_note()
    note["run_case"].update(intent_decision="yes",
                            decision="change_to_agree")
    assert "kept_case_breach" not in _breaches(leerie, w, pre, [note])


def test_the_read_is_made_once_per_commit(leerie, tmp_path, monkeypatch):
    """A read on record for the commit is the read: the re-ask gate and the
    decision after it never measure the same commit twice."""
    w, pre = _world(leerie, tmp_path)
    head = w.commit({REL: WEAK}, "loosen")
    reads = {head: {"void": False, "changed": [], "lost": []}}

    async def never(*a, **k):
        raise AssertionError("measured again")
    monkeypatch.setattr(leerie, "_redrive_kept_case_read", never)
    assert _breaches(leerie, w, pre, [_keep_note()], reads) == {}


# --- the follow-up's kept cases ----------------------------------------------

def _change(pre: str, head: str) -> dict:
    return {"cases": [ADDS], "files": [REL], "from_sha": pre,
            "post_sha": head, "kept_cases": {ADDS: REL}}


def test_a_follow_up_kept_case_must_be_reported_passed(leerie, tmp_path):
    """The follow-up's kept case must also pass on the commit the group ends
    on (the follow-up is for that): restoring the subtracting `add` in the
    same commit as a form change leaves it reported failed — `lost`."""
    w, pre = _world(leerie, tmp_path)
    head = w.commit({REL: FORM, "calc.py": "def add(a, b):\n    return a - b\n"},
                    "form, and the fix undone")
    kept = leerie._redrive_kept_cases([], _change(pre, head))
    assert kept == {ADDS: (REL, True)}
    read = asyncio.run(leerie._redrive_kept_case_read(
        w.st, w.caps, w.staging, pre, head, kept, label="k",
        log_path=w.st.run_dir / "logs" / "k.log"))
    assert read == {"void": True, "changed": [], "lost": [ADDS]}


def test_a_follow_up_that_loosens_a_kept_case_is_void(leerie, tmp_path):
    """Passing on its commit is not enough: the loosened form passes there
    too, and reads otherwise on the run's start."""
    w, pre = _world(leerie, tmp_path)
    head = w.commit({REL: WEAK}, "loosen")
    read = asyncio.run(leerie._redrive_kept_case_read(
        w.st, w.caps, w.staging, pre, head,
        leerie._redrive_kept_cases([], _change(pre, head)), label="k",
        log_path=w.st.run_dir / "logs" / "k.log"))
    assert read == {"void": True, "changed": [ADDS], "lost": []}


def test_a_void_or_uncommitted_follow_up_keeps_nothing(leerie):
    assert leerie._redrive_kept_cases(
        [], {"kept_cases": {ADDS: REL}, "no_change": True}) == {}
    assert leerie._redrive_kept_cases(
        [], {"kept_cases": {ADDS: REL}, "post_sha": "b" * 40,
             "void": "its run-test follow-up changed …"}) == {}


# --- what the read does not read, and a read with no verdict -----------------

def test_an_unchanged_file_is_not_read(leerie, tmp_path, monkeypatch):
    """A round that changed only the code leaves what the case asserts as it
    was: nothing is run."""
    w, pre = _world(leerie, tmp_path)
    head = w.commit({"calc.py": FIXED + "\n# tidy\n"}, "code only")

    async def never(*a, **k):
        raise AssertionError("ran a measurement")
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", never)
    read = asyncio.run(leerie._redrive_kept_case_read(
        w.st, w.caps, w.staging, pre, head, {ADDS: (REL, False)},
        label="k", log_path=w.st.run_dir / "logs" / "k.log"))
    assert read == {"void": False, "changed": [], "lost": []}


def test_no_tests_command_is_a_typed_no_verdict(leerie, tmp_path,
                                                monkeypatch):
    """No verdict is no pass: the change is unproven, so it is void, with
    its typed reason, and asks the worker nothing."""
    w, pre = _world(leerie, tmp_path)
    head = w.commit({REL: FORM}, "form only")
    monkeypatch.setattr(leerie, "resolve_blt", lambda root: {})
    read = asyncio.run(leerie._redrive_kept_case_read(
        w.st, w.caps, w.staging, pre, head, {ADDS: (REL, False)},
        label="k", log_path=w.st.run_dir / "logs" / "k.log"))
    assert read == {"void": True, "changed": [], "lost": [],
                    "unmeasured": {"reason": "no_scoped_tests_command"}}
    assert leerie._commit_breach_parts({"kept_case_breach": read}, pre) == ""
    why = leerie._redrive_rollback_why({"kept_case_breach": read})
    assert why == [("unchecked_existing_test",
                    "the check that it kept what a test case this run wrote "
                    "and the task keeps asserts gave no verdict "
                    "(no_scoped_tests_command)")]


def test_the_rollback_names_each_case_and_why(leerie):
    why = leerie._redrive_rollback_why({"kept_case_breach": {
        "void": True, "changed": [ADDS], "lost": [OTHER]}})
    assert why == [("broke_existing_test",
                    "it changed what a test case this run wrote and the task "
                    f"keeps asserts: {ADDS} (reads otherwise on the run's "
                    f"start); {OTHER} (not reported as kept on its commit)")]


def test_same_cases_on_another_commit_compares_only_the_named_cases(
        leerie, tmp_path):
    """`_same_cases_verdicts(at=)`: both forms placed on the run's start;
    restricted to the named IDs, a change to another case of the file does
    not count."""
    w, pre = _world(leerie, tmp_path)
    other_renamed = OLD.replace("def test_other", "def test_another")
    head = w.commit({REL: other_renamed}, "another case")
    own = leerie._acceptance_own_start(w.st)
    log_path = w.st.run_dir / "logs" / "s.log"
    assert asyncio.run(leerie._same_cases_verdicts(
        w.st, w.caps, w.staging, pre, head, [REL], label="s",
        log_path=log_path, at=own, cases=[ADDS])) == {REL: True}
    # Every case compared, the renamed one differs.
    assert asyncio.run(leerie._same_cases_verdicts(
        w.st, w.caps, w.staging, pre, head, [REL], label="s1",
        log_path=log_path, at=own)) == {REL: False}
    head2 = w.commit({REL: WEAK}, "loosen")
    assert asyncio.run(leerie._same_cases_verdicts(
        w.st, w.caps, w.staging, pre, head2, [REL], label="s2",
        log_path=log_path, at=own, cases=[ADDS])) == {REL: False}
    assert _git(w.staging, "rev-parse", "HEAD") == head2
