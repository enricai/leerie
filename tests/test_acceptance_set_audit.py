"""Stage 2b of the held-out acceptance sets (DESIGN §8 *A set that keeps
failing is audited, and rewritten once*, *The writer gets one more try when
nothing fails at the own start*, *Prisma repositories get a real
database*): the control-case validity rule, the writer's own-start retry,
the c+ set audit with code-verified quotes and a 3-sample union, the M1/M2
mechanical checks, the surrogate witness, the one rewrite with its guards,
the `broken` type, and the throwaway-database plumbing for Prisma repos.

Real git repos and a real pytest command throughout; only `claude_p` (and,
where named, a subprocess boundary) is stubbed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import types
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (BUGGY, CONTROL_TEST, DEFECT_TEST,
                                        FIXED, NONDISCRIMINATING, _caps,
                                        _commit_fix, _repo, _st, _staging)
from tests.conftest import fake_run_dir, fake_state_root
from tests.conftest import HAS_TREESITTER

MODELS = {"acceptance_writer": "sonnet", "conformer": "sonnet",
          "set_auditor": "sonnet", "surrogate_fixer": "sonnet"}
EFFORTS = {"acceptance_writer": "medium", "conformer": "low",
           "set_auditor": "medium", "surrogate_fixer": "medium"}
# A defect case no correct fix passes: it pins an internal name.
OVERSPECIFIED = ("from calc import add\n\n"
                 "def test_add_sums():\n"
                 "    assert add(2, 3) == 5 and add.__name__ == 'plus_impl'\n")
OVERSPECIFIED_LINE = "assert add(2, 3) == 5 and add.__name__ == 'plus_impl'"


@pytest.fixture(autouse=True)
def _fast(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield


def _set(st, k, defect_text, *, control=True):
    d = st.run_dir / "acceptance" / f"set-{k}"
    (d / "acc").mkdir(parents=True)
    (d / "acc" / f"test_defect_{k}.py").write_text(defect_text)
    s = {"index": k, "valid": True, "dir": str(d),
         "defect_files": [f"acc/test_defect_{k}.py"], "control_files": [],
         "support_files": [],
         "cases": {f"acc/test_defect_{k}.py": [f"case from set {k}"]},
         "modes": {}, "base_failing_cases": {}}
    if control:
        (d / "acc" / f"test_control_{k}.py").write_text(CONTROL_TEST)
        s["control_files"] = [f"acc/test_control_{k}.py"]
        s["cases"][f"acc/test_control_{k}.py"] = ["control"]
    return s


def _setup(leerie, tmp_path, defect_text):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    _commit_fix(staging)
    s1 = _set(st, 1, defect_text)
    st.data["acceptance"] = {"validity_base": head, "sets": [s1]}
    st.save()
    sha = _git(staging, "rev-parse", "HEAD")
    return repo, head, st, staging, sha


def _failing(idx=1):
    return [{"index": idx, "passed": False, "unmeasured": False,
             "failing_files": [f"acc/test_defect_{idx}.py"]}]


def _cases_in(prompt: str) -> list[str]:
    return re.findall(r'"case": "([^"]+)"', prompt)


class Workers:
    """A `claude_p` stand-in dispatching on schema_key; every call kept."""

    def __init__(self, *, audit=None, rewrite=None, surrogate=None,
                 conformer=None):
        self.calls: list[dict] = []
        self.audit = audit or (lambda kw, n: {"cases": []})
        self.rewrite = rewrite
        self.surrogate = surrogate
        self.conformer = conformer
        self.audit_n = 0

    async def __call__(self, **kw):
        kw = dict(kw)
        kw["_files_at_call"] = sorted(
            str(p.relative_to(kw["cwd"])) for p in Path(kw["cwd"]).rglob("*")
            if p.is_file() and ".git" not in p.parts
            and "__pycache__" not in p.parts)
        self.calls.append(kw)
        key = kw["schema_key"]
        if key == "set_auditor":
            self.audit_n += 1
            return self.audit(kw, self.audit_n)
        if key == "acceptance_writer":
            return self.rewrite(kw)
        if key == "surrogate_fixer":
            return self.surrogate(kw)
        if key == "conformer":
            if self.conformer:
                self.conformer(Path(kw["cwd"]))
            return {}
        raise AssertionError(key)

    def of(self, key):
        return [c for c in self.calls if c["schema_key"] == key]


def _typed(kw, *, quote=OVERSPECIFIED_LINE, file="acc/test_defect_1.py"):
    return {"cases": [{
        "case": c, "verdict": "set_defect", "defect_kind": "test_bug",
        "test_quote": {"file": file, "quote": quote},
        "prod_quote": {"file": "", "quote": ""}, "task_quote": "",
        "failure_quote": "", "reason": "pins an internal name"}
        for c in _cases_in(kw["user_prompt"]) if "defect" in c]}


def _good_rewrite(kw):
    wt = Path(kw["cwd"])
    (wt / "acc2").mkdir(exist_ok=True)
    (wt / "acc2" / "test_defect_r.py").write_text(DEFECT_TEST)
    (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
    return {"files": [
        {"path": "acc2/test_defect_r.py", "kind": "defect",
         "cases": ["sums through add"], "failure_mode": "assertion"},
        {"path": "acc2/test_control_r.py", "kind": "control",
         "cases": ["zero"], "failure_mode": "assertion"}]}


def _run(leerie, st, staging, sha, workers, monkeypatch, final=None,
         witness=True):
    monkeypatch.setattr(leerie, "claude_p", workers)
    return asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging),
        final or _failing(), sha, witness=witness))


async def _audit_on_rev(leerie, st, caps, models, efforts, rev, set_,
                        label):
    """One set's audit on `rev`, in that commit's reader checkout, as
    `_acceptance_audit_and_rewrite` makes it."""
    async with leerie._acceptance_reader_trees(st, caps) as tree_of:
        return await leerie._acceptance_audit_on_rev(
            st, caps, models, efforts, tree_of, rev, set_, label,
            tree_note=leerie.ACCEPTANCE_AUDIT_TREE_AFTER_REPAIR)


# --- validity: a set needs a passing control ---------------------------------

def test_a_set_without_a_control_is_not_valid(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)

    async def writer(**kw):
        (Path(kw["cwd"]) / "acc").mkdir()
        (Path(kw["cwd"]) / "acc" / "test_defect_1.py").write_text(DEFECT_TEST)
        return {"files": [{"path": "acc/test_defect_1.py", "kind": "defect",
                           "cases": ["sums"], "failure_mode": "assertion"}]}
    monkeypatch.setattr(leerie, "claude_p", writer)
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))
    assert res["valid"] is False
    assert res["reason"] == "no control file passes on the validity base"


# --- the writer's one own-start retry ----------------------------------------

def _two_round_writer(texts):
    calls = []

    async def writer(**kw):
        calls.append(kw)
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir(exist_ok=True)
        (wt / "acc" / "test_defect_1.py").write_text(texts[len(calls) - 1])
        (wt / "acc" / "test_control_1.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc/test_defect_1.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc/test_control_1.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    return writer, calls


def test_a_set_whose_defect_passes_at_own_start_gets_one_retry(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    writer, calls = _two_round_writer([NONDISCRIMINATING, DEFECT_TEST])
    monkeypatch.setattr(leerie, "claude_p", writer)
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))
    assert len(calls) == 2
    assert calls[1]["sid"] == "acceptance-1-r1"
    note = calls[1]["user_prompt"]
    # The original payload, then the runner's per-case result.
    assert note.index("TASK:") < note.index("No defect case failed")
    assert "acc/test_defect_1.py: " in note and "passed" in note
    assert res["valid"] is True and res["own_start_rewrite"] is True
    assert res["defect_files"] == ["acc/test_defect_1.py"]


@pytest.mark.covers("cap:acceptance_rewrite_rounds")
def test_the_retry_is_bounded_by_the_rewrite_cap(leerie, tmp_path,
                                                 monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    writer, calls = _two_round_writer([NONDISCRIMINATING, DEFECT_TEST])
    monkeypatch.setattr(leerie, "claude_p", writer)
    caps = _caps(leerie, 1)
    caps["acceptance_rewrite_rounds"] = 0
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, caps, MODELS, EFFORTS, head))
    assert len(calls) == 1
    assert res["valid"] is False and "no_defect_fails" not in res


@pytest.mark.covers("cap:acceptance_rewrite_rounds")
def test_a_still_passing_retry_discards_the_set(leerie, tmp_path,
                                                monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    writer, calls = _two_round_writer([NONDISCRIMINATING, NONDISCRIMINATING])
    monkeypatch.setattr(leerie, "claude_p", writer)
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))
    assert len(calls) == 2 and res["valid"] is False
    # Code's own verdict, from the runner's per-case report (DESIGN §8 *A
    # task that points at a report is bounded by the report's own
    # scenarios*): the defect no longer reproduces here.
    assert res["reason"] == "fixed_on_head_by_execution"


def test_a_first_pass_with_no_failing_defect_is_not_fixed_on_head(
        leerie, tmp_path, monkeypatch):
    """Anti-vacuity: without the retry (cap 0) nothing has been shown to the
    writer, so code does not claim the defect is fixed on HEAD."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    writer, calls = _two_round_writer([NONDISCRIMINATING])
    monkeypatch.setattr(leerie, "claude_p", writer)
    caps = _caps(leerie, 1)
    caps["acceptance_rewrite_rounds"] = 0
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, caps, MODELS, EFFORTS, head))
    assert res["reason"] == "no defect file fails on the validity base"


def test_a_valid_set_carries_the_scope_judge_inputs(leerie, tmp_path,
                                                    monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    writer, _calls = _two_round_writer([DEFECT_TEST])
    monkeypatch.setattr(leerie, "claude_p", writer)
    res = asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))
    assert res["valid"] is True
    rel = "acc/test_defect_1.py"
    status = res["base_case_status"][rel]
    assert set(res["base_failing_cases"][rel]) <= set(status)
    assert all(status[c] == "failed" for c in res["base_failing_cases"][rel])
    assert set(res["base_failure_messages"][rel]) <= set(
        res["base_failing_cases"][rel])


# --- quote verification ------------------------------------------------------

def test_quotes_are_checked_against_the_files_they_name(leerie, tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    set_texts = {"acc/test_defect_1.py": OVERSPECIFIED}
    v = leerie._verify_set_audit_case
    ok = {"case": "c", "defect_kind": "test_bug",
          "test_quote": {"file": "acc/test_defect_1.py",
                         "quote": "  assert add(2, 3) == 5 and\n add.__name__"}}
    assert v(ok, set_texts=set_texts, tree=tmp_path, task_text="",
             messages={}) == []
    # Not in the set file it names, too short, or naming another file.
    for tq in ({"file": "acc/test_defect_1.py", "quote": "assert add(9, 9)"},
               {"file": "acc/test_defect_1.py", "quote": "add(2, 3)"},
               {"file": "calc.py", "quote": "return a - b of add"}):
        assert v({**ok, "test_quote": tq}, set_texts=set_texts,
                 tree=tmp_path, task_text="", messages={}) == ["test_quote"]
    coupling = {**ok, "defect_kind": "coupling",
                "prod_quote": {"file": "calc.py", "quote": "return a - b"}}
    assert v(coupling, set_texts=set_texts, tree=tmp_path, task_text="",
             messages={}) == []
    # A production quote may not be taken from a set file.
    bad = {**coupling, "prod_quote": {"file": "acc/test_defect_1.py",
                                      "quote": OVERSPECIFIED_LINE}}
    assert v(bad, set_texts=set_texts, tree=tmp_path, task_text="",
             messages={}) == ["prod_quote"]
    env = {**ok, "defect_kind": "environment",
           "failure_quote": "connection refused to 127.0.0.1"}
    assert v(env, set_texts=set_texts, tree=tmp_path, task_text="",
             messages={"c": "E   connection refused to 127.0.0.1:5432"}) == []
    assert v(env, set_texts=set_texts, tree=tmp_path, task_text="",
             messages={"c": "AssertionError"}) == ["failure_quote"]


# --- the audit: three samples, union, quotes verified -------------------------

def test_the_audit_is_the_union_of_three_verified_samples(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def audit(kw, n):
        # Sample 1 finds nothing, sample 2 types the case with a quote that
        # is not in the set, sample 3 types it correctly.
        if n == 1:
            return {"cases": []}
        if n == 2:
            return _typed(kw, quote="assert something_else() == 'x'")
        return _typed(kw)
    w = Workers(audit=audit)
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(leerie, 
        st, _caps(leerie, 1), MODELS, EFFORTS, sha,
        st.data["acceptance"]["sets"][0], "a1"))
    assert len(w.of("set_auditor")) == 3
    assert res["samples"] == 3
    (f,) = res["findings"]
    assert f["sample"] == 3 and f["defect_kind"] == "test_bug"
    assert res["kinds"] == ["test_bug"]
    # Per sample, only verified kinds: sample 2's quote is not in the set.
    assert res["sample_kinds"] == [[], [], ["test_bug"]]
    prompt = w.of("set_auditor")[0]["user_prompt"]
    # The payload, in order: the harness section, the task, the failing
    # case with the runner's failure message.
    assert prompt.index("REPOSITORY TEST HARNESS") < prompt.index("TASK:")
    assert "test_add_sums" in _cases_in(prompt)[0]
    assert '"file": "acc/test_defect_1.py"' in prompt
    assert "plus_impl" in prompt          # the failure message reached it
    call = w.of("set_auditor")[0]
    assert call["allowed_tools"] == leerie.TREE_READER_TOOLS
    assert call["autonomous"] is False
    assert "acc/test_defect_1.py" in call["_files_at_call"]
    # Nothing of the set reached staging.
    assert not (staging / "acc").exists()


def test_each_sample_keeps_its_own_kinds_beyond_the_union(
        leerie, tmp_path, monkeypatch):
    """The delivery re-drive's escalation gate counts a majority of
    samples: a case the union already holds still counts in a later
    sample's kinds."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    w = Workers(audit=lambda kw, n: {"cases": []} if n == 2 else _typed(kw))
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(leerie, 
        st, _caps(leerie, 1), MODELS, EFFORTS, sha,
        st.data["acceptance"]["sets"][0], "a1"))
    (f,) = res["findings"]
    assert f["sample"] == 1
    assert res["sample_kinds"] == [["test_bug"], [], ["test_bug"]]
    assert leerie._redrive_audit_blocks({"audit": res}) is False


@pytest.mark.covers("cap:set_audit_samples")
def test_the_sample_count_follows_the_cap(leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    w = Workers()
    monkeypatch.setattr(leerie, "claude_p", w)
    caps = _caps(leerie, 1)
    caps["set_audit_samples"] = 2
    asyncio.run(_audit_on_rev(leerie, 
        st, caps, MODELS, EFFORTS, sha, st.data["acceptance"]["sets"][0],
        "a1"))
    assert len(w.of("set_auditor")) == 2


# --- the rewrite --------------------------------------------------------------

def test_an_audited_set_is_rewritten_once_at_own_start_and_judged_again(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=_good_rewrite)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    (rw,) = w.of("acceptance_writer")
    # At the own start, with the original set's files back in place.
    assert "acc/test_defect_1.py" in rw["_files_at_call"]
    assert rw["sid"] == "acceptance-rewrite-1"
    note = rw["user_prompt"]
    assert note.index("TASK:") < note.index("NOTE FROM ORCHESTRATOR (typed)")
    assert OVERSPECIFIED_LINE in note
    assert leerie._REWRITE_TAIL_TYPED in note
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["triggers"] == ["set_audit"]
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["defect_files"] == ["acc2/test_defect_r.py"]
    assert s["rewrite"]["original"]["defect_files"] == ["acc/test_defect_1.py"]
    assert s["rewrite_rounds"] == 1 and not s.get("broken")
    # The rewritten set is judged again and passes. Its result carries more
    # than the verdict (a discovery record, among others), so the verdict
    # fields are asserted by value rather than the whole dict by equality.
    (r,) = final
    assert (r["index"], r["passed"], r["unmeasured"], r["failing_files"]) \
        == (1, True, False, [])
    # The re-judgement reran the REWRITTEN set's held case, not the original
    # one, and every round finished clean (DESIGN §8 *A held case that fails
    # again*, rule 2).
    d = r["discovery"]
    assert d["files"] == ["acc2/test_defect_r.py"]
    assert d["found"] == [] and d["incomplete"] is False
    assert d["repeats_run"] == d["repeats_required"] > 0
    # No surrogate when the audit already fired.
    assert w.of("surrogate_fixer") == []


def test_an_empty_rewrite_is_asked_once_more_then_the_original_is_kept(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def empty(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
        return {"files": [{"path": "acc2/test_control_r.py",
                           "kind": "control", "cases": ["zero"],
                           "failure_mode": "assertion"}]}
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=empty)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    rws = w.of("acceptance_writer")
    assert [c["sid"] for c in rws] == ["acceptance-rewrite-1",
                                      "acceptance-rewrite-1-a2"]
    assert rws[0]["user_prompt"] == rws[1]["user_prompt"]   # identical
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["outcome"] == "kept_original"
    assert s["rewrite"]["retried_empty"] is True
    assert s["defect_files"] == ["acc/test_defect_1.py"]    # never dropped
    # Typed broken by the audit, and its rewrite was not kept.
    assert s["broken"] is True
    assert final == _failing()


def test_a_rewrite_that_was_not_measured_says_so_and_keeps_the_original(
        leerie, tmp_path, monkeypatch, capsys):
    """Not "declared no defect file": the writer never answered (#1281)."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def died(kw):
        raise leerie.WorkerError("no result event")
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=died)
    _run(leerie, st, staging, sha, w, monkeypatch)
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["outcome"] == "kept_original"
    assert s["rewrite"]["reason"] == "WorkerError: no result event"
    assert s["defect_files"] == ["acc/test_defect_1.py"]
    out = capsys.readouterr().out
    assert "was not measured (WorkerError: no result event)" in out
    assert "declared no defect file" not in out


def test_a_rewrite_that_still_fails_and_is_retyped_is_broken(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def still_bad(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_defect_r.py").write_text(OVERSPECIFIED)
        (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc2/test_defect_r.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc2/test_control_r.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}

    def audit(kw, n):
        f = ("acc2/test_defect_r.py" if "acc2/test_defect_r.py"
             in kw["user_prompt"] else "acc/test_defect_1.py")
        return _typed(kw, file=f)
    w = Workers(audit=audit, rewrite=still_bad)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["broken"] is True
    assert len(w.of("set_auditor")) == 6        # audit + re-audit, 3 each
    assert final[0]["passed"] is False
    assert len(w.of("acceptance_writer")) == 1  # never chased again


@pytest.mark.covers("cap:acceptance_rewrite_rounds")
def test_a_set_at_the_rewrite_cap_is_left_alone(leerie, tmp_path,
                                                monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    st.data["acceptance"]["sets"][0]["rewrite_rounds"] = 1
    w = Workers()
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    assert w.calls == [] and final == _failing()


def test_a_resumed_rewrite_reuses_its_recorded_verdict(leerie, tmp_path,
                                                       monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    done = {"index": 1, "passed": True, "unmeasured": False,
            "failing_files": [], "sha": sha}
    st.data["acceptance"]["sets"][0].update(
        rewrite_rounds=1, rewrite={"outcome": "replaced", "result": done})
    w = Workers()
    assert _run(leerie, st, staging, sha, w, monkeypatch) == [done]
    assert w.calls == []


# --- identical assertions get one verdict (DESIGN §8) --------------------------

# Set 2 holds set 1's assertion under another test name (barnacle 7cc87f9a:
# "dollar signs" vs "template interpolation characters").
OVERSPECIFIED_2 = OVERSPECIFIED.replace("test_add_sums", "test_add_totals")


def _two_sets(leerie, tmp_path):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    st.data["acceptance"]["sets"].append(_set(st, 2, OVERSPECIFIED_2))
    st.save()
    return st, staging, sha


@pytest.mark.parametrize("set2_typed", [False, True])
def test_identical_assertions_across_sets_get_one_verdict(
        leerie, tmp_path, monkeypatch, set2_typed):
    """Set 1's audit types the assertion `set_defect`, set 2's (the same
    assertion, another test name) `implementation_gap`: the case is kept —
    set 1 is not rewritten or marked broken — and the conflict is recorded.
    When set 2's audit agrees, set 1 is rewritten as before."""
    st, staging, sha = _two_sets(leerie, tmp_path)

    def audit(kw, n):
        if "acc/test_defect_2.py" in kw["user_prompt"] and not set2_typed:
            return {"cases": []}
        f = ("acc/test_defect_2.py" if "acc/test_defect_2.py"
             in kw["user_prompt"] else "acc/test_defect_1.py")
        return _typed(kw, file=f)
    w = Workers(audit=audit, rewrite=_good_rewrite,
                surrogate=lambda kw: {"summary": "", "files_changed": []})
    _run(leerie, st, staging, sha, w, monkeypatch,
         final=_failing(1) + _failing(2))
    s1, s2 = st.data["acceptance"]["sets"]
    # Both sets are audited before either is acted on.
    first_writer = next((i for i, c in enumerate(w.calls)
                         if c["schema_key"] == "acceptance_writer"), None)
    audited = [i for i, c in enumerate(w.calls)
               if c["schema_key"] == "set_auditor"]
    assert len(audited) >= 6
    if first_writer is not None:
        assert audited[5] < first_writer
    k1 = next(iter(s1["audit"]["case_keys"].values()))
    k2 = next(iter(s2["audit"]["case_keys"].values()))
    assert k1["key"] == k2["key"]
    assert "add.__name__ == 'plus_impl'" in k1["assertion"]
    if set2_typed:
        assert [c["sid"] for c in w.of("acceptance_writer")][0] == \
            "acceptance-rewrite-1"
        assert not st.data["acceptance"].get("audit_conflicts")
        return
    assert w.of("acceptance_writer") == []
    assert "rewrite" not in s1 and not s1.get("broken")
    assert s1["audit"]["findings"] == []
    assert len(s1["audit"]["reconciled"]) == 1
    (conflict,) = st.data["acceptance"]["audit_conflicts"]
    assert conflict["kept"] == "implementation_gap"
    assert sorted((r["set"], r["verdict"]) for r in conflict["cases"]) == [
        (1, "set_defect"), (2, "implementation_gap")]


def test_the_assertion_key_reads_the_case_block_and_its_target(leerie,
                                                               tmp_path):
    """JS: the case is found by the longest `it` title its ID ends with;
    the key is its assertions plus the modules the file imports — the same
    assertion against another module is another key."""
    graph = {"files": {"src/lib/random.ts", "src/lib/other.ts"},
             "aliases": {"@/": "src/"}}

    def set_with(name, title, module):
        d = tmp_path / name
        (d / "src").mkdir(parents=True)
        (d / "src" / "p.test.ts").write_text(
            f'import {{ gen }} from "@/lib/{module}";\n'
            'describe("policy", () => {\n'
            '  it("every value has 8 characters", () => {\n'
            '    expect(samples().filter((p) => p.length < 8)).toEqual([]);\n'
            '  });\n'
            f'  it("{title}", () => {{\n'
            '    expect(samples().filter((p) => /[\\s$]/.test(p)))'
            '.toEqual([]);\n'
            '  });\n});\n')
        return {"dir": str(d), "defect_files": ["src/p.test.ts"]}
    a = leerie._audit_case_key(
        set_with("a", "no value contains whitespace or dollar signs",
                 "random"), "src/p.test.ts",
        "src/p.test.ts :: policy no value contains whitespace or dollar "
        "signs", graph)
    b = leerie._audit_case_key(
        set_with("b", "no value contains template interpolation", "random"),
        "src/p.test.ts",
        "src/p.test.ts :: policy no value contains template interpolation",
        graph)
    c = leerie._audit_case_key(
        set_with("c", "no value contains template interpolation", "other"),
        "src/p.test.ts",
        "src/p.test.ts :: policy no value contains template interpolation",
        graph)
    assert a["key"] == b["key"] and a["target"] == ["src/lib/random.ts"]
    assert "p.length < 8" not in a["assertion"]
    assert c["key"] != a["key"]
    assert leerie._audit_case_key(
        set_with("d", "x", "random"), "src/p.test.ts",
        "src/p.test.ts :: policy nothing like it", graph) is None


def test_reconcile_withdraws_only_a_conflicting_set_defect(leerie):
    k = {"key": "k1", "assertion": "assert x", "target": []}
    other = {"key": "k2", "assertion": "assert y", "target": []}
    audits = {
        1: {"findings": [{"case": "a", "defect_kind": "test_bug"},
                         {"case": "b", "defect_kind": "coupling"}],
            "verdicts": {"a": "set_defect", "b": "set_defect"},
            "case_keys": {"a": k, "b": other}},
        5: {"findings": [], "verdicts": {"z": "implementation_gap"},
            "case_keys": {"z": k}}}
    (c,) = leerie._reconcile_audit_verdicts(audits)
    assert c["key"] == "k1" and c["kept"] == "implementation_gap"
    assert [f["case"] for f in audits[1]["findings"]] == ["b"]
    assert audits[1]["kinds"] == ["coupling"]
    assert audits[1]["reconciled"] == ["a"]
    # Agreement is not a conflict.
    audits[5]["verdicts"]["z"] = "set_defect"
    audits[1]["findings"].append({"case": "a", "defect_kind": "test_bug"})
    assert leerie._reconcile_audit_verdicts(audits) == []


# --- a failure in the set's own harness (DESIGN §8 *A failure in the set's own
# harness is the set's*) --------------------------------------------------------

# A defect case whose assertion holds on the fixed tree, but whose fixture
# raises in teardown after it: a correct change fails it.
HARNESS_LINE = "raise RuntimeError('the fake is still armed after the case')"
HARNESS_ERROR = "RuntimeError: the fake is still armed after the case"
HARNESS = ("import pytest\nfrom calc import add\n\n\n"
           "@pytest.fixture\ndef leftover():\n    yield\n"
           f"    {HARNESS_LINE}\n\n\n"
           "def test_add_sums(leftover):\n    assert add(2, 3) == 5\n")
HARNESS_2 = HARNESS.replace("test_add_sums", "test_add_totals")


def _harness_typed(kw, *, file="acc/test_defect_1.py", origin="set_harness",
                   test_quote=HARNESS_LINE, failure_quote=HARNESS_ERROR):
    # The sample's verdict is the default: the origin alone decides.
    return {"cases": [{
        "case": c, "verdict": "implementation_gap",
        "failure_origin": origin, "defect_kind": "none",
        "test_quote": {"file": file, "quote": test_quote},
        "prod_quote": {"file": "", "quote": ""}, "task_quote": "",
        "failure_quote": failure_quote,
        "reason": "the fixture raises after the assertion passed"}
        for c in _cases_in(kw["user_prompt"]) if "defect" in c]}


def test_a_failure_in_the_sets_own_harness_is_a_set_defect(
        leerie, tmp_path, monkeypatch):
    """The case's assertion passes on the fixed tree; the set's fixture
    raises in teardown. Every sample says `implementation_gap` but types the
    origin `set_harness` with checked quotes: code counts it a
    `harness_failure`, recorded `set_harness`."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, HARNESS)
    w = Workers(audit=lambda kw, n: _harness_typed(kw))
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(leerie, 
        st, _caps(leerie, 1), MODELS, EFFORTS, sha,
        st.data["acceptance"]["sets"][0], "a1"))
    (case,) = [c["case"] for c in res["failing_cases"]]
    assert case.endswith("test_add_sums")
    # The real runner's message names the teardown and the harness error.
    prompt = w.of("set_auditor")[0]["user_prompt"]
    assert "failed on teardown" in prompt and HARNESS_ERROR in prompt
    (f,) = res["findings"]
    assert (f["case"], f["defect_kind"], f["sample"]) == (
        case, "harness_failure", 1)
    assert f["test_quote"] == {"file": "acc/test_defect_1.py",
                               "quote": HARNESS_LINE}
    assert f["failure_quote"] == HARNESS_ERROR
    assert res["kinds"] == ["harness_failure"]
    assert res["sample_kinds"] == [["harness_failure"]] * 3
    assert res["verdicts"] == {case: "set_harness"}


def test_a_harness_finding_outranks_an_earlier_samples_other_kind(
        leerie, tmp_path, monkeypatch):
    """Sample 1 types the case `test_bug` (quote checks), sample 2 finds it
    in the set's harness: the union holds sample 2's `harness_failure`, so
    the verdict is `set_harness`, never a reconcilable `set_defect`; a
    third sample's other kind does not displace it."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, HARNESS)

    def audit(kw, n):
        if n == 2:
            return _harness_typed(kw)
        return _typed(kw, quote="assert add(2, 3) == 5")
    w = Workers(audit=audit)
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(leerie, 
        st, _caps(leerie, 1), MODELS, EFFORTS, sha,
        st.data["acceptance"]["sets"][0], "a1"))
    (case,) = [c["case"] for c in res["failing_cases"]]
    (f,) = res["findings"]
    assert (f["defect_kind"], f["sample"]) == ("harness_failure", 2)
    assert res["verdicts"] == {case: "set_harness"}
    assert res["sample_kinds"] == [["test_bug"], ["harness_failure"],
                                   ["test_bug"]]


@pytest.mark.parametrize("variant", ["failure_quote_absent",
                                     "test_quote_absent", "origin_case"])
def test_a_harness_origin_counts_only_with_checked_quotes(
        leerie, tmp_path, monkeypatch, variant):
    """A `set_harness` origin whose harness line is not in the set, or whose
    error is not in the case's failure message, counts for nothing; nor do
    the same quotes under origin `case`."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, HARNESS)
    kw_ = {"failure_quote_absent": {"failure_quote":
                                    "ValueError: some other error text"},
           "test_quote_absent": {"test_quote":
                                 "raise RuntimeError('a line not in the set')"},
           "origin_case": {"origin": "case"}}[variant]
    w = Workers(audit=lambda kw, n: _harness_typed(kw, **kw_))
    monkeypatch.setattr(leerie, "claude_p", w)
    res = asyncio.run(_audit_on_rev(leerie, 
        st, _caps(leerie, 1), MODELS, EFFORTS, sha,
        st.data["acceptance"]["sets"][0], "a1"))
    (case,) = [c["case"] for c in res["failing_cases"]]
    assert res["findings"] == [] and res["kinds"] == []
    assert res["sample_kinds"] == [[], [], []]
    assert res["verdicts"] == {case: "implementation_gap"}


def test_a_set_failing_in_its_harness_is_rewritten_then_broken(
        leerie, tmp_path, monkeypatch):
    """The harness finding triggers the one rewrite at own start, its note
    naming the harness line and the harness instruction; a rewrite that
    keeps the same harness and is typed so again marks the set broken, so it
    no longer holds the run unconverged."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, HARNESS)

    def same_harness(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_defect_r.py").write_text(HARNESS)
        (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc2/test_defect_r.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc2/test_control_r.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}

    def audit(kw, n):
        f = ("acc2/test_defect_r.py" if "acc2/test_defect_r.py"
             in kw["user_prompt"] else "acc/test_defect_1.py")
        return _harness_typed(kw, file=f)
    w = Workers(audit=audit, rewrite=same_harness)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["triggers"] == ["set_audit"]
    (rw,) = w.of("acceptance_writer")
    note = rw["user_prompt"]
    assert HARNESS_LINE in note and HARNESS_ERROR in note
    assert leerie._REWRITE_TAIL_HARNESS in note
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["defect_files"] == ["acc2/test_defect_r.py"]
    assert s["audit"]["kinds"] == ["harness_failure"]
    assert s["broken"] is True
    assert leerie._acceptance_set_broken(s) is True
    assert final[0]["passed"] is False
    assert w.of("surrogate_fixer") == []


def test_identical_assertions_never_withdraw_a_harness_finding(
        leerie, tmp_path, monkeypatch):
    """Set 2 holds the identical assertion and its audit types it a plain
    `implementation_gap`: set 1's harness finding stands — its fault is
    outside the assertion — no conflict is recorded, and set 1 is
    rewritten."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, HARNESS)
    st.data["acceptance"]["sets"].append(_set(st, 2, HARNESS_2))
    st.save()

    def audit(kw, n):
        if "acc/test_defect_2.py" in kw["user_prompt"]:
            return _harness_typed(kw, file="acc/test_defect_2.py",
                                  origin="case")
        return _harness_typed(kw)
    w = Workers(audit=audit, rewrite=_good_rewrite,
                surrogate=lambda kw: {"summary": "", "files_changed": []})
    _run(leerie, st, staging, sha, w, monkeypatch,
         final=_failing(1) + _failing(2))
    s1, s2 = st.data["acceptance"]["sets"]
    k1 = next(iter(s1["audit"]["case_keys"].values()))
    k2 = next(iter(s2["audit"]["case_keys"].values()))
    assert k1["key"] == k2["key"]
    assert "assert add(2, 3) == 5" in k1["assertion"]
    assert list(s1["audit"]["verdicts"].values()) == ["set_harness"]
    assert list(s2["audit"]["verdicts"].values()) == ["implementation_gap"]
    assert not st.data["acceptance"].get("audit_conflicts")
    assert [f["defect_kind"] for f in s1["audit"]["findings"]] == [
        "harness_failure"]
    assert "reconciled" not in s1["audit"]
    assert s1["rewrite"]["triggers"] == ["set_audit"]
    assert [c["sid"] for c in w.of("acceptance_writer")][0] == \
        "acceptance-rewrite-1"


# --- M1/M2 and the surrogate witness ------------------------------------------

def test_mechanical_findings_trigger_a_rewrite_without_a_surrogate(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    finding = {"check": "M1", "file": "acc/test_defect_1.py",
               "lines": ["3: fn.mock.calls[0]"]}
    seen = []

    def mech(repo_, rev, set_):
        seen.append(rev)
        return [finding]
    monkeypatch.setattr(leerie, "_acceptance_mechanical_findings", mech)
    w = Workers(rewrite=_good_rewrite)
    _run(leerie, st, staging, sha, w, monkeypatch)
    assert seen == [head]                     # read at the own start
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["triggers"] == ["mechanical"]
    note = w.of("acceptance_writer")[0]["user_prompt"]
    assert "fn.mock.calls[0]" in note
    assert leerie._REWRITE_TAIL_MECHANICAL in note
    assert w.of("surrogate_fixer") == []
    assert not s.get("broken")                 # M1/M2 never type a set


def test_the_surrogate_witness_triggers_only_when_nothing_else_fired(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def fix(kw):
        (Path(kw["cwd"]) / "calc.py").write_text(FIXED)
        return {"summary": "fixed add", "files_changed": ["calc.py"]}
    # The audit's typing does not check (bad quote), so it fires nothing.
    w = Workers(audit=lambda kw, n: _typed(kw, quote="not in the set file!"),
                rewrite=_good_rewrite, surrogate=fix)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    (sur,) = w.of("surrogate_fixer")
    # Test-blind: no set file in its tree, none named in its prompt, and
    # its grant (I5) does not reach the sets.
    assert not any(f.startswith("acc/") for f in sur["_files_at_call"])
    assert "test_defect" not in sur["user_prompt"]
    fixer_cwd = st.run_dir.parent / "surrogate-grant-probe"
    fixer_cwd.mkdir()
    g = leerie._worker_grants(
        run_dir=st.run_dir, state_root=Path(st.run_dir).resolve().parent.parent, state=st.data, schema_key="surrogate_fixer",
        cwd=fixer_cwd, allowed_tools=leerie.ACT_TOOLS, env={})
    sets = os.path.realpath(st.run_dir / "acceptance")
    assert not any(Path(sets).is_relative_to(os.path.realpath(p))
                   for p in g.rw + g.ro)
    assert sur["autonomous"] is True and sur["allowed_tools"] == leerie.ACT_TOOLS
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["triggers"] == ["surrogate_witness"]
    note = w.of("acceptance_writer")[0]["user_prompt"]
    assert leerie._REWRITE_TAIL_SURROGATE in note
    assert "failing_on_an_independent_fix" in note
    assert final[0]["passed"] is True
    # The surrogate's clone is gone afterwards.
    assert not leerie._helper_worktree_path(
        st, "acceptance-surrogate").exists()


def test_a_set_passing_on_the_independent_fix_is_not_rewritten(
        leerie, tmp_path, monkeypatch):
    """A fair set — the integrated tree is what is still wrong."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, DEFECT_TEST)
    (staging / "calc.py").write_text(BUGGY)
    _git(staging, "commit", "-qam", "revert the fix")
    sha = _git(staging, "rev-parse", "HEAD")

    def fix(kw):
        (Path(kw["cwd"]) / "calc.py").write_text(FIXED)
        return {"summary": "fixed add", "files_changed": ["calc.py"]}
    w = Workers(surrogate=fix)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    assert len(w.of("surrogate_fixer")) == 1
    assert w.of("acceptance_writer") == []
    s = st.data["acceptance"]["sets"][0]
    assert "rewrite" not in s and not s.get("broken")
    assert final == _failing()


def test_a_surrogate_that_changes_nothing_abstains(leerie, tmp_path,
                                                   monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    w = Workers(surrogate=lambda kw: {"summary": "", "files_changed": []})
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    assert w.of("acceptance_writer") == [] and final == _failing()


# --- the gate runs it, and the outcome skips broken sets ----------------------

def test_the_gate_audits_a_failing_set_before_its_repair_rounds(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    # Set 2 is sound: the repair fixes its case, which is the progress that
    # keeps the repair (a round fixing no failing case is reset). Set 1 is
    # overspecified: the audit, before any repair round, types it and it is
    # rewritten (DESIGN §8 *A failing case is classified before a fixing
    # round is spent on it*).
    st.data["acceptance"] = {"validity_base": head,
                             "sets": [_set(st, 1, OVERSPECIFIED),
                                      _set(st, 2, DEFECT_TEST)]}
    st.save()
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=_good_rewrite,
                conformer=_commit_fix)
    monkeypatch.setattr(leerie, "claude_p", w)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 2), MODELS, EFFORTS))
    keys = [c["schema_key"] for c in w.calls]
    # The audit first, then the one rewrite, then the repair round.
    assert keys.index("set_auditor") < keys.index("acceptance_writer") \
        < keys.index("conformer")
    assert "surrogate_fixer" not in keys
    gate = st.data["acceptance"]["gate"]
    assert not gate["rounds"][0].get("rollback_reason")
    assert gate["pre_audited"] is True
    assert st.data["acceptance"]["sets"][0]["rewrite"]["triggers"] == [
        "set_audit"]
    assert all(r["passed"] for r in gate["final"]) and "residual" not in gate


def test_a_broken_set_is_not_unfinished_work(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    # The tests were measured on the tree that ships: only the sets decide.
    monkeypatch.setattr(leerie, "_shipping_tree", lambda _st: "f" * 40)
    st.data["test_id_diff"] = {"new": [], "tree_sha": "f" * 40}
    fail = {"index": 1, "passed": False, "unmeasured": False,
            "failing_files": ["a"]}
    st.data["acceptance"] = {
        "sets": [{"index": 1, "broken": True}],
        "gate": {"final": [fail], "residual": {
            "failing_sets": 1, "total_sets": 1, "sets": [1], "cases": ["c"],
            "failing_cases_by_set": {"1": {"a": ["a :: c"]}}}}}
    assert leerie._decide_outcome(st, any_commits=True) == "done"
    st.data["acceptance"]["sets"][0]["broken"] = False
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"


# --- M1/M2 and the harness section on a real JS tree --------------------------

def _js_repo(tmp_path):
    repo = tmp_path / "js"
    (repo / "src").mkdir(parents=True)
    (repo / "test").mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "tsconfig.json").write_text(
        '{\n  // aliases\n  "compilerOptions": {"paths": {"@/*": ["./src/*"]},}\n}\n')
    (repo / "src" / "probe.ts").write_text(
        "export function probe(x: number) { return helperA(x); }\n"
        "export function helperA(x: number) { return x; }\n"
        "export const publicB = 1;\n")
    (repo / "src" / "other.ts").write_text(
        'import { publicB } from "./probe";\nexport const o = publicB;\n')
    (repo / "test" / "fake-probe.test-helper.ts").write_text(
        "export function makeFakeProbe() { return {}; }\n"
        "export const PROBE_DEFAULTS = {};\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "src" / "probe.test.ts").write_text(
        'import { probe } from "@/probe";\n'
        'import { makeFakeProbe } from "../test/fake-probe.test-helper";\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "test")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_the_harness_section_names_the_repos_own_tests_and_helpers(
        leerie, tmp_path):
    repo, head = _js_repo(tmp_path)
    text = leerie._repo_test_harness(repo, head, ["src/probe.ts"])
    assert "- src/probe.test.ts  (uses test/fake-probe.test-helper.ts)" in text
    assert ("- test/fake-probe.test-helper.ts [1]: makeFakeProbe, "
            "PROBE_DEFAULTS") in text
    assert leerie._repo_test_harness(repo, head, ["src/nothing.ts"]) == \
        "REPOSITORY TEST HARNESS: (none found)"


def test_m1_and_m2_read_code_identifiers(leerie, tmp_path):
    repo, head = _js_repo(tmp_path)
    d = tmp_path / "set"
    (d / "src" / "acc").mkdir(parents=True)
    (d / "src" / "acc" / "defect.test.ts").write_text(
        'import { helperA, publicB } from "@/probe";\n'
        "const fn = vi.fn();\n"
        "expect(fn.mock.calls[0][0]).toBe(1);\n")
    (d / "src" / "acc" / "control.test.ts").write_text(
        'import { probe } from "../probe";\nexpect(probe(1)).toBe(1);\n')
    s = {"dir": str(d), "defect_files": ["src/acc/defect.test.ts"],
         "control_files": ["src/acc/control.test.ts"], "support_files": []}
    got = leerie._acceptance_mechanical_findings(repo, head, s)
    assert {"check": "M1", "file": "src/acc/defect.test.ts",
            "lines": ["3: expect(fn.mock.calls[0][0]).toBe(1);"]} in got
    m2 = [(f["symbol"], f["module"]) for f in got if f["check"] == "M2"]
    # helperA is used by no other production module; publicB and probe are.
    assert m2 == [("helperA", "src/probe.ts")]
    assert leerie._set_production_imports(
        leerie._js_source_graph(repo, head), s) == ["src/probe.ts"]


# --- Prisma: detection, deny + notice, the URL check, the push ----------------

def _prisma_repo(tmp_path, scripts=None, provider="postgresql"):
    repo = tmp_path / "pr"
    (repo / "prisma").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "prisma" / "schema.prisma").write_text(
        f'datasource db {{\n  provider = "{provider}"\n}}\n')
    (repo / "package.json").write_text(json.dumps({
        "dependencies": {"@prisma/client": "7"},
        "scripts": scripts or {}}))
    _git(repo, "add", "-A")
    return repo


def test_a_prisma_repo_is_detected_from_its_files(leerie, tmp_path):
    repo = _prisma_repo(tmp_path)
    assert leerie._prisma_project(repo) == {
        "dir": "", "schema": "prisma/schema.prisma", "provider": "postgresql"}
    (repo / "package.json").write_text("{}")
    assert leerie._prisma_project(repo) is None


def test_db_push_and_reset_commands_and_their_scripts_are_denied(
        leerie, tmp_path):
    repo = _prisma_repo(tmp_path, scripts={
        "db:push": "prisma db push", "db:reset": "rm -f x && prisma migrate reset",
        "test": "vitest run"})
    pats = leerie._db_reset_rule_patterns(repo)
    denied = lambda c: any(leerie._rule_matches(c, p) for p in pats)  # noqa: E731
    for cmd in ("npx prisma db push --accept-data-loss",
                "pnpm exec prisma migrate reset --force",
                "pnpm db:push", "npm run db:reset",
                "PRISMA_USER_CONSENT_FOR_DANGEROUS_AI_ACTION=y pnpm test"):
        assert denied(cmd), cmd
    for cmd in ("pnpm exec prisma generate", "pnpm test",
                "npx vitest run src/a.test.ts", "prisma migrate diff"):
        assert not denied(cmd), cmd
    assert leerie._db_reset_rule_patterns(tmp_path) == []


def _spawn(leerie, monkeypatch, repo_root, allowed_tools, env_extra=None):
    captured: dict = {}

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          stdin_data=None, **kw):
        captured.update(cmd=list(cmd), stdin=stdin_data, kw=kw)
        return {"type": "result", "subtype": "success", "is_error": False,
                "result": "{}", "structured_output": {"categories": []}}
    st = types.SimpleNamespace(
        path=fake_run_dir() / "state.json",
        state_root=fake_state_root(),
        run_dir=fake_run_dir(), repo_root=repo_root,
        data={"verbosity": "quiet"}, run_id="r1",
        bump_workers=lambda *a, **k: None,
        add_telemetry=lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_append_system_prompt_file_supported",
                        lambda: False)
    asyncio.run(leerie.claude_p(
        "u", "s", schema_key="implementer",
        cwd="/leerie-state/runs/r1/worktrees/w", allowed_tools=allowed_tools,
        max_turns=4, autonomous=True, caps=dict(leerie.DEFAULT_CAPS), st=st,
        model="sonnet", sid="t", env_extra=env_extra))
    argv = captured["cmd"]
    return argv[argv.index("--disallowedTools") + 1], captured


def test_every_bash_worker_gets_the_db_deny_with_its_notice(
        leerie, monkeypatch, tmp_path):
    repo = _prisma_repo(tmp_path)
    deny, cap = _spawn(leerie, monkeypatch, repo, leerie.ACT_TOOLS)
    assert "Bash(*prisma db push*)" in deny
    (line,) = [ln for ln in cap["stdin"].splitlines()
               if ln.startswith("NOTE FROM ORCHESTRATOR:") and "Prisma" in ln]
    assert "denied to you" in line and "throwaway test databases" in line
    # No notice where the worker holds no Bash; no deny outside Prisma.
    _deny, cap = _spawn(leerie, monkeypatch, repo, leerie.INSPECT_TOOLS)
    assert "Prisma" not in cap["stdin"]
    deny, cap = _spawn(leerie, monkeypatch, tmp_path, leerie.ACT_TOOLS)
    assert "prisma" not in deny and "Prisma" not in cap["stdin"]


def test_env_extra_reaches_the_worker_only_when_set(leerie, monkeypatch,
                                                    tmp_path):
    _d, cap = _spawn(leerie, monkeypatch, tmp_path, leerie.ACT_TOOLS,
                     env_extra={"DATABASE_URL": "u"})
    # Beside the worker's own directories (DESIGN §6 *Each worker's own
    # configuration and temporary directories*), which every worker gets.
    own = set(leerie._WORKER_ENV_DIRS)
    env = cap["kw"]["env_extra"]
    assert env["DATABASE_URL"] == "u" and set(env) == own | {"DATABASE_URL"}
    _d, cap = _spawn(leerie, monkeypatch, tmp_path, leerie.ACT_TOOLS)
    assert set(cap["kw"]["env_extra"]) == own


def test_a_worker_environment_never_carries_the_consent(leerie, monkeypatch,
                                                        tmp_path):
    seen = {}

    class Stop(Exception):
        pass

    async def fake_exec(*argv, env=None, **kw):
        seen["env"] = env
        raise Stop
    monkeypatch.setenv("PRISMA_USER_CONSENT_FOR_DANGEROUS_AI_ACTION", "yes")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(Stop):
        asyncio.run(leerie._invoke(
            ["true"], str(tmp_path), 10, "t", tmp_path, "quiet",
            env_extra={"DATABASE_URL": "postgresql://x"}, grants=leerie.WorkerGrants(("/",), ())))
    assert seen["env"]["DATABASE_URL"] == "postgresql://x"
    assert not any(k.startswith("PRISMA_USER_CONSENT") for k in seen["env"])


_OWN = "u@127.0.0.1:5432"
_NAME = "leerie_0123456789abcdef_test"


@pytest.mark.parametrize("url,direct,why", [
    (f"postgresql://{_OWN}/{_NAME}", None, None),
    (f"postgres://{_OWN}/{_NAME}", None, None),
    (f"postgresql://u@db.example.com:5432/{_NAME}", None, "host"),
    (f"postgresql://u@localhost/{_NAME}?host=/tmp/leerie-pg", None, "host"),
    (f"postgresql://u@127.0.0.1/{_NAME}", None, "host"),
    (f"postgresql://u@127.0.0.1:5433/{_NAME}", None, "host"),
    (f"postgresql://{_OWN}/{_NAME}?host=/var/run/postgresql", None,
     "parameters"),
    (f"postgresql://{_OWN}/app_test", None, "not named"),
    (f"postgresql://{_OWN}/leerie_ab_test", None, "not named"),
    (f"mysql://{_OWN}/{_NAME}", None, "scheme"),
    (f"postgresql://{_OWN}/{_NAME}", f"postgresql://{_OWN}/prod",
     "DIRECT_URL"),
])
def test_only_a_throwaway_database_on_the_commands_own_loopback_passes(
        leerie, url, direct, why):
    got = leerie._test_db_url_refusal(url, direct or url)
    assert (got is None) if why is None else (why in got)


def test_a_target_failing_the_check_is_never_wrapped(leerie, tmp_path,
                                                     monkeypatch):
    """The URL `scripts/sandbox-db.sh` would compose is checked before the
    command is wrapped: a name failing it gives no database at all."""
    repo = _prisma_repo(tmp_path)
    st = types.SimpleNamespace(repo_root=repo, run_id="r1")
    tree = tmp_path / "tree"
    assert leerie._test_db_argv(st, tree, "w")[-1] == "--"
    monkeypatch.setattr(leerie, "_test_db_name", lambda key: "production")
    assert leerie._test_db_argv(st, tree, "w") == []


def test_no_database_outside_a_postgres_prisma_repo(leerie, tmp_path):
    for repo in (tmp_path, _prisma_repo(tmp_path, provider="sqlite")):
        st = types.SimpleNamespace(repo_root=repo, run_id="r1")
        assert leerie._test_db_argv(st, tmp_path / "tree", "w") == []


def test_a_no_work_decided_by_execution_is_recorded_as_executed(
        leerie, tmp_path, monkeypatch):
    """Replay shape (barnacle 7cc87f9a, early replay, pass 3): every writer's
    set passed at the own start twice and was discarded as
    `fixed_on_head_by_execution`, yet the run recorded `no valid sets` — a
    judge-only basis. The discards are now kept with their reasons, and the
    settle records the executed basis."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    n = {"i": 0}

    async def writer(**kw):
        n["i"] += 1
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir(exist_ok=True)
        (wt / "acc" / "test_defect_1.py").write_text(NONDISCRIMINATING)
        (wt / "acc" / "test_control_1.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc/test_defect_1.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc/test_control_1.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    monkeypatch.setattr(leerie, "claude_p", writer)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 2), MODELS, EFFORTS))
    assert n["i"] == 4                      # writer + its retry, per set
    assert acc["sets"] == [] and acc["written"] == 2
    assert acc["discarded"] == [
        {"index": 1, "reason": "fixed_on_head_by_execution"},
        {"index": 2, "reason": "fixed_on_head_by_execution"}]
    finished = []
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st_, m, **k: finished.append(m))
    st.data.update(acceptance=acc, no_work_pending=True,
                   no_work_confirmation={"judge_evidence": "j"})
    assert asyncio.run(leerie._settle_pending_no_work(
        st, _caps(leerie, 2))) is True
    rec = st.data["no_work_acceptance"]
    assert rec["verdict"] == "fixed_on_head_by_execution"
    assert rec["discarded"] == acc["discarded"]
    assert "fixed_on_head_by_execution" in finished[0][
        "<confirmed already-satisfied>"]


@pytest.mark.parametrize("discarded,written,want", [
    # One set discarded for another reason: not every set was executed away.
    ([{"index": 1, "reason": "fixed_on_head_by_execution"},
      {"index": 2, "reason": "no control file passes on the validity base"}],
     2, "no valid sets"),
    # A writer that produced nothing recorded at all.
    ([{"index": 1, "reason": "fixed_on_head_by_execution"}], 2,
     "no valid sets"),
    ([], 0, "no valid sets"),
    ([{"index": 1, "reason": "fixed_on_head_by_execution"}], 1,
     "fixed_on_head_by_execution")])
def test_only_an_all_executed_discard_is_an_executed_basis(
        leerie, tmp_path, monkeypatch, discarded, written, want):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st_, m, **k: None)
    st.data.update(acceptance={"sets": [], "written": written,
                               "discarded": discarded},
                   no_work_pending=True,
                   no_work_confirmation={"judge_evidence": "j"})
    asyncio.run(leerie._settle_pending_no_work(st, _caps(leerie, 2)))
    assert st.data["no_work_acceptance"]["verdict"] == want


# --- the REAL DATABASE section follows a database that is there --------------

@pytest.mark.parametrize("present", [True, False])
def test_the_writer_is_promised_a_database_only_when_one_came_up(
        leerie, tmp_path, monkeypatch, present):
    """Review round 21, L2: a Prisma/PostgreSQL repository whose wrapper
    falls back to no database must not be told "REAL DATABASE … schema
    already pushed". The repository's shape is the same in both arms; only
    the database check's outcome differs, and the payload and the session's
    requirement follow it."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    monkeypatch.setattr(leerie, "_prisma_project", lambda root: {
        "dir": "", "schema": "prisma/schema.prisma",
        "provider": "postgresql"})
    checked = []

    async def db_present(st_, tree, key, *, log_path):
        checked.append((str(tree), key))
        return present
    monkeypatch.setattr(leerie, "_test_db_present", db_present)
    writer, calls = _two_round_writer([DEFECT_TEST, DEFECT_TEST])
    monkeypatch.setattr(leerie, "claude_p", writer)
    asyncio.run(leerie._write_acceptance_set(
        1, st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS, head))
    first = calls[0]
    assert checked and checked[0][0] == first["cwd"]
    assert ("REAL DATABASE" in first["user_prompt"]) is present
    assert first["db"] is present and first["db_required"] is present


@pytest.mark.skipif(not HAS_TREESITTER, reason="no working tree-sitter parser")
@pytest.mark.parametrize("rel,text,case,want", [
    ("pay/pay_test.go",
     'package pay\n\nfunc TestRounds(t *testing.T) {\n'
     '\tassert.Equal(t, 2, Round(1.5))\n}\n\n'
     'func TestTotals(t *testing.T) {\n\tassert.Equal(t,  10, Total(c))\n}\n',
     "pay/pay_test.go :: TestTotals", "assert.Equal(t, 10, Total(c))"),
    ("tests/test_pay.py",
     'def test_rounds():\n    assert round(1.5) == 2\n\n'
     'def test_totals():\n    assert total(c) ==  10\n',
     "tests/test_pay.py :: test_totals", "assert total(c) == 10"),
])
def test_the_assertion_key_reads_a_case_in_any_language(
        leerie, tmp_path, rel, text, case, want):
    """The case is located and its assertions read by the same reader a
    probe's case is (#1216): a Go case's key is its own assertion, never a
    sibling's."""
    p = tmp_path / "s" / rel
    p.parent.mkdir(parents=True)
    p.write_text(text)
    k = leerie._audit_case_key({"dir": str(tmp_path / "s"),
                                "defect_files": [rel]}, rel, case,
                               {"files": set(), "aliases": {}})
    assert k["assertion"] == want


# --- a rewrite is what its files are (#1584) ---------------------------------

TWO_CONTROLS = ("from calc import add\n\n"
                "def test_add_zero():\n    assert add(0, 0) == 0\n\n"
                "def test_add_is_callable():\n"
                "    assert callable(add)\n")


def test_a_rewrite_that_leaves_the_files_as_they_were_keeps_the_original(
        leerie, tmp_path, monkeypatch):
    """DESIGN §8 *A set that keeps failing is audited, and rewritten once*:
    a rewriter that never applied its edit, yet declares a control case
    removed, is no rewrite. The original set stays with its own files and
    cases, never `replaced` with the writer's account of an edit it did not
    make (#1584)."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s0 = st.data["acceptance"]["sets"][0]
    (Path(s0["dir"]) / "acc" / "test_control_1.py").write_text(TWO_CONTROLS)
    st.save()
    original = {k: json.loads(json.dumps(s0.get(k))) for k in
                ("dir", "defect_files", "control_files", "support_files",
                 "cases")}

    def untouched(kw):
        # The files `_place_set` put back are left exactly as they were;
        # only the declaration claims the second control case is gone.
        return {"files": [
            {"path": "acc/test_defect_1.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc/test_control_1.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=untouched)
    final = _run(leerie, st, staging, sha, w, monkeypatch)
    assert len(w.of("acceptance_writer")) == 1
    s = st.data["acceptance"]["sets"][0]
    assert (s["rewrite"]["outcome"], s["rewrite"]["reason"]) \
        == ("kept_original", "unchanged")
    assert "original" not in s["rewrite"]
    assert {k: s.get(k) for k in original} == original
    assert s["rewrite_rounds"] == 1
    # No replacing copy is left beside the set.
    assert not (st.run_dir / "acceptance" / "set-1-rw").exists()
    # The verdict stays the original's, and the set the audit typed broken
    # is broken as a kept original is.
    assert final == _failing()
    assert s["broken"] is True


def test_a_sets_cases_are_the_ones_its_runner_enumerated(
        leerie, tmp_path, monkeypatch):
    """DESIGN §8 *A set's cases are the ones its runner enumerated*: a
    replacing rewrite whose declaration names one control case for a file
    holding two, and a defect case by a title the file does not use, is
    recorded with the runner's case IDs for both files."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)

    def rewrite(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_defect_r.py").write_text(DEFECT_TEST)
        (wt / "acc2" / "test_control_r.py").write_text(TWO_CONTROLS)
        return {"files": [
            {"path": "acc2/test_defect_r.py", "kind": "defect",
             "cases": ["sums through add"], "failure_mode": "assertion"},
            {"path": "acc2/test_control_r.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=rewrite)
    _run(leerie, st, staging, sha, w, monkeypatch)
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["cases"] == {
        "acc2/test_defect_r.py": [
            "acc2.test_defect_r :: acc2.test_defect_r.test_add_sums"],
        "acc2/test_control_r.py": [
            "acc2.test_control_r :: acc2.test_control_r.test_add_is_callable",
            "acc2.test_control_r :: acc2.test_control_r.test_add_zero"]}


def test_an_unchanged_later_rewrite_keeps_the_replaced_sets_files(
        leerie, tmp_path, monkeypatch):
    """A second rewrite (`acceptance_rewrite_rounds` 2) of a set an earlier
    rewrite replaced collects into the directory that set lives in,
    `set-<k>-rw`: when it changed nothing, the kept set's files stay."""
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s0 = st.data["acceptance"]["sets"][0]
    rw_dir = st.run_dir / "acceptance" / "set-1-rw"
    Path(s0["dir"]).rename(rw_dir)
    s0["dir"] = str(rw_dir)
    s0["rewrite_rounds"] = 1
    st.save()

    def untouched(kw):
        return {"files": [
            {"path": "acc/test_defect_1.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc/test_control_1.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=untouched)
    monkeypatch.setattr(leerie, "claude_p", w)
    caps = {**_caps(leerie, 1), "acceptance_rewrite_rounds": 2}
    asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, caps, MODELS, EFFORTS, str(staging), _failing(), sha,
        witness=True))
    assert len(w.of("acceptance_writer")) == 1
    s = st.data["acceptance"]["sets"][0]
    assert (s["rewrite"]["outcome"], s["rewrite"]["reason"]) \
        == ("kept_original", "unchanged")
    assert s["dir"] == str(rw_dir) and s["rewrite_rounds"] == 2
    assert (rw_dir / "acc" / "test_defect_1.py").read_text() == OVERSPECIFIED
    assert (rw_dir / "acc" / "test_control_1.py").read_text() == CONTROL_TEST
