"""A check's diagnostics are read only from a run that prints all of them
(DESIGN §9 *A check's diagnostics are read only from a run that prints all
of them*, #1337).

On recorded runs a linter printed 20 of about 102 diagnostics ("Diagnostics
not shown: 82"), and which 20 varied between runs of one tree: the
per-diagnostic ratchet compared whichever part it printed, so a new
diagnostic outside it went unseen and a shifted part read as new. Leerie cut
its own records the same way, keeping a red check's first 20 diagnostics as
the whole set.

Driven on the real path with `tests/test_ci_parity.py`'s fixture: real git,
real child processes, only the worker (`claude_p`), the broker and the
host-pressure gate stubbed.
"""
from __future__ import annotations

import json

import pytest

from tests.test_ci_parity import (  # noqa: F401
    PY, _baseline, _check, _commit, _final, _git, env)

# A toy linter that stops printing after a limit, the way real ones do: it
# finds a diagnostic per `ERROR` marker (and, under --strict, per `WARN`
# marker), prints two of them — which two turns on LINT_DRAW, as a parallel
# tool's order turns on scheduling — and a count of the rest; `--all`
# lifts the limit.
CAPLINT = r'''
import os, pathlib, sys
strict = "--strict" in sys.argv
found, rc = [], 0
for p in sorted(pathlib.Path(sys.argv[1]).rglob("*.txt")):
    for n, line in enumerate(p.read_text().splitlines(), 1):
        if "ERROR" in line:
            found.append(f"{p}:{n}:1 lint/error {line.strip()}"); rc = 1
        if strict and "WARN" in line:
            found.append(f"{p}:{n}:3 lint/style {line.strip()}"); rc = 1
shown = found
if "--all" not in sys.argv and len(found) > 2:
    k = int(os.environ.get("LINT_DRAW", "0")) % len(found)
    shown = (found[k:] + found[:k])[:2]
for d in shown:
    print(d)
if len(shown) < len(found):
    print(f"Diagnostics not shown: {len(found) - len(shown)}.")
sys.exit(rc)
'''

WARNS = "".join(f"WARN w{i}\n" for i in range(6))


def _trace(env, line: str) -> None:
    wf = env["staging"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + f"      - run: {line}\n")


def _setup(env, files: dict[str, str]) -> None:
    (env["staging"] / "caplint.py").write_text(CAPLINT)
    for rel, text in files.items():
        p = env["staging"] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _trace(env, "python3 caplint.py src")
    _trace(env, "python3 caplint.py src --strict")
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-qm", "capped linter")


def _final_on_draw(env, monkeypatch, draw: int) -> list[dict]:
    """The final pass on the staging HEAD, measured afresh with the tool
    printing draw `draw` of what it finds."""
    monkeypatch.setenv("LINT_DRAW", str(draw))
    ci = env["st"].data["ci_parity"]
    ci.pop("measured", None)
    ci.pop("final", None)
    return _final(env)


def test_a_capped_strict_form_gives_the_same_verdict_on_every_draw(
        leerie, env, monkeypatch):
    """Two runs of one tree that print different parts of one set of
    diagnostics reach one verdict: no ratchet stands on a part."""
    _setup(env, {"src/a.txt": WARNS})
    env["checks"][:] = [_check(
        "lint", [PY, "caplint.py", "src"],
        strict=[PY, "caplint.py", "src", "--strict"],
        strict_prints_all=False)]
    monkeypatch.setenv("LINT_DRAW", "0")
    rec = _baseline(env)["lint"]
    # The strict form really ran, red, and printed only part of its set.
    assert rec["base"]["strict_rc"] == 1
    assert "ratchet" not in rec
    assert "diagnostics" not in rec["base"]
    assert rec["base"]["strict_unmeasured"] == (
        "it prints only part of the diagnostics it finds")
    assert rec["gate"] == "plain"
    # The run touches the file and adds no warning: the same six.
    _commit(env, {"src/a.txt": "fine\n" + WARNS})
    verdicts = [_final_on_draw(env, monkeypatch, d) for d in (0, 2, 4)]
    assert verdicts == [[], [], []]
    assert env["st"].data["ci_parity"]["final"]["unmet"] == []


def test_a_complete_strict_form_catches_a_diagnostic_the_cap_would_hide(
        leerie, env, monkeypatch):
    """The strict form with the tool's own flag that lifts its limit, typed
    complete, is a ratchet, and a new diagnostic the capped print would
    have left out is caught on every draw."""
    _setup(env, {"src/a.txt": WARNS})
    env["checks"][:] = [_check(
        "lint", [PY, "caplint.py", "src"],
        strict=[PY, "caplint.py", "src", "--strict", "--all"],
        strict_prints_all=True)]
    rec = _baseline(env)["lint"]
    assert rec["ratchet"] == "diagnostic"
    assert rec["base"]["diagnostics"] == {
        "src/old.txt\tlint/style WARN legacy": 1,
        **{f"src/a.txt\tlint/style WARN w{i}": 1 for i in range(6)}}
    # The new warning sorts last: the capped print's draw 0 never shows it.
    _commit(env, {"src/a.txt": WARNS + "WARN zz-new\n"})
    for draw in (0, 3):
        unmet = _final_on_draw(env, monkeypatch, draw)
        assert [(u["id"], u["why"], u["diagnostics"]) for u in unmet] == [
            ("lint", "new_diagnostics", ["src/a.txt\tlint/style WARN zz-new"])]


def _red_gate(env, *, prints_all: bool, errors: int) -> dict:
    _setup(env, {"src/a.txt": "fine\n"})
    env["checks"][:] = [_check("lint", [PY, "caplint.py", "src", "--all"]
                               if prints_all else [PY, "caplint.py", "src"],
                               prints_all=prints_all)]
    if prints_all:
        _trace(env, "python3 caplint.py src --all")
        _git(env["staging"], "commit", "-qam", "trace")
    rec = _baseline(env)["lint"]
    assert rec["gate"] == "plain"
    _commit(env, {"src/a.txt": "".join(f"ERROR e{i:02d}\n"
                                       for i in range(errors))})
    unmet = _final(env)
    assert [(u["id"], u["why"]) for u in unmet] == [("lint", "red")]
    return unmet[0]


def test_a_red_gate_that_prints_part_of_its_set_names_no_location(
        leerie, env):
    """A red gate whose run printed part of what it found is red, and says
    nowhere where — never a location read from the part it printed."""
    u = _red_gate(env, prints_all=False, errors=5)
    assert u["diagnostics"] == []


def test_a_red_gate_keeps_every_diagnostic_it_printed(leerie, env):
    """Leerie's record keeps the whole set: 25 diagnostics are 25, never a
    first 20 read as the whole."""
    u = _red_gate(env, prints_all=True, errors=25)
    assert u["diagnostics"] == [f"src/a.txt\tlint/error ERROR e{i:02d}"
                                for i in range(25)]


def test_a_worker_is_shown_a_bounded_list_that_says_it_is_bounded(leerie):
    text = leerie._format_ci_unmet_feedback([{
        "id": "lint", "why": "red", "argv": ["lint"], "cwd": ".",
        "diagnostics": [f"f.py\tE{i:02d}" for i in range(25)]}])
    lines = text.splitlines()
    assert "    f.py: E19" in lines and "    f.py: E20" not in lines
    assert lines[-1] == "    … and 5 more"


@pytest.mark.parametrize("rec,strict,why", [
    ({"prints_all": True}, False, None),
    ({"prints_all": False}, False,
     "it prints only part of the diagnostics it finds"),
    ({}, False, "it prints only part of the diagnostics it finds"),
    ({"prints_all": True, "strict_prints_all": False}, True,
     "it prints only part of the diagnostics it finds"),
    ({"prints_all": False, "strict_prints_all": True}, True, None),
])
def test_which_form_prints_all(leerie, rec, strict, why):
    assert leerie._ci_diagnostics_unread(rec, strict=strict) == why


def test_a_group_is_shown_every_diagnostic_it_is_recorded_as_handed(leerie):
    """A re-drive note hands the group the whole set, and the whole set is
    what `ci_handed` records: never 25 recorded as handed while 20 were
    shown, so the run-added-test settle reads only what a worker saw."""
    keys = [f"tests/test_added.py\tlint/rule{i:02d} msg" for i in range(25)]
    note = {"kind": "ci_check", "key": "ci-lint", "id": "lint", "why": "red",
            "cwd": ".", "command": "lint", "diagnostics": keys}
    text = leerie._redrive_note([note], rnd=1, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    arr, _ = json.JSONDecoder().raw_decode(text[text.index("\n[") + 1:])
    [shown] = arr
    rec: dict = {}
    leerie._redrive_ci_record_handed(rec, [note])
    assert shown["diagnostics"] == keys
    assert rec["ci_handed"]["lint"] == sorted(shown["diagnostics"])
