"""A held-out rewrite never loses a confirmed gap (DESIGN §8 *A rewrite never
loses a confirmed gap*; #1490).

The tree the sets are judged on fixes one of two reported behaviours: `add`
is fixed, `label` is not. The original set's `label` case fails there, and
the audit (every sample) leaves it uncounted — a confirmed gap. An M2 trigger
buys the set its one rewrite; the rewrite replaces the set only if, judged on
that same tree, it still fails with a confirmed gap of its own and reaches the
production modules the confirmed failure imported. A set the audit counted
(an M1/M2 true positive the audit agrees with) is rewritten exactly as
before.

Real git repositories, real pytest runs and the real
`_acceptance_audit_and_rewrite`; only `claude_p` and M1/M2 are stubbed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (CONTROL_TEST, _commit_fix, _repo, _st,
                                        _staging)
from tests.test_acceptance_set_audit import Workers, _run, _set

LABEL_BUGGY = "def label(n):\n    return str(n)\n"
# The original set: `add` (fixed on the judged tree) and `label` (not).
ORIGINAL = ("from calc import add\n"
            "from fmt import label\n\n"
            "def test_add_sums():\n    assert add(2, 3) == 5\n\n"
            "def test_label_marks():\n    assert label(5) == '#5'\n")
# Tests only the fixed path: fails at the own start, passes the judged tree.
ADD_ONLY = ("from calc import add\n\n"
            "def test_add_sums():\n    assert add(2, 3) == 5\n")
# Still fails the judged tree, but never reaches `fmt`.
ADD_PINNED = ("from calc import add\n\n"
              "def test_add_pinned():\n"
              "    assert add(2, 3) == 5 and add.__doc__ == 'sum'\n")
ADD_PINNED_LINE = "assert add(2, 3) == 5 and add.__doc__ == 'sum'"
# Reaches `label` through the public module that imports it: M2's rewrite.
THROUGH_API = ("from api import show\n\n"
               "def test_show_marks():\n    assert show(5) == '#5'\n")
needs_parser = pytest.mark.skipif(not HAS_TREESITTER,
                                  reason="no working tree-sitter parser")
M2 = [{"check": "M2", "file": "acc/test_defect_1.py", "symbol": "label",
       "module": "fmt.py"}]


@pytest.fixture(autouse=True)
def _fast(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield


def _world(leerie, tmp_path, monkeypatch, mech=M2):
    repo, _ = _repo(tmp_path)
    (repo / "fmt.py").write_text(LABEL_BUGGY)
    (repo / "api.py").write_text(
        "from fmt import label\n\n\ndef show(n):\n    return label(n)\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fmt and api")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    _commit_fix(staging)                    # `add` fixed, `label` not
    st.data["acceptance"] = {"validity_base": head,
                             "sets": [_set(st, 1, ORIGINAL)]}
    st.save()
    monkeypatch.setattr(leerie, "_acceptance_mechanical_findings",
                        lambda *a, **k: list(mech))
    return st, staging, _git(staging, "rev-parse", "HEAD")


def _rewrite(defect_text):
    def write(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_defect_r.py").write_text(defect_text)
        (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc2/test_defect_r.py", "kind": "defect",
             "cases": ["rewritten"], "failure_mode": "assertion"},
            {"path": "acc2/test_control_r.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    return write


def _failing():
    return [{"index": 1, "passed": False, "unmeasured": False,
             "failing_files": ["acc/test_defect_1.py"]}]


def _typed_in(kw, file, quote, word):
    """Every failing case named with `word` typed a `test_bug` quoting
    `file`."""
    import re
    cases = re.findall(r'"case": "([^"]+)"', kw["user_prompt"])
    return {"cases": [{
        "case": c, "verdict": "set_defect", "defect_kind": "test_bug",
        "test_quote": {"file": file, "quote": quote},
        "prod_quote": {"file": "", "quote": ""}, "task_quote": "",
        "failure_quote": "", "reason": "pins what no fix gives"}
        for c in cases if word in c]}


def _set1(st):
    return st.data["acceptance"]["sets"][0]


# --- the guard: a rewrite that loses the confirmed gap is not kept ------------

def test_a_rewrite_passing_the_tree_with_the_gap_keeps_the_original(
        leerie, tmp_path, monkeypatch):
    """#1490 set 2: every sample left the `label` failure uncounted, M2 fired,
    and the rewrite tests only the fixed path — it passes the tree that still
    has the gap. The original is kept and still gates the run."""
    st, staging, sha = _world(leerie, tmp_path, monkeypatch)
    w = Workers(rewrite=_rewrite(ADD_ONLY))
    final = _run(leerie, st, staging, sha, w, monkeypatch, final=_failing())
    assert len(w.of("acceptance_writer")) == 1
    s = _set1(st)
    rw = s["rewrite"]
    assert rw["triggers"] == ["mechanical"]
    assert (rw["outcome"], rw["reason"]) == ("kept_original",
                                             "lost_confirmed_gap")
    assert rw["rejected"]["lost"]["why"] == "passed"
    assert rw["rejected"]["lost"]["confirmed"] == [
        c["case"] for c in s["audit"]["failing_cases"]]
    assert any("label" in c for c in rw["rejected"]["lost"]["confirmed"])
    # The rewrite was judged on the same tree and passed there.
    assert rw["rejected"]["result"]["passed"] is True
    assert rw["rejected"]["set"]["defect_files"] == ["acc2/test_defect_r.py"]
    # The original's files and verdict stand; it is not broken, so it gates.
    assert s["defect_files"] == ["acc/test_defect_1.py"]
    assert s["dir"].endswith("set-1") and "original" not in rw
    assert not s.get("broken")
    assert not leerie._acceptance_set_broken(s)
    assert final == _failing() and rw["result"] == _failing()[0]
    assert s["rewrite_rounds"] == 1          # the one rewrite stays spent


@needs_parser
def test_a_rewrite_that_no_longer_reaches_the_gapped_module_is_not_kept(
        leerie, tmp_path, monkeypatch):
    """#1490 set 5: the rewrite still fails, with a confirmed gap of its own,
    but it no longer imports the module the confirmed failure exercised."""
    st, staging, sha = _world(leerie, tmp_path, monkeypatch)
    w = Workers(rewrite=_rewrite(ADD_PINNED))
    final = _run(leerie, st, staging, sha, w, monkeypatch, final=_failing())
    s = _set1(st)
    rw = s["rewrite"]
    assert rw["outcome"] == "kept_original"
    lost = rw["rejected"]["lost"]
    assert lost["why"] == "unreached" and lost["unreached"] == ["fmt.py"]
    assert rw["rejected"]["result"]["passed"] is False
    assert rw["rejected"]["audit"]["failing_cases"]   # it was re-audited
    assert s["defect_files"] == ["acc/test_defect_1.py"]
    assert not s.get("broken") and final == _failing()


def test_a_rewrite_whose_failures_are_all_the_sets_own_keeps_the_original(
        leerie, tmp_path, monkeypatch):
    """The rewrite fails only on cases its re-audit types `set_defect`: it
    would be marked broken, and the original's confirmed gap would stop
    gating. The original is kept instead, and not broken."""
    st, staging, sha = _world(leerie, tmp_path, monkeypatch)

    def audit(kw, n):
        if "acc2/test_defect_r.py" in kw["user_prompt"]:
            return _typed_in(kw, "acc2/test_defect_r.py", ADD_PINNED_LINE,
                             "pinned")
        return {"cases": []}
    w = Workers(audit=audit, rewrite=_rewrite(ADD_PINNED))
    final = _run(leerie, st, staging, sha, w, monkeypatch, final=_failing())
    s = _set1(st)
    rw = s["rewrite"]
    assert rw["outcome"] == "kept_original"
    assert rw["rejected"]["lost"]["why"] == "no_confirmed_gap"
    assert rw["rejected"]["audit"]["findings"]
    # The original's own audit is the set's record again.
    assert s["audit"]["findings"] == []
    assert s["defect_files"] == ["acc/test_defect_1.py"]
    assert not s.get("broken") and final == _failing()


# --- no regression ------------------------------------------------------------

@needs_parser
def test_a_rewrite_reaching_the_gap_through_the_public_module_replaces(
        leerie, tmp_path, monkeypatch):
    """M2's own rewrite: the internal helper is tested through the public
    module that imports it. It still fails the tree with the gap, its
    failure is a confirmed gap, and `fmt` is reached through `api` — while
    `calc`, which the original file imports only for its passing case, is
    not required of it."""
    st, staging, sha = _world(leerie, tmp_path, monkeypatch)
    w = Workers(rewrite=_rewrite(THROUGH_API))
    final = _run(leerie, st, staging, sha, w, monkeypatch, final=_failing())
    s = _set1(st)
    rw = s["rewrite"]
    assert rw["outcome"] == "replaced" and "rejected" not in rw
    assert s["defect_files"] == ["acc2/test_defect_r.py"]
    assert rw["original"]["defect_files"] == ["acc/test_defect_1.py"]
    assert final[0]["passed"] is False and not s.get("broken")


def test_a_set_the_audit_counted_is_rewritten_even_when_the_rewrite_passes(
        leerie, tmp_path, monkeypatch):
    """An M1/M2 true positive the audit agrees with: every failing case is a
    counted finding, so nothing is confirmed and the rewrite replaces the
    set as before — even though it passes the judged tree."""
    st, staging, sha = _world(leerie, tmp_path, monkeypatch)

    def audit(kw, n):
        return _typed_in(kw, "acc/test_defect_1.py",
                         "assert label(5) == '#5'", "label")
    w = Workers(audit=audit, rewrite=_rewrite(ADD_ONLY))
    final = _run(leerie, st, staging, sha, w, monkeypatch, final=_failing())
    s = _set1(st)
    rw = s["rewrite"]
    assert rw["triggers"] == ["mechanical", "set_audit"]
    assert rw["outcome"] == "replaced" and "rejected" not in rw
    assert s["defect_files"] == ["acc2/test_defect_r.py"]
    assert final[0]["passed"] is True and not s.get("broken")


# --- the parts ----------------------------------------------------------------

def test_confirmed_gaps_leave_out_counted_and_independently_failing_cases(
        leerie):
    audit = {"samples": 3,
             "failing_cases": [{"case": "a", "file": "f1"},
                               {"case": "b", "file": "f1"},
                               {"case": "c", "file": "f2"},
                               {"case": "d", "file": "f3"}],
             "findings": [{"case": "a"}]}
    sur = [{"kind": "surrogate_witness",
            "failing_on_an_independent_fix": ["b", "f3"]}]
    assert [c["case"] for c in leerie._audit_confirmed_gaps(audit, [])] == [
        "b", "c", "d"]
    assert [c["case"] for c in leerie._audit_confirmed_gaps(audit, sur)] == [
        "c"]
    # M1/M2 contradict nothing.
    assert [c["case"] for c in leerie._audit_confirmed_gaps(
        audit, [{"kind": "mechanical", "findings": M2}])] == ["b", "c", "d"]
    # An audit with no sample confirms nothing.
    assert leerie._audit_confirmed_gaps({**audit, "samples": 0}, []) == []


def test_reach_follows_the_sets_own_files_and_the_import_graph(
        leerie, tmp_path):
    repo, _ = _repo(tmp_path)
    (repo / "fmt.py").write_text(LABEL_BUGGY)
    (repo / "api.py").write_text("from fmt import label\n")
    (repo / "web").mkdir()
    (repo / "web" / "core.ts").write_text("export const k = 1;\n")
    (repo / "web" / "entry.ts").write_text(
        "import { k } from './core';\nexport const e = k;\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "more")
    rev = _git(repo, "rev-parse", "HEAD")
    d = tmp_path / "set"
    (d / "acc").mkdir(parents=True)
    (d / "web").mkdir()
    (d / "acc" / "test_x.py").write_text("from acc.helper import h\n")
    (d / "acc" / "helper.py").write_text("from api import label as h\n")
    (d / "web" / "x.test.ts").write_text("import { h } from './helper';\n")
    (d / "web" / "helper.ts").write_text(
        "export { e as h } from './entry';\n")
    set_ = {"dir": str(d), "defect_files": ["acc/test_x.py",
                                            "web/x.test.ts"],
            "control_files": [],
            "support_files": ["acc/helper.py", "web/helper.ts"]}
    py = ["acc/test_x.py"]
    js = ["web/x.test.ts"]
    assert leerie._set_files_reach(repo, rev, set_, py,
                                   transitive=False) == {"api.py"}
    assert leerie._set_files_reach(repo, rev, set_, py,
                                   transitive=True) == {"api.py", "fmt.py"}
    assert leerie._set_files_reach(repo, rev, set_, js,
                                   transitive=False) == {"web/entry.ts"}
    assert leerie._set_files_reach(repo, rev, set_, js, transitive=True) == {
        "web/entry.ts", "web/core.ts"}


@needs_parser
def test_a_case_exercises_only_the_imports_its_own_code_reads(leerie):
    """The original's confirmed `label` case reads `label`, not `add`: only
    `from fmt import label` is what it exercises."""
    assert leerie._case_import_text(
        "acc/test_defect_1.py", ORIGINAL, "test_label_marks") == (
        "from fmt import label")
    assert leerie._case_import_text(
        "acc/test_defect_1.py", ORIGINAL, "test_add_sums") == (
        "from calc import add")
    js = ("import { a, b } from './m';\nimport * as ns from './n';\n"
          "import { c } from './o';\n"
          "it('uses a and ns', () => { expect(a(ns.k)).toBe(1); });\n"
          "it('uses c', () => { expect(c()).toBe(2); });\n")
    assert leerie._case_import_text("x.test.ts", js, "uses a and ns") == (
        "import { a, b } from './m';\nimport * as ns from './n';")
    assert leerie._case_import_text("x.test.ts", js, "missing") is None


@needs_parser
def test_a_word_in_a_title_is_not_a_read_import(leerie):
    """A case titled with an imported name it never calls does not exercise
    that import: only identifiers count, never a string's words."""
    js = ("import { label } from './fmt';\nimport { add } from './calc';\n"
          "it('label is left alone', () => { expect(add(2, 3)).toBe(5); });\n")
    assert leerie._case_import_text("x.test.ts", js,
                                    "label is left alone") == (
        "import { add } from './calc';")


def test_an_unmeasured_rewrite_has_not_kept_the_gap(leerie, tmp_path):
    """No verdict on the commit is no proof the gap is still caught."""
    audit = {"samples": 3, "findings": [],
             "failing_cases": [{"case": "acc/t.py :: t", "file": "acc/t.py"}]}
    lost = leerie._rewrite_lost_gap(
        tmp_path, "HEAD", {"dir": str(tmp_path)}, audit, [],
        {"dir": str(tmp_path)}, {"passed": False, "unmeasured": True}, None)
    assert lost == {"why": "unmeasured", "confirmed": ["acc/t.py :: t"]}


def test_an_audit_with_no_sample_confirms_nothing_to_keep(leerie, tmp_path):
    """An audit that took no sample confirms no gap: the rewrite is judged as
    before, whatever its verdict."""
    audit = {"samples": 0, "findings": [],
             "failing_cases": [{"case": "acc/t.py :: t", "file": "acc/t.py"}]}
    for result in ({"passed": True}, {"passed": False, "unmeasured": True}):
        assert leerie._rewrite_lost_gap(
            tmp_path, "HEAD", {"dir": str(tmp_path)}, audit, [],
            {"dir": str(tmp_path)}, result, None) is None
