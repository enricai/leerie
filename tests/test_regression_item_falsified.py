"""A "no regressions" item is always a falsifier item (issue #485; DESIGN §8
*A test outcome is the failing-test-ID diff's to settle*).

The failing-test-ID diff settles only "existing tests do not newly fail".
A behaviour the run's start had that no existing test pins, broken by the
change, is a regression the diff cannot see. So an item typed `execution` /
`check: test_id_diff`:

- is asked of the falsifier at detection and, when the head moves, at the
  re-drive's re-check (`_falsifier_item`, `_redrive_met_unread`);
- gets the run's changed non-test hunks and the verified review
  `regression` findings as leads, and no other item does;
- is confirmed only by a probe that passes on the run's start and fails on
  the final commit (`gates.passes_on_base`) — a probe failing on both
  asserts what the base never had;
- once confirmed is unmet and in `unmet_final`, and no re-read of the diff
  writes that over.

The real `_falsify_items`, its gates, the held-out runner and the flip
runner run on a synthetic pytest repository; only `claude_p` and the TS AST
facts are stubbed (the probes are Python, as in
tests/test_delivery_detection.py). Synthetic text throughout.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _falsifier_checked_item
from tests.test_delivery_detection import (BUGGY, EFFORTS, MODELS, PROBE_REL,
                                           PROBE_SRC, _claim, _facts_for,
                                           _falsifier_stub, _placed, _st,
                                           _staging)

FIXED = "def add(a, b):\n    return a + b\n"
TID = {"item": "Introduce no regressions in existing behaviour.",
       "span": "S1", "verifiability": "execution", "check": "test_id_diff"}
TREE = {"item": "the module keeps its name", "span": "S2",
        "verifiability": "tree"}


@pytest.fixture(autouse=True)
def _quiet_host(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield


# === which items the falsifier is asked about ==============================

def test_a_regression_item_is_a_falsifier_item(leerie):
    assert leerie._falsifier_item(TID)
    assert leerie._falsifier_item(TREE)
    # The other exclusions stand.
    assert not leerie._falsifier_item({**TID, "verifiability": "external"})
    assert not leerie._falsifier_item({**TID, "untouched_paths": ["data/"]})


def test_the_no_work_falsifier_leaves_a_regression_item_out(
        leerie, tmp_path, monkeypatch):
    """No work reads the run's start: no change exists there to regress."""
    st = leerie.State(tmp_path / "s", "r")
    st.data = {"required_items": [TREE, TID]}
    asked: list = []

    async def fals(st_, caps, models, efforts, *, indices, **kw):
        asked.extend(indices)
        return {"skipped": "stub"}

    async def nothing(*_a, **_k):
        return None

    async def head(_p):
        return "h" * 40

    async def untyped(**kw):
        # The typing that runs first types nothing: every part observable.
        assert kw["schema_key"] == "observability_judge"
        return {"items": []}
    monkeypatch.setattr(leerie, "claude_p", untyped)
    monkeypatch.setattr(leerie, "_falsify_items", fals)
    monkeypatch.setattr(leerie, "_ensure_planning_worktree", nothing)
    monkeypatch.setattr(leerie, "_judgment_cwd", lambda _st: tmp_path)
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    asyncio.run(leerie._falsify_no_work(st, dict(leerie.DEFAULT_CAPS), {},
                                        {}))
    assert asked == [0]


# === the leads =============================================================

class _Rec:
    def __init__(self, findings):
        self.data = {"pr_review": {"findings": findings}}


def test_leads_carry_hunks_and_verified_regression_findings_only(leerie):
    st = _Rec([{"kind": "regression", "verified": True, "quote": "VQ-1"},
               {"kind": "regression", "verified": False, "quote": "UQ-1"},
               {"kind": "bug", "verified": True, "quote": "BQ-1"}])
    leads = leerie._regression_leads(
        st, "abc", "@@ -1 +1 @@\n-a < 1\n+a <= 1\n")
    assert "+a <= 1" in leads and "VQ-1" in leads
    assert "UQ-1" not in leads and "BQ-1" not in leads
    prompt = leerie._falsifier_user_prompt("t", TID, "abc", "", [], [], [],
                                           leads=leads)
    assert "+a <= 1" in prompt and "VQ-1" in prompt


def test_no_leads_leaves_the_payload_byte_for_byte(leerie):
    assert leerie._regression_leads(_Rec([]), "abc", "") == ""
    # No start: no hunks are shown, whatever was computed.
    assert leerie._regression_leads(_Rec([]), None, "+x\n") == ""
    assert (leerie._falsifier_user_prompt("t", TID, "abc", "", [], [], [],
                                          leads="")
            == leerie._falsifier_user_prompt("t", TID, "abc", "", [], [],
                                             []))


# === the real falsifier, base against head =================================

def _repo(tmp_path: Path, own_src: str, *,
          final_src: str = BUGGY) -> tuple[Path, str, str]:
    """A run that starts with `own_src` as calc.py and ends on a commit
    where it is `final_src` (`add` subtracts), a lockfile-sized generated
    file and a test file changed beside it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "calc.py").write_text(own_src)
    (repo / "conftest.py").write_text(
        "import sys, pathlib\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '{test_files}"\n'
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / ".gitignore").write_text(".leerie/runs/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "own start")
    own = _git(repo, "rev-parse", "HEAD")
    (repo / "calc.py").write_text(final_src + "\n# CHANGEDMARK\n")
    (repo / "generated.json").write_text(
        '{"first": 1,\n' + '"x": 1,\n' * 5000 + '"BIGMARK": 1}\n')
    (repo / "test_extra.py").write_text("# TESTMARK\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qam", "final")
    return repo, own, _git(repo, "rev-parse", "HEAD")


def _regression_env(leerie, tmp_path, monkeypatch, own_src: str, *,
                    items=(TID,), findings=(), final_src: str = BUGGY):
    repo, own, sha = _repo(tmp_path, own_src, final_src=final_src)
    st = _st(leerie, tmp_path, repo, own, required_items=list(items))
    if findings:
        st.data["pr_review"] = {"findings": list(findings)}
        st.save()
    _staging(st, repo, sha)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(max_parallel=1, falsifier_samples=1)
    monkeypatch.setattr(leerie, "_ts_resolvable", lambda tree, **_kw: True)
    monkeypatch.setattr(
        leerie, "_probe_case_facts_placed",
        _placed(lambda tree, probe, case, **_kw:
                _facts_for(Path(probe).read_text())))
    return repo, own, sha, st, caps


def _probe_writer(prompts: dict):
    """A falsifier sample that writes the probe `add(2, 3) == 5` for the
    regression item and demonstrates nothing for any other."""
    def behave(kw, n):
        up = kw["user_prompt"]
        key = ("tid" if TID["item"] in _falsifier_checked_item(up)
               else "other")
        prompts.setdefault(key, []).append(up)
        if key != "tid":
            return _claim(verdict="could_not_demonstrate", probe_path="")
        p = Path(kw["cwd"]) / PROBE_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(PROBE_SRC)
        return _claim(item_span_quote="no regressions")
    return behave


def _falsify(leerie, monkeypatch, st, caps, sha, items, prompts) -> dict:
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer(prompts))
    progress: dict = {}
    asyncio.run(leerie._falsify_items(
        st, caps, MODELS, EFFORTS, sha=sha,
        normalized=[leerie._delivery_norm_item(it) for it in items],
        indices=list(range(len(items))), parts_by_idx={}, reading={},
        progress=progress, persist=None))
    return progress["items"]


def test_a_probe_failing_on_the_start_too_is_no_regression(
        leerie, tmp_path, monkeypatch):
    """The start already subtracted: the probe fails on both trees, so it
    asserts what the base never had — not confirmed, though every other
    gate (B* on the final tree included) passed."""
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY)
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["gates"]["fails_under_bstar"] is True
    assert smp["gates"]["passes_on_base"] is False
    assert smp["confirmed"] is False and got["confirmed"] is False


def test_a_probe_passing_on_the_start_and_failing_now_is_confirmed(
        leerie, tmp_path, monkeypatch):
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["gates"]["passes_on_base"] is True
    assert smp["confirmed"] is True and got["confirmed"] is True
    assert smp["probe_saved"]["file"] == PROBE_REL


def test_without_a_known_start_no_regression_probe_is_confirmed(
        leerie, tmp_path, monkeypatch):
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    st.data["repo_state_before_planning"] = {}
    st.save()
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    # No start is no measurement, never a verdict: unmeasured, with why.
    assert smp["gates"]["passes_on_base"] is None
    assert smp["base_check"]["reason"] == "the run's start commit is not known"
    assert got["confirmed"] is False
    assert "probe_saved" not in smp


def test_only_the_regression_item_is_given_the_leads(
        leerie, tmp_path, monkeypatch):
    """Non-test hunks, each file its share (the generated file's tail is
    cut, the test file never shown), and the verified regression findings
    only — in the regression item's payload, in no other item's."""
    _r, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED, items=(TREE, TID),
        findings=[{"kind": "regression", "verified": True,
                   "quote": "VQ-ZZ", "path": "calc.py"},
                  {"kind": "regression", "verified": False,
                   "quote": "UQ-ZZ", "path": "calc.py"}])
    prompts: dict = {}
    _falsify(leerie, monkeypatch, st, caps, sha, [TREE, TID], prompts)
    (tid,) = prompts["tid"]
    assert "CHANGED HUNKS" in tid and "CHANGEDMARK" in tid
    assert "return a - b" in tid
    assert "BIGMARK" not in tid and "TESTMARK" not in tid
    assert "VQ-ZZ" in tid and "UQ-ZZ" not in tid
    (other,) = prompts["other"]
    assert "CHANGED HUNKS" not in other and "VQ-ZZ" not in other
    assert other == leerie._falsifier_user_prompt(
        st.data["task"], leerie._delivery_norm_item(TREE), own,
        subprocess.run(["git", "--git-dir", str(leerie._run_repo(st)),
                        "diff", "--stat=160", f"{own}..{sha}"],
                       capture_output=True, text=True).stdout,
        [], [], [], others=[(1, leerie._delivery_norm_item(TID))])


# === detection, end to end =================================================

def _tid_diff_met(leerie, st, repo):
    st.data["test_id_diff"] = {
        "candidates": [], "new": [], "pre_existing": [],
        "tree_sha": _git(repo, "rev-parse", "HEAD^{tree}")}
    st.save()


def test_detection_holds_a_regression_unmet_though_the_diff_is_met(
        leerie, tmp_path, monkeypatch):
    """Real detection: no existing test newly fails (the diff is met), but
    the start's behaviour is lost — the row is unmet by the falsifier and
    the item is in `unmet_final`, so the run is not done with it."""
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    _tid_diff_met(leerie, st, repo)
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    assert row["verdict"] == "unmet"
    assert row["by"] == ["test_id_diff", "falsifier"]
    assert row["falsifier"]["confirmed"] is True
    (u,) = gate["unmet_final"]
    assert u["item_index"] == 0 and u["by"] == ["falsifier"]
    assert "passes on the run's start" in u["evidence"]
    monkeypatch.setattr(leerie, "_shipping_tree",
                        lambda _st: gate.get("final_tree"))
    assert leerie._decide_outcome(st, any_commits=True) != "done"


def test_detection_leaves_the_diff_verdict_when_the_start_failed_too(
        leerie, tmp_path, monkeypatch):
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY)
    _tid_diff_met(leerie, st, repo)
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    assert row["verdict"] == "met" and row["by"] == ["test_id_diff"]
    assert row["falsifier"]["confirmed"] is False
    assert gate["unmet_final"] == []


def test_the_observability_judge_is_not_asked_about_a_regression_item(
        leerie, tmp_path, monkeypatch):
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY, items=(TREE, TID))
    _tid_diff_met(leerie, st, repo)
    asked: list = []

    async def obs(*_a, indices, **_kw):
        asked.extend(indices)
        return {"unobservable": {}}
    monkeypatch.setattr(leerie, "_observability_verdicts", obs)
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    assert asked == [0]


# === the diff never writes the probe's verdict over ========================

class _Gate:
    def __init__(self, rows):
        self.data = {"required_items": [TID],
                     "delivery_gate": {"items": rows},
                     "test_id_diff": {"candidates": [], "new": [],
                                      "tree_sha": "t"}}

    def save(self):
        pass


def test_resettle_keeps_a_probed_regression_unmet(leerie):
    st = _Gate([{"item_index": 0, "verdict": "unmet",
                 "by": ["test_id_diff", "falsifier"]}])
    leerie._resettle_test_outcome_rows(st, "t")
    (row,) = st.data["delivery_gate"]["items"]
    assert row["verdict"] == "unmet"
    assert row["by"] == ["test_id_diff", "falsifier"]
    # A re-check's row (`by` the falsifier alone) is kept unmet too.
    st = _Gate([{"item_index": 0, "verdict": "unmet", "by": ["falsifier"]}])
    leerie._resettle_test_outcome_rows(st, "t")
    assert st.data["delivery_gate"]["items"][0]["verdict"] == "unmet"


def test_resettle_without_a_probe_follows_the_diff(leerie):
    st = _Gate([{"item_index": 0, "verdict": "unmet",
                 "by": ["test_id_diff"]}])
    leerie._resettle_test_outcome_rows(st, "t")
    (row,) = st.data["delivery_gate"]["items"]
    assert row["verdict"] == "met" and row["by"] == ["test_id_diff"]


# === the re-drive's re-check when the head moves ===========================

def test_a_met_regression_item_is_read_again_on_a_new_head(leerie):
    st = _Gate([{"item_index": 0, "verdict": "met",
                 "by": ["test_id_diff"]}])
    assert leerie._redrive_met_unread(st, "new") == [0]
    st.data["delivery_gate"]["items"][0]["redrive_recheck"] = {"sha": "new"}
    assert leerie._redrive_met_unread(st, "new") == []
    assert leerie._redrive_met_unread(st, "newer") == [0]


def test_the_recheck_falsifies_a_met_regression_item_on_the_new_head(
        leerie, tmp_path, monkeypatch):
    """Real `_redrive_recheck_items` and `_redrive_apply_item_verdicts`
    over a regression item detection read met: no judge is asked (the diff
    settles its test part), the real falsifier runs on the moved head, and
    its confirmed probe makes the item unmet and puts it in `unmet_final`,
    where the diff's re-read keeps it."""
    repo, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    _tid_diff_met(leerie, st, repo)
    st.data["delivery_gate"] = {
        "final_sha": "0" * 40, "unmet_final": [],
        "items": [{"item_index": 0, "item": TID["item"], "verdict": "met",
                   "by": ["test_id_diff"], "new": []}]}
    st.save()
    calls = _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    staging = leerie._staging_path(st.run_dir)
    assert leerie._redrive_met_unread(st, sha) == [0]
    out = asyncio.run(leerie._redrive_recheck_items(
        st.run_dir, st, caps, MODELS, EFFORTS, staging, [0]))
    assert [c["schema_key"] for c in calls] == ["falsifier"]
    assert out[0]["unmet"] is True and out[0]["by"] == ["falsifier"]
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    leerie._redrive_apply_item_verdicts(st, out, sha, tree)
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    assert row["verdict"] == "unmet"
    assert row["by"] == ["test_id_diff", "falsifier"]
    assert [u["item_index"] for u in gate["unmet_final"]] == [0]


# === a base check that could not be measured ===============================

def test_an_unmeasured_base_check_is_no_verdict_and_is_listed_for_a_human(
        leerie, tmp_path, monkeypatch):
    """The flip runner could not measure the start (its install failed):
    the sample is neither confirmed nor read as failing on the start — it
    is unmeasured with its reason, keeps no pointer to the item's probe
    store, and real detection lists the item under "Needs human
    verification" instead of letting the diff's met stand silently."""
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    _tid_diff_met(leerie, st, repo)
    seen: list = []

    async def flips(_st, _caps, smp, pre, post, *, label):
        seen.append((pre, post, label, dict(smp["probe_saved"])))
        return {"flip": False, "pre": "unmeasured", "post": "fail",
                "pre_unmeasured": {"reason": "deps_failed"}}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    assert len(seen) == 1
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    (smp,) = row["falsifier"]["samples"]
    assert smp["base_check"]["passes_on_base"] is None
    assert smp["gates"]["passes_on_base"] is None
    assert smp["base_check"]["reason"] == (
        "the probe's case could not be measured on the run's start "
        "(deps_failed)")
    assert smp["confirmed"] is False and "probe_saved" not in smp
    assert not Path(seen[0][3]["dir"]).exists()
    assert gate["unmet_final"] == []
    (gap,) = [g for g in st.data.get("needs_human_verification") or []
              if g.get("source") == leerie.REGRESSION_BASE_GAP_SOURCE]
    assert TID["item"] in gap["detail"]
    assert "the run's start (deps_failed)" in gap["detail"]


@pytest.mark.parametrize("got,want", [
    ({"flip": False, "pre": "fail", "post": "fail"}, False),
    ({"flip": False, "pre": "pass", "post": "pass"}, False),
    ({"flip": False, "pre": "pass", "post": "fail",
      "b_star": {"pre_existing": ["c"], "no_verdict": []}}, False),
    ({"flip": False, "pre": "pass", "post": "fail",
      "b_star": {"pre_existing": [], "no_verdict": ["c"]}}, None),
    ({"flip": False, "pre": "pass", "post": "unmeasured"}, None),
    # A measured "no regression" is read before an unmeasured side.
    ({"flip": False, "pre": "fail", "post": "unmeasured"}, False),
    ({"flip": True, "pre": "pass", "post": "fail", "b_star": {}}, True),
])
def test_the_base_check_maps_each_flip_result(leerie, monkeypatch, got,
                                               want):
    async def flips(*_a, **_kw):
        return got
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    rec = {"case_id": "c", "probe_saved": {"dir": "d", "file": "f"}}
    out = asyncio.run(leerie._regression_base_check(
        None, {}, rec, "own", "sha", label="x", lock=asyncio.Lock()))
    assert out["passes_on_base"] is want
    assert ("reason" in out) is (want is None)


@pytest.mark.parametrize("got,where", [
    ({"pre": "unmeasured", "post": "fail",
      "pre_unmeasured": {"reason": "deps_failed"}},
     "the run's start (deps_failed)"),
    ({"pre": "pass", "post": "unmeasured",
      "post_unmeasured": {"reason": "case_not_run"}},
     "the final tree (case_not_run)"),
    # Each side is measured on its own: both are named only when neither
    # gave a verdict, each with its own typed reason.
    ({"pre": "unmeasured", "post": "unmeasured",
      "pre_unmeasured": {"reason": "worktree_failed"},
      "post_unmeasured": {"reason": "timed_out", "budget_sec": 60}},
     "the run's start (worktree_failed) and the final tree (timed_out)"),
])
def test_the_unmeasured_reason_names_each_side_with_its_typed_reason(
        leerie, monkeypatch, got, where):
    async def flips(*_a, **_kw):
        return {"flip": False, **got}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    rec = {"case_id": "c", "probe_saved": {"dir": "d", "file": "f"}}
    out = asyncio.run(leerie._regression_base_check(
        None, {}, rec, "own", "sha", label="x", lock=asyncio.Lock()))
    assert out["passes_on_base"] is None
    assert out["reason"] == ("the probe's case could not be measured on "
                             + where)
    for side in ("pre", "post"):
        assert out.get(f"{side}_unmeasured") == got.get(f"{side}_unmeasured")


# The saved probe, rewritten so that on a tree whose calc.py carries the
# final commit's marker its case does not exist: the run reports another
# case passing and never this one.
ABSENT_ON_FINAL_SRC = ("import inspect\n\nimport calc\n"
                       "from calc import add\n\n"
                       "if 'CHANGEDMARK' in inspect.getsource(calc):\n"
                       "    def test_another_case():\n"
                       "        assert True\n"
                       "else:\n"
                       "    def test_add_returns_the_sum():\n"
                       "        assert add(2, 3) == 5\n")


def test_a_case_the_final_tree_never_ran_is_unmeasured_not_a_pass(
        leerie, tmp_path, monkeypatch):
    """The real flip runner, the probe's case passing on the start and
    absent on the final commit, where the run reports another case: the
    final tree's report lists this case neither failing nor passing, so
    nothing was measured there. The base check is then no
    verdict, with a reason naming the final tree, and never the measured
    "no regression" (DESIGN §9 *A timeout is no verdict*)."""
    _r, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    saved = smp["probe_saved"]
    (Path(saved["dir"]) / saved["file"]).write_text(ABSENT_ON_FINAL_SRC)
    flips = asyncio.run(leerie._redrive_probe_flips(
        st, caps, smp, own, sha, label="absent"))
    assert (flips["pre"], flips["post"], flips["flip"]) == (
        "pass", "unmeasured", False)
    assert flips["post_unmeasured"] == {"reason": "case_not_run"}
    out = asyncio.run(leerie._regression_base_check(
        st, caps, smp, own, sha, label="absent2", lock=asyncio.Lock()))
    assert out["passes_on_base"] is None
    assert out["reason"] == ("the probe's case could not be measured on the "
                             "final tree (case_not_run)")
    assert out["post_unmeasured"] == {"reason": "case_not_run"}


@pytest.mark.parametrize("kind", ["timeout", "worker", "oserror"])
def test_a_base_check_that_cannot_run_is_unmeasured_and_listed(
        leerie, tmp_path, monkeypatch, kind):
    """The flip runner raises (a measurement killed at its ceiling, a worker
    that failed): no verdict either way. The sample keeps its base check as
    unmeasured with the typed reason (never the raised text verbatim), is
    not confirmed, and real detection lists the item for a human — the
    gate-confirmed sample is never dropped as a plain error."""
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    _tid_diff_met(leerie, st, repo)
    exc = {"timeout": subprocess.TimeoutExpired(["probe", "argv"], 7),
           "worker": leerie.WorkerError("worker exited 1"),
           "oserror": OSError("no space left: /some/private/path")}[kind]

    async def flips(*_a, **_kw):
        raise exc
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    _falsifier_stub(leerie, monkeypatch, st, _probe_writer({}))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    (smp,) = row["falsifier"]["samples"]
    want = {"timeout": "the base check could not run: killed at its 7s "
                       "wall-clock ceiling",
            "worker": "the base check could not run: worker exited 1",
            # Leerie failing to run its own check: named by type, never
            # its text.
            "oserror": "the base check raised OSError"}[kind]
    assert "error" not in smp
    assert smp["base_check"] == {"passes_on_base": None, "pre": "unmeasured",
                                 "post": "unmeasured", "reason": want}
    assert smp["confirmed"] is False and "probe_saved" not in smp
    assert gate["unmet_final"] == []
    (gap,) = [g for g in st.data.get("needs_human_verification") or []
              if g.get("source") == leerie.REGRESSION_BASE_GAP_SOURCE]
    assert TID["item"] in gap["detail"] and want in gap["detail"]
    assert "['probe', 'argv']" not in gap["detail"]
    assert "/some/private/path" not in gap["detail"]


def test_a_renamed_files_hunks_are_only_what_changed(leerie, tmp_path):
    """A file renamed and edited by the run shows the edited line, not its
    whole body as added."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    body = "".join(f"KEEP_{i} = {i}\n" for i in range(40))
    (repo / "old_mod.py").write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "start")
    own = _git(repo, "rev-parse", "HEAD")
    _git(repo, "mv", "old_mod.py", "new_mod.py")
    (repo / "new_mod.py").write_text(
        body.replace("KEEP_7 = 7", "EDITED_7 = 70"))
    _git(repo, "commit", "-qam", "rename")
    sha = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, own)
    _staging(st, repo, sha)
    hunks = leerie._regression_hunks(st, own, sha)
    assert "+EDITED_7 = 70" in hunks and "-KEEP_7 = 7" in hunks
    assert "KEEP_8 = 8" not in hunks and "KEEP_30 = 30" not in hunks


def test_a_rejected_sample_never_touches_the_items_saved_probe(
        leerie, tmp_path, monkeypatch):
    """An earlier confirmed sample's probe is in the item's store (a
    re-check, the ratchet's watch read it). A later sample the base check
    rejects is checked from a store of its own: the item's store keeps that
    earlier probe, and nothing of the rejected sample is left behind."""
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY)
    store = st.run_dir / "acceptance" / "probes" / "i0"
    (store / PROBE_REL).parent.mkdir(parents=True)
    (store / PROBE_REL).write_text("# AN EARLIER CONFIRMED PROBE\n")
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["gates"]["passes_on_base"] is False
    assert "probe_saved" not in smp
    assert (store / PROBE_REL).read_text() == "# AN EARLIER CONFIRMED PROBE\n"
    assert sorted(p.name for p in store.parent.iterdir()) == ["i0"]


def test_a_confirmed_sample_is_kept_in_the_items_store_alone(
        leerie, tmp_path, monkeypatch):
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    store = st.run_dir / "acceptance" / "probes" / (
        "i0-" + leerie._probe_digest(PROBE_REL, PROBE_SRC.encode()))
    assert smp["probe_saved"] == {"dir": str(store), "file": PROBE_REL}
    assert (store / PROBE_REL).read_text() == PROBE_SRC
    assert sorted(p.name for p in store.parent.iterdir()) == [store.name]


def test_the_watch_reads_a_case_its_commit_never_ran_as_no_verdict(
        leerie, tmp_path, monkeypatch):
    """The ratchet's watch runs the flip runner: a watched probe whose case
    the commit's report does not list measured nothing there. The row is
    unmeasured with `case_not_run`, not accepted, so it decides nothing
    (DESIGN §8 *A probe that gives no verdict decides nothing*)."""
    _r, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    got = _falsify(leerie, monkeypatch, st, caps, sha, [TID], {})["0"]
    (smp,) = got["samples"]
    assert smp["confirmed"] is True
    assert leerie._ratchet_watch_join(st, {0: smp}, own, own) == [0]
    saved = smp["probe_saved"]
    (Path(saved["dir"]) / saved["file"]).write_text(ABSENT_ON_FINAL_SRC)
    out = asyncio.run(leerie._ratchet_run_watch(st, caps, own, sha,
                                                label="w"))
    (row,) = out["watch"]
    assert (row["pre"], row["post"], row["flip"]) == (
        "pass", "unmeasured", False)
    assert row["post_unmeasured"] == {"reason": "case_not_run"}
    assert row["accepted"] is False and row["unmeasured"] is True
    assert out["watch_unmeasured"] == [0] and out["watch_flipped"] == []


def test_a_name_git_cannot_decode_still_reaches_the_hunks(leerie, tmp_path):
    """A changed file whose name is not valid UTF-8 is read like any other:
    its hunk is shown, and no other file's is lost."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    odd = repo / os.fsdecode(b"odd\xffname.py")
    odd.write_text("VALUE = 1\n")
    (repo / "plain.py").write_text("OTHER = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "start")
    own = _git(repo, "rev-parse", "HEAD")
    odd.write_text("VALUE = 2\n")
    (repo / "plain.py").write_text("OTHER = 2\n")
    _git(repo, "commit", "-qam", "change")
    sha = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, own)
    _staging(st, repo, sha)
    hunks = leerie._regression_hunks(st, own, sha)
    assert "+VALUE = 2" in hunks and "+OTHER = 2" in hunks


# === k samples: only the confirming one's probe is kept ====================

PROBE0_REL = "falsify_probe/test_add_probe0.py"


def _two_probe_writer(kw, n):
    """Even calls write a probe failing on both trees (to its own path);
    odd ones the probe the start passes and the final tree fails."""
    p = Path(kw["cwd"]) / (PROBE0_REL if n % 2 == 0 else PROBE_REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PROBE_SRC.replace("== 5", "== 7") if n % 2 == 0
                 else PROBE_SRC)
    return _claim(item_span_quote="no regressions",
                  probe_path=str(p.relative_to(kw["cwd"])),
                  assertion_quote=("assert add(2, 3) == 7" if n % 2 == 0
                                   else "assert add(2, 3) == 5"))


def test_a_sample_the_base_check_rejects_leaves_the_recheck_the_confirmed_one(
        leerie, tmp_path, monkeypatch):
    """falsifier_samples=2, real end to end: sample 0's probe fails on the
    start too (rejected), sample 1's passes there and fails now
    (confirmed). Only sample 1 keeps `probe_saved`. After the head is
    fixed, the real re-check re-runs sample 1's probe — which now passes —
    so the item is met; re-running sample 0's (overwritten) store would
    keep it unmet forever."""
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    caps["falsifier_samples"] = 2
    _tid_diff_met(leerie, st, repo)
    _falsifier_stub(leerie, monkeypatch, st, _two_probe_writer)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    (row,) = gate["items"]
    s0, s1 = row["falsifier"]["samples"]
    assert s0["gates"]["passes_on_base"] is False and not s0["confirmed"]
    assert "probe_saved" not in s0
    assert s1["confirmed"] is True
    assert s1["probe_saved"]["file"] == PROBE_REL
    assert [u["item_index"] for u in gate["unmet_final"]] == [0]
    staging = leerie._staging_path(st.run_dir)
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-qam", "restore add")
    out = asyncio.run(leerie._redrive_recheck_items(
        st.run_dir, st, caps, MODELS, EFFORTS, staging, [0]))
    assert out[0]["unmet"] is False


def test_the_recheck_reads_only_a_confirmed_samples_probe(
        leerie, tmp_path, monkeypatch):
    """A record an earlier leerie wrote can hold an unconfirmed sample with
    `probe_saved` ahead of the confirmed one: the re-check re-runs the
    confirmed one's."""
    _r, _o, _sha, st, _caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    ran: list = []

    async def evaluate(_st, _caps, _tree, sets, _label):
        ran.append(sets[0])
        return [{"passed": True}]

    async def verdict(*_a, **_kw):
        return "pass"

    async def nothing(*_a, **_kw):
        return None
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    monkeypatch.setattr(leerie, "_saved_probe_rerun_verdict", verdict)
    monkeypatch.setattr(leerie, "_redrive_falsify_met", nothing)
    st.data["delivery_gate"] = {
        "unmet_final": [{"item_index": 0, "item": TID["item"],
                         "by": ["falsifier"], "evidence": "e"}],
        "items": [{"item_index": 0, "verdict": "unmet",
                   "by": ["test_id_diff", "falsifier"],
                   "falsifier": {"confirmed": True, "samples": [
                       {"confirmed": False, "case_id": "a",
                        "probe_saved": {"dir": "/nowhere/a",
                                        "file": "a.py"}},
                       {"confirmed": True, "case_id": "b",
                        "probe_saved": {"dir": "/nowhere/b",
                                        "file": "b.py"}}]}}]}
    st.save()
    staging = leerie._staging_path(st.run_dir)
    out = asyncio.run(leerie._redrive_recheck_items(
        st.run_dir, st, {}, MODELS, EFFORTS, staging, [0]))
    assert len(ran) == 1 and "/nowhere/b" in str(ran[0])
    assert out[0]["unmet"] is False


# === every item carrying a test outcome is told it is leerie's (#614) ======
#
# Whether an existing test newly fails is leerie's own measurement (the
# failing-test-ID diff), never the falsifier's evidence. A mixed item whose
# "No regressions" PART is typed `test_id_diff` reached its falsifier as a
# bare part, and every sample ran the existing suites (barnacle b14-911: 77
# test files, 399 tests, 63 of 106 falsifier minutes).

MIXED = {"item": "Fix the cause and introduce no regressions.", "span": "S3",
         "verifiability": "tree",
         "parts": ["The cause is fixed", "No regressions"],
         "part_checks": [{"part": "No regressions",
                          "verifiability": "execution",
                          "check": "test_id_diff"}]}
NOTE_HEAD = "EXISTING TESTS ARE MEASURED BY LEERIE"
_KEYED = {"mixed": MIXED, "tid": TID, "tree": TREE}


def _keyed_writer(prompts: dict, probe_for: str,
                  quote: str = "introduce no regressions",
                  part: str = "No regressions"):
    """A falsifier sample recording its payload under its item's key,
    writing the probe `add(2, 3) == 5` for the item keyed `probe_for`
    (quoting the item's sentence `quote` and naming its part `part`, by
    default its "No regressions" part) and demonstrating nothing for any
    other. The default quote is the sentence's words, not the part's: a
    sample copies the item's sentence, and the part it names is what makes
    its probe a regression probe (#1387)."""
    def behave(kw, n):
        up = kw["user_prompt"]
        key = next(k for k, it in _KEYED.items()
                   if it["item"] in _falsifier_checked_item(up))
        prompts.setdefault(key, []).append(up)
        if key != probe_for:
            return _claim(verdict="could_not_demonstrate", probe_path="")
        p = Path(kw["cwd"]) / PROBE_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(PROBE_SRC)
        return _claim(item_span_quote=quote, item_part=part)
    return behave


def _falsify_keyed(leerie, monkeypatch, st, caps, sha, items, prompts, *,
                   probe_for: str = "", base_claim: bool = False,
                   quote: str = "introduce no regressions",
                   part: str = "No regressions") -> dict:
    _falsifier_stub(leerie, monkeypatch, st, _keyed_writer(
        prompts, probe_for, quote, part))
    progress: dict = {}
    asyncio.run(leerie._falsify_items(
        st, caps, MODELS, EFFORTS, sha=sha,
        normalized=[leerie._delivery_norm_item(it) for it in items],
        indices=list(range(len(items))), parts_by_idx={}, reading={},
        progress=progress, persist=None, base_claim=base_claim))
    return progress["items"]


def test_a_mixed_items_falsifier_is_told_the_existing_tests_are_leeries(
        leerie, tmp_path, monkeypatch):
    """The mixed item's payload names its test-outcome part and tells the
    worker to run no existing test file or suite; a plain item's payload is
    byte-for-byte what it was. The mixed item gets no regression leads
    (they stay the whole item's), but its sample quoting the "No
    regressions" part is a regression probe and is base-checked (#698):
    the start added, so it passes there and the sample stays confirmed."""
    _r, own, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED, items=(TREE, MIXED))
    prompts: dict = {}
    got = _falsify_keyed(leerie, monkeypatch, st, caps, sha, [TREE, MIXED],
                         prompts, probe_for="mixed")
    (mixed,) = prompts["mixed"]
    note = leerie._test_outcome_note(leerie._delivery_norm_item(MIXED))
    assert note.startswith(NOTE_HEAD + ": Of this item, the part(s) "
                           '"No regressions" — their')
    assert '"The cause is fixed"' not in note
    assert ("do not run the repository's existing test files or suites"
            in note)
    # The held-out leads stay runnable, through the self-check.
    assert ("the held-out acceptance files in your leads are not among "
            "those tests: you may still run them with the self-check"
            in note)
    assert note in mixed
    # After the reviewer's parts, before the closing line.
    assert mixed.index(note) < mixed.index(
        "Your working directory is a disposable copy of the FINISHED tree")
    assert "CHANGED HUNKS" not in mixed
    (smp,) = got["1"]["samples"]
    assert smp["base_check"]["passes_on_base"] is True
    assert smp["gates"]["passes_on_base"] is True
    assert smp["confirmed"] is True
    (tree,) = prompts["tree"]
    assert NOTE_HEAD not in tree
    assert tree == leerie._falsifier_user_prompt(
        st.data["task"], leerie._delivery_norm_item(TREE), own,
        subprocess.run(["git", "--git-dir", str(leerie._run_repo(st)),
                        "diff", "--stat=160", f"{own}..{sha}"],
                       capture_output=True, text=True).stdout,
        [], [], [], others=[(1, leerie._delivery_norm_item(MIXED))])


def test_a_whole_regression_item_is_told_so_without_any_leads(
        leerie, tmp_path, monkeypatch):
    """No known start, so no hunks and no findings: the regression leads
    are empty, and the note still reaches the payload — it used to be
    inside the leads and went with them."""
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED)
    st.data["repo_state_before_planning"] = {}
    st.save()
    prompts: dict = {}
    _falsify_keyed(leerie, monkeypatch, st, caps, sha, [TID], prompts)
    (tid,) = prompts["tid"]
    assert "CHANGED HUNKS" not in tid
    note = leerie._test_outcome_note(leerie._delivery_norm_item(TID))
    assert note.startswith(NOTE_HEAD + ": This item's")
    assert note in tid


def test_the_base_tree_falsifier_gets_no_note(leerie, tmp_path,
                                              monkeypatch):
    """On the run's start no change exists, so there is no diff to own."""
    _r, own, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED, items=(MIXED,))
    prompts: dict = {}
    _falsify_keyed(leerie, monkeypatch, st, caps, own, [MIXED], prompts,
                   base_claim=True)
    (mixed,) = prompts["mixed"]
    assert NOTE_HEAD not in mixed


# A `part_checks` entry naming no declared part never reaches a reader: the
# classifier's check refuses it (`_required_item_contradictions`, #1393).
@pytest.mark.parametrize("item,claim", [
    (TID, True), (MIXED, True), (TREE, False)])
def test_the_note_is_for_an_item_carrying_a_test_outcome_only(
        leerie, item, claim):
    assert leerie._test_outcome_claim(item) is claim
    assert bool(leerie._test_outcome_note(item)) is claim


# === a mixed item's "no regressions" probe is base-checked too (#698) =======
#
# A mixed item's probe whose quote lies in the part the classifier typed
# `test_id_diff` asserts a regression, so it is confirmed only when it passes
# on the run's start (measured: a TypeScript run whose such probe failed on
# the start too stayed unmet to re-drive round 14). A probe of the item's
# other part keeps no base check: the start need not have had it.

def test_a_mixed_items_regression_probe_failing_on_the_start_is_not_confirmed(
        leerie, tmp_path, monkeypatch):
    """The start already subtracted: the probe naming its "No regressions"
    part fails on both trees, so it asserts what the base never had — the
    sample is not confirmed and keeps no probe a fixer would be handed. Its
    quote is the item's sentence ("introduce no regressions"), which no
    part's text contains: the named part, not the quote, makes it a
    regression probe (#1387)."""
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY, items=(MIXED,))
    got = _falsify_keyed(leerie, monkeypatch, st, caps, sha, [MIXED], {},
                         probe_for="mixed")["0"]
    (smp,) = got["samples"]
    assert smp["gates"]["fails_under_bstar"] is True
    assert smp["base_check"]["pre"] == "fail"
    assert smp["gates"]["passes_on_base"] is False
    assert smp["confirmed"] is False and got["confirmed"] is False
    assert "probe_saved" not in smp


def test_a_mixed_items_other_part_probe_keeps_no_base_check(
        leerie, tmp_path, monkeypatch):
    """The same probe failing on both trees, but naming the item's other
    part ("The cause is fixed"): the start need not have had it, so it is
    confirmed with no base check, its probe kept for the re-drive."""
    _r, _o, sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, BUGGY, items=(MIXED,))
    got = _falsify_keyed(leerie, monkeypatch, st, caps, sha, [MIXED], {},
                         probe_for="mixed", quote="Fix the cause",
                         part="The cause is fixed")["0"]
    (smp,) = got["samples"]
    assert "base_check" not in smp
    assert "passes_on_base" not in smp["gates"]
    assert smp["confirmed"] is True and got["confirmed"] is True
    assert smp["probe_saved"]["file"] == PROBE_REL


def test_a_mixed_items_unmeasured_base_check_is_listed_for_a_human(
        leerie, tmp_path, monkeypatch):
    """Real detection: the flip runner could not measure the start for the
    mixed item's regression probe — no verdict either way, so the item is
    named under "Needs human verification" with the reason."""
    repo, _o, _sha, st, caps = _regression_env(
        leerie, tmp_path, monkeypatch, FIXED, items=(MIXED,))
    _tid_diff_met(leerie, st, repo)

    async def flips(_st, _caps, smp, pre, post, *, label):
        return {"flip": False, "pre": "unmeasured", "post": "fail",
                "pre_unmeasured": {"reason": "deps_failed"}}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    _falsifier_stub(leerie, monkeypatch, st, _keyed_writer({}, "mixed"))
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    (row,) = st.data["delivery_gate"]["items"]
    (smp,) = row["falsifier"]["samples"]
    assert smp["base_check"]["passes_on_base"] is None
    assert row["falsifier"]["confirmed"] is False
    (gap,) = [g for g in st.data.get("needs_human_verification") or []
              if g.get("source") == leerie.REGRESSION_BASE_GAP_SOURCE]
    assert MIXED["item"] in gap["detail"]
    assert "the run's start (deps_failed)" in gap["detail"]


@pytest.mark.parametrize("item,part,want", [
    (TID, "anything at all", True),
    (MIXED, "No regressions", True),
    # Whitespace is normalised; the name is the part's, copied.
    (MIXED, "No   regressions", True),
    (MIXED, "The cause is fixed", False),
    # A name is a part, never words inside one or the sentence's (#1387).
    (MIXED, "regressions", False),
    (MIXED, "introduce no regressions", False),
    (MIXED, "", False),
    (MIXED, None, False),
    (TREE, "", False),
    (TREE, "the module keeps its name", False)])
def test_a_regression_probe_is_the_whole_item_or_its_test_outcome_part(
        leerie, item, part, want):
    assert leerie._regression_probe(item, part) is want


def test_the_mixed_note_says_a_probe_naming_its_part_runs_on_the_start(
        leerie):
    """The base check is keyed on the part a sample names, so a mixed
    item's falsifier is told a probe naming one of those parts runs on the
    start too; the whole item needs no such line."""
    ask = ("and names it as your item_part, leerie runs your probe on the "
           "start commit too, and it shows a regression only if it passes "
           "there.")
    mixed = leerie._test_outcome_note(leerie._delivery_norm_item(MIXED))
    whole = leerie._test_outcome_note(leerie._delivery_norm_item(TID))
    assert mixed.endswith(ask)
    assert "item_part" not in whole
