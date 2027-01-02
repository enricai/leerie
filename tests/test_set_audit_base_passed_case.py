"""A case the set passed on an earlier commit fails only through what changed
(DESIGN §8; #1583).

One repository's run (leerie 0.113.481): a held-out set's control case
passed on the validity base, which validity requires, and failed on every
head since the first conformer round. Three of six audit samples typed it the
set's own: one `test_bug` ("the fixture never builds the scenario"), with no
production line and an admission that it could not run the test, and two
`harness_unreachable`, each quoting a production line the validity base holds
verbatim too. The union counted them, the set was marked broken, and the
regression shipped as a non-blocking residual.

Real git, real pytest held-out sets, the real `_acceptance_audit_on_rev` /
`_acceptance_audit_in` / `_verify_set_audit_case` and the real
`_acceptance_audit_and_rewrite`; `claude_p` answers the `set_auditor`, whose
quotes code checks.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (CONTROL_TEST, DEFECT_TEST, _caps,
                                        _repo, _st, _staging)
from tests.test_acceptance_set_audit import (EFFORTS, MODELS, Workers,
                                             _audit_on_rev, _cases_in, _set)

CONTROL = "acc/test_control_1.py"
DEFECT = "acc/test_defect_1.py"
CONTROL_LINE = "assert add(0, 0) == 0"
# The head fixes add(2, 3) and breaks add(0, 0), which passed on the base.
HEAD_CALC = "def add(a, b):\n    return a + b or 7\n"
ADDED_LINE = "return a + b or 7"
# In calc.py on the base and on the head alike.
SHARED_LINE = "def add(a, b):"
BASE_CALC = "def add(a, b):\n    return a - b\n"
# A comment line the head adds above the changed line (#1592).
COMMENT_LINE = "# add now falls back to seven when the sum is zero"
needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="tree-sitter parser not installed")


@pytest.fixture(autouse=True)
def _fast(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield


def _setup(leerie, tmp_path):
    """A run whose validity base has `add` subtracting and whose head makes
    the defect case pass and the control case fail; one set, control and
    defect file, at the validity base."""
    repo, base = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, base, working_branch="main")
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(HEAD_CALC)
    _git(staging, "commit", "-qam", "conformer: fix add")
    head = _git(staging, "rev-parse", "HEAD")
    s1 = _set(st, 1, DEFECT_TEST)
    st.data["acceptance"] = {"validity_base": base, "sets": [s1]}
    st.save()
    return st, staging, base, head


def _case(cid, verdict, kind="none", *, prod=("", ""), test=CONTROL_LINE,
          reason=""):
    return {"case": cid, "verdict": verdict, "failure_origin": "case",
            "defect_kind": kind,
            "test_quote": ({"file": CONTROL, "quote": test}
                           if verdict == "set_defect"
                           else {"file": "", "quote": ""}),
            "prod_quote": {"file": prod[0], "quote": prod[1]},
            "task_quote": "", "failure_quote": "", "reason": reason}


def _failing_block(prompt):
    head = prompt.index("FAILING CASES on this tree (")
    body = prompt[prompt.index(":\n", head) + 2:]
    return json.loads(body[:body.index("\n\n")])


def _samples_1583(kw, n):
    """The run's three counted kinds of reading of the control case: a
    fixture claim with no production line, and a reachability claim on a
    production line both commits hold; the third sample finds a gap."""
    (cid,) = [c for c in _cases_in(kw["user_prompt"]) if "test_control_1" in c]
    if n == 1:
        return {"cases": [_case(
            cid, "set_defect", "test_bug",
            reason="the fixture never builds the scenario; I could not run "
                   "the test")]}
    if n == 2:
        return {"cases": [_case(cid, "set_defect", "harness_unreachable",
                                prod=("calc.py", SHARED_LINE))]}
    return {"cases": [_case(cid, "implementation_gap")]}


def test_a_control_passing_on_base_is_no_set_defect_on_an_unchanged_claim(
        leerie, tmp_path, monkeypatch):
    """The #1583 shape: nothing either set_defect sample names differs
    between the validity base and the head, so neither counts; the case is an
    implementation gap (a regression to repair), and the auditor was told
    where it passed and what changed since."""
    st, staging, base, head = _setup(leerie, tmp_path)
    w = Workers(audit=_samples_1583)
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(
        leerie, st, _caps(leerie, 1), MODELS, EFFORTS, head,
        st.data["acceptance"]["sets"][0], "a1"))
    assert res["samples"] == 3
    assert res["findings"] == []
    assert res["kinds"] == []
    assert res["sample_kinds"] == [[], [], []]
    (cid,) = [c["case"] for c in res["failing_cases"]]
    assert "test_control_1" in cid
    assert res["verdicts"] == {cid: "implementation_gap"}
    assert res["failing_cases"] == [
        {"case": cid, "file": CONTROL, "kind": "control", "passed_on": base}]
    prompt = w.of("set_auditor")[0]["user_prompt"]
    assert [c["passed_on"] for c in _failing_block(prompt)] == [base]
    changed = prompt[prompt.index("WHAT CHANGED SINCE A CASE PASSED"):]
    assert json.loads(changed[changed.index("{"):changed.index("}") + 1]) \
        == {base: ["calc.py"]}


def test_the_set_stays_and_is_never_rewritten_or_broken(
        leerie, tmp_path, monkeypatch):
    """Through the gate's audit and rewrite: no trigger fires, so the set is
    neither rewritten nor marked broken, and its control case still fails."""
    st, staging, base, head = _setup(leerie, tmp_path)
    w = Workers(audit=_samples_1583)
    monkeypatch.setattr(leerie, "claude_p", w)
    final = asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging),
        [{"index": 1, "passed": False, "unmeasured": False,
          "failing_files": [CONTROL]}], head, witness=False))
    s = st.data["acceptance"]["sets"][0]
    assert s.get("broken") is not True
    assert "rewrite" not in s and not s.get("rewrite_rounds")
    assert w.of("acceptance_writer") == []
    assert s["audit"]["findings"] == []
    (r,) = final
    assert (r["passed"], r["failing_files"]) == (False, [CONTROL])


def _gate(leerie, st, staging, head, w, monkeypatch):
    monkeypatch.setattr(leerie, "claude_p", w)
    return asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging),
        [{"index": 1, "passed": False, "unmeasured": False,
          "failing_files": [CONTROL]}], head, witness=False))


def test_an_audit_recorded_before_the_rule_is_taken_again(
        leerie, tmp_path, monkeypatch):
    """A run resumed on a newer leerie holds an audit of this commit taken
    without `passed_on`, whose counted control-case finding the rule
    rejects: it is audited again, not acted on. A record taken under the
    rule is read."""
    st, staging, base, head = _setup(leerie, tmp_path)
    cid = "acc.test_control_1 :: acc.test_control_1.test_add_zero"
    s = st.data["acceptance"]["sets"][0]
    old = {"case": cid, "file": CONTROL, "kind": "control"}
    s["audit"] = {
        "failing_source": {"reused": True, "sha": head},
        "failing_cases": [old], "samples": 3,
        "findings": [{"case": cid, "defect_kind": "test_bug",
                      "test_quote": {"file": CONTROL, "quote": CONTROL_LINE},
                      "prod_quote": {"file": "", "quote": ""},
                      "failure_quote": "", "reason": "fixture", "sample": 1}],
        "kinds": ["test_bug"], "sample_kinds": [["test_bug"], [], []],
        "verdicts": {cid: "set_defect"}}
    st.save()
    w = Workers(audit=_samples_1583)
    _gate(leerie, st, staging, head, w, monkeypatch)
    assert len(w.of("set_auditor")) == 3
    s = st.data["acceptance"]["sets"][0]
    assert s["audit"]["findings"] == []
    assert s.get("broken") is not True and "rewrite" not in s
    assert [c["passed_on"] for c in s["audit"]["failing_cases"]] == [base]
    # Under the rule, the record is read: no auditor call.
    again = Workers(audit=_samples_1583)
    _gate(leerie, st, staging, head, again, monkeypatch)
    assert again.of("set_auditor") == []


@needs_parser
def test_a_finding_naming_a_line_the_head_added_still_counts(
        leerie, tmp_path, monkeypatch):
    """The rule keeps a set defect that rests on what changed: a production
    line the head holds and the base does not."""
    st, staging, base, head = _setup(leerie, tmp_path)

    def audit(kw, n):
        (cid,) = [c for c in _cases_in(kw["user_prompt"]) if "test_control_1" in c]
        return {"cases": [_case(cid, "set_defect", "coupling",
                                prod=("calc.py", ADDED_LINE))]}
    monkeypatch.setattr(leerie, "claude_p", Workers(audit=audit))
    res = asyncio.run(_audit_on_rev(
        leerie, st, _caps(leerie, 1), MODELS, EFFORTS, head,
        st.data["acceptance"]["sets"][0], "a1"))
    (f,) = res["findings"]
    assert (f["defect_kind"], f["prod_quote"]["quote"]) == ("coupling",
                                                            ADDED_LINE)
    assert res["sample_kinds"] == [["coupling"]] * 3


def test_a_break_audit_holds_every_asked_case_to_the_rounds_start(
        leerie, tmp_path, monkeypatch):
    """`passed_on=` (the break audit's round start) applies to every case it
    audits, a defect case included: a `test_bug` with no changed production
    line does not count, one naming the line the round added does."""
    st, staging, base, head = _setup(leerie, tmp_path)
    (staging / "calc.py").write_text("def add(a, b):\n    return 0 - a - b\n")
    _git(staging, "commit", "-qam", "round: breaks add(2, 3)")
    rnd = _git(staging, "rev-parse", "HEAD")
    prod = {"quote": ("", "")}

    def audit(kw, n):
        (cid,) = _cases_in(kw["user_prompt"])
        return {"cases": [{**_case(cid, "set_defect", "test_bug",
                                   prod=prod["quote"]),
                           "test_quote": {"file": DEFECT,
                                          "quote": "assert add(2, 3) == 5"}}]}
    monkeypatch.setattr(leerie, "claude_p", Workers(audit=audit))
    set_ = st.data["acceptance"]["sets"][0]

    async def go():
        async with leerie._acceptance_reader_trees(st, _caps(leerie, 1)) as t:
            return await leerie._acceptance_audit_on_rev(
                st, _caps(leerie, 1), MODELS, EFFORTS, t, rnd, set_, "b",
                tree_note=leerie.ACCEPTANCE_AUDIT_TREE_ROUND, passed_on=head)
    res = asyncio.run(go())
    (c,) = res["failing_cases"]
    assert (c["file"], c["kind"], c["passed_on"]) == (DEFECT, "defect", head)
    assert res["findings"] == []
    prod["quote"] = ("calc.py", "return 0 - a - b")
    res = asyncio.run(go())
    assert [f["defect_kind"] for f in res["findings"]] == ["test_bug"]


@needs_parser
def test_a_case_with_no_earlier_pass_is_held_to_its_kind_alone(leerie,
                                                               tmp_path):
    """`earlier=None` leaves the kind's own quotes the whole check; with
    `earlier`, a quote that commit's file holds fails, and a missing one
    fails every kind."""
    v = leerie._verify_set_audit_case
    (tmp_path / "calc.py").write_text(HEAD_CALC)
    bug = {"case": "c", "defect_kind": "test_bug",
           "test_quote": {"file": CONTROL, "quote": CONTROL_LINE},
           "prod_quote": {"file": "", "quote": ""}}
    kw = {"set_texts": {CONTROL: CONTROL_TEST}, "tree": tmp_path,
          "task_text": "", "messages": {}}
    was = {**kw, "passed_earlier": True, "earlier": BASE_CALC.encode()}
    assert v(bug, **kw) == []
    assert v(bug, **was) == ["prod_quote"]
    shared = {**bug, "prod_quote": {"file": "calc.py",
                                    "quote": SHARED_LINE + " return"}}
    assert v(shared, **kw) == []
    assert v(shared, **was) == ["prod_quote"]
    added = {**bug, "prod_quote": {"file": "calc.py", "quote": ADDED_LINE}}
    assert v(added, **was) == []
    # A file the earlier commit lacks holds nothing.
    assert v(added, **{**was, "earlier": b""}) == []
    # An earlier file leerie could not read is no verdict, never "absent".
    assert v(added, **{**was, "earlier": None}) == ["prod_quote"]


def _one_finding(prod):
    def audit(kw, n):
        (cid,) = [c for c in _cases_in(kw["user_prompt"])
                  if "test_control_1" in c]
        return {"cases": [_case(cid, "set_defect", "coupling", prod=prod)]}
    return audit


@needs_parser
def test_a_comment_line_the_head_added_never_retires_the_case(
        leerie, tmp_path, monkeypatch):
    """#1592: the head adds a comment line beside its change, and every
    sample cites it as the production line. It is verbatim on the head and
    not on the base, but it is no code: the case stays an implementation
    gap, and the gate neither rewrites nor breaks the set."""
    st, staging, _base, _head = _setup(leerie, tmp_path)
    (staging / "calc.py").write_text(
        f"def add(a, b):\n    {COMMENT_LINE}\n    return a + b or 7\n")
    _git(staging, "commit", "-qam", "conformer: explain add")
    head = _git(staging, "rev-parse", "HEAD")
    monkeypatch.setattr(leerie, "claude_p", Workers(
        audit=_one_finding(("calc.py", COMMENT_LINE))))
    res = asyncio.run(_audit_on_rev(
        leerie, st, _caps(leerie, 1), MODELS, EFFORTS, head,
        st.data["acceptance"]["sets"][0], "a1"))
    (cid,) = [c["case"] for c in res["failing_cases"]]
    assert (res["findings"], res["sample_kinds"]) == ([], [[], [], []])
    assert res["verdicts"] == {cid: "implementation_gap"}
    _gate(leerie, st, staging, head,
          Workers(audit=_one_finding(("calc.py", COMMENT_LINE))), monkeypatch)
    s = st.data["acceptance"]["sets"][0]
    assert s["audit"]["findings"] == []
    assert s.get("broken") is not True and "rewrite" not in s


def test_an_earlier_commit_leerie_cannot_read_never_retires_the_case(
        leerie, tmp_path, monkeypatch):
    """#1592: the case passed on a commit the run's own repository cannot
    read. A production line the head holds is then no evidence of what the
    change made: the failed read is no verdict, never "that commit lacked
    the file", and the case stays an implementation gap."""
    st, _staging, _base, head = _setup(leerie, tmp_path)
    gone = "f" * 40
    st.data["acceptance"]["validity_base"] = gone
    st.save()
    monkeypatch.setattr(leerie, "claude_p", Workers(
        audit=_one_finding(("calc.py", ADDED_LINE))))
    res = asyncio.run(_audit_on_rev(
        leerie, st, _caps(leerie, 1), MODELS, EFFORTS, head,
        st.data["acceptance"]["sets"][0], "a1"))
    (c,) = res["failing_cases"]
    assert c["passed_on"] == gone
    assert (res["findings"], res["sample_kinds"]) == ([], [[], [], []])
    assert res["verdicts"] == {c["case"]: "implementation_gap"}


def test_the_earlier_read_tells_an_absent_file_from_a_failed_read(
        leerie, tmp_path):
    """`_audit_earlier_texts` by value: the file's bytes, `b""` for a path
    the commit lacks, None for a commit git cannot read."""
    st, _staging, base, _head = _setup(leerie, tmp_path)
    got = leerie._audit_earlier_texts(
        st, {(base, "calc.py"), (base, "nope.py"), ("f" * 40, "calc.py")})
    assert got == {(base, "calc.py"): BASE_CALC.encode(),
                   (base, "nope.py"): b"", ("f" * 40, "calc.py"): None}


@needs_parser
def test_only_new_code_is_what_the_change_made(leerie):
    """`_quote_executable_new` by value over one file pair: a new comment,
    a re-spaced or moved line and a missing quote are not new code; a new
    line, or any code of a file the earlier commit lacked, is; an unread or
    unparsable earlier side is no verdict."""
    f = leerie._quote_executable_new
    was = b"def add(a, b):\n    # return a * b\n    return a - b\n"
    now = ("def add(a, b):\n    # a comment the change added here\n"
           "    return a  -  b\n    return a * b\n")
    assert f("calc.py", now, was, "# a comment the change added here") is False
    assert f("calc.py", now, was, "return a  -  b") is False
    assert f("calc.py", now, was, "return a * b") is True
    assert f("calc.py", now, b"", "return a  -  b") is True
    assert f("calc.py", now, None, "return a * b") is False
    assert f("calc.py", now, b"def (:\n", "return a * b") is False
    assert f("calc.py", now, was, "not in the file at all") is False
    moved = b"def sub(a, b):\n    return a * b\n" + was
    assert f("calc.py", now, moved, "return a * b") is False
    # An undecodable byte in an unchanged line is the same token on both
    # sides: the audited text is read with `errors="replace"`.
    raw = b'def add(a, b):\n    return "\xff" + str(a - b)\n'
    text = raw.decode("utf-8", "replace")
    assert f("calc.py", text, raw, 'return "\ufffd" + str(a - b)') is False
