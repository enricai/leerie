"""A required item whose every part is that one of the repository's commands
succeeds is settled by those commands' exit codes, however many it names —
never by a judge reading a record of them (DESIGN §8 *Code settles what code
can*; #1388, of #677's class).

Measured on 0.113.401: "typecheck, lint and build are clean" got no command
from the verifiability classifier ("no single command decides it", 2 of 2
samples), so the first delivery read — whose record cannot yet hold the
final pass — judged it unmet 5 of 5 on "the record has no typecheck or build
run", while leerie had measured all three green on that commit.

The real path is driven, as in `tests/test_passing_command_item.py` (whose
harness this reuses): `_delivery_judge_unmet` → `_passing_command_verdict`
→ `_ci_run` over a real git repository, the exit codes real; only the
workers, the process boundary's spawn and the measurement-pool tree are
stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_passing_command_item import (  # noqa: F401
    NO_RECORD, _every_tree_given_back, _items, _setup, _tree)
from tests.test_requirement_coverage import EFFORTS, MODELS


def _read(leerie, st, repo, items, phase_label="pre"):
    routing: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "task", items, repo, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        phase_label=phase_label, routing=routing))
    return {u["item_index"]: u for u in unmet}, routing


def _item(text: str, *commands: str) -> dict:
    return {"item": text, "span": "S1", "verifiability": "tree",
            "passing_command": [{"command": c} for c in commands]}


def test_commands_leerie_measured_green_settle_the_first_read_unjudged(
        leerie, tmp_path, monkeypatch):
    """The issue's guard: an item naming two commands, both measured green
    by leerie on the judged commit before the first delivery read, is met
    there — read from leerie's own record of the commit, nothing run, no
    judge asked about it."""
    async def never(argv, **kw):
        raise AssertionError(f"ran {argv}: leerie's own record settles it")

    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch,
                                           contained=never)
    st.data["ci_parity"] = {
        "checks": [{"id": "typecheck", "selected": True, "gate": "plain",
                    "argv": ["make", "typecheck"]},
                   {"id": "lint", "selected": True, "gate": "plain",
                    "argv": ["make", "lint"]}],
        "measured": {_tree(repo, head): {"label": "bugfix-1-post",
                                         "results": {
            "typecheck": {"rc": 0, "passed": True, "timed_out": False},
            "lint": {"rc": 0, "passed": True, "timed_out": False}}}}}
    st.save()
    text = "typecheck and lint are clean"
    unmet, routing = _read(leerie, st, repo, _items(
        _item(text, "make typecheck", "make lint")))
    assert 0 not in unmet
    # The judge ran for the other item, and was never shown this one.
    assert unmet[1]["evidence"] == NO_RECORD
    assert prompts and not any(text in p for p in prompts)
    assert routing["commands"] == [{"item_index": 0, "met": True, "runs": [
        {"command": "make typecheck", "rc": 0, "source": "ci_parity"},
        {"command": "make lint", "rc": 0, "source": "ci_parity"}]}]
    assert routing["code_settlements"] == [{
        "item_index": 0, "settled_by": "passing_command", "met": True,
        "commit": head, "commands": [
            {"command": "make typecheck", "rc": 0, "source": "ci_parity"},
            {"command": "make lint", "rc": 0, "source": "ci_parity"}]}]


def test_the_first_failing_command_makes_it_unmet_with_its_tail(
        leerie, tmp_path, monkeypatch):
    """One command failing makes the item unmet, that command's exit code
    and output the evidence; the verdict is decided, so the command after
    it does not run."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = _item("`test -f src.py`, `ls missing.txt` and `test -d .` pass",
                 "test -f src.py", "ls missing.txt", "test -d .")
    unmet, routing = _read(leerie, st, repo, _items(item))
    assert unmet[0]["settled_by"] == "passing_command"
    ev = unmet[0]["evidence"]
    assert ev.startswith(f"`ls missing.txt` exits 2 on {head[:12]}: ")
    assert "missing.txt" in ev[len(f"`ls missing.txt` exits 2 on "
                                   f"{head[:12]}: "):]
    assert runs == [["bash", "-c", "test -f src.py"],
                    ["bash", "-c", "ls missing.txt"]]
    assert [(r["command"], r["rc"]) for r in routing["commands"][0]["runs"]
            ] == [("test -f src.py", 0), ("ls missing.txt", 2)]
    assert routing["commands"][0]["met"] is False
    assert not any(item["item"] in p for p in prompts)


def test_every_command_green_by_a_run_is_met(leerie, tmp_path, monkeypatch):
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = _item("`test -f src.py` and `test -d .` pass",
                 "test -f src.py", "test -d .")
    unmet, routing = _read(leerie, st, repo, _items(item))
    assert 0 not in unmet
    assert runs == [["bash", "-c", "test -f src.py"],
                    ["bash", "-c", "test -d ."]]
    assert routing["commands"][0]["met"] is True


def _timing_out(slow: str):
    import subprocess

    async def contained(argv, **kw):
        if slow in argv[-1]:
            return {"rc": None, "timed_out": True, "tail": ""}
        p = subprocess.run(argv, cwd=kw["cwd"], capture_output=True,
                           text=True, env=kw.get("env"))
        out = (p.stdout or "") + (p.stderr or "")
        kw["log_path"].parent.mkdir(parents=True, exist_ok=True)
        kw["log_path"].write_text(out)
        return {"rc": p.returncode, "timed_out": False, "tail": out}
    return contained


def test_a_command_with_no_verdict_and_none_failing_leaves_it_judged(
        leerie, tmp_path, monkeypatch):
    """A command that gives no exit code says nothing about the tree: with
    every other command green, the item is not met by code, and the judge
    reads it, as before."""
    st, repo, head, prompts, runs = _setup(
        leerie, tmp_path, monkeypatch, contained=_timing_out("test -e slow"))
    item = _item("`test -f src.py` and `test -e slow` pass",
                 "test -f src.py", "test -e slow")
    unmet, routing = _read(leerie, st, repo, _items(item))
    assert unmet[0]["evidence"] == NO_RECORD
    assert unmet[0].get("settled_by") != "passing_command"
    assert "commands" not in routing
    assert any(item["item"] in p for p in prompts)


def test_a_failing_command_decides_after_one_with_no_verdict(
        leerie, tmp_path, monkeypatch):
    st, repo, head, prompts, runs = _setup(
        leerie, tmp_path, monkeypatch, contained=_timing_out("test -e slow"))
    item = _item("`test -e slow` and `test -f missing.txt` pass",
                 "test -e slow", "test -f missing.txt")
    unmet, routing = _read(leerie, st, repo, _items(item))
    assert unmet[0]["settled_by"] == "passing_command"
    assert unmet[0]["evidence"] == (
        f"`test -f missing.txt` exits 1 on {head[:12]}")
    assert not any(item["item"] in p for p in prompts)


def test_the_classifier_types_every_command_of_the_item(
        leerie, tmp_path, monkeypatch):
    """The verifiability classifier lists each command; every one is
    written onto the item, in order, with its directory. An entry with no
    command leaves the item none (a list missing one of its commands is not
    the item's whole content), and an `in_tree` item never carries one."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    st.data["required_items"] = [
        {"item": "typecheck, lint and build are clean", "span": "S1",
         "verifiability": "tree"},
        {"item": "lint and build pass", "span": "S1",
         "verifiability": "tree",
         "passing_command": [{"command": "stale"}]},
        {"item": "the handler rejects X", "span": "S1",
         "verifiability": "tree"}]
    st.save()

    async def classifier(**kw):
        assert kw["schema_key"] == "verifiability_classifier"
        return {"items": [
            {"item_index": 0, "verifiability": "execution", "reason": "r",
             "commands": [{"command": " make  typecheck "},
                          {"command": "make lint", "command_dir": "web"},
                          {"command": "make build"}]},
            {"item_index": 1, "verifiability": "execution", "reason": "r",
             "commands": [{"command": "make lint"}, {"command": " "}]},
            {"item_index": 2, "verifiability": "in_tree", "reason": "r",
             "commands": [{"command": "make test"}]}]}
    monkeypatch.setattr(leerie, "claude_p", classifier)
    got = asyncio.run(leerie._ratchet_verifiability(
        st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, repo, head))
    assert got == {0: "execution", 1: "execution", 2: "in_tree"}
    items = st.data["required_items"]
    assert items[0]["passing_command"] == [
        {"command": "make typecheck", "dir": ""},
        {"command": "make lint", "dir": "web"},
        {"command": "make build", "dir": ""}]
    assert leerie._item_passing_commands(items[0]) == [
        ("make typecheck", "."), ("make lint", "web"), ("make build", ".")]
    assert "passing_command" not in items[1]
    assert "passing_command" not in items[2]


def test_a_settlement_recorded_before_the_list_reads_as_its_one_command(
        leerie):
    """A run resumed on this release holds item rows its earlier release
    settled, each with its one command's fields at the settlement's top
    level: the verdict ledger reads such a row as that one command."""
    row = {"item_index": 0, "verdict": "unmet", "by": ["passing_command"],
           "code_settlement": {
               "settled_by": "passing_command", "met": False,
               "commit": "c" * 40, "command": "make lint", "rc": 2,
               "source": "run", "label": "item-command-x"}}
    assert leerie._verdict_item_evidence(row)["code_settlement"] == {
        "commands": [{"command": "make lint", "rc": 2, "source": "run",
                      "label": "item-command-x"}]}
    new = {**row, "code_settlement": leerie._command_settlement(
        "c" * 40, {"met": False, "runs": [
            {"command": "make lint", "rc": 0, "source": "ci_parity",
             "tail": ""},
            {"command": "make build", "rc": 1, "source": "ci_parity",
             "tail": "x"}]})}
    assert leerie._verdict_item_evidence(new)["code_settlement"] == {
        "commands": [{"command": "make lint", "rc": 0, "source": "ci_parity"},
                     {"command": "make build", "rc": 1,
                      "source": "ci_parity"}]}


def test_a_ratchet_row_recorded_before_the_list_still_hands_on_its_code(
        leerie):
    """A ratchet record from before an item held a list of commands kept
    only the exit code: the next round is still told it."""
    note = leerie._redrive_regression_note(
        2, "lint passes", {"commands": [
            {"item_index": 2, "met": False, "rc": 3}]})
    assert note["detail"].endswith(
        "\nOn that attempt's commit its command exited 3.")
