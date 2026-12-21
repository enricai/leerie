"""An item's confirmed probe that a kept repair made pass is watched from that
repair on (DESIGN §8 *An item's confirmed probe that a kept repair made pass
is watched from that repair on*, issue #484).

The incident shape: item 1 is unmet at detection by a confirmed falsifier
probe. Re-drive round 1's kept group fixes it (its probe passes, the re-check
reads it met). Round 2's group fixes item 0 and breaks item 1 again: its probe
fails again while the ratchet's judge still reads the item met. Before the
watch, only the read of the tree that ships found that flip, and its one
restore took round 2 and every group built on it. With the watch, round 2 is
rolled back at its own keep point, alone; round 1 stays and round 3, handed
the flip's note, keeps both.

The replays drive the real `_run_delivery_redrive` and the real acceptance
gate over real repositories — routing, the groups' real commits, the
ratchet, the re-checks, the falsifier's real gates and the watch's real B*
reruns on pristine checkouts of each commit — with only `claude_p` stubbed
and the TS AST facts (the probes are Python). Where a test needs a check to
fail or time out, only the functions its docstring names are replaced.
Synthetic text."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _falsifier_checked_item
from tests.test_delivery_detection import _claim
from tests.test_met_items_refalsified_after_kept_rounds import (
    BUGGY_ADD, BUGGY_MUL, EFFORTS, FIXED_ADD, FIXED_MUL, ITEM0, ITEM1, MODELS,
    Replay)

PROBE1 = ("from calc import mul\n\n\n"
          "def test_mul_returns_the_product():\n"
          "    assert mul(2, 3) == 6\n")
PROBE1_REL = "falsify_probe/test_mul_probe.py"


def _rollback_words(leerie, rat):
    """The words of the rollback a ratchet verdict gives, or None
    (`_ratchet_rollback_why`, the builder the rollback reads)."""
    why = leerie._ratchet_rollback_why(rat)
    return why[1] if why else None


def _edit(add: str, mul: str, msg: str):
    def run(staging: Path) -> None:
        (staging / "calc.py").write_text(add + "\n\n" + mul)
        _git(staging, "commit", "-qam", msg)
    return run


FIX_MUL = _edit(BUGGY_ADD, FIXED_MUL, "fix mul")
FIX_ADD_BREAK_MUL = _edit(FIXED_ADD, BUGGY_MUL, "fix add, break mul")
FIX_ADD_KEEP_MUL = _edit(FIXED_ADD, FIXED_MUL, "fix add, keep mul")


def _replay(leerie, tmp_path, monkeypatch, edits, *, ratchet_met=True):
    """Both defects on the start; item 0 unmet by the judge, item 1 unmet by
    a falsifier probe the real falsifier gates confirmed on the start. The
    ratchet's judge reads every item met (the incident), unless
    `ratchet_met` is False."""
    r = Replay(leerie, tmp_path, monkeypatch, falsify0=False,
               edit=list(edits))
    _edit(BUGGY_ADD, BUGGY_MUL, "both buggy")(r.staging)
    r.head = _git(r.staging, "rev-parse", "HEAD")
    inner = leerie.claude_p

    async def workers(**kw):
        if (kw["schema_key"] == "falsifier"
                and ITEM1 in _falsifier_checked_item(kw["user_prompt"])):
            # The probe of item 1's words: it fails whenever `mul` does.
            p = Path(kw["cwd"]) / PROBE1_REL
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(PROBE1)
            r.calls.append({**kw, "head": _git(r.staging, "rev-parse",
                                               "HEAD")})
            return _claim(probe_path=PROBE1_REL,
                          case_name="test_mul_returns_the_product",
                          assertion_quote="assert mul(2, 3) == 6",
                          item_span_quote="mul(2, 3) returns 6",
                          entry_point="mul", reason="mul adds")
        out = await inner(**kw)
        if kw["schema_key"] == "delivery_judge":
            now = (r.staging / "calc.py").read_text()
            for v in out["verdicts"]:
                if v["item_index"] == 0 and FIXED_ADD not in now:
                    v["met"] = False
                    # Cited on the line that carries the defect, as a judge
                    # reads it: a cite of `def add(a, b):`, unchanged by
                    # every edit, would be a split on unchanged lines
                    # (DESIGN §8 *Reads that split on unchanged lines are a
                    # reading of the task, asked once*, #809).
                    for part in v["parts"]:
                        part["status"] = "unmet"
                        part["cites"] = [{"path": "calc.py", "line_start": 2,
                                          "line_end": 2,
                                          "quote": "return a - b"}]
        if kw["schema_key"] == "delivery_ratchet" and not ratchet_met:
            for v in out["verdicts"]:
                v["met"] = False
        return out
    monkeypatch.setattr(leerie, "claude_p", workers)
    # The detection verdict on the start, its probe confirmed by the real
    # falsifier gates on that commit.
    progress: dict = {"items": {}}
    normalized = [leerie._delivery_norm_item(it)
                  for it in r.st.data["required_items"]]
    asyncio.run(leerie._falsify_items(
        r.st, r.caps, MODELS, EFFORTS, sha=r.head, normalized=normalized,
        indices=[1], parts_by_idx={}, reading={}, progress=progress,
        persist=lambda st, p: None))
    fi = progress["items"]["1"]
    assert fi["confirmed"] is True
    gate = r.st.data["delivery_gate"]
    gate["final_sha"] = r.head
    gate["final_tree"] = _git(r.staging, "rev-parse", "HEAD^{tree}")
    gate["unmet_final"] = [
        {"item_index": 0, "item": ITEM0, "evidence": "add subtracts",
         "by": ["judge"], "evidence_by": {"judge": "add subtracts"}},
        {"item_index": 1, "item": ITEM1, "evidence": "probe fails",
         "by": ["falsifier"], "evidence_by": {"falsifier": "probe fails"}}]
    row0, row1 = gate["items"]
    row0.update(verdict="unmet", by=["judge"])
    row1.update(verdict="unmet", by=["falsifier"], falsifier=fi)
    r.st.save()
    r.caps["subtask_redrive_rounds"] = len(edits)
    r.sample = leerie._redrive_flip_probe(row1)
    assert r.sample is not None
    return r


def _groups(r) -> list[dict]:
    return [g for rd in r.st.data["delivery_redrive"]["rounds"]
            for g in rd["groups"]]


def test_a_group_breaking_a_probe_an_earlier_kept_group_made_pass_is_rolled_back_alone(
        leerie, tmp_path, monkeypatch):
    """Bar 1, on the incident shape: round 2 is rolled back at its own keep
    point by the watch (its judge read item 1 met), round 1 and round 3
    stay, and the read of the tree that ships takes nothing back."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, FIX_ADD_BREAK_MUL, FIX_ADD_KEEP_MUL])
    r.run()
    rec = r.st.data["delivery_redrive"]
    g1, g2, g3 = _groups(r)
    # Round 1: kept; its probe re-run passed, so item 1 joined the watch.
    assert not g1.get("rolled_back") and g1["probes_after"] == {"1": "pass"}
    # Round 2: the ratchet's judge read item 1 met; the watch did not.
    rat = g2["ratchet"]
    assert rat["prior_met"] == [1]
    assert rat["judge"]["confirmed"] == []
    (w,) = rat["watch"]
    assert (w["item_index"], w["pre"], w["post"], w["flip"]) == (
        1, "pass", "fail", True)
    assert w["case_id"] == r.sample["case_id"]
    assert w["b_star"]["new"] == [r.sample["case_id"]]
    assert rat["watch_flipped"] == [1] and rat["regressed"] == [1]
    assert g2["rolled_back"] is True and g2["ratchet_regressed"] == [1]
    assert g2["pre_sha"] == g1["post_sha"]
    assert "watched confirmed probe" in g2["rollback_reason"]
    assert r.sample["case_id"] in g2["rollback_reason"]
    # The flip's note names the probe's case, and round 3 was handed it.
    note = next(n for n in rec["pending_controls"]
                if n["key"] == "met-item-1")
    assert r.sample["case_id"] in note["detail"]
    prompts = [c.get("user_prompt", "") for c in r.calls
               if c["schema_key"] == "implementer"]
    assert '"test": "required item 1"' in prompts[2]
    # ...with the flipped probe to run in its self-check (#1336).
    assert note["item_index"] == 1
    assert note["probe"]["file"] == r.sample["probe_saved"]["file"]
    assert (f"Its probe `{note['probe']['file']}` is in your self-check: "
            "keep it passing.") in prompts[2]
    # Round 3 runs on round 1's tree, is kept, and its watch accepted item 1.
    assert g3["pre_sha"] == g1["post_sha"] and not g3.get("rolled_back")
    (w3,) = g3["ratchet"]["watch"]
    assert (w3["pre"], w3["post"], w3["accepted"]) == ("pass", "pass", True)
    # Nothing is taken back at the end: no double protection.
    assert "flip_rollbacks" not in rec
    final = _git(r.staging, "rev-parse", "HEAD")
    assert final == g3["post_sha"] == rec["final_sha"]
    assert (r.staging / "calc.py").read_text() == \
        FIXED_ADD + "\n\n" + FIXED_MUL
    assert _git(r.staging, "log", "--format=%s", f"{r.head}..HEAD") == \
        "fix add, keep mul\nfix mul"
    gate = r.st.data["delivery_gate"]
    assert gate["unmet_final"] == []
    # Bar 3: only the item a measured probe pass made met is watched; item
    # 0, met by the judge alone, never is.
    watch = r.st.data["delivery_ratchet"]["watch"]
    assert sorted(watch) == ["1"]
    (e,) = watch["1"]
    assert e["sample"]["case_id"] == r.sample["case_id"]


def test_rounds_that_break_nothing_decide_as_without_the_watch(
        leerie, tmp_path, monkeypatch):
    """Bar 4: round 2 fixes item 0 and keeps item 1. The watch reads item
    1's probe passing on both sides and decides nothing: every group is kept
    and the tree that ships is round 2's, as before the watch."""
    r = _replay(leerie, tmp_path, monkeypatch, [FIX_MUL, FIX_ADD_KEEP_MUL])
    r.run()
    g1, g2 = _groups(r)
    assert not g1.get("rolled_back") and not g2.get("rolled_back")
    (w,) = g2["ratchet"]["watch"]
    assert (w["pre"], w["post"], w["flip"], w["accepted"]) == (
        "pass", "pass", False, True)
    assert "b_star" not in w
    assert g2["ratchet"]["regressed"] == []
    rec = r.st.data["delivery_redrive"]
    assert "flip_rollbacks" not in rec and rec["pending_controls"] == []
    assert _git(r.staging, "rev-parse", "HEAD") == g2["post_sha"]


def test_a_watch_that_cannot_complete_rolls_the_group_back_and_goes_on(
        leerie, tmp_path, monkeypatch):
    """The watch's probe run raises on round 2 (the one function replaced):
    the group is not kept unchecked — it is rolled back with the reason
    named, and round 3 runs on round 1's tree with the budget left."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, FIX_ADD_KEEP_MUL, FIX_ADD_KEEP_MUL])
    real = leerie._redrive_probe_flips
    raised: list[str] = []

    async def flips(st, caps, smp, pre, post, *, label):
        if "-watch-" in label and not raised:
            raised.append(label)
            raise OSError("checkout failed")
        return await real(st, caps, smp, pre, post, label=label)
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    r.run()
    g1, g2, g3 = _groups(r)
    assert raised == ["redrive-r2g0-watch-i1"]
    assert g2["rolled_back"] is True and g2["watch_unchecked"] == [1]
    (w,) = g2["ratchet"]["watch"]
    assert w["unchecked"] is True and w["error"].startswith("OSError")
    assert "could not be checked" in g2["rollback_reason"]
    assert any(x["label"] == "r2g0" and x["reason"] == g2["rollback_reason"]
               for x in r.st.data["round_rollbacks"])
    assert g3["pre_sha"] == g1["post_sha"] and not g3.get("rolled_back")
    assert _git(r.staging, "rev-parse", "HEAD") == g3["post_sha"]


def test_a_ratchet_that_raises_with_a_watched_item_keeps_nothing(
        leerie, tmp_path, monkeypatch):
    """The whole ratchet raises on round 2 while item 1 is watched: the
    watch never ran, so the group is rolled back, and round 3 goes on."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, FIX_ADD_KEEP_MUL, FIX_ADD_KEEP_MUL])
    real = leerie._delivery_ratchet
    n = {"calls": 0}

    async def ratchet(*a, **kw):
        n["calls"] += 1
        if n["calls"] == 2:
            raise RuntimeError("ratchet down")
        return await real(*a, **kw)
    monkeypatch.setattr(leerie, "_delivery_ratchet", ratchet)
    r.run()
    g1, g2, g3 = _groups(r)
    assert g2["ratchet"]["error"] == "RuntimeError: ratchet down"
    assert g2["watch_unchecked"] == [1] and g2["rolled_back"] is True
    assert "the ratchet raised: RuntimeError: ratchet down" in \
        g2["rollback_reason"]
    assert g3["pre_sha"] == g1["post_sha"] and not g3.get("rolled_back")


def test_a_probe_whose_reruns_time_out_never_joins_the_watch(
        leerie, tmp_path, monkeypatch):
    """Bar 3: every re-run of item 1's saved probe after a group times out
    (the evaluation replaced to report it so). No measured pass, so item 1
    never joins the watch: it stays unmet, and round 2, which breaks `mul`,
    is decided without a watch, as before it."""
    r = _replay(leerie, tmp_path, monkeypatch, [FIX_MUL, FIX_ADD_BREAK_MUL])
    real = leerie._evaluate_acceptance_sets

    async def evaluate(st, caps, tree, subset, label, **kw):
        # A saved probe's one-file set (`_falsifier_probe_set`).
        if all(isinstance(s_.get("index"), int)
               and s_["index"] >= 1_000_000 for s_ in subset):
            return [{"index": s_["index"], "unmeasured": True,
                     "timed_out": True, "passed": False} for s_ in subset]
        return await real(st, caps, tree, subset, label, **kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    r.run()
    g1 = _groups(r)[0]
    assert g1["probes_after"] == {"1": "unmeasured"}
    assert "watch" not in (r.st.data.get("delivery_ratchet") or {})
    for g in _groups(r):
        assert "watch" not in (g.get("ratchet") or {})
    row1 = next(x for x in r.st.data["delivery_gate"]["items"]
                if x["item_index"] == 1)
    assert row1["verdict"] != "met"



def test_a_recheck_rerun_failing_outside_its_assertion_never_joins_the_watch(
        leerie, tmp_path, monkeypatch):
    """Bar 3 on the re-check route: every re-run of item 1's saved probe
    after a group ran and failed only outside its quoted assertion — the run
    reads `unmeasured: False`, the shared verdict `unmeasured`
    (`_evaluate_acceptance_sets` and `_rerun_probe_verdict` replaced, the
    judge's probe shape). That is
    no measured pass: item 1 never joins the watch, and round 2 runs no
    watch at all."""
    r = _replay(leerie, tmp_path, monkeypatch, [FIX_MUL, FIX_ADD_KEEP_MUL])
    real = leerie._evaluate_acceptance_sets
    seen: list[tuple[str, object, object]] = []

    async def evaluate(st, caps, tree, subset, label, **kw):
        if all(isinstance(s_.get("index"), int)
               and s_["index"] >= 1_000_000 for s_ in subset):
            out = []
            for s_ in subset:
                got = (await real(st, caps, tree, [s_], label, **kw))[0]
                seen.append((label, got.get("passed"), got.get("unmeasured")))
                out.append({**got, "passed": False, "unmeasured": False,
                            "failing_run_messages": {
                                PROBE1_REL: {r.sample["case_id"]: [
                                    "fixture 'db' not found"]}}})
            return out
        return await real(st, caps, tree, subset, label, **kw)

    async def setup_failure(*a, **kw):
        return "broken"
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    monkeypatch.setattr(leerie, "_rerun_probe_verdict", setup_failure)
    r.run()
    g1, g2 = _groups(r)
    # The re-runs measured: the probe itself passed on round 1's commit.
    assert ("redrive-probe-i1", True, False) in seen
    assert g1["probes_after"] == {"1": "unmeasured"}
    assert "watch" not in (r.st.data.get("delivery_ratchet") or {})
    assert all("watch" not in (g.get("ratchet") or {}) for g in (g1, g2))
    # No watch rolls a group back. Round 1 was also handed item 0 on the
    # judge's reading, and its probe beside it has no verdict, so the judge's
    # re-read of item 0 on its commit is the only measure of the group: unmet
    # again, the group fixed nothing and is rolled back on that (DESIGN §8
    # *Delivery re-drive* rule 4; #1104). Round 2's commit reads it met.
    assert g1.get("rolled_back") is True
    assert g1["zero_progress_deferred_items"] == [0]
    assert g1["items_refound"] == [0]
    assert g1["rollback_reason"] == (
        "it fixed no failing case it could be measured on, and the delivery "
        "judge's read on its commit found again every part of the item(s) it "
        "was handed on a reading: item(s) 0")
    assert not g2.get("rolled_back") and "items_refound" not in g2


def _fault_on(leerie, monkeypatch, fault: str, hit):
    """Make a probe run of item 1's flip check give no verdict wherever
    `hit(<label>-<side>)` holds (`<label>` the check's own label, e.g.
    `redrive-r2g0-watch-i1`) — `timed_out`: its process hits its budget
    (`_run_streaming` raises as on a timeout); `deps_failed`: the install
    before it fails. Everything else runs for real. Returns the labels of
    the probe runs and installs that did run."""
    ran: list[str] = []
    real_run, real_deps = leerie._run_streaming, leerie._ensure_worktree_deps

    async def run_streaming(argv, *a, **kw):
        lab = str(kw.get("label") or "")
        if lab.startswith("flip-") and "-ids: " in lab:
            key = lab[len("flip-"):].split("-ids: ", 1)[0]
            ran.append(key)
            if fault == "timed_out" and hit(key):
                raise leerie.subprocess.TimeoutExpired(argv, kw["timeout"])
        return await real_run(argv, *a, **kw)

    async def deps(tree, st, caps, **kw):
        lab = str(kw.get("label_prefix") or "")
        if lab.startswith("flip-"):
            key = lab[len("flip-"):]
            ran.append("install " + key)
            if fault == "deps_failed" and hit(key):
                return False
        return await real_deps(tree, st, caps, **kw)
    monkeypatch.setattr(leerie, "_run_streaming", run_streaming)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    return ran


@pytest.mark.parametrize("fault", ["timed_out", "deps_failed"])
def test_a_watched_probe_with_no_verdict_rolls_back_no_clean_round(
        leerie, tmp_path, monkeypatch, fault):
    """Bar 4 / DESIGN *A probe that gives no verdict decides nothing*: round
    2 breaks nothing, and the watch of item 1's probe gets no verdict on its
    commit (its run times out, or the install before it fails;
    `_run_streaming` and `_ensure_worktree_deps` wrapped by `_fault_on`).
    Round 2 is
    kept, as without the watch; its row records the typed reason (with the
    budget for a timeout) and is not accepted, so the read of the tree that
    ships could still try it. The same probe on the same commit under the
    same budget — as the culprit search would run it — is served from the
    timeout record and never run again; after a failed install it installs
    again and measures. Its start, measured passing, is read from the
    probe's recorded result there and never run again."""
    r = _replay(leerie, tmp_path, monkeypatch, [FIX_MUL, FIX_ADD_KEEP_MUL])
    budget = int(r.caps["worker_timeout_sec"])
    ran = _fault_on(leerie, monkeypatch, fault,
                    lambda k: k == "redrive-r2g0-watch-i1-post")
    r.run()
    g1, g2 = _groups(r)
    assert not g1.get("rolled_back") and not g2.get("rolled_back")
    (w2,) = g2["ratchet"]["watch"]
    assert (w2["pre"], w2["post"], w2["flip"]) == ("pass", "unmeasured",
                                                   False)
    assert w2["post_unmeasured"] == (
        {"reason": "timed_out", "budget_sec": budget}
        if fault == "timed_out" else {"reason": "deps_failed"})
    assert (w2["accepted"], w2["unchecked"], w2["unmeasured"]) == (
        False, False, True)
    assert leerie._ratchet_watch_accepted(g2["ratchet"]) == set()
    assert g2["watch_unmeasured"] == [1] and "watch_unchecked" not in g2
    assert g2["ratchet"]["regressed"] == []
    assert sorted(r.st.data["delivery_ratchet"]["watch"]) == ["1"]
    assert _git(r.staging, "rev-parse", "HEAD") == g2["post_sha"]
    assert r.st.data["delivery_gate"]["unmet_final"] == []
    recs = [v for v in (r.st.data.get("blt_timeouts") or {}).values()
            if v.get("axis") == "flip-probe"]
    again = asyncio.run(leerie._redrive_probe_flips(
        r.st, r.caps, r.sample, g2["pre_sha"], g2["post_sha"],
        label="again"))
    if fault == "timed_out":
        assert [(v["sha"], v["timeout_sec"]) for v in recs] == [
            (g2["post_sha"], budget)]
        assert again["post_unmeasured"] == {"reason": "timed_out",
                                            "budget_sec": budget}
        assert "again-post" not in ran
        assert "install again-post" not in ran
    else:
        assert recs == []
        assert "install again-post" in ran and "again-post" in ran
        assert (again["pre"], again["post"]) == ("pass", "pass")
    # The start was measured passing on that commit: read from the record,
    # never run again (DESIGN §8 *A saved probe's result on a commit is
    # measured once*, #850).
    assert again["pre"] == "pass" and "again-pre" not in ran


def test_a_probe_that_never_gives_a_verdict_again_pins_no_group(
        leerie, tmp_path, monkeypatch):
    """What a fix must do 2: once item 1 is watched, its probe times out on
    the commit of every later group (`_run_streaming` wrapped by
    `_fault_on`). Round 2, which fixes item 0 and breaks
    nothing, is kept and the re-drive ends with every item met — no group
    is rolled back for a probe that gives no verdict, so the rounds left are
    never spent re-doing the same clean work."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, FIX_ADD_KEEP_MUL, FIX_ADD_KEEP_MUL,
                 FIX_ADD_KEEP_MUL])
    _fault_on(leerie, monkeypatch, "timed_out",
              lambda k: "-watch-i1-" in k and k.endswith("-post"))
    r.run()
    gs = _groups(r)
    assert [g.get("rolled_back") for g in gs] == [None, None]
    assert gs[1]["watch_unmeasured"] == [1]
    assert gs[1]["ratchet"]["watch"][0]["post_unmeasured"]["reason"] == \
        "timed_out"
    assert _git(r.staging, "rev-parse", "HEAD") == gs[1]["post_sha"]
    assert (r.staging / "calc.py").read_text() == \
        FIXED_ADD + "\n\n" + FIXED_MUL
    assert r.st.data["delivery_gate"]["unmet_final"] == []
    assert "round_rollbacks" not in r.st.data or not [
        x for x in r.st.data["round_rollbacks"] if x["label"].startswith("r")]


# --- units -------------------------------------------------------------------

SAMPLE = {"confirmed": True, "case_id": "p.py :: test_p",
          "probe_saved": {"dir": "/d", "file": "p.py"}}


def _state(leerie, tmp_path):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data = {"required_items": [{"item": "a"}, {"item": "b"},
                                  {"item": "c"}, {"item": "d"}]}
    return st


def test_only_a_measured_met_with_a_confirmed_probe_joins(leerie, tmp_path):
    """Bar 3 at the re-check: a verdict that crashed, is unknown or unmet
    never joins, nor a sample that is no confirmed saved probe."""
    st = _state(leerie, tmp_path)
    st.data["delivery_gate"] = {"items": [
        {"item_index": i, "verdict": "unmet"} for i in range(4)],
        "unmet_final": []}
    leerie._redrive_apply_read(st, {
        0: {"unmet": False, "by": [], "evidence": "", "probe_pass": SAMPLE},
        1: {"unmet": True, "by": ["judge"], "evidence": "x", "crashed": True,
            "probe_pass": SAMPLE},
        2: {"unmet": False, "by": [], "evidence": "", "unknown": True,
            "probe_pass": SAMPLE},
        3: {"unmet": True, "by": ["falsifier"], "evidence": "x",
            "probe_pass": SAMPLE}}, "S", None)
    assert sorted(leerie._ratchet_watch(st)) == [0]
    assert [e["sha"] for e in leerie._ratchet_watch(st)[0]] == ["S"]
    for bad in ({**SAMPLE, "confirmed": False}, {**SAMPLE, "case_id": None},
                {**SAMPLE, "probe_saved": {"dir": "/d"}}):
        assert leerie._ratchet_watch_join(st, {1: bad}, "T", "t") == []
    assert sorted(leerie._ratchet_watch(st)) == [0]


def test_the_ratchet_runs_the_watch_before_an_empty_prior_exit(
        leerie, tmp_path, monkeypatch):
    """A watched item is re-run whatever the judge's prior set holds: with no
    prior met item, a flip still regresses it; a side with no verdict is
    unmeasured and decides nothing; a start measured failing drops the item
    from the watch whatever its commit read (item 3: no verdict there)."""
    st = _state(leerie, tmp_path)
    leerie._ratchet_watch_join(st, {0: SAMPLE, 1: {**SAMPLE, "case_id": "q"},
                                    2: {**SAMPLE, "case_id": "z"},
                                    3: {**SAMPLE, "case_id": "y"}}, "S", "s")
    got = {0: {"flip": True, "pre": "pass", "post": "fail",
               "b_star": {"new": ["p.py :: test_p"]}},
           1: {"flip": False, "pre": "unmeasured", "post": "fail",
               "pre_unmeasured": {"reason": "timed_out", "budget_sec": 9}},
           2: {"flip": False, "pre": "fail", "post": "fail"},
           3: {"flip": False, "pre": "fail", "post": "unmeasured",
               "post_unmeasured": {"reason": "deps_failed"}}}

    async def flips(st_, caps, smp, pre, post, *, label):
        return got[int(label.rsplit("-i", 1)[1])]

    async def no_checks(*a, **kw):
        return {}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    monkeypatch.setattr(leerie, "_ci_round_regressions", no_checks)
    rat = asyncio.run(leerie._delivery_ratchet(
        st, {}, {}, {}, tmp_path, "A", "B", exec_result={}, label="t"))
    assert rat["prior_met"] == []
    assert rat["regressed"] == [0] and rat["watch_flipped"] == [0]
    assert rat["watch_unchecked"] == []
    assert rat["watch_unmeasured"] == [1, 3]
    assert [w["accepted"] for w in rat["watch"]] == [False, False, True,
                                                     False]
    w1, w3 = rat["watch"][1], rat["watch"][3]
    assert w1["pre_unmeasured"] == {"reason": "timed_out", "budget_sec": 9}
    assert w3["post_unmeasured"] == {"reason": "deps_failed"}
    assert sorted(leerie._ratchet_watch(st)) == [0, 1]
    assert "watched confirmed probe" in _rollback_words(leerie, rat)
    assert leerie._ratchet_watch_accepted(rat) == {(2, "z")}
    # Without the flip, the unmeasured rows decide nothing.
    assert _rollback_words(
        leerie, {**rat, "regressed": [], "watch_flipped": []}) is None


def test_a_new_failure_already_rejects_the_repair_and_runs_no_watch(
        leerie, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path)
    leerie._ratchet_watch_join(st, {0: SAMPLE}, "S", "s")

    async def flips(*a, **kw):
        raise AssertionError("the watch ran")
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    rat = asyncio.run(leerie._delivery_ratchet(
        st, {}, {}, {}, tmp_path, "A", "B", exec_result={"new": ["t::x"]},
        label="t"))
    assert "watch" not in rat and rat["new_failures"] == ["t::x"]


def test_a_raised_ratchet_keeps_the_repair_only_with_nothing_watched(
        leerie, tmp_path):
    st = _state(leerie, tmp_path)
    rat = leerie._ratchet_raised(st, RuntimeError("x"), label="t")
    assert rat == {"error": "RuntimeError: x"}
    assert _rollback_words(leerie, rat) is None
    leerie._ratchet_watch_join(st, {2: SAMPLE}, "S", "s")
    rat = leerie._ratchet_raised(st, RuntimeError("x"), label="t")
    assert rat["watch_unchecked"] == [2]
    assert _rollback_words(leerie, rat) == (
        "could not check the watched confirmed probe of required item(s) "
        "[2] (the ratchet raised: RuntimeError: x)")


def test_the_end_of_pass_never_rolls_back_a_group_its_watch_accepted(
        leerie, tmp_path, monkeypatch):
    """Bar 2: the culprit search after the last round skips every kept
    group whose watch already measured and accepted the item; another
    item's search still walks them all."""
    st = _state(leerie, tmp_path)
    accepted = {"watch": [{"item_index": 1, "case_id": SAMPLE["case_id"],
                           "accepted": True},
                          {"item_index": 2, "case_id": SAMPLE["case_id"],
                           "accepted": False},
                          {"item_index": 3, "case_id": "other :: probe",
                           "accepted": True}]}
    rec = {"rounds": [
        {"round": 1, "groups": [{"group": 0, "pre_sha": "a",
                                 "post_sha": "b"}]},
        {"round": 2, "groups": [{"group": 0, "pre_sha": "b",
                                 "post_sha": "c", "ratchet": accepted}]},
        {"round": 3, "groups": [{"group": 0, "pre_sha": "c",
                                 "post_sha": "d", "ratchet": accepted}]}]}
    seen: list[tuple[int, str]] = []

    async def flips(st_, caps, smp, pre, post, *, label):
        seen.append((int(label.split("-")[0][1:]), pre))
        return {"flip": pre != "a", "pre": "pass", "post": "fail",
                "b_star": {}}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    c1 = asyncio.run(leerie._redrive_flip_culprit(st, {}, rec, 1, SAMPLE))
    assert c1 is None and seen == [(1, "a")]
    seen.clear()
    c2 = asyncio.run(leerie._redrive_flip_culprit(st, {}, rec, 2, SAMPLE))
    assert (c2["round"], c2["group"]) == (2, 0)
    assert seen == [(2, "a"), (2, "b")]
    # Item 3's watch accepted another probe: the one the read confirms is
    # searched across every kept group.
    seen.clear()
    c3 = asyncio.run(leerie._redrive_flip_culprit(st, {}, rec, 3, SAMPLE))
    assert (c3["round"], c3["group"]) == (2, 0)
    assert seen == [(3, "a"), (3, "b")]


# --- the acceptance gate ------------------------------------------------------

from tests.test_acceptance_gate import _caps, _make_sets  # noqa: E402
from tests.test_acceptance_gate import _repo as _acc_repo  # noqa: E402
from tests.test_acceptance_gate import _st as _acc_st  # noqa: E402
from tests.test_acceptance_gate import _staging as _acc_staging  # noqa: E402
from tests.test_delivery_ratchet import (  # noqa: E402
    EFFORTS as ACC_EFFORTS, ITEMS, MODELS as ACC_MODELS, Workers, _fix,
    _judged_before)


@pytest.mark.parametrize("watched", [False, True])
def test_an_acceptance_round_whose_ratchet_raises_is_kept_only_unwatched(
        leerie, tmp_path, monkeypatch, watched):
    """The acceptance path, its ratchet raising (the one function replaced):
    with nothing watched the round is kept as before; with a watched item
    it is rolled back with the reason, and the gate goes on to its next
    round, which is kept."""
    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    repo, head = _acc_repo(tmp_path)
    st = _acc_st(leerie, tmp_path, repo, head, working_branch="main",
                 required_items=ITEMS)
    staging = _acc_staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    st.data["delivery_gate"] = {"judged_before": _judged_before(start, [])}
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    if watched:
        leerie._ratchet_watch_join(st, {0: SAMPLE}, start, "s")
    monkeypatch.setattr(leerie, "claude_p", Workers([_fix, _fix]))
    real = leerie._delivery_ratchet
    n = {"calls": 0}

    async def ratchet(*a, **kw):
        n["calls"] += 1
        if n["calls"] == 1:
            raise RuntimeError("ratchet down")
        return await real(*a, **kw)

    async def flips(st_, caps, smp, pre, post, *, label):
        return {"flip": False, "pre": "pass", "post": "pass"}
    monkeypatch.setattr(leerie, "_delivery_ratchet", ratchet)
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), ACC_MODELS, ACC_EFFORTS))
    rounds = st.data["acceptance"]["gate"]["rounds"]
    r1 = rounds[0]
    assert r1["ratchet"]["error"] == "RuntimeError: ratchet down"
    if not watched:
        assert len(rounds) == 1 and not r1.get("rollback_reason")
        return
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"] == (
        "could not check the watched confirmed probe of required item(s) "
        "[0] (the ratchet raised: RuntimeError: ratchet down)")
    r2 = rounds[1]
    assert r2["pre_sha"] == start and not r2.get("rollback_reason")
    assert r2["ratchet"]["watch"][0]["accepted"] is True
    assert _git(staging, "rev-parse", "HEAD") == r2["sha"]
    json.dumps(st.data)


# An item's second confirmed probe that reads the item the other way (DESIGN
# §8 *A confirmed probe's reading is the task's to settle*, point 3, #699):
# it fails on `mul` as fixed, and passes only on a `mul` that breaks PROBE1.
PROBE_B = ("from calc import mul\n\n\n"
           "def test_mul_of_zeros():\n"
           "    assert mul(0, 0) == 1\n")
PROBE_B_REL = "falsify_probe/test_mul_zeros_probe.py"
TRADED_MUL = "def mul(a, b):\n    return a * b + 1\n"
TRADE = _edit(FIXED_ADD, TRADED_MUL, "fix add, trade mul")


def test_an_items_two_probes_traded_twice_contest_its_probe(
        leerie, tmp_path, monkeypatch):
    """Round 1 fixes `mul`, so item 1's first probe is watched; the re-check
    confirms a second probe of item 1 that fails there. Rounds 2 and 3 each
    make the second probe pass by breaking the watched one: round 2 records
    the pair as a trade, round 3 meets it again and contests item 1's probe,
    and no later group is handed item 1's probe."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [FIX_MUL, TRADE, TRADE, FIX_ADD_KEEP_MUL])
    r.caps["subtask_redrive_rounds"] = 4
    inner = leerie.claude_p

    async def second_probe(**kw):
        if (kw["schema_key"] == "falsifier"
                and ITEM1 in _falsifier_checked_item(kw["user_prompt"])):
            p = Path(kw["cwd"]) / PROBE_B_REL
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(PROBE_B)
            r.calls.append(kw)
            return _claim(probe_path=PROBE_B_REL,
                          case_name="test_mul_of_zeros",
                          assertion_quote="assert mul(0, 0) == 1",
                          item_span_quote="mul(2, 3) returns 6",
                          entry_point="mul", reason="mul(0, 0) is 0")
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", second_probe)
    watched_key = "1:" + leerie._redrive_probe_key(
        {"falsifier": {"samples": [r.sample]}})
    r.run()
    rec = r.st.data["delivery_redrive"]
    g1, g2, g3 = _groups(r)[:3]
    assert not g1.get("rolled_back")
    # Round 2: the second probe passes, the watched one flips; rolled back,
    # and the pair is a trade.
    assert g2["rolled_back"] is True and g2["probes_after"] == {"1": "pass"}
    assert g2["ratchet"]["watch_flipped"] == [1]
    ((handed, watched),) = g2["own_probe_trade"]
    assert watched == watched_key
    assert handed.startswith("1:falsifier:") and handed != watched
    assert [handed, watched] in rec["trade_pairs"]
    # Round 3: the same pair again contests item 1's probe.
    assert g3["rolled_back"] is True
    assert g3["own_probe_trade"] == [[handed, watched]]
    (c,) = [c for c in rec["contested_probes"] if c["item_index"] == 1]
    assert (c["kind"], c["probe_test_file"], c["watched_case"],
            c["round"]) == ("own_probes", PROBE_B_REL,
                            r.sample["case_id"], 3)
    # No conflict entry repeats the contest's words.
    assert not [x for x in rec.get("conflicts") or []
                if "1:falsifier:" in json.dumps(x)]
    # Item 1's probe reaches no later group.
    later = [kw.get("user_prompt", "") for kw in r.calls
             if kw.get("schema_key") == "implementer"][3:]
    assert all(PROBE_B_REL not in p_ for p_ in later)
    gate = r.st.data["delivery_gate"]
    assert 1 in [u["item_index"] for u in gate["unmet_final"]]


# --- every confirmed probe of an item is watched (#799) ----------------------
# Item 1's second confirmed probe, of a reading the first does not cover: it
# fails on PARTIAL_MUL (which passes PROBE1) and passes on BREAK_PROBE1_MUL
# (which fails PROBE1). Both pass on FIXED_MUL.
PROBE_C = ("from calc import mul\n\n\n"
           "def test_mul_of_a_negative():\n"
           "    assert mul(-1, 4) == -4\n")
PROBE_C_REL = "falsify_probe/test_mul_negative_probe.py"
PARTIAL_MUL = "def mul(a, b):\n    return a * b if a >= 0 else 0\n"
BREAK_PROBE1_MUL = "def mul(a, b):\n    return a * b if a < 0 else a + b\n"


def test_a_kept_repair_that_flips_an_items_earlier_watched_probe_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """Round 1 makes item 1's first probe pass (watched) and the re-check
    confirms a second probe of item 1; round 2 makes the second pass too
    (watched beside the first); round 3 fixes item 0 and keeps the second
    probe passing while turning the first back to failing. The watch re-runs
    both, so round 3 is rolled back on the first probe's flip, and round 4,
    which keeps both, ships. Before #799 the second probe replaced the
    first in the watched set: round 3 was kept and the run reported item 1
    met on a tree where its first confirmed probe fails."""
    r = _replay(leerie, tmp_path, monkeypatch, [
        _edit(BUGGY_ADD, PARTIAL_MUL, "partial mul"),
        FIX_MUL,
        _edit(FIXED_ADD, BREAK_PROBE1_MUL, "fix add, break mul's product"),
        FIX_ADD_KEEP_MUL])
    r.caps["subtask_redrive_rounds"] = 4
    inner = leerie.claude_p

    async def second_probe(**kw):
        if (kw["schema_key"] == "falsifier"
                and ITEM1 in _falsifier_checked_item(kw["user_prompt"])):
            p = Path(kw["cwd"]) / PROBE_C_REL
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(PROBE_C)
            return _claim(probe_path=PROBE_C_REL,
                          case_name="test_mul_of_a_negative",
                          assertion_quote="assert mul(-1, 4) == -4",
                          item_span_quote="mul(2, 3) returns 6",
                          entry_point="mul", reason="mul of a negative is 0")
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", second_probe)
    r.run()
    gs = _groups(r)
    # The incident: round 3 kept, the run ending there with item 1 "met".
    assert gs[2].get("rolled_back") is True, gs[2].get("ratchet")
    g1, g2, g3, g4 = gs
    first = r.sample["case_id"]
    assert not g1.get("rolled_back") and not g2.get("rolled_back")
    # Round 2 measured the first probe, then watched the second beside it.
    assert [(w["case_id"], w["flip"]) for w in g2["ratchet"]["watch"]] == [
        (first, False)]
    # Round 3: both watched probes re-run; the first flipped under B*.
    rows3 = {w["case_id"]: (w["pre"], w["post"], w["flip"])
             for w in g3["ratchet"]["watch"]}
    second = next(c for c in rows3 if c != first)
    assert "test_mul_of_a_negative" in second
    assert rows3 == {first: ("pass", "fail", True),
                     second: ("pass", "pass", False)}
    assert g3["ratchet"]["watch_flipped"] == [1]
    assert g3["rolled_back"] is True
    assert first in g3["rollback_reason"]
    # Round 4 keeps both and is what ships.
    assert not g4.get("rolled_back")
    assert [w["accepted"] for w in g4["ratchet"]["watch"]] == [True, True]
    assert _git(r.staging, "rev-parse", "HEAD") == g4["post_sha"]
    assert (r.staging / "calc.py").read_text() == (FIXED_ADD + "\n\n"
                                                   + FIXED_MUL)
    watched = leerie._ratchet_watch(r.st)
    assert sorted(e["sample"]["case_id"] for e in watched[1]) == sorted(
        [first, second])
    assert r.st.data["delivery_gate"]["unmet_final"] == []


def test_the_watched_set_holds_every_probe_of_an_item(leerie, tmp_path):
    """Join appends another probe beside the item's watched ones and moves
    the same probe; drop removes one probe alone; a state written before
    #799 (one entry per item) reads as that item's one probe."""
    st = _state(leerie, tmp_path)
    a, b = SAMPLE, {**SAMPLE, "case_id": "p.py :: test_q"}
    assert leerie._ratchet_watch_join(st, {1: a}, "S1", "s1") == [1]
    assert leerie._ratchet_watch_join(st, {1: b}, "S2", "s2") == [1]
    assert [(e["sample"]["case_id"], e["sha"])
            for e in leerie._ratchet_watch(st)[1]] == [
        (a["case_id"], "S1"), (b["case_id"], "S2")]
    # The same probe measured passing again moves to the newer commit.
    assert leerie._ratchet_watch_join(st, {1: a}, "S3", "s3") == [1]
    assert leerie._ratchet_watch_join(st, {1: a}, "S3", "s3") == []
    assert [(e["sample"]["case_id"], e["sha"])
            for e in leerie._ratchet_watch(st)[1]] == [
        (a["case_id"], "S3"), (b["case_id"], "S2")]
    leerie._ratchet_watch_drop(st, [(1, a)])
    assert [e["sample"]["case_id"]
            for e in leerie._ratchet_watch(st)[1]] == [b["case_id"]]
    leerie._ratchet_watch_drop(st, [(1, b)])
    assert leerie._ratchet_watch(st) == {}
    assert "watch" not in st.data["delivery_ratchet"]
    st.data["delivery_ratchet"] = {"watch": {"2": {
        "sample": a, "sha": "S0", "since": "s0"}}}
    assert leerie._ratchet_watch(st) == {2: [
        {"sample": a, "sha": "S0", "since": "s0"}]}
    assert leerie._ratchet_watch_join(st, {2: b}, "S4", "s4") == [2]
    assert [e["sha"] for e in leerie._ratchet_watch(st)[2]] == ["S0", "S4"]


def test_the_ratchet_runs_every_watched_probe_of_an_item(
        leerie, tmp_path, monkeypatch):
    """Two probes of item 0 watched: both run, each its own row and label;
    the earlier one's flip regresses the item though the newer one passes;
    a probe whose start fails leaves alone, the other item's stay."""
    st = _state(leerie, tmp_path)
    a, b, c = (SAMPLE, {**SAMPLE, "case_id": "q"},
               {**SAMPLE, "case_id": "z"})
    leerie._ratchet_watch_join(st, {0: a, 1: c}, "S", "s")
    leerie._ratchet_watch_join(st, {0: b}, "T", "t")
    got = {"t-watch-i0": {"flip": True, "pre": "pass", "post": "fail",
                          "b_star": {}},
           "t-watch-i0p1": {"flip": False, "pre": "pass", "post": "pass"},
           "t-watch-i1": {"flip": False, "pre": "fail", "post": "fail"}}
    seen: list[str] = []

    async def flips(st_, caps, smp, pre, post, *, label):
        seen.append(label)
        return got[label]

    async def no_checks(*a_, **kw):
        return {}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    monkeypatch.setattr(leerie, "_ci_round_regressions", no_checks)
    rat = asyncio.run(leerie._delivery_ratchet(
        st, {}, {}, {}, tmp_path, "A", "B", exec_result={}, label="t"))
    assert seen == ["t-watch-i0", "t-watch-i0p1", "t-watch-i1"]
    assert [(w["item_index"], w["case_id"], w["flip"], w["accepted"])
            for w in rat["watch"]] == [
        (0, a["case_id"], True, False), (0, "q", False, True),
        (1, "z", False, True)]
    assert rat["watch_flipped"] == [0] and rat["regressed"] == [0]
    assert leerie._ratchet_watch_accepted(rat) == {(0, "q"), (1, "z")}
    # Item 1's only probe failed on the start: it leaves; item 0 keeps both.
    assert {i: [e["sample"]["case_id"] for e in es]
            for i, es in leerie._ratchet_watch(st).items()} == {
        0: [a["case_id"], "q"]}
