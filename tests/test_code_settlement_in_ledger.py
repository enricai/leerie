"""A required item settled in code is recorded as settled by that check
(DESIGN §8 *A settlement in code is a check, and it is recorded where the
verdict is*; #827).

Measured (0.113.139): three "`<command>` passes" items settled met by exit
code on the shipped commit had rows `{verdict: met, by: [], judge: null,
falsifier: null}` and ledger events with `checks: []`, `evidence: {}`, so
the run report read each as `met_read_on_shipped_tree: false` — a met no
check read on the shipped tree — on a correct verdict.

The real path is driven: `_run_delivery_detection` → `_delivery_judge_unmet`
→ `_d1_untouched_verdict` (real git) / `_passing_command_verdict` →
`_ci_run` (here running the command for real, so its exit code is real),
then `State.save()`'s verdict ledger, `_fold_verdict_ledger` and
`_report_items`. Only the workers (`claude_p`) and the measurement-pool tree
(`_ci_worktree` → the repository at its HEAD, held until
`_release_measurement_tree`; `_ci_prepare` → nothing to install) are
stubbed.
"""
from __future__ import annotations

import asyncio
import hashlib
import subprocess

import pytest

from tests.stub_helpers import _judge_verdict, _prompt_checklists
from tests.test_delivery_detection import EFFORTS, MODELS, _detection_env


OK_CMD = "test -f calc.py"
BAD_CMD = "test -f missing.txt"


def _detect(leerie, tmp_path, monkeypatch, *, crash: bool):
    """Detection over `_detection_env`'s items (index 2 is "leave data/
    unchanged", `untouched_paths: ["data/"]`) plus a command item that
    exits 0 and one that exits 1 on the head commit."""
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          judged=False, k=1)
    st.data["repo_state_before_planning"] = {"head": head}
    base = list(st.data["required_items"])
    st.data["required_items"] = base + [
        {"item": f"`{OK_CMD}` passes", "span": "S5",
         "verifiability": "tree", "passing_command": [{"command": OK_CMD}]},
        {"item": f"`{BAD_CMD}` passes", "span": "S5",
         "verifiability": "tree", "passing_command": [{"command": BAD_CMD}]}]
    st.save()

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_judge":
            if crash:
                raise leerie.WorkerError("boom")
            return {"verdicts": [_judge_verdict(i, True, "ok")
                                 for i in _prompt_checklists(
                                     kw["user_prompt"])]}
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"status": "no_probe"}

    async def ci_run(argv, *, tree, rec, st, caps, label, kind=None):
        p = subprocess.run(["bash", "-c", argv], cwd=tree,
                           capture_output=True)
        return {"rc": p.returncode, "passed": p.returncode == 0,
                "timed_out": False, "dirty": False, "log": ""}

    held: list[dict] = []

    async def wt(st_, name, sha):
        assert name == "item-commands" and sha == head
        held.append({"path": repo})
        return held[-1]

    def give_back(e):
        held.remove(e)

    async def prepare(*a, **k):
        return None
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_ci_run", ci_run)
    monkeypatch.setattr(leerie, "_ci_worktree", wt)
    monkeypatch.setattr(leerie, "_release_measurement_tree", give_back)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    # Every pool tree a command's run took is given back (#1107).
    assert held == []
    return st, head, len(base), len(base) + 1


def _label(head: str, cmd: str) -> str:
    return ("item-command-" + head[:12] + "-"
            + hashlib.sha256(cmd.encode()).hexdigest()[:8])


@pytest.mark.parametrize("crash", [False, True],
                         ids=["judge-ran", "judge-crashed"])
def test_a_code_settled_item_names_its_check_in_the_ledger_and_report(
        leerie, tmp_path, monkeypatch, crash):
    st, head, i_ok, i_bad = _detect(leerie, tmp_path, monkeypatch,
                                    crash=crash)
    gate = st.data["delivery_gate"]
    tree = gate["final_tree"]
    assert gate["final_sha"] == head and tree
    rows = {r["item_index"]: r for r in gate["items"]}
    own = st.data["repo_state_before_planning"]["head"]

    assert rows[i_ok]["verdict"] == "met"
    assert rows[i_ok]["code_settlement"] == {
        "settled_by": "passing_command", "met": True, "commit": head,
        "commands": [{"command": OK_CMD, "rc": 0, "source": "run",
                      "label": _label(head, OK_CMD)}]}
    assert rows[i_bad]["verdict"] == "unmet"
    assert rows[i_bad]["by"] == ["passing_command"]
    assert rows[i_bad]["code_settlement"]["commands"][-1]["rc"] == 1
    assert rows[2]["verdict"] == "met"
    assert rows[2]["code_settlement"] == {
        "settled_by": "untouched_paths", "met": True, "commit": head,
        "base": own, "paths": ["data/"], "files": []}

    events = list(leerie._iter_ndjson_records(
        st.run_dir / leerie.VERDICT_LEDGER))
    fold = leerie._fold_verdict_ledger(st.run_dir)
    ok, bad, untouched = (fold[f"item:{i_ok}"], fold[f"item:{i_bad}"],
                          fold["item:2"])
    assert (ok["verdict"], ok["checks"], ok["commit"], ok["tree"]) == (
        "met", ["passing_command"], head, tree)
    assert ok["evidence"]["code_settlement"] == {"commands": [
        {"command": OK_CMD, "rc": 0, "source": "run",
         "label": _label(head, OK_CMD)}]}
    assert (bad["verdict"], bad["by"], bad["checks"]) == (
        "unmet", ["passing_command"], ["passing_command"])
    assert bad["evidence"]["code_settlement"]["commands"][-1]["rc"] == 1
    assert (untouched["verdict"], untouched["checks"], untouched["commit"],
            untouched["tree"]) == ("met", ["untouched_paths"], head, tree)
    assert untouched["evidence"]["code_settlement"] == {
        "paths": ["data/"], "base": own, "files": []}

    report = leerie._report_items(events, fold, tree, {})
    assert report[f"item:{i_ok}"]["met_read_on_shipped_tree"] is True
    assert report["item:2"]["met_read_on_shipped_tree"] is True
    assert report[f"item:{i_ok}"]["checks"] == ["passing_command"]


def test_a_pass_record_keeps_and_projects_its_code_settlements(
        leerie, tmp_path, monkeypatch):
    """A delivery-judge pass's record (`judged_before` / `judged_after`)
    keeps what code settled in it, and reads each such item as settled by
    that check on the pass's commit."""
    st, head, i_ok, i_bad = _detect(leerie, tmp_path, monkeypatch,
                                    crash=False)
    staging = leerie._staging_path(st.run_dir).resolve()
    routing: dict = {}
    details: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "task", st.data["required_items"], staging, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, phase_label="pre",
        routing=routing, item_details=details))
    rec = leerie._delivery_judged_record(head, unmet, details, "t" * 40,
                                         routing)
    got = {c["item_index"]: (c["settled_by"], c["met"], c["commit"])
           for c in rec["code_settlements"]}
    assert got == {2: ("untouched_paths", True, head),
                   i_ok: ("passing_command", True, head),
                   i_bad: ("passing_command", False, head)}
    ev = leerie._verdict_pass_entries("before", rec)
    ok, bad = ev[f"item:{i_ok}:before"], ev[f"item:{i_bad}:before"]
    assert (ok["verdict"], ok["by"], ok["checks"], ok["commit"],
            ok["tree"]) == ("met", [], ["passing_command"], head, "t" * 40)
    assert ok["evidence"] == {"code_settlement": {"commands": [
        {"command": OK_CMD, "rc": 0, "source": "run",
         "label": _label(head, OK_CMD)}]}}
    assert (bad["verdict"], bad["by"], bad["checks"]) == (
        "unmet", ["passing_command"], ["passing_command"])
    assert ev["item:2:before"]["checks"] == ["untouched_paths"]


def test_a_redrive_reread_settled_in_code_keeps_what_settled_it(
        leerie, tmp_path, monkeypatch):
    """An item re-read after a re-drive round by its exit code carries that
    settlement in its re-check stamp, superseding detection's."""
    st, head, i_ok, i_bad = _detect(leerie, tmp_path, monkeypatch,
                                    crash=False)
    out = asyncio.run(leerie._redrive_recheck_items(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        leerie._staging_path(st.run_dir).resolve(), [i_bad]))
    assert out[i_bad]["unmet"] is True
    assert [c["command"] for c in out[i_bad]["code_settlement"][
        "commands"]] == [BAD_CMD]
    leerie._redrive_apply_item_verdicts(st, out, head, "r" * 40)
    row = {r["item_index"]: r
           for r in st.data["delivery_gate"]["items"]}[i_bad]
    assert row["redrive_recheck"]["code_settlement"] == {
        "settled_by": "passing_command", "met": False, "commit": head,
        "commands": [{"command": BAD_CMD, "rc": 1, "source": "run",
                      "label": _label(head, BAD_CMD)}]}
    ev = leerie._fold_verdict_ledger(st.run_dir)[f"item:{i_bad}"]
    assert ev["checks"] == ["redrive_recheck", "passing_command"]
    assert ev["evidence"]["code_settlement"]["commands"][-1]["rc"] == 1
    assert (ev["commit"], ev["tree"]) == (
        head, st.data["delivery_gate"]["final_tree"])
