"""A required item that names one of the repository's merge checks without
quoting its command is that check's to settle, and an item that needs a run
the delivery judge is not granted is asked of it once (DESIGN §8 *Code
settles what code can*, *Every item is judged before its vote counts*;
#1116).

Measured on 0.113.261–267: "<the module> passes <the syntax parse>", whose
parse was a gating CI-parity check measured rc 0 on every tree, and "<a shell
syntax check> and <a shell linter> are clean", which no check runs, went to
the read-only judge on every read — 12 calls a read, every sample
`not_inspected` — and the PR asked a human to verify both by hand.

The real path is driven: `_delivery_judge_unmet` → `_ratchet_verifiability`
→ `_item_passing_command` → `_passing_command_verdict`, over a real git
repository. Only the workers (`claude_p`) and the process boundary are
stubbed; the process boundary refuses to run anything, so every settlement
here comes from the CI-parity record.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

from tests.stub_helpers import (_delivery_tree, _judge_verdict,
                                _prompt_checklists)
from tests.test_requirement_coverage import EFFORTS, MODELS, _repo, _state


PARSE = {"id": "parse-main", "selected": True, "gate": "plain",
         "kind": "typecheck", "argv": ["python3", "-m", "py_compile",
                                       "main.py"]}
PARSE_CMD = "python3 -m py_compile main.py"
NAMES_CHECK = "the main module passes the language's syntax parse"
NEEDS_RUN = "the shell syntax check and the shell linter are clean"
OTHER = "req other"


def _unread(i: int) -> dict:
    """The live shape: met false, every part typed `not_inspected`."""
    return {"item_index": i, "met": False, "evidence": "Not inspected.",
            "parts": [{"requirement": "x", "kind": "static",
                       "status": "not_inspected", "checklist_index": 0,
                       "cites": []}]}


def _setup(leerie, tmp_path, monkeypatch, *, kinds, rc=0, checks=True):
    """`kinds`: item_index -> the verifiability classifier's entry."""
    repo, base = _repo(tmp_path)
    _delivery_tree(repo)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    data = {}
    if checks:
        data["ci_parity"] = {
            "checks": [PARSE],
            "measured": {head: {"label": "the final pass", "results": {
                "parse-main": {"rc": rc, "passed": rc == 0,
                               "timed_out": False}}}}}
    items = [{"item": NAMES_CHECK, "span": "S1", "verifiability": "tree"},
             {"item": NEEDS_RUN, "span": "S1", "verifiability": "tree"},
             {"item": OTHER, "span": "S1", "verifiability": "tree"}]
    st = _state(leerie, tmp_path, repo_state_before_planning={"head": base},
                requirement_coverage={"spans": [{"id": "S1",
                                                 "parent": None}]},
                required_items=items, **data)
    calls: dict[str, list[str]] = {"judge": [], "classifier": []}

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        if kw["schema_key"] == "verifiability_classifier":
            calls["classifier"].append(kw["user_prompt"])
            return {"items": [{"item_index": i, "reason": "r", **v}
                              for i, v in kinds.items()]}
        calls["judge"].append(kw["user_prompt"])
        # The judge has no tool that runs a command: it cannot inspect an
        # item that needs one, and calls the ordinary item met.
        return {"verdicts": [
            _unread(i) if i in (0, 1) else _judge_verdict(i, True)
            for i in _prompt_checklists(kw["user_prompt"])]}

    async def never(argv, **kw):
        raise AssertionError(f"ran {argv}: the CI-parity record settles it")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_run_contained", never)
    return st, repo, head, calls


def _read(leerie, st, repo):
    routing: dict = {}
    details: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "task", st.data["required_items"], repo, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, phase_label="final",
        routing=routing, item_details=details))
    return {u["item_index"]: u for u in unmet}, routing, details


def _asked(prompts: list[str]) -> set[int]:
    return {i for p in prompts for i in _prompt_checklists(p)}


LINKED = {0: {"verifiability": "execution", "check_id": "parse-main"},
          1: {"verifiability": "execution"},
          2: {"verifiability": "in_tree"}}


def test_an_item_naming_a_gating_check_is_settled_by_its_measurement(
        leerie, tmp_path, monkeypatch):
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=LINKED)
    unmet, routing, details = _read(leerie, st, repo)
    assert routing["commands"] == [{"item_index": 0, "command": PARSE_CMD,
                                    "met": True, "rc": 0,
                                    "source": "ci_parity"}]
    assert 0 not in unmet and 0 not in details
    assert 0 not in _asked(calls["judge"])
    assert st.data["required_items"][0]["passing_check"] == {
        "id": "parse-main", "argv": PARSE["argv"]}
    # The classifier was handed the gating checks it links to.
    head_ = calls["classifier"][0].index("CI CHECKS:\n") + len("CI CHECKS:\n")
    assert json.loads(calls["classifier"][0][head_:].split("\n\n")[0]) == [
        {"id": "parse-main", "kind": "typecheck", "command": PARSE_CMD}]
    assert st.data["delivery_ratchet"]["check_links"] == {"0": "parse-main"}
    assert st.data["delivery_ratchet"]["checks_offered"] == ["parse-main"]


def test_a_failing_measurement_makes_the_linked_item_unmet(
        leerie, tmp_path, monkeypatch):
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=LINKED, rc=1)
    unmet, routing, _d = _read(leerie, st, repo)
    assert unmet[0]["settled_by"] == "passing_command"
    assert unmet[0]["evidence"] == f"`{PARSE_CMD}` exits 1 on {head[:12]}"
    assert 0 not in _asked(calls["judge"])


def test_a_check_id_that_is_not_a_gating_check_is_not_linked(
        leerie, tmp_path, monkeypatch):
    kinds = {**LINKED, 0: {"verifiability": "execution",
                           "check_id": "no-such-check"}}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds)
    _unmet, routing, _d = _read(leerie, st, repo)
    assert "passing_check" not in st.data["required_items"][0]
    assert "commands" not in routing
    assert 0 in _asked(calls["judge"])


def test_a_check_id_on_an_in_tree_item_is_not_linked(
        leerie, tmp_path, monkeypatch):
    kinds = {**LINKED, 0: {"verifiability": "in_tree",
                           "check_id": "parse-main"}}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds)
    _unmet, routing, _d = _read(leerie, st, repo)
    assert "passing_check" not in st.data["required_items"][0]
    assert 0 in _asked(calls["judge"])


def test_an_execution_item_the_judge_could_not_read_is_asked_once(
        leerie, tmp_path, monkeypatch):
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=LINKED)
    _u, routing, details = _read(leerie, st, repo)
    assert routing["not_inspected"] == [1]
    assert st.data["judge_unreadable"] == {"1": {"sha": head}}
    asked_first = len(calls["judge"])
    assert 1 in _asked(calls["judge"])

    unmet, routing, details = _read(leerie, st, repo)
    # Not asked again: the judge has the same tools on every read.
    assert 1 not in _asked(calls["judge"][asked_first:])
    # Still unknown and listed for a human, with the reason.
    assert 1 not in unmet
    assert routing["not_inspected"] == [1]
    assert details[1]["not_inspected"] is True
    assert details[1]["unreadable_since"] == head[:12]
    assert leerie._judged_unknown_reason(details[1]) == (
        "it needs a run the delivery judge is not granted, which the judge "
        f"could not inspect on {head[:12]}")
    gap = [g for g in st.data.get("needs_human_verification") or []
           if g.get("source") == leerie.JUDGE_UNINSPECTED_GAP_SOURCE]
    assert [g["item_index"] for g in gap] == [1]
    assert f"could not inspect it on {head[:12]}" in gap[0]["detail"]
    # The verifiability classifier ran once for the whole run.
    assert len(calls["classifier"]) == 1


def test_an_in_tree_item_the_judge_could_not_read_is_asked_again(
        leerie, tmp_path, monkeypatch):
    kinds = {i: {"verifiability": "in_tree"} for i in range(3)}
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=kinds, checks=False)
    _read(leerie, st, repo)
    assert "judge_unreadable" not in st.data
    first = len(calls["judge"])
    _u, routing, _d = _read(leerie, st, repo)
    assert 1 in _asked(calls["judge"][first:])
    assert routing["not_inspected"] == [0, 1]


def test_the_link_is_asked_again_when_the_gating_checks_change(
        leerie, tmp_path, monkeypatch):
    st, repo, head, calls = _setup(leerie, tmp_path, monkeypatch,
                                   kinds=LINKED)
    _read(leerie, st, repo)
    st.data["ci_parity"]["checks"] = []
    _read(leerie, st, repo)
    # No gating check now: the cache made against `parse-main` is not
    # reused, and no link to it stays.
    assert len(calls["classifier"]) == 2
    assert "passing_check" not in st.data["required_items"][0]
