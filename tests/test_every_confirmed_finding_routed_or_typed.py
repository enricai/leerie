"""Every confirmed finding reaches a worker who can act on it, or is recorded
as reaching none, typed with why (DESIGN §8 *An unmet item reaches its
owner, or is recorded as reaching none*).

Barnacle 87580f62 (leerie 0.55.2), two holes in one run:

- Item 0, "Fix the reported issues at their root cause … Introduce no
  regressions in existing behavior …", was claimed `process` by both
  subtasks. After the last re-drive round the shipping-tree re-check
  falsified it, and the probe confirmed a regression round 2 wrote:
  `isLoopbackOrLinkLocalHost("::0:5")` returns true, false at the start.
  `_redrive_item_notes` skipped every `process` item outright, so the item
  got no group and no `unrouted_items` record. The probe names the failing
  code (it imports `src/scripts/recon-http.ts`), and the diff names who
  changed it: only the kept re-drive groups, never an integrate merge.
- Item 8 was driven in rounds 1 and 2, each on another probe; the re-check
  after round 2 confirmed a third, and round 3's group was skipped for
  budget. The third probe reached nobody, yet the item was recorded only in
  `items_budget_skipped`: `items_driven` held it, so it was not unrouted.

The tests drive the real `_run_delivery_redrive` on a real git repository
(the `World` of `tests/test_delivery_redrive.py`): routing, the self-check,
the group's real commit and the accounting. Stubbed: `claude_p`, the set
evaluation, and the item re-check (`_redrive_recheck_items`, whose judge and
falsifier need a model and a JS runner), which here returns the verdict and
the confirmed probe the run recorded. Synthetic text.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_delivery_redrive import World, _git, _note_work_and_selfcheck

NO_REGRESSIONS = ("Fix the reported issues at their root cause. Introduce "
                  "no regressions in existing behaviour.")
QUOTE = "Introduce no regressions in existing behaviour."
FEATURE = "b does Y"


def _probe(run_dir: Path, rel: str, imp: str, tag: str) -> Path:
    """A saved probe of item 0 importing `imp` (relative to `rel`)."""
    d = run_dir / "acceptance" / "probes" / "i0"
    (d / rel).parent.mkdir(parents=True, exist_ok=True)
    (d / rel).write_text(
        'import { it, expect } from "vitest";\n'
        f'import {{ v }} from "{imp}";\n'
        f'it("{tag} keeps its earlier answer", () => {{\n'
        '  expect(v("::0:5")).toBe(false);\n'
        '});\n')
    return d


def _falsifier(d: Path, rel: str, tag: str) -> dict:
    return {"item_index": 0, "confirmed": True, "samples": [{
        "sample": 0, "confirmed": True, "lead_sets": [],
        "item_span_quote": QUOTE, "case_name": f"{tag} keeps its earlier "
        "answer", "assertion_quote": 'expect(v("::0:5")).toBe(false);',
        "reason": "the new branch treats ::0:N as loopback",
        "probe_saved": {"dir": str(d), "file": rel}}]}


def _unmet0(evidence: str = "a falsifier probe fails under B*") -> dict:
    return {"item_index": 0, "item": NO_REGRESSIONS, "evidence": evidence,
            "by": ["falsifier"], "evidence_by": {"falsifier": evidence}}


def _verdict(fi: dict | None) -> dict:
    if fi is None:
        return {"unmet": False, "by": [], "evidence": ""}
    return {"unmet": True, "by": ["falsifier"],
            "evidence": "a falsifier probe fails under B*",
            "evidence_by": {"falsifier": "a falsifier probe fails under B*"},
            "falsifier": fi}


def _probe_breaks_with(leerie, monkeypatch, w: World, rel: str | None,
                       seen: list | None = None) -> None:
    """Item 0's probe, measured at a commit (DESIGN §8 *A regression is
    owned by the commit that made it*), fails once `rel` differs from the
    run's start there — the change that broke it — and on every commit,
    the start included, when `rel` is None (it asserts what the start never
    had)."""
    def show(rev: str) -> str | None:
        r = subprocess.run(["git", "-C", str(w.staging), "show",
                            f"{rev}:{rel}"], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def factory(st, caps, staging, item_index, probe):
        async def fails(commit: str) -> bool:
            if seen is not None:
                seen.append(commit)
            return rel is None or show(commit) != show(w.base)
        return fails
    monkeypatch.setattr(leerie, "_redrive_probe_fails", factory)


def _process_world(leerie, tmp_path, monkeypatch, *, unmet, rows,
                   item1_claim=True):
    """Item 0 is the constraint both subtasks claim `process`; item 1 a
    deliverable s2 claims."""
    items = [{"item": NO_REGRESSIONS, "span": "S1", "verifiability": "tree"},
             {"item": FEATURE, "span": "S2", "verifiability": "tree"}]
    claims = {"s1": [{"item_index": 0, "kind": "process"}],
              "s2": [{"item_index": 0, "kind": "process"}]
              + ([{"item_index": 1, "kind": "deliverable"}]
                 if item1_claim else [])}
    w = World(leerie, tmp_path, n_sets=0, items=items, unmet=unmet,
              claims=claims)
    w.install(monkeypatch)
    # Only an implementer takes an edit: the delivery ratchet's judges,
    # which a kept group runs, go through the same stub.
    inner = leerie.claude_p

    async def drives_only(**kw):
        if not str(kw.get("sid") or "").startswith("delivery-redrive-r"):
            return {"status": "complete", "summary": "done"}
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", drives_only)
    w.st.data["delivery_gate"]["items"] = rows
    w.st.save()
    return w


def _drives(w: World) -> list[dict]:
    """The re-drive implementer calls (the ratchet's judges are stubbed by
    the same `claude_p`)."""
    return [c for c in w.calls if c["sid"].startswith("delivery-redrive-r")]


def _commit(w: World, files: dict[str, str], msg: str = "fix") -> None:
    for rel, text in files.items():
        (w.staging / rel).write_text(text)
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", msg)


def _recheck(monkeypatch, leerie, answers: list[dict]) -> list[list[int]]:
    """The re-check returns `answers[k]` on its k-th call (its last one
    after), each a {item: verdict} map; returns the indices asked."""
    asked: list[list[int]] = []

    async def recheck(leerie_dir, st, caps, models, efforts, staging,
                      items, **kw):
        if not list(items):
            # The real re-check reads nothing for no items: a read already
            # made on this commit is reused, never drawn again.
            return {}
        asked.append(list(items))
        return answers[min(len(asked), len(answers)) - 1]
    monkeypatch.setattr(leerie, "_redrive_recheck_items", recheck)
    return asked


# === a process item's probe goes to the subtasks whose diff it exercises ====

def test_a_process_items_probe_goes_to_the_subtask_whose_diff_it_exercises(
        leerie, tmp_path, monkeypatch):
    rel = "src/zz-probe/regress.test.ts"
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[_unmet0()],
                       rows=[], item1_claim=False)
    d = _probe(w.st.run_dir, rel, "../a", "a")
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
         "falsifier": _falsifier(d, rel, "a")}]
    w.st.save()
    _probe_breaks_with(leerie, monkeypatch, w, "src/a.ts")
    _recheck(monkeypatch, leerie, [{0: _verdict(None)}])
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    # s1's integrated merge changed src/a.ts and turned the probe failing;
    # s2 claimed the constraint too, but its diff is src/b.ts.
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0"]
    assert w.calls[0]["prompt"].startswith("Execute subtask `s1`.")
    work, _files = _note_work_and_selfcheck(w.calls[0]["prompt"])
    assert [x["probe"]["test_file"] for x in work] == [rel]
    assert rec["items_driven"] == [0]
    assert [k.split(":")[:2] for k in rec["evidence_handed"]] == [
        ["0", "falsifier"]]
    assert "unrouted_items" not in rec


def test_a_process_items_probe_follows_a_kept_rounds_diff(
        leerie, tmp_path, monkeypatch):
    """The 87580f62 owner: the regression is in a file only a kept
    re-drive group changed, never an integrate merge."""
    rel = "src/zz-probe/regress.test.ts"
    w = _process_world(
        leerie, tmp_path, monkeypatch,
        unmet=[{"item_index": 1, "item": FEATURE, "evidence": "missing",
                "by": ["judge"]}],
        rows=[{"item_index": 0, "verdict": "met", "by": []},
              {"item_index": 1, "verdict": "unmet", "by": ["judge"]}])
    d = _probe(w.st.run_dir, rel, "../c", "c")
    _probe_breaks_with(leerie, monkeypatch, w, "src/c.ts")
    # Round 1 (s2, for item 1) adds src/c.ts; its re-check finds item 1 met
    # and item 0 unmet on a probe importing it.
    asked = _recheck(monkeypatch, leerie, [
        {1: _verdict(None), 0: _verdict(_falsifier(d, rel, "c"))},
        {0: _verdict(None)}])
    w.edits = [
        lambda w: _commit(w, {"src/b.ts": "export const b = 3;\n",
                              "src/c.ts": "export const v = (h: string) => "
                                          "h.startsWith('::0');\n"}),
        lambda w: _commit(w, {"src/c.ts": "export const v = (h: string) => "
                                          "h === '::1';\n"})]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert [c["sid"] for c in _drives(w)] == ["delivery-redrive-r1-g0",
                                              "delivery-redrive-r2-g0"]
    for c in _drives(w):
        assert c["prompt"].startswith("Execute subtask `s2`.")
    work, _files = _note_work_and_selfcheck(_drives(w)[1]["prompt"])
    assert [(x["item"], x["probe"]["test_file"]) for x in work] == [
        (NO_REGRESSIONS, rel)]
    # Round 2's read is of every item with no read of its commit: item 0
    # it was sent for, and item 1, met on round 1's commit, falsified again
    # on the tree round 2 moved before anything builds on it (#1423).
    assert asked[:2] == [[1], [0, 1]]
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert "unrouted_items" not in rec


def test_a_process_item_confirmed_after_the_last_round_gets_a_swing(
        leerie, tmp_path, monkeypatch):
    """87580f62 item 0 itself: the shipping-tree re-check (`_redrive_met_
    unread`) confirms the regression after the last group. Rather than end
    the run with drivable work it never attempted, DESIGN §8 rule 8 re-enters
    and drives it (edit (d)): the confirmed probe now names the code s2's
    commit changed, so it reaches s2, bounded by the budget. Before the fix
    this item was recorded `after_last_round` and deferred to a new run."""
    rel = "src/zz-probe/regress.test.ts"
    w = _process_world(
        leerie, tmp_path, monkeypatch,
        unmet=[{"item_index": 1, "item": FEATURE, "evidence": "missing",
                "by": ["judge"]}],
        rows=[{"item_index": 0, "verdict": "met", "by": []},
              {"item_index": 1, "verdict": "unmet", "by": ["judge"]}])
    d = _probe(w.st.run_dir, rel, "../c", "c")
    _probe_breaks_with(leerie, monkeypatch, w, "src/c.ts")
    _recheck(monkeypatch, leerie, [
        {1: _verdict(None)}, {0: _verdict(_falsifier(d, rel, "c"))}])
    w.edits = [lambda w: _commit(w, {
        "src/b.ts": "export const b = 3;\n",
        "src/c.ts": "export const v = (h: string) => h.startsWith('::0');\n"})]
    # Each fixer runs the probe it is handed through its self-check (#1088).
    w.defect_answer = "fixed"
    w.run()
    rec = w.st.data["delivery_redrive"]
    sids = [c["sid"] for c in _drives(w)]
    # Round 1 drove the feature item (s2); the re-entry drove item 0, routed
    # to s2 whose kept commit the probe exercises.
    assert sids == ["delivery-redrive-r1-g0", "delivery-redrive-r2-g0"]
    assert _drives(w)[1]["prompt"].startswith("Execute subtask `s2`.")
    work, _f = _note_work_and_selfcheck(_drives(w)[1]["prompt"])
    assert [x["item"] for x in work] == [NO_REGRESSIONS]
    assert 0 in rec["items_driven"]
    # It reached a worker, so it is not recorded `after_last_round`.
    assert not any(u["reason"] == "after_last_round"
                   for u in rec.get("unrouted_items") or [])


def test_a_process_item_with_no_code_target_is_typed(
        leerie, tmp_path, monkeypatch):
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[], rows=[],
                       item1_claim=False)
    unmet = [{"item_index": 0, "item": NO_REGRESSIONS,
              "evidence": "a band-aid", "by": ["judge"]}]
    rows = [{"item_index": 0, "verdict": "unmet", "by": ["judge"]}]
    w.st.data["delivery_gate"].update(unmet_final=unmet, items=rows)
    w.st.save()
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert w.calls == [] and rec["rounds"] == []
    assert rec["unrouted_items"] == [
        {"item_index": 0, "item": NO_REGRESSIONS,
         "reason": "no_code_target"}]
    w.L._decide_outcome(w.st, any_commits=True)
    assert ("item 0 is a constraint over the whole change whose unmet "
            "evidence names no code this run wrote that a re-drive worker "
            "may change, so no re-drive worker "
            "could be handed it") in w.st.data["outcome_reasons"]


# === a probe whose imports reach no subtask's diff (#795) ===================

def _browser_probe(run_dir: Path, rel: str) -> Path:
    """A saved probe of item 0 that reaches the code through the running
    application: it imports no in-repo module."""
    d = run_dir / "acceptance" / "probes" / "i0"
    (d / rel).parent.mkdir(parents=True, exist_ok=True)
    (d / rel).write_text(
        'import { expect, test } from "@playwright/test";\n'
        'test("z keeps its earlier answer", async ({ page }) => {\n'
        '  await page.goto("/");\n'
        '  expect(await page.locator("#v").innerText()).toBe("false");\n'
        '});\n')
    return d


@pytest.mark.parametrize("shape", ["imports_nothing", "imports_unowned"])
def test_a_process_items_probe_no_subtask_turned_goes_to_every_changed_subtask(
        leerie, tmp_path, monkeypatch, shape):
    """#795: a confirmed, shown probe no subtask's diff owns — a
    browser-suite probe that fails on the run's start too, so no commit of
    the run turned it, or one a commit the run made outside every subtask's
    diff turned — was recorded `no_code_target` and reached no worker. The
    run's change is what the process item constrains, so the probe goes to
    every subtask with a change (DESIGN §8 *Delivery re-drive* rule 2, *A
    regression is owned by the commit that made it*)."""
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[_unmet0()],
                       rows=[], item1_claim=False)
    if shape == "imports_nothing":
        rel = "e2e/zz-probe/regress.spec.ts"
        d = _browser_probe(w.st.run_dir, rel)
    else:
        rel = "src/zz-probe/regress.test.ts"
        _commit(w, {"src/z.ts": "export const v = 1;\n"}, "unowned")
        w.st.data["delivery_gate"].update(
            final_sha=_git(w.staging, "rev-parse", "HEAD"),
            final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
        d = _probe(w.st.run_dir, rel, "../z", "z")
    _probe_breaks_with(leerie, monkeypatch, w,
                       None if shape == "imports_nothing" else "src/z.ts")
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
         "falsifier": _falsifier(d, rel, "z")}]
    w.st.save()
    w.run()
    rec = w.st.data["delivery_redrive"]
    # s1's diff is src/a.ts, s2's src/b.ts: both changed something, neither
    # what the probe imports. Both are routed it, and the first is handed it,
    # its note carrying the probe. It changed nothing, so its turn is the
    # round's (DESIGN §8 rule 3 *A turn is taken once*; #1285).
    drives = [c for c in _drives(w)
              if c["sid"].startswith("delivery-redrive-r1-")]
    assert [c["prompt"].split("`")[1] for c in drives] == ["s1"]
    g0, g1 = rec["rounds"][0]["groups"]
    assert (g0["members"], g0["no_change"]) == (["s1"], True)
    assert (g1["members"], g1["closed"]) == (["s2"], ["item-0"])
    for c in drives:
        work, _files = _note_work_and_selfcheck(c["prompt"])
        assert [(x["item"], x["probe"]["test_file"]) for x in work] == [
            (NO_REGRESSIONS, rel)]
    assert rec["items_driven"] == [0]
    assert not any(u["reason"] == "no_code_target"
                   for u in rec.get("unrouted_items") or [])


def test_probe_owners_narrow_then_fall_back_to_every_changed_subtask(leerie):
    subfiles = {"s1": ["src/a.ts"], "s2": ["src/b.ts"], "s3": []}
    # Narrowed: the commit that turned the probe changed s2's file.
    assert leerie._redrive_probe_owners(["src/b.ts"], subfiles, {}) == ["s2"]
    # A kept group's files are its members' diff too.
    assert leerie._redrive_probe_owners(
        ["src/c.ts"], subfiles, {"s3": {"src/c.ts"}}) == ["s3"]
    # No commit turned it: every subtask with a change, s3 (none) left out.
    assert leerie._redrive_probe_owners([], subfiles, {}) == ["s1", "s2"]
    # A commit outside every subtask's diff turned it: the same.
    assert leerie._redrive_probe_owners(
        ["src/z.ts"], subfiles, {}) == ["s1", "s2"]
    # No subtask changed anything: no owner, so `no_code_target`.
    assert leerie._redrive_probe_owners([], {"s1": [], "s2": []}, {}) == []


# === a driven item's later probe ============================================

@pytest.mark.parametrize("same_probe", [False, True])
def test_a_driven_items_later_probe_reaches_a_worker(
        leerie, tmp_path, monkeypatch, same_probe):
    """87580f62 item 8: driven on one probe, re-confirmed on another after
    the owner's round was spent. Before the fix the later probe was stranded
    in `items_budget_skipped` alone, recorded nowhere; it is now recorded
    `unrouted_item` (`budget`), with an outcome reason. It is not swung for:
    a later probe of an item already driven is a continuation of its
    evidence, never a first attempt rule 8 exempts from the counter — read
    per key, every re-check's fresh probe granted another swing without end
    (#848). The control (`same_probe`): re-confirmed on the handed probe,
    nothing is unrouted."""
    items = [{"item": "a does X", "span": "S1", "verifiability": "tree"}]
    w = World(leerie, tmp_path, n_sets=0, items=items,
              unmet=[{"item_index": 0, "item": "a does X",
                      "evidence": "probe fails", "by": ["falsifier"],
                      "evidence_by": {"falsifier": "probe fails"}}],
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.install(monkeypatch)
    w.caps["subtask_redrive_rounds"] = 1
    first, later = "src/zz-probe/p1.test.ts", "src/zz-probe/p2.test.ts"
    d = _probe(w.st.run_dir, first, "../a", "first")
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
         "falsifier": _falsifier(d, first, "first")}]
    w.st.save()
    if same_probe:
        fi = _falsifier(d, first, "first")
    else:
        _probe(w.st.run_dir, later, "../a", "later")
        fi = _falsifier(d, later, "later")
    _recheck(monkeypatch, leerie, [{0: _verdict(fi)}])
    w.edits = [lambda w: w.write("export const a = 1; // tried\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    sids = [c["sid"] for c in w.calls]
    work0, _f = _note_work_and_selfcheck(w.calls[0]["prompt"])
    assert [x["probe"]["test_file"] for x in work0] == [first]
    assert rec["items_driven"] == [0]
    w.L._decide_outcome(w.st, any_commits=True)
    reasons = w.st.data["outcome_reasons"]
    if same_probe:
        # The same key was handed in round 1: no extra swing, no unrouted.
        assert sids == ["delivery-redrive-r1-g0"]
        assert rec["items_budget_skipped"] == [0]
        assert "unrouted_items" not in rec
        assert not any("unrouted_item" in r for r in reasons)
        return
    # The later probe is a key of an item already driven: no swing over the
    # spent round counter, and recorded as reaching no worker.
    assert sids == ["delivery-redrive-r1-g0"]
    g2 = rec["rounds"][1]["groups"][0]
    assert g2["skipped"] == "budget" and "extra_swing" not in g2
    assert rec["items_budget_skipped"] == [0]
    assert rec["unrouted_items"] == [
        {"item_index": 0, "item": "a does X", "reason": "budget"}]
    assert any("item 0 was driven on earlier evidence; its latest confirmed "
               "evidence reached no re-drive worker (budget)" in r
               for r in reasons)


# === a judge-only process item's typed locations route it ===================

PY = "pkg/zz_mod.py"


def _judge_located(w: World, locs: list[dict] | None) -> None:
    """s2's newest integration merge brings `PY` (a non-JS file); item 0 is
    unmet by the judge alone, with `locs` as its typed offending code."""
    _git(w.staging, "checkout", "-q", "-b", "zz-s2-py")
    (w.staging / "pkg").mkdir()
    (w.staging / PY).write_text("def zz():\n    return 1\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "s2 py")
    _git(w.staging, "checkout", "-q", "leerie/runs/run-r")
    _git(w.staging, "merge", "-q", "--no-ff", "-m", "leerie: integrate s2",
         "zz-s2-py")
    w.st.data["delivery_gate"].update(
        final_sha=_git(w.staging, "rev-parse", "HEAD"),
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
    u = {"item_index": 0, "item": NO_REGRESSIONS, "evidence": "a band-aid",
         "by": ["judge"], "evidence_by": {"judge": "a band-aid"}}
    if locs:
        u["locations"] = locs
    w.st.data["delivery_gate"].update(
        unmet_final=[u],
        items=[{"item_index": 0, "verdict": "unmet", "by": ["judge"]}])
    w.st.save()


def test_a_judge_only_process_item_routes_by_its_typed_locations(
        leerie, tmp_path, monkeypatch):
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[], rows=[],
                       item1_claim=False)
    loc = {"path": PY, "start_line": 1, "end_line": 2}
    _judge_located(w, [loc])
    _recheck(monkeypatch, leerie, [{0: _verdict(None)}])

    def edit(w):
        (w.staging / PY).write_text("def zz():\n    return 2\n")
        _git(w.staging, "commit", "-qam", "fix")
    w.edits = [edit]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0"]
    # s2's diff touches PY; s1's does not.
    assert w.calls[0]["prompt"].startswith("Execute subtask `s2`.")
    prompt = w.calls[0]["prompt"]
    at = prompt.index("DELIVERY RE-DRIVE")
    work, _ = json.JSONDecoder().raw_decode(
        prompt, prompt.index("\n[", at) + 1)
    assert [x["item"] for x in work] == [NO_REGRESSIONS]
    assert work[0]["locations"] == [loc]
    assert 0 in rec["items_driven"]
    assert "unrouted_items" not in rec


@pytest.mark.parametrize("shape", ["unowned_location", "no_location"])
def test_a_judge_only_process_item_without_an_owned_location_is_typed(
        leerie, tmp_path, monkeypatch, shape):
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[], rows=[],
                       item1_claim=False)
    locs = ([{"path": "pkg/zz_other.py", "start_line": 1, "end_line": 2}]
            if shape == "unowned_location" else None)
    _judge_located(w, locs)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert w.calls == [] and rec["rounds"] == []
    assert rec["unrouted_items"] == [
        {"item_index": 0, "item": NO_REGRESSIONS,
         "reason": "no_code_target"}]
